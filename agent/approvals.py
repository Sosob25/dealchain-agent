"""SQLite-backed human approval queue for DealChain Agent proposals.

Stores the submitted DealIntent and PolicyDecision as JSON and enforces the
human-in-the-loop gates: separation of duties, role seniority, and one decision
per item. Prototype logic only — not production ready.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.models import DealIntent
from agent.policy import PolicyDecision

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_DB_PATH = DATA_DIR / "approvals.sqlite"

ROLE_RANK = {"none": 0, "compliance": 1, "regional_head": 2, "vp": 3}
PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"

COLUMNS = (
    "id",
    "deal_json",
    "decision_json",
    "status",
    "proposed_by",
    "required_approver",
    "approver",
    "approver_role",
    "comment",
    "created_at",
    "decided_at",
)


class ApprovalError(Exception):
    """Base error for approval queue rule violations."""


class InvalidRoleError(ApprovalError):
    """Raised when an unknown approver role is supplied."""


class ApprovalNotFoundError(ApprovalError):
    """Raised when no approval item exists with the given id."""


class AlreadyDecidedError(ApprovalError):
    """Raised when attempting to decide an item that is no longer pending."""


class SelfApprovalError(ApprovalError):
    """Raised when the proposer attempts to approve or reject their own item."""


class InsufficientRoleError(ApprovalError):
    """Raised when the approver's role is below the required approver level."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deal_json TEXT NOT NULL,
            decision_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')),
            proposed_by TEXT NOT NULL,
            required_approver TEXT NOT NULL,
            approver TEXT,
            approver_role TEXT,
            comment TEXT,
            created_at TEXT NOT NULL,
            decided_at TEXT
        )
        """
    )
    return conn


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {col: row[col] for col in COLUMNS}


def _validate_role(role: str) -> str:
    normalised = str(role).strip().lower()
    if normalised not in ROLE_RANK:
        raise InvalidRoleError(
            f"Unknown role '{role}'; expected one of {', '.join(ROLE_RANK)}"
        )
    return normalised


def _to_json(value: DealIntent | PolicyDecision | dict[str, Any]) -> str:
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    return value.model_dump_json()


def submit(
    intent: DealIntent | dict[str, Any],
    decision: PolicyDecision | dict[str, Any],
    proposed_by: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Queue a proposed deal and its policy decision for human approval."""
    proposer = str(proposed_by).strip()
    if not proposer:
        raise ApprovalError("proposed_by must be a non-empty string")
    required = _validate_role(decision["required_approver"] if isinstance(decision, dict) else decision.required_approver)

    deal_json = _to_json(intent)
    decision_json = _to_json(decision)
    with _connect(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO approvals
                (deal_json, decision_json, status, proposed_by, required_approver,
                 approver, approver_role, comment, created_at, decided_at)
            VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, ?, NULL)
            """,
            (deal_json, decision_json, PENDING, proposer, required, _now()),
        )
        row = conn.execute(
            "SELECT * FROM approvals WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
    return _row_to_dict(row)


def list_pending(
    role: str, db_path: str | Path | None = None
) -> list[dict[str, Any]]:
    """Return pending items that the given role is senior enough to decide."""
    normalised = _validate_role(role)
    rank = ROLE_RANK[normalised]
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM approvals WHERE status = ? ORDER BY id", (PENDING,)
        ).fetchall()
    return [
        _row_to_dict(row)
        for row in rows
        if ROLE_RANK.get(row["required_approver"], -1) <= rank
    ]


def _decide(
    id: int,
    approver: str,
    role: str,
    comment: str,
    new_status: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    reviewer = str(approver).strip()
    if not reviewer:
        raise ApprovalError("approver must be a non-empty string")
    normalised = _validate_role(role)

    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (id,)).fetchone()
        if row is None:
            raise ApprovalNotFoundError(f"No approval item with id {id}")
        if row["status"] != PENDING:
            raise AlreadyDecidedError(
                f"Approval item {id} is already {row['status']} and cannot be decided again"
            )
        if reviewer == row["proposed_by"]:
            raise SelfApprovalError(
                f"Approver '{reviewer}' proposed item {id} and cannot decide it"
            )
        required = row["required_approver"]
        if ROLE_RANK.get(normalised, -1) < ROLE_RANK.get(required, 0):
            raise InsufficientRoleError(
                f"Role '{normalised}' is below required approver '{required}' for item {id}"
            )

        conn.execute(
            """
            UPDATE approvals
            SET status = ?, approver = ?, approver_role = ?, comment = ?, decided_at = ?
            WHERE id = ?
            """,
            (new_status, reviewer, normalised, comment, _now(), id),
        )
        updated = conn.execute(
            "SELECT * FROM approvals WHERE id = ?", (id,)
        ).fetchone()
    return _row_to_dict(updated)


def approve(
    id: int,
    approver: str,
    role: str,
    comment: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Approve a pending item if role, separation of duties and status allow it."""
    return _decide(id, approver, role, comment, APPROVED, db_path)


def reject(
    id: int,
    approver: str,
    role: str,
    comment: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Reject a pending item if role, separation of duties and status allow it."""
    return _decide(id, approver, role, comment, REJECTED, db_path)
