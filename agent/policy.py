"""Deterministic policy evaluation for a proposed DealIntent.

All thresholds, tier boundaries, status mappings and blocked regions are read
from policy.json (sha256 of its contents is recorded as ``policy_version``).
The advisory ``intent.rationale`` text is never used in any decision.
Prototype logic only — not production ready.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from agent.data_access import load_deals, load_partners, load_policy
from agent.models import DealIntent
from agent.scoring import score_account, score_partner

Severity = Literal["info", "review", "block"]
Approver = Literal["none", "compliance", "regional_head", "vp"]
Status = Literal["auto_approved", "needs_approval", "rejected"]

APPROVER_RANK = {"none": 0, "compliance": 1, "regional_head": 2, "vp": 3}
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class CheckResult(BaseModel):
    """Outcome of a single policy rule."""

    rule: str
    passed: bool
    severity: Severity
    detail: str


class PolicyDecision(BaseModel):
    """Aggregated decision and the highest approver demanded by any rule."""

    status: Status
    required_approver: Approver
    checks: list[CheckResult] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)
    policy_version: str = Field(description="sha256 hex digest of data/policy.json")


def _tier_matches(value: float, tier: dict) -> bool:
    if "from_usd_inclusive" in tier and value < float(tier["from_usd_inclusive"]):
        return False
    if "up_to_usd_exclusive" in tier and value >= float(tier["up_to_usd_exclusive"]):
        return False
    if "up_to_usd_inclusive" in tier and value > float(tier["up_to_usd_inclusive"]):
        return False
    if "above_usd" in tier and value <= float(tier["above_usd"]):
        return False
    return True


def evaluate(
    intent: DealIntent, region: str, data_dir: str | Path | None = None
) -> PolicyDecision:
    """Evaluate a DealIntent against policy.json; never reads ``intent.rationale``."""
    out = Path(data_dir) if data_dir is not None else DATA_DIR
    policy_path = out / "policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    policy_version = hashlib.sha256(policy_path.read_bytes()).hexdigest()

    partners = load_partners(data_dir)
    deals = load_deals(data_dir)
    checks: list[CheckResult] = []
    violations: list[str] = []
    demanded: list[str] = []

    def record(
        rule: str,
        passed: bool,
        severity: Severity,
        detail: str,
        approver: str = "none",
    ) -> None:
        checks.append(
            CheckResult(rule=rule, passed=passed, severity=severity, detail=detail)
        )
        if not passed:
            violations.append(f"{rule}: {detail}")
            if severity == "review" and approver != "none":
                demanded.append(approver)

    # 1. Partner KYC status (categorical mapping from policy.json).
    partner_rows = partners[partners["partner_id"] == intent.partner_id]
    kyc_rules = policy["kyc_status_rules"]
    if partner_rows.empty:
        record("partner_kyc", False, "block", f"Unknown partner {intent.partner_id}")
    else:
        kyc = str(partner_rows.iloc[0]["kyc_status"])
        action = kyc_rules.get(kyc, "block")
        if action == "auto":
            record("partner_kyc", True, "info", f"KYC status '{kyc}' is verified")
        elif action == "compliance":
            record(
                "partner_kyc",
                False,
                "review",
                f"KYC status '{kyc}' requires compliance review",
                "compliance",
            )
        else:
            record("partner_kyc", False, "block", f"KYC status '{kyc}' is not permitted")

    # 2. Blocked region.
    if region in set(policy["blocked_regions"]):
        record("region_allowed", False, "block", f"Region '{region}' is blocked")
    else:
        record("region_allowed", True, "info", f"Region '{region}' is permitted")

    # 3. Discount thresholds.
    auto_cap = float(policy["max_discount_auto_pct"])
    approval_cap = float(policy["max_discount_with_approval_pct"])
    discount = float(intent.discount_pct)
    if discount <= auto_cap:
        record(
            "discount", True, "info", f"Discount {discount:g}% is within {auto_cap:g}% auto cap"
        )
    elif discount <= approval_cap:
        record(
            "discount",
            False,
            "review",
            f"Discount {discount:g}% exceeds {auto_cap:g}% auto cap and is within {approval_cap:g}% review cap",
            "regional_head",
        )
    else:
        record(
            "discount",
            False,
            "block",
            f"Discount {discount:g}% exceeds {approval_cap:g}% approval cap",
        )

    # 4. Partner revenue-share cap.
    share_cap = float(policy["max_partner_share_pct"])
    if intent.partner_share_pct <= share_cap:
        record(
            "partner_share",
            True,
            "info",
            f"Partner share {intent.partner_share_pct:g}% is within {share_cap:g}% cap",
        )
    else:
        record(
            "partner_share",
            False,
            "block",
            f"Partner share {intent.partner_share_pct:g}% exceeds {share_cap:g}% cap",
        )

    # 5. Milestone count and exact 100% split.
    min_milestones = int(policy["min_milestones"])
    max_milestones = int(policy["max_milestones"])
    milestone_total = float(policy["milestone_total_pct"])
    count = len(intent.milestones)
    total_pct = sum(float(m.percent) for m in intent.milestones)
    if min_milestones <= count <= max_milestones and round(total_pct, 6) == milestone_total:
        record(
            "milestones",
            True,
            "info",
            f"{count} milestones total exactly {milestone_total:g}% (allowed {min_milestones}-{max_milestones})",
        )
    else:
        record(
            "milestones",
            False,
            "block",
            f"{count} milestones total {total_pct:g}% (required {min_milestones}-{max_milestones} summing to {milestone_total:g}%)",
        )

    # 6. Deal value approval tier from policy.json.
    matched_tier = next(
        (tier for tier in policy["approval_tiers"] if _tier_matches(intent.value_usd, tier)),
        None,
    )
    if matched_tier is None:
        record(
            "deal_value_tier",
            False,
            "block",
            f"No approval tier matches deal value ${intent.value_usd:,.2f}",
        )
    else:
        approver = str(matched_tier["approver"])
        if approver == "auto":
            record(
                "deal_value_tier",
                True,
                "info",
                f"Deal value ${intent.value_usd:,.2f} is in the auto tier",
            )
        else:
            record(
                "deal_value_tier",
                False,
                "review",
                f"Deal value ${intent.value_usd:,.2f} requires {approver} approval",
                approver,
            )

    # 7. Partner concentration in total open pipeline value.
    open_deals = deals[deals["outcome"] == "open"]
    total_open = float(open_deals["value_usd"].sum())
    partner_open = float(
        open_deals.loc[
            open_deals["partner_id"] == intent.partner_id, "value_usd"
        ].sum()
    )
    concentration = (partner_open / total_open * 100.0) if total_open > 0 else 0.0
    concentration_cap = float(policy["max_partner_concentration_pct"])
    if concentration > concentration_cap:
        record(
            "partner_concentration",
            False,
            "review",
            f"Partner holds {concentration:.1f}% of open pipeline value (cap {concentration_cap:g}%)",
            "vp",
        )
    else:
        record(
            "partner_concentration",
            True,
            "info",
            f"Partner holds {concentration:.1f}% of open pipeline value (cap {concentration_cap:g}%)",
        )

    # 8. Combined account and partner score.
    combined_score = (
        float(score_account(intent.account_id, data_dir).score)
        + float(score_partner(intent.partner_id, data_dir).score)
    ) / 2.0
    min_combined = float(policy["min_combined_score"])
    if combined_score < min_combined:
        record(
            "combined_score",
            False,
            "review",
            f"Combined score {combined_score:.2f} is below {min_combined:g}",
            "regional_head",
        )
    else:
        record(
            "combined_score",
            True,
            "info",
            f"Combined score {combined_score:.2f} meets {min_combined:g}",
        )

    highest = max(
        demanded, key=lambda approver: APPROVER_RANK.get(approver, 0), default="none"
    )
    blocked = any(not c.passed and c.severity == "block" for c in checks)
    status: Status = (
        "rejected"
        if blocked
        else ("needs_approval" if demanded else "auto_approved")
    )
    return PolicyDecision(
        status=status,
        required_approver=highest,  # type: ignore[arg-type]
        checks=checks,
        violations=violations,
        policy_version=policy_version,
    )
