"""Offline tests for local record cache, gateway fallback order, and TLS settings."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
import requests
from web3 import Web3

from agent import chain_client, storage
from agent.audit import canonical_json
from agent.chain_client import keccak_decision_hash, to_bytes32
from agent.storage import FetchError, fetch_json, pin_json
from scripts import verify_decision as verify_script

DEAL_ID_LABEL = "cache-demo-deal-1"
DEAL_ID_HEX = Web3.to_hex(to_bytes32(DEAL_ID_LABEL))
CONTRACT = "0xB4F7c6E2e003F9A1760c411b9E1467D547A051b4"
CID_V1 = "bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
CID_V0 = "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG"
CUSTOM_GW = "https://custom-gw.example"
RECORDED_AT = 1735689600
SECRET_JWT = "super-secret-pinata-jwt-for-cache-tests"


@pytest.fixture(autouse=True)
def offline_isolated_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    monkeypatch.delenv("PINATA_JWT", raising=False)
    monkeypatch.delenv("PINATA_GATEWAY", raising=False)
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)

    deployments = tmp_path / "sepolia.json"
    deployments.write_text(
        json.dumps({"chainId": 11155111, "DecisionLog": CONTRACT}), encoding="utf-8"
    )
    monkeypatch.setattr(chain_client, "DEFAULT_ADDRESSES_PATH", deployments)

    # Block all real HTTP by default; individual tests install explicit mocks.
    for method in ("get", "post", "put"):
        monkeypatch.setattr(
            requests,
            method,
            MagicMock(side_effect=AssertionError(f"unexpected real HTTP {method}")),
        )
    return tmp_path


def _record() -> dict:
    return {
        "policy_version": "v-cache-1",
        "policy_decision": {"status": "auto_approved"},
        "deal": {"partner_id": "P001", "amount_usd": 1234.5, "note": "cafAc"},
        "timestamp": "2025-01-01T00:00:00+00:00",
    }


def _mock_resp(status_code: int = 200, payload=None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    if payload is not None:
        resp.json.return_value = payload
        resp.text = json.dumps(payload)
    else:
        resp.json.side_effect = ValueError("not json")
        resp.text = "<html>error</html>"
    return resp


def _chain_decision(record: dict, uri: str) -> dict:
    return {
        "dealId": DEAL_ID_HEX,
        "recordHash": Web3.to_hex(keccak_decision_hash(record)),
        "uri": uri,
        "status": 0,
        "status_label": "AutoApproved",
        "policyVersion": Web3.to_hex(to_bytes32(str(record.get("policy_version", "v-cache-1")))),
        "recorder": "0x54c7e764549003fa1181bde620aede3aa0b367e9",
        "recordedAt": RECORDED_AT,
    }


def _row_value(out: str, key: str) -> str:
    for line in out.splitlines():
        if line.startswith("|"):
            parts = line.split("|")
            if len(parts) >= 3 and parts[1].strip() == key:
                return parts[2].strip()
    raise AssertionError(f"Row {key!r} not found in:\n{out}")


# ---------------------------------------------------------------------------
# pin_json local cache behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cid", [CID_V1, CID_V0])
def test_pin_json_pinata_caches_canonical_json_by_cid(monkeypatch, tmp_path, cid):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    post_mock = MagicMock(return_value=_mock_resp(200, {"IpfsHash": cid}))
    monkeypatch.setattr(storage.requests, "post", post_mock)

    record = _record()
    uri = pin_json(record)
    assert uri == f"ipfs://{cid}"

    cache_file = tmp_path / "decisions" / f"{cid}.json"
    assert cache_file.is_file()
    assert cache_file.read_bytes() == canonical_json(record).encode("utf-8")
    assert json.loads(cache_file.read_text(encoding="utf-8")) == record

    # Pinning request itself also keeps TLS verification on (never verify=False)
    _, post_kwargs = post_mock.call_args
    assert post_kwargs.get("verify", True) is True


def test_pin_json_cache_only_after_successful_pin(monkeypatch, tmp_path):
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    store_dir = tmp_path / "decisions"

    monkeypatch.setattr(
        storage.requests, "post", MagicMock(return_value=_mock_resp(401, {"error": "bad token"}))
    )
    with pytest.raises(storage.PinningError):
        pin_json(_record())
    assert not (store_dir / f"{CID_V1}.json").exists()

    monkeypatch.setattr(
        storage.requests,
        "post",
        MagicMock(side_effect=requests.ConnectionError("network down")),
    )
    with pytest.raises(storage.PinningError):
        pin_json(_record())
    assert not (store_dir / f"{CID_V1}.json").exists()

    # Now succeed -> cache file appears
    monkeypatch.setattr(
        storage.requests, "post", MagicMock(return_value=_mock_resp(200, {"IpfsHash": CID_V1}))
    )
    pin_json(_record())
    assert (store_dir / f"{CID_V1}.json").is_file()


def test_pin_json_local_fallback_still_caches_by_hash(tmp_path):
    uri = pin_json(_record())
    digest = uri.removeprefix("ipfs://local/")
    f = tmp_path / "decisions" / f"{digest}.json"
    assert f.is_file()
    assert f.read_bytes() == canonical_json(_record()).encode("utf-8")


def test_decisions_dir_is_gitignored():
    gitignore = (storage.ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    patterns = {line.strip() for line in gitignore}
    assert "data/decisions/" in patterns or "data/decisions" in patterns


# ---------------------------------------------------------------------------
# verify_decision resolution order & source row
# ---------------------------------------------------------------------------


def test_verify_resolves_from_local_cache_by_cid_without_http(monkeypatch, capsys):
    record = _record()
    store_dir = storage.local_store_dir()
    store_dir.mkdir(parents=True, exist_ok=True)
    (store_dir / f"{CID_V1}.json").write_text(canonical_json(record), encoding="utf-8")

    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )
    get_mock = MagicMock(side_effect=AssertionError("gateway must not be called on cache hit"))
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert verify_script.main([DEAL_ID_LABEL]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "RESULT") == "PASS"
    assert _row_value(out, "source") == "local cache"
    get_mock.assert_not_called()


def test_verify_resolves_from_local_cache_by_recordhash_without_http(monkeypatch, capsys):
    record = _record()
    record_hash_hex = Web3.to_hex(keccak_decision_hash(record))  # 0x...
    rh_no0x = record_hash_hex[2:]

    # Only a <recordHash>.json file exists (no <CID>.json); uri points to CID on IPFS.
    store_dir = storage.local_store_dir()
    store_dir.mkdir(parents=True, exist_ok=True)
    (store_dir / f"{rh_no0x}.json").write_text(canonical_json(record), encoding="utf-8")

    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )
    get_mock = MagicMock(side_effect=AssertionError("gateway must not be called"))
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert verify_script.main([DEAL_ID_HEX]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "RESULT") == "PASS"
    assert _row_value(out, "source") == "local cache"
    get_mock.assert_not_called()


def test_pin_then_verify_uses_cache_not_gateways_even_with_jwt_set(monkeypatch, capsys):
    record = _record()
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    monkeypatch.setattr(
        storage.requests, "post", MagicMock(return_value=_mock_resp(200, {"IpfsHash": CID_V0}))
    )
    uri = pin_json(record)
    monkeypatch.setenv("PINATA_GATEWAY", CUSTOM_GW)

    monkeypatch.setattr(
        chain_client, "get_decision", MagicMock(return_value=_chain_decision(record, uri))
    )
    get_mock = MagicMock(side_effect=AssertionError("cache should satisfy verification"))
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert verify_script.main([DEAL_ID_LABEL]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "source") == "local cache"
    assert SECRET_JWT not in out
    get_mock.assert_not_called()


def test_verify_cache_miss_uses_pinata_gateway_env_first(monkeypatch, capsys):
    monkeypatch.setenv("PINATA_GATEWAY", CUSTOM_GW)
    monkeypatch.setenv("PINATA_JWT", SECRET_JWT)
    record = _record()

    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )
    get_mock = MagicMock(return_value=_mock_resp(200, record))
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert verify_script.main([DEAL_ID_LABEL]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "RESULT") == "PASS"
    assert _row_value(out, "source") == CUSTOM_GW
    assert SECRET_JWT not in out

    get_mock.assert_called_once()
    args, kwargs = get_mock.call_args
    assert args[0] == f"{CUSTOM_GW}/ipfs/{CID_V1}"
    assert kwargs.get("verify", True) is True  # TLS verification enabled
    headers = kwargs.get("headers") or {}
    assert "Authorization" not in headers
    assert SECRET_JWT not in repr(kwargs)


def test_gateway_fallback_order_custom_then_pinata_then_ipfsio_stops_before_dweb(
    monkeypatch, capsys
):
    monkeypatch.setenv("PINATA_GATEWAY", CUSTOM_GW)
    record = _record()
    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )

    calls: list[tuple[str, dict]] = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.startswith(CUSTOM_GW):
            raise requests.ConnectionError("custom gateway unreachable")
        if url.startswith("https://gateway.pinata.cloud"):
            return _mock_resp(502)
        if url.startswith("https://ipfs.io"):
            return _mock_resp(200, record)
        raise AssertionError(f"unexpected extra gateway call: {url}")

    monkeypatch.setattr(storage.requests, "get", fake_get)

    assert verify_script.main([DEAL_ID_LABEL]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "RESULT") == "PASS"
    assert _row_value(out, "source") == "https://ipfs.io"

    expected_urls = [
        f"{CUSTOM_GW}/ipfs/{CID_V1}",
        f"https://gateway.pinata.cloud/ipfs/{CID_V1}",
        f"https://ipfs.io/ipfs/{CID_V1}",
    ]
    assert [u for u, _ in calls] == expected_urls
    for _, kwargs in calls:
        assert kwargs.get("verify", True) is True
        assert "Authorization" not in (kwargs.get("headers") or {})


def test_default_gateway_order_pinata_then_ipfsio_then_dweb_without_custom_env(
    monkeypatch, capsys
):
    record = _record()
    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        assert kwargs.get("verify", True) is True
        if url.startswith("https://gateway.pinata.cloud"):
            raise requests.Timeout("pinata gateway timed out")
        if url.startswith("https://ipfs.io"):
            return _mock_resp(200, None)  # non-JSON body
        if url.startswith("https://dweb.link"):
            return _mock_resp(200, record)
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(storage.requests, "get", fake_get)

    assert verify_script.main([DEAL_ID_LABEL]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "RESULT") == "PASS"
    assert _row_value(out, "source") == "https://dweb.link"
    assert calls == [
        f"https://gateway.pinata.cloud/ipfs/{CID_V1}",
        f"https://ipfs.io/ipfs/{CID_V1}",
        f"https://dweb.link/ipfs/{CID_V1}",
    ]


def test_pinata_gateway_matching_default_is_deduplicated(monkeypatch):
    monkeypatch.setenv("PINATA_GATEWAY", "https://gateway.pinata.cloud/")
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        if url.startswith("https://gateway.pinata.cloud"):
            return _mock_resp(404)
        return _mock_resp(200, {"ok": True})

    monkeypatch.setattr(storage.requests, "get", fake_get)

    assert fetch_json(f"ipfs://{CID_V1}") == {"ok": True}
    pinata_calls = [u for u in calls if "gateway.pinata.cloud" in u]
    assert len(pinata_calls) == 1
    assert calls == [
        f"https://gateway.pinata.cloud/ipfs/{CID_V1}",
        f"https://ipfs.io/ipfs/{CID_V1}",
    ]


def test_all_gateways_fail_fails_cleanly_in_order(monkeypatch, capsys):
    monkeypatch.setenv("PINATA_GATEWAY", CUSTOM_GW)
    record = _record()
    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        assert kwargs.get("verify", True) is True
        return _mock_resp(404)

    monkeypatch.setattr(storage.requests, "get", fake_get)

    assert verify_script.main([DEAL_ID_LABEL]) == 1
    out = capsys.readouterr().out
    assert _row_value(out, "RESULT") == "FAIL"
    assert _row_value(out, "source") == "none (not found in local cache or gateways)"
    assert "Traceback" not in out
    assert [u for u in calls] == [
        f"{CUSTOM_GW}/ipfs/{CID_V1}",
        f"https://gateway.pinata.cloud/ipfs/{CID_V1}",
        f"https://ipfs.io/ipfs/{CID_V1}",
        f"https://dweb.link/ipfs/{CID_V1}",
    ]


def test_corrupted_local_cache_record_fails_hash_check_without_silent_overwrite(
    monkeypatch, capsys
):
    """Cache file exists but has different content -> source=local cache, FAIL."""
    store_dir = storage.local_store_dir()
    store_dir.mkdir(parents=True, exist_ok=True)
    wrong_record = {"policy_version": "evil", "tampered": True}
    (store_dir / f"{CID_V1}.json").write_text(
        canonical_json(wrong_record), encoding="utf-8"
    )

    record = _record()
    monkeypatch.setattr(
        chain_client,
        "get_decision",
        MagicMock(return_value=_chain_decision(record, f"ipfs://{CID_V1}")),
    )
    get_mock = MagicMock()
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert verify_script.main([DEAL_ID_LABEL]) == 1
    out = capsys.readouterr().out
    assert _row_value(out, "source") == "local cache"
    assert _row_value(out, "hash match") == "no"
    assert _row_value(out, "RESULT") == "FAIL"
    get_mock.assert_not_called()


def test_ipfs_local_uri_resolves_from_local_store_with_local_cache_source(monkeypatch, capsys):
    record = _record()
    uri = pin_json(record)
    monkeypatch.setattr(
        chain_client, "get_decision", MagicMock(return_value=_chain_decision(record, uri))
    )
    get_mock = MagicMock(side_effect=AssertionError("no gateway needed"))
    monkeypatch.setattr(storage.requests, "get", get_mock)

    assert verify_script.main([DEAL_ID_LABEL]) == 0
    out = capsys.readouterr().out
    assert _row_value(out, "source") == "local cache"
    get_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Safety & TLS invariants
# ---------------------------------------------------------------------------


def test_cache_lookup_and_fetch_reject_path_traversal(tmp_path):
    outside = tmp_path / "secret.json"
    outside.write_text('{"secret": true}', encoding="utf-8")

    assert storage.read_local_cache(uri="ipfs://../secret") is None
    assert storage.read_local_cache(uri="ipfs://../../secret") is None
    assert storage.read_local_cache(record_hash="../../secret") is None

    with pytest.raises(FetchError):
        fetch_json("ipfs://local/../secret")
    with pytest.raises(FetchError):
        fetch_json("ipfs://local/../../secret")


def test_modules_never_disable_tls_globally():
    import os

    src_storage = (storage.ROOT / "agent" / "storage.py").read_text(encoding="utf-8")
    src_verify = (storage.ROOT / "scripts" / "verify_decision.py").read_text(encoding="utf-8")
    for src in (src_storage, src_verify):
        assert "verify=False" not in src.replace(" ", "")
        assert "PYTHONHTTPSVERIFY" not in src
        assert "ssl._create_unverified_context" not in src
    assert os.environ.get("PYTHONHTTPSVERIFY", "1") != "0"
