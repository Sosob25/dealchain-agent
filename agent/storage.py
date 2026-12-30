"""IPFS pinning for decision records via Pinata, with an offline local fallback.

Records are serialised with ``agent.audit.canonical_json`` — the exact byte
serialisation hashed by ``agent.chain_client.keccak_decision_hash`` for the
on-chain ``recordHash`` (key-sorted, compact separators, UTF-8).

- ``PINATA_JWT`` set (env or ``.env``): uploads to Pinata ``pinJSONToIPFS`` and
  returns ``ipfs://<CID>``.
- ``PINATA_JWT`` empty/unset: writes canonical JSON to a deterministic local
  content-addressed store (``data/decisions/<sha256>.json``) and returns
  ``ipfs://local/<hash>`` so tests and demos run offline.

After EVERY successful ``pin_json`` (Pinata or local fallback), the exact
canonical JSON is also saved to the local cache at
``data/decisions/<CID or hash>.json`` (directory override: ``DECISIONS_STORE_DIR``,
git-ignored by default).

``fetch_json(uri)`` resolves a stored record in this order:
1. Local cache/store (``data/decisions/<key>.json``).
2. For ``ipfs://<CID>``, public IPFS gateways in order: ``PINATA_GATEWAY`` (if set
   in env/``.env``), then ``https://gateway.pinata.cloud``, ``https://ipfs.io``,
   ``https://dweb.link`` (duplicates skipped).

Gateway fetches are public GETs with TLS certificate verification enabled
(``verify=True`` — never disabled) and never send ``PINATA_JWT``.
``storage.LAST_FETCH_SOURCE`` records which source satisfied the last
``fetch_json`` call (``"local cache"`` or the gateway base URL).

The JWT is only ever sent in the HTTPS ``Authorization`` header to Pinata's
pinning API; it is never printed, logged, or included in error messages.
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
PINATA_GATEWAY_DEFAULT = "https://gateway.pinata.cloud"
DEFAULT_IPFS_GATEWAYS = (
    PINATA_GATEWAY_DEFAULT,
    "https://ipfs.io",
    "https://dweb.link",
)
LOCAL_CACHE_SOURCE = "local cache"
DEFAULT_TIMEOUT_SECONDS = 30.0

# Base URL (or "local cache") that satisfied the most recent fetch_json() call.
LAST_FETCH_SOURCE: str | None = None


class PinningError(RuntimeError):
    """Raised when pinning to Pinata fails (message never contains the JWT)."""


class FetchError(RuntimeError):
    """Raised when fetching a pinned JSON record fails."""


def local_store_dir() -> Path:
    """Directory used for the local ``ipfs://local/<hash>`` fallback store."""
    store_override = os.getenv("DECISIONS_STORE_DIR", "").strip()
    return Path(store_override) if store_override else Path(LOCAL_STORE_DIR)


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "<redacted>") if secret else text


def _safe_store_key(key: str) -> bool:
    """True if ``key`` is safe as a single ``<key>.json`` filename stem."""
    if not isinstance(key, str) or not key or key != key.strip():
        return False
    if "/" in key or "\\" in key or ".." in key or any(ch.isspace() for ch in key):
        return False
    if key.endswith(".json") or key in (".", ".."):
        return False
    return True


def _write_local_cache(canonical: str, key: str) -> Path:
    """Write exact canonical JSON to ``<local_store_dir>/<key>.json``."""
    if not _safe_store_key(key):
        raise PinningError("Unsafe local cache key; refusing to write cache file.")
    store_dir = local_store_dir()
    target = store_dir / f"{key}.json"
    try:
        store_dir.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_text(encoding="utf-8") != canonical:
            target.write_text(canonical, encoding="utf-8")
    except OSError as exc:
        raise PinningError(
            f"Failed to write local decision store ({type(exc).__name__})."
        ) from exc
    return target


def ipfs_gateways() -> list[str]:
    """Ordered IPFS gateway base URLs: PINATA_GATEWAY first, then defaults."""
    candidates: list[str] = []
    env_gw = os.getenv("PINATA_GATEWAY", "").strip().rstrip("/")
    if env_gw:
        candidates.append(env_gw)
    candidates.extend(DEFAULT_IPFS_GATEWAYS)

    ordered: list[str] = []
    seen: set[str] = set()
    for gw in candidates:
        norm = gw.strip().rstrip("/")
        if norm and norm.lower() not in seen:
            seen.add(norm.lower())
            ordered.append(norm)
    return ordered


def _gateway_url(gateway_base: str, cid: str) -> str:
    base = gateway_base.rstrip("/")
    return f"{base}/{cid}" if base.endswith("/ipfs") else f"{base}/ipfs/{cid}"


def pin_json(record: dict) -> str:
    """Pin ``record`` (canonical JSON), cache it locally, and return an ``ipfs://`` URI.

    After every successful pin, canonical JSON is written to
    ``<DECISIONS_STORE_DIR or data/decisions>/<CID or hash>.json``.
    Raises ``PinningError`` on Pinata HTTP/network/response or local write failure.
    """
    if not isinstance(record, dict):
        raise PinningError(f"pin_json expects a dict, got {type(record).__name__}.")

    load_dotenv(DEFAULT_ENV_PATH, override=False)
    jwt = os.getenv("PINATA_JWT", "").strip()
    canonical = canonical_json(record)

    if not jwt:
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        _write_local_cache(canonical, digest)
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

    cid = cid.strip()
    # Cache canonical JSON locally as <CID>.json after every successful pin.
    _write_local_cache(canonical, cid)
    return f"ipfs://{cid}"


def read_local_cache(
    uri: str | None = None,
    record_hash: str | None = None,
) -> dict | None:
    """Read a cached JSON object from local store by CID/hash or recordHash.

    Candidate ``<key>.json`` stems are tried in order:
    1. The ``<hash>`` of ``ipfs://local/<hash>`` or the ``<CID>`` of ``ipfs://<CID>``.
    2. The on-chain ``recordHash`` (hex without ``0x``, and with ``0x`` if given).

    Returns ``None`` if no readable JSON-object cache file exists for any key.
    Never touches the network and never follows unsafe path components.
    """
    keys: list[str] = []

    if isinstance(uri, str) and uri.startswith("ipfs://"):
        body = uri[len("ipfs://"):]
        if body.startswith("local/"):
            key = body[len("local/"):]
            if _safe_store_key(key):
                keys.append(key)
        else:
            cid = body.strip()
            if _safe_store_key(cid):
                keys.append(cid)

    if isinstance(record_hash, str) and record_hash.strip():
        rh = record_hash.strip()
        rh_no0x = rh[2:] if rh.lower().startswith("0x") else rh
        for candidate in (rh_no0x, rh):
            if _safe_store_key(candidate):
                keys.append(candidate)

    seen: set[str] = set()
    store_dir = local_store_dir()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        path = store_dir / f"{key}.json"
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None


def fetch_json(uri: str) -> dict:
    """Fetch a JSON object from local cache or ``ipfs://<CID>`` gateways.

    Resolution order:
    1. Local cache (``data/decisions/<hash>.json`` for ``ipfs://local/<hash>`` or
       ``data/decisions/<CID>.json`` for ``ipfs://<CID>``).
    2. Gateways from ``ipfs_gateways()``: ``PINATA_GATEWAY`` (if set), then
       ``https://gateway.pinata.cloud``, ``https://ipfs.io``, ``https://dweb.link``.

    Gateway GETs use TLS verification (``verify=True``) and never send ``PINATA_JWT``.
    Sets ``LAST_FETCH_SOURCE`` to ``"local cache"`` or the gateway base URL used.
    Raises ``FetchError`` if the record cannot be resolved from any source.
    """
    global LAST_FETCH_SOURCE
    LAST_FETCH_SOURCE = None
    load_dotenv(DEFAULT_ENV_PATH, override=False)

    if not isinstance(uri, str) or not uri.startswith("ipfs://"):
        raise FetchError(f"Unsupported URI (expected ipfs://...): {uri!r}")

    body = uri[len("ipfs://"):]
    if body.startswith("local/"):
        key = body[len("local/"):]
        if not _safe_store_key(key):
            raise FetchError(f"Invalid local store key in URI: {uri!r}")
        path = local_store_dir() / f"{key}.json"
        if not path.is_file():
            raise FetchError(f"Local decision record not found: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FetchError(
                f"Failed to read local decision record ({type(exc).__name__})."
            ) from exc
        if not isinstance(data, dict):
            raise FetchError("Local decision record is not a JSON object.")
        LAST_FETCH_SOURCE = LOCAL_CACHE_SOURCE
        return data

    cid = body.strip()
    if not cid or not _safe_store_key(cid):
        raise FetchError(f"Invalid IPFS CID in URI: {uri!r}")

    cached = read_local_cache(uri=uri)
    if cached is not None:
        LAST_FETCH_SOURCE = LOCAL_CACHE_SOURCE
        return cached

    errors: list[str] = []
    for gateway in ipfs_gateways():
        url = _gateway_url(gateway, cid)
        try:
            # TLS verification stays enabled (verify=True, never False).
            response = requests.get(url, timeout=DEFAULT_TIMEOUT_SECONDS, verify=True)
        except requests.RequestException as exc:
            errors.append(f"{gateway}: {type(exc).__name__}")
            continue

        if not 200 <= response.status_code < 300:
            errors.append(f"{gateway}: HTTP {response.status_code}")
            continue

        try:
            data = response.json()
        except ValueError:
            errors.append(f"{gateway}: non-JSON response")
            continue

        if not isinstance(data, dict):
            errors.append(f"{gateway}: JSON is not an object")
            continue

        LAST_FETCH_SOURCE = gateway
        return data

    raise FetchError(
        f"Could not fetch {uri} from local cache or any IPFS gateway ({'; '.join(errors)})."
    )
