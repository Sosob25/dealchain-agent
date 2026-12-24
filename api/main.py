"""DealChain Agent prototype API: health, deal proposals and human approvals.

Prototype only — synthetic data, no real funds, not production ready.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agent.approvals import (
    DEFAULT_DB_PATH,
    AlreadyDecidedError,
    ApprovalError,
    ApprovalNotFoundError,
    InsufficientRoleError,
    InvalidRoleError,
    SelfApprovalError,
    approve,
    list_pending,
    reject,
    submit,
)
from agent.audit import build_decision_record, record_hash
from agent.data_access import load_accounts
from agent.policy import evaluate
from agent.structuring import propose_deal

app = FastAPI()


class ProposeDealRequest(BaseModel):
    account_id: str
    partner_id: str
    proposed_by: str


class ApprovalActionRequest(BaseModel):
    approver: str
    role: str
    comment: str = ""


def get_db_path() -> Path:
    """Approval SQLite path; override with APPROVALS_DB_PATH for isolated runs."""
    override = os.getenv("APPROVALS_DB_PATH", "").strip()
    return Path(override) if override else DEFAULT_DB_PATH


def get_data_dir() -> Path | None:
    """Optional data directory override for isolated test runs."""
    override = os.getenv("DEALCHAIN_DATA_DIR", "").strip()
    return Path(override) if override else None


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/deals/propose")
def propose(
    body: ProposeDealRequest,
    db_path: Path = Depends(get_db_path),
    data_dir: Path | None = Depends(get_data_dir),
):
    accounts = load_accounts(data_dir)
    matches = accounts[accounts["account_id"] == body.account_id]
    if matches.empty:
        raise HTTPException(status_code=404, detail=f"Unknown account_id: {body.account_id}")
    region = str(matches.iloc[0]["region"])

    try:
        intent = propose_deal(body.account_id, body.partner_id, data_dir)
    except ValueError as exc:
        message = str(exc)
        status = 403 if "blocked" in message.lower() else 400
        raise HTTPException(status_code=status, detail=message) from exc

    decision = evaluate(intent, region, data_dir)
    record = build_decision_record(intent, decision)
    payload = {
        "intent": intent.model_dump(mode="json"),
        "decision": decision.model_dump(mode="json"),
        "record_hash": record_hash(record),
    }

    if decision.status == "rejected":
        return JSONResponse(
            status_code=422,
            content={
                **payload,
                "message": "Policy rejected the proposed deal",
                "violations": decision.violations,
            },
        )

    approval = None
    if decision.status == "needs_approval":
        approval = submit(intent, decision, body.proposed_by, db_path)

    return {**payload, "approval": approval}


@app.get("/approvals/pending")
def pending_approvals(
    role: str = Query(..., description="Role of the reviewer"),
    db_path: Path = Depends(get_db_path),
):
    try:
        items = list_pending(role, db_path)
    except InvalidRoleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items}


def _decide(
    item_id: int, body: ApprovalActionRequest, db_path: Path, action
):
    try:
        return action(item_id, body.approver, body.role, body.comment, db_path)
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AlreadyDecidedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SelfApprovalError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InsufficientRoleError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (InvalidRoleError, ApprovalError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/approvals/{id}/approve")
def approve_item(
    id: int,
    body: ApprovalActionRequest,
    db_path: Path = Depends(get_db_path),
):
    return _decide(id, body, db_path, approve)


@app.post("/approvals/{id}/reject")
def reject_item(
    id: int,
    body: ApprovalActionRequest,
    db_path: Path = Depends(get_db_path),
):
    return _decide(id, body, db_path, reject)
