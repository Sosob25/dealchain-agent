import json
import re

import pandas as pd

from data.generate_data import main


def test_generated_data_in_temp_folder(tmp_path):
    out = main(tmp_path)

    assert (out / "partners.csv").is_file()
    assert (out / "accounts.csv").is_file()
    assert (out / "deals.csv").is_file()
    assert (out / "milestones.csv").is_file()
    assert (out / "policy.json").is_file()

    partners = pd.read_csv(out / "partners.csv")
    accounts = pd.read_csv(out / "accounts.csv")
    deals = pd.read_csv(out / "deals.csv")
    milestones = pd.read_csv(out / "milestones.csv")
    policy = json.loads((out / "policy.json").read_text(encoding="utf-8"))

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
    assert list(accounts.columns) == [
        "account_id",
        "company",
        "industry",
        "region",
        "employee_band",
        "annual_revenue_band",
        "strategic_fit_score",
        "intent_score",
        "existing_partner_id",
    ]
    assert list(deals.columns) == [
        "deal_id",
        "account_id",
        "partner_id",
        "stage",
        "value_usd",
        "discount_pct",
        "created_date",
        "close_date",
        "outcome",
        "cycle_days",
    ]
    assert list(milestones.columns) == [
        "deal_id",
        "milestone_no",
        "description",
        "percent_of_value",
        "status",
    ]

    assert len(partners) == 40
    assert len(accounts) == 300
    assert len(deals) == 600
    assert 2 * len(deals) <= len(milestones) <= 4 * len(deals)

    valid_kyc = {"verified", "pending", "failed"}
    assert set(partners["kyc_status"]).issubset(valid_kyc)
    assert (partners["kyc_status"] == "pending").sum() == 3
    assert (partners["kyc_status"] == "failed").sum() == 2
    assert (partners["kyc_status"] == "verified").sum() == 35

    assert partners["wallet_address"].str.match(r"^0x[0-9a-f]{40}$").all()

    per_deal = milestones.groupby("deal_id")["percent_of_value"].agg(["sum", "count"])
    assert (per_deal["sum"] == 100).all()
    assert per_deal["count"].between(2, 4).all()
    assert set(per_deal.index) == set(deals["deal_id"])

    assert deals["value_usd"].between(10_000, 2_000_000).all()
    assert deals["discount_pct"].between(0, 25).all()
    assert (deals["discount_pct"] > 10).mean() == 0.08

    assert policy["max_discount_auto_pct"] == 10
    assert policy["max_partner_share_pct"] == 30
    assert policy["min_milestones"] == 2
    assert isinstance(policy["blocked_regions"], list)
    assert isinstance(policy["approval_tiers"], list)
