"""Offline tests for scripts/run_full_demo.py (dry-run and simulated-live flows)."""

from __future__ import annotations

import builtins
import json
import logging
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from eth_account import Account
from web3 import Web3
from web3.providers import HTTPProvider

from agent import chain_client, storage
from scripts import run_full_demo as rfd
from scripts import verify_decision
from tests.escrow_fakes import FakeEscrowProvider

AGENT_PK = "0x" + "22" * 32
APPROVER_PK = "0x" + "66" * 32
DEPLOYER_PK = "0x" + "55" * 32
PAYER_PK = "0x" + "33" * 32

AGENT_ADDR = Account.from_key(AGENT_PK).address
APPROVER_ADDR = Account.from_key(APPROVER_PK).address
DEPLOYER_ADDR = Account.from_key(DEPLOYER_PK).address

REPO_DECISIONS_DIR = chain_client.ROOT / "data" / "decisions"
EXPLORER_TX = "https://sepolia.etherscan.io/tx/"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Isolate .env, local store and env vars; block all real HTTP/RPC traffic."""
    repo_files_before = (
        {p.name: p.read_bytes() for p in REPO_DECISIONS_DIR.glob("*.json")}
        if REPO_DECISIONS_DIR.is_dir()
        else {}
    )

    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)

    store_dir = tmp_path / "decisions"
    store_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(store_dir))

    for var in (
        "AGENT_PRIVATE_KEY",
        "SEPOLIA_PRIVATE_KEY",
        "PAYER_PRIVATE_KEY",
        "APPROVER_PRIVATE_KEY",
        "PINATA_JWT",
        "PINATA_GATEWAY",
        "SEPOLIA_RPC_URL",
        "CHAIN_ENABLED",
        "COMPANY_TREASURY_ADDRESS",
    ):
        monkeypatch.delenv(var, raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("unexpected real network/RPC call in run_full_demo test")

    for method in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, method, no_network, raising=False)
    monkeypatch.setattr(requests.Session, "request", no_network)
    monkeypatch.setattr(HTTPProvider, "make_request", no_network)
    monkeypatch.setattr(
        chain_client.Web3.HTTPProvider,
        "make_request",
        no_network,
        raising=False,
    )

    yield {"tmp_path": tmp_path, "store_dir": store_dir}

    repo_files_after = (
        {p.name: p.read_bytes() for p in REPO_DECISIONS_DIR.glob("*.json")}
        if REPO_DECISIONS_DIR.is_dir()
        else {}
    )
    assert repo_files_after == repo_files_before, "repo data/decisions was modified"


def _assert_secrets_absent(text: str, secrets: list[str]) -> None:
    for secret in secrets:
        if not secret:
            continue
        bare = secret[2:] if secret.startswith("0x") else secret
        for variant in {secret, bare, bare.lower(), bare.upper(), "0x" + bare.lower(), "0x" + bare.upper()}:
            assert variant not in text, f"secret leaked: {variant[:10]}..."


def _forbid_input(monkeypatch):
    mock_input = MagicMock(side_effect=AssertionError("input() called without --pause"))
    monkeypatch.setattr(builtins, "input", mock_input)
    return mock_input


# ---------------------------------------------------------------------------
# Dry-run: story, headings order, business explanations, outcomes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("extra_args", [[], ["--auto-only"]])
def test_dry_run_story_order_context_and_outcomes(extra_args, monkeypatch, capsys):
    mock_input = _forbid_input(monkeypatch)

    rc = rfd.main(["--dry-run", *extra_args])
    assert rc == 0
    assert mock_input.call_count == 0

    captured = capsys.readouterr()
    out = captured.out
    assert captured.err == ""

    # All 7 numbered headings appear in exact order, each preceded by its business context.
    heading_positions = []
    context_positions = []
    for num in range(1, 8):
        heading = f"{num}. {rfd.SECTION_TITLES[num]}"
        context = f"Business context: {rfd.SECTION_BUSINESS_CONTEXT[num]}"
        assert heading in out, f"missing heading: {heading}"
        assert context in out, f"missing business context for section {num}"
        h_pos = out.index(heading)
        c_pos = out.index(context)
        assert c_pos < h_pos, f"business context must precede heading {num}"
        heading_positions.append(h_pos)
        context_positions.append(c_pos)
    assert heading_positions == sorted(heading_positions)
    assert len(set(heading_positions)) == 7

    # Section-specific substance.
    assert "agent/scoring.py" in out and "score_account" in out and "weighted_forecast" in out
    assert "Why this account scored this way" in out
    assert "Why this partner scored this way" in out
    assert "Regional pipeline forecast context" in out
    assert "DealIntent from agent/structuring.py" in out
    assert "Partner share (partner_share_pct)" in out
    assert "milestoneBps" in out and "splitBps" in out
    assert "agent/policy.py evaluate" in out and "Rule-by-rule checks" in out
    assert "Approval requirement:" in out
    assert "DecisionLog.recordDecision" in out and "ipfs://local/" in out
    assert "recordHash (recomputed)" in out and "| RESULT" in out and "| PASS" in out
    assert "Partner: RevenueShare withdrawable (this deal)" in out
    assert "Company: RevenueShare withdrawable (this deal)" in out
    assert "Accounting identity check" in out and "OK (partner + company == milestone release)" in out
    assert "Every transaction from this run" in out
    assert "simulated (dry-run)" in out
    assert EXPLORER_TX in out
    assert "Demo wall-clock (scripted, pre-staged data)" in out
    assert "What is automated" in out
    assert "Historical baseline (synthetic, for context only)" in out
    assert "Not a measure of real approval or delivery speed." in out
    assert "Audit evidence" in out and "Partner payout certainty" in out
    # No speed-up comparison / ratio language; links must be plain URLs.
    assert "speed-up" not in out.lower()
    assert "faster than" not in out.lower()
    assert "vs " not in out.lower().split("demo wall-clock")[0]  # no X days vs Y seconds framing
    assert "days ->" not in out
    assert "](http" not in out
    assert "[https://" not in out
    assert "pull-payment" in out and "RevenueShare.withdraw()" in out

    if "--auto-only" in extra_args:
        assert "| Policy status" in out and "auto_approved" in out
        # 1 recordDecision + 5 escrow txs (mint, createDeal, approve, fund, confirmMilestone).
        assert out.count("simulated (dry-run)") == 6
        assert "| DecisionLog.recordApproval " not in out
    else:
        assert "needs_approval" in out
        # Adds recordApproval -> 7 simulated transactions.
        assert out.count("simulated (dry-run)") == 7
        assert "| DecisionLog.recordApproval " in out

    # Local store file is content-addressed canonical JSON inside temp store, hash-verifiable.
    import hashlib
    import os

    from agent.audit import canonical_json

    store_path = Path(storage.local_store_dir())
    assert store_path == Path(os.environ["DECISIONS_STORE_DIR"])
    stored = list(store_path.glob("*.json"))
    assert len(stored) == 1
    raw_text = stored[0].read_text(encoding="utf-8")
    record = json.loads(raw_text)
    assert canonical_json(record) == raw_text
    expected_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    assert stored[0].name == f"{expected_sha}.json"
    assert f"ipfs://local/{expected_sha}" in out
    match = re.search(r"recordHash \(recomputed\)\s*\|\s*(0x[0-9a-f]{64})\s*\|", out)
    assert match is not None
    assert match.group(1) == verify_decision.recompute_record_hash(record)


def test_dry_run_zero_tx_and_zero_network_even_with_secrets_in_env(monkeypatch, capsys):
    jwt_secret = "pinata.jwt.dry-run-secret-9876543210"
    sepolia_pk = "ab" * 32  # bare hex form in env
    monkeypatch.setenv("PINATA_JWT", jwt_secret)
    monkeypatch.setenv("AGENT_PRIVATE_KEY", AGENT_PK)
    monkeypatch.setenv("SEPOLIA_PRIVATE_KEY", sepolia_pk)
    monkeypatch.setenv("PAYER_PRIVATE_KEY", PAYER_PK)
    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")
    monkeypatch.setenv("PINATA_GATEWAY", "https://gateway.example.invalid")
    monkeypatch.setenv("CHAIN_ENABLED", "true")

    # Any attempt to use chain clients, pin_json, or broadcast raw txs fails immediately.
    mock_dl_cls = MagicMock(side_effect=AssertionError("DecisionLogClient used in dry-run"))
    mock_escrow_cls = MagicMock(side_effect=AssertionError("EscrowClient used in dry-run"))
    monkeypatch.setattr(rfd, "DecisionLogClient", mock_dl_cls)
    monkeypatch.setattr(rfd, "EscrowClient", mock_escrow_cls)
    monkeypatch.setattr(storage, "pin_json", MagicMock(side_effect=AssertionError("pin_json called in dry-run")))

    # Even stricter: dry-run must never submit any tx through web3's Eth API.
    def forbid_eth_send(*args, **kwargs):
        raise AssertionError("Web3.eth transaction method called in dry-run")

    monkeypatch.setattr("web3.eth.Eth.send_raw_transaction", forbid_eth_send)
    monkeypatch.setattr("web3.eth.Eth.send_transaction", forbid_eth_send)

    rc = rfd.main(["--dry-run"])
    assert rc == 0
    assert mock_dl_cls.call_count == 0
    assert mock_escrow_cls.call_count == 0
    assert storage.pin_json.call_count == 0

    captured = capsys.readouterr()
    _assert_secrets_absent(captured.out, [jwt_secret, AGENT_PK, sepolia_pk, PAYER_PK])
    _assert_secrets_absent(captured.err, [jwt_secret, AGENT_PK, sepolia_pk, PAYER_PK])
    assert "7. " + rfd.SECTION_TITLES[7] in captured.out


# ---------------------------------------------------------------------------
# --pause behaviour
# ---------------------------------------------------------------------------


def test_pause_prompts_between_sections(monkeypatch, capsys):
    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(str(prompt))
        return ""

    monkeypatch.setattr(builtins, "input", fake_input)
    rc = rfd.main(["--dry-run", "--pause"])
    assert rc == 0
    assert len(prompts) == 6  # once between each of the 7 sections
    for idx, prompt in enumerate(prompts, start=2):
        assert "Press Enter" in prompt
        assert f"Section {idx}" in prompt
    capsys.readouterr()


def test_pause_handles_eof_without_crashing(monkeypatch, capsys):
    calls = MagicMock(side_effect=EOFError)
    monkeypatch.setattr(builtins, "input", calls)
    rc = rfd.main(["--dry-run", "--pause"])
    assert rc == 0
    # After first EOF, stdin is still exhausted; input called once per boundary at most.
    assert 1 <= calls.call_count <= 6
    assert "stdin closed" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Secret redaction and exit codes on error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dry_run", [True, False])
def test_error_redacts_all_secrets_in_stdout_stderr_and_logs(
    dry_run, monkeypatch, capsys, caplog
):
    jwt_secret = "pinata.jwt.error-secret.abcdef1234567890"
    sepolia_pk = "cd" * 32
    monkeypatch.setenv("AGENT_PRIVATE_KEY", AGENT_PK)
    monkeypatch.setenv("SEPOLIA_PRIVATE_KEY", sepolia_pk)
    monkeypatch.setenv("PAYER_PRIVATE_KEY", PAYER_PK)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)
    monkeypatch.setenv("PINATA_JWT", jwt_secret)
    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")
    if not dry_run:
        # Ensure live preflight errors don't trigger network even before our forced failure.
        monkeypatch.setattr(
            rfd.FullDemoRunner,
            "step1_select_deal",
            lambda self: None,
        )

    def explode(*args, **kwargs):
        msg = (
            f"upstream rejected request: key={AGENT_PK} bare={AGENT_PK[2:]} "
            f"upper=0x{AGENT_PK[2:].upper()} sepolia={sepolia_pk} sepolia0x=0x{sepolia_pk} "
            f"payer={PAYER_PK} approver={APPROVER_PK} jwt={jwt_secret}"
        )
        raise RuntimeError(msg)

    # Fail early in step 2 (present in both dry-run and live runs after step 1).
    monkeypatch.setattr(rfd.FullDemoRunner, "step2_structure", explode)

    with caplog.at_level(logging.DEBUG):
        rc = rfd.main(["--dry-run"] if dry_run else [])

    assert rc == 1
    captured = capsys.readouterr()
    all_text = captured.out + "\n" + captured.err + "\n" + caplog.text
    _assert_secrets_absent(
        all_text, [AGENT_PK, sepolia_pk, PAYER_PK, APPROVER_PK, jwt_secret]
    )
    assert "Error:" in captured.err
    assert "<redacted>" in captured.err


def test_preflight_rejection_error_returns_1_redacted(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_PRIVATE_KEY", AGENT_PK)
    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")
    monkeypatch.setattr(
        rfd.FullDemoRunner,
        "step4_record",
        MagicMock(side_effect=chain_client.ChainClientConfigError("SEPOLIA_RPC_URL unreachable for key " + AGENT_PK)),
    )
    rc = rfd.main([])
    assert rc == 1
    err = capsys.readouterr().err
    assert AGENT_PK not in err and AGENT_PK[2:] not in err
    assert "<redacted>" in err


# ---------------------------------------------------------------------------
# Simulated-live mode: real live code paths against FakeEscrowProvider
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_chain_env(monkeypatch, isolated_env):
    provider = FakeEscrowProvider(DEPLOYER_ADDR)
    state = provider.state
    addresses_path = isolated_env["tmp_path"] / "sepolia.json"
    addresses_path.write_text(
        json.dumps({"chainId": 11155111, **state.addresses}),
        encoding="utf-8",
    )
    w3 = Web3(provider)

    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")
    monkeypatch.setenv("AGENT_PRIVATE_KEY", AGENT_PK)
    monkeypatch.setattr(chain_client, "DEFAULT_ADDRESSES_PATH", addresses_path)

    real_decision_cls = chain_client.DecisionLogClient
    real_escrow_cls = chain_client.EscrowClient

    def decision_factory(*args, **kwargs):
        kwargs.setdefault("w3", w3)
        kwargs.setdefault("addresses_path", addresses_path)
        return real_decision_cls(*args, **kwargs)

    def escrow_factory(*args, **kwargs):
        kwargs.setdefault("w3", w3)
        kwargs.setdefault("addresses_path", addresses_path)
        return real_escrow_cls(*args, **kwargs)

    monkeypatch.setattr(rfd, "DecisionLogClient", decision_factory)
    monkeypatch.setattr(rfd, "EscrowClient", escrow_factory)

    real_get_decision = chain_client.get_decision

    def get_decision_proxy(deal_id, **kwargs):
        kwargs.setdefault("w3", w3)
        kwargs.setdefault("addresses_path", addresses_path)
        return real_get_decision(deal_id, **kwargs)

    monkeypatch.setattr(chain_client, "get_decision", get_decision_proxy)

    return {
        "provider": provider,
        "state": state,
        "w3": w3,
        "addresses_path": addresses_path,
        "store_dir": isolated_env["store_dir"],
    }


def _grant_base_agent_roles(state) -> None:
    state.grant_role("DecisionLog", "RECORDER_ROLE", AGENT_ADDR)
    state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)


@pytest.mark.parametrize("mode", ["auto_only", "needs_approval_agent_approver", "needs_approval_separate_approver"])
def test_simulated_live_end_to_end_and_verify_cli(
    mode, fake_chain_env, monkeypatch, capsys, caplog
):
    state = fake_chain_env["state"]
    _grant_base_agent_roles(state)

    args: list[str] = []
    if mode == "auto_only":
        args = ["--auto-only"]
        approver_signer = AGENT_ADDR
    elif mode == "needs_approval_agent_approver":
        state.grant_role("DecisionLog", "APPROVER_ROLE", AGENT_ADDR)
        approver_signer = AGENT_ADDR
    else:
        state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
        approver_signer = APPROVER_ADDR
        monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)

    with caplog.at_level(logging.DEBUG):
        rc = rfd.main(args)

    assert rc == 0, f"simulated-live run failed: {capsys.readouterr().err}"
    captured = capsys.readouterr()
    out, err = captured.out, captured.err

    # On-chain state really changed in the simulated chain.
    assert len(state.decisions) == 1
    deal_id_bytes, dec = next(iter(state.decisions.items()))
    assert dec["status"] == (0 if mode == "auto_only" else 2)
    assert state.is_approved(deal_id_bytes) is True

    deal = state.deals[deal_id_bytes]
    assert deal["funded"] is True and deal["releasedCount"] == 1
    assert deal["released"][0] is True and deal["releasedTotal"] > 0

    sent = fake_chain_env["provider"].sent_txs
    fns = [t["function"] for t in sent]
    expected_fns = (
        ["recordDecision"]
        + ([] if mode == "auto_only" else ["recordApproval"])
        + ["mint", "createDeal", "approve", "fund", "confirmMilestone"]
    )
    assert fns == expected_fns

    rec_tx = next(t for t in sent if t["function"] == "recordDecision")
    assert rec_tx["from"] == AGENT_ADDR
    if "recordApproval" in fns:
        app_tx = next(t for t in sent if t["function"] == "recordApproval")
        assert app_tx["from"] == approver_signer
        if approver_signer != AGENT_ADDR:
            assert app_tx["from"] != rec_tx["from"]

    # Step 5 verified from real chain read via chain_client.get_decision.
    assert "live Sepolia RPC via chain_client.get_decision" in out
    assert "| RESULT" in out and "| PASS" in out
    assert "All rows above are SIMULATED" not in out
    assert "on-chain" in out

    # Every real sent tx hash and Etherscan link appears in section 7 summary table.
    summary_part = out[out.index("7. " + rfd.SECTION_TITLES[7]) :]
    sent_hashes = {t["hash"] for t in sent}
    assert len(sent_hashes) == len(sent)
    for tx_hash in sent_hashes:
        assert tx_hash in summary_part
        assert f"{EXPLORER_TX}{tx_hash}" in summary_part

    # Exact Solidity payout math credited on-chain matches printed attribution.
    m0_units = deal["releasedTotal"]
    benes, split_bps = state.splits[deal_id_bytes]
    assert Web3.is_address(benes[0]) and Web3.is_address(benes[1])
    assert int(benes[0], 16) != 0 and int(benes[1], 16) != 0 and benes[0] != benes[1]
    assert f"| Beneficiary 0 (partner)" in out and benes[0] in out
    assert f"| Beneficiary 1 (company)" in out and benes[1] in out
    partner_addr = benes[0].lower()
    company_addr = benes[1].lower()
    allocated = sum((m0_units * int(b)) // 10_000 for b in split_bps)
    partner_expected = (m0_units * int(split_bps[0])) // 10_000 + (m0_units - allocated)
    company_expected = (m0_units * int(split_bps[1])) // 10_000
    assert partner_expected + company_expected == m0_units
    assert state.withdrawable_deal[(deal_id_bytes, partner_addr)] == partner_expected
    assert state.withdrawable_deal[(deal_id_bytes, company_addr)] == company_expected
    assert f"{rfd.format_usdc(m0_units)} mUSDC" in out
    assert f"{rfd.format_usdc(partner_expected)} mUSDC in RevenueShare" in out
    assert f"{rfd.format_usdc(company_expected)} mUSDC in RevenueShare" in out

    # Secrets never printed or logged.
    all_text = out + "\n" + err + "\n" + caplog.text
    _assert_secrets_absent(all_text, [AGENT_PK, APPROVER_PK, DEPLOYER_PK])

    # Independent unmodified verify_decision.py CLI verifies this exact record.
    b32_hex = Web3.to_hex(deal_id_bytes)
    assert verify_decision.main([b32_hex]) == 0
    verify_out = capsys.readouterr().out
    assert "| RESULT" in verify_out and "| PASS" in verify_out

    assert verify_decision.main([b32_hex, "--tamper"]) == 1
    tamper_out = capsys.readouterr().out
    assert "| RESULT" in tamper_out and "| FAIL" in tamper_out


def test_simulated_live_missing_approver_role_sends_zero_txs(fake_chain_env, monkeypatch, capsys):
    state = fake_chain_env["state"]
    _grant_base_agent_roles(state)
    # Agent does NOT hold APPROVER_ROLE, and default policy pick is needs_approval.
    monkeypatch.delenv("APPROVER_PRIVATE_KEY", raising=False)

    rc = rfd.main([])
    assert rc == 1
    assert fake_chain_env["provider"].sent_txs == []  # preflight blocked before recordDecision
    assert state.decisions == {}

    captured = capsys.readouterr()
    assert "APPROVER_ROLE" in captured.err
    assert "--auto-only" in captured.err
    assert AGENT_PK not in captured.err and AGENT_PK[2:] not in captured.err


def test_simulated_live_missing_escrow_role_stops_before_escrow_txs_and_lists_prior_txs(
    fake_chain_env, capsys
):
    state = fake_chain_env["state"]
    state.grant_role("DecisionLog", "RECORDER_ROLE", AGENT_ADDR)
    state.grant_role("DecisionLog", "APPROVER_ROLE", AGENT_ADDR)
    # Deliberately omit DEAL_MANAGER_ROLE on DealEscrow (grant only CONFIRMER_ROLE).
    state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)

    rc = rfd.main(["--auto-only"])
    assert rc == 1

    sent = fake_chain_env["provider"].sent_txs
    fns = [t["function"] for t in sent]
    assert fns == ["recordDecision"]  # recordDecision succeeded, zero escrow txs sent
    assert "createDeal" not in fns and "fund" not in fns and "confirmMilestone" not in fns

    captured = capsys.readouterr()
    assert "DEAL_MANAGER_ROLE" in captured.err
    assert "grant-escrow-roles.ts" in captured.err
    # Error path still lists the transaction already sent with its Etherscan link.
    assert sent[0]["hash"] in captured.err
    assert f"{EXPLORER_TX}{sent[0]['hash']}" in captured.err
    _assert_secrets_absent(captured.out + captured.err, [AGENT_PK])
