import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";
import { keccak256, toBytes } from "viem";

import { deployAll } from "./helpers.js";

const STATUS = {
  AutoApproved: 0,
  PendingApproval: 1,
  Approved: 2,
  Rejected: 3,
} as const;

function hashUnknown() {
  return keccak256(toBytes("never-recorded-deal"));
}

function decisionArgs(dealLabel: string, status: number, requiredApprover = 1) {
  return [
    keccak256(toBytes(`deal:${dealLabel}`)),
    keccak256(toBytes(`record:${dealLabel}`)),
    status,
    requiredApprover,
    keccak256(toBytes("policy:v1")),
    `ipfs://${dealLabel}`,
  ] as const;
}

describe("DecisionLog", async function () {
  const { viem, networkHelpers } = await network.create();

  it("reverts recordDecision without RECORDER_ROLE", async function () {
    const { decisionLog, payer } = await networkHelpers.loadFixture(deployAll);
    const recorderRole = await decisionLog.read.RECORDER_ROLE();

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordDecision(decisionArgs("no-role", STATUS.AutoApproved), {
        account: payer.account,
      }),
      decisionLog,
      "AccessControlUnauthorizedAccount",
      [payer.account.address, recorderRole],
    );
  });

  it("reverts recordDecision by a RECORDER_ROLE holder that is not an active signer", async function () {
    const { decisionLog, admin, dealManager } =
      await networkHelpers.loadFixture(deployAll);
    const recorderRole = await decisionLog.read.RECORDER_ROLE();

    await decisionLog.write.grantRole([recorderRole, dealManager.account.address], {
      account: admin.account,
    });

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordDecision(decisionArgs("unregistered-signer", STATUS.AutoApproved), {
        account: dealManager.account,
      }),
      decisionLog,
      "RecorderNotActiveSigner",
      [dealManager.account.address],
    );
  });

  it("emits DecisionRecorded and approves AutoApproved decisions", async function () {
    const { decisionLog, agentSigner } = await networkHelpers.loadFixture(deployAll);
    const args = decisionArgs("auto", STATUS.AutoApproved, 0);

    await viem.assertions.emitWithArgs(
      decisionLog.write.recordDecision(args, { account: agentSigner.account }),
      decisionLog,
      "DecisionRecorded",
      [args[0], args[1], STATUS.AutoApproved, 0, args[4], args[5]],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), true);
  });

  it("reverts recording the same dealId twice", async function () {
    const { decisionLog, agentSigner } = await networkHelpers.loadFixture(deployAll);
    const args = decisionArgs("duplicate", STATUS.AutoApproved, 0);

    await decisionLog.write.recordDecision(args, { account: agentSigner.account });
    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordDecision(
        [args[0], keccak256(toBytes("other-record")), args[2], args[3], args[4], args[5]],
        { account: agentSigner.account },
      ),
      decisionLog,
      "DecisionAlreadyRecorded",
      [args[0]],
    );
  });

  it("rejects Approved as an initial recordDecision status", async function () {
    const { decisionLog, agentSigner } = await networkHelpers.loadFixture(deployAll);

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordDecision(decisionArgs("direct-approved", STATUS.Approved), {
        account: agentSigner.account,
      }),
      decisionLog,
      "InvalidInitialStatus",
      [STATUS.Approved],
    );
  });

  it("moves PendingApproval to Approved only via recordApproval by an APPROVER_ROLE holder", async function () {
    const { decisionLog, agentSigner, approver, payer } =
      await networkHelpers.loadFixture(deployAll);
    const approverRole = await decisionLog.read.APPROVER_ROLE();
    const args = decisionArgs("pending-approve", STATUS.PendingApproval, 2);

    await decisionLog.write.recordDecision(args, { account: agentSigner.account });
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordApproval(
        [args[0], payer.account.address, 2, true, keccak256(toBytes("approval"))],
        { account: payer.account },
      ),
      decisionLog,
      "AccessControlUnauthorizedAccount",
      [payer.account.address, approverRole],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordApproval(
        [args[0], approver.account.address, 1, true, keccak256(toBytes("approval-low"))],
        { account: approver.account },
      ),
      decisionLog,
      "ApproverRoleTooLow",
      [1, 2],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);

    await viem.assertions.emitWithArgs(
      decisionLog.write.recordApproval(
        [args[0], approver.account.address, 2, true, keccak256(toBytes("approval-ok"))],
        { account: approver.account },
      ),
      decisionLog,
      "ApprovalRecorded",
      [args[0], approver.account.address, 2, true, keccak256(toBytes("approval-ok"))],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), true);

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordApproval(
        [args[0], approver.account.address, 2, true, keccak256(toBytes("approval-again"))],
        { account: approver.account },
      ),
      decisionLog,
      "NotPendingApproval",
      [args[0], STATUS.Approved],
    );
  });

  it("returns false from isApproved for an unrecorded dealId", async function () {
    const { decisionLog } = await networkHelpers.loadFixture(deployAll);
    assert.equal(await decisionLog.read.isApproved([hashUnknown()]), false);
  });

  it("never treats an initially Rejected decision as isApproved", async function () {
    const { decisionLog, agentSigner, approver } =
      await networkHelpers.loadFixture(deployAll);
    const args = decisionArgs("rejected-initial", STATUS.Rejected, 1);

    await decisionLog.write.recordDecision(args, { account: agentSigner.account });
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordApproval(
        [args[0], approver.account.address, 1, true, keccak256(toBytes("late-approval"))],
        { account: approver.account },
      ),
      decisionLog,
      "NotPendingApproval",
      [args[0], STATUS.Rejected],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);
  });

  it("never treats a PendingApproval deal rejected via recordApproval as isApproved", async function () {
    const { decisionLog, agentSigner, approver } =
      await networkHelpers.loadFixture(deployAll);
    const args = decisionArgs("pending-rejected", STATUS.PendingApproval, 1);

    await decisionLog.write.recordDecision(args, { account: agentSigner.account });
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);

    await viem.assertions.emitWithArgs(
      decisionLog.write.recordApproval(
        [args[0], approver.account.address, 1, false, keccak256(toBytes("reject-hash"))],
        { account: approver.account },
      ),
      decisionLog,
      "ApprovalRecorded",
      [args[0], approver.account.address, 1, false, keccak256(toBytes("reject-hash"))],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);

    await viem.assertions.revertWithCustomErrorWithArgs(
      decisionLog.write.recordApproval(
        [args[0], approver.account.address, 1, true, keccak256(toBytes("override-hash"))],
        { account: approver.account },
      ),
      decisionLog,
      "NotPendingApproval",
      [args[0], STATUS.Rejected],
    );
    assert.equal(await decisionLog.read.isApproved([args[0]]), false);
  });
});
