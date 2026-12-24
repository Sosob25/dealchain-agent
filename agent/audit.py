"""Deterministic audit records and content hashes for deal decisions.

The timestamp is recorded alongside the decision content but excluded from the
hash input, so the same decision always produces the same 0x-prefixed SHA-256
hash across runs. Prototype logic only — not production ready.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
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
) -> dict[str, Any]:
    """Assemble the audit record for a proposed deal and its policy decision."""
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
    return {
        "deal_intent": deal_intent,
        "score_snapshot": deal_intent.get("score_snapshot", {}),
        "policy_decision": policy_decision,
        "policy_version": policy_decision.get("policy_version"),
        "approver": _approver_info(approval),
        TIMESTAMP_KEY: datetime.now(timezone.utc).isoformat(),
    }
