# DealChain Agent — Agent Logic

**Companion to `docs/04-data-dictionary.md` and `agent/` · v1 testnet prototype · Status: design proposal**

All logic runs on **synthetic data only**. **Every weight, probability, cap, quota and threshold below is a configurable assumption** chosen for the prototype — none is a calibrated business policy, regulatory standard, or claim of production readiness. An organisation would configure its own values.

Partner and account scores are on a 0–100 scale; their `components` dicts hold weighted point contributions that sum to `score`, and `reasons` gives plain-English explanations.

---

## 1. Partner score (`agent/scoring.py`)

`score = 35 × win_rate + 25 × cycle_speed + 20 × closed_won_revenue + 10 × tier_factor + 10 × kyc_factor`, clamped to 0–100.

| Component | Weight (configurable assumption) | Normalisation (0–1) |
| --- | ---: | --- |
| Historical win rate | 35% | `historic_win_rate` directly (0–1) |
| Cycle speed | 25% | `(max_cycle − avg_deal_cycle_days) / (max_cycle − min_cycle)` across partners; shorter is better |
| Closed-won revenue | 20% | Percentile rank of the partner's closed-won `value_usd` total across all partners (`pandas.Series.rank(method="average", pct=True)`; ties averaged, top partner = 1.0) |
| Tier | 10% | `platinum 1.0`, `gold 0.75`, `silver 0.50`, `bronze 0.25` *(configurable assumption)* |
| KYC status | 10% | `verified 1.0`, `pending 0.5`, `failed 0.0` *(configurable assumption)* |

**Blocking rule:** a partner is `blocked=True` if `kyc_status == "failed"` or its region appears in `policy.json` `blocked_regions` (placeholder codes). Blocked partners are refused by `agent/structuring.py` with a clear error and excluded from coverage credit in account scoring and territory summaries.

## 2. Account score (`agent/scoring.py`)

`score = 40 × strategic_fit + 30 × intent + 15 × partner_coverage + 15 × deal_size_potential`, clamped to 0–100.

| Component | Weight (configurable assumption) | Normalisation (0–1) |
| --- | ---: | --- |
| Strategic fit | 40% | `strategic_fit_score / 100` |
| Intent | 30% | `intent_score / 100` |
| Partner coverage | 15% | `1` if `existing_partner_id` is a non-blocked partner; `0` otherwise |
| Deal-size potential | 15% | Account's revenue-band value ÷ maximum band value (§5 map; unknown band → 0) |

## 3. Stage probabilities and weighted forecast (`agent/forecast.py`)

Region is attributed via the deal's account (`deals.account_id → accounts.region`). Only deals with `outcome == "open"` enter the forecast.

| Stage | Probability (configurable assumption) | Notes |
| --- | ---: | --- |
| Qualified (`Qualification` in CSV) | 0.10 | Key alias `"Qualified"` maps to dataset stage `"Qualification"` |
| Proposal | 0.30 | |
| Negotiation | 0.60 | |
| Discovery (and any unconfigured stage) | 0.00 | Included in `open_value`, excluded from `weighted_value` |

- `open_value` = Σ `value_usd` of open deals in the region.
- `weighted_value` = Σ (`value_usd × stage probability`).
- `coverage_ratio` = `weighted_value / quota`. Default quota is **500,000 USD per region** *(configurable assumption)*; callers may pass `quota_by_region`.
- `flag` = `"below 3x"` when `coverage_ratio < 3`, otherwise `"ok"` (3× threshold is a **configurable assumption**).

Custom `stage_probs` and `quota_by_region` dictionaries override the defaults.

## 4. Territory rules (`agent/territory.py`)

`region_summary()` computes, per region:

| Metric | Definition |
| --- | --- |
| `win_rate` | Won ÷ closed (`won + lost`) deals attributed to the region's accounts |
| `avg_cycle_days` | Mean `cycle_days` of closed deals in the region |
| `partner_count` | Partners whose `region` matches |
| `coverage` | Share of accounts in the region assigned to a non-blocked partner |

Rules are applied in priority order — **fix first, then invest, otherwise maintain**. All thresholds are **configurable assumptions**:

| Priority | Recommendation | Rule (configurable assumption) |
| --- | --- | --- |
| 1 | `fix` | `win_rate < 0.45` **OR** `avg_cycle_days > 40` **OR** `coverage < 0.60` |
| 2 | `invest` | `win_rate ≥ 0.48` **AND** `avg_cycle_days ≤ 38` **AND** `coverage ≥ 0.65` **AND** `partner_count ≥ 8` |
| 3 | `maintain` | All other cases |

## 5. Deal structuring (`agent/structuring.py`)

`propose_deal()` is deterministic and advisory; all mappings are **configurable assumptions**.

| Element | Formula / mapping (configurable assumption) |
| --- | --- |
| Deal value | From `annual_revenue_band`: `<1M → $20,000`, `1M-10M → $45,000`, `10M-100M → $120,000`, `100M-1B → $300,000`, `>1B → $600,000` — spans ~$20k–$600k with two bands below $50k, one between $50k–$250k and two above $250k (matching the policy approval tiers) |
| Discount | `min(15%, ((account_score + partner_score) / 2) × 15%)`; 50/50 score average and 15% cap are **configurable assumptions**. Discounts above `max_discount_auto_pct` (10%) escalate to human approval. |
| Partner revenue share | Tier level `1 → 10%`, `2 → 15%`, `3 → 20%`, `4 → 25%`; named tiers map `bronze=1`, `silver=2`, `gold=3`, `platinum=4`, capped by policy `max_partner_share_pct` (30%) |
| Milestones | 2–4 phases (count **configurable assumption**), seeded deterministically from `account_id:partner_id`, integer percentages summing to exactly 100 |

Refusal: if the partner is `blocked`, `propose_deal()` raises a `ValueError` naming the block reason. Every returned `DealIntent` carries a rationale explaining each number — with a single summary line for the milestone split — and a `score_snapshot`.

## 6. Narrative and explainability (`agent/llm.py`, `agent/brief.py`)

`generate(prompt)` calls an OpenAI-compatible chat completions endpoint when `LLM_API_BASE`, `LLM_API_KEY` and `LLM_MODEL` are set; otherwise — or on any request failure — it returns a deterministic template string. `build_executive_brief()` always renders the computed partner, forecast and territory numbers in Markdown tables, regardless of the narrative source. The LLM has no authority to sign, approve, or change policy outcomes (see `docs/02-architecture.md`).
