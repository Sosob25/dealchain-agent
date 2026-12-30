"""Run the full DealEscrow flow on Sepolia for the latest recorded decision.

Steps:
  1. Resolve the latest decision (``data/decisions`` newest JSON via ``--latest``
     default, or ``--deal-id <string|0xbytes32>``) and read its on-chain record.
  2. Verify ``DecisionLog.isApproved(dealId)`` and preflight the required roles.
  3. Mint MockUSDC to the payer if its balance is below ``DealIntent.value_usd``
     (public faucet, ``--skip-mint`` to disable), create the escrow using the
     milestones and partner share from ``DealIntent``, approve + fund it, and
     release milestone 1 (on-chain index 0).
  4. Show partner and company balances before and after milestone release and
     print a Sepolia Etherscan link for every transaction.

Roles required for the agent wallet (``AGENT_PRIVATE_KEY``):
  - ``DEAL_MANAGER_ROLE`` on ``DealEscrow`` -> ``createDeal``
  - ``CONFIRMER_ROLE`` on ``DealEscrow`` -> ``confirmMilestone`` (release)
  Grant them (using the deployer admin wallet ``SEPOLIA_PRIVATE_KEY``) with:
      cd chain
      npx hardhat run scripts/grant-escrow-roles.ts --network sepolia
  ``fund`` needs no role but its signer must be ``deal.payer`` (default: agent
  wallet). ``MockUSDC.mint`` is public; ``approve`` is standard ERC-20.

Never logs or prints ``AGENT_PRIVATE_KEY``, ``PAYER_PRIVATE_KEY`` or ``PINATA_JWT``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import ValidationError
from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import chain_client, storage
from agent.chain_client import (
    ChainClientConfigError,
    ChainTransactionError,
    EscrowClient,
    format_usdc,
    intent_to_escrow_terms,
    to_bytes32,
)
from agent.models import DealIntent
from agent.storage import FetchError
from scripts.verify_decision import (
    _resolve_latest_lookup,
    find_latest_local_file,
    resolve_record,
)

DEFAULT_AGENT_ADDRESS = "0x54c7e764549003fa1181bde620aede3aa0b367e9"


def deterministic_address(label: str) -> str:
    """Deterministic non-zero address from a label (no private key held)."""
    digest = Web3.keccak(text=label)
    addr_int = int.from_bytes(digest[:20], "big") or 1
    return Web3.to_checksum_address(addr_int.to_bytes(20, "big"))


def _redact(text: str) -> str:
    """Strip known secret env values from any message before printing."""
    redacted = str(text)
    for env_name in ("AGENT_PRIVATE_KEY", "PAYER_PRIVATE_KEY", "PINATA_JWT"):
        secret = os.getenv(env_name, "")
        if secret and len(secret) >= 8:
            redacted = redacted.replace(secret, "<redacted>")
            stripped = secret[2:] if secret.startswith(("0x", "0X")) else secret
            redacted = redacted.replace(stripped, "<redacted>")
    return redacted


def _render_table(headers: list[str], rows: list[list[str]]) -> str:
    all_rows = [headers] + rows
    widths = [max(len(r[i]) for r in all_rows) for i in range(len(headers))]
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


def _signed_usdc(delta_units: int) -> str:
    sign = "+" if delta_units >= 0 else "-"
    return f"{sign}{format_usdc(abs(delta_units))}"


def _units_to_human_usdc(units: int) -> Decimal:
    return Decimal(int(units)) / Decimal(10 ** chain_client.USDC_DECIMALS)


def _resolve_latest_target() -> tuple[str, Path | None]:
    """Return ``(lookup_deal_id, latest_local_path_or_None)`` for latest mode."""
    latest_path = find_latest_local_file()
    if latest_path is None:
        raise ValueError(
            f"No JSON decision files found in {storage.local_store_dir()}. "
            "Record one first with `python scripts/record_sample_decision.py` "
            "or pass --deal-id <deal_id>."
        )
    lookup_deal_id, _local_uri, _note = _resolve_latest_lookup(latest_path)
    return lookup_deal_id, latest_path


def _resolve_record_for_decision(
    decision: dict[str, Any], latest_path: Path | None
) -> tuple[dict[str, Any], str]:
    uri = str(decision.get("uri") or "").strip()
    record_hash = str(decision.get("recordHash") or "").strip()
    if uri.startswith("ipfs://"):
        try:
            record, source = resolve_record(uri, record_hash)
            return record, source
        except (FetchError, ValueError) as exc:
            if latest_path is None or not latest_path.is_file():
                raise ValueError(f"Could not fetch decision record JSON from {uri}: {exc}") from exc
    if latest_path is not None and latest_path.is_file():
        data = json.loads(latest_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data, f"local latest file ({latest_path.name})"
    raise ValueError("No JSON record available to extract deal_intent from.")


def _print_tx_links(tx_records: list[tuple[str, str]]) -> None:
    print("\nTransactions (Sepolia Etherscan):")
    if not tx_records:
        print("  (none sent)")
        return
    for label, tx_hash in tx_records:
        print(f"  {label}: {tx_hash}  ->  {chain_client.explorer_tx_url(tx_hash)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Demo DealEscrow create -> fund -> release milestone 1 on Sepolia."
    )
    parser.add_argument(
        "--deal-id",
        default=None,
        help="Original deal_id string or 0x bytes32 dealId (default: latest local decision).",
    )
    parser.add_argument(
        "--latest",
        action="store_true",
        help="Use the most recent decision in data/decisions (default when --deal-id omitted).",
    )
    parser.add_argument(
        "--partner-address",
        default=None,
        help="Partner beneficiary address (default: deterministic address from partner_id).",
    )
    parser.add_argument(
        "--company-address",
        default=None,
        help="Company treasury address (default: COMPANY_TREASURY_ADDRESS env or deterministic).",
    )
    parser.add_argument(
        "--payer-address",
        default=None,
        help="Escrow payer address (default: agent wallet AGENT_PRIVATE_KEY address).",
    )
    parser.add_argument(
        "--milestone-index",
        type=int,
        default=0,
        help="0-based milestone index to release (default: 0, i.e. milestone 1).",
    )
    parser.add_argument(
        "--skip-mint",
        action="store_true",
        help="Do not mint MockUSDC to payer if payer balance is below totalAmount.",
    )
    args = parser.parse_args(argv)

    if args.deal_id and args.latest:
        print("Error: pass either --deal-id or --latest, not both.", file=sys.stderr)
        return 1
    if args.milestone_index < 0:
        print("Error: --milestone-index must be >= 0.", file=sys.stderr)
        return 1

    load_dotenv(chain_client.DEFAULT_ENV_PATH, override=False)

    tx_records: list[tuple[str, str]] = []

    def track(label: str, tx_hash: str) -> str:
        tx_records.append((label, tx_hash))
        return tx_hash

    try:
        client = EscrowClient()
        signer_address = client.signer_address
        assert signer_address is not None  # EscrowClient() defaults require_signer=True

        payer_address = args.payer_address or signer_address
        payer_key: str | None = None
        if Web3.to_checksum_address(payer_address) != Web3.to_checksum_address(signer_address):
            payer_key = os.getenv("PAYER_PRIVATE_KEY", "").strip() or None
            if not payer_key:
                raise ChainClientConfigError(
                    "payer_address differs from the agent wallet; set PAYER_PRIVATE_KEY in .env "
                    "so MockUSDC.approve and DealEscrow.fund can be signed by the payer."
                )

        if args.deal_id:
            lookup_deal_id = args.deal_id
            latest_path = None
            mode_label = f"--deal-id {args.deal_id}"
        else:
            lookup_deal_id, latest_path = _resolve_latest_target()
            mode_label = "--latest"

        print("DealChain DealEscrow Demo (Sepolia, synthetic testnet funds only)")
        print(f"Decision selector: {mode_label}")

        decision = chain_client.get_decision(lookup_deal_id)
        if not decision:
            raise ValueError(
                f"No decision found on DecisionLog for deal_id {lookup_deal_id!r}. "
                "Anchor it first (e.g. scripts/record_sample_decision.py)."
            )

        deal_id_hex = Web3.to_hex(to_bytes32(decision.get("dealId") or lookup_deal_id))
        deal_id_bytes = to_bytes32(deal_id_hex)
        status_label = decision.get("status_label", decision.get("status"))

        record, record_source = _resolve_record_for_decision(decision, latest_path)
        intent_raw = record.get("deal_intent") or record.get("intent")
        if not isinstance(intent_raw, dict):
            raise ValueError("Decision JSON does not contain a 'deal_intent' object.")
        intent = DealIntent.model_validate(intent_raw)

        partner_address = Web3.to_checksum_address(
            args.partner_address
            or deterministic_address(f"dealchain:partner:{intent.partner_id}")
        )
        company_address = Web3.to_checksum_address(
            args.company_address
            or os.getenv("COMPANY_TREASURY_ADDRESS", "").strip()
            or deterministic_address("dealchain:company:treasury")
        )

        terms = intent_to_escrow_terms(intent, partner_address, company_address)

        info_rows = [
            ["Decision status on-chain", str(status_label)],
            ["bytes32 dealId", deal_id_hex],
            ["Record URI", str(decision.get("uri", ""))],
            ["Record source", record_source],
            ["DealIntent value_usd", f"{intent.value_usd:,.2f} USD"],
            ["Escrow totalAmount", f"{format_usdc(terms['total_amount'])} mUSDC"],
            [
                "Milestone bps",
                "[" + ", ".join(str(b) for b in terms["milestone_bps"]) + "]",
            ],
            [
                "Split bps [partner, company]",
                "[" + ", ".join(str(b) for b in terms["split_bps"]) + "]",
            ],
            ["Payer", payer_address],
            ["Partner beneficiary", partner_address],
            ["Company beneficiary", company_address],
            ["Agent signer", signer_address],
        ]
        print(_render_table(["Field", "Value"], info_rows))

        # Gate 1: DealEscrow.createDeal requires DecisionLog.isApproved(dealId).
        is_approved = client.is_decision_approved(deal_id_bytes)
        if not is_approved:
            print(
                _render_table(
                    ["Preflight check", "Result"],
                    [
                        ["DecisionLog.isApproved(dealId)", "False"],
                        [
                            "Reason",
                            "DealEscrow.createDeal requires status AutoApproved or Approved "
                            f"(current: {status_label}). Approve on DecisionLog with an "
                            "APPROVER_ROLE signer or anchor an AutoApproved sample.",
                        ],
                    ],
                )
            )
            return 1

        # Gate 2: role checks before sending any transactions.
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
        if not all(roles.values()):
            print(_render_table(["Role check", "Status"], role_rows))
            agent_arg = (
                ""
                if signer_address.lower() == DEFAULT_AGENT_ADDRESS.lower()
                else f" -- --agent {signer_address}"
            )
            print(
                "\nMissing required role(s). Ask the DEFAULT_ADMIN_ROLE holder (deployer, "
                "SEPOLIA_PRIVATE_KEY) to run from chain/:\n"
                f"  npx hardhat run scripts/grant-escrow-roles.ts --network sepolia{agent_arg}\n"
                "(Script: chain/scripts/grant-escrow-roles.ts — idempotent, grants "
                "DEAL_MANAGER_ROLE and CONFIRMER_ROLE on DealEscrow to the agent wallet "
                "and verifies ESCROW_ROLE on RevenueShare for DealEscrow.)",
                file=sys.stderr,
            )
            return 1

        print("Preflight role checks: all required roles present.")

        # Step 1: Ensure payer has enough MockUSDC (public faucet mint).
        payer_usdc_initial = client.get_usdc_balance(payer_address)
        payer_usdc_balance = payer_usdc_initial
        if payer_usdc_balance < terms["total_amount"]:
            if args.skip_mint:
                raise ValueError(
                    f"Payer MockUSDC balance {format_usdc(payer_usdc_balance)} is below "
                    f"required {format_usdc(terms['total_amount'])} and --skip-mint was set."
                )
            shortfall = terms["total_amount"] - payer_usdc_balance
            print(f"\n[1/4] Minting {format_usdc(shortfall)} MockUSDC to payer (public faucet)...")
            track(
                "MockUSDC.mint",
                client.mint_usdc(payer_address, _units_to_human_usdc(shortfall)),
            )
        else:
            print("\n[1/4] Payer already holds enough MockUSDC; skipping mint.")

        # Step 2: Create escrow from DealIntent milestones & partner share.
        print("\n[2/4] Creating escrow (DealEscrow.createDeal)...")
        track(
            "DealEscrow.createDeal",
            client.create_escrow(
                deal_id_bytes,
                intent,
                payer=payer_address,
                partner_address=partner_address,
                company_address=company_address,
            ),
        )

        # Step 3: Approve MockUSDC (if needed) and fund from payer.
        print("\n[3/4] Approving and funding escrow from payer...")
        allowance = client.get_usdc_allowance(payer_address)
        owner_key_arg = payer_key  # None when payer == agent signer
        if allowance < terms["total_amount"]:
            track(
                "MockUSDC.approve",
                client.approve_escrow(
                    _units_to_human_usdc(terms["total_amount"]),
                    owner_key=owner_key_arg,
                ),
            )
        else:
            print(f"Existing MockUSDC allowance ({format_usdc(allowance)}) sufficient; skipping approve.")

        track("DealEscrow.fund", client.fund_escrow(deal_id_bytes, payer_key=owner_key_arg))

        deal_after_fund = client.get_deal(deal_id_bytes)
        if deal_after_fund:
            print(
                f"Escrow funded: fundedAmount={format_usdc(deal_after_fund['fundedAmount'])} mUSDC, "
                f"funded={deal_after_fund['funded']}"
            )

        # Balances immediately before milestone 1 release.
        partner_before = client.get_balances(partner_address, deal_id_bytes)
        company_before = client.get_balances(company_address, deal_id_bytes)
        escrow_usdc_before = client.get_usdc_balance(client.deal_escrow_address)

        # Step 4: Release milestone 1 (index 0 by default).
        human_ms_number = args.milestone_index + 1
        print(
            f"\n[4/4] Releasing milestone {human_ms_number} "
            f"(on-chain index {args.milestone_index})..."
        )
        track(
            "DealEscrow.confirmMilestone",
            client.release_milestone(deal_id_bytes, args.milestone_index),
        )

        partner_after = client.get_balances(partner_address, deal_id_bytes)
        company_after = client.get_balances(company_address, deal_id_bytes)
        escrow_usdc_after = client.get_usdc_balance(client.deal_escrow_address)
        deal_after = client.get_deal(deal_id_bytes)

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
        print("\nBalances before and after milestone release (values in mUSDC):")
        print(_render_table(["Balance", "Before", "After", "Change"], balance_rows))

        payer_usdc_final = client.get_usdc_balance(payer_address)
        escrow_rows = [
            [
                "Payer MockUSDC wallet (pre-mint -> final)",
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
        print(_render_table(["Escrow holding", "Before", "After", "Change"], escrow_rows))

        if deal_after:
            print(
                f"Deal state after release: releasedCount={deal_after['releasedCount']}, "
                f"releasedTotal={format_usdc(deal_after['releasedTotal'])} mUSDC, "
                f"released={deal_after['released']}"
            )

        print(
            "\nNote: DealEscrow deposits released funds into RevenueShare pull-payment credits. "
            "Partner/company withdrawable balances rise immediately on release; their ERC-20 wallet "
            "balances rise only when each beneficiary calls RevenueShare.withdraw() with its own key."
        )
        print(f"DealEscrow Etherscan: {chain_client.explorer_address_url(client.deal_escrow_address)}")
        _print_tx_links(tx_records)
        return 0

    except (ChainClientConfigError, ChainTransactionError, FetchError, ValueError, ValidationError) as exc:
        print(f"Error: {_redact(str(exc))}", file=sys.stderr)
        _print_tx_links(tx_records)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
