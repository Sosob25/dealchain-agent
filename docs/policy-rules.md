# DealChain Agent — Policy Rules

**Companion to `01-business-brief.md` and `02-architecture.md` · v1 testnet prototype · Status: design proposal**

**All values below are illustrative examples only — an organisation would configure its own thresholds, lists, and tiers before use.** Nothing here is a real compliance policy, legal determination, or production setting.

| Rule | Example value |
| --- | --- |
| Maximum discount without approval | 10% |
| Approval tiers | under 50k auto, 50k to 250k regional head, over 250k VP |
| Maximum partner revenue share | 30% |
| Blocked regions or sanctioned entities | list of placeholder codes |
| Required milestones before final payment | at least 2 |

*Every value in the "Example value" column is an example that an organisation would configure; "list of placeholder codes" is not a real sanctions or region list.*

## Enforcement notes (prototype design)

- **Deterministic evaluation.** The Policy Engine evaluates these rules against structured deal data only; LLM recommendations are advisory and cannot override a rule (see `02-architecture.md`, §1 and §6).
- **Fail closed.** A missing, ambiguous, or unevaluable input blocks progression and routes the deal to the human approval queue rather than auto-approving.
- **Tier alignment.** Deals within all configured limits follow the auto / tiered path; any breach (discount above the cap, share above the maximum, blocked code, or insufficient milestones) escalates to the Tier 1 or Tier 2 human approval gates defined in `02-architecture.md`.
- **Versioned and anchored.** An organisation's configured rule set is versioned; the active policy version is recorded with each decision and anchored in `DecisionLog` so approvals can be audited against the rules in force at the time.
- **Synthetic v1.** All enforced values, entity codes, and deal amounts in the prototype are synthetic; real sanctions screening, KYC, and regulatory checks are out of scope for v1.
