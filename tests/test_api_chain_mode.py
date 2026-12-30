"""Tests for optional on-chain mode in api/main.py (chain client fully mocked)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from agent import chain_client, storage
from agent.audit import read_audit_records
from agent.chain_client import ChainClientConfigError, ChainTransactionError
from agent.data_access import load_accounts, load_partners, load_policy
from agent.policy import evaluate
from agent.structuring import propose_deal
import api.main as api_main
from api.main import app
from data.generate_data import main as generate_data

TX_DECISION = "0x" + "aa" * 32
TX_APPROVAL = "0x" + "bb" * 32
URL_DECISION = f"https://sepolia.etherscan.io/tx/{TX_DECISION}"
URL_APPROVAL = f"https://sepolia.etherscan.io/tx/{TX_APPROVAL}"

REAL_RECORD_DECISION = chain_client.record_decision
REAL_RECORD_APPROVAL = chain_client.record_approval


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    data_dir = generate_data(tmp_path)
    db_path = tmp_path / "approvals.sqlite"
    monkeypatch.setenv("DEALCHAIN_DATA_DIR", str(data_dir))
    monkeypatch.setenv("APPROVALS_DB_PATH", str(db_path))
    monkeypatch.delenv("AUDIT_LOG_PATH", raising=False)
    # Isolate from any real developer .env and real data/decisions store
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", tmp_path / "missing.env")
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", tmp_path / "missing.env")
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    monkeypatch.delenv("PINATA_JWT", raising=False)
    monkeypatch.delenv("CHAIN_ENABLED", raising=False)

    decision_mock = MagicMock(return_value=TX_DECISION)
    approval_mock = MagicMock(return_value=TX_APPROVAL)
    monkeypatch.setattr(chain_client, "record_decision", decision_mock)
    monkeypatch.setattr(chain_client, "record_approval", approval_mock)

    return {
        "client": TestClient(app),
        "data_dir": data_dir,
        "db_path": db_path,
        "audit_path": tmp_path / "audit_trail.jsonl",
        "record_decision": decision_mock,
        "record_approval": approval_mock,
    }


def _find_candidate(data_dir, target_status):
    accounts = load_accounts(data_dir)
    partners = load_partners(data_dir)
    for account in accounts.itertuples(index=False):
        for partner in partners[partners["kyc_status"] == "verified"].itertuples(index=False):
            intent = propose_deal(account.account_id, partner.partner_id, data_dir)
            decision = evaluate(intent, account.region, data_dir)
            if decision.status == target_status:
                return account, partner
    pytest.fail(f"No {target_status} candidate found in generated data")


def _propose(env, status="needs_approval"):
    account, partner = _find_candidate(env["data_dir"], status)
    return env["client"].post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": partner.partner_id,
            "proposed_by": "alice",
        },
    )


def test_off_by_default_does_not_call_chain_or_write_audit(api_env):
    env = api_env
    assert api_main.is_chain_enabled() is False

    created = _propose(env, "needs_approval")
    assert created.status_code == 200
    body = created.json()
    assert body["approval"]["status"] == "pending"
    assert "tx_hash" not in body and "etherscan_url" not in body and "chain" not in body

    item_id = body["approval"]["id"]
    approved = env["client"].post(
        f"/approvals/{item_id}/approve",
        json={"approver": "carol", "role": "vp", "comment": "ok"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert "tx_hash" not in approved.json()

    env["record_decision"].assert_not_called()
    env["record_approval"].assert_not_called()
    assert not env["audit_path"].exists()
    assert env["client"].get("/audit").json() == {"items": []}


@pytest.mark.parametrize("value", ["false", "0", "no", "off", ""])
def test_chain_disabled_values_keep_chain_off(api_env, monkeypatch, value):
    monkeypatch.setenv("CHAIN_ENABLED", value)
    env = api_env
    assert _propose(env, "auto_approved").status_code == 200
    env["record_decision"].assert_not_called()
    env["record_approval"].assert_not_called()


def test_chain_enabled_propose_and_approve_store_tx_in_response_and_audit(api_env, monkeypatch):
    monkeypatch.setenv("CHAIN_ENABLED", "true")
    env = api_env

    created = _propose(env, "needs_approval")
    assert created.status_code == 200
    body = created.json()
    assert body["tx_hash"] == TX_DECISION
    assert body["etherscan_url"] == URL_DECISION
    assert body["chain"]["tx_hash"] == TX_DECISION
    assert body["chain"]["etherscan_url"] == URL_DECISION
    assert body["audit_record"]["chain"]["tx_hash"] == TX_DECISION

    deal_id = body["chain"]["deal_id"]
    assert isinstance(deal_id, str) and len(deal_id) == 66 and deal_id.startswith("0x")

    env["record_decision"].assert_called_once()
    dec_args, dec_kwargs = env["record_decision"].call_args
    assert dec_args[0]["policy_decision"]["status"] == "needs_approval"
    assert dec_kwargs["deal_id"] == deal_id

    # Audit trail persisted on disk immediately after propose
    assert env["audit_path"].exists()
    raw_text = env["audit_path"].read_text(encoding="utf-8")
    assert TX_DECISION in raw_text and URL_DECISION in raw_text
    entries = read_audit_records(env["audit_path"], approval_id=body["approval"]["id"])
    assert len(entries) == 1
    assert entries[0]["record"]["chain"]["tx_hash"] == TX_DECISION

    # Human approval triggers DecisionLog approval function
    item_id = body["approval"]["id"]
    approved = env["client"].post(
        f"/approvals/{item_id}/approve",
        json={"approver": "carol", "role": "vp", "comment": "approved"},
    )
    assert approved.status_code == 200
    abody = approved.json()
    assert abody["status"] == "approved"
    assert abody["tx_hash"] == TX_APPROVAL
    assert abody["etherscan_url"] == URL_APPROVAL
    assert abody["chain"]["approval_tx_hash"] == TX_APPROVAL
    assert abody["chain"]["approval_etherscan_url"] == URL_APPROVAL
    assert abody["chain"]["decision_tx_hash"] == TX_DECISION
    assert abody["chain"]["decision_etherscan_url"] == URL_DECISION
    assert abody["audit_record"]["chain"]["tx_hash"] == TX_APPROVAL

    env["record_approval"].assert_called_once()
    app_args, app_kwargs = env["record_approval"].call_args
    assert app_args == (deal_id,)  # exact same dealId anchored on-chain at propose time
    assert app_kwargs["approver"] == "carol"
    assert app_kwargs["approver_role"] == "vp"
    assert app_kwargs["approved"] is True

    # Audit trail persisted on disk now holds both transactions
    entries = read_audit_records(env["audit_path"], approval_id=item_id)
    assert len(entries) == 2
    second_record = entries[1]["record"]
    assert second_record["approver"]["approver"] == "carol"
    assert second_record["chain"]["tx_hash"] == TX_APPROVAL
    assert second_record["chain"]["decision_tx_hash"] == TX_DECISION
    disk_text = env["audit_path"].read_text(encoding="utf-8")
    assert TX_DECISION in disk_text and TX_APPROVAL in disk_text
    assert URL_DECISION in disk_text and URL_APPROVAL in disk_text

    via_api = env["client"].get("/audit", params={"approval_id": item_id}).json()["items"]
    assert len(via_api) == 2


def test_chain_enabled_auto_approved_and_rejected_paths(api_env, monkeypatch):
    monkeypatch.setenv("CHAIN_ENABLED", "true")
    env = api_env

    auto = _propose(env, "auto_approved")
    assert auto.status_code == 200
    abody = auto.json()
    assert abody["approval"] is None
    assert abody["tx_hash"] == TX_DECISION
    assert abody["etherscan_url"] == URL_DECISION
    assert abody["audit_record"]["chain"]["tx_hash"] == TX_DECISION
    assert env["record_decision"].call_count == 1
    assert env["record_decision"].call_args.args[0]["policy_decision"]["status"] == "auto_approved"

    # Policy rejection returns 422 and still includes chain tx info when enabled
    account, partner = _find_candidate(env["data_dir"], "auto_approved")
    import json

    policy_path = env["data_dir"] / "policy.json"
    policy = load_policy(env["data_dir"])
    policy["blocked_regions"].append(account.region)
    policy_path.write_text(json.dumps(policy), encoding="utf-8")

    rejected = env["client"].post(
        "/deals/propose",
        json={
            "account_id": account.account_id,
            "partner_id": partner.partner_id,
            "proposed_by": "alice",
        },
    )
    assert rejected.status_code == 422
    rbody = rejected.json()
    assert rbody["tx_hash"] == TX_DECISION
    assert rbody["etherscan_url"] == URL_DECISION
    assert env["record_decision"].call_count == 2
    assert env["record_decision"].call_args.args[0]["policy_decision"]["status"] == "rejected"
    env["record_approval"].assert_not_called()


def test_chain_enabled_reject_calls_record_approval_with_approved_false(api_env, monkeypatch):
    monkeypatch.setenv("CHAIN_ENABLED", "true")
    env = api_env

    created = _propose(env, "needs_approval").json()
    item_id = created["approval"]["id"]
    rejected = env["client"].post(
        f"/approvals/{item_id}/reject",
        json={"approver": "dave", "role": "vp", "comment": "no"},
    )
    assert rejected.status_code == 200
    rbody = rejected.json()
    assert rbody["status"] == "rejected"
    assert rbody["tx_hash"] == TX_APPROVAL
    assert rbody["etherscan_url"] == URL_APPROVAL
    assert env["record_approval"].call_args.kwargs["approved"] is False


def test_chain_enabled_from_dotenv_file(api_env, monkeypatch, tmp_path):
    monkeypatch.delenv("CHAIN_ENABLED", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("CHAIN_ENABLED=true\n", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    env = api_env

    assert api_main.is_chain_enabled() is True
    assert _propose(env, "needs_approval").status_code == 200
    assert env["record_decision"].call_count == 1

    # Turning it off in .env takes effect on the next request
    env_file.write_text("CHAIN_ENABLED=false\n", encoding="utf-8")
    assert api_main.is_chain_enabled() is False
    assert _propose(env, "needs_approval").status_code == 200
    assert env["record_decision"].call_count == 1


def test_chain_failures_return_502_and_failed_approvals_never_touch_chain(api_env, monkeypatch):
    monkeypatch.setenv("CHAIN_ENABLED", "true")
    env = api_env

    # Failed approval gates never call the chain client
    missing = env["client"].post(
        "/approvals/99999/approve",
        json={"approver": "carol", "role": "vp"},
    )
    assert missing.status_code == 404
    env["record_approval"].assert_not_called()

    created = _propose(env, "needs_approval").json()
    item_id = created["approval"]["id"]
    self_approve = env["client"].post(
        f"/approvals/{item_id}/approve",
        json={"approver": "alice", "role": "vp"},
    )
    assert self_approve.status_code == 403
    env["record_approval"].assert_not_called()

    # Chain submit errors map cleanly to 502 without fabricating hashes
    env["record_decision"].side_effect = ChainClientConfigError("SEPOLIA_RPC_URL is not set")
    failed_propose = _propose(env, "needs_approval")
    assert failed_propose.status_code == 502
    assert "SEPOLIA_RPC_URL" in failed_propose.json()["detail"]

    env["record_decision"].side_effect = None
    env["record_approval"].side_effect = ChainTransactionError("on-chain revert")
    failed_approve = env["client"].post(
        f"/approvals/{item_id}/approve",
        json={"approver": "carol", "role": "vp"},
    )
    assert failed_approve.status_code == 502
    assert "on-chain revert" in failed_approve.json()["detail"]


def test_item_proposed_offline_can_be_approved_after_chain_enabled(api_env, monkeypatch):
    env = api_env
    monkeypatch.setenv("CHAIN_ENABLED", "false")
    created = _propose(env, "needs_approval").json()
    item_id = created["approval"]["id"]

    monkeypatch.setenv("CHAIN_ENABLED", "true")
    approved = env["client"].post(
        f"/approvals/{item_id}/approve",
        json={"approver": "carol", "role": "vp"},
    )
    assert approved.status_code == 200
    # Anchors the original PendingApproval decision first, then recordApproval.
    assert env["record_decision"].call_count == 1
    assert env["record_approval"].call_count == 1
    body = approved.json()
    assert body["tx_hash"] == TX_APPROVAL
    assert body["chain"]["decision_tx_hash"] == TX_DECISION


def test_api_chain_mode_end_to_end_with_real_chain_client_encoding(api_env, monkeypatch, tmp_path):
    """Run the API with CHAIN_ENABLED=true and real chain_client functions, only
    swapping the RPC transport for an in-memory provider (no mocks on record_*)."""
    from eth_abi import decode as abi_decode
    from eth_account import Account
    from web3 import Web3

    import json

    from tests.test_chain_client import (
        CONTRACT_ADDRESS,
        EXPECTED_SENDER,
        FakeSepoliaProvider,
        decode_raw_tx,
    )

    real_record_decision = REAL_RECORD_DECISION
    real_record_approval = REAL_RECORD_APPROVAL

    monkeypatch.setenv("CHAIN_ENABLED", "true")
    provider = FakeSepoliaProvider()
    artifact_path = chain_client.DEFAULT_ARTIFACT_PATH
    addresses_path = tmp_path / "sepolia.json"
    addresses_path.write_text(
        json.dumps({"chainId": 11155111, "DecisionLog": CONTRACT_ADDRESS}),
        encoding="utf-8",
    )
    test_pk = "0x" + "11" * 32

    # Wrap DecisionLogClient so real record_decision/record_approval run offline
    real_cls = chain_client.DecisionLogClient

    def real_client_factory(**kwargs):
        return real_cls(
            rpc_url="https://sepolia.example.invalid",
            private_key=test_pk,
            addresses_path=addresses_path,
            artifact_path=artifact_path,
            w3=Web3(provider),
        )

    monkeypatch.setattr(chain_client, "DecisionLogClient", real_client_factory)
    monkeypatch.setattr(chain_client, "record_decision", real_record_decision)
    monkeypatch.setattr(chain_client, "record_approval", real_record_approval)

    created = _propose(api_env, "needs_approval")
    assert created.status_code == 200, created.text
    item_id = created.json()["approval"]["id"]
    deal_id_hex = created.json()["chain"]["deal_id"]
    assert created.json()["tx_hash"].startswith("0x")

    approved = api_env["client"].post(
        f"/approvals/{item_id}/approve",
        json={"approver": "carol", "role": "vp", "comment": "ship it"},
    )
    assert approved.status_code == 200, approved.text

    assert len(provider.raw_transactions) == 2
    for raw in provider.raw_transactions:
        assert Account.recover_transaction(raw) == EXPECTED_SENDER

    _, calldata1 = decode_raw_tx(provider.raw_transactions[0])
    assert calldata1[:4] == Web3.keccak(
        text="recordDecision(bytes32,bytes32,uint8,uint8,bytes32,string)"
    )[:4]
    d1 = abi_decode(["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata1[4:])
    assert Web3.to_hex(d1[0]) == deal_id_hex
    assert d1[2] == 1  # Status.PendingApproval

    _, calldata2 = decode_raw_tx(provider.raw_transactions[1])
    assert calldata2[:4] == Web3.keccak(
        text="recordApproval(bytes32,address,uint8,bool,bytes32)"
    )[:4]
    d2 = abi_decode(["bytes32", "address", "uint8", "bool", "bytes32"], calldata2[4:])
    assert Web3.to_hex(d2[0]) == deal_id_hex
    assert d2[2] == 3  # vp
    assert d2[3] is True
