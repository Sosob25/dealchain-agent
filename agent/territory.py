"""Documented, rule-based territory health summary on synthetic data.

Region attribution for deals comes from the linked account's region. Coverage
is the share of accounts in the region assigned to a non-blocked partner.
Thresholds are illustrative prototype rules, not calibrated business policy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

from agent.data_access import load_accounts, load_deals, load_partners
from agent.scoring import score_all_partners

# Rules applied in priority order: fix first, then invest, otherwise maintain.
FIX_MAX_WIN_RATE = 0.45
FIX_MIN_CYCLE_DAYS = 40
FIX_MIN_COVERAGE = 0.60
INVEST_MIN_WIN_RATE = 0.48
INVEST_MAX_CYCLE_DAYS = 38
INVEST_MIN_COVERAGE = 0.65
INVEST_MIN_PARTNERS = 8


class RegionSummary(BaseModel):
    """Health metrics and a simple recommendation for one region."""

    region: str
    win_rate: float = Field(description="Won / closed deals in the region (0-1)")
    avg_cycle_days: float = Field(description="Mean cycle days of closed deals")
    partner_count: int = Field(description="Partners registered in the region")
    coverage: float = Field(
        description="Share of accounts with a non-blocked partner (0-1)"
    )
    recommendation: Literal["invest", "maintain", "fix"]


def _recommend(
    win_rate: float,
    avg_cycle_days: float,
    coverage: float,
    partner_count: int,
) -> Literal["invest", "maintain", "fix"]:
    if (
        win_rate < FIX_MAX_WIN_RATE
        or avg_cycle_days > FIX_MIN_CYCLE_DAYS
        or coverage < FIX_MIN_COVERAGE
    ):
        return "fix"
    if (
        win_rate >= INVEST_MIN_WIN_RATE
        and avg_cycle_days <= INVEST_MAX_CYCLE_DAYS
        and coverage >= INVEST_MIN_COVERAGE
        and partner_count >= INVEST_MIN_PARTNERS
    ):
        return "invest"
    return "maintain"


def region_summary(data_dir: str | Path | None = None) -> list[RegionSummary]:
    """Return win rate, average cycle days, partner count, coverage and recommendation per region."""
    deals = load_deals(data_dir)
    accounts = load_accounts(data_dir)
    partners = load_partners(data_dir)

    blocked_partner_ids = {
        p.partner_id for p in score_all_partners(data_dir) if p.blocked
    }
    active_partner_ids = set(partners["partner_id"]) - blocked_partner_ids

    regions = sorted(
        set(accounts["region"].dropna().astype(str))
        | set(partners["region"].dropna().astype(str))
    )

    deals_with_region = deals.merge(
        accounts[["account_id", "region"]], on="account_id", how="left"
    )
    closed = deals_with_region[deals_with_region["outcome"].isin(["won", "lost"])].copy()
    closed["won"] = (closed["outcome"] == "won").astype(int)
    partner_counts = partners.groupby("region").size().to_dict()

    rows: list[RegionSummary] = []
    for region in regions:
        region_closed = closed[closed["region"] == region]
        win_rate = (
            float(region_closed["won"].mean()) if not region_closed.empty else 0.0
        )
        avg_cycle_days = (
            float(region_closed["cycle_days"].mean())
            if not region_closed.empty
            else 0.0
        )
        region_accounts = accounts[accounts["region"] == region]
        covered = (
            region_accounts["existing_partner_id"]
            .isin(active_partner_ids)
            & region_accounts["existing_partner_id"].notna()
        )
        coverage = float(covered.mean()) if not region_accounts.empty else 0.0
        partner_count = int(partner_counts.get(region, 0))

        rows.append(
            RegionSummary(
                region=region,
                win_rate=round(win_rate, 3),
                avg_cycle_days=round(avg_cycle_days, 1),
                partner_count=partner_count,
                coverage=round(coverage, 3),
                recommendation=_recommend(
                    win_rate, avg_cycle_days, coverage, partner_count
                ),
            )
        )
    return rows
