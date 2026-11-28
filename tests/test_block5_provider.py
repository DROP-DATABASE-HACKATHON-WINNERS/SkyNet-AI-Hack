"""Exercise the real provider adapter with HTTPX's offline MockTransport."""

import asyncio
import copy
import json
import math
import socket
from types import SimpleNamespace

import httpx
import pytest

ENDPOINT = "https://routerai.ru/api/v1/chat/completions"
FAKE_KEY = "offline-provider-test-only-not-a-real-key"
PRIVATE_DETAIL = "PRIVATE-PROVIDER-DIAGNOSTIC"
PRIVATE_URL = "https://provider.invalid/private?data=do-not-expose"
MESSAGES = [
    {"role": "system", "content": "Проверь факт и верни JSON."},
    {"role": "user", "content": "PRIVATE-CALL-DATA: тариф a; https://caller.invalid/"},
]
VERDICT = {"verdict": "unknown", "reason": "Недостаточно данных в снимке."}


def envelope(content=None, finish_reason="stop"):
    return {
        "choices": [
            {
                "finish_reason": finish_reason,
                "message": {
                    "content": json.dumps(VERDICT, ensure_ascii=False)
                    if content is None
                    else content
                },
            }
        ]
    }


@pytest.fixture(autouse=True)
def offline_loop(monkeypatch):
    # Windows asyncio needs its internal socketpair before connect is blocked.
    loop = asyncio.new_event_loop()

    def blocked(*args, **kwargs):
        raise AssertionError("Provider tests must not open network connections")

    async def blocked_async(*args, **kwargs):
        blocked()

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)
    monkeypatch.setenv("ROUTERAI_API_KEY", FAKE_KEY)
    try:
        yield loop
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()


@pytest.fixture
def provider_case(monkeypatch, offline_loop):
    from core.block5.provider import ask_routerai
    from core.block5.schemas import ServiceError

    requests = []
    transport_options = []

    def invoke(handler):
        def record(request):
            requests.append(request)
            return handler(request)

        def mock_transport(**kwargs):
            transport_options.append(kwargs)
            return httpx.MockTransport(record)

        # Keep the real AsyncClient, request encoding, streaming, and parser.
        # Only the underlying network transport is replaced.
        monkeypatch.setattr(httpx, "AsyncHTTPTransport", mock_transport)
        return offline_loop.run_until_complete(ask_routerai(copy.deepcopy(MESSAGES)))

    return SimpleNamespace(
        invoke=invoke,
        requests=requests,
        transport_options=transport_options,
        error_type=ServiceError,
    )


def assert_one_fixed_post(case):
    assert len(case.requests) == 1, "No redirect, retry, or fallback request is allowed"
    request = case.requests[0]
    assert request.method == "POST"
    assert str(request.url) == ENDPOINT
    assert case.transport_options == [{"retries": 0, "trust_env": False}]
    return request


def assert_sanitized_failure(case, handler, expected_status=502):
    with pytest.raises(case.error_type) as caught:
        case.invoke(handler)

    error = caught.value
    assert error.status == expected_status
    assert isinstance(error.detail, str) and error.detail.strip()
    exposed = f"{error!s}\n{error!r}\n{error.detail}"
    for private in (FAKE_KEY, PRIVATE_DETAIL, PRIVATE_URL, "PRIVATE-CALL-DATA"):
        assert private not in exposed
    # Suppressed internal exceptions must not leak through a displayed traceback.
    if error.__context__ is not None:
        assert error.__suppress_context__
    assert_one_fixed_post(case)


def test_provider_sends_fixed_json_request_and_parses_stop_object(provider_case):
    result = provider_case.invoke(lambda request: httpx.Response(200, json=envelope()))

    assert result == VERDICT
    request = assert_one_fixed_post(provider_case)
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert request.headers["content-type"].split(";")[0] == "application/json"
    assert request.headers["accept-encoding"] == "identity"
    body = json.loads(request.content)
    assert body["model"] == "z-ai/glm-5.3-flash"
    assert body["messages"] == MESSAGES
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0
    assert body["max_tokens"] == 1024
    assert FAKE_KEY not in request.content.decode("utf-8")
    assert FAKE_KEY not in str(request.url)
    timeouts = request.extensions["timeout"]
    assert all(name in timeouts for name in ("connect", "read", "write", "pool"))
    assert all(
        isinstance(value, (int, float)) and math.isfinite(value) and value > 0
        for value in timeouts.values()
    )


@pytest.mark.parametrize(
    "status", [301, 302, 303, 307, 308, 400, 401, 403, 429, 500, 503]
)
def test_provider_redirect_or_http_error_is_sanitized_without_retry(
    provider_case, status
):
    def handler(request):
        return httpx.Response(
            status,
            headers={"Location": PRIVATE_URL},
            text=f"{PRIVATE_DETAIL}: {FAKE_KEY}; PRIVATE-CALL-DATA",
        )

    assert_sanitized_failure(provider_case, handler)


@pytest.mark.parametrize(
    "finish_reason", ["length", "content_filter", "tool_calls", None, ""]
)
def test_provider_rejects_unfinished_response(provider_case, finish_reason):
    def handler(request):
        return httpx.Response(200, json=envelope(finish_reason=finish_reason))

    assert_sanitized_failure(provider_case, handler)


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {"diagnostic": PRIVATE_DETAIL},
        {"choices": []},
        {"choices": envelope()["choices"] * 2},
        {"choices": [None]},
        {"choices": [{"finish_reason": "stop"}]},
        {"choices": [{"finish_reason": "stop", "message": {}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": None}}]},
    ],
    ids=[
        "null",
        "array",
        "missing-choices",
        "empty-choices",
        "multiple-choices",
        "invalid-choice",
        "missing-message",
        "missing-content",
        "null-content",
    ],
)
def test_provider_rejects_malformed_envelope(provider_case, data):
    def handler(request):
        return httpx.Response(
            200,
            content=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

    assert_sanitized_failure(provider_case, handler)


@pytest.mark.parametrize(
    "content",
    [
        PRIVATE_DETAIL,
        "{",
        "[]",
        "null",
        "42",
        json.dumps(PRIVATE_DETAIL),
        '{"verdict":"yes","verdict":"no"}',
        '{"diagnostic":NaN}',
    ],
    ids=[
        "not-json",
        "broken-json",
        "array",
        "null",
        "number",
        "string",
        "duplicate-keys",
        "nonfinite-number",
    ],
)
def test_provider_rejects_malformed_model_content(provider_case, content):
    def handler(request):
        return httpx.Response(200, json=envelope(content=content))

    assert_sanitized_failure(provider_case, handler)


@pytest.mark.parametrize(
    "raw", [b"\xff", b'{"choices":' + PRIVATE_DETAIL.encode("ascii")]
)
def test_provider_rejects_invalid_encoding_or_outer_json(provider_case, raw):
    assert_sanitized_failure(
        provider_case, lambda request: httpx.Response(200, content=raw)
    )


@pytest.mark.parametrize(
    ("error_type", "status"),
    [
        (httpx.ConnectError, 502),
        (httpx.ReadError, 502),
        (httpx.ConnectTimeout, 504),
        (httpx.ReadTimeout, 504),
    ],
)
def test_provider_transport_failure_is_sanitized_without_retry(
    provider_case, error_type, status
):
    def handler(request):
        raise error_type(
            f"{PRIVATE_DETAIL}: {PRIVATE_URL}; {FAKE_KEY}; PRIVATE-CALL-DATA",
            request=request,
        )

    assert_sanitized_failure(provider_case, handler, expected_status=status)
