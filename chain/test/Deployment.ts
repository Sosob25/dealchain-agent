import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";

import { deployAll } from "./helpers.js";

describe("Deployment fixture", async function () {
  const { viem, networkHelpers } = await network.create();

  it("wires all contracts, roles and the registered agent signer", async function () {
    const deployed = await networkHelpers.loadFixture(deployAll);
    const {
      mockUSDC,
      agentRegistry,
      decisionLog,
      revenueShare,
      dealEscrow,
      admin,
      agentSigner,
      dealManager,
      confirmer,
      approver,
      agentId,
    } = deployed;

    assert.equal(await mockUSDC.read.decimals(), 6);
    assert.equal(await agentRegistry.read.isActiveSigner([agentSigner.account.address]), true);
    assert.equal(await decisionLog.read.hasRole([await decisionLog.read.RECORDER_ROLE(), agentSigner.account.address]), true);
    assert.equal(await decisionLog.read.hasRole([await decisionLog.read.APPROVER_ROLE(), approver.account.address]), true);
    assert.equal(await revenueShare.read.hasRole([await revenueShare.read.ESCROW_ROLE(), dealEscrow.address]), true);
    assert.equal(await dealEscrow.read.hasRole([await dealEscrow.read.DEAL_MANAGER_ROLE(), dealManager.account.address]), true);
    assert.equal(await dealEscrow.read.hasRole([await dealEscrow.read.CONFIRMER_ROLE(), confirmer.account.address]), true);

    const agent = await agentRegistry.read.getAgent([agentId]);
    assert.equal(agent.signer.toLowerCase(), agentSigner.account.address.toLowerCase());
    assert.equal(agent.active, true);
    assert.equal(
      (await decisionLog.read.agentRegistry()).toLowerCase(),
      agentRegistry.address.toLowerCase(),
    );
    assert.equal(
      (await dealEscrow.read.decisionLog()).toLowerCase(),
      decisionLog.address.toLowerCase(),
    );
    assert.equal(
      (await dealEscrow.read.revenueShare()).toLowerCase(),
      revenueShare.address.toLowerCase(),
    );
    assert.equal(
      (await dealEscrow.read.token()).toLowerCase(),
      mockUSDC.address.toLowerCase(),
    );
    assert.equal(
      (await revenueShare.read.token()).toLowerCase(),
      mockUSDC.address.toLowerCase(),
    );
    assert.equal(await mockUSDC.read.hasRole([await mockUSDC.read.DEFAULT_ADMIN_ROLE(), admin.account.address]), true);
    assert.equal(typeof viem.getPublicClient, "function");
  });
});
