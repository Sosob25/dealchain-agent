import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { network } from "hardhat";
import { getAddress, keccak256, toBytes } from "viem";
import type { Abi, Address, Hash, Hex } from "viem";

// Default agent wallet (same as grant-agent-role.ts / register-agent.ts).
// Override with `-- --agent 0x...` (or `AGENT_ADDRESS` env var) if needed.
const DEFAULT_AGENT_ADDRESS = "0x54c7e764549003fa1181bde620aede3aa0b367e9";
const SEPOLIA_EXPLORER_TX_BASE = "https://sepolia.etherscan.io/tx";

const DEAL_MANAGER_ROLE_NAME = "DEAL_MANAGER_ROLE";
const CONFIRMER_ROLE_NAME = "CONFIRMER_ROLE";
const ESCROW_ROLE_NAME = "ESCROW_ROLE";

const chainRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);

function argValue(flag: string): string | undefined {
  const index = process.argv.indexOf(flag);
  if (index === -1) return undefined;
  return process.argv[index + 1];
}

async function loadArtifactAbi(contractName: string): Promise<Abi> {
  const artifactPath = path.join(
    chainRoot,
    "artifacts",
    "contracts",
    `${contractName}.sol`,
    `${contractName}.json`,
  );
  const artifact = JSON.parse(await readFile(artifactPath, "utf8")) as {
    abi: Abi;
  };
  return artifact.abi;
}

async function main() {
  const agentAddress: Address = getAddress(
    argValue("--agent") ?? process.env.AGENT_ADDRESS ?? DEFAULT_AGENT_ADDRESS,
  );

  const deployments = JSON.parse(
    await readFile(path.join(chainRoot, "deployments", "sepolia.json"), "utf8"),
  ) as {
    chainId?: number;
    DealEscrow?: string;
    RevenueShare?: string;
  };

  if (!deployments.DealEscrow || !deployments.RevenueShare) {
    throw new Error(
      "DealEscrow and RevenueShare addresses are required in deployments/sepolia.json",
    );
  }
  const dealEscrowAddress: Address = getAddress(deployments.DealEscrow);
  const revenueShareAddress: Address = getAddress(deployments.RevenueShare);

  const dealEscrowAbi = await loadArtifactAbi("DealEscrow");
  const revenueShareAbi = await loadArtifactAbi("RevenueShare");

  const dealManagerRole = keccak256(toBytes(DEAL_MANAGER_ROLE_NAME));
  const confirmerRole = keccak256(toBytes(CONFIRMER_ROLE_NAME));
  const revenueShareEscrowRole = keccak256(toBytes(ESCROW_ROLE_NAME));

  // Uses `sepolia` from hardhat.config.ts; Hardhat resolves the deployer account
  // (must hold DEFAULT_ADMIN_ROLE on DealEscrow / RevenueShare) and RPC URL itself
  // from SEPOLIA_PRIVATE_KEY / SEPOLIA_RPC_URL (env or Hardhat keystore).
  // This script never reads, prints or touches private keys.
  const connection = await network.create("sepolia");

  try {
    const publicClient = await connection.viem.getPublicClient();
    const [deployer] = await connection.viem.getWalletClients();
    if (!deployer) {
      throw new Error(
        "No deployer account available on the sepolia network configuration (set SEPOLIA_PRIVATE_KEY).",
      );
    }

    const chainId = await publicClient.getChainId();
    if (deployments.chainId !== undefined && chainId !== deployments.chainId) {
      throw new Error(
        `Connected chain id ${chainId} does not match deployments/sepolia.json chainId ${deployments.chainId}.`,
      );
    }

    // Cross-check keccak256(roleName) against on-chain role constants.
    const onchainDealManager = (await publicClient.readContract({
      address: dealEscrowAddress,
      abi: dealEscrowAbi,
      functionName: DEAL_MANAGER_ROLE_NAME,
      args: [],
    })) as Hex;
    const onchainConfirmer = (await publicClient.readContract({
      address: dealEscrowAddress,
      abi: dealEscrowAbi,
      functionName: CONFIRMER_ROLE_NAME,
      args: [],
    })) as Hex;
    const onchainEscrowRole = (await publicClient.readContract({
      address: revenueShareAddress,
      abi: revenueShareAbi,
      functionName: ESCROW_ROLE_NAME,
      args: [],
    })) as Hex;

    if (
      onchainDealManager.toLowerCase() !== dealManagerRole.toLowerCase() ||
      onchainConfirmer.toLowerCase() !== confirmerRole.toLowerCase() ||
      onchainEscrowRole.toLowerCase() !== revenueShareEscrowRole.toLowerCase()
    ) {
      throw new Error(
        "On-chain role constant hash mismatch; check contract artifacts match deployments.",
      );
    }

    console.log(`Deployer (DEFAULT_ADMIN_ROLE holder): ${deployer.account.address}`);
    console.log(`Agent wallet:                         ${agentAddress}`);
    console.log(`DealEscrow:                           ${dealEscrowAddress}`);
    console.log(`RevenueShare:                         ${revenueShareAddress}`);

    const txLinks: string[] = [];

    const hasRole = async (
      address: Address,
      abi: Abi,
      role: Hex,
      target: Address,
    ): Promise<boolean> =>
      (await publicClient.readContract({
        address,
        abi,
        functionName: "hasRole",
        args: [role, target],
      })) as boolean;

    const ensureRole = async (
      label: string,
      address: Address,
      abi: Abi,
      role: Hex,
      target: Address,
    ): Promise<void> => {
      const already = await hasRole(address, abi, role, target);
      if (already) {
        console.log(`Already granted (skipping): ${label} -> ${target}`);
        return;
      }

      const hash: Hash = await deployer.writeContract({
        address,
        abi,
        functionName: "grantRole",
        args: [role, target],
        account: deployer.account,
        chain: deployer.chain,
      });
      console.log(`${label} grantRole tx sent: ${hash}`);
      console.log(`Etherscan: ${SEPOLIA_EXPLORER_TX_BASE}/${hash}`);

      const receipt = await publicClient.waitForTransactionReceipt({ hash });
      if (receipt.status !== "success") {
        throw new Error(`${label} grantRole reverted on-chain: ${hash}`);
      }

      const nowHas = await hasRole(address, abi, role, target);
      if (!nowHas) {
        throw new Error(`hasRole still false after successful tx for ${label}`);
      }
      console.log(`Confirmed hasRole = true for ${label}`);
      txLinks.push(`${SEPOLIA_EXPLORER_TX_BASE}/${hash}`);
    };

    await ensureRole(
      `${DEAL_MANAGER_ROLE_NAME} on DealEscrow (needed for createDeal)`,
      dealEscrowAddress,
      dealEscrowAbi,
      dealManagerRole,
      agentAddress,
    );
    await ensureRole(
      `${CONFIRMER_ROLE_NAME} on DealEscrow (needed for confirmMilestone)`,
      dealEscrowAddress,
      dealEscrowAbi,
      confirmerRole,
      agentAddress,
    );
    await ensureRole(
      `${ESCROW_ROLE_NAME} on RevenueShare for DealEscrow contract (needed for RevenueShare.deposit)`,
      revenueShareAddress,
      revenueShareAbi,
      revenueShareEscrowRole,
      dealEscrowAddress,
    );

    console.log("");
    console.log("Escrow role summary:");
    if (txLinks.length === 0) {
      console.log("All required roles were already granted; no transactions sent.");
    } else {
      for (const link of txLinks) {
        console.log(`Etherscan: ${link}`);
      }
    }
    console.log(
      "Note: fund(dealId) needs no role, but msg.sender must equal deal.payer with MockUSDC balance + allowance.",
    );
    console.log(
      "Note: MockUSDC.mint is public (no role) and MockUSDC.approve is standard ERC-20.",
    );
    console.log(
      "Note: AgentRegistry active signer + DecisionLog RECORDER_ROLE are only for recordDecision, not DealEscrow.",
    );
  } finally {
    await connection.close();
  }
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : err);
  process.exitCode = 1;
});
