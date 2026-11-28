"""Public CLI acceptance: SPEC v1.3, real HTTP only to a disposable loopback server."""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread, current_thread

import pytest
from test_block3_contract import call_data, decision, item, review

GPT_MODEL = "gpt-4o-mini"
GPT_KEY = "synthetic-block3-wire-key-not-a-credential"
GPT_PATH = "/v1/chat/completions"
ANALYST_REQUEST = {
    "role": "analyst",
    "question": "Проверь правило подтверждения адреса",
    "spans": [[5, 9]],
}
FACT_REQUEST = {
    "role": "factchecker",
    "question": "Проверь обещание доставки по снимку",
    "spans": [[14, 14]],
}
POLICY_ITEM = item("wire-policy", policy_question="Нужно ли подтверждать адрес?")
FACT_ITEM = item("wire-fact", "factual")
POLICY_REPLY = {
    "verdict": "noncompliant",
    "reason": "Правило адреса нарушено",
    "rule": "address-rule-17",
    "policy_version": "rules-v17",
}
FACT_REPLY = {
    "verdict": "no",
    "source": "catalog-42:delivery",
    "snapshot_id": "catalog-42",
}

# Guard the real subprocess transport, not production implementation details.
# Even a mistaken default endpoint or proxy cannot escape this one loopback port.
WIRE_BOOTSTRAP = """
import runpy
import socket
import sys
import threading

input_path, port = sys.argv[1], int(sys.argv[2])
connect = socket.socket.connect
connect_ex = socket.socket.connect_ex
getaddrinfo = socket.getaddrinfo
socketpair = socket.socketpair
pair_context = threading.local()

def allowed(host, requested_port):
    if isinstance(host, bytes):
        host = host.decode('ascii')
    # Windows implements asyncio's private wakeup socketpair over loopback TCP.
    # Permit only its synchronous construction, never an external destination.
    if getattr(pair_context, 'active', False):
        return host in ('127.0.0.1', '::1')
    return host == '127.0.0.1' and str(requested_port) == str(port)

def guarded_socketpair(*args, **kwargs):
    pair_context.active = True
    try:
        return socketpair(*args, **kwargs)
    finally:
        pair_context.active = False

def guarded_connect(sock, address):
    if not isinstance(address, tuple) or not allowed(address[0], address[1]):
        raise AssertionError('BLOCK3_TEST_FORBIDDEN_NETWORK')
    return connect(sock, address)

def guarded_connect_ex(sock, address):
    if not isinstance(address, tuple) or not allowed(address[0], address[1]):
        raise AssertionError('BLOCK3_TEST_FORBIDDEN_NETWORK')
    return connect_ex(sock, address)

def guarded_getaddrinfo(host, requested_port, *args, **kwargs):
    if not allowed(host, requested_port):
        raise AssertionError('BLOCK3_TEST_FORBIDDEN_NETWORK')
    return getaddrinfo(host, requested_port, *args, **kwargs)

def no_datagrams(*args, **kwargs):
    raise AssertionError('BLOCK3_TEST_FORBIDDEN_NETWORK')

socket.socket.connect = guarded_connect
socket.socket.connect_ex = guarded_connect_ex
socket.getaddrinfo = guarded_getaddrinfo
socket.socket.sendto = no_datagrams
socket.socketpair = guarded_socketpair
sys.argv = ['core.block3', input_path]
runpy.run_module('core.block3', run_name='__main__')
"""


class WireScenario:
    """Schedule by public round order, never by guessed prompt wording.

    Both first workers return empty lists. The reviewer then targets analyst and
    factchecker in turn, so their replies are distinguishable independently of
    request arrival order and role names inside system instructions.
    """

    def __init__(self, redirect=None, *, delay_path=None, gpt_content=None):
        self.redirect = redirect
        self.delay_path = delay_path
        self.gpt_content = gpt_content
        self.delay_started = Event()
        self.release_reply = Event()
        self.delayed_threads = []
        self.records = []
        self.errors = []
        self.gpt_count = 0
        self.review_count = 0
        self.lock = Lock()

    def answer(self, path, body):
        if path == "/policy":
            return POLICY_REPLY
        if path == "/fact":
            return FACT_REPLY
        assert path == GPT_PATH, f"Unexpected endpoint {path}"
        messages = body["messages"]
        users = [message for message in messages if message["role"] == "user"]
        assert len(users) == 1
        payload = json.loads(users[0]["content"])
        assert isinstance(payload, dict)
        assert payload["call"] == call_data()
        index = self.gpt_count
        self.gpt_count += 1
        assert index < 7, "Unexpected extra GPT invocation"
        if index in {2, 4, 6}:
            assert self.review_count < 3, "Unexpected extra reviewer invocation"
            requests = [[ANALYST_REQUEST], [FACT_REQUEST], []][self.review_count]
            self.review_count += 1
            answer = review(
                *(decision([candidate["id"]]) for candidate in payload["items"]),
                requests=requests,
            )
        elif index < 2:
            assert payload["feedback"] == []
            answer = {"items": []}
        elif index == 3:
            assert payload["feedback"] == [ANALYST_REQUEST]
            answer = {"items": [POLICY_ITEM]}
        else:
            assert payload["feedback"] == [FACT_REQUEST]
            answer = {"items": [FACT_ITEM]}
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": (
                            json.dumps(answer, ensure_ascii=False)
                            if self.gpt_content is None
                            else self.gpt_content
                        ),
                    }
                }
            ]
        }


@contextmanager
def loopback_wire(redirect=None, *, delay_path=None, gpt_content=None):
    scenario = WireScenario(redirect, delay_path=delay_path, gpt_content=gpt_content)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                assert 0 < size < 1024 * 1024
                raw = self.rfile.read(size)
                body = json.loads(raw.decode("utf-8"))
                with scenario.lock:
                    scenario.records.append(
                        {
                            "method": self.command,
                            "path": self.path,
                            "headers": dict(self.headers.items()),
                            "body": body,
                        }
                    )
                    if self.path == scenario.redirect:
                        self.send_response(307)
                        self.send_header("Location", "/redirect-trap")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    response = scenario.answer(self.path, body)
                    if self.path == scenario.delay_path:
                        scenario.delayed_threads.append(current_thread())
                if self.path == scenario.delay_path:
                    scenario.delay_started.set()
                    # Hold a valid reply until the subprocess has finished. A
                    # working transport timeout must fire before this release;
                    # no sleep race or narrow elapsed-time assertion is needed.
                    assert scenario.release_reply.wait(timeout=25), (
                        "Delayed reply was not released"
                    )
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
            except (AssertionError, KeyError, TypeError, ValueError, OSError) as exc:
                if self.path == scenario.delay_path and isinstance(
                    exc, ConnectionError
                ):
                    return  # Expected when sending the late reply to a timed-out client.
                with scenario.lock:
                    scenario.errors.append(f"{type(exc).__name__}: {exc}")
                self.send_error(500, "Invalid acceptance-test request")

        def do_GET(self):
            with scenario.lock:
                scenario.errors.append(f"Unexpected GET {self.path}")
            self.send_error(405)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield scenario, server.server_address[1]
    finally:
        scenario.release_reply.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive(), "Loopback HTTP server failed to stop"
        for delayed_thread in scenario.delayed_threads:
            delayed_thread.join(timeout=5)
            assert not delayed_thread.is_alive(), (
                "Delayed response handler failed to stop"
            )


def run_wire_cli(
    input_path, port, model=GPT_MODEL, *, bootstrap=WIRE_BOOTSTRAP, timeout_seconds=None
):
    # Whitelist OS/runtime variables, never inherit deployment keys or proxies.
    env = {
        name: value
        for name, value in os.environ.items()
        if name.upper()
        in {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP"}
    }
    base = f"http://127.0.0.1:{port}"
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "NO_PROXY": "127.0.0.1",
            "BLOCK3_GPT_URL": base + GPT_PATH,
            "BLOCK3_GPT_MODEL": model,
            "BLOCK3_GPT_KEY": GPT_KEY,
            "BLOCK3_POLICY_URL": base + "/policy",
            "BLOCK3_FACT_URL": base + "/fact",
        }
    )
    if timeout_seconds is not None:
        env["BLOCK3_TIMEOUT_SECONDS"] = timeout_seconds
    result = subprocess.run(
        [sys.executable, "-B", "-c", bootstrap, str(input_path), str(port)],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert "BLOCK3_TEST_FORBIDDEN_NETWORK" not in result.stdout + result.stderr
    assert GPT_KEY not in result.stdout + result.stderr
    return result


def write_call(tmp_path):
    path = tmp_path / "CALL.json"
    path.write_text(json.dumps(call_data(), ensure_ascii=False), encoding="utf-8")
    return path


def assert_key_isolation(records):
    gpt_requests = [record for record in records if record["path"] == GPT_PATH]
    assert gpt_requests, "No actual GPT HTTP request observed"
    for record in records:
        if record["path"] == GPT_PATH:
            assert any(GPT_KEY in value for value in record["headers"].values())
            assert GPT_KEY not in json.dumps(record["body"])
        else:
            assert GPT_KEY not in json.dumps(record), "GPT key leaked to a tool URL"


def assert_no_success_report(stdout):
    # Permit an error JSON document or diagnostics, but never a success report,
    # even when a buggy CLI prefixes that report with a log line.
    decoder = json.JSONDecoder()
    for offset, character in enumerate(stdout):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(stdout[offset:])
        except json.JSONDecodeError:
            continue
        assert not (
            isinstance(value, dict)
            and {"call", "rounds", "history", "findings", "recommendations", "pending"}
            <= value.keys()
        ), "Failure emitted a success report"


def assert_positive_timeout_control(input_path):
    with loopback_wire() as (scenario, port):
        result = run_wire_cli(input_path, port, timeout_seconds="2.5")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["rounds"] == 3
    assert len(report["findings"]) == 2
    assert report["pending"] == report["recommendations"] == []
    assert scenario.errors == []
    assert {record["path"] for record in scenario.records} == {
        GPT_PATH,
        "/policy",
        "/fact",
    }
    assert_key_isolation(scenario.records)


def test_cli_guard_supports_windows_asyncio_without_opening_other_destinations():
    probe = """
import asyncio
asyncio.run(asyncio.sleep(0))

# Replace native fallbacks before negative probes: no real connection or DNS
# occurs even if the guard itself regresses.
def unexpected_fallback(*args, **kwargs):
    raise AssertionError('Guard delegated an unauthorized destination')

connect = connect_ex = getaddrinfo = unexpected_fallback
for host, requested_port in [('192.0.2.1', 80), ('127.0.0.1', 2)]:
    for operation in (
        lambda: guarded_connect(None, (host, requested_port)),
        lambda: guarded_connect_ex(None, (host, requested_port)),
        lambda: guarded_getaddrinfo(host, requested_port),
    ):
        try:
            operation()
        except AssertionError as exc:
            assert str(exc) == 'BLOCK3_TEST_FORBIDDEN_NETWORK'
        else:
            raise AssertionError('Guard accepted an unauthorized destination')
"""
    bootstrap = WIRE_BOOTSTRAP.replace(
        "runpy.run_module('core.block3', run_name='__main__')", probe
    )
    result = run_wire_cli(Path("unused"), 1, bootstrap=bootstrap)
    assert result.returncode == 0, result.stderr


def test_cli_help_is_runnable_without_credentials_or_network():
    # Run through the module boundary, without guessing undocumented flag names.
    bootstrap = """
import os
import runpy
import socket
import sys

def offline(*args, **kwargs):
    raise AssertionError('CLI help attempted network access')

socket.socket.connect = offline
socket.socket.connect_ex = offline
socket.create_connection = offline
socket.getaddrinfo = offline
for name in list(os.environ):
    if any(marker in name.upper() for marker in ('TOKEN', 'SECRET', 'API_KEY', 'PASSWORD')):
        os.environ.pop(name)
sys.argv = ['core.block3', '--help']
runpy.run_module('core.block3', run_name='__main__')
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", bootstrap],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip(), "--help must print usage information"
    assert "Traceback" not in result.stderr


def test_cli_real_loopback_posts_gpt_policy_fact_and_preserves_utf8(tmp_path):
    input_path = write_call(tmp_path)
    with loopback_wire() as (scenario, port):
        result = run_wire_cli(input_path, port)
    assert result.returncode == 0, result.stderr
    assert scenario.errors == []
    # json.loads rejects extra stdout log lines or concatenated report objects.
    report = json.loads(result.stdout)
    assert report["call"] == call_data()
    assert report["rounds"] == 3
    assert report["recommendations"] == report["pending"] == []
    assert {entry["category"] for entry in report["findings"]} == {"logical", "factual"}
    assert len(report["findings"]) == 2
    assert len(report["history"]) == 3
    assert_key_isolation(scenario.records)
    gpt_requests = [record for record in scenario.records if record["path"] == GPT_PATH]
    assert len(gpt_requests) == 7
    assert {record["path"] for record in scenario.records} == {
        GPT_PATH,
        "/policy",
        "/fact",
    }
    worker_feedback = []
    worker_systems = []
    reviewer_payloads = []
    targeted_systems = {}
    gpt_index = 0
    for record in scenario.records:
        assert record["method"] == "POST"
        headers = {name.lower(): value for name, value in record["headers"].items()}
        assert "application/json" in headers["content-type"].lower()
        body = record["body"]
        if record["path"] == "/policy":
            assert body["call"] == call_data()
            assert body["spans"] == POLICY_ITEM["spans"]
            assert body["question"] == POLICY_ITEM["policy_question"]
            assert body["policy_version"] == call_data()["policy_version"]
        elif record["path"] == "/fact":
            assert body["claim"] == FACT_ITEM["claim"]
            assert body["spans"] == FACT_ITEM["spans"]
            assert body["quote"] == "Доставка завтра."
            assert body["conditions"] == call_data()["conditions"]
            assert body["snapshot_id"] == call_data()["snapshot_id"]
        else:
            assert body["model"] == GPT_MODEL
            systems = [
                message["content"]
                for message in body["messages"]
                if message["role"] == "system"
            ]
            assert systems and all(
                isinstance(text, str) and text.strip() for text in systems
            )
            system = "\n".join(systems)
            users = [
                message["content"]
                for message in body["messages"]
                if message["role"] == "user"
            ]
            assert len(users) == 1
            payload = json.loads(users[0])
            assert payload["call"] == call_data()
            if gpt_index in {2, 4, 6}:
                reviewer_payloads.append(payload)
                targeted_systems["reviewer"] = system
            else:
                worker_feedback.append(payload["feedback"])
                if not payload["feedback"]:
                    worker_systems.append(system)
                else:
                    targeted_systems[payload["feedback"][0]["role"]] = system
            gpt_index += 1
    assert worker_feedback[:2] == [[], []]
    assert worker_feedback[2:] == [[ANALYST_REQUEST], [FACT_REQUEST]]
    assert len(set(worker_systems)) == 2, (
        "Initial worker instructions are not role-specific"
    )
    assert len(set(targeted_systems.values())) == 3, (
        "All roles received identical system instructions"
    )
    assert [len(payload["history"]) for payload in reviewer_payloads] == [0, 1, 2]
    assert reviewer_payloads[0]["items"] == []
    assert {entry["id"] for entry in reviewer_payloads[-1]["items"]} == {
        "wire-policy",
        "wire-fact",
    }
    for proposal, kind, reply in [
        (POLICY_ITEM, "policy", POLICY_REPLY),
        (FACT_ITEM, "fact", FACT_REPLY),
    ]:
        candidate = next(
            entry
            for entry in reviewer_payloads[-1]["items"]
            if entry["id"] == proposal["id"]
        )
        for name, value in proposal.items():
            assert candidate[name] == value
        evidence = [entry for entry in candidate["evidence"] if entry["kind"] == kind]
        assert evidence and all(entry["status"] == "ok" for entry in evidence)
        for entry in evidence:
            for name, value in reply.items():
                assert entry[name] == value


@pytest.mark.parametrize("model", ["claude-3-5-sonnet", "llama-3.3-70b"])
def test_cli_rejects_non_gpt_configuration_without_sending_it(model, tmp_path):
    input_path = write_call(tmp_path)
    with loopback_wire() as (scenario, port):
        # A valid control prevents missing-module/argument failures from making
        # this negative acceptance test spuriously green on the baseline.
        control = run_wire_cli(input_path, port)
        assert control.returncode == 0, control.stderr
        assert json.loads(control.stdout)["rounds"] == 3
        assert scenario.errors == []
        before = len(scenario.records)
        rejected = run_wire_cli(input_path, port, model=model)
    assert rejected.returncode != 0, "Non-GPT configuration was accepted"
    assert scenario.records[before:] == [], (
        "Invalid configuration reached an HTTP endpoint"
    )
    assert scenario.errors == []


@pytest.mark.parametrize("redirect_path", [GPT_PATH, "/policy", "/fact"])
def test_cli_never_follows_gpt_or_tool_redirects(redirect_path, tmp_path):
    with loopback_wire(redirect=redirect_path) as (scenario, port):
        result = run_wire_cli(write_call(tmp_path), port)
    assert any(record["path"] == redirect_path for record in scenario.records), (
        "Redirecting endpoint was not exercised"
    )
    assert not any(record["path"] == "/redirect-trap" for record in scenario.records)
    assert scenario.errors == []
    assert_key_isolation(scenario.records)
    if redirect_path == GPT_PATH:
        assert result.returncode != 0, "GPT redirect must not become a clean report"
    else:
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        candidate_id = "wire-policy" if redirect_path == "/policy" else "wire-fact"
        assert any(candidate_id in entry["ids"] for entry in report["pending"])
        assert all(candidate_id not in entry["ids"] for entry in report["findings"])
        candidates = report["history"][-1]["items"]
        candidate = next(entry for entry in candidates if entry["id"] == candidate_id)
        kind = "policy" if redirect_path == "/policy" else "fact"
        assert any(
            entry["kind"] == kind and entry["status"] == "unavailable"
            for entry in candidate["evidence"]
        )


@pytest.mark.parametrize("delay_path", [GPT_PATH, "/policy", "/fact"])
def test_cli_configured_timeout_for_delayed_gpt_and_tools(delay_path, tmp_path):
    input_path = write_call(tmp_path)
    assert_positive_timeout_control(input_path)
    with loopback_wire(delay_path=delay_path) as (scenario, port):
        result = run_wire_cli(input_path, port, timeout_seconds="2")
    assert scenario.delay_started.is_set(), "Delayed endpoint was never reached"
    assert scenario.errors == []
    assert_key_isolation(scenario.records)
    if delay_path == GPT_PATH:
        assert result.returncode != 0, "GPT timeout was silently accepted"
        assert_no_success_report(result.stdout)
        return

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    candidate_id = "wire-policy" if delay_path == "/policy" else "wire-fact"
    other_id = "wire-fact" if delay_path == "/policy" else "wire-policy"
    assert report["call"] == call_data()
    assert report["recommendations"] == []
    assert len(report["pending"]) == 1
    assert report["pending"][0]["ids"] == [candidate_id]
    assert len(report["findings"]) == 1
    assert report["findings"][0]["ids"] == [other_id]
    last_round = report["history"][-1]
    assert any(
        candidate_id in entry["ids"] and entry["status"] == "accept"
        for entry in last_round["decisions"]
    ), "The fake reviewer must accept, leaving evidence enforcement to code"
    candidate = next(
        entry for entry in last_round["items"] if entry["id"] == candidate_id
    )
    kind = "policy" if delay_path == "/policy" else "fact"
    evidence = [entry for entry in candidate["evidence"] if entry["kind"] == kind]
    assert evidence and all(entry["status"] == "unavailable" for entry in evidence)


@pytest.mark.parametrize(
    "timeout_seconds", ["0", "-1", "nan", "inf", "-inf", "not-a-number"]
)
def test_cli_timeout_configuration_must_be_positive_and_finite(
    timeout_seconds, tmp_path
):
    input_path = write_call(tmp_path)
    assert_positive_timeout_control(input_path)
    with loopback_wire() as (scenario, port):
        result = run_wire_cli(input_path, port, timeout_seconds=timeout_seconds)
    assert result.returncode != 0, "Invalid timeout configuration was accepted"
    assert_no_success_report(result.stdout)
    assert scenario.records == [], "Invalid timeout reached an HTTP endpoint"
    assert scenario.errors == []


@pytest.mark.parametrize("invalid_input", ["json-syntax", "call-schema"])
def test_cli_invalid_json_file_or_call_never_emits_success(invalid_input, tmp_path):
    input_path = write_call(tmp_path)
    assert_positive_timeout_control(input_path)
    if invalid_input == "json-syntax":
        contents = '{"words": [invalid JSON'
    else:
        call = call_data()
        call["words"] = []
        contents = json.dumps(call, ensure_ascii=False)
    input_path.write_text(contents, encoding="utf-8")
    with loopback_wire() as (scenario, port):
        result = run_wire_cli(input_path, port, timeout_seconds="2")
    assert result.returncode != 0, "Invalid file/input was accepted"
    assert_no_success_report(result.stdout)
    assert scenario.records == [], "Invalid input was sent to a model or tool"
    assert scenario.errors == []


@pytest.mark.parametrize("content", ['{"items": [broken JSON', "[]"])
def test_cli_invalid_gpt_choices_content_fails_explicitly(content, tmp_path):
    input_path = write_call(tmp_path)
    assert_positive_timeout_control(input_path)
    with loopback_wire(gpt_content=content) as (scenario, port):
        result = run_wire_cli(input_path, port, timeout_seconds="2")
    assert result.returncode != 0, "Invalid GPT choices content was silently accepted"
    assert_no_success_report(result.stdout)
    assert scenario.errors == []
    assert_key_isolation(scenario.records)
    assert {record["path"] for record in scenario.records} == {GPT_PATH}
