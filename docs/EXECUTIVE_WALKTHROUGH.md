# DealChain — Executive Demo & Interview Kit

**For Global VP Sales, senior business development, partnerships, revenue operations, and cross-functional VP interviewers (Finance, Legal/Compliance, Product).**

Companion to the root [`README.md`](../README.md), which holds the full architecture diagram, deployment table, limitations, and roadmap.

> **Non-negotiable framing — say this out loud, never improvise around it.**
> DealChain is a **testnet prototype, not production-ready**. It runs on **synthetic data** and **valueless test MockUSDC** on Ethereum Sepolia (chain ID `11155111`). Contracts are **unaudited** and **non-upgradeable**, records have **no established legal enforceability**, and the agent is **strictly advisory**. Every KPI baseline and target in `docs/01-business-brief.md` and in this kit is an **illustrative assumption — not a measured result**. Never present `--dry-run` hashes as on-chain transactions, and never present the live run's **96-second block-timestamp span** as real deal approval or delivery speed.

---

## 1. Two-minute presenter checklist (do this before the meeting)

1. **Open two terminals** at the repository root with the virtual environment activated (`python -m pip install -r requirements.txt` already done).
   - **Terminal A (main demo):** offline run and `verify_decision.py`.
   - **Terminal B (optional human-approval contrast):** pre-run `python scripts/run_full_demo.py --dry-run` (without `--auto-only`) so the `A0284/P035` `needs_approval` output is already on screen if a VP asks "what if a human *does* need to approve?"
2. **Redirect local JSON writes to a temp folder** so you never add files to the repository's `data/decisions/` during a demo (PowerShell; bash equivalent below):
   ```powershell
   $env:DECISIONS_STORE_DIR = Join-Path $env:TEMP "dealchain-interview"
   $env:PYTHONIOENCODING = "utf-8"
   ```
   ```bash
   export DECISIONS_STORE_DIR="${TMPDIR:-/tmp}/dealchain-interview"
   export PYTHONIOENCODING="utf-8"
   ```
   Unset afterwards if desired (`Remove-Item Env:\DECISIONS_STORE_DIR` in PowerShell).
3. **Never display `.env` on a shared screen.** Never run `cat .env` / `Get-Content .env`. `verify_decision.py` needs **only `SEPOLIA_RPC_URL`** (read-only; no private key required) and loads `.env` itself. Live `run_full_demo.py` uses `AGENT_PRIVATE_KEY` — keep that window private from screen-sharing popups/notifications.
4. **Pre-open these browser tabs** so network latency never eats your demo clock. Every link below was verified on Sepolia (`eth_getTransactionReceipt.status == 0x1`, i.e. `Success`, and decoded calldata matched deal `A0015/P012`):

   | Tab | What to show | Link |
   | --- | --- | --- |
   | T1 — `recordDecision` | Anchored `recordHash`, `status = AutoApproved`, `policyVersion`, IPFS `uri` | [tx 0xab3efe97…6522](https://sepolia.etherscan.io/tx/0xab3efe97ab51120e4e2be47956cf60cf061fd1b6618a8e7b749785bd3f016522) |
   | T2 — `createDeal` | Escrow creation gated by `isApproved`, `splitBps [2500,7500]`, `milestoneBps [3600,3100,3300]` | [tx 0x7a547193…558b](https://sepolia.etherscan.io/tx/0x7a547193860814af435ec51b3232eb9dfe6204739a4fef13c4151ba19c6c558b) |
   | T3 — `fund` | `20,000 mUSDC` funded into `DealEscrow` | [tx 0x47543b4e…a713](https://sepolia.etherscan.io/tx/0x47543b4eb7dab477b22e83c3e9118e3e3593673e6ff668e93a0000cd5638a713) |
   | T4 — `confirmMilestone` | Milestone `0` release (`7,200 mUSDC`) into `RevenueShare` (check **Internal Transactions** / token transfers on Etherscan) | [tx 0xd3a4f9b7…cfa5](https://sepolia.etherscan.io/tx/0xd3a4f9b72b004d98a9bd5c2b91a89c5d5d436e84c4ff38693d2045c4c735cfa5) |

   Remaining two `A0015/P012` transactions (for Q&A or completeness — mention them if a VP asks where the tokens came from):
   - `MockUSDC.mint` (`20,000 mUSDC` test faucet to payer): [`0x6ea1a108…325c`](https://sepolia.etherscan.io/tx/0x6ea1a1080f1e9aebaa804e261294252b7b77298d41b487a3640cfea7a76d325c) (block `12443169`, `13:32:00 UTC`)
   - `MockUSDC.approve` (`DealEscrow` allowed to spend `20,000 mUSDC`): [`0x6814205a…67cf`](https://sepolia.etherscan.io/tx/0x6814205ac8699ddc23f2569369c083e1332f6953aa973eea6cc0e13a010767cf) (block `12443171`, `13:32:24 UTC`)
   - Contracts: `DecisionLog` [`0xB4F7c6E2…051b4`](https://sepolia.etherscan.io/address/0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4), `DealEscrow` [`0x09395f26…4731`](https://sepolia.etherscan.io/address/0x09395f26fF09A3042512F0Ee81a82E8C48CA4731), `RevenueShare` [`0x2fb1986F…607`](https://sepolia.etherscan.io/address/0x2fb1986F4CC6Ee6aD7B440390E42e7b6583BA607), `MockUSDC` [`0x9dec0957…6046`](https://sepolia.etherscan.io/address/0x9dec0957e7a05cC40087aB8937840cD56C1d6046). These are the deployed v1 contracts; the matching source is tagged `v1-sepolia-deployed` in this repo. The current `RevenueShare.sol` in `main` is an updated version that is not yet deployed.

5. **Do not run a live `--auto-only` transaction during a 5-minute presentation.** `python scripts/run_full_demo.py --auto-only` broadcasts real Sepolia transactions (takes minutes to confirm; needs `RECORDER_ROLE`, active `AgentRegistry` signer, `DEAL_MANAGER_ROLE` and `CONFIRMER_ROLE` on `DealEscrow`, `ESCROW_ROLE` for `DealEscrow` on `RevenueShare`, and Sepolia ETH; pins JSON to **public IPFS** if `PINATA_JWT` is set). A non-`--auto-only` live run picks `A0284/P035` (`needs_approval`, `vp`) and requires a **separate approver wallet**: `APPROVER_PRIVATE_KEY` (required — **no `AGENT_PRIVATE_KEY` fallback**), proposer address != approver address, `hasRole(APPROVER_ROLE)` true on that approver wallet, and configured approver wallet rank >= `vp` (`3`) read from `data/approver_ranks.json` (written by `chain/scripts/grant-approver-role.ts` with `APPROVER_ADDRESS`) or `APPROVER_ROLE_RANK` — all preflighted before `recordDecision` broadcasts (and on `--resume` only while `recordApproval` is not yet on-chain). Rehearse live separately if you want to show a fresh run; for the meeting, use `--dry-run` + pre-confirmed Sepolia links.

### Numbers to memorize (60-second cheat card)

| Item | Exact verified value |
| --- | --- |
| Live run pair & date | `A0015` (EMEA, `<1M` band) + `P012` (Platinum, KYC `verified`), run **30 Dec 2026** on Sepolia |
| Scores (0–100) | Account `50.80`, partner `83.02`, combined **`66.91`** (50/50) |
| Commercial terms | `value_usd` = **`$20,000`** (band-mapped) → escrow `totalAmount` = **`20,000 mUSDC`**; `discount_pct` = **`10.0%`** (advisory, policy-checked — escrow is **not** reduced by discount); `partner_share_pct` = **`25%`** (`splitBps [2500, 7500]`) |
| Milestones | 3 milestones `[3600, 3100, 3300]` bps = `36/31/33%` = `7,200 / 6,200 / 6,600 mUSDC` |
| Policy result | **`auto_approved`**, all **8** checks passed, `requiredApprover = 0` (`none`), `policyVersion` = `sha256(policy.json)` = `6fe8a06f…87b1` |
| `deal_id` string | `dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00` |
| `bytes32 dealId` | `0x38cd0295bce4033a25c7772b38bc7c8e18906e778ea31714bf6fda363e3a3999` |
| IPFS URI & `recordHash` | `ipfs://QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB` · `recordHash` = `0xadb5f27c3f68e27fd1789fec0295e78384af9bb4c6262ab39db83ae9004e8701` |
| On-chain span & gas | Blocks `12443167`–`12443174`, `13:31:24`–`13:33:00 UTC` (**96 s** block-timestamp span, 6 txs, all `Success`, total gas **`3,695,195`**) |
| Post-run deal state | Escrow funded `20,000 mUSDC`; released milestone 1 only (`7,200 mUSDC`); **`12,800 mUSDC`** of this deal still in `DealEscrow`; `RevenueShare.withdrawable(dealId, ·)` = **`1,800 mUSDC` partner / `5,400 mUSDC` company**; wallet balances `0` because `withdraw()` was never called |
| Why no `recordApproval` / `withdraw` | Deal was `auto_approved` (no `PendingApproval` state to resolve); `RevenueShare` is **pull-payment** and default beneficiary addresses are `keccak(label)[:20]` label hashes with **no private keys held** |

---

## 2. The 5-minute demo script (timed to 5:00)

Total: **300 seconds**. Suggested style: conversational, plain business language first, Solidity terms only when pointing at on-chain proof.

### Segment 1 — `0:00–0:40` (40 s): The business problem and what DealChain changes

**Visual:** Root `README.md` Section 1/2 (or say it directly without slides).

**Say this (talk track):**
> "Partner and channel deals cross Sales, Partnerships, Finance, and Legal. The terms live in emails and CRM notes, discount exceptions stall in sequential approvals, and six months later nobody can prove which policy version justified a deal — while partners dispute revenue-share payouts reconciled from spreadsheets.
>
> DealChain tests one specific thesis: **enforce deterministic policy before anything is approved, commit a tamper-evident hash of the exact decision and policy version on-chain, and only let an approved on-chain decision create an escrow that splits milestone payouts by pre-agreed code.** The pipeline is linear: `data → scoring → structuring → policy → DecisionLog → DealEscrow → RevenueShare`. Notice the LLM is not in the control loop — it is strictly advisory."

### Segment 2 — `0:40–1:40` (60 s): Live offline run — scoring, structuring, 8 policy checks

**Do in Terminal A** (already configured with temp `DECISIONS_STORE_DIR` from Section 1; takes a few seconds, zero network calls, zero gas):

```powershell
python scripts/run_full_demo.py --dry-run --auto-only
```

Use scrollback to stop at three places (or run with `--pause` and press Enter to reveal each section):

1. **Stop at Section 1 (scoring & selection) — ~20 s. Point and say:**
   - "`--auto-only` pre-filters candidates to the auto-approval value and discount caps and picks **`A0015`/`P012`**."
   - Point to account score `50.80` (strategic fit, intent, existing partner coverage, deal-size potential) + partner score `83.02` (win rate, cycle speed, closed-won revenue, tier, KYC) → combined **`66.91`**.
2. **Stop at Section 2 (structuring) — ~15 s. Point and say:**
   - "Deal value `$20,000` comes from an illustrative revenue-band map. Discount `10%` and Platinum partner share `25%` are proposed, with three milestones — `36 / 31 / 33%` summing to exactly 100%. Notice the plain-English rationale — that is **explanation only**, never an input to policy."
3. **Stop at Section 3 (policy) — ~25 s. Point and say:**
   - "Here are **8 deterministic rules** from `data/policy.json`: partner KYC, region, discount cap (`10%` auto / `15%` absolute block), partner share (`≤30%`), milestone structure, deal-value approval tier, partner concentration (`35%` review trigger), and combined score (`40` review threshold). All eight pass → **`auto_approved`**. Its `sha256` policy version is `6fe8a06f…87b1` — that exact policy fingerprint gets committed on-chain."

**Optional 10-second bridge (if scrolling fast, or skip verbally):** Sections 4–6 run the same canonical JSON, `keccak256` hash check, and milestone math against **simulated** in-memory chain state. Point at the script's own printed line:
> `No on-chain transaction existed in dry-run; run without --dry-run to anchor on Sepolia.`
- **Presenter note:** Dry-run `--auto-only` produces the same scores, terms, and policy result as the real `A0015/P012` run because those functions are deterministic — but `deal_id` embeds a fresh timestamp, so `deal_id`, `recordHash`, and all `simulated (dry-run)` transaction hashes in `--dry-run` are **new and not on-chain**. Never click dry-run Etherscan links expecting them to resolve.

### Segment 3 — `1:40–2:20` (40 s): Human-in-the-loop authority and non-overrideable guardrails

**Say this (and optionally flash Terminal B's pre-run `python scripts/run_full_demo.py --dry-run` output):**
> "What if a deal is *not* auto-approvable? On our dataset without `--auto-only`, the top-scored non-rejected pair is **`A0284`/`P035`**: combined score `92.53`, value `$600,000`, discount `13.9%`. Two review rules fire: `13.9%` discount exceeds the `10%` auto cap (needs `regional_head`), and `$600,000` exceeds `$250k` (needs `vp`). Highest demanded tier wins → `vp` (`approver` rank `3`). The decision is recorded as `PendingApproval` and **`isApproved` is false — `DealEscrow.createDeal` reverts `DecisionNotApproved` until `recordApproval` resolves it.**"

**Three crisp guardrail facts to land:**
- **On-chain approval power is role-gated, not prompt-gated:** `recordApproval` requires `APPROVER_ROLE` on `msg.sender`, rejects `approverRole < requiredApprover` (`ApproverRoleTooLow`), and can only move a `PendingApproval` record once (to `Approved` or `Rejected`).
- **Some rules are hard blocks no VP can waive on-chain:** discount `>15%`, KYC `failed`, a blocked region string, or partner share `>30%` produce `status = rejected` → pipeline stops, nothing is anchored for execution, and escrow cannot be created.
- **Demo vs. real human identity (be upfront if asked, or state briefly):** on-chain `DecisionLog.recordApproval` checks `APPROVER_ROLE` on `msg.sender`, `approver != address(0)`, `approvalHash != 0`, and `requiredApprover <= approverRole <= MAX_APPROVER_ROLE (3)` — but `DecisionLog` has **no on-chain per-wallet rank registry/setter**, does **not** store `recorder` or enforce `approver != recorder`, and stores a caller-supplied `approver` address parameter (not required to equal `msg.sender`). `run_full_demo.py` adds **off-chain demo preflight** guardrails for live `needs_approval`: it requires `APPROVER_PRIVATE_KEY` (no `AGENT_PRIVATE_KEY` fallback), enforces **proposer and approver must be different addresses** before broadcasting, checks `hasRole(APPROVER_ROLE)` on that wallet, checks configured wallet rank (`data/approver_ranks.json` from `grant-approver-role.ts` or `APPROVER_ROLE_RANK` override) >= required approver tier, and passes that wallet as `approver_address` plus the uint8 `approverRole` argument (the `demo-vp-approver` style label goes inside `approvalHash`). On `--resume` those approver preflights run only if `recordApproval` is still needed on-chain. Separately, the API approval queue (`agent/approvals.py`, SQLite `data/approvals.sqlite`) enforces segregation of duties (`approver != proposed_by`) and role rank off-chain — and remains a separate reconciliation boundary from chain state. Together this proves contract mechanics plus demo-script preflight guardrails, **not** enterprise IAM.

### Segment 4 — `2:20–3:30` (70 s): Real Sepolia proof — live verification and tamper test

**First 35 s — live verification (if `SEPOLIA_RPC_URL` is set and responding):**

```powershell
python scripts/verify_decision.py "dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00"
```

Expected (verified 30 Dec 2026, re-confirmed 31 Dec 2026; exit code `0`):
- `recordHash (on-chain)` = `0xadb5f27c…04e8701`
- `recordHash (recomputed)` = `0xadb5f27c…04e8701`
- `status` = `AutoApproved (0)`, `hash match` = `yes`, **`RESULT` = `PASS`**
- `source` = **`local cache`** on this machine

**Next 20 s — tamper proof:**

```powershell
python scripts/verify_decision.py "dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00" --tamper
```

Expected (exit code `1`):
- `tamper mode` = `ON (modified 'policy_version' in memory)` (nothing written to disk)
- Recomputed hash changes to `0xa2265746…fb0dc` ≠ on-chain `0xadb5f27c…04e8701` → `policy_version match` = `no`, `hash match` = `no`, **`RESULT` = `FAIL`** (the tamper now fails both `policy_version match` and `hash match`)

**Last 15 s — say this (and click Tab T1 if not already open):**
> "This deal is real on Sepolia. On 30 December, `recordDecision` confirmed in block `12443167` — here is the Etherscan receipt. It stored the hash, `AutoApproved` status, policy version hash, and IPFS URI.
>
> Two honest notes on what you just saw: first, `source = local cache` means the JSON came from this machine's cache, though its hash was checked against the live chain; a machine without the cache must fetch from public IPFS gateways — and I saw SSL errors on my machine when fetching from public IPFS gateways; the cause has not been isolated, and independent retrieval from a second network is not yet confirmed. Second, the verifier now checks three things off-chain — hash match, on-chain status consistent with the pinned JSON, and `policy_version` match — and returns `FAIL` if any one disagrees. The `DecisionLog` contract itself still does **not** re-run policy and still trusts the recorder's `status`, `requiredApprover`, and `policyVersion` arguments, so a compromised recorder key could still anchor a misleading record."

### Segment 5 — `3:30–4:25` (55 s): Escrow gating, milestone release, and pull payouts

**Visual:** Switch to browser Tabs T2 (`createDeal`), T3 (`fund`), and T4 (`confirmMilestone`).

**Say and point (~15 s per stop):**
1. **T2 — `createDeal` (block `12443170`, `13:32:12 UTC`):**
   > "`DealEscrow` is deployed with a hard-coded reference to `DecisionLog`. It asks `DecisionLog.isApproved(dealId)` on-chain before creating any escrow — Python cannot bypass that. Here `totalAmount` is `20,000 mUSDC`, `milestoneBps` `[3600,3100,3300]` and `splitBps` `[2500,7500]` are fixed for the life of this deal ID. Once `RevenueShare` configures that split, `configureSplit` cannot be called a second time (`SplitAlreadyConfigured`)."
2. **T3 — `fund` (block `12443172`, `13:32:36 UTC`):**
   > "The payer funds the full `20,000 mUSDC` — only the designated `payer` address can call `fund`, once. (Tokens are test MockUSDC — minted from a public faucet in tx `0x6ea1a108…325c` — so zero real money is at risk.)"
3. **T4 — `confirmMilestone` (block `12443174`, `13:33:00 UTC`):**
   > "One call releases milestone index `0` in order and moves **`7,200 mUSDC` in the same atomic transaction** from `DealEscrow` to `RevenueShare` — open **Internal Transactions** on Etherscan to see it. `RevenueShare` credits the fixed `25/75` split: **`1,800 mUSDC` to the partner credit** and **`5,400 mUSDC` to the company credit**, verifiable per-deal via `RevenueShare.withdrawable(dealId, beneficiary)` on-chain. The other **`12,800 mUSDC`** of this deal remains locked in `DealEscrow` for milestones 2 and 3."

**Say the pull-payment caveat clearly (~10 s, do not skip):**
> "Two crucial caveats. First, `RevenueShare` uses **pull payments**: credits are updated instantly, but tokens reach a wallet only when that beneficiary calls `withdraw()`. **`withdraw()` was never called here** — both beneficiary wallets still hold `0` mUSDC from this deal. Second, the default demo beneficiary addresses are deterministic hashes of text labels with **no private keys** — so with default settings, those credits can never actually be withdrawn. Real payouts require passing real partner/treasury wallets via `--partner-address` and `--company-address`, and `withdraw()` sweeps that wallet's accumulated balance across all deals, not one deal at a time."

### Segment 6 — `4:25–5:00` (35 s): Business value framing and the gated ask

**Say this close (verbatim-ready):**
> "To be clear on ROI: the 96 seconds between our first and last block proves scripted execution on pre-staged data — it says **nothing** about customer delivery or sales cycle length. Our business hypothesis is captured in three illustrative targets we want to test against your real baselines: policy-gated approval cycle time from 12 business days down to ≤4, commission dispute rate from 8% to ≤2%, and milestone-acceptance-to-payout time from 45 days down to ≤2. None of those targets is measured yet.
>
> Today's prototype is synthetic data, valueless MockUSDC, an advisory agent, local-cache verification on this machine, unaudited non-upgradeable contracts, and no legal enforceability. What I am asking for is **not production sign-off** — it is sponsorship for a gated Phase 1/2 testnet pilot with separate human/partner wallets, real `withdraw()` execution, independent contract audit scoping, and a measured baseline study from historical deal-desk and AP data before anyone talks about real USDC."

---

### Fallback playbook — never improvise under failure

| Failure during demo | What to do immediately | What to say |
| --- | --- | --- |
| `verify_decision.py` times out or RPC returns HTTP 429 (`Too Many Requests`) | Do not retry in a tight loop. Switch straight to pre-opened Etherscan Tabs T1–T4 (already loaded or loaded from browser cache). | "Our RPC provider is rate-limiting burst calls right now — here are the confirmed Sepolia receipts directly on Etherscan." |
| `verify_decision.py` returns `RESULT FAIL` with `fetch error` / `source = none` | Expected on a **fresh clone without `data/decisions/`** if public IPFS gateways are unreachable. I saw SSL errors on my machine when fetching from public IPFS gateways; the cause has not been isolated, and independent retrieval from a second network is not yet confirmed. Do **not** set `verify=False` or disable TLS. If you have `data/decisions/QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB.json`, restore it via git-ignored local cache backup before the meeting so local-cache verification works; otherwise show Tab T1 and explain. | "The on-chain hash is readable on Etherscan; fetching the off-chain JSON from public IPFS gateways failed with SSL errors on my machine (cause not isolated; independent retrieval from a second network not yet confirmed). The verification tool correctly reports FAIL rather than weakening certificate checks." |
| `verify_decision.py` says `DecisionNotFound` | You passed a dry-run `deal_id` (fresh timestamp) instead of the exact live-run string `dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00` or `0x38cd0295bce4033a25c7772b38bc7c8e18906e778ea31714bf6fda363e3a3999`. | Re-run with the exact string above — dry-run `deal_id`s were never written to `DecisionLog`. |
| `python` not found or wrong venv | Use full interpreter path `.venv\Scripts\python.exe` (Windows) or `.venv/bin/python` (POSIX) — e.g. `.venv\Scripts\python.exe scripts\verify_decision.py "..."`. | (Silent fix; no need to narrate.) |
| Terminal garbles characters | `$env:PYTHONIOENCODING = "utf-8"` in PowerShell; `verify_decision.py` uses a pure-ASCII table by design. | (Silent fix.) |
| A VP asks "can you run a real transaction right now?" | Only do so if you **pre-verified** all roles, Sepolia ETH balance, and public-IPFS consent beforehand. Default choice: run `python scripts/run_full_demo.py --auto-only` **after** the meeting and share the fresh links — and state beforehand it spends testnet ETH and, with `PINATA_JWT` set, publishes the decision JSON (account/partner IDs, values, discount, share, rationale) to **public IPFS**. | "I can run it right after we wrap so block confirmations don't eat our Q&A time — and since public pinning exposes deal metadata on IPFS, I want to run it deliberately rather than on the fly." |

---

## 3. Ten likely VP-level questions — concise answers

Each answer leads with the direct business response, gives the verified mechanics, and ends with the honest caveat a VP should repeat internally.

### Q1. ROI — "What is the return on investment, and when does this pay back?"

**Short answer:** We do not have a measured ROI yet — anyone quoting you one from this prototype is extrapolating from **illustrative assumptions**, not pilot results. The economic case rests on four levers worth measuring on your own deal-desk data:
- **Margin leakage avoided:** deterministic pre-trade caps (`10%` auto discount, `15%` hard block, `30%` partner-share cap) and value-tier escalations. If tighter exception discipline saves even a fraction of a point of average discount on channel revenue, that dwarfs transaction gas costs — but only if sales volume doesn't drop in response (guard against revenue-pushback).
- **Cycle-time & working-capital value:** illustrative approval cycle reduction `12 → ≤4` business days and payout-settlement reduction `45 → ≤2` days *after* acceptance. Faster quote-to-cash can improve close rates and reduce partner churn — needs CRM conversion data to quantify.
- **Dispute and reconciliation cost:** illustrative dispute rate `8% → ≤2%` and reconciliation effort `40 → ≤8 h/month` — translates directly into Deal Desk / Finance FTE hours redeployed.
- **Cost side to budget honestly:** off-chain Python compute is negligible, but on-chain gas is not zero outside testnet (the 6-tx `A0015/P012` path consumed **`3,695,195` gas**; at an *illustrative* `10 gwei` and `$3,000/ETH`, that's ~`0.037 ETH` ≈ **`$111`** on L1-style pricing, vs ~**$1.11** at `0.1 gwei` L2-style pricing — gas price and ETH price are market variables, not guarantees). Larger costs are one-time: independent smart-contract audits, security remediation, privacy architecture, Legal/Tax/Finance review, ERP/CRM integration, and partner onboarding support.

**The right next step:** a 4–6 week **measured baseline study** on historical CRM/AP records, then a controlled pilot cohort compared against a matched control group. Also note: putting funds on-chain is optional for ROI — hash-only audit anchoring with settlement left on existing bank rails captures compliance/reconciliation value at a fraction of the operational and regulatory cost.

### Q2. Partner trust — "Why would an external partner trust this more than our existing process?"

**Short answer:** Because a partner can verify terms and credited balances on a public chain without taking our word — **provided we fix who confirms milestones and who controls the wallet.** That caveat is where real partner trust lives.

What code genuinely gives a partner today:
- **Pre-committed, immutable split math:** `splitBps` (`2500/7500` here) and milestone percentages (`3600/3100/3300`) are written once at `createDeal` and `RevenueShare.configureSplit` rejects any second configuration for that `dealId` (`SplitAlreadyConfigured`). Once milestone funds reach `RevenueShare`, they are credited by `bps` arithmetic in code — not by our AP clerk's spreadsheet.
- **Tamper-evident approval reference:** the partner can independently call `DecisionLog.getDecision` / `verify_decision.py` to check that a deal's exact terms hash was anchored before funding and has not been edited.
- **Self-serve withdrawal and transparent balances:** `RevenueShare.withdraw()` is `nonReentrant` and pulls only to `msg.sender` (`_balances[msg.sender]`); admin cannot redirect an already-credited balance to a different wallet (admin *can* pause withdrawals via `PAUSER_ROLE`, which must be disclosed).

Where a sophisticated partner will push back — have the answer ready:
1. **Single confirmer today:** releases depend on one internal `CONFIRMER_ROLE` wallet. A partner cannot force release, and `DealEscrow.raiseDispute` is restricted to `payer` or `DEAL_MANAGER_ROLE` — **a beneficiary partner cannot raise an on-chain dispute directly**.
2. **No refunds after first release:** once milestone 1 pays out, `cancelDeal` / dispute `cancelAndRefund` revert `CannotRefundAfterRelease` — only unreleased funds can be refunded.
3. **Wallet binding is permanent per `dealId`:** `RevenueShare` has no function to change beneficiary addresses after `configureSplit`. Sending credits to the wrong wallet (or to today's default **keyless** label-hash addresses) locks them permanently; partner wallet rotation mid-deal requires a new deal/contract design, not an edit.
4. **What a pilot must add:** partner-whitelisted payout wallets verified out-of-band before `createDeal`, multi-party milestone attestation (partner countersignature + customer acceptance reference + internal confirmer via multisig), partner-callable `raiseDispute`, and a disclosed dispute-resolution SLA.

### Q3. Compliance & auditability — "Does this satisfy internal audit, approval governance, and regulatory compliance?"

**Short answer:** It produces **strong cryptographic and role-enforcement evidence**, but it is **not** compliance out of the box — treat the chain log as corroborating audit evidence alongside your legal contract system, not as a substitute for Legal, KYC/AML, or e-signature controls.

What holds up well in an audit walkthrough:
- **Versioned policy fingerprint:** `policy_version` = `sha256` of `data/policy.json` is computed in `agent/policy.py` and anchored on `DecisionLog` (`policyVersion` bytes32). Every JSON record embeds all 8 check results with `passed`, `severity`, and plain-English `detail` strings.
- **Write-once on-chain records:** `DecisionLog` has no update or delete functions; `recordDecision` reverts `DecisionAlreadyRecorded` on a duplicate `dealId`, forbids initial `Status.Approved`, and requires `RECORDER_ROLE` plus an active `AgentRegistry` signer.
- **On-chain approval hierarchy & one-shot resolution:** `recordApproval` enforces `APPROVER_ROLE`, rank `none (0) < compliance (1) < regional_head (2) < vp (3)`, `approvalHash != 0`, and transitions `PendingApproval` to `Approved` or `Rejected` exactly once. `DealEscrow` trusts `isApproved` on-chain.

The four audit gaps you must disclose proactively:
1. **Policy is not re-executed on-chain (contract trusts recorder arguments):** the verifier (`verify_decision.py` and `run_full_demo.py` Section 5) now checks three things off-chain — hash match, on-chain status consistent with the pinned JSON, and `policy_version` match — and returns `FAIL` if any one disagrees (the `--tamper` demo now fails both `policy_version match` and `hash match`). But the `DecisionLog` contract itself still does **not** re-run policy and still trusts the recorder's `status`, `requiredApprover`, and `policyVersion` arguments; those fields are **not inside `recordHash`**. A compromised recorder key could therefore still anchor a misleading record whose on-chain `status`/`policyVersion` are self-consistent but do not reflect an honestly evaluated policy outcome. On-chain enforcement of policy/argument consistency remains a concrete Phase 1 hardening item.
2. **Segregation of duties differs by layer:** SQLite API queue enforces `approver != proposed_by` and role checks — but only off-chain in local SQLite, where `proposed_by`/`approver` are free-text strings (no SSO/OIDC binding). On-chain `recordApproval` checks `APPROVER_ROLE` on `msg.sender` and stores a caller-supplied `approver` address parameter (not required to equal `msg.sender`) plus a caller-supplied `approverRole` uint8 (bounded only by `MAX_APPROVER_ROLE` and `requiredApprover`, with no per-wallet rank mapping on-chain); `chain_client` substitutes the signer wallet when given a human label and puts the label inside `approvalHash`, which the contract stores without deriving or validating. `run_full_demo.py` passes `approver_address` = `APPROVER_PRIVATE_KEY` signer wallet and preflights distinct proposer/approver addresses and wallet rank config off-chain, but those preflights are enforced by the script, not by `DecisionLog`.
3. **Off-chain state can get ahead of chain state in the API:** with `CHAIN_ENABLED=true`, `api/main.py` `_decide` commits the SQLite decision **before** broadcasting `recordApproval`; if the chain call fails, it raises HTTP 502 while local state is already changed (and if an item was queued with `CHAIN_ENABLED=false` and later approved with `CHAIN_ENABLED=true`, it anchors `recordDecision` and `recordApproval` sequentially in separate transactions). Manual reconciliation is needed today.
4. **Legal & regulatory substance is absent:** placeholder blocked regions (`XX-RESTRICTED`, `YY-EMBARGOED`), CSV `kyc_status`, no wallet KYC/sanctions screening, no tax withholding, no ESIGN/eIDAS qualified-signature linkage, and (if `PINATA_JWT` is used) **public IPFS disclosure** of deal terms.

### Q4. Why blockchain — "Couldn't a normal database with an append-only audit log do 90% of this more cheaply?"

**Short answer:** **For one company on its own internal deals — yes.** Say that plainly; VPs trust advisors who don't oversell blockchain. Workflow routing, policy checks, RBAC, segregation of duties, and audit logs are database problems. The blockchain component only earns its overhead when three things are true at once:
1. **Multiple independent organizations need a shared source of truth they don't co-administer** — vendor, partner, distributor, or auditor can all read the same `isApproved` state, split bps, and credit balances without trusting one party's database admin.
2. **Cross-application atomic enforcement matters:** `DealEscrow.createDeal` checks `DecisionLog.isApproved(dealId)` **on-chain in the same transaction state machine** — a webhook between two databases can be delayed, replayed, or fail mid-flight, whereas an on-chain revert is atomic and all-or-nothing (though *across multiple sequential txs* like `recordDecision` → `createDeal` → `fund`, each step is separate on-chain and non-atomic with off-chain systems).
3. **Non-repudiation against the platform operator matters:** with a vendor-run database, the vendor (or a compromised admin with SQL access) can alter historical rows and recompute audit logs. On a public chain, `recordHash` and `policyVersion` are committed under consensus — changing them requires a new `dealId` (visible) and cannot rewrite confirmed history.

**Cost of choosing blockchain (say it unprompted if time allows):** gas fees, public metadata leakage (anyone can link `dealId` → `uri` → IPFS JSON), key custody burden, immutable mistakes (no `UPDATE`), non-upgradeable contracts requiring redeployments, and cross-org wallet operations for business users who just want a payout in their bank account. A **permissioned ledger** — or even **signed, hash-chained audit logs + ERP virtual accounts without on-chain funds custody** — is a legitimate alternative architecture to evaluate at Phase 3/4 gates rather than assuming public-chain settlement wins.

### Q5. Key risks — "Where does this blow up operationally, financially, or reputationally?"

**Short answer:** Five concrete risk areas — each already has a specific footprint in today's code that you can inspect, not just theoretical hand-waving:

| Risk | Concrete exposure in this prototype | Mitigation required before real value |
| --- | --- | --- |
| **1. False attestation / "garbage in, immutable forever"** | On-chain truth proves *what was attested*, not that delivery happened. In `run_full_demo.py`, **one EOA** (`AGENT_PRIVATE_KEY`) is recorder, `DEAL_MANAGER_ROLE`, `CONFIRMER_ROLE`, and `payer` — it creates, funds with faucet tokens, and confirms its own milestone seconds later. `DealEscrow` stores only `milestoneBps`, not acceptance criteria or contract-document hashes. | Segregate recorder/manager/confirmer/payer wallets; multi-party `CONFIRMER_ROLE` (Safe multisig / threshold attestation: partner + customer acceptance ref + internal sign-off); link executed CLM document hash into the record; add an acceptance/dispute window before release. |
| **2. Unaudited contracts & strong admin levers** | Zero external audit; contracts are non-upgradeable (`immutable` constructor addresses, no proxy). `DEFAULT_ADMIN_ROLE` can `resolveDispute(cancelAndRefund=true)`, `cancelDeal` (pre-release), grant/revoke roles, and pause `DealEscrow`; `PAUSER_ROLE` on `RevenueShare` freezes `withdraw()`; `PAUSER_ROLE` on `MockUSDC` freezes all transfers (real USDC also has issuer freeze/blacklist). | Independent audit + invariant/fuzz testing; multisig + timelock on `DEFAULT_ADMIN_ROLE` and `PAUSER_ROLE`; documented incident/pause runbooks; per-deal and aggregate exposure caps; test issuer-token revert handling explicitly. |
| **3. Key compromise & recorder privilege escalation** | Raw EOA keys in `.env` (no KMS/HSM, no rotation workflow). `DecisionLog` trusts `status`/`requiredApprover` from `RECORDER_ROLE`: a leaked recorder key can mark a deal `AutoApproved` on-chain (`isApproved = true`) even with non-compliant JSON behind `recordHash`. | KMS/HSM signing; least-privilege role separation and rapid revocation in `AccessControl` + `AgentRegistry`; contract- or verifier-enforced consistency between JSON policy outcome and on-chain `status` before any funding step. |
| **4. Commercial confidentiality & data privacy leak** | With `PINATA_JWT` set, full canonical JSON — `account_id`, `partner_id`, `value_usd`, `discount_pct`, `partner_share_pct`, score components, rationale — is pinned to **public IPFS**. Its CID sits in public on-chain `uri`, and `dealId` is `keccak("dealchain:A0015:P012:<timestamp>")`, low-entropy and guessable by insiders. All wallet flows and amounts are public on Etherscan. | Never pin raw commercial terms to public IPFS; encrypt off-chain payloads (authenticated gateways or controlled storage) and anchor hashes only; high-entropy random/salted `dealId`s; **zero personal data on immutable ledgers** (GDPR erasure impossibility); evaluate permissioned networks or hash-only off-chain settlement. |
| **5. Misaligned policy model, gaming, and adoption failure** | `structuring.py` sets `discount_pct = round(min(15, combined_score * 15 / 100), 1)` — **higher-scored deals get *larger* discounts**, the opposite of margin-maximizing pricing. Approval tiers trigger on single-deal `value_usd`, so splitting a `$120k` deal into three `$40k` proposals can pull it into the `<$50k` auto tier (subject to discount/share caps still applying). Incentive gaming by reps or channel managers is a real organizational risk. | Calibrate pricing policy with Finance/Deal Desk (price by willingness-to-pay, elasticity, floor margin — not toy score scaling); cumulative-exposure and anti-splitting rules (aggregate customer/partner open exposure over rolling windows); keep human Deal Desk override and audit sampling; position agent output as a recommendation. |

### Q6. Scaling to real USDC — "What has to be true before we run this with real USDC or real money?"

**Short answer:** **Do not point today's contracts at real USDC and turn it on.** Running on testnet MockUSDC proves plumbing mechanics only — MockUSDC and real USDC differ in every way that matters to risk and law. Here is the concrete gap list and gate sequence:

**Why MockUSDC ≠ real USDC technically and legally:**
- `MockUSDC.mint` is **public and unpermissioned** (`mint` has `whenNotPaused` but **no role check**). Real USDC has no public mint, is issued and redeemable under regulated reserve/custody terms, and carries **issuer-level freeze, blacklist, and pause powers**.
- **Issuer controls interact dangerously with escrow and refunds:** our contracts use `SafeERC20` (`safeTransferFrom`/`safeTransfer`). If Circle (or an issuer admin) freezes/blacklists a counterparty or pauses USDC transfers, `fund`, `confirmMilestone` deposits, `cancelDeal` refunds, and `RevenueShare.withdraw()` **revert**. Because contracts are **non-upgradeable** with `immutable` token references, a design flaw discovered under real-USDC behavior requires **redeploying contracts and migrating funds manually** — you cannot patch in place.
- **Non-upgradeability cuts both ways:** it is a *positive* trust feature for partners (logic cannot be silently swapped under them), which is why getting the design audited and invariant-tested *before* deploying for real value is non-negotiable.
- **Regulatory perimeter of smart-contract escrow:** a contract where company-held roles (`DEAL_MANAGER_ROLE`, `CONFIRMER_ROLE`, `DEFAULT_ADMIN_ROLE`) govern third-party funds raises legal questions — custodial activity, money transmission / payment services licensing by jurisdiction, stablecoin reserve/redemption terms, sanctions liability for payout wallet addresses, and cross-border tax withholding on partner commissions. None of that is answered by code. Legal, Compliance, Tax, and Treasury must rule on it **in writing** before real value moves.

**Accounting, tax, and finance gates (often the slowest part, and rightfully so):**
- **Principal vs. agent & revenue recognition (ASC 606 / IFRS 15):** if a partner receives a `25%` revenue share, is that a sales commission/contra-revenue, a cost of revenue, or a share of gross transaction value? How does `discount_pct` (advisory today — escrow funded full `value_usd`) interact with recognized transaction price when invoice amounts and escrow amounts diverge? Controller sign-off is mandatory.
- **VAT/GST and withholding tax:** cross-border partner payouts frequently attract withholding tax obligations and reverse-charge VAT rules. `RevenueShare` splits **gross released bps** with zero tax withholding logic — paying `25%` on-chain does **not** settle tax liabilities and can create statutory non-compliance if treated as full gross settlement without tax remittance.
- **Treasury & digital-asset policy:** wallet custody policy, bank-to-stablecoin on/off-ramps, KYB/KYT on every destination wallet, daily reconciliation to ERP subledgers.

**Pragmatic gate sequence (from the roadmap):**
1. **Phase 1 (testnet, synthetic):** close verifier `status`/`policyVersion` consistency gaps; use externally controlled partner wallets and prove real `withdraw()` end-to-end; prove TLS-verifiable third-party IPFS retrieval without local cache.
2. **Phase 2 (security gate):** independent audit of all four contracts + invariant tests (conservation of funds, no post-release refund paths that lock permanently, token-pause/blacklist behavior); KMS/HSM keys; multisig + timelock `DEFAULT_ADMIN_ROLE`; least-privilege role separation. For real USDC specifically, test partial-clawback/post-release dispute design and beneficiary wallet rotation/reassignment mechanics.
3. **Phase 3 (privacy & identity gate):** remove public-IPFS deal terms; bind roles to IAM/SSO and EIP-712 typed-data human signatures; multi-party milestone attestation with acceptance windows.
4. **Phase 4 (Legal/Compliance/Tax/Controller gate):** jurisdiction-specific regulatory analysis, KYC/AML/sanctions/KYT integration, CLM/CRM/ERP connectors with transactional outbox + reconciliation, DPIA.
5. **Phase 5 (narrow pilot only if the business case still clears hurdle rates):** one jurisdiction, one deal class, low hard caps, `auto_approved` **disabled** for real value, parallel-run with ERP/AP for at least one full close cycle — and seriously consider keeping **money settlement on regulated bank rails** while using a ledger only for tamper-evident approval hashes.

### Q7. Margin discipline — "Will this tighten discount governance, or just automate margin leakage faster?"

**Short answer:** Today the **policy layer** tightens guardrails, while the **structuring model** is a deliberately simple prototype formula that Finance must replace before relying on it for margin.

What policy enforces mechanically (all 8 rules from `data/policy.json`):
- **Discount:** `≤10%` passes (`info`); `10%–15%` triggers `review` demanding `regional_head`; `>15%` is a `block` → **`rejected`**. No approver role exists that can override a `rejected` record into `Approved` on-chain (`recordApproval` only acts on `PendingApproval`).
- **Value tiers (independent of discount):** `<$50,000` → `auto` value tier; `$50,000–$250,000` (inclusive bounds) → `regional_head`; `>$250,000` → `vp`. The system takes the **highest** demanded approver across all review rules (`compliance 1 < regional_head 2 < vp 3`) — so `A0284/P035` demands `regional_head` from its `13.9%` discount **and** `vp` from its `$600,000` value, and lands on `vp`.
- **Partner share & concentration:** partner share `>30%` is a hard `block`; partner share of total open pipeline `>35%` is a `vp` review escalation (computed from `deals.csv` rows with `outcome == "open"`, so a single synthetic snapshot's denominator is not a real-time company exposure ledger).

Where margin leakage can still happen (be candid with a Sales VP):
- **Toy discount formula:** `discount_pct = min(15%, combined_score × 0.15)` rounded to `0.1%` gives *better-scored* (often already eager/high-intent) accounts *higher* discounts — e.g. `A0015/P012` gets `10.0%` (`66.91 × 0.15` rounded to 1 decimal). Real pricing logic should consider margin floors, willingness-to-pay, deal size, competitive pressure, and strategic give-gets — not reward high intent with the biggest discount.
- **Advisory vs. settled value disconnect:** `discount_pct` is stored in `DealIntent` and checked by policy, but `DealEscrow` is funded with `value_usd` gross (`$20,000` escrowed on a deal carrying a `10%` advisory discount). `DealEscrow` has **no parameter for net invoice price** — if a customer is contractually paying `$18,000` net of `10%` discount, funding `$20,000` into escrow over-funds the deal unless the caller explicitly passes the net settlement figure as the amount. The demo funds `value_usd` directly (that behavior must be redesigned with Finance before real invoicing is connected).
- **Splitting & aggregate exposure:** policy checks `intent.value_usd` per proposal and current open-pipeline concentration snapshot; it does **not** check cumulative discounts/rebates to the same end customer across multiple deals in a quarter, multi-year total contract value vs. annual value, or related-entity split deals.
- **Agent cannot be blamed for approval:** in `auto_approved` mode, deals within caps commit on-chain **without a human reading that specific deal**. For real margin protection, Finance should set auto-approval eligibility tightly (or disable it initially) and audit-sample `auto_approved` anchors regularly.

### Q8. Integration & adoption — "How does this plug into Salesforce/Dynamics, CPQ, CLM, and ERP without creating a parallel shadow process?"

**Short answer:** Today it does **not** plug into those systems — and pretending otherwise in front of a Sales VP will lose credibility fast. Here is what exists and what an honest integration path looks like.

What exists today (verified in code):
- **Local Python pipeline** (`agent/scoring.py`, `structuring.py`, `policy.py`) reading CSVs via `agent/data_access.py` and thresholds from `data/policy.json`.
- **FastAPI service** (`api/main.py`, run with `uvicorn api.main:app --reload`, Swagger at `/docs`):
  - `POST /deals/propose` — runs structuring + policy, pins/builds JSON locally, stores a `PendingApproval` or auto-handled item, writes to local audit log; when `CHAIN_ENABLED=true`, also anchors `recordDecision` on Sepolia.
  - `GET /approvals/pending?role=...`, `POST /approvals/{id}/approve`, `POST /approvals/{id}/reject` — backed by **local SQLite** (`data/approvals.sqlite` by default; `APPROVALS_DB_PATH` override) enforcing role rank and self-approval ban. With `CHAIN_ENABLED=true`, also broadcasts `recordApproval` (and anchors `recordDecision` first if the item was queued with chain mode off).
  - `GET /health`, `GET /audit` (reads local JSONL audit trail, includes tx links when chain-enabled).
  - `CHAIN_ENABLED` defaults to **`false`**. Even with `CHAIN_ENABLED=true`, **the API never calls `DealEscrow.createDeal`, `fund`, or `confirmMilestone`** — settlement is only exercised by `run_full_demo.py` or `scripts/demo_escrow_flow.py`.
- **No front-end UI:** `dashboard/` is an empty directory. No Salesforce/Dynamics/HubSpot, CPQ, DocuSign/CLM, SAP/Oracle/NetSuite, or SSO connectors exist.

What enterprise integration would have to look like (so reps never live in two tools):
1. **CRM/CPQ stays the rep-facing system of engagement.** Deal Desk works inside the existing CPQ quote flow; a CPQ plugin/button calls DealChain's policy API synchronously during quote submission and writes the policy outcome back to native CRM approval fields. Reps should never need a crypto wallet or a separate web app.
2. **One authoritative state machine — avoid split-brain approvals.** Decide explicitly whether CRM approval status or `DecisionLog.status` governs execution. In this codebase, `DealEscrow` only obeys `DecisionLog.isApproved` — so if an integration keeps CRM as the system of record, a reliable worker must mirror approved CRM decisions to `DecisionLog` (and **never** mark a deal auto-approved on-chain that CRM rejected). Today there is no such reconciliation worker.
3. **Transactional outbox + idempotent workers, not best-effort HTTP calls.** Today's `api/main.py` commits SQLite before broadcasting to chain (returning HTTP 502 on chain failure after local state changed). Production integration needs an outbox table committed in the same DB transaction, background workers with idempotency keys keyed to immutable `dealId`, receipt polling, and dead-letter queues for manual review. Also note `DecisionAlreadyRecorded` means retrying `recordDecision` for the same `dealId` reverts — workers must treat `getDecision` state reads as idempotent recovery, not blindly resubmit.
4. **Event-driven milestone triggers tied to real delivery.** Escrow milestones should release off **verified CLM/ERP/customer acceptance events** (signed acceptance document hash + defined acceptance window), not a human clicking a button with `CONFIRMER_ROLE`.
5. **Phased adoption that respects Sales culture:** start as a **shadow-mode policy advisor** alongside current approvals (zero change to rep workflow, measure false-positive blocks and time saved), then graduate to **policy-gate enforcement** before any escrow/settlement automation is introduced.

### Q9. Confidentiality — "Customer pricing, partner margins, and discount strategy are confidential. Isn't putting this on-chain leaking our playbook?"

**Short answer:** **Yes — on today's default settings with `PINATA_JWT`, both deal terms and payouts are exposed to anyone who looks.** Do not sugarcoat this for a VP of Sales or Partnerships; commercial leakage is a deal-breaker if unaddressed.

Exactly what is public in the verified `A0015/P012` run (all verifiable in 30 seconds by a skeptic):
1. **Public on-chain `DecisionLog` state and events:** `uri` = `ipfs://QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB`, `recordHash`, `policyVersion` (`sha256` of your policy file — if policy rules/thresholds leak elsewhere, `sha256` confirms which version was used), `status`, `requiredApprover`, `approver`, `approverRole`, timestamps, and `dealId`.
2. **`dealId` is dictionary-attackable:** `0x38cd0295…9999` is `keccak256("dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00")`. Anyone who knows (or brute-forces) account ID, partner ID, and an approximate date/time window can confirm which on-chain record belongs to that pair.
3. **Public IPFS JSON linked by public `uri`:** the CID `QmRhj5so…` in `uri` resolves via public IPFS gateways (`https://<gateway>/ipfs/QmRhj5so…`) with **no authentication header or JWT** — Pinata JWT authenticates your *pinning API upload*, not public gateway *reads* of a standard public CID. The JSON reveals `A0015`, `P012`, `EMEA`, `value_usd = 20000`, `discount_pct = 10.0`, `partner_share_pct = 25.0`, milestone descriptions/percentages, score components, rationale strings, and policy check details. Once a CID is pinned publicly and re-pinned by gateways/nodes, **you cannot reliably un-publish it**.
4. **Public chain payments:** payer (`0x54c7…B367E9`), beneficiary addresses (`0xb738…f2B`, `0xD07D…D1b3`), amounts (`20,000`, `7,200` mUSDC), and timing are all public on Sepolia Etherscan. Even without knowing `P012`'s identity off-chain, competitors watching your known treasury wallet see when and how much you pay channel partners.

How a confidentiality-safe architecture would be built (Phase 3 gate, **not** implemented today):
- **Hash-only on-chain, sensitive data off-chain and encrypted:** anchor only `keccak256(canonical_encrypted_or salted_payload)` with a high-entropy random UUID or salted `dealId` (commit–reveal so IDs aren't guessable by brute force), store terms in access-controlled encrypted storage (or encrypted blobs with per-party data keys), and grant auditors/partners selective decryption keys.
- **Privacy-preserving proofs where needed:** commit-reveal and digital signatures (EIP-712) let a partner verify *"these terms hash match the terms I signed"* without publishing terms to the world; zero-knowledge policy proofs are a research option, not needed for a first pilot.
- **Network and ledger choice:** evaluate permissioned EVM networks or enterprise L2s with private/permissioned state distribution, or keep the entire ledger permissioned among contracting parties and auditors.
- **Hard data-minimization rule regardless of technology:** no names, emails, tax IDs, or personal data in `DealIntent`, rationale strings, `deal_id` strings, or on-chain metadata (blockchain immutability conflicts directly with GDPR/CCPA erasure and rectification rights). `DealIntent.rationale` currently embeds `account_id`, revenue band, `value_usd`, and percentages in free text — easy to overlook when sanitizing fields.

### Q10. Scale, gas & dependencies — "Can this handle thousands of deals and partners, and what happens when an RPC, IPFS gateway, or the chain misbehaves?"

**Short answer:** Off-chain scoring and policy scale easily; **on-chain transaction count, confirmation latency, public-chain data growth, and external RPC/IPFS dependencies are the real scaling constraints** — and this prototype has specific operational limits you should know about.

**1. Transaction volume and gas per deal (measured on our own receipts):**
A deal does not cost 1 transaction. For a clean 2–4 milestone deal, `run_full_demo.py` / lifecycle transactions are:
- `DecisionLog.recordDecision` (**always**, 1 tx — measured `828,549` gas)
- `DecisionLog.recordApproval` (**0** if `auto_approved`, **1** if human-approved)
- `DealEscrow.createDeal` (**1** tx — measured `1,389,473` gas; also writes beneficiary/split arrays to `RevenueShare` storage)
- `MockUSDC.approve` (**0–1** tx — measured `128,292` gas; skipped if allowance sufficient) + `MockUSDC.mint` (**0–1** tx on testnet only; real USDC comes from treasury purchase/redemption, never on-demand mint — real treasury funding adds a bank/on-ramp off-chain step!)
- `DealEscrow.fund` (**1** tx — measured `172,030` gas)
- `DealEscrow.confirmMilestone` (**2–4** txs — milestone 1 measured `1,032,459` gas; each calls `RevenueShare.deposit` and emits `Credited` events)
- `RevenueShare.withdraw()` (**≥1** tx per beneficiary wallet, paid for in gas by that beneficiary — partners without ETH on the settlement network **cannot withdraw without gas funding or account abstraction/paymasters!**)

So a full lifecycle before partner withdrawals is roughly **6 to 10 transactions** (or more with multiple beneficiaries withdrawing and any failed/retried transactions). The `A0015/P012` milestone-1 path alone burned **`3,695,195` gas** across 6 txs. On an Ethereum L1 at volatile gas prices that is dollars-to-tens-of-dollars per deal (illustrative: ~$111 at 10 gwei / $3,000 ETH); on a production L2 it is typically cents — making **L2 deployment a realistic engineering option**, but introducing L2 sequencer centralization, bridge/wrapped-token custody risk (real USDC natively issued on that L2 vs. bridged USDC.e is a critical distinction), and withdrawal-to-L1 finality windows. Avoid cross-chain bridges for treasury funds unless separately justified and audited.

**2. Smart-contract data-structure scaling limits already in the code:**
- `RevenueShare.withdraw()` loops over `_dealsByBeneficiary[msg.sender]` — an array that pushes a new `dealId` every time a beneficiary has a previously-zero `withdrawable` slot credited, and only clears on `withdraw()`. A high-volume partner with thousands of open credited deals between withdrawals faces **linear gas growth** that could eventually exceed block gas limits and temporarily trap withdrawals until governance intervenes (and there is no `withdrawForDeal` or partial-batch escape hatch today).
- `DealEscrow` stores `milestoneBps` and `released` arrays per deal (`dealCount` monotonic); `DecisionLog` stores a 12-field struct including a dynamic `uri` string per deal — permanent on-chain storage costs that grow with every deal.

**3. Real-world infrastructure lessons we hit during verification (proof this isn't hypothetical):**
- **RPC rate limits:** broad `eth_getLogs` scans and rapid bursts of JSON-RPC calls against our hosted Sepolia endpoint returned HTTP 400/429. Gentle sequential calls with spacing and backoff worked reliably. Production event indexing needs a dedicated indexing pipeline (e.g. archive node provider with higher limits, or a subgraph/indexer), not synchronous per-request `getLogs` scans inside an API request.
- **IPFS gateway reachability & TLS:** I saw SSL errors on my machine when fetching from public IPFS gateways (`gateway.pinata.cloud`, `ipfs.io`, `dweb.link`, `verify=True`). The cause has not been isolated, and independent retrieval from a second network is not yet confirmed. Even when Pinata pinning succeeded at upload time, third-party retrieval failed here. Public IPFS is **not** a deterministic SLA-backed database. For business-critical retrieval, you need dedicated authenticated gateways, multi-provider pinning (or controlled object storage holding the canonical JSON alongside hashes — hashes don't care where the bytes are stored!), and monitoring of pinning persistence.
- **Sequential multi-step partial failure (and how `--resume` handles it):** `run_full_demo.py` executes 6+ separate transactions; if a later step fails (role missing, insufficient gas, RPC drop, pause event), earlier on-chain steps (like `recordDecision` or `fund`) **stay on-chain** — a real operational state is `Approved on-chain, escrow never funded` or `Escrow funded, milestone 1 not released`. On-chain invariants (`isApproved` on `createDeal`, `AlreadyFunded`, `DealAlreadyExists`, in-order milestone checks) protect against double-funding/double-creating, and the demo now supports **checkpointed resume in live mode**:
  - **Checkpoint file (live mode only):** after each completed on-chain step (`recordDecision`, `recordApproval` if required, `mint`, `createDeal`, `approve`, `fund`, `confirmMilestone`), the script atomically writes `data/checkpoints/<bytes32 dealId>.json` containing the `deal_id` string label, bytes32 `dealId`, full `DealIntent` fields, the frozen `record` / `policy_decision` / `approval_info` (so `recordHash` and `policyVersion` cannot drift), completed step names + tx hashes, and UTC timestamps. Secrets and API keys are stripped/redacted before writing, `data/checkpoints/` is git-ignored, and `--dry-run` never writes checkpoints.
  - **Resume command:** `python scripts/run_full_demo.py --resume <deal_id string or 0x bytes32>` (rejected if combined with `--dry-run`). Unlike a plain re-run — which still generates a **brand-new timestamped `deal_id`** and starts a brand-new deal — `--resume` reuses the checkpointed `deal_id` and frozen record, **reads real on-chain state** (`DecisionLog.getDecision` and `DealEscrow.getDeal`, including `funded`, `released`, `releasedCount`, `totalAmount`, `milestoneBps`, `payer`) **as the source of truth**, and continues from the first step not yet done on-chain. Steps already on-chain are skipped and never re-broadcast; if the chain is *ahead* of the checkpoint (e.g. crash after tx confirmation but before checkpoint write), the chain wins and the already-confirmed step is skipped. Section 7 lists prior-attempt txs from the checkpoint labeled `on-chain (prior run)` alongside new txs, and Section 5 still runs the full 3-check verification gate before escrow execution continues.
  - **Fails closed on checkpoint/chain contradiction:** if the checkpoint and chain disagree — e.g. checkpoint claims `fund` or `confirmMilestone` completed but chain reports `funded=false` / unreleased, `recordDecision` claimed but `getDecision` missing, `recordHash`/`uri` mismatch, recomputed `keccak256(record)` != checkpoint hash, escrow `totalAmount`/`milestoneBps`/`payer` mismatch, Rejected decision status, or cancelled/disputed escrow — `--resume` aborts **before sending any new transaction** with an explicit mismatch explanation so a human can inspect chain and file state first.
  - **Remaining boundary:** checkpoints cover the demo script's sequential live broadcast loop, not the separate FastAPI approval-queue SQLite database (`data/approvals.sqlite`); an interrupted API-driven multi-approver workflow still requires reconciling SQLite approval records against `DecisionLog` receipts manually.
- **Testnet ≠ mainnet operational guarantees:** Sepolia has had historic validator/finality hiccups and faucet bottlenecks (Sepolia ETH for gas is itself an operational dependency), 12-second block cadence here is not a guaranteed SLA, and contracts on Sepolia share no state with any future mainnet/L2 deployment — `DecisionLog` deployment addresses are hardcoded into `DealEscrow` at construction (`immutable`), so redeploying `DecisionLog` on a new network means redeploying `DealEscrow` and re-anchoring approvals.

---

## 4. Three business metrics to track

Track **three** metrics — one for speed, one for trust/quality, one for cash/payout execution. All baselines and targets below are **illustrative assumptions from `docs/01-business-brief.md`**, never measured results of this prototype. Measure medians (**p50**) and **p90** together, and report **by segment** (deal size tier, region, `auto_approved` vs human-approved) so a surge of small easy deals cannot make the headline metric look better while large strategic deals get slower (mix-shift bias).

### Metric 1 — Policy-qualified approval cycle time (proposal to executable approval)

| Attribute | Detail |
| --- | --- |
| **What it measures** | Business days from a complete deal proposal entering the approval workflow to when that deal reaches an executable approval state (`auto_approved` or final `Approved` human decision). Excludes deals **rejected** on policy blocks (report rejection rate separately so slow approvals aren't hidden by rejecting hard deals early). |
| **Illustrative baseline → target** | **`12` business days → `≤4` business days** *(illustrative target from `docs/01-business-brief.md`, not measured)*. |
| **How to measure (off-chain + on-chain timestamps)** | Start clock: `proposal_submitted_at` from CRM/CPQ or API proposal timestamp in `DealIntent`/audit log (**not** `DecisionLog.recordedAt` — by then policy/scoring work is done and clock-start would be gamed!). End clock: for `auto_approved`, `DecisionLog.getDecision(dealId).recordedAt` (or `DecisionRecorded` block timestamp); for human-approved, `decidedAt` on the struct (`ApprovalRecorded` block timestamp from `getDecision(dealId)` — verified field exists in `DecisionLog.sol`). Note API SQLite `decided_at` is local wall-clock while `decidedAt` is chain block time — pick one canonical clock source per cohort (block time for chain-anchored, server time with timezone audit for pre-chain queue entry). |
| **Leading indicators to pair with it** | Share of proposals passing all 8 checks without `review` on first pass (**first-pass yield**); approval touch count per deal; `recordDecision` → `ApprovalRecorded` delta (pure human review queue time, isolating on-chain confirmation which is seconds-to-minutes). |
| **Traps to avoid when interpreting** | (a) **96-second demo span ≠ approval cycle:** our live run's `13:31:24` → `13:33:00 UTC` span is scripted block confirmations on pre-staged data. (b) **Do not use `partners.csv` `avg_deal_cycle_days`** (e.g. `~19` days for `P012`) as an approval-cycle metric — it is a **synthetic win-cycle field for context only**. (c) The `run_full_demo.py` Section 7 summary shows the **scripted demo wall-clock time labelled as not a measure of real approval speed**, lists **what is automated** (policy evaluation, hash anchoring, approval gating, escrow release, split accounting), and gives that `~19` day figure as a **synthetic win-cycle field for context only** — with **no speed-up ratio**. Do not use those Section 7 wall-clock timings (seconds to run Python + RPC calls) as an enterprise SLA. (d) Auto-approving 80% of tiny deals can cut median cycle time while `$1M+` deals still take 14 days — always slice by `approval_tiers` band. |

### Metric 2 — Commission & payout dispute rate (with expectation-mismatch tracking)

| Attribute | Detail |
| --- | --- |
| **What it measures** | Percentage of settled deals (or released milestones — define denominator consistently upfront; recommended: **paid deals over rolling 90-day cohorts**) that trigger a formal dispute, partner statement discrepancy, or finance rework ticket related to deal terms, commission percentage, milestone eligibility, or payout amount within 90 days of payout. |
| **Illustrative baseline → target** | **`8%` → `≤2%`** *(illustrative target from `docs/01-business-brief.md`, not measured)*. |
| **How to measure (on-chain + off-chain — on-chain alone undercounts!)** | Denominator: count of deals with ≥1 `Withdrawn` payout or settled bank payout in the cohort. Numerator: distinct cohort deals linked to a ticket in CRM/ServiceNow/AP dispute log tagged `commission_or_payout_dispute`. **Crucial on-chain nuance:** `DealEscrow` `DisputeRaised` events (`deal.disputed == true`) are a *useful supplementary signal*, but **cannot be your sole numerator** because in today's contract a beneficiary partner **cannot call `raiseDispute`** (only `payer` or `DEAL_MANAGER_ROLE`) and post-release commercial arguments happen off-chain. Also track **terms-consistency exceptions** alongside ticket rates: (i) `createDeal` `splitBps` vs. signed-contract share mismatch (caught by comparing `RevenueShare.getSplit(dealId)` against CLM contract terms — code enforces whatever bps were passed, not whether they match the MSA!); (ii) payout destination errors (funds credited to wrong/uncontrolled wallet — unrecoverable via withdrawal by intended partner). |
| **Why DealChain could genuinely move this metric** | Disputes thrive on *ambiguous terms and retroactive edits*. If the exact `recordHash`-anchored JSON matches the CLM-signed contract hash, `splitBps` is immutably fixed at `createDeal`, and `Credited` events give an unambiguous per-milestone ledger of what was credited to whom and why, most *arithmetic and version-confusion* disputes disappear. Note: in this prototype, arithmetic split variance is already `0` by integer math — real disputes are **commercial** ("was that milestone accepted?", "was this discount approved?", "is that the right bank/wallet?"), so the metric must measure *commercial agreement disputes*, not Solidity rounding. |
| **Traps to avoid when interpreting** | Counting only on-chain `raiseDispute` calls will artificially report near-zero dispute rates — gaming risk! Normalize by partner cohort and region (new partners or a disputed region spike can be masked in aggregate). Track **time-to-dispute-resolution** as a companion KPI because smart contracts do not settle legal disagreements by themselves. |

### Metric 3 — Milestone-acceptance-to-wallet-receipt settlement time (payout lag)

| Attribute | Detail |
| --- | --- |
| **What it measures** | Wall-clock time from **verified commercial milestone acceptance** (customer signed acceptance / deliverable sign-off timestamp in CLM/PM system) to **funds arriving in the partner's own controlled wallet**. Split into two sub-intervals because they have totally different owners: **(a) Attestation lag:** real-world acceptance → `confirmMilestone` on-chain; **(b) Settlement & claim lag:** `confirmMilestone` → `Withdrawn` (tokens transferred to beneficiary wallet). |
| **Illustrative baseline → target** | **`45` days → `≤2` days** *(illustrative target from `docs/01-business-brief.md`, not measured)*. Be explicit whether the `45` day baseline is measured from **customer acceptance** or from **invoice receipt** — those are very different baselines (invoice-to-pay AP terms of Net-30/45 often hide pre-invoice acceptance delays upstream). |
| **How to measure (on-chain timestamps are exact)** | End timestamp: `Withdrawn` event block timestamp from `RevenueShare` (`token.Transfer` to beneficiary wallet) — verified against ERC-20 `Transfer` logs or `balance` deltas, never from internal credit alone. Start timestamp: immutable acceptance record in CLM/PM tool (hashed and referenced in approval/attestation metadata — add this linkage in Phase 2/3, since today's `MilestoneIntent.description` strings are **not** stored on-chain in `DealEscrow`). Sub-interval (b) starts at `MilestoneConfirmed` block timestamp (`DealEscrow` event). |
| **What blockchain provably compresses — and what it doesn't** | **Already demonstrated on-chain:** `DealEscrow` credit math and `RevenueShare` deposit happen in the **same transaction** (`MilestoneConfirmed` → `Credited` atomic, **0-second** internal settlement lag — proven in tx `0xd3a4f9b7…cfa5`). **NOT solved by blockchain:** the attestation lag (getting a customer to sign acceptance and someone with `CONFIRMER_ROLE` to submit it — in our live run a script called `confirmMilestone` seconds after `fund` without any customer involved!) and the **pull-claim lag** (in our `A0015/P012` run, sub-interval (b) is **unbounded** — `withdraw()` was never called because default beneficiary addresses have no private keys!). `withdraw()` also sweeps all deals at once, so a partner's `Withdrawn` transaction must be attributed across multiple deals via `Credited` sums to avoid misattributing one withdrawal to one deal's timer. |
| **Traps to avoid when interpreting** | Stopping the clock at `confirmMilestone` (or at `RevenueShare` credit) and claiming "payout settled in 12 seconds" while the partner's bank/wallet balance is still zero — partners care about **cash/token receipt**, not internal accounting credits. Measure **p90 time-to-wallet-receipt** alongside median, and monitor **unclaimed withdrawable balance** (`RevenueShare.balanceOf(partnerWallet)` and `withdrawable(dealId, partnerWallet)`) aging > N days as an operational hygiene KPI (unclaimed funds on-chain are a liability/reconciliation item for Finance until withdrawn or refunded). |

---

## 5. Quick reference: exact commands (repo root)

### Setup and test suites

```powershell
# Windows PowerShell — create venv & install
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# Python tests (offline/hermetic: network blocked in tests, temp .env & DECISIONS_STORE_DIR)
python -m pytest -q

# Hardhat contract tests (requires Node.js 22; runs on local in-memory EVM, no Sepolia txs)
Set-Location chain
npm ci
npx hardhat test
Set-Location ..
```

```bash
# macOS / Linux bash equivalent (venv + pytest)
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
```

### Demo commands (offline vs. live clearly separated)

```powershell
# 1. OFFLINE end-to-end dry-run (default pick: A0284/P035, needs_approval, vp).
#    Zero RPC/Pinata calls, zero broadcast txs. Simulated hashes are NOT on-chain.
#    Redirect local JSON store to temp so repo data/decisions is untouched:
$env:DECISIONS_STORE_DIR = Join-Path $env:TEMP "dealchain-dry-run"
python scripts/run_full_demo.py --dry-run

# Presenter-paced (waits for Enter between sections) and zero-network A0015/P012 preview:
python scripts/run_full_demo.py --dry-run --pause
python scripts/run_full_demo.py --dry-run --auto-only
Remove-Item Env:\DECISIONS_STORE_DIR

# 2. LIVE Sepolia run of --auto-only — BROADCASTS REAL SEPOLIA TESTNET TRANSACTIONS (spends testnet ETH gas; MockUSDC only).
#    NOT a dry-run. Requires .env: SEPOLIA_RPC_URL, AGENT_PRIVATE_KEY (funded with Sepolia ETH),
#    RECORDER_ROLE + active AgentRegistry signer, DEAL_MANAGER_ROLE & CONFIRMER_ROLE on DealEscrow,
#    and ESCROW_ROLE granted to DealEscrow on RevenueShare (set at deployment).
#    Pins canonical JSON to PUBLIC IPFS if PINATA_JWT is set.
python scripts/run_full_demo.py --auto-only

# 3. Read-only verification of the verified live run of A0015/P012 (needs only SEPOLIA_RPC_URL, NO private key):
python scripts/verify_decision.py "dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00"
python scripts/verify_decision.py "dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00" --tamper   # exit 1, in-memory only
```

**Last checked:** `data/decisions/` in this working copy holds three local JSON files, only one of which belongs to the verified on-chain `A0015/P012` run (`QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB.json`). The other two (`2087c9f3…ac79.json` for an `A0284/P035` local record, and `Qmdmque4…8H4a.json`) must **not** be cited as verified `A0015/P012` on-chain proof — `A0284/P035` local timestamped record `dealchain:A0284:P035:2026-12-30T13:28:55.728568+00:00` has **no** `DecisionLog` record on-chain (`DecisionNotFound`). Stick to the exact verified `deal_id` and six transaction links above.
