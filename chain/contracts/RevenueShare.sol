// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Pausable} from "@openzeppelin/contracts/utils/Pausable.sol";

/// @notice Deterministic basis-point split of released milestone funds with
///         pull-payment credits. See docs/07-contracts-spec.md.
contract RevenueShare is AccessControl, ReentrancyGuard, Pausable {
    using SafeERC20 for IERC20;

    bytes32 public constant ESCROW_ROLE = keccak256("ESCROW_ROLE");
    bytes32 public constant PAUSER_ROLE = keccak256("PAUSER_ROLE");
    uint16 public constant BPS_TOTAL = 10_000;
    uint256 public constant MAX_BENEFICIARIES = 5;

    struct Split {
        address[] beneficiaries;
        uint16[] bps;
    }

    IERC20 public immutable token;
    mapping(bytes32 => Split) private _splits;
    mapping(bytes32 => mapping(address => uint256)) public withdrawable;
    mapping(address => uint256) private _balances;
    mapping(address => bytes32[]) private _dealsByBeneficiary;
    uint256 public totalDeposited;

    event SplitConfigured(
        bytes32 indexed dealId,
        address[] beneficiaries,
        uint16[] bps
    );
    event Deposited(
        bytes32 indexed dealId,
        address indexed payer,
        uint256 amount
    );
    event Credited(
        bytes32 indexed dealId,
        address indexed beneficiary,
        uint256 amount
    );
    event Withdrawn(address indexed beneficiary, uint256 amount);

    error ZeroAddress();
    error ZeroHash();
    error ZeroAmount();
    error InvalidBeneficiaryCount(uint256 count);
    error LengthMismatch(uint256 beneficiaries, uint256 bps);
    error InvalidBpsTotal(uint256 total);
    error SplitAlreadyConfigured(bytes32 dealId);
    error SplitNotFound(bytes32 dealId);
    error NothingToWithdraw(address beneficiary);

    constructor(address token_) {
        if (token_ == address(0)) revert ZeroAddress();
        token = IERC20(token_);
        _grantRole(DEFAULT_ADMIN_ROLE, msg.sender);
        _grantRole(PAUSER_ROLE, msg.sender);
    }

    /// @notice Configure the one-time beneficiary split for a deal (1..5 entries, bps = 10000).
    function configureSplit(
        bytes32 dealId,
        address[] calldata beneficiaries,
        uint16[] calldata bps
    ) external onlyRole(ESCROW_ROLE) {
        if (dealId == bytes32(0)) revert ZeroHash();
        if (_splits[dealId].beneficiaries.length != 0) {
            revert SplitAlreadyConfigured(dealId);
        }
        uint256 count = beneficiaries.length;
        if (count == 0 || count > MAX_BENEFICIARIES) {
            revert InvalidBeneficiaryCount(count);
        }
        if (count != bps.length) revert LengthMismatch(count, bps.length);

        uint256 totalBps = 0;
        for (uint256 i = 0; i < count; ++i) {
            if (beneficiaries[i] == address(0)) revert ZeroAddress();
            totalBps += bps[i];
        }
        if (totalBps != BPS_TOTAL) revert InvalidBpsTotal(totalBps);

        Split storage split = _splits[dealId];
        for (uint256 i = 0; i < count; ++i) {
            split.beneficiaries.push(beneficiaries[i]);
            split.bps.push(bps[i]);
        }
        emit SplitConfigured(dealId, beneficiaries, bps);
    }

    /// @notice Pull tokens from the escrow caller and credit beneficiaries by bps.
    ///         Integer-division remainder is credited to the first beneficiary.
    function deposit(
        bytes32 dealId,
        uint256 amount
    ) external onlyRole(ESCROW_ROLE) whenNotPaused {
        if (amount == 0) revert ZeroAmount();
        Split storage split = _splits[dealId];
        uint256 count = split.beneficiaries.length;
        if (count == 0) revert SplitNotFound(dealId);

        token.safeTransferFrom(msg.sender, address(this), amount);
        totalDeposited += amount;
        emit Deposited(dealId, msg.sender, amount);

        uint256 allocated = 0;
        for (uint256 i = 0; i < count; ++i) {
            uint256 share = (amount * uint256(split.bps[i])) / BPS_TOTAL;
            _credit(dealId, split.beneficiaries[i], share);
            allocated += share;
        }
        uint256 remainder = amount - allocated;
        if (remainder > 0) {
            _credit(dealId, split.beneficiaries[0], remainder);
        }
    }

    /// @notice Pull the caller's full accumulated balance; effects before interaction.
    function withdraw() external nonReentrant whenNotPaused {
        uint256 amount = _balances[msg.sender];
        if (amount == 0) revert NothingToWithdraw(msg.sender);

        _balances[msg.sender] = 0;
        bytes32[] storage deals = _dealsByBeneficiary[msg.sender];
        for (uint256 i = 0; i < deals.length; ++i) {
            withdrawable[deals[i]][msg.sender] = 0;
        }
        delete _dealsByBeneficiary[msg.sender];

        token.safeTransfer(msg.sender, amount);
        emit Withdrawn(msg.sender, amount);
    }

    function pause() external onlyRole(PAUSER_ROLE) {
        _pause();
    }

    function unpause() external onlyRole(PAUSER_ROLE) {
        _unpause();
    }

    function getSplit(
        bytes32 dealId
    ) external view returns (address[] memory, uint16[] memory) {
        Split storage split = _splits[dealId];
        if (split.beneficiaries.length == 0) revert SplitNotFound(dealId);
        return (split.beneficiaries, split.bps);
    }

    /// @notice Total withdrawable balance across all deals for a beneficiary.
    function balanceOf(address beneficiary) external view returns (uint256) {
        return _balances[beneficiary];
    }

    function _credit(bytes32 dealId, address beneficiary, uint256 amount) private {
        if (amount == 0) return;
        if (withdrawable[dealId][beneficiary] == 0) {
            _dealsByBeneficiary[beneficiary].push(dealId);
        }
        withdrawable[dealId][beneficiary] += amount;
        _balances[beneficiary] += amount;
        emit Credited(dealId, beneficiary, amount);
    }
}
