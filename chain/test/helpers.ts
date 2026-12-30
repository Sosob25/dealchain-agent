import type { NetworkConnection } from "hardhat/types/network";

/// @dev Fixture for `networkHelpers.loadFixture(deployAll)`.
///      Deploys the full v1 testnet contract suite, wires roles and registers
///      the agent signer. Wallet order: admin, agentSigner, dealManager,
///      confirmer, payer, partner, treasury, approver.
export async function deployAll(connection: NetworkConnection) {
  const { viem } = connection;
  const publicClient = await viem.getPublicClient();
  const [admin, agentSigner, dealManager, confirmer, payer, partner, treasury, approver] =
    await viem.getWalletClients();

  const mockUSDC = await viem.deployContract("MockUSDC");
  const agentRegistry = await viem.deployContract("AgentRegistry");
  const decisionLog = await viem.deployContract("DecisionLog", [agentRegistry.address]);
  const revenueShare = await viem.deployContract("RevenueShare", [mockUSDC.address]);
  const dealEscrow = await viem.deployContract("DealEscrow", [
    mockUSDC.address,
    decisionLog.address,
    revenueShare.address,
  ]);

  // Register the agent whose signer will record decisions.
  await agentRegistry.write.registerAgent(
    ["DealChain Agent v1", "ipfs://dealchain-agent-v1", agentSigner.account.address],
    { account: admin.account },
  );
  const agentId = await agentRegistry.read.agentIdBySigner([
    agentSigner.account.address,
  ]);

  // Grant operational roles.
  await decisionLog.write.grantRole(
    [await decisionLog.read.RECORDER_ROLE(), agentSigner.account.address],
    { account: admin.account },
  );
  await decisionLog.write.grantRole(
    [await decisionLog.read.APPROVER_ROLE(), approver.account.address],
    { account: admin.account },
  );
  await revenueShare.write.grantRole(
    [await revenueShare.read.ESCROW_ROLE(), dealEscrow.address],
    { account: admin.account },
  );
  await dealEscrow.write.grantRole(
    [await dealEscrow.read.DEAL_MANAGER_ROLE(), dealManager.account.address],
    { account: admin.account },
  );
  await dealEscrow.write.grantRole(
    [await dealEscrow.read.CONFIRMER_ROLE(), confirmer.account.address],
    { account: admin.account },
  );

  return {
    mockUSDC,
    agentRegistry,
    decisionLog,
    revenueShare,
    dealEscrow,
    admin,
    agentSigner,
    dealManager,
    confirmer,
    payer,
    partner,
    treasury,
    approver,
    agentId,
    publicClient,
  };
}
