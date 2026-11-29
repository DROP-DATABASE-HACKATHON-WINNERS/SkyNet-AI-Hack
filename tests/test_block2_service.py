"""Independent HTTP contract tests: synthetic WAV, no models or real network.

The service implementation is deliberately not inspected by these tests.
TestClient is used without a lifespan context so unrelated startup integrations
are not started. Only the two published model seams are replaced.
"""

import copy
import importlib
import io
import json
import socket
import threading
import wave
from dataclasses import dataclass, field

import numpy as np
import pytest
from fastapi.testclient import TestClient

ENDPOINT = "/api/block2/analyze"
TOKEN = "synthetic-block2-contract-token"
RATE = 16_000
LABELS = ("angry", "neutral", "positive", "sad", "other")


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch):
    original_socketpair = socket.socketpair
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    socketpair_context = threading.local()

    def forbidden(*args, **kwargs):
        pytest.fail("HTTP contract tests must not open real network connections")

    def local_socketpair(*args, **kwargs):
        # Windows implements asyncio's wakeup socketpair through loopback TCP.
        # Limit the exception to this thread and this socketpair construction.
        previous = getattr(socketpair_context, "active", False)
        socketpair_context.active = True
        try:
            return original_socketpair(*args, **kwargs)
        finally:
            socketpair_context.active = previous

    def guarded_connect(original, sock, address):
        if (
            getattr(socketpair_context, "active", False)
            and isinstance(address, tuple)
            and address[0] in ("127.0.0.1", "::1")
        ):
            return original(sock, address)
        return forbidden()

    monkeypatch.setattr(socket, "socketpair", local_socketpair)
    monkeypatch.setattr(
        socket.socket,
        "connect",
        lambda sock, address: guarded_connect(original_connect, sock, address),
    )
    monkeypatch.setattr(
        socket.socket,
        "connect_ex",
        lambda sock, address: guarded_connect(original_connect_ex, sock, address),
    )
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def transcript_row(identifier="s1", role="operator", start=0, end=1000):
    return {
        "id": identifier,
        "text": "Спасибо, всё отлично!",
        "role": role,
        "start_ms": start,
        "end_ms": end,
    }


def probabilities(winner):
    return {label: 0.9 if label == winner else 0.025 for label in LABELS}


def waveform(channels=1):
    """Return a two-second PCM WAV and its exact normalized samples."""
    time = np.arange(2 * RATE) / RATE
    left = 0.22 * np.sin(2 * np.pi * 211 * time)
    right = 0.67 * np.sin(2 * np.pi * 379 * time)
    signal = left[:, None] if channels == 1 else np.column_stack((left, right))
    pcm = np.rint(signal * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(pcm.tobytes())
    return buffer.getvalue(), pcm.astype(np.float64) / 32768


@dataclass
class ModelStubs:
    text_score: float | None = 1
    audio_probabilities: dict = field(default_factory=lambda: probabilities("neutral"))
    text_calls: list = field(default_factory=list)
    audio_calls: list = field(default_factory=list)
    text_error: Exception | None = None
    audio_error: Exception | None = None
    text_override: dict | None = None

    def score_text(self, rows):
        rows = list(rows)
        self.text_calls.append(copy.deepcopy(rows))
        if self.text_error is not None:
            raise self.text_error
        result = {}
        for row in rows:
            score = self.text_score
            result[row["id"]] = {
                "id": row["id"],
                "text_score": score,
                "basis": "unclear"
                if score is None
                else "factual"
                if score == 0
                else "explicit",
                "quote": None if score is None else row["text"],
            }
            if self.text_override is not None:
                result[row["id"]].update(self.text_override)
        return result

    def score_audio(self, samples_1d, rate):
        samples = np.asarray(samples_1d)
        assert samples.ndim == 1, "Model seam must receive mono samples"
        assert rate == RATE
        assert samples.size > 0
        assert np.isfinite(samples).all()
        self.audio_calls.append((samples.copy(), rate))
        if self.audio_error is not None:
            raise self.audio_error
        return dict(self.audio_probabilities)

    def assert_not_called(self):
        assert self.text_calls == []
        assert self.audio_calls == []


@pytest.fixture
def service_client(monkeypatch):
    monkeypatch.setenv("BLOCK2_SERVICE_TOKEN", TOKEN)
    service = importlib.import_module("core.block2.service")
    assert callable(service.analyze), (
        "The public service.analyze entry point is required"
    )
    stubs = ModelStubs()
    monkeypatch.setattr(service, "score_text", stubs.score_text)
    monkeypatch.setattr(service, "score_audio", stubs.score_audio)
    main = importlib.import_module("api.main")
    client = TestClient(main.create_app(), raise_server_exceptions=False)
    try:
        yield client, stubs
    finally:
        client.close()


def post(client, rows=None, *, channels=1, layout="mixed", audio=None, auth=TOKEN):
    if rows is None:
        rows = [transcript_row()]
    if audio is None:
        audio = waveform(channels)[0]
    headers = {} if auth is None else {"Authorization": f"Bearer {auth}"}
    return client.post(
        ENDPOINT,
        headers=headers,
        files={"audio": ("synthetic.wav", audio, "audio/wav")},
        data={"transcript": json.dumps(rows, ensure_ascii=False), "layout": layout},
    )


def segments(response, count=1):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    result = response.json()["segments"]
    assert isinstance(result, list)
    assert len(result) == count
    for row in result:
        assert {"id", "start_ms", "end_ms", "T", "A", "S", "reason"} <= row.keys()
    return result


def assert_score(actual, expected):
    if expected is None:
        assert actual is None
    else:
        assert not isinstance(actual, bool)
        assert actual == pytest.approx(expected)


@pytest.mark.parametrize("configured_token", [None, ""])
def test_unconfigured_service_returns_503(
    service_client, monkeypatch, configured_token
):
    _client, stubs = service_client
    if configured_token is None:
        monkeypatch.delenv("BLOCK2_SERVICE_TOKEN", raising=False)
    else:
        monkeypatch.setenv("BLOCK2_SERVICE_TOKEN", configured_token)
    # Recreate after configuration changes: implementations may read it at creation.
    main = importlib.import_module("api.main")
    with_client = TestClient(main.create_app(), raise_server_exceptions=False)
    try:
        assert post(with_client).status_code == 503
    finally:
        with_client.close()
    stubs.assert_not_called()


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Bearer wrong-synthetic-token",
        "Bearer",
        "Basic synthetic",
        f"Bearer {TOKEN}extra",
    ],
)
def test_missing_or_wrong_authorization_returns_401(service_client, authorization):
    client, stubs = service_client
    headers = {} if authorization is None else {"Authorization": authorization}
    response = client.post(
        ENDPOINT,
        headers=headers,
        files={"audio": ("synthetic.wav", waveform()[0], "audio/wav")},
        data={"transcript": json.dumps([transcript_row()]), "layout": "mixed"},
    )
    assert response.status_code == 401
    stubs.assert_not_called()


def test_canonical_output_preserves_identity_timing_and_weighted_scores(service_client):
    client, stubs = service_client
    rows = [transcript_row("later", "customer", 1000, 2000), transcript_row("first")]
    actual = segments(post(client, rows), 2)
    assert {row["id"] for row in actual} == {"later", "first"}
    for source in rows:
        result = next(row for row in actual if row["id"] == source["id"])
        for key in ("id", "role", "start_ms", "end_ms"):
            assert result[key] == source[key]
        assert_score(result["T"], 1)
        assert_score(result["A"], 0)
        assert_score(result["S"], 0.70)
        assert result["basis"] == "explicit"
        assert result["quote"] == source["text"]
    scored_rows = [row for batch in stubs.text_calls for row in batch]
    assert len(scored_rows) == len(rows)
    assert {row["id"] for row in scored_rows} == {row["id"] for row in rows}
    for source in rows:
        scored = next(row for row in scored_rows if row["id"] == source["id"])
        for key, value in source.items():
            assert scored[key] == value
    assert len(stubs.audio_calls) == 2


@pytest.mark.parametrize(
    ("text_score", "winner", "expected_audio", "expected_score", "reason"),
    [
        (0, "positive", 1, 0.30, None),
        (0.5, "neutral", 0, 0.35, None),
        (-0.5, "neutral", 0, -0.35, None),
        (1, "positive", 1, 1, None),
        (-1, "angry", -1, -1, None),
        (0.5, "angry", -1, None, "conflict"),
        (-0.5, "positive", 1, None, "conflict"),
        (1, "angry", -1, None, "conflict"),
        (-1, "positive", 1, None, "conflict"),
        (1, "sad", None, 1, None),
        (0, "other", None, 0, None),
        (None, "positive", 1, 0.5, None),
        (None, "angry", -1, -0.5, None),
        (None, "neutral", 0, None, "insufficient_evidence"),
        (None, "sad", None, None, "insufficient_evidence"),
    ],
)
def test_fusion_and_semantic_abstention(
    service_client, text_score, winner, expected_audio, expected_score, reason
):
    client, stubs = service_client
    stubs.text_score = text_score
    stubs.audio_probabilities = probabilities(winner)
    row = segments(post(client))[0]
    assert_score(row["T"], text_score)
    assert_score(row["A"], expected_audio)
    assert_score(row["S"], expected_score)
    if reason is not None:
        assert row["reason"] == reason
    assert len(stubs.text_calls) == len(stubs.audio_calls) == 1


@pytest.mark.parametrize("channels", [1, 2])
def test_mixed_overlapping_roles_do_not_get_attributed_audio(service_client, channels):
    client, stubs = service_client
    rows = [transcript_row(), transcript_row("s2", "customer", 500, 1500)]
    for row in segments(post(client, rows, channels=channels), 2):
        assert row["A"] is None
        assert_score(row["T"], 1)
        assert_score(row["S"], 1)
    assert len(stubs.text_calls) == 1
    assert stubs.audio_calls == []


@pytest.mark.parametrize("role, channel", [("operator", 0), ("customer", 1)])
def test_stereo_overlap_routes_each_role_to_its_own_channel(
    service_client, role, channel
):
    client, stubs = service_client
    other = "customer" if role == "operator" else "operator"
    rows = [transcript_row("target", role), transcript_row("other", other, 500, 1500)]
    wav, samples = waveform(2)
    result = segments(post(client, rows, layout="operator_customer", audio=wav), 2)
    assert all(row["A"] == 0 for row in result)
    assert len(stubs.audio_calls) == 2
    # Match windows without relying on the service's iteration order.
    expected = [
        samples[:RATE, channel],
        samples[RATE // 2 : 3 * RATE // 2, 1 - channel],
    ]
    received = [call[0] for call in stubs.audio_calls]
    for signal in expected:
        assert any(
            candidate.shape == signal.shape
            and np.allclose(candidate, signal, atol=2 / 32768, rtol=0)
            for candidate in received
        ), "Separated stereo was downmixed, swapped, or sliced outside the segment"


@pytest.mark.parametrize("channels", [1, 2])
def test_nonoverlapping_mixed_audio_is_sliced_and_downmixed(service_client, channels):
    client, stubs = service_client
    wav, samples = waveform(channels)
    rows = [transcript_row(start=250, end=1250)]
    assert segments(post(client, rows, audio=wav))[0]["A"] == 0
    assert len(stubs.audio_calls) == 1
    expected = samples[RATE // 4 : 5 * RATE // 4].mean(axis=1)
    np.testing.assert_allclose(
        stubs.audio_calls[0][0], expected, atol=2 / 32768, rtol=0
    )


@pytest.mark.parametrize("layout, channels", [("mixed", 1), ("operator_customer", 2)])
def test_unknown_role_has_no_attributed_audio(service_client, layout, channels):
    client, stubs = service_client
    row = segments(
        post(client, [transcript_row(role="unknown")], layout=layout, channels=channels)
    )[0]
    assert row["role"] == "unknown"
    assert row["A"] is None
    assert row["S"] == 1
    assert stubs.audio_calls == []


@pytest.mark.parametrize(
    "speaker, role", [("Оператор", "operator"), ("Клиент", "customer")]
)
def test_published_transcript_format_is_accepted(service_client, speaker, role):
    client, stubs = service_client
    published = [{"at": 0.25, "end": 1.25, "speaker": speaker, "text": "Спасибо!"}]
    row = segments(post(client, published))[0]
    assert row["id"] is not None
    assert row["role"] == role
    assert row["start_ms"] == 250
    assert row["end_ms"] == 1250
    assert row["T"] == 1
    assert row["S"] == pytest.approx(0.7)
    assert len(stubs.text_calls) == len(stubs.audio_calls) == 1


@pytest.mark.parametrize(
    "rows",
    [
        [transcript_row(), transcript_row()],
        [transcript_row(start=-1)],
        [transcript_row(end=2001)],
        [transcript_row(start=1000, end=1000)],
        [transcript_row(start=1100, end=1000)],
        [dict(transcript_row(), text="")],
        [{key: value for key, value in transcript_row().items() if key != "end_ms"}],
        [],
        {"segments": [transcript_row()]},
        "not-an-array",
        [None],
    ],
    ids=[
        "duplicate-id",
        "negative-start",
        "past-recording",
        "empty-interval",
        "reversed-interval",
        "empty-text",
        "missing-end",
        "empty-array",
        "object",
        "string",
        "null-row",
    ],
)
def test_invalid_transcript_is_422_before_any_model_call(service_client, rows):
    client, stubs = service_client
    assert post(client, rows).status_code == 422
    stubs.assert_not_called()


def test_malformed_json_is_422_before_any_model_call(service_client):
    client, stubs = service_client
    response = client.post(
        ENDPOINT,
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"audio": ("synthetic.wav", waveform()[0], "audio/wav")},
        data={"transcript": "[{broken", "layout": "mixed"},
    )
    assert response.status_code == 422
    stubs.assert_not_called()


@pytest.mark.parametrize(
    "audio", [b"", b"this is not a WAV", b"RIFF\x00\x00\x00\x00WAVE"]
)
def test_invalid_media_is_422_before_any_model_call(service_client, audio):
    client, stubs = service_client
    assert post(client, audio=audio).status_code == 422
    stubs.assert_not_called()


def test_mono_cannot_be_declared_separated_stereo(service_client):
    client, stubs = service_client
    assert post(client, layout="operator_customer").status_code == 422
    stubs.assert_not_called()


def test_unknown_layout_is_422_before_any_model_call(service_client):
    client, stubs = service_client
    assert post(client, layout="guess").status_code == 422
    stubs.assert_not_called()


@pytest.mark.parametrize("missing_field", ["audio", "transcript"])
def test_required_multipart_fields(service_client, missing_field):
    client, stubs = service_client
    files = {"audio": ("synthetic.wav", waveform()[0], "audio/wav")}
    data = {"transcript": json.dumps([transcript_row()]), "layout": "mixed"}
    if missing_field == "audio":
        files = {}
    else:
        del data["transcript"]
    response = client.post(
        ENDPOINT, headers={"Authorization": f"Bearer {TOKEN}"}, files=files, data=data
    )
    assert response.status_code == 422
    stubs.assert_not_called()


@pytest.mark.parametrize("failed_model", ["text", "audio"])
def test_technical_model_failure_is_http_error_not_semantic_null(
    service_client, failed_model
):
    client, stubs = service_client
    setattr(stubs, f"{failed_model}_error", RuntimeError("synthetic inference failure"))
    response = post(client)
    assert 500 <= response.status_code < 600, response.text
    calls = stubs.text_calls if failed_model == "text" else stubs.audio_calls
    assert len(calls) == 1, "The failing model seam must actually have been exercised"


@pytest.mark.parametrize(
    "override", [{"id": "wrong-id"}, {"quote": "Несуществующая цитата"}]
)
def test_invalid_text_model_response_is_technical_error(service_client, override):
    client, stubs = service_client
    stubs.text_override = override
    response = post(client)
    assert 500 <= response.status_code < 600, response.text
    assert len(stubs.text_calls) == 1


def test_invalid_audio_probabilities_are_technical_error(service_client):
    client, stubs = service_client
    stubs.audio_probabilities = {"positive": float("nan")}
    response = post(client)
    assert 500 <= response.status_code < 600, response.text
    assert len(stubs.audio_calls) == 1
