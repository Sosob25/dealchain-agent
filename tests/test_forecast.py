import pytest

from agent.data_access import load_accounts, load_deals
from agent.forecast import (
    DEFAULT_REGION_QUOTA,
    DEFAULT_STAGE_PROBS,
    weighted_forecast,
)
from agent.models import ForecastRow
from data.generate_data import main as generate_data


def test_default_weighted_forecast(tmp_path):
    data_dir = generate_data(tmp_path)
    rows = weighted_forecast(data_dir=data_dir)

    assert len(rows) == 4
    assert all(isinstance(row, ForecastRow) for row in rows)
    assert [row.region for row in rows] == sorted(row.region for row in rows)

    deals = load_deals(data_dir)
    accounts = load_accounts(data_dir)
    merged = deals.merge(accounts[["account_id", "region"]], on="account_id")
    open_deals = merged[merged["outcome"] == "open"].copy()
    probs = {"Qualification": 0.10, "Proposal": 0.30, "Negotiation": 0.60}
    assert DEFAULT_STAGE_PROBS["Qualified"] == 0.10
    open_deals["weighted"] = open_deals["value_usd"] * open_deals["stage"].map(
        probs
    ).fillna(0.0)

    for row in rows:
        region_open = open_deals[open_deals["region"] == row.region]
        assert row.open_value == pytest.approx(region_open["value_usd"].sum(), abs=0.01)
        assert row.weighted_value == pytest.approx(
            region_open["weighted"].sum(), abs=0.01
        )
        assert 0 <= row.weighted_value <= row.open_value
        assert row.coverage_ratio == round(
            row.weighted_value / DEFAULT_REGION_QUOTA, 3
        )
        assert row.flag == ("below 3x" if row.coverage_ratio < 3 else "ok")


def test_custom_stage_probs_and_quotas(tmp_path):
    data_dir = generate_data(tmp_path)
    deals = load_deals(data_dir)
    accounts = load_accounts(data_dir)
    merged = deals.merge(accounts[["account_id", "region"]], on="account_id")
    negotiation = merged[
        (merged["outcome"] == "open") & (merged["stage"] == "Negotiation")
    ]

    rows = weighted_forecast(
        stage_probs={"Negotiation": 1.0},
        quota_by_region={"APAC": 100.0},
        data_dir=data_dir,
    )
    by_region = {row.region: row for row in rows}
    expected = negotiation.groupby("region")["value_usd"].sum()
    for region, row in by_region.items():
        assert row.weighted_value == pytest.approx(
            expected.get(region, 0.0), abs=0.01
        )
    assert by_region["APAC"].flag == "ok"
    assert by_region["APAC"].coverage_ratio > 3

    zero_rows = weighted_forecast(stage_probs={}, quota_by_region={}, data_dir=data_dir)
    assert all(row.weighted_value == 0 and row.flag == "below 3x" for row in zero_rows)
