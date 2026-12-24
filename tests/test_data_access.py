import pytest

from agent.data_access import (
    DATA_DIR,
    load_accounts,
    load_deals,
    load_milestones,
    load_partners,
    load_policy,
)
from data.generate_data import main as generate_data


@pytest.fixture
def data_dir(tmp_path):
    return generate_data(tmp_path)


def test_loaders_on_generated_data(data_dir):
    partners = load_partners(data_dir)
    accounts = load_accounts(data_dir)
    deals = load_deals(data_dir)
    milestones = load_milestones(data_dir)
    policy = load_policy(data_dir)

    assert len(partners) == 40
    assert len(accounts) == 300
    assert len(deals) == 600
    assert 2 * len(deals) <= len(milestones) <= 4 * len(deals)

    assert list(partners.columns) == [
        "partner_id",
        "name",
        "type",
        "region",
        "tier",
        "onboarding_date",
        "kyc_status",
        "wallet_address",
        "historic_win_rate",
        "avg_deal_cycle_days",
    ]
    assert "account_id" in accounts.columns
    assert "deal_id" in deals.columns
    assert set(milestones.columns) == {
        "deal_id",
        "milestone_no",
        "description",
        "percent_of_value",
        "status",
    }

    assert isinstance(policy, dict)
    assert policy["max_discount_auto_pct"] == 10
    assert policy["max_partner_share_pct"] == 30
    assert policy["min_milestones"] == 2
    assert "approval_tiers" in policy
    assert "blocked_regions" in policy


def test_default_data_dir_points_to_project_data_folder():
    assert DATA_DIR.name == "data"
    assert (DATA_DIR.parent / "agent" / "data_access.py").is_file()


@pytest.mark.skipif(
    not (DATA_DIR / "partners.csv").is_file(),
    reason="Generated CSVs are not present in data/",
)
def test_default_no_arg_loaders():
    assert len(load_partners()) == 40
    assert len(load_accounts()) == 300
    assert len(load_deals()) == 600
    assert len(load_milestones()) > 0
    assert load_policy()["max_discount_auto_pct"] == 10
