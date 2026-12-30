import json
import re

import pytest
from fastapi.testclient import TestClient

from agent.data_access import load_accounts, load_partners, load_policy
from agent.policy import evaluate
from agent.structuring import propose_deal
from api.main import app
from data.generate_data import main as generate_data


@pytest.fixture
def api(tmp_path, monkeypatch):
    data_dir = generate_data(tmp_path)
    db_path = tmp_path / "approvals.sqlite"
    monkeypatch.setenv("DEALCHAIN_DATA_DIR", str(data_dir))
    monkeypatch.setenv("APPROVALS_DB_PATH", str(db_path))
    monkeypatch.setenv("CHAIN_ENABLED", "false")
    return TestClient(app), data_dir, db_path


def _find_candidate(data_dir, target_status):
    accounts = load_accounts(data_dir)
    partners = load_partners(data_dir)
    for account in accounts.itertuples(index=False):
        for partner in partners[partners["kyc_status"] == "verified"].itertuples(index=False):
            intent = propose_deal(account.account_id, partner.partner_id, data_dir)
            decision = evaluate(intent, account.region, data_dir)
            if decision.status == target_status:
                return account, partner, intent, decision
    pytest.fail(f"No {target_status} candidate found in generated data")


def test_auto_approved_path(api):
    client, data_dir, _ = api
    assert client.get("/health").json() == {"status": "ok"}

    account, partner, intent, decision = _find_candidate(data_dir, "auto_approved")
    response = client.post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": partner.partner_id,
            "proposed_by": "alice",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == intent.model_dump(mode="json")
    assert body["decision"] == decision.model_dump(mode="json")
    assert re.fullmatch(r"0x[0-9a-f]{64}", body["record_hash"])
    assert body["approval"] is None
    assert client.get("/approvals/pending", params={"role": "vp"}).json() == {"items": []}


def test_needs_approval_path(api):
    client, data_dir, _ = api
    account, partner, intent, decision = _find_candidate(data_dir, "needs_approval")

    response = client.post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": partner.partner_id,
            "proposed_by": "alice",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["decision"]["status"] == "needs_approval"
    assert body["intent"] == intent.model_dump(mode="json")
    assert re.fullmatch(r"0x[0-9a-f]{64}", body["record_hash"])
    approval = body["approval"]
    assert approval["status"] == "pending"
    assert approval["required_approver"] == decision.required_approver
    assert approval["proposed_by"] == "alice"

    pending = client.get("/approvals/pending", params={"role": "vp"}).json()["items"]
    assert [item["id"] for item in pending] == [approval["id"]]

    # Approve with a reviewer of sufficient role.
    approved = client.post(
        f"/approvals/{approval['id']}/approve",
        json={"approver": "carol", "role": "vp", "comment": "approved"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["approver"] == "carol"
    assert client.get("/approvals/pending", params={"role": "vp"}).json() == {"items": []}

    # A decided item cannot be decided again.
    again = client.post(
        f"/approvals/{approval['id']}/reject",
        json={"approver": "dave", "role": "vp", "comment": "too late"},
    )
    assert again.status_code == 409


def test_rejected_path_and_blocked_partner(api):
    client, data_dir, _ = api
    account, partner, _, _ = _find_candidate(data_dir, "auto_approved")

    blocked_partner = load_partners(data_dir).query("kyc_status == 'failed'").iloc[0]
    blocked = client.post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": blocked_partner["partner_id"],
            "proposed_by": "alice",
        },
    )
    assert blocked.status_code == 403
    assert "blocked" in blocked.json()["detail"].lower()

    # Force a policy rejection via the account's blocked region.
    policy_path = data_dir / "policy.json"
    policy = load_policy(data_dir)
    policy["blocked_regions"].append(account.region)
    policy_path.write_text(json.dumps(policy), encoding="utf-8")

    rejected = client.post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": partner.partner_id,
            "proposed_by": "alice",
        },
    )
    assert rejected.status_code == 422
    body = rejected.json()
    assert body["decision"]["status"] == "rejected"
    assert body["message"] == "Policy rejected the proposed deal"
    assert any("region_allowed" in v for v in body["violations"])
    assert re.fullmatch(r"0x[0-9a-f]{64}", body["record_hash"])


def test_self_approval_refused(api):
    client, data_dir, _ = api
    account, partner, _, _ = _find_candidate(data_dir, "needs_approval")
    created = client.post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": partner.partner_id,
            "proposed_by": "alice",
        },
    )
    assert created.status_code == 200
    item_id = created.json()["approval"]["id"]

    self_approve = client.post(
        f"/approvals/{item_id}/approve",
        json={"approver": "alice", "role": "vp", "comment": "self"},
    )
    assert self_approve.status_code == 403
    assert "proposed item" in self_approve.json()["detail"]

    self_reject = client.post(
        f"/approvals/{item_id}/reject",
        json={"approver": "alice", "role": "vp", "comment": "self"},
    )
    assert self_reject.status_code == 403
    assert "proposed item" in self_reject.json()["detail"]

    # Item remains pending for a legitimate reviewer.
    assert len(client.get("/approvals/pending", params={"role": "vp"}).json()["items"]) == 1
