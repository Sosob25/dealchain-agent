"""Sepolia chain client anchoring DealChain decisions on ``DecisionLog`` via web3.py.

Configuration and on-chain target:
- ``SEPOLIA_RPC_URL`` and ``AGENT_PRIVATE_KEY`` are loaded from ``.env`` (or the
  process environment / explicit arguments).
- Contract address is read from ``chain/deployments/sepolia.json`` (``DecisionLog``).
- Contract ABI is read from the Hardhat artifact
  ``chain/artifacts/contracts/DecisionLog.sol/DecisionLog.json``.

Matches ``DecisionLog.recordDecision(bytes32 dealId, bytes32 recordHash,
Status status, uint8 requiredApprover, bytes32 policyVersion, string uri)`` where
``Status`` is ``AutoApproved=0, PendingApproval=1, Approved=2, Rejected=3``, and
``DecisionLog.recordApproval(bytes32 dealId, address approver, uint8 approverRole,
bool approved, bytes32 approvalHash)`` for human approvals/rejections.

Transactions are signed locally and only raw signed transactions are sent to the
RPC endpoint. The private key is never logged, printed or included in errors.
Synthetic testnet prototype only — not production ready.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from dotenv import load_dotenv
from eth_account import Account
from pydantic import BaseModel
from web3 import Web3

from agent.audit import canonical_json
from agent.policy import APPROVER_RANK

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = ROOT / ".env"
DEFAULT_ADDRESSES_PATH = ROOT / "chain" / "deployments" / "sepolia.json"
DEFAULT_ARTIFACT_PATH = (
    ROOT / "chain" / "artifacts" / "contracts" / "DecisionLog.sol" / "DecisionLog.json"
)

SEPOLIA_CHAIN_ID = 11155111
SEPOLIA_EXPLORER_TX_BASE = "https://sepolia.etherscan.io/tx"
SEPOLIA_EXPLORER_ADDRESS_BASE = "https://sepolia.etherscan.io/address"

# Order of fields in `struct Decision` in DecisionLog.sol (getDecision return).
DECISION_STRUCT_FIELDS = (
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
DECISION_NOT_FOUND_SELECTOR = Web3.keccak(text="DecisionNotFound(bytes32)")[:4].hex()

# Mirrors `enum Status { AutoApproved, PendingApproval, Approved, Rejected }`
# in chain/contracts/DecisionLog.sol, plus Python policy status labels.
STATUS_TO_UINT8: dict[str, int] = {
    "auto_approved": 0,
    "autoapproved": 0,
    "needs_approval": 1,
    "pending_approval": 1,
    "pendingapproval": 1,
    "pending": 1,
    "approved": 2,
    "rejected": 3,
}
STATUS_NAMES = ("AutoApproved", "PendingApproval", "Approved", "Rejected")

# Contract comment: `none < compliance < regional_head < vp`.
APPROVER_TO_UINT8: dict[str, int] = {**APPROVER_RANK, "auto": 0}


class ChainClientConfigError(ValueError):
    """Raised when RPC/key/deployment configuration is missing or invalid."""


class ChainTransactionError(RuntimeError):
    """Raised when the on-chain transaction fails or reverts."""


def _with_0x(tx_hash: str | bytes) -> str:
    text = tx_hash if isinstance(tx_hash, str) else Web3.to_hex(tx_hash)
    return text if text.startswith("0x") else "0x" + text


def explorer_tx_url(tx_hash: str) -> str:
    """Return the Sepolia Etherscan URL for ``tx_hash`` (always 0x-prefixed)."""
    return f"{SEPOLIA_EXPLORER_TX_BASE}/{_with_0x(tx_hash)}"


def explorer_address_url(address: str) -> str:
    """Return the Sepolia Etherscan page URL for a contract or wallet address."""
    return f"{SEPOLIA_EXPLORER_ADDRESS_BASE}/{address}"


def load_decision_log_address(
    addresses_path: str | Path | None = None,
) -> str | None:
    """Read ``DecisionLog`` address from ``chain/deployments/sepolia.json`` (no RPC)."""
    path = Path(addresses_path) if addresses_path is not None else DEFAULT_ADDRESSES_PATH
    try:
        deployments = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    address = deployments.get("DecisionLog") if isinstance(deployments, dict) else None
    return str(address) if address else None


def _normalise_hex_key(private_key: str) -> bytes:
    raw = private_key.strip()
    if raw.startswith(("0x", "0X")):
        raw = raw[2:]
    if len(raw) != 64 or any(c not in "0123456789abcdefABCDEF" for c in raw):
        raise ChainClientConfigError(
            "AGENT_PRIVATE_KEY must be a 32-byte hex string (64 hex characters)."
        )
    return bytes.fromhex(raw)


def to_bytes32(value: bytes | str) -> bytes:
    """Convert a 32-byte hex string/bytes to bytes32, or keccak-hash a text label."""
    if isinstance(value, (bytes, bytearray)):
        b = bytes(value)
        if len(b) == 32:
            return b
        return Web3.keccak(b)
    if not isinstance(value, str):
        raise ChainClientConfigError(f"Expected bytes or str for bytes32, got {type(value).__name__}")
    text = value.strip()
    hex_part = text[2:] if text.startswith(("0x", "0X")) else text
    if len(hex_part) == 64 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
        return bytes.fromhex(hex_part)
    return Web3.keccak(text=text)


def keccak_decision_hash(decision: Mapping[str, Any]) -> bytes:
    """Hash a decision payload with keccak256 over canonical JSON into bytes32."""
    return Web3.keccak(text=canonical_json(dict(decision)))


def make_deal_id(label: str) -> str:
    """Derive a deterministic 0x-prefixed bytes32 dealId from a string label."""
    return Web3.to_hex(Web3.keccak(text=label))


def status_to_uint8(status: int | str) -> int:
    """Map Python policy status or Solidity enum name/value to uint8 Status."""
    if isinstance(status, int):
        value = status
    elif isinstance(status, str):
        key = status.strip().replace(" ", "").lower()
        if key not in STATUS_TO_UINT8:
            raise ChainClientConfigError(f"Unsupported decision status: {status!r}")
        value = STATUS_TO_UINT8[key]
    else:
        raise ChainClientConfigError("status must be int or str")

    if value not in (0, 1, 2, 3):
        raise ChainClientConfigError(f"status must be in 0..3, got {value}")
    if value == 2:
        # DecisionLog.sol rejects Approved in recordDecision (only via recordApproval).
        raise ChainClientConfigError(
            "Status Approved (2) cannot be recorded via recordDecision; "
            "use AutoApproved (0), PendingApproval (1) or Rejected (3)."
        )
    return value


def approver_to_uint8(required_approver: int | str) -> int:
    """Map approver tier name or integer (0..3) to uint8 requiredApprover."""
    if isinstance(required_approver, int):
        value = required_approver
    elif isinstance(required_approver, str):
        key = required_approver.strip().lower()
        if key not in APPROVER_TO_UINT8:
            raise ChainClientConfigError(f"Unsupported required_approver: {required_approver!r}")
        value = APPROVER_TO_UINT8[key]
    else:
        raise ChainClientConfigError("required_approver must be int or str")
    if not 0 <= value <= 3:
        raise ChainClientConfigError(f"required_approver must be in 0..3, got {value}")
    return value


def _as_dict(record: Any) -> dict[str, Any]:
    if isinstance(record, BaseModel):
        return record.model_dump(mode="json")
    if isinstance(record, Mapping):
        return dict(record)
    raise ChainClientConfigError("decision must be a mapping or Pydantic model")


def _lookup_field(decision: Mapping[str, Any], field: str) -> Any:
    if decision.get(field) is not None:
        return decision[field]
    nested = decision.get("policy_decision")
    if isinstance(nested, Mapping) and nested.get(field) is not None:
        return nested[field]
    return None


class DecisionLogClient:
    """Client for calling ``DecisionLog.recordDecision`` on Sepolia."""

    def __init__(
        self,
        rpc_url: str | None = None,
        private_key: str | None = None,
        addresses_path: str | Path | None = None,
        artifact_path: str | Path | None = None,
        *,
        w3: Web3 | None = None,
        timeout: float = 180.0,
        require_signer: bool = True,
    ) -> None:
        load_dotenv(DEFAULT_ENV_PATH, override=False)

        self.rpc_url = (rpc_url or os.getenv("SEPOLIA_RPC_URL", "")).strip()
        if not self.rpc_url:
            raise ChainClientConfigError("SEPOLIA_RPC_URL is not set (expected in .env).")

        key_text = (private_key or os.getenv("AGENT_PRIVATE_KEY", "")).strip()
        if not key_text:
            if require_signer:
                raise ChainClientConfigError(
                    "AGENT_PRIVATE_KEY is not set (expected in .env). Use the private key of "
                    "the registered active agent signer that holds RECORDER_ROLE on DecisionLog."
                )
            self.account = None
        else:
            key_bytes = _normalise_hex_key(key_text)
            self.account = Account.from_key(key_bytes)
            del key_bytes
        del key_text

        addr_file = Path(addresses_path) if addresses_path is not None else DEFAULT_ADDRESSES_PATH
        try:
            deployments = json.loads(addr_file.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ChainClientConfigError(
                f"Deployment file not found: {addr_file}. Deploy to Sepolia and export addresses first."
            ) from exc
        self.decision_log_address = deployments.get("DecisionLog")
        if not self.decision_log_address:
            raise ChainClientConfigError(f"'DecisionLog' address missing in {addr_file}")

        self.chain_id = int(deployments.get("chainId", SEPOLIA_CHAIN_ID))

        art_file = Path(artifact_path) if artifact_path is not None else DEFAULT_ARTIFACT_PATH
        try:
            artifact = json.loads(art_file.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ChainClientConfigError(
                f"Hardhat artifact not found: {art_file}. Run `npx hardhat compile` in chain/."
            ) from exc
        abi = artifact["abi"] if isinstance(artifact, dict) else artifact

        self.w3 = w3 if w3 is not None else Web3(Web3.HTTPProvider(self.rpc_url))
        actual_chain_id = self.w3.eth.chain_id
        if actual_chain_id != self.chain_id:
            raise ChainClientConfigError(
                f"Connected RPC chain id {actual_chain_id} != expected chain id {self.chain_id} "
                f"from {addr_file}."
            )

        self.timeout = timeout
        self.contract = self.w3.eth.contract(
            address=Web3.to_checksum_address(self.decision_log_address), abi=abi
        )

    def record_decision(
        self,
        decision: Mapping[str, Any] | BaseModel,
        *,
        status: int | str | None = None,
        required_approver: int | str | None = None,
        uri: str = "",
        deal_id: bytes | str | None = None,
        policy_version: bytes | str | None = None,
    ) -> str:
        """Record one decision on DecisionLog and return its `0x` transaction hash.

        ``decision`` is hashed with keccak256 (canonical JSON) into ``recordHash``.
        ``status`` / ``required_approver`` / ``policy_version`` default to values
        found on the decision (or its ``policy_decision`` sub-dict).
        """
        if self.account is None:
            raise ChainClientConfigError("AGENT_PRIVATE_KEY is required to send transactions.")
        payload = _as_dict(decision)

        resolved_status = status if status is not None else _lookup_field(payload, "status")
        if resolved_status is None:
            raise ChainClientConfigError("status is required (AutoApproved, PendingApproval or Rejected)")
        status_u8 = status_to_uint8(resolved_status)

        resolved_approver = (
            required_approver
            if required_approver is not None
            else (_lookup_field(payload, "required_approver") or "none")
        )
        approver_u8 = approver_to_uint8(resolved_approver)

        resolved_policy = (
            policy_version if policy_version is not None else _lookup_field(payload, "policy_version")
        )
        if resolved_policy is None or (isinstance(resolved_policy, str) and not resolved_policy.strip()):
            raise ChainClientConfigError("policy_version is required for bytes32 policyVersion")
        policy_version_bytes = to_bytes32(resolved_policy)

        record_hash_bytes = keccak_decision_hash(payload)
        deal_id_bytes = (
            to_bytes32(deal_id)
            if deal_id is not None
            else Web3.keccak(b"dealchain:dealId:" + record_hash_bytes)
        )

        # Exact DecisionLog.recordDecision(bytes32,bytes32,Status,uint8,bytes32,string) call.
        tx = self.contract.functions.recordDecision(
            deal_id_bytes,
            record_hash_bytes,
            status_u8,
            approver_u8,
            policy_version_bytes,
            uri,
        ).build_transaction(
            {
                "from": self.account.address,
                "nonce": self.w3.eth.get_transaction_count(self.account.address, "pending"),
                "chainId": self.chain_id,
            }
        )

        try:
            signed = self.account.sign_transaction(tx)
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        except Exception as exc:
            # Local signing means key material is never part of RPC payloads.
            raise ChainTransactionError(
                f"Failed to submit recordDecision transaction ({type(exc).__name__})."
            ) from exc

        tx_hash_hex = _with_0x(tx_hash)
        print(f"Transaction hash: {tx_hash_hex}", flush=True)
        print(f"Sepolia Etherscan: {explorer_tx_url(tx_hash_hex)}", flush=True)

        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=self.timeout)
        if int(receipt.get("status", 0)) != 1:
            raise ChainTransactionError(
                f"DecisionLog.recordDecision reverted on-chain (tx={tx_hash_hex}). "
                "Ensure the signer is an active AgentRegistry signer with RECORDER_ROLE "
                "and this dealId was not recorded before."
            )
        return tx_hash_hex

    def record_approval(
        self,
        deal_id: bytes | str,
        *,
        approver: str | None = None,
        approver_role: int | str = "none",
        approved: bool = True,
        approval: Mapping[str, Any] | BaseModel | None = None,
        approver_address: str | None = None,
        approval_hash: bytes | str | None = None,
    ) -> str:
        """Call ``DecisionLog.recordApproval`` and return the `0x` transaction hash.

        Contract signature:
        ``recordApproval(bytes32 dealId, address approver, uint8 approverRole,
        bool approved, bytes32 approvalHash)`` (``onlyRole(APPROVER_ROLE)``).

        ``deal_id`` must match the ``dealId`` used in ``recordDecision`` for the
        ``PendingApproval`` decision. If ``approver`` (or ``approver_address``) is
        not a non-zero Ethereum address (e.g. a human name like ``"carol"``), the
        signer address is used as the on-chain ``approver`` while the human
        approver identity is committed inside ``approvalHash``.
        """
        if self.account is None:
            raise ChainClientConfigError("AGENT_PRIVATE_KEY is required to send transactions.")
        deal_id_bytes = to_bytes32(deal_id)
        if deal_id_bytes == b"\x00" * 32:
            raise ChainClientConfigError("deal_id must be non-zero bytes32.")

        approver_u8 = approver_to_uint8(approver_role)
        approved_bool = bool(approved)

        candidate = approver_address or approver
        approver_addr = None
        if candidate and Web3.is_address(candidate):
            checksummed = Web3.to_checksum_address(candidate)
            if int(checksummed, 16) != 0:
                approver_addr = checksummed
        if approver_addr is None:
            approver_addr = self.account.address

        if approval_hash is not None:
            approval_hash_bytes = to_bytes32(approval_hash)
        else:
            approval_payload = (
                _as_dict(approval)
                if approval is not None
                else {"approver": approver, "approver_role": approver_role}
            )
            approval_hash_bytes = Web3.keccak(
                text=canonical_json(
                    {
                        **approval_payload,
                        "deal_id": Web3.to_hex(deal_id_bytes),
                        "approved": approved_bool,
                        "approver_label": approver,
                    }
                )
            )
        if approval_hash_bytes == b"\x00" * 32:
            raise ChainClientConfigError("approval_hash must be non-zero bytes32.")

        # Exact DecisionLog.recordApproval(bytes32,address,uint8,bool,bytes32) call.
        tx = self.contract.functions.recordApproval(
            deal_id_bytes,
            approver_addr,
            approver_u8,
            approved_bool,
            approval_hash_bytes,
        ).build_transaction(
            {
                "from": self.account.address,
                "nonce": self.w3.eth.get_transaction_count(self.account.address, "pending"),
                "chainId": self.chain_id,
            }
        )

        try:
            signed = self.account.sign_transaction(tx)
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        except Exception as exc:
            raise ChainTransactionError(
                f"Failed to submit recordApproval transaction ({type(exc).__name__})."
            ) from exc

        tx_hash_hex = _with_0x(tx_hash)
        print(f"Transaction hash: {tx_hash_hex}", flush=True)
        print(f"Sepolia Etherscan: {explorer_tx_url(tx_hash_hex)}", flush=True)

        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=self.timeout)
        if int(receipt.get("status", 0)) != 1:
            raise ChainTransactionError(
                f"DecisionLog.recordApproval reverted on-chain (tx={tx_hash_hex}). "
                "Ensure the signer holds APPROVER_ROLE on DecisionLog, dealId is in "
                "PendingApproval status, and approverRole >= requiredApprover."
            )
        return tx_hash_hex

    def get_decision(self, deal_id: bytes | str) -> dict[str, Any] | None:
        """Read a decision via ``DecisionLog.getDecision(bytes32)`` (read-only).

        Returns ``None`` when the ``dealId`` has not been recorded (reverts with
        ``DecisionNotFound`` or has ``recordedAt == 0``). Returns a dict with the
        struct fields plus ``status_label`` and best-effort ``recorder`` (the
        sender of the transaction that emitted ``DecisionRecorded``, since
        ``recorder`` is not stored in the on-chain struct).
        """
        deal_id_bytes = to_bytes32(deal_id)
        try:
            raw = self.contract.functions.getDecision(deal_id_bytes).call()
        except Exception as exc:
            exc_text = f"{exc} {getattr(exc, 'message', '')} {getattr(exc, 'data', '')}".lower()
            if (
                exc.__class__.__name__ == "ContractLogicError"
                or "decisionnotfound" in exc_text
                or DECISION_NOT_FOUND_SELECTOR.lower() in exc_text
            ):
                return None
            raise ChainTransactionError(
                f"Failed to read DecisionLog.getDecision ({type(exc).__name__})."
            ) from exc

        if isinstance(raw, Mapping):
            data = {k: raw[k] for k in DECISION_STRUCT_FIELDS if k in raw}
        else:
            values = list(raw)
            data = {
                key: values[idx]
                for idx, key in enumerate(DECISION_STRUCT_FIELDS)
                if idx < len(values)
            }

        recorded_at = int(data.get("recordedAt") or 0)
        if recorded_at == 0:
            return None

        result: dict[str, Any] = dict(data)
        for key in ("dealId", "recordHash", "policyVersion", "approvalHash"):
            if isinstance(result.get(key), (bytes, bytearray)):
                result[key] = Web3.to_hex(bytes(result[key]))
        status_int = int(result.get("status") or 0)
        result["status"] = status_int
        result["status_label"] = (
            STATUS_NAMES[status_int] if status_int in (0, 1, 2, 3) else str(status_int)
        )
        result["recordedAt"] = recorded_at
        result["recorder"] = self._lookup_recorder(deal_id_bytes)
        return result

    def _lookup_recorder(self, deal_id_bytes: bytes) -> str | None:
        """Best-effort sender lookup from the DecisionRecorded event (never raises)."""
        try:
            logs = self.contract.events.DecisionRecorded().get_logs(
                fromBlock=0,
                toBlock="latest",
                argument_filters={"dealId": deal_id_bytes},
            )
            if not logs:
                return None
            tx_hash = logs[-1]["transactionHash"]
            tx = self.w3.eth.get_transaction(tx_hash)
            sender = (
                tx.get("from")
                if isinstance(tx, Mapping)
                else getattr(tx, "from", None)
            )
            return Web3.to_checksum_address(sender) if sender else None
        except Exception:
            return None


def record_decision_on_chain(
    decision: Mapping[str, Any] | BaseModel,
    **kwargs: Any,
) -> str:
    """Record a decision using environment/``.env`` config and return its tx hash."""
    client_keys = {"rpc_url", "private_key", "addresses_path", "artifact_path", "w3", "timeout"}
    client_kwargs = {k: kwargs.pop(k) for k in list(kwargs) if k in client_keys}
    client = DecisionLogClient(**client_kwargs)
    return client.record_decision(decision, **kwargs)


def record_decision(
    decision: Mapping[str, Any] | BaseModel,
    **kwargs: Any,
) -> str:
    """Module-level entry point: record a deal decision on DecisionLog.

    Returns the `0x`-prefixed transaction hash. Uses ``SEPOLIA_RPC_URL`` and
    ``AGENT_PRIVATE_KEY`` from environment / ``.env`` unless passed explicitly.
    """
    return record_decision_on_chain(decision, **kwargs)


def record_approval(
    deal_id: bytes | str,
    **kwargs: Any,
) -> str:
    """Module-level entry point: resolve a PendingApproval via recordApproval.

    Calls ``DecisionLog.recordApproval`` and returns its `0x` transaction hash.
    """
    client_keys = {"rpc_url", "private_key", "addresses_path", "artifact_path", "w3", "timeout"}
    client_kwargs = {k: kwargs.pop(k) for k in list(kwargs) if k in client_keys}
    client = DecisionLogClient(**client_kwargs)
    return client.record_approval(deal_id, **kwargs)


def get_decision(
    deal_id: bytes | str,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """Module-level read-only entry point: fetch a decision from ``DecisionLog``.

    Only ``SEPOLIA_RPC_URL`` is required (``AGENT_PRIVATE_KEY`` is optional for
    reads unless supplied explicitly). Returns ``None`` if not recorded.
    """
    client_keys = {
        "rpc_url",
        "private_key",
        "addresses_path",
        "artifact_path",
        "w3",
        "timeout",
        "require_signer",
    }
    client_kwargs = {k: kwargs.pop(k) for k in list(kwargs) if k in client_keys}
    client_kwargs.setdefault("require_signer", False)
    client = DecisionLogClient(**client_kwargs)
    return client.get_decision(deal_id)
