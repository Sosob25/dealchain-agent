# DealChain Agent — Data Dictionary

**Companion to `data/generate_data.py` · v1 testnet prototype · Status: design proposal**

> **All data is synthetic.** Every record is generated with Faker and pandas using fixed seed `42`; there are no real customers, companies, partners, KYC checks, or blockchain wallets. All thresholds and codes are illustrative examples an organisation would configure (see `policy-rules.md`).

Regenerate with `python data/generate_data.py` (writes into `data/`) or call `main(output_dir)`.

**Relationships:** `deals.account_id` → `accounts.account_id`; `deals.partner_id` and `accounts.existing_partner_id` → `partners.partner_id`; `milestones.deal_id` → `deals.deal_id`.

---

## `partners.csv` — 40 rows

| Column | Type | Description / allowed values |
| --- | --- | --- |
| `partner_id` | string | Surrogate key, `P001`–`P040` |
| `name` | string | Fictional company name (Faker) |
| `type` | enum | `reseller`, `SI`, `referral`, `technology` |
| `region` | enum | `North America`, `EMEA`, `APAC`, `LATAM` |
| `tier` | enum | `platinum` (6), `gold` (10), `silver` (12), `bronze` (12) |
| `onboarding_date` | ISO date | Fictional onboarding date between 2020-01-01 and 2026-09-01 |
| `kyc_status` | enum | `verified` (35), `pending` (3), `failed` (2) — synthetic flags only |
| `wallet_address` | string | Fake EVM address: `0x` + 40 lowercase hex characters |
| `historic_win_rate` | float | 0–1, tier-banded: platinum 0.62–0.78, gold 0.48–0.62, silver 0.33–0.47, bronze 0.18–0.32 |
| `avg_deal_cycle_days` | integer | Tier-banded: platinum 10–20, gold 21–32, silver 33–46, bronze 47–65 |

Higher-tier partners are generated with higher win rates and shorter average deal cycles.

## `accounts.csv` — 300 rows

| Column | Type | Description / allowed values |
| --- | --- | --- |
| `account_id` | string | Surrogate key, `A0001`–`A0300` |
| `company` | string | Fictional company name (Faker) |
| `industry` | enum | `Technology`, `Financial Services`, `Healthcare`, `Manufacturing`, `Retail`, `Energy`, `Public Sector`, `Logistics` |
| `region` | enum | `North America`, `EMEA`, `APAC`, `LATAM` |
| `employee_band` | enum | `1-50`, `51-200`, `201-1000`, `1001-5000`, `5000+` |
| `annual_revenue_band` | enum | `<1M`, `1M-10M`, `10M-100M`, `100M-1B`, `>1B` |
| `strategic_fit_score` | integer | 0–100 (synthetic score) |
| `intent_score` | integer | 0–100 (synthetic score) |
| `existing_partner_id` | string / blank | `partners.partner_id` for ~70% of accounts; blank if unpartnered |

## `deals.csv` — 600 rows

| Column | Type | Description / allowed values |
| --- | --- | --- |
| `deal_id` | string | Surrogate key, `D0001`–`D0600` |
| `account_id` | string | Foreign key to `accounts.account_id` |
| `partner_id` | string | Foreign key to `partners.partner_id` |
| `stage` | enum | `Discovery`, `Qualification`, `Proposal`, `Negotiation`, `Closed Won`, `Closed Lost` |
| `value_usd` | float | Log-normal skewed, clamped to 10,000–2,000,000 USD |
| `discount_pct` | float | 0–25; exactly 8% of deals (48) exceed the 10% auto-approval cap |
| `created_date` | ISO date | Fictional creation date between 2024-01-01 and 2026-09-01 |
| `close_date` | ISO date | `created_date` + `cycle_days` (actual for closed deals, projected for open deals) |
| `outcome` | enum | `open` (open stages), `won`, `lost` (closed stages; win probability based on partner tier) |
| `cycle_days` | integer | Days between `created_date` and `close_date`, derived from the partner's tier cycle band |

## `milestones.csv` — 2 to 4 rows per deal (1,200–2,400 rows)

| Column | Type | Description / allowed values |
| --- | --- | --- |
| `deal_id` | string | Foreign key to `deals.deal_id` |
| `milestone_no` | integer | 1..N for the deal, where N is 2–4 |
| `description` | string | Template description for the milestone position (onboarding, delivery checkpoint, acceptance) |
| `percent_of_value` | integer | Positive integer share of deal value; **shares for each deal sum to exactly 100** |
| `status` | enum | `pending`, `in_progress`, `attested`, `paid` (weighted by deal outcome) |

## `policy.json` — one file

Example configuration only; an organisation would set its own values.

| Key | Type | Example value / meaning |
| --- | --- | --- |
| `max_discount_auto_pct` | number | `10` — maximum discount auto-approved without escalation |
| `max_discount_with_approval_pct` | number | `15` — above this discount is blocked |
| `approval_tiers` | array | `auto` under 50,000 USD (`up_to_usd_exclusive`); `regional_head` from 50,000 to 250,000 USD; `vp` above 250,000 USD |
| `max_partner_share_pct` | number | `30` — cap on partner revenue share |
| `blocked_regions` | array of strings | `["XX-RESTRICTED", "YY-EMBARGOED"]` — placeholder codes, not a real sanctions list |
| `min_milestones` | integer | `2` — minimum milestone count |
| `max_milestones` | integer | `4` — maximum milestone count |
| `milestone_total_pct` | number | `100` — required sum of milestone percentages |
| `max_partner_concentration_pct` | number | `35` — partner share of total open pipeline value above which VP approval is required |
| `min_combined_score` | number | `40` — combined account/partner score below which regional head review is required |
| `kyc_status_rules` | object | `verified → auto`, `pending → compliance`, `failed → block` |
