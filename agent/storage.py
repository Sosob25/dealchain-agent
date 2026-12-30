"""IPFS pinning for decision records via Pinata, with an offline local fallback.

Records are serialised with ``agent.audit.canonical_json`` — the exact byte
serialisation hashed by ``agent.chain_client.keccak_decision_hash`` for the
on-chain ``recordHash`` (key-sorted, compact separators, UTF-8).

- ``PINATA_JWT`` set (env or ``.env``): uploads to Pinata ``pinJSONToIPFS`` and
  returns ``ipfs://<CID>``.
- ``PINATA_JWT`` empty/unset: writes canonical JSON to a deterministic local
  content-addressed store (``data/decisions/<sha256>.json``) and returns
  ``ipfs://local/<hash>`` so tests and demos run offline.

The JWT is only ever sent in the HTTPS ``Authorization`` header; it is never
printed, logged, or included in raised error messages.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from agent.audit import canonical_json

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = ROOT / ".env"
LOCAL_STORE_DIR = ROOT / "data" / "decisions"

PINATA_PIN_JSON_URL = "https://api.pinata.cloud/pinning/pinJSONToIPFS"
DEFAULT_TIMEOUT_SECONDS = 30.0


class PinningError(RuntimeError):
    """Raised when pinning to Pinata fails (message never contains the JWT)."""


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "<redacted>") if secret else text


def pin_json(record: dict) -> str:
    """Pin ``record`` (canonical JSON) and return an ``ipfs://`` URI.

    Uses ``DECISIONS_STORE_DIR`` (or ``data/decisions/``) for the local fallback.
    Raises ``PinningError`` on Pinata HTTP/network/response failures.
    """
    if not isinstance(record, dict):
        raise PinningError(f"pin_json expects a dict, got {type(record).__name__}.")

    load_dotenv(DEFAULT_ENV_PATH, override=False)
    jwt = os.getenv("PINATA_JWT", "").strip()
    canonical = canonical_json(record)

    if not jwt:
        store_override = os.getenv("DECISIONS_STORE_DIR", "").strip()
        store_dir = Path(store_override) if store_override else Path(LOCAL_STORE_DIR)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        target = store_dir / f"{digest}.json"
        try:
            store_dir.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_text(encoding="utf-8") != canonical:
                target.write_text(canonical, encoding="utf-8")
        except OSError as exc:
            raise PinningError(
                f"Failed to write local decision store ({type(exc).__name__})."
            ) from exc
        return f"ipfs://local/{digest}"

    # Wrap in pinataContent so Pinata pins `record` itself (not our envelope),
    # while keeping `record` serialised with exact canonical_json formatting.
    body_bytes = canonical_json({"pinataContent": record}).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {jwt}",
        "Content-Type": "application/json; charset=utf-8",
    }

    try:
        response = requests.post(
            PINATA_PIN_JSON_URL,
            data=body_bytes,
            headers=headers,
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        safe_msg = _redact(str(exc), jwt)
        raise PinningError(
            f"Pinata request failed ({type(exc).__name__}): {safe_msg}"
        ) from None

    if not 200 <= response.status_code < 300:
        detail = _redact(getattr(response, "text", "") or "", jwt)[:500]
        raise PinningError(
            f"Pinata pinJSONToIPFS returned HTTP {response.status_code}: {detail}"
        )

    try:
        payload: dict[str, Any] = response.json()
    except ValueError:
        raise PinningError("Pinata pinJSONToIPFS returned non-JSON response.") from None

    cid = payload.get("IpfsHash") if isinstance(payload, dict) else None
    if not isinstance(cid, str) or not cid.strip():
        raise PinningError("Pinata pinJSONToIPFS response missing 'IpfsHash' CID.")

    return f"ipfs://{cid.strip()}"
