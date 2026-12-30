import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";
import { keccak256, toBytes, zeroHash } from "viem";

import { deployAll } from "./helpers.js";

describe("AgentRegistry", async function () {
  const { viem, networkHelpers } = await network.create();

  it("lets only an admin register agents", async function () {
    const { agentRegistry, admin, payer, approver } =
      await networkHelpers.loadFixture(deployAll);
    const adminRole = await agentRegistry.read.ADMIN_ROLE();

    await viem.assertions.revertWithCustomErrorWithArgs(
      agentRegistry.write.registerAgent(["Rogue Agent", "ipfs://rogue", approver.account.address], {
        account: payer.account,
      }),
      agentRegistry,
      "AccessControlUnauthorizedAccount",
      [payer.account.address, adminRole],
    );

    await viem.assertions.emitWithArgs(
      agentRegistry.write.registerAgent(["Second Agent", "ipfs://second", approver.account.address], {
        account: admin.account,
      }),
      agentRegistry,
      "AgentRegistered",
      [(id) => id !== zeroHash, "Second Agent", "ipfs://second", approver.account.address],
    );
  });

  it("marks a deactivated agent's signer inactive and reactivates it", async function () {
    const { agentRegistry, admin, agentSigner, agentId } =
      await networkHelpers.loadFixture(deployAll);

    assert.equal(await agentRegistry.read.isActiveSigner([agentSigner.account.address]), true);

    await viem.assertions.emitWithArgs(
      agentRegistry.write.setAgentActive([agentId, false], { account: admin.account }),
      agentRegistry,
      "AgentActiveUpdated",
      [agentId, false],
    );
    assert.equal(await agentRegistry.read.isActiveSigner([agentSigner.account.address]), false);

    await agentRegistry.write.setAgentActive([agentId, true], { account: admin.account });
    assert.equal(await agentRegistry.read.isActiveSigner([agentSigner.account.address]), true);
  });

  it("rejects decisions recorded by a deactivated agent signer", async function () {
    const { agentRegistry, decisionLog, admin, agentSigner, agentId } =
      await networkHelpers.loadFixture(deployAll);

    await agentRegistry.write.setAgentActive([agentId, false], { account: admin.account });

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordDecision(
        [
          keccak256(toBytes("deal-deactivated")),
          keccak256(toBytes("record-deactivated")),
          0,
          0,
          keccak256(toBytes("policy-v1")),
          "ipfs://decision",
        ],
        { account: agentSigner.account },
      ),
      decisionLog,
      "RecorderNotActiveSigner",
      [agentSigner.account.address],
    );
  });
});
