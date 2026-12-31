![CI](https://github.com/Sosob25/dealchain-agent/actions/workflows/ci.yml/badge.svg)

![CI](https://github.com/Sosob25/dealchain-agent/actions/workflows/ci.yml/badge.svg)

# DealChain Agent

**Policy-gated deal structuring, tamper-evident approval evidence, and programmable partner revenue-share settlement — demonstrated live on Ethereum Sepolia.**

> **Status: Testnet prototype — not production-ready.**
> Runs on **synthetic data** and **valueless test MockUSDC** on Ethereum Sepolia (chain ID `11155111`). Smart contracts are **unaudited**, decision records are **not legally binding contracts**, and nothing here should be used with real funds, customer PII, or binding commercial commitments. Every KPI baseline and target in this repository is an **illustrative assumption**, not a measured business result.

---

## 1. The business problem and the DealChain solution

Partner and channel deals cross Sales, Partnerships, Finance, Legal, and external partners, yet the commercial terms live in disconnected emails, spreadsheets, CRM notes, and AP ledgers: discount exceptions stall in sequential approvals, comparable deals get inconsistent discounts and margin leakage, nobody can later prove who approved which terms under which policy version, and revenue-share payouts are reconciled months later from conflicting records, breeding commission disputes. **DealChain** addresses that chain of failures with a single, inspectable workflow — scoring synthetic accounts and partners, structuring an explainable commercial proposal, and enforcing deterministic, versioned discount and revenue-share policy *before* anything touches a blockchain. Approved decisions are committed as tamper-evident hashes anchored on the `DecisionLog` smart contract (with approval roles enforced on-chain and optional human `recordApproval` gating), and `DealEscrow` refuses to create an escrow unless `DecisionLog.isApproved(dealId)` is true. Once funded in test MockUSDC, milestone releases flow atomically into `RevenueShare`, which splits each released amount by pre-committed basis points so the partner and company credits are calculated by code rather than reconciled by email — while keeping the agent strictly **advisory**, deterministic rules in charge of policy, and real-world delivery, legal enforceability, and custody explicitly outside today's prototype.

**Three things a VP can verify in two minutes:**

| Claim | Evidence you can check yourself |
| --- | --- |
| **End-to-end on-chain settlement actually ran** | 6 confirmed Sepolia transactions for deal `A0015/P012` on 30 Dec 2026, from `recordDecision` (block `12443167`, `13:31:24 UTC`) to `confirmMilestone` (block `12443174`, `13:33:00 UTC`) — **96 seconds of on-chain block-timestamp span** (test execution speed on pre-staged data, *not* real negotiation or delivery time). See [Section 4](#live-run-a0015p012). |
| **Policy and approval authority are real gates** | 8 deterministic policy checks from versioned `data/policy.json` (`sha256` committed on-chain as `policyVersion`); `DealEscrow.createDeal` reverts `DecisionNotApproved` unless `DecisionLog.isApproved(dealId)` is true; `recordApproval` reverts `ApproverRoleTooLow` below the required approver tier. |
| **Payout math is fixed before funds move** | Split `25% partner / 75% company` (`2500 / 7500 bps`) and milestones `36% / 31% / 33%` fixed at `createDeal`; releasing milestone 1 (`7,200 mUSDC`) atomically credited `1,800 mUSDC` to partner and `5,400 mUSDC` to company in `RevenueShare`. |

---

## 2. Architecture: from data to settlement

Linear pipeline:

```text
data -> scoring -> structuring -> policy -> DecisionLog -> DealEscrow -> RevenueShare
```

```mermaid
flowchart TD
    data["data — Synthetic dataset<br/>accounts.csv (300), partners.csv (40), deals.csv, policy.json<br/>No real customer data or PII"]
    scoring["scoring — agent/scoring.py + forecast.py<br/>Account score (fit, intent, coverage, size)<br/>Partner score (win rate, cycle speed, revenue, tier, KYC)<br/>50/50 combined score + regional coverage context"]
    structuring["structuring — agent/structuring.py<br/>Advisory DealIntent: value_usd, discount_pct,<br/>partner_share_pct, 2-4 milestones summing to 100%<br/>Plain-English rationale (never trusted by policy)"]
    policy{"policy — agent/policy.py<br/>8 deterministic rules on versioned policy.json<br/>sha256 policy_version committed to chain"}
    DecisionLog["DecisionLog (Sepolia)<br/>recordDecision: recordHash, status, requiredApprover, policyVersion, uri<br/>recordApproval: human approval when policy = needs_approval<br/>isApproved = true only for AutoApproved or Approved"]
    DealEscrow["DealEscrow (Sepolia)<br/>createDeal: gated by DecisionLog.isApproved, fixes milestoneBps and split<br/>fund: payer deposits totalAmount in MockUSDC<br/>confirmMilestone: in-order release (index 0 first)"]
    RevenueShare["RevenueShare (Sepolia)<br/>deposit from DealEscrow credits beneficiaries by fixed bps<br/>Integer-division remainder goes to beneficiary[0] (partner)<br/>Credits tracked per dealId"]
    store["Record storage — agent/storage.py<br/>Pinata IPFS (ipfs://CID) if PINATA_JWT set,<br/>else local store (ipfs://local/sha256)<br/>Canonical JSON also cached locally"]
    verify["Independent verification<br/>scripts/verify_decision.py<br/>Recompute keccak256(canonical_json) vs on-chain recordHash"]
    registry["AgentRegistry (Sepolia)<br/>isActiveSigner(signer) must be true<br/>for recordDecision"]
    wallets["Beneficiary wallets (pull payment)<br/>Each beneficiary calls withdraw() itself<br/>to receive MockUSDC in its wallet"]
    rejected(["Rejected — stop<br/>No recordDecision, no escrow, no funds"])

    data --> scoring --> structuring --> policy
    policy -->|"Non-rejected: auto_approved directly,<br/>or needs_approval then recordApproval"| DecisionLog
    policy -->|"Any block rule fails: rejected"| rejected
    structuring --> store
    store -->|"uri + keccak256(recordHash)"| DecisionLog
    registry -.->|"Active signer gate"| DecisionLog
    DecisionLog -->|"isApproved(dealId) == true"| DealEscrow
    DealEscrow -->|"Atomic MockUSDC deposit on release"| RevenueShare
    store -.->|"Fetch JSON (local cache first, then gateways)"| verify
    DecisionLog -.->|"Read on-chain recordHash & status"| verify
    RevenueShare -->|"withdraw() by beneficiary wallet"| wallets
```

### Why the pieces are built this way

- **Deterministic core, optional LLM prose only.** Scoring (`agent/scoring.py`), structuring (`agent/structuring.py`), and policy evaluation (`agent/policy.py`) are pure Python — identical inputs produce identical outputs. An LLM (`agent/llm.py`) is optional for executive-brief *narrative* and falls back to a deterministic template when `LLM_API_BASE`/`LLM_API_KEY`/`LLM_MODEL` are unset or unreachable. It holds no keys and never approves, signs, or changes policy outcomes.
- **Policy ignores persuasive text.** `agent/policy.py` evaluates numeric and enum fields against `data/policy.json` (KYC status, region allow/block list, discount caps, partner-share cap, milestone count/sum, value-based approval tiers, partner pipeline concentration, minimum combined score) and **never reads `DealIntent.rationale`**. Policy ignores prompt-like prose by construction.
- **Approver hierarchy enforced on-chain *and* in the API.** Ranks are `none (0) < compliance (1) < regional_head (2) < vp (3)`. On-chain, `recordDecision` requires `RECORDER_ROLE` plus an active `AgentRegistry` signer, allows one record per `dealId` (`DecisionAlreadyRecorded`), forbids an initial `Approved` status (`InvalidInitialStatus`), and `recordApproval` requires `APPROVER_ROLE` on `msg.sender`, `approver != address(0)`, `approvalHash != 0`, `PendingApproval` status, and `requiredApprover <= approverRole <= MAX_APPROVER_ROLE (3)` (`ApproverRoleTooLow` when `approverRole < requiredApprover`). `DecisionLog` has **no on-chain per-wallet rank mapping or setter** (`approverRole` is a per-call `uint8` argument) and does **not** store `recorder` or enforce `approver != recorder` on-chain. `DecisionLog.isApproved` is true **only** for `AutoApproved` or `Approved` records, and `DealEscrow.createDeal` calls it on-chain. Off-chain, segregation/rank layers sit in two places: `run_full_demo.py` live mode preflights proposer address != approver address, `hasRole(APPROVER_ROLE)` on the `APPROVER_PRIVATE_KEY` wallet, and configured wallet rank >= required approver (`APPROVER_ROLE_RANK` or `data/approver_ranks.json`); `api/main.py`'s SQLite approval queue enforces segregation of duties (`approver != proposed_by` → HTTP 403) and one-decision-only idempotency (HTTP 409).
- **Hashes on-chain, full JSON off-chain.** `recordHash` is `keccak256(canonical_json(record))` over key-sorted, compact UTF-8 JSON. The canonical record bundles `deal_intent`, `score_snapshot`, `policy_decision` (every rule result and detail), `policy_version` (`sha256` of `policy.json`), approval metadata, and UTC timestamp. Two different hashes exist for good reason — do not confuse them:
  - On-chain `recordHash` (`keccak256` of the **full canonical record**, including timestamp and `record_hash` field): committed to `DecisionLog`.
  - Record field `record["record_hash"]` (`sha256` content hash from `agent/audit.py` **excluding** `timestamp`): deterministic content fingerprint embedded inside the record.
- **Contract safety rails included — with hard boundaries.** All four business contracts inherit OpenZeppelin `AccessControl`; `DealEscrow`, `RevenueShare`, and `MockUSDC` also inherit `Pausable` (`DecisionLog` and `AgentRegistry` do not); `DealEscrow` and `RevenueShare` use `ReentrancyGuard` and OpenZeppelin `SafeERC20`. Contracts are **not proxy-upgradeable** (no proxy pattern; `token`, `decisionLog`, and `revenueShare` references are `immutable` set in constructors). `DealEscrow` enforces 2–4 milestones summing to `10,000` bps, in-order single release, integer-division dust absorbed by the final milestone, `raiseDispute` freeze, and pre-release `cancelDeal`/refund. `RevenueShare` fixes one split per `dealId` (`SplitAlreadyConfigured`), supports 1–5 beneficiaries summing to `10,000` bps, and uses **pull payments** (`withdraw()` by the beneficiary, `nonReentrant`, effects before transfer) so the contract never pushes funds to an unverified address. For the hard boundaries (who can dispute, no post-release refunds, no private keys on demo label addresses), see [Section 6](#6-honest-limitations).

---

## 3. Deployed Sepolia contracts

Network: **Ethereum Sepolia testnet**, chain ID `11155111`. Addresses are read from `chain/deployments/sepolia.json` (also listed in `chain/ignition/deployments/chain-11155111/deployed_addresses.json`). All five contracts return `match: exact_match` (both `creationMatch` and `runtimeMatch` = `exact_match`) from the Sourcify v2 API (`https://sourcify.dev/server/v2/contract/11155111/<address>`), re-verified on 31 Dec 2026. Live code and transactions are inspectable on Sepolia Etherscan.

| Contract | Address (Sepolia) | Etherscan | Role in the pipeline | Source (Sourcify) |
| --- | --- | --- | --- | --- |
| **AgentRegistry** | `0x81Eb4322e69807aDacc930574B14206d45409d15` | [Open](https://sepolia.etherscan.io/address/0x81Eb4322e69807aDacc930574B14206d45409d15) | Registry of agent identities and authorized signer wallets; `DecisionLog.recordDecision` requires `isActiveSigner(recorder)` | [Sourcify](https://sourcify.dev/server/repo-ui/11155111/0x81Eb4322e69807aDacc930574B14206d45409d15) |
| **DecisionLog** | `0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4` | [Open](https://sepolia.etherscan.io/address/0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4) | Append-only record of `recordDecision` / `recordApproval`, status, approver tier, policy version hash, record hash, and URI | [Sourcify](https://sourcify.dev/server/repo-ui/11155111/0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4) |
| **MockUSDC** | `0x9dec0957e7a05cC40087aB8937840cD56C1d6046` | [Open](https://sepolia.etherscan.io/address/0x9dec0957e7a05cC40087aB8937840cD56C1d6046) | 6-decimal test ERC-20 (`mUSDC`) with public `mint` faucet; **zero real value** | [Sourcify](https://sourcify.dev/server/repo-ui/11155111/0x9dec0957e7a05cC40087aB8937840cD56C1d6046) |
| **DealEscrow** | `0x09395f26fF09A3042512F0Ee81a82E8C48CA4731` | [Open](https://sepolia.etherscan.io/address/0x09395f26fF09A3042512F0Ee81a82E8C48CA4731) | Holds funded `mUSDC`, enforces approval gate, in-order milestone release, dispute freeze, pre-release refund/cancel, and pause | [Sourcify](https://sourcify.dev/server/repo-ui/11155111/0x09395f26fF09A3042512F0Ee81a82E8C48CA4731) |
| **RevenueShare** | `0x2fb1986F4CC6Ee6aD7B440390E42e7b6583BA607` | [Open](https://sepolia.etherscan.io/address/0x2fb1986F4CC6Ee6aD7B440390E42e7b6583BA607) | One-time basis-point split per `dealId`; receives released escrow funds and credits beneficiaries for pull-based `withdraw()` | [Sourcify](https://sourcify.dev/server/repo-ui/11155111/0x2fb1986F4CC6Ee6aD7B440390E42e7b6583BA607) |

---

<a id="live-run-a0015p012"></a>

## 4. Live Sepolia run — deal `A0015/P012` (verified transaction links)

This section documents **real transactions broadcast and confirmed on Sepolia** from a live run of `python scripts/run_full_demo.py --auto-only`. Every hash below was checked via read-only RPC against its **transaction receipt (`status == 0x1`, i.e. `Success`), decoded input calldata, block timestamp, and post-run contract state**. None of these links are simulated.

### Deal identity and commercial terms

| Field | Verified value |
| --- | --- |
| Account / partner | `A0015` (region `EMEA`, revenue band `<1M`) / `P012` (tier `platinum`, KYC `verified`) |
| Scores (`0–100`) | Account `50.80` + partner `83.02` → combined **`66.91`** (50/50 average) |
| `value_usd` → escrow `totalAmount` | `$20,000` → **`20,000 mUSDC`** (`20,000,000,000` base units). Note: `discount_pct` (`10%`) is an advisory term recorded in `DealIntent` and policy-checked — escrow funds 100% of `value_usd`, **not** value net of discount. |
| Discount / partner share | `discount_pct = 10%` (within `10%` auto cap); `partner_share_pct = 25%` (Platinum tier mapping, within `30%` cap → `splitBps = [2500, 7500]`) |
| Milestones (`milestoneBps`) | 3 milestones summing to `10,000 bps`: `[3600, 3100, 3300]` (`36% / 31% / 33%` → `7,200 / 6,200 / 6,600 mUSDC`) |
| Policy outcome | **`auto_approved`**, required approver `none` — all **8** checks passed (`policy_version` sha256 = `6fe8a06f661b61648927486f78b934aa58af2d6f34fe7770dbf560e3aee787b1`) |
| `deal_id` string | `dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00` |
| `bytes32 dealId` (`keccak256` of `deal_id` string) | `0x38cd0295bce4033a25c7772b38bc7c8e18906e778ea31714bf6fda363e3a3999` |
| On-chain `uri` | `ipfs://QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB` (pinned via Pinata; local cache copy `data/decisions/QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB.json`) |
| On-chain `recordHash` | `0xadb5f27c3f68e27fd1789fec0295e78384af9bb4c6262ab39db83ae9004e8701` (`keccak256` of canonical JSON — **recomputed locally and confirmed equal**) |
| Embedded audit `record_hash` (`sha256` field) | `0xc7070ee15bfafefd3cceb04d53f76de8d866f9121d8c5f9cd6a73ad8d8d239fd` |
| Agent signer / payer wallet | [`0x54c7e764549003fa1181bde620aede3aa0b367e9`](https://sepolia.etherscan.io/address/0x54c7e764549003fa1181bde620aede3aa0b367e9) |
| Beneficiary 0 — partner (`P012`) | [`0xb738cCB52900771Ff01CA212b93FA3847df16f2B`](https://sepolia.etherscan.io/address/0xb738cCB52900771Ff01CA212b93FA3847df16f2B) (`deterministic_address("dealchain:partner:P012")` — **no private key held**) |
| Beneficiary 1 — company | [`0xD07Da9d1e62aC61c09119F617A380BBe8F6BD1b3`](https://sepolia.etherscan.io/address/0xD07Da9d1e62aC61c09119F617A380BBe8F6BD1b3) (`COMPANY_TREASURY_ADDRESS` unset → `deterministic_address("dealchain:company:treasury")` — **no private key held**) |

### Confirmed transactions (all `Success`, all for this `dealId`)

Timestamps are Sepolia block timestamps (UTC). Every `dealId` argument in the deal-scoped calls below decodes to `0x38cd0295bce4033a25c7772b38bc7c8e18906e778ea31714bf6fda363e3a3999`.

| # | Contract function | Verified action (from calldata) | Block | UTC time | Gas used | Etherscan transaction |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `DecisionLog.recordDecision` | Anchored `recordHash` `0xadb5f27c…04e8701`, `status = 0` (`AutoApproved`), `requiredApprover = 0`, `policyVersion` `0x6fe8a06f…87b1`, `uri = ipfs://QmRhj5…` | `12443167` | `2026-12-30 13:31:24` | `828,549` | [0xab3efe97…6522](https://sepolia.etherscan.io/tx/0xab3efe97ab51120e4e2be47956cf60cf061fd1b6618a8e7b749785bd3f016522) |
| 2 | `MockUSDC.mint` | Minted `20,000 mUSDC` (`20,000,000,000` units) to payer wallet (public test faucet covered the payer's balance shortfall) | `12443169` | `2026-12-30 13:32:00` | `144,392` | [0x6ea1a108…325c](https://sepolia.etherscan.io/tx/0x6ea1a1080f1e9aebaa804e261294252b7b77298d41b487a3640cfea7a76d325c) |
| 3 | `DealEscrow.createDeal` | Created escrow gated by `isApproved`; `totalAmount = 20,000 mUSDC`, `milestoneBps = [3600,3100,3300]`, `splitBps = [2500,7500]` to partner/company beneficiaries | `12443170` | `2026-12-30 13:32:12` | `1,389,473` | [0x7a547193…558b](https://sepolia.etherscan.io/tx/0x7a547193860814af435ec51b3232eb9dfe6204739a4fef13c4151ba19c6c558b) |
| 4 | `MockUSDC.approve` | Approved `DealEscrow` (`0x09395f26…4731`) to spend `20,000 mUSDC` from payer | `12443171` | `2026-12-30 13:32:24` | `128,292` | [0x6814205a…67cf](https://sepolia.etherscan.io/tx/0x6814205ac8699ddc23f2569369c083e1332f6953aa973eea6cc0e13a010767cf) |
| 5 | `DealEscrow.fund` | Payer funded escrow; `20,000 mUSDC` transferred into `DealEscrow` | `12443172` | `2026-12-30 13:32:36` | `172,030` | [0x47543b4e…a713](https://sepolia.etherscan.io/tx/0x47543b4eb7dab477b22e83c3e9118e3e3593673e6ff668e93a0000cd5638a713) |
| 6 | `DealEscrow.confirmMilestone` | Released milestone `index = 0` (`7,200 mUSDC`) → atomically deposited into `RevenueShare` and split by code | `12443174` | `2026-12-30 13:33:00` | `1,032,459` | [0xd3a4f9b7…cfa5](https://sepolia.etherscan.io/tx/0xd3a4f9b72b004d98a9bd5c2b91a89c5d5d436e84c4ff38693d2045c4c735cfa5) |

<details>
<summary>Full transaction hashes (click to copy for audit or scripts)</summary>

```text
1  recordDecision    0xab3efe97ab51120e4e2be47956cf60cf061fd1b6618a8e7b749785bd3f016522
2  MockUSDC.mint     0x6ea1a1080f1e9aebaa804e261294252b7b77298d41b487a3640cfea7a76d325c
3  createDeal        0x7a547193860814af435ec51b3232eb9dfe6204739a4fef13c4151ba19c6c558b
4  MockUSDC.approve  0x6814205ac8699ddc23f2569369c083e1332f6953aa973eea6cc0e13a010767cf
5  DealEscrow.fund   0x47543b4eb7dab477b22e83c3e9118e3e3593673e6ff668e93a0000cd5638a713
6  confirmMilestone  0xd3a4f9b72b004d98a9bd5c2b91a89c5d5d436e84c4ff38693d2045c4c735cfa5
```

</details>

### On-chain state after the run (verified via read-only `eth_call`)

- **`DecisionLog.getDecision`** — `status = 0 (AutoApproved)`, `recordedAt = 1798637484` (`2026-12-30 13:31:24 UTC`), `recordHash` and `uri` match the table above; **`DecisionLog.isApproved(dealId) = true`**.
- **`DealEscrow.getDeal`** — `funded = true`, `fundedAmount = 20,000 mUSDC`, `releasedCount = 1`, `releasedTotal = 7,200 mUSDC`, `released = [true, false, false]`, `disputed = false`, `cancelled = false`. The remaining **`12,800 mUSDC` of this deal** is still held in `DealEscrow` backing milestones 2 and 3 (`6,200` + `6,600 mUSDC`).
- **`RevenueShare` credits for this deal only** (`withdrawable[dealId][beneficiary]`, read on-chain):
  - Partner (`0xb738…f2B`): **`1,800.00 mUSDC`** (`25%` of `7,200 mUSDC`).
  - Company (`0xD07D…D1b3`): **`5,400.00 mUSDC`** (`75%` of `7,200 mUSDC`).
  - Accounting identity holds: `1,800 + 5,400 = 7,200 mUSDC` released.

### What this run deliberately did *not* do (no overclaiming)

- **No `recordApproval` transaction:** this deal was `auto_approved` by policy (`status = 0`, `requiredApprover = 0`), so no human-approval transaction was needed or sent.
- **No `RevenueShare.withdraw()` transaction:** `RevenueShare` uses **pull payments**. `confirmMilestone` credits internal balances immediately, but tokens move to beneficiary wallets only when each beneficiary calls `withdraw()` from its own wallet. Here, the default beneficiary addresses are **deterministic label-derived addresses with no private keys held** (`deterministic_address` in `scripts/demo_escrow_flow.py`), so neither `1,800` nor `5,400 mUSDC` was withdrawn to a wallet (both `MockUSDC` wallet balances were `0.00` when checked). To demonstrate an actual wallet payout, pass real beneficiary wallets via `--partner-address` and `--company-address`.
- **Milestones 2 and 3 remain unreleased:** the demo script releases milestone 1 (index `0`) only, by design.
- **Only `dealId`-scoped figures are claimed above:** other test runs share these contracts, so contract-wide balances (e.g. total `DealEscrow` token balance or company-wide `RevenueShare.balanceOf`) include other deals and are intentionally not quoted as `A0015/P012` outcomes.

### Independently re-verify this decision from your terminal

Prerequisite: `.env` (or environment variable) containing a Sepolia RPC URL in `SEPOLIA_RPC_URL` — verification performs **read-only** chain calls and needs **no private key**.

```powershell
# Expect: hash match = yes, RESULT = PASS, exit code 0
python scripts/verify_decision.py "dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00"

# Tamper demonstration: alters policy_version IN MEMORY ONLY (writes no files) -> RESULT = FAIL, exit code 1
python scripts/verify_decision.py "dealchain:A0015:P012:2026-12-30T13:31:09.174483+00:00" --tamper

# Also accepts the 0x-prefixed bytes32 dealId directly:
python scripts/verify_decision.py 0x38cd0295bce4033a25c7772b38bc7c8e18906e778ea31714bf6fda363e3a3999
```

In our runs on 30 Dec 2026 (re-confirmed 31 Dec 2026), the first command exited `0` with `status = AutoApproved (0)`, `hash match = yes`, and `source = local cache`; the `--tamper` command exited `1` with `hash match = no` and `RESULT = FAIL` (modified `'policy_version'` in memory; recomputed hash `0xa226574628ef9bba7d52ea98a4cacf935881d124442f8c2b5beb395c796fb0dc`). Read the `source` row to know where the JSON came from — see [Limitation 4](#6-honest-limitations) before treating `PASS` as proof of public IPFS retrievability, and [Limitation 3](#6-honest-limitations) for what `RESULT = PASS` does and does not compare.

---

## 5. Quick start

Run all commands from the **repository root**. Python `3.13` is used locally and in CI (`.github/workflows/ci.yml`, which runs `pytest` and, after `npm ci` in `chain/`, `npx hardhat test`).

### 5.1 Install dependencies

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

**macOS / Linux (bash):**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Optional, only for Hardhat contract tests or admin role-grant scripts: install Node.js 22, then run `npm ci` inside `chain/`.

### 5.2 Run the test suite (`pytest`)

```powershell
pytest -q
# or equivalently:
python -m pytest -q
```

Expected result: **225 passed** (2 pre-existing third-party deprecation warnings, ~90 seconds on Windows; last verified `225 passed, 2 warnings in 89.76s`). The Python suite is hermetic by design: tests redirect `.env` reads, `DECISIONS_STORE_DIR`, `CHECKPOINTS_STORE_DIR`, and `APPROVER_RANKS_PATH` to temporary directories, block HTTP and RPC calls, and assert that existing files in `data/decisions/` remain byte-for-byte unchanged and repo checkpoint/rank files are not modified.

For the Solidity contracts (Hardhat, local in-memory EVM — broadcasts **nothing** to Sepolia; requires Node.js 22):

```powershell
Set-Location chain
npm ci   # first time only
npx hardhat test
Set-Location ..
```

Expected result: **38 passing** (31 pre-existing + 7 `RevenueShare` bounded-withdrawal tests in `chain/test/RevenueShareWithdraw.ts`, last verified locally, exit code `0`). The 7 added tests cover `withdrawForDeal` single-deal isolation and swap-and-pop index integrity, `withdrawUpTo` batch limits, 500-credited-deal withdrawals in bounded batches (`withdrawUpTo(50)` and repeated `withdraw()`) staying under block gas limit, cross-function `nonReentrant` reentrancy attempts, pause/unpause across all three withdraw entry points, and zero-balance/zero-credit reverts. CI (`.github/workflows/ci.yml`) runs both `pytest` and `npx hardhat test` (after `npm ci` in `chain/`) on every push and pull request.

### 5.3 Environment configuration (only needed for chain verification, live runs, or chain-enabled API)

Copy `.env.example` to `.env` and fill in only what you need. **Never commit `.env` and never paste private keys, JWTs, or RPC URLs with API keys into tickets or docs.**

| Variable | Required for | Notes |
| --- | --- | --- |
| `SEPOLIA_RPC_URL` | Live runs, `verify_decision.py` (even though read-only), `CHAIN_ENABLED=true` | Sepolia JSON-RPC endpoint (chain ID `11155111`) |
| `AGENT_PRIVATE_KEY` | Live runs (`run_full_demo.py` without `--dry-run`, `demo_escrow_flow.py`), or `CHAIN_ENABLED=true` | Signer key; needs Sepolia ETH for gas and the roles listed below. Never printed or logged by the scripts |
| `PINATA_JWT` | Optional — public IPFS pinning | If set, live runs pin canonical JSON via Pinata (`ipfs://<CID>`) and cache locally. If unset, live runs use local `ipfs://local/<sha256>` storage |
| `PINATA_GATEWAY` | Optional | Preferred gateway base URL tried before public defaults (`gateway.pinata.cloud`, `ipfs.io`, `dweb.link`); local cache is checked before gateways |
| `APPROVER_PRIVATE_KEY` | Live `needs_approval` runs (`run_full_demo.py` without `--auto-only`), unless `--resume` finds `recordApproval` already on-chain | **Required** for live `recordApproval` — **no `AGENT_PRIVATE_KEY` fallback**. Private key of a separate approver wallet (`!=` proposer address) holding `APPROVER_ROLE` on `DecisionLog` with sufficient configured wallet rank. Never printed or logged |
| `APPROVER_ADDRESS` | Only for `chain/scripts/grant-approver-role.ts` | Public address (not a key) of the approver wallet to grant `APPROVER_ROLE` to and set wallet rank `vp` (`3`) in `approver_ranks.json` |
| `APPROVER_ROLE_RANK` | Optional — live `needs_approval` preflight override | Overrides the approver wallet's configured rank in preflight (`none`/`compliance`/`regional_head`/`vp` or `0`–`3`); must be `>=` required approver tier. Off-chain only — does not change on-chain state |
| `APPROVER_RANKS_PATH` | Optional | Path to off-chain approver wallet rank JSON (default `data/approver_ranks.json`, git-ignored, written atomically by `grant-approver-role.ts`) |
| `PAYER_PRIVATE_KEY` | Optional — custom `--payer-address` | Needed only if escrow payer differs from the agent signer wallet |
| `COMPANY_TREASURY_ADDRESS` | Optional | Company beneficiary address (otherwise deterministic label-derived address) |
| `DECISIONS_STORE_DIR` | Optional | Redirects local JSON cache/store writes away from `data/decisions` |
| `CHAIN_ENABLED` | Optional — FastAPI on-chain mode | Defaults to `false` (off-chain SQLite queue + JSONL audit only); `true` enables `recordDecision` / `recordApproval` anchoring on Sepolia |
| `SEPOLIA_PRIVATE_KEY` | Only for `chain/` admin scripts (`hardhat run`) | Deployer/admin wallet holding `DEFAULT_ADMIN_ROLE` on the contracts — not needed by the Python demo scripts |

TLS certificate verification (`verify=True`) is enforced for all outbound HTTPS calls and is never disabled.

### 5.4 Offline end-to-end demo — `run_full_demo.py --dry-run` (recommended first run)

```powershell
python scripts/run_full_demo.py --dry-run
```

- **Zero transactions broadcast and zero RPC or Pinata network calls.** Requires no `.env` keys and runs completely offline.
- Executes all 7 sections: scoring & regional forecast context → milestones & partner share → 8 policy checks → canonical record + local store URI → real `keccak256` hash verification against simulated chain state → escrow/milestone 1 math with exact Solidity integer arithmetic → summary.
- Default selection on the bundled data is `A0284`/`P035` (`needs_approval`, `vp` tier), which also demonstrates the `recordApproval` step in simulation. Add `--auto-only` for a zero-network preview of the `A0015`/`P012` auto-approved path:
  ```powershell
  python scripts/run_full_demo.py --dry-run --auto-only
  ```
- **Local files:** `--dry-run` writes the canonical JSON record to the local content-addressed store (`ipfs://local/<sha256>` under `data/decisions/` by default; existing files are not overwritten and new runs get unique filenames). To keep even that folder clean:
  ```powershell
  $env:DECISIONS_STORE_DIR = Join-Path $env:TEMP "dealchain-decisions"
  python scripts/run_full_demo.py --dry-run
  Remove-Item Env:\DECISIONS_STORE_DIR
  ```
- **Simulated hashes warning:** transaction hashes printed in `--dry-run` are generated locally and explicitly labeled `simulated (dry-run)`. The script prints Etherscan URLs for them only as a table format preview — **those URLs will not resolve to real transactions on Etherscan**.

For presenter-controlled pacing (waits for Enter between sections):

```powershell
python scripts/run_full_demo.py --dry-run --pause
```

### 5.5 Live Sepolia auto-approved demo — `run_full_demo.py --auto-only`

> **This is a LIVE on-chain run, not a simulation.** `python scripts/run_full_demo.py --auto-only` signs and broadcasts real Sepolia transactions for `A0015/P012` (or the highest-scoring auto-approved pair if dataset/config changes) and spends **testnet ETH gas** (no real money, MockUSDC only). It also uploads the decision JSON to Pinata if `PINATA_JWT` is set.

```powershell
python scripts/run_full_demo.py --auto-only
```

What to expect:

- **New identifiers every run (unless `--resume` is passed):** `deal_id` embeds a fresh UTC timestamp (`dealchain:A0015:P012:<new timestamp>`), producing a new `bytes32 dealId`, new `recordHash` (timestamp changes canonical JSON), new IPFS/local URI, and new transaction hashes. `--resume` is the explicit exception: it reuses the checkpoint's original `deal_id`, frozen record (`recordHash`) and `policyVersion`.
- **4 to 6 transactions:** `recordDecision`, `createDeal`, `fund`, and `confirmMilestone` always run on a clean pair; `MockUSDC.mint` runs only if payer balance `< totalAmount` and `MockUSDC.approve` only if current allowance `< totalAmount` (re-runs with leftover balance/allowance skip those steps). `recordApproval` is **not** needed for `--auto-only` (a live non-`--auto-only` `needs_approval` run adds one `DecisionLog.recordApproval` transaction signed by `APPROVER_PRIVATE_KEY`). Each transaction waits for a confirmed receipt; failed receipts raise an error and the script lists all tracked transactions before stopping.
- **Preflight timing:** recorder roles (`RECORDER_ROLE` and active `AgentRegistry` signer) — and, for live `needs_approval` deals, all approver preflights — are checked **before** Section 4 `recordDecision` is broadcast (a failed preflight broadcasts **0** chain transactions; local/IPFS JSON pinning of the canonical record may already have happened off-chain). Approver preflights require: `APPROVER_PRIVATE_KEY` set (no `AGENT_PRIVATE_KEY` fallback), approver wallet address `!=` proposer address (current `recordDecision` signer, on-chain `DecisionRecorded` recorder, checkpoint `proposer_address`, or `AGENT_PRIVATE_KEY` signer address), `hasRole(APPROVER_ROLE, approverWallet) == true` on `DecisionLog`, and configured approver wallet rank (`APPROVER_ROLE_RANK` override or `data/approver_ranks.json` / `APPROVER_RANKS_PATH` entry) `>=` required approver rank (`max(policy required_approver, on-chain requiredApprover)`). `recordApproval` then receives `approver` = approver signer wallet address and uint8 `approverRole` (`--approver-role`, default policy tier) inside `required <= approverRole <= wallet_rank`. Escrow gates (`isApproved` and escrow roles) are checked **before** Section 6 escrow transactions, **after** Section 4 anchoring has already occurred — so a missing escrow role can leave a valid anchored decision on Sepolia with no escrow created yet.
- **Live checkpoints (automatic):** in live mode (never `--dry-run`), the script writes `data/checkpoints/<bytes32 dealId>.json` (git-ignored) after each completed on-chain step (`recordDecision`, `recordApproval` if any, `mint`, `createDeal`, `approve`, `fund`, `confirmMilestone`). Each checkpoint stores the `deal_id` string label, bytes32 `dealId`, `DealIntent` fields, frozen `record`/`policy_decision`, completed steps with tx hashes, public `proposer_address` / `approver_address` (when known), and UTC timestamps; secret fields and env private keys / `PINATA_JWT` values are stripped before writing.

Resuming an interrupted live run:

```powershell
# Pass either the deal_id string label or the 0x bytes32 dealId (printed in the run and checkpoint filename):
python scripts/run_full_demo.py --resume "dealchain:A0015:P012:<original timestamp>"
python scripts/run_full_demo.py --resume 0x<64-hex-bytes32-dealId>
```

How `--resume` behaves:
- **Reads on-chain state as the source of truth:** loads the checkpoint, then reads `DecisionLog.getDecision` and `DealEscrow.getDeal` (`funded`, `released`, `releasedCount`, terms, payer). Steps already done on-chain are skipped — no double `recordDecision`/`recordApproval`, no double `createDeal`, no double `fund` (`AlreadyFunded` is avoided by checking `funded` first), no double `confirmMilestone`. If the chain is ahead of the checkpoint (e.g. a crash right after confirmation), it still skips the already-confirmed step.
- **Keeps the same deal identity:** reuses the checkpoint's `deal_id`, frozen `record` and `policy_decision`, so `dealId`, `recordHash` and `policyVersion` stay identical. Section 5 verification runs normally (live `chain_client.get_decision` read and 3-check PASS gate) before remaining Section 6 steps proceed; Section 7 lists prior-attempt tx hashes (marked `on-chain (prior run)`) alongside any new txs.
- **Aborts before sending transactions on contradiction:** if the checkpoint and chain disagree (e.g. checkpoint says `fund` completed while chain says `funded=false`, `recordHash`/`uri`/terms mismatch, tampered checkpoint `record` whose keccak256 no longer matches, Rejected decision, or cancelled/disputed deal), the script exits non-zero with a mismatch explanation and broadcasts **zero** new transactions. `--resume` cannot be combined with `--dry-run`.
- **Approver preflight on `--resume` is gated on remaining work:** `APPROVER_PRIVATE_KEY` (plus `APPROVER_ROLE` `hasRole`, wallet-rank, and proposer != approver checks) is required only when `recordApproval` is still needed on-chain. If `recordApproval` already succeeded on-chain, `--resume` skips it and does **not** require `APPROVER_PRIVATE_KEY`. If `recordDecision` is already on-chain but `recordApproval` is not, proposer identity is resolved from on-chain `DecisionRecorded` sender / checkpoint `proposer_address` / `AGENT_PRIVATE_KEY` signer address and still must differ from the approver address.

Live prerequisites and role grants:

| Requirement | How it is checked / satisfied |
| --- | --- |
| `.env` has `SEPOLIA_RPC_URL` and `AGENT_PRIVATE_KEY` (funded with Sepolia ETH) | Loaded via `python-dotenv` (`override=False`, so already-set shell env vars take precedence) |
| `RECORDER_ROLE` on `DecisionLog` and `isActiveSigner(signer) = true` on `AgentRegistry` | Preflighted in Section 4 before `recordDecision` |
| `DEAL_MANAGER_ROLE` and `CONFIRMER_ROLE` on `DealEscrow` | Preflighted in Section 6 before `createDeal` / `confirmMilestone` |
| `DealEscrow` holds `ESCROW_ROLE` on `RevenueShare` | Checked in Section 6 `escrow_role_checks` (configured at deployment) |
| `APPROVER_PRIVATE_KEY` of a **separate** wallet (`!=` proposer address) holding `APPROVER_ROLE` on `DecisionLog`, with configured wallet rank `>=` required approver (only for non-`--auto-only` `needs_approval` picks while `recordApproval` is not yet on-chain) | Preflighted in Section 4 **before** `recordDecision` broadcasts: key set (no `AGENT_PRIVATE_KEY` fallback), proposer != approver address, `hasRole(APPROVER_ROLE)` true, wallet rank from `APPROVER_ROLE_RANK` or `data/approver_ranks.json` >= required tier. Default non-`--auto-only` pick is `A0284`/`P035` (`needs_approval`, `vp` = rank `3`) |

If you are the deployer admin (`SEPOLIA_PRIVATE_KEY` in `.env` or shell environment holding `DEFAULT_ADMIN_ROLE`), the Hardhat admin scripts grant the default agent wallet `0x54c7e764549003fa1181bde620aede3aa0b367e9` (and `APPROVER_ROLE` to any `APPROVER_ADDRESS` you supply):

```powershell
Set-Location chain
npm ci   # first time only, requires Node.js 22

npx hardhat run scripts/grant-agent-role.ts --network sepolia    # RECORDER_ROLE on DecisionLog
npx hardhat run scripts/register-agent.ts --network sepolia      # registers agent + active signer in AgentRegistry
npx hardhat run scripts/grant-escrow-roles.ts --network sepolia  # DEAL_MANAGER_ROLE + CONFIRMER_ROLE on DealEscrow

# Optional: only for live needs_approval (non --auto-only) runs. Use a SEPARATE wallet from the agent/proposer:
$env:APPROVER_ADDRESS = "0xYourSeparateApproverWallet"
npx hardhat run scripts/grant-approver-role.ts --network sepolia # APPROVER_ROLE on DecisionLog + wallet rank vp (3) in approver_ranks.json
Remove-Item Env:\APPROVER_ADDRESS

Set-Location ..
```

Notes on admin scripts (from their source):
- `grant-agent-role.ts` and `register-agent.ts` target the hardcoded default agent `0x54c7e764549003fa1181bde620aede3aa0b367e9` (no `--agent` CLI override).
- `grant-escrow-roles.ts` also verifies `ESCROW_ROLE` on `RevenueShare` for `DealEscrow` and accepts a custom agent wallet via `AGENT_ADDRESS` env var (e.g. `$env:AGENT_ADDRESS = "0xYourWallet"`). Note: Hardhat 3 `hardhat run` does **not** forward extra CLI flags such as `-- --agent`, so pass options via environment variables.
- `grant-approver-role.ts` is idempotent and requires `APPROVER_ADDRESS` (valid non-zero address). It loads root `.env` without overriding shell env (`override: false`), cross-checks chain ID `11155111` and on-chain `APPROVER_ROLE` hash / `MAX_APPROVER_ROLE = 3`, checks `hasRole` first (skips `grantRole` if already granted, otherwise sends one `grantRole` from the `DEFAULT_ADMIN_ROLE` deployer and waits for a successful receipt), verifies `hasRole == true` afterwards, and prints plain Etherscan URLs (`https://sepolia.etherscan.io/tx/...`). It never prints private keys.
- **Approver rank is off-chain config + the on-chain `approverRole` argument (no on-chain per-wallet rank setter exists):** `DecisionLog` has **no** `setApproverRank` function and no per-wallet rank mapping — its real on-chain rank check is `uint8 approverRole` in `recordApproval(bytes32,address,uint8,bool,bytes32)`, checked against `MAX_APPROVER_ROLE (3)` and `decision.requiredApprover`. So `grant-approver-role.ts` writes `<ApproverAddress> -> {rank: 3, label: "vp"}` to git-ignored `data/approver_ranks.json` (atomic write; path override via `APPROVER_RANKS_PATH`; existing wallets preserved; unreadable/corrupt JSON aborts before any transaction). `run_full_demo.py` reads that wallet rank in preflight (or `APPROVER_ROLE_RANK` override) and passes the selected `--approver-role` tier as the uint8 `approverRole` argument to `recordApproval`.
- After granting, put the separate approver wallet's key in `.env` as `APPROVER_PRIVATE_KEY` (never commit `.env`, never set it equal to `AGENT_PRIVATE_KEY` — proposer and approver must be different addresses). Manual alternative for the role grant: `DEFAULT_ADMIN_ROLE` can call `DecisionLog.grantRole(0x408a36151f841709116a4e8aca4e0202874f7f54687dcb863b1ea4672dc9d8cf, <approverWallet>)` on `https://sepolia.etherscan.io/address/0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4#writeContract`, and then you must also supply the wallet's rank for preflight via `APPROVER_ROLE_RANK` (e.g. `vp`) or an entry in `data/approver_ranks.json`.

Optional — **deploying a new v2 `RevenueShare` + `DealEscrow` pair** (`chain/scripts/deploy-v2-escrow-revenue.ts`): contracts are non-upgradeable, so the bounded-withdrawal `RevenueShare.sol` changes only take effect on-chain via a newly deployed pair. The script reuses the existing v1 `MockUSDC` and `DecisionLog` from `chain/deployments/sepolia.json` (read-only), deploys a new `RevenueShare(mockUSDC)` and `DealEscrow(mockUSDC, decisionLog, newRevenueShare)` from the deployer wallet (`SEPOLIA_PRIVATE_KEY`, which gets `DEFAULT_ADMIN_ROLE` on both new contracts), grants `ESCROW_ROLE` on the new `RevenueShare` to the new `DealEscrow` and `DEAL_MANAGER_ROLE` + `CONFIRMER_ROLE` on the new `DealEscrow` to `AGENT_ADDRESS` (default `0x54c7e764549003fa1181bde620aede3aa0b367e9`), verifies `hasRole == true`, and writes a **separate** `chain/deployments/sepolia-v2.json` with `"v1"` (all old addresses) and `"v2"` (new pair) sections. It refuses to write `sepolia.json` or `chain/ignition/**`, and refuses to overwrite an existing output file unless `DEPLOY_V2_FORCE=1`. **Status: added and exercised locally on an in-memory simulated EVM only — it has NOT been run against Sepolia, and no v2 contracts are deployed yet.**

```powershell
Set-Location chain
npx hardhat compile
# Broadcasts to Sepolia — run manually only if you intend to deploy and pay Sepolia gas:
npx hardhat run scripts/deploy-v2-escrow-revenue.ts --network sepolia
# Optional custom agent wallet / output path (Hardhat 3 run uses env vars, not -- flags):
$env:AGENT_ADDRESS = "0xYourAgentWallet"
npx hardhat run scripts/deploy-v2-escrow-revenue.ts --network sepolia
Remove-Item Env:\AGENT_ADDRESS
Set-Location ..
```
- Using the v2 pair from Python afterwards: `EscrowClient(addresses_path="chain/deployments/sepolia-v2.json")` (top-level `MockUSDC`, `DecisionLog`, `RevenueShare`, `DealEscrow` keys match `EscrowClient`'s schema). Default scripts (`run_full_demo.py`, `verify_decision.py`, API) keep reading `chain/deployments/sepolia.json` (v1). **v1 escrows and v1 `RevenueShare` credits are not migrated to v2** — unwithdrawn credits on v1 `RevenueShare` (`0x2fb1986F4CC6Ee6aD7B440390E42e7b6583BA607`) must still be withdrawn on v1.

### 5.6 Other entry points (useful context, not required for the main demo)

- **Standalone verification CLI:** `python scripts/verify_decision.py <deal_id>`, `--latest`, and `--tamper`. Exit code `0` on `PASS`, `1` on `FAIL`. `--latest` picks the most recently modified local JSON file in the store, reads `deal_id` from it (or derives the default hash-based ID) to look up `DecisionLog` on-chain, and hashes the **local file** (`ipfs://local/<stem>` lookup) rather than fetching by the on-chain `uri` — so `--latest` is for inspecting local store state, whereas passing an explicit `<deal_id>` fetches by the on-chain `uri`. Dry-run records have no on-chain anchor, so `--latest` on one fails with `DecisionNotFound`.
- **Escrow-only flow for an already-anchored approved decision:** `python scripts/demo_escrow_flow.py --deal-id "<original deal_id string or 0x bytes32>"` (live Sepolia; creates, funds, and releases one milestone — pass `--milestone-index` to choose a later in-order milestone, default `0`).
- **FastAPI service (`api/main.py`):**

  ```powershell
  uvicorn api.main:app --reload
  # Swagger UI: http://127.0.0.1:8000/docs
  ```

  Endpoints: `GET /health`, `POST /deals/propose`, `GET /approvals/pending?role=vp`, `POST /approvals/{id}/approve`, `POST /approvals/{id}/reject`, `GET /audit`. With default `CHAIN_ENABLED=false`, everything runs off-chain against a local SQLite queue (`data/approvals.sqlite`, override `APPROVALS_DB_PATH`) and JSONL audit log. With `CHAIN_ENABLED=true`, proposal/approval/reject endpoints also pin JSON and broadcast `recordDecision` / `recordApproval` to Sepolia. **The API does not create or fund escrows** — settlement is exercised by `run_full_demo.py` or `demo_escrow_flow.py`.
- **Web dashboard:** `dashboard/` exists as an empty directory — **no front-end web UI is implemented in this prototype**.

---

## 6. Honest limitations

Read this section alongside any demo. Nothing below is a minor footnote — these boundaries define what DealChain is today.

1. **Synthetic data and illustrative policy/KPI assumptions.**
   - Inputs are synthetic CSVs generated by `data/generate_data.py` (300 accounts, 40 partners with synthetic `kyc_status`, tiers, win rates, and deal history). No real customers, contracts, or CRM records are used.
   - Commercial mappings are prototype assumptions, not calibrated pricing strategy: revenue band → deal value (`<1M` → `$20,000` up to `>1B` → `$600,000`), Platinum → `25%` partner share (`bronze 10%`, `silver 15%`, `gold 20%`), and score-driven discount `min(15%, combined_score × 15%)`. Note that tying *larger discounts* to *higher* scores is a toy formula, not a margin-maximizing pricing model.
   - `policy.json` thresholds (`10%` auto discount, `15%` max discount with approval, `$50k` / `$250k` approval tiers, `30%` partner share cap, `35%` concentration cap, `40` minimum combined score) are illustrative examples, and `blocked_regions` (`XX-RESTRICTED`, `YY-EMBARGOED`) are **placeholder strings — not a real sanctions or embargo list**. `kyc_status` is a static CSV column, not a KYC/KYB check.
   - All KPI baselines and targets in `docs/01-business-brief.md` (e.g., approval cycle `12 → ≤4` business days, dispute rate `8% → ≤2%`, settlement `45 → ≤2` days, audit retrieval `3 days → <5 min`, compliance `70% → ≥98%`, reconciliation `40 → ≤8 h/month`) are **illustrative assumptions, never measured results**. Similarly, the 96-second `A0015/P012` on-chain span measures scripted transaction confirmation on pre-staged data — milestone 1 was released seconds after funding by a script role, not after real contract negotiation, delivery, or customer acceptance.

2. **Testnet MockUSDC is valueless; no real funds or banking rails move.**
   - `MockUSDC` is a test ERC-20 on Sepolia with an **unpermissioned public `mint` faucet** (`MockUSDC.mint` has no role check). Anyone can mint arbitrary amounts at zero cost. It has no peg, backing, redemption, or issuer obligation.
   - Real USDC behaves very differently (no public mint, issuer-level freeze/blacklist/pause controls, real liquidity and regulatory constraints). Passing on MockUSDC says nothing about legal or operational readiness for real USDC or fiat.

3. **The agent is advisory; demo roles and keys are concentrated.**
   - `DealIntent` and `score_snapshot` are advisory recommendations; the deterministic policy engine proposes routing, and in `auto_approved` cases the system itself writes `status = AutoApproved` without any human review of that specific deal.
   - In `run_full_demo.py`, a single wallet (`AGENT_PRIVATE_KEY`) acts as decision recorder, escrow `DEAL_MANAGER_ROLE`, milestone `CONFIRMER_ROLE`, and `payer` by default — so in the demo the same party creates the deal, funds it with faucet tokens, confirms its own milestone, and releases funds. For live `needs_approval` runs, `recordApproval` must be signed by a separate `APPROVER_PRIVATE_KEY` wallet (the script preflights proposer != approver address, `hasRole(APPROVER_ROLE)`, and configured wallet rank >= required tier), but that approver is still a raw EOA key supplied by whoever runs the demo — not an independent human identity system. This proves contract mechanics, **not** real-world segregation of duties between Sales, Deal Desk, Finance, and the customer.
   - Private keys are read from `.env` as raw EOA keys — no KMS/HSM signing, no multisig threshold custody, no hardware wallets, no key rotation or recovery workflow.
   - **On-chain `DecisionLog` trusts the recorder's `status`, `requiredApprover`, and `policyVersion` inputs:** `recordDecision` stores the `status`, `requiredApprover`, and `policyVersion` passed by the caller (it only rejects initial `Status.Approved` and `requiredApprover > 3`). These three struct fields are **separate arguments — they are not hashed into `recordHash`** and the contract **does not recompute `policy.json` rules on-chain**. A compromised or misconfigured `RECORDER_ROLE` signer could therefore record `status = AutoApproved` (making `isApproved` true immediately) with `requiredApprover = 0` for a non-compliant JSON intent.
      - **The verifier now checks hash, status, and policy version off-chain, but the contract still trusts the recorder.** `verify_decision.py` and `run_full_demo.py` Section 5 return FAIL unless the recomputed hash matches `recordHash`, the on-chain status is consistent with the JSON's `policy_decision`, and the on-chain `policyVersion` matches the JSON's `policy_version`. The `DecisionLog` contract itself does not recompute policy rules on-chain, so a compromised recorder key could still anchor a misleading record with a matching hash. Closing that fully needs on-chain policy enforcement or multi-party attestation (a Phase 1 roadmap item below).

4. **Local-cache verification is what was demonstrated here; public IPFS retrieval is not guaranteed.**
   - Both `verify_decision.py` and `run_full_demo.py` Section 5 read `recordHash` and `uri` live from `DecisionLog` via `SEPOLIA_RPC_URL`, then resolve the JSON **from the local cache first** (`data/decisions/` or `DECISIONS_STORE_DIR`) and only fall back to IPFS gateways if no cached copy is found. The `source` row tells you which happened (`local cache` vs a gateway URL).
   - Cryptographic integrity still holds regardless of source: `keccak256(canonical_json(fetched))` must equal on-chain `recordHash`, so editing a local cache file causes `FAIL` (demonstrated by `--tamper`). What `source = local cache` does **not** prove is that an independent third party without that cache file can retrieve the record.
   - On this machine on 30 Dec 2026, `verify_decision.py` for `A0015/P012` returned `PASS` with `source = local cache`, while direct HTTPS GETs (`verify=True`) to `https://gateway.pinata.cloud`, `https://ipfs.io`, and `https://dweb.link` all failed with `SSLError` (consistent with TLS-intercepting network proxy policy on this machine). Public IPFS gateway retrieval was therefore **not** successfully demonstrated end-to-end from here.
   - `data/decisions/` is git-ignored. On a fresh clone without the local cache file, `verify_decision.py` must fetch `ipfs://QmRhj5soZEoZLxCb4T8u2azqL7Lc3vpjqPCGEKu6jvQLdB` from a working public IPFS gateway, which depends on gateway availability, Pinata pinning persistence, and the client network's CA trust store. TLS `verify=True` is never weakened to work around proxy errors.
   - Without `PINATA_JWT` (and always in `--dry-run`), records use `ipfs://local/<sha256>`, which is **purely local storage** — nothing is uploaded to IPFS or any external network.

5. **No legal enforceability and no legal-contract linkage.**
   - Writing a `recordHash`, `approver` metadata, and `approvalHash` to `DecisionLog` is a cryptographic timestamp commitment, **not** a qualified electronic signature under eIDAS/ESIGN, not a signed amendment to an MSA, and not a legally constituted escrow agreement.
   - `DealIntent` and `MilestoneIntent.description` strings ("Contract execution & partner onboarding", etc.) are not tied to a DocuSign/CLM-executed contract document hash. `DealEscrow` stores only `milestoneBps` — **not milestone descriptions or acceptance criteria** — so on-chain index `0` releases money when `CONFIRMER_ROLE` calls `confirmMilestone`, regardless of whether a legal deliverable was met.
   - Commercial contracts, limitation-of-liability treatment, dispute jurisdiction, accounting treatment, and cross-border tax/regulatory compliance have not been reviewed by Legal, Tax, or Finance.

6. **Smart contracts are unaudited, with prototype governance and beneficiary limits.**
   - **No independent security audit** has been performed on `DecisionLog.sol`, `DealEscrow.sol`, `RevenueShare.sol`, or `AgentRegistry.sol`, and no formal verification has been done. Use of OpenZeppelin libraries and passing unit/Hardhat tests reduces common bug classes; it is **not** an audit or a production-readiness guarantee.
   - **Deterministic demo beneficiary addresses have no private keys.** By default, `partner_address = deterministic_address("dealchain:partner:" + partner_id)` and `company_address = deterministic_address("dealchain:company:treasury")` (unless overridden or `COMPANY_TREASURY_ADDRESS` set). They are hashes of public strings truncated to 20 bytes — **nobody can sign from them**, so credits sent there can never be withdrawn. This also means `--partner-address` / `--company-address` are not validated for wallet ownership before funds are credited.
   - **Partner cannot directly freeze a disputed deal on-chain today:** `DealEscrow.raiseDispute` requires `msg.sender == deal.payer` or `DEAL_MANAGER_ROLE` — a beneficiary partner (whose default address isn't even the payer) **cannot call `raiseDispute`** without going through the company/payer.
   - **No refunds after any release:** `_cancelAndRefund` reverts `CannotRefundAfterRelease` whenever `releasedTotal > 0`. Disputes arising after milestone 1 can freeze remaining releases, but already-released funds cannot be clawed back or partially refunded by the contract.
   - **Powerful central admin / pauser levers:** `DEFAULT_ADMIN_ROLE` can grant roles, resolve disputes (`cancelAndRefund`), cancel deals (pre-release), and pause `DealEscrow`; `PAUSER_ROLE` can pause `RevenueShare`, which **blocks `RevenueShare.withdraw()`** and halts partner access to credited balances while paused (`withdraw()` is `whenNotPaused`). Separately, `MockUSDC` has its own `PAUSER_ROLE` (`pause()`/`unpause()`) whose `_update` override is `whenNotPaused` — pausing MockUSDC **blocks all token transfers and mints**, halting `fund`, milestone `deposit`, refunds, and `withdraw()` payouts simultaneously. On `DealEscrow` itself, `pause()` is `DEFAULT_ADMIN_ROLE` and blocks `fund`/`confirmMilestone`/`cancelDeal` (`whenNotPaused`), while `createDeal`, `raiseDispute`, and `resolveDispute` lack `whenNotPaused` (disputes can still be raised and resolved on `DealEscrow` while it is paused, and dispute-resolution refunds succeed provided `MockUSDC` itself is not paused, since token transfers always check `MockUSDC`'s own pause state). `APPROVER_ROLE` in `DecisionLog` is a generic role (not per-human wallet-bound identities); on-chain `recordApproval` checks `onlyRole(APPROVER_ROLE)` on `msg.sender` but writes the caller-supplied `approver` address argument into storage (it does not require `approver == msg.sender`). In `agent/chain_client.py`, if `approver`/`approver_address` is not a valid non-zero Ethereum address (e.g. a human name), it substitutes the signer wallet address on-chain and commits the label inside `approvalHash` — and the contract stores `approvalHash` without verifying how it was derived. `run_full_demo.py` live mode explicitly passes `approver_address` = the `APPROVER_PRIVATE_KEY` signer wallet (so on-chain `approver` is that wallet) and enforces proposer != approver and configured wallet rank >= required tier in **off-chain preflight only** — neither proposer/approver inequality nor per-wallet rank membership is enforced by the `DecisionLog` contract itself.
   - **Withdrawal batching and the v1 vs local-source `RevenueShare` gap:** on the **deployed Sepolia v1** `RevenueShare` (`0x2fb1986F4CC6Ee6aD7B440390E42e7b6583BA607`, still the address in `chain/deployments/sepolia.json`), `withdraw()` sweeps the caller's entire balance in one call and loops unboundedly over `_dealsByBeneficiary[msg.sender]` to clear `withdrawable` — a beneficiary accumulating a very large number of credited deals between withdrawals faces linearly growing gas that could exceed block gas limits, and v1 has **no** `withdrawForDeal` or `withdrawUpTo` on-chain. The **local source** `chain/contracts/RevenueShare.sol` bounds `withdraw()` to at most `MAX_WITHDRAW_BATCH` (`100`) tracked deals per call and adds `withdrawForDeal(bytes32)` (O(1) index-mapped swap-and-pop removal of just that deal) and `withdrawUpTo(uint256)` (at most `maxDeals` entries), all `nonReentrant`, `whenNotPaused` and emitting `Withdrawn` (and `NothingToWithdraw` on zero payout). Trade-offs of the local change: a caller with more than `100` tracked deals calling `withdraw()` now gets paid for that batch's credits per call and must call again (or use `withdrawUpTo` / `withdrawForDeal`) until `balanceOf` is `0`, and `withdrawUpTo` pops from the end of the tracking array rather than chronological order. Because contracts are non-upgradeable, these source changes only apply to a **newly deployed** `RevenueShare` pair (see the optional v2 deploy script in Section 5); they do not retroactively fix v1, are unaudited like the rest of the prototype, and v2 starts with fresh accounting unrelated to existing v1 credits.
   - **Non-atomic multi-transaction flow:** `run_full_demo.py` and `api/main.py` (`CHAIN_ENABLED=true`) execute off-chain state updates and on-chain transactions sequentially, not atomically. In the API's `_decide`, the local approval action executes **before** the Sepolia `recordApproval` broadcast — if the chain call fails, the API returns HTTP 502 after local queue state has already changed, requiring manual reconciliation. Similarly, `run_full_demo.py` stops on the first failing step and reports prior tx hashes rather than rolling back earlier on-chain steps.

7. **Confidentiality, data privacy, and integration gaps.**
   - **Public IPFS exposure:** when `PINATA_JWT` is set, the *entire* canonical JSON — `account_id`, `partner_id`, `value_usd`, `discount_pct`, `partner_share_pct`, scores, and rationale text — is pinned to IPFS retrievable via public gateways by anyone who obtains the CID. Pinning wraps content for Pinata's API but returns a standard public `ipfs://<CID>`; gateway GETs send **no JWT** and have no access control.
   - **Linkable on-chain metadata:** `dealId` is `keccak256` of `dealchain:<account_id>:<partner_id>:<timestamp>` — low-entropy and guessable by insiders who know an account/partner pair and approximate time. `uri` (including the IPFS CID) and `policyVersion` are stored in public chain state and events, linking the public chain record to the public IPFS JSON. Never put personal data (GDPR-scope PII) in `DealIntent` or rationale strings.
   - **No enterprise integrations or UI:** no CRM/ERP/CLM connectors, no IAM/SSO identity binding (`proposed_by` and `approver` in the API are free-text strings checked only for inequality and non-emptiness), no real KYC/AML/sanctions providers, no tax/withholding handling, and no web dashboard (`dashboard/` is empty).

**Bottom line:** DealChain is a working **testnet prototype** demonstrating deterministic policy gating, tamper-evident decision anchoring, approval-gated escrow, and automated revenue-share splits. It is **not production-ready** and is not approved for real funds, real customer data, or legally binding transactions.

---

## 7. Roadmap (gated, not date-promised)

Advancement between phases is governed by explicit sign-off gates — security, Legal, Compliance, Finance/Tax, and executive sponsors — not by a calendar date.

### Phase 1 — Prototype completeness on testnet (synthetic data only; current stage → hardening)
- Use real, externally held testnet wallets for partner and treasury beneficiaries (`--partner-address`, `--company-address`, `COMPANY_TREASURY_ADDRESS`) and execute a verified `RevenueShare.withdraw()` end-to-end so wallet balances change on-chain.
- Make both `verify_decision.py` and `run_full_demo.py` Section 5's pass/fail gate (`ok`) fail unless on-chain `policyVersion`, `status`, and `requiredApprover` match `policy_version`, `policy_decision.status`, and `policy_decision.required_approver` inside the hash-verified JSON (closing the recorder-trust gap at the verification layer, alongside contract checks where feasible).
- Demonstrate third-party retrieval via a reliable, TLS-verifiable IPFS path (e.g., dedicated/authenticated Pinata gateway or pinned multi-provider setup) from a clean environment without local cache.
- Make deal execution state machine explicit: `run_full_demo.py` live mode now persists per-step tx hashes/statuses to `data/checkpoints/<bytes32>.json` and supports chain-reconciled `--resume` (without starting a new timestamped `deal_id`); extend explicit state-machine persistence and on-failure reconciliation of API SQLite approval state (`data/approvals.sqlite`) with chain transaction receipts to the API service.
- Enforce stricter input validation (`partner_address`/`company_address` explicitly configured non-burn addresses, reject zero/burn/label-only addresses in non-demo config); build a minimal read-only role-scoped review UI only after core semantics are fixed.

### Phase 2 — Smart-contract security, custody, and audit *(Gate: independent security audit passed + remediation verified)*
- Independent audit of all four business contracts (`DecisionLog`, `AgentRegistry`, `DealEscrow`, `RevenueShare`) plus invariant/fuzz/property testing (milestone bps sum, split bps sum, conservation of funds `fundedAmount = escrow balance delta + released`, `partner + company credits == released`, non-double release, dispute state transitions).
- Contract design review for post-release dispute handling (partial refunds, clawback windows, milestone-level escrow separation), partner-initiated dispute rights, on-chain binding between `policy_version`/calculated terms and allowed `status` (or signed policy-engine attestations with quorum), and real-USDC issuer behaviors (handling token-level pause/blacklist reverts safely in refund and withdrawal paths).
- Replace raw `.env` private keys with KMS/HSM or hardware-backed signing and multisig governance (`DEFAULT_ADMIN_ROLE` held by a multisig such as Safe with timelock on role grants); enforce least-privilege separation between recorder, approver, deal-manager, confirmer, payer, and pauser roles.

### Phase 3 — Privacy architecture, multi-party attestation, and enterprise identity *(Gate: InfoSec + Legal/Compliance architecture approval)*
- Move away from public IPFS for commercial terms: encrypted payloads with key management and selective disclosure, private/authenticated gateways, or a permissioned EVM network / enterprise L2 — evaluate alongside the simpler alternative of **keeping all cash settlement in existing regulated bank/ERP rails and using a ledger only for hash-committed approval evidence**.
- Multi-party milestone attestation (e.g., customer acceptance reference + partner signature + internal confirmer via multisig/threshold `CONFIRMER_ROLE`, or verified delivery-oracle attestation) with a defined acceptance/dispute window before funds release and binding SLA for dispute resolution.
- Bind identities to corporate IAM/SSO (OIDC/SAML, role claims from HR/IAM groups mapped to `compliance` / `regional_head` / `vp` and chain roles), cryptographic wallet-signature / EIP-712 typed-data signing for human approvals instead of label strings, and explicit anti-splitting / cumulative-exposure policy rules.

### Phase 4 — Enterprise integration, compliance, and Finance/Tax readiness *(Gate: Legal, Compliance, Privacy, Tax & Controller written sign-off)*
- Bidirectional integration with CRM (opportunity/account data and approval sync), CPQ/pricing, CLM/e-signature (link exact executed contract hash to `recordHash`/`dealId`), and ERP/AP subledgers (accruals, commission expense recognition, gross-vs-net principal/agent assessment, reconciliation).
- Real KYC/KYB/AML and sanctions screening of counterparties and payout wallet addresses (including ongoing wallet screening where digital assets touch treasury), jurisdiction-specific policy packs, and cross-border tax handling (VAT/GST, withholding tax on partner commissions).
- Data protection and retention program (DPIA, GDPR minimization/erasure strategy — which requires keeping personal data off immutable chains entirely — retention schedules, and auditable legal hold).

### Phase 5 — Narrow, capped, human-gated pilot *(Gate: executive go/no-go after Phases 2–4; only if business case survives measured baseline study)*
- First, run an **internal measurement study** on historical deal-desk and AP data to replace all illustrative KPI baselines with measured baselines before committing ROI numbers.
- Start with **one narrow deal class in one jurisdiction, low per-deal and aggregate caps, mandatory human approval (`auto_approved` disabled for real value), pause runbooks and incident drills**, and parallel-run reconciliation against ERP/AP before trusting automated settlement.
- Any choice of settlement asset or rail (bank transfer, regulated stablecoin on a permissioned/approved network, or off-chain bank settlement with on-chain evidence only) is a separate Legal/Treasury/Compliance decision — **not assumed to be public-mainnet USDC on today's contracts**.

---

## 8. Repository map and documentation note

| Area | Paths |
| --- | --- |
| Agent logic (deterministic) | `agent/scoring.py`, `agent/forecast.py`, `agent/territory.py`, `agent/structuring.py`, `agent/policy.py`, `agent/models.py`, `agent/data_access.py` |
| Narrative / brief (LLM optional) | `agent/llm.py`, `agent/brief.py` |
| Approvals, audit, storage | `agent/approvals.py` (SQLite SoD queue), `agent/audit.py` (canonical JSON + hashes), `agent/storage.py` (Pinata IPFS + local cache + gateways) |
| Chain clients | `agent/chain_client.py` (`DecisionLogClient`, `EscrowClient`, `keccak_decision_hash`, `intent_to_escrow_terms`, `explorer_tx_url`) |
| FastAPI service | `api/main.py` (`CHAIN_ENABLED` gate) |
| Smart contracts & Hardhat project | `chain/contracts/` (`DecisionLog.sol`, `DealEscrow.sol`, `RevenueShare.sol`, `AgentRegistry.sol`, `MockUSDC.sol`), `chain/test/`, `chain/scripts/` (admin role grants), `chain/deployments/sepolia.json` |
| Scripts | `scripts/run_full_demo.py`, `scripts/verify_decision.py`, `scripts/demo_escrow_flow.py`, `scripts/record_sample_decision.py` |
| Tests & CI | `tests/` (225 Python tests), `.github/workflows/ci.yml` (`pytest` + Hardhat `npx hardhat test`), `chain/test/` (38 Hardhat tests) |
| Data (synthetic) | `data/generate_data.py`, `data/accounts.csv`, `data/partners.csv`, `data/deals.csv`, `data/milestones.csv`, `data/policy.json` |

**Documentation note:** `docs/01-business-brief.md` through `docs/07-contracts-spec.md` include early design proposals (several carry "Status: design proposal" headers) and use some design-stage function names such as `createEscrow`, `attestMilestone`, or `addApproval`. **This README and `docs/EXECUTIVE_WALKTHROUGH.md` describe the implemented code and deployed contracts**, whose actual entry points are:
- `DecisionLog`: `recordDecision`, `recordApproval`, `getDecision`, `isApproved`
- `DealEscrow`: `createDeal`, `fund`, `confirmMilestone`, `raiseDispute`, `resolveDispute`, `cancelDeal`, `getDeal`
- `RevenueShare` (deployed v1): `configureSplit` (called internally by `DealEscrow`), `deposit` (called by `DealEscrow`), `withdraw` (called by beneficiary), `withdrawable`, `balanceOf` — plus, in the updated **local source only** (not yet deployed), `withdrawForDeal(bytes32)`, `withdrawUpTo(uint256)` and `trackedDealCount(address)` (and `withdraw()` bounded to `MAX_WITHDRAW_BATCH = 100` deals per call)

For a presenter-ready walkthrough, 10 executive Q&As, and the 3 core business metrics to track, see **[`docs/EXECUTIVE_WALKTHROUGH.md`](docs/EXECUTIVE_WALKTHROUGH.md)**.
