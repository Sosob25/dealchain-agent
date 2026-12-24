// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";
import {Pausable} from "@openzeppelin/contracts/utils/Pausable.sol";

/// @notice Synthetic 6-decimal testnet settlement token. PUBLIC MINT IS FOR
///         TESTNET ONLY; this token has no economic value and must never be
///         used with real funds. See docs/07-contracts-spec.md.
contract MockUSDC is ERC20, AccessControl, Pausable {
    bytes32 public constant PAUSER_ROLE = keccak256("PAUSER_ROLE");
    uint8 public constant DECIMALS = 6;

    event Minted(address indexed to, uint256 amount);

    error ZeroAddress();
    error ZeroAmount();

    constructor() ERC20("Mock USDC", "mUSDC") {
        _grantRole(DEFAULT_ADMIN_ROLE, msg.sender);
        _grantRole(PAUSER_ROLE, msg.sender);
    }

    function decimals() public pure override returns (uint8) {
        return DECIMALS;
    }

    /// @notice Faucet-style public mint for synthetic testnet use only.
    function mint(address to, uint256 amount) external whenNotPaused {
        if (to == address(0)) revert ZeroAddress();
        if (amount == 0) revert ZeroAmount();
        _mint(to, amount);
        emit Minted(to, amount);
    }

    function pause() external onlyRole(PAUSER_ROLE) {
        _pause();
    }

    function unpause() external onlyRole(PAUSER_ROLE) {
        _unpause();
    }

    /// @dev Pausing blocks minting and all ERC-20 transfers.
    function _update(address from, address to, uint256 value)
        internal
        override
        whenNotPaused
    {
        super._update(from, to, value);
    }
}
