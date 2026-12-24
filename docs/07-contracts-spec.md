# DealChain Agent — Smart Contract Specification (v1 Testnet)

**Companion to `docs/02-architecture.md` and `docs/06-policy-engine.md` · Target: `chain/` Hardhat project · Status: design proposal — no Solidity implemented yet**

This is a **specification only**. All assets are synthetic testnet tokens, all data is synthetic, and **no production readiness is claimed**. Contracts are non-upgradeable: no proxies, no `delegatecall`, no admin upgrade path; configuration is set at deployment or via explicitly role-gated setters, and a bug requires redeployment and re-anchoring of decisions.

## Shared conventions

| Convention | Rule |
| --- | --- |
| Libraries | OpenZeppelin `AccessControl`, `ReentrancyGuard`, `SafeERC20`, `Pausable` |
| Percentages | **Basis points (bps) only**: `10_000 = 100%`, `1_000 = 10%`, `100 = 1%`. No floating point, no decimals in percentage parameters. |
| Milestone / split totals | Milestone percentages per deal sum to exactly `10_000` bps; revenue-share recipient bps sum to exactly `10_000` bps. Integer division remainder ("dust") is assigned deterministically to the treasury recipient to avoid stranded tokens. |
| Token | `MockUSDC`, 6 decimals (`1_000_000` units = 1.00 mock USD). All amounts are `uint256` in token base units; use `SafeERC20` for every transfer. |
| Payment model | **Pull payment**: `RevenueShare` credits `withdrawable[beneficiary]` on settlement; beneficiaries call `withdraw()` themselves. No push transfers to arbitrary partner addresses during settlement. |
| Addresses | Signer service is the sole transaction submitter in v1; business users never custody keys. Contract addresses are wired at deployment (`immutable` where possible). |
| Pausing | `PAUSER_ROLE` can pause escrow release / settlement during disputes; pausing never mutates recorded decisions or already-credited balances. |

### Role catalogue

| Role | Holder (v1) | Scope |
| --- | --- | --- |
| `DEFAULT_ADMIN_ROLE` | Deployer / platform operator multisig | Role grants and revocations only; no arbitrary fund movement |
| `PAUSER_ROLE` | Governance / dispute multisig | `pause` / `unpause` on `DealEscrow` and `RevenueShare` |
| `REGISTRAR_ROLE` | Legal/Compliance signer | Agent registration, tier updates, signer rotation, deactivation |
| `RECORDER_ROLE` | Signer service | `DecisionLog.recordDecision`, `addApproval` |
| `FUNDER_ROLE` | Finance signer | `DealEscrow.fundEscrow` |
| `ATTESTER_ROLE` | Sales, Finance, simulated partner signers | Milestone attestations |
| `ESCROW_ROLE` | `DealEscrow` contract address | `RevenueShare.configureSplit`, `settle` |
| `DISPUTE_ROLE` | Governance multisig | `refundExpired`, dispute holds / expiry overrides |

---

## 1. `MockUSDC`

**Purpose.** Synthetic ERC-20 testnet settlement token with 6 decimals, a public faucet-style mint, and an emergency pause. Strictly for local/Hardhat/Sepolia demonstration; **public mint means the token has no economic value and must never be used with real funds**.

**Roles.** `DEFAULT_ADMIN_ROLE` (pause administration); minting is intentionally *unrestricted* (`mint` has no role check).

**Storage.**
- Inherits `ERC20`, `Pausable`, `AccessControl`.
- `uint8 public constant DECIMALS = 6`.

**Functions (parameters).**
| Signature | Access | Behaviour |
| --- | --- | --- |
| `mint(address to, uint256 amount)` | Anyone (testnet only) | Mints `amount` base units to `to`; reverts while paused or when `to == address(0)`; emits `Transfer`. |
| `pause()` / `unpause()` | `PAUSER_ROLE` | Standard `Pausable` gates on `mint` and `transfer`/`transferFrom` if pause is enabled on transfers. |
| `decimals() → uint8` | View | Returns `6`. |

**Events.** Inherited `Transfer`, `Approval`; `Paused(address account)`, `Unpaused(address account)`; `Minted(address indexed to, uint256 amount)` for faucet observability.

**Custom errors.** `ZeroAddress()`, `ZeroAmount()`, `ContractPaused()`.

**Security notes.** Public mint is an explicit testnet-only trade-off; production requires a capped, role-gated minter or a real regulated stablecoin. `SafeERC20` is used by all consumers because token behavior may be swapped on a permissioned chain. 6 decimals matches USDC unit conventions; UI and tests must format by `10**6`.

---

## 2. `AgentRegistry`

**Purpose.** On-chain allowlist of authorized agent identities, versions, their authorized signing keys and authority tiers, so `DecisionLog` and settlement callers can verify that a decision came from a registered agent.

**Roles.** `DEFAULT_ADMIN_ROLE`, `REGISTRAR_ROLE`, `PAUSER_ROLE`.

**Storage.**
- `struct Agent { bytes32 agentId; string version; address operator; address signer; uint8 authorityTier; bool active; uint64 registeredAt; }`
- `mapping(bytes32 => Agent) private agents;`
- `mapping(bytes32 => uint256) public agentNonce;` (per-agent action nonce to prevent replay).
- `mapping(address => bytes32) public signerToAgent;` (one active signer per agent, one agent per signer).
- `uint256 public agentCount;`

**Functions (parameters).**
| Signature | Access | Behaviour |
| --- | --- | --- |
| `registerAgent(bytes32 agentId, string calldata version, address operator, address signer, uint8 authorityTier)` | `REGISTRAR_ROLE` | Creates an active agent; enforces non-empty ID/version, non-zero `operator`/`signer`, unique `agentId` and `signer`; emits `AgentRegistered`. |
| `setAuthorityTier(bytes32 agentId, uint8 newTier)` | `REGISTRAR_ROLE` | Updates tier (`0`..`3` matching `none < compliance < regional_head < vp`); emits `AuthorityTierUpdated`. |
| `rotateSigner(bytes32 agentId, address newSigner)` | `REGISTRAR_ROLE` | Clears old `signerToAgent`, sets new signer, increments `agentNonce` to invalidate in-flight signed payloads; emits `SignerRotated`. |
| `setAgentVersion(bytes32 agentId, string calldata newVersion)` | `REGISTRAR_ROLE` | Records the model/prompt/policy bundle version; emits `AgentVersionUpdated`. |
| `deactivateAgent(bytes32 agentId)` | `REGISTRAR_ROLE` | Sets `active = false`, frees signer mapping; emits `AgentDeactivated`. |
| `consumeNonce(bytes32 agentId, uint256 expectedNonce)` | `RECORDER_ROLE` or registered signer | Monotonic nonce check for signed actions; emits `NonceConsumed`. |
| `getAgent(bytes32 agentId) → Agent` | View | Returns full record. |
| `isAuthorized(bytes32 agentId, address signer) → bool` | View | True iff active and `signer == agents[agentId].signer`. |
| `authorityTierOf(bytes32 agentId) → uint8` | View | Returns tier. |

**Events.** `AgentRegistered(bytes32 indexed agentId, string version, address indexed operator, address indexed signer, uint8 authorityTier)`, `AuthorityTierUpdated(bytes32 indexed agentId, uint8 oldTier, uint8 newTier)`, `SignerRotated(bytes32 indexed agentId, address indexed oldSigner, address indexed newSigner)`, `AgentVersionUpdated(bytes32 indexed agentId, string newVersion)`, `AgentDeactivated(bytes32 indexed agentId)`, `NonceConsumed(bytes32 indexed agentId, uint256 nonce)`.

**Custom errors.** `AgentAlreadyExists(bytes32 agentId)`, `AgentNotFound(bytes32 agentId)`, `AgentInactive(bytes32 agentId)`, `SignerAlreadyInUse(address signer)`, `InvalidSigner(address signer)`, `InvalidAuthorityTier(uint8 tier)`, `InvalidNonce(bytes32 agentId, uint256 expected, uint256 actual)`, `ZeroAddress()`.

**Security notes.** Registry checks *identity and authority*, never business rules or decision correctness. Signer rotation revokes immediately and bumps the nonce to stop replay of previously signed messages. No token custody, no ETH acceptance, no upgrade hook; `REGISTRAR_ROLE` is the trust root for authorization and should be multisig-held.

---

## 3. `DecisionLog`

**Purpose.** Append-only anchor of decision evidence: the deterministic decision hash from `agent/audit.py`, terms/document hashes, policy version, agent identity, and the human approval trail. Stores **hashes only**, never confidential terms or PII.

**Roles.** `DEFAULT_ADMIN_ROLE`, `RECORDER_ROLE`, `PAUSER_ROLE`.

**Storage.**
- `struct Decision { bytes32 decisionHash; bytes32 termsHash; bytes32 rationaleHash; bytes32 policyVersionHash; bytes32 agentId; string agentVersion; uint256 timestamp; bool exists; }`
- `mapping(bytes32 => Decision) private decisions;` (keyed by `decisionHash`)
- `mapping(bytes32 => address[] ) public approvers;` and `mapping(bytes32 => mapping(address => bool)) public hasApproved;`
- `mapping(bytes32 => uint8) public requiredTier;` (approval tier recorded at decision time)
- `uint256 public decisionCount;`

**Functions (parameters).**
| Signature | Access | Behaviour |
| --- | --- | --- |
| `recordDecision(bytes32 decisionHash, bytes32 termsHash, bytes32 rationaleHash, bytes32 policyVersionHash, bytes32 agentId, string calldata agentVersion, uint8 requiredTier)` | `RECORDER_ROLE` | Requires `AgentRegistry.isAuthorized(agentId, msg.sender)` (or authorized signer), `decisionHash != 0`, no duplicate hash, and `AgentRegistry.authorityTierOf(agentId) >= requiredTier`; stores record and emits `DecisionRecorded`. |
| `addApproval(bytes32 decisionHash, address approver, uint8 approverTier, bytes32 approvalHash)` | `RECORDER_ROLE` | Requires decision exists, `approver != address(0)`, `approverTier >= requiredTier`, no duplicate approver for that decision; appends trail and emits `ApprovalAdded`. |
| `getDecision(bytes32 decisionHash) → Decision` | View | Returns record. |
| `getApprovals(bytes32 decisionHash) → address[]` | View | Returns approval trail. |
| `verifyApprovals(bytes32 decisionHash, uint8 minTier, uint256 minCount) → bool` | View | True iff decision exists and at least `minCount` distinct approvals meet `minTier`. |

**Events.** `DecisionRecorded(bytes32 indexed decisionHash, bytes32 indexed termsHash, bytes32 policyVersionHash, bytes32 indexed agentId, uint8 requiredTier, uint256 timestamp)`, `ApprovalAdded(bytes32 indexed decisionHash, address indexed approver, uint8 approverTier, bytes32 approvalHash)`.

**Custom errors.** `ZeroHash()`, `DecisionAlreadyRecorded(bytes32 decisionHash)`, `DecisionNotFound(bytes32 decisionHash)`, `AgentNotAuthorized(bytes32 agentId)`, `TierTooLow(uint8 actual, uint8 required)`, `ApprovalAlreadyRecorded(bytes32 decisionHash, address approver)`, `InvalidApprover(address approver)`.

**Security notes.** `decisionHash` is content-addressed (SHA-256 of canonical JSON excluding timestamp, see `docs/06-policy-engine.md`), so identical decisions share one anchor and cannot be silently edited. Approvals are appended, never overwritten. The contract does not verify off-chain signatures itself in v1: the Signer service submits already-verified approvals, and `approvalHash` binds the signed approval artifact; a future v2 may verify EIP-712 signatures on-chain. No PII or commercial text is stored.

---

## 4. `DealEscrow`

**Purpose.** Holds synthetic `MockUSDC` for one approved deal against an exact milestone schedule, verifies multi-party milestone attestations, enforces a challenge window, and releases attested amounts to `RevenueShare`. Supports expiry refund and dispute pause.

**Roles.** `DEFAULT_ADMIN_ROLE`, `FUNDER_ROLE`, `ATTESTER_ROLE`, `DISPUTE_ROLE`, `PAUSER_ROLE`.

**Storage.**
- `enum EscrowStatus { None, Created, Funded, Released, Refunded }`
- `struct Milestone { uint16 no; uint256 percentBps; bytes32 descriptionHash; bytes32 evidenceHash; uint256 attestationCount; bool attested; uint64 attestedAt; bool released; uint256 releasedAmount; }`
- `struct Escrow { bytes32 dealId; bytes32 decisionHash; address token; uint256 totalAmount; uint256 fundedAmount; uint256 releasedTotal; uint64 challengeWindow; uint64 expiry; EscrowStatus status; Milestone[] milestones; }`
- `mapping(bytes32 => Escrow) private escrows;` (keyed by `dealId`)
- `mapping(bytes32 => mapping(address => mapping(uint256 => bool))) public hasAttested;` (`dealId → attester → milestoneNo`)
- `uint256 public requiredAttestations = 3;` (Sales + Finance + simulated partner, matching `docs/02-architecture.md` §4)
- `address public immutable revenueShare;` `address public immutable decisionLog;`

**Functions (parameters).**
| Signature | Access | Behaviour |
| --- | --- | --- |
| `createEscrow(bytes32 dealId, bytes32 decisionHash, address token, uint256 totalAmount, uint16[] calldata milestoneNumbers, uint256[] calldata percentBps, bytes32[] calldata descriptionHashes, uint64 challengeWindow, uint64 expiry)` | `FUNDER_ROLE` | Requires `DecisionLog.verifyApprovals(decisionHash, DecisionLog.requiredTier(decisionHash), 1)`, `percentBps.length` in `2..4`, `milestoneNumbers` sequential, `sum(percentBps) == 10_000`, `totalAmount > 0`, `challengeWindow > 0`, `expiry > block.timestamp`; emits `EscrowCreated`. |
| `fundEscrow(bytes32 dealId, uint256 amount)` | `FUNDER_ROLE` | `SafeERC20.safeTransferFrom(token, msg.sender, address(this), amount)`; requires `fundedAmount + amount == totalAmount`; emits `EscrowFunded`. |
| `attestMilestone(bytes32 dealId, uint16 milestoneNo, bytes32 evidenceHash)` | `ATTESTER_ROLE` | One attestation per address per milestone; requires status `Funded`, window open, milestone not yet attested; when `attestationCount >= requiredAttestations`, marks attested and emits `MilestoneAttested`. |
| `releaseMilestone(bytes32 dealId, uint16 milestoneNo)` | `FUNDER_ROLE` or `DISPUTE_ROLE` | `whenNotPaused`; requires milestone attested and `block.timestamp >= attestedAt + challengeWindow`; computes `amount = totalAmount * percentBps / 10_000` (last released milestone takes residual to eliminate dust); `SafeERC20.safeTransfer` to `RevenueShare` and calls `RevenueShare.settle(dealId, milestoneNo, amount)`; emits `MilestoneReleased`. |
| `refundExpired(bytes32 dealId)` | `DISPUTE_ROLE` | Requires `expiry` passed and unreleased funds > 0; returns remaining balance via `SafeERC20` to `FUNDER_ROLE` treasury address; status `Refunded`; emits `EscrowRefunded`. |
| `pause()` / `unpause()` | `PAUSER_ROLE` | Dispute hold on `releaseMilestone` (and optionally `attestMilestone`) without touching recorded attestations. |
| `getEscrowState(bytes32 dealId)` | View | Returns status, funded/released totals, milestone states. |

**Events.** `EscrowCreated(bytes32 indexed dealId, bytes32 indexed decisionHash, address indexed token, uint256 totalAmount, uint256 milestoneCount)`, `EscrowFunded(bytes32 indexed dealId, uint256 amount, uint256 fundedTotal)`, `MilestoneAttested(bytes32 indexed dealId, uint16 milestoneNo, bytes32 evidenceHash, uint256 attestationCount)`, `MilestoneReleased(bytes32 indexed dealId, uint16 milestoneNo, uint256 amount)`, `EscrowRefunded(bytes32 indexed dealId, address indexed to, uint256 amount)`, `Paused`, `Unpaused`.

**Custom errors.** `EscrowAlreadyExists(bytes32 dealId)`, `EscrowNotFound(bytes32 dealId)`, `InvalidStatus(EscrowStatus actual, EscrowStatus expected)`, `InvalidMilestoneCount(uint256 count)`, `MilestonePercentagesMustSumTo10000(uint256 actual)`, `InvalidChallengeWindow(uint64 window)`, `InvalidExpiry(uint64 expiry)`, `AlreadyFunded(bytes32 dealId)`, `IncorrectFundingAmount(uint256 expected, uint256 actual)`, `AlreadyAttested(bytes32 dealId, uint16 milestoneNo, address attester)`, `NotAttested(bytes32 dealId, uint16 milestoneNo)`, `ChallengeWindowActive(uint256 unlockAt)`, `AlreadyReleased(bytes32 dealId, uint16 milestoneNo)`, `ContractPaused()`, `ZeroAddress()`.

**Security notes.** `ReentrancyGuard` on `fundEscrow`, `releaseMilestone`, `refundExpired`; `SafeERC20` for every token movement; state updated before external calls (checks-effects-interactions). Milestone percentages are validated at creation so no single deal can release more than funded. `requiredAttestations` is fixed at deployment (no runtime setter) so a single compromised attester cannot release funds. Challenge window and `PAUSER_ROLE` provide a dispute hold; expiry refund prevents permanently locked tokens. `DealEscrow` trusts `DecisionLog` approval records, so `RECORDER_ROLE` and `ATTESTER_ROLE` are critical trust boundaries.

---

## 5. `RevenueShare`

**Purpose.** Deterministically distributes each released milestone amount between the partner wallet and the internal treasury according to basis-point split configured from the approved deal, using a **pull-payment** credit ledger.

**Roles.** `DEFAULT_ADMIN_ROLE`, `ESCROW_ROLE` (`DealEscrow` address), `DISPUTE_ROLE`, `PAUSER_ROLE`.

**Storage.**
- `struct Split { address partner; address treasury; uint256 partnerBps; uint256 treasuryBps; }`
- `mapping(bytes32 => Split) public splits;` (keyed by `dealId`)
- `mapping(bytes32 => mapping(address => uint256)) public withdrawable;` (`dealId → beneficiary → amount`)
- `mapping(bytes32 => uint256) public totalSettled;`
- `mapping(bytes32 => bool) public settlementPaused;`
- `address public immutable token;` (`MockUSDC`)

**Functions (parameters).**
| Signature | Access | Behaviour |
| --- | --- | --- |
| `configureSplit(bytes32 dealId, address partner, address treasury, uint256 partnerBps, uint256 treasuryBps)` | `ESCROW_ROLE` | Requires non-zero, distinct recipients, `partnerBps + treasuryBps == 10_000`, no existing split for `dealId`; emits `SplitConfigured`. |
| `settle(bytes32 dealId, uint16 milestoneNo, uint256 amount)` | `ESCROW_ROLE` | `whenNotPaused` and `!settlementPaused[dealId]`; requires split exists and contract holds ≥ `amount`; credits `withdrawable[dealId][partner] += amount * partnerBps / 10_000` and `withdrawable[dealId][treasury] += amount - partnerAmount` (dust to treasury); emits `SettlementExecuted`. **No token transfer leaves the contract here.** |
| `withdraw(bytes32 dealId)` | Beneficiary (pull) | `nonReentrant`; requires `withdrawable[dealId][msg.sender] > 0`; zeroes credit *before* `SafeERC20.safeTransfer(token, msg.sender, amount)`; emits `Withdrawn`. |
| `pauseSettlement(bytes32 dealId)` / `resumeSettlement(bytes32 dealId)` | `DISPUTE_ROLE` or `PAUSER_ROLE` | Dispute hold on `settle` for the deal; does not confiscate already-credited balances; emits `SettlementPaused` / `SettlementResumed`. |
| `pause()` / `unpause()` | `PAUSER_ROLE` | Global `Pausable` gate on `settle` and `withdraw` for emergency incidents. |
| `getSplit(bytes32 dealId) → Split` | View | Returns split parameters. |
| `withdrawableOf(bytes32 dealId, address beneficiary) → uint256` | View | Returns pull balance. |

**Events.** `SplitConfigured(bytes32 indexed dealId, address indexed partner, address indexed treasury, uint256 partnerBps, uint256 treasuryBps)`, `SettlementExecuted(bytes32 indexed dealId, uint16 milestoneNo, uint256 amount, uint256 partnerAmount, uint256 treasuryAmount)`, `Withdrawn(bytes32 indexed dealId, address indexed beneficiary, uint256 amount)`, `SettlementPaused(bytes32 indexed dealId, address indexed by)`, `SettlementResumed(bytes32 indexed dealId, address indexed by)`, `Paused`, `Unpaused`.

**Custom errors.** `SplitAlreadyConfigured(bytes32 dealId)`, `SplitNotFound(bytes32 dealId)`, `SplitMustSumTo10000(uint256 actual)`, `InvalidRecipient(address recipient)`, `SameRecipient()`, `InsufficientContractBalance(uint256 available, uint256 required)`, `NothingToWithdraw(bytes32 dealId, address beneficiary)`, `SettlementPausedForDeal(bytes32 dealId)`, `ContractPaused()`, `ZeroAmount()`.

**Security notes.** Pull payment eliminates reentrancy and failed-transfer griefing against partner wallets: `DealEscrow` only ever transfers to this known contract, and beneficiaries pull their own credits. `ReentrancyGuard` on `withdraw`, effects-before-interactions, and `SafeERC20` throughout. Split bps are immutable once configured for a `dealId`, so settlement cannot be re-routed after approval. `ESCROW_ROLE` is granted only to the deployed `DealEscrow` address; `partner` and `treasury` are fixed by the approved deal, not by an arbitrary caller. Pausing settlement blocks *new* credits only; previously credited balances remain withdrawable unless global `pause()` is active.

---

## End-to-end sequence: log decision → create deal → fund → confirm milestone → release → withdraw

All transactions are submitted by the Signer service (except the final partner pull), after the off-chain Policy Engine and Human approval queue have approved the deal.

1. **Log decision (`DecisionLog.recordDecision`).** The Signer service checks the agent is active in `AgentRegistry`, then anchors `record_hash` from `agent/audit.py` as `decisionHash` together with `termsHash`, `rationaleHash`, `policyVersionHash`, `agentId`, `agentVersion`, and `requiredTier`. Human approvals are appended with `addApproval(decisionHash, approver, approverTier, approvalHash)`; `verifyApprovals` confirms the required tier/count is met.
2. **Create deal (`DealEscrow.createEscrow` + `RevenueShare.configureSplit`).** `DealEscrow` binds `dealId` to `decisionHash`, `MockUSDC`, `totalAmount`, and 2–4 milestone percentages in bps summing to `10_000` (derived from `DealIntent.milestones`, e.g. `24% → 2400`, `30% → 3000`, `14% → 1400`, `32% → 3200`). `DealEscrow` calls `RevenueShare.configureSplit(dealId, partner, treasury, partnerBps, treasuryBps)` with the approved partner share (e.g. `1500` bps = 15%, capped by policy `max_partner_share_pct = 30% → 3000` bps).
3. **Fund (`DealEscrow.fundEscrow`).** Finance grants `MockUSDC` allowance and funds the full `totalAmount` via `SafeERC20.safeTransferFrom`; `fundedAmount == totalAmount` activates the escrow. `MockUSDC.mint` supplies the synthetic tokens on testnet.
4. **Confirm milestone (`DealEscrow.attestMilestone`).** For each milestone, three designated `ATTESTER_ROLE` signers (Sales, Finance, simulated partner) submit `evidenceHash` referencing off-chain delivery proof; reaching `requiredAttestations` marks the milestone attested and starts the `challengeWindow`. A dispute can call `DealEscrow.pause()` or `RevenueShare.pauseSettlement(dealId)` before release.
5. **Release (`DealEscrow.releaseMilestone`).** After the challenge window, `releaseMilestone` computes the milestone amount in bps, transfers tokens via `SafeERC20` to `RevenueShare`, and calls `RevenueShare.settle(dealId, milestoneNo, amount)`, which credits partner and treasury `withdrawable` balances with integer bps math (dust to treasury). Repeat for each remaining milestone; unreleased funds can be returned via `refundExpired` after expiry.
6. **Withdraw (`RevenueShare.withdraw`).** Partner and treasury each call `withdraw(dealId)` to pull their accumulated credits; the contract zeroes the credit before the `SafeERC20` transfer under `ReentrancyGuard`. Events from all six steps let the Dashboard and Finance reconcile directly from chain history.

---

*Prototype specification only: no contract code, no deployment, no real funds, no upgradeability, and no claim of production security or legal enforceability. A production phase requires audited contracts, independent key custody, KYC/AML controls, and a permissioned or encrypted data layer.*
