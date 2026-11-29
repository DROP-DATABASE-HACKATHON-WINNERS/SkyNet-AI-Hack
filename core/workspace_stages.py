"""Synchronous production entry point for the workspace worker (Python 3.11).

Only execute() performs work; importing this module never loads models or reads
credentials. The worker supplies audio as original MP3 bytes, outputs keyed by
stage, and supervisor decisions. Technical absence raises StageUnavailable.

Runtime: B1 needs ffmpeg/ffprobe, local BLOCK1_ASR_DIR/BLOCK1_DIAR_DIR snapshots
and the CUDA dependencies of block1_runtime. Mixed audio is the conservative
default; this adapter does not infer independent stereo participant channels.
B3 uses the fixed budgeted RouterAI GLM, BLOCK3_POLICY_URL ending /policy/check and
BLOCK3_FACT_URL ending /fact. B5's SHA is captured by enqueue from
BLOCK5_SNAPSHOT_ID and supplied as context.snapshotId; the adapter never replaces
that pin with a newer environment value. It is NOT B6's numeric catalogue ID.
B6 uses ROUTERAI_API_KEY and optionally BLOCK6_FACT_URL/BLOCK6_SNAPSHOT_ID.
No provider is called just to test configuration. B7 generates only reviewed findings.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.workspace_coaching import confirmed_decisions, prepare_report


class StageUnavailable(RuntimeError):
    """A sanitized failure code; never copy upstream errors into worker state."""


def _prior(context: dict[str, Any], stage: str) -> dict[str, Any]:
    outputs = context.get("outputs", {})
    value = outputs.get(stage, {}) if isinstance(outputs, dict) else {}
    return value if isinstance(value, dict) else {}


def _segments(context: dict[str, Any]) -> list[dict[str, Any]]:
    segments = _prior(context, "asr").get("segments")
    if not isinstance(segments, list) or not segments:
        raise StageUnavailable("transcript_unavailable")
    if any(
        not isinstance(segment, dict)
        or not isinstance(segment.get("text"), str)
        or not segment["text"].strip()
        for segment in segments
    ):
        raise StageUnavailable("transcript_invalid")
    return deepcopy(segments)


def _emotion_context(context: dict[str, Any]) -> dict[str, Any]:
    """Keep measured annotations and source IDs, not duplicate B1/B2 word arrays."""
    source = _prior(context, "emotions")
    fields = (
        "segmentId", "sourceSegmentId", "T", "A", "S", "score", "basis",
        "quote", "reason", "audio_reason", "startMs", "endMs",
    )
    rows = source.get("emotions", [])
    return {
        "status": source.get("status", "partial"),
        "emotions": [
            {key: deepcopy(row[key]) for key in fields if key in row}
            for row in rows if isinstance(row, dict)
        ] if isinstance(rows, list) else [],
        "limitations": deepcopy(source.get("limitations", [])) if source else [
            "emotion_annotations_unavailable"
        ],
    }


def _bounds(value: dict[str, Any]) -> tuple[int | float | None, int | float | None]:
    start, end = value.get("start_ms"), value.get("end_ms")
    if start is None or end is None:
        return None, None
    if (
        type(start) in (int, float)
        and type(end) in (int, float)
        and math.isfinite(start)
        and math.isfinite(end)
        and 0 <= start < end
    ):
        return start, end
    return None, None


def _asr(context: dict[str, Any]) -> dict[str, Any]:
    from core.block1 import transcribe_audio

    audio = context.get("audio")
    if not isinstance(audio, bytes) or not audio:
        raise StageUnavailable("audio_unavailable")
    if not os.environ.get("BLOCK1_ASR_DIR") or not os.environ.get("BLOCK1_DIAR_DIR"):
        raise StageUnavailable("asr_not_configured")
    # Fixed private filename, never a recording/user-supplied path. Close before
    # B1/ffmpeg opens it (also works on Windows); delete on every outcome.
    with tempfile.TemporaryDirectory(prefix="workspace-asr-") as directory:
        source = Path(directory) / "original.mp3"
        source.write_bytes(audio)
        transcript = transcribe_audio(source, mode="mixed")
    segments = []
    for turn_index, turn in enumerate(transcript["utterances"]):
        sentences = turn.get("sentences", [])
        if (
            not sentences
            or "".join(sentence["text"] for sentence in sentences) != turn["text"]
        ):
            # Keep the original turn if sentence alignment is unavailable.
            sentences = [turn]
        for sentence_index, sentence in enumerate(sentences):
            start, end = _bounds(sentence)
            segments.append(
                {
                    "id": f"seg-{turn_index + 1}-{sentence_index + 1}",
                    "speaker": turn.get("role", "unknown"),
                    "speakerId": turn.get("speaker_id", "unknown"),
                    "text": sentence["text"],
                    "startMs": start,
                    "endMs": end,
                    "timingStatus": sentence.get("timing_status", "unavailable"),
                    "words": [
                        {
                            **deepcopy(word),
                            "startMs": _bounds(word)[0],
                            "endMs": _bounds(word)[1],
                        }
                        for word in sentence.get("words", [])
                    ],
                }
            )
    return {
        "status": "ready",
        "segments": segments,
        "transcript": transcript,
        "limitations": list(transcript.get("warnings", [])),
    }


def _aligned_words(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project only verified words; original text stays in original_transcript.

    Missing timings are not fatal when other words are citeable. IDs retain gaps
    for skipped source words, and no segment bounds become invented word times.
    """
    words = []
    identifiers = set()
    ordinal = 0
    for segment in segments:
        identifier = segment.get("id")
        if not isinstance(identifier, str) or identifier in identifiers:
            raise StageUnavailable("segment_alignment_unavailable")
        identifiers.add(identifier)
        source_words = segment.get("words")
        if not isinstance(source_words, list):
            continue
        text = segment["text"]
        cursor = 0
        for word in source_words:
            word_id = ordinal
            ordinal += 1
            if not isinstance(word, dict):
                continue
            start, end = _bounds(word)
            begin, finish = word.get("char_start"), word.get("char_end")
            if (
                type(begin) is not int
                or type(finish) is not int
                or not cursor <= begin < finish <= len(text)
                or not isinstance(word.get("text"), str)
                or not word["text"].strip()
                or text[begin:finish] != word["text"]
            ):
                continue
            cursor = finish
            if type(start) is not int or type(end) is not int:
                continue
            words.append(
                {
                    "id": word_id,
                    "text": word["text"],
                    "speaker": segment.get("speaker", "unknown"),
                    "segmentId": identifier,
                    "start_ms": start,
                    "end_ms": end,
                    "char_start": begin,
                    "char_end": finish,
                }
            )
    if not words:
        raise StageUnavailable("word_alignment_unavailable")
    return words


def _alignment_partial(
    segments: list[dict[str, Any]], words: list[dict[str, Any]]
) -> bool:
    """A gap with non-whitespace text is explicit partial coverage, not omission."""
    by_segment: dict[str, list[dict[str, Any]]] = {}
    for word in words:
        by_segment.setdefault(word["segmentId"], []).append(word)
    for segment in segments:
        cursor = 0
        for word in by_segment.get(segment["id"], []):
            if segment["text"][cursor:word["char_start"]].strip():
                return True
            cursor = word["char_end"]
        if segment["text"][cursor:].strip():
            return True
    return False


def _endpoint_origin(endpoint: str, path: str) -> str:
    parsed = urlsplit(endpoint)
    if parsed.path != path or parsed.query or parsed.fragment:
        raise StageUnavailable("analysis_endpoint_invalid")
    return f"{parsed.scheme}://{parsed.netloc}"


def _mapped_findings(
    entries: list[dict[str, Any]],
    words: list[dict[str, Any]],
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    mapped = []
    for entry in entries:
        cited = {
            word["segmentId"]
            for first, last in entry["spans"]
            for word in words
            if first <= word["id"] <= last
        }
        if not cited:
            raise StageUnavailable("finding_alignment_unavailable")
        # B3 groups candidate IDs; retain all originals and use a deterministic,
        # unambiguous workspace ID for the supervisor's persisted decision.
        digest = hashlib.sha256(json.dumps(entry["ids"]).encode("utf-8")).hexdigest()
        mapped.append(
            {
                **deepcopy(entry),
                "id": f"finding-{digest}",
                "text": entry["comment"],
                "recommendation": entry["action"],
                "segmentIds": [
                    segment["id"] for segment in segments if segment["id"] in cited
                ],
            }
        )
    return mapped


def _analysis(context: dict[str, Any]) -> dict[str, Any]:
    from core.block3 import analyze
    from core.block3.transport import Config, HTTPAdapters
    from core.block3.validation import parse_call
    from core.block5.schemas import FactRequest
    from core.workspace_policy import PolicyClient, PolicyConflict, PolicyError

    segments = _segments(context)
    words = _aligned_words(segments)
    partial_alignment = _alignment_partial(segments, words)
    snapshot = context.get("snapshotId")
    if not isinstance(snapshot, str) or re.fullmatch(r"[0-9a-f]{64}", snapshot) is None:
        raise StageUnavailable("fact_sha_snapshot_not_configured")
    config = Config.from_env()
    policy_origin = _endpoint_origin(config.policy_url, "/policy/check")
    _endpoint_origin(config.fact_url, "/fact")
    policy = PolicyClient(policy_origin)  # No editor credential on the analysis path.
    try:
        pin = policy.current()  # Capture BOTH fields before the very first B3 ask.
    except PolicyConflict:
        raise StageUnavailable("policy_conflict") from None
    except PolicyError:
        raise StageUnavailable("policy_unavailable") from None
    if any(
        not isinstance(pin.get(key), str) or not pin[key].strip()
        for key in ("policy_version", "policy_prompt")
    ):
        raise StageUnavailable("policy_pin_invalid")
    call = {
        "words": words,
        "policy_version": pin["policy_version"],
        "policy_prompt": pin["policy_prompt"],
        "snapshot_id": snapshot,
        "conditions": deepcopy(context.get("conditions", {})),
        "recordingId": context.get("recordingId"),
        "actionId": context.get("actionId"),
        "workspaceSnapshotId": context.get("snapshotId"),
        # Full ordered text exactly once for context, without duplicated ASR
        # utterances/sentences/word arrays. Only call.words are citeable evidence.
        "original_transcript": [
            {"id": segment["id"], "speaker": segment.get("speaker", "unknown"),
             "text": segment["text"]}
            for segment in segments
        ],
        "alignment": {
            "status": "partial" if partial_alignment else "ready",
            "citeable_words": len(words),
            "instruction": (
                "Only words are timed citeable evidence. original_transcript is complete "
                "ordered context, including untimed text. Never infer missing roles or "
                "times. Do not treat gaps between word IDs as uninterrupted quotes."
            ),
        },
        "emotions": _emotion_context(context),
    }
    parse_call(call)  # Validate before any chargeable model request.
    adapters = HTTPAdapters(config)
    policy_failures: list[str] = []

    async def check(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(policy.check, payload)
        except PolicyConflict:
            policy_failures.append("policy_conflict")
            raise
        except PolicyError:
            policy_failures.append("policy_unavailable")
            raise

    async def fact(payload: dict[str, Any]) -> dict[str, Any]:
        # Internal B5 contract, NOT the optional B6 numeric catalogue protocol.
        FactRequest.model_validate(payload)
        if payload["snapshot_id"] != snapshot:
            raise StageUnavailable("fact_snapshot_mismatch")
        return await adapters.fact(payload)

    report = asyncio.run(analyze(call, ask=adapters.ask, policy=check, fact=fact))
    unavailable = any(
        evidence.get("status") == "unavailable"
        for round_record in report["history"]
        for item in round_record.get("items", [])
        for evidence in item.get("evidence", [])
    )
    limitations = sorted(set(policy_failures))
    if partial_alignment:
        limitations.append("word_alignment_partial")
    if unavailable:
        limitations.append("evidence_unavailable")
    if report["pending"]:
        limitations.append("analysis_has_pending_items")
    return {
        "status": "partial" if limitations else "ready",
        "findings": _mapped_findings(report["findings"], words, segments),
        "recommendations": _mapped_findings(report["recommendations"], words, segments),
        "call": call,
        "report": report,
        "limitations": limitations,
    }


def _summary(context: dict[str, Any]) -> dict[str, Any]:
    from core.block6 import summarize

    segments = _segments(context)
    if not os.environ.get("ROUTERAI_API_KEY", "").strip():
        raise StageUnavailable("summary_not_configured")
    # Every turn, including untimed text, reaches B6. No catalogue ID is derived
    # from the workspace or B5 snapshot; block6_catalogue owns its own settings.
    dialogue = [
        {"segmentId": segment["id"],
         "speaker": segment.get("speaker", "unknown"), "text": segment["text"]}
        for segment in segments
    ]
    emotions = _emotion_context(context)
    partial = emotions.get("status") != "ready" or bool(emotions.get("limitations"))
    return {
        "status": "partial" if partial else "ready",
        "summary": summarize(dialogue, emotions=emotions),
        "limitations": ["emotion_annotations_partial"] if partial else [],
    }


def _feedback(context: dict[str, Any]) -> dict[str, Any]:
    from core.block7 import generate

    analysis = _prior(context, "analysis")
    findings = analysis.get("findings", [])
    decisions = context.get("decisions", {})
    confirmed = confirmed_decisions(decisions)
    complete = context.get("reviewComplete")
    if complete is None:
        complete = isinstance(findings, list) and all(
            isinstance(finding, dict) and finding.get("id") in confirmed
            for finding in findings
        )
    prepared = prepare_report(
        _prior(context, "asr").get("segments", []),
        findings,
        decisions,
        review_complete=complete,
        analysis_available=(
            # The worker intentionally projects analysis down to the already
            # approved findings before this stage; it removes status/history.
            analysis.get("status", "ready") in {"ready", "partial"}
            and isinstance(analysis.get("findings"), list)
            and not analysis.get("limitations")
        ),
    )
    if prepared["status"] != "awaiting_block7":
        return {**prepared, "feedback": ""}
    reviewed = []
    for finding in prepared["findings"]:
        decision = confirmed[finding["id"]]
        reviewed.append({
            **deepcopy(finding),
            "decision": "edit" if decision["status"] == "edited" else "accept",
        })
    generated = generate({"segments": prepared["segments"], "findings": reviewed})
    # Keep supervisor decisions/corrections as input, separately from generated
    # wording and edited dialogue. Never turn a generated letter into human feedback.
    return {
        **prepared,
        "status": "draft",
        "feedback": generated["feedback"],
        "block7": generated,
    }


def execute(stage: str, context: dict[str, Any]) -> dict[str, Any]:
    """Run one worker stage synchronously; no credentials accepted from context."""
    if not isinstance(context, dict):
        raise StageUnavailable("stage_context_invalid")
    try:
        if stage == "asr":
            return _asr(context)
        if stage == "emotions":
            from core.release_emotions import execute as execute_emotions

            return execute_emotions(context)
        if stage == "analysis":
            return _analysis(context)
        if stage == "summary":
            return _summary(context)
        if stage == "feedback":
            return _feedback(context)
        raise StageUnavailable("stage_unknown")
    except StageUnavailable:
        raise
    except Exception:  # noqa: BLE001 - sanitize arbitrary stage dependency exceptions
        # Paths, dialogue, keys and raw provider exceptions never enter job errors.
        raise StageUnavailable("stage_dependency_or_upstream_unavailable") from None
