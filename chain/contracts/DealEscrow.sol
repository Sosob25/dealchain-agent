// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Pausable} from "@openzeppelin/contracts/utils/Pausable.sol";

interface IDecisionLog {
    function isApproved(bytes32 dealId) external view returns (bool);
}

interface IRevenueShare {
    function configureSplit(
        bytes32 dealId,
        address[] memory beneficiaries,
        uint16[] memory bps
    ) external;

    function deposit(bytes32 dealId, uint256 amount) external;
}

/// @notice Holds synthetic tokens per approved deal and releases attested
///         milestones in order to RevenueShare. See docs/07-contracts-spec.md.
///         Deployment note: grant ESCROW_ROLE on RevenueShare to this contract.
contract DealEscrow is AccessControl, ReentrancyGuard, Pausable {
    using SafeERC20 for IERC20;

    bytes32 public constant DEAL_MANAGER_ROLE = keccak256("DEAL_MANAGER_ROLE");
    bytes32 public constant CONFIRMER_ROLE = keccak256("CONFIRMER_ROLE");
    uint16 public constant BPS_TOTAL = 10_000;
    uint256 public constant MIN_MILESTONES = 2;
    uint256 public constant MAX_MILESTONES = 4;

    struct Deal {
        bytes32 dealId;
        address payer;
        uint256 totalAmount;
        uint256 fundedAmount;
        uint256 releasedTotal;
        uint16[] milestoneBps;
        bool[] released;
        uint8 releasedCount;
        bool funded;
        bool disputed;
        bool cancelled;
        uint64 createdAt;
    }

    IERC20 public immutable token;
    IDecisionLog public immutable decisionLog;
    IRevenueShare public immutable revenueShare;
    mapping(bytes32 => Deal) private _deals;
    uint256 public dealCount;

    event DealCreated(
        bytes32 indexed dealId,
        address indexed payer,
        uint256 totalAmount,
        uint256 milestoneCount
    );
    event DealFunded(bytes32 indexed dealId, address indexed payer, uint256 amount);
    event MilestoneConfirmed(
        bytes32 indexed dealId,
        uint256 indexed index,
        uint256 amount,
        uint256 releasedTotal
    );
    event DisputeRaised(bytes32 indexed dealId, address indexed by);
    event DisputeResolved(
        bytes32 indexed dealId,
        address indexed by,
        bool cancelAndRefund
    );
    event DealCancelled(bytes32 indexed dealId);
    event Refunded(bytes32 indexed dealId, address indexed payer, uint256 amount);

    error ZeroAddress();
    error ZeroHash();
    error ZeroAmount();
    error DealAlreadyExists(bytes32 dealId);
    error DealNotFound(bytes32 dealId);
    error DecisionNotApproved(bytes32 dealId);
    error InvalidMilestoneCount(uint256 count);
    error InvalidMilestoneBpsTotal(uint256 total);
    error ZeroMilestoneBps(uint256 index);
    error OnlyPayer(bytes32 dealId, address caller);
    error AlreadyFunded(bytes32 dealId);
    error NotFunded(bytes32 dealId);
    error AlreadyCancelled(bytes32 dealId);
    error InvalidMilestoneIndex(bytes32 dealId, uint256 index);
    error MilestoneAlreadyReleased(bytes32 dealId, uint256 index);
    error MilestoneOutOfOrder(bytes32 dealId, uint256 expected, uint256 actual);
    error DisputeActive(bytes32 dealId);
    error NoActiveDispute(bytes32 dealId);
    error NotAuthorizedForDispute(bytes32 dealId, address caller);
    error CannotRefundAfterRelease(bytes32 dealId);

    constructor(address token_, address decisionLog_, address revenueShare_) {
        if (
            token_ == address(0) ||
            decisionLog_ == address(0) ||
            revenueShare_ == address(0)
        ) revert ZeroAddress();
        token = IERC20(token_);
        decisionLog = IDecisionLog(decisionLog_);
        revenueShare = IRevenueShare(revenueShare_);
        _grantRole(DEFAULT_ADMIN_ROLE, msg.sender);
    }

    /// @notice Bind an approved decision to an escrow and configure its split.
    function createDeal(
        bytes32 dealId,
        address payer,
        uint256 totalAmount,
        uint16[] calldata milestoneBps,
        address[] calldata beneficiaries,
        uint16[] calldata splitBps
    ) external onlyRole(DEAL_MANAGER_ROLE) {
        if (dealId == bytes32(0)) revert ZeroHash();
        if (payer == address(0)) revert ZeroAddress();
        if (totalAmount == 0) revert ZeroAmount();
        if (!decisionLog.isApproved(dealId)) revert DecisionNotApproved(dealId);
        if (_deals[dealId].createdAt != 0) revert DealAlreadyExists(dealId);

        uint256 count = milestoneBps.length;
        if (count < MIN_MILESTONES || count > MAX_MILESTONES) {
            revert InvalidMilestoneCount(count);
        }
        uint256 totalBps = 0;
        for (uint256 i = 0; i < count; ++i) {
            if (milestoneBps[i] == 0) revert ZeroMilestoneBps(i);
            totalBps += milestoneBps[i];
        }
        if (totalBps != BPS_TOTAL) revert InvalidMilestoneBpsTotal(totalBps);

        Deal storage deal = _deals[dealId];
        deal.dealId = dealId;
        deal.payer = payer;
        deal.totalAmount = totalAmount;
        deal.createdAt = uint64(block.timestamp);
        for (uint256 i = 0; i < count; ++i) {
            deal.milestoneBps.push(milestoneBps[i]);
            deal.released.push(false);
        }
        ++dealCount;

        revenueShare.configureSplit(dealId, beneficiaries, splitBps);
        emit DealCreated(dealId, payer, totalAmount, count);
    }

    /// @notice Payer deposits the exact totalAmount in MockUSDC.
    function fund(
        bytes32 dealId
    ) external nonReentrant whenNotPaused {
        Deal storage deal = _requireDeal(dealId);
        if (deal.cancelled) revert AlreadyCancelled(dealId);
        if (deal.funded) revert AlreadyFunded(dealId);
        if (msg.sender != deal.payer) revert OnlyPayer(dealId, msg.sender);

        deal.funded = true;
        deal.fundedAmount = deal.totalAmount;
        token.safeTransferFrom(msg.sender, address(this), deal.totalAmount);
        emit DealFunded(dealId, msg.sender, deal.totalAmount);
    }

    /// @notice Confirm and release the next milestone in order, once only.
    function confirmMilestone(
        bytes32 dealId,
        uint256 index
    ) external onlyRole(CONFIRMER_ROLE) nonReentrant whenNotPaused {
        Deal storage deal = _requireDeal(dealId);
        if (deal.cancelled) revert AlreadyCancelled(dealId);
        if (!deal.funded) revert NotFunded(dealId);
        if (deal.disputed) revert DisputeActive(dealId);
        if (index >= deal.milestoneBps.length) {
            revert InvalidMilestoneIndex(dealId, index);
        }
        if (deal.released[index]) revert MilestoneAlreadyReleased(dealId, index);
        if (index != deal.releasedCount) {
            revert MilestoneOutOfOrder(dealId, deal.releasedCount, index);
        }

        uint256 amount;
        if (index == deal.milestoneBps.length - 1) {
            // Final milestone absorbs any integer-division remainder.
            amount = deal.totalAmount - deal.releasedTotal;
        } else {
            amount = (deal.totalAmount * uint256(deal.milestoneBps[index])) / BPS_TOTAL;
        }

        deal.released[index] = true;
        deal.releasedCount += 1;
        deal.releasedTotal += amount;

        token.forceApprove(address(revenueShare), amount);
        revenueShare.deposit(dealId, amount);
        emit MilestoneConfirmed(dealId, index, amount, deal.releasedTotal);
    }

    /// @notice Freeze releases for a deal.
    function raiseDispute(bytes32 dealId) external {
        Deal storage deal = _requireDeal(dealId);
        if (deal.cancelled) revert AlreadyCancelled(dealId);
        if (
            msg.sender != deal.payer &&
            !hasRole(DEAL_MANAGER_ROLE, msg.sender)
        ) revert NotAuthorizedForDispute(dealId, msg.sender);
        if (deal.disputed) revert DisputeActive(dealId);

        deal.disputed = true;
        emit DisputeRaised(dealId, msg.sender);
    }

    /// @notice Admin resolves an active dispute; cancelAndRefund only before any release.
    function resolveDispute(
        bytes32 dealId,
        bool cancelAndRefund
    ) external onlyRole(DEFAULT_ADMIN_ROLE) nonReentrant {
        Deal storage deal = _requireDeal(dealId);
        if (!deal.disputed) revert NoActiveDispute(dealId);

        if (cancelAndRefund) {
            _cancelAndRefund(deal);
        } else {
            deal.disputed = false;
        }
        emit DisputeResolved(dealId, msg.sender, cancelAndRefund);
    }

    /// @notice Cancel an active deal and refund the payer before any release.
    function cancelDeal(
        bytes32 dealId
    )
        external
        nonReentrant
        whenNotPaused
    {
        Deal storage deal = _requireDeal(dealId);
        if (deal.cancelled) revert AlreadyCancelled(dealId);
        if (
            msg.sender != deal.payer &&
            !hasRole(DEAL_MANAGER_ROLE, msg.sender) &&
            !hasRole(DEFAULT_ADMIN_ROLE, msg.sender)
        ) revert NotAuthorizedForDispute(dealId, msg.sender);
        _cancelAndRefund(deal);
    }

    function pause() external onlyRole(DEFAULT_ADMIN_ROLE) {
        _pause();
    }

    function unpause() external onlyRole(DEFAULT_ADMIN_ROLE) {
        _unpause();
    }

    function getDeal(bytes32 dealId) external view returns (Deal memory) {
        return _requireDeal(dealId);
    }

    function _cancelAndRefund(Deal storage deal) private {
        if (deal.releasedTotal > 0) revert CannotRefundAfterRelease(deal.dealId);
        deal.cancelled = true;
        deal.disputed = false;
        uint256 refund = deal.fundedAmount;
        deal.fundedAmount = 0;
        emit DealCancelled(deal.dealId);
        if (refund > 0) {
            token.safeTransfer(deal.payer, refund);
            emit Refunded(deal.dealId, deal.payer, refund);
        }
    }

    function _requireDeal(
        bytes32 dealId
    ) private view returns (Deal storage deal) {
        deal = _deals[dealId];
        if (deal.createdAt == 0) revert DealNotFound(dealId);
    }
}
