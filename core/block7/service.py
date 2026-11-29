"""Validation, deterministic assembly and Russian rendering for block 7."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any, TypedDict

from .prompts import SHORT
from .transport import UNAVAILABLE, ask_routerai


class Segment(TypedDict):
    id: str
    speaker: str
    text: str
    startMs: int | None


class Finding(TypedDict):
    id: str
    segmentIds: list[str]
    text: str
    recommendation: str | None
    decision: str


Ask = Callable[[str, dict[str, Any]], dict[str, Any]]
_ROLES = {"operator", "customer", "unknown"}
_DECISIONS = {"accept", "edit", "reject", "pending"}
_LABELS = {"operator": "Оператор", "customer": "Клиент", "unknown": "Неизвестный"}


def _object(value: Any, keys: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict) or (keys is not None and set(value) != keys):
        raise ValueError("Invalid object")
    return value


def _array(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("Invalid array")  # noqa: TRY004 - public input contract is ValueError
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid text")
    return value


def _ids(value: Any, known: set[str], *, nonempty: bool = True) -> list[str]:
    ids = [_text(item) for item in _array(value)]
    if (nonempty and not ids) or len(set(ids)) != len(ids) or not set(ids) <= known:
        raise ValueError("Invalid references")
    return ids


def _input(payload: Any) -> tuple[list[Segment], list[Finding]]:
    obj = _object(payload)
    segments: list[Segment] = []
    segment_ids: set[str] = set()
    last_time = -1
    for value in _array(obj.get("segments")):
        row = _object(value)
        sid = _text(row.get("id"))
        role = _text(row.get("speaker"))
        text = _text(row.get("text"))
        start = row.get("startMs")
        if sid in segment_ids or role not in _ROLES:
            raise ValueError("Invalid segment")
        if start is not None:
            if type(start) is not int or start < 0 or start < last_time:
                raise ValueError("Invalid timestamp order")
            last_time = start
        segments.append({"id": sid, "speaker": role, "text": text, "startMs": start})
        segment_ids.add(sid)

    operator_ids = {s["id"] for s in segments if s["speaker"] == "operator"}
    findings: list[Finding] = []
    finding_ids: set[str] = set()
    for value in _array(obj.get("findings")):
        row = _object(value)
        fid = _text(row.get("id"))
        text = _text(row.get("text"))
        decision = _text(row.get("decision"))
        citations = _ids(row.get("segmentIds"), segment_ids, nonempty=False)
        recommendation = row.get("recommendation")
        if recommendation is not None and not isinstance(recommendation, str):
            raise ValueError("Invalid recommendation")
        if fid in finding_ids or decision not in _DECISIONS:
            raise ValueError("Invalid finding")
        if decision == "edit":
            recommendation = _text(recommendation)
        finding_ids.add(fid)
        if decision in {"accept", "edit"}:
            if not set(citations) & operator_ids:
                raise ValueError("Operator citation required")
            findings.append(
                {
                    "id": fid,
                    "text": text,
                    "segmentIds": citations,
                    "recommendation": recommendation,
                    "decision": decision,
                }
            )
    order = {s["id"]: index for index, s in enumerate(segments)}
    findings.sort(key=lambda f: min(order[sid] for sid in f["segmentIds"]))
    return segments, findings


def _response(
    response: Any, segments: list[Segment], findings: list[Finding]
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, dict[str, Any]]]:
    obj = _object(response, {"items", "pattern", "edits"})
    by_id = {f["id"]: f for f in findings}
    known = set(by_id)
    options_by_id: dict[str, list[str]] = {}
    for value in _array(obj["items"]):
        row = _object(value, {"id", "options"})
        fid = _text(row["id"])
        options = [_text(option) for option in _array(row["options"])]
        if fid not in known or fid in options_by_id or not options:
            raise ValueError("Invalid items")
        options_by_id[fid] = options
    if set(options_by_id) != known:
        raise ValueError("Incomplete items")

    turns = {s["id"]: s for s in segments}
    edits: dict[str, dict[str, Any]] = {}
    covered: set[str] = set()
    for value in _array(obj["edits"]):
        row = _object(value, {"segmentId", "text", "ids"})
        sid = _text(row["segmentId"])
        text = _text(row["text"])
        ids = _ids(row["ids"], known)
        turn = turns.get(sid)
        if (
            turn is None
            or turn["speaker"] != "operator"
            or sid in edits
            or text.strip() == turn["text"].strip()
            or any(sid not in by_id[fid]["segmentIds"] for fid in ids)
        ):
            raise ValueError("Invalid edit target")
        edits[sid] = {"text": text, "ids": ids}
        covered.update(ids)
    if covered != known:
        raise ValueError("Incomplete edits")

    pattern = None
    if obj["pattern"] is not None:
        row = _object(obj["pattern"], {"text", "ids"})
        text = _text(row["text"])
        ids = _ids(row["ids"], known)
        anchors = {
            next(
                s["id"]
                for s in segments
                if s["speaker"] == "operator" and s["id"] in by_id[fid]["segmentIds"]
            )
            for fid in ids
        }
        if len(ids) < 2 or len(anchors) < 2:
            raise ValueError("Pattern requires distinct episodes")
        pattern = {"text": text, "ids": ids}

    items: list[dict[str, Any]] = []
    for finding in findings:
        options = list(options_by_id[finding["id"]])
        final = finding["recommendation"]
        if finding["decision"] == "edit" and final is not None and final not in options:
            # The exact supervisor wording must survive, independently of the model.
            options.insert(0, final)
        items.append(
            {
                "id": finding["id"],
                "text": finding["text"],
                "segmentIds": list(finding["segmentIds"]),
                "options": options,
            }
        )
    return items, pattern, edits


def _time(start: int | None) -> str:
    if start is None:
        return "время не указано"
    minutes, remainder = divmod(start, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def _feedback(
    items: list[dict[str, Any]],
    pattern: dict[str, Any] | None,
    segments: list[Segment],
    dialogue: list[dict[str, Any]],
) -> str:
    numbers = {item["id"]: index for index, item in enumerate(items, 1)}
    parts = [
        "Общий паттерн: " + pattern["text"]
        if pattern is not None
        else "Общий паттерн не выявлен."
    ]
    if pattern is not None:
        parts.append(
            "Связанные замечания: "
            + ", ".join(str(numbers[fid]) for fid in pattern["ids"])
            + "."
        )
    parts.append("Замечания и варианты исправления:")
    for item in items:
        parts.append(f"{numbers[item['id']]}. {item['text']}")
        for segment in segments:
            if segment["id"] in item["segmentIds"]:
                parts.append(
                    f"   Источник [{_time(segment['startMs'])}], "
                    f"{_LABELS[segment['speaker']]}: «{segment['text']}»"
                )
        for index, option in enumerate(item["options"], 1):
            parts.append(f"   Вариант {index}: {option}")
    parts.append("Учебный диалог:")
    for turn in dialogue:
        markers = ", ".join(str(numbers[fid]) for fid in turn["ids"])
        suffix = f" [замечания: {markers}]" if markers else ""
        parts.append(
            f"[{_time(turn['startMs'])}] {_LABELS[turn['speaker']]}{suffix}: "
            f"{turn['text']}"
        )
    return "\n".join(parts)


def generate(payload: Any, *, ask: Ask | None = None) -> dict[str, Any]:
    """Validate upstream data, call once, validate all, then render atomically.

    Input problems raise ValueError. Provider/injected-call problems and invalid
    model responses raise a sanitized RuntimeError, without chained provider text.
    Caller extras are ignored and never passed to the model. Input is never mutated.
    """
    segments, findings = _input(payload)
    if not findings:
        return {
            "feedback": "Подтверждённых ошибок нет.",
            "items": [],
            "pattern": None,
            "dialogue": [],
        }
    try:
        result = (ask if ask is not None else ask_routerai)(
            SHORT, deepcopy({"segments": segments, "findings": findings})
        )
        items, pattern, edits = _response(result, segments, findings)
        dialogue: list[dict[str, Any]] = []
        for segment in segments:
            edit = edits.get(segment["id"])
            dialogue.append(
                {
                    **segment,
                    "text": edit["text"] if edit is not None else segment["text"],
                    "ids": list(edit["ids"]) if edit is not None else [],
                }
            )
        feedback = _feedback(items, pattern, segments, dialogue)
        return {
            "feedback": feedback,
            "items": items,
            "pattern": pattern,
            "dialogue": dialogue,
        }
    except Exception:  # noqa: BLE001, S110 - no provider text, even in exception context/logs
        pass
    raise RuntimeError(UNAVAILABLE)
