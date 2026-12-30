"""Record one sample decision on Sepolia DecisionLog and print its Etherscan link.

Prerequisites (.env in the project root):
    SEPOLIA_RPC_URL=<https Sepolia RPC endpoint>
    AGENT_PRIVATE_KEY=<hex private key of an active AgentRegistry signer with RECORDER_ROLE>
    PINATA_JWT=<optional Pinata JWT; falls back to local ipfs://local/<hash> store if unset>

Never prints or logs the private key or PINATA_JWT. Run from the repo root:
    python scripts/record_sample_decision.py
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from web3 import Web3

from agent import storage
from agent.audit import build_decision_record, record_hash
from agent.storage import PinningError
from agent.chain_client import (
    ChainClientConfigError,
    ChainTransactionError,
    DecisionLogClient,
    keccak_decision_hash,
    to_bytes32,
)
from agent.models import DealIntent, MilestoneIntent
from agent.policy import CheckResult, PolicyDecision


def build_sample_record() -> dict:
    intent = DealIntent(
        account_id="SAMPLE-ACCOUNT-0001",
        partner_id="SAMPLE-PARTNER-0001",
        value_usd=45_000.0,
        discount_pct=5.0,
        partner_share_pct=15.0,
        milestones=[
            MilestoneIntent(no=1, description="Onboarding", percent=50),
            MilestoneIntent(no=2, description="Acceptance", percent=50),
        ],
        rationale=["Sample Sepolia DecisionLog anchor from scripts/record_sample_decision.py"],
        score_snapshot={"sample": True},
    )
    policy_version = hashlib.sha256((ROOT / "data" / "policy.json").read_bytes()).hexdigest()
    decision = PolicyDecision(
        status="auto_approved",
        required_approver="none",
        checks=[CheckResult(rule="sample", passed=True, severity="info", detail="sample decision")],
        violations=[],
        policy_version=policy_version,
    )
    record = build_decision_record(intent, decision)
    record["record_hash"] = record_hash(record)
    return record


def main() -> int:
    load_dotenv(ROOT / ".env", override=False)
    try:
        client = DecisionLogClient()
        record = build_sample_record()
        # Human-readable string deal_id (no spaces). Stored inside the record so
        # both the pinned JSON and --latest verification can recover it, and
        # hashed with keccak256 into the exact bytes32 sent to recordDecision.
        record["deal_id"] = f"dealchain-sample:{record['timestamp']}"
        deal_id_str = record["deal_id"]
        deal_id_bytes32_hex = Web3.to_hex(to_bytes32(deal_id_str))
        record_hash_hex = Web3.to_hex(keccak_decision_hash(record))

        uri = storage.pin_json(record)
        # Prints the 0x-prefixed tx hash and full Sepolia Etherscan link right after sending.
        client.record_decision(record, deal_id=deal_id_str, uri=uri)
    except (ChainClientConfigError, ChainTransactionError, PinningError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Deal ID: {deal_id_str} (bytes32: {deal_id_bytes32_hex})")
    print(f"Record hash: {record_hash_hex}")
    print(f"URI: {uri}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
