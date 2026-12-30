import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";
import { keccak256, toBytes } from "viem";

import { deployAll } from "./helpers.js";

type Deployed = Awaited<ReturnType<typeof deployAll>>;

const TOTAL = 100_000_000n; // 100 mock USDC at 6 decimals
const MILESTONE_BPS = [2000, 3000, 5000];
const SPLIT_BPS = [1500, 8500];
const STATUS_AUTO = 0;
const STATUS_PENDING = 1;
const STATUS_REJECTED = 3;

function hash(label: string) {
  return keccak256(toBytes(label));
}

function recordDecision(d: Deployed, dealId: `0x${string}`, status: number) {
  return d.decisionLog.write.recordDecision(
    [dealId, hash(`${dealId}:record`), status, 1, hash("policy:v1"), "ipfs://decision"],
    { account: d.agentSigner.account },
  );
}

async function createApprovedDeal(d: Deployed, label: string) {
  const dealId = hash(label);
  await recordDecision(d, dealId, STATUS_AUTO);
  await d.dealEscrow.write.createDeal(
    [
      dealId,
      d.payer.account.address,
      TOTAL,
      MILESTONE_BPS,
      [d.partner.account.address, d.treasury.account.address],
      SPLIT_BPS,
    ],
    { account: d.dealManager.account },
  );
  return dealId;
}

async function createFundedDeal(d: Deployed, label: string) {
  const dealId = await createApprovedDeal(d, label);
  await d.mockUSDC.write.mint([d.payer.account.address, TOTAL], {
    account: d.admin.account,
  });
  await d.mockUSDC.write.approve([d.dealEscrow.address, TOTAL], {
    account: d.payer.account,
  });
  await d.dealEscrow.write.fund([dealId], { account: d.payer.account });
  return dealId;
}

describe("DealEscrow", async function () {
  const { viem, networkHelpers } = await network.create();

  it("emits DealCreated and configures RevenueShare for an approved decision", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = hash("create-happy");
    await recordDecision(d, dealId, STATUS_AUTO);

    await viem.assertions.emitWithArgs(
      d.dealEscrow.write.createDeal(
        [
          dealId,
          d.payer.account.address,
          TOTAL,
          MILESTONE_BPS,
          [d.partner.account.address, d.treasury.account.address],
          SPLIT_BPS,
        ],
        { account: d.dealManager.account },
      ),
      d.dealEscrow,
      "DealCreated",
      [dealId, d.payer.account.address, TOTAL, 3n],
    );

    const [beneficiaries, bps] = await d.revenueShare.read.getSplit([dealId]);
    assert.deepEqual(
      beneficiaries.map((a) => a.toLowerCase()),
      [d.partner.account.address.toLowerCase(), d.treasury.account.address.toLowerCase()],
    );
    assert.deepEqual(bps, SPLIT_BPS);
  });

  it("reverts createDeal when the decision is missing", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = hash("missing-decision");

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.createDeal(
        [
          dealId,
          d.payer.account.address,
          TOTAL,
          MILESTONE_BPS,
          [d.partner.account.address],
          [10_000],
        ],
        { account: d.dealManager.account },
      ),
      d.dealEscrow,
      "DecisionNotApproved",
      [dealId],
    );
  });

  it("reverts createDeal when the decision is Rejected", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = hash("rejected-decision");
    await recordDecision(d, dealId, STATUS_REJECTED);
    assert.equal(await d.decisionLog.read.isApproved([dealId]), false);

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.createDeal(
        [
          dealId,
          d.payer.account.address,
          TOTAL,
          MILESTONE_BPS,
          [d.partner.account.address],
          [10_000],
        ],
        { account: d.dealManager.account },
      ),
      d.dealEscrow,
      "DecisionNotApproved",
      [dealId],
    );
  });

  it("reverts createDeal while the decision is PendingApproval and allows it once approved", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = hash("pending-decision");
    await recordDecision(d, dealId, STATUS_PENDING);

    const createTx = () =>
      d.dealEscrow.write.createDeal(
        [
          dealId,
          d.payer.account.address,
          TOTAL,
          MILESTONE_BPS,
          [d.partner.account.address],
          [10_000],
        ],
        { account: d.dealManager.account },
      );

    await viem.assertions.revertWithCustomErrorWithArgs(
      createTx(),
      d.dealEscrow,
      "DecisionNotApproved",
      [dealId],
    );

    await d.decisionLog.write.recordApproval(
      [dealId, d.approver.account.address, 1, true, hash("approval")],
      { account: d.approver.account },
    );
    await viem.assertions.emit(createTx(), d.dealEscrow, "DealCreated");
  });

  it("reverts createDeal when milestones do not sum to 10000 bps", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = hash("bad-bps");
    await recordDecision(d, dealId, STATUS_AUTO);

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.createDeal(
        [
          dealId,
          d.payer.account.address,
          TOTAL,
          [5000, 4000],
          [d.partner.account.address],
          [10_000],
        ],
        { account: d.dealManager.account },
      ),
      d.dealEscrow,
      "InvalidMilestoneBpsTotal",
      [9000n],
    );
  });

  it("lets only the payer fund once with exact totalAmount", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = await createApprovedDeal(d, "fund-payer");
    await d.mockUSDC.write.mint([d.payer.account.address, TOTAL], {
      account: d.admin.account,
    });
    await d.mockUSDC.write.approve([d.dealEscrow.address, TOTAL], {
      account: d.payer.account,
    });

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.fund([dealId], { account: d.dealManager.account }),
      d.dealEscrow,
      "OnlyPayer",
      [dealId, d.dealManager.account.address],
    );

    await viem.assertions.emitWithArgs(
      d.dealEscrow.write.fund([dealId], { account: d.payer.account }),
      d.dealEscrow,
      "DealFunded",
      [dealId, d.payer.account.address, TOTAL],
    );

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.fund([dealId], { account: d.payer.account }),
      d.dealEscrow,
      "AlreadyFunded",
      [dealId],
    );
  });

  it("releases milestones in order and once only to RevenueShare", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = await createFundedDeal(d, "milestones-order");

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.confirmMilestone([dealId, 1n], { account: d.confirmer.account }),
      d.dealEscrow,
      "MilestoneOutOfOrder",
      [dealId, 0n, 1n],
    );

    await viem.assertions.emitWithArgs(
      d.dealEscrow.write.confirmMilestone([dealId, 0n], { account: d.confirmer.account }),
      d.dealEscrow,
      "MilestoneConfirmed",
      [dealId, 0n, 20_000_000n, 20_000_000n],
    );

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.confirmMilestone([dealId, 0n], { account: d.confirmer.account }),
      d.dealEscrow,
      "MilestoneAlreadyReleased",
      [dealId, 0n],
    );

    await d.dealEscrow.write.confirmMilestone([dealId, 1n], { account: d.confirmer.account });
    await d.dealEscrow.write.confirmMilestone([dealId, 2n], { account: d.confirmer.account });

    const deal = await d.dealEscrow.read.getDeal([dealId]);
    assert.equal(deal.releasedTotal, TOTAL);
    assert.equal(await d.revenueShare.read.balanceOf([d.partner.account.address]), 15_000_000n);
    assert.equal(await d.revenueShare.read.balanceOf([d.treasury.account.address]), 85_000_000n);
  });

  it("reverts confirmMilestone without CONFIRMER_ROLE", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = await createFundedDeal(d, "milestone-role");
    const confirmerRole = await d.dealEscrow.read.CONFIRMER_ROLE();

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.confirmMilestone([dealId, 0n], { account: d.payer.account }),
      d.dealEscrow,
      "AccessControlUnauthorizedAccount",
      [d.payer.account.address, confirmerRole],
    );
  });

  it("freezes milestone releases during a dispute until admin resolves it", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const dealId = await createFundedDeal(d, "dispute-freeze");

    await viem.assertions.emitWithArgs(
      d.dealEscrow.write.raiseDispute([dealId], { account: d.payer.account }),
      d.dealEscrow,
      "DisputeRaised",
      [dealId, d.payer.account.address],
    );

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.confirmMilestone([dealId, 0n], { account: d.confirmer.account }),
      d.dealEscrow,
      "DisputeActive",
      [dealId],
    );

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.resolveDispute([dealId, false], { account: d.payer.account }),
      d.dealEscrow,
      "AccessControlUnauthorizedAccount",
      [d.payer.account.address, await d.dealEscrow.read.DEFAULT_ADMIN_ROLE()],
    );

    await viem.assertions.emitWithArgs(
      d.dealEscrow.write.resolveDispute([dealId, false], { account: d.admin.account }),
      d.dealEscrow,
      "DisputeResolved",
      [dealId, d.admin.account.address, false],
    );

    await viem.assertions.emit(
      d.dealEscrow.write.confirmMilestone([dealId, 0n], { account: d.confirmer.account }),
      d.dealEscrow,
      "MilestoneConfirmed",
    );
  });

  it("refunds the payer on cancel before release and blocks refund after release", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const cancelDealId = await createFundedDeal(d, "cancel-refund");

    await d.dealEscrow.write.raiseDispute([cancelDealId], { account: d.payer.account });
    await viem.assertions.emitWithArgs(
      d.dealEscrow.write.resolveDispute([cancelDealId, true], { account: d.admin.account }),
      d.dealEscrow,
      "Refunded",
      [cancelDealId, d.payer.account.address, TOTAL],
    );
    assert.equal(await d.mockUSDC.read.balanceOf([d.payer.account.address]), TOTAL);
    assert.equal(await d.mockUSDC.read.balanceOf([d.dealEscrow.address]), 0n);

    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.confirmMilestone([cancelDealId, 0n], { account: d.confirmer.account }),
      d.dealEscrow,
      "AlreadyCancelled",
      [cancelDealId],
    );

    const releasedDealId = await createFundedDeal(d, "cancel-after-release");
    await d.dealEscrow.write.confirmMilestone([releasedDealId, 0n], {
      account: d.confirmer.account,
    });
    await d.dealEscrow.write.raiseDispute([releasedDealId], {
      account: d.dealManager.account,
    });
    await viem.assertions.revertWithCustomErrorWithArgs(
      d.dealEscrow.write.resolveDispute([releasedDealId, true], {
        account: d.admin.account,
      }),
      d.dealEscrow,
      "CannotRefundAfterRelease",
      [releasedDealId],
    );
  });
});
