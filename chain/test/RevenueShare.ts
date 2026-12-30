import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";
import { keccak256, toBytes } from "viem";

import { deployAll } from "./helpers.js";

const DEAL_1 = keccak256(toBytes("split-deal-1"));
const DEAL_2 = keccak256(toBytes("split-deal-2"));

/// Grants ESCROW_ROLE to `admin` so it can act as an isolated escrow caller.
async function makeAdminEscrowCaller(
  revenueShare: Awaited<ReturnType<typeof deployAll>>["revenueShare"],
  admin: Awaited<ReturnType<typeof deployAll>>["admin"],
) {
  const escrowRole = await revenueShare.read.ESCROW_ROLE();
  await revenueShare.write.grantRole([escrowRole, admin.account.address], {
    account: admin.account,
  });
}

describe("RevenueShare", async function () {
  const { viem, networkHelpers } = await network.create();

  it("reverts configureSplit when bps do not sum to 10000", async function () {
    const { revenueShare, admin, partner, treasury } =
      await networkHelpers.loadFixture(deployAll);
    await makeAdminEscrowCaller(revenueShare, admin);
    const beneficiaries = [partner.account.address, treasury.account.address];

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.configureSplit([DEAL_1, beneficiaries, [6000, 3000]], {
        account: admin.account,
      }),
      revenueShare,
      "InvalidBpsTotal",
      [9000n],
    );

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.configureSplit([DEAL_1, beneficiaries, [6000, 5000]], {
        account: admin.account,
      }),
      revenueShare,
      "InvalidBpsTotal",
      [11000n],
    );
  });

  it("reverts configureSplit with zero or more than five beneficiaries", async function () {
    const { revenueShare, admin, partner } =
      await networkHelpers.loadFixture(deployAll);
    await makeAdminEscrowCaller(revenueShare, admin);

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.configureSplit([DEAL_1, [], []], { account: admin.account }),
      revenueShare,
      "InvalidBeneficiaryCount",
      [0n],
    );

    const six = Array.from({ length: 6 }, () => partner.account.address);
    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.configureSplit(
        [DEAL_1, six, [2000, 2000, 2000, 2000, 1000, 1000]],
        { account: admin.account },
      ),
      revenueShare,
      "InvalidBeneficiaryCount",
      [6n],
    );
  });

  it("reverts configureSplit when called without ESCROW_ROLE", async function () {
    const { revenueShare, partner, treasury } =
      await networkHelpers.loadFixture(deployAll);
    const escrowRole = await revenueShare.read.ESCROW_ROLE();

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.configureSplit(
        [DEAL_1, [partner.account.address, treasury.account.address], [7000, 3000]],
        { account: partner.account },
      ),
      revenueShare,
      "AccessControlUnauthorizedAccount",
      [partner.account.address, escrowRole],
    );
  });

  it("emits SplitConfigured and reverts configuring the same deal twice", async function () {
    const { revenueShare, admin, partner, treasury } =
      await networkHelpers.loadFixture(deployAll);
    await makeAdminEscrowCaller(revenueShare, admin);
    const beneficiaries = [partner.account.address, treasury.account.address];

    await viem.assertions.emitWithArgs(
      revenueShare.write.configureSplit([DEAL_1, beneficiaries, [7000, 3000]], {
        account: admin.account,
      }),
      revenueShare,
      "SplitConfigured",
      [DEAL_1, beneficiaries, [7000, 3000]],
    );

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.configureSplit([DEAL_1, beneficiaries, [5000, 5000]], {
        account: admin.account,
      }),
      revenueShare,
      "SplitAlreadyConfigured",
      [DEAL_1],
    );
  });

  it("credits the rounding remainder to the first beneficiary", async function () {
    const { revenueShare, mockUSDC, admin, partner, treasury } =
      await networkHelpers.loadFixture(deployAll);
    await makeAdminEscrowCaller(revenueShare, admin);
    const beneficiaries = [partner.account.address, treasury.account.address];
    const amount = 100n;

    await revenueShare.write.configureSplit([DEAL_1, beneficiaries, [3333, 6667]], {
      account: admin.account,
    });
    await mockUSDC.write.mint([admin.account.address, amount], { account: admin.account });
    await mockUSDC.write.approve([revenueShare.address, amount], {
      account: admin.account,
    });

    await viem.assertions.emitWithArgs(
      revenueShare.write.deposit([DEAL_1, amount], { account: admin.account }),
      revenueShare,
      "Deposited",
      [DEAL_1, admin.account.address, amount],
    );

    // 100 * 3333 / 10000 = 33, 100 * 6667 / 10000 = 66 -> remainder 1 to first.
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 34n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, treasury.account.address]), 66n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 34n);
    assert.equal(await revenueShare.read.balanceOf([treasury.account.address]), 66n);
  });

  it("pays accumulated balances on withdraw and cannot be repeated", async function () {
    const { revenueShare, mockUSDC, admin, partner, treasury } =
      await networkHelpers.loadFixture(deployAll);
    await makeAdminEscrowCaller(revenueShare, admin);
    const beneficiaries = [partner.account.address, treasury.account.address];
    const total = 1400n;

    await revenueShare.write.configureSplit([DEAL_1, beneficiaries, [7000, 3000]], {
      account: admin.account,
    });
    await revenueShare.write.configureSplit([DEAL_2, beneficiaries, [5000, 5000]], {
      account: admin.account,
    });
    await mockUSDC.write.mint([admin.account.address, total], { account: admin.account });
    await mockUSDC.write.approve([revenueShare.address, total], {
      account: admin.account,
    });
    await revenueShare.write.deposit([DEAL_1, 1000n], { account: admin.account });
    await revenueShare.write.deposit([DEAL_2, 400n], { account: admin.account });

    // Partner earned 700 (deal 1) + 200 (deal 2) = 900; treasury earned 300 + 200 = 500.
    await viem.assertions.emitWithArgs(
      revenueShare.write.withdraw({ account: partner.account }),
      revenueShare,
      "Withdrawn",
      [partner.account.address, 900n],
    );
    assert.equal(await mockUSDC.read.balanceOf([partner.account.address]), 900n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_1, partner.account.address]), 0n);
    assert.equal(await revenueShare.read.withdrawable([DEAL_2, partner.account.address]), 0n);

    await viem.assertions.revertWithCustomErrorWithArgs(
      revenueShare.write.withdraw({ account: partner.account }),
      revenueShare,
      "NothingToWithdraw",
      [partner.account.address],
    );

    await viem.assertions.emitWithArgs(
      revenueShare.write.withdraw({ account: treasury.account }),
      revenueShare,
      "Withdrawn",
      [treasury.account.address, 500n],
    );
    assert.equal(await mockUSDC.read.balanceOf([treasury.account.address]), 500n);
    assert.equal(await mockUSDC.read.balanceOf([admin.account.address]), 0n);
  });
});
