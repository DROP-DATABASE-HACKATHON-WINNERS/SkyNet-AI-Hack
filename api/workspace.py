from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from core.analysis import analyze_for_editor, build_summary, final_feedback
from core.database import SessionLocal, init_database
from core.models import (
    Call,
    CallTranscription,
    ChatMessage,
    CoverageEntry,
    Finding,
    TariffOffer,
    TranscriptSegment,
    new_id,
)
from core.queueing import configured_backend, enqueue_transcription
from core.storage import RecordingStorage
from core.transcript import parse_transcript, replace_segments
from core.transcription_store import (
    ensure_request,
    mark_awaiting,
    mark_manual,
    normalize_routing,
)
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from core import catalogue

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
MAX_AUDIO_BYTES = 100 * 1024 * 1024
ALLOWED_AUDIO = {".mp3", ".wav", ".m4a", ".ogg", ".webm"}


class DecisionInput(BaseModel):
    decision: str = Field(pattern="^(accepted|edited|rejected)$")
    note: str = ""
    suggestion: str | None = None


class ChatInput(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class TranscriptInput(BaseModel):
    transcript: str = Field(min_length=1, max_length=100_000)


def _segment_json(segment: TranscriptSegment) -> dict:
    return {
        "id": segment.id, "start_ms": segment.start_ms, "end_ms": segment.end_ms,
        "speaker": segment.speaker, "text": segment.text, "emotion": segment.emotion,
        "emotion_confidence": segment.emotion_confidence, "asr_confidence": segment.asr_confidence, "words": segment.words,
    }


def _finding_json(finding: Finding) -> dict:
    return {
        "id": finding.id, "category": finding.category, "severity": finding.severity,
        "confidence": finding.confidence, "title": finding.title,
        "explanation": finding.explanation, "impact": finding.impact,
        "suggestion": finding.suggestion, "evidence_ids": finding.evidence_ids,
        "question_status": finding.question_status, "status": finding.status,
        "manager_note": finding.manager_note,
    }


def _refresh_call_priority(call: Call) -> None:
    active = [item for item in call.findings if item.status != "rejected"]
    severity_points = {"high": 35, "medium": 20, "low": 10}
    call.priority_score = min(100, sum(severity_points.get(item.severity, 10) for item in active))
    call.priority_reasons = [item.title for item in active]


def _call_json(call: Call, *, detail: bool = False) -> dict:
    transcription = call.transcription
    data = {
        "id": call.id, "agent_name": call.agent_name, "customer_address": call.customer_address,
        "source_file": call.source_file, "duration_seconds": call.duration_seconds,
        "processing_status": call.processing_status, "processing_stage": call.processing_stage,
        "processing_error": call.processing_error, "review_status": call.review_status,
        "priority_score": call.priority_score, "priority_reasons": call.priority_reasons,
        "summary": call.summary, "final_feedback": call.final_feedback,
        "transcript_mode": transcription.mode if transcription else None,
        "left_role": transcription.left_role if transcription else None,
        "block1_status": transcription.status if transcription else None,
        "created_at": call.created_at.isoformat() if call.created_at else None,
        "finding_count": sum(item.status == "proposed" for item in call.findings),
    }
    if detail:
        data["model_report"] = call.model_report
        data["segments"] = [_segment_json(item) for item in call.segments]
        data["findings"] = [_finding_json(item) for item in call.findings]
        data["messages"] = [
            {"id": item.id, "role": item.role, "content": item.content, "created_at": item.created_at.isoformat()}
            for item in call.messages
        ]
    return data


def seed_database() -> None:
    with SessionLocal() as session:
        if session.scalar(select(TariffOffer.id).limit(1)) is None:
            offers = [
                ("promo-100", "Хочу СкайНэт 100", "100 Мбит/с", 325, True, "Акция действует по ограниченному списку адресов."),
                ("promo-400", "Хочу СкайНэт 400", "400 Мбит/с", 575, True, "Акция действует по ограниченному списку адресов."),
                ("promo-1000", "Хочу СкайНэт 1000", "1000 Мбит/с", 540, True, "Акция действует по ограниченному списку адресов."),
                ("t100-250", "T100 / T250", "100 / 250 Мбит/с", 700, False, "Скорость зависит от адреса и технологии. Доступность по ограниченному списку адресов."),
                ("t400-500", "T400 / T500", "400 / 500 Мбит/с", 850, False, "От 850 ₽/мес.; на изображении указана скидка 50%. Доступность и цена зависят от условий."),
                ("t800-1000", "T800 / T1000", "800 / 1000 Мбит/с", 1000, False, "От 1000 ₽/мес.; на изображении указана скидка 50%. Доступность и цена зависят от условий."),
            ]
            session.add_all([
                TariffOffer(code=code, name=name, speed=speed, price_from=price, promo=promo, promo_terms=terms)
                for code, name, speed, price, promo, terms in offers
            ])

        if session.scalar(select(Call.id).limit(1)) is None and os.getenv("SEED_DEMO_DATA", "true").casefold() == "true":
            delayed = Call(
                agent_name="Мария Орлова", processing_status="analysis_ready", review_status="not_started",
                priority_score=32, priority_reasons=["Ответ на вопрос прозвучал позже"],
                summary="Клиент уточнил цену после акции. Оператор сначала предложил оформить заявку, затем вернулся к вопросу и назвал стоимость.",
                created_at=datetime.now(timezone.utc), duration_seconds=48,
            )
            session.add(delayed)
            session.flush()
            delayed_lines = [
                (0, 3200, "client", "Здравствуйте. Подскажите, пожалуйста, а после акции столько же будет стоить?", "neutral"),
                (4200, 7600, "operator", "Давайте сначала оформим заявку, адрес проверим по ходу.", "neutral"),
                (9800, 13200, "client", "Я пока хотел понять стоимость после окончания акции.", "irritated"),
                (17000, 21000, "operator", "Поняла. После акции цена будет зависеть от тарифа и адреса, сейчас точную стоимость не вижу.", "friendly"),
                (24200, 28000, "client", "Хорошо, тогда сначала проверим адрес.", "neutral"),
            ]
            for start, end, speaker, text, emotion in delayed_lines:
                session.add(TranscriptSegment(call_id=delayed.id, start_ms=start, end_ms=end, speaker=speaker, text=text, emotion=emotion, emotion_confidence=0.6))
            session.add(Finding(
                call_id=delayed.id, category="timing", severity="low", confidence=0.83,
                title="Ответ о цене прозвучал позже вопроса",
                explanation="Оператор сначала предложил оформить заявку, а затем вернулся к вопросу клиента о цене после акции.",
                impact="Клиенту пришлось повторно обозначить, что ему нужна информация о стоимости.",
                suggestion="До оформления заявки объяснить, что известно о цене после акции, и обозначить, что точная стоимость зависит от проверки адреса.",
                evidence_ids=[], question_status="answered_later",
            ))
            session.flush()
            delayed.findings[0].evidence_ids = [delayed.segments[0].id, delayed.segments[3].id]

            address = Call(
                agent_name="Иван Петров", processing_status="analysis_ready", review_status="not_started",
                priority_score=10, priority_reasons=["Проверьте спорное замечание по адресу"],
                summary="Оператор уточнил адрес, клиент подтвердил его. Руководитель должен проверить предложенное замечание.",
                created_at=datetime.now(timezone.utc), duration_seconds=22,
            )
            session.add(address)
            session.flush()
            address_lines = [
                (0, 3800, "operator", "Чтобы проверить подключение, мы про дом восемь на Лесной?", "neutral"),
                (5200, 6700, "client", "Да, всё верно.", "neutral"),
                (9000, 13000, "operator", "Спасибо, этого достаточно, чтобы проверить адрес.", "friendly"),
            ]
            for start, end, speaker, text, emotion in address_lines:
                session.add(TranscriptSegment(call_id=address.id, start_ms=start, end_ms=end, speaker=speaker, text=text, emotion=emotion, emotion_confidence=0.58))
            session.flush()
            session.add(Finding(
                call_id=address.id, category="omission", severity="medium", confidence=0.67,
                title="Проверьте замечание: адрес мог быть уточнён",
                explanation="Черновой анализ мог не распознать уточнение адреса вопросом оператора и подтверждение клиента.",
                impact="Неподтверждённое замечание несправедливо повлияет на обратную связь.",
                suggestion="Откройте фрагмент и подтвердите, что адрес был уточнён.",
                evidence_ids=[], question_status="confirmed_by_dialogue",
            ))
            session.flush()
            address.findings[0].evidence_ids = [address.segments[0].id, address.segments[1].id]

        session.commit()


def initialize_workspace() -> None:
    init_database()
    if os.getenv("SKYNET_PRODUCT_DB"):
        import psycopg
        from psycopg import sql
        with psycopg.connect() as conn:
            needs_password = conn.execute(
                "SELECT rolpassword IS NULL FROM pg_authid WHERE rolname = 'skynet_tariff_reader'"
            ).fetchone()[0]
            if needs_password:
                conn.execute(sql.SQL("ALTER ROLE skynet_tariff_reader PASSWORD {}").format(
                    sql.Literal(os.environ["TARIFF_READER_PASSWORD"])))
    if not os.getenv("SKYNET_PRODUCT_DB") or os.getenv("SEED_DEMO_DATA") == "true":
        seed_database()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await asyncio.to_thread(initialize_workspace)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        yield
        return
    from aiogram import Bot, Dispatcher
    from bot.handlers import create_router

    bot = Bot(token=token)
    dispatcher = Dispatcher()
    dispatcher.include_router(create_router())

    async def poll() -> None:
        try:
            async with bot.context():
                await dispatcher.start_polling(bot, handle_signals=False, close_bot_session=False, handle_as_tasks=False)
        except Exception as error:  # noqa: BLE001 - keep bot credentials out of logs
            logger.warning("Telegram polling stopped (%s)", type(error).__name__)

    task = asyncio.create_task(poll(), name="telegram-polling")
    app.state.bot_task = task
    try:
        yield
    finally:
        if not task.done():
            with suppress(RuntimeError, TimeoutError):
                await asyncio.wait_for(dispatcher.stop_polling(), timeout=5)
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        app.state.bot_task = None


class SPAFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        prefix = Path(path).parts[:1]
        if prefix in (("api",), ("health",)):
            raise StarletteHTTPException(status_code=404)
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or prefix == ("assets",) or Path(path).suffix:
                raise
        return await super().get_response("index.html", scope)


def _get_call(session: Session, call_id: str) -> Call:
    call = session.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Звонок не найден.")
    return call


def _store_upload(file: UploadFile | None, agent_name: str, address: str | None, transcript: str | None) -> Call:
    if file is None and not (transcript or "").strip():
        raise HTTPException(status_code=400, detail="Добавьте MP3-файл или расшифровку диалога.")
    # The id is needed before the file is stored under data/audio/<call_id>/.
    call = Call(id=new_id(), agent_name=agent_name.strip() or "Не указан", customer_address=address or None)
    if file is not None:
        extension = Path(file.filename or "recording.mp3").suffix.casefold()
        if extension not in ALLOWED_AUDIO:
            raise HTTPException(status_code=415, detail="Поддерживаются MP3, WAV, M4A, OGG и WEBM.")
        content = file.file.read(MAX_AUDIO_BYTES + 1)
        if len(content) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Файл превышает лимит 100 МБ.")
        filename = Path(file.filename or "recording.mp3").name
        call.source_file = filename
        try:
            call.audio_key = RecordingStorage().save(content, filename, call.id)
        except Exception as error:
            # Do not expose or log storage exception text (possible credentials).
            logger.warning(
                "Could not save uploaded recording (%s)", type(error).__name__
            )
            raise HTTPException(
                status_code=503, detail="Не удалось сохранить аудио."
            ) from error
    if transcript and transcript.strip():
        call.processing_status = "analysis_ready"
        call.processing_stage = "manual_transcript"
    elif file:
        call.processing_status = "queued" if os.getenv("REDIS_URL") and os.getenv("ASR_MODEL") else "needs_transcription"
        call.processing_stage = "awaiting_asr"
        call.processing_error = None if call.processing_status == "queued" else "Запись сохранена. Добавьте расшифровку или настройте ASR worker."
    return call


def _routing(transcript_mode: str, left_role: str) -> tuple[str, str]:
    try:
        return normalize_routing(transcript_mode, left_role)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _queue_unavailable_message(mode: str, backend: str | None) -> str:
    if backend is None:
        if mode == "separate":
            return (
                "Режим separate требует BLOCK1_ASR_DIR; mono ASR для него не используется. "
                "Добавьте расшифровку вручную или настройте Block 1."
            )
        return (
            "ASR не настроен: задайте BLOCK1_ASR_DIR или ASR_MODEL для mixed. "
            "Можно добавить расшифровку вручную."
        )
    return (
        "Запись сохранена, но поставить ASR в очередь не удалось: проверьте REDIS_URL "
        "и audio worker или добавьте расшифровку вручную."
    )


def create_app(static_dir: Path | None = STATIC_DIR, *, api_prefix: str = "/api") -> FastAPI:
    app = FastAPI(title="SkyNet QA", version="0.1.0", lifespan=lifespan, openapi_url="/openapi.json" if api_prefix == "/api" else None)

    @app.get("/health" if api_prefix == "/api" else api_prefix + "/health")
    async def health() -> dict:
        task = getattr(app.state, "bot_task", None)
        with SessionLocal() as session:
            session.execute(select(1))
        return {"status": "ok", "bot_enabled": task is not None and not task.done(), "database": "ok"}

    @app.get(api_prefix + "/calls")
    def list_calls(q: str = "", review_status: str = ""):
        # Session is opened explicitly so local SQLite and Postgres behave the same in the prototype.
        with SessionLocal() as db:
            query = select(Call).order_by(Call.priority_score.desc(), Call.created_at.desc())
            calls = list(db.scalars(query))
            if q.strip():
                needle = q.casefold()
                calls = [call for call in calls if needle in call.agent_name.casefold() or needle in call.summary.casefold() or any(needle in segment.text.casefold() for segment in call.segments)]
            if review_status:
                calls = [call for call in calls if call.review_status == review_status]
            return [_call_json(call) for call in calls]

    @app.get(api_prefix + "/calls/{call_id}")
    def get_call(call_id: str) -> dict:
        with SessionLocal() as session:
            return _call_json(_get_call(session, call_id), detail=True)

    @app.get(api_prefix + "/calls/{call_id}/block1")
    def get_block1(call_id: str) -> dict:
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            transcription = session.get(CallTranscription, call_id)
            if (
                transcription is None
                or transcription.status != "ready"
                or not isinstance(transcription.payload, dict)
                or call.processing_stage == "manual_transcript"
            ):
                raise HTTPException(
                    status_code=404,
                    detail="Полная расшифровка Block 1 недоступна.",
                )
            return transcription.payload

    @app.post(api_prefix + "/calls", status_code=201)
    def create_call(
        file: UploadFile | None = File(default=None),  # noqa: B008
        transcript: str = Form(default=""),
        agent_name: str = Form(default="Не указан"),
        customer_address: str = Form(default=""),
        transcript_mode: str = Form(default="mixed"),
        left_role: str = Form(default="unknown"),
    ) -> dict:
        mode, role = _routing(transcript_mode, left_role)
        call_id = ""
        token: str | None = None
        backend: str | None = None
        should_queue = False
        with SessionLocal() as session:
            call = _store_upload(file, agent_name, customer_address, transcript)
            session.add(call)
            session.flush()
            call_id = call.id
            if transcript.strip():
                # A manual upload+transcript is never enqueued and overrides ASR.
                mark_manual(session, call.id, mode, role)
                replace_segments(call.id, parse_transcript(transcript), session)
                session.flush()
                analyze_for_editor(call, session)
                session.commit()
                session.refresh(call)
                return _call_json(call, detail=True)

            transcription = ensure_request(session, call.id, mode, role, "awaiting")
            token = transcription.request_id
            backend = configured_backend(mode)
            should_queue = backend is not None
            if should_queue:
                transcription.status = "queued"
                transcription.error = None
                call.processing_status = "queued"
                call.processing_stage = (
                    "block1_asr" if mode == "separate" else "transcription"
                )
                call.processing_error = None
            else:
                message = _queue_unavailable_message(mode, backend)
                transcription.error = message
                call.processing_status = "needs_transcription"
                call.processing_stage = "awaiting_asr"
                call.processing_error = message
            session.commit()

        if (
            should_queue
            and token is not None
            and not enqueue_transcription(call_id, token, mode, role)
        ):
            with SessionLocal() as session:
                if mark_awaiting(
                    session, call_id, token, _queue_unavailable_message(mode, backend)
                ):
                    session.commit()
                else:
                    session.rollback()

        with SessionLocal() as session:
            return _call_json(_get_call(session, call_id), detail=True)

    @app.post(api_prefix + "/calls/batch", status_code=201)
    def create_calls_batch(
        files: list[UploadFile] = File(...),  # noqa: B008
        agent_name: str = Form(default="Не указан"),
        transcript_mode: str = Form(default="mixed"),
        left_role: str = Form(default="unknown"),
    ) -> list[dict]:
        if not files or len(files) > 30:
            raise HTTPException(status_code=400, detail="Выберите от 1 до 30 файлов.")
        mode, role = _routing(transcript_mode, left_role)
        backend = configured_backend(mode)
        can_queue = backend is not None
        call_ids: list[str] = []
        queue_items: list[tuple[str, str]] = []
        with SessionLocal() as session:
            for file in files:
                # Each batch file is a separate call; two files are never stereo sides.
                call = _store_upload(file, agent_name, None, None)
                session.add(call)
                session.flush()
                transcription = ensure_request(session, call.id, mode, role, "awaiting")
                if can_queue:
                    transcription.status = "queued"
                    transcription.error = None
                    call.processing_status = "queued"
                    call.processing_stage = (
                        "block1_asr" if mode == "separate" else "transcription"
                    )
                    call.processing_error = None
                    queue_items.append((call.id, transcription.request_id))
                else:
                    message = _queue_unavailable_message(mode, backend)
                    transcription.error = message
                    call.processing_status = "needs_transcription"
                    call.processing_stage = "awaiting_asr"
                    call.processing_error = message
                call_ids.append(call.id)
            session.commit()

        for call_id, token in queue_items:
            if not enqueue_transcription(call_id, token, mode, role):
                with SessionLocal() as session:
                    if mark_awaiting(
                        session, call_id, token, _queue_unavailable_message(mode, backend)
                    ):
                        session.commit()
                    else:
                        session.rollback()

        with SessionLocal() as session:
            calls = {
                call.id: call
                for call in session.scalars(
                    select(Call).where(Call.id.in_(call_ids))
                )
            }
            return [_call_json(calls[call_id]) for call_id in call_ids if call_id in calls]

    @app.put(api_prefix + "/calls/{call_id}/transcript")
    def update_transcript(call_id: str, payload: TranscriptInput) -> dict:
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            # Invalidate an in-flight worker before replacing manual segments.
            mark_manual(session, call.id)
            replace_segments(call.id, parse_transcript(payload.transcript), session)
            call.processing_status = "analysis_ready"
            call.processing_stage = "manual_transcript"
            call.processing_error = None
            call.review_status = "not_started"
            session.flush()
            analyze_for_editor(call, session)
            session.commit()
            session.refresh(call)
            return _call_json(call, detail=True)

    @app.post(api_prefix + "/calls/{call_id}/summary/regenerate")
    def regenerate_summary(call_id: str) -> dict:
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            call.summary = build_summary(call.segments)
            session.commit()
            return {"summary": call.summary, "provider": "local-template"}

    @app.post(api_prefix + "/findings/{finding_id}/decision")
    def decide_finding(finding_id: str, payload: DecisionInput) -> dict:
        with SessionLocal() as session:
            finding = session.get(Finding, finding_id)
            if finding is None:
                raise HTTPException(status_code=404, detail="Замечание не найдено.")
            finding.status = payload.decision
            finding.manager_note = payload.note.strip()
            if payload.suggestion is not None and payload.decision in {"accepted", "edited"}:
                finding.suggestion = payload.suggestion.strip()
            call = finding.call
            _refresh_call_priority(call)
            if call.review_status == "reviewed":
                call.final_feedback = final_feedback(call.findings)
            session.commit()
            return _finding_json(finding)

    @app.post(api_prefix + "/calls/{call_id}/review/complete")
    def complete_review(call_id: str) -> dict:
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            call.review_status = "reviewed"
            call.final_feedback = final_feedback(call.findings)
            session.commit()
            return _call_json(call, detail=True)

    @app.post(api_prefix + "/calls/{call_id}/chat")
    def chat(call_id: str, payload: ChatInput) -> dict:
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            user_message = ChatMessage(call_id=call.id, role="user", content=payload.message.strip())
            session.add(user_message)
            ask = payload.message.casefold()
            if "перегенер" in ask or "обнови выжимку" in ask or "обнови сводку" in ask:
                call.summary = build_summary(call.segments)
                answer = f"Обновил черновую выжимку по сохранённой расшифровке: {call.summary}"
            else:
                selected = [item for item in call.findings if item.status != "rejected"]
                if selected:
                    answer = "По этому звонку есть такие замечания: " + "; ".join(item.title for item in selected) + ". Проверяйте их по цитатам и записи."
                else:
                    answer = "В сохранённом разборе нет подтверждённых замечаний. Могу перегенерировать выжимку по расшифровке."
            assistant_message = ChatMessage(call_id=call.id, role="assistant", content=answer)
            session.add(assistant_message)
            session.commit()
            return {"user": {"id": user_message.id, "content": user_message.content}, "assistant": {"id": assistant_message.id, "content": answer}, "provider": "local-template"}

    @app.get(api_prefix + "/calls/{call_id}/audio")
    def get_audio(call_id: str):
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            key = call.audio_key
        if not key:
            raise HTTPException(status_code=404, detail="В этом звонке нет аудиозаписи.")
        if key.startswith("s3://"):
            try:
                audio = RecordingStorage().read(key)
            except Exception as error:
                raise HTTPException(status_code=503, detail="Не удалось прочитать запись из RustFS.") from error
            return StreamingResponse(iter([audio]), media_type="audio/mpeg")
        path = Path(key)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Файл записи не найден.")
        return FileResponse(path, filename=path.name)

    @app.get(api_prefix + "/tariffs")
    def list_tariffs() -> list[dict]:
        with SessionLocal() as session:
            if os.getenv("SKYNET_PRODUCT_DB"):
                return catalogue.list_offers(session)
            return [
                {"code": offer.code, "name": offer.name, "speed": offer.speed, "price_from": offer.price_from,
                 "promo": offer.promo, "promo_terms": offer.promo_terms, "regular_price": offer.regular_price,
                 "source_note": offer.source_note, "availability": "проверяется по адресу"}
                for offer in session.scalars(select(TariffOffer).where(TariffOffer.is_active.is_(True)).order_by(TariffOffer.price_from))
            ]

    @app.post(api_prefix + "/tariffs/check")
    def check_tariffs(address: str = Form(...)) -> dict:
        normalized = " ".join(address.casefold().split())
        with SessionLocal() as session:
            if os.getenv("SKYNET_PRODUCT_DB"):
                return catalogue.coverage(session, address)
            entries = list(session.scalars(select(CoverageEntry).where(CoverageEntry.normalized_address == normalized)))
            if not entries:
                return {"address": address, "status": "unknown", "message": "Адреса нет в справочнике доступности.", "offers": []}
            offers = [entry.tariff_code for entry in entries if entry.available]
            return {"address": address, "status": "available" if offers else "unavailable", "offers": offers}

    @app.post(api_prefix + "/calls/{call_id}/transcribe", status_code=202)
    def retry_transcription(call_id: str) -> dict:
        with SessionLocal() as session:
            call = session.get(Call, call_id, with_for_update=True)
            if call is None:
                raise HTTPException(404, "Звонок не найден.")
            if not call.audio_key or call.segments or call.processing_status in {"queued", "processing"}:
                raise HTTPException(409, "Повтор доступен для необработанной записи после сбоя.")
            previous = session.get(CallTranscription, call_id)
            mode = previous.mode if previous else "mixed"
            role = previous.left_role if previous else "unknown"
            backend = configured_backend(mode)
            if backend is None:
                raise HTTPException(503, _queue_unavailable_message(mode, backend))
            transcription = ensure_request(session, call_id, mode, role, "queued")
            token = transcription.request_id
            call.processing_status = "queued"
            call.processing_stage = "block1_asr" if mode == "separate" else "transcription"
            call.processing_error = None
            session.commit()

        if not enqueue_transcription(call_id, token, mode, role):
            with SessionLocal() as session:
                mark_awaiting(session, call_id, token, _queue_unavailable_message(mode, backend))
                session.commit()
            raise HTTPException(503, "Очередь ASR недоступна.")

        with SessionLocal() as session:
            return _call_json(_get_call(session, call_id))

    @app.post(api_prefix + "/calls/{call_id}/reanalyze")
    def reanalyze(call_id: str) -> dict:
        with SessionLocal() as session:
            call = _get_call(session, call_id)
            findings = analyze_for_editor(call, session)
            call.review_status = "not_started"
            session.commit()
            return {"call": _call_json(call), "findings": [_finding_json(item) for item in findings]}

    if static_dir is not None and static_dir.is_dir():
        static = SPAFiles(directory=static_dir, html=True)
        not_found = app.router.default

        async def frontend(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http":
                await static(scope, receive, send)
            else:
                await not_found(scope, receive, send)

        app.router.default = frontend

    return app


app = create_app()
