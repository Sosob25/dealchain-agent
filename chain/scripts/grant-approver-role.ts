import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { network } from "hardhat";
import { getAddress, isAddress, keccak256, toBytes, zeroAddress } from "viem";
import type { Abi, Address, Hash, Hex } from "viem";
import { config as loadDotenv } from "dotenv";

// Grants APPROVER_ROLE on DecisionLog to process.env.APPROVER_ADDRESS (required env
// var) idempotently and sets its approver rank to vp (3) in the off-chain approver
// rank registry read by scripts/run_full_demo.py.
//
// Contract reality (chain/contracts/DecisionLog.sol): DecisionLog has NO on-chain
// setApproverRank function and NO per-wallet rank mapping. Its real on-chain rank
// mechanism is the uint8 `approverRole` argument of
//   DecisionLog.recordApproval(bytes32 dealId, address approver, uint8 approverRole,
//                              bool approved, bytes32 approvalHash)
// which DecisionLog checks on-chain against MAX_APPROVER_ROLE (3) and the deal's
// requiredApprover (ApproverRoleTooLow). This script never invents a nonexistent
// contract call: it performs the real on-chain grantRole (when needed), verifies
// with hasRole, writes wallet -> vp (3) to data/approver_ranks.json (git-ignored),
// and prints that contract note explicitly.
const APPROVER_ROLE_NAME = "APPROVER_ROLE";
const VP_RANK = 3;
const VP_LABEL = "vp";
const RANK_NOTE =
  "Off-chain approver wallet tier registry for run_full_demo.py preflight; DecisionLog has no on-chain per-wallet rank mapping and enforces the approverRole argument per recordApproval call.";
const SEPOLIA_EXPLORER_TX_BASE = "https://sepolia.etherscan.io/tx";
const SEPOLIA_EXPLORER_ADDRESS_BASE = "https://sepolia.etherscan.io/address";

const chainRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);
const repoRoot = path.resolve(chainRoot, "..");

// Load root .env without overriding shell env vars (SEPOLIA_RPC_URL,
// SEPOLIA_PRIVATE_KEY, APPROVER_ADDRESS). quiet:true suppresses dotenv banners.
// Private keys are never read into variables or printed by this script.
loadDotenv({
  path: path.join(repoRoot, ".env"),
  override: false,
  quiet: true,
});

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

interface ApproverRankEntry {
  rank: number;
  label: string;
  updated_at: string;
  decision_log: string;
  grant_tx_hash: string | null;
}

interface ApproverRanksFile {
  version: number;
  updated_at: string;
  note: string;
  ranks: Record<string, ApproverRankEntry>;
}

function loadApproverRanksFile(filePath: string): ApproverRanksFile {
  let text: string;
  try {
    text = readFileSync(filePath, "utf8");
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code === "ENOENT") {
      return { version: 1, updated_at: "", note: RANK_NOTE, ranks: {} };
    }
    throw new Error(
      `Cannot read approver rank config at ${filePath} (${(err as Error).message}). ` +
        "Refusing to continue so existing rank entries are never overwritten blindly.",
    );
  }
  let raw: Partial<ApproverRanksFile>;
  try {
    raw = JSON.parse(text) as Partial<ApproverRanksFile>;
  } catch {
    throw new Error(
      `Approver rank config at ${filePath} is not valid JSON. Fix or move it aside before ` +
        "running this script (refusing to overwrite existing rank entries).",
    );
  }
  if (
    raw &&
    typeof raw === "object" &&
    !Array.isArray(raw) &&
    raw.ranks &&
    typeof raw.ranks === "object" &&
    !Array.isArray(raw.ranks)
  ) {
    return {
      version: 1,
      updated_at: typeof raw.updated_at === "string" ? raw.updated_at : "",
      note: typeof raw.note === "string" ? raw.note : RANK_NOTE,
      ranks: { ...raw.ranks } as Record<string, ApproverRankEntry>,
    };
  }
  throw new Error(
    `Approver rank config at ${filePath} does not contain a "ranks" object. ` +
      "Refusing to overwrite it.",
  );
}

function sanitizeErrorMessage(err: unknown): string {
  let msg = err instanceof Error ? err.message : String(err);
  for (const name of ["SEPOLIA_PRIVATE_KEY", "PINATA_JWT"]) {
    const secret = (process.env[name] ?? "").trim();
    if (secret) {
      msg = msg.split(secret).join("<redacted>");
      const bare = secret.replace(/^0x/i, "");
      if (bare.length >= 32) {
        msg = msg.split(bare).join("<redacted>");
        msg = msg.split(bare.toLowerCase()).join("<redacted>");
        msg = msg.split(bare.toUpperCase()).join("<redacted>");
      }
    }
  }
  // Never emit RPC API keys that may sit in URL query strings.
  msg = msg.replace(/(https?:\/\/[^\s?]+)\?[^\s]*/gi, "$1");
  return msg;
}

async function main() {
  const rawApprover = (process.env.APPROVER_ADDRESS ?? "").trim();
  if (!rawApprover) {
    throw new Error(
      "APPROVER_ADDRESS env var is required (the approver wallet address to grant APPROVER_ROLE and set approver rank to vp (3)). " +
        'Example (PowerShell, from chain/): $env:APPROVER_ADDRESS="0xYourApproverWallet"; npx hardhat run scripts/grant-approver-role.ts --network sepolia',
    );
  }
  if (
    !isAddress(rawApprover) ||
    getAddress(rawApprover) === getAddress(zeroAddress)
  ) {
    throw new Error(
      `APPROVER_ADDRESS is not a valid non-zero Ethereum address: ${rawApprover}`,
    );
  }
  const approverAddress: Address = getAddress(rawApprover);

  const deployments = JSON.parse(
    await readFile(path.join(chainRoot, "deployments", "sepolia.json"), "utf8"),
  ) as { chainId?: number; DecisionLog?: string };

  if (!deployments.DecisionLog) {
    throw new Error(
      "DecisionLog address not found in deployments/sepolia.json",
    );
  }
  const decisionLogAddress: Address = getAddress(deployments.DecisionLog);
  const decisionLogAbi = await loadArtifactAbi("DecisionLog");
  const approverRole = keccak256(toBytes(APPROVER_ROLE_NAME));
  const ranksPath = path.resolve(
    process.env.APPROVER_RANKS_PATH ??
      path.join(repoRoot, "data", "approver_ranks.json"),
  );
  // Validate existing rank config BEFORE any on-chain transaction so a corrupt
  // file can never cause a partial (granted on-chain, unrecorded config) outcome.
  const configData = loadApproverRanksFile(ranksPath);

  // Uses `sepolia` from hardhat.config.ts; Hardhat resolves deployer
  // SEPOLIA_PRIVATE_KEY and SEPOLIA_RPC_URL itself. This script never reads,
  // prints or touches raw private keys.
  const connection = await network.create("sepolia");

  try {
    const publicClient = await connection.viem.getPublicClient();
    const [deployer] = await connection.viem.getWalletClients();
    if (!deployer) {
      throw new Error(
        "No deployer account available on the sepolia network configuration (set SEPOLIA_PRIVATE_KEY for the DEFAULT_ADMIN_ROLE deployer).",
      );
    }

    const chainId = await publicClient.getChainId();
    if (
      deployments.chainId !== undefined &&
      chainId !== deployments.chainId
    ) {
      throw new Error(
        `Connected chain id ${chainId} does not match deployments/sepolia.json chainId ${deployments.chainId}.`,
      );
    }

    // Cross-check role constant and MAX_APPROVER_ROLE on-chain.
    const onchainApproverRole = (await publicClient.readContract({
      address: decisionLogAddress,
      abi: decisionLogAbi,
      functionName: APPROVER_ROLE_NAME,
      args: [],
    })) as Hex;
    if (onchainApproverRole.toLowerCase() !== approverRole.toLowerCase()) {
      throw new Error(
        "On-chain APPROVER_ROLE hash mismatch; check contract artifacts match deployments.",
      );
    }
    const maxApproverRole = Number(
      (await publicClient.readContract({
        address: decisionLogAddress,
        abi: decisionLogAbi,
        functionName: "MAX_APPROVER_ROLE",
        args: [],
      })) as bigint,
    );
    if (maxApproverRole !== VP_RANK) {
      throw new Error(
        `Unexpected DecisionLog MAX_APPROVER_ROLE ${maxApproverRole}; expected ${VP_RANK} (vp).`,
      );
    }

    const hasRoleFn = async (): Promise<boolean> =>
      (await publicClient.readContract({
        address: decisionLogAddress,
        abi: decisionLogAbi,
        functionName: "hasRole",
        args: [approverRole, approverAddress],
      })) as boolean;

    console.log(`Deployer (DEFAULT_ADMIN_ROLE holder): ${deployer.account.address}`);
    console.log(`Approver wallet:                        ${approverAddress}`);
    console.log(`DecisionLog:                            ${decisionLogAddress}`);
    console.log(`Role (${APPROVER_ROLE_NAME}):             ${approverRole}`);
    console.log(`Approver rank target:                   ${VP_LABEL} (${VP_RANK})`);

    const txLinks: string[] = [];
    let grantTxHash: string | null = null;

    const alreadyHasRole = await hasRoleFn();
    if (alreadyHasRole) {
      console.log(
        `Already granted (skipping grantRole tx): ${APPROVER_ROLE_NAME} on DecisionLog -> ${approverAddress}`,
      );
    } else {
      const hash: Hash = await deployer.writeContract({
        address: decisionLogAddress,
        abi: decisionLogAbi,
        functionName: "grantRole",
        args: [approverRole, approverAddress],
        account: deployer.account,
        chain: deployer.chain,
      });
      grantTxHash = hash;
      console.log(`${APPROVER_ROLE_NAME} grantRole tx sent: ${hash}`);

      const receipt = await publicClient.waitForTransactionReceipt({ hash });
      if (receipt.status !== "success") {
        throw new Error(
          `${APPROVER_ROLE_NAME} grantRole reverted on-chain: ${hash} (Etherscan: ${SEPOLIA_EXPLORER_TX_BASE}/${hash})`,
        );
      }
      txLinks.push(`${SEPOLIA_EXPLORER_TX_BASE}/${hash}`);
    }

    // Verify with hasRole regardless of whether a tx was sent this run.
    const nowHasRole = await hasRoleFn();
    if (!nowHasRole) {
      throw new Error(
        `hasRole(${APPROVER_ROLE_NAME}, ${approverAddress}) is still false on DecisionLog.`,
      );
    }
    console.log(
      `Verified with hasRole: ${APPROVER_ROLE_NAME} = true for ${approverAddress}`,
    );

    // Set approver wallet rank = vp (3) in the off-chain rank config read by run_full_demo.py.
    const existingKey = Object.keys(configData.ranks).find(
      (k) => k.toLowerCase() === approverAddress.toLowerCase(),
    );
    const previous = existingKey
      ? configData.ranks[existingKey]
      : undefined;
    const priorGrantTx =
      grantTxHash ??
      (previous && typeof previous.grant_tx_hash === "string"
        ? previous.grant_tx_hash
        : null);

    const rankAlreadySet =
      previous !== undefined &&
      Number(previous.rank) === VP_RANK &&
      String(previous.label).toLowerCase() === VP_LABEL &&
      (priorGrantTx === null || previous.grant_tx_hash === priorGrantTx);

    if (rankAlreadySet && existingKey === approverAddress) {
      console.log(
        `Approver rank already ${VP_LABEL} (${VP_RANK}) in ${ranksPath} (skipping file rewrite).`,
      );
    } else {
      if (existingKey && existingKey !== approverAddress) {
        delete configData.ranks[existingKey];
      }
      const nowIso = new Date().toISOString();
      configData.ranks[approverAddress] = {
        rank: VP_RANK,
        label: VP_LABEL,
        updated_at: nowIso,
        decision_log: decisionLogAddress,
        grant_tx_hash: priorGrantTx,
      };
      configData.updated_at = nowIso;
      mkdirSync(path.dirname(ranksPath), { recursive: true });
      const tmpPath = `${ranksPath}.${process.pid}.tmp`;
      writeFileSync(
        tmpPath,
        JSON.stringify(configData, null, 2) + "\n",
        "utf8",
      );
      renameSync(tmpPath, ranksPath);
      console.log(
        `Set approver rank ${VP_LABEL} (${VP_RANK}) for ${approverAddress} in ${ranksPath}`,
      );
    }

    const hasRankSetterInAbi = decisionLogAbi.some(
      (entry) =>
        entry.type === "function" &&
        (entry.name === "setApproverRank" ||
          entry.name === "setApproverRole"),
    );

    console.log("");
    console.log("Approver role and rank summary:");
    console.log(
      `hasRole(${APPROVER_ROLE_NAME}, ${approverAddress}) = ${nowHasRole}`,
    );
    console.log(
      `Configured approver rank: ${VP_LABEL} (${VP_RANK}) [off-chain config: ${ranksPath}]`,
    );
    if (!hasRankSetterInAbi) {
      console.log(
        "Contract note: DecisionLog has NO on-chain setApproverRank function or per-wallet rank mapping. " +
          "Its real on-chain rank check is DecisionLog.recordApproval(bytes32,address,uint8,bool,bytes32) " +
          `taking approverRole=${VP_LABEL} (${VP_RANK}) as the uint8 approverRole argument, validated on-chain ` +
          "against MAX_APPROVER_ROLE (3) and decision.requiredApprover (ApproverRoleTooLow). " +
          "run_full_demo.py reads this wallet rank config in preflight and passes approverRole within the wallet's configured rank to recordApproval.",
      );
    }
    if (txLinks.length === 0) {
      console.log(
        `APPROVER_ROLE was already granted; no grantRole transactions were sent.`,
      );
    } else {
      for (const link of txLinks) {
        console.log(`Etherscan: ${link}`);
      }
    }
    if (priorGrantTx) {
      console.log(
        `Grant tx Etherscan: ${SEPOLIA_EXPLORER_TX_BASE}/${priorGrantTx}`,
      );
    }
    console.log(
      `DecisionLog Etherscan: ${SEPOLIA_EXPLORER_ADDRESS_BASE}/${decisionLogAddress}`,
    );
    console.log(
      `Next step: set APPROVER_PRIVATE_KEY for ${approverAddress} in env/.env (never commit keys). ` +
        "run_full_demo.py (without --auto-only, for needs_approval) requires APPROVER_PRIVATE_KEY, " +
        "on-chain APPROVER_ROLE, configured wallet rank >= required approver, and proposer address != approver address before broadcasting.",
    );
  } finally {
    await connection.close();
  }
}

main().catch((err) => {
  console.error(sanitizeErrorMessage(err));
  process.exitCode = 1;
});
