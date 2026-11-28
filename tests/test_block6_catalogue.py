"""Independent offline checks for pinned, privacy-safe Block 6 enrichment."""

import copy
import importlib
import json
import socket
import traceback
from pathlib import Path

import httpx
import pytest

FACT_URL = "http://analysis:8000/fact"
PROVIDER_URL = "https://routerai.ru/api/v1/chat/completions"
FAKE_KEY = "synthetic-catalogue-router-key-canary"
DIALOGUE_CANARY = "SYNTHETIC_DIALOGUE_ONLY_CANARY"
PRIVATE_CANARY = "SYNTHETIC_PRIVATE_TERMS_CANARY"
UNRELATED_CANARY = "SYNTHETIC_UNRELATED_METADATA_CANARY"
PROVIDER_CANARY = "SYNTHETIC_PROVIDER_ERROR_CANARY"
TARIFF_NAME = "Северный маяк"
TARIFF_CODE = "NORTH-42"
OTHER_NAME = "Южный ветер"
OTHER_CODE = "SOUTH-20"


@pytest.fixture(autouse=True)
def offline_catalogue_environment(monkeypatch):
    monkeypatch.setenv("ROUTERAI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("BLOCK6_FACT_URL", FACT_URL)
    monkeypatch.setenv("BLOCK6_SNAPSHOT_ID", "42")

    def forbidden_network(*args, **kwargs):
        pytest.fail("All traffic must use the supplied httpx.MockTransport")

    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden_network)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden_network)


@pytest.fixture
def summarize(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root))
    module = importlib.import_module("core.block6")
    assert Path(module.__file__).resolve() == root / "core" / "block6.py"
    return module.summarize


def dialogue_for(mention):
    return [
        {"speaker": "Клиент", "text": f"{DIALOGUE_CANARY}: интересует {mention}."},
        {"speaker": "Оператор", "text": "Проверю условия.", "emotion": 0.25},
    ]


def name_row(code=TARIFF_CODE, name=TARIFF_NAME, **extra):
    return {
        "snapshot_id": 42,
        "tariff_code": code,
        "region": "Учебный регион",
        "fact_key": "name",
        "value": name,
        **extra,
    }


def page(rows, next_offset=None, **extra):
    return {
        "snapshot_id": "42",
        "resource": "tariff_fact",
        "rows": rows,
        "next_offset": next_offset,
        **extra,
    }


def filler_rows(page_number):
    return [
        name_row(
            f"UNMENTIONED-{page_number}-{index}", f"Учебный пакет {page_number}-{index}"
        )
        for index in range(20)
    ]


def provider_success():
    return httpx.Response(
        200, json={"choices": [{"message": {"content": "  Учебный конспект. \n"}}]}
    )


def exchange(summarize, dialogue, catalogue_responses, provider_response=None):
    """Exercise only the public entry point; record observable HTTP requests."""
    requests = []
    catalogue_calls = 0

    def handler(request):
        nonlocal catalogue_calls
        requests.append(request)
        if str(request.url) == FACT_URL:
            if catalogue_calls >= len(catalogue_responses):
                pytest.fail("Unexpected catalogue request beyond supplied pages")
            response = catalogue_responses[catalogue_calls]
            catalogue_calls += 1
            return response(request) if callable(response) else response
        if str(request.url) == PROVIDER_URL:
            if provider_response is None:
                return provider_success()
            return (
                provider_response(request)
                if callable(provider_response)
                else provider_response
            )
        pytest.fail("Unexpected HTTP destination; catalogue and provider are pinned")

    result = summarize(dialogue, transport=httpx.MockTransport(handler))
    return result, requests


def assert_requests(requests, offsets):
    assert [str(request.url) for request in requests] == [
        *([FACT_URL] * len(offsets)),
        PROVIDER_URL,
    ]
    for request, offset in zip(requests[:-1], offsets, strict=True):
        assert request.method == "POST"
        assert json.loads(request.content) == {
            "snapshot_id": "42",
            "catalogue_query": {
                "resource": "tariff_fact",
                "filters": {"fact_key": "name"},
                "offset": offset,
            },
        }
        for header in ("authorization", "proxy-authorization", "cookie", "x-api-key"):
            assert header not in request.headers
        visible = str(request.url) + str(request.headers) + request.content.decode()
        for canary in (FAKE_KEY, DIALOGUE_CANARY, PRIVATE_CANARY):
            assert canary not in visible
    provider = requests[-1]
    assert provider.method == "POST"
    assert provider.headers["authorization"] == f"Bearer {FAKE_KEY}"


def user_content(request):
    messages = json.loads(request.content)["messages"]
    assert [message["role"] for message in messages] == ["system", "user"]
    assert DIALOGUE_CANARY not in messages[0]["content"]
    return json.loads(messages[1]["content"])


def assert_enriched(request, dialogue):
    content = user_content(request)
    assert isinstance(content, dict)
    assert set(content) == {"dialogue", "catalogue_context"}
    assert content["dialogue"] == dialogue
    context = json.dumps(content["catalogue_context"], ensure_ascii=False)
    assert TARIFF_CODE in context
    assert TARIFF_NAME in context
    sent = json.dumps(json.loads(request.content), ensure_ascii=False)
    for forbidden in (
        OTHER_CODE,
        OTHER_NAME,
        PRIVATE_CANARY,
        UNRELATED_CANARY,
        "private_terms",
        "internal_metadata",
        "subscription_fee",
    ):
        assert forbidden not in sent


@pytest.mark.parametrize("mention", [TARIFF_NAME, TARIFF_CODE])
def test_explicit_full_name_or_code_enriches_without_private_facts(summarize, mention):
    dialogue = dialogue_for(mention)
    original = copy.deepcopy(dialogue)
    rows = [
        name_row(
            private_terms=PRIVATE_CANARY,
            internal_metadata={"unrelated": UNRELATED_CANARY},
        ),
        name_row(OTHER_CODE, OTHER_NAME),
        name_row(fact_key="subscription_fee", value=PRIVATE_CANARY),
    ]
    result, requests = exchange(
        summarize, dialogue, [httpx.Response(200, json=page(rows))]
    )

    assert result == "Учебный конспект."
    assert dialogue == original
    assert_requests(requests, [0])
    assert_enriched(requests[-1], dialogue)


@pytest.mark.parametrize("mention", ["смена тарифа", "Северный", "маяк", "XNORTH-42Y"])
def test_no_explicit_match_keeps_original_dialogue_array(summarize, mention):
    dialogue = dialogue_for(mention)
    result, requests = exchange(
        summarize, dialogue, [httpx.Response(200, json=page([name_row()]))]
    )

    assert result == "Учебный конспект."
    assert_requests(requests, [0])
    assert user_content(requests[-1]) == dialogue
    assert isinstance(user_content(requests[-1]), list)


@pytest.mark.parametrize("matching_offset", [20, 40])
def test_prefetches_later_pages_in_twenty_row_steps_before_provider(
    summarize, matching_offset
):
    dialogue = dialogue_for(TARIFF_NAME)
    offsets = list(range(0, matching_offset + 1, 20))
    responses = [
        httpx.Response(200, json=page(filler_rows(offset), offset + 20))
        for offset in offsets[:-1]
    ]
    responses.append(httpx.Response(200, json=page([name_row()])))
    _, requests = exchange(summarize, dialogue, responses)

    assert_requests(requests, offsets)
    assert_enriched(requests[-1], dialogue)
    assert "UNMENTIONED-" not in requests[-1].content.decode()


@pytest.mark.parametrize("match_on_last_page", [False, True])
def test_catalogue_stops_at_three_pages_even_with_another_cursor(
    summarize, match_on_last_page
):
    dialogue = dialogue_for(TARIFF_CODE)
    responses = []
    for offset in (0, 20, 40):
        rows = filler_rows(offset)
        if offset == 40 and match_on_last_page:
            rows[-1] = name_row()
        responses.append(httpx.Response(200, json=page(rows, offset + 20)))
    _, requests = exchange(summarize, dialogue, responses)

    assert_requests(requests, [0, 20, 40])
    if match_on_last_page:
        assert_enriched(requests[-1], dialogue)
    else:
        assert user_content(requests[-1]) == dialogue


def test_null_cursor_stops_even_after_a_full_page(summarize):
    dialogue = dialogue_for(TARIFF_CODE)
    rows = filler_rows(0)
    rows[-1] = name_row()
    _, requests = exchange(summarize, dialogue, [httpx.Response(200, json=page(rows))])

    assert_requests(requests, [0])
    assert_enriched(requests[-1], dialogue)


@pytest.mark.parametrize(
    ("url", "snapshot"),
    [
        (None, None),
        (None, "42"),
        (FACT_URL, None),
        ("", "42"),
        (FACT_URL, ""),
        ("not-a-url", "42"),
        (FACT_URL, "not-a-snapshot"),
    ],
)
def test_disabled_or_malformed_configuration_uses_original_array(
    summarize, monkeypatch, url, snapshot
):
    for name, value in (("BLOCK6_FACT_URL", url), ("BLOCK6_SNAPSHOT_ID", snapshot)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    dialogue = dialogue_for(TARIFF_NAME)
    _, requests = exchange(summarize, dialogue, [])

    assert_requests(requests, [])
    assert user_content(requests[-1]) == dialogue


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        page(None),
        page("not-rows"),
        page([None]),
        page([{"value": TARIFF_NAME}]),
        page([name_row(value=None)]),
        page([name_row()], snapshot_id="43"),
        page([name_row(snapshot_id=43)]),
        page([name_row()], resource="private_terms"),
        page([name_row(fact_key="private_terms")]),
    ],
    ids=[
        "null-envelope",
        "array-envelope",
        "missing-envelope-fields",
        "null-rows",
        "string-rows",
        "null-row",
        "incomplete-row",
        "invalid-name",
        "wrong-envelope-snapshot",
        "wrong-row-snapshot",
        "wrong-resource",
        "wrong-fact-key",
    ],
)
def test_malformed_or_unpinned_catalogue_falls_back_to_original_array(summarize, body):
    dialogue = dialogue_for(TARIFF_NAME)
    result, requests = exchange(
        summarize, dialogue, [httpx.Response(200, content=json.dumps(body).encode())]
    )

    assert result == "Учебный конспект."
    assert_requests(requests, [0])
    assert user_content(requests[-1]) == dialogue


@pytest.mark.parametrize("raw", [b"", b"<html>offline failure</html>", b'{"rows":'])
def test_non_json_catalogue_falls_back(summarize, raw):
    dialogue = dialogue_for(TARIFF_NAME)
    _, requests = exchange(summarize, dialogue, [httpx.Response(200, content=raw)])

    assert_requests(requests, [0])
    assert user_content(requests[-1]) == dialogue


@pytest.mark.parametrize("failure", [httpx.ConnectTimeout, httpx.ReadTimeout])
def test_catalogue_timeout_does_not_block_original_summary(summarize, failure):
    dialogue = dialogue_for(TARIFF_CODE)

    def timeout(request):
        raise failure(PRIVATE_CANARY, request=request)

    # Bound catalogue attempts without imposing a separate catalogue retry policy.
    result, requests = exchange(summarize, dialogue, [timeout] * 3)

    assert result == "Учебный конспект."
    assert 1 <= len(requests) - 1 <= 3
    assert_requests(requests, [0] * (len(requests) - 1))
    assert user_content(requests[-1]) == dialogue


@pytest.mark.parametrize("failure", [401, 429, 500, "timeout", "malformed-success"])
def test_provider_failure_after_enrichment_is_sanitized_and_never_retried(
    summarize, failure
):
    dialogue = dialogue_for(TARIFF_NAME)
    requests = []
    sensitive = f"{FAKE_KEY} {DIALOGUE_CANARY} {PROVIDER_CANARY} {PRIVATE_CANARY}"

    def handler(request):
        requests.append(request)
        if str(request.url) == FACT_URL:
            return httpx.Response(200, json=page([name_row()]))
        if str(request.url) != PROVIDER_URL:
            pytest.fail("Unexpected HTTP destination")
        if failure == "timeout":
            raise httpx.ReadTimeout(sensitive, request=request)
        if failure == "malformed-success":
            return httpx.Response(200, json={"choices": [], "debug": sensitive})
        return httpx.Response(failure, text=sensitive)

    with pytest.raises(RuntimeError) as error:
        summarize(dialogue, transport=httpx.MockTransport(handler))

    assert_requests(requests, [0])
    assert_enriched(requests[-1], dialogue)
    assert str(error.value).strip()
    visible = "".join(traceback.format_exception(error.value))
    for canary in (FAKE_KEY, DIALOGUE_CANARY, PROVIDER_CANARY, PRIVATE_CANARY):
        assert canary not in visible
