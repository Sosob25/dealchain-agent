"""Offline tests for EscrowClient and DealIntent -> escrow terms mapping."""

from __future__ import annotations

import json
import logging

import pytest
from eth_account import Account
from web3 import Web3

from agent import chain_client, storage
from agent.chain_client import (
    ChainClientConfigError,
    ChainTransactionError,
    EscrowClient,
    format_usdc,
    intent_to_escrow_terms,
    keccak_role,
    to_usdc_units,
)
from agent.data_access import load_accounts, load_partners
from agent.models import DealIntent, MilestoneIntent
from agent.structuring import propose_deal
from tests.escrow_fakes import ROLE_HASHES, FakeEscrowProvider

TEST_PK = "0x" + "22" * 32
PAYER_PK = "0x" + "33" * 32
PARTNER_PK = "0x" + "44" * 32
DEPLOYER_PK = "0x" + "55" * 32

AGENT_ADDR = Account.from_key(bytes.fromhex("22" * 32)).address
PAYER_ADDR = Account.from_key(bytes.fromhex("33" * 32)).address
PARTNER_ADDR = Account.from_key(bytes.fromhex("44" * 32)).address
COMPANY_ADDR = Web3.to_checksum_address("0x" + "66" * 20)
DEPLOYER_ADDR = Account.from_key(bytes.fromhex("55" * 32)).address


@pytest.fixture(autouse=True)
def isolate_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(chain_client, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setattr(storage, "DEFAULT_ENV_PATH", env_file)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    for var in (
        "SEPOLIA_RPC_URL",
        "AGENT_PRIVATE_KEY",
        "PAYER_PRIVATE_KEY",
        "PINATA_JWT",
        "COMPANY_TREASURY_ADDRESS",
    ):
        monkeypatch.delenv(var, raising=False)

    import requests
    from unittest.mock import MagicMock

    monkeypatch.setattr(
        requests.Session,
        "request",
        MagicMock(side_effect=AssertionError("unexpected HTTP request in offline test")),
    )
    return tmp_path


@pytest.fixture
def chain(tmp_path):
    provider = FakeEscrowProvider(DEPLOYER_ADDR)
    addresses_path = tmp_path / "sepolia.json"
    addresses_path.write_text(
        json.dumps({"chainId": 11155111, **provider.state.addresses}),
        encoding="utf-8",
    )
    w3 = Web3(provider)
    return provider, w3, addresses_path


def make_client(chain, private_key: str | None = TEST_PK, **kwargs) -> EscrowClient:
    _provider, w3, addresses_path = chain
    return EscrowClient(
        rpc_url="https://sepolia.example.invalid",
        private_key=private_key,
        addresses_path=addresses_path,
        w3=w3,
        **kwargs,
    )


def make_intent(**overrides) -> DealIntent:
    base = dict(
        account_id="ACCT-1",
        partner_id="PARTNER-1",
        value_usd=100_000.0,
        discount_pct=5.0,
        partner_share_pct=15.0,
        milestones=[
            MilestoneIntent(no=1, description="M1", percent=24),
            MilestoneIntent(no=2, description="M2", percent=30),
            MilestoneIntent(no=3, description="M3", percent=14),
            MilestoneIntent(no=4, description="M4", percent=32),
        ],
    )
    base.update(overrides)
    return DealIntent(**base)


def grant_agent_roles(state) -> None:
    state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)


def create_and_fund(
    client: EscrowClient, deal_id: str, intent: DealIntent | None = None
) -> DealIntent:
    intent = intent or make_intent()
    client.create_escrow(
        deal_id,
        intent,
        payer=PAYER_ADDR,
        partner_address=PARTNER_ADDR,
        company_address=COMPANY_ADDR,
    )
    client.approve_usdc(
        client.deal_escrow_address, intent.value_usd, owner_key=PAYER_PK
    )
    client.fund_escrow(deal_id, payer_key=PAYER_PK)
    return intent


# ---------------------------------------------------------------------------
# Unit helpers
# ---------------------------------------------------------------------------


def test_usdc_unit_conversion_and_formatting():
    assert to_usdc_units(45_000) == 45_000_000_000
    assert to_usdc_units("1234.567890") == 1_234_567_890
    assert to_usdc_units("0.000001") == 1
    assert format_usdc(45_000_000_000) == "45000.000000"
    assert format_usdc(1) == "0.000001"
    assert format_usdc(0) == "0.000000"

    with pytest.raises(ChainClientConfigError):
        to_usdc_units("0.0000001")  # sub-micro-USDC precision not representable
    with pytest.raises(ChainClientConfigError):
        to_usdc_units(-5)
    with pytest.raises(ChainClientConfigError):
        to_usdc_units("not-a-number")


def test_keccak_role():
    assert keccak_role("DEAL_MANAGER_ROLE") == Web3.keccak(text="DEAL_MANAGER_ROLE")
    assert keccak_role("CONFIRMER_ROLE") == ROLE_HASHES["CONFIRMER_ROLE"]


def test_intent_to_escrow_terms_maps_milestones_and_partner_share():
    intent = make_intent()
    terms = intent_to_escrow_terms(intent, PARTNER_ADDR, COMPANY_ADDR)
    assert terms["total_amount"] == 100_000_000_000
    assert terms["milestone_bps"] == [2400, 3000, 1400, 3200]
    assert terms["beneficiaries"] == [PARTNER_ADDR, COMPANY_ADDR]
    assert terms["split_bps"] == [1500, 8500]
    assert terms["partner_share_bps"] == 1500
    assert terms["company_share_bps"] == 8500


def test_intent_to_escrow_terms_accepts_record_dict_and_from_propose_deal():
    intent = make_intent()
    # Passing a full audit record dict with nested deal_intent also works.
    terms = intent_to_escrow_terms(
        {"deal_intent": intent.model_dump(mode="json")}, PARTNER_ADDR, COMPANY_ADDR
    )
    assert terms["total_amount"] == 100_000_000_000

    # Real output from agent.structuring.propose_deal maps cleanly.
    accounts = load_accounts()
    partners = load_partners()
    verified = partners[partners["kyc_status"] == "verified"]
    chosen = None
    for _, prow in verified.iterrows():
        for _, arow in accounts.head(10).iterrows():
            try:
                cand = propose_deal(arow["account_id"], prow["partner_id"])
                chosen = cand
                break
            except ValueError:
                continue
        if chosen is not None:
            break
    assert chosen is not None, "Expected at least one unblocked proposal from synthetic CSV data"
    terms2 = intent_to_escrow_terms(chosen, PARTNER_ADDR, COMPANY_ADDR)
    assert 2 <= len(terms2["milestone_bps"]) <= 4
    assert sum(terms2["milestone_bps"]) == 10_000
    assert all(b > 0 for b in terms2["milestone_bps"])
    assert sum(terms2["split_bps"]) == 10_000
    assert terms2["total_amount"] == to_usdc_units(chosen.value_usd)
    assert terms2["partner_share_bps"] == round(chosen.partner_share_pct * 100)


@pytest.mark.parametrize(
    "bad_intent",
    [
        make_intent(milestones=[MilestoneIntent(no=1, description="only", percent=100)]),
        make_intent(
            milestones=[
                MilestoneIntent(no=i, description="m", percent=20) for i in range(1, 6)
            ]
        ),
        make_intent(
            milestones=[
                MilestoneIntent(no=1, description="m1", percent=60),
                MilestoneIntent(no=2, description="m2", percent=30),
            ]
        ),
        make_intent(
            milestones=[
                MilestoneIntent(no=1, description="m1", percent=100),
                MilestoneIntent(no=2, description="m2", percent=0),
            ]
        ),
        make_intent(value_usd=0),
        make_intent(value_usd=-100),
        make_intent(value_usd=0.0000001),
        make_intent(partner_share_pct=33.333),  # non-integer bps
    ],
)
def test_intent_to_escrow_terms_invalid_inputs(bad_intent):
    with pytest.raises(ChainClientConfigError):
        intent_to_escrow_terms(bad_intent, PARTNER_ADDR, COMPANY_ADDR)


def test_intent_to_escrow_terms_rejects_zero_or_invalid_beneficiary():
    intent = make_intent()
    with pytest.raises(ChainClientConfigError):
        intent_to_escrow_terms(intent, "0x0000000000000000000000000000000000000000", COMPANY_ADDR)
    with pytest.raises(ChainClientConfigError):
        intent_to_escrow_terms(intent, PARTNER_ADDR, "not-an-address")


# ---------------------------------------------------------------------------
# Constructor config
# ---------------------------------------------------------------------------


def test_constructor_requires_config_and_signer(chain, tmp_path, monkeypatch):
    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)

    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)
    with pytest.raises(ChainClientConfigError):
        EscrowClient(rpc_url=None, private_key=TEST_PK)  # missing RPC URL
    monkeypatch.setenv("SEPOLIA_RPC_URL", "https://sepolia.example.invalid")

    _provider, w3, addresses_path = chain
    with pytest.raises(ChainClientConfigError):
        EscrowClient(
            rpc_url="https://sepolia.example.invalid",
            private_key=None,
            addresses_path=addresses_path,
            w3=w3,
        )

    # Read-only mode works without a key.
    ro_client = EscrowClient(
        rpc_url="https://sepolia.example.invalid",
        private_key=None,
        addresses_path=addresses_path,
        w3=w3,
        require_signer=False,
    )
    assert ro_client.signer_address is None
    assert ro_client.get_usdc_balance(PAYER_ADDR) == 0
    with pytest.raises(ChainClientConfigError):
        ro_client.mint_usdc(PAYER_ADDR, 10)

    # Chain id mismatch rejected.
    wrong_provider = FakeEscrowProvider(DEPLOYER_ADDR, chain_id=1)
    with pytest.raises(ChainClientConfigError):
        EscrowClient(
            rpc_url="https://sepolia.example.invalid",
            private_key=TEST_PK,
            addresses_path=addresses_path,
            w3=Web3(wrong_provider),
        )

    # Missing deployment address key rejected.
    bad_addr_file = tmp_path / "bad_sepolia.json"
    bad_addr_file.write_text(json.dumps({"chainId": 11155111, "MockUSDC": PARTNER_ADDR}))
    with pytest.raises(ChainClientConfigError):
        EscrowClient(
            rpc_url="https://sepolia.example.invalid",
            private_key=TEST_PK,
            addresses_path=bad_addr_file,
            w3=w3,
        )

    # Missing artifacts dir rejected.
    with pytest.raises(ChainClientConfigError):
        EscrowClient(
            rpc_url="https://sepolia.example.invalid",
            private_key=TEST_PK,
            addresses_path=addresses_path,
            artifacts_dir=tmp_path / "no_artifacts",
            w3=w3,
        )


# ---------------------------------------------------------------------------
# Mocked chain execution
# ---------------------------------------------------------------------------


def test_mint_and_approve_usdc(chain, capsys):
    provider, _w3, _addr_path = chain
    client = make_client(chain)

    mint_hash = client.mint_usdc(PAYER_ADDR, "2500.5")
    assert mint_hash.startswith("0x") and len(mint_hash) == 66
    assert provider.state.usdc_of(PAYER_ADDR) == 2_500_500_000
    assert provider.state.usdc_of(AGENT_ADDR) == 0

    tx0 = provider.sent_txs[-1]
    assert tx0["contract"] == "MockUSDC" and tx0["function"] == "mint"
    assert Account.recover_transaction(tx0["raw"]) == AGENT_ADDR

    approve_hash = client.approve_escrow("2500.5", owner_key=PAYER_PK)
    assert approve_hash != mint_hash
    assert (
        client.get_usdc_allowance(PAYER_ADDR) == 2_500_500_000
    )
    tx1 = provider.sent_txs[-1]
    assert tx1["contract"] == "MockUSDC" and tx1["function"] == "approve"
    assert Account.recover_transaction(tx1["raw"]) == PAYER_ADDR

    out = capsys.readouterr().out
    for h in (mint_hash, approve_hash):
        assert h in out
        assert f"https://sepolia.etherscan.io/tx/{h}" in out
    assert TEST_PK not in out and PAYER_PK not in out


def test_full_escrow_flow_with_four_milestones_and_withdraw(chain, capsys):
    provider, _w3, _addr_path = chain
    grant_agent_roles(provider.state)
    client = make_client(chain)

    deal_id_label = "escrow-demo-deal-42"
    deal_id_bytes = chain_client.to_bytes32(deal_id_label)
    provider.state.seed_decision(
        deal_id_bytes, status=0, uri="ipfs://bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
    )
    assert client.is_decision_approved(deal_id_bytes) is True

    # Fund payer via public mint first.
    client.mint_usdc(PAYER_ADDR, 100_000)
    intent = create_and_fund(client, deal_id_label)

    deal_after_fund = client.get_deal(deal_id_bytes)
    assert deal_after_fund is not None
    assert deal_after_fund["payer"] == PAYER_ADDR
    assert deal_after_fund["totalAmount"] == 100_000_000_000
    assert deal_after_fund["fundedAmount"] == 100_000_000_000
    assert deal_after_fund["funded"] is True
    assert deal_after_fund["milestoneBps"] == [2400, 3000, 1400, 3200]
    assert deal_after_fund["released"] == [False, False, False, False]
    assert deal_after_fund["dealId"] == Web3.to_hex(deal_id_bytes)

    assert client.get_usdc_balance(client.deal_escrow_address) == 100_000_000_000
    assert provider.state.splits[deal_id_bytes] == (
        [PARTNER_ADDR, COMPANY_ADDR],
        [1500, 8500],
    )

    partner_before = client.get_balances(PARTNER_ADDR, deal_id_bytes)
    company_before = client.get_balances(COMPANY_ADDR, deal_id_bytes)
    assert partner_before["withdrawable_units"] == 0
    assert partner_before["deal_withdrawable_units"] == 0
    assert company_before["withdrawable_units"] == 0

    # Release milestone 1 (index 0) -> 24,000 USDC released: 15% partner, 85% company.
    rel1_hash = client.release_milestone(deal_id_bytes, 0)
    assert rel1_hash.startswith("0x")
    partner_after = client.get_balances(PARTNER_ADDR, deal_id_bytes)
    company_after = client.get_balances(COMPANY_ADDR, deal_id_bytes)

    assert partner_after["deal_withdrawable_units"] == 3_600_000_000
    assert partner_after["withdrawable_units"] == 3_600_000_000
    assert partner_after["mock_usdc_units"] == 0  # pull-payment model
    assert partner_after["deal_withdrawable_formatted"] == "3600.000000"

    assert company_after["deal_withdrawable_units"] == 20_400_000_000
    assert company_after["withdrawable_units"] == 20_400_000_000
    assert company_after["mock_usdc_units"] == 0

    assert client.get_usdc_balance(client.deal_escrow_address) == 76_000_000_000
    assert client.get_usdc_balance(client.revenue_share_address) == 24_000_000_000

    # Release milestones 2..4 in order -> exact totals 15,000 and 85,000 USDC.
    client.release_milestone(deal_id_bytes, 1)
    client.confirm_milestone(deal_id_bytes, 2)  # alias works too
    client.release_milestone(deal_id_bytes, 3)

    deal_final = client.get_deal(deal_id_bytes)
    assert deal_final["releasedCount"] == 4
    assert deal_final["releasedTotal"] == 100_000_000_000
    assert deal_final["released"] == [True, True, True, True]
    assert client.get_usdc_balance(client.deal_escrow_address) == 0
    assert client.get_withdrawable(PARTNER_ADDR, deal_id_bytes) == 15_000_000_000
    assert client.get_withdrawable(COMPANY_ADDR, deal_id_bytes) == 85_000_000_000

    # Beneficiary pulls its own funds via RevenueShare.withdraw().
    partner_wallet_before = client.get_usdc_balance(PARTNER_ADDR)
    client.withdraw_revenue_share(beneficiary_key=PARTNER_PK)
    assert client.get_usdc_balance(PARTNER_ADDR) == partner_wallet_before + 15_000_000_000
    assert client.get_withdrawable(PARTNER_ADDR) == 0

    # Non-existent deal returns None.
    assert client.get_deal(Web3.keccak(text="never-created")) is None

    out = capsys.readouterr().out
    assert TEST_PK not in out and PAYER_PK not in out and PARTNER_PK not in out


def test_release_math_remainder_goes_to_first_beneficiary(chain):
    provider, _w3, _addr_path = chain
    grant_agent_roles(provider.state)
    client = make_client(chain)
    deal_id = Web3.to_hex(Web3.keccak(text="remainder-test"))
    provider.state.seed_decision(chain_client.to_bytes32(deal_id), status=0)

    # total 10,001 micro-USDC (0.010001 USDC) -> integer division dust test.
    intent = DealIntent(
        account_id="A",
        partner_id="P",
        value_usd=1.0,
        discount_pct=0.0,
        partner_share_pct=33.33,  # 3333 bps
        milestones=[
            MilestoneIntent(no=1, description="a", percent=33),
            MilestoneIntent(no=2, description="b", percent=67),
        ],
    )
    client.create_escrow(
        deal_id,
        intent,
        payer=AGENT_ADDR,
        partner_address=PARTNER_ADDR,
        company_address=COMPANY_ADDR,
        total_amount_usdc="0.010001",
    )
    client.mint_usdc(AGENT_ADDR, "0.010001")
    client.approve_escrow("0.010001")
    client.fund_escrow(deal_id)
    client.release_milestone(deal_id, 0)  # 10001 * 3300 // 10000 = 3300

    amount_ms1 = (10001 * 3300) // 10000  # 3300 units
    p_share = (amount_ms1 * 3333) // 10000
    c_share = (amount_ms1 * (10000 - 3333)) // 10000
    remainder = amount_ms1 - (p_share + c_share)
    assert client.get_withdrawable(PARTNER_ADDR, deal_id) == p_share + remainder
    assert client.get_withdrawable(COMPANY_ADDR, deal_id) == c_share
    assert (
        client.get_withdrawable(PARTNER_ADDR, deal_id)
        + client.get_withdrawable(COMPANY_ADDR, deal_id)
        == amount_ms1
    )


def test_role_and_approval_reverts(chain):
    provider, _w3, _addr_path = chain
    client = make_client(chain)
    intent = make_intent()
    deal_id = Web3.to_hex(Web3.keccak(text="roles-test"))
    deal_id_bytes = chain_client.to_bytes32(deal_id)
    provider.state.seed_decision(deal_id_bytes, status=0)

    # Missing DEAL_MANAGER_ROLE -> clear error, no transaction sent.
    with pytest.raises(ChainTransactionError) as exc_info:
        client.create_escrow(
            deal_id,
            intent,
            payer=PAYER_ADDR,
            partner_address=PARTNER_ADDR,
            company_address=COMPANY_ADDR,
        )
    assert "DEAL_MANAGER_ROLE" in str(exc_info.value)
    assert len(provider.sent_txs) == 0

    # With DEAL_MANAGER_ROLE, creating the approved deal succeeds.
    provider.state.grant_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR)
    client.create_escrow(
        deal_id,
        intent,
        payer=PAYER_ADDR,
        partner_address=PARTNER_ADDR,
        company_address=COMPANY_ADDR,
    )

    # Decision not approved (PendingApproval status 1) -> isApproved False, revert.
    provider.state.seed_decision(
        Web3.keccak(text="pending-deal"), status=1
    )
    pending_hex = Web3.to_hex(Web3.keccak(text="pending-deal"))
    assert client.is_decision_approved(pending_hex) is False
    with pytest.raises(ChainTransactionError) as exc2:
        client.create_escrow(
            pending_hex,
            intent,
            payer=PAYER_ADDR,
            partner_address=PARTNER_ADDR,
            company_address=COMPANY_ADDR,
        )
    assert "isApproved" in str(exc2.value) or "DecisionNotApproved" in str(exc2.value)

    # Approved via recordApproval (status 2) -> isApproved True and createDeal succeeds.
    pending_bytes = chain_client.to_bytes32(pending_hex)
    provider.state.decisions[pending_bytes]["status"] = 2
    assert client.is_decision_approved(pending_hex) is True
    client.create_escrow(
        pending_hex,
        intent,
        payer=PAYER_ADDR,
        partner_address=PARTNER_ADDR,
        company_address=COMPANY_ADDR,
    )

    # Funding by non-payer fails (OnlyPayer); funding by payer works with explicit key.
    provider.state.set_usdc(PAYER_ADDR, 200_000_000_000)
    with pytest.raises(ChainTransactionError) as exc_only_payer:
        client.fund_escrow(deal_id)  # signed by AGENT_ADDR, payer is PAYER_ADDR
    assert "deal.payer" in str(exc_only_payer.value) or "OnlyPayer" in str(exc_only_payer.value)
    client.approve_escrow(intent.value_usd, owner_key=PAYER_PK)
    client.fund_escrow(deal_id, payer_key=PAYER_PK)

    # Release requires CONFIRMER_ROLE and strict in-order index.
    with pytest.raises(ChainTransactionError) as exc_no_confirmer:
        client.release_milestone(deal_id, 0)
    assert "CONFIRMER_ROLE" in str(exc_no_confirmer.value)

    provider.state.grant_role("DealEscrow", "CONFIRMER_ROLE", AGENT_ADDR)
    with pytest.raises(ChainTransactionError):
        client.release_milestone(deal_id, 1)  # out of order
    client.release_milestone(deal_id, 0)
    with pytest.raises(ChainTransactionError):
        client.release_milestone(deal_id, 0)  # already released


def test_onchain_receipt_status_zero_raises_with_explorer_link(chain):
    provider, _w3, _addr_path = chain
    client = make_client(chain)
    provider.next_receipt_status = 0
    with pytest.raises(ChainTransactionError) as exc_info:
        client.mint_usdc(PAYER_ADDR, 10)
    msg = str(exc_info.value)
    assert "reverted on-chain" in msg
    assert "https://sepolia.etherscan.io/tx/0x" in msg


def test_escrow_role_checks(chain):
    provider, _w3, _addr_path = chain
    client = make_client(chain)
    checks0 = client.escrow_role_checks(AGENT_ADDR)
    assert checks0 == {
        "deal_manager_role": False,
        "confirmer_role": False,
        "revenue_share_escrow_role": True,  # DealEscrow already wired on RevenueShare
    }

    grant_agent_roles(provider.state)
    assert all(client.escrow_role_checks(AGENT_ADDR).values())

    # If RevenueShare.ESCROW_ROLE is revoked from DealEscrow contract, createDeal
    # fails (its internal configureSplit call reverts) and role check flags it.
    provider.state.revoke_role(
        "RevenueShare", "ESCROW_ROLE", client.deal_escrow_address
    )
    assert client.escrow_role_checks(AGENT_ADDR)["revenue_share_escrow_role"] is False
    b32 = Web3.keccak(text="missing-escrow-role")
    provider.state.seed_decision(b32, status=0)
    with pytest.raises(ChainTransactionError):
        client.create_escrow(
            b32,
            make_intent(),
            payer=PAYER_ADDR,
            partner_address=PARTNER_ADDR,
            company_address=COMPANY_ADDR,
        )
    provider.state.grant_role_hash(
        "RevenueShare", ROLE_HASHES["ESCROW_ROLE"], client.deal_escrow_address
    )
    assert client.has_role("DealEscrow", "DEAL_MANAGER_ROLE", AGENT_ADDR) is True
    assert (
        client.has_role("RevenueShare", "ESCROW_ROLE", client.deal_escrow_address) is True
    )
    with pytest.raises(ChainClientConfigError):
        client.has_role("NonExistentContract", "DEAL_MANAGER_ROLE", AGENT_ADDR)


# ---------------------------------------------------------------------------
# Key confidentiality
# ---------------------------------------------------------------------------


def test_private_keys_never_leak_in_errors_or_output(chain, capsys, caplog):
    provider, _w3, _addr_path = chain
    client = make_client(chain)

    # Inject exception message that literally contains the private key (hex with and without 0x).
    provider.fail_estimate_with = RuntimeError(
        f"provider exploded with {TEST_PK} and bare {TEST_PK[2:]}"
    )
    with caplog.at_level(logging.INFO):
        with pytest.raises(ChainTransactionError) as exc_info:
            client.mint_usdc(PAYER_ADDR, 100)
    msg = str(exc_info.value)
    assert TEST_PK not in msg
    assert TEST_PK[2:] not in msg
    assert "<redacted>" in msg

    # Also for explicit payer_key override on fund_escrow during send.
    provider.fail_estimate_with = None
    provider.fail_send_with = RuntimeError(f"send failed key={PAYER_PK}")
    with pytest.raises(ChainTransactionError) as exc_info2:
        client.fund_escrow(Web3.keccak(text="any"), payer_key=PAYER_PK)
    assert PAYER_PK not in str(exc_info2.value)
    assert PAYER_PK[2:] not in str(exc_info2.value)

    captured = capsys.readouterr()
    assert TEST_PK not in captured.out and TEST_PK not in captured.err
    assert TEST_PK[2:] not in captured.out and TEST_PK[2:] not in captured.err
    assert PAYER_PK not in captured.out and PAYER_PK not in captured.err
    assert TEST_PK not in caplog.text and PAYER_PK not in caplog.text
