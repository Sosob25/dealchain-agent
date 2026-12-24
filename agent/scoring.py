"""Deterministic, explainable partner and account scoring on synthetic data.

All scores are on a 0-100 scale; ``components`` holds the weighted point
contribution of each factor and sums to ``score``.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from agent.data_access import load_accounts, load_deals, load_partners, load_policy
from agent.models import AccountScore, PartnerScore

PARTNER_WEIGHTS = {
    "win_rate": 0.35,
    "cycle_speed": 0.25,
    "closed_won_revenue": 0.20,
    "tier": 0.10,
    "kyc": 0.10,
}
TIER_FACTORS = {"platinum": 1.0, "gold": 0.75, "silver": 0.5, "bronze": 0.25}
KYC_FACTORS = {"verified": 1.0, "pending": 0.5, "failed": 0.0}

ACCOUNT_WEIGHTS = {
    "strategic_fit": 0.40,
    "intent": 0.30,
    "partner_coverage": 0.15,
    "deal_size_potential": 0.15,
}

# Configurable prototype map shared with agent/structuring.py (see docs/05-agent-logic.md).
REVENUE_BAND_VALUE_USD = {
    "<1M": 20_000.0,
    "1M-10M": 45_000.0,
    "10M-100M": 120_000.0,
    "100M-1B": 300_000.0,
    ">1B": 600_000.0,
}


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def _total(components: dict[str, float]) -> float:
    return round(min(100.0, max(0.0, sum(components.values()))), 2)


def _score_partners(
    partners: pd.DataFrame, deals: pd.DataFrame, policy: dict
) -> list[PartnerScore]:
    won = deals[deals["outcome"] == "won"]
    won_revenue = won.groupby("partner_id")["value_usd"].sum()
    partner_ids = [str(pid) for pid in partners["partner_id"]]
    revenues = [float(won_revenue.get(pid, 0.0)) for pid in partner_ids]
    # Percentile rank across partners (average rank for ties, scaled to 0-1).
    revenue_percentiles = pd.Series(revenues, dtype=float).rank(
        method="average", pct=True
    )

    cycles = pd.to_numeric(partners["avg_deal_cycle_days"], errors="coerce")
    min_cycle = float(cycles.min()) if not cycles.empty else 0.0
    max_cycle = float(cycles.max()) if not cycles.empty else 0.0
    cycle_range = max_cycle - min_cycle

    blocked_regions = set(policy.get("blocked_regions", []))
    results: list[PartnerScore] = []

    for idx, row in enumerate(partners.itertuples(index=False)):
        partner_id = str(row.partner_id)
        win_rate = _clamp01(row.historic_win_rate)
        cycle = float(row.avg_deal_cycle_days)
        speed = (max_cycle - cycle) / cycle_range if cycle_range > 0 else 1.0
        revenue = revenues[idx]
        revenue_share = float(revenue_percentiles.iloc[idx]) if revenues else 0.0
        tier = str(row.tier)
        tier_factor = TIER_FACTORS.get(tier, 0.0)
        kyc = str(row.kyc_status)
        kyc_factor = KYC_FACTORS.get(kyc, 0.0)
        region_blocked = str(row.region) in blocked_regions
        blocked = kyc == "failed" or region_blocked

        components = {
            "win_rate": round(PARTNER_WEIGHTS["win_rate"] * win_rate * 100, 2),
            "cycle_speed": round(PARTNER_WEIGHTS["cycle_speed"] * speed * 100, 2),
            "closed_won_revenue": round(
                PARTNER_WEIGHTS["closed_won_revenue"] * revenue_share * 100, 2
            ),
            "tier": round(PARTNER_WEIGHTS["tier"] * tier_factor * 100, 2),
            "kyc": round(PARTNER_WEIGHTS["kyc"] * kyc_factor * 100, 2),
        }

        reasons = [
            f"Historical win rate of {win_rate:.1%} earns {components['win_rate']:.1f} of 35 points.",
            f"Average deal cycle of {cycle:.0f} days (speed {speed:.0%}) earns {components['cycle_speed']:.1f} of 25 points.",
            f"Closed-won revenue of ${revenue:,.0f} (percentile {revenue_share:.0%}) earns {components['closed_won_revenue']:.1f} of 20 points.",
            f"{tier.capitalize()} tier earns {components['tier']:.1f} of 10 points.",
            f"KYC status '{kyc}' earns {components['kyc']:.1f} of 10 points.",
        ]
        if blocked:
            cause = "failed KYC" if kyc == "failed" else "blocked region"
            reasons.append(f"Blocked due to {cause}; excluded from automatic approval.")

        results.append(
            PartnerScore(
                partner_id=partner_id,
                score=_total(components),
                components=components,
                blocked=blocked,
                reasons=reasons,
            )
        )
    return results


def score_all_partners(data_dir: str | Path | None = None) -> list[PartnerScore]:
    """Score every partner using weights 35/25/20/10/10."""
    return _score_partners(load_partners(data_dir), load_deals(data_dir), load_policy(data_dir))


def score_partner(
    partner_id: str, data_dir: str | Path | None = None
) -> PartnerScore:
    """Score one partner by ID; raise ValueError if the partner is unknown."""
    for result in score_all_partners(data_dir):
        if result.partner_id == partner_id:
            return result
    raise ValueError(f"Unknown partner_id: {partner_id}")


def score_account(
    account_id: str, data_dir: str | Path | None = None
) -> AccountScore:
    """Score one account using weights 40/30/15/15; raise ValueError if unknown."""
    accounts = load_accounts(data_dir)
    matches = accounts[accounts["account_id"] == account_id]
    if matches.empty:
        raise ValueError(f"Unknown account_id: {account_id}")
    row = matches.iloc[0]

    deals = load_deals(data_dir)
    partners = load_partners(data_dir)
    policy = load_policy(data_dir)
    partner_by_id = {p.partner_id: p for p in _score_partners(partners, deals, policy)}

    fit = _clamp01(float(row.strategic_fit_score) / 100.0)
    intent = _clamp01(float(row.intent_score) / 100.0)

    raw_partner = row.existing_partner_id
    partner_id = (
        str(raw_partner).strip() if pd.notna(raw_partner) and str(raw_partner).strip() else ""
    )
    partner = partner_by_id.get(partner_id)
    if partner is None:
        coverage, coverage_note = 0.0, "No existing partner assigned."
    elif partner.blocked:
        coverage, coverage_note = 0.0, f"Assigned partner {partner_id} is blocked."
    else:
        coverage, coverage_note = 1.0, f"Covered by active partner {partner_id}."

    revenue_band = str(row.annual_revenue_band)
    band_value = REVENUE_BAND_VALUE_USD.get(revenue_band, 0.0)
    max_band_value = max(REVENUE_BAND_VALUE_USD.values())
    potential = _clamp01(band_value / max_band_value) if max_band_value > 0 else 0.0

    components = {
        "strategic_fit": round(ACCOUNT_WEIGHTS["strategic_fit"] * fit * 100, 2),
        "intent": round(ACCOUNT_WEIGHTS["intent"] * intent * 100, 2),
        "partner_coverage": round(ACCOUNT_WEIGHTS["partner_coverage"] * coverage * 100, 2),
        "deal_size_potential": round(
            ACCOUNT_WEIGHTS["deal_size_potential"] * potential * 100, 2
        ),
    }
    reasons = [
        f"Strategic fit score of {fit * 100:.0f}/100 earns {components['strategic_fit']:.1f} of 40 points.",
        f"Intent score of {intent * 100:.0f}/100 earns {components['intent']:.1f} of 30 points.",
        f"{coverage_note} earns {components['partner_coverage']:.1f} of 15 points.",
        f"Revenue band '{revenue_band}' (${band_value:,.0f} of ${max_band_value:,.0f} max) earns {components['deal_size_potential']:.1f} of 15 points.",
    ]
    return AccountScore(
        account_id=account_id,
        score=_total(components),
        components=components,
        reasons=reasons,
    )
