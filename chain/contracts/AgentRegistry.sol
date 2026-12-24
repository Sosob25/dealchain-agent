// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";

/// @notice Non-upgradeable on-chain allowlist of authorized agents and signers.
///         See docs/07-contracts-spec.md.
contract AgentRegistry is AccessControl {
    /// @notice Admin role; aliases OpenZeppelin's DEFAULT_ADMIN_ROLE.
    bytes32 public constant ADMIN_ROLE = DEFAULT_ADMIN_ROLE;

    struct Agent {
        bytes32 agentId;
        string name;
        string metadataURI;
        address signer;
        bool active;
        uint64 registeredAt;
        uint64 updatedAt;
    }

    uint256 public agentCount;
    mapping(bytes32 => Agent) private _agents;
    mapping(address => bytes32) public agentIdBySigner;

    event AgentRegistered(
        bytes32 indexed agentId,
        string name,
        string metadataURI,
        address indexed signer
    );
    event AgentActiveUpdated(bytes32 indexed agentId, bool active);
    event AgentMetadataUpdated(
        bytes32 indexed agentId,
        string name,
        string metadataURI
    );

    error EmptyName();
    error ZeroAddress();
    error AgentNotFound(bytes32 agentId);
    error SignerAlreadyRegistered(address signer);

    constructor() {
        _grantRole(ADMIN_ROLE, msg.sender);
    }

    /// @notice Register a new agent and derive a unique, deterministic agentId.
    function registerAgent(
        string calldata name,
        string calldata metadataURI,
        address signer
    ) external onlyRole(ADMIN_ROLE) returns (bytes32 agentId) {
        if (bytes(name).length == 0) revert EmptyName();
        if (signer == address(0)) revert ZeroAddress();
        if (agentIdBySigner[signer] != bytes32(0)) {
            revert SignerAlreadyRegistered(signer);
        }

        uint64 nowTs = uint64(block.timestamp);
        agentId = keccak256(
            abi.encode(block.chainid, address(this), ++agentCount, name, signer)
        );

        _agents[agentId] = Agent({
            agentId: agentId,
            name: name,
            metadataURI: metadataURI,
            signer: signer,
            active: true,
            registeredAt: nowTs,
            updatedAt: nowTs
        });
        agentIdBySigner[signer] = agentId;

        emit AgentRegistered(agentId, name, metadataURI, signer);
    }

    /// @notice Activate or deactivate an existing agent without changing its signer.
    function setAgentActive(
        bytes32 agentId,
        bool active
    ) external onlyRole(ADMIN_ROLE) {
        Agent storage agent = _requireAgent(agentId);
        agent.active = active;
        agent.updatedAt = uint64(block.timestamp);
        emit AgentActiveUpdated(agentId, active);
    }

    /// @notice Update the human-readable name and metadata URI of an agent.
    function updateMetadata(
        bytes32 agentId,
        string calldata name,
        string calldata metadataURI
    ) external onlyRole(ADMIN_ROLE) {
        if (bytes(name).length == 0) revert EmptyName();
        Agent storage agent = _requireAgent(agentId);
        agent.name = name;
        agent.metadataURI = metadataURI;
        agent.updatedAt = uint64(block.timestamp);
        emit AgentMetadataUpdated(agentId, name, metadataURI);
    }

    function getAgent(bytes32 agentId) external view returns (Agent memory) {
        return _requireAgent(agentId);
    }

    /// @notice True iff the address is bound to an active registered agent.
    function isActiveSigner(address signer) external view returns (bool) {
        bytes32 agentId = agentIdBySigner[signer];
        if (agentId == bytes32(0)) return false;
        Agent storage agent = _agents[agentId];
        return agent.active && agent.signer == signer;
    }

    function _requireAgent(
        bytes32 agentId
    ) private view returns (Agent storage agent) {
        agent = _agents[agentId];
        if (agent.registeredAt == 0) revert AgentNotFound(agentId);
    }
}
