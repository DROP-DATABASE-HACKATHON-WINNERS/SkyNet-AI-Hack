"""Amended D14–16: offline GLM-only B3/B6 wire and independent released B2 HTTP.

Only HTTP inference is doubled. Missing production entrypoints are assertion RED,
never skip or an expected error. These tests do not demonstrate model quality.
The aggregate 20 RUB pre-POST spending guard needs separate verification.
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
from email import policy
from email.parser import BytesParser
from typing import Any

import httpx
import pytest

from tests.support import AUDIO, MemoryS3, no_network

GLM_URL = "https://routerai.ru/api/v1/chat/completions"
GLM_MODEL = "z-ai/glm-5.3-flash"
MODEL_TOKEN = "synthetic-routerai-token"
B2_URL = "http://127.0.0.1:43180/api/block2/analyze"
TOKEN = "synthetic-b2-service-token"
PRIVATE = "synthetic-private-response-not-for-errors"
MODEL = GLM_MODEL


def entrypoint(module_name, name):
    try:
        spec = importlib.util.find_spec(module_name)
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, (
        f"D14 requires {module_name}.{name}; absent on the pinned baseline"
    )
    function = getattr(importlib.import_module(module_name), name, None)
    assert callable(function), f"Missing public callable {module_name}.{name}"
    return function


def failure(callback, pattern):
    with pytest.raises(Exception) as raised:
        callback()
    error = raised.value
    assert not isinstance(error, (AssertionError, ImportError, TypeError, KeyError)), (
        f"Test setup/programming error is not a meaningful release failure: {error}"
    )
    assert re.search(pattern, str(error), re.IGNORECASE), (
        "Failure needs an actionable category"
    )
    assert all(value not in str(error) for value in (PRIVATE, TOKEN, MODEL_TOKEN))


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, caplog):
    """Override PG autouse setup: no DB, subprocesses or real provider sockets."""
    for key in tuple(os.environ):
        if key.startswith(
            ("BLOCK", "ROUTERAI_", "OPENAI_", "AWS_", "S3_")
        ) or key.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ROUTERAI_API_KEY", MODEL_TOKEN)
    monkeypatch.setenv("BLOCK1_ASR_DIR", "synthetic-offline-asr-model")
    monkeypatch.setenv("BLOCK1_DIAR_DIR", "synthetic-offline-diar-model")
    monkeypatch.setenv("S3_BUCKET", "team-datasets")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    no_network(monkeypatch)
    forbidden = []

    def guard(original):
        def wrapped(*args, **kwargs):
            try:
                return original(*args, **kwargs)
            except AssertionError:
                forbidden.append("unmocked socket")
                raise

        return wrapped

    def deny_process(*args, **kwargs):
        forbidden.append("subprocess")
        raise AssertionError("Release tests may not start model processes")

    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))
    monkeypatch.setattr(subprocess, "Popen", deny_process)
    yield forbidden
    assert not forbidden, f"Forbidden effects attempted: {forbidden}"
    assert all(value not in caplog.text for value in (PRIVATE, TOKEN, MODEL_TOKEN))


@pytest.fixture
def wire(monkeypatch, isolated_runtime):
    """Intercept at HTTPX transport, not the production provider/stage callable."""
    state: dict[str, Any] = {"calls": [], "reply": None, "allowed": set()}

    def respond(request):
        request.read()
        state["calls"].append(request)
        if (request.method, str(request.url)) not in state["allowed"]:
            isolated_runtime.append("unconfigured HTTP destination")
            raise AssertionError("Unexpected HTTP destination, redirect or fallback")
        assert callable(state["reply"]), "Test must supply an HTTP reply"
        return state["reply"](request)

    def sync_transport(transport, request):
        return respond(request)

    async def async_transport(transport, request):
        await request.aread()
        return respond(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", sync_transport)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", async_transport
    )
    state["transport"] = httpx.MockTransport(respond)
    return state


def b3_settings():
    return {
        "gpt_url": GLM_URL,
        "gpt_model": GLM_MODEL,
        "gpt_key": MODEL_TOKEN,
        "policy_url": "https://policy-only.invalid/policy/check",
        "fact_url": "https://fact-only.invalid/fact",
    }


@pytest.mark.parametrize("field", ["gpt_model", "gpt_url"])
def test_b3_config_allows_only_exact_release_model_and_endpoint(field, wire):
    config = entrypoint("core.block3.transport", "Config")
    settings = b3_settings()
    approved = config(**settings)
    assert approved.gpt_model == GLM_MODEL and approved.gpt_url == GLM_URL
    rejected = {
        "gpt_model": (
            "gpt-4o",
            "deepseek/deepseek-v4.1-flash-1017",
            "z-ai/glm-4.5",
            GLM_MODEL + "-other",
            GLM_MODEL.upper(),
            "other/" + GLM_MODEL,
            "",
        ),
        "gpt_url": (
            "https://other-provider.invalid/api/v1/chat/completions",
            "http://routerai.ru/api/v1/chat/completions",
            GLM_URL + "/",
            GLM_URL + "?route=other",
            GLM_URL + "#other",
            "https://routerai.ru:443/api/v1/chat/completions",
            "https://user:password@routerai.ru/api/v1/chat/completions",
            "https://routerai.ru/unapproved",
        ),
    }
    for value in rejected[field]:
        invalid = {**settings, field: value}
        failure(
            lambda invalid=invalid: config(**invalid),
            r"model|glm|gpt|url|endpoint|router|модел|адрес",
        )
        failure(
            lambda invalid=invalid: config.from_env(
                {
                    **{f"BLOCK3_{key.upper()}": item for key, item in invalid.items()},
                    "ROUTERAI_API_KEY": MODEL_TOKEN,
                }
            ),
            r"model|glm|gpt|url|endpoint|router|модел|адрес",
        )
    assert wire["calls"] == [], "Reject invalid configuration before any HTTP"


def glm_call(stage, wire):
    dialogue = [{"speaker": "operator", "text": "Адрес подтверждён."}]
    if stage == "b6":
        summarize = entrypoint("core.block6", "summarize")
        return lambda: summarize(copy.deepcopy(dialogue))
    config = entrypoint("core.block3.transport", "Config")(**b3_settings())
    adapters = entrypoint("core.block3.transport", "HTTPAdapters")(
        config, transport=wire["transport"]
    )
    return lambda: asyncio.run(adapters.ask("analyst", {"dialogue": dialogue}))


@pytest.mark.parametrize("stage", ["b3", "b6"])
def test_b3_b6_wire_pins_glm_darkbloom_without_fallback(stage, wire):
    invoke = glm_call(stage, wire)
    wire["allowed"] = {("POST", GLM_URL)}
    content = '{"items":[]}' if stage == "b3" else "Адрес подтверждён."
    wire["reply"] = lambda request: httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]},
    )
    assert invoke() == ({"items": []} if stage == "b3" else content)
    assert len(wire["calls"]) == 1
    request = wire["calls"][0]
    body = json.loads(request.content)
    assert body["model"] == GLM_MODEL
    assert body["provider"]["order"] == ["darkbloom"]
    assert body["provider"]["allow_fallbacks"] is False
    assert not body.get("models") and not body.get("route")
    assert request.headers["authorization"] == f"Bearer {MODEL_TOKEN}"
    user = next(message for message in body["messages"] if message["role"] == "user")
    assert "Адрес подтверждён." in user["content"]
    assert all(
        message.get("role") in ("system", "user") for message in body["messages"]
    )


@pytest.mark.parametrize("stage", ["b3", "b6"])
def test_b3_b6_provider_failure_does_not_retry_or_switch(stage, wire):
    invoke = glm_call(stage, wire)
    wire["allowed"] = {("POST", GLM_URL)}
    wire["reply"] = lambda request: httpx.Response(503, json={"detail": PRIVATE})
    failure(invoke, r"gpt|glm|request|summary|failed|unavailable|сервис|недоступ")
    assert len(wire["calls"]) == 1, "A failed POST must not cause retry or fallback"


def rich_transcript():
    """Two identical texts, one untimed: text/time heuristics cannot map IDs."""
    utterances = []
    for index, role in enumerate(("operator", "unknown")):
        bounds = {
            "start_ms": 1200 if index == 0 else None,
            "end_ms": 1700 if index == 0 else None,
            "timing_status": "available" if index == 0 else "unavailable",
        }
        utterances.append(
            {
                "speaker_id": f"speaker-{index}",
                "role": role,
                "text": "Верно?",
                **bounds,
                "sentences": [
                    {
                        "text": "Верно?",
                        **bounds,
                        "words": [
                            {"text": "Верно?", "char_start": 0, "char_end": 6, **bounds}
                        ],
                    }
                ],
            }
        )
    return {
        "version": "block1-v1",
        "mode": "mixed",
        "duration_ms": 3000,
        "source_channels": 1,
        "sample_rate": 16000,
        "warnings": [],
        "utterances": utterances,
    }


def multipart(request):
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: "
        + request.headers["content-type"].encode("ascii")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + request.content
    )
    assert message.is_multipart()
    parts = list(message.iter_parts())
    names = [part.get_param("name", header="content-disposition") for part in parts]
    assert len(names) == len(set(names)), "No duplicate multipart fields"
    return dict(zip(names, parts, strict=True))


def b2_case(monkeypatch, wire):
    assert importlib.util.find_spec("core.release_emotions") is not None, (
        "D14 requires core.release_emotions.execute; absent on the pinned baseline"
    )
    block1 = importlib.import_module("core.block1")
    recordings = importlib.import_module("api.recordings")
    s3 = MemoryS3()
    recording_id = "ab" * 16
    s3.seed(recording_id, body=AUDIO)
    monkeypatch.setattr(recordings, "storage", lambda: s3)
    transcript = rich_transcript()

    def transcribe(path, *args, **kwargs):
        assert os.environ["BLOCK1_ASR_DIR"] == "synthetic-offline-asr-model"
        assert os.environ["BLOCK1_DIAR_DIR"] == "synthetic-offline-diar-model"
        assert path.read_bytes() == AUDIO
        return copy.deepcopy(transcript)

    monkeypatch.setattr(block1, "transcribe_audio", transcribe)
    # Install public doubles before fresh imports, including from-import users.
    core = importlib.import_module("core")
    for name in ("workspace_stages", "release_emotions"):
        monkeypatch.setattr(core, name, None, raising=False)
        monkeypatch.delitem(sys.modules, f"core.{name}", raising=False)
    execute = entrypoint("core.release_emotions", "execute")
    stages = entrypoint("core.workspace_stages", "execute")
    context = {
        "recordingId": recording_id,
        "actionId": "cd" * 16,
        "snapshotId": None,
        "audioBytes": AUDIO,
        "outputs": {},
    }
    # Use the public ASR producer, not an invented private artifact field.
    context["outputs"]["asr"] = stages("asr", copy.deepcopy(context))
    monkeypatch.setenv("BLOCK2_URL", B2_URL)
    monkeypatch.setenv("BLOCK2_SERVICE_TOKEN", TOKEN)
    wire["allowed"] = {("POST", B2_URL)}
    rows = []
    for index, utterance in enumerate(transcript["utterances"]):
        rows.append(
            {
                "id": f"block1-u{index + 1:04d}-s0001",
                "role": utterance["role"],
                "text": utterance["text"],
                "start_ms": utterance["start_ms"],
                "end_ms": utterance["end_ms"],
                "T": 0,
                "A": None,
                "S": 0,
                "basis": "factual",
                "quote": "Верно?",
                "reason": None,
                "audio_reason": "mixed_unbounded_timing"
                if index == 0
                else "unknown_role",
                "speaker_id": utterance["speaker_id"],
                "timing_status": utterance["timing_status"],
                "utterance_index": index,
                "sentence_index": 0,
                "utterance_timing_status": utterance["timing_status"],
                "words": copy.deepcopy(utterance["sentences"][0]["words"]),
            }
        )
    reply = {
        "segments": rows,
        "model_versions": {
            "audio": None,
            "text": MODEL,
            "fusion": "block2-v1:w=0.70,delta=1.5",
        },
        "words": [
            {
                "id": 1,
                "speaker": "operator",
                "text": "Верно?",
                "time": 1.2,
                "start_ms": 1200,
                "end_ms": 1700,
                "emotion": 0,
            }
        ],
        "word_omissions": [
            {
                "segment_id": rows[1]["id"],
                "word_index": 0,
                "text": "Верно?",
                "reason": "timing_unavailable",
            }
        ],
        "word_projection": {
            "time_unit": "seconds",
            "speaker_values": ["operator", "customer", "unknown"],
            "emotion_scope": "sentence",
            "complete": False,
            "omitted_count": 1,
        },
        "upstream": {
            "version": "block1-v1",
            "mode": "mixed",
            "duration_ms": 3000,
            "source_channels": 1,
            "warnings": [],
            "analysis_layout": "mixed",
        },
    }
    wire["reply"] = lambda request: httpx.Response(200, json=reply)
    return execute, context, transcript, reply, s3


def test_b2_public_http_private_audio_rich_transcript_exact_ids_no_fake_times(
    monkeypatch, wire
):
    execute, context, transcript, reply, s3 = b2_case(monkeypatch, wire)
    before = copy.deepcopy(context)
    storage_before = s3.snapshot()
    result = execute(context)
    assert len(wire["calls"]) == 1
    request = wire["calls"][0]
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    parts = multipart(request)
    assert {"audio", "transcript"} <= parts.keys() <= {"audio", "transcript", "layout"}
    assert parts["audio"].get_filename()
    assert parts["audio"].get_payload(decode=True) == AUDIO
    assert parts["transcript"].get_filename() is None
    assert json.loads(parts["transcript"].get_payload(decode=True)) == transcript
    if "layout" in parts:
        assert parts["layout"].get_payload(decode=True) == b"mixed"
    assert isinstance(result, dict) and len(result["emotions"]) == 2
    source_ids = [segment["id"] for segment in context["outputs"]["asr"]["segments"]]
    assert len(set(source_ids)) == 2
    for item, source_id, source in zip(
        result["emotions"], source_ids, reply["segments"], strict=True
    ):
        # D8 does not name the identity property of an emotion item. Check its
        # value without prescribing id versus segmentId; never match by text.
        assert source_id in item.values(), "B2 must map back to exact ASR segment IDs"
        assert {key: item[key] for key in ("T", "A", "S")} == {
            key: source[key] for key in ("T", "A", "S")
        }
        for key in ("start_ms", "end_ms", "startMs", "endMs"):
            if key in item:
                assert (
                    item[key]
                    == source[{"startMs": "start_ms", "endMs": "end_ms"}.get(key, key)]
                )
    assert context == before and s3.snapshot() == storage_before


def test_b2_shuffled_response_maps_distinct_scores_by_ids_not_repeated_text(
    monkeypatch, wire
):
    execute, context, _, reply, _ = b2_case(monkeypatch, wire)
    source_ids = [segment["id"] for segment in context["outputs"]["asr"]["segments"]]
    assert len(set(source_ids)) == 2
    assert reply["segments"][0]["text"] == reply["segments"][1]["text"]
    expected = {}
    for source_id, row, score in zip(
        source_ids, reply["segments"], (0.5, -0.5), strict=True
    ):
        row.update(T=score, S=score, basis="contextual")
        expected[source_id] = {key: row[key] for key in ("T", "A", "S")}
    reply["words"][0]["emotion"] = 0.5
    reply["segments"] = list(reversed(reply["segments"]))

    # A legitimate shuffle must succeed, not merely fail closed. Attribute by
    # original IDs without imposing an order on the returned emotion items.
    result = execute(copy.deepcopy(context))
    assert len(wire["calls"]) == 1
    assert isinstance(result, dict) and len(result["emotions"]) == 2
    for source_id, scores in expected.items():
        matches = [item for item in result["emotions"] if source_id in item.values()]
        assert len(matches) == 1, "Each exact ASR ID must receive one B2 result"
        assert {key: matches[0][key] for key in scores} == scores, (
            "Shuffled B2 scores must follow sentence IDs, not response order/text"
        )


def test_b2_rejects_malformed_success_instead_of_publishing_emotions(monkeypatch, wire):
    execute, context, _, valid_reply, _ = b2_case(monkeypatch, wire)
    changed_id = copy.deepcopy(valid_reply)
    changed_id["segments"][1]["id"] = "unrelated-evidence"
    fake_time = copy.deepcopy(valid_reply)
    fake_time["segments"][1].update(start_ms=0, end_ms=500)
    malformed = [
        {},
        {**valid_reply, "segments": []},
        {**valid_reply, "segments": [valid_reply["segments"][0]] * 2},
        changed_id,
        fake_time,
        {
            **valid_reply,
            "segments": [
                {**valid_reply["segments"][0], "S": "not-a-score"},
                valid_reply["segments"][1],
            ],
        },
    ]
    for reply in malformed:
        wire["reply"] = lambda request, reply=reply: httpx.Response(200, json=reply)
        previous = len(wire["calls"])
        failure(
            lambda: execute(copy.deepcopy(context)),
            r"block.?2|emotion|response|invalid|segment|эмоц|ответ",
        )
        assert len(wire["calls"]) == previous + 1, "Failure must reach public B2"


def test_b2_requires_service_token_before_sending_private_data(monkeypatch, wire):
    execute, context, _, _, _ = b2_case(monkeypatch, wire)
    monkeypatch.delenv("BLOCK2_SERVICE_TOKEN")
    failure(lambda: execute(context), r"block.?2|token|config|токен|настро")
    assert wire["calls"] == []
