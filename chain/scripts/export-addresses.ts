import { existsSync } from "node:fs";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const CONTRACT_NAMES = [
  "MockUSDC",
  "AgentRegistry",
  "DecisionLog",
  "RevenueShare",
  "DealEscrow",
] as const;

const SEPOLIA_CHAIN_ID = 11155111;

const chainRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function argValue(flag: string): string | undefined {
  const index = process.argv.indexOf(flag);
  if (index === -1) return undefined;
  return process.argv[index + 1];
}

function resolveDeploymentDir(): { deploymentId: string; dir: string } {
  const explicitDir = argValue("--deployment-dir") ?? process.env.IGNITION_DEPLOYMENT_DIR;
  const deploymentId =
    argValue("--deployment-id") ??
    process.env.IGNITION_DEPLOYMENT_ID ??
    `chain-${SEPOLIA_CHAIN_ID}`;

  const dir = explicitDir
    ? path.resolve(explicitDir)
    : path.join(chainRoot, "ignition", "deployments", deploymentId);

  return { deploymentId: path.basename(dir) || deploymentId, dir };
}

async function readChainId(dir: string, deploymentId: string): Promise<number> {
  const journalPath = path.join(dir, "journal.jsonl");
  if (existsSync(journalPath)) {
    const lines = (await readFile(journalPath, "utf8")).split("\n");
    for (const line of lines) {
      if (!line.trim()) continue;
      const entry = JSON.parse(line) as { type?: string; chainId?: number };
      if (entry.type === "DEPLOYMENT_INITIALIZE" && typeof entry.chainId === "number") {
        return entry.chainId;
      }
    }
  }

  const match = /^chain-(\d+)$/.exec(deploymentId);
  if (match) return Number(match[1]);

  throw new Error(
    `Could not determine chainId from ${journalPath} or deployment id "${deploymentId}".`,
  );
}

async function main() {
  const { deploymentId, dir } = resolveDeploymentDir();
  const deployedAddressesPath = path.join(dir, "deployed_addresses.json");

  if (!existsSync(deployedAddressesPath)) {
    throw new Error(
      `Ignition deployment output not found: ${deployedAddressesPath}. ` +
        `Run npx hardhat ignition deploy ignition/modules/DealChain.ts --network sepolia first ` +
        `(or pass --deployment-dir / --deployment-id).`,
    );
  }

  const raw = JSON.parse(await readFile(deployedAddressesPath, "utf8")) as Record<
    string,
    string
  >;
  const chainId = await readChainId(dir, deploymentId);

  const output: Record<string, string | number> = { chainId };
  for (const name of CONTRACT_NAMES) {
    const key =
      `DealChain#${name}` in raw
        ? `DealChain#${name}`
        : Object.keys(raw).find((k) => k.endsWith(`#${name}`) || k === name);

    const address = key ? raw[key] : undefined;
    if (!address || !/^0x[0-9a-fA-F]{40}$/.test(address)) {
      throw new Error(`Missing or invalid address for ${name} in ${deployedAddressesPath}`);
    }
    output[name] = address;
  }

  const outPath = path.resolve(
    argValue("--out") ??
      process.env.EXPORT_ADDRESSES_OUT ??
      path.join(chainRoot, "deployments", "sepolia.json"),
  );
  await mkdir(path.dirname(outPath), { recursive: true });
  await writeFile(outPath, `${JSON.stringify(output, null, 2)}\n`, "utf8");

  console.log(`Wrote ${outPath} (deployment "${deploymentId}", chainId ${chainId})`);
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : err);
  process.exitCode = 1;
});
