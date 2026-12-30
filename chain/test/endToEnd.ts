import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { network } from "hardhat";
import { keccak256, toBytes } from "viem";

import { deployAll } from "./helpers.js";

describe("DealChain end-to-end (synthetic testnet)", async function () {
  const { viem, networkHelpers } = await network.create();

  it("logs, creates, funds, releases four milestones and withdraws 100,000 USDC exactly", async function () {
    const {
      mockUSDC,
      decisionLog,
      revenueShare,
      dealEscrow,
      agentSigner,
      dealManager,
      confirmer,
      payer,
      partner,
      treasury,
    } = await networkHelpers.loadFixture(deployAll);

    const dealId = keccak256(toBytes("e2e-deal-100k"));
    const recordHash = keccak256(toBytes("e2e-record-hash"));
    const policyVersion = keccak256(toBytes("policy:v1"));
    const uri = "ipfs://dealchain/e2e-deal-100k.json";

    const totalAmount = 100_000_000_000n; // 100,000 USDC (6 decimals)
    const milestoneBps = [2400, 3000, 1400, 3200];
    const expectedMilestoneAmounts = [
      24_000_000_000n, // 24,000 USDC
      30_000_000_000n, // 30,000 USDC
      14_000_000_000n, // 14,000 USDC
      32_000_000_000n, // 32,000 USDC
    ];
    const beneficiaries = [partner.account.address, treasury.account.address]; // treasury = company wallet
    const splitBps = [1500, 8500]; // 15% partner, 85% company

    // 1. Log AutoApproved decision.
    await viem.assertions.emitWithArgs(
      decisionLog.write.recordDecision(
        [dealId, recordHash, 0, 0, policyVersion, uri],
        { account: agentSigner.account },
      ),
      decisionLog,
      "DecisionRecorded",
      [dealId, recordHash, 0, 0, policyVersion, uri],
    );
    assert.equal(await decisionLog.read.isApproved([dealId]), true);

    // 2. Create deal and configure 15/85 split.
    await viem.assertions.emitWithArgs(
      dealEscrow.write.createDeal(
        [dealId, payer.account.address, totalAmount, milestoneBps, beneficiaries, splitBps],
        { account: dealManager.account },
      ),
      dealEscrow,
      "DealCreated",
      [dealId, payer.account.address, totalAmount, 4n],
    );

    // 3. Fund 100,000 USDC from payer.
    await mockUSDC.write.mint([payer.account.address, totalAmount], {
      account: payer.account,
    });
    await mockUSDC.write.approve([dealEscrow.address, totalAmount], {
      account: payer.account,
    });
    await viem.assertions.emitWithArgs(
      dealEscrow.write.fund([dealId], { account: payer.account }),
      dealEscrow,
      "DealFunded",
      [dealId, payer.account.address, totalAmount],
    );
    assert.equal(await mockUSDC.read.balanceOf([dealEscrow.address]), totalAmount);

    // 4. Confirm all four milestones in order.
    let releasedTotal = 0n;
    for (let i = 0; i < milestoneBps.length; i++) {
      releasedTotal += expectedMilestoneAmounts[i];
      await viem.assertions.emitWithArgs(
        dealEscrow.write.confirmMilestone([dealId, BigInt(i)], {
          account: confirmer.account,
        }),
        dealEscrow,
        "MilestoneConfirmed",
        [dealId, BigInt(i), expectedMilestoneAmounts[i], releasedTotal],
      );
    }

    assert.equal(await mockUSDC.read.balanceOf([dealEscrow.address]), 0n);
    assert.equal(await mockUSDC.read.balanceOf([revenueShare.address]), totalAmount);

    // 5. Partner and company withdraw their accumulated pull balances.
    //    15% of 100,000 = 15,000 USDC; 85% of 100,000 = 85,000 USDC.
    const expectedPartner = 15_000_000_000n;
    const expectedCompany = 85_000_000_000n;

    await viem.assertions.emitWithArgs(
      revenueShare.write.withdraw({ account: partner.account }),
      revenueShare,
      "Withdrawn",
      [partner.account.address, expectedPartner],
    );
    await viem.assertions.emitWithArgs(
      revenueShare.write.withdraw({ account: treasury.account }),
      revenueShare,
      "Withdrawn",
      [treasury.account.address, expectedCompany],
    );

    const partnerBalance = await mockUSDC.read.balanceOf([partner.account.address]);
    const companyBalance = await mockUSDC.read.balanceOf([treasury.account.address]);

    assert.equal(partnerBalance, expectedPartner);
    assert.equal(companyBalance, expectedCompany);
    assert.equal(partnerBalance + companyBalance, totalAmount);
    assert.equal(await mockUSDC.read.balanceOf([revenueShare.address]), 0n);
    assert.equal(await revenueShare.read.balanceOf([partner.account.address]), 0n);
    assert.equal(await revenueShare.read.balanceOf([treasury.account.address]), 0n);
  });
});
