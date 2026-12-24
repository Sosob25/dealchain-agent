import pandas as pd
import pytest

from agent.data_access import load_accounts, load_deals, load_partners
from agent.scoring import (
    REVENUE_BAND_VALUE_USD,
    score_account,
    score_all_partners,
    score_partner,
)
from data.generate_data import main as generate_data


@pytest.fixture
def data_dir(tmp_path):
    return generate_data(tmp_path)


def test_partner_scores_bounds_blocking_and_breakdown(data_dir):
    partners = score_all_partners(data_dir)
    raw_partners = load_partners(data_dir)

    assert len(partners) == len(raw_partners) == 40
    for item in partners:
        assert 0 <= item.score <= 100
        assert set(item.components) == {
            "win_rate",
            "cycle_speed",
            "closed_won_revenue",
            "tier",
            "kyc",
        }
        assert item.score == pytest.approx(sum(item.components.values()), abs=0.02)
        assert item.reasons

    failed_ids = set(
        raw_partners.loc[raw_partners["kyc_status"] == "failed", "partner_id"]
    )
    assert failed_ids
    assert all(item.blocked for item in partners if item.partner_id in failed_ids)
    assert not any(
        item.blocked
        for item in partners
        if raw_partners.set_index("partner_id").loc[item.partner_id, "kyc_status"]
        != "failed"
    )


def test_single_partner_matches_score_all_and_rejects_unknown(data_dir):
    all_scores = {p.partner_id: p for p in score_all_partners(data_dir)}
    first_id = next(iter(all_scores))
    assert score_partner(first_id, data_dir).model_dump() == all_scores[first_id].model_dump()

    with pytest.raises(ValueError, match="Unknown partner_id"):
        score_partner("P9999", data_dir)


def test_account_score_bounds_and_breakdown(data_dir):
    result = score_account("A0001", data_dir)
    assert 0 <= result.score <= 100
    assert set(result.components) == {
        "strategic_fit",
        "intent",
        "partner_coverage",
        "deal_size_potential",
    }
    assert result.score == pytest.approx(sum(result.components.values()), abs=0.02)
    assert result.components["strategic_fit"] <= 40
    assert result.components["intent"] <= 30
    assert result.components["partner_coverage"] <= 15
    assert result.components["deal_size_potential"] <= 15
    assert result.reasons

    with pytest.raises(ValueError, match="Unknown account_id"):
        score_account("A9999", data_dir)


def test_closed_won_revenue_uses_percentile_rank(data_dir):
    deals = load_deals(data_dir)
    partners = load_partners(data_dir)
    won_revenue = deals[deals["outcome"] == "won"].groupby("partner_id")["value_usd"].sum()
    revenues = [float(won_revenue.get(pid, 0.0)) for pid in partners["partner_id"]]
    expected_pct = pd.Series(revenues).rank(method="average", pct=True)

    scores = {p.partner_id: p for p in score_all_partners(data_dir)}
    for idx, partner_id in enumerate(partners["partner_id"]):
        assert scores[partner_id].components["closed_won_revenue"] == pytest.approx(
            round(0.20 * float(expected_pct.iloc[idx]) * 100, 2), abs=0.01
        )


def test_deal_size_potential_uses_revenue_band(data_dir):
    accounts = load_accounts(data_dir)
    max_band = max(REVENUE_BAND_VALUE_USD.values())
    for account_id in accounts["account_id"].head(10):
        band = str(accounts.set_index("account_id").loc[account_id, "annual_revenue_band"])
        result = score_account(account_id, data_dir)
        assert result.components["deal_size_potential"] == pytest.approx(
            round(0.15 * (REVENUE_BAND_VALUE_USD[band] / max_band) * 100, 2), abs=0.01
        )
