"""Offline tests for agent/storage.py and IPFS URI use in API and sample script."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from unittest.mock import MagicMock

import pytest
import requests
from eth_abi import decode as abi_decode
from fastapi.testclient import TestClient
from web3 import Web3

from agent import chain_client, storage
from agent.audit import canonical_json, read_audit_records
from agent.chain_client import keccak_decision_hash
from agent.storage import PinningError, pin_json
from data.generate_data import main as generate_data
import scripts.record_sample_decision as sample_script
from api.main import app

SECRET_JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.SUPER_SECRET_PINATA_TOKEN_123456"
CID_V1 = "bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
CID_V0 = "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG"
TX_HASH = "0x" + "cd" * 32


@pytest.fixture(autouse=True)
def isolate_storage(tmp_path, monkeypatch):
    """Never touch real .env, real data/decisions/, or the network in tests."""
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    monkeypatch.delenv("PINATA_JWT", raising=False)
    return tmp_path


def _sample_record() -> dict:
    return {
        "policy_version": "abc123",
        "policy_decision": {
            "status": "auto_approved",
            "required_approver": "none",
            "policy_version": "abc123",
        },
        "approver": None,
        "unicode_note": "café — ünicode",
        "timestamp": "2026-12-30T12:00:00+00:00",
    }


def _mock_response(status_code=200, payload=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text if text else (json.dumps(payload) if payload is not None else "")
    if payload is not None:
        resp.json.return_value = payload
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def _assert_secret_absent(secret: str, capsys, caplog):
    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err
    assert secret not in caplog.text
    for record in caplog.records:
        assert secret not in record.getMessage()


# ---------------------------------------------------------------------------
# Local fallback (no PINATA_JWT)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("jwt_value", [None, "", "   "])
def test_local_fallback_is_deterministic_offline_and_canonical(
    monkeypatch, tmp_path, jwt_value, capsys, caplog
):
    if jwt_value is None:
        monkeypatch.delenv("PINATA_JWT", raising=False)
    else:
        monkeypatch.setenv("PINATA_JWT", jwt_value)

    with pytest.MonkeyPatch.context() as mp:
        post_mock = MagicMock(side_effect=AssertionError("network must not be used"))
        mp.setattr(requests, "post", post_mock)
        record = _sample_record()
        uri1 = pin_json(record)
        # Re-ordered keys produce identical canonical JSON and identical URI
        reordered = dict(reversed(list(record.items())))
        uri2 = pin_json(reordered)
        post_mock.assert_not_called()

    assert uri1 == uri2
    assert uri1.startswith("ipfs://local/")
    digest = uri1.removeprefix("ipfs://local/")
    assert re.fullmatch(r"[0-9a-f]{64}", digest)

    stored_file = tmp_path / "decisions" / f"{digest}.json"
    assert stored_file.exists()
    raw_bytes = stored_file.read_bytes()
    canonical = canonical_json(record)
    assert raw_bytes == canonical.encode("utf-8")

    # Exact same preimage hashed for the on-chain recordHash
    assert Web3.keccak(text=raw_bytes.decode("utf-8")) == keccak_decision_hash(record)
    import hashlib

    assert hashlib.sha256(raw_bytes).hexdigest() == digest
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_local_fallback_respects_decisions_store_dir_env(monkeypatch, tmp_path):
    custom_dir = tmp_path / "custom_store"
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(custom_dir))
    uri = pin_json({"hello": "world"})
    digest = uri.split("/")[-1]
    assert (custom_dir / f"{digest}.json").is_file()


# ---------------------------------------------------------------------------
# Pinata pinning (HTTP mocked)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cid", [CID_V1, CID_V0])
def test_pinata_pinning_posts_canonical_json_and_returns_cid(
    monkeypatch, tmp_path, cid, capsys, caplog
):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    caplog.set_level(logging.DEBUG)
    record = _sample_record()
    post_mock = MagicMock(
        return_value=_mock_response(200, {"IpfsHash": cid, "PinSize": "123"})
    )
    monkeypatch.setattr(storage.requests, "post", post_mock)

    uri = pin_json(record)
    assert uri == f"ipfs://{cid}"

    post_mock.assert_called_once()
    args, kwargs = post_mock.call_args
    assert args[0] == storage.PINATA_PIN_JSON_URL
    assert kwargs["headers"]["Authorization"] == f"Bearer {SECRET_JWT}"
    assert "json" in kwargs["headers"]["Content-Type"]
    assert SECRET_JWT not in args[0]  # never in URL

    sent_body = kwargs["data"]
    if isinstance(sent_body, bytes):
        sent_text = sent_body.decode("utf-8")
    else:
        sent_text = sent_body
    # Envelope is canonical JSON and inner pinataContent is byte-identical to record's
    assert sent_text == canonical_json({"pinataContent": record})
    inner = json.loads(sent_text)["pinataContent"]
    assert canonical_json(inner) == canonical_json(record)
    assert Web3.keccak(text=canonical_json(inner)) == keccak_decision_hash(record)

    # Local fallback hash-named file must not run when Pinata succeeds, but the
    # local record cache (<CID>.json with exact canonical JSON) must be written.
    canonical = canonical_json(record)
    local_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert not (tmp_path / "decisions" / f"{local_digest}.json").exists()
    cached_file = tmp_path / "decisions" / f"{cid}.json"
    assert cached_file.exists()
    assert cached_file.read_bytes() == canonical.encode("utf-8")
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_pinata_http_error_does_not_leak_jwt(monkeypatch, capsys, caplog):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    caplog.set_level(logging.DEBUG)
    # Worst case: server error body or proxy message echoes the token back
    post_mock = MagicMock(
        return_value=_mock_response(
            401, text=f'{{"error":"unauthorized token {SECRET_JWT} invalid"}}'
        )
    )
    monkeypatch.setattr(storage.requests, "post", post_mock)

    with pytest.raises(PinningError) as excinfo:
        pin_json(_sample_record())

    msg = str(excinfo.value)
    assert "401" in msg
    assert SECRET_JWT not in msg
    assert "<redacted>" in msg
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_pinata_network_exception_does_not_leak_jwt(monkeypatch, capsys, caplog):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)

    def boom(*args, **kwargs):
        raise requests.ConnectionError(f"TLS failure for {SECRET_JWT}")

    monkeypatch.setattr(storage.requests, "post", boom)
    with pytest.raises(PinningError) as excinfo:
        pin_json(_sample_record())

    assert SECRET_JWT not in str(excinfo.value)
    assert SECRET_JWT not in repr(excinfo.value)
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


@pytest.mark.parametrize(
    "response",
    [
        _mock_response(200, None, text="<html>not json</html>"),
        _mock_response(200, {"unexpected": "shape"}),
        _mock_response(200, {"IpfsHash": ""}),
    ],
)
def test_pinata_malformed_success_response_raises_cleanly(
    monkeypatch, response, capsys, caplog
):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    monkeypatch.setattr(storage.requests, "post", MagicMock(return_value=response))
    with pytest.raises(PinningError) as excinfo:
        pin_json(_sample_record())
    assert SECRET_JWT not in str(excinfo.value)
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_pinata_jwt_can_come_from_dotenv(monkeypatch, tmp_path):
    env_file = tmp_path / "pinata.env"
    env_file.write_text(f"PINATA_JWT={SECRET_JWT}\n", encoding="utf-8")
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.delenv("PINATA_JWT", raising=False)

    post_mock = MagicMock(return_value=_mock_response(200, {"IpfsHash": CID_V1}))
    monkeypatch.setattr(storage.requests, "post", post_mock)
    try:
        uri = pin_json({"a": 1})
    finally:
        os.environ.pop("PINATA_JWT", None)

    assert uri == f"ipfs://{CID_V1}"
    assert post_mock.call_args.kwargs["headers"]["Authorization"] == f"Bearer {SECRET_JWT}"


# ---------------------------------------------------------------------------
# Integration with API on-chain path and sample script
# ---------------------------------------------------------------------------


@pytest.fixture
def api_chain(tmp_path, monkeypatch):
    data_dir = generate_data(tmp_path)
    db_path = tmp_path / "approvals.sqlite"
    monkeypatch.setenv("DEALCHAIN_DATA_DIR", str(data_dir))
    monkeypatch.setenv("APPROVALS_DB_PATH", str(db_path))
    monkeypatch.setenv("CHAIN_ENABLED", "true")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", tmp_path / "missing.env")

    decision_mock = MagicMock(return_value=TX_HASH)
    monkeypatch.setattr(chain_client, "record_decision", decision_mock)
    return TestClient(app), data_dir, tmp_path, decision_mock


def _propose(client: TestClient, data_dir):
    from agent.data_access import load_accounts, load_partners
    from agent.policy import evaluate
    from agent.structuring import propose_deal

    accounts = load_accounts(data_dir)
    partners = load_partners(data_dir)
    for account in accounts.itertuples(index=False):
        for partner in partners[partners["kyc_status"] == "verified"].itertuples(index=False):
            intent = propose_deal(account.account_id, partner.partner_id, data_dir)
            if evaluate(intent, account.region, data_dir).status == "auto_approved":
                return client.post(
                    "/deals/propose",
                    json={
                        "account_id": account.account_id,
                        "partner_id": partner.partner_id,
                        "proposed_by": "alice",
                    },
                )
    raise AssertionError("no auto_approved candidate found")


def test_api_chain_path_pins_to_pinata_and_uses_cid_uri(
    api_chain, monkeypatch, capsys, caplog
):
    client, data_dir, tmp_path, decision_mock = api_chain
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    post_mock = MagicMock(return_value=_mock_response(200, {"IpfsHash": CID_V1}))
    monkeypatch.setattr(storage.requests, "post", post_mock)

    resp = _propose(client, data_dir)
    assert resp.status_code == 200
    body = resp.json()
    assert body["ipfs_uri"] == f"ipfs://{CID_V1}"
    assert body["chain"]["ipfs_uri"] == f"ipfs://{CID_V1}"
    assert body["audit_record"]["chain"]["ipfs_uri"] == f"ipfs://{CID_V1}"
    assert "urn:dealchain:" not in resp.text

    # The exact record pinned is the exact record passed to record_decision
    pinned_content = json.loads(post_mock.call_args.kwargs["data"].decode("utf-8"))[
        "pinataContent"
    ]
    assert canonical_json(pinned_content) == canonical_json(decision_mock.call_args.args[0])
    assert decision_mock.call_args.kwargs["uri"] == f"ipfs://{CID_V1}"

    # Audit trail on disk contains the IPFS URI and never the JWT
    audit_text = (tmp_path / "audit_trail.jsonl").read_text(encoding="utf-8")
    assert f"ipfs://{CID_V1}" in audit_text
    assert SECRET_JWT not in audit_text
    assert SECRET_JWT not in resp.text
    assert read_audit_records(tmp_path / "audit_trail.jsonl")[0]["record"]["chain"][
        "ipfs_uri"
    ] == f"ipfs://{CID_V1}"
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_api_chain_path_uses_local_fallback_uri_without_jwt(api_chain, monkeypatch):
    client, data_dir, tmp_path, decision_mock = api_chain
    resp = _propose(client, data_dir)
    assert resp.status_code == 200
    uri = resp.json()["ipfs_uri"]
    assert uri.startswith("ipfs://local/")
    assert decision_mock.call_args.kwargs["uri"] == uri
    digest = uri.removeprefix("ipfs://local/")
    assert (tmp_path / "decisions" / f"{digest}.json").exists()


def test_api_chain_path_pinning_failure_returns_502_without_chain_tx(
    api_chain, monkeypatch, capsys, caplog
):
    client, data_dir, tmp_path, decision_mock = api_chain
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    post_mock = MagicMock(
        return_value=_mock_response(500, text=f"pinata outage {SECRET_JWT}")
    )
    monkeypatch.setattr(storage.requests, "post", post_mock)

    resp = _propose(client, data_dir)
    assert resp.status_code == 502
    assert SECRET_JWT not in resp.text
    assert "500" in resp.json()["detail"]
    decision_mock.assert_not_called()  # never anchor placeholder URI on failure
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_sample_script_passes_pinned_uri_to_record_decision(
    monkeypatch, capsys, caplog
):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    fake_client = MagicMock()
    monkeypatch.setattr(sample_script, "DecisionLogClient", lambda: fake_client)
    monkeypatch.setattr(sample_script, "load_dotenv", lambda *a, **k: None)
    post_mock = MagicMock(return_value=_mock_response(200, {"IpfsHash": CID_V0}))
    monkeypatch.setattr(storage.requests, "post", post_mock)

    exit_code = sample_script.main()
    assert exit_code == 0
    fake_client.record_decision.assert_called_once()
    call_args, call_kwargs = fake_client.record_decision.call_args
    assert call_kwargs["uri"] == f"ipfs://{CID_V0}"
    pinned = json.loads(post_mock.call_args.kwargs["data"].decode("utf-8"))[
        "pinataContent"
    ]
    assert canonical_json(pinned) == canonical_json(call_args[0])
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_sample_script_pins_into_onchain_uri_calldata(monkeypatch, capsys, caplog):
    """Run sample script with the real chain client over an offline fake provider."""
    from eth_account import Account
    from web3 import Web3

    from tests.test_chain_client import (
        CONTRACT_ADDRESS,
        FakeSepoliaProvider,
        decode_raw_tx,
    )

    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    post_mock = MagicMock(return_value=_mock_response(200, {"IpfsHash": CID_V1}))
    monkeypatch.setattr(storage.requests, "post", post_mock)
    monkeypatch.setattr(sample_script, "load_dotenv", lambda *a, **k: None)

    provider = FakeSepoliaProvider()

    def factory():
        # Minimal stand-in exposing record_decision like DecisionLogClient
        client = chain_client.DecisionLogClient.__new__(chain_client.DecisionLogClient)
        client.account = Account.from_key(bytes.fromhex("11" * 32))
        client.w3 = Web3(provider)
        client.chain_id = 11155111
        client.timeout = 10
        artifact = json.loads(
            chain_client.DEFAULT_ARTIFACT_PATH.read_text(encoding="utf-8")
        )
        client.contract = client.w3.eth.contract(
            address=CONTRACT_ADDRESS, abi=artifact["abi"]
        )
        return client

    monkeypatch.setattr(sample_script, "DecisionLogClient", factory)
    assert sample_script.main() == 0

    _, calldata = decode_raw_tx(provider.raw_transactions[0])
    _, _, _, _, _, uri_on_chain = abi_decode(
        ["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata[4:]
    )
    assert uri_on_chain == f"ipfs://{CID_V1}"
    assert uri_on_chain != "ipfs://dealchain/sample-sepolia-decision.json"
    _assert_secret_absent(SECRET_JWT, capsys, caplog)


def test_sample_script_pinning_error_fails_cleanly_without_leaking_jwt(
    monkeypatch, capsys, caplog
):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    fake_client = MagicMock()
    monkeypatch.setattr(sample_script, "DecisionLogClient", lambda: fake_client)
    monkeypatch.setattr(sample_script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(
        storage.requests,
        "post",
        MagicMock(return_value=_mock_response(403, text=f"forbidden {SECRET_JWT}")),
    )

    exit_code = sample_script.main()
    assert exit_code == 1
    fake_client.record_decision.assert_not_called()
    captured = capsys.readouterr()
    assert "403" in captured.err
    assert SECRET_JWT not in captured.err and SECRET_JWT not in captured.out
    assert SECRET_JWT not in caplog.text
