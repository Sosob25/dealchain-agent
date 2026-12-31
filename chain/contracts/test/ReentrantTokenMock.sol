// SPDX-License-Identifier: MIT
pragma solidity ^0.8.39;

/// @dev Test-only ERC20 with an attack hook on transfer() so Hardhat tests can
///      attempt cross-function reentry into RevenueShare.withdraw* during payout.
///      In record mode (bubbleRevert == false) it records the inner revert bytes
///      and lets the outer transfer succeed, proving both that the hook fired
///      and that nonReentrant rejected the inner call. In bubble mode it reverts
///      the whole payout so tests can assert full atomic rollback.
///      Never deployed by production scripts.
contract ReentrantTokenMock {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    address public hookTarget;
    bytes public hookData;
    bool public hookEnabled;
    bool public bubbleRevert;
    uint256 public hookCalls;
    bytes public lastRevertData;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function setHook(
        address target,
        bytes calldata data,
        bool enabled,
        bool bubble
    ) external {
        hookTarget = target;
        hookData = data;
        hookEnabled = enabled;
        bubbleRevert = bubble;
        lastRevertData = "";
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "insufficient balance");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        _runHook();
        return true;
    }

    function transferFrom(
        address from,
        address to,
        uint256 amount
    ) external returns (bool) {
        require(balanceOf[from] >= amount, "insufficient balance");
        uint256 allowed = allowance[from][msg.sender];
        require(allowed >= amount, "insufficient allowance");
        if (allowed != type(uint256).max) {
            allowance[from][msg.sender] = allowed - amount;
        }
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function _runHook() private {
        if (hookEnabled && hookTarget != address(0)) {
            hookCalls += 1;
            (bool ok, bytes memory ret) = hookTarget.call(hookData);
            if (!ok) {
                lastRevertData = ret;
                if (bubbleRevert) {
                    assembly {
                        revert(add(ret, 32), mload(ret))
                    }
                }
            }
        }
    }
}
