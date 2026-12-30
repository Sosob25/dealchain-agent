"""Offline tests for agent/chain_client.py and scripts/record_sample_decision.py."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import rlp
from eth_abi import decode as abi_decode
from eth_account import Account
from web3 import Web3
from web3.providers.base import BaseProvider

from agent import chain_client
from agent.audit import canonical_json
from agent.chain_client import (
    DEFAULT_ARTIFACT_PATH,
    ChainClientConfigError,
    ChainTransactionError,
    DecisionLogClient,
    explorer_tx_url,
    keccak_decision_hash,
    status_to_uint8,
)
import scripts.record_sample_decision as sample_script

TEST_PK = "0x" + "11" * 32  # deterministic test-only key, never used on-chain
EXPECTED_SENDER = Account.from_key(bytes.fromhex("11" * 32)).address
CONTRACT_ADDRESS = Web3.to_checksum_address("0x" + "ab" * 20)
EXPECTED_SELECTOR = Web3.keccak(
    text="recordDecision(bytes32,bytes32,uint8,uint8,bytes32,string)"
)[:4]

RECORD_DECISION_ABI = [
    {
        "inputs": [
            {"internalType": "bytes32", "name": "dealId", "type": "bytes32"},
            {"internalType": "bytes32", "name": "recordHash", "type": "bytes32"},
            {"internalType": "enum DecisionLog.Status", "name": "status", "type": "uint8"},
            {"internalType": "uint8", "name": "requiredApprover", "type": "uint8"},
            {"internalType": "bytes32", "name": "policyVersion", "type": "bytes32"},
            {"internalType": "string", "name": "uri", "type": "string"},
        ],
        "name": "recordDecision",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "bytes32", "name": "dealId", "type": "bytes32"},
            {"internalType": "address", "name": "approver", "type": "address"},
            {"internalType": "uint8", "name": "approverRole", "type": "uint8"},
            {"internalType": "bool", "name": "approved", "type": "bool"},
            {"internalType": "bytes32", "name": "approvalHash", "type": "bytes32"},
        ],
        "name": "recordApproval",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
]


class FakeSepoliaProvider(BaseProvider):
    """In-memory JSON-RPC provider: real web3.py encoding/signing, zero network I/O."""

    def __init__(
        self,
        chain_id: int = 11155111,
        receipt_status: int = 1,
        on_get_receipt=None,
    ):
        super().__init__()
        self._chain_id = chain_id
        self._receipt_status = receipt_status
        self._on_get_receipt = on_get_receipt
        self.raw_transactions: list[bytes] = []

    def is_connected(self) -> bool:
        return True

    def make_request(self, method, params):
        result = None
        if method == "eth_chainId":
            result = hex(self._chain_id)
        elif method == "eth_maxPriorityFeePerGas":
            result = hex(10**9)
        elif method == "eth_getTransactionCount":
            result = "0x0"
        elif method == "eth_estimateGas":
            result = hex(150_000)
        elif method == "eth_getBlockByNumber":
            result = {
                "number": "0x1",
                "hash": "0x" + "00" * 32,
                "parentHash": "0x" + "00" * 32,
                "timestamp": "0x1",
                "baseFeePerGas": hex(10**9),
                "gasLimit": "0x1000000",
                "gasUsed": "0x0",
                "size": "0x0",
                "transactions": [],
            }
        elif method == "eth_sendRawTransaction":
            p = params[0]
            raw = bytes(p) if isinstance(p, (bytes, bytearray)) else bytes.fromhex(p[2:])
            self.raw_transactions.append(raw)
            result = Web3.to_hex(Web3.keccak(raw))
        elif method == "eth_getTransactionReceipt":
            if self._on_get_receipt is not None:
                self._on_get_receipt()
            p = params[0]
            tx_hash = p if isinstance(p, str) else Web3.to_hex(bytes(p))
            result = {
                "transactionHash": tx_hash,
                "transactionIndex": "0x0",
                "blockNumber": "0x1",
                "blockHash": "0x" + "00" * 32,
                "from": EXPECTED_SENDER.lower(),
                "to": CONTRACT_ADDRESS.lower(),
                "gasUsed": "0x100",
                "cumulativeGasUsed": "0x100",
                "effectiveGasPrice": hex(10**9),
                "contractAddress": None,
                "logs": [],
                "logsBloom": "0x" + "00" * 256,
                "status": hex(self._receipt_status),
                "type": "0x2",
            }
        else:
            raise AssertionError(f"Unexpected RPC method: {method}")
        return {"jsonrpc": "2.0", "id": 1, "result": result}


@pytest.fixture(autouse=True)
def isolate_dotenv(tmp_path, monkeypatch):
    """Never read the developer's real .env or write to real data/decisions/."""
    empty_env = tmp_path / ".env"
    empty_env.write_text("", encoding="utf-8")
    monkeypatch.setattr("agent.chain_client.DEFAULT_ENV_PATH", empty_env)
    monkeypatch.setattr("agent.storage.DEFAULT_ENV_PATH", empty_env)
    monkeypatch.setenv("DECISIONS_STORE_DIR", str(tmp_path / "decisions"))
    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("PINATA_JWT", raising=False)


@pytest.fixture
def config_files(tmp_path) -> tuple[Path, Path]:
    addresses = tmp_path / "sepolia.json"
    addresses.write_text(
        json.dumps({"chainId": 11155111, "DecisionLog": CONTRACT_ADDRESS}), encoding="utf-8"
    )
    artifact = tmp_path / "DecisionLog.json"
    artifact.write_text(json.dumps({"abi": RECORD_DECISION_ABI}), encoding="utf-8")
    return addresses, artifact


def make_client(config_files, provider=None) -> tuple[DecisionLogClient, FakeSepoliaProvider]:
    addresses, artifact = config_files
    provider = provider or FakeSepoliaProvider()
    w3 = Web3(provider)
    client = DecisionLogClient(
        rpc_url="https://sepolia.example.invalid",
        private_key=TEST_PK,
        addresses_path=addresses,
        artifact_path=artifact,
        w3=w3,
    )
    return client, provider


def sample_decision() -> dict:
    return {
        "deal_id": "DEAL-1001",
        "status": "auto_approved",
        "required_approver": "none",
        "policy_version": "ab" * 32,
        "discount_pct": 5.0,
    }


def decode_raw_tx(raw: bytes) -> tuple[bytes, bytes]:
    """Return (to_address_bytes, calldata) from an EIP-1559 signed transaction."""
    assert raw[0] == 0x02
    fields = rlp.decode(raw[1:])
    return bytes(fields[5]), bytes(fields[7])


def test_records_decision_with_keccak_and_exact_signature(config_files, capsys):
    client, provider = make_client(config_files)
    decision = sample_decision()

    tx_hash = client.record_decision(decision, uri="ipfs://dealchain/decision-1001.json")

    assert tx_hash.startswith("0x") and len(tx_hash) == 66
    assert explorer_tx_url(tx_hash) == f"https://sepolia.etherscan.io/tx/{tx_hash}"
    assert explorer_tx_url(tx_hash[2:]) == f"https://sepolia.etherscan.io/tx/{tx_hash}"

    printed = capsys.readouterr().out
    assert tx_hash in printed
    assert f"https://sepolia.etherscan.io/tx/{tx_hash}" in printed
    assert len(provider.raw_transactions) == 1

    to_addr, calldata = decode_raw_tx(provider.raw_transactions[0])
    assert Web3.to_checksum_address(to_addr) == CONTRACT_ADDRESS
    assert Account.recover_transaction(provider.raw_transactions[0]) == EXPECTED_SENDER
    assert calldata[:4] == EXPECTED_SELECTOR

    deal_id, record_hash_b32, status_u8, approver_u8, policy_b32, uri = abi_decode(
        ["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata[4:]
    )
    assert len(deal_id) == 32 and deal_id != b"\x00" * 32
    assert record_hash_b32 == Web3.keccak(text=canonical_json(decision))
    assert record_hash_b32 == keccak_decision_hash(decision)
    assert len(record_hash_b32) == 32
    assert status_u8 == 0
    assert approver_u8 == 0
    assert policy_b32 == bytes.fromhex("ab" * 32)
    assert uri == "ipfs://dealchain/decision-1001.json"


def test_maps_python_and_solidity_statuses_and_approver_tiers(config_files):
    client, provider = make_client(config_files)

    client.record_decision({"status": "needs_approval", "required_approver": "regional_head", "policy_version": "policy-v1"}, uri="")
    client.record_decision({"status": "rejected", "policy_version": "cd" * 32}, required_approver=1, uri="")

    _, calldata1 = decode_raw_tx(provider.raw_transactions[0])
    _, calldata2 = decode_raw_tx(provider.raw_transactions[1])
    args1 = abi_decode(["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata1[4:])
    args2 = abi_decode(["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata2[4:])

    assert args1[2] == 1 and args1[3] == 2  # PendingApproval, regional_head
    assert args2[2] == 3 and args2[3] == 1  # Rejected, compliance

    assert status_to_uint8("AutoApproved") == 0
    assert status_to_uint8("PendingApproval") == 1
    with pytest.raises(ChainClientConfigError):
        status_to_uint8("Approved")  # enum 2 is on-chain-only via recordApproval
    with pytest.raises(ChainClientConfigError):
        status_to_uint8(2)


def test_reads_address_from_deployments_and_abi_from_artifact(config_files):
    addresses_path, _ = config_files
    custom_addr = Web3.to_checksum_address("0x" + "42" * 20)
    addresses_path.write_text(json.dumps({"chainId": 11155111, "DecisionLog": custom_addr}), encoding="utf-8")

    client, _ = make_client(config_files)
    assert client.decision_log_address == custom_addr
    assert client.contract.address == custom_addr


def test_works_with_compiled_hardhat_artifact_if_present():
    if not DEFAULT_ARTIFACT_PATH.exists():
        pytest.skip("Hardhat artifact not compiled in this environment")
    artifact = json.loads(DEFAULT_ARTIFACT_PATH.read_text(encoding="utf-8"))
    fn = next(e for e in artifact["abi"] if e.get("type") == "function" and e.get("name") == "recordDecision")
    assert [i["type"] for i in fn["inputs"]] == ["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"]


def test_loads_rpc_and_key_from_env_file(tmp_path, monkeypatch, config_files):
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        f"SEPOLIA_RPC_URL=https://rpc.sepolia.example\nAGENT_PRIVATE_KEY={TEST_PK}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("agent.chain_client.DEFAULT_ENV_PATH", env_file)
    addresses, artifact = config_files

    client = DecisionLogClient(addresses_path=addresses, artifact_path=artifact, w3=Web3(FakeSepoliaProvider()))
    assert client.account.address == EXPECTED_SENDER


def test_missing_env_raises_clear_error():
    with pytest.raises(ChainClientConfigError, match="SEPOLIA_RPC_URL"):
        DecisionLogClient()
    with pytest.raises(ChainClientConfigError, match="AGENT_PRIVATE_KEY"):
        DecisionLogClient(rpc_url="https://rpc.sepolia.example")


def test_never_logs_or_leaks_private_key(config_files, caplog):
    key_upper = TEST_PK.upper()
    addresses, artifact = config_files

    with caplog.at_level(logging.DEBUG):
        # Invalid key with 64 chars but bad hex character -> error message must not echo it.
        bad_key = "0x" + "g" * 64
        with pytest.raises(ChainClientConfigError) as exc_info:
            DecisionLogClient(
                rpc_url="https://rpc.sepolia.example",
                private_key=bad_key,
                addresses_path=addresses,
                artifact_path=artifact,
                w3=Web3(FakeSepoliaProvider()),
            )
        assert bad_key not in str(exc_info.value)
        assert "g" * 64 not in str(exc_info.value)

        # Reverted transaction error must not contain the private key.
        client, _ = make_client(config_files, FakeSepoliaProvider(receipt_status=0))
        with pytest.raises(ChainTransactionError) as tx_exc:
            client.record_decision(sample_decision(), uri="")
        assert TEST_PK not in str(tx_exc.value)
        assert TEST_PK[2:] not in str(tx_exc.value)
        assert key_upper not in str(tx_exc.value)

    all_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert TEST_PK not in all_logs
    assert TEST_PK[2:] not in all_logs
    assert key_upper not in all_logs


def test_rejects_wrong_chain_id_and_missing_files(config_files):
    provider = FakeSepoliaProvider(chain_id=1)
    with pytest.raises(ChainClientConfigError, match="chain id"):
        make_client(config_files, provider)

    addresses, artifact = config_files
    with pytest.raises(ChainClientConfigError, match="Deployment file not found"):
        DecisionLogClient(
            rpc_url="https://rpc.sepolia.example",
            private_key=TEST_PK,
            addresses_path=addresses.parent / "missing.json",
            artifact_path=artifact,
            w3=Web3(FakeSepoliaProvider()),
        )


def test_prints_hash_and_link_right_after_sending_before_receipt(config_files, capsys):
    client, _ = make_client(config_files)

    def capture_stdout_at_receipt_time():
        # runs inside eth_getTransactionReceipt, after send_raw_transaction
        captured = capsys.readouterr().out
        lines = [line for line in captured.splitlines() if line.strip()]
        assert len(lines) == 2
        assert lines[0].startswith("Transaction hash: 0x")
        tx_hash = lines[0].split("Transaction hash: ", 1)[1]
        assert len(tx_hash) == 66
        assert lines[1] == f"Sepolia Etherscan: https://sepolia.etherscan.io/tx/{tx_hash}"

    client.w3 = Web3(FakeSepoliaProvider(on_get_receipt=capture_stdout_at_receipt_time))
    # rebuild contract on the new w3 instance so eth_sendRawTransaction hits the provider
    client.contract = client.w3.eth.contract(
        address=client.contract.address, abi=client.contract.abi
    )

    tx_hash = client.record_decision(sample_decision(), uri="")
    assert tx_hash.startswith("0x")


def test_sample_script_records_and_prints_etherscan_link(monkeypatch, capsys, config_files):
    # Run the real DecisionLogClient (with fake in-memory provider) through the script.
    client, provider = make_client(config_files)
    monkeypatch.setattr(sample_script, "DecisionLogClient", lambda: client)
    monkeypatch.setattr(sample_script, "load_dotenv", lambda *a, **k: None)

    exit_code = sample_script.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert len(provider.raw_transactions) == 1
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 5
    assert lines[0].startswith("Transaction hash: 0x")
    tx_hash = lines[0].removeprefix("Transaction hash: ")
    assert len(tx_hash) == 66
    assert lines[1] == f"Sepolia Etherscan: https://sepolia.etherscan.io/tx/{tx_hash}"

    assert lines[2].startswith("Deal ID: ") and "(bytes32: 0x" in lines[2]
    assert lines[3].startswith("Record hash: 0x") and len(lines[3]) == len("Record hash: ") + 66
    assert lines[4].startswith("URI: ipfs://")

    _, calldata = decode_raw_tx(provider.raw_transactions[0])
    deal_id_b32, record_hash_b32, *_ = abi_decode(
        ["bytes32", "bytes32", "uint8", "uint8", "bytes32", "string"], calldata[4:]
    )
    printed_bytes32 = lines[2].split("(bytes32: ", 1)[1].rstrip(")")
    assert printed_bytes32 == Web3.to_hex(deal_id_b32)
    assert lines[3] == f"Record hash: {Web3.to_hex(record_hash_b32)}"


def test_sample_script_fails_cleanly_without_config(monkeypatch, capsys):
    # Never read a developer's real .env (which could hold live keys) in tests.
    monkeypatch.setattr(sample_script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("SEPOLIA_RPC_URL", raising=False)
    monkeypatch.delenv("AGENT_PRIVATE_KEY", raising=False)
    exit_code = sample_script.main()
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "SEPOLIA_RPC_URL" in captured.err
    assert "Traceback" not in captured.err


def test_record_approval_encodes_exact_recordApproval_signature(config_files, capsys):
    client, provider = make_client(config_files)
    deal_id_hex = "0x" + "12" * 32

    tx_hash = client.record_approval(
        deal_id_hex,
        approver="carol",  # non-address name -> falls back to signer address
        approver_role="vp",
        approved=True,
        approval={"id": 7, "status": "approved", "approver": "carol"},
    )

    assert tx_hash.startswith("0x") and len(tx_hash) == 66
    printed = capsys.readouterr().out
    assert tx_hash in printed
    assert f"https://sepolia.etherscan.io/tx/{tx_hash}" in printed

    assert len(provider.raw_transactions) == 1
    raw = provider.raw_transactions[0]
    assert Account.recover_transaction(raw) == EXPECTED_SENDER
    to_addr, calldata = decode_raw_tx(raw)
    assert Web3.to_checksum_address(to_addr) == CONTRACT_ADDRESS

    selector = Web3.keccak(text="recordApproval(bytes32,address,uint8,bool,bytes32)")[:4]
    assert calldata[:4] == selector

    deal_id_b32, approver_addr, role_u8, approved_bool, approval_hash_b32 = abi_decode(
        ["bytes32", "address", "uint8", "bool", "bytes32"], calldata[4:]
    )
    assert Web3.to_hex(deal_id_b32) == deal_id_hex
    assert Web3.to_checksum_address(approver_addr) == EXPECTED_SENDER
    assert role_u8 == 3  # vp
    assert approved_bool is True
    assert len(approval_hash_b32) == 32 and approval_hash_b32 != b"\x00" * 32

    # Explicit address, regional_head role and rejected (approved=False) case
    explicit = Web3.to_checksum_address("0x2222222222222222222222222222222222222222")
    client.record_approval(deal_id_hex, approver=explicit.lower(), approver_role="regional_head", approved=False)
    _, calldata2 = decode_raw_tx(provider.raw_transactions[1])
    args2 = abi_decode(["bytes32", "address", "uint8", "bool", "bytes32"], calldata2[4:])
    assert Web3.to_checksum_address(args2[1]) == explicit
    assert args2[2] == 2
    assert args2[3] is False


def test_record_approval_validates_inputs(config_files):
    client, _ = make_client(config_files)
    with pytest.raises(ChainClientConfigError):
        client.record_approval("0x" + "00" * 32)
    with pytest.raises(ChainClientConfigError):
        client.record_approval("0x" + "11" * 32, approver_role="superuser")


def test_module_level_wrappers_and_make_deal_id(monkeypatch):
    init_kwargs = {}

    class FakeClient:
        def __init__(self, **kwargs):
            init_kwargs.update(kwargs)

        def record_decision(self, decision, **kwargs):
            return "0x" + "11" * 32

        def record_approval(self, deal_id, **kwargs):
            return "0x" + "22" * 32

    monkeypatch.setattr(chain_client, "DecisionLogClient", FakeClient)

    tx1 = chain_client.record_decision({"status": "auto_approved"}, timeout=12)
    assert tx1 == "0x" + "11" * 32
    assert init_kwargs == {"timeout": 12}

    tx2 = chain_client.record_approval("0x" + "ab" * 32, approved=True, timeout=9)
    assert tx2 == "0x" + "22" * 32
    assert init_kwargs == {"timeout": 9}

    deal_id = chain_client.make_deal_id("deal-123")
    assert len(deal_id) == 66 and deal_id.startswith("0x")
    assert deal_id == chain_client.make_deal_id("deal-123")
