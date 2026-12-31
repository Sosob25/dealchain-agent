// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

interface IBatchRevenueShare {
    function configureSplit(
        bytes32 dealId,
        address[] calldata beneficiaries,
        uint16[] calldata bps
    ) external;

    function deposit(bytes32 dealId, uint256 amount) external;
}

/// @dev Test-only helper that credits two beneficiaries (50/50 bps) on many deals
///      through the real RevenueShare.configureSplit + deposit functions using
///      chunked calls (keeps test setup fast and under block gas limit without
///      touching RevenueShare production code). Caller must hold ESCROW_ROLE.
contract BatchSplitFunder {
    function fundDeals(
        IBatchRevenueShare revenueShare,
        IERC20 token,
        address[2] calldata twoBeneficiaries,
        bytes32[] calldata dealIds,
        uint256 totalAmountPerDeal
    ) external {
        address[] memory beneficiaries = new address[](2);
        beneficiaries[0] = twoBeneficiaries[0];
        beneficiaries[1] = twoBeneficiaries[1];
        uint16[] memory bps = new uint16[](2);
        bps[0] = 5_000;
        bps[1] = 5_000;

        require(
            token.approve(address(revenueShare), dealIds.length * totalAmountPerDeal),
            "approve failed"
        );

        for (uint256 i = 0; i < dealIds.length; ++i) {
            revenueShare.configureSplit(dealIds[i], beneficiaries, bps);
            revenueShare.deposit(dealIds[i], totalAmountPerDeal);
        }
    }
}
