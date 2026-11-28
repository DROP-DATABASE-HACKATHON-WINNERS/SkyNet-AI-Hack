from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, cast

from core.models import Call, CallTranscription, TranscriptSegment, new_id, utc_now
from sqlalchemy import delete, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

MODES = frozenset({"mixed", "separate"})
LEFT_ROLES = frozenset({"operator", "customer", "unknown"})
TERMINAL_STATUSES = frozenset({"ready", "manual", "legacy"})
CLAIMABLE_STATUSES = ("awaiting", "queued", "failed")
PROCESSING_STATUS = "processing"

_SECRET_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?key|secret[_-]?key|token|password|"
    r"authorization|bearer)\b\s*[:=]\s*([^\s,;]+)"
)
_AUTH_PATTERN = re.compile(
    r"(?i)\b(authorization|bearer)\b\s*[:=]?\s*(?:bearer\s+)?[^\s,;]+"
)
_URL_CREDENTIALS = re.compile(r"(?i)(https?://)([^/@\s:]+):([^/@\s]+)@")


def normalize_routing(
    transcript_mode: str | None, left_role: str | None
) -> tuple[str, str]:
    """Validate form routing and force ``left_role`` to unknown for mixed audio."""
    mode = (transcript_mode or "mixed").strip().casefold()
    role = (left_role or "unknown").strip().casefold()
    if mode not in MODES:
        raise ValueError("transcript_mode должен быть mixed или separate.")
    if role not in LEFT_ROLES:
        raise ValueError("left_role должен быть operator, customer или unknown.")
    if mode == "mixed":
        if role != "unknown":
            raise ValueError("left_role указывается только для режима separate.")
        role = "unknown"
    return mode, role


def stored_routing(mode: object, left_role: object) -> tuple[str, str]:
    """Strict validation for persisted routing; never supplies defaults."""
    if not isinstance(mode, str) or not isinstance(left_role, str):
        raise TypeError("stored routing must be text")
    normalized_mode = mode.strip().casefold()
    normalized_role = left_role.strip().casefold()
    if normalized_mode not in MODES or normalized_role not in LEFT_ROLES:
        raise ValueError("stored routing is invalid")
    if normalized_mode == "mixed" and normalized_role != "unknown":
        raise ValueError("stored mixed routing has a known left_role")
    return normalized_mode, normalized_role


def bounded_error(error: object, limit: int = 500) -> str:
    """Keep worker errors user-visible and bounded, without credential-like text."""
    if isinstance(error, BaseException):
        raw = str(error).strip() or error.__class__.__name__
    else:
        raw = str(error).strip() or "Ошибка обработки."
    raw = _URL_CREDENTIALS.sub(r"\1***:***@", raw)
    raw = _AUTH_PATTERN.sub(lambda match: f"{match.group(1)}=[redacted]", raw)
    raw = _SECRET_PATTERN.sub(lambda match: f"{match.group(1)}=[redacted]", raw)
    return " ".join(raw.split())[:limit]


def json_safe_payload(payload: object) -> dict[str, Any]:
    """Accept only a JSON object and round-trip it so SQLite/Postgres agree."""
    if not isinstance(payload, dict):
        raise TypeError("ASR вернул не JSON-объект.")
    try:
        normalized = json.loads(json.dumps(payload, ensure_ascii=False, default=str))
    except (TypeError, ValueError) as error:
        raise ValueError(
            "ASR вернул данные, которые нельзя сохранить как JSON."
        ) from error
    if not isinstance(normalized, dict):
        raise TypeError("ASR вернул не JSON-объект.")
    return normalized


def ensure_request(
    session: Session,
    call_id: str,
    mode: str,
    left_role: str,
    status: str,
    error: str | None = None,
    *,
    rotate_token: bool = True,
) -> CallTranscription:
    """Create or refresh the additive routing row for a call."""
    transcription = session.get(CallTranscription, call_id)
    if transcription is None:
        transcription = CallTranscription(
            call_id=call_id,
            request_id=new_id(),
            mode=mode,
            left_role=left_role,
            status=status,
            error=error,
        )
        session.add(transcription)
    else:
        if rotate_token:
            transcription.request_id = new_id()
        transcription.mode = mode
        transcription.left_role = left_role
        transcription.status = status
        transcription.error = error
        transcription.updated_at = utc_now()
    session.flush()
    return transcription


def mark_manual(
    session: Session,
    call_id: str,
    mode: str | None = None,
    left_role: str | None = None,
) -> CallTranscription:
    """Invalidate any in-flight ASR delivery before manual text replaces segments."""
    transcription = session.get(CallTranscription, call_id)
    if transcription is None:
        transcription = CallTranscription(
            call_id=call_id,
            request_id=new_id(),
            mode=mode or "mixed",
            left_role=left_role or "unknown",
            status="manual",
        )
        session.add(transcription)
    else:
        transcription.request_id = new_id()
        if mode is not None:
            transcription.mode = mode
        if left_role is not None:
            transcription.left_role = left_role
        transcription.status = "manual"
        transcription.error = None
        transcription.updated_at = utc_now()
    # The flush must happen before segment replacement so a stale worker cannot
    # pass its conditional status update while manual edits are being written.
    session.flush()
    return transcription


def claim_request(
    session: Session,
    call_id: str,
    request_id: str,
    lease_seconds: int,
) -> str | None:
    """Atomically claim queued work or recover a stale ``processing`` lease.

    A live ``processing`` row is never claimed twice. A duplicate delivery may
    take over only after the bounded lease expires, and the takeover rotates the
    owner token so the previous worker's final write is rejected.
    """
    now = utc_now()
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call_id,
            CallTranscription.request_id == request_id,
            CallTranscription.status.in_(CLAIMABLE_STATUSES),
        )
        .values(status=PROCESSING_STATUS, error=None, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], result).rowcount == 1:
        return request_id

    owner_token = new_id()
    cutoff = now - timedelta(seconds=max(1, lease_seconds))
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call_id,
            CallTranscription.status == PROCESSING_STATUS,
            CallTranscription.updated_at < cutoff,
        )
        .values(
            status=PROCESSING_STATUS,
            request_id=owner_token,
            error=None,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], result).rowcount == 1:
        return owner_token
    return None


def mark_awaiting(
    session: Session,
    call_id: str,
    request_id: str,
    message: str,
) -> bool:
    """Downgrade only an unclaimed queued request after a queue failure."""
    message = bounded_error(message)
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call_id,
            CallTranscription.request_id == request_id,
            CallTranscription.status == "queued",
        )
        .values(status="awaiting", error=message, updated_at=utc_now())
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        return False
    call = session.get(Call, call_id)
    if call is not None and call.processing_stage != "manual_transcript":
        call.processing_status = "needs_transcription"
        call.processing_stage = "awaiting_asr"
        call.processing_error = message
    return True


def mark_processing_awaiting(
    session: Session,
    call_id: str,
    request_id: str,
    message: str,
) -> bool:
    """Move only this worker's owned processing claim to awaiting."""
    message = bounded_error(message)
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call_id,
            CallTranscription.request_id == request_id,
            CallTranscription.status == PROCESSING_STATUS,
        )
        .values(status="awaiting", error=message, updated_at=utc_now())
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        return False
    call = session.get(Call, call_id)
    if call is not None and call.processing_stage != "manual_transcript":
        call.processing_status = "needs_transcription"
        call.processing_stage = "awaiting_asr"
        call.processing_error = message
    return True


def mark_failed(
    session: Session,
    call_id: str,
    request_id: str,
    message: str,
) -> bool:
    """Fail only the worker's owned processing claim."""
    message = bounded_error(message)
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call_id,
            CallTranscription.request_id == request_id,
            CallTranscription.status == PROCESSING_STATUS,
        )
        .values(status="failed", error=message, updated_at=utc_now())
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        return False
    call = session.get(Call, call_id)
    if call is not None and call.processing_stage != "manual_transcript":
        call.processing_status = "failed"
        call.processing_stage = "error"
        call.processing_error = message
    return True


def _valid_time(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def segments_from_payload(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build legacy-compatible segments only for fully timed utterances."""
    utterances = payload.get("utterances")
    if not isinstance(utterances, list):
        return []
    rows: list[dict[str, Any]] = []
    for utterance in utterances:
        if not isinstance(utterance, Mapping):
            continue
        text = utterance.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        start_ms = _valid_time(utterance.get("start_ms"))
        end_ms = _valid_time(utterance.get("end_ms"))
        if start_ms is None or end_ms is None or end_ms < start_ms:
            # Untimed utterances stay in the rich payload; do not invent seek times.
            continue
        role = utterance.get("role")
        speaker = {
            "operator": "operator",
            "customer": "client",
        }.get(role if isinstance(role, str) else "", "unknown")
        rows.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker": speaker,
                "text": text.strip(),
                "emotion": "unknown",
                "emotion_confidence": None,
                "asr_confidence": None,
            }
        )
    return rows


def duration_seconds_from_payload(payload: Mapping[str, Any]) -> float | None:
    duration_ms = payload.get("duration_ms")
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)):
        return None
    if duration_ms < 0:
        return None
    return float(duration_ms) / 1000.0


def warnings_from_payload(payload: Mapping[str, Any]) -> list[str]:
    warnings = payload.get("warnings")
    if not isinstance(warnings, list):
        return []
    return [str(item) for item in warnings if str(item).strip()]


def apply_block1_result(
    session: Session,
    call: Call,
    request_id: str,
    payload: Mapping[str, Any],
) -> bool:
    """Atomically claim the current request and replace compatible segments."""
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call.id,
            CallTranscription.request_id == request_id,
            CallTranscription.status == PROCESSING_STATUS,
        )
        .values(
            status="ready",
            payload=dict(payload),
            error=None,
            updated_at=utc_now(),
        )
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        # A manual edit, a newer request, or an already-ready duplicate won.
        return False

    session.execute(
        delete(TranscriptSegment).where(TranscriptSegment.call_id == call.id)
    )
    for row in segments_from_payload(payload):
        session.add(TranscriptSegment(call_id=call.id, **row))

    duration_seconds = duration_seconds_from_payload(payload)
    if duration_seconds is not None:
        call.duration_seconds = duration_seconds
    call.processing_status = "analysis_ready"
    call.processing_stage = "block1_ready"
    call.processing_error = None
    return True


def apply_legacy_result(
    session: Session,
    call: Call,
    request_id: str,
    rows: list[dict[str, Any]],
    duration_seconds: float | None,
    message: str,
) -> bool:
    """Store the mixed-only mono ASR baseline without a rich Block 1 payload."""
    message = bounded_error(message)
    result = session.execute(
        update(CallTranscription)
        .where(
            CallTranscription.call_id == call.id,
            CallTranscription.request_id == request_id,
            CallTranscription.status == PROCESSING_STATUS,
        )
        .values(status="legacy", error=message, updated_at=utc_now())
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        return False

    session.execute(
        delete(TranscriptSegment).where(TranscriptSegment.call_id == call.id)
    )
    for row in rows:
        session.add(TranscriptSegment(call_id=call.id, **row))
    if duration_seconds is not None:
        call.duration_seconds = max(0.0, float(duration_seconds))
    call.processing_status = "analysis_ready"
    call.processing_stage = "awaiting_speaker_and_emotion_models"
    call.processing_error = message
    return True
