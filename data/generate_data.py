"""Generate deterministic synthetic data for the DealChain Agent prototype.

Run ``python data/generate_data.py`` to write CSVs and policy.json into data/,
or call ``main(output_dir)`` to target another folder (used by tests).
All data is fictional; no real customer, partner, or wallet information.
"""

from __future__ import annotations

import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from faker import Faker

SEED = 42

PARTNER_TYPES = ["reseller", "SI", "referral", "technology"]
REGIONS = ["North America", "EMEA", "APAC", "LATAM"]
PARTNER_TIERS = ["platinum", "gold", "silver", "bronze"]

# Strictly ordered bands so higher tiers have higher win rates and shorter cycles.
TIER_BANDS = {
    "platinum": {"win_rate": (0.62, 0.78), "cycle_days": (10, 20)},
    "gold": {"win_rate": (0.48, 0.62), "cycle_days": (21, 32)},
    "silver": {"win_rate": (0.33, 0.47), "cycle_days": (33, 46)},
    "bronze": {"win_rate": (0.18, 0.32), "cycle_days": (47, 65)},
}
TIER_QUOTAS = {"platinum": 6, "gold": 10, "silver": 12, "bronze": 12}

INDUSTRIES = [
    "Technology",
    "Financial Services",
    "Healthcare",
    "Manufacturing",
    "Retail",
    "Energy",
    "Public Sector",
    "Logistics",
]
EMPLOYEE_BANDS = ["1-50", "51-200", "201-1000", "1001-5000", "5000+"]
REVENUE_BANDS = ["<1M", "1M-10M", "10M-100M", "100M-1B", ">1B"]

OPEN_STAGES = ["Discovery", "Qualification", "Proposal", "Negotiation"]
CLOSED_STAGES = ["Closed Won", "Closed Lost"]
STAGE_WEIGHTS = [10, 12, 10, 8, 35, 25]

MIN_DEAL_VALUE = 10_000
MAX_DEAL_VALUE = 2_000_000
LOGNORMAL_MU = math.log(80_000)
LOGNORMAL_SIGMA = 0.95
DISCOUNT_EXCEPTION_RATE = 0.08
MAX_AUTO_DISCOUNT_PCT = 10

MILESTONE_TEMPLATES = {
    2: ["Contract execution & onboarding", "Delivery & final acceptance"],
    3: [
        "Contract execution & onboarding",
        "Mid-point delivery checkpoint",
        "Final acceptance & closeout",
    ],
    4: [
        "Contract execution & onboarding",
        "Phase 1 delivery",
        "Phase 2 delivery",
        "Final acceptance & closeout",
    ],
}
MILESTONE_STATUSES = ["pending", "in_progress", "attested", "paid"]

POLICY = {
    "max_discount_auto_pct": 10,
    "max_discount_with_approval_pct": 15,
    "approval_tiers": [
        {"approver": "auto", "up_to_usd_exclusive": 50_000},
        {
            "approver": "regional_head",
            "from_usd_inclusive": 50_000,
            "up_to_usd_inclusive": 250_000,
        },
        {"approver": "vp", "above_usd": 250_000},
    ],
    "max_partner_share_pct": 30,
    "blocked_regions": ["XX-RESTRICTED", "YY-EMBARGOED"],
    "min_milestones": 2,
    "max_milestones": 4,
    "milestone_total_pct": 100,
    "max_partner_concentration_pct": 35,
    "min_combined_score": 40,
    "kyc_status_rules": {
        "verified": "auto",
        "pending": "compliance",
        "failed": "block",
    },
}


def _wallet_address() -> str:
    return "0x" + "".join(random.choices("0123456789abcdef", k=40))


def _integer_split(total: int, parts: int) -> list[int]:
    """Split an integer into ``parts`` positive integers summing exactly to total."""
    weights = [random.uniform(0.6, 1.8) for _ in range(parts)]
    weight_sum = sum(weights)
    raw = [w / weight_sum * total for w in weights]
    shares = [max(1, int(math.floor(x))) for x in raw]
    remainder = total - sum(shares)
    order = sorted(range(parts), key=lambda i: raw[i] - math.floor(raw[i]), reverse=True)
    for i in order[:remainder]:
        shares[i] += 1
    # If max(1, ...) pushed the sum above total, trim from the largest share.
    excess = sum(shares) - total
    if excess > 0:
        for i in sorted(range(parts), key=lambda i: shares[i], reverse=True)[:excess]:
            shares[i] -= 1
    return shares


def _partners(fake: Faker, count: int = 40) -> pd.DataFrame:
    statuses = ["verified"] * count
    indices = random.sample(range(count), k=5)
    for idx in indices[:3]:
        statuses[idx] = "pending"
    for idx in indices[3:]:
        statuses[idx] = "failed"

    tiers = [tier for tier, quota in TIER_QUOTAS.items() for _ in range(quota)]
    random.shuffle(tiers)

    rows = []
    for i in range(count):
        tier = tiers[i]
        win_low, win_high = TIER_BANDS[tier]["win_rate"]
        cycle_low, cycle_high = TIER_BANDS[tier]["cycle_days"]
        rows.append(
            {
                "partner_id": f"P{i + 1:03d}",
                "name": fake.unique.company(),
                "type": random.choice(PARTNER_TYPES),
                "region": random.choice(REGIONS),
                "tier": tier,
                "onboarding_date": fake.date_between(
                    start_date=date(2020, 1, 1), end_date=date(2026, 9, 1)
                ).isoformat(),
                "kyc_status": statuses[i],
                "wallet_address": _wallet_address(),
                "historic_win_rate": round(random.uniform(win_low, win_high), 3),
                "avg_deal_cycle_days": random.randint(cycle_low, cycle_high),
            }
        )
    return pd.DataFrame(rows)


def _accounts(fake: Faker, partners: pd.DataFrame, count: int = 300) -> pd.DataFrame:
    partner_ids = partners["partner_id"].tolist()
    rows = []
    for i in range(count):
        rows.append(
            {
                "account_id": f"A{i + 1:04d}",
                "company": fake.unique.company(),
                "industry": random.choice(INDUSTRIES),
                "region": random.choice(REGIONS),
                "employee_band": random.choice(EMPLOYEE_BANDS),
                "annual_revenue_band": random.choice(REVENUE_BANDS),
                "strategic_fit_score": random.randint(0, 100),
                "intent_score": random.randint(0, 100),
                "existing_partner_id": random.choice(partner_ids)
                if random.random() < 0.7
                else "",
            }
        )
    return pd.DataFrame(rows)


def _deals(
    fake: Faker,
    accounts: pd.DataFrame,
    partners: pd.DataFrame,
    count: int = 600,
) -> pd.DataFrame:
    account_ids = accounts["account_id"].tolist()
    partner_by_id = partners.set_index("partner_id")
    partner_ids = partners["partner_id"].tolist()
    stages = OPEN_STAGES + CLOSED_STAGES

    exception_count = round(count * DISCOUNT_EXCEPTION_RATE)
    exception_indices = set(random.sample(range(count), k=exception_count))

    rows = []
    for i in range(count):
        partner_id = random.choice(partner_ids)
        partner = partner_by_id.loc[partner_id]
        stage = random.choices(stages, weights=STAGE_WEIGHTS, k=1)[0]

        if stage in OPEN_STAGES:
            outcome = "open"
        else:
            won = random.random() < float(partner["historic_win_rate"])
            outcome = "won" if won else "lost"
            stage = "Closed Won" if won else "Closed Lost"

        value = random.lognormvariate(LOGNORMAL_MU, LOGNORMAL_SIGMA)
        value = round(min(MAX_DEAL_VALUE, max(MIN_DEAL_VALUE, value)), 2)

        if i in exception_indices:
            discount_pct = round(random.uniform(10.5, 25.0), 1)
        else:
            discount_pct = round(random.uniform(0.0, 9.9), 1)

        cycle_days = max(
            1,
            round(
                int(partner["avg_deal_cycle_days"]) * random.uniform(0.7, 1.4)
            ),
        )
        created_date = fake.date_between(
            start_date=date(2024, 1, 1), end_date=date(2026, 9, 1)
        )
        close_date = created_date + timedelta(days=cycle_days)

        rows.append(
            {
                "deal_id": f"D{i + 1:04d}",
                "account_id": random.choice(account_ids),
                "partner_id": partner_id,
                "stage": stage,
                "value_usd": value,
                "discount_pct": discount_pct,
                "created_date": created_date.isoformat(),
                "close_date": close_date.isoformat(),
                "outcome": outcome,
                "cycle_days": cycle_days,
            }
        )
    return pd.DataFrame(rows)


def _milestones(deals: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for deal in deals.itertuples(index=False):
        count = random.randint(2, 4)
        shares = _integer_split(100, count)
        descriptions = MILESTONE_TEMPLATES[count]
        for idx, share in enumerate(shares, start=1):
            if deal.outcome == "won":
                status = random.choices(
                    MILESTONE_STATUSES, weights=[5, 10, 35, 50], k=1
                )[0]
            elif deal.outcome == "lost":
                status = "pending"
            else:
                status = random.choices(
                    MILESTONE_STATUSES, weights=[55, 35, 10, 0], k=1
                )[0]
            rows.append(
                {
                    "deal_id": deal.deal_id,
                    "milestone_no": idx,
                    "description": descriptions[idx - 1],
                    "percent_of_value": share,
                    "status": status,
                }
            )
    return pd.DataFrame(rows)


def main(output_dir: str | Path | None = None) -> Path:
    """Generate all synthetic datasets into ``output_dir`` (default: data/)."""
    random.seed(SEED)
    Faker.seed(SEED)
    fake = Faker()
    fake.seed_instance(SEED)

    out = Path(output_dir) if output_dir is not None else Path(__file__).resolve().parent
    out.mkdir(parents=True, exist_ok=True)

    partners = _partners(fake)
    accounts = _accounts(fake, partners)
    deals = _deals(fake, accounts, partners)
    milestones = _milestones(deals)

    partners.to_csv(out / "partners.csv", index=False)
    accounts.to_csv(out / "accounts.csv", index=False)
    deals.to_csv(out / "deals.csv", index=False)
    milestones.to_csv(out / "milestones.csv", index=False)
    (out / "policy.json").write_text(
        json.dumps(POLICY, indent=2) + "\n", encoding="utf-8"
    )
    return out


if __name__ == "__main__":
    main()
