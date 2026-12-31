"""Run the whole DealChain story end-to-end for one deal (Sepolia live or offline dry-run).

Seven numbered sections, each preceded by a short business explanation:
  1. Top-scored deal and score rationale      (agent/scoring.py, agent/forecast.py)
  2. Milestones and partner share            (agent/structuring.py)
  3. Policy checks and approval requirement  (agent/policy.py)
  4. Record decision on Sepolia + URI        (agent/chain_client.py, agent/storage.py)
  5. Verify record against the chain         (scripts/verify_decision.py logic)
  6. Create, fund, release milestone 1       (scripts/demo_escrow_flow.py logic)
  7. Transaction summary and business outcome

Usage (from the repo root with the project venv python):
    python scripts/run_full_demo.py                    # live Sepolia run
    python scripts/run_full_demo.py --pause            # live, press Enter between sections
    python scripts/run_full_demo.py --dry-run          # full story, zero txs, zero network
    python scripts/run_full_demo.py --dry-run --pause  # offline rehearsal with pauses
    python scripts/run_full_demo.py --auto-only        # highest-scored auto-approved pair
    python scripts/run_full_demo.py --resume "<deal_id or 0x bytes32>"  # resume an interrupted live run

Live prerequisites (.env in project root):
    SEPOLIA_RPC_URL, AGENT_PRIVATE_KEY (agent wallet funded with Sepolia ETH)
    Roles held by the AGENT_PRIVATE_KEY wallet:
      - RECORDER_ROLE on DecisionLog AND active signer in AgentRegistry (section 4)
      - DEAL_MANAGER_ROLE on DealEscrow (section 6 createDeal)
      - CONFIRMER_ROLE on DealEscrow (section 6 confirmMilestone / release)
      - When policy status is needs_approval (the default non-auto-only pick),
        proposer and approver must be different addresses (no self-approval).
        APPROVER_PRIVATE_KEY is REQUIRED (no AGENT_PRIVATE_KEY fallback). The
        approver wallet must hold APPROVER_ROLE on DecisionLog (hasRole) and have
        configured approver wallet rank >= required approver tier. Wallet rank is
        read from APPROVER_ROLE_RANK env override or data/approver_ranks.json
        (override path with APPROVER_RANKS_PATH), because DecisionLog has no
        on-chain per-wallet rank mapping — its real on-chain rank check is the
        uint8 approverRole argument of recordApproval. All approver preflights run
        before recordDecision is broadcast. Pass --auto-only to pick an
        auto-approved deal that needs no recordApproval transaction.
    Admin role grants (run from chain/ with deployer SEPOLIA_PRIVATE_KEY set,
    where deployer holds DEFAULT_ADMIN_ROLE on the contracts):
      npx hardhat run scripts/grant-agent-role.ts --network sepolia
      npx hardhat run scripts/register-agent.ts --network sepolia
      npx hardhat run scripts/grant-escrow-roles.ts --network sepolia
      APPROVER_ADDRESS=0x... npx hardhat run scripts/grant-approver-role.ts --network sepolia
    Notes:
      - grant-agent-role.ts and register-agent.ts target the hardcoded default
        agent 0x54c7e764549003fa1181bde620aede3aa0b367e9 (no CLI override).
      - grant-escrow-roles.ts accepts `-- --agent 0x...` (or AGENT_ADDRESS env)
        for a non-default agent wallet; default is the same address above.
      - grant-approver-role.ts (idempotent) requires APPROVER_ADDRESS, grants
        APPROVER_ROLE on DecisionLog if missing, verifies hasRole, and sets that
        wallet's approver rank to vp (3) in data/approver_ranks.json (git-ignored).
        PowerShell: $env:APPROVER_ADDRESS="0x..."; npx hardhat run scripts/grant-approver-role.ts --network sepolia

IPFS / local URI:
    Live mode uses storage.pin_json: Pinata (ipfs://<CID>) when PINATA_JWT is set,
    otherwise the local content-addressed store (ipfs://local/<sha256>). Both cache
    the canonical JSON locally under DECISIONS_STORE_DIR (default data/decisions).
    --dry-run never calls Pinata or RPC: it writes only to the local store and
    simulates DecisionLog/DealEscrow/RevenueShare state and balances in memory.
    --dry-run never writes checkpoint files.

Checkpoints and --resume (live mode only):
    After each broadcast and confirmed on-chain step (recordDecision, recordApproval
    if required, MockUSDC.mint when executed, DealEscrow.createDeal, MockUSDC.approve
    when executed, DealEscrow.fund, DealEscrow.confirmMilestone), live mode writes a
    secret-free JSON checkpoint to data/checkpoints/<0x bytes32 dealId>.json
    (override directory with CHECKPOINTS_STORE_DIR). It records the deal_id string
    label, bytes32 dealId, DealIntent fields, completed steps with tx hashes, and UTC
    timestamps. Checkpoints never contain private keys, PINATA_JWT, or RPC URLs.
    --resume <deal_id or bytes32> loads that checkpoint and reads real on-chain state
    (DecisionLog.getDecision and DealEscrow.getDeal funded/released flags) as the
    source of truth: steps already done on-chain are skipped (never double-funded or
    double-created), remaining steps are executed, and any contradiction between
    checkpoint and chain aborts with exit code 1 before sending new transactions.

Never prints or logs AGENT_PRIVATE_KEY, SEPOLIA_PRIVATE_KEY, PAYER_PRIVATE_KEY,
APPROVER_PRIVATE_KEY or PINATA_JWT. TLS verification is never disabled.
Prototype / testnet demo only; synthetic MockUSDC has no real value.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from dotenv import load_dotenv
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import chain_client, storage
from agent.audit import build_decision_record, canonical_json
from agent.audit import record_hash as audit_record_hash
from agent.chain_client import (
    APPROVER_TO_UINT8,
    ChainClientConfigError,
    STATUS_NAMES,
    DecisionLogClient,
    EscrowClient,
    approver_to_uint8,
    format_usdc,
    intent_to_escrow_terms,
    keccak_decision_hash,
    keccak_role,
    status_to_uint8,
    to_bytes32,
)
from agent.data_access import load_accounts, load_partners, load_policy
from agent.forecast import weighted_forecast
from agent.policy import APPROVER_RANK, PolicyDecision, evaluate
from agent.scoring import REVENUE_BAND_VALUE_USD, score_account, score_all_partners
from agent.storage import FetchError, PinningError
from agent.structuring import propose_deal
from scripts.demo_escrow_flow import DEFAULT_AGENT_ADDRESS, deterministic_address
from scripts.verify_decision import (
    _format_recorded_at,
    _format_status,
    _to_hex_0x,
    describe_deal_id_form,
    recompute_record_hash,
    resolve_record,
)
from agent.verification import evaluate_record_verification
from agent.models import DealIntent

BPS_TOTAL = 10_000

DEFAULT_CHECKPOINTS_DIR = ROOT / "data" / "checkpoints"
DEFAULT_APPROVER_RANKS_PATH = ROOT / "data" / "approver_ranks.json"
APPROVER_RANK_LABELS: dict[int, str] = {v: k for k, v in APPROVER_RANK.items()}

# Ordered on-chain steps tracked in checkpoints (sections 4 and 6).
CHECKPOINT_STEP_ORDER: tuple[str, ...] = (
    "recordDecision",
    "recordApproval",
    "mint",
    "createDeal",
    "approve",
    "fund",
    "confirmMilestone",
)

CHECKPOINT_STEP_LABELS: dict[str, str] = {
    "recordDecision": "DecisionLog.recordDecision",
    "recordApproval": "DecisionLog.recordApproval",
    "mint": "MockUSDC.mint",
    "createDeal": "DealEscrow.createDeal",
    "approve": "MockUSDC.approve",
    "fund": "DealEscrow.fund",
    "confirmMilestone": "DealEscrow.confirmMilestone",
}

_SECRET_FIELD_HINTS: tuple[str, ...] = (
    "private_key",
    "privatekey",
    "private-key",
    "pinata_jwt",
    "pinatajwt",
    "secret",
    "password",
    "seed_phrase",
    "mnemonic",
    "api_key",
    "apikey",
)


def _strip_secrets(obj: Any) -> Any:
    """Recursively drop secret-bearing fields and redact secret env values in strings."""
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key = str(k).strip().lower()
            if any(h in key for h in _SECRET_FIELD_HINTS):
                continue
            if key.endswith("_key") and key not in ("account_key", "partner_key"):
                continue
            out[str(k)] = _strip_secrets(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_strip_secrets(x) for x in obj]
    if isinstance(obj, str):
        for var in (
            "AGENT_PRIVATE_KEY",
            "SEPOLIA_PRIVATE_KEY",
            "PAYER_PRIVATE_KEY",
            "APPROVER_PRIVATE_KEY",
            "PINATA_JWT",
        ):
            val = os.getenv(var, "").strip()
            if val:
                obj = obj.replace(val, "<redacted>")
                if var != "PINATA_JWT":
                    bare = val[2:] if val.lower().startswith("0x") else val
                    if len(bare) >= 32:
                        obj = obj.replace(bare, "<redacted>")
                        obj = obj.replace(bare.lower(), "<redacted>")
                        obj = obj.replace(bare.upper(), "<redacted>")
        return obj
    return obj


def get_checkpoint_dir(override: Path | None = None) -> Path:
    """Resolve the checkpoint directory (default ``data/checkpoints``)."""
    if override is not None:
        return Path(override)
    env_dir = os.getenv("CHECKPOINTS_STORE_DIR", "").strip()
    return Path(env_dir) if env_dir else DEFAULT_CHECKPOINTS_DIR


def get_approver_ranks_path() -> Path:
    """Resolve off-chain approver wallet rank JSON path (APPROVER_RANKS_PATH override)."""
    env_path = os.getenv("APPROVER_RANKS_PATH", "").strip()
    return Path(env_path) if env_path else DEFAULT_APPROVER_RANKS_PATH


def _parse_approver_rank_value(raw: Any) -> int | None:
    """Parse an approver rank label or integer into 0..3, or None if invalid."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= 3 else None
    text = str(raw).strip().lower()
    if not text:
        return None
    if text in APPROVER_RANK:
        return int(APPROVER_RANK[text])
    if text.lstrip("-").isdigit():
        val = int(text)
        return val if 0 <= val <= 3 else None
    return None


def lookup_approver_wallet_rank(address: str) -> tuple[int | None, str]:
    """Resolve configured approver wallet rank (0..3) for ``address``.

    Order: ``APPROVER_ROLE_RANK`` env/.env override, else ``ranks`` map in
    ``APPROVER_RANKS_PATH`` (default ``data/approver_ranks.json`` written by
    ``chain/scripts/grant-approver-role.ts``). Returns ``(rank_or_None, source)``.
    """
    load_dotenv(chain_client.DEFAULT_ENV_PATH, override=False)
    env_raw = os.getenv("APPROVER_ROLE_RANK", "").strip()
    if env_raw:
        parsed_env = _parse_approver_rank_value(env_raw)
        suffix = "" if parsed_env is not None else " (invalid value; expected none/compliance/regional_head/vp or 0..3)"
        return parsed_env, f"APPROVER_ROLE_RANK={env_raw}{suffix}"

    path = get_approver_ranks_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, str(path)

    ranks: Any = data.get("ranks") if isinstance(data, Mapping) else None
    if not isinstance(ranks, Mapping) and isinstance(data, Mapping):
        ranks = data
    if not isinstance(ranks, Mapping):
        return None, str(path)

    target = str(address).strip().lower()
    for key, entry in ranks.items():
        if str(key).strip().lower() != target:
            continue
        raw_rank: Any = entry
        label_hint: Any = None
        if isinstance(entry, Mapping):
            raw_rank = entry.get("rank")
            label_hint = entry.get("label")
            if raw_rank is None:
                raw_rank = label_hint
        parsed = _parse_approver_rank_value(raw_rank)
        if parsed is None and label_hint is not None:
            parsed = _parse_approver_rank_value(label_hint)
        return parsed, str(path)
    return None, str(path)


def normalize_deal_id_bytes32(deal_id: bytes | str) -> str:
    """Normalize a string ``deal_id`` label, hex ``dealId``, or bytes to 0x-hex bytes32."""
    return Web3.to_hex(to_bytes32(deal_id))


def checkpoint_path_for(deal_id: bytes | str, directory: Path | None = None) -> Path:
    """Return ``<checkpoints_dir>/<bytes32 dealId>.json``."""
    return get_checkpoint_dir(directory) / f"{normalize_deal_id_bytes32(deal_id)}.json"


def load_checkpoint(
    deal_id: bytes | str, directory: Path | None = None
) -> dict[str, Any]:
    """Load the checkpoint JSON for a dealId or raise RuntimeError with a clear message."""
    path = checkpoint_path_for(deal_id, directory)
    if not path.is_file():
        raise RuntimeError(
            f"No checkpoint found for dealId {normalize_deal_id_bytes32(deal_id)} at {path}. "
            "Only live runs write checkpoints after on-chain steps; check --resume argument."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Invalid checkpoint JSON at {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Checkpoint file {path} does not contain a JSON object.")
    data["_checkpoint_path"] = str(path)
    return data


def write_checkpoint(
    *,
    deal_id_label: str,
    deal_id_bytes32: bytes | str,
    intent_fields: Mapping[str, Any],
    completed_steps: Mapping[str, str | None],
    timestamp: str | None = None,
    extra: Mapping[str, Any] | None = None,
    directory: Path | None = None,
) -> Path:
    """Atomically write a secret-free checkpoint JSON. Never called in dry-run mode.

    Payload always contains:
      - ``deal_id`` (string label), ``dealId`` (0x bytes32 hex)
      - ``intent`` / ``deal_intent`` (DealIntent fields)
      - ``completed_steps`` (list of {step, label, tx_hash}), ``completed_step_names``,
        and ``completed_step_txs`` / ``step_tx_hashes`` (dict step -> tx hash; steps
        already done on-chain are never re-added with fake hashes — real confirmed
        hashes only, with ``None`` tolerated solely for legacy/hand-edited files)
      - ``timestamp`` and ``updated_at`` (UTC ISO-8601)
    """
    now_iso = timestamp or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ordered_names = [n for n in CHECKPOINT_STEP_ORDER if n in completed_steps] + [
        n for n in completed_steps if n not in CHECKPOINT_STEP_ORDER
    ]
    steps_list = [
        {
            "step": name,
            "label": CHECKPOINT_STEP_LABELS.get(name, name),
            "tx_hash": (str(completed_steps[name]) if completed_steps[name] is not None else None),
        }
        for name in ordered_names
    ]
    step_tx_map = {
        name: (str(completed_steps[name]) if completed_steps[name] is not None else None)
        for name in ordered_names
    }
    payload: dict[str, Any] = _strip_secrets(dict(extra)) if extra else {}
    payload.update(
        {
            "deal_id": str(deal_id_label),
            "dealId": normalize_deal_id_bytes32(deal_id_bytes32),
            "deal_id_bytes32": normalize_deal_id_bytes32(deal_id_bytes32),
            "intent": _strip_secrets(dict(intent_fields)),
            "deal_intent": _strip_secrets(dict(intent_fields)),
            "completed_steps": steps_list,
            "completed_step_names": list(ordered_names),
            "completed_step_txs": step_tx_map,
            "step_tx_hashes": dict(step_tx_map),
            "timestamp": now_iso,
            "updated_at": now_iso,
        }
    )
    # Final secret scrub over the entire payload (belt and suspenders).
    payload = _strip_secrets(payload)

    dest = checkpoint_path_for(deal_id_bytes32, directory)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(dest)
    return dest

SECTION_TITLES: dict[int, str] = {
    1: "Top-scored deal and score rationale",
    2: "Deal structure, milestones and partner share",
    3: "Policy checks and approval requirement",
    4: "Record decision on Sepolia (IPFS or local URI)",
    5: "Verify the record against the chain",
    6: "Escrow: create, fund and release milestone 1",
    7: "Summary: transactions and business outcomes",
}

SECTION_BUSINESS_CONTEXT: dict[int, str] = {
    1: (
        "Revenue leaders should focus scarce sales effort on accounts with the strongest "
        "fit and buying intent, paired with partners that demonstrably win and close fast. "
        "We score accounts and partners from historical data (agent/scoring.py) and check "
        "regional weighted pipeline coverage (agent/forecast.py) so this deal also supports "
        "the regional forecast. We select the highest-scoring structurable account-partner "
        "pair (skipping policy-rejected combinations; --auto-only restricts to auto-approved pairs)."
    ),
    2: (
        "A score only becomes a commercial offer when it turns into concrete economics: "
        "contract value, discount, partner revenue share, and objective milestones that "
        "trigger payment. agent/structuring.py converts the scores, revenue band and partner "
        "tier into an advisory DealIntent with 2-4 milestones summing to exactly 100%, and we "
        "map that intent to exact DealEscrow basis points and beneficiary addresses."
    ),
    3: (
        "Autonomy needs guardrails before money moves. agent/policy.py evaluates deterministic "
        "rules from versioned policy.json (KYC, blocked regions, discount caps, partner share "
        "cap, milestone math, value-based approval tiers, partner concentration, minimum "
        "combined score) and ignores persuasive rationale text. It decides whether the deal "
        "auto-approves, requires a named approver tier (compliance, regional_head or vp), or "
        "is rejected. DealEscrow.createDeal later requires DecisionLog.isApproved(dealId) to be true."
    ),
    4: (
        "An approved decision must become tamper-evident audit evidence, not just an editable "
        "CRM row. We build a canonical audit record (agent/audit.py), pin it via Pinata to "
        "IPFS or to the local content-addressed store (agent/storage.py), and anchor its "
        "keccak256 hash and URI on the append-only DecisionLog contract on Sepolia "
        "(agent/chain_client.py). If policy requires approval, recordDecision writes "
        "PendingApproval first and recordApproval then resolves it to Approved so escrow "
        "creation is permitted. In --dry-run nothing is uploaded or broadcast."
    ),
    5: (
        "Anchoring a hash only proves something if an independent party can fetch the pinned "
        "JSON and recompute the exact same hash. Using the resolution and hash logic of "
        "scripts/verify_decision.py, we read DecisionLog.getDecision, resolve the pinned JSON "
        "(local cache first, then IPFS gateways in live mode) and compare keccak256 of its "
        "canonical JSON to the on-chain recordHash. --dry-run compares against the simulated "
        "chain record but performs the real cryptographic hash check."
    ),
    6: (
        "Approval only creates value when funds settle on enforceable rules. Following "
        "scripts/demo_escrow_flow.py, the approved dealId becomes a DealEscrow with immutable "
        "milestone basis points and partner/company split, funded by the payer in MockUSDC. "
        "Milestone 1 (index 0) is released via confirmMilestone, which atomically deposits "
        "into RevenueShare and credits both parties by code in the same transaction. Note on "
        "pull payments: RevenueShare withdrawable balances rise immediately; each beneficiary's "
        "ERC-20 wallet balance rises only when it calls RevenueShare.withdraw() itself."
    ),
    7: (
        "Executives and auditors judge the story on three outcomes: cycle time versus manual "
        "deal-desk and payment cycles, tamper-evident audit evidence anyone can re-check, and "
        "certainty of partner payout enforced by contracts rather than promises. Every "
        "transaction from sections 4 and 6 is listed below with its Sepolia Etherscan link "
        "(simulated hashes in --dry-run are clearly marked and were not broadcast)."
    ),
}

SECRET_ENV_NAMES = (
    "AGENT_PRIVATE_KEY",
    "SEPOLIA_PRIVATE_KEY",
    "PAYER_PRIVATE_KEY",
    "APPROVER_PRIVATE_KEY",
    "PINATA_JWT",
)


def _redact(text: Any) -> str:
    """Remove private keys and PINATA_JWT (with/without 0x, hex case variants)."""
    redacted = str(text)
    for env_name in SECRET_ENV_NAMES:
        secret = os.getenv(env_name, "").strip()
        if not secret:
            continue
        bare = secret[2:] if secret.startswith(("0x", "0X")) else secret
        candidates = {secret, bare}
        if len(bare) == 64 and all(c in "0123456789abcdefABCDEF" for c in bare):
            candidates.update(
                {
                    bare.lower(),
                    bare.upper(),
                    "0x" + bare.lower(),
                    "0x" + bare.upper(),
                    "0X" + bare.lower(),
                    "0X" + bare.upper(),
                }
            )
        for candidate in candidates:
            if candidate and len(candidate) >= 8:
                redacted = redacted.replace(candidate, "<redacted>")
    return redacted


def _grid_table(headers: list[str], rows: list[list[Any]]) -> str:
    """Plain-ASCII grid table safe on all console encodings."""
    str_headers = [str(h) for h in headers]
    str_rows = [[str(cell) for cell in row] for row in rows]
    all_rows = [str_headers] + str_rows
    widths = [max(len(r[i]) for r in all_rows) for i in range(len(str_headers))]
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    lines = [border]
    for idx, row in enumerate(all_rows):
        lines.append(
            "| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(headers))) + " |"
        )
        if idx == 0:
            lines.append(border)
    lines.append(border)
    return "\n".join(lines)


def _kv_table(rows: list[tuple[str, Any]] | list[list[Any]]) -> str:
    return _grid_table(["Field", "Value"], [[k, v] for k, v in rows])


def _units_to_human_usdc(units: int) -> Decimal:
    return Decimal(int(units)) / Decimal(10 ** chain_client.USDC_DECIMALS)


def _signed_usdc(delta_units: int) -> str:
    sign = "+" if delta_units >= 0 else "-"
    return f"{sign}{format_usdc(abs(int(delta_units)))}"


def _balance_snapshot(
    wallet_units: int, withdraw_units: int, deal_withdraw_units: int
) -> dict[str, Any]:
    return {
        "mock_usdc_units": int(wallet_units),
        "mock_usdc_formatted": format_usdc(wallet_units),
        "withdrawable_units": int(withdraw_units),
        "withdrawable_formatted": format_usdc(withdraw_units),
        "deal_withdrawable_units": int(deal_withdraw_units),
        "deal_withdrawable_formatted": format_usdc(deal_withdraw_units),
    }


def _pin_local_only(record: Mapping[str, Any]) -> tuple[str, Path]:
    """Write canonical JSON to the local content-addressed store without HTTP.

    Identical serialisation and path layout to storage.pin_json's no-JWT fallback,
    used in --dry-run so even a configured PINATA_JWT never triggers a Pinata upload.
    """
    canonical = canonical_json(dict(record))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    store_dir = storage.local_store_dir()
    target = store_dir / f"{digest}.json"
    try:
        store_dir.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_text(encoding="utf-8") != canonical:
            target.write_text(canonical, encoding="utf-8")
    except OSError as exc:
        raise PinningError(
            f"Failed to write local dry-run store ({type(exc).__name__})."
        ) from exc
    return f"ipfs://local/{digest}", target


def _matches_auto_value_tier(value_usd: float, tiers: list[dict[str, Any]]) -> bool:
    for tier in tiers:
        if str(tier.get("approver")) != "auto":
            continue
        if "from_usd_inclusive" in tier and value_usd < float(tier["from_usd_inclusive"]):
            continue
        if "up_to_usd_exclusive" in tier and value_usd >= float(tier["up_to_usd_exclusive"]):
            continue
        if "up_to_usd_inclusive" in tier and value_usd > float(tier["up_to_usd_inclusive"]):
            continue
        if "above_usd" in tier and value_usd <= float(tier["above_usd"]):
            continue
        return True
    return False


@dataclass
class DemoConfig:
    dry_run: bool = False
    pause: bool = False
    auto_only: bool = False
    skip_mint: bool = False
    partner_address: str | None = None
    company_address: str | None = None
    payer_address: str | None = None
    approver_role: str | None = None
    approver_label: str | None = None
    data_dir: Path | None = None
    resume: str | None = None
    checkpoints_dir: Path | None = None


@dataclass
class TrackedTx:
    step: int
    label: str
    tx_hash: str
    simulated: bool
    origin: str = "this run"


@dataclass
class PayoutSummary:
    total_amount: int = 0
    milestone1_amount: int = 0
    partner_delta_units: int = 0
    company_delta_units: int = 0
    partner_share_pct: float = 0.0
    partner_bps: int = 0
    company_bps: int = 0


class FullDemoRunner:
    """Stateful runner executing the seven sections in order."""

    def __init__(self, config: DemoConfig) -> None:
        self.config = config
        self.txs: list[TrackedTx] = []
        self.start_perf = time.perf_counter()

        self.account_id = ""
        self.partner_id = ""
        self.region = ""
        self.account_score: Any = None
        self.partner_score: Any = None
        self.forecast_row: Any = None
        self.skipped_rejected = 0
        self.skipped_structuring = 0

        self.intent: Any = None
        self.terms: dict[str, Any] = {}
        self.milestone_amounts: list[int] = []
        self.partner_address = ""
        self.company_address = ""

        self.policy_decision: Any = None
        self.approver_role = "none"
        self.approver_label = ""
        self.approval_info: dict[str, Any] | None = None

        self.record: dict[str, Any] = {}
        self.uri = ""
        self.pin_mode = ""
        self.local_record_path: Path | None = None
        self.deal_id_label = ""
        self.deal_id_bytes = b""
        self.deal_id_hex = ""
        self.record_hash_keccak = ""
        self.record_hash_audit = ""

        self.sim_decision: dict[str, Any] | None = None
        self.sim_clock = int(time.time())
        self.anchor_perf: float | None = None
        self.release_perf: float | None = None
        self.verification: dict[str, Any] = {}
        self.payouts = PayoutSummary()
        self.deal_escrow_address: str | None = None
        self.decision_log_address: str | None = None

        self.payer_address: str = ""
        self.proposer_address: str = ""
        self.approver_wallet_address: str = ""
        self.checkpoint_step_txs: dict[str, str | None] = {}
        self._checkpoint_created_at: str | None = None
        self._ckpt_claimed_steps: set[str] = set()

    # -- orchestration ------------------------------------------------------

    def run(self) -> int:
        if self.config.resume and self.config.dry_run:
            raise ValueError(
                "--resume cannot be combined with --dry-run: --resume reconciles real on-chain "
                "state from a live-run checkpoint, while --dry-run never touches the chain and "
                "never writes checkpoints."
            )
        mode_line = (
            "Mode: DRY-RUN (zero transactions broadcast; zero RPC or Pinata network calls)"
            if self.config.dry_run
            else "Mode: LIVE on Sepolia (transactions signed locally and broadcast)"
        )
        print("DealChain Full Story Demo (synthetic data, testnet MockUSDC only)")
        print(mode_line)
        if self.config.pause:
            print("Pause mode ON: script waits for Enter before each new section.")
        if self._is_resume():
            self._prepare_resume()

        steps = [
            (1, self.step1_select_deal),
            (2, self.step2_structure),
            (3, self.step3_policy),
            (4, self.step4_record),
            (5, self.step5_verify),
            (6, self.step6_escrow),
            (7, self.step7_summary),
        ]
        for num, fn in steps:
            if num > 1 and self.config.pause:
                self._pause_before(num)
            bar = "=" * 78
            print(f"\nBusiness context: {SECTION_BUSINESS_CONTEXT[num]}\n")
            print(f"{bar}\n{num}. {SECTION_TITLES[num]}\n{bar}\n")
            fn()
        return 0

    def _pause_before(self, next_num: int) -> None:
        prompt = (
            f"\n[--pause] Press Enter to reveal Section {next_num} "
            f"({SECTION_TITLES[next_num]})... "
        )
        try:
            input(prompt)
        except EOFError:
            print("\n(--pause: stdin closed; continuing without further input.)")

    def _track(self, step: int, label: str, tx_hash: str, simulated: bool) -> str:
        self.txs.append(
            TrackedTx(step=step, label=label, tx_hash=str(tx_hash), simulated=simulated)
        )
        return str(tx_hash)

    def _simulated_tx_hash(self, label: str) -> str:
        self.sim_clock += 1
        seed = f"{label}|{self.deal_id_hex}|{self.record_hash_keccak}|{self.sim_clock}"
        return Web3.to_hex(Web3.keccak(text=f"dealchain:dry-run:tx:{seed}"))

    def _load_deployments_addresses(self) -> dict[str, str]:
        path = chain_client.DEFAULT_ADDRESSES_PATH
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    # -- Checkpoints and --resume (live mode only) -----------------------------

    def _is_resume(self) -> bool:
        return bool(self.config.resume)

    def _checkpoint_dir(self) -> Path:
        return get_checkpoint_dir(self.config.checkpoints_dir)

    def _compute_milestone_amounts(self) -> None:
        total = int(self.terms["total_amount"])
        milestone_bps = list(self.terms["milestone_bps"])
        amounts: list[int] = []
        released_so_far = 0
        for idx, bps in enumerate(milestone_bps):
            # Exact DealEscrow.confirmMilestone rule: final milestone absorbs remainder.
            amount = (
                total - released_so_far
                if idx == len(milestone_bps) - 1
                else (total * int(bps)) // BPS_TOTAL
            )
            amounts.append(amount)
            released_so_far += amount
        self.milestone_amounts = amounts

    def _persist_checkpoint(self) -> Path | None:
        """Write the secret-free checkpoint JSON. Never writes in dry-run mode."""
        if self.config.dry_run:
            return None
        intent_fields = (
            self.intent.model_dump(mode="json")
            if isinstance(self.intent, DealIntent)
            else dict(self.intent or {})
        )
        pd_fields = (
            self.policy_decision.model_dump(mode="json")
            if isinstance(self.policy_decision, PolicyDecision)
            else dict(self.policy_decision or {})
        )
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        tracked = [
            {
                "step": t.step,
                "label": t.label,
                "tx_hash": t.tx_hash,
                "simulated": False,
            }
            for t in self.txs
            if not t.simulated
        ]
        extra: dict[str, Any] = {
            "created_at": self._checkpoint_created_at or now_iso,
            "record": dict(self.record) if self.record else {},
            "uri": self.uri,
            "pin_mode": self.pin_mode,
            "record_hash_keccak": self.record_hash_keccak,
            "record_hash_audit": self.record_hash_audit,
            "policy_decision": pd_fields,
            "approval_info": self.approval_info or {},
            "approver_role": self.approver_role or "none",
            "approver_label": self.approver_label or "",
            "terms": dict(self.terms) if self.terms else {},
            "milestone_amounts": list(self.milestone_amounts),
            "partner_address": self.partner_address or None,
            "company_address": self.company_address or None,
            "payer_address": self.payer_address or None,
            "proposer_address": self.proposer_address or None,
            "approver_address": self.approver_wallet_address or None,
            "account_id": self.account_id,
            "partner_id": self.partner_id,
            "region": self.region,
            "tracked_txs": tracked,
        }
        path = write_checkpoint(
            deal_id_label=self.deal_id_label,
            deal_id_bytes32=self.deal_id_bytes or self.deal_id_label,
            intent_fields=intent_fields,
            completed_steps=dict(self.checkpoint_step_txs),
            extra=extra,
            directory=self._checkpoint_dir(),
        )
        print(f"Checkpoint saved: {path}")
        return path

    def _record_checkpoint_step(
        self,
        name: str,
        tx_hash: str | None,
        payer_address: str | None = None,
    ) -> None:
        if self.config.dry_run:
            return
        if payer_address:
            self.payer_address = Web3.to_checksum_address(str(payer_address))
        if tx_hash is not None:
            self.checkpoint_step_txs[name] = str(tx_hash)
        self._persist_checkpoint()

    @staticmethod
    def _extract_checkpoint_step_info(
        ckpt: Mapping[str, Any],
    ) -> tuple[set[str], dict[str, str | None]]:
        claimed: set[str] = set()
        txs: dict[str, str | None] = {}

        raw_map = ckpt.get("completed_step_txs") or ckpt.get("step_tx_hashes")
        if isinstance(raw_map, Mapping):
            for k, v in raw_map.items():
                name = str(k)
                claimed.add(name)
                txs[name] = str(v) if v else None

        raw_steps = ckpt.get("completed_steps")
        if isinstance(raw_steps, Mapping):
            for k, v in raw_steps.items():
                name = str(k)
                claimed.add(name)
                if v:
                    txs[name] = str(v)
                else:
                    txs.setdefault(name, None)
        elif isinstance(raw_steps, list):
            for item in raw_steps:
                if isinstance(item, Mapping):
                    name = str(item.get("step") or item.get("name") or "").strip()
                    th = item.get("tx_hash") or item.get("txHash")
                    if name:
                        claimed.add(name)
                        if th:
                            txs[name] = str(th)
                        else:
                            txs.setdefault(name, None)
                elif isinstance(item, str) and item.strip():
                    name = item.strip()
                    claimed.add(name)
                    txs.setdefault(name, None)

        raw_names = ckpt.get("completed_step_names")
        if isinstance(raw_names, list):
            for item in raw_names:
                if isinstance(item, str) and item.strip():
                    name = item.strip()
                    claimed.add(name)
                    txs.setdefault(name, None)

        return claimed, txs

    def _cache_record_for_uri(self, record: Mapping[str, Any], uri: str) -> None:
        """Ensure the canonical record JSON is present in the local decision store.

        Uses ``storage.local_store_dir()`` (DECISIONS_STORE_DIR override aware) so
        Section 5 verification can resolve from local cache without gateway calls.
        """
        if not uri.startswith("ipfs://"):
            return
        body = uri[len("ipfs://"):]
        key = body[len("local/"):] if body.startswith("local/") else body.strip()
        if not key or "/" in key or "\\" in key:
            return
        canonical = canonical_json(dict(record))
        target_dir = Path(storage.local_store_dir())
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{key}.json"
        if not target.exists() or target.read_text(encoding="utf-8") != canonical:
            target.write_text(canonical, encoding="utf-8")

    def _onchain_done_map(
        self,
        dec: Mapping[str, Any] | None,
        deal: Mapping[str, Any] | None,
    ) -> dict[str, bool | None]:
        needs_approval = self.policy_decision.status == "needs_approval"
        has_approval = bool(
            dec and (dec.get("hasApproval") or int(dec.get("status") or 0) == 2)
        )
        funded = bool(deal and deal.get("funded"))
        released_flags = list(deal.get("released") or []) if deal else []
        m1_released = (
            bool(released_flags[0]) if released_flags else False
        ) or int((deal or {}).get("releasedCount") or 0) >= 1
        return {
            "recordDecision": dec is not None,
            "recordApproval": (True if not needs_approval else has_approval),
            "mint": True if funded else None,
            "createDeal": deal is not None,
            "approve": True if funded else None,
            "fund": funded,
            "confirmMilestone": m1_released,
        }

    def _find_checkpoint_chain_disagreements(
        self,
        dec: Mapping[str, Any] | None,
        deal: Mapping[str, Any] | None,
    ) -> list[str]:
        """Return human-readable explanations of checkpoint vs chain contradictions.

        On-chain state is the source of truth: a step already on-chain is never a
        problem merely because the checkpoint missed it (crash between confirmation
        and checkpoint write). A problem is when the checkpoint claims a step completed
        (or pins content/terms) that contradicts what the chain reports.
        """
        problems: list[str] = []
        claimed = self._ckpt_claimed_steps

        if dec is None:
            if "recordDecision" in claimed:
                problems.append(
                    "checkpoint lists recordDecision as completed, but "
                    "DecisionLog.getDecision(dealId) returned not found on-chain"
                )
        else:
            onchain_dec_id = _to_hex_0x(dec.get("dealId"))
            if onchain_dec_id and onchain_dec_id.lower() != self.deal_id_hex.lower():
                problems.append(
                    f"DecisionLog.getDecision returned dealId {onchain_dec_id}, expected {self.deal_id_hex}"
                )
            onchain_rh = _to_hex_0x(dec.get("recordHash"))
            if (
                self.record_hash_keccak
                and onchain_rh
                and onchain_rh.lower() != self.record_hash_keccak.lower()
            ):
                problems.append(
                    f"on-chain recordHash ({onchain_rh}) does not match checkpoint record hash "
                    f"({self.record_hash_keccak}); checkpoint record and anchored record differ"
                )
            onchain_uri = str(dec.get("uri") or "")
            if self.uri and onchain_uri and self.uri != onchain_uri:
                problems.append(
                    f"checkpoint uri ({self.uri}) != on-chain DecisionLog uri ({onchain_uri})"
                )
            status_int = int(dec.get("status") or 0)
            if status_int == 3:
                problems.append(
                    "DecisionLog on-chain status is Rejected (3); a rejected decision cannot be resumed into escrow funding"
                )
            needs_approval = self.policy_decision.status == "needs_approval"
            has_approval = bool(dec.get("hasApproval")) or status_int == 2
            if "recordApproval" in claimed and not has_approval:
                problems.append(
                    "checkpoint lists recordApproval as completed, but on-chain DecisionLog "
                    f"shows hasApproval={dec.get('hasApproval')} and status={dec.get('status_label', status_int)}"
                )
            elif needs_approval and not has_approval and "recordDecision" in claimed:
                # Chain is behind checkpoint only in the sense recordApproval is still pending;
                # that is a normal resume point (recordDecision done, recordApproval pending).
                pass

        if deal is None:
            if "createDeal" in claimed:
                problems.append(
                    "checkpoint lists createDeal as completed, but DealEscrow.getDeal(dealId) "
                    "returned no deal on-chain"
                )
            if "fund" in claimed:
                problems.append(
                    "checkpoint lists fund as completed, but no escrow deal exists on-chain"
                )
            if "confirmMilestone" in claimed:
                problems.append(
                    "checkpoint lists confirmMilestone as completed, but no escrow deal exists on-chain"
                )
        else:
            expected_total = int(self.terms["total_amount"])
            chain_total = int(deal.get("totalAmount") or 0)
            if chain_total != expected_total:
                problems.append(
                    f"on-chain DealEscrow totalAmount ({chain_total}) != checkpoint intent totalAmount "
                    f"({expected_total})"
                )
            chain_bps = [int(x) for x in (deal.get("milestoneBps") or [])]
            expected_bps = [int(x) for x in self.terms["milestone_bps"]]
            if chain_bps != expected_bps:
                problems.append(
                    f"on-chain DealEscrow milestoneBps ({chain_bps}) != checkpoint milestoneBps ({expected_bps})"
                )
            if deal.get("payer") and self.payer_address:
                try:
                    chain_payer = Web3.to_checksum_address(str(deal.get("payer")))
                    ckpt_payer = Web3.to_checksum_address(str(self.payer_address))
                    if chain_payer != ckpt_payer:
                        problems.append(
                            f"on-chain escrow payer ({chain_payer}) != checkpoint payer_address ({ckpt_payer})"
                        )
                except Exception:
                    problems.append("could not validate payer address consistency between chain and checkpoint")
            if deal.get("cancelled"):
                problems.append("DealEscrow deal is cancelled on-chain (cancelled=True)")
            if deal.get("disputed"):
                problems.append("DealEscrow deal has an active dispute on-chain (disputed=True)")

            funded_chain = bool(deal.get("funded"))
            if "fund" in claimed and not funded_chain:
                tx_ref = self.checkpoint_step_txs.get("fund") or "unknown tx hash"
                problems.append(
                    f"checkpoint lists fund as completed (tx {tx_ref}), but DealEscrow.getDeal "
                    f"reports funded={deal.get('funded')} on-chain"
                )
            released_flags = list(deal.get("released") or [])
            m1_released_chain = (
                bool(released_flags[0]) if released_flags else False
            ) or int(deal.get("releasedCount") or 0) >= 1
            if "confirmMilestone" in claimed and not m1_released_chain:
                tx_ref = self.checkpoint_step_txs.get("confirmMilestone") or "unknown tx hash"
                problems.append(
                    f"checkpoint lists confirmMilestone as completed (tx {tx_ref}), but DealEscrow "
                    f"reports milestone 1 not released (released={released_flags}, releasedCount={deal.get('releasedCount')})"
                )

        return problems

    def _prepare_resume(self) -> None:
        """Load checkpoint, hydrate runner state, reconcile against on-chain state."""
        raw_arg = str(self.config.resume or "").strip()
        if not raw_arg:
            raise ValueError("--resume requires a non-empty deal_id string or 0x bytes32 dealId.")
        try:
            target_b32_hex = normalize_deal_id_bytes32(raw_arg)
        except Exception as exc:
            raise ValueError(f"Invalid --resume deal identifier {raw_arg!r}: {exc}") from exc

        ckpt = load_checkpoint(target_b32_hex, self._checkpoint_dir())
        cp_label = ckpt.get("deal_id")
        if not isinstance(cp_label, str) or not cp_label.strip():
            raise RuntimeError(
                f"Checkpoint mismatch/invalid file at {ckpt.get('_checkpoint_path')}: missing string 'deal_id'."
            )
        cp_label = cp_label.strip()
        try:
            cp_b32_hex = normalize_deal_id_bytes32(ckpt.get("dealId") or cp_label)
            label_b32_hex = normalize_deal_id_bytes32(cp_label)
        except Exception as exc:
            raise RuntimeError(f"Checkpoint has invalid dealId bytes32 value: {exc}") from exc

        if cp_b32_hex.lower() != target_b32_hex.lower():
            raise RuntimeError(
                f"Checkpoint mismatch: checkpoint dealId ({cp_b32_hex}) does not match requested "
                f"--resume dealId ({target_b32_hex})."
            )
        if label_b32_hex.lower() != cp_b32_hex.lower():
            raise RuntimeError(
                f"Checkpoint mismatch: deal_id string ({cp_label}) hashes to {label_b32_hex}, "
                f"which does not match checkpoint dealId field ({cp_b32_hex}). Refusing to resume."
            )

        intent_fields = ckpt.get("intent") or ckpt.get("deal_intent")
        if not isinstance(intent_fields, Mapping):
            raise RuntimeError("Checkpoint is missing DealIntent fields ('intent' / 'deal_intent').")
        self.intent = DealIntent(**dict(intent_fields))
        self.account_id = self.intent.account_id
        self.partner_id = self.intent.partner_id
        self.deal_id_label = cp_label
        self.deal_id_bytes = to_bytes32(self.deal_id_label)
        self.deal_id_hex = target_b32_hex

        self.region = str(ckpt.get("region") or "").strip()
        if not self.region:
            try:
                accounts = load_accounts(self.config.data_dir)
                row = accounts[accounts["account_id"] == self.account_id]
                if not row.empty:
                    self.region = str(row.iloc[0]["region"])
            except Exception:
                self.region = "unknown"

        rec = ckpt.get("record") if isinstance(ckpt.get("record"), dict) else {}
        self.record = dict(rec) if rec else {}
        if self.record:
            rec_deal_id = self.record.get("deal_id")
            if rec_deal_id and str(rec_deal_id) != self.deal_id_label:
                raise RuntimeError(
                    f"Checkpoint mismatch: embedded record deal_id ({rec_deal_id}) != checkpoint "
                    f"deal_id ({self.deal_id_label}). Refusing to resume."
                )
            recomputed_rh = Web3.to_hex(keccak_decision_hash(self.record))
            ckpt_rh = str(ckpt.get("record_hash_keccak") or "")
            if ckpt_rh and _to_hex_0x(ckpt_rh).lower() != recomputed_rh.lower():
                raise RuntimeError(
                    f"Checkpoint integrity mismatch: recomputed keccak256 of checkpoint record "
                    f"({recomputed_rh}) != checkpoint record_hash_keccak ({ckpt_rh}). Refusing to resume."
                )
            self.record_hash_keccak = recomputed_rh
            self.record_hash_audit = str(self.record.get("record_hash") or "")
        else:
            self.record_hash_keccak = str(ckpt.get("record_hash_keccak") or "")

        pd_dict = ckpt.get("policy_decision")
        if not isinstance(pd_dict, Mapping) or not pd_dict:
            pd_dict = (
                self.record.get("policy_decision")
                if isinstance(self.record.get("policy_decision"), Mapping)
                else None
            )
        if isinstance(pd_dict, Mapping) and pd_dict:
            self.policy_decision = PolicyDecision(**dict(pd_dict))
        else:
            self.policy_decision = evaluate(self.intent, self.region, self.config.data_dir)

        self.approver_role = str(
            ckpt.get("approver_role")
            or (
                "none"
                if self.policy_decision.status == "auto_approved"
                else self.policy_decision.required_approver
            )
        )
        self.approver_label = str(ckpt.get("approver_label") or "")
        ai = ckpt.get("approval_info")
        self.approval_info = dict(ai) if isinstance(ai, Mapping) and ai else None

        partner_raw = (
            ckpt.get("partner_address")
            or self.config.partner_address
            or deterministic_address(f"dealchain:partner:{self.partner_id}")
        )
        company_raw = (
            ckpt.get("company_address")
            or self.config.company_address
            or os.getenv("COMPANY_TREASURY_ADDRESS", "").strip()
            or deterministic_address("dealchain:company:treasury")
        )
        self.partner_address = Web3.to_checksum_address(str(partner_raw))
        self.company_address = Web3.to_checksum_address(str(company_raw))
        self.terms = intent_to_escrow_terms(
            self.intent, self.partner_address, self.company_address
        )
        self._compute_milestone_amounts()

        payer_raw = ckpt.get("payer_address") or self.config.payer_address or ""
        self.payer_address = (
            Web3.to_checksum_address(str(payer_raw)) if str(payer_raw).strip() else ""
        )
        proposer_raw = str(ckpt.get("proposer_address") or "").strip()
        self.proposer_address = (
            Web3.to_checksum_address(proposer_raw)
            if proposer_raw and Web3.is_address(proposer_raw)
            else ""
        )
        approver_wallet_raw = str(ckpt.get("approver_address") or "").strip()
        self.approver_wallet_address = (
            Web3.to_checksum_address(approver_wallet_raw)
            if approver_wallet_raw and Web3.is_address(approver_wallet_raw)
            else ""
        )

        self.uri = str(ckpt.get("uri") or "")
        self.pin_mode = str(ckpt.get("pin_mode") or "resumed from checkpoint")
        self._checkpoint_created_at = (
            str(ckpt.get("created_at") or ckpt.get("timestamp") or "").strip() or None
        )
        claimed, step_txs = self._extract_checkpoint_step_info(ckpt)
        self._ckpt_claimed_steps = claimed
        self.checkpoint_step_txs = {
            name: step_txs.get(name)
            for name in CHECKPOINT_STEP_ORDER
            if name in step_txs or name in claimed
        }

        # Re-populate known prior transactions so Section 7 shows full deal tx history.
        seen_hashes: set[str] = set()
        raw_tracked = ckpt.get("tracked_txs")
        if isinstance(raw_tracked, list):
            for item in raw_tracked:
                if not isinstance(item, Mapping) or item.get("simulated"):
                    continue
                th = str(item.get("tx_hash") or item.get("txHash") or "").strip()
                if not th or th.lower() in seen_hashes:
                    continue
                seen_hashes.add(th.lower())
                try:
                    step_num = int(item.get("step") or 0)
                except (TypeError, ValueError):
                    step_num = 0
                label = str(item.get("label") or "on-chain transaction")
                self.txs.append(
                    TrackedTx(
                        step=step_num or (4 if label.startswith("DecisionLog.") else 6),
                        label=label,
                        tx_hash=th,
                        simulated=False,
                        origin="prior run",
                    )
                )
        for name, th in self.checkpoint_step_txs.items():
            if th and th.lower() not in seen_hashes:
                seen_hashes.add(th.lower())
                self.txs.append(
                    TrackedTx(
                        step=4 if name in ("recordDecision", "recordApproval") else 6,
                        label=CHECKPOINT_STEP_LABELS.get(name, name),
                        tx_hash=str(th),
                        simulated=False,
                        origin="prior run",
                    )
                )

        # Read real on-chain state (source of truth) and reconcile before sending anything.
        dl_client = DecisionLogClient(require_signer=False)
        dec = dl_client.get_decision(self.deal_id_bytes)
        esc_client = EscrowClient()
        deal = esc_client.get_deal(self.deal_id_bytes)

        record_from_ckpt = bool(self.record)
        problems = self._find_checkpoint_chain_disagreements(dec, deal)
        if problems:
            detail = "; ".join(problems)
            raise RuntimeError(
                f"Checkpoint/chain mismatch for dealId {self.deal_id_hex}; refusing to resume. "
                f"{detail}. On-chain state is the source of truth; inspect the checkpoint at "
                f"{ckpt.get('_checkpoint_path')} and chain state manually before retrying. "
                "No new transaction was sent."
            )

        if dec is not None:
            self.uri = str(dec.get("uri") or self.uri)
        if not self.payer_address and deal and deal.get("payer"):
            self.payer_address = Web3.to_checksum_address(str(deal.get("payer")))

        if not record_from_ckpt:
            chain_rh = _to_hex_0x(dec.get("recordHash")) if dec is not None else ""
            loaded_from_cache = False
            if dec is not None and chain_rh:
                cached = storage.read_local_cache(uri=self.uri, record_hash=chain_rh)
                if (
                    isinstance(cached, dict)
                    and Web3.to_hex(keccak_decision_hash(cached)).lower() == chain_rh.lower()
                ):
                    self.record = dict(cached)
                    self.record_hash_keccak = chain_rh
                    self.record_hash_audit = str(cached.get("record_hash") or "")
                    loaded_from_cache = True
            if not loaded_from_cache and dec is None:
                # Decision not yet anchored on-chain and checkpoint had no frozen record:
                # build the canonical record deterministically from checkpoint intent/policy.
                rebuilt = build_decision_record(
                    self.intent, self.policy_decision, approval=self.approval_info
                )
                prefix = f"dealchain:{self.intent.account_id}:{self.intent.partner_id}:"
                if self.deal_id_label.startswith(prefix) and self.deal_id_label[len(prefix):]:
                    rebuilt["timestamp"] = self.deal_id_label[len(prefix):]
                rebuilt["deal_id"] = self.deal_id_label
                rebuilt["record_hash"] = audit_record_hash(rebuilt)
                self.record = rebuilt
                self.record_hash_keccak = Web3.to_hex(keccak_decision_hash(rebuilt))
                self.record_hash_audit = str(rebuilt["record_hash"])
            elif not loaded_from_cache:
                # Already anchored on-chain; step 4 skips recordDecision and step 5
                # resolves the pinned JSON by on-chain URI/recordHash.
                self.record = {}
                self.record_hash_keccak = chain_rh or self.record_hash_keccak
                self.record_hash_audit = ""

        done_map = self._onchain_done_map(dec, deal)
        rows: list[list[str]] = []
        for name in CHECKPOINT_STEP_ORDER:
            if name == "recordApproval" and self.policy_decision.status != "needs_approval":
                rows.append(
                    [CHECKPOINT_STEP_LABELS[name], "not applicable (auto_approved)", "not required", "skip"]
                )
                continue
            onchain_done = done_map[name]
            in_ckpt = name in claimed
            ckpt_txt = "completed" if in_ckpt else "not recorded"
            if onchain_done is True:
                chain_txt = "done on-chain"
                action = "skip (already on-chain)"
            elif onchain_done is None:
                chain_txt = "checked live in Section 6"
                action = "run only if still needed on-chain"
            else:
                chain_txt = "not done on-chain"
                action = "execute"
            rows.append([CHECKPOINT_STEP_LABELS[name], ckpt_txt, chain_txt, action])

        print("\nResume reconciliation (--resume): loaded checkpoint and read live on-chain state.")
        print(
            _kv_table(
                [
                    ("Resume input", raw_arg),
                    ("deal_id string label", self.deal_id_label),
                    ("bytes32 dealId", self.deal_id_hex),
                    ("Checkpoint file", str(ckpt.get("_checkpoint_path"))),
                    ("On-chain recordHash matches checkpoint", "yes" if (dec and not problems) else ("n/a (recordDecision not on-chain)" if dec is None else "no")),
                    ("Source of truth", "Sepolia on-chain state (DecisionLog + DealEscrow); checkpoint supplies DealIntent/record and tx history"),
                ]
            )
        )
        print(_grid_table(["Step", "In checkpoint", "On-chain state", "Planned action"], rows))

    # -- Section 1 ------------------------------------------------------------

    def step1_select_deal(self) -> None:
        if self._is_resume():
            self._step1_resume()
            return
        accounts = load_accounts(self.config.data_dir)
        partners = load_partners(self.config.data_dir)
        policy = load_policy(self.config.data_dir)

        partner_scores_list = score_all_partners(self.config.data_dir)
        partner_by_id = {p.partner_id: p for p in partner_scores_list}
        kyc_by_partner = {
            str(row.partner_id): str(row.kyc_status)
            for row in partners.itertuples(index=False)
        }

        verified_unblocked = [
            p
            for p in partner_scores_list
            if not p.blocked and kyc_by_partner.get(p.partner_id) == "verified"
        ]
        eligible_partners = sorted(
            verified_unblocked or [p for p in partner_scores_list if not p.blocked],
            key=lambda p: (-p.score, p.partner_id),
        )
        if not eligible_partners:
            raise ValueError("No unblocked partners available to structure a deal.")

        top_pool = eligible_partners[:10]
        top_pool_ids = {p.partner_id for p in top_pool}
        auto_tiers = policy.get("approval_tiers", [])
        max_auto_disc = float(policy.get("max_discount_auto_pct", 10))

        candidates: list[tuple[float, float, float, str, str, str]] = []
        for row in accounts.itertuples(index=False):
            account_id = str(row.account_id)
            region = str(row.region)
            existing_pid = (
                str(row.existing_partner_id)
                if row.existing_partner_id is not None
                else ""
            )
            band_value = REVENUE_BAND_VALUE_USD.get(str(row.annual_revenue_band), 0.0)
            acc_score = score_account(account_id, self.config.data_dir)

            pool = list(top_pool)
            if (
                existing_pid in partner_by_id
                and not partner_by_id[existing_pid].blocked
                and existing_pid not in top_pool_ids
            ):
                pool.append(partner_by_id[existing_pid])

            for ps in pool:
                combined = (acc_score.score + ps.score) / 2.0
                if self.config.auto_only:
                    disc = round(min(15.0, combined / 100.0 * 15.0), 1)
                    if not (
                        _matches_auto_value_tier(band_value, auto_tiers)
                        and disc <= max_auto_disc
                    ):
                        continue
                candidates.append(
                    (
                        round(combined, 2),
                        float(acc_score.score),
                        float(ps.score),
                        account_id,
                        ps.partner_id,
                        region,
                    )
                )

        candidates.sort(key=lambda c: (-c[0], -c[1], -c[2], c[3], c[4]))
        if not candidates:
            raise ValueError("No candidate account-partner pairs met the selection filter.")

        leaderboard_rows = [
            [idx + 1, c[3], f"{c[1]:.2f}", c[4], f"{c[2]:.2f}", f"{c[0]:.2f}", c[5]]
            for idx, c in enumerate(candidates[:5])
        ]
        caption = "Top 5 candidate account-partner pairs by combined score"
        if self.config.auto_only:
            caption += " (pre-filtered to auto-approval value and discount caps)"
        print(f"{caption} (weights: 50% account score, 50% partner score):")
        print(
            _grid_table(
                ["Rank", "Account", "Acc. score", "Partner", "Partner score", "Combined", "Region"],
                leaderboard_rows,
            )
        )

        selected = None
        max_checks = min(len(candidates), 250)
        for idx in range(max_checks):
            _, _, _, acc_id, part_id, region = candidates[idx]
            try:
                candidate_intent = propose_deal(acc_id, part_id, self.config.data_dir)
            except ValueError:
                self.skipped_structuring += 1
                continue
            candidate_decision = evaluate(candidate_intent, region, self.config.data_dir)
            if candidate_decision.status == "rejected":
                self.skipped_rejected += 1
                continue
            if self.config.auto_only and candidate_decision.status != "auto_approved":
                continue
            selected = (acc_id, part_id, region)
            break

        if selected is None:
            raise ValueError(
                f"No structurable, non-rejected deal found in the top {max_checks} "
                "score-ranked pairs. Adjust selection flags or dataset."
            )

        self.account_id, self.partner_id, self.region = selected
        self.account_score = score_account(self.account_id, self.config.data_dir)
        self.partner_score = partner_by_id[self.partner_id]

        print(
            _kv_table(
                [
                    ("Selected account", f"{self.account_id} (region: {self.region})"),
                    (
                        "Selected partner",
                        f"{self.partner_id} (KYC: {kyc_by_partner.get(self.partner_id, 'unknown')}, "
                        f"blocked={bool(self.partner_score.blocked)})",
                    ),
                    ("Account score (0-100)", f"{self.account_score.score:.2f}"),
                    ("Partner score (0-100)", f"{self.partner_score.score:.2f}"),
                    (
                        "Combined score (50/50)",
                        f"{(self.account_score.score + self.partner_score.score) / 2.0:.2f}",
                    ),
                    ("Policy-rejected candidates skipped", self.skipped_rejected),
                    ("Unstructurable candidates skipped", self.skipped_structuring),
                    (
                        "Selection rule",
                        "auto-only (auto_approved deals only)"
                        if self.config.auto_only
                        else "top-scored non-rejected pair",
                    ),
                ]
            )
        )

        print("\nAccount score breakdown (agent/scoring.py score_account):")
        print(
            _kv_table(
                [(k, f"{v:.2f} pts") for k, v in self.account_score.components.items()]
            )
        )
        print("Why this account scored this way:")
        for reason in self.account_score.reasons:
            print(f"  - {reason}")

        print("\nPartner score breakdown (agent/scoring.py score_partner):")
        print(
            _kv_table(
                [(k, f"{v:.2f} pts") for k, v in self.partner_score.components.items()]
            )
        )
        print("Why this partner scored this way:")
        for reason in self.partner_score.reasons:
            print(f"  - {reason}")

        forecast_rows = weighted_forecast(data_dir=self.config.data_dir)
        self.forecast_row = next(
            (r for r in forecast_rows if r.region == self.region), None
        )
        print("\nRegional pipeline forecast context (agent/forecast.py weighted_forecast):")
        print(
            _grid_table(
                ["Region", "Open value (USD)", "Weighted value (USD)", "Coverage (x quota)", "Flag"],
                [
                    [
                        r.region + (" *" if r.region == self.region else ""),
                        f"{r.open_value:,.2f}",
                        f"{r.weighted_value:,.2f}",
                        f"{r.coverage_ratio:.3f}x",
                        r.flag,
                    ]
                    for r in forecast_rows
                ],
            )
        )
        print("(* marks the selected deal's region; quota coverage threshold is 3.0x.)")
        if self.forecast_row is not None:
            print(
                f"Forecast takeaway for {self.region}: weighted open pipeline is "
                f"${self.forecast_row.weighted_value:,.2f} ({self.forecast_row.coverage_ratio:.3f}x "
                f"illustrative quota, flag '{self.forecast_row.flag}'). Structuring and closing "
                f"this high-scoring deal adds real commercial momentum where the region needs coverage."
            )

    def _step1_resume(self) -> None:
        snapshot = self.intent.score_snapshot if isinstance(self.intent.score_snapshot, dict) else {}
        print(
            "[resume] Deal selection is fixed by the checkpoint; skipping top-scored "
            "pair search so the original deal_id is preserved."
        )
        print(
            _kv_table(
                [
                    ("Selected account", f"{self.account_id} (region: {self.region})"),
                    ("Selected partner", self.partner_id),
                    ("deal_id string label", self.deal_id_label),
                    ("bytes32 dealId", self.deal_id_hex),
                    ("Selection rule", "resume from checkpoint (original pair kept; not re-picked)"),
                ]
            )
        )
        if snapshot:
            print("Score snapshot recorded at original proposal time (DealIntent.score_snapshot):")
            print(
                _grid_table(
                    ["Metric", "Value"],
                    [[k, v] for k, v in sorted(snapshot.items())],
                )
            )

    # -- Section 2 ------------------------------------------------------------

    def step2_structure(self) -> None:
        if self._is_resume():
            print(
                "[resume] Using checkpointed DealIntent fields (terms unchanged from the "
                "anchored decision)."
            )
            self.terms = intent_to_escrow_terms(
                self.intent, self.partner_address, self.company_address
            )
            self._compute_milestone_amounts()
            self._print_structure_tables()
            return

        intent = propose_deal(self.account_id, self.partner_id, self.config.data_dir)
        self.intent = intent

        partner_address = Web3.to_checksum_address(
            self.config.partner_address
            or deterministic_address(f"dealchain:partner:{intent.partner_id}")
        )
        company_address = Web3.to_checksum_address(
            self.config.company_address
            or os.getenv("COMPANY_TREASURY_ADDRESS", "").strip()
            or deterministic_address("dealchain:company:treasury")
        )
        terms = intent_to_escrow_terms(intent, partner_address, company_address)
        self.partner_address = partner_address
        self.company_address = company_address
        self.terms = terms
        self._compute_milestone_amounts()
        self._print_structure_tables()

    def _print_structure_tables(self) -> None:
        intent = self.intent
        terms = self.terms
        partner_address = self.partner_address
        company_address = self.company_address
        amounts = self.milestone_amounts
        total = terms["total_amount"]
        milestone_bps = terms["milestone_bps"]
        partner_bps, company_bps = terms["split_bps"]
        print("Commercial terms (DealIntent from agent/structuring.py):")
        print(
            _kv_table(
                [
                    ("Account ID", intent.account_id),
                    ("Partner ID", intent.partner_id),
                    ("Deal value (value_usd)", f"${intent.value_usd:,.2f}"),
                    ("Discount (discount_pct)", f"{intent.discount_pct:g}%"),
                    ("Partner share (partner_share_pct)", f"{intent.partner_share_pct:g}% ({partner_bps} bps)"),
                    ("Company share", f"{100.0 - intent.partner_share_pct:g}% ({company_bps} bps)"),
                    ("Escrow totalAmount (mUSDC)", f"{format_usdc(total)} ({total} base units)"),
                    ("Milestone count", len(intent.milestones)),
                ]
            )
        )

        print("\nMilestones (mapped to DealEscrow milestoneBps):")
        print(
            _grid_table(
                ["No", "Description", "Percent", "Bps", "Milestone amount (mUSDC)"],
                [
                    [
                        m.no,
                        m.description,
                        f"{m.percent:g}%",
                        milestone_bps[idx],
                        format_usdc(amounts[idx]),
                    ]
                    for idx, m in enumerate(intent.milestones)
                ],
            )
        )
        print(
            f"Milestone amounts sum exactly to {format_usdc(total)} mUSDC "
            "(last milestone absorbs integer-division dust, matching DealEscrow.confirmMilestone)."
        )

        print("\nBeneficiaries and RevenueShare split:")
        print(
            _kv_table(
                [
                    ("Beneficiary 0 (partner)", partner_address),
                    ("Beneficiary 1 (company)", company_address),
                    ("milestoneBps", milestone_bps),
                    ("splitBps [partner, company]", terms["split_bps"]),
                    (
                        "Split rounding rule",
                        "RevenueShare.deposit credits integer shares; any remainder goes to beneficiaries[0] (partner).",
                    ),
                ]
            )
        )

        print("\nProposal rationale (DealIntent.rationale):")
        for line in intent.rationale:
            print(f"  - {line}")

    # -- Section 3 ------------------------------------------------------------

    def step3_policy(self) -> None:
        if self._is_resume():
            decision = self.policy_decision
            print("[resume] Using policy_decision restored from checkpoint (matches anchored policy_version).")
        else:
            decision = evaluate(self.intent, self.region, self.config.data_dir)
            self.policy_decision = decision

        print("Policy evaluation summary (agent/policy.py evaluate):")
        print(
            _kv_table(
                [
                    ("Policy status", decision.status),
                    ("Required approver", decision.required_approver),
                    ("Policy version (sha256 policy.json)", decision.policy_version),
                    ("Rules evaluated", len(decision.checks)),
                    ("Violations count", len(decision.violations)),
                ]
            )
        )

        print("\nRule-by-rule checks:")
        print(
            _grid_table(
                ["Rule", "Passed", "Severity", "Detail"],
                [
                    [c.rule, "yes" if c.passed else "no", c.severity, c.detail]
                    for c in decision.checks
                ],
            )
        )

        if decision.violations:
            print("\nViolations:")
            for v in decision.violations:
                print(f"  - {v}")
        else:
            print("\nViolations: none")

        if decision.status == "rejected":
            raise ValueError(
                "Policy rejected this deal due to blocking rule violations; refusing to "
                "anchor or fund a rejected deal."
            )

        if decision.status == "auto_approved":
            self.approver_role = "none"
            self.approver_label = ""
            self.approval_info = None
            print(
                "\nApproval requirement: NONE (auto_approved). recordDecision will write "
                "Status.AutoApproved (0) on DecisionLog, so DecisionLog.isApproved(dealId) "
                "becomes true immediately and DealEscrow.createDeal is authorised without "
                "any recordApproval transaction."
            )
            print(
                "Approver separation rule for needs_approval deals: proposer and approver "
                "must be different addresses (no recordApproval occurs on this auto-approved run)."
            )
        else:
            if self._is_resume():
                approver_role = (
                    self.approver_role
                    if self.approver_role and self.approver_role != "none"
                    else (self.config.approver_role or decision.required_approver)
                )
            else:
                approver_role = self.config.approver_role or decision.required_approver
            required_u8 = approver_to_uint8(decision.required_approver)
            approver_u8 = approver_to_uint8(approver_role)
            if approver_u8 < required_u8:
                raise ChainClientConfigError(
                    f"Approver role '{approver_role}' ({approver_u8}) is below policy required "
                    f"approver '{decision.required_approver}' ({required_u8})."
                )
            self.approver_role = approver_role
            self.approver_label = (
                self.approver_label
                if (self._is_resume() and self.approver_label)
                else (self.config.approver_label or f"demo-{approver_role}-approver")
            )
            if self._is_resume() and self.approval_info:
                # Keep exact checkpoint approval payload so approvalHash stays consistent.
                pass
            else:
                self.approval_info = {
                    "id": f"demo-approval-{self.account_id}-{self.partner_id}",
                    "status": "approved",
                    "approver": self.approver_label,
                    "approver_role": approver_role,
                    "comment": (
                        f"Approved at {approver_role} tier for DealChain demo "
                        f"(policy required: {decision.required_approver})."
                    ),
                }
            print(
                f"\nApproval requirement: HUMAN APPROVAL by tier '{decision.required_approver}' "
                f"(requiredApprover uint8 = {required_u8}; policy status '{decision.status}')."
            )
            print(
                "On DecisionLog this anchors as Status.PendingApproval (1) and "
                "DecisionLog.isApproved(dealId) stays false until recordApproval is called "
                f"by a wallet holding APPROVER_ROLE with approverRole >= {required_u8}."
            )
            print(
                f"This demo resolves it by approving as '{self.approver_label}' "
                f"with approver_role='{self.approver_role}' ({approver_u8}) right after "
                "recordDecision, so section 6 can create and fund the escrow."
            )
            print(
                "\nSegregation of duties rule: proposer and approver must be different "
                "addresses. The proposer (recordDecision signer / agent wallet) and the "
                "approver wallet that calls recordApproval must be two distinct addresses "
                "(proposer address != approver address; self-approval is refused)."
            )
            if self.config.dry_run:
                print(
                    "Dry-run mode: approval is simulated in memory with a distinct simulated "
                    "approver address; no private key is read and no transaction is sent."
                )
            else:
                print(
                    "Live approver signer: APPROVER_PRIVATE_KEY (required for live needs_approval; "
                    "no fallback to AGENT_PRIVATE_KEY). Preflight before sending any transaction "
                    "checks proposer != approver address, on-chain hasRole(APPROVER_ROLE), and "
                    "configured approver wallet rank >= required approver tier. Grant/setup with "
                    "chain/scripts/grant-approver-role.ts (APPROVER_ADDRESS env; sets vp rank 3 in "
                    "data/approver_ranks.json). Re-run with --auto-only to choose an auto-approved "
                    "deal that needs no recordApproval."
                )

    # -- Section 4 ------------------------------------------------------------

    def step4_record(self) -> None:
        if self._is_resume():
            # Reuse checkpointed record and deal_id: never mint a new timestamped deal_id.
            if self.record:
                self.record_hash_keccak = Web3.to_hex(keccak_decision_hash(self.record))
                self.record_hash_audit = str(self.record.get("record_hash") or "")
            self.deal_id_bytes = to_bytes32(self.deal_id_label)
            self.deal_id_hex = Web3.to_hex(self.deal_id_bytes)
            self._step4_live()
            self._persist_checkpoint()
        else:
            record = build_decision_record(
                self.intent, self.policy_decision, approval=self.approval_info
            )
            record["deal_id"] = (
                f"dealchain:{self.intent.account_id}:{self.intent.partner_id}:"
                f"{record['timestamp']}"
            )
            record["record_hash"] = audit_record_hash(record)
            # Freeze record now: keccak256 over canonical JSON must match the pinned JSON exactly.
            self.record = record
            self.record_hash_keccak = Web3.to_hex(keccak_decision_hash(record))
            self.record_hash_audit = str(record["record_hash"])
            self.deal_id_label = str(record["deal_id"])
            self.deal_id_bytes = to_bytes32(self.deal_id_label)
            self.deal_id_hex = Web3.to_hex(self.deal_id_bytes)

            if self.config.dry_run:
                self._step4_dry_run()
            else:
                self._step4_live()

        print("\nDecision record summary:")
        print(
            _kv_table(
                [
                    ("Record URI", self.uri),
                    ("Pinning / storage mode", self.pin_mode),
                    ("Local cache / store directory", str(storage.local_store_dir())),
                    ("deal_id string label", self.deal_id_label),
                    ("bytes32 dealId (0x)", self.deal_id_hex),
                    ("recordHash on-chain (keccak256)", self.record_hash_keccak),
                    ("Audit record_hash field (sha256)", self.record_hash_audit),
                ]
            )
        )

    def _step4_dry_run(self) -> None:
        self.uri, self.local_record_path = _pin_local_only(self.record)
        self.pin_mode = "local content-addressed JSON store (dry-run; Pinata HTTP skipped)"

        print(
            "[--dry-run] Pinned canonically to local content-addressed store (no Pinata HTTP "
            f"request even if PINATA_JWT is set): {self.uri}"
        )
        print(f"[--dry-run] Local JSON file: {self.local_record_path}")

        status_u8 = status_to_uint8(self.policy_decision.status)
        rec_tx = self._simulated_tx_hash("DecisionLog.recordDecision")
        self._track(4, "DecisionLog.recordDecision", rec_tx, simulated=True)
        print(f"[--dry-run] Simulated DecisionLog.recordDecision tx (NOT broadcast): {rec_tx}")

        recorded_at = self.sim_clock
        self.sim_decision = {
            "dealId": self.deal_id_hex,
            "recordHash": self.record_hash_keccak,
            "status": status_u8,
            "status_label": STATUS_NAMES[status_u8],
            "requiredApprover": approver_to_uint8(self.policy_decision.required_approver),
            "policyVersion": Web3.to_hex(to_bytes32(self.policy_decision.policy_version)),
            "uri": self.uri,
            "recordedAt": recorded_at,
            "decidedAt": 0,
            "approver": "0x" + "00" * 20,
            "approverRole": 0,
            "approvalHash": "0x" + "00" * 32,
            "hasApproval": False,
            "recorder": "simulated-agent (dry-run, no key used)",
        }

        if self.policy_decision.status == "needs_approval":
            app_tx = self._simulated_tx_hash("DecisionLog.recordApproval")
            self._track(4, "DecisionLog.recordApproval", app_tx, simulated=True)
            print(
                f"[--dry-run] Simulated DecisionLog.recordApproval tx (NOT broadcast): {app_tx}"
            )
            self.sim_clock += 15
            self.sim_decision.update(
                {
                    "status": 2,
                    "status_label": STATUS_NAMES[2],
                    "decidedAt": self.sim_clock,
                    "approver": deterministic_address(
                        f"dealchain:approver:{self.approver_label}"
                    ),
                    "approverRole": approver_to_uint8(self.approver_role),
                    "approvalHash": Web3.to_hex(
                        Web3.keccak(text=canonical_json(self.approval_info or {}))
                    ),
                    "hasApproval": True,
                }
            )
            print(
                "[--dry-run] Simulated DecisionLog status after recordApproval: Approved (2); "
                "isApproved(dealId) = True (no private key was read or used)."
            )
            print(
                f"[dry-run] Proposer and approver addresses are distinct in this simulation: "
                f"proposer = simulated agent recorder ({self.account_id}/{self.partner_id}), "
                f"approver = {self.sim_decision['approver']}."
            )
        else:
            print(
                "[--dry-run] Simulated DecisionLog status after recordDecision: AutoApproved "
                "(0); isApproved(dealId) = True."
            )

        self.anchor_perf = time.perf_counter()

    def _step4_live(self) -> None:
        resume = self._is_resume()
        needs_approval = self.policy_decision.status == "needs_approval"
        load_dotenv(chain_client.DEFAULT_ENV_PATH, override=False)
        approver_key = os.getenv("APPROVER_PRIVATE_KEY", "").strip() or None

        decision_onchain = False
        approval_onchain = False
        dec: Mapping[str, Any] | None = None
        if resume:
            read_client = DecisionLogClient(require_signer=False)
            dec = read_client.get_decision(self.deal_id_bytes)
            decision_onchain = dec is not None
            if dec is not None:
                onchain_uri = str(dec.get("uri") or "")
                if onchain_uri:
                    self.uri = onchain_uri
                if dec.get("recordHash") and self.record_hash_keccak:
                    chain_rh = _to_hex_0x(dec.get("recordHash"))
                    if chain_rh.lower() != self.record_hash_keccak.lower():
                        raise RuntimeError(
                            f"Checkpoint/chain mismatch before record step: on-chain recordHash "
                            f"{chain_rh} != checkpoint recordHash {self.record_hash_keccak}."
                        )
                approval_onchain = bool(dec.get("hasApproval")) or int(dec.get("status") or 0) == 2

        need_record_decision = not decision_onchain
        need_record_approval = needs_approval and not approval_onchain

        if not resume:
            print("Pinning decision record via agent/storage.py pin_json...")
            self.uri = storage.pin_json(self.record)
            self.pin_mode = (
                "Pinata IPFS pin (ipfs://CID)"
                if self.uri.startswith("ipfs://") and not self.uri.startswith("ipfs://local/")
                else "local fallback store (ipfs://local/<sha256>, PINATA_JWT unset)"
            )
            print(f"Pinned record URI: {self.uri} ({self.pin_mode})")
        else:
            if self.record and self.uri:
                self._cache_record_for_uri(self.record, self.uri)
            self.pin_mode = f"resumed pinned record URI ({self.pin_mode or 'checkpoint'})"
            print(
                _kv_table(
                    [
                        ("Resume Section 4", "reusing checkpoint record and deal_id (no new timestamped deal_id)"),
                        ("recordDecision on-chain", "yes; skipping" if decision_onchain else "no; will broadcast"),
                        (
                            "recordApproval on-chain",
                            ("yes; skipping" if approval_onchain else "not yet; will broadcast") if needs_approval else "not required (auto_approved)",
                        ),
                    ]
                )
            )
            if not self.uri and need_record_decision and self.record:
                self.uri = storage.pin_json(self.record)
                self.pin_mode = "pinned from checkpoint record on resume"
                print(f"Pinned record URI: {self.uri} ({self.pin_mode})")

        if not need_record_decision and not need_record_approval:
            if self.anchor_perf is None:
                self.anchor_perf = time.perf_counter()
            return

        # Build clients up front so ALL role preflights for remaining txs pass before any tx is sent.
        recorder_client: DecisionLogClient | None = None
        recorder_address = ""
        if need_record_decision:
            recorder_client = DecisionLogClient()
            if recorder_client.account is None:
                raise ChainClientConfigError(
                    "AGENT_PRIVATE_KEY is required to record the decision on Sepolia."
                )
            recorder_address = recorder_client.account.address

            recorder_ok = self._has_role_preflight(
                recorder_client, "RECORDER_ROLE", recorder_address
            )
            if recorder_ok is False:
                raise ChainClientConfigError(
                    f"Signer {recorder_address} is missing RECORDER_ROLE on DecisionLog "
                    f"({recorder_client.decision_log_address}). Ask the DEFAULT_ADMIN_ROLE holder "
                    f"(deployer SEPOLIA_PRIVATE_KEY) to grant it (for default agent "
                    f"{DEFAULT_AGENT_ADDRESS}: run `npx hardhat run scripts/grant-agent-role.ts "
                    "--network sepolia` from chain/), then retry."
                )
            active_signer = self._active_signer_preflight(recorder_client, recorder_address)
            if active_signer is False:
                raise ChainClientConfigError(
                    f"Signer {recorder_address} is not an active signer in AgentRegistry "
                    f"(DecisionLog.recordDecision reverts with RecorderNotActiveSigner). "
                    f"Register it first (for default agent {DEFAULT_AGENT_ADDRESS}: run "
                    "`npx hardhat run scripts/register-agent.ts --network sepolia` from chain/)."
                )

        approver_client: DecisionLogClient | None = None
        approver_address = ""
        approver_u8 = approver_to_uint8(self.approver_role)
        if need_record_approval:
            if not approver_key:
                raise ChainClientConfigError(
                    "APPROVER_PRIVATE_KEY is required in env/.env to call recordApproval for a "
                    f"live needs_approval deal (policy required approver "
                    f"'{self.policy_decision.required_approver}', requiring APPROVER_ROLE on "
                    "DecisionLog). There is no AGENT_PRIVATE_KEY fallback because proposer and "
                    "approver must be different addresses (self-approval is refused). Set "
                    "APPROVER_PRIVATE_KEY to the private key of a separate approver wallet "
                    "that holds APPROVER_ROLE (grant from chain/ with APPROVER_ADDRESS set: "
                    "npx hardhat run scripts/grant-approver-role.ts --network sepolia), or "
                    "re-run with --auto-only to select an auto-approved deal. "
                    "No transaction was sent."
                )
            approver_client = DecisionLogClient(private_key=approver_key)
            if approver_client.account is None:
                raise ChainClientConfigError(
                    "APPROVER_PRIVATE_KEY did not produce a signing account; refusing to send "
                    "transactions. No transaction was sent."
                )
            approver_address = approver_client.account.address
            proposer_address = self._resolve_proposer_address(
                recorder_address if need_record_decision else "", dec
            )
            approver_u8 = self._preflight_approver_live(
                approver_client,
                approver_address=approver_address,
                proposer_address=proposer_address,
                dec=dec,
            )
            self.proposer_address = proposer_address
            self.approver_wallet_address = approver_address

        if recorder_client is not None:
            if not self.record:
                raise RuntimeError(
                    "Cannot run recordDecision on resume: no decision record JSON available "
                    "in checkpoint or local cache."
                )
            if resume and not self.uri:
                self.uri = storage.pin_json(self.record)
            if resume and self.record and self.uri:
                self._cache_record_for_uri(self.record, self.uri)
            print(
                f"Preflight passed: recording with signer {recorder_address} on DecisionLog "
                f"{recorder_client.decision_log_address}."
            )
            tx_hash = recorder_client.record_decision(
                self.record,
                status=self.policy_decision.status,
                required_approver=self.policy_decision.required_approver,
                uri=self.uri,
                deal_id=self.deal_id_bytes,
                policy_version=self.policy_decision.policy_version,
            )
            self._track(4, "DecisionLog.recordDecision", tx_hash, simulated=False)
            self._record_checkpoint_step("recordDecision", tx_hash)
        self.anchor_perf = time.perf_counter()

        if approver_client is not None:
            print(
                f"\nPolicy status is needs_approval: resolving on-chain via recordApproval "
                f"(approver label='{self.approver_label}', on-chain approver address={approver_address}, "
                f"approver_role='{self.approver_role}' ({approver_u8}), signer=APPROVER_PRIVATE_KEY wallet)..."
            )
            app_hash = approver_client.record_approval(
                self.deal_id_bytes,
                approver=self.approver_label,
                approver_address=approver_address,
                approver_role=approver_u8,
                approved=True,
                approval=self.approval_info,
            )
            self._track(4, "DecisionLog.recordApproval", app_hash, simulated=False)
            self._record_checkpoint_step("recordApproval", app_hash)

    def _resolve_proposer_address(
        self,
        current_recorder_address: str,
        dec: Mapping[str, Any] | None,
    ) -> str:
        """Resolve proposer (recordDecision signer) address for separation check."""
        if current_recorder_address:
            return Web3.to_checksum_address(current_recorder_address)
        if dec:
            rec = dec.get("recorder")
            if isinstance(rec, str) and Web3.is_address(rec) and int(rec, 16) != 0:
                return Web3.to_checksum_address(rec)
        if (
            self.proposer_address
            and Web3.is_address(self.proposer_address)
            and int(self.proposer_address, 16) != 0
        ):
            return Web3.to_checksum_address(self.proposer_address)
        agent_pk = os.getenv("AGENT_PRIVATE_KEY", "").strip()
        if agent_pk:
            try:
                return Account.from_key(agent_pk).address
            except Exception:
                pass
        return ""

    def _preflight_approver_live(
        self,
        approver_client: DecisionLogClient,
        *,
        approver_address: str,
        proposer_address: str,
        dec: Mapping[str, Any] | None,
    ) -> int:
        """Fail-closed live approver preflight before any new transaction is broadcast.

        Checks, in order:
          1. Proposer and approver addresses are known and different (no self-approval).
          2. Approver wallet holds on-chain APPROVER_ROLE (hasRole must return True).
          3. Approver wallet's configured rank (APPROVER_ROLE_RANK override or
             approver_ranks.json from grant-approver-role.ts) >= required approver
             rank, and recordApproval approverRole lies within required..wallet_rank.

        Returns the uint8 approverRole to pass to recordApproval.
        """
        approver_address = Web3.to_checksum_address(approver_address)
        required_u8 = approver_to_uint8(self.policy_decision.required_approver)
        onchain_required_u8: int | None = None
        if dec is not None and dec.get("requiredApprover") is not None:
            try:
                onchain_required_u8 = int(dec.get("requiredApprover"))
            except (TypeError, ValueError):
                onchain_required_u8 = None
            if onchain_required_u8 is not None:
                required_u8 = max(required_u8, onchain_required_u8)
        required_label = APPROVER_RANK_LABELS.get(required_u8, str(required_u8))

        if not proposer_address:
            raise ChainClientConfigError(
                "Cannot verify segregation of duties because the proposer (recordDecision "
                "signer) address could not be determined. Proposer and approver must be "
                "different addresses; refusing to send recordApproval. Set AGENT_PRIVATE_KEY "
                "to the proposer wallet or resume from a checkpoint recording proposer_address. "
                "No transaction was sent."
            )
        proposer_address = Web3.to_checksum_address(proposer_address)
        if proposer_address.lower() == approver_address.lower():
            raise ChainClientConfigError(
                "Proposer and approver must be different addresses (segregation of duties, "
                f"no self-approval): proposer address {proposer_address} == approver address "
                f"{approver_address}. APPROVER_PRIVATE_KEY must belong to a different wallet "
                "from the proposer (AGENT_PRIVATE_KEY / recordDecision signer). Use a separate "
                "approver key (grant via APPROVER_ADDRESS + grant-approver-role.ts) or re-run "
                "with --auto-only. No transaction was sent."
            )

        approver_ok = self._has_role_preflight(
            approver_client, "APPROVER_ROLE", approver_address
        )
        if approver_ok is not True:
            if approver_ok is False:
                reason = (
                    "is missing APPROVER_ROLE on DecisionLog "
                    f"({approver_client.decision_log_address})"
                )
            else:
                reason = (
                    "could not be confirmed to hold APPROVER_ROLE on DecisionLog "
                    f"({approver_client.decision_log_address}) because the on-chain hasRole "
                    "read failed"
                )
            raise ChainClientConfigError(
                f"Approver wallet {approver_address} {reason}. Grant APPROVER_ROLE idempotently "
                "from chain/ using scripts/grant-approver-role.ts with APPROVER_ADDRESS set "
                f"(bash: APPROVER_ADDRESS={approver_address} npx hardhat run "
                "scripts/grant-approver-role.ts --network sepolia; PowerShell: "
                f"$env:APPROVER_ADDRESS='{approver_address}'; npx hardhat run "
                "scripts/grant-approver-role.ts --network sepolia), or have DEFAULT_ADMIN_ROLE "
                "call DecisionLog.grantRole("
                "0x408a36151f841709116a4e8aca4e0202874f7f54687dcb863b1ea4672dc9d8cf, "
                f"{approver_address}) at {chain_client.explorer_address_url(str(approver_client.decision_log_address))}#writeContract, "
                "or re-run with --auto-only to select an auto-approved deal. "
                "No transaction was sent."
            )

        wallet_rank, rank_source = lookup_approver_wallet_rank(approver_address)
        if wallet_rank is None:
            raise ChainClientConfigError(
                f"Approver wallet {approver_address} holds APPROVER_ROLE but has no valid configured "
                f"approver rank (rank config checked: {rank_source}; APPROVER_ROLE_RANK not set or "
                "invalid). DecisionLog has no on-chain per-wallet rank mapping, so wallet rank is "
                f"configured off-chain and must be >= required approver '{required_label}' "
                f"({required_u8}). Run chain/scripts/grant-approver-role.ts with APPROVER_ADDRESS "
                "to set vp (3) in data/approver_ranks.json, or set APPROVER_ROLE_RANK to "
                "none/compliance/regional_head/vp (0..3). No transaction was sent."
            )
        wallet_label = APPROVER_RANK_LABELS.get(wallet_rank, str(wallet_rank))
        if wallet_rank < required_u8:
            extra_onchain = (
                f" (on-chain decision.requiredApprover={onchain_required_u8})"
                if onchain_required_u8 is not None
                else f" (policy requiredApprover '{self.policy_decision.required_approver}')"
            )
            raise ChainClientConfigError(
                f"Approver wallet rank {wallet_label} ({wallet_rank}) for {approver_address} "
                f"[{rank_source}] is below required approver '{required_label}' ({required_u8})"
                f"{extra_onchain}. Raise the wallet's configured rank (run grant-approver-role.ts "
                "with APPROVER_ADDRESS to set vp (3), or set APPROVER_ROLE_RANK accordingly) so "
                f"wallet rank >= {required_u8}, or re-run with --auto-only. "
                "No transaction was sent."
            )

        approver_u8 = approver_to_uint8(self.approver_role)
        if approver_u8 < required_u8 or approver_u8 > wallet_rank:
            raise ChainClientConfigError(
                f"recordApproval approverRole '{self.approver_role}' ({approver_u8}) is outside the "
                f"allowed band for approver wallet {approver_address}: required approver "
                f"{required_u8} <= approverRole <= configured wallet rank {wallet_rank} ({wallet_label}). "
                "Adjust --approver-role or the wallet rank config (APPROVER_ROLE_RANK / "
                "data/approver_ranks.json via grant-approver-role.ts). No transaction was sent."
            )

        print("\nApprover preflight (before any new transaction is broadcast):")
        print(
            "  Rule: proposer and approver must be different addresses -> "
            f"proposer {proposer_address} != approver {approver_address} (OK)"
        )
        print(
            f"  On-chain APPROVER_ROLE: hasRole(APPROVER_ROLE, {approver_address}) = True "
            f"on DecisionLog {approver_client.decision_log_address}"
        )
        print(
            f"  Approver wallet rank: {wallet_label} ({wallet_rank}) >= required approver "
            f"'{required_label}' ({required_u8}) [rank source: {rank_source}]"
        )
        print(
            f"  recordApproval call: approver address = {approver_address}, approverRole = "
            f"{self.approver_role} ({approver_u8}), signed by APPROVER_PRIVATE_KEY wallet "
            "(private key never printed)."
        )
        return approver_u8

    @staticmethod
    def _has_role_preflight(
        client: DecisionLogClient, role_name: str, account: str
    ) -> bool | None:
        """Best-effort hasRole(roleHash, account) check; None if RPC read unavailable."""
        try:
            role_hash = keccak_role(role_name)
            return bool(
                client.contract.functions.hasRole(role_hash, account).call()
            )
        except Exception:
            return None

    @staticmethod
    def _active_signer_preflight(
        client: DecisionLogClient, account: str
    ) -> bool | None:
        """Best-effort AgentRegistry.isActiveSigner check; None if unavailable."""
        try:
            deployments = json.loads(
                Path(chain_client.DEFAULT_ADDRESSES_PATH).read_text(encoding="utf-8")
            )
            registry_addr = deployments.get("AgentRegistry")
            if not registry_addr:
                return None
            art_path = (
                ROOT
                / "chain"
                / "artifacts"
                / "contracts"
                / "AgentRegistry.sol"
                / "AgentRegistry.json"
            )
            abi = json.loads(art_path.read_text(encoding="utf-8"))["abi"]
            registry = client.w3.eth.contract(
                address=Web3.to_checksum_address(registry_addr), abi=abi
            )
            return bool(registry.functions.isActiveSigner(account).call())
        except Exception:
            return None

    # -- Section 5 ------------------------------------------------------------

    def step5_verify(self) -> None:
        form_label, resolved_b32 = describe_deal_id_form(self.deal_id_label)
        chain_source = (
            "simulated in-memory DecisionLog (--dry-run, no RPC)"
            if self.config.dry_run
            else "live Sepolia RPC via chain_client.get_decision"
        )

        if self.config.dry_run:
            decision: Mapping[str, Any] | None = dict(self.sim_decision or {})
        else:
            decision = chain_client.get_decision(self.deal_id_hex)

        if not decision:
            print(
                _kv_table(
                    [
                        ("bytes32 dealId", resolved_b32),
                        ("found on-chain", "no"),
                        ("chain source", chain_source),
                        ("reason", "DecisionNotFound: no decision recorded for this dealId"),
                        ("RESULT", "FAIL"),
                    ]
                )
            )
            self.verification = {"ok": False, "source": "none"}
            raise RuntimeError(
                "Verification FAILED: no decision found on DecisionLog for this dealId."
            )

        onchain_hash = _to_hex_0x(decision.get("recordHash"))
        chain_uri = str(decision.get("uri") or "")

        try:
            fetched, source = resolve_record(chain_uri, onchain_hash)
        except FetchError as exc:
            print(
                _kv_table(
                    [
                        ("bytes32 dealId", resolved_b32),
                        ("recordHash (on-chain)", onchain_hash),
                        ("uri", chain_uri),
                        ("source", "none (not found in local cache or gateways)"),
                        ("fetch error", _redact(str(exc))),
                        ("RESULT", "FAIL"),
                    ]
                )
            )
            self.verification = {"ok": False, "source": "none"}
            raise RuntimeError(f"Verification FAILED: could not resolve pinned record JSON ({type(exc).__name__}).") from exc

        recomputed_hash = recompute_record_hash(fetched)
        checks = evaluate_record_verification(fetched, decision, onchain_hash, recomputed_hash)

        embedded_deal_id = fetched.get("deal_id")
        id_matches = True
        if embedded_deal_id:
            try:
                id_matches = to_bytes32(str(embedded_deal_id)) == to_bytes32(resolved_b32)
            except ChainClientConfigError:
                id_matches = False

        rows = [
            ("bytes32 dealId", resolved_b32),
            ("deal_id form used", form_label),
            ("recordHash (on-chain)", onchain_hash),
            ("uri", chain_uri or "n/a"),
            ("status", _format_status(decision)),
            ("recorder", str(decision.get("recorder") or "n/a")),
            ("recordedAt", _format_recorded_at(decision.get("recordedAt"))),
            ("chain read source", chain_source),
            ("record source", source),
            ("recordHash (recomputed)", recomputed_hash),
            ("status consistent", "yes" if checks["status_consistent"] else "no"),
            ("policy_version match", "yes" if checks["policy_version_match"] else "no"),
            ("hash match", "yes" if checks["hash_match"] else "no"),
            ("embedded deal_id match", "yes" if id_matches else "no"),
            ("RESULT", "PASS" if checks["ok"] else "FAIL"),
        ]
        print(_kv_table(rows))

        if self.config.dry_run:
            print(
                "\n[--dry-run] Verification PASS compares the real keccak256 of the pinned JSON "
                "against the recordHash committed to the simulated DecisionLog state, and also "
                "checks that on-chain status and policyVersion are consistent with the pinned JSON. "
                "No on-chain transaction existed in dry-run; run without --dry-run to anchor on Sepolia."
            )
        else:
            dl_addr = decision.get("contractAddress") or chain_client.load_decision_log_address()
            if dl_addr:
                print(f"Etherscan (DecisionLog contract): {chain_client.explorer_address_url(str(dl_addr))}")
            print(
                f"Anyone can independently re-check on Sepolia with: "
                f"python scripts/verify_decision.py \"{self.deal_id_label}\""
            )

        self.verification = {
            "ok": bool(checks["ok"]),
            "record_hash": recomputed_hash,
            "source": source,
            "uri": chain_uri,
            "recorded_at": int(decision.get("recordedAt") or 0),
            "status_label": str(decision.get("status_label") or decision.get("status")),
            "chain_source": chain_source,
            "status_consistent": bool(checks["status_consistent"]),
            "policy_version_match": bool(checks["policy_version_match"]),
            "hash_match": bool(checks["hash_match"]),
        }
        if not checks["ok"]:
            reasons = []
            if not checks["status_consistent"]:
                reasons.append(
                    f"on-chain status {checks['onchain_status']!r} is not consistent with JSON policy_decision.status {checks['json_status']!r}"
                )
            if not checks["policy_version_match"]:
                reasons.append("on-chain policyVersion does not match the JSON policy_version")
            if not checks["hash_match"]:
                reasons.append("on-chain recordHash does not match the hash recomputed from the pinned JSON")
            if not reasons:
                reasons.append("verification checks failed")
            raise RuntimeError(
                "Verification FAILED: " + "; ".join(reasons) + ". Refusing to fund an escrow on unverified evidence."
            )

    # -- Section 6 ------------------------------------------------------------

    def _render_payout_tables(
        self,
        *,
        payer_address: str,
        payer_usdc_initial: int,
        payer_usdc_final: int,
        partner_before: dict[str, Any],
        partner_after: dict[str, Any],
        company_before: dict[str, Any],
        company_after: dict[str, Any],
        escrow_usdc_before: int,
        escrow_usdc_after: int,
        deal_after: dict[str, Any] | None,
        release_already_done_note: str | None = None,
    ) -> None:
        balance_rows = [
            [
                "Partner: RevenueShare withdrawable (all deals)",
                partner_before["withdrawable_formatted"],
                partner_after["withdrawable_formatted"],
                _signed_usdc(
                    partner_after["withdrawable_units"] - partner_before["withdrawable_units"]
                ),
            ],
            [
                "Partner: RevenueShare withdrawable (this deal)",
                partner_before["deal_withdrawable_formatted"],
                partner_after["deal_withdrawable_formatted"],
                _signed_usdc(
                    partner_after["deal_withdrawable_units"]
                    - partner_before["deal_withdrawable_units"]
                ),
            ],
            [
                "Partner: MockUSDC wallet balance",
                partner_before["mock_usdc_formatted"],
                partner_after["mock_usdc_formatted"],
                _signed_usdc(
                    partner_after["mock_usdc_units"] - partner_before["mock_usdc_units"]
                ),
            ],
            [
                "Company: RevenueShare withdrawable (all deals)",
                company_before["withdrawable_formatted"],
                company_after["withdrawable_formatted"],
                _signed_usdc(
                    company_after["withdrawable_units"] - company_before["withdrawable_units"]
                ),
            ],
            [
                "Company: RevenueShare withdrawable (this deal)",
                company_before["deal_withdrawable_formatted"],
                company_after["deal_withdrawable_formatted"],
                _signed_usdc(
                    company_after["deal_withdrawable_units"]
                    - company_before["deal_withdrawable_units"]
                ),
            ],
            [
                "Company: MockUSDC wallet balance",
                company_before["mock_usdc_formatted"],
                company_after["mock_usdc_formatted"],
                _signed_usdc(
                    company_after["mock_usdc_units"] - company_before["mock_usdc_units"]
                ),
            ],
        ]
        if release_already_done_note:
            print(
                f"\nBalances for milestone 1 release (values in mUSDC): {release_already_done_note}"
            )
        else:
            print(
                "\nBalances before and after milestone 1 release (values in mUSDC; snapshots taken "
                "immediately before and after confirmMilestone, after escrow funding):"
            )
        print(
            _grid_table(
                ["Balance", "Before release", "After release", "Change"], balance_rows
            )
        )

        escrow_rows = [
            [
                f"Payer MockUSDC wallet ({payer_address})",
                format_usdc(payer_usdc_initial),
                format_usdc(payer_usdc_final),
                _signed_usdc(payer_usdc_final - payer_usdc_initial),
            ],
            [
                "DealEscrow contract MockUSDC balance",
                format_usdc(escrow_usdc_before),
                format_usdc(escrow_usdc_after),
                _signed_usdc(escrow_usdc_after - escrow_usdc_before),
            ],
        ]
        print(
            _grid_table(
                ["Escrow holding", "Before release", "After release", "Change"], escrow_rows
            )
        )

        if deal_after:
            print(
                f"Deal state after release: releasedCount={deal_after['releasedCount']}, "
                f"releasedTotal={format_usdc(deal_after['releasedTotal'])} mUSDC, "
                f"released={deal_after['released']}"
            )

        print(
            "\nNote on pull payments: DealEscrow deposits released funds into RevenueShare "
            "pull-payment credits. Partner and company RevenueShare withdrawable balances rise "
            "immediately at release; their MockUSDC ERC-20 wallet balances rise only when each "
            "beneficiary calls RevenueShare.withdraw() with its own wallet."
        )

        partner_delta = (
            partner_after["deal_withdrawable_units"]
            - partner_before["deal_withdrawable_units"]
        )
        company_delta = (
            company_after["deal_withdrawable_units"]
            - company_before["deal_withdrawable_units"]
        )
        m0_amount = self.milestone_amounts[0]
        if deal_after and int(deal_after.get("releasedCount") or 0) == 1:
            onchain_released = int(deal_after["releasedTotal"])
            if onchain_released != m0_amount:
                raise RuntimeError(
                    f"On-chain releasedTotal ({onchain_released}) != expected milestone 1 "
                    f"amount ({m0_amount})."
                )
            m0_amount = onchain_released
        self.payouts = PayoutSummary(
            total_amount=self.terms["total_amount"],
            milestone1_amount=m0_amount,
            partner_delta_units=partner_delta,
            company_delta_units=company_delta,
            partner_share_pct=float(self.intent.partner_share_pct),
            partner_bps=int(self.terms["split_bps"][0]),
            company_bps=int(self.terms["split_bps"][1]),
        )

        print("\nMilestone 1 payout attribution:")
        print(
            _kv_table(
                [
                    ("Milestone 1 released amount", f"{format_usdc(m0_amount)} mUSDC"),
                    ("Partner credited (RevenueShare)", f"{format_usdc(partner_delta)} mUSDC"),
                    ("Company credited (RevenueShare)", f"{format_usdc(company_delta)} mUSDC"),
                    (
                        "Accounting identity check",
                        "OK (partner + company == milestone release)"
                        if partner_delta + company_delta == m0_amount
                        else f"MISMATCH: {partner_delta + company_delta} != {m0_amount}",
                    ),
                ]
            )
        )
        if partner_delta + company_delta != m0_amount:
            raise RuntimeError("Payout attribution mismatch after milestone 1 release.")

    def step6_escrow(self) -> None:
        if self.config.dry_run:
            self._step6_dry_run()
        else:
            self._step6_live()

    def _step6_dry_run(self) -> None:
        total = self.terms["total_amount"]
        partner_address = self.partner_address
        company_address = self.company_address
        payer_address = Web3.to_checksum_address(
            self.config.payer_address
            or deterministic_address("dealchain:dry-run:payer")
        )

        is_approved = bool(
            self.sim_decision and int(self.sim_decision.get("status", -1)) in (0, 2)
        )
        print(
            "[--dry-run] Simulating DealEscrow and RevenueShare with exact Solidity integer "
            "math; no EscrowClient is created and no RPC call is made."
        )
        print(
            _kv_table(
                [
                    ("bytes32 dealId", self.deal_id_hex),
                    ("DecisionLog.isApproved(dealId)", f"{is_approved} (simulated chain)"),
                    (
                        "Escrow roles (DEAL_MANAGER, CONFIRMER)",
                        "assumed present in dry-run; live preflight checks them on-chain",
                    ),
                    ("Payer (simulated wallet)", payer_address),
                    ("Partner beneficiary", partner_address),
                    ("Company beneficiary", company_address),
                    ("Escrow totalAmount (mUSDC)", format_usdc(total)),
                    ("Milestone 1 bps", self.terms["milestone_bps"][0]),
                    ("splitBps [partner, company]", self.terms["split_bps"]),
                ]
            )
        )
        if not is_approved:
            raise RuntimeError(
                "Simulated DecisionLog.isApproved(dealId) is False; createDeal would revert."
            )

        # Dry-run baseline: fresh deterministic wallets start with zero balances.
        payer_usdc_initial = 0
        payer_usdc = payer_usdc_initial
        escrow_usdc = 0

        print("\n[--dry-run] [1/4] Ensuring payer MockUSDC covers totalAmount (public faucet mint)...")
        mint_tx = self._simulated_tx_hash("MockUSDC.mint")
        self._track(6, "MockUSDC.mint", mint_tx, simulated=True)
        payer_usdc += total

        print("[--dry-run] [2/4] DealEscrow.createDeal (milestones, split bps, beneficiaries)...")
        create_tx = self._simulated_tx_hash("DealEscrow.createDeal")
        self._track(6, "DealEscrow.createDeal", create_tx, simulated=True)

        print("[--dry-run] [3/4] MockUSDC.approve + DealEscrow.fund from payer...")
        approve_tx = self._simulated_tx_hash("MockUSDC.approve")
        self._track(6, "MockUSDC.approve", approve_tx, simulated=True)

        fund_tx = self._simulated_tx_hash("DealEscrow.fund")
        self._track(6, "DealEscrow.fund", fund_tx, simulated=True)
        escrow_usdc_before = escrow_usdc + total
        payer_usdc_after_fund = payer_usdc - total
        print(
            f"[--dry-run] Funding summary: payer minted {format_usdc(total)} mUSDC, funded "
            f"{format_usdc(total)} mUSDC into DealEscrow, payer wallet remaining "
            f"{format_usdc(payer_usdc_after_fund)} mUSDC; DealEscrow holds "
            f"{format_usdc(escrow_usdc_before)} mUSDC before release."
        )

        partner_before = _balance_snapshot(0, 0, 0)
        company_before = _balance_snapshot(0, 0, 0)

        print("[--dry-run] [4/4] DealEscrow.confirmMilestone(dealId, 0) -> releases milestone 1...")
        rel_tx = self._simulated_tx_hash("DealEscrow.confirmMilestone")
        self._track(6, "DealEscrow.confirmMilestone", rel_tx, simulated=True)
        self.release_perf = time.perf_counter()

        m0_amount = self.milestone_amounts[0]
        partner_bps, company_bps = self.terms["split_bps"]
        # Exact RevenueShare.deposit math (chain/contracts/RevenueShare.sol lines 112-121):
        partner_raw = (m0_amount * partner_bps) // BPS_TOTAL
        company_raw = (m0_amount * company_bps) // BPS_TOTAL
        remainder = m0_amount - partner_raw - company_raw
        partner_credit = partner_raw + remainder  # beneficiaries[0] receives dust remainder
        company_credit = company_raw

        partner_after = _balance_snapshot(0, partner_credit, partner_credit)
        company_after = _balance_snapshot(0, company_credit, company_credit)
        released_flags = [True] + [False] * (len(self.terms["milestone_bps"]) - 1)
        deal_after = {
            "releasedCount": 1,
            "releasedTotal": m0_amount,
            "released": released_flags,
        }

        self._render_payout_tables(
            payer_address=payer_address,
            payer_usdc_initial=payer_usdc_after_fund,
            payer_usdc_final=payer_usdc_after_fund,
            partner_before=partner_before,
            partner_after=partner_after,
            company_before=company_before,
            company_after=company_after,
            escrow_usdc_before=escrow_usdc_before,
            escrow_usdc_after=escrow_usdc_before - m0_amount,
            deal_after=deal_after,
        )

        deployments = self._load_deployments_addresses()
        self.deal_escrow_address = deployments.get("DealEscrow")
        self.decision_log_address = deployments.get("DecisionLog")
        print(
            "\n[--dry-run] Expected payouts above were computed offline from DealIntent "
            "milestones/split bps. On a live run, actual before/after balances are read from "
            "RevenueShare and MockUSDC on Sepolia."
        )

    def _step6_live(self) -> None:
        client = EscrowClient()
        signer_address = client.signer_address
        assert signer_address is not None  # EscrowClient() defaults require_signer=True

        resume = self._is_resume()
        deal_initial = client.get_deal(self.deal_id_bytes) if resume else None
        funded_initial = bool(deal_initial and deal_initial.get("funded"))
        rel_flags_initial = list(deal_initial.get("released") or []) if deal_initial else []
        released_initial = (
            (bool(rel_flags_initial[0]) if rel_flags_initial else False)
            or int((deal_initial or {}).get("releasedCount") or 0) >= 1
        )
        need_create_initial = (deal_initial is None) if resume else True
        need_fund_initial = (not funded_initial) if resume else True
        need_release_initial = (not released_initial) if resume else True

        if resume:
            payer_raw = (
                self.config.payer_address
                or (deal_initial.get("payer") if deal_initial and deal_initial.get("payer") else None)
                or self.payer_address
                or signer_address
            )
        else:
            payer_raw = self.config.payer_address or signer_address
        payer_address = Web3.to_checksum_address(payer_raw)
        self.payer_address = payer_address

        payer_key: str | None = None
        if Web3.to_checksum_address(payer_address) != Web3.to_checksum_address(signer_address):
            if need_fund_initial or not resume:
                payer_key = os.getenv("PAYER_PRIVATE_KEY", "").strip() or None
                if not payer_key:
                    raise ChainClientConfigError(
                        "payer_address differs from the agent wallet; set PAYER_PRIVATE_KEY in .env "
                        "so MockUSDC.approve and DealEscrow.fund can be signed by the payer."
                    )
            else:
                payer_key = os.getenv("PAYER_PRIVATE_KEY", "").strip() or None

        partner_address = self.partner_address
        company_address = self.company_address
        total_amount = self.terms["total_amount"]

        print(
            _kv_table(
                [
                    ("bytes32 dealId", self.deal_id_hex),
                    ("Decision status (from step 5)", self.verification.get("status_label", "n/a")),
                    ("Escrow totalAmount", f"{format_usdc(total_amount)} mUSDC"),
                    ("Milestone bps", self.terms["milestone_bps"]),
                    ("Split bps [partner, company]", self.terms["split_bps"]),
                    ("Payer", payer_address),
                    ("Partner beneficiary", partner_address),
                    ("Company beneficiary", company_address),
                    ("Agent signer", signer_address),
                ]
            )
        )
        if resume:
            print(
                "[resume] Section 6 reads live DealEscrow state before each step; "
                "on-chain state decides whether mint, createDeal, approve, fund or "
                "confirmMilestone still need to run."
            )
        self._persist_checkpoint()

        # Gate 1: createDeal requires DecisionLog.isApproved(dealId) == True.
        is_approved = client.is_decision_approved(self.deal_id_bytes)
        if not is_approved and (not resume or need_create_initial):
            raise RuntimeError(
                f"DecisionLog.isApproved(dealId) is False (on-chain status "
                f"{self.verification.get('status_label', 'unknown')}). DealEscrow.createDeal "
                "would revert DecisionNotApproved. Approve on DecisionLog first or use --auto-only."
            )

        # Gate 2: preflight escrow roles before sending escrow transactions.
        roles = client.escrow_role_checks(signer_address)
        role_rows = [
            [
                "DEAL_MANAGER_ROLE on DealEscrow (signer)",
                "yes" if roles["deal_manager_role"] else "MISSING",
            ],
            [
                "CONFIRMER_ROLE on DealEscrow (signer)",
                "yes" if roles["confirmer_role"] else "MISSING",
            ],
            [
                "ESCROW_ROLE on RevenueShare (DealEscrow contract)",
                "yes" if roles["revenue_share_escrow_role"] else "MISSING",
            ],
        ]
        roles_ok = (
            all(roles.values())
            if not resume
            else (
                (bool(roles["deal_manager_role"]) or not need_create_initial)
                and (bool(roles["confirmer_role"]) or not need_release_initial)
                and (bool(roles["revenue_share_escrow_role"]) or not need_release_initial)
            )
        )
        if not roles_ok:
            print(_grid_table(["Preflight role check", "Status"], role_rows))
            agent_arg = (
                ""
                if signer_address.lower() == DEFAULT_AGENT_ADDRESS.lower()
                else f" -- --agent {signer_address}"
            )
            raise RuntimeError(
                "Missing required escrow role(s) for signer "
                f"{signer_address}; no escrow transaction was sent. Ask the DEFAULT_ADMIN_ROLE "
                "holder (deployer SEPOLIA_PRIVATE_KEY) to run from chain/: "
                f"npx hardhat run scripts/grant-escrow-roles.ts --network sepolia{agent_arg} "
                "(script: chain/scripts/grant-escrow-roles.ts grants DEAL_MANAGER_ROLE and "
                "CONFIRMER_ROLE on DealEscrow and verifies ESCROW_ROLE on RevenueShare)."
            )
        if is_approved:
            print("Escrow preflight: isApproved=True and all required roles present.")
        else:
            print("Escrow preflight: deal already created on-chain and all roles required for remaining steps present.")

        print("\n[1/4] Checking payer MockUSDC balance (minting shortfall from public faucet)...")
        payer_usdc_initial = client.get_usdc_balance(payer_address)
        if resume and funded_initial:
            print(
                "Escrow already funded on-chain; skipping payer mint check for funding "
                f"(payer wallet holds {format_usdc(payer_usdc_initial)} mUSDC)."
            )
        elif payer_usdc_initial < total_amount:
            if self.config.skip_mint:
                raise ValueError(
                    f"Payer MockUSDC balance {format_usdc(payer_usdc_initial)} is below required "
                    f"{format_usdc(total_amount)} and --skip-mint was set."
                )
            shortfall = total_amount - payer_usdc_initial
            tx_hash = client.mint_usdc(payer_address, _units_to_human_usdc(shortfall))
            self._track(6, "MockUSDC.mint", tx_hash, simulated=False)
            self._record_checkpoint_step("mint", tx_hash, payer_address=payer_address)
        else:
            print("Payer already holds enough MockUSDC; skipping mint.")

        deal_now = client.get_deal(self.deal_id_bytes) if resume else None
        if resume and deal_now is not None:
            print("\n[2/4] DealEscrow.createDeal: deal already exists on-chain; skipping (no double-create).")
        else:
            print("\n[2/4] Creating escrow via DealEscrow.createDeal...")
            create_hash = client.create_escrow(
                self.deal_id_bytes,
                self.intent,
                payer=payer_address,
                partner_address=partner_address,
                company_address=company_address,
            )
            self._track(6, "DealEscrow.createDeal", create_hash, simulated=False)
            self._record_checkpoint_step("createDeal", create_hash, payer_address=payer_address)

        deal_now = client.get_deal(self.deal_id_bytes) if resume else None
        funded_now = bool(deal_now and deal_now.get("funded")) if resume else False
        print("\n[3/4] Approving and funding escrow from payer...")
        if resume and funded_now:
            print(
                "Escrow already funded on-chain (funded=True); skipping approve and fund "
                "(no double-fund)."
            )
        else:
            allowance = client.get_usdc_allowance(payer_address)
            if allowance < total_amount:
                app_hash = client.approve_escrow(
                    _units_to_human_usdc(total_amount), owner_key=payer_key
                )
                self._track(6, "MockUSDC.approve", app_hash, simulated=False)
                self._record_checkpoint_step("approve", app_hash, payer_address=payer_address)
            else:
                print(f"Existing MockUSDC allowance ({format_usdc(allowance)}) sufficient; skipping approve.")

            fund_hash = client.fund_escrow(self.deal_id_bytes, payer_key=payer_key)
            self._track(6, "DealEscrow.fund", fund_hash, simulated=False)
            self._record_checkpoint_step("fund", fund_hash, payer_address=payer_address)

        deal_after_fund = client.get_deal(self.deal_id_bytes)
        if deal_after_fund:
            print(
                f"Escrow funded: fundedAmount={format_usdc(deal_after_fund['fundedAmount'])} mUSDC, "
                f"funded={deal_after_fund['funded']}"
            )

        partner_before = client.get_balances(partner_address, self.deal_id_bytes)
        company_before = client.get_balances(company_address, self.deal_id_bytes)
        escrow_usdc_before = client.get_usdc_balance(client.deal_escrow_address)
        payer_usdc_after_fund = client.get_usdc_balance(payer_address)
        print(
            f"Post-funding balances before release: payer MockUSDC "
            f"{format_usdc(payer_usdc_after_fund)} (was {format_usdc(payer_usdc_initial)} "
            f"before mint), DealEscrow MockUSDC {format_usdc(escrow_usdc_before)}."
        )

        deal_state_now = client.get_deal(self.deal_id_bytes)
        released_now = False
        if deal_state_now:
            rel_flags = list(deal_state_now.get("released") or [])
            released_now = (
                (bool(rel_flags[0]) if rel_flags else False)
                or int(deal_state_now.get("releasedCount") or 0) >= 1
            )

        if resume and released_now:
            print(
                "\n[4/4] DealEscrow.confirmMilestone index 0: milestone 1 already released "
                "on-chain; skipping release (no double-release)."
            )
            partner_after = client.get_balances(partner_address, self.deal_id_bytes)
            company_after = client.get_balances(company_address, self.deal_id_bytes)
            escrow_usdc_after = client.get_usdc_balance(client.deal_escrow_address)
            deal_after = deal_state_now
            payer_usdc_final = client.get_usdc_balance(payer_address)

            m0_amount = self.milestone_amounts[0]
            partner_bps, company_bps = self.terms["split_bps"]
            partner_raw = (m0_amount * int(partner_bps)) // BPS_TOTAL
            company_raw = (m0_amount * int(company_bps)) // BPS_TOTAL
            remainder = m0_amount - partner_raw - company_raw
            partner_credit = partner_raw + remainder
            company_credit = company_raw

            partner_before_recon = _balance_snapshot(
                partner_after["mock_usdc_units"],
                partner_after["withdrawable_units"] - partner_credit,
                partner_after["deal_withdrawable_units"] - partner_credit,
            )
            company_before_recon = _balance_snapshot(
                company_after["mock_usdc_units"],
                company_after["withdrawable_units"] - company_credit,
                company_after["deal_withdrawable_units"] - company_credit,
            )
            if self.release_perf is None:
                self.release_perf = time.perf_counter()
            self._render_payout_tables(
                payer_address=payer_address,
                payer_usdc_initial=payer_usdc_final,
                payer_usdc_final=payer_usdc_final,
                partner_before=partner_before_recon,
                partner_after=partner_after,
                company_before=company_before_recon,
                company_after=company_after,
                escrow_usdc_before=int(escrow_usdc_after) + m0_amount,
                escrow_usdc_after=escrow_usdc_after,
                deal_after=deal_after,
                release_already_done_note=(
                    "milestone 1 was ALREADY released on-chain before this resume ran, so no new "
                    "confirmMilestone transaction was broadcast. 'After release' columns are live "
                    "on-chain reads; 'Before release' columns are reconstructed by subtracting the "
                    "exact milestone-1 RevenueShare split credits."
                ),
            )
        else:
            print("\n[4/4] Releasing milestone 1 (DealEscrow.confirmMilestone index 0)...")
            rel_hash = client.release_milestone(self.deal_id_bytes, 0)
            self._track(6, "DealEscrow.confirmMilestone", rel_hash, simulated=False)
            self._record_checkpoint_step("confirmMilestone", rel_hash, payer_address=payer_address)
            self.release_perf = time.perf_counter()

            partner_after = client.get_balances(partner_address, self.deal_id_bytes)
            company_after = client.get_balances(company_address, self.deal_id_bytes)
            escrow_usdc_after = client.get_usdc_balance(client.deal_escrow_address)
            deal_after = client.get_deal(self.deal_id_bytes)
            payer_usdc_final = client.get_usdc_balance(payer_address)
            self._render_payout_tables(
                payer_address=payer_address,
                payer_usdc_initial=payer_usdc_after_fund,
                payer_usdc_final=payer_usdc_final,
                partner_before=partner_before,
                partner_after=partner_after,
                company_before=company_before,
                company_after=company_after,
                escrow_usdc_before=escrow_usdc_before,
                escrow_usdc_after=escrow_usdc_after,
                deal_after=deal_after,
            )

        self.deal_escrow_address = client.deal_escrow_address
        self.decision_log_address = client.decision_log_address
        print(f"DealEscrow Etherscan: {chain_client.explorer_address_url(client.deal_escrow_address)}")

    # -- Section 7 ------------------------------------------------------------

    def print_tracked_txs(self) -> None:
        print(_grid_table(
            ["Step", "Transaction", "Mode", "Tx hash", "Etherscan link"],
            [
                [
                    t.step,
                    t.label,
                    (
                        "simulated (dry-run)"
                        if t.simulated
                        else ("on-chain (prior run)" if t.origin == "prior run" else "on-chain")
                    ),
                    t.tx_hash,
                    chain_client.explorer_tx_url(t.tx_hash),
                ]
                for t in self.txs
            ],
        ))

    def print_tx_links_footer(self) -> None:
        """Error-path helper listing transactions already tracked (safe strings only)."""
        if not self.txs:
            return
        print("\nTransactions tracked before stopping (check status on Etherscan):", file=sys.stderr)
        for t in self.txs:
            tag = " [SIMULATED - NOT BROADCAST]" if t.simulated else ""
            print(
                _redact(
                    f"  [step {t.step}] {t.label}{tag}: {t.tx_hash} -> {chain_client.explorer_tx_url(t.tx_hash)}"
                ),
                file=sys.stderr,
            )

    def step7_summary(self) -> None:
        end_perf = time.perf_counter()
        total_seconds = (self.release_perf or end_perf) - self.start_perf
        run_wall_seconds = end_perf - self.start_perf
        anchor_to_release = (
            (self.release_perf - self.anchor_perf)
            if (self.release_perf is not None and self.anchor_perf is not None)
            else None
        )

        partners = load_partners(self.config.data_dir)
        partner_row = partners[partners["partner_id"] == self.partner_id]
        avg_cycle_days: float | None = None
        if not partner_row.empty:
            raw_cycle = partner_row.iloc[0].get("avg_deal_cycle_days")
            try:
                avg_cycle_days = float(raw_cycle)
            except (TypeError, ValueError):
                avg_cycle_days = None

        print("Every transaction from this run:")
        if self._is_resume():
            print(
                "(resume mode: includes prior-attempt transactions from the checkpoint, "
                "marked on-chain (prior run), plus any new transactions sent by this resume.)"
            )
        if not self.txs:
            print("  (no transactions recorded)")
        else:
            self.print_tracked_txs()
        if self.config.dry_run:
            print(
                "\nAll rows above are SIMULATED dry-run entries: hashes were generated locally "
                "and no transaction was broadcast, so the Etherscan tx URLs above do not resolve to "
                "real transactions on Sepolia. Live runs show real broadcast transaction hashes."
            )
        elif any(t.origin == "prior run" for t in self.txs):
            print(
                "\nAll rows above are real on-chain transactions confirmed on Sepolia: rows marked "
                "on-chain (prior run) were broadcast and confirmed in an earlier attempt and skipped "
                "by this resume (not re-broadcast); other rows were sent by this run."
            )
        else:
            print(
                "\nAll 'on-chain' rows above were broadcast to Sepolia and confirmed with "
                "receipt status == 1."
            )

        deployments = self._load_deployments_addresses()
        dl_addr = self.decision_log_address or deployments.get("DecisionLog")
        de_addr = self.deal_escrow_address or deployments.get("DealEscrow")
        contract_links = []
        if dl_addr:
            contract_links.append(
                ("DecisionLog contract Etherscan", chain_client.explorer_address_url(str(dl_addr)))
            )
        if de_addr:
            contract_links.append(
                ("DealEscrow contract Etherscan", chain_client.explorer_address_url(str(de_addr)))
            )
        if contract_links:
            for label, url in contract_links:
                print(f"{label}: {url}")

        p = self.payouts
        baseline_str = (
            f"~{avg_cycle_days:.0f} days (synthetic partners.csv avg_deal_cycle_days; sales win-cycle field, not an approval-cycle metric; for context only)"
            if avg_cycle_days is not None
            else "n/a (synthetic partners.csv avg_deal_cycle_days unavailable; sales win-cycle field, not an approval-cycle metric)"
        )
        verify_word = "PASS" if self.verification.get("ok") else "FAIL"

        outcome_rows = [
            ("Demo wall-clock (scripted, pre-staged data)", f"{total_seconds:.2f}s. Not a measure of real approval or delivery speed."),
            ("What is automated", "policy evaluation, hash anchoring, approval gating, escrow release, split accounting"),
            ("Historical baseline (synthetic, for context only)", baseline_str),
            ("Audit evidence - verification result", f"{verify_word} ({self.verification.get('chain_source', '')})"),
            ("Audit evidence - record URI", self.uri),
            ("Audit evidence - pinned record source", str(self.verification.get("source", "n/a"))),
            ("Audit evidence - recordHash (keccak256)", self.record_hash_keccak),
            ("Audit evidence - bytes32 dealId", self.deal_id_hex),
            ("Audit evidence - policy version", str(self.policy_decision.policy_version)),
            ("Partner payout certainty - fixed share", f"{p.partner_share_pct:g}% ({p.partner_bps} bps partner / {p.company_bps} bps company)"),
            ("Partner payout certainty - milestone 1 released", f"{format_usdc(p.milestone1_amount)} mUSDC"),
            ("Partner payout certainty - partner credited", f"{format_usdc(p.partner_delta_units)} mUSDC in RevenueShare"),
            ("Partner payout certainty - company credited", f"{format_usdc(p.company_delta_units)} mUSDC in RevenueShare"),
        ]
        print("\nBusiness outcome summary:")
        print(_kv_table(outcome_rows))

        print("\nBusiness outcome narrative:")
        print(
            f"- Demo wall-clock: selecting, structuring, policy-checking, anchoring, verifying and "
            f"releasing milestone 1 for deal {self.account_id}/{self.partner_id} completed in "
            f"{total_seconds:.2f} seconds of scripted demo wall-clock time on pre-staged data. "
            "This is not a measure of real approval or delivery speed."
        )
        print(
            f"- What is automated: policy evaluation, hash anchoring, approval gating, escrow release, "
            f"and split accounting. Historical baseline (synthetic, for context only): {baseline_str}."
        )
        print(
            f"- Audit evidence: every material term and policy check is committed under canonical "
            f"hash {self.record_hash_keccak}, anchored under dealId {self.deal_id_hex}, and pinned "
            f"at {self.uri}. Independent verification result: {verify_word} "
            f"(hash recomputed from resolved record via {self.verification.get('source', 'local store')})."
        )
        print(
            f"- Partner payout certainty: the partner share of {p.partner_share_pct:g}% "
            f"({p.partner_bps} bps) was fixed on-chain in RevenueShare at createDeal time. Releasing "
            f"milestone 1 atomically credited the partner {format_usdc(p.partner_delta_units)} mUSDC "
            f"and the company {format_usdc(p.company_delta_units)} mUSDC in RevenueShare with zero "
            "manual payment-run risk."
        )
        if self.config.dry_run:
            print(
                "\nDry-run complete: no funds moved and no chain state changed. Remove --dry-run "
                "to execute this flow with real Sepolia transactions."
            )
        else:
            print(
                "\nLive run complete on Sepolia. Beneficiaries can claim their pull-payment "
                "credits by calling RevenueShare.withdraw() from their own wallets."
            )
            print(
                f"Re-verify this decision any time with: "
                f"python scripts/verify_decision.py \"{self.deal_id_label}\""
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the full 7-section DealChain story for one deal: scoring -> structuring -> "
            "policy -> DecisionLog anchor (IPFS/local URI) -> verify -> escrow milestone 1 release."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Execute the whole story without sending any transactions and without RPC/Pinata "
            "network calls (uses local store URI and simulated on-chain/escrow state)."
        ),
    )
    parser.add_argument(
        "--pause",
        action="store_true",
        help="Wait for Enter between sections (for live presenting).",
    )
    parser.add_argument(
        "--auto-only",
        action="store_true",
        help=(
            "Pick the highest-scored pair whose policy result is auto_approved (no "
            "recordApproval needed; useful if agent signer lacks APPROVER_ROLE)."
        ),
    )
    parser.add_argument(
        "--partner-address",
        default=None,
        help="Partner beneficiary address (default: deterministic address from partner_id).",
    )
    parser.add_argument(
        "--company-address",
        default=None,
        help="Company treasury address (default: COMPANY_TREASURY_ADDRESS or deterministic).",
    )
    parser.add_argument(
        "--payer-address",
        default=None,
        help="Escrow payer address (default: AGENT_PRIVATE_KEY wallet; simulated wallet in --dry-run).",
    )
    parser.add_argument(
        "--skip-mint",
        action="store_true",
        help="In live mode, do not mint MockUSDC if payer balance is below totalAmount.",
    )
    parser.add_argument(
        "--approver-role",
        default=None,
        choices=["compliance", "regional_head", "vp"],
        help=(
            "Approver role passed as uint8 approverRole to recordApproval when policy is "
            "needs_approval (default: policy required_approver). In live mode must be >= "
            "required approver and <= configured approver wallet rank (APPROVER_ROLE_RANK or "
            "approver_ranks.json from grant-approver-role.ts)."
        ),
    )
    parser.add_argument(
        "--approver-label",
        default=None,
        help="Approver identity recorded in approval metadata (default: demo-<role>-approver).",
    )
    parser.add_argument(
        "--resume",
        default=None,
        metavar="DEAL_ID_OR_BYTES32",
        help=(
            "Live mode only: resume an interrupted run from data/checkpoints/<bytes32>.json "
            "(pass either the deal_id string label or the 0x bytes32 dealId). Reads real "
            "on-chain DecisionLog and DealEscrow state as the source of truth, skips steps "
            "already done on-chain, and aborts before sending transactions if checkpoint "
            "and chain disagree. Cannot be combined with --dry-run."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.dry_run:
        load_dotenv(chain_client.DEFAULT_ENV_PATH, override=False)

    config = DemoConfig(
        dry_run=bool(args.dry_run),
        pause=bool(args.pause),
        auto_only=bool(args.auto_only),
        skip_mint=bool(args.skip_mint),
        partner_address=args.partner_address,
        company_address=args.company_address,
        payer_address=args.payer_address,
        approver_role=args.approver_role,
        approver_label=args.approver_label,
        resume=(str(args.resume).strip() if args.resume else None),
    )
    runner = FullDemoRunner(config)
    try:
        return runner.run()
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary redacts all secret material
        print(f"Error: {_redact(str(exc))}", file=sys.stderr)
        runner.print_tx_links_footer()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
