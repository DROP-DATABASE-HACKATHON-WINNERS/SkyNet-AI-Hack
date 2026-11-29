"""Prepare confirmed supervisor input for B7; do not implement a competing model."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def confirmed_decisions(decisions: object) -> dict[str, dict[str, Any]]:
    """Accept an ID-keyed map or records with findingId/id and status/decision.

    Final statuses are accepted, edited, rejected; the worker/API's accept, edit,
    reject spellings are supported too. Edits carry the public decision's text,
    editedRecommendation, recommendation, or the worker's body string. Undecided
    records are excluded; ambiguous/duplicate final records fail closed rather
    than choosing a decision implicitly.
    """
    if isinstance(decisions, dict):
        entries = list(decisions.items())
    elif isinstance(decisions, list):
        entries = [
            (row.get("findingId", row.get("id")), row)
            for row in decisions
            if isinstance(row, dict)
        ]
        if len(entries) != len(decisions):
            return {}
    else:
        return {}
    result = {}
    for identifier, row in entries:
        if (
            not isinstance(identifier, str)
            or not identifier
            or not isinstance(row, dict)
        ):
            return {}
        status = row.get("status", row.get("decision"))
        statuses = {
            "accept": "accepted",
            "accepted": "accepted",
            "approve": "accepted",
            "approved": "accepted",
            "edit": "edited",
            "edited": "edited",
            "reject": "rejected",
            "rejected": "rejected",
        }
        if not isinstance(status, str) or status not in statuses:
            continue
        if identifier in result:
            return {}
        normalized = deepcopy(row)
        normalized["status"] = statuses[status]
        if "recommendation" not in normalized and "body" in normalized:
            normalized["recommendation"] = normalized["body"]
        result[identifier] = normalized
    return result


def prepare_report(
    segments: list[dict[str, Any]],
    findings: list[dict[str, Any]],
    decisions: object,
    *,
    review_complete: bool,
    analysis_available: bool,
) -> dict[str, Any]:
    """Return untouched transcript and ordered, confirmed actionable findings.

    No letter is generated: awaiting_block7 is a handoff, NOT a completed B7.
    Explicit review completion excludes missing/undecided decisions without
    discarding other reviewed findings. Blank edits or broken citations still
    fail closed. Rejected findings never enter the handoff.
    """
    result = {"status": "not_ready", "segments": deepcopy(segments), "findings": []}
    if review_complete is not True or analysis_available is not True:
        return result
    if not isinstance(segments, list) or not isinstance(findings, list):
        return result
    order = {}
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            return result
        identifier = segment.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in order:
            return result
        order[identifier] = index
    confirmed = confirmed_decisions(decisions)
    selected = []
    seen = set()
    for finding in findings:
        if not isinstance(finding, dict):
            return result
        identifier = finding.get("id")
        if not isinstance(identifier, str) or identifier in seen:
            return result
        seen.add(identifier)
        decision = confirmed.get(identifier)
        if decision is None:
            continue
        status = decision.get("status", decision.get("decision"))
        if status == "rejected":
            continue
        recommendation = (
            decision.get(
                "text",
                decision.get("editedRecommendation", decision.get("recommendation")),
            )
            if status == "edited"
            else finding.get("recommendation")
        )
        citations = finding.get("segmentIds")
        if (
            not isinstance(recommendation, str)
            or not recommendation.strip()
            or not isinstance(citations, list)
            or not citations
            or any(not isinstance(key, str) or key not in order for key in citations)
        ):
            return result
        entry = deepcopy(finding)
        entry["recommendation"] = recommendation
        selected.append((min(order[key] for key in citations), entry))
    selected.sort(key=lambda entry: entry[0])  # Stable for the same first segment.
    result["findings"] = [entry for _, entry in selected]
    result["status"] = "awaiting_block7" if selected else "empty"
    return result
