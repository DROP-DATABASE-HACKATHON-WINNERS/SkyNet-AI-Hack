"""Offline acceptance tests for the independently specified Block 5 API.

Only the public factory and HTTP interface are used. Network transports are
blocked even if the implementation accidentally ignores the injected model.
Run with: python -B -m pytest tests/test_block5_api.py -p no:cacheprovider
"""

import asyncio
import copy
import hashlib
import socket
from pathlib import Path

import httpx
import pytest

SOURCE_URL = "https://skynet.ru/test/"
EXCERPT = "Тариф a стоит 500 рублей в месяц."
OTHER_EXCERPT = "Подключение тарифа b стоит 900 рублей."
FOOTER_TEXT = "Служебный footer: это не доказательство тарифа."


def markdown(source_url=SOURCE_URL, excerpt=EXCERPT):
    return (
        "# Полный снимок тарифных условий\n\n"
        "Дата наблюдения: 2026-11-28\n\n"
        "<!-- evidence H02 -->\n"
        f"Source: {source_url}\n"
        "## Тариф a\n"
        f"{excerpt}\n"
        "<!-- /evidence -->\n\n"
        "<!-- evidence H03 -->\n"
        "Source: https://skynet.ru/test/other/\n"
        f"{OTHER_EXCERPT}\n"
        "<!-- /evidence -->\n\n"
        "---\n"
        f"{FOOTER_TEXT}\n"
    )


def store_snapshot(directory: Path, content):
    raw = content.encode("utf-8") if isinstance(content, str) else content
    snapshot_id = hashlib.sha256(raw).hexdigest()
    (directory / f"{snapshot_id}.md").write_bytes(raw)
    return snapshot_id


def block3_request(snapshot_id):
    return {
        "claim": "Тариф a стоит 500 рублей в месяц",
        "quote": "Стоимость — 500 рублей в месяц",
        "spans": [[0, 1]],
        "conditions": {"tariff": {"value": "a", "source": "words"}},
        "snapshot_id": snapshot_id,
    }


def model_reply(verdict="yes", **overrides):
    result = {
        "verdict": verdict,
        "reason": "Утверждение проверено по опубликованному условию тарифа.",
        "evidence_id": "H02",
        "evidence_quote": EXCERPT,
    }
    result.update(overrides)
    return result


class Ask:
    def __init__(self, reply=None, error=None):
        self.reply = model_reply() if reply is None else reply
        self.error = error
        self.calls = []

    async def __call__(self, messages):
        self.calls.append(copy.deepcopy(messages))
        if self.error is not None:
            raise self.error
        return copy.deepcopy(self.reply)


@pytest.fixture(autouse=True)
def prohibit_network(monkeypatch):
    # Windows builds asyncio's internal socketpair using a loopback connect.
    # Create that machinery before blocking all product network connections.
    loop = asyncio.new_event_loop()

    def blocked(*args, **kwargs):
        raise AssertionError("Block 5 acceptance tests must never use the network")

    async def blocked_async(*args, **kwargs):
        blocked()

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)
    try:
        yield loop
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()


@pytest.fixture
def app_factory():
    # A missing implementation is a real RED, not an importorskip/xfail.
    from core.block5.api import create_app

    return create_app


@pytest.fixture
def snapshot(tmp_path):
    text = markdown()
    return tmp_path, store_snapshot(tmp_path, text), text


@pytest.fixture
def post_fact(prohibit_network):
    def post(app, payload=None, *, content=None):
        async def request():
            async with app.router.lifespan_context(app):
                # Unhandled exceptions must fail tests, not look like handled 5xx.
                transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://block5.test", trust_env=False
                ) as client:
                    if content is not None:
                        return await client.post(
                            "/fact",
                            content=content,
                            headers={"Content-Type": "application/json"},
                        )
                    return await client.post("/fact", json=payload)

        return prohibit_network.run_until_complete(request())

    return post


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings(item)


def assert_technical_failure(response):
    assert 500 <= response.status_code < 600, response.text
    # Technical failures must not masquerade as a semantic unknown verdict.
    try:
        body = response.json()
    except ValueError:
        return
    if isinstance(body, dict):
        assert body.get("verdict") not in ("yes", "no", "unknown")


@pytest.mark.parametrize("verdict", ["yes", "no"])
def test_definite_verdict_has_real_source_and_echoes_snapshot(
    app_factory, snapshot, verdict, post_fact
):
    directory, snapshot_id, text = snapshot
    ask = Ask(model_reply(verdict))
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == verdict
    assert isinstance(body["reason"], str) and body["reason"].strip()
    assert body["snapshot_id"] == snapshot_id
    source = "\n".join(strings(body["source"]))
    assert SOURCE_URL in source
    assert EXCERPT in source
    assert "https://skynet.ru/test/other/" not in source
    assert len(ask.calls) == 1
    messages = ask.calls[0]
    assert isinstance(messages, list) and messages
    assert all(isinstance(message, dict) for message in messages)
    prompt = "\n".join(strings(messages))
    assert text in prompt, "The complete pinned pack, including footer, must reach ask"
    assert block3_request(snapshot_id)["claim"] in prompt
    assert block3_request(snapshot_id)["quote"] in prompt


def test_semantic_unknown_is_success_without_fabricated_source(
    app_factory, snapshot, post_fact
):
    directory, snapshot_id, _ = snapshot
    ask = Ask(
        {"verdict": "unknown", "reason": "В снимке нет условий для этого адреса."}
    )
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "unknown"
    assert isinstance(body["reason"], str) and body["reason"].strip()
    assert body["snapshot_id"] == snapshot_id
    assert not body.get("source")
    assert len(ask.calls) == 1


def test_requested_snapshot_not_latest_and_survives_app_restart(
    app_factory, snapshot, post_fact
):
    directory, old_id, old_text = snapshot
    new_excerpt = "Тариф a стоит 750 рублей в месяц."
    new_text = markdown(excerpt=new_excerpt)
    new_id = store_snapshot(directory, new_text)
    assert old_id != new_id

    for _ in range(2):
        ask = Ask()
        app = app_factory(snapshot_dir=directory, ask=ask)
        response = post_fact(app, block3_request(old_id))
        assert response.status_code == 200, response.text
        assert response.json()["snapshot_id"] == old_id
        assert len(ask.calls) == 1
        prompt = "\n".join(strings(ask.calls[0]))
        assert old_text in prompt
        assert new_excerpt not in prompt


def test_hash_is_of_raw_utf8_bytes_not_normalized_lines(
    app_factory, tmp_path, post_fact
):
    raw = markdown().replace("\n", "\r\n").encode("utf-8")
    snapshot_id = store_snapshot(tmp_path, raw)
    assert snapshot_id != hashlib.sha256(markdown().encode("utf-8")).hexdigest()
    ask = Ask()
    app = app_factory(snapshot_dir=tmp_path, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert response.status_code == 200, response.text
    assert response.json()["snapshot_id"] == snapshot_id
    assert len(ask.calls) == 1


@pytest.mark.parametrize("when", ["before_factory", "after_factory"])
def test_tampered_snapshot_is_not_sent_to_model(app_factory, snapshot, when, post_fact):
    directory, snapshot_id, text = snapshot
    ask = Ask()
    if when == "before_factory":
        (directory / f"{snapshot_id}.md").write_bytes(
            (text + "Изменение.\n").encode("utf-8")
        )
    app = app_factory(snapshot_dir=directory, ask=ask)
    if when == "after_factory":
        (directory / f"{snapshot_id}.md").write_bytes(
            (text + "Изменение.\n").encode("utf-8")
        )

    response = post_fact(app, block3_request(snapshot_id))

    assert 400 <= response.status_code < 600, response.text
    assert not ask.calls


def test_missing_snapshot_does_not_fall_back_to_existing_pack(
    app_factory, snapshot, post_fact
):
    directory, existing_id, _ = snapshot
    missing_id = "0" * 64
    assert missing_id != existing_id
    ask = Ask()
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, block3_request(missing_id))

    assert not ask.calls
    assert response.status_code == 503, response.text
    assert "verdict" not in response.json()


@pytest.mark.parametrize(
    "reply",
    [
        model_reply(evidence_quote="Стоимость тарифа a — 1 рубль."),
        model_reply(evidence_id="H02", evidence_quote=OTHER_EXCERPT),
        model_reply(evidence_id="H02", evidence_quote=FOOTER_TEXT),
        model_reply(evidence_id="H99"),
        model_reply(evidence_quote=SOURCE_URL),
    ],
    ids=[
        "fabricated-quote",
        "wrong-evidence-block",
        "footer",
        "missing-id",
        "metadata-only",
    ],
)
def test_unverifiable_evidence_is_technical_failure(
    app_factory, snapshot, reply, post_fact
):
    directory, snapshot_id, _ = snapshot
    ask = Ask(reply)
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert_technical_failure(response)
    assert len(ask.calls) == 1


@pytest.mark.parametrize(
    "source_url",
    ["not-a-url", "javascript:alert(1)", "file:///etc/passwd", "https:///missing-host"],
)
def test_invalid_source_metadata_cannot_be_replaced_with_body_url(
    app_factory, tmp_path, source_url, post_fact
):
    # A plausible URL elsewhere in the block is not its Source metadata.
    text = markdown(source_url=source_url, excerpt=f"{EXCERPT}\nСм. {SOURCE_URL}")
    snapshot_id = store_snapshot(tmp_path, text)
    ask = Ask()
    app = app_factory(snapshot_dir=tmp_path, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert_technical_failure(response)
    assert len(ask.calls) <= 1  # Eager pack validation is also allowed.


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("private timeout detail"),
        httpx.ReadTimeout("private timeout detail"),
    ],
    ids=["async-timeout", "httpx-timeout"],
)
def test_model_timeout_is_not_semantic_unknown(app_factory, snapshot, error, post_fact):
    directory, snapshot_id, _ = snapshot
    ask = Ask(error=error)
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert_technical_failure(response)
    assert "private timeout detail" not in response.text
    assert len(ask.calls) == 1


@pytest.mark.parametrize(
    "reply",
    [
        {},
        [],
        "not a JSON object",
        {"verdict": "maybe", "reason": "Не уверен"},
        {"verdict": "unknown"},
        {"verdict": "unknown", "reason": "   "},
        model_reply(reason=""),
        model_reply(reason=7),
        {"verdict": "yes", "reason": "Совпадает"},
        model_reply(evidence_id=""),
        model_reply(evidence_quote=""),
        model_reply(evidence_quote=123),
    ],
    ids=[
        "empty-object",
        "array",
        "text",
        "invalid-verdict",
        "missing-reason",
        "blank-unknown-reason",
        "blank-reason",
        "non-string-reason",
        "missing-evidence",
        "blank-evidence-id",
        "blank-evidence-quote",
        "non-string-quote",
    ],
)
def test_malformed_model_response_is_technical_failure(
    app_factory, snapshot, reply, post_fact
):
    directory, snapshot_id, _ = snapshot
    ask = Ask(reply)
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, block3_request(snapshot_id))

    assert_technical_failure(response)
    assert len(ask.calls) == 1


def test_pack_over_context_limit_is_rejected_before_ask(
    app_factory, tmp_path, post_fact
):
    # Deliberately far beyond either a character or a token-based 1024 limit.
    text = markdown() + "\n" + ("Дополнительное условие без сокращения.\n" * 10000)
    snapshot_id = store_snapshot(tmp_path, text)
    ask = Ask()
    app = app_factory(snapshot_dir=tmp_path, ask=ask, context_limit=1024)

    response = post_fact(app, block3_request(snapshot_id))

    assert 400 <= response.status_code < 600, response.text
    assert not ask.calls, (
        "Oversized packs must not be truncated or sent to the provider"
    )


@pytest.mark.parametrize(
    "field", ["claim", "quote", "spans", "conditions", "snapshot_id"]
)
def test_missing_required_input_never_calls_model(
    app_factory, snapshot, field, post_fact
):
    directory, snapshot_id, _ = snapshot
    payload = block3_request(snapshot_id)
    del payload[field]
    ask = Ask()
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, payload)

    assert 400 <= response.status_code < 500, response.text
    assert not ask.calls


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("claim", "   "),
        ("claim", None),
        ("claim", 1),
        ("quote", ""),
        ("quote", []),
        ("spans", []),
        ("spans", [[1, 0]]),
        ("spans", [[-1, 1]]),
        ("spans", [[0]]),
        ("spans", [[0, 1, 2]]),
        ("spans", [[False, 1]]),
        ("spans", [[0, 1.5]]),
        ("spans", "0,1"),
        ("conditions", []),
        ("conditions", None),
        ("snapshot_id", "../outside"),
        ("snapshot_id", "A" * 64),
        ("snapshot_id", "g" * 64),
        ("snapshot_id", "a" * 63),
        ("snapshot_id", "a" * 65),
        ("snapshot_id", None),
    ],
)
def test_invalid_input_never_calls_model(
    app_factory, snapshot, field, value, post_fact
):
    directory, snapshot_id, _ = snapshot
    payload = block3_request(snapshot_id)
    payload[field] = value
    ask = Ask()
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, payload)

    assert 400 <= response.status_code < 500, response.text
    assert not ask.calls


@pytest.mark.parametrize("content", ["{", "null", "[]", '"not an object"'])
def test_invalid_json_body_never_calls_model(app_factory, snapshot, content, post_fact):
    directory, _, _ = snapshot
    ask = Ask()
    app = app_factory(snapshot_dir=directory, ask=ask)

    response = post_fact(app, content=content)

    assert 400 <= response.status_code < 500, response.text
    assert not ask.calls
