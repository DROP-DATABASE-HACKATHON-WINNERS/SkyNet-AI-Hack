"""Single-route GLM gateway with a durable, process-shared 20 RUB ceiling.

Set ROUTERAI_API_KEY and SKYNET_GLM_LEDGER (an absolute LOCAL SQLite filename
whose parent already exists). All callers must share this file and use this
gateway; deleting/replacing it or spending with the key elsewhere defeats the
ceiling. Importing the module does not create files or contact the provider.

Only verified live RUB/token endpoint metadata permits a POST. Reservations
cover twice the FULL published input/output capacities, not a token estimate.
One committed reservation admits one POST; other processes wait for settlement.
The official key-wide RUB meter brackets each POST. Unlabeled usage.cost is
never used as money. A zero meter delta on verified success charges the ENTIRE
reserve as a conservative allowance, not a claim about actual provider spend.
glm_meter records measured deltas and allowance kinds separately; old rows,
reservations and halted flags are preserved by additive schema initialization.
An ambiguous receipt, transport failure or abandoned reservation never expires
into reusable credit: it retains its reserve and permanently halts the ledger.
There is deliberately no reset, retry, fallback or automatic reconciliation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from decimal import ROUND_CEILING, Decimal, InvalidOperation, localcontext
from pathlib import Path

import httpx

MODEL = "z-ai/glm-5.3-flash"
PROVIDER = "darkbloom"
ORIGIN = "https://routerai.ru"
CHAT_URL = ORIGIN + "/api/v1/chat/completions"
CAP_NANORUB = 20_000_000_000
_SCALE = 1_000_000_000
_MAX_BYTES = 2_000_000
_WAIT_SECONDS = 600


class BudgetError(RuntimeError):
    """Sanitized gateway/configuration failure; no upstream details attached."""


def _number(value) -> Decimal:
    if type(value) not in (str, int, float) or len(str(value)) > 80:
        raise BudgetError("Invalid RUB pricing or receipt")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise BudgetError("Invalid RUB pricing or receipt") from None
    if not result.is_finite() or not 0 <= result <= 1_000_000_000:
        raise BudgetError("Invalid RUB pricing or receipt")
    return result


def _nano(value: Decimal) -> int:
    with localcontext() as ctx:
        ctx.prec = 100
        return int((value * _SCALE).to_integral_value(rounding=ROUND_CEILING))


def _currency(*objects: dict, documented_rub: bool = False) -> None:
    # Official contract for this fixed origin, independently read 2026-11-29:
    # https://routerai.ru/docs/guides/overview/provider-selection#список-endpointов-модели
    # https://routerai.ru/api/openapi.json
    # ModelEndpoint.pricing is in RUB; pricing_units specifies the denominator.
    # Documented fixed-origin endpoint prices and /api/v1/key account usage may
    # omit currency; never extend this to upstream/OpenRouter usage.cost.
    # Key units follow RouterAI's RUB account semantics, not the upstream model:
    # https://routerai.ru/docs/guides/overview/introduction
    # OpenAPI Key.usage is the all-time amount spent by this key.
    currencies = [obj["currency"] for obj in objects if "currency" in obj]
    if any(item != "RUB" for item in currencies):
        raise BudgetError("Contradictory currency metadata; RUB is required")
    if not currencies and not documented_rub:
        raise BudgetError("Explicit RUB currency metadata is required")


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
    prices, units = ep.get("pricing"), ep.get("pricing_units")
    _currency(
        envelope, data, ep, prices if isinstance(prices, dict) else {},
        documented_rub=True,
    )
    if (
        type(ep.get("status")) is not int or ep["status"] != 0
        or any(obj.get(name) for obj in (envelope, data, ep)
               for name in ("variable_pricing", "variable_pricings"))
        or not isinstance(prices, dict) or not isinstance(units, dict)
        or not {"prompt", "completion"} <= prices.keys()
        or not prices.keys() <= {"prompt", "completion", "input_cache_read"}
        or any(units.get(name) != "token" for name in prices)
    ):
        raise BudgetError("Fixed RUB per-token route prices are required")
    parameters = ep.get("supported_parameters")
    if not isinstance(parameters, list) or "reasoning" not in parameters:
        raise BudgetError("Pinned route must support low reasoning")
    for name in ("context_length", "max_completion_tokens"):
        if type(ep.get(name)) is not int or not 1 <= ep[name] <= 10_000_000:
            raise BudgetError("Published full route capacities are required")
    rates = {name: _number(value) for name, value in prices.items()}
    if rates["prompt"] <= 0 or rates["completion"] <= 0:
        raise BudgetError("Positive published token prices are required")
    input_rate = max(rate for name, rate in rates.items() if name != "completion")
    with localcontext() as ctx:
        ctx.prec = 100
        reserve = _nano(2 * (
            ep["context_length"] * input_rate
            + ep["max_completion_tokens"] * rates["completion"]
        ))
    if not 0 < reserve <= CAP_NANORUB:
        raise BudgetError("Full route reservation exceeds the 20 RUB ceiling")
    return {
        "context": ep["context_length"], "output": ep["max_completion_tokens"],
        "input_rate": input_rate, "output_rate": rates["completion"],
        "reserve": reserve,
    }


def _key_usage(client, key: str) -> Decimal:
    """Read official all-time RUB spend, never an upstream receipt's cost."""
    envelope = _request(client, "GET", ORIGIN + "/api/v1/key", key)
    data = envelope.get("data")
    if not isinstance(data, dict) or "usage" not in data:
        raise BudgetError("Official key-wide RUB usage is unavailable")
    _currency(envelope, data, documented_rub=True)
    return _number(data["usage"])


@contextmanager
def _transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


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
        with _transaction(db):
            db.execute(
                "CREATE TABLE IF NOT EXISTS glm_budget ("
                "id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, "
                "key_hash TEXT NOT NULL, cap INTEGER NOT NULL, "
                "halted INTEGER NOT NULL CHECK(halted IN (0,1)))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS glm_spend ("
                "id TEXT PRIMARY KEY, reserved INTEGER NOT NULL CHECK(reserved>0), "
                "charged INTEGER CHECK(charged>=0), created REAL NOT NULL)"
            )
            db.execute(
                "INSERT OR IGNORE INTO glm_budget VALUES (1, 1, ?, ?, 0)",
                (hashlib.sha256(key.encode("ascii")).hexdigest(), CAP_NANORUB),
            )
            state = db.execute(
                "SELECT version, key_hash, cap FROM glm_budget WHERE id=1"
            ).fetchone()
            if state != (1, hashlib.sha256(key.encode("ascii")).hexdigest(), CAP_NANORUB):
                raise BudgetError("GLM ledger configuration mismatch")
            # Additive migration: never reinterpret or erase historical charges.
            # Legacy rows have no measured provenance and remain legacy rows.
            db.execute(
                "CREATE TABLE IF NOT EXISTS glm_meter_state ("
                "id INTEGER PRIMARY KEY CHECK(id=1), "
                "accounted INTEGER NOT NULL CHECK(accounted>=0), high_water TEXT)"
            )
            db.execute(
                "INSERT OR IGNORE INTO glm_meter_state "
                "SELECT 1, COALESCE(SUM(charged), 0), NULL FROM glm_spend"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS glm_meter ("
                "id TEXT PRIMARY KEY, before_rub TEXT NOT NULL, after_rub TEXT, "
                "measured_delta_nanorub INTEGER CHECK(measured_delta_nanorub>=0), "
                "token_upper_nanorub INTEGER CHECK(token_upper_nanorub>=0), "
                "charge_kind TEXT NOT NULL CHECK(charge_kind IN "
                "('held', 'meter_delta', 'token_upper_allowance', 'full_reserve_allowance')))"
            )
        yield db
    finally:
        db.close()


def _reserve(db, amount: int) -> str:
    ticket = uuid.uuid4().hex
    deadline = time.monotonic() + _WAIT_SECONDS
    while True:
        abandoned = False
        with _transaction(db):
            state = db.execute("SELECT halted FROM glm_budget WHERE id=1").fetchone()
            if state != (0,):
                raise BudgetError("GLM ledger is halted; reservations remain held")
            rows = db.execute("SELECT reserved, charged, created FROM glm_spend").fetchall()
            if any(
                type(reserved) is not int or reserved <= 0
                or (charged is not None and (type(charged) is not int or charged < 0))
                or type(created) not in (int, float) or not 0 < created < float("inf")
                for reserved, charged, created in rows
            ):
                raise BudgetError("Invalid GLM ledger accounting")
            pending = [row for row in rows if row[1] is None]
            # Pending credit is NEVER reclaimed by timeout, even after a crash.
            if pending and (
                time.monotonic() >= deadline
                or any(time.time() - row[2] >= _WAIT_SECONDS for row in pending)
            ):
                db.execute("UPDATE glm_budget SET halted=1 WHERE id=1")
                abandoned = True
            elif not pending:
                accounting = db.execute(
                    "SELECT accounted FROM glm_meter_state WHERE id=1"
                ).fetchone()
                if accounting is None or type(accounting[0]) is not int or accounting[0] < 0:
                    raise BudgetError("Invalid GLM meter accounting")
                spent = max(sum(row[1] for row in rows), accounting[0])
                if spent + amount > CAP_NANORUB:
                    raise BudgetError("Aggregate 20 RUB GLM budget exhausted")
                db.execute(
                    "INSERT INTO glm_spend (id, reserved, charged, created) "
                    "VALUES (?, ?, NULL, ?)",
                    (ticket, amount, time.time()),
                )
                return ticket
        if abandoned:
            raise BudgetError("Unresolved GLM reservation; ledger halted")
        # Wait rather than rejecting normal simultaneous B3 requests. Each POST
        # has a durably committed reservation before the next caller can proceed.
        time.sleep(0.05)


def _receipt(envelope: dict, route: dict, max_tokens: int) -> int:
    usage = envelope.get("usage")
    if (
        envelope.get("error") or not isinstance(usage, dict)
        or not isinstance(envelope.get("id"), str) or not envelope["id"].strip()
        or envelope.get("model") != MODEL
        or not isinstance(envelope.get("provider"), str)
        or envelope["provider"].casefold() != PROVIDER
    ):
        raise BudgetError("Unverifiable GLM receipt; reserve retained")
    # Ignore usage.cost entirely: its presence or numeric value establishes no
    # RUB provenance. Explicit contradictory currencies still invalidate a receipt.
    if any(obj.get("currency", "RUB") != "RUB" for obj in (envelope, usage)):
        raise BudgetError("Contradictory GLM receipt currency; reserve retained")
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
        raise BudgetError("Unverified GLM success; reserve retained")
    for name, bound in (("prompt_tokens", route["context"]),
                         ("completion_tokens", min(max_tokens, route["output"]))):
        if type(usage.get(name)) is not int or not 0 < usage[name] <= bound:
            raise BudgetError("Unverifiable GLM token usage; reserve retained")
    if (
        type(usage.get("total_tokens")) is not int
        or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]
        or usage["total_tokens"] > route["context"]
    ):
        raise BudgetError("Inconsistent GLM usage; reserve retained")
    with localcontext() as ctx:
        ctx.prec = 100
        # Do not grant speculative cache discounts or rounding-based refunds.
        upper = _nano(
            usage["prompt_tokens"] * route["input_rate"]
            + usage["completion_tokens"] * route["output_rate"]
        )
    if not 0 < upper <= route["reserve"]:
        raise BudgetError("GLM usage exceeds reserved pricing; reserve retained")
    return upper


def _before_post(db, ticket: str, before: Decimal, reserve: int) -> None:
    with _transaction(db):
        if db.execute("SELECT halted FROM glm_budget WHERE id=1").fetchone() != (0,):
            raise BudgetError("GLM ledger halted before POST")
        row = db.execute(
            "SELECT accounted, high_water FROM glm_meter_state WHERE id=1"
        ).fetchone()
        if row is None or type(row[0]) is not int or row[0] < 0:
            raise BudgetError("Invalid GLM meter state")
        if row[1] is not None and before < _number(row[1]):
            raise BudgetError("Official key meter regressed; reserve retained")
        # Sticky floor includes historical key spend and earlier allowances.
        # A delayed meter observation can NEVER refund a conservative charge.
        accounted = max(row[0], _nano(before))
        db.execute(
            "UPDATE glm_meter_state SET accounted=?, high_water=? WHERE id=1",
            (accounted, str(before)),
        )
        db.execute(
            "INSERT INTO glm_meter (id, before_rub, charge_kind) VALUES (?, ?, 'held')",
            (ticket, str(before)),
        )
    if accounted + reserve > CAP_NANORUB:
        raise BudgetError("Key-wide usage leaves insufficient 20 RUB allowance")


def _after_post(db, ticket: str, before: Decimal, after: Decimal) -> int:
    with localcontext() as ctx:
        ctx.prec = 100
        delta = _nano(after - before) if after >= before else None
    with _transaction(db):
        updated = db.execute(
            "UPDATE glm_meter SET after_rub=?, measured_delta_nanorub=? WHERE id=?",
            (str(after), delta, ticket),
        )
        if updated.rowcount != 1:
            raise BudgetError("Missing GLM meter observation")
        if delta is not None:
            db.execute(
                "UPDATE glm_meter_state SET high_water=? WHERE id=1", (str(after),)
            )
    if delta is None:
        raise BudgetError("Official key meter regressed; reserve retained")
    return delta


def _settle(db, ticket: str, route: dict, delta: int, upper: int, after: Decimal) -> None:
    if delta > route["reserve"]:
        raise BudgetError("Key-wide RUB delta exceeds reservation; ledger halted")
    if delta == 0:
        charged, kind = route["reserve"], "full_reserve_allowance"
    elif delta < upper:
        charged, kind = upper, "token_upper_allowance"
    else:
        charged, kind = delta, "meter_delta"
    with _transaction(db):
        if db.execute("SELECT halted FROM glm_budget WHERE id=1").fetchone() != (0,):
            raise BudgetError("GLM ledger halted during POST; reserve retained")
        row = db.execute(
            "SELECT accounted FROM glm_meter_state WHERE id=1"
        ).fetchone()
        if row is None or type(row[0]) is not int or row[0] < 0:
            raise BudgetError("Invalid GLM meter accounting")
        accounted = max(row[0] + charged, _nano(after))
        if accounted > CAP_NANORUB:
            raise BudgetError("Key-wide GLM budget exceeded; reserve retained")
        updated = db.execute(
            "UPDATE glm_spend SET charged=? WHERE id=? AND charged IS NULL AND reserved=?",
            (charged, ticket, route["reserve"]),
        )
        if updated.rowcount != 1:
            raise BudgetError("GLM reservation settlement failed")
        db.execute(
            "UPDATE glm_meter SET token_upper_nanorub=?, charge_kind=? WHERE id=?",
            (upper, kind, ticket),
        )
        db.execute(
            "UPDATE glm_meter_state SET accounted=? WHERE id=1", (accounted,)
        )


def _complete(messages, json_mode: bool, max_tokens: int) -> dict:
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
    # Snapshot mutable input before admission and reject invalid JSON locally.
    encoded = json.dumps(messages, ensure_ascii=True, allow_nan=False)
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
        # Waiting callers fetch fresh metadata only when the spending slot opens.
        # Reserve first using live full capacities; concurrent GETs cannot spend.
        route = _route(client, key)
        if max_tokens > route["output"] or max_tokens > route["context"]:
            raise BudgetError("Requested output exceeds published route capacity")
        ticket = _reserve(db, route["reserve"])
        try:
            # Refresh after queueing: a price/capacity change must never use an
            # older smaller reservation. Do not POST unless fully covered.
            current = _route(client, key)
            if current != route:
                raise BudgetError("GLM route changed after reservation; ledger halted")
            before = _key_usage(client, key)
            _before_post(db, ticket, before, route["reserve"])
            try:
                envelope = _request(client, "POST", CHAT_URL, key, body)
            finally:
                # Also observe after HTTP/decoding failure, without retrying POST.
                # Failure to read this meter is ambiguous and retains the reserve.
                after = _key_usage(client, key)
                delta = _after_post(db, ticket, before, after)
            upper = _receipt(envelope, route, max_tokens)
            _settle(db, ticket, route, delta, upper, after)
            return envelope
        except BaseException:
            # Even cancellation/interrupt after admission cannot free the reserve.
            # A failed halt write still leaves the durable pending reservation,
            # which blocks new spending and is halted by the next waiter.
            with _transaction(db):
                db.execute("UPDATE glm_budget SET halted=1 WHERE id=1")
            raise


async def complete(messages, *, json_mode=True, max_tokens=1800) -> dict:
    """Return the raw response envelope after durable verified settlement.

    Blocking SQLite/HTTP work runs outside the event loop, so parallel callers
    queue without blocking B3's other async work. Cancellation does not kill the
    worker or release its reservation; it still settles or halts the ledger.
    """
    try:
        return await asyncio.to_thread(_complete, messages, json_mode, max_tokens)
    except BudgetError:
        raise
    except Exception:
        raise BudgetError("GLM gateway unavailable; no retry") from None
