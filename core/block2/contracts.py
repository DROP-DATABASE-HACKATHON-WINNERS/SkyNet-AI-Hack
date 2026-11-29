"""Shared private transport contract. No model, network or ledger side effects."""

from __future__ import annotations

import hashlib
import json
import os
from urllib.parse import urlsplit

from .errors import NotConfigured

MAX_TRANSCRIPT_BYTES = 4 * 1024**2
MAX_RESPONSE_BYTES = 16 * 1024**2
PRIVATE_PATH = "/api/block2/analyze"


def canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def provenance(audio: bytes, transcript: object) -> dict[str, str]:
    return {
        "audio_sha256": hashlib.sha256(audio).hexdigest(),
        "transcript_sha256": hashlib.sha256(canonical(transcript)).hexdigest(),
    }


def endpoint() -> tuple[str, str, int]:
    """Validate but never append a path, strip a token, or follow a redirect."""
    url = os.environ.get("BLOCK2_URL", "")
    try:
        parsed = urlsplit(url)
        port = 80 if parsed.port is None else parsed.port
        if (
            not url
            or url != url.strip()
            or parsed.scheme != "http"
            or parsed.hostname not in ("127.0.0.1", "::1", "localhost")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path != PRIVATE_PATH
            or not 1 <= port <= 65535
        ):
            raise ValueError
    except ValueError:
        raise NotConfigured(
            "BLOCK2_URL must be an exact loopback B2 endpoint"
        ) from None
    return url, parsed.hostname, port


def service_token() -> str:
    token = os.environ.get("BLOCK2_SERVICE_TOKEN", "")
    if not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        raise NotConfigured("BLOCK2_SERVICE_TOKEN is missing or invalid")
    return token
