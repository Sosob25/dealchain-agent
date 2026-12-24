# DealChain Agent — Business Brief

**Testnet prototype · v1 scope · Status: proposal**
*All baseline figures are illustrative assumptions, not measured data.*

---

## 1. Problem statement

Partner and channel decisions span Sales, Finance, Legal, and external partners, but live in email, spreadsheets, and CRM notes. Four recurring failures erode revenue and trust:

- **Slow approvals:** discount exceptions and terms sign-offs stall in sequential email chains, delaying bookings.
- **Commission disputes:** revenue-share is reconciled months later from conflicting CRM, billing, and partner ledgers.
- **No audit trail:** no defensible record of who approved which discount, under what authority, on which contract version.
- **Inconsistent discounting:** uneven exception handling gives comparable deals different margins, weakening price integrity and compliance.

## 2. Target users

| Role | Need | Value from DealChain Agent |
| --- | --- | --- |
| **Global VP Sales** | Deal velocity with margin discipline | Policy-checked packages, faster approvals |
| **Head of Partnerships** | Partner onboarding and incentives | Transparent milestones, automatic revenue share |
| **Finance** | Accurate accruals, fast close | Deterministic splits, escrow-backed payouts |
| **Legal / Compliance** | Enforceable terms, defensible evidence | Tamper-proof approval and version log |
| **Partners** | Visibility and on-time payment | Shared deal status, self-verifiable payouts |

## 3. Why blockchain — and why a database is not enough

A normal database is the right system of record *within* one company. Channel deals cross organizations that each control their own ledger and may reinterpret history. Blockchain adds three properties a central database cannot provide unilaterally:

- **Multi-party trust:** shared append-only state no single party can silently rewrite.
- **Non-repudiation:** signatures bind approvals, discount exceptions, and milestone attestations to an identity and timestamp — defensible evidence for Legal.
- **Programmable settlement:** smart contracts hold escrow and release milestone payments and revenue share automatically on attested conditions, removing manual invoicing.

A database automates a workflow, but its owner can edit its history; it cannot settle disputes between parties who distrust each other's records.

## 4. Scope for v1 and explicit non-goals

**In scope (testnet, synthetic data only):** EVM-compatible testnet with synthetic deals, partners, and tokens; an AI agent that drafts deal packages, checks discount policy, routes approvals, and cites its inputs; an on-chain decision log (approvals, exception rationale, terms hashes), escrowed milestone contract, and automatic revenue-share split; a role-scoped dashboard and audit/dispute view across 3–5 synthetic scenarios.

**Explicit non-goals:** mainnet, real funds, partner KYC, or production ERP/CRM integration; legal enforceability opinions or replacing negotiated MSAs; autonomous signing or uncapped AI authority (human approval gates remain); general partner portal, lead routing, pricing optimization, or multi-jurisdiction tax and regulatory reporting.

## 5. KPI table

| KPI | Definition | Baseline (illustrative assumption) | Target | How DealChain moves it |
| --- | --- | --- | --- | --- |
| Approval cycle time | Median days from submission to final discount/terms approval | 12 business days *(illustrative assumption)* | ≤ 4 business days | Agent pre-checks policy; signed on-chain approvals remove email handoffs |
| Commission dispute rate | % of payouts contested or manually adjusted | 8% *(illustrative assumption)* | ≤ 2% | Shared milestone ledger and deterministic split give one calculation |
| Payout settlement time | Days from milestone acceptance to partner receipt | 45 days *(illustrative assumption)* | ≤ 2 days post-attestation | Escrow and programmable release remove invoice/batch cycles |
| Audit evidence retrieval | Time to assemble who approved what, when, and on which version | 3 days *(illustrative assumption)* | < 5 minutes | Immutable, timestamped log with terms-version hashes |
| Discount policy compliance | % of exceptions approved at the correct authority | 70% *(illustrative assumption)* | ≥ 98% | Agent enforces the approval matrix; exceptions signed on-chain |
| Reconciliation effort | Analyst hours/month reconciling partner payouts | 40 hours/month *(illustrative assumption)* | ≤ 8 hours/month | Single source of truth for milestones and splits |

*All baselines are illustrative assumptions for prototype sizing, not observed data; validate with internal figures before committing to targets.*

## 6. Success criteria for the prototype

- End-to-end testnet runs for ≥ 3 synthetic scenarios: deal package → signed approvals → escrow funding → milestone attestation → automatic revenue-share payout.
- 100% traceability: every approval, discount exception, and terms hash in the demo matches the dashboard audit view.
- A simulated commission dispute resolved from on-chain evidence without manual ledger reconstruction.
- Fit-for-purpose walkthroughs with Sales, Partnerships, Finance, and Legal/Compliance (qualitative go/no-go for a real-value pilot).
- All Section 5 targets met in the synthetic environment, with zero real funds, PII, or customer data, plus a documented threat model for v2 scoping.

## 7. Key assumptions and risks

**Assumptions:** discount policies, authority matrices, and revenue-share schedules are machine-readable; a designated attester or multisig (Sales, Finance, partner) is accepted for off-chain milestones; a technical operator manages testnet tokens and wallets so business users hold no keys; participants accept role-scoped visibility of terms and splits.

**Risks and mitigations:**
- **Garbage-in, immutable-forever:** the chain preserves false attestations — use signed attestations, human gates, and a dispute/override process.
- **Confidentiality:** shared-ledger margins may leak — use a permissioned network, hashed/encrypted payloads, and role-scoped views.
- **Regulatory/accounting uncertainty:** tokenized escrow treatment is unsettled — synthetic testnet value only; Legal and Finance sign-off before any real-value pilot.
- **AI error:** agent output is advisory; deterministic policy checks and human sign-off gate every binding decision.
- **Adoption friction:** standardized approvals may meet resistance — start with one narrow deal class under executive sponsorship.
