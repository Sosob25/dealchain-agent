"""Weighted regional pipeline forecast on synthetic open deals.

Open deals are probability-weighted by stage; region is taken from the deal's
account. Quotas are illustrative prototype assumptions an organisation would
configure, not measured targets.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from agent.data_access import load_accounts, load_deals, load_partners
from agent.models import ForecastRow

DEFAULT_STAGE_PROBS = {
    "Qualified": 0.10,
    "Proposal": 0.30,
    "Negotiation": 0.60,
}
# Dataset stage name corresponding to the "Qualified" probability key.
STAGE_ALIASES = {"Qualified": "Qualification"}
DEFAULT_REGION_QUOTA = 500_000
COVERAGE_FLAG_THRESHOLD = 3.0
BELOW_COVERAGE_FLAG = "below 3x"
OK_FLAG = "ok"


def _normalise_stage_probs(stage_probs: dict[str, float] | None) -> dict[str, float]:
    probs = DEFAULT_STAGE_PROBS if stage_probs is None else stage_probs
    return {
        STAGE_ALIASES.get(str(stage), str(stage)): float(prob)
        for stage, prob in probs.items()
    }


def weighted_forecast(
    stage_probs: dict[str, float] | None = None,
    quota_by_region: dict[str, float] | None = None,
    data_dir: str | Path | None = None,
) -> list[ForecastRow]:
    """Return one ForecastRow per region for open deals.

    ``open_value`` is the total value of deals with outcome ``open``;
    ``weighted_value`` applies stage probabilities (stages without a configured
    probability, e.g. Discovery, receive 0). ``coverage_ratio`` is
    ``weighted_value / quota``, and ``flag`` is ``"below 3x"`` when the ratio
    is under 3, otherwise ``"ok"``.
    """
    deals = load_deals(data_dir)
    accounts = load_accounts(data_dir)
    partners = load_partners(data_dir)
    quotas = quota_by_region or {}

    probs = _normalise_stage_probs(stage_probs)
    regions = sorted(
        set(accounts["region"].dropna().astype(str))
        | set(partners["region"].dropna().astype(str))
    )

    deals_with_region = deals.merge(
        accounts[["account_id", "region"]], on="account_id", how="left"
    )
    open_deals = deals_with_region[deals_with_region["outcome"] == "open"].copy()
    open_deals["probability"] = open_deals["stage"].map(probs).fillna(0.0)
    open_deals["weighted_usd"] = open_deals["value_usd"] * open_deals["probability"]

    by_region = open_deals.groupby("region", dropna=False)[
        ["value_usd", "weighted_usd"]
    ].sum()

    rows: list[ForecastRow] = []
    for region in regions:
        open_value = float(by_region.loc[region, "value_usd"]) if region in by_region.index else 0.0
        weighted_value = (
            float(by_region.loc[region, "weighted_usd"]) if region in by_region.index else 0.0
        )
        quota = float(quotas.get(region, DEFAULT_REGION_QUOTA))
        coverage_ratio = weighted_value / quota if quota > 0 else 0.0
        rows.append(
            ForecastRow(
                region=region,
                open_value=round(open_value, 2),
                weighted_value=round(weighted_value, 2),
                coverage_ratio=round(coverage_ratio, 3),
                flag=BELOW_COVERAGE_FLAG
                if coverage_ratio < COVERAGE_FLAG_THRESHOLD
                else OK_FLAG,
            )
        )
    return rows
