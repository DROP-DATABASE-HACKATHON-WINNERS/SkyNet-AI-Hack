"""Entirely offline budget/transport tests; keys and transcripts are synthetic."""

import asyncio
import copy
import json
import os
import subprocess
import sys
import threading
from decimal import Decimal

import pytest

from core.block3 import analyze
from experiments.block3_eval import live


def endpoint():
    return {
        "data": {
            "endpoints": [
                {
                    "tag": "darkbloom",
                    "status": 0,
                    "context_length": 32768,
                    "max_completion_tokens": 8192,
                    "pricing": {"prompt": "0.00001", "completion": "0.0001"},
                    "pricing_units": {"prompt": "token", "completion": "token"},
                    "supported_parameters": [
                        "max_tokens",
                        "response_format",
                        "reasoning",
                    ],
                }
            ]
        },
    }


def reply():
    return {
        "model": live.MODEL,
        "provider": "DarkBloom",
        "choices": [{"finish_reason": "stop", "message": {"content": '{"items": []}'}}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "completion_tokens_details": {"reasoning_tokens": 10},
        },
    }


class FakeAPI:
    def __init__(self):
        self.spent = Decimal(0)
        self.price = endpoint()
        self.response = reply()
        self.records = []
        self.posts = 0
        self.after_post = None
        self.post_hook = None

    def __call__(self, method, path, *, key=None, body=None):
        self.records.append((method, path, copy.deepcopy(body)))
        if path == live.ENDPOINTS:
            assert key is None
            return copy.deepcopy(self.price)
        assert key == "synthetic-offline-key"
        if path == live.KEY_USAGE:
            return {"data": {"usage": str(self.spent)}}
        assert (method, path) == ("POST", live.COMPLETIONS)
        self.posts += 1
        if self.post_hook:
            self.post_hook(body)
        self.spent += Decimal("0.1")
        if self.after_post:
            self.after_post()
        return copy.deepcopy(self.response)


@pytest.fixture(autouse=True)
def forbid_real_transport(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Real network is forbidden")

    monkeypatch.setattr(live.http.client, "HTTPSConnection", forbidden)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    key_file = tmp_path / "synthetic-key.txt"
    key_file.write_text('ROUTERAI_API_KEY="synthetic-offline-key"\n', encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    api = FakeAPI()
    monkeypatch.setattr(live, "_api", api)
    return ledger, key_file, api


def ask(session, role="analyst", payload=None):
    return asyncio.run(session.ask(role, payload or {"call": {}, "feedback": []}))


def test_lazy_opt_in_and_usage_is_read_only(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.jsonl"

    def forbidden(*args, **kwargs):
        raise AssertionError("Key and network must stay untouched")

    monkeypatch.setattr(live, "_load_key", forbidden)
    monkeypatch.setattr(live, "_api", forbidden)
    with live.LiveSession(ledger, tmp_path / "missing-key") as session:
        before = ledger.stat()
        usage = session.usage()
        assert usage["totals"]["requests"] == 0
        assert usage["remaining_rub"] == "25"
        assert usage["key_usage_rub"] is None
        assert not usage["unresolved"]
        after = ledger.stat()
        assert (after.st_size, after.st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )


def test_production_prompt_unchanged_payload_and_accounting(setup, monkeypatch):
    ledger, key, api = setup
    calls = []
    original = live.system_prompt

    def prompt(role, prefix):
        calls.append((role, prefix))
        return original(role, prefix)

    monkeypatch.setattr(live, "system_prompt", prompt)
    payload = {"call": {"words": [{"text": "Синтетическая реплика"}]}, "feedback": []}
    with live.LiveSession(ledger, key) as session:
        assert ask(session, payload=payload) == {"items": []}
        usage = session.usage()
        assert usage["totals"] == {
            "requests": 1,
            "settled_requests": 1,
            "rub": "0.1",
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
        }
        assert usage["delta"] == usage["totals"]
        assert usage["reserved_rub"] == "0"
        assert not usage["unresolved"]
    body = api.records[2][2]
    assert calls[0][0] == "analyst"
    assert calls[0][1].startswith("analyst-")
    assert body["messages"][0]["content"] == original(*calls[0])
    assert json.loads(body["messages"][1]["content"]) == payload
    assert body["model"] == "z-ai/glm-5.3-flash"
    assert body["provider"] == {
        "order": ["darkbloom"],
        "only": ["darkbloom"],
        "allow_fallbacks": False,
    }
    assert body["max_tokens"] == 2000
    assert body["reasoning"] == {"effort": "none"}
    assert body["response_format"] == {"type": "json_object"}
    assert [(m, p) for m, p, _ in api.records] == [
        ("GET", live.ENDPOINTS),
        ("GET", live.KEY_USAGE),
        ("POST", live.COMPLETIONS),
        ("GET", live.KEY_USAGE),
        ("GET", live.ENDPOINTS),
    ]
    persisted = ledger.read_text(encoding="utf-8")
    assert "Синтетическая" not in persisted
    assert "synthetic-offline-key" not in persisted
    assert "messages" not in persisted


def test_reservation_fsynced_before_paid_request(setup, monkeypatch):
    ledger, key, api = setup
    fsyncs = []
    snapshots = []
    original = os.fsync

    def fsync(fd):
        fsyncs.append(fd)
        result = original(fd)
        if os.fstat(fd).st_size:
            os.lseek(fd, 0, os.SEEK_SET)
            snapshots.append(os.read(fd, 65536).decode("utf-8"))
            os.lseek(fd, 0, os.SEEK_END)
        return result

    monkeypatch.setattr(live.os, "fsync", fsync)

    def check(body):
        assert fsyncs
        records = [json.loads(line) for line in snapshots[-1].splitlines()]
        assert len(records) == 1
        reservation = records[0]
        assert reservation["event"] == "reserve"
        minimum = (
            len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
            + live.CHAT_OVERHEAD
        )
        assert reservation["input_bound_tokens"] >= minimum
        expected = 2 * (
            Decimal(reservation["input_bound_tokens"]) * Decimal("0.00001")
            + 2000 * Decimal("0.0001")
        )
        assert Decimal(reservation["bound_rub"]) == expected

    api.post_hook = check
    with live.LiveSession(ledger, key) as session:
        ask(session)


def test_cumulative_across_sessions_and_no_reset(setup):
    ledger, key, api = setup
    api.spent = Decimal(1000)
    with live.LiveSession(ledger, key) as session:
        ask(session)
    with live.LiveSession(ledger, key) as session:
        assert session.usage()["delta"]["requests"] == 0
        ask(session, "reviewer")
        usage = session.usage()
        assert usage["totals"]["rub"] == "0.2"
        assert usage["totals"]["requests"] == 2
        assert usage["delta"]["rub"] == "0.1"
        assert usage["delta"]["requests"] == 1
        assert usage["key_usage_rub"] == "1000.2"
        assert usage["budget_used_rub"] == "0.2"
        assert usage["remaining_rub"] == "24.8"


@pytest.mark.parametrize(
    "baseline", [Decimal("24.95"), Decimal(25), Decimal("1000.75")]
)
def test_historical_key_usage_does_not_consume_experiment_budget(setup, baseline):
    ledger, key, api = setup
    api.spent = baseline
    with live.LiveSession(ledger, key) as session:
        ask(session)
        usage = session.usage()
        assert usage["totals"]["requests"] == 1
        assert isinstance(usage["totals"]["rub"], str)
        assert Decimal(usage["totals"]["rub"]) == Decimal("0.1")
        assert Decimal(usage["delta"]["rub"]) == Decimal("0.1")
        assert usage["key_usage_rub"] == str(baseline + Decimal("0.1"))
        assert Decimal(usage["budget_used_rub"]) == Decimal("0.1")
        assert Decimal(usage["remaining_rub"]) == Decimal("24.9")
        assert not usage["unresolved"]
    assert api.posts == 1


def test_cumulative_bound_prevents_next_attempt(setup):
    ledger, key, api = setup
    # Synthetic completed history with a nonzero historical key baseline. Its
    # experiment charges leave 0.1 RUB, less than the next worst-case reserve.
    history = [
        {
            "event": "reserve",
            "id": 1,
            "before_rub": "1000",
            "bound_rub": "24.9",
            "input_bound_tokens": 2048,
            "max_completion_tokens": 2000,
        },
        {
            "event": "settle",
            "id": 1,
            "after_rub": "1024.9",
            "delta_rub": "24.9",
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
        },
    ]
    ledger.write_text(
        "".join(json.dumps(row) + "\n" for row in history), encoding="utf-8"
    )
    api.spent = Decimal("1024.9")
    with live.LiveSession(ledger, key) as session:
        assert session.usage()["remaining_rub"] == "0.1"
    with (
        live.LiveSession(ledger, key) as session,
        pytest.raises(live.LiveError, match="25 RUB"),
    ):
        ask(session)
    assert api.posts == 0
    assert [json.loads(line) for line in ledger.read_text().splitlines()] == history


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.pop("usage"),
        lambda r: r["usage"].pop("prompt_tokens"),
        lambda r: r["usage"].update(total_tokens=119),
        lambda r: r["usage"].update(completion_tokens=2001, total_tokens=2101),
        lambda r: r["usage"].update(prompt_tokens=True),
        lambda r: r["usage"]["completion_tokens_details"].update(reasoning_tokens=21),
        lambda r: r.update(provider="other-provider"),
        lambda r: r.update(model="other-model"),
    ],
)
def test_unreconciled_response_retains_reservation_across_restart(setup, change):
    ledger, key, api = setup
    api.spent = Decimal(1000)
    change(api.response)
    with live.LiveSession(ledger, key) as session:
        with pytest.raises(live.LiveError, match="not reconciled") as error:
            ask(session)
        assert "sensitive" not in str(error.value)
        assert session.usage()["unresolved"]
        assert Decimal(session.usage()["reserved_rub"]) > 0
        assert session.usage()["budget_used_rub"] == session.usage()["reserved_rub"]
        assert session.usage()["totals"]["total_tokens"] == 0
    records_before = len(api.records)
    with live.LiveSession(ledger, key) as session:
        with pytest.raises(live.LiveError, match="Unsettled"):
            ask(session)
        assert session.usage()["totals"]["requests"] == 1
        assert session.usage()["delta"]["requests"] == 0
    assert api.posts == 1
    assert len(api.records) == records_before  # Recovery cannot spend or read the key.


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["choices"][0].update(finish_reason="length"),
        lambda r: r["choices"][0]["message"].update(content="sensitive broken JSON"),
        lambda r: r["choices"][0]["message"].update(
            content='{"items": [], "items": []}'
        ),
        lambda r: r["choices"][0]["message"].update(content=[]),
        lambda r: r.update(choices=[]),
        lambda r: r.pop("choices"),
    ],
)
def test_schema_failure_settles_certain_billing_without_retry(
    setup, monkeypatch, change
):
    ledger, key, api = setup
    api.spent = Decimal(1000)
    change(api.response)
    synced = []
    fsync = os.fsync

    def track_sync(fd):
        result = fsync(fd)
        synced.append(fd)
        return result

    monkeypatch.setattr(live.os, "fsync", track_sync)
    with live.LiveSession(ledger, key) as session:
        syncs_before = len(synced)
        with pytest.raises(ValueError, match="Invalid model JSON") as error:
            ask(session)
        assert type(error.value) is ValueError
        assert "sensitive" not in str(error.value)
        assert len(synced) == syncs_before + 2  # Reserve and settlement before raising.
        usage = session.usage()
        assert not usage["unresolved"]
        assert usage["reserved_rub"] == "0"
        assert usage["charged_rub"] == "0.1"
        assert usage["remaining_rub"] == "24.9"
        assert usage["totals"]["settled_requests"] == 1
        assert usage["totals"]["total_tokens"] == 120
    assert api.posts == 1  # Schema failure must never trigger a paid retry.
    records_before = len(api.records)
    assert [json.loads(line)["event"] for line in ledger.read_text().splitlines()] == [
        "reserve",
        "settle",
    ]
    with live.LiveSession(ledger, key) as session:
        assert not session.usage()["unresolved"]
        assert session.usage()["totals"]["rub"] == "0.1"
        assert session.usage()["delta"]["rub"] == "0.0"
        assert session.usage()["delta"]["requests"] == 0
    assert len(api.records) == records_before


def test_settled_schema_failure_allows_next_explicit_call(setup):
    ledger, key, api = setup
    api.spent = Decimal(1000)
    api.response["choices"][0]["message"]["content"] = "invalid synthetic JSON"
    with live.LiveSession(ledger, key) as session:
        with pytest.raises(ValueError, match="Invalid model JSON"):
            ask(session)
        assert api.posts == 1
        assert not session.usage()["unresolved"]
        api.response = reply()
        assert ask(session, "factchecker") == {"items": []}
        assert session.usage()["totals"]["rub"] == "0.2"
        assert session.usage()["totals"]["settled_requests"] == 2
        assert session.usage()["remaining_rub"] == "24.8"
    assert api.posts == 2  # Only the two explicitly requested calls, no retry.


@pytest.mark.parametrize(
    "failure", ["timeout", "delayed", "overcharge", "missing_key_usage", "repricing"]
)
def test_fail_closed_after_paid_attempt(setup, monkeypatch, failure):
    ledger, key, api = setup
    real = api.__call__

    def request(method, path, **kwargs):
        if path == live.COMPLETIONS and failure == "timeout":
            api.posts += 1
            raise TimeoutError("sensitive-transcript-and-key")
        if api.posts and path == live.KEY_USAGE:
            if failure == "delayed":
                return {"data": {"usage": "0"}}
            if failure == "overcharge":
                return {"data": {"usage": "26"}}
            if failure == "missing_key_usage":
                return {"data": {}}
        if api.posts and path == live.ENDPOINTS and failure == "repricing":
            api.price["data"]["endpoints"][0]["pricing"]["completion"] = "0.001"
        return real(method, path, **kwargs)

    monkeypatch.setattr(live, "_api", request)
    with live.LiveSession(ledger, key) as session:
        with pytest.raises(live.LiveError) as error:
            ask(session)
        assert "sensitive" not in str(error.value)
        assert session.usage()["unresolved"]
        with pytest.raises(live.LiveError, match="Unsettled"):
            ask(session)
    assert api.posts == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e.update(status=1),
        lambda e: e.update(variable_pricings=[{}]),
        lambda e: e.update(currency="USD"),
        lambda e: e.update(context_length=2001),
        lambda e: e.update(max_completion_tokens=1000),
        lambda e: e.update(tag="other"),
        lambda e: e["pricing"].update(completion="NaN"),
        lambda e: e["pricing"].update(prompt="-1"),
        lambda e: e["pricing"].update(request="1"),
        lambda e: e["pricing_units"].update(prompt="million_tokens"),
        lambda e: e.update(supported_parameters=["response_format"]),
    ],
)
def test_unsafe_pricing_never_posts(setup, change):
    ledger, key, api = setup
    change(api.price["data"]["endpoints"][0])
    with (
        live.LiveSession(ledger, key) as session,
        pytest.raises(live.LiveError, match="cannot be bounded"),
    ):
        ask(session)
    assert api.posts == 0
    assert ledger.read_bytes() == b""


def test_disable_reasoning_only_when_supported(setup):
    ledger, key, api = setup
    api.price["data"]["endpoints"][0]["supported_parameters"].remove("reasoning")
    with live.LiveSession(ledger, key) as session:
        ask(session)
    assert "reasoning" not in api.records[2][2]


def test_key_usage_drift_blocks_before_post(setup):
    ledger, key, api = setup
    api.spent = Decimal(1000)
    with live.LiveSession(ledger, key) as session:
        ask(session)
    api.spent += Decimal("0.01")
    with (
        live.LiveSession(ledger, key) as session,
        pytest.raises(live.LiveError, match="drift"),
    ):
        ask(session)
    assert api.posts == 1


@pytest.mark.parametrize(
    "usage",
    [None, {}, {"data": {}}, {"data": {"usage": "NaN"}}, {"data": {"usage": -1}}],
)
def test_missing_before_usage_never_posts(setup, monkeypatch, usage):
    ledger, key, api = setup

    def request(method, path, **kwargs):
        return usage if path == live.KEY_USAGE else api(method, path, **kwargs)

    monkeypatch.setattr(live, "_api", request)
    with (
        live.LiveSession(ledger, key) as session,
        pytest.raises(live.LiveError, match="RUB key usage"),
    ):
        ask(session)
    assert api.posts == 0


def test_session_os_lock_prevents_double_spend(setup):
    ledger, key, api = setup
    errors = []

    def contender():
        try:
            with live.LiveSession(ledger, key):
                errors.append("unexpected lock acquired")
        except live.LiveError:
            errors.append("locked")

    with live.LiveSession(ledger, key):
        worker = threading.Thread(target=contender)
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive()
        assert errors == ["locked"]
    assert api.posts == 0


def test_parallel_agent_calls_serialize_accounting(setup):
    ledger, key, api = setup

    async def run(session):
        return await asyncio.gather(
            session.ask("analyst", {"call": {}, "feedback": []}),
            session.ask("factchecker", {"call": {}, "feedback": []}),
        )

    with live.LiveSession(ledger, key) as session:
        assert asyncio.run(run(session)) == [{"items": []}, {"items": []}]
        assert session.usage()["totals"]["requests"] == 2
    assert [json.loads(line)["event"] for line in ledger.read_text().splitlines()] == [
        "reserve",
        "settle",
        "reserve",
        "settle",
    ]
    assert api.posts == 2


def test_public_analyze_accepts_session_ask(setup):
    ledger, key, api = setup
    call = {
        "words": [
            {
                "id": 0,
                "text": "Синтетический пример",
                "speaker": "operator",
                "start_ms": 0,
                "end_ms": 100,
            }
        ],
        "policy_version": "p1",
        "policy_prompt": "Отвечать по существу.",
        "snapshot_id": "s1",
        "conditions": {},
    }

    def answer(body):
        payload = json.loads(body["messages"][1]["content"])
        assert payload["call"] == call
        result = (
            {"decisions": [], "requests": []} if "history" in payload else {"items": []}
        )
        api.response["choices"][0]["message"]["content"] = json.dumps(result)

    async def unused(payload):
        raise AssertionError("No evidence lookup expected for empty candidates")

    api.post_hook = answer
    with live.LiveSession(ledger, key) as session:
        result = asyncio.run(analyze(call, ask=session.ask, policy=unused, fact=unused))
        assert result["rounds"] == 1
        assert result["call"] == call
        assert result["findings"] == []
        assert result["pending"] == []
        assert session.usage()["delta"]["requests"] == 3
    assert api.posts == 3


PROCESS_PROBE = """
import os
import sys
from pathlib import Path
from experiments.block3_eval import live

def forbidden(*args, **kwargs):
    raise AssertionError('No key reads or network in the process probe')

live._api = forbidden
live._load_key = forbidden
ledger, mode = Path(sys.argv[1]), sys.argv[2]
try:
    with live.LiveSession(ledger, ledger.parent / 'nonexistent-synthetic-key') as session:
        if mode == 'crash':
            session._append({
                'event': 'reserve', 'id': 1, 'before_rub': '0', 'bound_rub': '1',
                'input_bound_tokens': 2048, 'max_completion_tokens': 2000,
            })
            os._exit(0)
        raise AssertionError('Concurrent session unexpectedly acquired the ledger')
except live.LiveError:
    if mode == 'locked':
        sys.exit(0)
    raise
"""


def test_os_lock_is_cross_process(setup):
    ledger, key, api = setup
    with live.LiveSession(ledger, key):
        result = subprocess.run(
            [sys.executable, "-B", "-c", PROCESS_PROBE, str(ledger), "locked"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    assert not api.records


def test_process_crash_leaves_reserve_and_releases_os_lock(setup, monkeypatch):
    ledger, key, api = setup
    result = subprocess.run(
        [sys.executable, "-B", "-c", PROCESS_PROBE, str(ledger), "crash"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    def forbidden(*args, **kwargs):
        raise AssertionError("Crash recovery must not read the key")

    monkeypatch.setattr(live, "_load_key", forbidden)
    with live.LiveSession(ledger, key) as session:
        usage = session.usage()
        assert usage["reserved_rub"] == "1"
        assert usage["budget_used_rub"] == "1"
        assert usage["remaining_rub"] == "24"
        assert usage["unresolved"]
        with pytest.raises(live.LiveError, match="Unsettled"):
            ask(session)
    assert not api.records


@pytest.mark.parametrize(
    "text", ['{"event":"reserve"}', "{}\n", '{"event":"settle"}\n', "not-json\n"]
)
def test_corrupt_or_torn_ledger_never_spends(setup, text):
    ledger, key, api = setup
    ledger.write_text(text)
    with pytest.raises(live.LiveError, match="Ledger"), live.LiveSession(ledger, key):
        pytest.fail("Invalid ledger accepted")
    assert api.posts == 0


def test_ledger_write_failure_never_posts(setup, monkeypatch):
    ledger, key, api = setup
    with live.LiveSession(ledger, key) as session:

        def failed(fd):
            raise OSError("sensitive local path")

        monkeypatch.setattr(live.os, "fsync", failed)
        with pytest.raises(live.LiveError, match="durability"):
            ask(session)
        assert session.usage()["unresolved"]
        with pytest.raises(live.LiveError, match="blocked"):
            ask(session)
    assert api.posts == 0


@pytest.mark.parametrize(
    "literal",
    [
        "ROUTERAI_API_KEY=$(echo secret)",
        'ROUTERAI_API_KEY="unterminated',
        "ROUTERAI_API_KEY=a\nROUTERAI_API_KEY=b",
        "OTHER=synthetic-offline-key",
        "ROUTERAI_API_KEY=",
    ],
)
def test_key_parser_is_literal_lazy_and_sanitized(setup, literal):
    ledger, key, api = setup
    key.write_text(literal)
    with live.LiveSession(ledger, key) as session:
        assert not api.records
        with pytest.raises(
            live.LiveError, match="Key file unavailable or invalid"
        ) as error:
            ask(session)
        assert "secret" not in str(error.value)
    assert not api.records


def test_cannot_use_key_file_as_ledger(setup):
    _, key, api = setup
    before = key.read_bytes()
    with pytest.raises(live.LiveError), live.LiveSession(key, key):
        pytest.fail("Key file must never be writable as a ledger")
    assert key.read_bytes() == before
    assert not api.records


@pytest.mark.parametrize(
    "role,payload", [("bad-sensitive-role", {}), ("analyst", {"x": float("nan")})]
)
def test_bad_input_is_sanitized_before_key_or_network(setup, role, payload):
    ledger, key, api = setup
    with live.LiveSession(ledger, key) as session:
        with pytest.raises(live.LiveError, match="Invalid analysis") as error:
            asyncio.run(session.ask(role, payload))
        assert "sensitive" not in str(error.value)
    assert not api.records


def test_actual_http_client_pins_origin_no_redirects_or_retries(monkeypatch):
    calls = []

    class Response:
        status = 302

        def read(self, amount):
            pytest.fail("Redirect body must not be processed")

    class Connection:
        def __init__(self, host, **kwargs):
            calls.append((host, kwargs))

        def request(self, method, path, *, body, headers):
            calls.append((method, path, headers))

        def getresponse(self):
            return Response()

        def close(self):
            calls.append("closed")

    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.invalid:80")
    monkeypatch.setattr(live.http.client, "HTTPSConnection", Connection)
    with pytest.raises(live.LiveError, match="no retry"):
        live._api("GET", live.KEY_USAGE, key="synthetic-offline-key")
    assert calls == [
        ("routerai.ru", {"port": 443, "timeout": 100}),
        (
            "GET",
            "/api/v1/key",
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer synthetic-offline-key",
            },
        ),
        "closed",
    ]
    for path in ("https://evil.invalid", "//evil.invalid", "/api/v1/other"):
        with pytest.raises(live.LiveError, match="Disallowed"):
            live._api("GET", path, key="synthetic-offline-key")
    with pytest.raises(live.LiveError, match="Disallowed"):
        live._api("GET", live.ENDPOINTS, key="synthetic-offline-key")
    assert len(calls) == 3
