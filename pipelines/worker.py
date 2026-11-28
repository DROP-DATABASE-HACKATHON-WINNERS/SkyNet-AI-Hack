from __future__ import annotations

import os
import io


from redis import Redis
from rq import Queue, Worker
from core.analysis import analyze_call
from core.mono_roles import mono_turns
from core.product_analysis import label
from experiments.block2.core import audio_vote, fuse

from core.database import SessionLocal, init_database
from core.models import Call, TranscriptSegment
from core.storage import RecordingStorage


def transcribe_call(call_id: str) -> None:
    """Transcribe a recording when faster-whisper is installed and configured."""
    init_database()
    with SessionLocal() as session:
        call = session.get(Call, call_id, with_for_update=True)
        if not call or not call.audio_key or call.processing_stage not in {"queued", "awaiting_asr"}:
            return
        call.processing_status = "processing"
        call.processing_stage = "transcription"
        session.commit()
        audio_key = call.audio_key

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
        import av
        from faster_whisper.audio import decode_audio

        with av.open(io.BytesIO(audio_bytes)) as container:
            channels = container.streams.audio[0].codec_context.channels
        split = channels == 2 and os.getenv("ASR_STEREO_ROLES") == "operator,client"
        decoded = decode_audio(io.BytesIO(audio_bytes), split_stereo=split)
        tracks = zip(("operator", "client"), decoded) if split else [("unknown", decoded)]
        model = WhisperModel(model_size, device=os.getenv("ASR_DEVICE", "cpu"),
                             compute_type=os.getenv("ASR_COMPUTE_TYPE", "int8"),
                             cpu_threads=int(os.getenv("ASR_CPU_THREADS", "2")))
        classifier = None
        if split and os.getenv("EMOTION_AUDIO_MODEL"):
            from transformers import pipeline
            classifier = pipeline("audio-classification", model=os.environ["EMOTION_AUDIO_MODEL"])
        transcript = []
        duration = 0
        for speaker, samples in tracks:
            segments, info = model.transcribe(samples, language=os.getenv("ASR_LANGUAGE", "ru"),
                                              word_timestamps=True, vad_filter=True)
            duration = max(duration, info.duration)
            for segment in segments:
                if channels == 1:
                    transcript.extend((part, role, None) for part, role in mono_turns(segment))
                    continue
                vote = None
                if classifier:
                    clip = samples[round(segment.start * 16000):round(segment.end * 16000)]
                    scores = classifier({"array": clip, "sampling_rate": 16000}, top_k=None)
                    vote = audio_vote({item["label"]: item["score"] for item in scores})
                transcript.append((segment, speaker, vote))
        if not transcript:
            raise ValueError("В записи не обнаружена речь")
        with SessionLocal() as session:
            call = session.get(Call, call_id, with_for_update=True)
            if not call or call.processing_stage != "transcription":
                return
            session.query(TranscriptSegment).filter_by(call_id=call_id).delete()
            for segment, speaker, vote in transcript:
                session.add(TranscriptSegment(
                    call_id=call_id,
                    start_ms=round(segment.start * 1000),
                    end_ms=round(segment.end * 1000),
                    speaker=speaker,
                    words=[
                        {"text": word.word.strip(), "start_ms": round(word.start * 1000),
                         "end_ms": max(round(word.start * 1000) + 1, round(word.end * 1000))}
                        for word in segment.words or [] if word.word.strip()
                    ],
                    text=segment.text.strip(),
                    audio_vote=vote, emotion=label(fuse(None, vote)),
                    asr_confidence=max(0.0, min(1.0, 1.0 + float(segment.avg_logprob))),
                ))
            call.duration_seconds = float(duration)
            call.processing_status = "processing"
            session.flush()
            call.processing_stage = "analysis"
            session.commit()
            analyze_call(call, session)
            call.processing_status = "analysis_ready"
            call.processing_stage = "analyzed"
            call.processing_error = None
            session.commit()
    except Exception as error:
        _mark_failed(call_id, f"Не удалось обработать аудио: {error}")


def _mark_needs_transcript(call_id: str, message: str) -> None:
    with SessionLocal() as session:
        call = session.get(Call, call_id, with_for_update=True)
        if call:
            call.processing_status = "needs_transcription"
            call.processing_stage = "awaiting_asr"
            call.processing_error = message
            session.commit()


def _mark_failed(call_id: str, message: str) -> None:
    with SessionLocal() as session:
        call = session.get(Call, call_id, with_for_update=True)
        if call and call.processing_stage in {"transcription", "analysis"}:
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
