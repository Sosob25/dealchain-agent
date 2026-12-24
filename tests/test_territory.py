import pytest

from agent.data_access import load_accounts, load_deals, load_partners
from agent.scoring import score_all_partners
from agent.territory import (
    FIX_MAX_WIN_RATE,
    FIX_MIN_COVERAGE,
    FIX_MIN_CYCLE_DAYS,
    INVEST_MAX_CYCLE_DAYS,
    INVEST_MIN_COVERAGE,
    INVEST_MIN_PARTNERS,
    INVEST_MIN_WIN_RATE,
    RegionSummary,
    region_summary,
)
from data.generate_data import main as generate_data


def test_region_summary_bounds_and_rules(tmp_path):
    data_dir = generate_data(tmp_path)
    rows = region_summary(data_dir)

    assert len(rows) == 4
    assert all(isinstance(row, RegionSummary) for row in rows)
    assert sum(row.partner_count for row in rows) == len(load_partners(data_dir))

    for row in rows:
        assert 0 <= row.win_rate <= 1
        assert row.avg_cycle_days >= 0
        assert row.partner_count >= 0
        assert 0 <= row.coverage <= 1
        expected = (
            "fix"
            if (
                row.win_rate < FIX_MAX_WIN_RATE
                or row.avg_cycle_days > FIX_MIN_CYCLE_DAYS
                or row.coverage < FIX_MIN_COVERAGE
            )
            else (
                "invest"
                if (
                    row.win_rate >= INVEST_MIN_WIN_RATE
                    and row.avg_cycle_days <= INVEST_MAX_CYCLE_DAYS
                    and row.coverage >= INVEST_MIN_COVERAGE
                    and row.partner_count >= INVEST_MIN_PARTNERS
                )
                else "maintain"
            )
        )
        assert row.recommendation == expected


def test_region_summary_metrics_match_source_data(tmp_path):
    data_dir = generate_data(tmp_path)
    rows = {row.region: row for row in region_summary(data_dir)}

    accounts = load_accounts(data_dir)
    deals = load_deals(data_dir)
    partners = load_partners(data_dir)
    blocked = {p.partner_id for p in score_all_partners(data_dir) if p.blocked}
    active_ids = set(partners["partner_id"]) - blocked
    merged = deals.merge(accounts[["account_id", "region"]], on="account_id")
    closed = merged[merged["outcome"].isin(["won", "lost"])]

    for region, row in rows.items():
        region_closed = closed[closed["region"] == region]
        assert row.win_rate == pytest.approx(
            (region_closed["outcome"] == "won").mean(), abs=0.001
        )
        assert row.avg_cycle_days == pytest.approx(
            region_closed["cycle_days"].mean(), abs=0.1
        )
        region_accounts = accounts[accounts["region"] == region]
        assert row.coverage == pytest.approx(
            region_accounts["existing_partner_id"].isin(active_ids).mean(), abs=0.001
        )
