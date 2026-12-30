import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { network } from "hardhat";
import { getAddress, keccak256, toBytes } from "viem";
import type { Abi, Address } from "viem";

const ROLE_NAME = "RECORDER_ROLE";
const EXPECTED_ROLE_HASH =
  "0xf996da754c790e95d5c7ca3330cfcad529487fe9d1d8edb7afc65076fdf9adb4";
const AGENT_ADDRESS: Address = getAddress(
  "0x54c7e764549003fa1181bde620aede3aa0b367e9",
);
const SEPOLIA_EXPLORER_TX_BASE = "https://sepolia.etherscan.io/tx";

const chainRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);

async function main() {
  // 0xf996da754c790e95d5c7ca3330cfcad529487fe9d1d8edb7afc65076fdf9adb4 == keccak256("RECORDER_ROLE")
  const role = keccak256(toBytes(ROLE_NAME));
  if (role.toLowerCase() !== EXPECTED_ROLE_HASH) {
    throw new Error(
      `Role hash mismatch: keccak256("${ROLE_NAME}") is ${role}, expected ${EXPECTED_ROLE_HASH}`,
    );
  }

  const deployments = JSON.parse(
    await readFile(path.join(chainRoot, "deployments", "sepolia.json"), "utf8"),
  ) as { chainId?: number; DecisionLog?: string };

  if (!deployments.DecisionLog) {
    throw new Error(
      "DecisionLog address not found in deployments/sepolia.json",
    );
  }
  const decisionLogAddress: Address = getAddress(deployments.DecisionLog);

  const artifact = JSON.parse(
    await readFile(
      path.join(
        chainRoot,
        "artifacts",
        "contracts",
        "DecisionLog.sol",
        "DecisionLog.json",
      ),
      "utf8",
    ),
  ) as { abi: Abi };

  // Uses the `sepolia` network from hardhat.config.ts. Its deployer account and
  // RPC URL are resolved by Hardhat itself (SEPOLIA_PRIVATE_KEY / SEPOLIA_RPC_URL
  // from env vars or the Hardhat keystore). This script never touches keys.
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

    console.log(`Deployer (from): ${deployer.account.address}`);
    console.log(`DecisionLog:     ${decisionLogAddress}`);
    console.log(`Role (${ROLE_NAME}): ${role}`);
    console.log(`Agent:           ${AGENT_ADDRESS}`);

    const txHash = await deployer.writeContract({
      address: decisionLogAddress,
      abi: artifact.abi,
      functionName: "grantRole",
      args: [role, AGENT_ADDRESS],
      account: deployer.account,
      chain: deployer.chain,
    });

    console.log(`Transaction sent: ${txHash}`);
    const receipt = await publicClient.waitForTransactionReceipt({
      hash: txHash,
    });

    if (receipt.status !== "success") {
      throw new Error(`grantRole transaction reverted: ${txHash}`);
    }

    const hasRole = await publicClient.readContract({
      address: decisionLogAddress,
      abi: artifact.abi,
      functionName: "hasRole",
      args: [role, AGENT_ADDRESS],
    });

    console.log(`hasRole(role, agent): ${hasRole}`);
    console.log(`Etherscan: ${SEPOLIA_EXPLORER_TX_BASE}/${txHash}`);
  } finally {
    await connection.close();
  }
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : err);
  process.exitCode = 1;
});
