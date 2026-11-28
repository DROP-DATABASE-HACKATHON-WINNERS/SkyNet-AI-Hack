from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from core.database import Base
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Call(Base):
    __tablename__ = "calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    agent_name: Mapped[str] = mapped_column(String(160), default="Не указан")
    customer_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    audio_key: Mapped[str | None] = mapped_column(String(700), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    processing_status: Mapped[str] = mapped_column(String(40), default="analysis_ready")
    processing_stage: Mapped[str | None] = mapped_column(String(80), nullable=True)
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_status: Mapped[str] = mapped_column(String(40), default="not_started")
    priority_score: Mapped[int] = mapped_column(Integer, default=0)
    priority_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    model_report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    final_feedback: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    segments: Mapped[list[TranscriptSegment]] = relationship(
        back_populates="call", cascade="all, delete-orphan", order_by="TranscriptSegment.start_ms"
    )
    findings: Mapped[list[Finding]] = relationship(
        back_populates="call", cascade="all, delete-orphan", order_by="Finding.created_at"
    )
    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="call", cascade="all, delete-orphan", order_by="ChatMessage.created_at"
    )
    transcription: Mapped[CallTranscription | None] = relationship(
        back_populates="call", cascade="all, delete-orphan", uselist=False
    )


class CallTranscription(Base):
    """Additive ASR routing/result state kept out of the legacy calls columns."""

    __tablename__ = "call_transcriptions"

    call_id: Mapped[str] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), primary_key=True
    )
    request_id: Mapped[str] = mapped_column(String(36), default=new_id, index=True)
    mode: Mapped[str] = mapped_column(String(20), default="mixed")
    left_role: Mapped[str] = mapped_column(String(20), default="unknown")
    status: Mapped[str] = mapped_column(String(24), default="awaiting", index=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(600), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    call: Mapped[Call] = relationship(back_populates="transcription")


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    speaker: Mapped[str] = mapped_column(String(30), default="unknown")
    text: Mapped[str] = mapped_column(Text)
    emotion: Mapped[str] = mapped_column(String(40), default="unknown")
    emotion_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    audio_vote: Mapped[int | None] = mapped_column(Integer, nullable=True)
    words: Mapped[list | None] = mapped_column(JSON, nullable=True)
    asr_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    call: Mapped[Call] = relationship(back_populates="segments")


class Finding(Base):
    __tablename__ = "findings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(50))
    severity: Mapped[str] = mapped_column(String(20), default="medium")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    title: Mapped[str] = mapped_column(String(240))
    explanation: Mapped[str] = mapped_column(Text)
    impact: Mapped[str] = mapped_column(Text, default="")
    suggestion: Mapped[str] = mapped_column(Text, default="")
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    question_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="proposed")
    manager_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    call: Mapped[Call] = relationship(back_populates="findings")


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    call: Mapped[Call] = relationship(back_populates="messages")


class TariffOffer(Base):
    __tablename__ = "tariff_offers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    speed: Mapped[str] = mapped_column(String(80))
    price_from: Mapped[int] = mapped_column(Integer)
    promo: Mapped[bool] = mapped_column(Boolean, default=False)
    promo_terms: Mapped[str] = mapped_column(Text, default="")
    regular_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_note: Mapped[str] = mapped_column(String(240), default="Прайс для демо")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CoverageEntry(Base):
    __tablename__ = "coverage_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    normalized_address: Mapped[str] = mapped_column(String(500), index=True)
    tariff_code: Mapped[str] = mapped_column(ForeignKey("tariff_offers.code", ondelete="CASCADE"), index=True)
    available: Mapped[bool] = mapped_column(Boolean, default=False)
    technology: Mapped[str | None] = mapped_column(String(80), nullable=True)
