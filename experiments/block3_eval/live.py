"""Explicitly opted-in RouterAI experiment; never imported by production.

    with LiveSession(ledger=Path(...), key_file=Path(...)) as session:
        report = await analyze(call, ask=session.ask, policy=policy, fact=fact)
        totals = session.usage()

Entering and usage() do not read the key or use the network. Only ask() does.
This ledger's cumulative charges/reservations must fit 25 RUB, independently of
the key's historical usage. A dedicated RUB key avoids unrelated usage drift.
The ledger is append-only and fsynced BEFORE POST. Uncertain cost/provider
(including a crash or delayed billing) blocks further spending, even after
restart; it is never automatically refunded or retried. Invalid model JSON is
settled when billing is certain, then reported as an ordinary ValueError.
Do not delete/reset the ledger to recover. Only numeric accounting is persisted.
Pricing follows the RUB/token endpoint contract used by block2's live_probe.
"""

import asyncio
import http.client
import json
import os
import re
import stat
import threading
from contextlib import suppress
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, BinaryIO, Self
from uuid import uuid4

from core.block3.prompts import system_prompt
from core.block3.transport import decode_object

BASE_URL = "https://routerai.ru/api/v1"
MODEL = "z-ai/glm-5.3-flash"
PROVIDER = "darkbloom"
MAX_RUB = Decimal(25)
MAX_COMPLETION_TOKENS = 2000  # Includes reasoning, not just visible JSON.
CHAT_OVERHEAD = 1024
PRICE_MARGIN = Decimal(2)
ENDPOINTS = f"/api/v1/models/{MODEL}/endpoints"
KEY_USAGE = "/api/v1/key"
COMPLETIONS = "/api/v1/chat/completions"
MAX_RESPONSE_BYTES = 2_000_000


class LiveError(ValueError):
    """Fixed, sanitized diagnostics; never wrap provider text or request data."""


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise LiveError("Invalid numeric accounting")
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal("1e12"):
            raise InvalidOperation
        return result
    except (InvalidOperation, ValueError):
        raise LiveError("Invalid numeric accounting") from None


def _integer(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= 10_000_000:
        raise LiveError("Invalid token accounting")
    return value


def _load_key(path: Path) -> str:
    """Parse one literal dotenv assignment; no shell, exec, env or expansion."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(65_537)
        if len(raw) > 65_536:
            raise ValueError
        matches = []
        for line in raw.decode("utf-8-sig").splitlines():
            match = re.fullmatch(
                r"\s*(?:export\s+)?ROUTERAI_API_KEY\s*=\s*(.*?)\s*", line
            )
            if not match:
                continue
            value = match[1]
            if value.startswith(("'", '"')) and value.endswith(value[0]):
                value = value[1:-1]
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,1024}", value):
                raise ValueError
            matches.append(value)
        if len(matches) != 1:
            raise ValueError
        return matches[0]
    except (OSError, ValueError):
        raise LiveError("Key file unavailable or invalid") from None


def _api(
    method: str, path: str, *, key: str | None = None, body: dict | None = None
) -> dict:
    """Fixed TLS origin, no redirects/proxies/retries; bounded, strict JSON."""
    if (method, path) not in {
        ("GET", ENDPOINTS),
        ("GET", KEY_USAGE),
        ("POST", COMPLETIONS),
    } or ((path == ENDPOINTS) != (key is None)):
        raise LiveError("Disallowed transport destination")
    connection = None
    try:
        connection = http.client.HTTPSConnection("routerai.ru", port=443, timeout=100)
        connection.debuglevel = 0  # Never inherit a global HTTP wire-debug setting.
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["Authorization"] = "Bearer " + key
        encoded = None if body is None else _encode(body).encode("utf-8")
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError
        return decode_object(raw.decode("utf-8"))
    except (OSError, ValueError, TypeError, RecursionError, http.client.HTTPException):
        raise LiveError("RouterAI request failed; no retry") from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                raise LiveError("RouterAI connection close failed; no retry") from None


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _pricing(document: dict, input_bound: int) -> tuple[Decimal, bool]:
    """Reject ambiguous/variable/extra tariffs; reserve twice the token ceiling."""
    try:
        routes = [e for e in document["data"]["endpoints"] if e["tag"] == PROVIDER]
        if len(routes) != 1:
            raise ValueError
        endpoint = routes[0]
        prices = endpoint["pricing"]
        units = endpoint["pricing_units"]
        supported = endpoint["supported_parameters"]
        context = _integer(endpoint["context_length"])
        output = _integer(endpoint["max_completion_tokens"])
        if (
            type(endpoint["status"]) is not int
            or endpoint["status"] != 0
            or endpoint.get("variable_pricings")
            or endpoint.get("currency", "RUB").upper() != "RUB"
            or not {"prompt", "completion"} <= set(prices)
            or set(prices) - {"prompt", "completion", "input_cache_read"}
            or any(units[k] != "token" for k in prices)
            or not {"max_tokens", "response_format"} <= set(supported)
            or input_bound + MAX_COMPLETION_TOKENS > context
            or MAX_COMPLETION_TOKENS > output
        ):
            raise ValueError
        rates = {k: _decimal(v) for k, v in prices.items()}
        bound = PRICE_MARGIN * (
            input_bound * max(v for k, v in rates.items() if k != "completion")
            + MAX_COMPLETION_TOKENS * rates["completion"]
        )
        if bound <= 0 or bound > MAX_RUB:
            raise ValueError
        return bound, "reasoning" in supported
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise LiveError("Provider pricing or capacity cannot be bounded") from None


def _spent(document: dict) -> Decimal:
    try:
        return _decimal(document["data"]["usage"])
    except (KeyError, TypeError, ValueError):
        raise LiveError("Missing or invalid RUB key usage") from None


def _lock(stream: Any, unlock: bool = False) -> None:
    stream.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(
            stream.fileno(), msvcrt.LK_UNLCK if unlock else msvcrt.LK_NBLCK, 1
        )
    else:
        import fcntl

        fcntl.flock(
            stream.fileno(), fcntl.LOCK_UN if unlock else fcntl.LOCK_EX | fcntl.LOCK_NB
        )


class LiveSession:
    """One OS-locked ledger, with serialized paid calls even under gather().

    usage() is a read-only in-memory snapshot: totals and delta (this session),
    charged_rub, reserved_rub, budget_used_rub, remaining_rub, key_usage_rub,
    unresolved. requests counts pre-reserved POST attempts, including uncertain
    ones; token totals include only fully reconciled responses. RUB are strings.
    """

    def __init__(self, ledger: Path, key_file: Path) -> None:
        self._ledger = Path(ledger)
        self._key_file = Path(key_file)
        self._mutex = threading.RLock()
        self._stream: BinaryIO | None = None
        self._active = False
        self._broken = False
        self._records: list[dict] = []
        self._baseline: dict[str, int | str] = dict.fromkeys(
            (
                "requests",
                "settled_requests",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
            ),
            0,
        )
        self._baseline["rub"] = "0"

    def __enter__(self) -> Self:
        with self._mutex:
            if self._active:
                raise LiveError("Session already active")
            stream = None
            locked = False
            try:
                if (
                    self._ledger.resolve() == self._key_file.resolve()
                    or self._ledger.is_symlink()
                ):
                    raise ValueError
                descriptor = os.open(
                    self._ledger,
                    os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                stream = os.fdopen(descriptor, "r+b", buffering=0)
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError
                _lock(stream)
                locked = True
                stream.seek(0)
                self._records = []
                while line := stream.readline(4097):
                    if len(line) > 4096 or not line.endswith(b"\n"):
                        raise ValueError
                    self._records.append(decode_object(line.decode("utf-8")))
                self._state()  # Strict accounting validation before permitting a POST.
                self._stream = stream
                self._active = True
                self._broken = False
                self._baseline = self.usage()["totals"]
                # Flush the containing directory on POSIX so a new ledger name is durable.
                if os.name != "nt":
                    directory = os.open(self._ledger.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                return self
            except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
                self._active = False
                self._stream = None
                if stream is not None:
                    with suppress(OSError):
                        if locked:
                            _lock(stream, unlock=True)
                    with suppress(OSError):
                        stream.close()
                raise LiveError("Ledger unavailable, locked, or invalid") from None

    def __exit__(self, *_: object) -> None:
        # Wait for a cancelled ask's worker too, before releasing the OS lock.
        with self._mutex:
            self._active = False
            if self._stream is not None:
                try:
                    try:
                        _lock(self._stream, unlock=True)
                    finally:
                        self._stream.close()
                except OSError:
                    raise LiveError("Ledger close failed; session blocked") from None
                finally:
                    self._stream = None

    def _state(self) -> tuple[dict, dict | None, Decimal | None]:
        totals = {
            "requests": 0,
            "settled_requests": 0,
            "rub": Decimal(0),
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        pending = None
        last = None
        reserve_fields = {
            "event",
            "id",
            "before_rub",
            "bound_rub",
            "input_bound_tokens",
            "max_completion_tokens",
        }
        settle_fields = {
            "event",
            "id",
            "after_rub",
            "delta_rub",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
        }
        for row in self._records:
            if row.get("event") == "reserve":
                before, bound = _decimal(row["before_rub"]), _decimal(row["bound_rub"])
                if (
                    set(row) != reserve_fields
                    or pending is not None
                    or type(row["id"]) is not int
                    or row["id"] != totals["requests"] + 1
                    or (last is not None and before != last)
                    or not 0 < bound <= MAX_RUB
                    or totals["rub"] + bound > MAX_RUB
                    or _integer(row["input_bound_tokens"]) < CHAT_OVERHEAD
                    or row["max_completion_tokens"] != MAX_COMPLETION_TOKENS
                ):
                    raise LiveError("Invalid ledger accounting")
                totals["requests"] += 1
                pending = row
                last = before
            elif row.get("event") == "settle":
                after, delta = _decimal(row["after_rub"]), _decimal(row["delta_rub"])
                prompt = _integer(row["prompt_tokens"])
                completion = _integer(row["completion_tokens"])
                if (
                    set(row) != settle_fields
                    or pending is None
                    or type(row["id"]) is not int
                    or row["id"] != pending["id"]
                    or not 0 < delta <= _decimal(pending["bound_rub"])
                    or after != _decimal(pending["before_rub"]) + delta
                    or totals["rub"] + delta > MAX_RUB
                    or prompt > pending["input_bound_tokens"]
                    or completion > MAX_COMPLETION_TOKENS
                    or _integer(row["total_tokens"]) != prompt + completion
                ):
                    raise LiveError("Invalid ledger accounting")
                totals["settled_requests"] += 1
                totals["rub"] += delta
                for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    totals[name] += row[name]
                pending, last = None, after
            else:
                raise LiveError("Invalid ledger accounting")
        return totals, pending, last

    def usage(self) -> dict:
        """Return only sanitized accounting, without key reads, writes or GETs."""
        with self._mutex:
            totals, pending, last = self._state()
            reserve = _decimal(pending["bound_rub"]) if pending else Decimal(0)
            used = totals["rub"] + reserve
            delta = {
                k: (
                    str(_decimal(v) - _decimal(self._baseline[k]))
                    if k == "rub"
                    else int(v) - int(self._baseline[k])
                )
                for k, v in totals.items()
            }
            return {
                "totals": {**totals, "rub": str(totals["rub"])},
                "delta": delta,
                "charged_rub": str(totals["rub"]),
                "reserved_rub": str(reserve),
                "budget_used_rub": str(used),
                "remaining_rub": str(MAX_RUB - used),
                "key_usage_rub": str(last) if last is not None else None,
                "unresolved": pending is not None or self._broken,
            }

    def _append(self, row: dict) -> None:
        try:
            stream = self._stream
            if stream is None:
                raise LiveError("Session inactive or blocked")
            raw = (_encode(row) + "\n").encode("utf-8")
            # Even an uncertain write must remain reserved in this session's view.
            self._records.append(row)
            if stream.write(raw) != len(raw):
                raise OSError
            os.fsync(stream.fileno())
        except (OSError, ValueError, TypeError):
            self._broken = True
            raise LiveError("Ledger durability failed; session blocked") from None

    async def ask(self, role: str, payload: dict) -> dict:
        """analyze()'s async JSON callable. Never retries a paid attempt."""
        try:
            response = await asyncio.to_thread(self._ask, role, payload)
        except LiveError:
            raise
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            ArithmeticError,
            RecursionError,
            http.client.HTTPException,
        ):
            raise LiveError("Live analysis failed; inspect accounting only") from None
        # Billing is already durably settled, even when the model protocol fails.
        try:
            choice = response["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
            return decode_object(content)
        except (KeyError, IndexError, TypeError, ValueError, RecursionError):
            raise ValueError("Invalid model JSON or finish reason") from None

    def _ask(self, role: str, payload: dict) -> dict:
        with self._mutex:
            if not self._active or self._broken:
                raise LiveError("Session inactive or blocked")
            totals, pending, last = self._state()
            if pending is not None:
                raise LiveError("Unsettled reservation; spending blocked")
            try:
                if not isinstance(payload, dict):
                    raise TypeError
                body = {
                    "model": MODEL,
                    "messages": [
                        {
                            "role": "system",
                            "content": system_prompt(role, f"{role}-{uuid4().hex}-"),
                        },
                        {"role": "user", "content": _encode(payload)},
                    ],
                    "response_format": {"type": "json_object"},
                    "provider": {
                        "order": [PROVIDER],
                        "only": [PROVIDER],
                        "allow_fallbacks": False,
                    },
                    "max_tokens": MAX_COMPLETION_TOKENS,
                }
                # Count the whole serialized request as bytes, not a tokenizer guess.
                # Include optional reasoning parameter before deriving the ceiling.
                body["reasoning"] = {"effort": "none"}
                input_bound = len(_encode(body).encode("utf-8")) + CHAT_OVERHEAD
            except (ValueError, TypeError, OverflowError, RecursionError):
                raise LiveError("Invalid analysis role or JSON payload") from None
            key = _load_key(self._key_file)
            bound, reasoning = _pricing(_api("GET", ENDPOINTS), input_bound)
            if not reasoning:
                del body["reasoning"]
            before = _spent(_api("GET", KEY_USAGE, key=key))
            if last is not None and before != last:
                raise LiveError("Key usage drift; spending blocked")
            if totals["rub"] + bound > MAX_RUB:
                raise LiveError("Cumulative 25 RUB budget exceeded")
            self._append(
                {
                    "event": "reserve",
                    "id": totals["requests"] + 1,
                    "before_rub": str(before),
                    "bound_rub": str(bound),
                    "input_bound_tokens": input_bound,
                    "max_completion_tokens": MAX_COMPLETION_TOKENS,
                }
            )
            # Retain the durable reservation until cost/provider are reconciled.
            response = _api("POST", COMPLETIONS, key=key, body=body)
            after = _spent(_api("GET", KEY_USAGE, key=key))
            after_bound, _ = _pricing(_api("GET", ENDPOINTS), input_bound)
            try:
                usage = response["usage"]
                prompt = _integer(usage["prompt_tokens"])
                completion = _integer(usage["completion_tokens"])
                total = _integer(usage["total_tokens"])
                details = usage.get("completion_tokens_details", {})
                if (
                    prompt > input_bound
                    or completion > MAX_COMPLETION_TOKENS
                    or total != prompt + completion
                    or _integer(details.get("reasoning_tokens", 0)) > completion
                    or not before < after <= before + bound
                    or totals["rub"] + (after - before) > MAX_RUB
                    or after_bound > bound
                    or response.get("model", MODEL) != MODEL
                    or response.get("provider", PROVIDER).lower() != PROVIDER
                ):
                    raise ValueError
            except (KeyError, IndexError, TypeError, ValueError, AttributeError):
                raise LiveError(
                    "Response or billing not reconciled; spending blocked"
                ) from None
            self._append(
                {
                    "event": "settle",
                    "id": totals["requests"] + 1,
                    "after_rub": str(after),
                    "delta_rub": str(after - before),
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "total_tokens": total,
                }
            )
            return response
