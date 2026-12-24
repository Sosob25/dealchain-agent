"""Deterministic, explainable deal structuring on synthetic data.

All mappings (revenue band to deal value, tier to partner share, discount cap)
are illustrative prototype assumptions an organisation would configure. The
output is an advisory ``DealIntent``; signing and settlement remain gated by
the Policy Engine and human approvals (see docs/02-architecture.md).
"""

from __future__ import annotations

import hashlib
import math
import random
from pathlib import Path

from agent.data_access import load_accounts, load_partners, load_policy
from agent.models import DealIntent, MilestoneIntent
from agent.scoring import score_account, score_partner

REVENUE_BAND_VALUE_USD = {
    "<1M": 15_000.0,
    "1M-10M": 50_000.0,
    "10M-100M": 150_000.0,
    "100M-1B": 450_000.0,
    ">1B": 1_200_000.0,
}

# Numeric tier level -> partner revenue share (percent).
NUMERIC_TIER_SHARE_PCT = {1: 10.0, 2: 15.0, 3: 20.0, 4: 25.0}
# Named tiers ordered from lowest (1) to highest (4) commercial tier.
NAMED_TIER_LEVEL = {"bronze": 1, "silver": 2, "gold": 3, "platinum": 4}
NAMED_TIER_SHARE_PCT = {
    name: NUMERIC_TIER_SHARE_PCT[level] for name, level in NAMED_TIER_LEVEL.items()
}

MAX_DISCOUNT_PCT = 15.0
MILESTONE_DESCRIPTIONS = {
    2: ["Contract execution & partner onboarding", "Delivery & final acceptance"],
    3: [
        "Contract execution & partner onboarding",
        "Mid-point delivery checkpoint",
        "Final acceptance & closeout",
    ],
    4: [
        "Contract execution & partner onboarding",
        "Phase 1 delivery",
        "Phase 2 delivery",
        "Final acceptance & closeout",
    ],
}


def _tier_share(tier: str) -> tuple[float, int]:
    """Return (share_percent, tier_level) for a numeric or named tier."""
    raw = str(tier).strip()
    if raw.lower() in NAMED_TIER_LEVEL:
        level = NAMED_TIER_LEVEL[raw.lower()]
    else:
        try:
            level = int(raw)
        except ValueError as exc:
            raise ValueError(f"Unrecognised partner tier: {tier}") from exc
    if level not in NUMERIC_TIER_SHARE_PCT:
        raise ValueError(f"Unrecognised partner tier level: {tier}")
    return NUMERIC_TIER_SHARE_PCT[level], level


def _integer_split(parts: int, rng: random.Random) -> list[int]:
    """Split 100 into ``parts`` positive integer milestone percentages."""
    weights = [rng.uniform(0.6, 1.8) for _ in range(parts)]
    weight_sum = sum(weights)
    raw = [w / weight_sum * 100 for w in weights]
    shares = [max(1, int(math.floor(x))) for x in raw]
    order = sorted(range(parts), key=lambda i: raw[i] - math.floor(raw[i]), reverse=True)
    for i in order[: 100 - sum(shares)]:
        shares[i] += 1
    excess = sum(shares) - 100
    for i in sorted(range(parts), key=lambda i: shares[i], reverse=True)[:excess]:
        shares[i] -= 1
    return shares


def propose_deal(
    account_id: str, partner_id: str, data_dir: str | Path | None = None
) -> DealIntent:
    """Build a scored, explainable deal proposal, or refuse if the partner is blocked."""
    partner_score = score_partner(partner_id, data_dir)
    if partner_score.blocked:
        cause = next(
            (r for r in partner_score.reasons if "Blocked" in r),
            "policy block",
        )
        raise ValueError(f"Partner {partner_id} is blocked: {cause}")

    account_score = score_account(account_id, data_dir)
    accounts = load_accounts(data_dir)
    policy = load_policy(data_dir)
    matches = accounts[accounts["account_id"] == account_id]
    if matches.empty:
        raise ValueError(f"Unknown account_id: {account_id}")
    account = matches.iloc[0]

    revenue_band = str(account.annual_revenue_band)
    if revenue_band not in REVENUE_BAND_VALUE_USD:
        raise ValueError(f"Unrecognised account revenue band: {revenue_band}")
    value_usd = REVENUE_BAND_VALUE_USD[revenue_band]

    combined_score = (account_score.score + partner_score.score) / 2.0
    discount_pct = round(min(MAX_DISCOUNT_PCT, combined_score / 100.0 * MAX_DISCOUNT_PCT), 1)

    partners = load_partners(data_dir)
    partner_matches = partners[partners["partner_id"] == partner_id]
    tier = str(partner_matches.iloc[0]["tier"])
    share_from_tier, tier_level = _tier_share(tier)
    share_cap = float(policy.get("max_partner_share_pct", 30))
    partner_share_pct = round(min(share_from_tier, share_cap), 1)

    seed = int.from_bytes(
        hashlib.sha256(f"{account_id}:{partner_id}".encode("utf-8")).digest()[:8],
        "big",
    )
    rng = random.Random(seed)
    milestone_count = 2 + rng.randrange(3)
    percentages = _integer_split(milestone_count, rng)
    descriptions = MILESTONE_DESCRIPTIONS[milestone_count]
    milestones = [
        MilestoneIntent(no=idx, description=descriptions[idx - 1], percent=percent)
        for idx, percent in enumerate(percentages, start=1)
    ]

    auto_cap = float(policy.get("max_discount_auto_pct", 10))
    discount_note = (
        f"the discount exceeds the {auto_cap:g}% auto-approval cap and escalates to human approval"
        if discount_pct > auto_cap
        else f"the discount is within the {auto_cap:g}% auto-approval cap"
    )
    rationale = [
        f"Account {account_id} annual revenue band '{revenue_band}' sets deal value at ${value_usd:,.0f} (illustrative band-to-value map).",
        f"Account score {account_score.score:.2f}/100 from strategic fit, intent, partner coverage and deal-size potential.",
        f"Partner score {partner_score.score:.2f}/100 from win rate, cycle speed, closed-won revenue, tier and KYC.",
        f"Combined score {combined_score:.2f}/100 (50/50 average) yields a {discount_pct:g}% discount, capped at {MAX_DISCOUNT_PCT:g}%; {discount_note}.",
        f"Partner tier '{tier}' (level {tier_level}) maps to {share_from_tier:g}% revenue share, capped by policy maximum {share_cap:g}% -> {partner_share_pct:g}%.",
        f"{milestone_count} milestones split 100% of deal value as "
        + ", ".join(f"{m.percent}%" for m in milestones)
        + " (2-4 milestones required, exact 100% sum).",
    ]
    rationale.extend(
        f"Milestone {m.no} '{m.description}' is allocated {m.percent}% of deal value."
        for m in milestones
    )

    return DealIntent(
        account_id=account_id,
        partner_id=partner_id,
        value_usd=value_usd,
        discount_pct=discount_pct,
        partner_share_pct=partner_share_pct,
        milestones=milestones,
        rationale=rationale,
        score_snapshot={
            "account": account_score.model_dump(),
            "partner": partner_score.model_dump(),
        },
    )
