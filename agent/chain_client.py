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
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

from dotenv import load_dotenv
from eth_account import Account
from pydantic import BaseModel
from web3 import Web3

from agent.audit import canonical_json
from agent.models import DealIntent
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


# ---------------------------------------------------------------------------
# EscrowClient: MockUSDC + DealEscrow + RevenueShare on Sepolia
# ---------------------------------------------------------------------------

DEFAULT_ARTIFACTS_DIR = ROOT / "chain" / "artifacts" / "contracts"

USDC_DECIMALS = 6
BPS_TOTAL = 10_000
MIN_MILESTONES = 2
MAX_MILESTONES = 4

DEAL_MANAGER_ROLE_NAME = "DEAL_MANAGER_ROLE"
CONFIRMER_ROLE_NAME = "CONFIRMER_ROLE"
ESCROW_ROLE_NAME = "ESCROW_ROLE"
DEFAULT_ADMIN_ROLE_HASH = bytes(32)

# Order of fields in `struct Deal` in DealEscrow.sol (getDeal return).
DEAL_STRUCT_FIELDS = (
    "dealId",
    "payer",
    "totalAmount",
    "fundedAmount",
    "releasedTotal",
    "milestoneBps",
    "released",
    "releasedCount",
    "funded",
    "disputed",
    "cancelled",
    "createdAt",
)


def to_usdc_units(amount: int | float | str | Decimal, decimals: int = USDC_DECIMALS) -> int:
    """Convert a human MockUSDC amount (e.g. ``45000`` or ``"1234.5"``) to base units.

    Uses ``Decimal`` so float rounding never produces fractional base units.
    """
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError) as exc:
        raise ChainClientConfigError(f"Invalid USDC amount: {amount!r}") from exc
    units = value * (Decimal(10) ** decimals)
    if units != units.to_integral_value():
        raise ChainClientConfigError(
            f"USDC amount {amount!r} has more than {decimals} decimal places."
        )
    result = int(units)
    if result < 0:
        raise ChainClientConfigError(f"USDC amount must be non-negative, got {amount!r}")
    return result


def format_usdc(units: int, decimals: int = USDC_DECIMALS) -> str:
    """Format integer token base units as an exact decimal USDC string (6 places)."""
    units_int = int(units)
    sign = "-" if units_int < 0 else ""
    whole, frac = divmod(abs(units_int), 10**decimals)
    return f"{sign}{whole}.{frac:0{decimals}d}"


def _require_nonzero_address(value: str | None, label: str) -> str:
    if not value or not isinstance(value, str) or not Web3.is_address(value):
        raise ChainClientConfigError(f"{label} must be a valid Ethereum address, got {value!r}")
    checksum = Web3.to_checksum_address(value)
    if int(checksum, 16) == 0:
        raise ChainClientConfigError(f"{label} must not be the zero address.")
    return checksum


def keccak_role(role_name: str) -> bytes:
    """Return ``keccak256(role_name)`` (bytes32 role identifier)."""
    return Web3.keccak(text=role_name)


def intent_to_escrow_terms(
    intent: DealIntent | Mapping[str, Any],
    partner_address: str,
    company_address: str,
    *,
    total_amount_usdc: int | float | str | Decimal | None = None,
) -> dict[str, Any]:
    """Map ``DealIntent`` milestones and partner share to ``DealEscrow.createDeal`` args.

    - ``total_amount``: ``intent.value_usd`` (unless ``total_amount_usdc`` overrides it)
      in 6-decimal MockUSDC base units.
    - ``milestone_bps``: each ``DealIntent.milestones[i].percent`` * 100 (2-4 items,
      each > 0, summing to 10,000).
    - ``beneficiaries``: ``[partner_address, company_address]`` (partner first so
      ``RevenueShare.deposit`` integer-division dust goes to the partner, matching
      the Hardhat end-to-end test).
    - ``split_bps``: ``[round(partner_share_pct * 100), 10000 - partner_bps]``.

    Raises ``ChainClientConfigError`` for invalid addresses, bps totals or amounts.
    """
    if isinstance(intent, BaseModel):
        data: Mapping[str, Any] = intent.model_dump(mode="json")
    elif isinstance(intent, Mapping):
        nested = intent.get("deal_intent") or intent.get("intent")
        data = nested if isinstance(nested, Mapping) else intent
    else:
        raise ChainClientConfigError("intent must be a DealIntent or mapping.")

    partner_addr = _require_nonzero_address(partner_address, "partner_address")
    company_addr = _require_nonzero_address(company_address, "company_address")

    raw_total = total_amount_usdc if total_amount_usdc is not None else data.get("value_usd")
    if raw_total is None:
        raise ChainClientConfigError("intent.value_usd is required to compute escrow totalAmount.")
    total_amount = to_usdc_units(raw_total)
    if total_amount <= 0:
        raise ChainClientConfigError("Escrow totalAmount must be positive.")

    milestones = data.get("milestones")
    if not isinstance(milestones, (list, tuple)):
        raise ChainClientConfigError("intent.milestones must be a list of milestone objects.")
    if not (MIN_MILESTONES <= len(milestones) <= MAX_MILESTONES):
        raise ChainClientConfigError(
            f"DealEscrow requires {MIN_MILESTONES}-{MAX_MILESTONES} milestones, "
            f"got {len(milestones)}."
        )

    milestone_bps: list[int] = []
    for idx, item in enumerate(milestones):
        pct = item.get("percent") if isinstance(item, Mapping) else getattr(item, "percent", None)
        if pct is None:
            raise ChainClientConfigError(f"Milestone {idx} is missing 'percent'.")
        try:
            bps_dec = Decimal(str(pct)) * Decimal(100)
        except InvalidOperation as exc:
            raise ChainClientConfigError(f"Invalid milestone percent at index {idx}: {pct!r}") from exc
        if bps_dec != bps_dec.to_integral_value():
            raise ChainClientConfigError(
                f"Milestone {idx} percent {pct!r} does not convert to whole basis points."
            )
        bps = int(bps_dec)
        if bps <= 0:
            raise ChainClientConfigError(f"Milestone {idx} bps must be positive, got {bps}.")
        milestone_bps.append(bps)
    if sum(milestone_bps) != BPS_TOTAL:
        raise ChainClientConfigError(
            f"Milestone percentages must sum to 100% (10,000 bps), got sum {sum(milestone_bps)} bps."
        )

    raw_share = data.get("partner_share_pct")
    if raw_share is None:
        raise ChainClientConfigError("intent.partner_share_pct is required for splitBps.")
    try:
        partner_bps_dec = Decimal(str(raw_share)) * Decimal(100)
    except InvalidOperation as exc:
        raise ChainClientConfigError(f"Invalid partner_share_pct: {raw_share!r}") from exc
    if partner_bps_dec != partner_bps_dec.to_integral_value():
        raise ChainClientConfigError(
            f"partner_share_pct {raw_share!r} does not convert to whole basis points."
        )
    partner_bps = int(partner_bps_dec)
    if not (0 <= partner_bps <= BPS_TOTAL):
        raise ChainClientConfigError(f"partner_share_pct out of range: {raw_share!r}")
    company_bps = BPS_TOTAL - partner_bps

    return {
        "total_amount": total_amount,
        "milestone_bps": milestone_bps,
        "beneficiaries": [partner_addr, company_addr],
        "split_bps": [partner_bps, company_bps],
        "partner_share_bps": partner_bps,
        "company_share_bps": company_bps,
    }


class EscrowClient:
    """Client for ``MockUSDC``, ``DealEscrow`` and ``RevenueShare`` on Sepolia.

    - Signs locally with ``private_key`` / ``AGENT_PRIVATE_KEY`` (never logs or
      includes key material in raised error messages).
    - Reads addresses from ``chain/deployments/sepolia.json`` and ABIs from
      ``chain/artifacts/contracts/<Name>.sol/<Name>.json``.
    - Every submitted transaction prints its tx hash and Sepolia Etherscan URL
      and waits for a successful receipt (raises ``ChainTransactionError`` on
      build/send failure, timeout or ``status == 0``).
    - Required roles on the calling wallet (none are auto-granted here):
      ``create_escrow`` needs ``DEAL_MANAGER_ROLE`` on ``DealEscrow``;
      ``release_milestone`` needs ``CONFIRMER_ROLE`` on ``DealEscrow``;
      ``fund_escrow`` needs no role but its signer must equal ``deal.payer``;
      ``MockUSDC.mint`` is a public testnet faucet (no role) and ``approve`` is ERC-20.
    """

    def __init__(
        self,
        rpc_url: str | None = None,
        private_key: str | None = None,
        addresses_path: str | Path | None = None,
        artifacts_dir: str | Path | None = None,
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
                    "AGENT_PRIVATE_KEY is not set (expected in .env). Pass private_key or "
                    "set require_signer=False for read-only calls."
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
        if not isinstance(deployments, dict):
            raise ChainClientConfigError(f"Deployment file {addr_file} must contain a JSON object.")

        required_addresses = ("MockUSDC", "DealEscrow", "RevenueShare", "DecisionLog")
        addresses: dict[str, str] = {}
        for key in required_addresses:
            raw_addr = deployments.get(key)
            if not raw_addr:
                raise ChainClientConfigError(f"{key!r} address missing in {addr_file}")
            addresses[key] = _require_nonzero_address(str(raw_addr), key)
        self.addresses = addresses
        self.mock_usdc_address = addresses["MockUSDC"]
        self.deal_escrow_address = addresses["DealEscrow"]
        self.revenue_share_address = addresses["RevenueShare"]
        self.decision_log_address = addresses["DecisionLog"]

        self.chain_id = int(deployments.get("chainId", SEPOLIA_CHAIN_ID))

        art_dir = Path(artifacts_dir) if artifacts_dir is not None else DEFAULT_ARTIFACTS_DIR

        def _load_abi(name: str) -> list[dict[str, Any]]:
            art_file = art_dir / f"{name}.sol" / f"{name}.json"
            try:
                artifact = json.loads(art_file.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise ChainClientConfigError(
                    f"Hardhat artifact not found: {art_file}. Run `npx hardhat compile` in chain/."
                ) from exc
            return artifact["abi"] if isinstance(artifact, dict) else artifact

        self.w3 = w3 if w3 is not None else Web3(Web3.HTTPProvider(self.rpc_url))
        actual_chain_id = self.w3.eth.chain_id
        if actual_chain_id != self.chain_id:
            raise ChainClientConfigError(
                f"Connected RPC chain id {actual_chain_id} != expected chain id {self.chain_id} "
                f"from {addr_file}."
            )

        self.timeout = timeout
        self.usdc = self.w3.eth.contract(
            address=self.mock_usdc_address, abi=_load_abi("MockUSDC")
        )
        self.escrow = self.w3.eth.contract(
            address=self.deal_escrow_address, abi=_load_abi("DealEscrow")
        )
        self.revenue_share = self.w3.eth.contract(
            address=self.revenue_share_address, abi=_load_abi("RevenueShare")
        )
        self.decision_log = self.w3.eth.contract(
            address=self.decision_log_address, abi=_load_abi("DecisionLog")
        )

    @property
    def signer_address(self) -> str | None:
        """Checksummed address of the default signer (``None`` if read-only)."""
        return self.account.address if self.account is not None else None

    def _secret_candidates(self, extra: tuple[str, ...] = ()) -> tuple[str, ...]:
        candidates: list[str] = [str(s) for s in extra if s]
        if self.account is not None:
            bare = bytes(self.account.key).hex()
            candidates.extend(["0x" + bare, bare])
        for env_name in ("AGENT_PRIVATE_KEY", "PAYER_PRIVATE_KEY"):
            env_val = os.getenv(env_name, "").strip()
            if env_val:
                candidates.append(env_val)
                if env_val.startswith(("0x", "0X")):
                    candidates.append(env_val[2:])
        return tuple(dict.fromkeys(c for c in candidates if c))

    def _redact_secrets(self, text: str, secrets: tuple[str, ...] = ()) -> str:
        redacted = str(text)
        for secret in self._secret_candidates(secrets):
            if len(secret) < 32:
                continue
            redacted = redacted.replace(secret, "<redacted>")
            stripped = secret[2:] if secret.startswith(("0x", "0X")) else secret
            if len(stripped) >= 32:
                redacted = redacted.replace(stripped, "<redacted>")
        return redacted

    def _resolve_sender(self, key_override: str | None, purpose: str):
        """Return ``(LocalAccount, secrets_to_redact)`` for a transaction sender."""
        if key_override and str(key_override).strip():
            raw_key = str(key_override).strip()
            key_bytes = _normalise_hex_key(raw_key)
            acct = Account.from_key(key_bytes)
            del key_bytes
            return acct, (raw_key,)
        if self.account is None:
            raise ChainClientConfigError(
                f"A private key (AGENT_PRIVATE_KEY or explicit key parameter) is required to {purpose}."
            )
        return self.account, ()

    def _send_tx(
        self,
        fn_call: Any,
        *,
        label: str,
        sender: Any = None,
        secrets: tuple[str, ...] = (),
        hint: str = "",
    ) -> str:
        acct = sender if sender is not None else self._resolve_sender(None, label)[0]
        all_secrets = secrets
        try:
            tx = fn_call.build_transaction(
                {
                    "from": acct.address,
                    "nonce": self.w3.eth.get_transaction_count(acct.address, "pending"),
                    "chainId": self.chain_id,
                }
            )
            signed = acct.sign_transaction(tx)
            raw_tx = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
            tx_hash = self.w3.eth.send_raw_transaction(raw_tx)
        except Exception as exc:
            detail = getattr(exc, "message", None) or str(exc)
            detail = self._redact_secrets(str(detail), all_secrets)[:300]
            msg = f"Failed to submit {label} ({type(exc).__name__}): {detail}".strip()
            if hint:
                msg += f" Hint: {hint}"
            raise ChainTransactionError(msg) from None

        tx_hash_hex = _with_0x(tx_hash)
        tx_url = explorer_tx_url(tx_hash_hex)
        print(f"{label} transaction hash: {tx_hash_hex}", flush=True)
        print(f"Sepolia Etherscan ({label}): {tx_url}", flush=True)

        try:
            receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=self.timeout)
        except Exception as exc:
            detail = self._redact_secrets(str(exc), all_secrets)[:200]
            raise ChainTransactionError(
                f"Timed out waiting for {label} receipt (tx={tx_hash_hex}, {tx_url}): "
                f"{type(exc).__name__} {detail}".strip()
            ) from None

        if int(receipt.get("status", 0)) != 1:
            msg = f"{label} reverted on-chain (tx={tx_hash_hex}, {tx_url})."
            if hint:
                msg += f" Hint: {hint}"
            raise ChainTransactionError(self._redact_secrets(msg, all_secrets))
        return tx_hash_hex

    # -- MockUSDC -----------------------------------------------------------

    def mint_usdc(
        self,
        to: str,
        amount_usdc: int | float | str | Decimal,
        *,
        sender_key: str | None = None,
    ) -> str:
        """Mint ``amount_usdc`` (human units, 6 decimals) of MockUSDC to ``to``.

        ``MockUSDC.mint`` is a public testnet faucet (no role); anyone can call it
        and pay gas, minting to ``to``. Returns the transaction hash.
        """
        to_addr = _require_nonzero_address(to, "to")
        units = to_usdc_units(amount_usdc)
        if units == 0:
            raise ChainClientConfigError("MockUSDC.mint amount must be greater than zero.")
        sender, secrets = self._resolve_sender(sender_key, "mint MockUSDC")
        return self._send_tx(
            self.usdc.functions.mint(to_addr, units),
            label="MockUSDC.mint",
            sender=sender,
            secrets=secrets,
            hint="Ensure MockUSDC is not paused.",
        )

    def approve_usdc(
        self,
        spender: str,
        amount_usdc: int | float | str | Decimal,
        *,
        owner_key: str | None = None,
    ) -> str:
        """Approve ``spender`` to pull ``amount_usdc`` MockUSDC from the signer.

        The signer is ``owner_key`` if given, else the client's ``AGENT_PRIVATE_KEY``
        account. Returns the transaction hash.
        """
        spender_addr = _require_nonzero_address(spender, "spender")
        units = to_usdc_units(amount_usdc)
        owner, secrets = self._resolve_sender(owner_key, "approve MockUSDC")
        return self._send_tx(
            self.usdc.functions.approve(spender_addr, units),
            label="MockUSDC.approve",
            sender=owner,
            secrets=secrets,
        )

    def approve_escrow(
        self,
        amount_usdc: int | float | str | Decimal,
        *,
        owner_key: str | None = None,
    ) -> str:
        """Approve ``DealEscrow`` to pull ``amount_usdc`` MockUSDC from the payer."""
        return self.approve_usdc(
            self.deal_escrow_address, amount_usdc, owner_key=owner_key
        )

    # -- DealEscrow ---------------------------------------------------------

    def create_escrow(
        self,
        deal_id: bytes | str,
        intent: DealIntent | Mapping[str, Any],
        *,
        payer: str | None = None,
        partner_address: str,
        company_address: str,
        total_amount_usdc: int | float | str | Decimal | None = None,
    ) -> str:
        """Create an escrow on ``DealEscrow`` from a ``DealIntent``.

        Calls ``createDeal(dealId, payer, totalAmount, milestoneBps,
        beneficiaries, splitBps)``. Requires signer to hold ``DEAL_MANAGER_ROLE``
        on ``DealEscrow`` and ``DecisionLog.isApproved(dealId)`` to be ``True``
        (status ``AutoApproved`` or ``Approved``). Returns the transaction hash.
        """
        deal_id_bytes = to_bytes32(deal_id)
        if deal_id_bytes == b"\x00" * 32:
            raise ChainClientConfigError("deal_id must be non-zero bytes32.")
        if payer is None and self.account is None:
            raise ChainClientConfigError("payer is required when client has no default signer.")
        payer_addr = _require_nonzero_address(
            payer if payer is not None else self.account.address, "payer"
        )
        terms = intent_to_escrow_terms(
            intent,
            partner_address,
            company_address,
            total_amount_usdc=total_amount_usdc,
        )
        return self._send_tx(
            self.escrow.functions.createDeal(
                deal_id_bytes,
                payer_addr,
                terms["total_amount"],
                terms["milestone_bps"],
                terms["beneficiaries"],
                terms["split_bps"],
            ),
            label="DealEscrow.createDeal",
            hint=(
                "Signer needs DEAL_MANAGER_ROLE on DealEscrow (grant via "
                "chain/scripts/grant-escrow-roles.ts) and decisionLog.isApproved(dealId) "
                "must be true (AutoApproved or Approved)."
            ),
        )

    # Convenience alias matching the contract name.
    def create_deal(self, *args: Any, **kwargs: Any) -> str:
        """Alias for ``create_escrow`` (calls ``DealEscrow.createDeal``)."""
        return self.create_escrow(*args, **kwargs)

    def fund_escrow(
        self,
        deal_id: bytes | str,
        *,
        payer_key: str | None = None,
    ) -> str:
        """Call ``DealEscrow.fund(dealId)`` as the deal's payer.

        ``fund`` has no role check, but ``msg.sender`` must equal ``deal.payer``
        and must have approved DealEscrow for ``totalAmount`` MockUSDC. Signs with
        ``payer_key`` if provided, else the client's default key.
        """
        deal_id_bytes = to_bytes32(deal_id)
        sender, secrets = self._resolve_sender(payer_key, "fund escrow")
        return self._send_tx(
            self.escrow.functions.fund(deal_id_bytes),
            label="DealEscrow.fund",
            sender=sender,
            secrets=secrets,
            hint=(
                "Caller must be deal.payer, with sufficient MockUSDC balance and "
                "MockUSDC.approve(DealEscrow, totalAmount) beforehand."
            ),
        )

    def fund(self, deal_id: bytes | str, **kwargs: Any) -> str:
        """Alias for ``fund_escrow``."""
        return self.fund_escrow(deal_id, **kwargs)

    def release_milestone(self, deal_id: bytes | str, index: int = 0) -> str:
        """Release milestone ``index`` (0-based: milestone 1 is ``index=0``).

        Calls ``DealEscrow.confirmMilestone(bytes32 dealId, uint256 index)``.
        Signer must hold ``CONFIRMER_ROLE`` on ``DealEscrow``; milestones release
        strictly in order and only once. Returns the transaction hash.
        """
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ChainClientConfigError(f"Milestone index must be a non-negative int, got {index!r}")
        deal_id_bytes = to_bytes32(deal_id)
        return self._send_tx(
            self.escrow.functions.confirmMilestone(deal_id_bytes, int(index)),
            label="DealEscrow.confirmMilestone",
            hint=(
                "Signer needs CONFIRMER_ROLE on DealEscrow (grant via "
                "chain/scripts/grant-escrow-roles.ts), deal must be funded and "
                "not disputed, and index must equal releasedCount."
            ),
        )

    def confirm_milestone(self, deal_id: bytes | str, index: int = 0) -> str:
        """Alias for ``release_milestone`` (calls ``DealEscrow.confirmMilestone``)."""
        return self.release_milestone(deal_id, index)

    def withdraw_revenue_share(self, *, beneficiary_key: str | None = None) -> str:
        """Call ``RevenueShare.withdraw()`` to pull caller's accumulated credits."""
        sender, secrets = self._resolve_sender(beneficiary_key, "withdraw revenue share")
        return self._send_tx(
            self.revenue_share.functions.withdraw(),
            label="RevenueShare.withdraw",
            sender=sender,
            secrets=secrets,
            hint="Caller must have a non-zero withdrawable balance and RevenueShare not paused.",
        )

    # -- Read-only views ----------------------------------------------------

    def _call_view(self, fn_call: Any, label: str) -> Any:
        try:
            return fn_call.call()
        except Exception as exc:
            detail = self._redact_secrets(str(getattr(exc, "message", None) or exc))[:200]
            raise ChainTransactionError(
                f"Failed to read {label} ({type(exc).__name__}): {detail}"
            ) from None

    def get_usdc_balance(self, address: str) -> int:
        """MockUSDC wallet balance (base units, 6 decimals) held by ``address``."""
        addr = _require_nonzero_address(address, "address")
        return int(self._call_view(self.usdc.functions.balanceOf(addr), "MockUSDC.balanceOf"))

    def get_usdc_allowance(self, owner: str, spender: str | None = None) -> int:
        """MockUSDC allowance granted by ``owner`` to ``spender`` (default DealEscrow)."""
        owner_addr = _require_nonzero_address(owner, "owner")
        spender_addr = _require_nonzero_address(
            spender or self.deal_escrow_address, "spender"
        )
        return int(
            self._call_view(
                self.usdc.functions.allowance(owner_addr, spender_addr), "MockUSDC.allowance"
            )
        )

    def get_withdrawable(
        self, address: str, deal_id: bytes | str | None = None
    ) -> int:
        """Withdrawable RevenueShare credit in base units.

        Without ``deal_id``, returns total across all deals
        (``RevenueShare.balanceOf``); with ``deal_id``, returns the per-deal
        ``RevenueShare.withdrawable(dealId, beneficiary)`` amount.
        """
        addr = _require_nonzero_address(address, "address")
        if deal_id is None:
            return int(
                self._call_view(
                    self.revenue_share.functions.balanceOf(addr),
                    "RevenueShare.balanceOf",
                )
            )
        return int(
            self._call_view(
                self.revenue_share.functions.withdrawable(to_bytes32(deal_id), addr),
                "RevenueShare.withdrawable",
            )
        )

    def get_balances(
        self, address: str, deal_id: bytes | str | None = None
    ) -> dict[str, Any]:
        """Read MockUSDC wallet balance and RevenueShare withdrawable credits.

        ``RevenueShare`` uses pull payments: releasing a milestone credits
        ``withdrawable`` balances in RevenueShare (not the beneficiary's ERC-20
        wallet balance until ``RevenueShare.withdraw()`` is called).
        """
        addr = _require_nonzero_address(address, "address")
        wallet_units = self.get_usdc_balance(addr)
        total_withdraw_units = self.get_withdrawable(addr)
        deal_withdraw_units = (
            self.get_withdrawable(addr, deal_id) if deal_id is not None else None
        )
        return {
            "address": addr,
            "mock_usdc_units": wallet_units,
            "mock_usdc_formatted": format_usdc(wallet_units),
            "withdrawable_units": total_withdraw_units,
            "withdrawable_formatted": format_usdc(total_withdraw_units),
            "deal_withdrawable_units": deal_withdraw_units,
            "deal_withdrawable_formatted": (
                format_usdc(deal_withdraw_units) if deal_withdraw_units is not None else None
            ),
        }

    def get_deal(self, deal_id: bytes | str) -> dict[str, Any] | None:
        """Read ``DealEscrow.getDeal(dealId)``; ``None`` if the escrow does not exist."""
        deal_id_bytes = to_bytes32(deal_id)
        try:
            raw = self.escrow.functions.getDeal(deal_id_bytes).call()
        except Exception as exc:
            exc_text = f"{exc} {getattr(exc, 'message', '')} {getattr(exc, 'data', '')}".lower()
            if (
                exc.__class__.__name__ == "ContractLogicError"
                or "dealnotfound" in exc_text
            ):
                return None
            raise ChainTransactionError(
                f"Failed to read DealEscrow.getDeal ({type(exc).__name__})."
            ) from None

        if isinstance(raw, Mapping):
            data = {k: raw[k] for k in DEAL_STRUCT_FIELDS if k in raw}
        else:
            values = list(raw)
            data = {
                key: values[idx]
                for idx, key in enumerate(DEAL_STRUCT_FIELDS)
                if idx < len(values)
            }

        created_at = int(data.get("createdAt") or 0)
        if created_at == 0:
            return None

        result: dict[str, Any] = {}
        for key in DEAL_STRUCT_FIELDS:
            val = data.get(key)
            if key == "dealId":
                result[key] = Web3.to_hex(bytes(val)) if isinstance(val, (bytes, bytearray)) else str(val)
            elif key == "payer":
                result[key] = Web3.to_checksum_address(val) if val else str(val)
            elif key == "milestoneBps":
                result[key] = [int(x) for x in (val or [])]
            elif key == "releasedCount":
                result[key] = int(val or 0)
            elif key == "released":
                result[key] = [bool(x) for x in (val or [])]
            elif key in ("funded", "disputed", "cancelled"):
                result[key] = bool(val)
            else:
                result[key] = int(val or 0)
        return result

    def is_decision_approved(self, deal_id: bytes | str) -> bool:
        """Call ``DecisionLog.isApproved(dealId)`` (True for AutoApproved or Approved)."""
        return bool(
            self._call_view(
                self.decision_log.functions.isApproved(to_bytes32(deal_id)),
                "DecisionLog.isApproved",
            )
        )

    def _contract_for(self, contract_name: str) -> Any:
        key = contract_name.strip().lower().replace("_", "")
        mapping = {
            "dealescrow": self.escrow,
            "escrow": self.escrow,
            "revenueshare": self.revenue_share,
            "revenue": self.revenue_share,
            "decisionlog": self.decision_log,
            "mockusdc": self.usdc,
            "usdc": self.usdc,
        }
        if key not in mapping:
            raise ChainClientConfigError(f"Unknown contract name: {contract_name!r}")
        return mapping[key]

    def has_role(self, contract_name: str, role_name: str, account: str) -> bool:
        """Read ``hasRole(role, account)`` for ``DealEscrow`` / ``RevenueShare`` etc."""
        contract = self._contract_for(contract_name)
        acct_addr = _require_nonzero_address(account, "account")
        if role_name == "DEFAULT_ADMIN_ROLE":
            role_hash: bytes = DEFAULT_ADMIN_ROLE_HASH
        else:
            role_hash = bytes(
                self._call_view(
                    getattr(contract.functions, role_name)(),
                    f"{contract_name}.{role_name}",
                )
            )
        return bool(
            self._call_view(
                contract.functions.hasRole(role_hash, acct_addr),
                f"{contract_name}.hasRole",
            )
        )

    def escrow_role_checks(self, signer_address: str) -> dict[str, bool]:
        """Check the three roles needed for the create/fund/release flow.

        Keys:
        - ``deal_manager_role``: ``DEAL_MANAGER_ROLE`` on DealEscrow for ``signer_address``.
        - ``confirmer_role``: ``CONFIRMER_ROLE`` on DealEscrow for ``signer_address``.
        - ``revenue_share_escrow_role``: ``ESCROW_ROLE`` on RevenueShare for the
          DealEscrow contract address itself (needed during confirmMilestone).
        """
        return {
            "deal_manager_role": self.has_role(
                "DealEscrow", DEAL_MANAGER_ROLE_NAME, signer_address
            ),
            "confirmer_role": self.has_role("DealEscrow", CONFIRMER_ROLE_NAME, signer_address),
            "revenue_share_escrow_role": self.has_role(
                "RevenueShare", ESCROW_ROLE_NAME, self.deal_escrow_address
            ),
        }
