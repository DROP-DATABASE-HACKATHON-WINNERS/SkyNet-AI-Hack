"""Integration checks for the block1 transcription contract.

Assumptions kept explicit here:

* ``GET /api/calls/{id}/block1`` returns the persisted block1-v1 dictionary at the
  top level.
* Separate mode is exercised with a stereo WAV: the API accepts one file, and its
  left/right channels carry the two speakers.
* Input validation may answer 400 or 422; both are explicit rejections.
* Only inference and queue submission are patched. The API, database, worker,
  legacy-segment mapping and staleness checks run for real.
"""

from __future__ import annotations

import copy
import importlib
import io
import threading
import wave
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

MANUAL_TRANSCRIPT = (
    "00:00 Оператор: Здравствуйте, это поддержка.\n"
    "00:04 Клиент: Нужно проверить адрес.\n"
)
MANUAL_TEXTS = ["Здравствуйте, это поддержка.", "Нужно проверить адрес."]
OPERATOR_TEXT = "Добрый день, поддержка."
CUSTOMER_TEXT = "Здравствуйте, нужно проверить адрес."
UNKNOWN_TEXT = "Уточните, пожалуйста."
WARNINGS = ["Низкая уверенность в одном слове."]


def _wav_bytes(channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(8000)
        writer.writeframes(b"\x00\x00" * 800 * channels)
    return buffer.getvalue()


def _word(
    text: str,
    start_ms: int | None,
    end_ms: int | None,
    char_start: int,
    char_end: int,
    timing_status: str = "ok",
) -> dict[str, Any]:
    return {
        "text": text,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "char_start": char_start,
        "char_end": char_end,
        "timing_status": timing_status,
    }


def _sentence(text: str, words: list[dict[str, Any]]) -> dict[str, Any]:
    return {"text": text, "words": words}


def _utterance(
    speaker_id: str,
    role: str,
    text: str,
    start_ms: int | None,
    end_ms: int | None,
    words: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "speaker_id": speaker_id,
        "role": role,
        "text": text,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "sentences": [_sentence(text, words)],
    }


def _block1_payload(mode: str = "mixed", *, null_timing: bool = False) -> dict[str, Any]:
    utterances = [
        _utterance(
            "SPEAKER_00",
            "operator",
            OPERATOR_TEXT,
            0,
            1200,
            [
                _word("Добрый", 0, 600, 0, 6),
                _word("день", 650, 1100, 8, 12),
            ],
        ),
        _utterance(
            "SPEAKER_01",
            "customer",
            CUSTOMER_TEXT,
            1300,
            3000,
            [
                _word("Здравствуйте", 1300, 1900, 0, 12),
                _word("адрес", 2400, 3000, 30, 35),
            ],
        ),
        _utterance(
            "SPEAKER_02",
            "unknown",
            UNKNOWN_TEXT,
            3100,
            4200,
            [
                _word("Уточните", 3100, 3600, 0, 8),
                _word("пожалуйста", 3650, 4200, 10, 19),
            ],
        ),
    ]
    if null_timing:
        unknown = utterances[2]
        unknown["start_ms"] = None
        unknown["end_ms"] = None
        word = unknown["sentences"][0]["words"][0]
        word["start_ms"] = None
        word["end_ms"] = None
        word["timing_status"] = "missing"
    return {
        "version": "block1-v1",
        "mode": mode,
        "duration_ms": 5200,
        "utterances": utterances,
        "warnings": list(WARNINGS),
    }


class FakeBlock1:
    def __init__(
        self,
        payload: dict[str, Any],
        *,
        error: BaseException | None = None,
        on_call: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.payload = payload
        self.error = error
        self.on_call = on_call
        self.calls: list[dict[str, Any]] = []

    def __call__(self, source: Path, mode: str, left_role: str) -> dict[str, Any]:
        record = {
            "source": source,
            "mode": mode,
            "left_role": left_role,
            "source_is_path": isinstance(source, Path),
            "source_exists": Path(source).exists(),
        }
        self.calls.append(record)
        if self.on_call is not None:
            self.on_call(record)
        if self.error is not None:
            raise self.error
        return copy.deepcopy(self.payload)


def _install_inference(monkeypatch: pytest.MonkeyPatch, fake: FakeBlock1) -> list[str]:
    """Replace the block1 inference seam, whether it is imported directly or lazily."""
    touched: list[str] = []
    try:
        block1 = importlib.import_module("core.block1")
    except ImportError:
        block1 = None
    worker = importlib.import_module("pipelines.worker")
    if block1 is not None:
        original = getattr(block1, "transcribe_audio", None)
        if original is not None:
            monkeypatch.setattr(block1, "transcribe_audio", fake)
            touched.append("core.block1.transcribe_audio")
            for name, value in vars(worker).items():
                if value is original:
                    monkeypatch.setattr(worker, name, fake)
                    touched.append(f"pipelines.worker.{name}")
    return touched


@pytest.fixture
def api_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    database_path = (tmp_path / "integration.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    monkeypatch.setenv("LOCAL_AUDIO_DIR", str(tmp_path / "audio"))
    monkeypatch.setenv("SEED_DEMO_DATA", "false")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("ASR_MODEL", "")
    block1_dir = tmp_path / "block1-asr"
    block1_dir.mkdir()
    monkeypatch.setenv("BLOCK1_ASR_DIR", str(block1_dir))
    for name in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET"):
        monkeypatch.delenv(name, raising=False)

    core_database = importlib.import_module("core.database")
    engine = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"check_same_thread": False},
    )
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    old_session_factory = core_database.SessionLocal
    monkeypatch.setattr(core_database, "engine", engine)
    monkeypatch.setattr(core_database, "SessionLocal", session_factory)

    api_main = importlib.import_module("api.workspace")
    worker = importlib.import_module("pipelines.worker")
    for module in (api_main, worker):
        for name, value in vars(module).items():
            if value is old_session_factory:
                monkeypatch.setattr(module, name, session_factory)
    core_database.init_database()

    queued: list[str] = []

    def record_enqueue(*args: Any, **kwargs: Any) -> bool:
        call_id = args[0] if args else kwargs.get("call_id", "")
        queued.append(str(call_id))
        return True

    monkeypatch.setattr(api_main, "enqueue_transcription", record_enqueue, raising=False)
    try:
        queueing = importlib.import_module("core.queueing")
    except ModuleNotFoundError:
        pass
    else:
        monkeypatch.setattr(queueing, "enqueue_transcription", record_enqueue, raising=False)

    try:
        with TestClient(api_main.app) as client:
            yield SimpleNamespace(client=client, worker=worker, queued=queued)
    finally:
        engine.dispose()


def _create_call(
    client: TestClient,
    *,
    transcript: str | None = None,
    channels: int = 1,
    **form: str,
) -> dict[str, Any]:
    data = {"agent_name": "Тест", **form}
    if transcript is not None:
        data["transcript"] = transcript
    response = client.post(
        "/api/calls",
        files={"file": ("call.wav", _wav_bytes(channels), "audio/wav")},
        data=data,
    )
    assert response.status_code == 201, response.text
    return response.json()


def _call_detail(client: TestClient, call_id: str) -> dict[str, Any]:
    response = client.get(f"/api/calls/{call_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _segments(client: TestClient, call_id: str) -> list[dict[str, Any]]:
    return _call_detail(client, call_id)["segments"]


def _block1_response(client: TestClient, call_id: str):
    return client.get(f"/api/calls/{call_id}/block1")


def _assert_block1_payload(payload: dict[str, Any], mode: str) -> None:
    assert payload["version"] == "block1-v1"
    assert payload["mode"] == mode
    assert payload["duration_ms"] == 5200
    assert payload["warnings"] == WARNINGS
    utterances = {item["text"]: item for item in payload["utterances"]}
    assert set(utterances) == {OPERATOR_TEXT, CUSTOMER_TEXT, UNKNOWN_TEXT}
    assert utterances[OPERATOR_TEXT]["speaker_id"] == "SPEAKER_00"
    assert utterances[OPERATOR_TEXT]["role"] == "operator"
    assert utterances[OPERATOR_TEXT]["start_ms"] == 0
    assert utterances[OPERATOR_TEXT]["end_ms"] == 1200
    assert utterances[CUSTOMER_TEXT]["speaker_id"] == "SPEAKER_01"
    assert utterances[CUSTOMER_TEXT]["role"] == "customer"
    assert utterances[CUSTOMER_TEXT]["start_ms"] == 1300
    assert utterances[CUSTOMER_TEXT]["end_ms"] == 3000
    assert utterances[UNKNOWN_TEXT]["speaker_id"] == "SPEAKER_02"
    assert utterances[UNKNOWN_TEXT]["role"] == "unknown"
    assert utterances[UNKNOWN_TEXT]["start_ms"] == 3100
    assert utterances[UNKNOWN_TEXT]["end_ms"] == 4200
    for utterance in utterances.values():
        assert set(utterance) >= {
            "speaker_id",
            "role",
            "text",
            "start_ms",
            "end_ms",
            "sentences",
        }
        for sentence in utterance["sentences"]:
            assert set(sentence) >= {"text", "words"}
            for word in sentence["words"]:
                assert set(word) >= {
                    "text",
                    "start_ms",
                    "end_ms",
                    "char_start",
                    "char_end",
                    "timing_status",
                }


def _assert_manual_segments(client: TestClient, call_id: str) -> None:
    segments = _segments(client, call_id)
    assert [item["text"] for item in segments] == MANUAL_TEXTS
    assert [item["speaker"] for item in segments] == ["operator", "client"]


def test_create_call_defaults_to_mixed_and_unknown(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    assert len(fake.calls) == 1, "worker did not call core.block1.transcribe_audio"
    record = fake.calls[0]
    assert record["mode"] == "mixed"
    assert record["left_role"] == "unknown"
    assert record["source_is_path"] is True
    assert record["source_exists"] is True


def test_create_call_separate_mode_passes_left_role_to_worker(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(
        api_stack.client,
        channels=2,
        transcript_mode="separate",
        left_role="customer",
    )
    fake = FakeBlock1(_block1_payload(mode="separate"))
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    assert len(fake.calls) == 1, "worker did not call core.block1.transcribe_audio"
    record = fake.calls[0]
    assert record["mode"] == "separate"
    assert record["left_role"] == "customer"
    response = _block1_response(api_stack.client, call["id"])
    assert response.status_code == 200, response.text
    _assert_block1_payload(response.json(), "separate")


@pytest.mark.parametrize("left_role", ["operator", "customer"])
def test_mixed_mode_rejects_known_left_role(
    api_stack: SimpleNamespace, left_role: str
) -> None:
    """The contract does not prescribe 400 versus 422, only an explicit rejection."""
    before = api_stack.client.get("/api/calls").json()
    response = api_stack.client.post(
        "/api/calls",
        files={"file": ("call.wav", _wav_bytes(), "audio/wav")},
        data={"transcript_mode": "mixed", "left_role": left_role},
    )

    assert response.status_code in (400, 422), response.text
    after = api_stack.client.get("/api/calls").json()
    assert len(after) == len(before)


@pytest.mark.parametrize(
    "form",
    [
        {"transcript_mode": "stereo"},
        {"transcript_mode": "separate", "left_role": "agent"},
    ],
)
def test_create_call_rejects_invalid_block1_enum_values(
    api_stack: SimpleNamespace, form: dict[str, str]
) -> None:
    before = api_stack.client.get("/api/calls").json()
    response = api_stack.client.post(
        "/api/calls",
        files={"file": ("call.wav", _wav_bytes(), "audio/wav")},
        data=form,
    )

    assert response.status_code in (400, 422), response.text
    after = api_stack.client.get("/api/calls").json()
    assert len(after) == len(before)


def test_file_plus_manual_transcript_is_not_queued(api_stack: SimpleNamespace) -> None:
    call = _create_call(api_stack.client, transcript=MANUAL_TRANSCRIPT)

    assert call["processing_status"] == "analysis_ready"
    assert call["processing_stage"] == "manual_transcript"
    assert api_stack.queued == []
    _assert_manual_segments(api_stack.client, call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 404


def test_worker_does_not_overwrite_manual_transcript(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client, transcript=MANUAL_TRANSCRIPT)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    detail = _call_detail(api_stack.client, call["id"])
    assert detail["processing_stage"] == "manual_transcript"
    _assert_manual_segments(api_stack.client, call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 404


def test_worker_mixed_persists_rich_block1_payload(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    response = _block1_response(api_stack.client, call["id"])
    assert response.status_code == 200, response.text
    _assert_block1_payload(response.json(), "mixed")


def test_worker_maps_customer_role_to_legacy_client_speaker(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    rows = [
        (item["speaker"], item["text"], item["start_ms"], item["end_ms"])
        for item in _segments(api_stack.client, call["id"])
    ]
    assert rows == [
        ("operator", OPERATOR_TEXT, 0, 1200),
        ("client", CUSTOMER_TEXT, 1300, 3000),
        ("unknown", UNKNOWN_TEXT, 3100, 4200),
    ]


def test_worker_retains_null_timings_instead_of_fabricating_them(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload(null_timing=True))
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    response = _block1_response(api_stack.client, call["id"])
    assert response.status_code == 200, response.text
    payload = response.json()
    unknown = next(
        item for item in payload["utterances"] if item["text"] == UNKNOWN_TEXT
    )
    assert unknown["start_ms"] is None
    assert unknown["end_ms"] is None
    word = unknown["sentences"][0]["words"][0]
    assert word["start_ms"] is None
    assert word["end_ms"] is None
    assert word["timing_status"] == "missing"


def test_worker_second_delivery_does_not_rerun_or_duplicate(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])
    first_response = _block1_response(api_stack.client, call["id"])
    assert first_response.status_code == 200, first_response.text
    first_segments = _segments(api_stack.client, call["id"])

    api_stack.worker.transcribe_call(call["id"])

    assert len(fake.calls) == 1
    second_response = _block1_response(api_stack.client, call["id"])
    assert second_response.status_code == 200, second_response.text
    assert second_response.json()["utterances"] == first_response.json()["utterances"]
    assert _segments(api_stack.client, call["id"]) == first_segments


def test_worker_reports_model_failure_without_partial_results(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload(), error=RuntimeError("fake model exploded"))
    _install_inference(monkeypatch, fake)

    api_stack.worker.transcribe_call(call["id"])

    detail = _call_detail(api_stack.client, call["id"])
    assert detail["processing_status"] == "failed"
    assert "fake model exploded" in (detail["processing_error"] or "")
    assert detail["segments"] == []
    assert _block1_response(api_stack.client, call["id"]).status_code == 404


def test_block1_endpoint_returns_404_before_processing(api_stack: SimpleNamespace) -> None:
    call = _create_call(api_stack.client)

    assert _block1_response(api_stack.client, call["id"]).status_code == 404


def test_block1_endpoint_returns_404_for_unknown_call(api_stack: SimpleNamespace) -> None:
    assert _block1_response(api_stack.client, "missing-call").status_code == 404


def test_manual_edit_invalidates_existing_block1_payload(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)
    api_stack.worker.transcribe_call(call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 200

    response = api_stack.client.put(
        f"/api/calls/{call['id']}/transcript",
        json={"transcript": MANUAL_TRANSCRIPT},
    )

    assert response.status_code == 200, response.text
    detail = _call_detail(api_stack.client, call["id"])
    assert detail["processing_stage"] == "manual_transcript"
    _assert_manual_segments(api_stack.client, call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 404


def test_redelivery_after_manual_edit_does_not_restore_block1(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    fake = FakeBlock1(_block1_payload())
    _install_inference(monkeypatch, fake)
    api_stack.worker.transcribe_call(call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 200
    response = api_stack.client.put(
        f"/api/calls/{call['id']}/transcript",
        json={"transcript": MANUAL_TRANSCRIPT},
    )
    assert response.status_code == 200, response.text

    api_stack.worker.transcribe_call(call["id"])

    _assert_manual_segments(api_stack.client, call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 404


def test_manual_edit_during_inference_wins_over_stale_model_result(
    api_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = _create_call(api_stack.client)
    started = threading.Event()
    edited = threading.Event()

    def wait_for_manual_edit(_record: dict[str, Any]) -> None:
        started.set()
        if not edited.wait(timeout=5):
            raise AssertionError("manual transcript edit did not finish")

    fake = FakeBlock1(_block1_payload(), on_call=wait_for_manual_edit)
    _install_inference(monkeypatch, fake)
    worker_errors: list[Exception] = []

    def run_worker() -> None:
        try:
            api_stack.worker.transcribe_call(call["id"])
        except Exception as error:  # noqa: BLE001 - thread boundary, asserted below
            worker_errors.append(error)

    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=5), "worker did not start block1 inference"
        response = api_stack.client.put(
            f"/api/calls/{call['id']}/transcript",
            json={"transcript": MANUAL_TRANSCRIPT},
        )
        assert response.status_code == 200, response.text
    finally:
        edited.set()
        thread.join(timeout=10)

    assert not thread.is_alive()
    assert worker_errors == []
    detail = _call_detail(api_stack.client, call["id"])
    assert detail["processing_stage"] == "manual_transcript"
    _assert_manual_segments(api_stack.client, call["id"])
    assert _block1_response(api_stack.client, call["id"]).status_code == 404
