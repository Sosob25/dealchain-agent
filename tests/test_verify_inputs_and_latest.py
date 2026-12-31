"""Offline tests for deal_id forms, sample script output, and --latest verification."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest
import requests
from eth_abi import decode as abi_decode
from web3 import Web3

from agent import chain_client, storage
from agent.chain_client import keccak_decision_hash, to_bytes32
from scripts import verify_decision as verify_script
import scripts.record_sample_decision as sample_script
from tests.test_chain_client import FakeSepoliaProvider, decode_raw_tx

CONTRACT = "0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4"
TEST_PK = "0x" + "11" * 32
RECORDED_AT = 1735689600


@pytest.fixture(autouse=True)
def isolate_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    monkeypatch.delenv("PINATA_JWT", raising=False)
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)

    deployments = tmp_path / "sepolia.json"
    deployments.write_text(
        json.dumps({"chainId": 11155111, "DecisionLog": CONTRACT}), encoding="utf-8"
    )
    monkeypatch.setattr(chain_client, "DEFAULT_ADDRESSES_PATH", deployments)
    monkeypatch.setattr(sample_script, "ROOT", chain_client.ROOT)
    monkeypatch.setattr(sample_script, "load_dotenv", lambda *a, **k: None)

    for method in ("post", "get", "put"):
        monkeypatch.setattr(
            requests,
            method,
            MagicMock(side_effect=AssertionError("network forbidden in tests")),
        )
    return tmp_path


def _form_row_value(out: str) -> str:
    for line in out.splitlines():
        if "| deal_id form used" in line:
            parts = line.split("|")
            return parts[2].strip()
    raise AssertionError(f"deal_id form used row not found in:\n{out}")


def _result_row_value(out: str) -> str:
    for line in out.splitlines():
        if "| RESULT" in line:
            parts = line.split("|")
            return parts[2].strip()
    raise AssertionError(f"RESULT row not found in:\n{out}")


def _on_chain_for(record: dict, uri: str, deal_id_hex: str | None = None) -> dict:
    json_status = ((record or {}).get("policy_decision") or {}).get("status")
    status_map = {"auto_approved": (0, "AutoApproved"), "needs_approval": (1, "PendingApproval"), "rejected": (3, "Rejected")}
    st, st_label = status_map.get(str(json_status), (0, "AutoApproved"))
    return {
        "dealId": deal_id_hex or Web3.to_hex(to_bytes32("unused")),
        "recordHash": Web3.to_hex(keccak_decision_hash(record)),
        "uri": uri,
        "status": st,
        "status_label": st_label,
        "policyVersion": Web3.to_hex(to_bytes32(str(record.get("policy_version", "v-cache-1")))),
        "recorder": "0x54c7e764549003fa1181bde620aede3aa0b367e9",
        "recordedAt": RECORDED_AT,
    }


# ---------------------------------------------------------------------------
# Sample script output -> verify with either deal_id form or --latest
# ---------------------------------------------------------------------------


@pytest.fixture
def real_sample_script(monkeypatch, tmp_path):
    """Run the real sample script with real DecisionLogClient over fake RPC."""
    provider = FakeSepoliaProvider()
    w3 = Web3(provider)
    addresses = tmp_path / "addr.json"
    addresses.write_text(
        json.dumps({"chainId": 11155111, "DecisionLog": CONTRACT}), encoding="utf-8"
    )

    def factory():
        return chain_client.DecisionLogClient(
            rpc_url="https://sepolia.example.invalid",
            private_key=TEST_PK,
            addresses_path=addresses,
            w3=w3,
        )

    monkeypatch.setattr(sample_script, "DecisionLogClient", factory)
    return provider


def test_sample_script_printed_fields_match_contract_calldata_and_verify(
    real_sample_script, monkeypatch, capsys, tmp_path
):
    assert sample_script.main() == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 5
    assert lines[0].startswith("Transaction hash: 0x")
    assert lines[1].startswith("Sepolia Etherscan: https://sepolia.etherscan.io/tx/0x")
    assert lines[2].startswith("Deal ID: ")
    assert lines[3].startswith("Record hash: ")
    assert lines[4].startswith("URI: ipfs://local/")

    deal_part = lines[2][len("Deal ID: "):]
    deal_id_str, deal_id_hex = deal_part.split(" (bytes32: ")
    deal_id_hex = deal_id_hex.rstrip(")")
    printed_hash = lines[3][len("Record hash: "):]
    printed_uri = lines[4][len("URI: "):]

    assert deal_id_str and " " not in deal_id_str
    assert deal_id_hex == Web3.to_hex(to_bytes32(deal_id_str))
    assert len(deal_id_hex) == 66

    # Exact values sent in the recordDecision calldata match the printed values
    _, calldata = decode_raw_tx(real_sample_script.raw_transactions[0])
    d = abi_decode(["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata[4:])
    assert Web3.to_hex(d[0]) == deal_id_hex
    assert Web3.to_hex(d[1]) == printed_hash
    assert d[5] == printed_uri

    # Chain mock behaves like DecisionLog.getDecision (to_bytes32 conversion)
    def fake_get_decision(arg):
        if Web3.to_hex(to_bytes32(arg)) == deal_id_hex:
            # Load the local cached record so the mock matches the real policy version/status.
            from agent import storage as _storage
            local = None
            try:
                candidates = list(_storage.local_store_dir().glob('*.json'))
            except Exception:
                candidates = []
            for c in candidates:
                try:
                    import json as _json
                    obj = _json.loads(c.read_text(encoding='utf-8'))
                except Exception:
                    continue
                from agent.chain_client import keccak_decision_hash as _k
                from web3 import Web3 as _W3
                if _W3.to_hex(_k(obj)).lower() == str(printed_hash).lower():
                    local = obj
                    break
            pv = local.get("policy_version") if isinstance(local, dict) else None
            pv_hex = Web3.to_hex(to_bytes32(str(pv))) if pv else ("0x" + "00" * 32)
            json_status = ((local or {}).get("policy_decision") or {}).get("status")
            status_map = {"auto_approved": (0, "AutoApproved"), "needs_approval": (1, "PendingApproval"), "rejected": (3, "Rejected")}
            st, st_label = status_map.get(str(json_status), (0, "AutoApproved"))
            return {
                "recordHash": printed_hash,
                "uri": printed_uri,
                "status": st,
                "status_label": st_label,
                "policyVersion": pv_hex,
                "recorder": "0x54c7e764549003fa1181bde620aede3aa0b367e9",
                "recordedAt": RECORDED_AT,
            }
        return None

    monkeypatch.setattr(chain_client, "get_decision", fake_get_decision)

    # 1. Verify using the original string deal_id form (real local fetch)
    assert verify_script.main([deal_id_str]) == 0
    out_str = capsys.readouterr().out
    assert _result_row_value(out_str) == "PASS"
    assert _form_row_value(out_str) == "original deal_id string"

    # 2. Verify using the 0x bytes32 form (real local fetch)
    assert verify_script.main([deal_id_hex]) == 0
    out_hex = capsys.readouterr().out
    assert _result_row_value(out_hex) == "PASS"
    assert _form_row_value(out_hex) == "0x bytes32 value"

    # 3. Verify --latest finds the file just written by pin_json in data store
    assert verify_script.main(["--latest"]) == 0
    out_latest = capsys.readouterr().out
    assert _result_row_value(out_latest) == "PASS"
    assert str(tmp_path / "decisions") in out_latest


def test_sample_script_prints_nothing_extra_on_failure(monkeypatch, capsys):
    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    assert sample_script.main() == 1
    captured = capsys.readouterr()
    assert "Deal ID:" not in captured.out
    assert "Record hash:" not in captured.out
    assert "Error:" in captured.err


# ---------------------------------------------------------------------------
# verify_decision: string vs 0x bytes32 forms (chain and fetch both mocked)
# ---------------------------------------------------------------------------


def test_verify_string_and_bytes32_forms_print_which_form_used(monkeypatch, capsys):
    label = "my-original-deal-42"
    expected_b32_hex = Web3.to_hex(to_bytes32(label))
    record = {"policy_version": "v1", "policy_decision": {"status": "auto_approved"}, "deal": {"amount": 100}}

    decision = {
        "recordHash": Web3.to_hex(keccak_decision_hash(record)),
        "uri": f"ipfs://{'QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG'}",
        "status": 0,
        "status_label": "AutoApproved",
        "policyVersion": Web3.to_hex(to_bytes32(record["policy_version"])),
        "recorder": "0x54c7e764549003fa1181bde620aede3aa0b367e9",
        "recordedAt": RECORDED_AT,
    }

    get_mock = MagicMock(return_value=decision)
    fetch_mock = MagicMock(return_value=record)
    monkeypatch.setattr(chain_client, "get_decision", get_mock)
    monkeypatch.setattr(storage, "fetch_json", fetch_mock)

    # Original string form
    assert verify_script.main([label]) == 0
    out = capsys.readouterr().out
    assert _result_row_value(out) == "PASS"
    assert _form_row_value(out) == "original deal_id string"
    assert expected_b32_hex in out
    get_mock.assert_called_with(label)

    # 0x bytes32 form
    assert verify_script.main([expected_b32_hex]) == 0
    out = capsys.readouterr().out
    assert _result_row_value(out) == "PASS"
    assert _form_row_value(out) == "0x bytes32 value"
    assert expected_b32_hex in out
    get_mock.assert_called_with(expected_b32_hex)
    assert fetch_mock.call_count == 2


def test_verify_missing_decision_still_shows_form_used(monkeypatch, capsys):
    monkeypatch.setattr(chain_client, "get_decision", MagicMock(return_value=None))
    fetch_mock = MagicMock()
    monkeypatch.setattr(storage, "fetch_json", fetch_mock)

    assert verify_script.main(["no-such-deal-label"]) == 1
    out = capsys.readouterr().out
    assert _result_row_value(out) == "FAIL"
    assert _form_row_value(out) == "original deal_id string"
    fetch_mock.assert_not_called()


# ---------------------------------------------------------------------------
# --latest behaviour
# ---------------------------------------------------------------------------


def test_latest_picks_most_recent_file_by_mtime(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PINATA_JWT", raising=False)
    store_dir = tmp_path / "decisions"
    store_dir.mkdir()

    rec_a = {"name": "record-alpha", "policy_version": "v1", "policy_decision": {"status": "auto_approved"}}
    rec_b = {"name": "record-beta", "policy_version": "v2", "policy_decision": {"status": "auto_approved"}}
    uri_a = storage.pin_json(rec_a)
    uri_b = storage.pin_json(rec_b)
    path_a = store_dir / f"{uri_a.removeprefix('ipfs://local/')}.json"
    path_b = store_dir / f"{uri_b.removeprefix('ipfs://local/')}.json"
    assert path_a.exists() and path_b.exists()

    # Set explicit mtimes: rec_b newer than rec_a
    os.utime(path_a, (1_700_000_000, 1_700_000_000))
    os.utime(path_b, (1_800_000_000, 1_800_000_000))

    # Chain holds rec_b's decision, keyed by rec_b's embedded-free default dealId
    rec_b_deal_hex = Web3.to_hex(
        Web3.keccak(b"dealchain:dealId:" + keccak_decision_hash(rec_b))
    )
    on_chain_b = _on_chain_for(rec_b, uri_b, rec_b_deal_hex)

    def fake_chain(arg):
        # Only rec_b's on-chain record exists
        if arg == rec_b_deal_hex or to_bytes32(arg) == to_bytes32(rec_b_deal_hex):
            return on_chain_b
        return None

    monkeypatch.setattr(chain_client, "get_decision", fake_chain)

    # --latest picks rec_b -> PASS
    assert verify_script.main(["--latest"]) == 0
    out = capsys.readouterr().out
    assert _result_row_value(out) == "PASS"
    assert str(path_b) in out and str(path_a) not in out

    # Now make rec_a most recent -> --latest selects rec_a, which is NOT the one on chain
    os.utime(path_a, (1_900_000_000, 1_900_000_000))
    assert verify_script.main(["--latest"]) == 1
    out = capsys.readouterr().out
    assert _result_row_value(out) == "FAIL"
    assert str(path_a) in out

    # Swap back mtimes -> PASS again
    os.utime(path_b, (2_000_000_000, 2_000_000_000))
    assert verify_script.main(["--latest"]) == 0
    assert _result_row_value(capsys.readouterr().out) == "PASS"


def test_latest_with_mocked_fetch_and_tamper(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PINATA_JWT", raising=False)
    store_dir = tmp_path / "decisions"
    uri_old = storage.pin_json({"tag": "old", "policy_version": "v1"})
    uri_mid = storage.pin_json({"tag": "new", "policy_version": "v1"})

    # Give embedded string deal_id so lookup uses the original string form
    rec_with_id = {"tag": "embedded", "policy_version": "v9", "deal_id": "embedded-deal-7", "policy_decision": {"status": "needs_approval"}}
    uri_embedded = storage.pin_json(rec_with_id)

    # Explicit mtimes so ordering is deterministic regardless of FS resolution
    for idx, uri in enumerate((uri_old, uri_mid, uri_embedded)):
        p = store_dir / f"{uri.removeprefix('ipfs://local/')}.json"
        os.utime(p, (1_700_000_000 + idx * 100, 1_700_000_000 + idx * 100))

    latest_path = verify_script.find_latest_local_file()
    assert latest_path is not None
    assert latest_path.name == f"{uri_embedded.removeprefix('ipfs://local/')}.json"
    latest_json = json.loads(latest_path.read_text(encoding="utf-8"))
    assert latest_json["tag"] == "embedded"
    embedded_uri = f"ipfs://local/{latest_path.stem}"

    decision = {
        "recordHash": Web3.to_hex(keccak_decision_hash(latest_json)),
        "uri": embedded_uri,
        "status": 1,
        "status_label": "PendingApproval",
        "policyVersion": Web3.to_hex(to_bytes32(str(latest_json.get("policy_version", "v9")))),
        "recorder": "0x54c7e764549003fa1181bde620aede3aa0b367e9",
        "recordedAt": RECORDED_AT,
    }
    get_mock = MagicMock(return_value=decision)
    fetch_mock = MagicMock(return_value=latest_json)
    monkeypatch.setattr(chain_client, "get_decision", get_mock)
    monkeypatch.setattr(storage, "fetch_json", fetch_mock)

    assert verify_script.main(["--latest"]) == 0
    out = capsys.readouterr().out
    assert _result_row_value(out) == "PASS"
    get_mock.assert_called_once_with("embedded-deal-7")
    fetch_mock.assert_called_once_with(embedded_uri)

    assert verify_script.main(["--latest", "--tamper"]) == 1
    assert _result_row_value(capsys.readouterr().out) == "FAIL"


def test_latest_empty_store_fails_cleanly(tmp_path, capsys):
    assert verify_script.main(["--latest"]) == 1
    out = capsys.readouterr().out
    assert _result_row_value(out) == "FAIL"
    assert "no JSON decision files" in out
    assert "Traceback" not in out
    assert "Etherscan" in out


def test_argument_combination_errors_return_1(monkeypatch, capsys):
    monkeypatch.setattr(chain_client, "get_decision", MagicMock())
    assert verify_script.main([]) == 1
    assert "RESULT" in capsys.readouterr().out
    assert verify_script.main(["--latest", "0x" + "11" * 32]) == 1
    assert "FAIL" in capsys.readouterr().out
    chain_client.get_decision.assert_not_called()
