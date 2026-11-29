"""Synchronous, patchable Block 2 boundary; no ASR or inferred speaker times.

Patch ``score_audio`` and ``score_text`` at this module for dependency injection.
Audio validation AND inference finish before the potentially paid text request.
"""

from __future__ import annotations

import math
from decimal import Decimal

from experiments.block2.core import audio_vote, fuse, text_vote

from . import text_backend
from .audio_backend import (
    MAX_DURATION_SECONDS,
    analyze_audio,
    block1_clock_audio,
    score_audio,
)
from .contracts import provenance
from .errors import Busy, InvalidInput, NotConfigured, UpstreamFailure
from .text_backend import score_text
from .upstream import prepare_block1, project_words

MAX_ROWS = 300
MAX_ID_BYTES = 128
MAX_TEXT_BYTES = 8_192
MAX_TOTAL_TEXT_BYTES = 131_072
MAX_TOTAL_INTERVAL_MS = 2 * MAX_DURATION_SECONDS * 1_000
_CANONICAL = {"id", "role", "start_ms", "end_ms", "text"}
_PUBLISHED = {"at", "end", "speaker", "text"}
_ROLES = {"operator", "customer", "unknown"}
_SPEAKERS = {"Оператор": "operator", "Клиент": "customer"}


def _utf8(value: object, limit: int, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidInput(f"{name} must be a nonblank string")
    # Every Unicode code point takes at least one UTF-8 byte. Reject oversized
    # strings before strip/encode can allocate an unbounded temporary copy.
    if len(value) > limit:
        raise InvalidInput(f"{name} exceeds the UTF-8 byte limit")
    if not value.strip():
        raise InvalidInput(f"{name} must be a nonblank string")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise InvalidInput(f"{name} must be valid UTF-8") from None
    if length > limit:
        raise InvalidInput(f"{name} exceeds the UTF-8 byte limit")
    return value


def _time(value: object) -> int | float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= MAX_DURATION_SECONDS * 1_000
        or not math.isfinite(value)
    ):
        raise InvalidInput("timestamps must be finite nonnegative bounded numbers")
    return value


def _milliseconds(value: object) -> int | float:
    seconds = _time(value)
    if seconds > MAX_DURATION_SECONDS:
        raise InvalidInput("timestamp exceeds the recording duration limit")
    # Decimal avoids turning e.g. 0.123 seconds into 123.00000000000001 ms.
    result = Decimal(str(seconds)) * 1_000
    return int(result) if result == result.to_integral_value() else float(result)


def normalize_transcript(transcript: list[dict]) -> list[dict]:
    """Accept either exchange schema, preserving row order and exact text.

    Published rows get deterministic position IDs (also unique for repeated
    identical utterances). Canonical IDs are never replaced or repaired.
    """
    if not isinstance(transcript, list) or not 1 <= len(transcript) <= MAX_ROWS:
        raise InvalidInput("transcript must contain 1..300 rows")
    result, seen = [], set()
    text_bytes, interval_ms = 0, 0
    for index, row in enumerate(transcript):
        if not isinstance(row, dict):
            raise InvalidInput("each transcript row must be a dictionary")
        if set(row) == _CANONICAL:
            target_id = _utf8(row["id"], MAX_ID_BYTES, "id")
            role = row["role"]
            if not isinstance(role, str) or role not in _ROLES:
                raise InvalidInput("unsupported transcript role")
            start, end = _time(row["start_ms"]), _time(row["end_ms"])
        elif set(row) == _PUBLISHED:
            speaker = row["speaker"]
            if not isinstance(speaker, str) or speaker not in _SPEAKERS:
                raise InvalidInput("unsupported published speaker")
            target_id, role = f"published-{index + 1:04d}", _SPEAKERS[speaker]
            start, end = _milliseconds(row["at"]), _milliseconds(row["end"])
        else:
            raise InvalidInput("unsupported transcript row schema")
        if target_id in seen or start >= end:
            raise InvalidInput("duplicate id or empty/reversed transcript interval")
        text = _utf8(row["text"], MAX_TEXT_BYTES, "text")
        text_bytes += len(text.encode("utf-8"))
        interval_ms += end - start
        if text_bytes > MAX_TOTAL_TEXT_BYTES or interval_ms > MAX_TOTAL_INTERVAL_MS:
            raise InvalidInput("transcript exceeds the aggregate resource limit")
        seen.add(target_id)
        result.append(
            {
                "id": target_id,
                "role": role,
                "start_ms": start,
                "end_ms": end,
                "text": text,
            }
        )
    return result


def _audio_rows(response: object, rows: list[dict]) -> tuple[dict, dict]:
    """Validate the injectable backend before making any paid request."""
    if not isinstance(response, dict):
        raise UpstreamFailure("invalid acoustic backend response")
    segments, versions = response.get("segments"), response.get("model_versions")
    ids = {row["id"] for row in rows}
    if (
        not isinstance(segments, dict)
        or set(segments) != ids
        or not isinstance(versions, dict)
    ):
        raise UpstreamFailure("incomplete acoustic backend response")
    votes = {}
    for target_id, segment in segments.items():
        if not isinstance(segment, dict) or set(segment) != {"scores", "reason"}:
            raise UpstreamFailure("invalid acoustic segment")
        scores, reason = segment["scores"], segment["reason"]
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise UpstreamFailure("invalid acoustic abstention reason")
        try:
            vote = None if scores is None else audio_vote(scores)
        except (TypeError, ValueError, OverflowError):
            raise UpstreamFailure("invalid acoustic probabilities") from None
        if vote is None and reason is None:
            reason = "audio_abstained"
        votes[target_id] = {"vote": vote, "reason": reason}
    return votes, versions


def analyze(
    audio_bytes: bytes, transcript: list[dict] | dict, layout: str = "mixed"
) -> dict:
    """Analyze one WAV/MP3 and supplied transcript; failures are never neutral.

    ``operator_customer`` is the caller's attestation that the physical file has
    operator on channel 0 and customer on channel 1; this is not diarization.
    """
    if not isinstance(layout, str) or layout not in ("mixed", "operator_customer"):
        raise InvalidInput("layout must be mixed or operator_customer")
    prepared = (
        prepare_block1(transcript, layout) if isinstance(transcript, dict) else None
    )
    rows = prepared.rows if prepared is not None else normalize_transcript(transcript)
    audio_rows = prepared.audio_rows if prepared is not None else rows
    try:
        options = {"source_metadata": prepared.metadata} if prepared is not None else {}
        acoustic_bytes = (
            block1_clock_audio(audio_bytes, prepared.metadata)
            if prepared is not None
            else audio_bytes
        )
        acoustic = analyze_audio(
            acoustic_bytes,
            [dict(row) for row in audio_rows],
            layout,
            scorer=score_audio,
            **options,
        )
        votes, versions = _audio_rows(acoustic, audio_rows)
        if prepared is not None:
            for row in rows:
                if row["id"] in prepared.audio_reasons:
                    votes[row["id"]] = {
                        "vote": None,
                        "reason": prepared.audio_reasons[row["id"]],
                    }
    except (InvalidInput, NotConfigured, UpstreamFailure, Busy):
        raise
    except (OSError, RuntimeError, TypeError, ValueError):
        raise UpstreamFailure("acoustic backend failed") from None

    try:
        # Never manufacture timestamps merely to satisfy a text backend. The
        # scorer receives source nulls for unavailable boundaries as-is.
        judgments = score_text([dict(row) for row in rows]) if rows else {}
    except (InvalidInput, NotConfigured, UpstreamFailure, Busy):
        raise
    except (OSError, RuntimeError, TypeError, ValueError):
        raise UpstreamFailure("text backend failed") from None
    if not isinstance(judgments, dict) or set(judgments) != {row["id"] for row in rows}:
        raise UpstreamFailure("text backend returned incomplete or unexpected ids")

    segments = []
    for row in rows:
        judgment = judgments[row["id"]]
        if not isinstance(judgment, dict) or set(judgment) != {
            "id",
            "text_score",
            "basis",
            "quote",
        }:
            raise UpstreamFailure("invalid text judgment schema")
        try:
            t = text_vote(row["id"], row["text"], judgment)
            if t is None and judgment["quote"] is not None:
                raise ValueError("unclear judgment must have a null quote")
        except (TypeError, ValueError, OverflowError):
            raise UpstreamFailure("invalid or ungrounded text judgment") from None
        a = votes[row["id"]]["vote"]
        s = fuse(t, a)
        if s is None:
            reason = (
                "conflict"
                if t is not None and a is not None
                else "insufficient_evidence"
            )
        else:
            reason = None
        segments.append(
            {
                **row,
                "T": t,
                "A": a,
                "S": s,
                "basis": judgment["basis"],
                "quote": judgment["quote"],
                "reason": reason,
                "audio_reason": votes[row["id"]]["reason"],
            }
        )
        if prepared is not None:
            segments[-1].update(prepared.details[row["id"]])
    result = {
        "segments": segments,
        "provenance": provenance(audio_bytes, transcript),
        "model_versions": {
            **versions,
            # The scorer contract has no revision field: do not invent one.
            "text": getattr(text_backend, "MODEL", None) if rows else None,
            "fusion": "block2-v1:w=0.70,delta=1.5",
        },
    }
    if prepared is not None:
        result.update(project_words(segments, prepared))
        result["upstream"] = prepared.metadata
    return result
