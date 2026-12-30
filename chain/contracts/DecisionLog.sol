// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";

interface IAgentRegistry {
    function isActiveSigner(address signer) external view returns (bool);
}

/// @notice Append-only anchor of deal decisions and human approvals.
///         Hash-only evidence; no delete or overwrite functions.
///         See docs/06-policy-engine.md and docs/07-contracts-spec.md.
contract DecisionLog is AccessControl {
    bytes32 public constant RECORDER_ROLE = keccak256("RECORDER_ROLE");
    bytes32 public constant APPROVER_ROLE = keccak256("APPROVER_ROLE");
    uint8 public constant MAX_APPROVER_ROLE = 3; // none < compliance < regional_head < vp

    enum Status {
        AutoApproved,
        PendingApproval,
        Approved, // reached only via recordApproval
        Rejected
    }

    struct Decision {
        bytes32 dealId;
        bytes32 recordHash;
        Status status;
        uint8 requiredApprover;
        bytes32 policyVersion;
        string uri;
        uint256 recordedAt;
        uint256 decidedAt;
        address approver;
        uint8 approverRole;
        bytes32 approvalHash;
        bool hasApproval;
    }

    IAgentRegistry public immutable agentRegistry;
    uint256 public decisionCount;
    mapping(bytes32 => Decision) private _decisions;

    event DecisionRecorded(
        bytes32 indexed dealId,
        bytes32 indexed recordHash,
        Status status,
        uint8 requiredApprover,
        bytes32 indexed policyVersion,
        string uri
    );
    event ApprovalRecorded(
        bytes32 indexed dealId,
        address indexed approver,
        uint8 approverRole,
        bool approved,
        bytes32 indexed approvalHash
    );

    error ZeroAddress();
    error ZeroHash();
    error DecisionAlreadyRecorded(bytes32 dealId);
    error DecisionNotFound(bytes32 dealId);
    error RecorderNotActiveSigner(address recorder);
    error InvalidInitialStatus(Status status);
    error NotPendingApproval(bytes32 dealId, Status current);
    error InvalidApproverRole(uint8 role);
    error ApproverRoleTooLow(uint8 actual, uint8 required);

    constructor(address agentRegistry_) {
        if (agentRegistry_ == address(0)) revert ZeroAddress();
        agentRegistry = IAgentRegistry(agentRegistry_);
        _grantRole(DEFAULT_ADMIN_ROLE, msg.sender);
        _grantRole(RECORDER_ROLE, msg.sender);
    }

    /// @notice Record a decision once for a dealId; recorder must be an active agent signer.
    function recordDecision(
        bytes32 dealId,
        bytes32 recordHash,
        Status status,
        uint8 requiredApprover,
        bytes32 policyVersion,
        string calldata uri
    ) external onlyRole(RECORDER_ROLE) {
        if (!agentRegistry.isActiveSigner(msg.sender)) {
            revert RecorderNotActiveSigner(msg.sender);
        }
        if (dealId == bytes32(0) || recordHash == bytes32(0)) revert ZeroHash();
        if (status == Status.Approved) revert InvalidInitialStatus(status);
        if (requiredApprover > MAX_APPROVER_ROLE) {
            revert InvalidApproverRole(requiredApprover);
        }
        if (_decisions[dealId].recordedAt != 0) {
            revert DecisionAlreadyRecorded(dealId);
        }

        _decisions[dealId] = Decision({
            dealId: dealId,
            recordHash: recordHash,
            status: status,
            requiredApprover: requiredApprover,
            policyVersion: policyVersion,
            uri: uri,
            recordedAt: block.timestamp,
            decidedAt: 0,
            approver: address(0),
            approverRole: 0,
            approvalHash: bytes32(0),
            hasApproval: false
        });
        ++decisionCount;

        emit DecisionRecorded(
            dealId, recordHash, status, requiredApprover, policyVersion, uri
        );
    }

    /// @notice Resolve a PendingApproval decision to Approved or Rejected once.
    function recordApproval(
        bytes32 dealId,
        address approver,
        uint8 approverRole,
        bool approved,
        bytes32 approvalHash
    ) external onlyRole(APPROVER_ROLE) {
        Decision storage decision = _requireDecision(dealId);
        if (decision.status != Status.PendingApproval) {
            revert NotPendingApproval(dealId, decision.status);
        }
        if (approver == address(0)) revert ZeroAddress();
        if (approvalHash == bytes32(0)) revert ZeroHash();
        if (approverRole > MAX_APPROVER_ROLE) revert InvalidApproverRole(approverRole);
        if (approverRole < decision.requiredApprover) {
            revert ApproverRoleTooLow(approverRole, decision.requiredApprover);
        }

        decision.status = approved ? Status.Approved : Status.Rejected;
        decision.decidedAt = block.timestamp;
        decision.approver = approver;
        decision.approverRole = approverRole;
        decision.approvalHash = approvalHash;
        decision.hasApproval = true;

        emit ApprovalRecorded(
            dealId, approver, approverRole, approved, approvalHash
        );
    }

    function getDecision(bytes32 dealId) external view returns (Decision memory) {
        return _requireDecision(dealId);
    }

    /// @notice True only for AutoApproved decisions or approvals resolved to Approved.
    function isApproved(bytes32 dealId) external view returns (bool) {
        Decision storage decision = _decisions[dealId];
        if (decision.recordedAt == 0) return false;
        return
            decision.status == Status.AutoApproved ||
            decision.status == Status.Approved;
    }

    function _requireDecision(
        bytes32 dealId
    ) private view returns (Decision storage decision) {
        decision = _decisions[dealId];
        if (decision.recordedAt == 0) revert DecisionNotFound(dealId);
    }
}
