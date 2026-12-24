import pytest

from agent.data_access import load_accounts, load_partners
from agent.models import DealIntent
from agent.structuring import (
    MAX_DISCOUNT_PCT,
    NUMERIC_TIER_SHARE_PCT,
    REVENUE_BAND_VALUE_USD,
    propose_deal,
)
from agent.scoring import score_account, score_partner
from data.generate_data import main as generate_data


@pytest.fixture
def data_dir(tmp_path):
    return generate_data(tmp_path)


def test_propose_deal_values_and_milestones(data_dir):
    accounts = load_accounts(data_dir)
    partners = load_partners(data_dir)
    verified = partners[partners["kyc_status"] == "verified"].iloc[0]
    account = accounts.iloc[0]

    intent = propose_deal(account["account_id"], verified["partner_id"], data_dir)

    assert isinstance(intent, DealIntent)
    assert intent.account_id == account["account_id"]
    assert intent.partner_id == verified["partner_id"]
    assert intent.value_usd == REVENUE_BAND_VALUE_USD[account["annual_revenue_band"]]

    acc_score = score_account(account["account_id"], data_dir).score
    part_score = score_partner(verified["partner_id"], data_dir).score
    expected_discount = round(
        min(MAX_DISCOUNT_PCT, ((acc_score + part_score) / 2) / 100 * MAX_DISCOUNT_PCT), 1
    )
    assert intent.discount_pct == expected_discount
    assert 0 <= intent.discount_pct <= MAX_DISCOUNT_PCT

    assert 2 <= len(intent.milestones) <= 4
    assert sum(m.percent for m in intent.milestones) == 100
    assert [m.no for m in intent.milestones] == list(
        range(1, len(intent.milestones) + 1)
    )
    assert all(m.description and m.percent > 0 for m in intent.milestones)

    joined = " ".join(intent.rationale)
    assert f"${intent.value_usd:,.0f}" in joined
    assert f"{intent.discount_pct:g}%" in joined
    assert f"{intent.partner_share_pct:g}%" in joined
    assert "100%" in joined
    assert set(intent.score_snapshot) == {"account", "partner"}
    assert not any(r.startswith("Milestone ") for r in intent.rationale)
    assert propose_deal(account["account_id"], verified["partner_id"], data_dir) == intent


def test_revenue_band_values_span_approval_tiers():
    assert min(REVENUE_BAND_VALUE_USD.values()) == 20_000
    assert max(REVENUE_BAND_VALUE_USD.values()) == 600_000
    values = list(REVENUE_BAND_VALUE_USD.values())
    assert any(v < 50_000 for v in values)
    assert any(50_000 <= v <= 250_000 for v in values)
    assert any(v > 250_000 for v in values)


def test_blocked_partner_is_refused(data_dir):
    accounts = load_accounts(data_dir)
    failed = load_partners(data_dir).query("kyc_status == 'failed'").iloc[0]
    account_id = accounts.iloc[0]["account_id"]

    with pytest.raises(ValueError, match="blocked"):
        propose_deal(account_id, failed["partner_id"], data_dir)


def test_numeric_tier_share_mapping(data_dir):
    partners_path = data_dir / "partners.csv"
    partners = load_partners(data_dir)
    partners.loc[partners["kyc_status"] == "failed", "kyc_status"] = "verified"
    partners.loc[:, "tier"] = "1"
    partners.to_csv(partners_path, index=False)
    account_id = load_accounts(data_dir).iloc[0]["account_id"]

    for level, expected_share in NUMERIC_TIER_SHARE_PCT.items():
        partners.loc[:, "tier"] = str(level)
        partners.to_csv(partners_path, index=False)
        intent = propose_deal(account_id, "P001", data_dir)
        assert intent.partner_share_pct == expected_share
