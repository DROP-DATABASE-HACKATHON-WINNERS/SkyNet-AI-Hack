"""Public worker adapter to the PRIVATE B2 HTTP process, never local inference.

execute(context) takes original bytes in audio and the lossless B1 ready body in
outputs.asr.transcript, plus workspace segments. IDs/provenance, not row order
or matching utterance text, bind B2 judgments to workspace segments. No provider
credentials come from context. No network request occurs on import.
"""

from __future__ import annotations

import json
import math
from copy import deepcopy

from core.block2.audio_backend import MODEL_ID
from core.block2.contracts import (
    MAX_RESPONSE_BYTES,
    MAX_TRANSCRIPT_BYTES,
    canonical,
    endpoint,
    provenance,
    service_token,
)
from core.block2.errors import InvalidInput, NotConfigured, UpstreamFailure
from core.block2.upstream import prepare_block1, project_words
from experiments.block2.core import fuse, text_vote


def _require(condition: bool) -> None:
    if not condition:
        raise UpstreamFailure("block2_response_or_provenance_invalid")


def _same(actual: object, expected: object) -> bool:
    # Canonical bytes distinguish true/1, 1/1.0, null/missing and reject NaNs.
    return canonical(actual) == canonical(expected)


def _workspace_ids(asr: dict, prepared) -> dict[str, str]:
    segments = asr.get("segments")
    _require(isinstance(segments, list) and len(segments) == len(prepared.rows))
    by_source, used_ids = {}, set()
    # Build an identity/provenance index. Repeated identical text is harmless.
    aliases = {}
    for row in prepared.rows:
        detail = prepared.details[row["id"]]
        ui, si = detail["utterance_index"], detail["sentence_index"]
        sentence = asr["transcript"]["utterances"][ui]["sentences"][si]
        for alias in (row["id"], f"seg-{ui + 1}-{si + 1}", sentence.get("id")):
            if isinstance(alias, str):
                _require(alias not in aliases or aliases[alias] == row["id"])
                aliases[alias] = row["id"]
    expected = {row["id"]: row for row in prepared.rows}
    coordinates = {
        (detail["utterance_index"], detail["sentence_index"]): identifier
        for identifier, detail in prepared.details.items()
    }
    for segment in segments:
        _require(isinstance(segment, dict))
        identifier = segment.get("id")
        _require(
            isinstance(identifier, str)
            and bool(identifier)
            and identifier not in used_ids
        )
        source_id = aliases.get(identifier)
        for first, second in (
            ("utteranceIndex", "sentenceIndex"),
            ("utterance_index", "sentence_index"),
        ):
            if first in segment or second in segment:
                ui, si = segment.get(first), segment.get(second)
                _require(type(ui) is int and type(si) is int)
                explicit = coordinates.get((ui, si))
                _require(explicit is not None and source_id in (None, explicit))
                source_id = explicit
        _require(source_id in expected and source_id not in by_source)
        row, detail = expected[source_id], prepared.details[source_id]
        for name, value in (
            ("text", row["text"]),
            ("speaker", row["role"]),
            ("speakerId", detail["speaker_id"]),
            ("startMs", row["start_ms"]),
            ("endMs", row["end_ms"]),
            ("timingStatus", detail["timing_status"]),
        ):
            _require(name in segment and _same(segment[name], value))
        words = segment.get("words")
        _require(isinstance(words, list) and len(words) == len(detail["words"]))
        # These are B1 word offsets, not a text-based association of judgments.
        for word, source in zip(words, detail["words"], strict=True):
            _require(isinstance(word, dict) and source.keys() <= word.keys())
            _require(_same({key: word[key] for key in source}, source))
        used_ids.add(identifier)
        by_source[source_id] = identifier
    return by_source


def _response(value: object, prepared, expected_provenance: dict) -> dict[str, dict]:
    _require(isinstance(value, dict))
    _require(_same(value.get("provenance"), expected_provenance))
    _require(_same(value.get("upstream"), prepared.metadata))
    rows = {row["id"]: row for row in prepared.rows}
    segments = value.get("segments")
    _require(isinstance(segments, list) and len(segments) == len(rows))
    result = {}
    for segment in segments:
        _require(isinstance(segment, dict) and isinstance(segment.get("id"), str))
        identifier = segment["id"]
        _require(identifier in rows and identifier not in result)
        source = {**rows[identifier], **prepared.details[identifier]}
        _require(
            set(segment)
            == set(source)
            | {
                "T",
                "A",
                "S",
                "basis",
                "quote",
                "reason",
                "audio_reason",
            }
        )
        _require(_same({key: segment[key] for key in source}, source))
        judgment = {
            "id": identifier,
            "text_score": segment["T"],
            "basis": segment["basis"],
            "quote": segment["quote"],
        }
        try:
            t = text_vote(identifier, source["text"], judgment)
        except (TypeError, ValueError, OverflowError):
            raise UpstreamFailure("block2_text_score_invalid") from None
        a, s = segment["A"], segment["S"]
        _require(a is None or (type(a) in (int, float) and a in (-1, 0, 1)))
        audio_reason = segment["audio_reason"]
        _require(
            audio_reason is None
            or (isinstance(audio_reason, str) and bool(audio_reason.strip()))
        )
        if identifier in prepared.audio_reasons:
            _require(a is None and audio_reason == prepared.audio_reasons[identifier])
        _require((a is None) == (audio_reason is not None))
        expected = fuse(t, a)
        _require(
            (s is None and expected is None)
            or (
                expected is not None
                and type(s) in (int, float)
                and math.isfinite(s)
                and -1 <= s <= 1
                and math.isclose(s, expected, rel_tol=0, abs_tol=1e-12)
            )
        )
        reason = (
            None
            if expected is not None
            else (
                "conflict"
                if t is not None and a is not None
                else "insufficient_evidence"
            )
        )
        _require(segment["reason"] == reason)
        result[identifier] = segment
    versions = value.get("model_versions")
    _require(isinstance(versions, dict))
    _require(versions.get("text") == ("z-ai/glm-5.3-flash" if rows else None))
    _require(versions.get("fusion") == "block2-v1:w=0.70,delta=1.5")
    audio_version = versions.get("audio")
    _require(
        audio_version is None
        or (
            isinstance(audio_version, dict)
            and audio_version.get("model") == MODEL_ID
            and audio_version.get("source") == "local_safetensors"
        )
    )
    _require(
        audio_version is not None or all(row["A"] is None for row in result.values())
    )
    # Check word projections by their explicit source identity, never response order.
    ordered = [result[row["id"]] for row in prepared.rows]
    projected = project_words(ordered, prepared)
    for field, keys in (
        ("words", ("segment_id", "word_index")),
        ("word_omissions", ("segment_id", "word_index")),
    ):
        actual = value.get(field)
        _require(isinstance(actual, list) and len(actual) == len(projected[field]))
        expected_words = {
            tuple(word[key] for key in keys): word for word in projected[field]
        }
        seen = set()
        for word in actual:
            _require(isinstance(word, dict))
            identity = tuple(word.get(key) for key in keys)
            _require(isinstance(identity[0], str) and type(identity[1]) is int)
            _require(identity in expected_words and identity not in seen)
            _require(_same(word, expected_words[identity]))
            seen.add(identity)
    _require(_same(value.get("word_projection"), projected["word_projection"]))
    return result


def execute(context: dict) -> dict:
    """Send original audio + rich B1 JSON text multipart to exact BLOCK2_URL.

    All failures are sanitized StageUnavailable errors; no fake neutral scores,
    no local/legacy backend and no retry after an uncertain upstream outcome.
    """
    from core.workspace_stages import StageUnavailable

    try:
        import httpx

        _require(isinstance(context, dict))
        audio = context.get("audio")
        _require(isinstance(audio, bytes) and 0 < len(audio) <= 30 * 1024**2)
        outputs = context.get("outputs")
        _require(isinstance(outputs, dict) and isinstance(outputs.get("asr"), dict))
        asr = deepcopy(outputs["asr"])
        transcript = asr.get("transcript")
        _require(isinstance(transcript, dict))
        # Mixed is deliberately conservative, even when B1 used separate mode;
        # role/channel attribution is not silently inferred from channel count.
        layout = "mixed"
        prepared = prepare_block1(transcript, layout)
        mapping = _workspace_ids(asr, prepared)
        encoded = canonical(transcript)
        _require(len(encoded) <= MAX_TRANSCRIPT_BYTES)
        expected_provenance = provenance(audio, transcript)
        url, _, _ = endpoint()
        token = service_token()
        with (
            httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(1800, connect=5, write=30, pool=5),
            ) as client,
            client.stream(
                "POST",
                url,
                headers={"Authorization": f"Bearer {token}"},
                files={"audio": ("original.audio", audio, "application/octet-stream")},
                data={"transcript": encoded.decode("utf-8"), "layout": layout},
            ) as response,
        ):
            _require(response.status_code == 200)
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                _require(len(body) + len(chunk) <= MAX_RESPONSE_BYTES)
                body.extend(chunk)

        value = json.loads(body)
        judged = _response(value, prepared, expected_provenance)
        emotions = []
        for row in prepared.rows:
            segment = judged[row["id"]]
            emotions.append(
                {
                    **deepcopy(segment),
                    "id": f"emotion-{mapping[row['id']]}",
                    "sourceSegmentId": row["id"],
                    "segmentId": mapping[row["id"]],
                    "startMs": row["start_ms"],
                    "endMs": row["end_ms"],
                    "score": segment["S"],
                }
            )
        abstained = any(row["S"] is None for row in judged.values())
        return {
            "status": "partial" if abstained or not emotions else "ready",
            "emotions": emotions,
            "model_versions": value["model_versions"],
            "provenance": value["provenance"],
            "words": value["words"],
            "word_omissions": value["word_omissions"],
            "word_projection": value["word_projection"],
            "limitations": ["emotion_abstention"]
            if abstained
            else ([] if emotions else ["no_transcript_targets"]),
        }
    except NotConfigured:
        raise StageUnavailable("block2_not_configured") from None
    except (InvalidInput, UpstreamFailure):
        raise StageUnavailable("block2_input_or_response_invalid") from None
    except Exception:  # noqa: BLE001 -- sanitize HTTP/JSON/dependency details at worker boundary
        raise StageUnavailable("block2_dependency_or_upstream_unavailable") from None
