"""Deterministic audit records and content hashes for deal decisions.

The timestamp is recorded alongside the decision content but excluded from the
hash input, so the same decision always produces the same 0x-prefixed SHA-256
hash across runs. Prototype logic only — not production ready.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from agent.models import DealIntent
from agent.policy import PolicyDecision

TIMESTAMP_KEY = "timestamp"
APPROVAL_FIELDS = ("id", "status", "approver", "approver_role", "comment")


def _json_default(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def canonical_json(record: dict[str, Any]) -> str:
    """Return compact, key-sorted JSON for the record."""
    return json.dumps(
        record,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    )


def _hashable_content(record: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key != TIMESTAMP_KEY}


def record_hash(record: dict[str, Any]) -> str:
    """Return a stable 0x-prefixed SHA-256 hex digest (32 bytes) of the content.

    The ``timestamp`` field is excluded so identical decision content hashes
    identically regardless of when the record was built.
    """
    digest = hashlib.sha256(
        canonical_json(_hashable_content(record)).encode("utf-8")
    ).digest()
    return "0x" + digest.hex()


def _approver_info(approval: dict[str, Any] | Any | None) -> dict[str, Any] | None:
    if approval is None:
        return None
    if isinstance(approval, dict):
        return {field: approval.get(field) for field in APPROVAL_FIELDS}
    return {field: getattr(approval, field, None) for field in APPROVAL_FIELDS}


def build_decision_record(
    intent: DealIntent,
    decision: PolicyDecision,
    approval: dict[str, Any] | Any | None = None,
    *,
    chain: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the audit record for a proposed deal and its policy decision.

    ``chain`` is optional: when omitted (the default) the record shape is
    unchanged. When provided, it is stored under ``record["chain"]`` so on-chain
    transaction hashes and Etherscan links become part of the audit trail.
    """
    deal_intent = (
        intent.model_dump(mode="json")
        if isinstance(intent, BaseModel)
        else dict(intent)
    )
    policy_decision = (
        decision.model_dump(mode="json")
        if isinstance(decision, BaseModel)
        else dict(decision)
    )
    record = {
        "deal_intent": deal_intent,
        "score_snapshot": deal_intent.get("score_snapshot", {}),
        "policy_decision": policy_decision,
        "policy_version": policy_decision.get("policy_version"),
        "approver": _approver_info(approval),
        TIMESTAMP_KEY: datetime.now(timezone.utc).isoformat(),
    }
    if chain is not None:
        record["chain"] = dict(chain)
    return record


AUDIT_LOG_FILENAME = "audit_trail.jsonl"


def default_audit_log_path(db_path: str | Path | None = None) -> Path:
    """Default JSONL audit-trail path (next to the approvals DB when given)."""
    if db_path is not None:
        return Path(db_path).parent / AUDIT_LOG_FILENAME
    return Path(__file__).resolve().parent.parent / "data" / AUDIT_LOG_FILENAME


def append_audit_record(
    record: dict[str, Any],
    path: str | Path,
    *,
    approval_id: int | None = None,
) -> dict[str, Any]:
    """Append an audit record (with its content hash) as one JSON line on disk."""
    entry = {
        "approval_id": approval_id,
        "record_hash": record_hash(record),
        "record": record,
    }
    log_path = Path(path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(canonical_json(entry) + "\n")
    return entry


def read_audit_records(
    path: str | Path,
    approval_id: int | None = None,
) -> list[dict[str, Any]]:
    """Read audit-trail entries from the JSONL file, optionally by approval id."""
    log_path = Path(path)
    if not log_path.exists():
        return []
    entries = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if approval_id is not None:
        entries = [e for e in entries if e.get("approval_id") == approval_id]
    return entries
