"""Pure public projections; preliminary operator copy is NOT a B7 report or send.

Canonical ASR/analysis artifacts remain untouched. Recommendations are separate
from findings and never contribute to their count or transcript finding links.
"""

from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

from core.workspace_chat import (
    confirmed_feedback,
    finding_recommendation,
    finding_source,
    finding_text,
)

Row = dict[str, Any]
CATEGORIES = {
    "factual": "factual",
    "fact": "factual",
    "logical": "logical",
    "logic": "logical",
    "empathy": "empathy",
    "empathetic": "empathy",
    "other": "other",
}


def public_findings(findings: list[Row]) -> list[Row]:
    """Retain every finding and its evidence, normalizing only ID/category."""
    projected = []
    for finding in findings:
        item = deepcopy(finding)
        item["id"] = str(finding["id"])
        category = finding.get("category")
        normalized = (
            CATEGORIES.get(category.strip().casefold(), "other")
            if isinstance(category, str) else "other"
        )
        if category is not None and category != normalized:
            item.setdefault("originalCategory", deepcopy(category))
        item["category"] = normalized
        projected.append(item)
    return projected


def _score(value: Any) -> int | float | None:
    if type(value) in (int, float) and math.isfinite(value) and -1 <= value <= 1:
        return value
    return None


def public_segments(
    segments: list[Row], findings: list[Row], emotions: list[Row] | None = None
) -> list[Row]:
    """Join B2 by segmentId, never sort/retime/rewrite ASR or infer neutrality.

    Duplicate B2 targets are ambiguous: return null, never average/guess a score.
    With no B2 input (reading a manifest), preserve its valid projected scores.
    """
    scores: dict[str, int | float | None] = {}
    for annotation in emotions or []:
        identifier = annotation.get("segmentId")
        if not isinstance(identifier, str):
            continue
        score = annotation.get("S", annotation.get("score", annotation.get("emotion")))
        scores[identifier] = None if identifier in scores else _score(score)
    links: dict[str, list[str]] = {}
    for finding in findings:
        for identifier in finding.get("segmentIds", []):
            ids = links.setdefault(identifier, [])
            if finding["id"] not in ids:
                ids.append(str(finding["id"]))
    projected = []
    for segment in segments:
        item = deepcopy(segment)
        identifier = segment["id"]
        item["emotion"] = (
            scores.get(identifier) if emotions is not None
            else _score(segment.get("emotion"))
        )
        item["findingIds"] = list(links.get(identifier, []))
        projected.append(item)
    return projected


def review_decisions(version: int, decisions: list[Row]) -> list[Row]:
    """Accept SQL or worker rows, selecting only this evidence version."""
    return [
        {
            "result_version": version,
            "finding_id": str(row.get("finding_id", row.get("findingId"))),
            "decision": row["decision"],
            "body": row.get("body"),
        }
        for row in decisions
        if row.get("result_version", row.get("resultVersion")) == version
    ]


def apply_review(result: Row, decisions: list[Row]) -> None:
    """Rebuild draft/confirmed copy on every read/edit; never alter originals."""
    current = review_decisions(result["version"], decisions)
    by_id = {row["finding_id"]: row for row in current}
    findings = result["findings"]
    stages = result.get("stageStatus", {})
    analysis_ready = stages.get("analysis") == "ready" and not result.get("analysisPending")
    for key in ("warnings", "limitations"):
        notices = result.get(key)
        if isinstance(notices, dict):
            analysis_ready = analysis_ready and not notices.get("analysis")
        elif notices:
            analysis_ready = False
    complete = analysis_ready and all(
        str(item["id"]) in by_id
        and by_id[str(item["id"])]["decision"] in {"accept", "edit", "reject"}
        for item in findings
    )
    result["reviewComplete"] = bool(complete)
    result["feedback"] = confirmed_feedback(result, current)
    preliminary = not complete or result.get("status") != "ready" or any(
        any(value.values()) if isinstance(value, dict) else bool(value)
        for key in ("warnings", "limitations")
        for value in [result.get(key)]
    )
    parts = [
        "Коллега, ниже обратная связь по разобранному звонку.",
        "Предварительный разбор: проверка замечаний или анализ ещё не завершены; "
        "перед использованием сверьте выводы с исходным разговором."
        if preliminary else "Замечания проверены руководителем по текущей версии разговора.",
    ]
    count = 0
    for finding in findings:
        decision = by_id.get(str(finding["id"]))
        if decision and decision["decision"] == "reject":
            continue
        count += 1
        recommendation = (
            decision["body"] if decision and decision["decision"] == "edit"
            else finding_recommendation(finding)
        )
        pending = " (ожидает проверки руководителем)" if decision is None else ""
        parts.append(
            f"{count}. {finding_text(finding)}{pending}\n"
            f"Источник: {finding_source(finding)}.\n"
            f"Что исправить / действие: {recommendation}"
        )
    if not count:
        parts.append(
            "В доступном результате нет неотклонённых замечаний для исправления. "
            "Это не подтверждает отсутствие ошибок при неполном анализе."
            if preliminary else "По завершённому ревью нет замечаний для исправления."
        )
    parts.append("Это текст для ручного использования, не оформленный отчёт B7. Ничего не отправлено.")
    result["operatorDraft"] = "\n\n".join(parts)
    result["operatorDraftStatus"] = "preliminary" if preliminary else "reviewed"
    report = result.get("block7Report")
    if not complete or not isinstance(report, dict) or report.get("decisions") != current:
        result["block7Report"] = None
    readiness = (
        "not_ready" if not complete
        else "empty" if not count
        else "draft" if result.get("block7Report") is not None
        else "awaiting_block7"
    )
    result["feedbackReadiness"] = readiness
    result["feedbackStatus"] = readiness
