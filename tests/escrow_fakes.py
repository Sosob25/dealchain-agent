"""In-memory simulated Sepolia chain for offline EscrowClient/demo tests.

Implements a JSON-RPC ``BaseProvider`` backed by Python state for MockUSDC,
DecisionLog, DealEscrow and RevenueShare, enforcing the real contracts' role
checks, bps arithmetic, in-order milestone releases, allowances, and pull-payment
credits. web3.py performs real ABI encoding/decoding and EIP-1559 signing against
it; zero network I/O happens.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode
from eth_account import Account
from web3 import Web3
from web3.providers.base import BaseProvider

SEPOLIA_CHAIN_ID = 11155111

ROLE_HASHES: dict[str, bytes] = {
    "DEFAULT_ADMIN_ROLE": bytes(32),
    "RECORDER_ROLE": Web3.keccak(text="RECORDER_ROLE"),
    "APPROVER_ROLE": Web3.keccak(text="APPROVER_ROLE"),
    "DEAL_MANAGER_ROLE": Web3.keccak(text="DEAL_MANAGER_ROLE"),
    "CONFIRMER_ROLE": Web3.keccak(text="CONFIRMER_ROLE"),
    "ESCROW_ROLE": Web3.keccak(text="ESCROW_ROLE"),
}

DEAL_TUPLE_TYPES = [
    "bytes32",
    "address",
    "uint256",
    "uint256",
    "uint256",
    "uint16[]",
    "bool[]",
    "uint8",
    "bool",
    "bool",
    "bool",
    "uint64",
]

DECISION_FIELD_ORDER = (
    "dealId",
    "recordHash",
    "status",
    "requiredApprover",
    "policyVersion",
    "uri",
    "recordedAt",
    "decidedAt",
    "approver",
    "approverRole",
    "approvalHash",
    "hasApproval",
)

DECISION_TUPLE_TYPES = [
    "bytes32",
    "bytes32",
    "uint8",
    "uint8",
    "bytes32",
    "string",
    "uint256",
    "uint256",
    "address",
    "uint8",
    "bytes32",
    "bool",
]


class SimRevert(Exception):
    """Simulated Solidity revert carrying the contract custom error / reason name."""


def _selector(signature: str) -> bytes:
    return Web3.keccak(text=signature)[:4]


def _sig_types(signature: str) -> list[str]:
    inner = signature[signature.index("(") + 1 : signature.rindex(")")]
    return [t for t in inner.split(",") if t]


def _checksum_address_int(value: bytes | str) -> str:
    raw = value if isinstance(value, bytes) else bytes.fromhex(str(value).removeprefix("0x"))
    return Web3.to_checksum_address(Web3.to_hex(raw))


class SimulatedEscrowState:
    def __init__(self, deployer_address: str):
        self.chain_id = SEPOLIA_CHAIN_ID
        self.deployer = Web3.to_checksum_address(deployer_address)
        self.addresses = {
            "MockUSDC": Web3.to_checksum_address("0x" + "a1" * 20),
            "AgentRegistry": Web3.to_checksum_address("0x" + "a2" * 20),
            "DecisionLog": Web3.to_checksum_address("0x" + "a3" * 20),
            "RevenueShare": Web3.to_checksum_address("0x" + "a4" * 20),
            "DealEscrow": Web3.to_checksum_address("0x" + "a5" * 20),
        }
        self.name_to_lower = {k: v.lower() for k, v in self.addresses.items()}
        self.addr_lower_to_name = {v.lower(): k for k, v in self.addresses.items()}

        self.usdc_balances: dict[str, int] = defaultdict(int)
        self.allowances: dict[tuple[str, str], int] = defaultdict(int)
        self.roles: set[tuple[str, bytes, str]] = set()
        self.decisions: dict[bytes, dict[str, Any]] = {}
        self.deals: dict[bytes, dict[str, Any]] = {}
        self.splits: dict[bytes, tuple[list[str], list[int]]] = {}
        self.withdrawable: dict[str, int] = defaultdict(int)
        self.withdrawable_deal: dict[tuple[bytes, str], int] = defaultdict(int)
        self.deal_count = 0
        self.decision_count = 0
        self.clock = 1_735_689_600

        # Mirrors chain/ignition/modules/DealChain.ts: deployer gets admin,
        # DEAL_MANAGER and CONFIRMER roles; DealEscrow gets ESCROW_ROLE on RevenueShare.
        for contract_name in self.addresses:
            self.grant_role_hash(contract_name, ROLE_HASHES["DEFAULT_ADMIN_ROLE"], self.deployer)
        self.grant_role_hash("DecisionLog", ROLE_HASHES["RECORDER_ROLE"], self.deployer)
        self.grant_role_hash("DealEscrow", ROLE_HASHES["DEAL_MANAGER_ROLE"], self.deployer)
        self.grant_role_hash("DealEscrow", ROLE_HASHES["CONFIRMER_ROLE"], self.deployer)
        self.grant_role_hash(
            "RevenueShare",
            ROLE_HASHES["ESCROW_ROLE"],
            self.addresses["DealEscrow"],
        )

    # -- helpers ----------------------------------------------------------

    def grant_role_hash(self, contract_name: str, role_hash: bytes, account: str) -> None:
        self.roles.add((contract_name, bytes(role_hash), account.lower()))

    def grant_role(self, contract_name: str, role_name: str, account: str) -> None:
        self.grant_role_hash(contract_name, ROLE_HASHES[role_name], account)

    def revoke_role(self, contract_name: str, role_name: str, account: str) -> None:
        self.roles.discard((contract_name, ROLE_HASHES[role_name], account.lower()))

    def has_role(self, contract_name: str, role_hash: bytes, account: str) -> bool:
        return (contract_name, bytes(role_hash), account.lower()) in self.roles

    def _only_role(self, contract_name: str, role_name: str, sender: str) -> None:
        if not self.has_role(contract_name, ROLE_HASHES[role_name], sender):
            raise SimRevert(f"AccessControlUnauthorizedAccount({role_name})")

    def _only_admin(self, contract_name: str, sender: str) -> None:
        self._only_role(contract_name, "DEFAULT_ADMIN_ROLE", sender)

    def _is_zero_addr(self, addr: str) -> bool:
        return int(addr, 16) == 0

    def seed_decision(
        self,
        deal_id: bytes,
        *,
        status: int = 0,
        uri: str = "ipfs://bafyfake",
        record_hash: bytes | None = None,
        required_approver: int = 0,
    ) -> None:
        self.clock += 1
        self.decision_count += 1
        self.decisions[deal_id] = {
            "dealId": deal_id,
            "recordHash": record_hash or Web3.keccak(text=f"record:{deal_id.hex()}"),
            "status": status,
            "requiredApprover": required_approver,
            "policyVersion": Web3.keccak(text="policy:v1"),
            "uri": uri,
            "recordedAt": self.clock,
            "decidedAt": 0 if status in (0, 1) else self.clock,
            "approver": "0x" + "00" * 20,
            "approverRole": 0,
            "approvalHash": bytes(32),
            "hasApproval": status in (2, 3),
        }

    def is_approved(self, deal_id: bytes) -> bool:
        dec = self.decisions.get(deal_id)
        return bool(dec and dec["status"] in (0, 2))

    def set_usdc(self, address: str, units: int) -> None:
        self.usdc_balances[address.lower()] = int(units)

    def usdc_of(self, address: str) -> int:
        return self.usdc_balances[address.lower()]

    # -- read views (eth_call) --------------------------------------------

    def view_call(self, contract_name: str, selector: bytes, calldata: bytes) -> tuple[list[str], Any]:
        params = calldata[4:]
        if contract_name == "MockUSDC":
            if selector == _selector("balanceOf(address)"):
                (owner,) = abi_decode(["address"], params)
                return ["uint256"], self.usdc_of(owner)
            if selector == _selector("allowance(address,address)"):
                owner, spender = abi_decode(["address", "address"], params)
                return ["uint256"], self.allowances[(owner.lower(), spender.lower())]
            if selector == _selector("decimals()"):
                return ["uint8"], 6

        if contract_name == "RevenueShare":
            if selector == _selector("balanceOf(address)"):
                (owner,) = abi_decode(["address"], params)
                return ["uint256"], self.withdrawable[owner.lower()]
            if selector == _selector("withdrawable(bytes32,address)"):
                deal_id, owner = abi_decode(["bytes32", "address"], params)
                return ["uint256"], self.withdrawable_deal[(bytes(deal_id), owner.lower())]
            if selector == _selector("getSplit(bytes32)"):
                (deal_id,) = abi_decode(["bytes32"], params)
                if bytes(deal_id) not in self.splits:
                    raise SimRevert("SplitNotFound")
                return ["address[]", "uint16[]"], tuple(self.splits[bytes(deal_id)])

        if contract_name == "DecisionLog":
            if selector == _selector("isApproved(bytes32)"):
                (deal_id,) = abi_decode(["bytes32"], params)
                return ["bool"], self.is_approved(bytes(deal_id))
            if selector == _selector("getDecision(bytes32)"):
                (deal_id,) = abi_decode(["bytes32"], params)
                dec = self.decisions.get(bytes(deal_id))
                if dec is None:
                    raise SimRevert("DecisionNotFound")
                tuple_type = "(" + ",".join(DECISION_TUPLE_TYPES) + ")"
                return [tuple_type], (tuple(dec[k] for k in DECISION_FIELD_ORDER),)

        if contract_name == "DealEscrow":
            if selector == _selector("getDeal(bytes32)"):
                (deal_id,) = abi_decode(["bytes32"], params)
                deal = self.deals.get(bytes(deal_id))
                if deal is None:
                    raise SimRevert("DealNotFound")
                order = (
                    "dealId", "payer", "totalAmount", "fundedAmount", "releasedTotal",
                    "milestoneBps", "released", "releasedCount", "funded", "disputed",
                    "cancelled", "createdAt",
                )
                tuple_type = "(" + ",".join(DEAL_TUPLE_TYPES) + ")"
                return [tuple_type], (tuple(deal[k] for k in order),)

        # OpenZeppelin AccessControl reads shared by all four AccessControl contracts.
        if selector == _selector("hasRole(bytes32,address)"):
            role_hash, account = abi_decode(["bytes32", "address"], params)
            return ["bool"], self.has_role(contract_name, bytes(role_hash), account)

        role_const_map = {
            _selector("DEFAULT_ADMIN_ROLE()"): ("DEFAULT_ADMIN_ROLE", "bytes32"),
            _selector("DEAL_MANAGER_ROLE()"): ("DEAL_MANAGER_ROLE", "bytes32"),
            _selector("CONFIRMER_ROLE()"): ("CONFIRMER_ROLE", "bytes32"),
            _selector("ESCROW_ROLE()"): ("ESCROW_ROLE", "bytes32"),
            _selector("RECORDER_ROLE()"): ("RECORDER_ROLE", "bytes32"),
        }
        if selector in role_const_map:
            role_name, out_type = role_const_map[selector]
            return [out_type], ROLE_HASHES[role_name]

        raise AssertionError(
            f"Unexpected view eth_call on {contract_name}: selector {selector.hex()}"
        )

    # -- writes -------------------------------------------------------------

    WRITE_SIGNATURES: dict[str, list[str]] = {
        "MockUSDC": [
            "mint(address,uint256)",
            "approve(address,uint256)",
            "grantRole(bytes32,address)",
        ],
        "DealEscrow": [
            "createDeal(bytes32,address,uint256,uint16[],address[],uint16[])",
            "fund(bytes32)",
            "confirmMilestone(bytes32,uint256)",
            "grantRole(bytes32,address)",
        ],
        "RevenueShare": [
            "withdraw()",
            "grantRole(bytes32,address)",
        ],
        "DecisionLog": [
            "recordDecision(bytes32,bytes32,uint8,uint8,bytes32,string)",
            "recordApproval(bytes32,address,uint8,bool,bytes32)",
            "grantRole(bytes32,address)",
        ],
    }

    def decode_write(
        self, contract_name: str, calldata: bytes
    ) -> tuple[str, str, tuple[Any, ...]]:
        selector = calldata[:4]
        params = calldata[4:]
        for sig in self.WRITE_SIGNATURES.get(contract_name, []):
            if _selector(sig) == selector:
                fn_name = sig[: sig.index("(")]
                arg_types = _sig_types(sig)
                args = tuple(abi_decode(arg_types, params)) if arg_types else ()
                return sig, fn_name, args
        raise SimRevert(f"UnknownSelector({selector.hex()})")

    def execute_write(
        self, contract_name: str, sender: str, calldata: bytes
    ) -> tuple[str, tuple[Any, ...]]:
        """Validate and apply a state-changing call. Raises ``SimRevert`` on failure."""
        sig, fn_name, args = self.decode_write(contract_name, calldata)
        sender = Web3.to_checksum_address(sender)

        if fn_name == "grantRole":
            role_hash, target = bytes(args[0]), args[1]
            self._only_admin(contract_name, sender)
            self.grant_role_hash(contract_name, role_hash, target)
            return fn_name, args

        if contract_name == "MockUSDC":
            if fn_name == "mint":
                to, amount = args[0], int(args[1])
                if self._is_zero_addr(to):
                    raise SimRevert("ZeroAddress")
                if amount == 0:
                    raise SimRevert("ZeroAmount")
                self.usdc_balances[to.lower()] += amount
                return fn_name, args
            if fn_name == "approve":
                spender, amount = args[0], int(args[1])
                if self._is_zero_addr(spender):
                    raise SimRevert("ZeroAddress")
                self.allowances[(sender.lower(), spender.lower())] = amount
                return fn_name, args

        if contract_name == "DecisionLog":
            if fn_name == "recordDecision":
                deal_id, record_hash, status, req_app, pol_ver, uri = args
                self._only_role("DecisionLog", "RECORDER_ROLE", sender)
                deal_id = bytes(deal_id)
                if deal_id == bytes(32) or bytes(record_hash) == bytes(32):
                    raise SimRevert("ZeroHash")
                if int(status) == 2:
                    raise SimRevert("InvalidInitialStatus")
                if deal_id in self.decisions:
                    raise SimRevert("DecisionAlreadyRecorded")
                self.clock += 1
                self.decision_count += 1
                self.decisions[deal_id] = {
                    "dealId": deal_id,
                    "recordHash": bytes(record_hash),
                    "status": int(status),
                    "requiredApprover": int(req_app),
                    "policyVersion": bytes(pol_ver),
                    "uri": uri,
                    "recordedAt": self.clock,
                    "decidedAt": 0,
                    "approver": "0x" + "00" * 20,
                    "approverRole": 0,
                    "approvalHash": bytes(32),
                    "hasApproval": False,
                }
                return fn_name, args
            if fn_name == "recordApproval":
                deal_id, approver, role_u8, approved, app_hash = args
                self._only_role("DecisionLog", "APPROVER_ROLE", sender)
                deal_id = bytes(deal_id)
                dec = self.decisions.get(deal_id)
                if dec is None:
                    raise SimRevert("DecisionNotFound")
                if dec["status"] != 1:
                    raise SimRevert("NotPendingApproval")
                if int(role_u8) < dec["requiredApprover"]:
                    raise SimRevert("ApproverRoleTooLow")
                dec["status"] = 2 if approved else 3
                dec["decidedAt"] = self.clock
                dec["approver"] = Web3.to_checksum_address(approver)
                dec["approverRole"] = int(role_u8)
                dec["approvalHash"] = bytes(app_hash)
                dec["hasApproval"] = True
                return fn_name, args

        if contract_name == "DealEscrow":
            if fn_name == "createDeal":
                self._only_role("DealEscrow", "DEAL_MANAGER_ROLE", sender)
                deal_id_raw, payer, total_amount, ms_bps, benes, split_bps = args
                deal_id = bytes(deal_id_raw)
                total_amount = int(total_amount)
                ms_bps = [int(x) for x in ms_bps]
                split_bps = [int(x) for x in split_bps]
                benes = [Web3.to_checksum_address(b) for b in benes]
                if deal_id == bytes(32):
                    raise SimRevert("ZeroHash")
                if self._is_zero_addr(payer):
                    raise SimRevert("ZeroAddress")
                if total_amount == 0:
                    raise SimRevert("ZeroAmount")
                if not self.is_approved(deal_id):
                    raise SimRevert(f"DecisionNotApproved({deal_id.hex()})")
                if deal_id in self.deals:
                    raise SimRevert(f"DealAlreadyExists({deal_id.hex()})")
                if not (2 <= len(ms_bps) <= 4):
                    raise SimRevert("InvalidMilestoneCount")
                if sum(ms_bps) != 10_000:
                    raise SimRevert("InvalidMilestoneBpsTotal")
                if any(b <= 0 for b in ms_bps):
                    raise SimRevert("ZeroMilestoneBps")

                # Internal RevenueShare.configureSplit call from DealEscrow.
                self._configure_split_from_escrow(deal_id, benes, split_bps)

                self.clock += 1
                self.deal_count += 1
                self.deals[deal_id] = {
                    "dealId": deal_id,
                    "payer": Web3.to_checksum_address(payer),
                    "totalAmount": total_amount,
                    "fundedAmount": 0,
                    "releasedTotal": 0,
                    "milestoneBps": ms_bps,
                    "released": [False] * len(ms_bps),
                    "releasedCount": 0,
                    "funded": False,
                    "disputed": False,
                    "cancelled": False,
                    "createdAt": self.clock,
                }
                return fn_name, args

            if fn_name == "fund":
                (deal_id_raw,) = args
                deal_id = bytes(deal_id_raw)
                deal = self.deals.get(deal_id)
                if deal is None:
                    raise SimRevert("DealNotFound")
                if deal["cancelled"]:
                    raise SimRevert("AlreadyCancelled")
                if deal["funded"]:
                    raise SimRevert("AlreadyFunded")
                if sender.lower() != deal["payer"].lower():
                    raise SimRevert("OnlyPayer")

                payer_lower = deal["payer"].lower()
                escrow_lower = self.name_to_lower["DealEscrow"]
                amount = deal["totalAmount"]
                if self.allowances[(payer_lower, escrow_lower)] < amount:
                    raise SimRevert("ERC20InsufficientAllowance")
                if self.usdc_balances[payer_lower] < amount:
                    raise SimRevert("ERC20InsufficientBalance")

                self.allowances[(payer_lower, escrow_lower)] -= amount
                self.usdc_balances[payer_lower] -= amount
                self.usdc_balances[escrow_lower] += amount
                deal["funded"] = True
                deal["fundedAmount"] = amount
                return fn_name, args

            if fn_name == "confirmMilestone":
                deal_id_raw, index_raw = args
                deal_id = bytes(deal_id_raw)
                index = int(index_raw)
                self._only_role("DealEscrow", "CONFIRMER_ROLE", sender)
                deal = self.deals.get(deal_id)
                if deal is None:
                    raise SimRevert("DealNotFound")
                if deal["cancelled"]:
                    raise SimRevert("AlreadyCancelled")
                if not deal["funded"]:
                    raise SimRevert("NotFunded")
                if deal["disputed"]:
                    raise SimRevert("DisputeActive")
                if index >= len(deal["milestoneBps"]):
                    raise SimRevert("InvalidMilestoneIndex")
                if deal["released"][index]:
                    raise SimRevert("MilestoneAlreadyReleased")
                if index != deal["releasedCount"]:
                    raise SimRevert("MilestoneOutOfOrder")

                ms_bps = deal["milestoneBps"]
                if index == len(ms_bps) - 1:
                    amount = deal["totalAmount"] - deal["releasedTotal"]
                else:
                    amount = (deal["totalAmount"] * ms_bps[index]) // 10_000

                deal["released"][index] = True
                deal["releasedCount"] += 1
                deal["releasedTotal"] += amount

                # DealEscrow transfers `amount` to RevenueShare and calls deposit().
                escrow_lower = self.name_to_lower["DealEscrow"]
                rs_lower = self.name_to_lower["RevenueShare"]
                self.usdc_balances[escrow_lower] -= amount
                self.usdc_balances[rs_lower] += amount
                self._deposit_from_escrow(deal_id, amount)
                return fn_name, args

        if contract_name == "RevenueShare" and fn_name == "withdraw":
            sender_lower = sender.lower()
            amount = self.withdrawable[sender_lower]
            if amount == 0:
                raise SimRevert("NothingToWithdraw")
            self.withdrawable[sender_lower] = 0
            for key in list(self.withdrawable_deal):
                if key[1] == sender_lower:
                    self.withdrawable_deal[key] = 0
            rs_lower = self.name_to_lower["RevenueShare"]
            self.usdc_balances[rs_lower] -= amount
            self.usdc_balances[sender_lower] += amount
            return fn_name, args

        raise SimRevert(f"UnsupportedWrite({contract_name}.{fn_name})")

    def _configure_split_from_escrow(
        self, deal_id: bytes, benes: list[str], split_bps: list[int]
    ) -> None:
        # RevenueShare.configureSplit requires ESCROW_ROLE for msg.sender == DealEscrow.
        self._only_role(
            "RevenueShare", "ESCROW_ROLE", self.addresses["DealEscrow"]
        )
        if not (1 <= len(benes) <= 5):
            raise SimRevert("InvalidBeneficiaryCount")
        if len(benes) != len(split_bps):
            raise SimRevert("LengthMismatch")
        if sum(split_bps) != 10_000:
            raise SimRevert("InvalidBpsTotal")
        if any(self._is_zero_addr(b) for b in benes):
            raise SimRevert("ZeroAddress")
        if deal_id in self.splits:
            raise SimRevert("SplitAlreadyConfigured")
        self.splits[deal_id] = (benes, split_bps)

    def _deposit_from_escrow(self, deal_id: bytes, amount: int) -> None:
        self._only_role(
            "RevenueShare", "ESCROW_ROLE", self.addresses["DealEscrow"]
        )
        if amount == 0:
            raise SimRevert("ZeroAmount")
        if deal_id not in self.splits:
            raise SimRevert("SplitNotFound")
        benes, bps = self.splits[deal_id]
        allocated = 0
        for bene, share_bps in zip(benes, bps):
            share = (amount * int(share_bps)) // 10_000
            if share > 0:
                self.withdrawable[bene.lower()] += share
                self.withdrawable_deal[(deal_id, bene.lower())] += share
            allocated += share
        remainder = amount - allocated
        if remainder > 0:
            first = benes[0].lower()
            self.withdrawable[first] += remainder
            self.withdrawable_deal[(deal_id, first)] += remainder


class FakeEscrowProvider(BaseProvider):
    """JSON-RPC provider driving ``SimulatedEscrowState`` in memory."""

    def __init__(self, deployer_address: str, chain_id: int = SEPOLIA_CHAIN_ID):
        super().__init__()
        self.state = SimulatedEscrowState(deployer_address)
        self._chain_id = chain_id
        self.nonces: dict[str, int] = defaultdict(int)
        self.receipts: dict[str, dict[str, Any]] = {}
        self.sent_txs: list[dict[str, Any]] = []
        self.next_receipt_status: int | None = None
        self.fail_send_with: Exception | None = None
        self.fail_estimate_with: Exception | None = None

    def is_connected(self) -> bool:
        return True

    def _tx_status(self) -> int:
        if self.next_receipt_status is not None:
            status = self.next_receipt_status
            self.next_receipt_status = None
            return status
        return 1

    def make_request(self, method: str, params: list[Any]) -> dict[str, Any]:
        result: Any = None
        error: dict[str, Any] | None = None

        try:
            if method == "eth_chainId":
                result = hex(self._chain_id)
            elif method == "eth_maxPriorityFeePerGas":
                result = hex(10**9)
            elif method == "eth_feeHistory":
                result = {
                    "baseFeePerGas": [hex(10**9), hex(10**9)],
                    "gasUsedRatio": [0.5],
                    "reward": [["0x1"]],
                    "oldestBlock": "0x1",
                }
            elif method == "eth_getTransactionCount":
                addr_lower = params[0].lower()
                result = hex(self.nonces[addr_lower])
            elif method == "eth_estimateGas":
                if self.fail_estimate_with is not None:
                    raise self.fail_estimate_with
                tx_req = params[0]
                to_addr = Web3.to_checksum_address(tx_req["to"])
                from_addr = Web3.to_checksum_address(tx_req.get("from", "0x" + "00" * 20))
                data = tx_req.get("data", b"")
                raw_data = (
                    bytes(data)
                    if isinstance(data, (bytes, bytearray))
                    else bytes.fromhex(str(data).removeprefix("0x"))
                )
                contract_name = self.state.addr_lower_to_name.get(to_addr.lower())
                if contract_name is None:
                    raise SimRevert("CallToNonContract")
                # Validate on an isolated snapshot so state is unchanged.
                snapshot = self._snapshot()
                try:
                    self.state.execute_write(contract_name, from_addr, raw_data)
                finally:
                    self._restore(snapshot)
                result = hex(200_000)
            elif method == "eth_call":
                tx_req = params[0]
                to_addr = Web3.to_checksum_address(tx_req["to"])
                data = tx_req.get("data", b"")
                raw_data = (
                    bytes(data)
                    if isinstance(data, (bytes, bytearray))
                    else bytes.fromhex(str(data).removeprefix("0x"))
                )
                contract_name = self.state.addr_lower_to_name.get(to_addr.lower())
                if contract_name is None:
                    raise SimRevert("CallToNonContract")
                out_types, values = self.state.view_call(contract_name, raw_data[:4], raw_data)
                if not isinstance(values, tuple):
                    values = (values,)
                result = Web3.to_hex(abi_encode(out_types, list(values)))
            elif method == "eth_sendRawTransaction":
                if self.fail_send_with is not None:
                    raise self.fail_send_with
                p = params[0]
                raw = bytes(p) if isinstance(p, (bytes, bytearray)) else bytes.fromhex(str(p)[2:])
                sender = Account.recover_transaction(raw)
                # Decode EIP-1559 payload to find `to` and calldata.
                import rlp

                fields = rlp.decode(raw[1:])
                to_bytes = bytes(fields[5])
                calldata = bytes(fields[7])
                to_addr = Web3.to_checksum_address(to_bytes)
                tx_hash = Web3.to_hex(Web3.keccak(raw))
                tx_hash = tx_hash if tx_hash.startswith("0x") else "0x" + tx_hash
                self.nonces[sender.lower()] += 1

                contract_name = self.state.addr_lower_to_name.get(to_addr.lower())
                label = "transfer"
                args: tuple[Any, ...] = ()
                status = self._tx_status()
                if contract_name is not None:
                    try:
                        label, args = self.state.execute_write(contract_name, sender, calldata)
                    except SimRevert as revert_exc:
                        label = f"reverted:{revert_exc}"
                        status = 0
                self.sent_txs.append(
                    {
                        "hash": tx_hash,
                        "from": sender,
                        "to": to_addr,
                        "contract": contract_name,
                        "function": label,
                        "args": args,
                        "calldata": calldata,
                        "raw": raw,
                    }
                )
                self.receipts[tx_hash.lower()] = {
                    "transactionHash": tx_hash,
                    "transactionIndex": "0x0",
                    "blockNumber": "0x1",
                    "blockHash": "0x" + "00" * 32,
                    "from": sender.lower(),
                    "to": to_addr.lower(),
                    "gasUsed": "0x100",
                    "cumulativeGasUsed": "0x100",
                    "effectiveGasPrice": hex(10**9),
                    "contractAddress": None,
                    "logs": [],
                    "logsBloom": "0x" + "00" * 256,
                    "status": hex(status),
                    "type": "0x2",
                }
                result = tx_hash
            elif method == "eth_getTransactionReceipt":
                p = params[0]
                tx_hash_hex = (
                    p if isinstance(p, str) else Web3.to_hex(bytes(p))
                ).lower()
                result = self.receipts.get(tx_hash_hex)
                if result is None:
                    result = {
                        "transactionHash": tx_hash_hex,
                        "transactionIndex": "0x0",
                        "blockNumber": "0x1",
                        "blockHash": "0x" + "00" * 32,
                        "from": self.state.deployer.lower(),
                        "to": self.state.addresses["DealEscrow"].lower(),
                        "gasUsed": "0x100",
                        "cumulativeGasUsed": "0x100",
                        "effectiveGasPrice": hex(10**9),
                        "contractAddress": None,
                        "logs": [],
                        "logsBloom": "0x" + "00" * 256,
                        "status": "0x1",
                        "type": "0x2",
                    }
            elif method == "eth_getLogs":
                result = []
            elif method == "eth_getBlockByNumber":
                result = {
                    "number": "0x1",
                    "hash": "0x" + "00" * 32,
                    "parentHash": "0x" + "00" * 32,
                    "timestamp": "0x1",
                    "baseFeePerGas": hex(10**9),
                    "gasLimit": "0x1000000",
                    "gasUsed": "0x0",
                    "size": "0x0",
                    "transactions": [],
                }
            else:
                raise AssertionError(f"Unexpected RPC method in fake chain: {method}")
        except SimRevert as revert_exc:
            error = {
                "code": 3,
                "message": f"execution reverted: {revert_exc}",
                "data": "0x",
            }
            result = None
        except Exception as exc:
            # Surface unexpected transport/provider failures as JSON-RPC errors
            # (so web3 raises its normal provider exception type).
            error = {"code": -32000, "message": str(exc), "data": "0x"}
            result = None

        if error is not None:
            return {"jsonrpc": "2.0", "id": 1, "error": error}
        return {"jsonrpc": "2.0", "id": 1, "result": result}

    def _snapshot(self) -> dict[str, Any]:
        import copy

        s = self.state
        return {
            "usdc_balances": copy.deepcopy(dict(s.usdc_balances)),
            "allowances": copy.deepcopy(dict(s.allowances)),
            "roles": set(s.roles),
            "decisions": copy.deepcopy(s.decisions),
            "deals": copy.deepcopy(s.deals),
            "splits": copy.deepcopy(s.splits),
            "withdrawable": copy.deepcopy(dict(s.withdrawable)),
            "withdrawable_deal": copy.deepcopy(dict(s.withdrawable_deal)),
            "deal_count": s.deal_count,
            "decision_count": s.decision_count,
            "clock": s.clock,
        }

    def _restore(self, snap: dict[str, Any]) -> None:
        s = self.state
        s.usdc_balances = defaultdict(int, snap["usdc_balances"])
        s.allowances = defaultdict(int, snap["allowances"])
        s.roles = snap["roles"]
        s.decisions = snap["decisions"]
        s.deals = snap["deals"]
        s.splits = snap["splits"]
        s.withdrawable = defaultdict(int, snap["withdrawable"])
        s.withdrawable_deal = defaultdict(int, snap["withdrawable_deal"])
        s.deal_count = snap["deal_count"]
        s.decision_count = snap["decision_count"]
        s.clock = snap["clock"]
