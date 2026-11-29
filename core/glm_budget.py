"""Single-route GLM gateway, without local monetary admission or reservations.

ROUTERAI_API_KEY and an absolute local SKYNET_GLM_LEDGER are required. Existing
glm_budget/glm_spend/glm_meter* rows retain their historical meaning: this module
never reads, resets, settles or modifies them. Only glm_usage_log is initialized.
Its append-only started/succeeded/failed events are best-effort audit, not credit.
Missing audit writes never authorize a replay; a lone started event is ambiguous.

Official /api/v1/key observations are optional all-time key-wide RUB readings,
NOT the price of this POST (other callers and delayed billing may affect them).
No pricing metadata, usage total, historical halt or pending reservation denies
a call. SQLite availability/durability and a bounded write-lock wait still guard
process-shared POST concurrency, independently of best-effort audit inserts.
No retry, fallback or automatic reconciliation. Import has no I/O side effects.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

MODEL = "z-ai/glm-5.3-flash"
PROVIDER = "darkbloom"
ORIGIN = "https://routerai.ru"
CHAT_URL = ORIGIN + "/api/v1/chat/completions"
_MAX_BYTES = 2_000_000
_WAIT_SECONDS = 600
_AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS glm_usage_log (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    started REAL NOT NULL,
    observed REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('started', 'succeeded', 'failed')),
    before_rub TEXT,
    after_rub TEXT,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    key_hash TEXT NOT NULL
)
"""


class BudgetError(RuntimeError):
    """Sanitized gateway/configuration failure; legacy public exception name."""


def _number(value) -> Decimal:
    if type(value) not in (str, int, float) or len(str(value)) > 80:
        raise BudgetError("Invalid key meter observation")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise BudgetError("Invalid key meter observation") from None
    if not result.is_finite() or result < 0:
        raise BudgetError("Invalid key meter observation")
    return result


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise BudgetError("Ambiguous provider JSON")
        result[name] = value
    return result


def _request(client, method: str, url: str, key: str, body=None) -> dict:
    started = time.monotonic()
    try:
        with client.stream(
            method,
            url,
            headers={
                "Authorization": "Bearer " + key,
                "Accept-Encoding": "identity",
            },
            json=body,
        ) as response:
            if response.status_code != 200:
                raise BudgetError("GLM request failed; no retry")
            if response.headers.get("content-encoding", "identity") != "identity":
                raise BudgetError("Invalid GLM response encoding")
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(raw) + len(chunk) > _MAX_BYTES or time.monotonic() - started > 120:
                    raise BudgetError("GLM response exceeded resource limits")
                raw.extend(chunk)
        result = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(result, dict):
            raise BudgetError("Invalid GLM response envelope")
        return result
    except BudgetError:
        raise
    except Exception:
        # HTTP/JSON exceptions may contain credentials, bodies, URLs or paths.
        raise BudgetError("GLM transport or response failure; no retry") from None


def _route(client, key: str) -> dict:
    envelope = _request(client, "GET", ORIGIN + f"/api/v1/models/{MODEL}/endpoints", key)
    data = envelope.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("endpoints"), list):
        raise BudgetError("Live GLM route metadata is unavailable")
    if data.get("id", MODEL) != MODEL:
        raise BudgetError("Unexpected route model")
    matches = [
        ep for ep in data["endpoints"]
        if isinstance(ep, dict) and ep.get("tag") == PROVIDER
    ]
    if len(matches) != 1:
        raise BudgetError("Pinned GLM route is unavailable or ambiguous")
    ep = matches[0]
    if type(ep.get("status")) is not int or ep["status"] != 0:
        raise BudgetError("Pinned GLM route is unavailable")
    parameters = ep.get("supported_parameters")
    if not isinstance(parameters, list) or "reasoning" not in parameters:
        raise BudgetError("Pinned route must support low reasoning")
    for name in ("context_length", "max_completion_tokens"):
        if type(ep.get(name)) is not int or not 1 <= ep[name] <= 10_000_000:
            raise BudgetError("Published full route capacities are required")
    return {"context": ep["context_length"], "output": ep["max_completion_tokens"]}


def _key_usage(client, key: str) -> Decimal | None:
    """Best-effort official RUB meter; never infer money from usage.cost."""
    try:
        envelope = _request(client, "GET", ORIGIN + "/api/v1/key", key)
        data = envelope.get("data")
        if not isinstance(data, dict) or "usage" not in data:
            return None
        # Fixed-origin RouterAI key usage is documented as account RUB. An
        # explicit conflicting currency is not a usable RUB observation.
        if any(obj.get("currency", "RUB") != "RUB" for obj in (envelope, data)):
            return None
        return _number(data["usage"])
    except Exception:
        return None


@contextmanager
def _ledger(key: str):
    configured = os.environ.get("SKYNET_GLM_LEDGER", "")
    path = Path(configured).expanduser()
    if (
        not configured or not path.is_absolute()
        or str(path).startswith(("\\\\", "//"))
        or path.is_symlink() or not path.parent.is_dir()
        or str(path.resolve()).startswith(("\\\\", "//"))
    ):
        raise BudgetError("SKYNET_GLM_LEDGER must name a durable local SQLite file")
    db = sqlite3.connect(path, timeout=_WAIT_SECONDS, isolation_level=None)
    try:
        db.execute("PRAGMA synchronous=FULL")
        # Do not change an existing ledger's journal configuration underneath peers.
        if db.execute("PRAGMA journal_mode").fetchone()[0] not in (
            "delete", "wal", "truncate", "persist",
        ):
            raise BudgetError("Durable SQLite journaling is required")
        try:
            db.execute("PRAGMA busy_timeout=0")
            db.execute(_AUDIT_SCHEMA)
        except sqlite3.Error:
            pass  # Audit initialization is not admission, nor a reason to replay.
        finally:
            db.execute(f"PRAGMA busy_timeout={_WAIT_SECONDS * 1000}")
        yield db
    finally:
        db.close()


def _audit(db, ticket, started, status, key, before=None, after=None):
    """Append only; no lock wait, secrets, prompts, inferred prices or exceptions."""
    try:
        db.execute("PRAGMA busy_timeout=0")
        db.execute(
            "INSERT INTO glm_usage_log "
            "(id, request_id, started, observed, status, before_rub, after_rub, "
            "model, provider, key_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, ticket, started, time.time(), status,
             str(before) if before is not None else None,
             str(after) if after is not None else None,
             MODEL, PROVIDER, hashlib.sha256(key.encode("ascii")).hexdigest()),
        )
    except sqlite3.Error:
        pass
    finally:
        try:
            db.execute(f"PRAGMA busy_timeout={_WAIT_SECONDS * 1000}")
        except sqlite3.Error:
            pass


def _receipt(envelope: dict, route: dict, max_tokens: int) -> None:
    usage = envelope.get("usage")
    if (
        envelope.get("error") or not isinstance(usage, dict)
        or not isinstance(envelope.get("id"), str) or not envelope["id"].strip()
        or envelope.get("model") != MODEL
        or not isinstance(envelope.get("provider"), str)
        or envelope["provider"].casefold() != PROVIDER
    ):
        raise BudgetError("Unverifiable GLM receipt; no retry")
    choices = envelope.get("choices")
    if (
        not isinstance(choices, list) or len(choices) != 1
        or not isinstance(choices[0], dict) or choices[0].get("finish_reason") != "stop"
        or not isinstance(choices[0].get("message"), dict)
        or not isinstance(choices[0]["message"].get("content"), str)
        or not choices[0]["message"]["content"].strip()
        or any(choices[0]["message"].get(name)
               for name in ("refusal", "tool_calls", "function_call"))
    ):
        raise BudgetError("Incomplete or unverified GLM response; no retry")
    for name, bound in (("prompt_tokens", route["context"]),
                        ("completion_tokens", min(max_tokens, route["output"]))):
        if type(usage.get(name)) is not int or not 0 < usage[name] <= bound:
            raise BudgetError("Unverifiable GLM token usage; no retry")
    if (
        type(usage.get("total_tokens")) is not int
        or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]
        or usage["total_tokens"] > route["context"]
    ):
        raise BudgetError("Inconsistent GLM usage; no retry")


def _complete(messages, json_mode: bool, max_tokens: int, cancelled=None) -> dict:
    key = os.environ.get("ROUTERAI_API_KEY", "")
    if not key or len(key) > 4096 or any(not 33 <= ord(c) <= 126 for c in key):
        raise BudgetError("ROUTERAI_API_KEY is not configured")
    if type(json_mode) is not bool or type(max_tokens) is not int or max_tokens <= 0:
        raise BudgetError("Invalid GLM completion options")
    if not isinstance(messages, list) or not messages or any(
        not isinstance(item, dict) or set(item) != {"role", "content"}
        or item["role"] not in ("system", "user", "assistant")
        or not isinstance(item["content"], str)
        for item in messages
    ):
        raise BudgetError("GLM messages must contain text roles and content")
    from core.pii import mask_cloud_messages

    encoded = json.dumps(mask_cloud_messages(messages), ensure_ascii=True, allow_nan=False)
    if len(encoded) > _MAX_BYTES:
        raise BudgetError("GLM input exceeds resource limits")
    body = {
        "model": MODEL, "messages": json.loads(encoded), "stream": False,
        "max_tokens": max_tokens, "temperature": 0,
        "reasoning": {"effort": "low"},
        "provider": {"order": [PROVIDER], "only": [PROVIDER], "allow_fallbacks": False},
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    with _ledger(key) as db, httpx.Client(
        transport=httpx.HTTPTransport(retries=0, trust_env=False),
        timeout=httpx.Timeout(60, connect=10, write=15, pool=10),
        follow_redirects=False, trust_env=False,
    ) as client:
        route = _route(client, key)
        if max_tokens > route["output"] or max_tokens > route["context"]:
            raise BudgetError("Requested output exceeds published route capacity")
        before = _key_usage(client, key)
        ticket, started = uuid.uuid4().hex, time.time()
        # Persist an attempt before obtaining the POST slot. This can precede
        # other callers' POSTs; neither reading nor their delta is a request price.
        _audit(db, ticket, started, "started", key, before)
        status, after = "failed", None
        try:
            # Keep process-shared serialization/time limits, WITHOUT money holds.
            # This empty transaction is always rolled back, even on success.
            db.execute("BEGIN IMMEDIATE")
            try:
                current = _route(client, key)
                if current != route:
                    raise BudgetError("GLM route capacities changed; no retry")
                if cancelled is not None and cancelled.is_set():
                    raise BudgetError("GLM cancelled before POST; no retry")
                # Deliberately retain this interception seam: ops checks manual
                # authorization AND the active claim immediately before the POST.
                try:
                    envelope = _request(client, "POST", CHAT_URL, key, body)
                finally:
                    after = _key_usage(client, key)
                _receipt(envelope, current, max_tokens)
                status = "succeeded"
                return envelope
            finally:
                db.rollback()
        finally:
            _audit(db, ticket, started, status, key, before, after)


async def complete(messages, *, json_mode=True, max_tokens=1800) -> dict:
    """Return a verified envelope; no retries, fallback or monetary admission.

    SQLite/HTTP run off-loop. Cancellation prevents a not-yet-dispatched POST
    where possible; once dispatched it cannot undo spending. Drain that same
    worker before propagating cancellation so an ops claim/slot is not released
    while it is still posting. Never start a replacement worker or POST.
    """
    cancelled = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(
        _complete, messages, json_mode, max_tokens, cancelled,
    ))
    interrupted = False
    try:
        while True:
            try:
                result = await asyncio.shield(worker)
                break
            except asyncio.CancelledError:
                cancelled.set()
                interrupted = True
                if worker.cancelled():
                    raise
            except Exception:
                if interrupted:
                    raise asyncio.CancelledError from None
                raise
        if interrupted:
            raise asyncio.CancelledError
        return result
    except BudgetError:
        raise
    except Exception:
        raise BudgetError("GLM gateway unavailable; no retry") from None
