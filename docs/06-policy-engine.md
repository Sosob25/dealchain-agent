# DealChain Agent — Policy Engine & Approvals

**Companion to `docs/05-agent-logic.md`, `agent/policy.py`, `agent/approvals.py` and `agent/audit.py` · v1 testnet prototype · Status: design proposal**

All logic runs on **synthetic data only**. **Every threshold, cap, tier boundary and approver mapping below is a configurable assumption** read from `data/policy.json`; none is a calibrated business policy, regulatory standard, or claim of production readiness. An organisation would configure its own values. The advisory `DealIntent.rationale` text is **never** used in any decision — prompt-like text in a rationale cannot relax a rule.

---

## 1. Rules (`agent/policy.py`)

`evaluate(intent, region)` returns a `PolicyDecision` containing a `CheckResult` per rule (`rule`, `passed`, `severity: info|review|block`, `detail`), a `violations` list, the final `status` and `required_approver`, and `policy_version` (sha256 of `data/policy.json` contents).

| Rule | `policy.json` source | Condition | Severity on failure | Approver demanded |
| --- | --- | --- | --- | --- |
| `partner_kyc` | `kyc_status_rules` | `verified → auto`; `pending → compliance`; `failed → block` (unknown status blocks) | `review` (pending), `block` (failed) | `compliance` (pending) |
| `region_allowed` | `blocked_regions` | Region must not be in `blocked_regions` (placeholder codes, not a real sanctions list) | `block` | — |
| `discount` | `max_discount_auto_pct`, `max_discount_with_approval_pct` | `≤ 10%` auto; `10–15%` review; `> 15%` block *(example values)* | `review` / `block` | `regional_head` (10–15%) |
| `partner_share` | `max_partner_share_pct` | `partner_share_pct ≤ 30%` *(example value)* | `block` | — |
| `milestones` | `min_milestones`, `max_milestones`, `milestone_total_pct` | Milestone count 2–4 and percentages sum to exactly 100 *(example values)* | `block` | — |
| `deal_value_tier` | `approval_tiers` | Auto under $50k; `regional_head` from $50k to $250k inclusive; `vp` above $250k *(example values)* | `review` for non-auto tiers; `block` if no tier matches | tier's `approver` |
| `partner_concentration` | `max_partner_concentration_pct` | Partner's share of total open pipeline value `≤ 35%` *(example value)*, else VP review | `review` | `vp` |
| `combined_score` | `min_combined_score` | Average of account and partner scores `≥ 40` *(example value)*, else regional-head review | `review` | `regional_head` |

**Decision aggregation:**
- Any `block` check → `status = "rejected"`.
- Otherwise, if any `review` check demands an approver → `status = "needs_approval"`.
- Otherwise → `status = "auto_approved"` with `required_approver = "none"`.

The resulting `required_approver` is the **highest** level demanded by any review check, regardless of how many reviews fired. A block makes the status `rejected` while still reporting the highest demanded approver.

## 2. Approver hierarchy

`none < compliance < regional_head < vp`

An approver's role must **meet or exceed** `required_approver` to decide an item:

| Role | Rank | Typical authority (configurable assumption) |
| --- | ---: | --- |
| `none` | 0 | Auto-approved items only |
| `compliance` | 1 | Pending-KYC review |
| `regional_head` | 2 | Mid-tier deal values, 10–15% discount, low combined score |
| `vp` | 3 | Above-$250k deals, partner concentration over 35%, or highest of multiple reviews |

`get /approvals/pending?role=...` lists only pending items whose `required_approver` rank is at or below the caller's role rank; unknown roles return HTTP 400.

## 3. Segregation of duties and one-decision rule (`agent/approvals.py`)

Approval items live in `data/approvals.sqlite` (git-ignored) with columns: `id`, `deal_json`, `decision_json`, `status` (`pending`, `approved`, `rejected`), `proposed_by`, `required_approver`, `approver`, `approver_role`, `comment`, `created_at`, `decided_at`.

`submit(intent, decision, proposed_by)` queues an item when `decision.status == "needs_approval"`. `approve(id, approver, role, comment)` and `reject(id, approver, role, comment)` enforce:

1. **Segregation of duties:** `approver != proposed_by` (after trimming). The proposer cannot approve or reject their own submission — otherwise `SelfApprovalError` (HTTP 403).
2. **Role seniority:** `ROLE_RANK[role] >= ROLE_RANK[required_approver]` — otherwise `InsufficientRoleError` (HTTP 403).
3. **Idempotent decision:** only `pending` items may be decided; re-deciding an `approved` or `rejected` item raises `AlreadyDecidedError` (HTTP 409).
4. **Valid identity and role:** empty names or unknown roles raise `ApprovalError` / `InvalidRoleError` (HTTP 400); missing ids raise `ApprovalNotFoundError` (HTTP 404).

Deciding records the reviewer's identity, role, comment and UTC `decided_at`.

## 4. Decision hash (`agent/audit.py`)

`build_decision_record(intent, decision, approval=None)` assembles an audit dict with `deal_intent`, `score_snapshot`, `policy_decision`, `policy_version`, `approver` info and a UTC `timestamp` alongside the content.

- `canonical_json(record)` serialises with `sort_keys=True` and compact separators `(',', ':')`, so key insertion order cannot change the bytes.
- `record_hash(record)` computes SHA-256 over that canonical JSON **excluding the top-level `timestamp`** and returns `"0x"` + 64 lowercase hex characters (a 32-byte digest).
- Because the timestamp is excluded, the **same decision content always produces the same hash across runs**, while a UTC timestamp still records when the decision was made.
- Any single field change (deal value, discount, milestone percentage, score snapshot, policy decision, `policy_version`, approver comment, etc.) changes the hash; changing only the timestamp does not.

API responses from `POST /deals/propose` include `intent`, `decision` and `record_hash`; policy rejections return HTTP 422 with those fields plus `message` and `violations`, and blocked partners return HTTP 403 with the block reason.

---

*Prototype only: no real KYC/sanctions checks, no real funds, no cryptographic signing or on-chain settlement.*
