"""Provider-agnostic LLM wrapper with a deterministic offline fallback.

Reads LLM_API_BASE, LLM_API_KEY and LLM_MODEL from the environment and calls an
OpenAI-compatible /chat/completions endpoint via requests. If any variable is
empty or the call fails, returns a deterministic template string so the agent
and executive brief remain usable without a configured model.
"""

from __future__ import annotations

import hashlib
import os

import requests

DEFAULT_TIMEOUT = 20.0


def _fallback(prompt: str) -> str:
    first_line = prompt.strip().splitlines()[0] if prompt.strip() else "No prompt provided."
    context = first_line if len(first_line) <= 140 else first_line[:137].rstrip() + "..."
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:10]
    return (
        "## Executive narrative (deterministic offline fallback)\n\n"
        "No LLM endpoint is configured (`LLM_API_BASE`, `LLM_API_KEY`, `LLM_MODEL`) "
        "or the provider request failed, so this narrative comes from a deterministic "
        "template. All computed metrics are in the tables below and are unaffected by "
        "the fallback.\n\n"
        f"Context: {context}\n\n"
        f"Template ID: `{digest}`\n\n"
        "Suggested focus: review territories flagged 'fix' and regions below 3x "
        "coverage, keep verified partners on escrowed milestones, and route "
        "discount or revenue-share exceptions to the human approval queue."
    )


def generate(prompt: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    """Return an LLM narrative for ``prompt``, or a deterministic fallback string."""
    base = os.getenv("LLM_API_BASE", "").strip().rstrip("/")
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not (base and api_key and model):
        return _fallback(prompt)

    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            return _fallback(prompt)
        return content.strip()
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        return _fallback(prompt)
