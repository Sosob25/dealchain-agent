import { buildModule } from "@nomicfoundation/hardhat-ignition/modules";
import { keccak256, toBytes } from "viem";

const RECORDER_ROLE = keccak256(toBytes("RECORDER_ROLE"));
const APPROVER_ROLE = keccak256(toBytes("APPROVER_ROLE"));
const ESCROW_ROLE = keccak256(toBytes("ESCROW_ROLE"));
const DEAL_MANAGER_ROLE = keccak256(toBytes("DEAL_MANAGER_ROLE"));
const CONFIRMER_ROLE = keccak256(toBytes("CONFIRMER_ROLE"));

export default buildModule("DealChain", (m) => {
  const deployer = m.getAccount(0);

  const mockUSDC = m.contract("MockUSDC");
  const agentRegistry = m.contract("AgentRegistry");
  const decisionLog = m.contract("DecisionLog", [agentRegistry]);
  const revenueShare = m.contract("RevenueShare", [mockUSDC]);
  const dealEscrow = m.contract("DealEscrow", [
    mockUSDC,
    decisionLog,
    revenueShare,
  ]);

  // All constructors grant DEFAULT_ADMIN_ROLE (and PAUSER/ADMIN roles) to the
  // deployer already; grant the cross-contract and operational roles needed.

  // DealEscrow must be allowed to configure splits and deposit released funds.
  m.call(revenueShare, "grantRole", [ESCROW_ROLE, dealEscrow], {
    id: "grantEscrowRoleToDealEscrow",
  });

  // Deployer acts as recorder/approver, deal manager and confirmer in the prototype.
  m.call(decisionLog, "grantRole", [RECORDER_ROLE, deployer], {
    id: "grantRecorderRoleToDeployer",
  });
  m.call(decisionLog, "grantRole", [APPROVER_ROLE, deployer], {
    id: "grantApproverRoleToDeployer",
  });
  m.call(dealEscrow, "grantRole", [DEAL_MANAGER_ROLE, deployer], {
    id: "grantDealManagerRoleToDeployer",
  });
  m.call(dealEscrow, "grantRole", [CONFIRMER_ROLE, deployer], {
    id: "grantConfirmerRoleToDeployer",
  });

  // Register one agent whose signer is the deployer for now (deployer holds ADMIN_ROLE).
  m.call(
    agentRegistry,
    "registerAgent",
    ["DealChain Agent v1", "ipfs://dealchain-agent-v1", deployer],
    { id: "registerDeployerAgent" },
  );

  return { mockUSDC, agentRegistry, decisionLog, revenueShare, dealEscrow };
});
