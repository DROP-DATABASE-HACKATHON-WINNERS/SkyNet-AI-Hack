from __future__ import annotations

import importlib
import logging
import os
import tempfile
import wave
from pathlib import Path
from typing import Any

from core.analysis import analyze_for_editor
from core.database import SessionLocal, init_database
from core.models import Call, CallTranscription, new_id, utc_now
from core.mono_roles import mono_turns
from core.product_analysis import label
from core.queueing import QUEUE_NAME, processing_lease_seconds
from core.storage import RecordingStorage
from core.transcription_store import (
    PROCESSING_STATUS,
    TERMINAL_STATUSES,
    apply_block1_result,
    apply_legacy_result,
    bounded_error,
    claim_request,
    json_safe_payload,
    mark_failed,
    mark_processing_awaiting,
    stored_routing,
)
from experiments.block2.core import audio_vote, fuse
from redis import Redis
from rq import Queue
from rq.worker import SimpleWorker, Worker

logger = logging.getLogger(__name__)


class AsrWorkerError(RuntimeError):
    """A safe worker-side message that may be shown to the user."""


def transcribe_call(call_id: str, request_id: str | None = None) -> None:
    """Run Block 1 ASR for an upload, with a mixed-only legacy ASR baseline."""
    init_database()
    claim = _claim(call_id, request_id)
    if claim is None:
        return
    token, mode, left_role, audio_key, source_name = claim

    block1_dir = os.getenv("BLOCK1_ASR_DIR", "").strip()
    asr_model = os.getenv("ASR_MODEL", "").strip()
    routerai_enabled = bool(os.getenv("ROUTERAI_API_KEY", "").strip())

    if mode == "separate" and not block1_dir:
        _mark_unavailable(
            call_id,
            token,
            "Режим separate требует BLOCK1_ASR_DIR. Legacy ASR для mono-аудио "
            "не используется; добавьте расшифровку вручную или настройте Block 1.",
        )
        return
    if not block1_dir and not asr_model and not routerai_enabled:
        _mark_unavailable(
            call_id,
            token,
            "ASR не настроен: задайте BLOCK1_ASR_DIR (или ASR_MODEL для mixed).",
        )
        return

    try:
        audio_bytes = RecordingStorage().read(audio_key)
        with tempfile.TemporaryDirectory(prefix="skynet-audio-") as directory:
            source = Path(directory) / _source_name(source_name, audio_key)
            source.write_bytes(audio_bytes)
            if mode == "separate":
                _check_wav_stereo(source)

            if block1_dir:
                payload = json_safe_payload(_run_block1(source, mode, left_role))
                saved = _commit_block1(call_id, token, payload)
            elif asr_model:
                rows, duration_seconds = _legacy_transcribe(source, asr_model)
                saved = _commit_legacy(
                    call_id,
                    token,
                    rows,
                    duration_seconds,
                    "Черновая транскрипция готова. Проверьте роли говорящих и эмоциональные оценки.",
                )
            else:
                from core.routerai_asr import transcribe_with_routerai

                rows, duration_seconds = transcribe_with_routerai(
                    source.read_bytes(), source.name
                )
                saved = _commit_legacy(
                    call_id,
                    token,
                    rows,
                    duration_seconds,
                    "Черновая расшифровка готова через RouterAI. Таймкоды и роли ориентировочные; проверьте их по записи. Эмоции не распознавались.",
                )
        if saved and os.getenv("SKYNET_PRODUCT_DB"):
            _analyze_saved_transcription(call_id, token)
    except Exception as error:  # noqa: BLE001 - worker boundary reports failures
        _mark_failed(call_id, token, _safe_failure(error))


def _claim(
    call_id: str, request_id: str | None
) -> tuple[str, str, str, str, str | None] | None:
    with SessionLocal() as session:
        call = session.get(Call, call_id)
        if call is None or not call.audio_key:
            return None

        transcription = session.get(CallTranscription, call_id)
        if call.processing_stage == "manual_transcript":
            if (
                transcription is not None
                and transcription.status not in TERMINAL_STATUSES
            ):
                transcription.status = "manual"
                transcription.error = None
                transcription.updated_at = utc_now()
                session.commit()
            return None

        if transcription is None:
            token = request_id or new_id()
            transcription = CallTranscription(
                call_id=call_id,
                request_id=token,
                mode="mixed",
                left_role="unknown",
                status="processing",
            )
            session.add(transcription)
            session.flush()
            mode, left_role = "mixed", "unknown"
        else:
            token = transcription.request_id
            if (
                request_id is not None
                and request_id != token
                and transcription.status != PROCESSING_STATUS
            ):
                return None
            if transcription.status in TERMINAL_STATUSES:
                # Duplicate delivery after ready/manual/legacy is a no-op.
                return None
            claim_token = request_id or token
            owner_token = claim_request(
                session, call_id, claim_token, processing_lease_seconds()
            )
            if owner_token is None:
                # Another live delivery owns processing; never steal live work.
                session.rollback()
                return None
            if owner_token != claim_token:
                logger.warning(
                    "Recovered stale ASR processing lease for call %s", call_id
                )
            token = owner_token
            try:
                mode, left_role = stored_routing(
                    transcription.mode, transcription.left_role
                )
            except (TypeError, ValueError):
                mark_failed(
                    session,
                    call_id,
                    token,
                    "Некорректные параметры маршрутизации ASR в базе.",
                )
                session.commit()
                return None

        call.processing_status = "processing"
        call.processing_stage = "block1_asr" if mode == "separate" else "transcription"
        call.processing_error = None
        audio_key = call.audio_key
        source_name = call.source_file
        session.commit()
        return token, mode, left_role, audio_key, source_name


def _source_name(source_name: str | None, audio_key: str) -> str:
    suffix = Path(source_name or audio_key).suffix.casefold()
    if suffix not in {".mp3", ".wav", ".m4a", ".ogg", ".webm"}:
        suffix = ".wav"
    return f"source{suffix}"


def _check_wav_stereo(path: Path) -> None:
    """Cheap WAV header check only; Block 1's bounded decoder validates the rest."""
    if path.suffix.casefold() != ".wav":
        return
    try:
        with wave.open(str(path), "rb") as wav:
            channels = int(wav.getnchannels())
    except (OSError, EOFError, ValueError, wave.Error):
        # Let the bounded Block 1 decoder produce the sanitized media error.
        return
    if channels != 2:
        raise AsrWorkerError(
            "Режим separate требует настоящий стереофайл (2 канала); "
            f"получено каналов: {channels}."
        )


def _safe_failure(error: BaseException) -> str:
    """Sanitize failure text before it reaches the API or any log record."""
    if isinstance(error, AsrWorkerError):
        message = str(error)
    else:
        message = bounded_error(error)
    for name in ("BLOCK1_ASR_DIR", "BLOCK1_DIAR_DIR"):
        value = os.getenv(name, "").strip()
        if not value:
            continue
        replacements = {value, os.path.abspath(value)}
        try:
            replacements.add(str(Path(value).resolve()))
        except OSError:
            pass
        for private_path in replacements:
            if private_path:
                message = message.replace(private_path, f"<{name.casefold()}>")
    for private_path in {str(Path.home()), os.path.abspath(os.getcwd())}:
        if private_path:
            message = message.replace(private_path, "<private-path>")
    return f"ASR: {bounded_error(message)}"


def _run_block1(source: Path, mode: str, left_role: str) -> dict[str, Any]:
    module = importlib.import_module("core.block1")
    transcribe_audio = getattr(module, "transcribe_audio", None)
    if not callable(transcribe_audio):
        raise AsrWorkerError("core.block1.transcribe_audio недоступен.")
    result = transcribe_audio(source, mode, left_role)
    if not isinstance(result, dict):
        raise AsrWorkerError("Block 1 ASR вернул не JSON-объект.")
    return result


def _legacy_transcribe(source: Path, model_size: str) -> tuple[list[dict[str, Any]], float | None]:
    import av
    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio

    with av.open(str(source)) as container:
        channels = container.streams.audio[0].codec_context.channels
    split = channels == 2 and os.getenv("ASR_STEREO_ROLES") == "operator,client"
    decoded = decode_audio(str(source), split_stereo=split)
    tracks = zip(("operator", "client"), decoded) if split else [("unknown", decoded)]
    model = WhisperModel(model_size, device=os.getenv("ASR_DEVICE", "cpu"),
                         compute_type=os.getenv("ASR_COMPUTE_TYPE", "int8"),
                         cpu_threads=int(os.getenv("ASR_CPU_THREADS", "2")))
    classifier = None
    if split and os.getenv("EMOTION_AUDIO_MODEL"):
        from transformers import pipeline

        classifier = pipeline("audio-classification", model=os.environ["EMOTION_AUDIO_MODEL"])
    duration = 0.0
    rows: list[dict[str, Any]] = []
    for speaker, samples in tracks:
        segments, info = model.transcribe(samples, language=os.getenv("ASR_LANGUAGE", "ru"),
                                          word_timestamps=True, vad_filter=True)
        duration = max(duration, info.duration)
        for segment in segments:
            for part, role in mono_turns(segment) if channels == 1 else [(segment, speaker)]:
                vote = None
                if classifier:
                    clip = samples[round(part.start * 16000):round(part.end * 16000)]
                    if len(clip):
                        scores = classifier({"array": clip, "sampling_rate": 16000}, top_k=None)
                        vote = audio_vote({item["label"]: item["score"] for item in scores})
                text = part.text.strip()
                if not text:
                    continue
                rows.append({"start_ms": round(part.start * 1000), "end_ms": round(part.end * 1000),
                             "speaker": role, "text": text, "emotion": label(fuse(None, vote)),
                             "audio_vote": vote,
                             "words": [{"text": word.word.strip(), "start_ms": round(word.start * 1000),
                                        "end_ms": max(round(word.start * 1000) + 1, round(word.end * 1000))}
                                       for word in part.words or [] if word.word.strip()],
                             "asr_confidence": max(0.0, min(1.0, 1.0 + float(part.avg_logprob)))})
    if not rows:
        raise AsrWorkerError("В записи не обнаружена речь.")
    return rows, duration


def _analyze_saved_transcription(call_id: str, token: str) -> None:
    with SessionLocal() as session:
        call = session.get(Call, call_id, with_for_update=True)
        if call is None or call.processing_stage not in {"block1_ready", "awaiting_speaker_and_emotion_models"}:
            return
        if call.transcription is None or call.transcription.request_id != token:
            return
        analyze_for_editor(call, session)
        session.commit()


def _commit_block1(call_id: str, token: str, payload: dict[str, Any]) -> bool:
    with SessionLocal() as session:
        call = session.get(Call, call_id)
        if call is None:
            return False
        if not apply_block1_result(session, call, token, payload):
            session.rollback()
            return False
        session.commit()
        return True


def _commit_legacy(
    call_id: str,
    token: str,
    rows: list[dict[str, Any]],
    duration_seconds: float | None,
    message: str,
) -> bool:
    with SessionLocal() as session:
        call = session.get(Call, call_id)
        if call is None:
            return False
        if not apply_legacy_result(
            session, call, token, rows, duration_seconds, message
        ):
            session.rollback()
            return False
        session.commit()
        return True


def _mark_unavailable(call_id: str, token: str, message: str) -> None:
    with SessionLocal() as session:
        if mark_processing_awaiting(session, call_id, token, message):
            session.commit()
        else:
            session.rollback()


def _mark_failed(call_id: str, token: str, message: str) -> None:
    with SessionLocal() as session:
        if mark_failed(session, call_id, token, message):
            session.commit()
        else:
            session.rollback()


def main() -> None:
    init_database()
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    queues = [Queue(QUEUE_NAME, connection=Redis.from_url(redis_url))]
    # RQ 2.12 SpawnWorker monitors children with POSIX os.wait4. Windows
    # SimpleWorker uses TimerDeathPenalty; CUDA phases are isolated by core.block1.
    worker_class = SimpleWorker if os.name == "nt" else Worker
    worker_class(queues).work()


if __name__ == "__main__":
    main()
