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
from agent.policy import PolicyDecision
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
REPO_CHECKPOINTS_DIR = chain_client.ROOT / "data" / "checkpoints"
REPO_APPROVER_RANKS_FILE = chain_client.ROOT / "data" / "approver_ranks.json"
EXPLORER_TX = "https://sepolia.etherscan.io/tx/"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Isolate .env, local store and env vars; block all real HTTP/RPC traffic."""
    repo_files_before = (
        {p.name: p.read_bytes() for p in REPO_DECISIONS_DIR.glob("*.json")}
        if REPO_DECISIONS_DIR.is_dir()
        else {}
    )
    repo_ckpts_before = (
        {p.name: p.read_bytes() for p in REPO_CHECKPOINTS_DIR.glob("*") if p.is_file()}
        if REPO_CHECKPOINTS_DIR.is_dir()
        else {}
    )
    repo_ranks_before = (
        REPO_APPROVER_RANKS_FILE.read_bytes()
        if REPO_APPROVER_RANKS_FILE.is_file()
        else None
    )

    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)

    store_dir = tmp_path / "decisions"
    store_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(store_dir))
    ckpt_dir = tmp_path / "checkpoints"
    monkeypatch.setenv("CHECKPOINTS_STORE_DIR", str(ckpt_dir))
    ranks_file = tmp_path / "approver_ranks.json"
    monkeypatch.setenv("APPROVER_RANKS_PATH", str(ranks_file))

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
        "APPROVER_ROLE_RANK",
        "APPROVER_ADDRESS",
        "APPROVER_GRANT_RANK",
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

    yield {
        "tmp_path": tmp_path,
        "store_dir": store_dir,
        "checkpoints_dir": ckpt_dir,
        "ranks_file": ranks_file,
    }

    repo_files_after = (
        {p.name: p.read_bytes() for p in REPO_DECISIONS_DIR.glob("*.json")}
        if REPO_DECISIONS_DIR.is_dir()
        else {}
    )
    assert repo_files_after == repo_files_before, "repo data/decisions was modified"
    repo_ckpts_after = (
        {p.name: p.read_bytes() for p in REPO_CHECKPOINTS_DIR.glob("*") if p.is_file()}
        if REPO_CHECKPOINTS_DIR.is_dir()
        else {}
    )
    assert repo_ckpts_after == repo_ckpts_before, "repo data/checkpoints was modified"
    repo_ranks_after = (
        REPO_APPROVER_RANKS_FILE.read_bytes()
        if REPO_APPROVER_RANKS_FILE.is_file()
        else None
    )
    assert repo_ranks_after == repo_ranks_before, "repo data/approver_ranks.json was modified"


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


def _write_approver_rank_entry(
    isolated_env, address: str, rank: int | str, *, key_case: str = "checksum"
) -> None:
    labels = {0: "none", 1: "compliance", 2: "regional_head", 3: "vp"}
    parsed = rank if isinstance(rank, int) else int(rfd.approver_to_uint8(str(rank)))
    path: Path = isolated_env["ranks_file"]
    data: dict = {"version": 1, "ranks": {}}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("ranks", {})
    if key_case == "lower":
        key = address.lower()
    elif key_case == "upper":
        key = "0x" + address[2:].upper()
    else:
        key = Web3.to_checksum_address(address)
    data["ranks"][key] = {
        "rank": int(parsed),
        "label": labels[int(parsed)],
        "updated_at": "2026-12-31T00:00:00Z",
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "mode",
    [
        "auto_only",
        "needs_approval_separate_approver",
        "needs_approval_env_rank_override",
    ],
)
def test_simulated_live_end_to_end_and_verify_cli(
    mode, fake_chain_env, isolated_env, monkeypatch, capsys, caplog
):
    state = fake_chain_env["state"]
    _grant_base_agent_roles(state)

    args: list[str] = []
    if mode == "auto_only":
        args = ["--auto-only"]
        approver_signer = AGENT_ADDR
    elif mode == "needs_approval_separate_approver":
        # Approver role is held ONLY by APPROVER_ADDR (not AGENT_ADDR), so this
        # proves recordApproval is signed with APPROVER_PRIVATE_KEY.
        state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
        assert APPROVER_ADDR != AGENT_ADDR
        _write_approver_rank_entry(isolated_env, APPROVER_ADDR, 3, key_case="upper")
        monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)
        approver_signer = APPROVER_ADDR
    else:
        state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
        monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)
        monkeypatch.setenv("APPROVER_ROLE_RANK", "vp")
        approver_signer = APPROVER_ADDR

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
        assert app_tx["from"] != rec_tx["from"]
        assert dec["approver"].lower() == APPROVER_ADDR.lower()
        assert int(dec["approverRole"]) == 3

    # Script states the distinct proposer/approver rule in its output.
    assert "proposer and approver must be different addresses" in out.lower()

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


@pytest.mark.parametrize("case", ["approver_key_unset", "approver_key_set_missing_role"])
def test_simulated_live_missing_approver_role_sends_zero_txs(
    case, fake_chain_env, isolated_env, monkeypatch, capsys
):
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    _grant_base_agent_roles(state)
    # Neither agent nor approver holds APPROVER_ROLE; default policy pick is needs_approval.
    if case == "approver_key_unset":
        monkeypatch.delenv("APPROVER_PRIVATE_KEY", raising=False)
    else:
        monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)
        _write_approver_rank_entry(isolated_env, APPROVER_ADDR, 3)

    rc = rfd.main([])
    assert rc == 1
    assert provider.sent_txs == []  # preflight blocked before recordDecision
    assert state.decisions == {}

    captured = capsys.readouterr()
    assert "APPROVER_ROLE" in captured.err
    assert "grant-approver-role.ts" in captured.err
    assert "--auto-only" in captured.err
    if case == "approver_key_unset":
        assert "APPROVER_PRIVATE_KEY" in captured.err
    else:
        assert APPROVER_ADDR in captured.err
    assert "proposer and approver must be different addresses" in captured.out.lower()
    _assert_secrets_absent(captured.out + captured.err, [AGENT_PK, APPROVER_PK])


def test_approver_preflight_same_key_as_proposer_refused_zero_txs(
    fake_chain_env, isolated_env, monkeypatch, capsys
):
    """Even when AGENT wallet holds APPROVER_ROLE and rank 3, same-key self-approval fails."""
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    _grant_base_agent_roles(state)
    state.grant_role("DecisionLog", "APPROVER_ROLE", AGENT_ADDR)
    _write_approver_rank_entry(isolated_env, AGENT_ADDR, 3)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", AGENT_PK)

    rc = rfd.main([])
    assert rc == 1
    assert provider.sent_txs == []
    assert state.decisions == {}

    captured = capsys.readouterr()
    assert "Proposer and approver must be different addresses" in captured.err
    assert "no self-approval" in captured.err
    assert AGENT_ADDR in captured.err
    assert "proposer and approver must be different addresses" in captured.out.lower()
    _assert_secrets_absent(captured.out + captured.err, [AGENT_PK, APPROVER_PK])


def test_approver_preflight_missing_key_refused_even_if_agent_has_role(
    fake_chain_env, isolated_env, monkeypatch, capsys
):
    """AGENT_PRIVATE_KEY never silently falls back for live needs_approval."""
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    _grant_base_agent_roles(state)
    state.grant_role("DecisionLog", "APPROVER_ROLE", AGENT_ADDR)
    _write_approver_rank_entry(isolated_env, AGENT_ADDR, 3)
    monkeypatch.delenv("APPROVER_PRIVATE_KEY", raising=False)

    rc = rfd.main([])
    assert rc == 1
    assert provider.sent_txs == []
    captured = capsys.readouterr()
    assert "APPROVER_PRIVATE_KEY is required" in captured.err
    assert "APPROVER_ROLE" in captured.err and "--auto-only" in captured.err
    assert "must be different addresses" in captured.err
    _assert_secrets_absent(captured.out + captured.err, [AGENT_PK])


def test_approver_preflight_refuses_when_has_role_read_unavailable(
    fake_chain_env, isolated_env, monkeypatch, capsys
):
    """If on-chain hasRole cannot be confirmed (None from RPC read), refuse closed."""
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    _grant_base_agent_roles(state)
    state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
    _write_approver_rank_entry(isolated_env, APPROVER_ADDR, 3)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)

    original = rfd.FullDemoRunner._has_role_preflight

    def fake_has_role(client, role_name, account):
        if role_name == "APPROVER_ROLE":
            return None  # simulated RPC read failure
        return original(client, role_name, account)

    monkeypatch.setattr(rfd.FullDemoRunner, "_has_role_preflight", staticmethod(fake_has_role))

    rc = rfd.main([])
    assert rc == 1
    assert provider.sent_txs == []
    captured = capsys.readouterr()
    assert "APPROVER_ROLE" in captured.err and "hasRole" in captured.err
    assert "No transaction was sent" in captured.err
    _assert_secrets_absent(captured.out + captured.err, [AGENT_PK, APPROVER_PK])


@pytest.mark.parametrize(
    ("source_kind", "rank_value", "expected_snippet"),
    [
        ("json_absent", None, "no valid configured approver rank"),
        ("json", 1, "below required approver"),
        ("json", 2, "below required approver"),
        ("env", "compliance", "below required approver"),
        ("env", "regional_head", "below required approver"),
        ("env", "0", "below required approver"),
        ("env", "bogus", "no valid configured approver rank"),
        ("env", "9", "no valid configured approver rank"),
    ],
)
def test_approver_preflight_rank_missing_invalid_or_too_low_refused_zero_txs(
    source_kind, rank_value, expected_snippet, fake_chain_env, isolated_env, monkeypatch, capsys
):
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    _grant_base_agent_roles(state)
    # Approver wallet DOES hold APPROVER_ROLE and IS a different address from proposer:
    # only the wallet rank gate fails.
    state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)

    if source_kind == "json":
        _write_approver_rank_entry(isolated_env, APPROVER_ADDR, rank_value)
    elif source_kind == "env":
        monkeypatch.setenv("APPROVER_ROLE_RANK", str(rank_value))

    rc = rfd.main([])
    assert rc == 1
    assert provider.sent_txs == []  # refused before recordDecision
    assert state.decisions == {}

    captured = capsys.readouterr()
    assert expected_snippet in captured.err
    assert "No transaction was sent" in captured.err
    assert APPROVER_ADDR in captured.err
    assert "proposer and approver must be different addresses" in captured.out.lower()
    _assert_secrets_absent(captured.out + captured.err, [AGENT_PK, APPROVER_PK])


def test_approver_preflight_unit_band_and_case_insensitive_and_onchain_required(
    monkeypatch, capsys
):
    """Direct unit tests of _preflight_approver_live edge cases (mocked client)."""
    monkeypatch.setenv("APPROVER_ROLE_RANK", "2")
    runner = rfd.FullDemoRunner(rfd.DemoConfig(dry_run=False))
    runner.policy_decision = PolicyDecision(
        status="needs_approval",
        required_approver="regional_head",
        violations=[],
        checks=[],
        policy_version="v1",
    )
    runner.approver_role = "regional_head"
    approver_client = MagicMock()
    approver_client.decision_log_address = "0x" + "a3" * 20
    monkeypatch.setattr(
        rfd.FullDemoRunner, "_has_role_preflight", staticmethod(lambda *a: True)
    )

    proposer = AGENT_ADDR
    approver = APPROVER_ADDR

    # Exact boundary: wallet rank 2 >= required 2, approverRole 2 within band -> passes.
    u8 = runner._preflight_approver_live(
        approver_client,
        approver_address=approver,
        proposer_address=proposer,
        dec=None,
    )
    assert u8 == 2
    assert "proposer and approver must be different addresses" in capsys.readouterr().out.lower()

    # Same address written in different hex letter casing -> refused.
    mixed_proposer = "0x" + approver[2:].lower().swapcase()
    assert mixed_proposer.lower() == approver.lower()
    with pytest.raises(chain_client.ChainClientConfigError, match="must be different addresses"):
        runner._preflight_approver_live(
            approver_client,
            approver_address=approver,
            proposer_address=mixed_proposer,
            dec=None,
        )

    # approverRole above configured wallet rank -> refused even though >= required.
    runner.approver_role = "vp"
    with pytest.raises(chain_client.ChainClientConfigError, match="outside the allowed band"):
        runner._preflight_approver_live(
            approver_client,
            approver_address=approver,
            proposer_address=proposer,
            dec=None,
        )

    # On-chain decision.requiredApprover (3) exceeds policy required (2) -> wallet rank 2 insufficient.
    runner.approver_role = "regional_head"
    with pytest.raises(chain_client.ChainClientConfigError, match="below required approver") as exc_info:
        runner._preflight_approver_live(
            approver_client,
            approver_address=approver,
            proposer_address=proposer,
            dec={"requiredApprover": 3},
        )
    assert "on-chain decision.requiredApprover=3" in str(exc_info.value)

    # Unknown proposer address -> fail closed.
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    runner.proposer_address = ""
    with pytest.raises(chain_client.ChainClientConfigError, match="proposer"):
        runner._preflight_approver_live(
            approver_client,
            approver_address=approver,
            proposer_address="",
            dec=None,
        )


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


# ---------------------------------------------------------------------------
# Live checkpoints and --resume (mocked/fake chain clients only; never real Sepolia)
# ---------------------------------------------------------------------------


def _checkpoint_file(ckpt_dir: Path, deal_id_bytes: bytes) -> Path:
    return ckpt_dir / f"{Web3.to_hex(deal_id_bytes)}.json"


def _load_checkpoint_file(ckpt_dir: Path, deal_id_bytes: bytes) -> dict:
    path = _checkpoint_file(ckpt_dir, deal_id_bytes)
    assert path.is_file(), f"expected checkpoint file {path} to exist"
    return json.loads(path.read_text(encoding="utf-8"))


def _save_checkpoint_file(ckpt_dir: Path, deal_id_bytes: bytes, data: dict) -> None:
    _checkpoint_file(ckpt_dir, deal_id_bytes).write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _assert_resume_sections_in_order(out: str) -> None:
    positions = []
    for num in range(1, 8):
        heading = f"{num}. {rfd.SECTION_TITLES[num]}"
        context = f"Business context: {rfd.SECTION_BUSINESS_CONTEXT[num]}"
        assert heading in out and context in out
        assert out.index(context) < out.index(heading)
        positions.append(out.index(heading))
    assert positions == sorted(positions)


def _inject_single_failure(monkeypatch, cls, attr: str, exc_message: str) -> dict:
    real = getattr(cls, attr)
    flag = {"fail": True}

    def wrapper(self_obj, *args, **kwargs):
        if flag["fail"]:
            raise chain_client.ChainTransactionError(exc_message)
        return real(self_obj, *args, **kwargs)

    monkeypatch.setattr(cls, attr, wrapper)
    return flag


def _get_checkpoint_step_txs(ckpt: dict) -> dict:
    return dict(ckpt["completed_step_txs"])


@pytest.mark.parametrize("auto_only", [True, False])
@pytest.mark.parametrize("resume_by_label", [True, False])
def test_resume_after_failure_at_fund(
    auto_only, resume_by_label, fake_chain_env, isolated_env, monkeypatch, capsys
):
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    ckpt_dir = isolated_env["checkpoints_dir"]
    _grant_base_agent_roles(state)
    if not auto_only:
        state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
        _write_approver_rank_entry(isolated_env, APPROVER_ADDR, 3)
        monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)

    flag = _inject_single_failure(
        monkeypatch,
        chain_client.EscrowClient,
        "fund_escrow",
        "injected RPC failure before fund broadcast",
    )

    args = ["--auto-only"] if auto_only else []
    rc1 = rfd.main(args)
    assert rc1 == 1
    capsys.readouterr()

    expected_prior_fns = (
        ["recordDecision"]
        + ([] if auto_only else ["recordApproval"])
        + ["mint", "createDeal", "approve"]
    )
    assert [t["function"] for t in provider.sent_txs] == expected_prior_fns
    assert len(state.decisions) == 1
    deal_id_bytes = next(iter(state.decisions.keys()))
    deal_id_hex = Web3.to_hex(deal_id_bytes)
    assert state.deals[deal_id_bytes]["funded"] is False
    assert state.deals[deal_id_bytes]["releasedCount"] == 0
    if not auto_only:
        app_tx = next(t for t in provider.sent_txs if t["function"] == "recordApproval")
        assert app_tx["from"] == APPROVER_ADDR

    # Checkpoint written after each completed on-chain step (and NOT after failed fund).
    ckpt = _load_checkpoint_file(ckpt_dir, deal_id_bytes)
    assert isinstance(ckpt["deal_id"], str) and ckpt["deal_id"].startswith("dealchain:")
    assert ckpt["dealId"].lower() == deal_id_hex.lower()
    assert ckpt["intent"]["account_id"]
    assert ckpt["intent"]["partner_id"]
    assert "value_usd" in ckpt["intent"] and "milestones" in ckpt["intent"]
    assert ckpt["timestamp"]
    step_txs = _get_checkpoint_step_txs(ckpt)
    expected_ckpt_steps = [
        s
        for s in ("recordDecision", "recordApproval", "mint", "createDeal", "approve")
        if s != "recordApproval" or not auto_only
    ]
    assert [s["step"] for s in ckpt["completed_steps"]] == expected_ckpt_steps
    assert list(step_txs.keys()) == expected_ckpt_steps
    assert "fund" not in step_txs and "confirmMilestone" not in step_txs
    sent_hashes_by_label = {
        t["function"]: t["hash"] for t in provider.sent_txs
    }
    for item in ckpt["completed_steps"]:
        assert item["tx_hash"] == sent_hashes_by_label[item["step"]]

    # Resume with either the deal_id string label or the 0x bytes32 dealId.
    # recordApproval is already on-chain here, so resume must not require APPROVER_PRIVATE_KEY.
    flag["fail"] = False
    monkeypatch.delenv("APPROVER_PRIVATE_KEY", raising=False)
    tx_count_before = len(provider.sent_txs)
    resume_arg = ckpt["deal_id"] if resume_by_label else deal_id_hex
    rc2 = rfd.main(["--resume", resume_arg])
    captured2 = capsys.readouterr()
    assert rc2 == 0, f"resume failed: {captured2.err}\n{captured2.out[-4000:]}"
    assert captured2.err == ""

    new_txs = provider.sent_txs[tx_count_before:]
    assert [t["function"] for t in new_txs] == ["fund", "confirmMilestone"]
    all_fns = [t["function"] for t in provider.sent_txs]
    assert all_fns == expected_prior_fns + ["fund", "confirmMilestone"]

    # Same dealId, one decision on-chain, funded and milestone 1 released exactly once.
    assert len(state.decisions) == 1
    deal = state.deals[deal_id_bytes]
    assert deal["funded"] is True and deal["releasedCount"] == 1
    assert deal["released"][0] is True

    out = captured2.out
    _assert_resume_sections_in_order(out)
    assert "Resume reconciliation" in out
    assert "On-chain state is the source of truth" in out or "Source of truth" in out
    assert "| PASS" in out and "live Sepolia RPC via chain_client.get_decision" in out
    assert "OK (partner + company == milestone release)" in out
    assert f"{rfd.format_usdc(deal['releasedTotal'])} mUSDC" in out

    # Section 7 lists both prior-run confirmed txs and new txs for the deal.
    summary_part = out[out.index("7. " + rfd.SECTION_TITLES[7]):]
    for t in provider.sent_txs:
        assert t["hash"] in summary_part
        assert f"{EXPLORER_TX}{t['hash']}" in summary_part
    assert "on-chain (prior run)" in summary_part

    # Checkpoint updated with fund and confirmMilestone tx hashes after resume.
    ckpt_after = _load_checkpoint_file(ckpt_dir, deal_id_bytes)
    step_txs_after = _get_checkpoint_step_txs(ckpt_after)
    new_by_label = {t["function"]: t["hash"] for t in new_txs}
    assert step_txs_after["fund"] == new_by_label["fund"]
    assert step_txs_after["confirmMilestone"] == new_by_label["confirmMilestone"]
    _assert_secrets_absent(
        json.dumps(ckpt_after) + out + captured2.err,
        [AGENT_PK, APPROVER_PK],
    )

    # Unmodified verify_decision CLI still passes on the resumed deal and fails on tamper.
    assert verify_decision.main([deal_id_hex]) == 0
    assert "| PASS" in capsys.readouterr().out
    assert verify_decision.main([deal_id_hex, "--tamper"]) == 1
    assert "| FAIL" in capsys.readouterr().out


def test_resume_after_failure_between_record_decision_and_record_approval(
    fake_chain_env, isolated_env, monkeypatch, capsys
):
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    ckpt_dir = isolated_env["checkpoints_dir"]
    _grant_base_agent_roles(state)
    state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
    _write_approver_rank_entry(isolated_env, APPROVER_ADDR, 3)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)

    flag = _inject_single_failure(
        monkeypatch,
        chain_client.DecisionLogClient,
        "record_approval",
        "injected failure before recordApproval",
    )

    rc1 = rfd.main([])
    assert rc1 == 1
    capsys.readouterr()
    assert [t["function"] for t in provider.sent_txs] == ["recordDecision"]
    deal_id_bytes = next(iter(state.decisions.keys()))
    dec = state.decisions[deal_id_bytes]
    assert dec["status"] == 1  # PendingApproval on-chain

    ckpt = _load_checkpoint_file(ckpt_dir, deal_id_bytes)
    assert list(_get_checkpoint_step_txs(ckpt).keys()) == ["recordDecision"]
    assert ckpt["proposer_address"].lower() == AGENT_ADDR.lower()

    flag["fail"] = False
    tx_count_before = len(provider.sent_txs)
    rc2 = rfd.main(["--resume", ckpt["deal_id"]])
    captured2 = capsys.readouterr()
    assert rc2 == 0, f"resume failed: {captured2.err}"
    new_txs = provider.sent_txs[tx_count_before:]
    new_fns = [t["function"] for t in new_txs]
    assert new_fns == [
        "recordApproval",
        "mint",
        "createDeal",
        "approve",
        "fund",
        "confirmMilestone",
    ]
    assert new_txs[0]["from"] == APPROVER_ADDR != AGENT_ADDR
    assert dec["approver"].lower() == APPROVER_ADDR.lower()
    assert "proposer and approver must be different addresses" in captured2.out.lower()
    _assert_secrets_absent(captured2.out + captured2.err, [AGENT_PK, APPROVER_PK])
    assert state.decisions[deal_id_bytes]["status"] == 2  # Approved
    assert state.deals[deal_id_bytes]["releasedCount"] == 1
    assert "| PASS" in captured2.out
    assert "OK (partner + company == milestone release)" in captured2.out


def test_resume_approver_preflight_blocks_bad_approver_zero_new_txs_then_recovers(
    fake_chain_env, isolated_env, monkeypatch, capsys
):
    """Resume preflights remaining recordApproval (role, rank, proposer != approver) before any tx."""
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    ckpt_dir = isolated_env["checkpoints_dir"]
    _grant_base_agent_roles(state)
    state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
    _write_approver_rank_entry(isolated_env, APPROVER_ADDR, 3)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)

    flag = _inject_single_failure(
        monkeypatch,
        chain_client.DecisionLogClient,
        "record_approval",
        "injected failure before recordApproval",
    )
    rc1 = rfd.main([])
    assert rc1 == 1
    capsys.readouterr()
    assert [t["function"] for t in provider.sent_txs] == ["recordDecision"]

    deal_id_bytes = next(iter(state.decisions.keys()))
    ckpt = _load_checkpoint_file(ckpt_dir, deal_id_bytes)
    assert ckpt["proposer_address"].lower() == AGENT_ADDR.lower()

    # Force proposer resolution to rely on checkpoint proposer_address rather than
    # the current AGENT_PRIVATE_KEY in env (fake chain has no DecisionRecorded logs,
    # so dec['recorder'] is None). Set AGENT_PRIVATE_KEY to an unrelated key so
    # _prepare_resume's EscrowClient() can still initialize.
    other_pk = "0x" + "99" * 32
    monkeypatch.setenv("AGENT_PRIVATE_KEY", other_pk)
    tx_count_before = len(provider.sent_txs)

    # Attempt 1: approver wallet lost APPROVER_ROLE.
    state.revoke_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
    assert rfd.main(["--resume", ckpt["deal_id"]]) == 1
    cap1 = capsys.readouterr()
    assert len(provider.sent_txs) == tx_count_before and flag["fail"] is True
    assert "injected failure before recordApproval" not in cap1.err
    assert "APPROVER_ROLE" in cap1.err and "grant-approver-role.ts" in cap1.err

    # Attempt 2: APPROVER_ROLE restored, but configured wallet rank < required approver.
    state.grant_role("DecisionLog", "APPROVER_ROLE", APPROVER_ADDR)
    monkeypatch.setenv("APPROVER_ROLE_RANK", "regional_head")
    assert rfd.main(["--resume", ckpt["deal_id"]]) == 1
    cap2 = capsys.readouterr()
    assert len(provider.sent_txs) == tx_count_before and flag["fail"] is True
    assert "injected failure before recordApproval" not in cap2.err
    assert "below required approver" in cap2.err

    # Attempt 3: approver key equals proposer address from checkpoint -> refused.
    monkeypatch.delenv("APPROVER_ROLE_RANK", raising=False)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", AGENT_PK)
    assert rfd.main(["--resume", ckpt["deal_id"]]) == 1
    cap3 = capsys.readouterr()
    assert len(provider.sent_txs) == tx_count_before and flag["fail"] is True
    assert "injected failure before recordApproval" not in cap3.err
    assert "Proposer and approver must be different addresses" in cap3.err
    _assert_secrets_absent(cap3.out + cap3.err, [AGENT_PK, APPROVER_PK, other_pk])
    assert state.decisions[deal_id_bytes]["status"] == 1  # still PendingApproval

    # Recovery with valid distinct approver key + role + rank.
    monkeypatch.setenv("AGENT_PRIVATE_KEY", AGENT_PK)
    monkeypatch.setenv("APPROVER_PRIVATE_KEY", APPROVER_PK)
    flag["fail"] = False
    assert rfd.main(["--resume", ckpt["deal_id"]]) == 0
    cap_ok = capsys.readouterr()
    new_txs = provider.sent_txs[tx_count_before:]
    assert [t["function"] for t in new_txs][0] == "recordApproval"
    assert new_txs[0]["from"] == APPROVER_ADDR
    assert state.decisions[deal_id_bytes]["approver"].lower() == APPROVER_ADDR.lower()
    assert "proposer and approver must be different addresses" in cap_ok.out.lower()
    _assert_secrets_absent(cap_ok.out + cap_ok.err, [AGENT_PK, APPROVER_PK, other_pk])


@pytest.mark.parametrize(
    "scenario", ["funded_not_released", "chain_ahead_of_checkpoint_after_release"]
)
def test_resume_when_escrow_already_funded_no_double_fund(
    scenario, fake_chain_env, isolated_env, monkeypatch, capsys
):
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    ckpt_dir = isolated_env["checkpoints_dir"]
    _grant_base_agent_roles(state)

    if scenario == "funded_not_released":
        flag = _inject_single_failure(
            monkeypatch,
            chain_client.EscrowClient,
            "release_milestone",
            "injected failure before confirmMilestone",
        )
        rc1 = rfd.main(["--auto-only"])
        assert rc1 == 1
        capsys.readouterr()

        deal_id_bytes = next(iter(state.decisions.keys()))
        assert [t["function"] for t in provider.sent_txs] == [
            "recordDecision",
            "mint",
            "createDeal",
            "approve",
            "fund",
        ]
        deal = state.deals[deal_id_bytes]
        assert deal["funded"] is True and deal["releasedCount"] == 0
        ckpt = _load_checkpoint_file(ckpt_dir, deal_id_bytes)
        assert "fund" in _get_checkpoint_step_txs(ckpt)

        flag["fail"] = False
        tx_count_before = len(provider.sent_txs)
        rc2 = rfd.main(["--resume", Web3.to_hex(deal_id_bytes)])
        captured2 = capsys.readouterr()
        assert rc2 == 0, f"resume failed: {captured2.err}\n{captured2.out[-4000:]}"
        assert captured2.err == ""

        new_txs = provider.sent_txs[tx_count_before:]
        assert [t["function"] for t in new_txs] == ["confirmMilestone"]
        assert [t["function"] for t in provider.sent_txs].count("fund") == 1
        assert [t["function"] for t in provider.sent_txs].count("createDeal") == 1
        assert state.deals[deal_id_bytes]["releasedCount"] == 1
        assert "Escrow already funded on-chain" in captured2.out
        assert "OK (partner + company == milestone release)" in captured2.out
        assert "| PASS" in captured2.out
        assert verify_decision.main([Web3.to_hex(deal_id_bytes)]) == 0
        capsys.readouterr()
    else:
        # Full successful run, then simulate crash after confirmMilestone but before
        # checkpoint write: checkpoint is stale (missing fund and confirmMilestone)
        # while chain has both completed. Chain is source of truth -> zero new txs.
        rc1 = rfd.main(["--auto-only"])
        assert rc1 == 0
        capsys.readouterr()

        deal_id_bytes = next(iter(state.decisions.keys()))
        deal_id_hex = Web3.to_hex(deal_id_bytes)
        ckpt = _load_checkpoint_file(ckpt_dir, deal_id_bytes)
        for stale_step in ("fund", "confirmMilestone"):
            ckpt["completed_step_txs"].pop(stale_step, None)
            ckpt["step_tx_hashes"].pop(stale_step, None)
            if stale_step in ckpt["completed_step_names"]:
                ckpt["completed_step_names"].remove(stale_step)
            ckpt["completed_steps"] = [
                s for s in ckpt["completed_steps"] if s["step"] != stale_step
            ]
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)

        withdrawable_before = dict(state.withdrawable_deal)
        deal_before = dict(state.deals[deal_id_bytes])
        tx_count_before = len(provider.sent_txs)

        rc2 = rfd.main(["--resume", ckpt["deal_id"]])
        captured2 = capsys.readouterr()
        assert rc2 == 0, f"resume failed: {captured2.err}\n{captured2.out[-4000:]}"
        assert captured2.err == ""
        assert len(provider.sent_txs) == tx_count_before  # zero new transactions
        assert state.deals[deal_id_bytes]["releasedCount"] == deal_before["releasedCount"] == 1
        assert state.withdrawable_deal == withdrawable_before  # no double credit
        assert "ALREADY released on-chain before this resume" in captured2.out
        assert "OK (partner + company == milestone release)" in captured2.out
        assert "| PASS" in captured2.out
        _ = deal_id_hex


@pytest.mark.parametrize(
    "mismatch_kind",
    [
        "fund_claimed_chain_unfunded",
        "confirm_claimed_chain_unreleased",
        "record_tampered",
        "deal_id_field_mismatch",
        "label_hash_mismatch",
        "uri_mismatch",
    ],
)
def test_resume_checkpoint_chain_mismatch_aborts_without_sending_txs(
    mismatch_kind, fake_chain_env, isolated_env, monkeypatch, capsys
):
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    ckpt_dir = isolated_env["checkpoints_dir"]
    _grant_base_agent_roles(state)

    flag = _inject_single_failure(
        monkeypatch,
        chain_client.EscrowClient,
        "fund_escrow",
        "injected failure at fund",
    )
    rc1 = rfd.main(["--auto-only"])
    assert rc1 == 1
    capsys.readouterr()
    flag["fail"] = False  # failure removed: only mismatch guard must block resume

    deal_id_bytes = next(iter(state.decisions.keys()))
    ckpt = _load_checkpoint_file(ckpt_dir, deal_id_bytes)

    if mismatch_kind == "fund_claimed_chain_unfunded":
        ckpt["completed_steps"].append(
            {
                "step": "fund",
                "label": "DealEscrow.fund",
                "tx_hash": "0x" + "ab" * 32,
            }
        )
        ckpt["completed_step_names"].append("fund")
        ckpt["completed_step_txs"]["fund"] = "0x" + "ab" * 32
        ckpt["step_tx_hashes"]["fund"] = "0x" + "ab" * 32
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)
    elif mismatch_kind == "confirm_claimed_chain_unreleased":
        # Even with deal already created on-chain, claim confirmMilestone done when chain is not released.
        ckpt["completed_step_txs"]["confirmMilestone"] = "0x" + "cd" * 32
        ckpt["completed_step_names"].append("confirmMilestone")
        ckpt["completed_steps"].append(
            {
                "step": "confirmMilestone",
                "label": "DealEscrow.confirmMilestone",
                "tx_hash": "0x" + "cd" * 32,
            }
        )
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)
    elif mismatch_kind == "record_tampered":
        ckpt["record"]["deal_intent"]["value_usd"] = float(
            ckpt["record"]["deal_intent"]["value_usd"]
        ) + 1234.0
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)
    elif mismatch_kind == "deal_id_field_mismatch":
        ckpt["dealId"] = "0x" + "99" * 32
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)
    elif mismatch_kind == "label_hash_mismatch":
        ckpt["deal_id"] = "dealchain:wrong:label:" + ckpt["deal_id"].rsplit(":", 1)[-1]
        # Keep dealId field consistent with requested b32 so label-vs-bytes32 check triggers.
        ckpt["record"]["deal_id"] = ckpt["deal_id"]
        ckpt["record_hash_keccak"] = Web3.to_hex(rfd.keccak_decision_hash(ckpt["record"]))
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)
    elif mismatch_kind == "uri_mismatch":
        ckpt["uri"] = "ipfs://local/" + "00" * 32
        _save_checkpoint_file(ckpt_dir, deal_id_bytes, ckpt)

    tx_count_before = len(provider.sent_txs)
    rc2 = rfd.main(["--resume", Web3.to_hex(deal_id_bytes)])
    captured2 = capsys.readouterr()
    assert rc2 == 1
    assert len(provider.sent_txs) == tx_count_before  # zero transactions broadcast
    assert "Error:" in captured2.err
    assert "mismatch" in captured2.err.lower() or "integrity" in captured2.err.lower()
    if mismatch_kind == "fund_claimed_chain_unfunded":
        assert "fund" in captured2.err and "funded=False" in captured2.err
    _assert_secrets_absent(captured2.out + captured2.err, [AGENT_PK])


def test_resume_missing_checkpoint_aborts_without_sending_txs(
    fake_chain_env, capsys
):
    _grant_base_agent_roles(fake_chain_env["state"])
    missing_label = "dealchain:NOPE:DOES_NOT_EXIST:2099-01-01T00:00:00+00:00"
    rc = rfd.main(["--resume", missing_label])
    captured = capsys.readouterr()
    assert rc == 1
    assert "No checkpoint found" in captured.err
    assert fake_chain_env["provider"].sent_txs == []


def test_live_checkpoint_contents_and_no_secrets_or_rpc_urls(
    fake_chain_env, isolated_env, monkeypatch, capsys
):
    jwt_secret = "pinata.jwt.checkpoint-secret.abcdef1234567890"
    sepolia_pk = "cd" * 32  # bare hex form
    payer_pk = "0x" + "44" * 32
    rpc_url = "https://sepolia.example.invalid/v3/rpc-api-key-9988776655441122"
    monkeypatch.setenv("PINATA_JWT", jwt_secret)
    monkeypatch.setenv("SEPOLIA_PRIVATE_KEY", sepolia_pk)
    monkeypatch.setenv("PAYER_PRIVATE_KEY", payer_pk)
    monkeypatch.setenv("SEPOLIA_RPC_URL", rpc_url)

    # Offline pin stub (so PINATA_JWT in env never triggers a real Pinata HTTP upload).
    def fake_pin_json(record):
        uri, _path = rfd._pin_local_only(record)
        return uri

    monkeypatch.setattr(storage, "pin_json", fake_pin_json)
    state = fake_chain_env["state"]
    provider = fake_chain_env["provider"]
    ckpt_dir = isolated_env["checkpoints_dir"]
    _grant_base_agent_roles(state)

    rc = rfd.main(["--auto-only"])
    assert rc == 0, f"run failed: {capsys.readouterr().err}"
    captured = capsys.readouterr()

    deal_id_bytes = next(iter(state.decisions.keys()))
    ckpt_path = _checkpoint_file(ckpt_dir, deal_id_bytes)
    assert ckpt_path.name == f"{Web3.to_hex(deal_id_bytes)}.json"
    raw_text = ckpt_path.read_text(encoding="utf-8")
    ckpt = json.loads(raw_text)

    _assert_secrets_absent(
        raw_text, [AGENT_PK, APPROVER_PK, PAYER_PK, "0x" + sepolia_pk, sepolia_pk, jwt_secret]
    )
    assert rpc_url not in raw_text and "rpc-api-key-9988776655441122" not in raw_text
    _assert_secrets_absent(
        captured.out + captured.err,
        [AGENT_PK, APPROVER_PK, PAYER_PK, "0x" + sepolia_pk, sepolia_pk, jwt_secret],
    )

    # Required schema fields: deal_id string, bytes32 dealId, DealIntent fields, steps+tx hashes, timestamp.
    assert isinstance(ckpt["deal_id"], str) and ckpt["deal_id"].startswith("dealchain:")
    assert ckpt["dealId"].lower() == Web3.to_hex(deal_id_bytes).lower()
    for field in ("account_id", "partner_id", "value_usd", "discount_pct", "partner_share_pct", "milestones", "rationale"):
        assert field in ckpt["intent"], f"missing DealIntent field {field}"
    assert isinstance(ckpt["timestamp"], str) and ckpt["timestamp"]
    completed_names = [s["step"] for s in ckpt["completed_steps"]]
    assert completed_names == [
        "recordDecision",
        "mint",
        "createDeal",
        "approve",
        "fund",
        "confirmMilestone",
    ]
    actual_hashes = {t["function"]: t["hash"] for t in provider.sent_txs}
    for item in ckpt["completed_steps"]:
        assert item["tx_hash"] == actual_hashes[item["step"]]
        assert chain_client.explorer_tx_url(item["tx_hash"]).startswith(
            "https://sepolia.etherscan.io/tx/0x"
        )

    # Defense-in-depth: write_checkpoint also scrubs secret fields and embedded secret strings.
    unit_dir = isolated_env["tmp_path"] / "unit_ckpt"
    out_path = rfd.write_checkpoint(
        deal_id_label=ckpt["deal_id"],
        deal_id_bytes32=deal_id_bytes,
        intent_fields={"account_id": "A0015", "note": f"accidentally embedded {AGENT_PK} and {jwt_secret}"},
        completed_steps={"recordDecision": provider.sent_txs[0]["hash"]},
        extra={"private_key": AGENT_PK, "pinata_jwt": jwt_secret, "api_key": "topsecretapikey"},
        directory=unit_dir,
    )
    unit_raw = out_path.read_text(encoding="utf-8")
    _assert_secrets_absent(unit_raw, [AGENT_PK, jwt_secret, "topsecretapikey"])
    unit_data = json.loads(unit_raw)
    assert "private_key" not in unit_data and "pinata_jwt" not in unit_data and "api_key" not in unit_data


def test_dry_run_writes_no_checkpoints_and_rejects_resume(
    monkeypatch, capsys, isolated_env
):
    ckpt_dir = isolated_env["checkpoints_dir"]

    rc = rfd.main(["--dry-run", "--auto-only"])
    assert rc == 0
    capsys.readouterr()
    files_after_dry = (
        [p for p in ckpt_dir.rglob("*") if p.is_file()] if ckpt_dir.exists() else []
    )
    assert files_after_dry == []

    # --resume + --dry-run must fail cleanly with exit 1 and never touch chain clients.
    mock_dl = MagicMock(side_effect=AssertionError("DecisionLogClient used"))
    mock_esc = MagicMock(side_effect=AssertionError("EscrowClient used"))
    monkeypatch.setattr(rfd, "DecisionLogClient", mock_dl)
    monkeypatch.setattr(rfd, "EscrowClient", mock_esc)

    rc2 = rfd.main(["--dry-run", "--resume", "dealchain:A0015:P012:2026-01-01T00:00:00+00:00"])
    captured = capsys.readouterr()
    assert rc2 == 1
    assert "--resume cannot be combined with --dry-run" in captured.err
    assert mock_dl.call_count == 0 and mock_esc.call_count == 0
    files_after_reject = (
        [p for p in ckpt_dir.rglob("*") if p.is_file()] if ckpt_dir.exists() else []
    )
    assert files_after_reject == []

