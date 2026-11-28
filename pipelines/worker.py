from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from redis import Redis
from rq import Queue, Worker
from sqlalchemy import select

from core.database import SessionLocal, init_database
from core.models import Call, TranscriptSegment
from core.storage import RecordingStorage


def transcribe_call(call_id: str) -> None:
    """Use RouterAI when configured; otherwise use the optional local Whisper model."""
    init_database()
    with SessionLocal() as session:
        call = session.get(Call, call_id)
        if not call or not call.audio_key:
            return
        call.processing_status = "processing"
        call.processing_stage = "transcription"
        session.commit()
        audio_key = call.audio_key
        source_file = call.source_file or "recording.mp3"

    if os.getenv("ROUTERAI_API_KEY", "").strip():
        try:
            from core.routerai_asr import transcribe_with_routerai

            rows, duration_seconds = transcribe_with_routerai(RecordingStorage().read(audio_key), source_file)
            with SessionLocal() as session:
                call = session.get(Call, call_id)
                if not call:
                    return
                session.query(TranscriptSegment).filter_by(call_id=call_id).delete()
                for row in rows:
                    session.add(TranscriptSegment(
                        call_id=call_id,
                        start_ms=int(row["start_ms"]),
                        end_ms=int(row["end_ms"]),
                        speaker=str(row["speaker"]),
                        text=str(row["text"]),
                        emotion="unknown",
                    ))
                call.duration_seconds = duration_seconds
                call.processing_status = "analysis_ready"
                call.processing_stage = "transcription_ready_for_review"
                call.processing_error = "Черновая расшифровка готова через RouterAI. Таймкоды и роли ориентировочные; проверьте их по записи. Эмоции не распознавались."
                session.flush()
                from core.analysis import analyze_call
                analyze_call(call, session)
                session.commit()
            return
        except Exception as error:
            _mark_failed(call_id, f"Распознавание через RouterAI не удалось: {error}")
            return

    model_size = os.getenv("ASR_MODEL", "").strip()
    if not model_size:
        _mark_needs_transcript(call_id, "ASR_MODEL не задан. Добавьте его в окружение и запустите audio worker.")
        return

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        _mark_needs_transcript(call_id, "Пакет faster-whisper не установлен. Аудио сохранено; можно добавить расшифровку вручную.")
        return

    try:
        audio_bytes = RecordingStorage().read(audio_key)
        with tempfile.TemporaryDirectory(prefix="skynet-audio-") as directory:
            source = Path(directory) / "source.mp3"
            normalized = Path(directory) / "normalized.wav"
            source.write_bytes(audio_bytes)
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-ac", "1", "-ar", "16000", str(normalized)],
                check=True, timeout=300,
            )
            model = WhisperModel(model_size, device=os.getenv("ASR_DEVICE", "cpu"), compute_type=os.getenv("ASR_COMPUTE_TYPE", "int8"))
            segments, info = model.transcribe(str(normalized), language=os.getenv("ASR_LANGUAGE", "ru"), word_timestamps=True, vad_filter=True)
            transcript = list(segments)

        with SessionLocal() as session:
            call = session.get(Call, call_id)
            if not call:
                return
            session.query(TranscriptSegment).filter_by(call_id=call_id).delete()
            for segment in transcript:
                session.add(TranscriptSegment(
                    call_id=call_id,
                    start_ms=round(segment.start * 1000),
                    end_ms=round(segment.end * 1000),
                    speaker="unknown",
                    text=segment.text.strip(),
                    emotion="unknown",
                    asr_confidence=max(0.0, min(1.0, 1.0 + float(segment.avg_logprob))),
                ))
            call.duration_seconds = float(info.duration)
            call.processing_status = "analysis_ready"
            call.processing_stage = "awaiting_speaker_and_emotion_models"
            call.processing_error = "Транскрипция готова. Роли говорящих и эмоции не распознаны; проверьте и разметьте вручную."
            session.commit()
    except Exception as error:
        _mark_failed(call_id, f"Не удалось обработать аудио: {error}")


def _mark_needs_transcript(call_id: str, message: str) -> None:
    with SessionLocal() as session:
        call = session.get(Call, call_id)
        if call:
            call.processing_status = "needs_transcription"
            call.processing_stage = "awaiting_asr"
            call.processing_error = message
            session.commit()


def _mark_failed(call_id: str, message: str) -> None:
    with SessionLocal() as session:
        call = session.get(Call, call_id)
        if call:
            call.processing_status = "failed"
            call.processing_stage = "error"
            call.processing_error = message[:1000]
            session.commit()


def main() -> None:
    init_database()
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    queues = [Queue("audio", connection=Redis.from_url(redis_url))]
    Worker(queues).work()


if __name__ == "__main__":
    main()
