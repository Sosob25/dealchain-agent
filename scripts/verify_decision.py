"""Verify a decision anchored on DecisionLog against its pinned JSON record.

Usage (from the project root, with the project venv python):
    python scripts/verify_decision.py <deal_id>
    python scripts/verify_decision.py <deal_id> --tamper
    python scripts/verify_decision.py --latest

``<deal_id>`` may be either the original string deal_id label (hashed with
keccak256 via ``to_bytes32``, exactly as on record) or the 0x-prefixed bytes32
value itself; the table prints which form was used. ``--latest`` verifies the
most recently modified ``*.json`` file in ``data/decisions/`` (or
``DECISIONS_STORE_DIR``).

Reads the decision on-chain via ``agent.chain_client.get_decision`` (read-only;
only ``SEPOLIA_RPC_URL`` in ``.env`` is needed), then resolves the pinned JSON
in order:
  1. Local cache in ``data/decisions/`` by CID (from ``uri``) or ``recordHash``
     (``DECISIONS_STORE_DIR`` override supported), or ``ipfs://local/<hash>``.
  2. IPFS gateways in order: ``PINATA_GATEWAY`` (if set), then
     ``https://gateway.pinata.cloud``, ``https://ipfs.io``, ``https://dweb.link``.
TLS verification is always enabled on gateway GETs.
It recomputes ``keccak256(canonical_json(record))`` — the exact hash committed
as ``recordHash`` by ``agent.chain_client`` — and prints a PASS or FAIL table
(including a ``source`` row showing where the record came from) plus the Sepolia
Etherscan link for the DecisionLog contract. Exits 0 on PASS, 1 on FAIL.
Never logs ``AGENT_PRIVATE_KEY`` or ``PINATA_JWT``.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import chain_client, storage
from agent.chain_client import ChainClientConfigError, ChainTransactionError
from agent.storage import FetchError
from agent.verification import evaluate_record_verification


def _to_hex_0x(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return Web3.to_hex(bytes(value))
    text = str(value).strip()
    if not text:
        return ""
    return text if text.startswith("0x") else f"0x{text}"


def recompute_record_hash(record: Mapping[str, Any]) -> str:
    """Recompute on-chain ``recordHash``: keccak256 of canonical JSON."""
    return Web3.to_hex(chain_client.keccak_decision_hash(dict(record)))


def _apply_tamper(record: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    """Return an in-memory copy with one field modified, and that field's name."""
    mutated = copy.deepcopy(dict(record))
    if isinstance(mutated.get("policy_version"), str) and mutated["policy_version"]:
        mutated["policy_version"] = f"{mutated['policy_version']}-tampered"
        return mutated, "policy_version"
    if isinstance(mutated.get("timestamp"), str) and mutated["timestamp"]:
        mutated["timestamp"] = f"{mutated['timestamp']}-tampered"
        return mutated, "timestamp"
    field = sorted(mutated.keys())[0] if mutated else "tampered"
    original = mutated.get(field)
    mutated[field] = f"{original}-tampered"
    return mutated, field


def _format_status(decision: Mapping[str, Any]) -> str:
    status = decision.get("status")
    label = decision.get("status_label")
    if label is None and isinstance(status, int) and 0 <= status < len(chain_client.STATUS_NAMES):
        label = chain_client.STATUS_NAMES[status]
    if label is not None and isinstance(status, int):
        return f"{label} ({status})"
    if label is not None:
        return str(label)
    return str(status) if status is not None else "n/a"


def _format_recorded_at(value: Any) -> str:
    try:
        ts = int(value or 0)
    except (TypeError, ValueError):
        return str(value) if value is not None else "n/a"
    if ts <= 0:
        return str(ts)
    try:
        iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return str(ts)
    return f"{ts} ({iso})"


def render_table(rows: list[tuple[str, str]]) -> str:
    """Render a plain-ASCII two-column table (safe on all console encodings)."""
    w0 = max([len("Field")] + [len(k) for k, _ in rows])
    w1 = max([len("Value")] + [len(v) for _, v in rows])
    border = f"+{'-' * (w0 + 2)}+{'-' * (w1 + 2)}+"
    lines = [
        border,
        f"| {'Field'.ljust(w0)} | {'Value'.ljust(w1)} |",
        border,
    ]
    for key, value in rows:
        lines.append(f"| {key.ljust(w0)} | {value.ljust(w1)} |")
    lines.append(border)
    return "\n".join(lines)


def _print_contract_link(decision: Mapping[str, Any] | None = None) -> None:
    contract_addr = (
        (decision.get("contractAddress") or decision.get("contract_address"))
        if decision
        else None
    ) or chain_client.load_decision_log_address()
    if contract_addr:
        link = chain_client.explorer_address_url(str(contract_addr))
    else:
        link = "unavailable (DecisionLog address not found in deployments file)"
    print(f"Etherscan (DecisionLog contract): {link}")


def describe_deal_id_form(raw: str) -> tuple[str, str]:
    """Return (input form label, resolved 0x-prefixed bytes32 dealId).

    Mirrors ``chain_client.to_bytes32`` exactly: a 64-hex bytes32 value is used
    as-is, while any original string deal_id label is hashed with keccak256.
    """
    text = str(raw).strip()
    hex_part = text[2:] if text.lower().startswith("0x") else text
    is_hex_b32 = len(hex_part) == 64 and all(
        c in "0123456789abcdefABCDEF" for c in hex_part
    )
    b32_hex = Web3.to_hex(chain_client.to_bytes32(text))
    if is_hex_b32 and text.lower().startswith("0x"):
        return "0x bytes32 value", b32_hex
    if is_hex_b32:
        return "bytes32 hex value (no 0x prefix)", b32_hex
    return "original deal_id string", b32_hex


def resolve_record(uri: str, record_hash: str) -> tuple[dict[str, Any], str]:
    """Resolve pinned JSON from local cache first, then IPFS gateways.

    Returns ``(record, source)`` where ``source`` is ``"local cache"`` or the
    gateway base URL that supplied the record. Raises ``FetchError`` if none
    could supply it. ``storage.fetch_json`` performs the ordered gateway loop
    with TLS verification enabled (``verify=True``) and no JWT headers.
    """
    if not isinstance(uri, str) or not uri.startswith("ipfs://"):
        raise FetchError(f"Unsupported URI (expected ipfs://...): {uri!r}")

    # Local-store URIs (ipfs://local/<hash>) are served straight from local storage.
    if uri.startswith("ipfs://local/"):
        storage.LAST_FETCH_SOURCE = None
        record = storage.fetch_json(uri)
        source = storage.LAST_FETCH_SOURCE or storage.LOCAL_CACHE_SOURCE
        return record, source

    # 1. Local cache lookup by CID (from uri) or recordHash (on-chain).
    cached = storage.read_local_cache(uri=uri, record_hash=record_hash)
    if cached is not None:
        return cached, storage.LOCAL_CACHE_SOURCE

    # 2. Gateways via storage.fetch_json (PINATA_GATEWAY, then the 3 defaults).
    storage.LAST_FETCH_SOURCE = None
    record = storage.fetch_json(uri)
    source = storage.LAST_FETCH_SOURCE or "ipfs gateway"
    return record, source


def find_latest_local_file(store_dir: Path | None = None) -> Path | None:
    """Most recently modified ``*.json`` file in the local decision store."""
    directory = Path(store_dir) if store_dir is not None else storage.local_store_dir()
    try:
        files = [p for p in directory.glob("*.json") if p.is_file()]
        if not files:
            return None
        return max(files, key=lambda p: (p.stat().st_mtime_ns, p.name))
    except OSError:
        return None


def _resolve_latest_lookup(latest_path: Path) -> tuple[str, str, str]:
    """For a local store file, return (chain lookup arg, local uri, lookup source note)."""
    data = json.loads(latest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("file does not contain a JSON object")

    local_uri = f"ipfs://local/{latest_path.stem}"
    chain_block = data.get("chain") if isinstance(data.get("chain"), dict) else {}
    embedded = chain_block.get("deal_id") or data.get("deal_id")
    if embedded:
        return str(embedded), local_uri, "embedded deal_id in latest file"

    # Fallback matching DecisionLogClient.record_decision's default dealId when
    # no explicit deal_id was passed: keccak(b"dealchain:dealId:" + recordHash).
    default_hex = Web3.to_hex(
        Web3.keccak(b"dealchain:dealId:" + chain_client.keccak_decision_hash(data))
    )
    return default_hex, local_uri, "derived default dealId for latest file"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify an on-chain DecisionLog record against its pinned JSON."
    )
    parser.add_argument(
        "deal_id",
        nargs="?",
        default=None,
        help="Original deal_id string label or 0x-prefixed bytes32 value (omit with --latest).",
    )
    parser.add_argument(
        "--latest",
        action="store_true",
        help="Verify the most recent JSON file in data/decisions (or DECISIONS_STORE_DIR).",
    )
    parser.add_argument(
        "--tamper",
        action="store_true",
        help="Modify one field in the fetched JSON in memory to demonstrate FAIL.",
    )
    args = parser.parse_args(argv)

    if args.latest and args.deal_id:
        print("Error: pass either <deal_id> or --latest, not both.", file=sys.stderr)
        print(render_table([("input error", "both deal_id and --latest given"), ("RESULT", "FAIL")]))
        _print_contract_link()
        return 1
    if not args.latest and not args.deal_id:
        print("Error: <deal_id> is required unless --latest is used.", file=sys.stderr)
        print(render_table([("input error", "missing deal_id"), ("RESULT", "FAIL")]))
        _print_contract_link()
        return 1

    print("DealChain DecisionLog Verification")

    latest_row: tuple[str, str] | None = None
    extra_origin_row: tuple[str, str] | None = None

    if args.latest:
        latest_path = find_latest_local_file()
        if latest_path is None:
            store_dir = storage.local_store_dir()
            print(
                render_table(
                    [
                        ("mode", "--latest"),
                        ("store dir", str(store_dir)),
                        ("reason", "no JSON decision files found in local store"),
                        ("RESULT", "FAIL"),
                    ]
                )
            )
            _print_contract_link()
            return 1

        latest_row = ("latest file", str(latest_path))
        try:
            lookup_deal_id, local_uri, source_note = _resolve_latest_lookup(latest_path)
            form_label, resolved_b32 = describe_deal_id_form(lookup_deal_id)
        except (OSError, ValueError, ChainClientConfigError) as exc:
            print(
                render_table(
                    [
                        ("deal_id", str(latest_path)),
                        latest_row,
                        ("reason", f"could not read latest local file: {exc}"),
                        ("RESULT", "FAIL"),
                    ]
                )
            )
            _print_contract_link()
            return 1
        extra_origin_row = ("latest lookup source", source_note)
        display_deal_id = lookup_deal_id
        fetch_uri_override: str | None = local_uri
    else:
        display_deal_id = args.deal_id
        try:
            form_label, resolved_b32 = describe_deal_id_form(args.deal_id)
        except ChainClientConfigError as exc:
            print(
                render_table(
                    [
                        ("deal_id", args.deal_id),
                        ("reason", str(exc)),
                        ("RESULT", "FAIL"),
                    ]
                )
            )
            _print_contract_link()
            return 1
        lookup_deal_id = args.deal_id
        fetch_uri_override = None

    id_rows = [("deal_id", display_deal_id), ("deal_id form used", form_label), ("bytes32 dealId", resolved_b32)]

    try:
        decision = chain_client.get_decision(lookup_deal_id)
    except (ChainClientConfigError, ChainTransactionError) as exc:
        print(
            render_table(
                id_rows
                + ([latest_row] if latest_row else [])
                + [
                    ("chain read error", str(exc)),
                    ("RESULT", "FAIL"),
                ]
            )
        )
        _print_contract_link()
        return 1

    if not decision:
        print(
            render_table(
                id_rows
                + ([latest_row] if latest_row else [])
                + [
                    ("found on-chain", "no"),
                    ("reason", "DecisionNotFound: no decision recorded for this dealId"),
                    ("RESULT", "FAIL"),
                ]
            )
        )
        _print_contract_link()
        return 1

    onchain_hash = _to_hex_0x(decision.get("recordHash"))
    chain_uri = str(decision.get("uri") or "")
    uri = fetch_uri_override if fetch_uri_override is not None else chain_uri
    base_rows = id_rows + ([latest_row] if latest_row else []) + ([extra_origin_row] if extra_origin_row else []) + [
        ("recordHash (on-chain)", onchain_hash or "n/a"),
        ("uri", uri or "n/a"),
        ("status", _format_status(decision)),
        ("recorder", str(decision.get("recorder") or "n/a")),
        ("recordedAt", _format_recorded_at(decision.get("recordedAt"))),
    ]

    try:
        fetched, source = resolve_record(uri, onchain_hash)
    except FetchError as exc:
        print(
            render_table(
                base_rows
                + [
                    ("source", "none (not found in local cache or gateways)"),
                    ("fetch error", str(exc)),
                    ("RESULT", "FAIL"),
                ]
            )
        )
        _print_contract_link(decision)
        return 1

    if args.tamper:
        record_to_hash, tamper_field = _apply_tamper(fetched)
        tamper_row = ("tamper mode", f"ON (modified '{tamper_field}' in memory)")
    else:
        record_to_hash = fetched
        tamper_row = ("tamper mode", "off")

    recomputed_hash = recompute_record_hash(record_to_hash)
    checks = evaluate_record_verification(record_to_hash, decision, onchain_hash, recomputed_hash)

    rows = base_rows + [
        ("source", source),
        ("recordHash (recomputed)", recomputed_hash),
        tamper_row,
        ("status consistent", "yes" if checks["status_consistent"] else "no"),
        ("policy_version match", "yes" if checks["policy_version_match"] else "no"),
        ("hash match", "yes" if checks["hash_match"] else "no"),
        ("RESULT", "PASS" if checks["ok"] else "FAIL"),
    ]
    print(render_table(rows))
    _print_contract_link(decision)
    return 0 if checks["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
