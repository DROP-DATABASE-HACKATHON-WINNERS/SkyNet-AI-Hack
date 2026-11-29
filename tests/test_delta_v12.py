"""D9–D12 delta: offline B4 transport and a non-generating future B7 boundary.

Only the specified public callables are exercised. B4 success fixtures use the
released wire shapes; opaque JSON extensions supplement valid replies/payloads.
These do not certify deployment, worker analysis, B6 accuracy or updated-main UI.
Missing production modules fail at package discovery inside tests, not collection.
"""

import copy
import importlib
import importlib.util
import json
import subprocess
import traceback
from collections.abc import Callable
from typing import Any, cast

import httpx
import pytest

BASE_URL = "https://policy.internal.invalid"
EDITOR_TOKEN = "synthetic-editor-token-not-a-real-credential"
PRIVATE_SENTINEL = "synthetic-private-call-and-comment-do-not-disclose"
METHODS = ("current", "check", "feedback")
PATHS = {
    "current": "/policy/current",
    "check": "/policy/check",
    "feedback": "/policy/feedback",
}

# Separate from the B7 utterance fixture: B4 receives the entire original word call.
POLICY = {"policy_prompt": "Подтверждать адрес доставки.", "policy_version": "qa-v7"}
UPDATED_POLICY = {
    "policy_prompt": "Подтверждать адрес доставки перед завершением разговора.",
    "policy_version": "qa-v8",
}
B4_CALL = {
    "recordingId": "synthetic-call",
    "duration": 2.0,
    "words": [
        {"word": "Адрес", "speaker": "operator", "start": 0.0, "end": 0.3},
        {"word": "верно?", "speaker": "operator", "start": 0.4, "end": 0.8},
        {"word": "Да,", "speaker": "customer", "start": 1.0, "end": 1.2},
        {"word": "верно.", "speaker": "customer", "start": 1.3, "end": 1.7},
    ],
}
SEGMENTS = [
    {
        "id": "price-question",
        "speaker": "customer",
        "text": "Сколько стоит доставка?",
        "startMs": 1000,
    },
    {
        "id": "address-question",
        "speaker": "operator",
        "text": "Адрес — улица Мира, 10, верно?",
        "startMs": None,
    },
    {
        "id": "address-confirmed",
        "speaker": "customer",
        "text": "Да, верно.",
        "startMs": 3000,
    },
    {
        "id": "price-answer",
        "speaker": "operator",
        "text": "Доставка стоит 500 рублей.",
        "startMs": 8000,
    },
    {
        "id": "ending",
        "speaker": "unknown",
        "text": "До свидания.",
        "startMs": 10000,
    },
]
FINDINGS = [
    {
        "id": "courtesy",
        "text": "Разговор можно завершить вежливее.",
        "recommendation": "Старая рекомендация для замены.",
        "segmentIds": ["ending"],
    },
    {
        "id": "address",
        "text": "Предположительно не подтвержден адрес.",
        "recommendation": "Повторно подтвердить адрес.",
        "segmentIds": ["address-question", "address-confirmed"],
    },
    {
        "id": "undecided",
        "text": "Непроверенное предположение ревьюера.",
        "recommendation": "Не включать без решения.",
        "segmentIds": ["address-confirmed"],
    },
    {
        "id": "identity",
        "text": "Можно яснее представиться перед уточнением адреса.",
        "recommendation": "Представиться перед вопросом об адресе.",
        "segmentIds": ["address-question"],
    },
    {
        "id": "late-price",
        "text": "Цена названа позже, но вопрос не оставлен без ответа.",
        "recommendation": "Озвучивать стоимость раньше.",
        # Deliberately not ordered: earliest occurrence is price-question.
        "segmentIds": ["price-answer", "price-question"],
    },
]
DECISIONS = [
    {
        "findingId": "courtesy",
        "decision": "edit",
        "text": "Поблагодарить клиента за обращение.",
        "resultVersion": 3,
    },
    {
        "findingId": "late-price",
        "decision": "accept",
        "text": None,
        "resultVersion": 3,
    },
    {
        "findingId": "address",
        "decision": "reject",
        "text": "Адрес уже подтвержден внутри вопроса.",
        "resultVersion": 3,
    },
    {
        "findingId": "identity",
        "decision": "accept",
        "text": None,
        "resultVersion": 3,
    },
]


def entrypoint(module_name, name, requirement) -> Callable[..., Any]:
    spec = importlib.util.find_spec(module_name)
    assert spec is not None, (
        f"{requirement}: missing public package {module_name}; "
        "pinned baseline has not implemented this boundary"
    )
    module = importlib.import_module(module_name)
    value = getattr(module, name, None)
    assert callable(value), f"{requirement}: {module_name}.{name} must be callable"
    return cast(Callable[..., Any], value)


def policy_client(transport, *, token: str | None = EDITOR_TOKEN, base_url=BASE_URL):
    constructor = entrypoint("core.workspace_policy", "PolicyClient", "D9")
    client = constructor(base_url, editor_token=token, transport=transport)
    for name in METHODS:
        assert callable(getattr(client, name, None)), f"Missing PolicyClient.{name}"
    return client


def payload(method="feedback"):
    body = {
        "call": copy.deepcopy(B4_CALL),
        "finding": FINDINGS[1]["text"],
        "policy_version": POLICY["policy_version"],
    }
    if method == "check":
        return {**body, **copy.deepcopy(POLICY)}
    return {
        **body,
        "comment": PRIVATE_SENTINEL,
    }


def wire_reply(method, *, changed=True):
    if method == "current":
        return copy.deepcopy(POLICY)
    if method == "check":
        return {
            "verdict": "insufficient",
            "rule": POLICY["policy_prompt"],
            "reason": "Недостаточно контекста для подтверждения нарушения.",
            "policy_version": POLICY["policy_version"],
        }
    return {"changed": changed, **copy.deepcopy(UPDATED_POLICY if changed else POLICY)}


def invoke(client, method, body):
    return (
        getattr(client, method)()
        if method == "current"
        else getattr(client, method)(body)
    )


def prepare(segments, findings, decisions, *, review_complete, analysis_available):
    function = entrypoint("core.workspace_coaching", "prepare_report", "D10")
    result = function(
        segments,
        findings,
        decisions,
        review_complete=review_complete,
        analysis_available=analysis_available,
    )
    assert isinstance(result, dict)
    assert result.get("status") in ("not_ready", "empty", "awaiting_block7")
    assert isinstance(result.get("segments"), list)
    assert isinstance(result.get("findings"), list)
    return result


@pytest.fixture
def forbid_model_calls(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError(
            "D10 prepare_report must not call a model, HTTP or subprocess"
        )

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("trailing_slash", [False, True])
def test_b4_sync_methods_use_exact_endpoint_and_preserve_json(method, trailing_slash):
    calls = []
    response_body = {
        **wire_reply(method),
        "extension": {"original": [1, None, "данные"]},
    }

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=response_body)

    client = policy_client(
        httpx.MockTransport(handler),
        base_url=BASE_URL + ("/" if trailing_slash else ""),
    )
    body = {**payload(method), "extension": {"original": [1, None, "данные"]}}
    original = copy.deepcopy(body)
    result = invoke(client, method, body)
    assert result == response_body and isinstance(result, dict)
    assert body == original
    assert len(calls) == 1
    request = calls[0]
    assert request.method == ("GET" if method == "current" else "POST")
    assert str(request.url) == BASE_URL + PATHS[method]
    assert EDITOR_TOKEN not in str(request.url)
    if method == "current":
        assert not request.content
    else:
        assert json.loads(request.content) == original
        assert EDITOR_TOKEN not in request.content.decode()
    if method == "feedback":
        assert request.headers.get("authorization") == f"Bearer {EDITOR_TOKEN}"


def test_b4_explicit_current_snapshot_is_not_refreshed_or_replaced_during_check():
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == "/policy/current":
            # A hidden refresh would see a different base and violate pinning.
            snapshot = POLICY if len(calls) == 1 else UPDATED_POLICY
            return httpx.Response(200, json=copy.deepcopy(snapshot))
        return httpx.Response(200, json=wire_reply("check"))

    client = policy_client(httpx.MockTransport(handler))
    snapshot = client.current()
    body = {**payload("check"), **snapshot}
    original = copy.deepcopy(body)
    assert client.check(body) == wire_reply("check")
    assert [(r.method, r.url.path) for r in calls] == [
        ("GET", "/policy/current"),
        ("POST", "/policy/check"),
    ]
    assert snapshot == POLICY
    assert json.loads(calls[1].content) == original
    assert body == original


def test_b4_feedback_sends_full_original_call_finding_comment_and_original_version():
    calls = []
    ack = wire_reply("feedback")

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=ack)

    client = policy_client(httpx.MockTransport(handler))
    original = payload()
    before = copy.deepcopy(original)
    assert client.feedback(original) == ack
    assert len(calls) == 1
    sent = json.loads(calls[0].content)
    assert sent == before and original == before
    assert sent["call"] == B4_CALL and sent["call"]["words"]
    assert sent["finding"] == FINDINGS[1]["text"]
    assert sent["comment"] == PRIVATE_SENTINEL
    assert sent["policy_version"] == POLICY["policy_version"]
    assert sent["policy_version"] != ack["policy_version"]
    assert calls[0].headers.get("authorization") == f"Bearer {EDITOR_TOKEN}"


@pytest.mark.parametrize("token", [None, "", "   "])
@pytest.mark.parametrize("browser_claim", [False, True])
def test_b4_feedback_requires_server_token_not_browser_claim_in_payload(
    token, browser_claim
):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=wire_reply("feedback"))

    constructor = entrypoint("core.workspace_policy", "PolicyClient", "D9")
    body = payload()
    if browser_claim:
        body.update(
            {"editor_token": "browser-only", "approved": True, "role": "administrator"}
        )
    before = copy.deepcopy(body)
    with pytest.raises(Exception):
        client = constructor(
            BASE_URL, editor_token=token, transport=httpx.MockTransport(handler)
        )
        client.feedback(body)
    assert calls == [], "Untrusted feedback must be refused before any HTTP request"
    assert body == before


@pytest.mark.parametrize("method", ["current", "check"])
def test_b4_read_operations_do_not_require_editor_authority(method):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=wire_reply(method))

    client = policy_client(httpx.MockTransport(handler), token=None)
    assert invoke(client, method, payload(method)) == wire_reply(method)
    assert len(calls) == 1
    assert "authorization" not in calls[0].headers


def test_b4_successful_noop_is_not_relabelled_as_published_change():
    calls = []
    noop = wire_reply("feedback", changed=False)

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=noop)

    client = policy_client(httpx.MockTransport(handler))
    assert client.feedback(payload()) == noop
    assert len(calls) == 1


@pytest.mark.parametrize("base_url", ["", "   "])
def test_b4_unconfigured_is_error_not_genuine_insufficient(base_url):
    calls = []
    constructor = entrypoint("core.workspace_policy", "PolicyClient", "D9")

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=wire_reply("current"))

    with pytest.raises(Exception):
        client = constructor(base_url, transport=httpx.MockTransport(handler))
        client.current()
    assert calls == []


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("status", [401, 409, 429, 503])
def test_b4_http_errors_raise_without_retry_refresh_or_private_error_leak(
    method, status, caplog
):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            status,
            json={"detail": f"upstream echoed {EDITOR_TOKEN} {PRIVATE_SENTINEL}"},
        )

    client = policy_client(httpx.MockTransport(handler))
    body = payload(method)
    original = copy.deepcopy(body)
    with pytest.raises(Exception) as captured:
        invoke(client, method, body)
    assert len(calls) == 1, (
        "409 requires a new decision; no automatic refresh or replay"
    )
    assert calls[0].url.path == PATHS[method]
    assert body == original
    visible = str(captured.value) + repr(captured.value) + caplog.text
    assert EDITOR_TOKEN not in visible and PRIVATE_SENTINEL not in visible


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("status", [302, 307, 308])
def test_b4_never_follows_redirect_even_with_editor_bearer(method, status):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                status, headers={"Location": "https://untrusted.invalid/capture"}
            )
        return httpx.Response(200, json=wire_reply(method))

    client = policy_client(httpx.MockTransport(handler))
    with pytest.raises(Exception):
        invoke(client, method, payload(method))
    assert len(calls) == 1, "Neither the request nor its editor token may be redirected"
    assert calls[0].url.host == "policy.internal.invalid"


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_b4_unreachable_or_ambiguous_timeout_is_not_retried_or_insufficient(
    method, failure, caplog
):
    calls = []

    def handler(request):
        calls.append(request)
        raise failure(
            f"upstream echoed {EDITOR_TOKEN} {PRIVATE_SENTINEL}", request=request
        )

    client = policy_client(httpx.MockTransport(handler))
    with pytest.raises(Exception) as captured:
        invoke(client, method, payload(method))
    assert len(calls) == 1, "Ambiguous publication must never be automatically replayed"
    visible = "".join(traceback.format_exception(captured.value)) + caplog.text
    assert EDITOR_TOKEN not in visible and PRIVATE_SENTINEL not in visible


@pytest.mark.parametrize("method", METHODS)
def test_b4_invalid_json_is_exception_not_success(method):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200, text="not JSON", headers={"Content-Type": "application/json"}
        )

    client = policy_client(httpx.MockTransport(handler))
    with pytest.raises(Exception):
        invoke(client, method, payload(method))
    assert len(calls) == 1


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("response_body", [[], None])
def test_b4_nonobject_json_cannot_satisfy_dict_return_contract(method, response_body):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200,
            content=json.dumps(response_body),
            headers={"Content-Type": "application/json"},
        )

    client = policy_client(httpx.MockTransport(handler))
    with pytest.raises(Exception):
        invoke(client, method, payload(method))
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("review_complete", "analysis_available"),
    [(False, False), (False, True), (True, False)],
)
@pytest.mark.parametrize("has_findings", [False, True])
def test_b7_unfinished_review_or_missing_analysis_is_not_completed_empty(
    forbid_model_calls, review_complete, analysis_available, has_findings
):
    segments = copy.deepcopy(SEGMENTS)
    findings = copy.deepcopy(FINDINGS if has_findings else [])
    decisions = copy.deepcopy(DECISIONS if has_findings else [])
    original = copy.deepcopy((segments, findings, decisions))
    result = prepare(
        segments,
        findings,
        decisions,
        review_complete=review_complete,
        analysis_available=analysis_available,
    )
    assert result["status"] == "not_ready"
    assert (segments, findings, decisions) == original


@pytest.mark.parametrize("case", ["no-findings", "all-dismissed", "undecided-only"])
def test_b7_explicit_completed_review_with_zero_confirmed_findings_is_empty_without_model(
    forbid_model_calls, case
):
    segments = copy.deepcopy(SEGMENTS)
    findings = [] if case == "no-findings" else copy.deepcopy(FINDINGS)
    decisions = (
        [
            {
                "findingId": f["id"],
                "decision": "reject",
                "text": None,
                "resultVersion": 3,
            }
            for f in findings
        ]
        if case == "all-dismissed"
        else []
    )
    original = copy.deepcopy((segments, findings, decisions))
    result = prepare(
        segments, findings, decisions, review_complete=True, analysis_available=True
    )
    assert result["status"] == "empty" and result["findings"] == []
    assert (segments, findings, decisions) == original


def test_b7_only_accepted_or_edited_findings_cross_report_boundary(forbid_model_calls):
    result = prepare(
        copy.deepcopy(SEGMENTS),
        copy.deepcopy(FINDINGS),
        copy.deepcopy(DECISIONS),
        review_complete=True,
        analysis_available=True,
    )
    assert result["status"] == "awaiting_block7"
    ids = {f["id"] for f in result["findings"]}
    assert ids == {"late-price", "identity", "courtesy"}
    assert "address" not in ids and "undecided" not in ids


def test_b7_findings_order_by_earliest_original_segment_not_input_or_time_sort(
    forbid_model_calls,
):
    result = prepare(
        copy.deepcopy(SEGMENTS),
        copy.deepcopy(FINDINGS),
        copy.deepcopy(DECISIONS),
        review_complete=True,
        analysis_available=True,
    )
    assert [f["id"] for f in result["findings"]] == [
        "late-price",
        "identity",
        "courtesy",
    ]
    assert result["segments"] == SEGMENTS
    # Unknown timing remains unknown; it must not move to the end or become 0.
    assert result["segments"][1]["startMs"] is None
    assert result["segments"][-1]["speaker"] == "unknown"


def test_b7_edit_replaces_only_recommendation_and_preserves_original_evidence(
    forbid_model_calls,
):
    result = prepare(
        copy.deepcopy(SEGMENTS),
        copy.deepcopy(FINDINGS),
        copy.deepcopy(DECISIONS),
        review_complete=True,
        analysis_available=True,
    )
    by_id = {f["id"]: f for f in result["findings"]}
    assert by_id["courtesy"]["recommendation"] == DECISIONS[0]["text"]
    assert by_id["courtesy"]["text"] == FINDINGS[0]["text"]
    assert by_id["courtesy"]["segmentIds"] == FINDINGS[0]["segmentIds"]
    assert by_id["late-price"]["recommendation"] == FINDINGS[-1]["recommendation"]
    assert by_id["late-price"]["segmentIds"] == ["price-answer", "price-question"]
    assert "не оставлен без ответа" in by_id["late-price"]["text"]


def test_b7_preparation_does_not_mutate_transcript_findings_or_human_decisions(
    forbid_model_calls,
):
    segments, findings, decisions = copy.deepcopy((SEGMENTS, FINDINGS, DECISIONS))
    original = copy.deepcopy((segments, findings, decisions))
    first = prepare(
        segments, findings, decisions, review_complete=True, analysis_available=True
    )
    assert (segments, findings, decisions) == original
    second = prepare(
        segments, findings, decisions, review_complete=True, analysis_available=True
    )
    assert second == first
    assert (segments, findings, decisions) == original


def test_b7_absence_is_awaiting_not_template_summary_or_saved_feedback(
    forbid_model_calls,
):
    result = prepare(
        copy.deepcopy(SEGMENTS),
        copy.deepcopy(FINDINGS),
        copy.deepcopy(DECISIONS),
        review_complete=True,
        analysis_available=True,
    )
    assert result["status"] == "awaiting_block7" and result["findings"]
    assert not any(
        result.get(key)
        for key in ("report", "coachingReport", "parts", "summary", "feedback")
    ), "A summary/template/human feedback must not impersonate the future B7 report"


def test_b7_no_state_or_decisions_bleed_between_independent_preparations(
    forbid_model_calls,
):
    first = prepare(
        copy.deepcopy(SEGMENTS),
        copy.deepcopy(FINDINGS),
        copy.deepcopy(DECISIONS),
        review_complete=True,
        analysis_available=True,
    )
    before = copy.deepcopy(first)
    other = prepare(
        [
            {
                "id": "other",
                "speaker": "customer",
                "text": "Иной звонок",
                "startMs": None,
            }
        ],
        [],
        [],
        review_complete=True,
        analysis_available=True,
    )
    assert other["status"] == "empty" and other["findings"] == []
    assert first == before
