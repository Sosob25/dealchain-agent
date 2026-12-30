import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { network } from "hardhat";
import { getAddress, zeroHash } from "viem";
import type { Abi, Address, Hash, Hex } from "viem";

const AGENT_WALLET: Address = getAddress(
  "0x54c7e764549003fa1181bde620aede3aa0b367e9",
);
const AGENT_NAME = "DealChain Agent v1 (Sepolia recorder)";
const AGENT_METADATA_URI = "ipfs://dealchain-agent-v1";
const SEPOLIA_EXPLORER_TX_BASE = "https://sepolia.etherscan.io/tx";

const chainRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);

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
  const deployments = JSON.parse(
    await readFile(path.join(chainRoot, "deployments", "sepolia.json"), "utf8"),
  ) as { chainId?: number; AgentRegistry?: string; DecisionLog?: string };

  if (!deployments.AgentRegistry || !deployments.DecisionLog) {
    throw new Error(
      "AgentRegistry and/or DecisionLog missing in deployments/sepolia.json",
    );
  }
  const agentRegistryAddress = getAddress(deployments.AgentRegistry);
  const decisionLogAddress = getAddress(deployments.DecisionLog);

  const registryAbi = await loadArtifactAbi("AgentRegistry");
  const decisionLogAbi = await loadArtifactAbi("DecisionLog");

  // Uses `sepolia` from hardhat.config.ts; Hardhat resolves the deployer account
  // and RPC URL itself (SEPOLIA_PRIVATE_KEY / SEPOLIA_RPC_URL from env or the
  // Hardhat keystore). This script never touches private keys or .env.
  const connection = await network.create("sepolia");

  try {
    const publicClient = await connection.viem.getPublicClient();
    const [deployer] = await connection.viem.getWalletClients();
    if (!deployer) {
      throw new Error(
        "No deployer account available on the sepolia network configuration.",
      );
    }

    const chainId = await publicClient.getChainId();
    if (deployments.chainId !== undefined && chainId !== deployments.chainId) {
      throw new Error(
        `Connected chain id ${chainId} does not match deployments/sepolia.json chainId ${deployments.chainId}.`,
      );
    }

    const txLinks: string[] = [];

    const sendAndWait = async (
      label: string,
      request: {
        address: Address;
        abi: Abi;
        functionName: string;
        args: readonly unknown[];
      },
    ): Promise<Hash> => {
      const hash = await deployer.writeContract({
        ...request,
        account: deployer.account,
        chain: deployer.chain,
      });
      console.log(`${label} tx sent: ${hash}`);
      const receipt = await publicClient.waitForTransactionReceipt({ hash });
      if (receipt.status !== "success") {
        throw new Error(`${label} reverted on-chain: ${hash}`);
      }
      const url = `${SEPOLIA_EXPLORER_TX_BASE}/${hash}`;
      txLinks.push(url);
      console.log(`${label} confirmed (block ${receipt.blockNumber}): ${url}`);
      return hash;
    };

    // 1. Deployer needs ADMIN_ROLE (= DEFAULT_ADMIN_ROLE) on AgentRegistry to register/activate.
    const adminRole = await publicClient.readContract({
      address: agentRegistryAddress,
      abi: registryAbi,
      functionName: "ADMIN_ROLE",
      args: [],
    });

    const deployerIsAdmin = await publicClient.readContract({
      address: agentRegistryAddress,
      abi: registryAbi,
      functionName: "hasRole",
      args: [adminRole, deployer.account.address],
    });
    if (!deployerIsAdmin) {
      throw new Error(
        `Deployer ${deployer.account.address} does not hold ADMIN_ROLE on AgentRegistry ${agentRegistryAddress}.`,
      );
    }

    // 2. Register signer (or reactivate an existing registration — signers cannot be re-registered).
    let agentId = (await publicClient.readContract({
      address: agentRegistryAddress,
      abi: registryAbi,
      functionName: "agentIdBySigner",
      args: [AGENT_WALLET],
    })) as Hex;

    if (agentId === zeroHash) {
      await sendAndWait("registerAgent", {
        address: agentRegistryAddress,
        abi: registryAbi,
        functionName: "registerAgent",
        args: [AGENT_NAME, AGENT_METADATA_URI, AGENT_WALLET],
      });

      agentId = (await publicClient.readContract({
        address: agentRegistryAddress,
        abi: registryAbi,
        functionName: "agentIdBySigner",
        args: [AGENT_WALLET],
      })) as Hex;
    } else {
      console.log(`Signer already registered with agentId ${agentId}; skipping registerAgent.`);
      const agent = (await publicClient.readContract({
        address: agentRegistryAddress,
        abi: registryAbi,
        functionName: "getAgent",
        args: [agentId],
      })) as { signer: Address; active: boolean };

      if (agent.signer.toLowerCase() !== AGENT_WALLET.toLowerCase()) {
        throw new Error(
          `Registry mismatch: agent ${agentId} has signer ${agent.signer}, expected ${AGENT_WALLET}.`,
        );
      }
    }

    const isActiveBeforeRoleCheck = (await publicClient.readContract({
      address: agentRegistryAddress,
      abi: registryAbi,
      functionName: "isActiveSigner",
      args: [AGENT_WALLET],
    })) as boolean;

    if (!isActiveBeforeRoleCheck) {
      await sendAndWait("setAgentActive(agentId, true)", {
        address: agentRegistryAddress,
        abi: registryAbi,
        functionName: "setAgentActive",
        args: [agentId, true],
      });
    }

    // 3. DecisionLog.recordDecision also has onlyRole(RECORDER_ROLE); ensure wallet holds it.
    const recorderRole = await publicClient.readContract({
      address: decisionLogAddress,
      abi: decisionLogAbi,
      functionName: "RECORDER_ROLE",
      args: [],
    });

    const walletHasRecorderRole = (await publicClient.readContract({
      address: decisionLogAddress,
      abi: decisionLogAbi,
      functionName: "hasRole",
      args: [recorderRole, AGENT_WALLET],
    })) as boolean;

    if (!walletHasRecorderRole) {
      const defaultAdminRole = zeroHash;
      const canGrant = (await publicClient.readContract({
        address: decisionLogAddress,
        abi: decisionLogAbi,
        functionName: "hasRole",
        args: [defaultAdminRole, deployer.account.address],
      })) as boolean;

      if (!canGrant) {
        console.warn(
          `Warning: wallet lacks RECORDER_ROLE on DecisionLog and deployer lacks DEFAULT_ADMIN_ROLE to grant it.`,
        );
      } else {
        await sendAndWait("DecisionLog.grantRole(RECORDER_ROLE, agent)", {
          address: decisionLogAddress,
          abi: decisionLogAbi,
          functionName: "grantRole",
          args: [recorderRole, AGENT_WALLET],
        });
      }
    }

    // 4. Final on-chain checks and summary output.
    const isActiveSigner = await publicClient.readContract({
      address: agentRegistryAddress,
      abi: registryAbi,
      functionName: "isActiveSigner",
      args: [AGENT_WALLET],
    });

    const finalHasRecorderRole = await publicClient.readContract({
      address: decisionLogAddress,
      abi: decisionLogAbi,
      functionName: "hasRole",
      args: [recorderRole, AGENT_WALLET],
    });

    console.log("");
    console.log(`isActiveSigner(${AGENT_WALLET}): ${isActiveSigner}`);
    console.log(`hasRole(RECORDER_ROLE, ${AGENT_WALLET}): ${finalHasRecorderRole}`);
    console.log("Etherscan tx links:");
    if (txLinks.length === 0) {
      console.log("  (no transactions needed — wallet was already registered and active)");
    }
    for (const url of txLinks) {
      console.log(`  ${url}`);
    }
  } finally {
    await connection.close();
  }
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : err);
  process.exitCode = 1;
});
