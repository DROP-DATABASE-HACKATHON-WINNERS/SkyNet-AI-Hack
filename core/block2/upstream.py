"""Lossless adapter for the saved GET /api/calls/{id}/block1 ready body.

Contract checked against dima_a1_blok1: docs/API_CONTRACT.md (45688c0),
core/block1.py (31dde9f). Partial bounds describe measured words ONLY, never
the full extent of an utterance. This module does not perform ASR or alignment.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import InvalidInput

MAX_ROWS = 300
MAX_TEXT_BYTES = 131_072
MAX_WORDS = 20_000
MAX_DURATION_MS = 3_600_000
_ROLES = ("operator", "customer", "unknown")
_TIMING = ("available", "partial", "unavailable")


@dataclass
class Block1Transcript:
    rows: list[dict]
    audio_rows: list[dict]
    audio_reasons: dict[str, str]
    details: dict[str, dict]
    metadata: dict


def _text(value: object, limit: int = 8_192) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.strip():
        raise InvalidInput("invalid Block 1 text or identifier")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise InvalidInput("Block 1 strings must be valid UTF-8") from None
    if size > limit:
        raise InvalidInput("Block 1 string exceeds its UTF-8 limit")
    return value


def _bounds(item: dict, duration: int, *, word: bool = False) -> None:
    statuses = ("available", "unavailable") if word else _TIMING
    if item.get("timing_status") not in statuses:
        raise InvalidInput("invalid Block 1 timing status")
    start, end = item.get("start_ms"), item.get("end_ms")
    if item["timing_status"] == "unavailable":
        if start is not None or end is not None:
            raise InvalidInput("unavailable timing must have two null boundaries")
    elif (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= duration
    ):
        raise InvalidInput("invalid measured Block 1 interval")
    if not {"start_ms", "end_ms"} <= item.keys():
        raise InvalidInput("missing Block 1 timing boundaries")


def _aggregate(item: dict, words: list[dict]) -> None:
    measured = [word for word in words if word["timing_status"] == "available"]
    status = (
        "available"
        if measured and len(measured) == len(words)
        else "partial"
        if measured
        else "unavailable"
    )
    start = min(word["start_ms"] for word in measured) if measured else None
    end = max(word["end_ms"] for word in measured) if measured else None
    if (item["timing_status"], item["start_ms"], item["end_ms"]) != (
        status,
        start,
        end,
    ):
        raise InvalidInput("Block 1 aggregate timing contradicts measured words")


def _words(sentence: dict, duration: int) -> list[dict]:
    words = sentence.get("words")
    if not isinstance(words, list) or not 1 <= len(words) <= 4_096:
        raise InvalidInput("Block 1 sentence requires a bounded word list")
    text, cursor, result = sentence["text"], 0, []
    for word in words:
        if not isinstance(word, dict) or set(word) != {
            "text",
            "start_ms",
            "end_ms",
            "char_start",
            "char_end",
            "timing_status",
        }:
            raise InvalidInput("invalid Block 1 word schema")
        token = _text(word["text"])
        start, end = word["char_start"], word["char_end"]
        if (
            type(start) is not int
            or type(end) is not int
            or not cursor <= start < end <= len(text)
            or text[start:end] != token
            or text[cursor:start].strip()
        ):
            raise InvalidInput("invalid Block 1 Unicode word offsets or text")
        _bounds(word, duration, word=True)
        cursor = end
        result.append(dict(word))
    if text[cursor:].strip():
        raise InvalidInput("Block 1 words omit sentence text")
    _aggregate(sentence, result)
    return result


def _root(payload: dict, layout: str) -> dict:
    if (
        not {"version", "mode", "duration_ms", "source_channels", "utterances"}
        <= payload.keys()
    ):
        raise InvalidInput("missing Block 1 ready payload fields")
    if payload["version"] != "block1-v1" or payload["mode"] not in (
        "mixed",
        "separate",
    ):
        raise InvalidInput("unsupported Block 1 version or mode")
    duration, channels = payload["duration_ms"], payload["source_channels"]
    if type(duration) is not int or not 0 < duration <= MAX_DURATION_MS:
        raise InvalidInput("invalid Block 1 source duration")
    if type(channels) is not int or channels not in (1, 2):
        raise InvalidInput("invalid Block 1 source channels")
    if payload["mode"] == "separate" and channels != 2:
        raise InvalidInput("Block 1 separate mode requires two source channels")
    if layout == "operator_customer" and (
        payload["mode"] != "separate" or channels != 2
    ):
        raise InvalidInput("role channels require explicit Block 1 separate metadata")
    if "sample_rate" in payload and (
        type(payload["sample_rate"]) is not int or payload["sample_rate"] != 16_000
    ):
        raise InvalidInput("Block 1 analysis sample rate must be 16000")
    warnings = payload.get("warnings", [])
    if not isinstance(warnings, list) or len(warnings) > MAX_ROWS:
        raise InvalidInput("invalid Block 1 warnings")
    for warning in warnings:
        _text(warning, 512)
    metadata = {
        "version": "block1-v1",
        "mode": payload["mode"],
        "duration_ms": duration,
        "source_channels": channels,
        "warnings": list(warnings),
    }
    if "role_label_version" in payload:
        metadata["role_label_version"] = _text(payload["role_label_version"], 128)
    return metadata


def _routing(
    rows: list[dict], details: dict, metadata: dict
) -> tuple[list[dict], dict]:
    speaker_roles: dict[str, set[str]] = {}
    for row in rows:
        if row["role"] != "unknown":
            speaker_roles.setdefault(details[row["id"]]["speaker_id"], set()).add(
                row["role"]
            )
    unbounded = any(
        detail["utterance_timing_status"] != "available" for detail in details.values()
    )
    reasons, audio_rows = {}, []
    for row in rows:
        detail = details[row["id"]]
        speaker = detail["speaker_id"]
        if row["role"] == "unknown":
            reason = "unknown_role"
        elif speaker == "unknown":
            reason = "unknown_speaker"
        elif len(speaker_roles.get(speaker, ())) > 1:
            reason = "conflicting_speaker_role"
        elif (
            detail["timing_status"] != "available"
            or detail["utterance_timing_status"] != "available"
        ):
            reason = "uncertain_timing"
        elif metadata["analysis_layout"] == "mixed" and unbounded:
            reason = "mixed_unbounded_timing"
        elif metadata["analysis_layout"] == "mixed" and any(
            other["id"] != row["id"]
            and details[other["id"]]["speaker_id"] != speaker
            and other["start_ms"] is not None
            and row["start_ms"] < other["end_ms"]
            and other["start_ms"] < row["end_ms"]
            for other in rows
        ):
            reason = "mixed_overlap"
        else:
            reason = None
        if reason is not None:
            reasons[row["id"]] = reason
        if row["start_ms"] is not None:
            # Preserve the authoritative role on text/output rows. Only the
            # acoustic projection is marked unattributed, never role-repaired.
            audio_rows.append({**row, "role": "unknown" if reason else row["role"]})
    return audio_rows, reasons


def prepare_block1(payload: dict, layout: str = "mixed") -> Block1Transcript:
    """Validate a ready body; retain nullable times, Unicode offsets and order."""
    if not isinstance(payload, dict) or layout not in ("mixed", "operator_customer"):
        raise InvalidInput("expected a Block 1 ready object and supported layout")
    metadata = _root(payload, layout)
    metadata["analysis_layout"] = layout
    utterances = payload["utterances"]
    if not isinstance(utterances, list) or len(utterances) > MAX_ROWS:
        raise InvalidInput("invalid Block 1 utterance list")
    rows, details, total_bytes, total_words, interval_ms = [], {}, 0, 0, 0
    for ui, utterance in enumerate(utterances):
        if (
            not isinstance(utterance, dict)
            or not {
                "speaker_id",
                "role",
                "text",
                "start_ms",
                "end_ms",
                "timing_status",
                "sentences",
            }
            <= utterance.keys()
        ):
            raise InvalidInput("invalid Block 1 utterance schema")
        text = _text(utterance["text"], MAX_TEXT_BYTES)
        total_bytes += len(text.encode("utf-8"))
        if total_bytes > MAX_TEXT_BYTES:
            raise InvalidInput("Block 1 transcript exceeds total text limit")
        speaker, role = _text(utterance["speaker_id"], 128), utterance["role"]
        if role not in _ROLES:
            raise InvalidInput("invalid Block 1 business role")
        if metadata["mode"] == "separate":
            if speaker not in ("channel_0", "channel_1"):
                raise InvalidInput(
                    "separate Block 1 speaker must identify its source channel"
                )
            if (
                layout == "operator_customer"
                and role != "unknown"
                and role != {"channel_0": "operator", "channel_1": "customer"}[speaker]
            ):
                raise InvalidInput(
                    "Block 1 channel roles contradict operator_customer layout"
                )
        _bounds(utterance, metadata["duration_ms"])
        sentences = utterance["sentences"]
        if not isinstance(sentences, list) or not 1 <= len(sentences) <= MAX_ROWS:
            raise InvalidInput("invalid Block 1 sentence list")
        utterance_words, parts = [], []
        for si, sentence in enumerate(sentences):
            if (
                not isinstance(sentence, dict)
                or not {"text", "start_ms", "end_ms", "timing_status", "words"}
                <= sentence.keys()
            ):
                raise InvalidInput("invalid Block 1 sentence schema")
            part = _text(sentence["text"])
            _bounds(sentence, metadata["duration_ms"])
            words = _words(sentence, metadata["duration_ms"])
            parts.append(part)
            utterance_words.extend(words)
            total_words += len(words)
            if len(rows) >= MAX_ROWS or total_words > MAX_WORDS:
                raise InvalidInput(
                    "Block 1 transcript exceeds sentence or word count limits"
                )
            target_id = f"block1-u{ui + 1:04d}-s{si + 1:04d}"
            rows.append(
                {
                    "id": target_id,
                    "role": role,
                    "text": part,
                    "start_ms": sentence["start_ms"],
                    "end_ms": sentence["end_ms"],
                }
            )
            if sentence["start_ms"] is not None:
                interval_ms += sentence["end_ms"] - sentence["start_ms"]
            details[target_id] = {
                "speaker_id": speaker,
                "timing_status": sentence["timing_status"],
                "utterance_index": ui,
                "sentence_index": si,
                "utterance_timing_status": utterance["timing_status"],
                "words": words,
            }
        if "".join(parts) != text:
            raise InvalidInput(
                "Block 1 sentences must preserve the complete utterance text"
            )
        _aggregate(utterance, utterance_words)
    if interval_ms > 7_200_000:
        raise InvalidInput("Block 1 transcript exceeds total interval limit")
    audio_rows, reasons = _routing(rows, details, metadata)
    return Block1Transcript(rows, audio_rows, reasons, details, metadata)


def project_words(segments: list[dict], prepared: Block1Transcript) -> dict:
    """Project measured words, assigning their sentence's S (not word inference).

    ``time`` is seconds on the original media clock; ``speaker`` is the canonical
    business role, not an inferred channel. Untimed words remain in segments and
    are explicitly listed as omissions. IDs increase in source recognition order.
    """
    words, omissions = [], []
    for segment in segments:
        for wi, word in enumerate(prepared.details[segment["id"]]["words"]):
            if word["timing_status"] == "available":
                words.append(
                    {
                        "id": len(words) + 1,
                        "segment_id": segment["id"],
                        "word_index": wi,
                        "speaker": segment["role"],
                        "time": word["start_ms"] / 1_000,
                        "start_ms": word["start_ms"],
                        "end_ms": word["end_ms"],
                        "text": word["text"],
                        "emotion": segment["S"],
                    }
                )
            else:
                omissions.append(
                    {
                        "segment_id": segment["id"],
                        "word_index": wi,
                        "text": word["text"],
                        "reason": "timing_unavailable",
                    }
                )
    return {
        "words": words,
        "word_omissions": omissions,
        "word_projection": {
            "time_unit": "seconds",
            "speaker_values": list(_ROLES),
            "emotion_scope": "sentence",
            "complete": not omissions,
            "omitted_count": len(omissions),
        },
    }
