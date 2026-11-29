"""Deterministic RouterAI/budget regressions: synthetic HTTP, isolated SQLite.

No application startup, actual credentials, default service ledger or network.
The HTTP-503 check calls the real route handler with in-memory form/audio seams;
it is an exception-mapping check, not a multipart/server integration test.
"""

import copy
import io
import json
import socket
import sqlite3
from contextlib import asynccontextmanager, closing
from types import SimpleNamespace

import httpx
import pytest

from core.block2 import text_backend as backend
from core.block2.errors import InvalidInput, NotConfigured, UpstreamFailure
from experiments.block2.text import validate_row

TEST_KEY = "nonsense-offline-test-key-not-a-real-credential"
SERVICE_TOKEN = "nonsense-offline-service-token"
PRIOR_USAGE = "3.9377475368517"
PRIOR_NANO = 3_937_747_537  # Round UP, never discard fractional nanorubles.
RESERVE_NANO = 1_179_648_000  # 2 * 32768 * (0.000004 + 0.000014) RUB.
COST_RUB = 0.012345678
COST_NANO = 12_345_678


def transcript(count=2):
    return [
        {
            "id": f"turn-{index}",
            "role": "operator" if index % 2 == 0 else "customer",
            "text": f"Synthetic factual statement {index}.",
            "start_ms": index * 100,
            "end_ms": index * 100 + 99,
        }
        for index in range(count)
    ]


def ledger_state(directory):
    path = directory / "text-budget.sqlite3"
    assert path.is_file(), "The reservation must be durable before POST"
    with closing(sqlite3.connect(path)) as db:
        budget = db.execute("SELECT accounted, halted FROM budget").fetchone()
        pending = db.execute("SELECT amount FROM reservations ORDER BY id").fetchall()
    return budget, [row[0] for row in pending]


class RouterFixture:
    def __init__(self, directory):
        self.directory = directory
        self.usage = "0.18"
        self.cost = COST_RUB
        self.requests = []
        self.posts = []
        self.before_post = []
        self.currency_at = None
        self.transform = None
        self.timeout = False
        self.endpoints = [
            {
                "tag": "darkbloom",
                "status": 0,
                "context_length": 32768,
                "max_completion_tokens": 32768,
                "pricing": {"prompt": "0.000004", "completion": "0.000014"},
                "pricing_units": {"prompt": "token", "completion": "token"},
                "supported_parameters": ["reasoning"],
            }
        ]

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle), trust_env=False)

    def handle(self, request):
        assert request.url.scheme == "https"
        assert request.url.host == "routerai.ru"
        assert not request.url.query
        assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
        assert all(value > 0 for value in request.extensions["timeout"].values())
        self.requests.append((request.method, request.url.path))
        if request.method == "GET":
            if request.url.path == "/api/v1/models/z-ai/glm-5.3-flash/endpoints":
                data = {"endpoints": copy.deepcopy(self.endpoints)}
                phase = "metadata"
            else:
                assert request.url.path == "/api/v1/key"
                data, phase = {"usage": self.usage}, "key"
            if self.currency_at == phase:
                data["currency"] = "USD"
            return httpx.Response(200, json={"data": data})

        assert request.method == "POST"
        assert request.url.path == "/api/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "z-ai/glm-5.3-flash"
        assert body["provider"] == {"only": ["darkbloom"], "allow_fallbacks": False}
        assert body["stream"] is False
        assert [item["role"] for item in body["messages"]] == ["system", "user"]
        assert body["messages"][0]["content"] == backend.PROMPT
        payload = json.loads(body["messages"][1]["content"])
        assert 1 <= len(payload["targets"]) <= 8
        self.posts.append(payload)
        self.before_post.append(ledger_state(self.directory))
        if self.timeout:
            raise httpx.ReadTimeout(
                "synthetic private upstream detail", request=request
            )
        judgments = [
            {"id": row["id"], "text_score": 0, "basis": "factual", "quote": row["text"]}
            for row in payload["targets"]
        ]
        envelope = {
            "model": "z-ai/glm-5.3-flash",
            "provider": "darkbloom",
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(judgments)}}
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 100,
                "total_tokens": 200,
                "cost": self.cost,
            },
        }
        if self.currency_at == "completion":
            envelope["currency"] = "USD"
        elif self.currency_at == "receipt":
            envelope["usage"]["currency"] = "USD"
        if self.transform is not None:
            self.transform(envelope, judgments, len(self.posts))
        return httpx.Response(200, json=envelope)


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Budget tests must never open sockets or resolve DNS")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture
def router(tmp_path, monkeypatch):
    # Substitute only this module's os reference: do not even read real key values.
    monkeypatch.setattr(
        backend,
        "os",
        SimpleNamespace(
            environ={"ROUTERAI_API_KEY": TEST_KEY, "BLOCK2_STATE_DIR": str(tmp_path)}
        ),
    )
    return RouterFixture(tmp_path)


def test_prior_key_usage_denied_before_post_and_maps_to_503(router, monkeypatch):
    from starlette.datastructures import FormData, UploadFile

    from api import block2 as api

    router.usage = PRIOR_USAGE
    assert PRIOR_NANO + RESERVE_NANO > 5_000_000_000
    with router.client() as client:
        with pytest.raises(NotConfigured, match="5 RUB"):
            backend.score_text(transcript(), client=client)
        assert router.posts == []
        assert ledger_state(router.directory) == ((PRIOR_NANO, 0), [])

        # Exercise the actual service -> backend -> NotConfigured -> HTTP 503 path.
        # Only acoustic inference, form parsing and thread dispatch are substituted.
        monkeypatch.setattr(
            api, "os", SimpleNamespace(getenv=lambda name, default="": SERVICE_TOKEN)
        )
        monkeypatch.setattr(
            api.service,
            "score_text",
            lambda rows: backend.score_text(rows, client=client),
        )
        monkeypatch.setattr(
            api.service,
            "analyze_audio",
            lambda audio, rows, layout, **kwargs: {
                "segments": {
                    row["id"]: {"scores": None, "reason": "synthetic_no_audio"}
                    for row in rows
                },
                "model_versions": {},
            },
        )

        async def inline(function, *args):
            return function(*args)

        with io.BytesIO(b"synthetic-audio-not-decoded") as audio:
            upload = UploadFile(audio)

            async def read_audio(size=-1):
                return audio.read(size)

            monkeypatch.setattr(upload, "read", read_audio)
            form = FormData({"audio": upload, "transcript": json.dumps(transcript())})

            @asynccontextmanager
            async def in_memory_form(self, **kwargs):
                yield form

            monkeypatch.setattr(api, "run_in_threadpool", inline)
            monkeypatch.setattr(api.Request, "form", in_memory_form)
            request = api.Request(
                {
                    "type": "http",
                    "headers": [(b"authorization", f"Bearer {SERVICE_TOKEN}".encode())],
                }
            )
            coroutine = api.analyze(request)
            try:
                # All awaited seams complete inline: no event loop/socketpair needed.
                with pytest.raises(api.HTTPException) as caught:
                    coroutine.send(None)
                assert caught.value.status_code == 503
            finally:
                coroutine.close()
        assert router.posts == []
        assert ledger_state(router.directory) == ((PRIOR_NANO, 0), [])


def test_happy_path_batches_context_and_reconciles_cost_as_rub(router):
    rows = transcript(9)
    original = copy.deepcopy(rows)
    with router.client() as client:
        result = backend.score_text(rows, client=client)
        assert not client.is_closed, "Injected clients remain caller-owned"
    assert rows == original
    assert set(result) == {row["id"] for row in rows}
    assert [len(post["targets"]) for post in router.posts] == [8, 1]
    assert [row["id"] for row in router.posts[0]["context"]] == ["turn-8"]
    assert [row["id"] for row in router.posts[1]["context"]] == ["turn-7"]
    for row in rows:
        assert (
            validate_row(row["id"], row["text"], result[row["id"]]) == result[row["id"]]
        )
    assert router.before_post == [
        ((180_000_000, 0), [RESERVE_NANO]),
        ((180_000_000 + COST_NANO, 0), [RESERVE_NANO]),
    ]
    # Literal RUB, no USD/FX multiplication; released reserves are NOT added costs.
    assert ledger_state(router.directory) == ((180_000_000 + 2 * COST_NANO, 0), [])


def test_only_invalid_evidence_subset_is_repaired_after_reconciliation(router):
    rows = transcript(8)

    def corrupt_first_quote(envelope, judgments, attempt):
        if attempt == 1:
            judgments[3]["quote"] = "invented nonverbatim evidence"
            envelope["choices"][0]["message"]["content"] = json.dumps(judgments)

    router.transform = corrupt_first_quote
    with router.client() as client:
        result = backend.score_text(rows, client=client)
    assert [[row["id"] for row in post["targets"]] for post in router.posts] == [
        [row["id"] for row in rows],
        ["turn-3"],
    ]
    assert router.before_post[1] == ((180_000_000 + COST_NANO, 0), [RESERVE_NANO])
    assert set(result) == {row["id"] for row in rows}
    for row in rows:
        validate_row(row["id"], row["text"], result[row["id"]])
    assert ledger_state(router.directory) == ((180_000_000 + 2 * COST_NANO, 0), [])


def test_timeout_retains_charged_unresolved_reservation_across_clients(router):
    router.usage, router.timeout = "3.5", True
    with router.client() as client, pytest.raises(UpstreamFailure) as caught:
        backend.score_text(transcript(), client=client)
    assert "synthetic private" not in str(caught.value)
    assert ledger_state(router.directory) == ((3_500_000_000, 0), [RESERVE_NANO])
    # The key was charged despite losing the completion. A new client must NOT
    # remove/expire the old reserve or blindly retry that paid request.
    router.usage = "3.52"
    with router.client() as restarted, pytest.raises(NotConfigured, match="5 RUB"):
        backend.score_text(transcript(), client=restarted)
    assert len(router.posts) == 1
    assert ledger_state(router.directory) == ((3_520_000_000, 0), [RESERVE_NANO])


@pytest.mark.parametrize("phase", ["metadata", "key", "completion", "receipt"])
def test_invalid_currency_is_rejected_without_retry(router, phase):
    router.currency_at = phase
    with (
        router.client() as client,
        pytest.raises(UpstreamFailure, match="currency"),
    ):
        backend.score_text(transcript(), client=client)
    assert len(router.posts) == (1 if phase in ("completion", "receipt") else 0)
    if router.posts:
        assert ledger_state(router.directory) == ((180_000_000, 0), [RESERVE_NANO])


@pytest.mark.parametrize("phase", ["metadata", "completion"])
def test_fallback_provider_is_not_used_or_accepted(router, phase):
    if phase == "metadata":
        router.endpoints[0]["tag"] = "other-provider"
    else:

        def wrong_provider(envelope, judgments, attempt):
            envelope["provider"] = "other-provider"

        router.transform = wrong_provider
    with router.client() as client, pytest.raises(UpstreamFailure):
        backend.score_text(transcript(), client=client)
    assert len(router.posts) == (1 if phase == "completion" else 0)
    if router.posts:
        assert ledger_state(router.directory) == ((180_000_000, 0), [RESERVE_NANO])


def test_duplicate_input_ids_rejected_before_any_request(router):
    rows = transcript()
    rows[1]["id"] = rows[0]["id"]
    with router.client() as client, pytest.raises(InvalidInput, match="duplicate"):
        backend.score_text(rows, client=client)
    assert router.requests == []
    assert not (router.directory / "text-budget.sqlite3").exists()


def test_duplicate_response_ids_are_not_repaired(router):
    def duplicate_id(envelope, judgments, attempt):
        judgments[1]["id"] = judgments[0]["id"]
        envelope["choices"][0]["message"]["content"] = json.dumps(judgments)

    router.transform = duplicate_id
    with (
        router.client() as client,
        pytest.raises(UpstreamFailure, match="duplicate"),
    ):
        backend.score_text(transcript(), client=client)
    assert len(router.posts) == 1
    assert ledger_state(router.directory) == ((180_000_000 + COST_NANO, 0), [])


def test_duplicate_json_keys_are_rejected_without_repair(router):
    def duplicate_key(envelope, judgments, attempt):
        envelope["choices"][0]["message"]["content"] = '[{"id":"turn-0","id":"turn-1"}]'

    router.transform = duplicate_key
    with router.client() as client, pytest.raises(UpstreamFailure, match="JSON"):
        backend.score_text(transcript(), client=client)
    assert len(router.posts) == 1
    assert ledger_state(router.directory) == ((180_000_000 + COST_NANO, 0), [])
