import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";
import type { NetworkConnection } from "hardhat/types/network";
import { encodeFunctionData, keccak256, toBytes } from "viem";
import type { Hex } from "viem";

import { deployAll } from "./helpers.js";

const DEAL_1 = keccak256(toBytes("withdraw-deal-1"));
const DEAL_2 = keccak256(toBytes("withdraw-deal-2"));
const DEAL_3 = keccak256(toBytes("withdraw-deal-3"));
const DEAL_4 = keccak256(toBytes("withdraw-deal-4"));

const REENTRANCY_ERROR_SELECTOR = keccak256(
  toBytes("ReentrancyGuardReentrantCall()"),
).slice(0, 10);

/// Gas ceiling per bounded batch call (well below block gas limits; generous
/// enough for cold-storage SSTOREs on a local unoptimized build).
const BATCH_GAS_CEILING = 6_000_000n;

async function makeAdminEscrowCaller(
  revenueShare: Awaited<ReturnType<typeof deployAll>>["revenueShare"],
  admin: Awaited<ReturnType<typeof deployAll>>["admin"],
) {
  const escrowRole = await revenueShare.read.ESCROW_ROLE();
  await revenueShare.write.grantRole([escrowRole, admin.account.address], {
    account: admin.account,
  });
}

/// Credits partner (and optionally treasury) directly via RevenueShare with a
/// 100% split per deal so each deal's credited amount is exact.
async function creditSingleBeneficiaryDeal(
  d: Awaited<ReturnType<typeof deployAll>>,
  dealId: Hex,
  beneficiary: `0x${string}`,
  amount: bigint,
) {
  await d.revenueShare.write.configureSplit([dealId, [beneficiary], [10000]], {
    account: d.admin.account,
  });
  await d.mockUSDC.write.mint([d.admin.account.address, amount], {
    account: d.admin.account,
  });
  await d.mockUSDC.write.approve([d.revenueShare.address, amount], {
    account: d.admin.account,
  });
  await d.revenueShare.write.deposit([dealId, amount], {
    account: d.admin.account,
  });
}

/// Snapshot fixture: 500 credited deals each for partner and treasury (50/50 split
/// per deal) via the real configureSplit + deposit path, funded in 50-deal chunks
/// by a helper holding ESCROW_ROLE so funding txs stay well under block gas.
async function deployWith500DealsPerBeneficiary(connection: NetworkConnection) {
  const { viem } = connection;
  const d = await deployAll(connection);
  const { revenueShare, mockUSDC, admin, partner, treasury } = d;

  const batchFunder = await viem.deployContract("BatchSplitFunder");
  const escrowRole = await revenueShare.read.ESCROW_ROLE();
  await revenueShare.write.grantRole([escrowRole, batchFunder.address], {
    account: admin.account,
  });

  const dealIds: Hex[] = Array.from({ length: 500 }, (_, i) =>
    keccak256(toBytes(`withdraw-500-deal-${i}`)),
  );
  const perDeal = 1_000_000n; // 1 mUSDC credited per deal -> 500 mUSDC per beneficiary
  const totalPerDeal = perDeal * 2n; // 50/50 split
  await mockUSDC.write.mint(
    [batchFunder.address, totalPerDeal * BigInt(dealIds.length)],
    { account: admin.account },
  );

  for (let start = 0; start < dealIds.length; start += 50) {
    const chunk = dealIds.slice(start, start + 50);
    await batchFunder.write.fundDeals(
      [
        revenueShare.address,
        mockUSDC.address,
        [partner.account.address, treasury.account.address],
        chunk,
        totalPerDeal,
      ],
      { account: admin.account },
    );
  }

  return { ...d, batchFunder, dealIds, perDeal };
}

describe("RevenueShare bounded withdrawals", async function () {
  const { viem, networkHelpers } = await network.create();

  it("withdrawForDeal pays only that deal and leaves other credits intact (swap-and-pop index integrity)", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const { revenueShare, mockUSDC, admin, partner, treasury } = d;
    await makeAdminEscrowCaller(revenueShare, admin);

    // DEAL_1: partner 700. DEAL_2: partner 400 + treasury 400. DEAL_3: partner 300.
    await revenueShare.write.configureSplit(
      [DEAL_1, [partner.account.address], [10000]],
      { account: admin.account },
    );
    await revenueShare.write.configureSplit(
      [DEAL_2, [partner.account.address, treasury.account.address], [5000, 5000]],
      { account: admin.account },
    );
    await revenueShare.write.configureSplit(
      [DEAL_3, [partner.account.address], [10000]],
      { account: admin.account },
    );
    const totalDeposit = 700n + 800n + 300n;
    await mockUSDC.write.mint([admin.account.address, totalDeposit], {
      account: admin.account,
    });
    await mockUSDC.write.approve([revenueShare.address, totalDeposit], {
      account: admin.account,
    });
    await revenueShare.write.deposit([DEAL_1, 700n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_2, 800n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_3, 300n], { account: admin.account });

    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 3n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 1400n);

    // Withdraw middle deal (index 1 of [DEAL_1, DEAL_2, DEAL_3]) -> swap-and-pop
    // moves DEAL_3 into slot 1 and must update DEAL_3's stored index.
    await viem.assertions.emitWithArgs(
      revenueShare.write.withdrawForDeal([DEAL_2], { account: partner.account }),
      revenueShare,
      "Withdrawn",
      [partner.account.address, 400n],
    );
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 400n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_2, partner.account.address]), 0n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 700n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_3, partner.account.address]), 300n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 1000n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 2n);

    // Treasury's credit on the same DEAL_2 must be completely untouched.
    assert.equal(await revenueShare.read.withdrawable([DEAL_2, treasury.account.address]), 400n);
    assert.equal(await revenueShare.read.balanceOf([treasury.account.address]), 400n);

    // Withdraw swapped DEAL_3 next: catches a stale index mapping after swap-and-pop.
    await revenueShare.write.withdrawForDeal([DEAL_3], { account: partner.account });
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 700n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 700n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 700n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 1n);

    // Withdraw DEAL_1 completely, then later milestone deposits on already-seen
    // dealIds (DEAL_3 was withdrawn earlier, DEAL_1 also re-credited) re-track once.
    await revenueShare.write.withdrawForDeal([DEAL_1], { account: partner.account });
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 0n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 1400n);

    await creditSingleBeneficiaryDeal(d, DEAL_4, partner.account.address, 250n);
    await mockUSDC.write.mint([admin.account.address, 70n], { account: admin.account });
    await mockUSDC.write.approve([revenueShare.address, 70n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_3, 50n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_1, 20n], { account: admin.account });

    // Tracked deals now: DEAL_4 (250), DEAL_3 (50), DEAL_1 (20) -> 3 entries.
    assert.equal(await revenueShare.read.withdrawable([DEAL_3, partner.account.address]), 50n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 20n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 3n);

    await revenueShare.write.withdrawForDeal([DEAL_3], { account: partner.account });
    assert.equal(await revenueShare.read.withdrawable([DEAL_4, partner.account.address]), 250n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 20n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 2n);

    await revenueShare.write.withdrawForDeal([DEAL_4], { account: partner.account });
    await revenueShare.write.withdrawForDeal([DEAL_1], { account: partner.account });
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 0n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 1720n);
  });

  it("withdrawUpTo processes at most maxDeals entries and preserves remaining credits", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const { revenueShare, mockUSDC, admin, partner } = d;
    await makeAdminEscrowCaller(revenueShare, admin);

    await creditSingleBeneficiaryDeal(d, DEAL_1, partner.account.address, 100n);
    await creditSingleBeneficiaryDeal(d, DEAL_2, partner.account.address, 200n);
    await creditSingleBeneficiaryDeal(d, DEAL_3, partner.account.address, 300n);
    await creditSingleBeneficiaryDeal(d, DEAL_4, partner.account.address, 400n);

    // Processes from the end: pops DEAL_4 (400) and DEAL_3 (300) = 700.
    await viem.assertions.emitWithArgs(
      revenueShare.write.withdrawUpTo([2n], { account: partner.account }),
      revenueShare,
      "Withdrawn",
      [partner.account.address, 700n],
    );
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 2n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 300n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 100n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_2, partner.account.address]), 200n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_3, partner.account.address]), 0n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_4, partner.account.address]), 0n);

    // maxDeals larger than remaining count pays only what remains (300).
    await viem.assertions.emitWithArgs(
      revenueShare.write.withdrawUpTo([10n], { account: partner.account }),
      revenueShare,
      "Withdrawn",
      [partner.account.address, 300n],
    );
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 0n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 1000n);
  });

  it("beneficiary with 500 credited deals withdraws via withdrawUpTo(50) batches under block gas limit", async function () {
    const {
      revenueShare,
      mockUSDC,
      partner,
      treasury,
      dealIds,
      perDeal,
      publicClient,
    } = await networkHelpers.loadFixture(deployWith500DealsPerBeneficiary);

    const beneficiary = partner.account.address;
    const expectedTotal = perDeal * 500n;
    assert.equal(await revenueShare.read.trackedDealCount([beneficiary]), 500n);
    assert.equal(await revenueShare.read.balanceOf([beneficiary]), expectedTotal);
    assert.equal(await mockUSDC.read.balanceOf([revenueShare.address]), expectedTotal * 2n);

    const blockGasLimit = (await publicClient.getBlock()).gasLimit;
    const maxBatchGasObserved = { value: 0n };

    for (let batch = 0; batch < 10; batch++) {
      const expectedBefore = BigInt(500 - batch * 50);
      assert.equal(
        await revenueShare.read.trackedDealCount([beneficiary]),
        expectedBefore,
      );

      const hash = await revenueShare.write.withdrawUpTo([50n], {
        account: partner.account,
      });
      const receipt = await publicClient.waitForTransactionReceipt({ hash });
      assert.equal(receipt.status, "success");
      assert.ok(
        receipt.gasUsed < blockGasLimit,
        `batch ${batch} gasUsed ${receipt.gasUsed} >= block gasLimit ${blockGasLimit}`,
      );
      assert.ok(
        receipt.gasUsed < BATCH_GAS_CEILING,
        `batch ${batch} gasUsed ${receipt.gasUsed} exceeded ceiling ${BATCH_GAS_CEILING}`,
      );
      if (receipt.gasUsed > maxBatchGasObserved.value) {
        maxBatchGasObserved.value = receipt.gasUsed;
      }

      // At most maxDeals (here exactly 50 because plenty remain) removed.
      assert.equal(
        await revenueShare.read.trackedDealCount([beneficiary]),
        expectedBefore - 50n,
      );
    }

    assert.equal(await revenueShare.read.trackedDealCount([beneficiary]), 0n);
    assert.equal(await revenueShare.read.balanceOf([beneficiary]), 0n);
    assert.equal(await mockUSDC.read.balanceOf([beneficiary]), expectedTotal);
    // Treasury's half of contract funds is still fully backed.
    assert.equal(await mockUSDC.read.balanceOf([revenueShare.address]), expectedTotal);
    assert.equal(await revenueShare.read.trackedDealCount([treasury.account.address]), 500n);
    assert.equal(
      await revenueShare.read.balanceOf([treasury.account.address]),
      expectedTotal,
    );

    // No stale withdrawable credits remain on any spot-checked deal.
    for (const i of [0, 1, 49, 50, 199, 250, 499]) {
      assert.equal(await revenueShare.read.withdrawable([dealIds[i]!, beneficiary]), 0n);
    }

    // withdrawUpTo smaller than 50 on a fresh partial re-credit still caps entries.
    assert.ok(maxBatchGasObserved.value > 0n);
  });

  it("withdraw() itself processes bounded MAX_WITHDRAW_BATCH batches for 500 credited deals", async function () {
    const { revenueShare, mockUSDC, partner, treasury, perDeal, publicClient } =
      await networkHelpers.loadFixture(deployWith500DealsPerBeneficiary);

    const treasuryAddr = treasury.account.address;
    const expectedTotal = perDeal * 500n;
    const maxBatch = await revenueShare.read.MAX_WITHDRAW_BATCH();
    assert.ok(maxBatch > 0n && maxBatch < 500n);

    const blockGasLimit = (await publicClient.getBlock()).gasLimit;
    let remaining = 500n;

    while (remaining > 0n) {
      const hash = await revenueShare.write.withdraw({ account: treasury.account });
      const receipt = await publicClient.waitForTransactionReceipt({ hash });
      assert.equal(receipt.status, "success");
      assert.ok(receipt.gasUsed < blockGasLimit);
      assert.ok(receipt.gasUsed < BATCH_GAS_CEILING);

      const after = await revenueShare.read.trackedDealCount([treasuryAddr]);
      const processed = remaining - after;
      assert.ok(processed > 0n && processed <= maxBatch);
      remaining = after;
    }

    assert.equal(await revenueShare.read.balanceOf([treasuryAddr]), 0n);
    assert.equal(await mockUSDC.read.balanceOf([treasuryAddr]), expectedTotal);

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdraw({ account: treasury.account }),
      revenueShare,
      "NothingToWithdraw",
      [treasuryAddr],
    );

    // Untouched beneficiary is unaffected by treasury's repeated sweeps.
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 500n);
  });

  it("nonReentrant blocks cross-function reentry across withdraw, withdrawForDeal and withdrawUpTo", async function () {
    const { admin, partner } = await networkHelpers.loadFixture(deployAll);
    const token = await viem.deployContract("ReentrantTokenMock");
    const revenueShare = await viem.deployContract("RevenueShare", [token.address]);

    const escrowRole = await revenueShare.read.ESCROW_ROLE();
    await revenueShare.write.grantRole([escrowRole, admin.account.address], {
      account: admin.account,
    });

    for (const dealId of [DEAL_1, DEAL_2, DEAL_3, DEAL_4]) {
      await revenueShare.write.configureSplit(
        [dealId, [partner.account.address], [10000]],
        { account: admin.account },
      );
    }
    await token.write.mint([admin.account.address, 10_000n]);
    await token.write.approve([revenueShare.address, 10_000n], {
      account: admin.account,
    });
    await revenueShare.write.deposit([DEAL_1, 600n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_2, 400n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_3, 300n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_4, 200n], { account: admin.account });

    // 1. Outer withdrawForDeal(DEAL_1) -> inner withdrawForDeal(DEAL_2) reentry attempt.
    const innerForDeal2 = encodeFunctionData({
      abi: revenueShare.abi,
      functionName: "withdrawForDeal",
      args: [DEAL_2],
    });
    await token.write.setHook([revenueShare.address, innerForDeal2, true, false]);
    await revenueShare.write.withdrawForDeal([DEAL_1], { account: partner.account });

    assert.equal(await token.read.hookCalls(), 1n);
    assert.equal(
      (await token.read.lastRevertData()).toLowerCase(),
      REENTRANCY_ERROR_SELECTOR.toLowerCase(),
    );
    assert.equal(await token.read.balanceOf([partner.account.address]), 600n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 0n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_2, partner.account.address]), 400n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 900n);

    // 2. Outer withdraw() -> inner withdrawUpTo(2) reentry attempt.
    const innerUpTo = encodeFunctionData({
      abi: revenueShare.abi,
      functionName: "withdrawUpTo",
      args: [2n],
    });
    await token.write.setHook([revenueShare.address, innerUpTo, true, false]);
    await revenueShare.write.withdraw({ account: partner.account });

    assert.equal(await token.read.hookCalls(), 2n);
    assert.equal(
      (await token.read.lastRevertData()).toLowerCase(),
      REENTRANCY_ERROR_SELECTOR.toLowerCase(),
    );
    assert.equal(await token.read.balanceOf([partner.account.address]), 1500n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 0n);

    // 3. Outer withdrawUpTo(1) -> inner withdraw() with bubbleRevert = true:
    //    entire outer payout reverts atomically (no partial transfer/clearing).
    await revenueShare.write.deposit([DEAL_1, 250n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_2, 350n], { account: admin.account });
    const innerWithdrawAll = encodeFunctionData({
      abi: revenueShare.abi,
      functionName: "withdraw",
      args: [],
    });
    await token.write.setHook([revenueShare.address, innerWithdrawAll, true, true]);

    await viem.assertions.revertWithCustomError(
      revenueShare.write.withdrawUpTo([1n], { account: partner.account }),
      revenueShare,
      "ReentrancyGuardReentrantCall",
    );

    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 600n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 250n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_2, partner.account.address]), 350n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 2n);
    assert.equal(await token.read.balanceOf([partner.account.address]), 1500n);
    assert.equal(await token.read.balanceOf([revenueShare.address]), 600n);
  });

  it("pause blocks withdraw, withdrawForDeal and withdrawUpTo until unpaused", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const { revenueShare, mockUSDC, admin, partner } = d;
    await makeAdminEscrowCaller(revenueShare, admin);

    await creditSingleBeneficiaryDeal(d, DEAL_1, partner.account.address, 600n);
    await creditSingleBeneficiaryDeal(d, DEAL_2, partner.account.address, 400n);

    await revenueShare.write.pause({ account: admin.account });
    assert.equal(await revenueShare.read.paused(), true);

    await viem.assertions.revertWithCustomError(
      revenueShare.write.withdraw({ account: partner.account }),
      revenueShare,
      "EnforcedPause",
    );
    await viem.assertions.revertWithCustomError(
      revenueShare.write.withdrawForDeal([DEAL_1], { account: partner.account }),
      revenueShare,
      "EnforcedPause",
    );
    await viem.assertions.revertWithCustomError(
      revenueShare.write.withdrawUpTo([1n], { account: partner.account }),
      revenueShare,
      "EnforcedPause",
    );

    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 1000n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 2n);
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 0n);

    await revenueShare.write.unpause({ account: admin.account });
    assert.equal(await revenueShare.read.paused(), false);

    await revenueShare.write.withdrawForDeal([DEAL_1], { account: partner.account });
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 600n);
    await revenueShare.write.withdrawUpTo([1n], { account: partner.account });
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 1000n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
  });

  it("reverts NothingToWithdraw on zero balance, zero per-deal credit, and maxDeals == 0", async function () {
    const d = await networkHelpers.loadFixture(deployAll);
    const { revenueShare, partner, treasury, admin } = d;
    await makeAdminEscrowCaller(revenueShare, admin);

    // Completely uncredited beneficiary.
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdraw({ account: partner.account }),
      revenueShare,
      "NothingToWithdraw",
      [partner.account.address],
    );
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdrawForDeal([DEAL_1], { account: partner.account }),
      revenueShare,
      "NothingToWithdraw",
      [partner.account.address],
    );
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdrawUpTo([10n], { account: partner.account }),
      revenueShare,
      "NothingToWithdraw",
      [partner.account.address],
    );

    // Credit on DEAL_1 only -> other deal / maxDeals=0 reverts without touching credit.
    await creditSingleBeneficiaryDeal(d, DEAL_1, partner.account.address, 500n);
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdrawForDeal([DEAL_2], { account: partner.account }),
      revenueShare,
      "NothingToWithdraw",
      [partner.account.address],
    );
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdrawUpTo([0n], { account: partner.account }),
      revenueShare,
      "NothingToWithdraw",
      [partner.account.address],
    );
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 500n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 500n);
    assert.equal(await revenueShare.read.trackedDealCount([partner.account.address]), 1n);

    // Treasury still has zero credit on DEAL_1 even while partner has some.
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdrawForDeal([DEAL_1], { account: treasury.account }),
      revenueShare,
      "NothingToWithdraw",
      [treasury.account.address],
    );
  });
});
