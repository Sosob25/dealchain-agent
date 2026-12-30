"""DealChain Agent prototype API: health, deal proposals and human approvals.

Prototype only — synthetic data, no real funds, not production ready.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from dotenv import dotenv_values

from agent import chain_client, storage
from agent.storage import PinningError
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
from agent.audit import (
    APPROVAL_FIELDS,
    append_audit_record,
    build_decision_record,
    default_audit_log_path,
    read_audit_records,
    record_hash,
)
from agent.chain_client import ChainClientConfigError, ChainTransactionError
from agent.data_access import load_accounts
from agent.models import DealIntent
from agent.policy import PolicyDecision, evaluate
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


def get_audit_log_path(db_path: Path | None = None) -> Path:
    """Audit trail JSONL path (AUDIT_LOG_PATH override, else next to approvals DB)."""
    override = os.getenv("AUDIT_LOG_PATH", "").strip()
    return Path(override) if override else default_audit_log_path(db_path or get_db_path())


def is_chain_enabled() -> bool:
    """On-chain anchoring is off by default; enabled with CHAIN_ENABLED=true in .env/env."""
    env_path = chain_client.DEFAULT_ENV_PATH
    file_value = dotenv_values(env_path).get("CHAIN_ENABLED") if env_path.exists() else None
    raw = os.getenv("CHAIN_ENABLED", file_value if file_value is not None else "")
    return str(raw).strip().lower() in {"true", "1", "yes"}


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
    content_hash = record_hash(record)

    approval = None
    if decision.status == "needs_approval":
        approval = submit(intent, decision, body.proposed_by, db_path)

    payload = {
        "intent": intent.model_dump(mode="json"),
        "decision": decision.model_dump(mode="json"),
        "record_hash": content_hash,
    }

    if is_chain_enabled():
        deal_id = chain_client.make_deal_id(
            f"proposal:{content_hash}:{record['timestamp']}:{body.proposed_by}"
        )
        try:
            ipfs_uri = storage.pin_json(record)
            tx_hash = chain_client.record_decision(
                record,
                deal_id=deal_id,
                uri=ipfs_uri,
            )
        except (ChainClientConfigError, ChainTransactionError, PinningError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        tx_url = chain_client.explorer_tx_url(tx_hash)
        chain_info = {
            "enabled": True,
            "deal_id": deal_id,
            "ipfs_uri": ipfs_uri,
            "tx_hash": tx_hash,
            "etherscan_url": tx_url,
        }
        audit_record = build_decision_record(
            intent, decision, approval=approval, chain=chain_info
        )
        append_audit_record(
            audit_record,
            get_audit_log_path(db_path),
            approval_id=approval["id"] if approval is not None else None,
        )
        payload.update(
            {
                "ipfs_uri": ipfs_uri,
                "tx_hash": tx_hash,
                "etherscan_url": tx_url,
                "chain": chain_info,
                "audit_record": audit_record,
            }
        )

    if decision.status == "rejected":
        return JSONResponse(
            status_code=422,
            content={
                **payload,
                "message": "Policy rejected the proposed deal",
                "violations": decision.violations,
            },
        )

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
        result = action(item_id, body.approver, body.role, body.comment, db_path)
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

    if not is_chain_enabled():
        return result

    # Resolve the PendingApproval decision on DecisionLog via recordApproval.
    # (approved=True -> Status.Approved, approved=False -> Status.Rejected.)
    audit_path = get_audit_log_path(db_path)
    prior_entries = read_audit_records(audit_path, approval_id=item_id)
    prior_chain = prior_entries[-1]["record"].get("chain", {}) if prior_entries else {}
    deal_id = prior_chain.get("deal_id") or chain_client.make_deal_id(
        f"approval-item:{item_id}:{result['decided_at']}"
    )

    intent = DealIntent.model_validate_json(result["deal_json"])
    decision = PolicyDecision.model_validate_json(result["decision_json"])
    approved_flag = action is approve
    approval_meta = {field: result.get(field) for field in APPROVAL_FIELDS}

    try:
        if not prior_chain.get("tx_hash"):
            # Item was queued while chain mode was off; anchor PendingApproval first.
            decision_record = build_decision_record(intent, decision)
            decision_ipfs_uri = storage.pin_json(decision_record)
            proposal_tx_hash = chain_client.record_decision(
                decision_record,
                status="PendingApproval",
                deal_id=deal_id,
                uri=decision_ipfs_uri,
            )
            prior_chain = {
                "decision_tx_hash": proposal_tx_hash,
                "decision_etherscan_url": chain_client.explorer_tx_url(proposal_tx_hash),
                "decision_ipfs_uri": decision_ipfs_uri,
            }
        approval_tx_hash = chain_client.record_approval(
            deal_id,
            approver=result["approver"],
            approver_role=result["approver_role"],
            approved=approved_flag,
            approval=approval_meta,
        )
    except (ChainClientConfigError, ChainTransactionError, PinningError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    approval_url = chain_client.explorer_tx_url(approval_tx_hash)
    chain_info = {
        "enabled": True,
        "deal_id": deal_id,
        "tx_hash": approval_tx_hash,
        "etherscan_url": approval_url,
        "approval_tx_hash": approval_tx_hash,
        "approval_etherscan_url": approval_url,
    }
    ipfs_uri = prior_chain.get("ipfs_uri") or prior_chain.get("decision_ipfs_uri")
    if ipfs_uri:
        chain_info["ipfs_uri"] = ipfs_uri
        chain_info["decision_ipfs_uri"] = ipfs_uri
    decision_tx_hash = prior_chain.get("decision_tx_hash") or prior_chain.get("tx_hash")
    if decision_tx_hash:
        chain_info["decision_tx_hash"] = decision_tx_hash
        chain_info["decision_etherscan_url"] = prior_chain.get(
            "decision_etherscan_url"
        ) or chain_client.explorer_tx_url(decision_tx_hash)

    audit_record = build_decision_record(
        intent, decision, approval=result, chain=chain_info
    )
    append_audit_record(audit_record, audit_path, approval_id=item_id)

    return {
        **result,
        "tx_hash": approval_tx_hash,
        "etherscan_url": approval_url,
        "chain": chain_info,
        "audit_record": audit_record,
    }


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


@app.get("/audit")
def audit_trail(
    approval_id: int | None = Query(default=None),
    db_path: Path = Depends(get_db_path),
):
    """Return stored audit-trail entries (includes on-chain tx links when enabled)."""
    return {"items": read_audit_records(get_audit_log_path(db_path), approval_id=approval_id)}
