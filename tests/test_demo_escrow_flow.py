"""Offline tests for scripts/demo_escrow_flow.py and the grant-escrow-roles.ts script."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

from agent import chain_client, storage
from agent.audit import build_decision_record, record_hash
from agent.chain_client import (
    EscrowClient,
    format_usdc,
    keccak_decision_hash,
    to_bytes32,
)
from agent.models import DealIntent, MilestoneIntent
from agent.policy import CheckResult, PolicyDecision
from scripts import demo_escrow_flow as demo_script
from tests.escrow_fakes import FakeEscrowProvider

TEST_PK = "0x" + "22" * 32
PAYER_PK = "0x" + "33" * 32
PARTNER_PK = "0x" + "44" * 32
DEPLOYER_PK = "0x" + "55" * 32

AGENT_ADDR = Account.from_key(bytes.fromhex("22" * 32)).address
PAYER_ADDR = Account.from_key(bytes.fromhex("33" * 32)).address
PARTNER_ADDR = Web3.to_checksum_address("0x" + "77" * 20)
COMPANY_ADDR = Web3.to_checksum_address("0x" + "88" * 20)
DEPLOYER_ADDR = Account.from_key(bytes.fromhex("55" * 32)).address


@pytest.fixture
def demo_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    store_dir = tmp_path / "decisions"
    store_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(store_dir))
    for var in (
        "AGENT_PRIVATE_KEY",
        "PAYER_PRIVATE_KEY",
        "PINATA_JWT",
        "PINATA_GATEWAY",
        "COMPANY_TREASURY_ADDRESS",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AGENT_PRIVATE_KEY", TEST_PK)
    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")

    provider = FakeEscrowProvider(DEPLOYER_ADDR)
    addresses_path = tmp_path / "sepolia.json"
    addresses_path.write_text(
        json.dumps({"chainId": 11155111, **provider.state.addresses}),
        encoding="utf-8",
    )
    w3 = Web3(provider)

    real_escrow_cls = EscrowClient

    def escrow_factory(*args, **kwargs):
        kwargs.setdefault("w3", w3)
        kwargs.setdefault("addresses_path", addresses_path)
        kwargs.setdefault("rpc_url", "https://sepolia.example.invalid")
        return real_escrow_cls(*args, **kwargs)

    monkeypatch.setattr(demo_script, "EscrowClient", escrow_factory)

    real_get_decision = chain_client.get_decision

    def get_decision_proxy(deal_id, **kwargs):
        kwargs.setdefault("w3", w3)
        kwargs.setdefault("addresses_path", addresses_path)
        return real_get_decision(deal_id, **kwargs)

    monkeypatch.setattr(chain_client, "get_decision", get_decision_proxy)

    # Guard: no real HTTP traffic allowed in demo tests.
    import requests
    from unittest.mock import MagicMock

    for method in ("get", "post"):
        monkeypatch.setattr(
            requests,
            method,
            MagicMock(side_effect=AssertionError(f"unexpected HTTP {method}")),
        )

    return {
        "provider": provider,
        "w3": w3,
        "addresses_path": addresses_path,
        "store_dir": store_dir,
        "tmp_path": tmp_path,
    }


def seed_local_and_chain_decision(
    env: dict,
    deal_id_label: str,
    *,
    status: int = 0,
    partner_share_pct: float = 15.0,
    value_usd: float = 50_000.0,
    percents: tuple[int, ...] = (60, 40),
    mtime_offset: float = 0.0,
) -> tuple[dict, str, str]:
    milestones = [
        MilestoneIntent(no=i + 1, description=f"Stage {i + 1}", percent=p)
        for i, p in enumerate(percents)
    ]
    intent = DealIntent(
        account_id="ACCT-DEMO",
        partner_id="PARTNER-DEMO",
        value_usd=value_usd,
        discount_pct=4.0,
        partner_share_pct=partner_share_pct,
        milestones=milestones,
    )
    decision = PolicyDecision(
        status="auto_approved" if status == 0 else "needs_approval",
        required_approver="none" if status == 0 else "regional_head",
        checks=[CheckResult(rule="demo", passed=True, severity="info", detail="demo")],
        violations=[],
        policy_version="demo-policy-v1",
    )
    record = build_decision_record(intent, decision)
    record["record_hash"] = record_hash(record)
    record["deal_id"] = deal_id_label

    uri = storage.pin_json(record)
    deal_id_bytes = to_bytes32(deal_id_label)
    record_hash_hex = Web3.to_hex(keccak_decision_hash(record))

    # Pinata/local pin file lives at <hash-or-cid>.json in store_dir.
    store_dir: Path = env["store_dir"]
    files = list(store_dir.glob("*.json"))
    latest_file = max(files, key=lambda p: p.stat().st_mtime_ns)
    if mtime_offset:
        ts = latest_file.stat().st_mtime + mtime_offset
        os.utime(latest_file, (ts, ts))

    env["provider"].state.seed_decision(
        deal_id_bytes,
        status=status,
        uri=uri,
        record_hash=keccak_decision_hash(record),
    )
    return record, uri, record_hash_hex


# ---------------------------------------------------------------------------
# Happy path & input modes
# ---------------------------------------------------------------------------


def test_demo_happy_path_latest_with_default_addresses(demo_env, capsys, caplog):
    provider = demo_env["provider"]
    state = provider.state
    # Grant agent roles on DealEscrow; RevenueShare ESCROW_ROLE for DealEscrow is prewired.
    state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)

    # Two local decisions: an older one and the latest one. Only latest should run.
    seed_local_and_chain_decision(
        demo_env, "demo-older-deal", value_usd=10_000, mtime_offset=-100.0
    )
    seed_local_and_chain_decision(
        demo_env, "demo-latest-deal", value_usd=50_000, partner_share_pct=20.0,
        percents=(40, 35, 25), mtime_offset=10.0,
    )

    with caplog.at_level(logging.DEBUG):
        rc = demo_script.main([])
    assert rc == 0

    older_deal = state.deals.get(to_bytes32("demo-older-deal"))
    assert older_deal is None  # older decision not touched

    latest_b32 = to_bytes32("demo-latest-deal")
    deal = state.deals.get(latest_b32)
    assert deal is not None
    assert deal["totalAmount"] == 50_000_000_000
    assert deal["milestoneBps"] == [4000, 3500, 2500]
    assert deal["payer"] == AGENT_ADDR  # default payer = agent wallet
    assert deal["funded"] is True and deal["fundedAmount"] == 50_000_000_000
    assert deal["releasedCount"] == 1 and deal["released"][0] is True
    assert deal["releasedTotal"] == 20_000_000_000  # 40% of 50,000

    partner_addr = demo_script.deterministic_address("dealchain:partner:PARTNER-DEMO")
    company_addr = demo_script.deterministic_address("dealchain:company:treasury")
    # Split: 20% partner / 80% company of 20,000 mUSDC = 4,000 and 16,000 mUSDC.
    assert state.withdrawable[partner_addr.lower()] == 4_000_000_000
    assert state.withdrawable[company_addr.lower()] == 16_000_000_000
    assert state.withdrawable_deal[(latest_b32, partner_addr.lower())] == 4_000_000_000
    assert state.withdrawable_deal[(latest_b32, company_addr.lower())] == 16_000_000_000

    captured = capsys.readouterr()
    out = captured.out
    assert "Balances before and after milestone release" in out
    assert "Partner: RevenueShare withdrawable (this deal)" in out
    assert "Company: RevenueShare withdrawable (this deal)" in out
    assert "4,000" in out or "4000.000000" in out
    assert "16000.000000" in out
    assert "+4000.000000" in out and "+16000.000000" in out

    # Etherscan link printed for every transaction (inline + summary list).
    assert len(provider.sent_txs) >= 4  # mint, createDeal, approve, fund, confirmMilestone -> 5
    sent_hashes = {t["hash"] for t in provider.sent_txs}
    for tx in provider.sent_txs:
        link = f"https://sepolia.etherscan.io/tx/{tx['hash']}"
        assert tx["hash"] in out
        assert link in out
    assert out.count("https://sepolia.etherscan.io/tx/0x") >= 2 * len(sent_hashes)

    for pk in (TEST_PK, PAYER_PK, PARTNER_PK):
        assert pk not in out and pk not in captured.err and pk[2:] not in out
    assert TEST_PK not in caplog.text


def test_demo_deal_id_string_and_bytes32_with_explicit_addresses(demo_env, capsys):
    provider = demo_env["provider"]
    provider.state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    provider.state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)

    label = "explicit-deal-string-id"
    seed_local_and_chain_decision(demo_env, label, value_usd=20_000, partner_share_pct=10.0)

    rc = demo_script.main(
        [
            "--deal-id",
            label,
            "--partner-address",
            PARTNER_ADDR,
            "--company-address",
            COMPANY_ADDR,
        ]
    )
    assert rc == 0
    b32 = to_bytes32(label)
    deal = provider.state.deals[b32]
    assert deal["releasedCount"] == 1
    # Milestone 1 = 60% of 20,000 = 12,000; partner 10% = 1,200; company 90% = 10,800.
    assert provider.state.withdrawable[PARTNER_ADDR.lower()] == 1_200_000_000
    assert provider.state.withdrawable[COMPANY_ADDR.lower()] == 10_800_000_000

    # Second invocation by 0x bytes32 on a fresh deal id.
    label2 = "explicit-bytes32-target"
    seed_local_and_chain_decision(demo_env, label2, value_usd=10_000)
    b32_hex = Web3.to_hex(to_bytes32(label2))
    rc2 = demo_script.main(["--deal-id", b32_hex])
    assert rc2 == 0
    assert to_bytes32(b32_hex) in provider.state.deals

    out = capsys.readouterr().out
    assert TEST_PK not in out


def test_demo_insufficient_payer_usdc_with_skip_mint_fails_cleanly(demo_env, capsys):
    provider = demo_env["provider"]
    provider.state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    provider.state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)
    seed_local_and_chain_decision(demo_env, "skip-mint-deal", value_usd=50_000)

    # Agent has 0 mUSDC; --skip-mint prevents faucet top-up.
    assert demo_script.main(["--skip-mint"]) == 1
    assert provider.state.deals == {}  # mint step failed before createDeal
    captured = capsys.readouterr()
    assert "--skip-mint" in captured.err
    assert TEST_PK not in captured.err


# ---------------------------------------------------------------------------
# Preflight failures (no transactions sent)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing_role", ["DEAL_MANAGER_ROLE", "CONFIRMER_ROLE"])
def test_demo_missing_roles_stops_before_any_tx_and_prints_grant_command(
    demo_env, capsys, missing_role
):
    provider = demo_env["provider"]
    state = provider.state
    for role in ("DEAL_MANAGER_ROLE", "CONFIRMER_ROLE"):
        if role != missing_role:
            state.grant_role("DealEscrow", role, AGENT_ADDR)

    seed_local_and_chain_decision(demo_env, "role-gate-deal")

    rc = demo_script.main([])
    assert rc == 1
    assert provider.sent_txs == []  # zero on-chain writes attempted

    captured = capsys.readouterr()
    assert "MISSING" in captured.out
    assert missing_role in captured.err
    assert "scripts/grant-escrow-roles.ts" in captured.err
    assert "--network sepolia" in captured.err
    assert TEST_PK not in captured.out and TEST_PK not in captured.err


def test_demo_unapproved_decision_stops_before_tx(demo_env, capsys):
    provider = demo_env["provider"]
    provider.state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    provider.state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)

    seed_local_and_chain_decision(demo_env, "pending-demo-deal", status=1)

    rc = demo_script.main([])
    assert rc == 1
    assert provider.sent_txs == []
    out = capsys.readouterr().out
    assert "DecisionLog.isApproved(dealId)" in out
    assert "AutoApproved or Approved" in out


def test_demo_payer_address_requires_payer_key(demo_env, capsys, monkeypatch):
    provider = demo_env["provider"]
    provider.state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    provider.state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)
    seed_local_and_chain_decision(demo_env, "separate-payer-deal")

    rc = demo_script.main(["--payer-address", PAYER_ADDR])
    assert rc == 1
    err = capsys.readouterr().err
    assert "PAYER_PRIVATE_KEY" in err
    assert provider.sent_txs == []

    # Supplying PAYER_PRIVATE_KEY via env runs fund with payer's signature.
    monkeypatch.setenv("PAYER_PRIVATE_KEY", PAYER_PK)
    rc2 = demo_script.main(["--payer-address", PAYER_ADDR])
    assert rc2 == 0
    deal = provider.state.deals[to_bytes32("separate-payer-deal")]
    assert deal["payer"] == PAYER_ADDR and deal["funded"] is True
    fund_txs = [t for t in provider.sent_txs if t["function"] == "fund"]
    assert len(fund_txs) == 1 and fund_txs[0]["from"] == PAYER_ADDR

    out_err = capsys.readouterr()
    assert PAYER_PK not in out_err.out and PAYER_PK not in out_err.err


def test_demo_empty_store_and_missing_chain_record_fail_cleanly(demo_env, capsys):
    # 1. No files in store dir.
    rc = demo_script.main([])
    assert rc == 1
    assert "No JSON decision files" in capsys.readouterr().err

    # 2. Local file exists but no matching record on DecisionLog.
    seed_local_and_chain_decision(demo_env, "only-local-deal")
    deal_b32 = to_bytes32("only-local-deal")
    demo_env["provider"].state.decisions.pop(deal_b32)

    rc2 = demo_script.main([])
    assert rc2 == 1
    captured = capsys.readouterr()
    assert "No decision found on DecisionLog" in captured.err
    assert demo_env["provider"].sent_txs == []


def test_demo_cli_rejects_conflicting_flags(capsys):
    assert demo_script.main(["--latest", "--deal-id", "abc"]) == 1
    assert "either --deal-id or --latest" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Grant script checks
# ---------------------------------------------------------------------------


def test_grant_escrow_roles_script_exists_and_is_well_formed():
    script_path = chain_client.ROOT / "chain" / "scripts" / "grant-escrow-roles.ts"
    assert script_path.is_file()
    text = script_path.read_text(encoding="utf-8")

    assert 'network.create("sepolia")' in text
    assert "DEAL_MANAGER_ROLE" in text
    assert "CONFIRMER_ROLE" in text
    assert "ESCROW_ROLE" in text
    assert "DealEscrow" in text and "RevenueShare" in text
    assert '"grantRole"' in text
    assert '"hasRole"' in text  # idempotent: checks hasRole before granting
    assert "https://sepolia.etherscan.io/tx" in text
    assert "deployments/sepolia.json" in text
    assert "await connection.close()" in text

    # Never embeds private keys or logs private key env vars.
    assert not re.search(r"0x[0-9a-fA-F]{64}", text)
    assert "console.log(process.env.SEPOLIA_PRIVATE_KEY" not in text


def test_grant_escrow_roles_script_typechecks_with_repo_tsc():
    chain_dir = chain_client.ROOT / "chain"
    tsc_js = chain_dir / "node_modules" / "typescript" / "bin" / "tsc"
    node_candidates = [
        Path("C:/Program Files/nodejs/node.exe"),
    ]
    import shutil

    node_on_path = shutil.which("node")
    node_exe = node_on_path or next(
        (str(p) for p in node_candidates if p.is_file()), None
    )
    if node_exe is None or not tsc_js.is_file():
        pytest.skip("Node.js / local TypeScript not available for tsc check")

    proc = subprocess.run(
        [node_exe, str(tsc_js), "--noEmit", "-p", "tsconfig.json"],
        cwd=str(chain_dir),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"tsc failed:\n{proc.stdout}\n{proc.stderr}"
