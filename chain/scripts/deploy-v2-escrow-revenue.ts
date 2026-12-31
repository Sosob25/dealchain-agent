import {
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  writeFileSync,
} from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { network } from "hardhat";
import { getAddress, isAddress, keccak256, toBytes, zeroAddress } from "viem";
import type { Abi, Address, Hash, Hex } from "viem";
import { config as loadDotenv } from "dotenv";

// Deploys a NEW RevenueShare + DealEscrow pair ("v2") on Sepolia that REUSES the
// existing v1 DecisionLog and MockUSDC (never redeploys them), wires the required
// roles, verifies hasRole on-chain, and writes a SEPARATE deployment record
// (default chain/deployments/sepolia-v2.json) that records the old addresses
// under "v1" and the new pair under "v2".
//
// HARD GUARANTEES:
// - Never writes to chain/deployments/sepolia.json or chain/ignition/** (refuses
//   any --out pointing there, even with --force).
// - Never redeploys or mutates DecisionLog, MockUSDC, or the v1 contracts; all v1
//   deals, escrows and RevenueShare credits stay on the v1 contracts.
// - Never reads, prints, or writes private keys. Hardhat resolves SEPOLIA_PRIVATE_KEY
//   and SEPOLIA_RPC_URL itself from env / root .env (override: false).
//
// Usage (from chain/; Hardhat 3 `run` does not forward extra CLI flags, so options
// are passed as environment variables):
//   npx hardhat run scripts/deploy-v2-escrow-revenue.ts --network sepolia
//   $env:AGENT_ADDRESS="0xAgentWallet"; npx hardhat run scripts/deploy-v2-escrow-revenue.ts --network sepolia

const DEFAULT_AGENT_ADDRESS = "0x54c7e764549003fa1181bde620aede3aa0b367e9";
const SEPOLIA_CHAIN_ID = 11155111;
const SEPOLIA_EXPLORER_TX_BASE = "https://sepolia.etherscan.io/tx";
const SEPOLIA_EXPLORER_ADDRESS_BASE = "https://sepolia.etherscan.io/address";

const ESCROW_ROLE_NAME = "ESCROW_ROLE";
const DEAL_MANAGER_ROLE_NAME = "DEAL_MANAGER_ROLE";
const CONFIRMER_ROLE_NAME = "CONFIRMER_ROLE";

const chainRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);
const repoRoot = path.resolve(chainRoot, "..");
const v1DeploymentFile = path.join(chainRoot, "deployments", "sepolia.json");
const defaultOutFile = path.join(chainRoot, "deployments", "sepolia-v2.json");
const ignitionDir = path.join(chainRoot, "ignition");

function argValue(flag: string): string | undefined {
  const index = process.argv.indexOf(flag);
  if (index === -1) return undefined;
  return process.argv[index + 1];
}

function printUsage(): void {
  console.log(`deploy-v2-escrow-revenue.ts

Deploys a NEW RevenueShare + DealEscrow ("v2") on Sepolia reusing existing v1
DecisionLog and MockUSDC from chain/deployments/sepolia.json (read-only), then:
  1. Grants ESCROW_ROLE on the new RevenueShare to the new DealEscrow.
  2. Grants DEAL_MANAGER_ROLE and CONFIRMER_ROLE on the new DealEscrow to the agent wallet.
  3. Verifies every grant with hasRole == true and writes a NEW JSON file with
     "v1" (old addresses) and "v2" (new addresses) plus reused contract addresses.
     chain/deployments/sepolia.json and ignition journals are never modified.

Run (PowerShell, from chain/, Node.js 22 on PATH; root .env or shell env provides
SEPOLIA_RPC_URL and SEPOLIA_PRIVATE_KEY for the deployer wallet):
  npx hardhat compile
  npx hardhat run scripts/deploy-v2-escrow-revenue.ts --network sepolia

  # Custom agent wallet / output path via env vars (Hardhat 3 run has no script args):
  $env:AGENT_ADDRESS="0xYourAgentWallet"
  npx hardhat run scripts/deploy-v2-escrow-revenue.ts --network sepolia
  Remove-Item Env:\\AGENT_ADDRESS

Environment options (also supports --flag value if run outside Hardhat 3 CLI):
  AGENT_ADDRESS      Agent wallet for DEAL_MANAGER_ROLE + CONFIRMER_ROLE on the new
                     DealEscrow (default ${DEFAULT_AGENT_ADDRESS}).
  DEPLOY_V2_OUT      Output JSON path (default chain/deployments/sepolia-v2.json).
                     Must NOT be chain/deployments/sepolia.json or inside chain/ignition/.
  DEPLOY_V2_FORCE    Set to "1" or "true" to overwrite an existing DEPLOY_V2_OUT file
                     (never sepolia.json / ignition/).
  DEPLOY_V2_HELP     Set to "1" to print this message and exit without env/keys/RPC.

After running, point EscrowClient at the v2 pair explicitly if desired:
  EscrowClient(addresses_path="chain/deployments/sepolia-v2.json")
(Default Python scripts keep reading chain/deployments/sepolia.json = v1.)`);
}

function sanitizeErrorMessage(err: unknown): string {
  let msg = err instanceof Error ? err.message : String(err);
  for (const name of ["SEPOLIA_PRIVATE_KEY", "PINATA_JWT", "ETHERSCAN_API_KEY"]) {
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
  // Strip query strings (RPC API keys) and credentials in URLs from error text.
  msg = msg.replace(/(https?:\/\/)[^\s/@]+@/gi, "$1");
  msg = msg.replace(/(https?:\/\/[^\s?]+)\?[^\s]*/gi, "$1");
  return msg;
}

function requireNonZeroAddress(value: unknown, label: string): Address {
  if (typeof value !== "string" || !isAddress(value)) {
    throw new Error(`Invalid ${label} address in deployment config: ${String(value)}`);
  }
  const addr = getAddress(value);
  if (addr === getAddress(zeroAddress)) {
    throw new Error(`${label} address must not be the zero address.`);
  }
  return addr;
}

async function loadArtifact(
  contractName: string,
): Promise<{ abi: Abi; bytecode: Hex }> {
  const artifactPath = path.join(
    chainRoot,
    "artifacts",
    "contracts",
    `${contractName}.sol`,
    `${contractName}.json`,
  );
  if (!existsSync(artifactPath)) {
    throw new Error(
      `Hardhat artifact not found: ${artifactPath}. Run \`npx hardhat compile\` in chain/ first.`,
    );
  }
  const artifact = JSON.parse(await readFile(artifactPath, "utf8")) as {
    abi: Abi;
    bytecode: Hex;
  };
  if (!artifact.abi || !artifact.bytecode || artifact.bytecode === "0x") {
    throw new Error(`Artifact missing ABI or bytecode: ${artifactPath}`);
  }
  return { abi: artifact.abi, bytecode: artifact.bytecode };
}

function writeJsonAtomic(filePath: string, data: unknown): void {
  mkdirSync(path.dirname(filePath), { recursive: true });
  const tmpPath = `${filePath}.tmp-${process.pid}`;
  writeFileSync(tmpPath, `${JSON.stringify(data, null, 2)}\n`, "utf8");
  renameSync(tmpPath, filePath);
}

function envFlagEnabled(name: string): boolean {
  const v = (process.env[name] ?? "").trim().toLowerCase();
  return v === "1" || v === "true" || v === "yes";
}

async function main(): Promise<void> {
  if (process.argv.includes("--help") || envFlagEnabled("DEPLOY_V2_HELP")) {
    printUsage();
    return;
  }

  // Load root .env without overriding shell env vars (SEPOLIA_RPC_URL,
  // SEPOLIA_PRIVATE_KEY, AGENT_ADDRESS). Only after help early return.
  loadDotenv({
    path: path.join(repoRoot, ".env"),
    override: false,
    quiet: true,
  });

  const rawAgent =
    process.env.AGENT_ADDRESS ??
    argValue("--agent") ??
    DEFAULT_AGENT_ADDRESS;
  const agentAddress = requireNonZeroAddress(rawAgent, "AGENT_ADDRESS");
  const outPath = path.resolve(
    process.env.DEPLOY_V2_OUT ?? argValue("--out") ?? defaultOutFile,
  );
  const force = envFlagEnabled("DEPLOY_V2_FORCE") || process.argv.includes("--force");

  // Guard output path BEFORE any network connection or transaction.
  const relToIgnition = path.relative(ignitionDir, outPath);
  const insideIgnition =
    relToIgnition === "" || (!relToIgnition.startsWith("..") && !path.isAbsolute(relToIgnition));
  if (outPath === v1DeploymentFile || insideIgnition) {
    throw new Error(
      `Refusing to write ${outPath}: old deployment records (chain/deployments/sepolia.json) ` +
        "and chain/ignition/** must never be modified. Choose a separate DEPLOY_V2_OUT path.",
    );
  }
  if (existsSync(outPath) && !force) {
    throw new Error(
      `Output file already exists: ${outPath}. Set DEPLOY_V2_OUT to a new path or DEPLOY_V2_FORCE=1 ` +
        "(refusing to overwrite before deploying).",
    );
  }

  const v1Raw = JSON.parse(
    readFileSync(v1DeploymentFile, "utf8"),
  ) as Record<string, unknown>;
  const v1ChainId =
    typeof v1Raw.chainId === "number" ? v1Raw.chainId : SEPOLIA_CHAIN_ID;
  if (v1ChainId !== SEPOLIA_CHAIN_ID) {
    throw new Error(
      `Expected chainId ${SEPOLIA_CHAIN_ID} in deployments/sepolia.json, found ${v1ChainId}.`,
    );
  }

  const mockUsdcAddress = requireNonZeroAddress(v1Raw.MockUSDC, "MockUSDC (reused)");
  const decisionLogAddress = requireNonZeroAddress(v1Raw.DecisionLog, "DecisionLog (reused)");
  const v1RevenueShare = requireNonZeroAddress(v1Raw.RevenueShare, "v1 RevenueShare");
  const v1DealEscrow = requireNonZeroAddress(v1Raw.DealEscrow, "v1 DealEscrow");
  const v1AgentRegistry =
    typeof v1Raw.AgentRegistry === "string" && isAddress(v1Raw.AgentRegistry)
      ? getAddress(v1Raw.AgentRegistry)
      : undefined;

  // Load artifacts and validate role hashes before broadcasting anything.
  const revenueShareArt = await loadArtifact("RevenueShare");
  const dealEscrowArt = await loadArtifact("DealEscrow");
  const usdcAbi = (await loadArtifact("MockUSDC")).abi;
  const decisionLogAbi = (await loadArtifact("DecisionLog")).abi;

  const escrowRoleHash = keccak256(toBytes(ESCROW_ROLE_NAME));
  const dealManagerRoleHash = keccak256(toBytes(DEAL_MANAGER_ROLE_NAME));
  const confirmerRoleHash = keccak256(toBytes(CONFIRMER_ROLE_NAME));

  const connection = await network.create("sepolia");

  try {
    const publicClient = await connection.viem.getPublicClient();
    const [deployer] = await connection.viem.getWalletClients();
    if (!deployer) {
      throw new Error(
        "No deployer account available on the sepolia network configuration " +
          "(set SEPOLIA_PRIVATE_KEY for the deployer wallet that will hold DEFAULT_ADMIN_ROLE on the new contracts).",
      );
    }

    const chainId = await publicClient.getChainId();
    if (chainId !== SEPOLIA_CHAIN_ID) {
      throw new Error(
        `Connected chain id ${chainId} != Sepolia ${SEPOLIA_CHAIN_ID}. Refusing to deploy.`,
      );
    }

    const deployerBalance = await publicClient.getBalance({
      address: deployer.account.address,
    });
    if (deployerBalance === 0n) {
      throw new Error(
        `Deployer ${deployer.account.address} has 0 Sepolia ETH; fund it before deploying.`,
      );
    }

    // Verify reused contracts are live contracts on Sepolia before deploying.
    for (const [label, addr] of [
      ["MockUSDC", mockUsdcAddress],
      ["DecisionLog", decisionLogAddress],
    ] as const) {
      const code = await publicClient.getCode({ address: addr });
      if (!code || code === "0x") {
        throw new Error(`${label} at ${addr} has no bytecode on chain ${chainId}.`);
      }
    }
    const usdcDecimals = (await publicClient.readContract({
      address: mockUsdcAddress,
      abi: usdcAbi,
      functionName: "decimals",
      args: [],
    })) as number;
    if (Number(usdcDecimals) !== 6) {
      throw new Error(
        `Reused MockUSDC at ${mockUsdcAddress} has unexpected decimals ${usdcDecimals} (expected 6).`,
      );
    }
    await publicClient.readContract({
      address: decisionLogAddress,
      abi: decisionLogAbi,
      functionName: "MAX_APPROVER_ROLE",
      args: [],
    });

    console.log("Preflight OK (Sepolia chainId 11155111, reused contracts live):");
    console.log(`Deployer (will hold DEFAULT_ADMIN_ROLE on v2): ${deployer.account.address}`);
    console.log(`Agent wallet (DealEscrow roles target):         ${agentAddress}`);
    console.log(`Reusing MockUSDC (unchanged):                   ${mockUsdcAddress}`);
    console.log(`Reusing DecisionLog (unchanged):                ${decisionLogAddress}`);
    console.log(`v1 RevenueShare (untouched):                    ${v1RevenueShare}`);
    console.log(`v1 DealEscrow (untouched):                      ${v1DealEscrow}`);
    console.log(`New deployment record will be written to:       ${outPath}`);

    const txLinks: string[] = [];
    const txHashes: Record<string, string> = {};

    const deployNew = async (
      label: string,
      key: string,
      artifact: { abi: Abi; bytecode: Hex },
      args: readonly Address[],
    ): Promise<Address> => {
      const hash: Hash = await deployer.deployContract({
        abi: artifact.abi,
        bytecode: artifact.bytecode,
        args,
        account: deployer.account,
        chain: deployer.chain,
      });
      txHashes[`${key}Deploy`] = hash;
      console.log(`${label} deploy tx sent: ${hash}`);
      console.log(`Etherscan: ${SEPOLIA_EXPLORER_TX_BASE}/${hash}`);

      const receipt = await publicClient.waitForTransactionReceipt({ hash });
      if (receipt.status !== "success" || !receipt.contractAddress) {
        throw new Error(`${label} deployment failed or reverted: ${hash}`);
      }
      const address = getAddress(receipt.contractAddress);
      const code = await publicClient.getCode({ address });
      if (!code || code === "0x") {
        throw new Error(`${label} deployed at ${address} but has no runtime code.`);
      }
      txLinks.push(`${SEPOLIA_EXPLORER_TX_BASE}/${hash}`);
      console.log(`${label} deployed at: ${address}`);
      console.log(`Address page: ${SEPOLIA_EXPLORER_ADDRESS_BASE}/${address}`);
      return address;
    };

    const newRevenueShareAddress = await deployNew(
      "RevenueShare (v2)",
      "revenueShareV2",
      revenueShareArt,
      [mockUsdcAddress],
    );

    const newDealEscrowAddress = await deployNew(
      "DealEscrow (v2)",
      "dealEscrowV2",
      dealEscrowArt,
      [mockUsdcAddress, decisionLogAddress, newRevenueShareAddress],
    );

    // Verify immutable wiring on the freshly deployed pair.
    const rsToken = getAddress(
      (await publicClient.readContract({
        address: newRevenueShareAddress,
        abi: revenueShareArt.abi,
        functionName: "token",
        args: [],
      })) as string,
    );
    const escToken = getAddress(
      (await publicClient.readContract({
        address: newDealEscrowAddress,
        abi: dealEscrowArt.abi,
        functionName: "token",
        args: [],
      })) as string,
    );
    const escDecisionLog = getAddress(
      (await publicClient.readContract({
        address: newDealEscrowAddress,
        abi: dealEscrowArt.abi,
        functionName: "decisionLog",
        args: [],
      })) as string,
    );
    const escRevenueShare = getAddress(
      (await publicClient.readContract({
        address: newDealEscrowAddress,
        abi: dealEscrowArt.abi,
        functionName: "revenueShare",
        args: [],
      })) as string,
    );
    if (
      rsToken !== mockUsdcAddress ||
      escToken !== mockUsdcAddress ||
      escDecisionLog !== decisionLogAddress ||
      escRevenueShare !== newRevenueShareAddress
    ) {
      throw new Error("Deployed v2 immutable wiring mismatch; aborting before role grants.");
    }

    // Cross-check on-chain role constant hashes before granting.
    const onchainEscrowRole = (await publicClient.readContract({
      address: newRevenueShareAddress,
      abi: revenueShareArt.abi,
      functionName: ESCROW_ROLE_NAME,
      args: [],
    })) as Hex;
    const onchainDealManagerRole = (await publicClient.readContract({
      address: newDealEscrowAddress,
      abi: dealEscrowArt.abi,
      functionName: DEAL_MANAGER_ROLE_NAME,
      args: [],
    })) as Hex;
    const onchainConfirmerRole = (await publicClient.readContract({
      address: newDealEscrowAddress,
      abi: dealEscrowArt.abi,
      functionName: CONFIRMER_ROLE_NAME,
      args: [],
    })) as Hex;
    if (
      onchainEscrowRole.toLowerCase() !== escrowRoleHash.toLowerCase() ||
      onchainDealManagerRole.toLowerCase() !== dealManagerRoleHash.toLowerCase() ||
      onchainConfirmerRole.toLowerCase() !== confirmerRoleHash.toLowerCase()
    ) {
      throw new Error("On-chain role constant hash mismatch on deployed v2 contracts.");
    }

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
      key: string,
      label: string,
      address: Address,
      abi: Abi,
      role: Hex,
      target: Address,
    ): Promise<boolean> => {
      if (await hasRole(address, abi, role, target)) {
        console.log(`Already granted (skipping): ${label}`);
        return true;
      }
      const hash: Hash = await deployer.writeContract({
        address,
        abi,
        functionName: "grantRole",
        args: [role, target],
        account: deployer.account,
        chain: deployer.chain,
      });
      txHashes[key] = hash;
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
      txLinks.push(`${SEPOLIA_EXPLORER_TX_BASE}/${hash}`);
      console.log(`Confirmed hasRole = true for ${label}`);
      return nowHas;
    };

    const roleChecks = {
      escrowRoleOnRevenueShareForDealEscrow: await ensureRole(
        "grantEscrowRoleOnRevenueShare",
        `${ESCROW_ROLE_NAME} on new RevenueShare -> new DealEscrow`,
        newRevenueShareAddress,
        revenueShareArt.abi,
        escrowRoleHash,
        newDealEscrowAddress,
      ),
      dealManagerRoleOnDealEscrowForAgent: await ensureRole(
        "grantDealManagerRoleOnDealEscrow",
        `${DEAL_MANAGER_ROLE_NAME} on new DealEscrow -> agent ${agentAddress}`,
        newDealEscrowAddress,
        dealEscrowArt.abi,
        dealManagerRoleHash,
        agentAddress,
      ),
      confirmerRoleOnDealEscrowForAgent: await ensureRole(
        "grantConfirmerRoleOnDealEscrow",
        `${CONFIRMER_ROLE_NAME} on new DealEscrow -> agent ${agentAddress}`,
        newDealEscrowAddress,
        dealEscrowArt.abi,
        confirmerRoleHash,
        agentAddress,
      ),
    };

    const nowIso = new Date().toISOString();
    const v1Record: Record<string, string> = {
      RevenueShare: v1RevenueShare,
      DealEscrow: v1DealEscrow,
      DecisionLog: decisionLogAddress,
      MockUSDC: mockUsdcAddress,
    };
    if (v1AgentRegistry) {
      v1Record.AgentRegistry = v1AgentRegistry;
    }

    const output = {
      chainId: SEPOLIA_CHAIN_ID,
      version: "v2",
      note:
        "v2 RevenueShare + DealEscrow pair reusing v1 MockUSDC and DecisionLog. " +
        "Old v1 addresses are preserved under 'v1'. chain/deployments/sepolia.json is unchanged; " +
        "pass addresses_path='chain/deployments/sepolia-v2.json' to EscrowClient to use v2. " +
        "v1 escrows and v1 RevenueShare credits are NOT migrated to v2.",
      deployedAt: nowIso,
      deployer: getAddress(deployer.account.address),
      agentWallet: agentAddress,
      // Top-level keys match EscrowClient's expected schema so addresses_path works.
      MockUSDC: mockUsdcAddress,
      DecisionLog: decisionLogAddress,
      AgentRegistry: v1AgentRegistry ?? null,
      RevenueShare: newRevenueShareAddress,
      DealEscrow: newDealEscrowAddress,
      reusedFromV1: ["MockUSDC", "DecisionLog"],
      v1: v1Record,
      v2: {
        RevenueShare: newRevenueShareAddress,
        DealEscrow: newDealEscrowAddress,
        MockUSDC: mockUsdcAddress,
        DecisionLog: decisionLogAddress,
      },
      transactions: txHashes,
      etherscanTxUrls: txLinks,
      rolesVerified: roleChecks,
      wiringVerified: {
        revenueShareToken: rsToken,
        dealEscrowToken: escToken,
        dealEscrowDecisionLog: escDecisionLog,
        dealEscrowRevenueShare: escRevenueShare,
      },
    };

    writeJsonAtomic(outPath, output);

    console.log("");
    console.log(`Wrote new deployment record: ${outPath}`);
    console.log("Old deployment records (sepolia.json, ignition/) were NOT modified.");
    console.log("");
    console.log("v2 addresses:");
    console.log(`RevenueShare (v2, new): ${newRevenueShareAddress}`);
    console.log(`DealEscrow (v2, new):   ${newDealEscrowAddress}`);
    console.log(`MockUSDC (reused v1):   ${mockUsdcAddress}`);
    console.log(`DecisionLog (reused):   ${decisionLogAddress}`);
    console.log("");
    console.log("Transaction Etherscan links:");
    for (const link of txLinks) {
      console.log(link);
    }
    console.log("");
    console.log("Notes:");
    console.log("- To use v2 from Python: EscrowClient(addresses_path=\"chain/deployments/sepolia-v2.json\")");
    console.log("- Default scripts (run_full_demo.py, verify_decision.py, API) still read chain/deployments/sepolia.json (v1).");
    console.log("- Existing v1 deal escrows and v1 RevenueShare credits remain on v1 contracts and must be withdrawn on v1 RevenueShare.");
  } finally {
    await connection.close();
  }
}

main().catch((err) => {
  console.error(sanitizeErrorMessage(err));
  process.exitCode = 1;
});
