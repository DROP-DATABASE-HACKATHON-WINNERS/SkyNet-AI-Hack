"""Authoritative policy/fact evidence assembly for Block 3.

Only evidence produced here is trusted.  A transport failure or a reply that
does not satisfy the wire contract becomes ``status='unavailable'``; the raw
exception is never copied into the report.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.block3.validation import CallData, Item, Span, merge_conditions

if TYPE_CHECKING:
    from core.block3.review import Check

Lookup = Callable[[dict[str, Any]], Awaitable[Any]]

POLICY_VERDICTS = frozenset({"compliant", "noncompliant", "insufficient"})
FACT_VERDICTS = frozenset({"yes", "no", "unknown"})
POLICY_EVIDENCE_FIELDS = ("verdict", "reason", "rule", "policy_version")
FACT_EVIDENCE_FIELDS = ("verdict", "source", "reason", "snapshot_id")


@dataclass(frozen=True)
class Evidence:
    item_id: str
    payload: dict[str, Any]


def _spans_json(spans: Sequence[Span]) -> list[list[int]]:
    return [[start, end] for start, end in spans]


def quote_for_spans(call: CallData, spans: Sequence[Span]) -> str:
    """Return the original text of the marked words in call order."""
    selected: set[int] = set()
    for start, end in spans:
        selected.update(
            word.word_id for word in call.words if start <= word.word_id <= end
        )
    return " ".join(word.text for word in call.words if word.word_id in selected)


def build_policy_payload(
    call: CallData,
    item: Item,
    question: str,
) -> dict[str, Any]:
    """Assemble a policy lookup from code-owned fields, never model fragments."""
    return {
        "call": copy.deepcopy(call.raw),
        "spans": _spans_json(item.spans),
        "question": question,
        "policy_version": call.policy_version,
    }


def build_fact_payload(call: CallData, item: Item) -> dict[str, Any]:
    """Assemble a single-claim fact lookup with merged condition provenance."""
    if item.category != "factual" or item.claim is None:
        raise ValueError("fact lookup requires a factual candidate claim")
    return {
        **({"catalogue_query": copy.deepcopy(item.raw["catalogue_query"])} if "catalogue_query" in item.raw else {}),
        "claim": item.claim,
        "quote": quote_for_spans(call, item.spans),
        "spans": _spans_json(item.spans),
        "conditions": merge_conditions(call.conditions, item.conditions),
        "snapshot_id": call.snapshot_id,
    }


def _optional_string(
    reply: dict[str, Any],
    key: str,
    *,
    required: bool = False,
) -> str | None:
    value = reply.get(key)
    if value is None:
        if required:
            raise ValueError(key)
        return None
    if not isinstance(value, str):
        raise TypeError(key)
    if required and not value.strip():
        raise ValueError(key)
    return value


def _validate_policy_reply(
    reply: Any,
    expected_version: str,
) -> dict[str, Any] | None:
    if not isinstance(reply, dict):
        return None
    verdict = reply.get("verdict")
    if not isinstance(verdict, str) or verdict not in POLICY_VERDICTS:
        return None
    definite = verdict in {"compliant", "noncompliant"}
    try:
        _optional_string(reply, "reason", required=True)
        _optional_string(reply, "rule", required=definite)
        if "policy_version" in reply:
            echoed = reply["policy_version"]
            if not isinstance(echoed, str) or echoed != expected_version:
                return None
    except (TypeError, ValueError):
        return None
    return {
        field: copy.deepcopy(reply[field])
        for field in POLICY_EVIDENCE_FIELDS
        if field in reply
    }


def _validate_fact_reply(
    reply: Any,
    expected_snapshot: str,
) -> dict[str, Any] | None:
    if not isinstance(reply, dict):
        return None
    verdict = reply.get("verdict")
    if not isinstance(verdict, str) or verdict not in FACT_VERDICTS:
        return None
    try:
        _optional_string(reply, "source", required=verdict in {"yes", "no"})
        _optional_string(reply, "reason", required=verdict == "unknown")
        if "snapshot_id" in reply:
            echoed = reply["snapshot_id"]
            if not isinstance(echoed, str) or echoed != expected_snapshot:
                return None
    except (TypeError, ValueError):
        return None
    return {
        field: copy.deepcopy(reply[field])
        for field in FACT_EVIDENCE_FIELDS
        if field in reply
    }


def _unavailable(kind: str, item_id: str) -> Evidence:
    return Evidence(item_id, {"kind": kind, "status": "unavailable"})


async def run_policy_lookup(
    lookup: Lookup,
    payload: dict[str, Any],
    item_id: str,
    expected_version: str,
) -> Evidence:
    """Run one policy lookup and fail closed into unavailable evidence."""
    if not callable(lookup):
        return _unavailable("policy", item_id)
    try:
        reply = await lookup(copy.deepcopy(payload))
        validated = _validate_policy_reply(reply, expected_version)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - fail closed for any injected tool failure
        validated = None
    if validated is None:
        return _unavailable("policy", item_id)
    payload = {"kind": "policy", "status": "ok"}
    payload.update(validated)
    return Evidence(item_id, payload)


async def run_fact_lookup(
    lookup: Lookup,
    payload: dict[str, Any],
    item_id: str,
    expected_snapshot: str,
) -> Evidence:
    """Run one fact lookup and fail closed into unavailable evidence."""
    if not callable(lookup):
        return _unavailable("fact", item_id)
    try:
        reply = await lookup(copy.deepcopy(payload))
        validated = _validate_fact_reply(reply, expected_snapshot)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - fail closed for any injected tool failure
        validated = None
    if validated is None:
        return _unavailable("fact", item_id)
    payload = {"kind": "fact", "status": "ok"}
    payload.update(validated)
    return Evidence(item_id, payload)


async def collect_automatic_evidence(
    items: Sequence[Item],
    call: CallData,
    policy: Lookup,
    fact: Lookup,
) -> list[Evidence]:
    """Collect evidence implied by new candidates, before review."""
    evidence: list[Evidence] = []
    for item in items:
        if item.category == "factual":
            evidence.append(
                await run_fact_lookup(
                    fact,
                    build_fact_payload(call, item),
                    item.item_id,
                    call.snapshot_id,
                )
            )
        if item.policy_question is not None:
            evidence.append(
                await run_policy_lookup(
                    policy,
                    build_policy_payload(call, item, item.policy_question),
                    item.item_id,
                    call.policy_version,
                )
            )
    return evidence


async def collect_reviewer_check_evidence(
    checks: Sequence[Check],
    call: CallData,
    candidates: dict[str, Item],
    policy: Lookup,
    fact: Lookup,
) -> list[Evidence]:
    """Execute reviewer-requested checks in their declared order."""
    evidence: list[Evidence] = []
    for check in checks:
        item = candidates.get(check.item_id)
        if item is None:
            raise ValueError("reviewer check references an unknown candidate")
        if check.kind == "policy":
            evidence.append(
                await run_policy_lookup(
                    policy,
                    build_policy_payload(call, item, check.question),
                    item.item_id,
                    call.policy_version,
                )
            )
        elif check.kind == "fact":
            evidence.append(
                await run_fact_lookup(
                    fact,
                    build_fact_payload(call, item),
                    item.item_id,
                    call.snapshot_id,
                )
            )
        else:
            raise ValueError("reviewer check has an unsupported kind")
    return evidence


def evidence_by_item(
    evidence: Sequence[Evidence],
) -> dict[str, list[dict[str, Any]]]:
    """Group validated evidence payloads by candidate ID."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in evidence:
        grouped.setdefault(record.item_id, []).append(copy.deepcopy(record.payload))
    return grouped
