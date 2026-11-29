"""Immutable workspace artifacts and validation at the model boundary."""

import hashlib
import json
from typing import Any
from uuid import uuid4

STAGES = ("asr", "emotions", "analysis", "summary", "feedback")
MAX_JSON_BYTES = 16 * 1024 * 1024
APPROVED = frozenset({"accept", "accepted", "approve", "approved", "edit", "edited"})


class WorkspaceError(Exception):
    """Only fixed, non-sensitive error codes may cross the worker boundary."""


def _require(condition: bool) -> None:
    if not condition:
        raise WorkspaceError("invalid_stage_output")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _timing(item: dict[str, Any]) -> None:
    for field in ("startMs", "endMs"):
        value = item.get(field)
        _require(value is None or (type(value) is int and value >= 0))
    start, end = item.get("startMs"), item.get("endMs")
    if start is not None and end is not None:
        _require(end >= start)


def validate(
    stage: str, value: Any, outputs: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Validate, then detach JSON without normalizing away untimed words/roles."""
    _require(isinstance(value, dict))
    status = value.get("status")
    _require(status is None or isinstance(status, str))
    _require(status not in {"failed", "error", "unavailable"})
    # B7 readiness is not pipeline failure. A handoff may legitimately have no
    # letter yet, but must not contain text masquerading as a completed letter.
    _require(stage == "feedback" or status not in {"not_ready", "awaiting_block7"})
    if stage == "asr":
        segments = value.get("segments")
        _require(isinstance(segments, list) and bool(segments))
        ids: set[str] = set()
        for segment in segments:
            _require(isinstance(segment, dict))
            _require(_text(segment.get("id")) and segment["id"] not in ids)
            ids.add(segment["id"])
            _require(_text(segment.get("speaker")))
            _require(isinstance(segment.get("text"), str))
            _require("startMs" in segment)
            _timing(segment)
            if "words" in segment:
                _require(isinstance(segment["words"], list))
                for word in segment["words"]:
                    _require(isinstance(word, dict))
                    _timing(word)
    elif stage in {"emotions", "analysis"}:
        field = "emotions" if stage == "emotions" else "findings"
        items = value.get(field)
        _require(isinstance(items, list))
        segment_ids = {item["id"] for item in outputs["asr"]["segments"]}
        finding_ids: set[str] = set()
        for item in items:
            _require(isinstance(item, dict))
            if stage == "analysis":
                _require(_text(item.get("id")) and item["id"] not in finding_ids)
                finding_ids.add(item["id"])
                _require(_text(item.get("text")))
                _require(isinstance(item.get("recommendation"), str))
                _require(isinstance(item.get("segmentIds"), list))
                _require(bool(item["segmentIds"]))
            else:
                _timing(item)
            if "segmentIds" in item:
                refs = item["segmentIds"]
                _require(isinstance(refs, list))
                _require(
                    all(isinstance(ref, str) and ref in segment_ids for ref in refs)
                )
            if "segmentId" in item:
                _require(isinstance(item["segmentId"], str))
                _require(item["segmentId"] in segment_ids)
    elif stage in {"summary", "feedback"}:
        _require(isinstance(value.get(stage), str))
        if stage == "feedback" and status in {"not_ready", "awaiting_block7", "empty"}:
            _require(not value["feedback"].strip())
    else:
        raise WorkspaceError("invalid_stage")
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        _require(len(encoded) <= MAX_JSON_BYTES)
        return json.loads(encoded)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise WorkspaceError("invalid_stage_output") from None


def read_bytes(backend: Any, key: str, *, limit: int) -> bytes:
    try:
        response = backend.client.get_object(Bucket=backend.bucket, Key=key)
        body = response["Body"]
        try:
            data = body.read(limit + 1)
        finally:
            body.close()
        if not isinstance(data, bytes) or not data or len(data) > limit:
            raise WorkspaceError("artifact_unavailable")
        return data
    except Exception:  # noqa: BLE001 -- sanitize arbitrary storage/stream exceptions
        raise WorkspaceError("artifact_unavailable") from None


def read_json(backend: Any, key: str) -> dict[str, Any]:
    try:
        value = json.loads(read_bytes(backend, key, limit=MAX_JSON_BYTES))
        if not isinstance(value, dict):
            raise TypeError
        return value
    except (WorkspaceError, ValueError, TypeError, UnicodeError, RecursionError):
        raise WorkspaceError("artifact_unavailable") from None


def put_json(backend: Any, recording_id: str, label: str, value: dict[str, Any]) -> str:
    """Random object names plus conditional PUT prevent replacement of old data."""
    digest = hashlib.sha256(recording_id.encode("utf-8")).hexdigest()
    key = f"skynet-ai-hack/features/workspace/{digest}/{uuid4().hex}/{label}.json"
    try:
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(body) > MAX_JSON_BYTES:
            raise ValueError
        backend.client.put_object(
            Bucket=backend.bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            IfNoneMatch="*",
        )
    except Exception:  # noqa: BLE001 -- never expose storage keys or credentials
        raise WorkspaceError("artifact_write_failed") from None
    return key


def approved_findings(
    findings: list[dict[str, Any]], decisions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_id = {item["findingId"]: item for item in decisions}
    result = []
    for finding in findings:
        decision = by_id.get(finding["id"])
        if decision is None or decision["decision"] not in APPROVED:
            continue
        item = dict(finding)
        if decision["decision"] in {"edit", "edited"}:
            if not _text(decision.get("body")):
                raise WorkspaceError("invalid_human_decision")
            item["recommendation"] = decision["body"]
        item["decision"] = decision["decision"]
        result.append(item)
    return result
