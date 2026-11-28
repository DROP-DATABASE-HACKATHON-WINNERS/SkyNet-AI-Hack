"""Reviewer wire validation, immutable history and report publication."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from core.block3.evidence import FACT_VERDICTS, POLICY_VERDICTS
from core.block3.validation import (
    CHECK_KINDS,
    DECISION_STATUSES,
    REQUEST_ROLES,
    CallData,
    Item,
    Span,
    copy_without_evidence,
    expect_array,
    expect_object,
    expect_string,
    parse_spans,
    require_field,
)


@dataclass(frozen=True)
class Decision:
    ids: tuple[str, ...]
    status: str
    reason: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class Request:
    role: str
    question: str
    spans: tuple[Span, ...]
    raw: dict[str, Any]


@dataclass(frozen=True)
class Check:
    kind: str
    item_id: str
    question: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class ReviewTurn:
    decisions: tuple[Decision, ...]
    requests: tuple[Request, ...]
    checks: tuple[Check, ...]


def _parse_decision(
    raw: Any,
    path: str,
    candidates: dict[str, Item],
) -> Decision:
    decision = expect_object(raw, path)
    raw_ids = expect_array(require_field(decision, "ids", path), f"{path}.ids")
    if not raw_ids:
        raise ValueError(f"{path}.ids: must be nonempty")

    ids: list[str] = []
    seen: set[str] = set()
    for index, raw_id in enumerate(raw_ids):
        item_id = expect_string(raw_id, f"{path}.ids[{index}]", nonempty=True)
        if item_id in seen:
            raise ValueError(f"{path}.ids: duplicate candidate ID")
        if item_id not in candidates:
            raise ValueError(f"{path}.ids: unknown candidate ID")
        seen.add(item_id)
        ids.append(item_id)

    status = expect_string(
        require_field(decision, "status", path),
        f"{path}.status",
        nonempty=True,
    )
    if status not in DECISION_STATUSES:
        raise ValueError(f"{path}.status: must be accept, dismiss or pending")
    reason = expect_string(
        require_field(decision, "reason", path),
        f"{path}.reason",
        nonempty=True,
    )
    return Decision(
        ids=tuple(ids),
        status=status,
        reason=reason,
        raw=copy_without_evidence(decision),
    )


def _parse_request(raw: Any, path: str, call: CallData) -> Request:
    request = expect_object(raw, path)
    role = expect_string(
        require_field(request, "role", path), f"{path}.role", nonempty=True
    )
    if role not in REQUEST_ROLES:
        raise ValueError(f"{path}.role: must be analyst or factchecker")
    question = expect_string(
        require_field(request, "question", path),
        f"{path}.question",
        nonempty=True,
    )
    spans = parse_spans(require_field(request, "spans", path), call, f"{path}.spans")
    return Request(
        role=role,
        question=question,
        spans=spans,
        raw=copy_without_evidence(request),
    )


def _parse_check(raw: Any, path: str, candidates: dict[str, Item]) -> Check:
    check = expect_object(raw, path)
    kind = expect_string(
        require_field(check, "kind", path), f"{path}.kind", nonempty=True
    )
    if kind not in CHECK_KINDS:
        raise ValueError(f"{path}.kind: must be policy or fact")
    item_id = expect_string(
        require_field(check, "id", path), f"{path}.id", nonempty=True
    )
    candidate = candidates.get(item_id)
    if candidate is None:
        raise ValueError(f"{path}.id: unknown candidate ID")
    if kind == "fact" and (candidate.category != "factual" or candidate.claim is None):
        raise ValueError(f"{path}.id: fact check requires a factual candidate")
    question = expect_string(
        require_field(check, "question", path),
        f"{path}.question",
        nonempty=True,
    )
    return Check(
        kind=kind,
        item_id=item_id,
        question=question,
        raw=copy_without_evidence(check),
    )


def _parse_checks(
    raw_checks: Sequence[Any],
    candidates: dict[str, Item],
) -> tuple[Check, ...]:
    checks: list[Check] = []
    seen: set[tuple[str, str, str]] = set()
    for index, raw_check in enumerate(raw_checks):
        check = _parse_check(raw_check, f"reviewer.checks[{index}]", candidates)
        signature = (check.kind, check.item_id, check.question)
        if signature in seen:
            raise ValueError("reviewer.checks: duplicate check")
        seen.add(signature)
        checks.append(check)
    return tuple(checks)


def parse_review_turn(
    payload: Any,
    call: CallData,
    candidates: dict[str, Item],
    *,
    allow_checks: bool,
) -> ReviewTurn:
    """Validate one reviewer response, including the bounded checks substep."""
    review = expect_object(payload, "reviewer")

    if "checks" in review:
        raw_checks = expect_array(review["checks"], "reviewer.checks")
        if not raw_checks:
            raise ValueError("reviewer.checks: must be nonempty when present")
        if not allow_checks:
            raise ValueError(
                "reviewer.checks: only one checks substep is allowed per round"
            )
        if "decisions" in review or "requests" in review:
            raise ValueError(
                "reviewer.checks: checks-only response cannot include "
                "decisions or requests"
            )
        return ReviewTurn(
            decisions=(),
            requests=(),
            checks=_parse_checks(raw_checks, candidates),
        )

    if "decisions" not in review:
        raise ValueError("reviewer.decisions: is required")
    raw_decisions = expect_array(review["decisions"], "reviewer.decisions")
    decisions = tuple(
        _parse_decision(raw, f"reviewer.decisions[{index}]", candidates)
        for index, raw in enumerate(raw_decisions)
    )

    if "requests" not in review:
        raise ValueError("reviewer.requests: is required")
    raw_requests_value = review["requests"]
    if raw_requests_value is None:
        raise ValueError("reviewer.requests: must be a JSON array")
    raw_requests = expect_array(raw_requests_value, "reviewer.requests")
    requests = tuple(
        _parse_request(raw, f"reviewer.requests[{index}]", call)
        for index, raw in enumerate(raw_requests)
    )

    seen_ids: set[str] = set()
    for decision in decisions:
        for item_id in decision.ids:
            if item_id in seen_ids:
                raise ValueError(
                    "reviewer.decisions: each candidate needs exactly one decision"
                )
            seen_ids.add(item_id)
    if seen_ids != set(candidates):
        raise ValueError(
            "reviewer.decisions: each candidate needs exactly one decision"
        )

    return ReviewTurn(decisions=decisions, requests=requests, checks=())


def items_with_evidence(
    items: Sequence[Item],
    evidence: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Return cumulative candidates with only code-retrieved evidence."""
    payloads: list[dict[str, Any]] = []
    for item in items:
        entry = copy_without_evidence(item.raw)
        entry["evidence"] = copy.deepcopy(evidence.get(item.item_id, []))
        payloads.append(entry)
    return payloads


def build_reviewer_payload(
    call: CallData,
    items: Sequence[Item],
    evidence: dict[str, list[dict[str, Any]]],
    history: Sequence[dict[str, Any]],
    round_number: int,
    *,
    checks_available: bool = True,
) -> dict[str, Any]:
    """Build the reviewer view with full call, candidates and trusted evidence."""
    return {
        "call": copy.deepcopy(call.raw),
        "items": items_with_evidence(items, evidence),
        "history": copy.deepcopy(list(history)),
        "round": round_number,
        "checks_available": checks_available,
    }


def build_round_record(
    round_number: int,
    items: Sequence[Item],
    evidence: dict[str, list[dict[str, Any]]],
    decisions: Sequence[Decision],
    requests: Sequence[Request],
    checks: Sequence[Check],
) -> dict[str, Any]:
    """Freeze the cumulative reviewed items, trusted evidence and decisions."""
    return {
        "round": round_number,
        "items": items_with_evidence(items, evidence),
        "decisions": [copy.deepcopy(decision.raw) for decision in decisions],
        "requests": [copy.deepcopy(request.raw) for request in requests],
        "checks": [copy.deepcopy(check.raw) for check in checks],
    }


def _union_spans(
    decision: Decision,
    candidates: dict[str, Item],
) -> list[list[int]]:
    spans: list[Span] = []
    seen: set[Span] = set()
    for item_id in decision.ids:
        for span in candidates[item_id].spans:
            if span not in seen:
                seen.add(span)
                spans.append(span)
    spans.sort(key=lambda span: (span[0], span[1]))
    return [[start, end] for start, end in spans]


def _factual_outcome(
    item_id: str,
    evidence: dict[str, list[dict[str, Any]]],
) -> str:
    checks = [
        record for record in evidence.get(item_id, []) if record.get("kind") == "fact"
    ]
    if not checks:
        return "pending"
    if any(record.get("status") != "ok" for record in checks):
        return "pending"

    verdicts: list[str] = []
    for record in checks:
        verdict = record.get("verdict")
        if not isinstance(verdict, str) or verdict not in FACT_VERDICTS:
            return "pending"
        verdicts.append(verdict)

    if "yes" in verdicts:
        return "dismiss" if all(verdict == "yes" for verdict in verdicts) else "pending"
    if "unknown" in verdicts:
        return "pending"
    if verdicts and all(verdict == "no" for verdict in verdicts):
        return "accept"
    return "pending"


def _policy_outcome(
    item_id: str,
    evidence: dict[str, list[dict[str, Any]]],
) -> str:
    """Only the primary item's policy checks gate acceptance."""
    checks = [
        record for record in evidence.get(item_id, []) if record.get("kind") == "policy"
    ]
    if not checks:
        return "accept"
    if any(record.get("status") != "ok" for record in checks):
        return "pending"

    verdicts: list[str] = []
    for record in checks:
        verdict = record.get("verdict")
        if not isinstance(verdict, str) or verdict not in POLICY_VERDICTS:
            return "pending"
        verdicts.append(verdict)

    if not verdicts or any(verdict == "insufficient" for verdict in verdicts):
        return "pending"
    if all(verdict == "noncompliant" for verdict in verdicts):
        return "accept"
    if all(verdict == "compliant" for verdict in verdicts):
        return "dismiss"
    return "pending"


def _finding(
    decision: Decision,
    primary: Item,
    spans: list[list[int]],
) -> dict[str, Any]:
    return {
        "ids": list(decision.ids),
        "category": primary.category,
        "spans": spans,
        "comment": primary.comment,
        "action": primary.action,
        "reason": decision.reason,
    }


def _pending_candidate(
    decision: Decision,
    primary: Item,
    spans: list[list[int]],
) -> dict[str, Any]:
    entry = copy_without_evidence(primary.raw)
    entry["ids"] = list(decision.ids)
    entry["spans"] = spans
    entry["reason"] = decision.reason
    entry["status"] = "pending"
    return entry


def build_report(
    call: CallData,
    history: Sequence[dict[str, Any]],
    items: Sequence[Item],
    evidence: dict[str, list[dict[str, Any]]],
    decisions: Sequence[Decision],
    requests: Sequence[Request],
    *,
    include_pending_requests: bool,
) -> dict[str, Any]:
    """Publish only the last review, applying authoritative evidence."""
    candidates = {item.item_id: item for item in items}
    findings: list[dict[str, Any]] = []
    recommendations: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    for decision in decisions:
        if decision.status == "dismiss":
            continue

        primary = candidates[decision.ids[0]]
        spans = _union_spans(decision, candidates)

        if decision.status == "pending":
            pending.append(_pending_candidate(decision, primary, spans))
            continue

        if primary.category == "recommendation":
            recommendations.append(_finding(decision, primary, spans))
            continue

        if primary.category == "factual":
            outcome = _factual_outcome(primary.item_id, evidence)
        else:
            outcome = _policy_outcome(primary.item_id, evidence)

        if outcome == "accept":
            findings.append(_finding(decision, primary, spans))
        elif outcome == "dismiss":
            continue
        else:
            pending.append(_pending_candidate(decision, primary, spans))

    if include_pending_requests:
        pending.extend(copy_without_evidence(request.raw) for request in requests)

    return {
        "call": copy.deepcopy(call.raw),
        "rounds": len(history),
        "history": copy.deepcopy(list(history)),
        "findings": findings,
        "recommendations": recommendations,
        "pending": pending,
    }
