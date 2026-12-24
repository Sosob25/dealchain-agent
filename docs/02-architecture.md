# DealChain Agent — Architecture

**Companion to `01-business-brief.md` · v1 testnet prototype · Status: design proposal**
*This describes a synthetic-data prototype. It is **not production ready**: no real funds, customer data, partner KYC, legal enforceability, or mainnet deployment are in scope.*

---

## 1. Four-layer design

The architecture separates *what users see*, *what the AI proposes*, *what is permitted*, and *what is trustworthily recorded*. Executives get clear accountability boundaries; engineers get clean module seams.

| Layer | Purpose | Components | Executive guarantee |
| --- | --- | --- | --- |
| **Experience** | Role-scoped interaction and review | Streamlit Dashboard, Human approval queue | Every persona sees only their deal data and approvals; no hidden decisions |
| **Intelligence** | Advisory deal analysis | LLM Agent (scoring, forecast, deal structuring), CRM/SQLite, IPFS documents | Recommendations cite their inputs; the agent **never** signs or settles |
| **Governance** | Deterministic guardrails and authority | Policy Engine (limits, tiers, KYC), Human approval queue | Rules, not prompts, decide what may proceed and who must approve |
| **Trust** | Non-repudiation and programmable settlement | Signer service, AgentRegistry, DecisionLog, DealEscrow, RevenueShare, Partner wallets | Shared append-only evidence and escrowed, automatic partner payouts |

**Key boundary:** the LLM proposes; the Policy Engine disposes; the Signer service records; smart contracts settle.

## 2. System flowchart

```mermaid
flowchart LR
  U[VP / Partnerships Head / Finance] --> D[Streamlit Dashboard]
  D --> A[FastAPI Backend]
  A --> G[LLM Agent: scoring, forecast, deal structuring]
  G --> P[Policy Engine: limits, tiers, KYC]
  P -->|within policy| S[Signer service]
  P -->|exception| H[Human approval queue]
  H --> S
  S --> C1[AgentRegistry]
  S --> C2[DecisionLog]
  S --> C3[DealEscrow]
  C3 --> C4[RevenueShare]
  C4 --> PT[Partner wallets]
  G --> DB[(CRM data / SQLite)]
  A --> IPFS[(Documents: hash only on-chain)]
```

## 3. Component table

| Component | Responsibility | Technology (v1 prototype) | Owner persona |
| --- | --- | --- | --- |
| Streamlit Dashboard | Deal intake, deal package review, approvals, status and audit/dispute view; role-scoped | Streamlit | Global VP Sales, Head of Partnerships, Finance |
| FastAPI Backend | Orchestration, auth/RBAC, document hash calculation, API boundary to agent and chain | Python / FastAPI | Platform operator (serving Sales, Finance, Legal/Compliance) |
| LLM Agent | Deal scoring, forecast, discount/milestone structuring, cited rationale | LLM with structured-output and retrieval over synthetic CRM/docs | Head of Partnerships (advisory; output governed by Policy Engine) |
| Policy Engine | Deterministic evaluation of discount caps, deal-size limits, approval tiers, synthetic KYC flags | Python rules engine, versioned rule set | Legal/Compliance + Finance |
| Human approval queue | Exceptions and high-value approvals; captures approver identity, decision, rationale | FastAPI task queue + dashboard views | Global VP Sales, Finance, Legal/Compliance by tier |
| Signer service | Only component holding signing keys; anchors decisions and creates/funds escrow via allowlisted contracts | Python service, testnet key in operator secret store | Platform operator (accountable to Finance & Legal/Compliance) |
| CRM data / SQLite | Synthetic accounts, partner master, historical deal and pricing data | SQLite seed data / CRM-shaped schema | Global VP Sales |
| Documents (IPFS) | Off-chain storage of order forms, term sheets, MSA drafts; SHA-256 hash anchored on-chain | IPFS (private/local pin in v1) | Legal/Compliance |
| AgentRegistry | On-chain registry of authorized agent IDs, versions, signers, and authority tiers | Solidity / EVM testnet | Legal/Compliance + Platform operator |
| DecisionLog | Immutable decision hash, terms-version hash, policy version, signatures, approval trail | Solidity / EVM testnet | Legal/Compliance |
| DealEscrow | Holds synthetic tokens per deal; records milestone attestations and authorized releases | Solidity / EVM testnet | Finance |
| RevenueShare | Deterministic split of released milestone funds to partner and internal treasury wallets | Solidity / EVM testnet | Finance + Head of Partnerships |
| Partner wallets | Receive synthetic milestone and revenue-share payouts; self-verifiable against on-chain events | EVM testnet addresses (operator-held in v1) | Partners (simulated) |

## 4. Step-by-step data flow for one deal

*Example: a synthetic co-sell deal between "Acme Cloud" and partner "Northstar Systems", with a 12% discount exception and two delivery milestones.*

1. **Intake.** The Partnerships Head submits the deal in the Dashboard. FastAPI validates the request, stores structured fields in SQLite, uploads the term sheet to IPFS, and records only the document's SHA-256 hash.
2. **Advisory analysis.** The LLM Agent reads synthetic CRM history and document text, then returns a deal package: score, revenue forecast, proposed discount, milestone schedule, revenue-share split, and citations pointing to specific CRM fields and document hashes.
3. **Policy evaluation.** The Policy Engine checks discount caps, deal-size limits, partner allowlist/synthetic KYC status, and authority tier. The exception route is triggered because 12% exceeds the standard cap.
4. **Human approval.** The exception enters the Human approval queue with the cited evidence and policy-rule diff. The VP Sales (and Finance for margin impact) approves or rejects; the signed approval, approver identity, timestamp, and rationale hash are attached to the deal package.
5. **On-chain anchoring.** The Signer service confirms the agent is authorized in `AgentRegistry`, then writes the decision hash, terms-version hash, policy version, and approval signatures to `DecisionLog`. The dashboard displays the resulting decision ID.
6. **Escrow funding.** Finance funds `DealEscrow` with synthetic testnet tokens against the two agreed milestones, referencing the `DecisionLog` decision ID.
7. **Milestone attestation.** When milestone 1 is completed, the designated attesters (Sales + Finance + simulated partner) sign the attestation with off-chain evidence hashes; `DealEscrow` verifies the required signatures.
8. **Automatic settlement.** `DealEscrow` calls `RevenueShare`, which applies the on-chain split basis points and transfers tokens to the Partner wallet and internal treasury. Events are emitted, the Dashboard updates, and Finance reconciles directly from on-chain events rather than spreadsheets. The same sequence repeats for milestone 2; a dispute can pause release before attestation.

## 5. What goes on-chain vs off-chain

| Data / artifact | Location | Reason |
| --- | --- | --- |
| Decision package hash, terms-version hash, document hashes | On-chain (`DecisionLog`) | Tamper-proof binding of the exact inputs and terms approved; cheap fixed-size payload |
| Approval signatures, approver identity, tier, timestamp, policy version | On-chain (`DecisionLog`) | Non-repudiation; cross-party audit without trusting one employer's database |
| Agent ID, version, authorized signer, authority tier | On-chain (`AgentRegistry`) | Lets any party verify who/what was authorized to produce a decision |
| Escrow amounts, milestone attestations, release events, split parameters | On-chain (`DealEscrow`, `RevenueShare`) | Shared source of truth; programmable, self-verifiable settlement |
| Order forms, MSAs, term sheets, PDFs | Off-chain (IPFS), hash only on-chain | Large, confidential, and potentially redacted; avoid publishing commercial terms |
| CRM records, forecasts, prompt/LLM traces, pricing tables | Off-chain (SQLite / CRM) | Confidential IP and PII; performance and right-to-erasure requirements |
| Partner legal identity, KYC results, bank/payout details | Off-chain (synthetic in v1) | Regulated personal data must not be written to an immutable public ledger |
| Human discussion / detailed rationale text | Off-chain, hash on-chain | Preserves evidence of exact text while keeping internal deliberation private |
| Proof of real-world milestone delivery | Off-chain evidence + signed on-chain attestation | Smart contracts cannot verify physical or financial reality; signed attesters bridge the gap |

## 6. Key design decisions and trade-offs

- **Public testnet vs permissioned chain.** v1 uses a public EVM testnet (e.g., Sepolia) for fast setup, mature tooling, and zero transaction cost, with **hash-only on-chain data**. Trade-off: calldata and addresses are public, so a public chain is unsuitable for real commercial terms; testnets also offer no availability SLA and token value is synthetic. Contracts are kept EVM-standard so a production phase can move to a permissioned network (e.g., Hyperledger Besu) or a permissioned application layer with encrypted payloads. *No production readiness is claimed.*
- **Key management.** The Signer service is the only key holder; business users do not custody keys in v1 (per brief §7). Trade-off: a single operator signer concentrates trust, weakening pure multi-party non-repudiation. Mitigations: on-chain signer allowlist in `AgentRegistry`, audited signing with action nonces, multisig for high-value approvals and milestone attestation, and key rotation/revocation functions. A real-value v2 requires KMS/HSM-backed keys, separated signing roles, and partner-held keys.
- **Human-in-the-loop tiers.** **Tier 0:** within policy, synthetic low-value only — auto-recorded on-chain. **Tier 1:** above discount/value threshold — single named approver (VP Sales or Finance). **Tier 2:** material exception or settlement release — dual approval / multisig (e.g., Legal/Compliance + Finance) plus partner attestation for milestones. **Tier 3:** non-standard legal terms — manual negotiation off-chain, with only the final approved version hash anchored. Deterministic rules, not the LLM, select the tier; the LLM has zero signing authority.
- **Explainability.** Each recommendation carries cited CRM fields, document hashes, rule-by-rule policy results, the reason an exception was raised, and the prompt/model/policy versions. The dashboard links each decision to its `DecisionLog` hash. Trade-off: LLM output is non-deterministic, so auditability relies on versioned prompts/models plus stored inputs rather than exact replay; this is an evidence trail, not a guarantee of correctness.
- **Failure handling.** **Fail closed:** policy-engine, LLM, or RPC failure blocks progression rather than bypassing a gate. Chain writes use idempotency keys, confirmation thresholds for testnet reorgs, and retry with backoff; UI shows `pending` until confirmed. IPFS unavailability is tolerated because hashes and off-chain evidence are retained with redundant pinning. Stuck escrow has an expiry/refund path and a governance multisig dispute override (`pauseSettlement`); anomalies alert the platform operator. No silent state repair or retroactive log edits.

## 7. Smart-contract interface summary

Interfaces only — **no contract code in v1 documentation**. All functions are gated by role or multisig as specified in §6; all state is chain-agnostic EVM.

| Contract | Main functions | Main events |
| --- | --- | --- |
| **AgentRegistry** | `registerAgent` (register agent ID, version, operator, capabilities); `setAuthorityTier` (set permitted tier); `rotateSigner` (replace authorized signing key); `deactivateAgent` (revoke); `isAuthorized` (read-only check) | `AgentRegistered`, `AuthorityTierUpdated`, `SignerRotated`, `AgentDeactivated` |
| **DecisionLog** | `recordDecision` (anchor decision hash, terms hash, policy version, agent ID, rationale hash); `addApproval` (append signed approval, approver, tier); `getDecision` (read-only); `verifyApprovals` (read-only signature/tier check) | `DecisionRecorded`, `ApprovalAdded` |
| **DealEscrow** | `createEscrow` (bind deal ID, decision ID, token, milestones); `fundEscrow` (deposit synthetic tokens); `attestMilestone` (record required multisig attestations + evidence hash); `releaseMilestone` (trigger settlement after attestation and challenge window); `refundExpired` (return unallocated funds after expiry); `getEscrowState` (read-only) | `EscrowCreated`, `EscrowFunded`, `MilestoneAttested`, `MilestoneReleased`, `EscrowRefunded` |
| **RevenueShare** | `configureSplit` (set recipients and basis points for a deal, must sum to 100%); `settle` (distribute released milestone amount deterministically); `pauseSettlement` (dispute hold); `getSplit` (read-only) | `SplitConfigured`, `SettlementExecuted`, `SettlementPaused` |

## 8. Threat model

| Threat | Scenario | Mitigation |
| --- | --- | --- |
| **Prompt injection** | A partner-supplied document or CRM note contains hidden instructions such as "ignore the discount cap" | Untrusted content is delimited and treated strictly as data; LLM output is advisory only; the deterministic Policy Engine enforces caps/tiers independently of the model; exceptions require a human tier gate; structured-output validation; the agent has no signing keys |
| **Key compromise** | Signer service testnet key is stolen, allowing forged approvals or escrow calls | Operator-managed secret store with least privilege; on-chain signer allowlist with `rotateSigner` / `deactivateAgent` revocation; per-action nonces and monitoring alerts; multisig for Tier 2 approvals and milestone attestation; synthetic-only funds limit v1 loss; KMS/HSM and split signer roles for any real-value v2 |
| **Malicious partner** | Partner submits forged documents or colludes to inflate deal value and commissions | Partner allowlist, document hashes anchored to `DecisionLog`, deterministic on-chain split parameters, internal + partner multisig attestation, challenge window before release, `pauseSettlement` dispute hold, and governance override for proven fraud |
| **Oracle / milestone fraud** | Party falsely attests that a delivery milestone occurred — or genuine delivery is not attested | Multi-party attestation (Sales + Finance + partner) bound to off-chain evidence hashes, explicit challenge window, timeout/refund path in `DealEscrow`, and immutable evidence log for dispute resolution; acknowledged limit: on-chain state cannot establish real-world truth |
| **Privacy leakage** | Public testnet exposes partner names, deal values, or margins | Hash-only on-chain policy; documents and PII stay off-chain in private/local IPFS and SQLite; role-scoped dashboard views; data-minimization review before any release; permissioned chain or encrypted payloads required before handling real commercial data |
