"""Offline tests for scripts/verify_decision.py, chain get_decision and storage fetch."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
import requests
from web3 import Web3
from web3.exceptions import ContractLogicError

from agent import chain_client, storage
from agent.chain_client import (
    ChainClientConfigError,
    DecisionLogClient,
    keccak_decision_hash,
)
from agent.storage import FetchError, fetch_json, pin_json
from scripts import verify_decision as verify_script
from agent.verification import allowed_chain_statuses_for_json_status

DEAL_ID = "0x" + "42" * 32
CONTRACT_ADDRESS = "0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4"
RECORDER = "0x54c7e764549003fa1181bde620aede3aa0b367e9"
CID = "bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
RECORDED_AT = 1735689600  # 2025-01-01T00:00:00Z


@pytest.fixture(autouse=True)
def offline_env(tmp_path, monkeypatch):
    """Block real network I/O, isolate .env and local store for every test here."""
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    monkeypatch.delenv("PINATA_JWT", raising=False)
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)
    monkeypatch.delenv("PINATA_GATEWAY", raising=False)

    deployments = tmp_path / "sepolia.json"
    deployments.write_text(
        json.dumps({"chainId": 11155111, "DecisionLog": CONTRACT_ADDRESS}),
        encoding="utf-8",
    )
    monkeypatch.setattr(chain_client, "DEFAULT_ADDRESSES_PATH", deployments)

    for method in ("post", "get", "put"):
        monkeypatch.setattr(
            requests,
            method,
            MagicMock(side_effect=AssertionError(f"real network forbidden in tests ({method})")),
        )
    return tmp_path


def _record() -> dict:
    return {
        "policy_version": "v-policy-001",
        "policy_decision": {
            "status": "needs_approval",
            "required_approver": "regional_head",
            "policy_version": "v-policy-001",
        },
        "deal_intent": {"account_id": "A0001", "partner_id": "P001", "value_usd": 45000.0},
        "approver": None,
        "timestamp": "2025-01-01T00:00:00+00:00",
    }


def _on_chain_decision(record: dict, uri: str = f"ipfs://{CID}") -> dict:
    policy_version = record.get("policy_version", "0x" + "11" * 32)
    try:
        from agent.chain_client import to_bytes32

        policy_version_hex = Web3.to_hex(to_bytes32(str(policy_version)))
    except Exception:
        policy_version_hex = "0x" + "11" * 32
    return {
        "dealId": DEAL_ID,
        "recordHash": Web3.to_hex(keccak_decision_hash(record)),
        "status": 1,
        "status_label": "PendingApproval",
        "requiredApprover": 2,
        "policyVersion": policy_version_hex,
        "uri": uri,
        "recordedAt": RECORDED_AT,
        "recorder": RECORDER,
    }


# ---------------------------------------------------------------------------
# Required script tests: match, mismatch, missing decision (chain & fetch mocked)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("hash_as_bytes", [False, True])
def test_verify_match_passes_with_table_and_etherscan_link(
    monkeypatch, capsys, hash_as_bytes
):
    record = _record()
    decision = _on_chain_decision(record)
    if hash_as_bytes:
        decision["recordHash"] = keccak_decision_hash(record)

    get_decision_mock = MagicMock(return_value=decision)
    fetch_mock = MagicMock(return_value=record)
    monkeypatch.setattr(chain_client, "get_decision", get_decision_mock)
    monkeypatch.setattr(storage, "fetch_json", fetch_mock)

    exit_code = verify_script.main([DEAL_ID])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "PASS" in out
    assert "FAIL" not in out
    expected_hash = Web3.to_hex(keccak_decision_hash(record))
    assert expected_hash in out
    assert f"ipfs://{CID}" in out
    assert "PendingApproval (1)" in out
    assert RECORDER in out
    assert str(RECORDED_AT) in out
    assert "2025-01-01 00:00:00 UTC" in out
    assert f"https://sepolia.etherscan.io/address/{CONTRACT_ADDRESS}" in out

    get_decision_mock.assert_called_once_with(DEAL_ID)
    fetch_mock.assert_called_once_with(f"ipfs://{CID}")


def test_verify_match_for_ipfs_local_uri_with_real_local_store(monkeypatch, capsys):
    """Only chain is mocked; real local store pin_json -> fetch_json round-trips."""
    monkeypatch.delenv("PINATA_JWT", raising=False)
    record = _record()
    uri = pin_json(record)
    assert uri.startswith("ipfs://local/")

    monkeypatch.setattr(
        chain_client, "get_decision", MagicMock(return_value=_on_chain_decision(record, uri))
    )

    assert verify_script.main([DEAL_ID]) == 0
    out = capsys.readouterr().out
    assert "PASS" in out and "FAIL" not in out
    assert uri in out


def test_verify_mismatch_fails_and_exits_1(monkeypatch, capsys):
    record = _record()
    decision = _on_chain_decision(record)
    tampered_on_storage = {**record, "policy_version": "v-policy-EVIL"}

    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=decision))
    monkeypatch.setattr(storage, "fetch_json", MagicMock(return_value=tampered_on_storage))

    exit_code = verify_script.main([DEAL_ID])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out
    assert "PASS" not in out
    onchain_hash = Web3.to_hex(keccak_decision_hash(record))
    recomputed_hash = Web3.to_hex(keccak_decision_hash(tampered_on_storage))
    assert onchain_hash in out and recomputed_hash in out
    assert onchain_hash != recomputed_hash
    assert f"https://sepolia.etherscan.io/address/{CONTRACT_ADDRESS}" in out


def test_verify_tamper_flag_mutates_in_memory_and_fails(monkeypatch, capsys):
    record = _record()
    original_copy = json.loads(json.dumps(record))
    decision = _on_chain_decision(record)

    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=decision))
    monkeypatch.setattr(storage, "fetch_json", MagicMock(return_value=record))

    exit_code = verify_script.main([DEAL_ID, "--tamper"])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "PASS" not in out
    assert "tamper mode" in out and "policy_version" in out and "ON" in out
    expected_tampered_hash = Web3.to_hex(
        keccak_decision_hash({**record, "policy_version": "v-policy-001-tampered"})
    )
    assert expected_tampered_hash in out
    # Original dict (and disk store) untouched — change is only in memory
    assert record == original_copy
    assert f"https://sepolia.etherscan.io/address/{CONTRACT_ADDRESS}" in out


def test_verify_tamper_flag_also_accepted_before_positional(monkeypatch, capsys):
    record = _record()
    monkeypatch.setattr(
        chain_client, "get_decision", MagicMock(return_value=_on_chain_decision(record))
    )
    monkeypatch.setattr(storage, "fetch_json", MagicMock(return_value=record))

    assert verify_script.main(["--tamper", DEAL_ID]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_verify_missing_decision_fails_exits_1_and_never_fetches(monkeypatch, capsys):
    get_decision_mock = MagicMock(return_value=None)
    fetch_mock = MagicMock()
    monkeypatch.setattr(chain_client, "get_decision", get_decision_mock)
    monkeypatch.setattr(storage, "fetch_json", fetch_mock)

    exit_code = verify_script.main([DEAL_ID])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "PASS" not in out
    assert "not found" in out or "DecisionNotFound" in out
    assert DEAL_ID in out
    assert f"https://sepolia.etherscan.io/address/{CONTRACT_ADDRESS}" in out
    get_decision_mock.assert_called_once_with(DEAL_ID)
    fetch_mock.assert_not_called()


def test_verify_fetch_failure_fails_cleanly(monkeypatch, capsys):
    decision = _on_chain_decision(_record())
    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=decision))
    monkeypatch.setattr(
        storage, "fetch_json", MagicMock(side_effect=FetchError("IPFS gateway returned HTTP 404"))
    )

    assert verify_script.main([DEAL_ID]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "HTTP 404" in out
    assert "Traceback" not in out


def test_verify_chain_config_error_fails_cleanly(monkeypatch, capsys):
    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(side_effect=ChainClientConfigError("SEPOLIA_RPC_URL is not set")),
    )
    assert verify_script.main([DEAL_ID]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "SEPOLIA_RPC_URL is not set" in out


def test_verify_fails_when_policy_version_mismatches(monkeypatch, capsys):
    record = _record()
    decision = _on_chain_decision(record)
    decision["policyVersion"] = "0x" + "22" * 32
    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=decision))
    monkeypatch.setattr(storage, "fetch_json", MagicMock(return_value=record))

    assert verify_script.main([DEAL_ID]) == 1
    out = capsys.readouterr().out
    assert "hash match" in out and "yes" in out
    assert "policy_version match" in out and "no" in out
    assert "status consistent" in out and "yes" in out
    assert "RESULT" in out and "FAIL" in out and "PASS" not in out


def test_verify_fails_when_status_is_inconsistent(monkeypatch, capsys):
    record = _record()
    record["policy_decision"]["status"] = "auto_approved"
    decision = _on_chain_decision(record)
    decision["status"] = 1
    decision["status_label"] = "PendingApproval"
    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=decision))
    monkeypatch.setattr(storage, "fetch_json", MagicMock(return_value=record))

    assert verify_script.main([DEAL_ID]) == 1
    out = capsys.readouterr().out
    assert "hash match" in out and "yes" in out
    assert "status consistent" in out and "no" in out
    assert "policy_version match" in out and "yes" in out
    assert "RESULT" in out and "FAIL" in out and "PASS" not in out


def test_verify_passes_for_legit_pending_to_approved(monkeypatch, capsys):
    record = _record()  # needs_approval in JSON
    decision = _on_chain_decision(record)
    decision["status"] = 2
    decision["status_label"] = "Approved"
    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=decision))
    monkeypatch.setattr(storage, "fetch_json", MagicMock(return_value=record))

    assert verify_script.main([DEAL_ID]) == 0
    out = capsys.readouterr().out
    assert "status consistent" in out and "yes" in out
    assert "policy_version match" in out and "yes" in out
    assert "hash match" in out and "yes" in out
    assert "RESULT" in out and "PASS" in out and "FAIL" not in out


def test_status_mapping_function_documents_allowed_pairs():
    # Mapping is defined once and fail-closed for unknown values.
    assert allowed_chain_statuses_for_json_status("auto_approved") == {"AutoApproved"}
    assert allowed_chain_statuses_for_json_status("needs_approval") == {"PendingApproval", "Approved"}
    assert allowed_chain_statuses_for_json_status("rejected") == {"Rejected"}
    assert allowed_chain_statuses_for_json_status("mystery") == set()


# ---------------------------------------------------------------------------
# Unit tests for storage.fetch_json (HTTP mocked / local store)
# ---------------------------------------------------------------------------


def _gateway_response(status_code=200, payload=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    if payload is not None:
        resp.json.return_value = payload
    else:
        resp.json.side_effect = ValueError("not json")
    resp.text = text
    return resp


def test_fetch_json_from_pinata_gateway_sends_no_jwt(monkeypatch):
    monkeypatch.setenv("PINATA_JWT", "secret-jwt-should-not-go-to-gateway")
    record = {"hello": "ipfs"}
    get_mock = MagicMock(return_value=_gateway_response(200, record))
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert fetch_json(f"ipfs://{CID}") == record
    args, kwargs = get_mock.call_args
    assert args[0] == f"https://gateway.pinata.cloud/ipfs/{CID}"
    headers = kwargs.get("headers") or {}
    assert "Authorization" not in headers
    assert "secret-jwt-should-not-go-to-gateway" not in repr(kwargs)


@pytest.mark.parametrize(
    "gateway_env,expected_url",
    [
        ("https://my-gw.mypinata.cloud", "https://my-gw.mypinata.cloud/ipfs/" + CID),
        ("https://my-gw.mypinata.cloud/", "https://my-gw.mypinata.cloud/ipfs/" + CID),
        ("https://my-gw.mypinata.cloud/ipfs", "https://my-gw.mypinata.cloud/ipfs/" + CID),
    ],
)
def test_fetch_json_gateway_env_override(monkeypatch, gateway_env, expected_url):
    monkeypatch.setenv("PINATA_GATEWAY", gateway_env)
    get_mock = MagicMock(return_value=_gateway_response(200, {"ok": 1}))
    monkeypatch.setattr(storage.requests, "get", get_mock)
    assert fetch_json(f"ipfs://{CID}") == {"ok": 1}
    assert get_mock.call_args.args[0] == expected_url


def test_fetch_json_local_store_and_error_cases(monkeypatch):
    monkeypatch.delenv("PINATA_JWT", raising=False)
    uri = pin_json({"x": 1})
    assert fetch_json(uri) == {"x": 1}

    with pytest.raises(FetchError):
        fetch_json("ipfs://local/does_not_exist")
    with pytest.raises(FetchError):
        fetch_json("ipfs://local/../escape")
    with pytest.raises(FetchError):
        fetch_json("https://example.com/not-ipfs")

    monkeypatch.setattr(
        storage.requests, "get", MagicMock(return_value=_gateway_response(404))
    )
    with pytest.raises(FetchError):
        fetch_json(f"ipfs://{CID}")

    monkeypatch.setattr(
        storage.requests, "get", MagicMock(return_value=_gateway_response(200, [1, 2]))
    )
    with pytest.raises(FetchError):
        fetch_json(f"ipfs://{CID}")


# ---------------------------------------------------------------------------
# Unit tests for chain_client.get_decision (contract call mocked)
# ---------------------------------------------------------------------------


def _readonly_client() -> DecisionLogClient:
    from tests.test_chain_client import FakeSepoliaProvider

    client = DecisionLogClient.__new__(DecisionLogClient)
    client.account = None
    client.w3 = Web3(FakeSepoliaProvider())
    client.chain_id = 11155111
    client.timeout = 5
    client.rpc_url = "https://sepolia.example.invalid"
    client.decision_log_address = CONTRACT_ADDRESS
    artifact = json.loads(chain_client.DEFAULT_ARTIFACT_PATH.read_text(encoding="utf-8"))
    client.contract = client.w3.eth.contract(address=CONTRACT_ADDRESS, abi=artifact["abi"])
    return client


def test_decision_log_client_get_decision_decodes_tuple_and_fields(monkeypatch):
    client = _readonly_client()
    rh_bytes = keccak_decision_hash(_record())
    policy_bytes = Web3.keccak(text="v-policy-001")
    tuple_result = (
        bytes.fromhex(DEAL_ID[2:]),
        rh_bytes,
        1,  # status PendingApproval
        2,  # requiredApprover regional_head
        policy_bytes,
        f"ipfs://{CID}",
        RECORDED_AT,
        0,
        "0x0000000000000000000000000000000000000000",
        0,
        b"\x00" * 32,
        False,
    )
    call_mock = MagicMock(return_value=tuple_result)
    fake_fn = MagicMock()
    fake_fn.return_value.call = call_mock
    client.contract = MagicMock()
    client.contract.functions.getDecision = fake_fn
    monkeypatch.setattr(client, "_lookup_recorder", lambda _d: RECORDER)

    result = client.get_decision(DEAL_ID)
    assert result is not None
    assert result["recordHash"] == Web3.to_hex(rh_bytes)
    assert result["uri"] == f"ipfs://{CID}"
    assert result["status"] == 1 and result["status_label"] == "PendingApproval"
    assert result["recorder"] == RECORDER
    assert result["recordedAt"] == RECORDED_AT

    # End-to-end through verify_decision with real client decoding + local store
    uri = pin_json(_record())
    call_mock.return_value = tuple_result[:5] + (uri,) + tuple_result[6:]
    monkeypatch.setattr(chain_client, "get_decision", client.get_decision)
    assert verify_script.main([DEAL_ID]) == 0


def test_decision_log_client_get_decision_missing_returns_none():
    client = _readonly_client()

    # Case 1: struct zero (recordedAt == 0)
    zero_tuple = (
        bytes.fromhex(DEAL_ID[2:]), b"\x00" * 32, 0, 0, b"\x00" * 32, "",
        0, 0, "0x0000000000000000000000000000000000000000", 0, b"\x00" * 32, False,
    )
    fake_fn = MagicMock()
    fake_fn.return_value.call = MagicMock(return_value=zero_tuple)
    client.contract = MagicMock()
    client.contract.functions.getDecision = fake_fn
    assert client.get_decision(DEAL_ID) is None

    # Case 2: DecisionNotFound custom error revert
    err = ContractLogicError("execution reverted: custom error " + chain_client.DECISION_NOT_FOUND_SELECTOR)
    fake_fn.return_value.call = MagicMock(side_effect=err)
    assert client.get_decision(DEAL_ID) is None


def test_readonly_client_without_private_key_works_for_reads_only(monkeypatch):
    from tests.test_chain_client import FakeSepoliaProvider

    client = DecisionLogClient(
        rpc_url="https://sepolia.example.invalid",
        private_key=None,
        addresses_path=chain_client.DEFAULT_ADDRESSES_PATH,
        artifact_path=chain_client.DEFAULT_ARTIFACT_PATH,
        w3=Web3(FakeSepoliaProvider(chain_id=11155111)),
        require_signer=False,
    )
    assert client.account is None
    with pytest.raises(ChainClientConfigError, match="AGENT_PRIVATE_KEY"):
        client.record_decision({"status": "auto_approved", "policy_version": "v1"})


def test_module_level_get_decision_passes_require_signer_false(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def get_decision(self, deal_id):
            return {"dealId": deal_id}

    monkeypatch.setattr(chain_client, "DecisionLogClient", FakeClient)
    out = chain_client.get_decision(DEAL_ID)
    assert out == {"dealId": DEAL_ID}
    assert captured["require_signer"] is False
