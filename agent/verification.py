"""Shared verification checks for DecisionLog-anchored records.

Used by both ``scripts/verify_decision.py`` and ``scripts/run_full_demo.py`` so
the PASS/FAIL gate is identical in both entry points.
"""

from __future__ import annotations

from typing import Any, Mapping

from web3 import Web3

from agent.chain_client import STATUS_NAMES, to_bytes32


def allowed_chain_statuses_for_json_status(json_status: Any) -> set[str]:
    """Return on-chain ``DecisionLog.Status`` labels allowed for a JSON status.

    The pinned JSON records the policy engine's decision (``policy_decision.status``),
    while the on-chain record stores the ``DecisionLog`` enum. The allowed pairs are:

    - ``auto_approved``   -> ``AutoApproved`` only (policy auto-approved; no approval tx).
    - ``needs_approval``  -> ``PendingApproval`` or ``Approved`` (recorded as pending,
      then legitimately moved to ``Approved`` by a human ``recordApproval`` transaction).
    - ``rejected``        -> ``Rejected`` only.

    Unknown/missing JSON statuses map to an empty set (fail closed).
    """

    mapping = {
        "auto_approved": {"AutoApproved"},
        "needs_approval": {"PendingApproval", "Approved"},
        "rejected": {"Rejected"},
    }
    if not isinstance(json_status, str):
        return set()
    return set(mapping.get(json_status.strip().lower(), set()))


def resolve_onchain_status_label(decision: Mapping[str, Any]) -> str | None:
    """Resolve on-chain status label from a ``get_decision`` result dict."""
    label = decision.get("status_label")
    if isinstance(label, str) and label.strip():
        return label.strip()
    status = decision.get("status")
    if isinstance(status, int) and 0 <= status < len(STATUS_NAMES):
        return STATUS_NAMES[status]
    return None


def normalize_policy_version(value: Any) -> str | None:
    """Normalize a policy version to lowercase 0x-prefixed 32-byte hex.

    Returns ``None`` when the value is missing or not a valid 32-byte value.
    Normalization ignores a leading ``0x`` and letter case so JSON and on-chain
    representations compare consistently. Non-hex string labels are normalized via
    ``to_bytes32`` (keccak) to match how ``chain_client`` encodes string values.
    """

    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        if len(raw) != 32:
            return None
        return "0x" + raw.hex()
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return Web3.to_hex(to_bytes32(text))
    except Exception:
        return None


def evaluate_record_verification(
    record: Mapping[str, Any],
    decision: Mapping[str, Any],
    onchain_hash_hex: str,
    recomputed_hash_hex: str,
) -> dict[str, Any]:
    """Evaluate hash, status-consistency, and policy-version checks.

    All three checks must pass for ``ok`` to be True.
    """

    hash_match = bool(onchain_hash_hex) and (
        onchain_hash_hex.lower() == str(recomputed_hash_hex).lower()
    )

    onchain_status = resolve_onchain_status_label(decision)
    json_status = None
    policy_decision = record.get("policy_decision")
    if isinstance(policy_decision, Mapping):
        json_status = policy_decision.get("status")
    allowed = allowed_chain_statuses_for_json_status(json_status)
    status_consistent = onchain_status is not None and onchain_status in allowed

    onchain_pv = normalize_policy_version(decision.get("policyVersion"))
    json_pv = normalize_policy_version(record.get("policy_version"))
    policy_version_match = (
        onchain_pv is not None and json_pv is not None and onchain_pv == json_pv
    )

    return {
        "hash_match": hash_match,
        "status_consistent": status_consistent,
        "policy_version_match": policy_version_match,
        "ok": bool(hash_match and status_consistent and policy_version_match),
        "onchain_status": onchain_status,
        "json_status": json_status,
        "allowed_chain_statuses": sorted(allowed),
        "onchain_policy_version": onchain_pv,
        "json_policy_version": json_pv,
    }
