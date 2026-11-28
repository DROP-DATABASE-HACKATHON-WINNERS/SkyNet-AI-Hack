"""Block 3 orchestration: parallel analysis, bounded review, publication."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from core.block3.evidence import (
    Evidence,
    Lookup,
    collect_automatic_evidence,
    collect_reviewer_check_evidence,
)
from core.block3.review import (
    Decision,
    Request,
    build_report,
    build_reviewer_payload,
    build_round_record,
    parse_review_turn,
)
from core.block3.validation import CallData, Item, parse_call, parse_worker_items

Ask = Callable[[str, dict[str, Any]], Awaitable[Any]]

ROLES: tuple[str, str] = ("analyst", "factchecker")
MAX_REVIEW_ROUNDS = 3


def _require_callable(value: Any, name: str) -> None:
    if not callable(value):
        raise TypeError(f"{name} must be callable")


def _worker_payload(
    call: CallData,
    feedback: Sequence[dict[str, Any]],
    existing_ids: Sequence[str],
    round_number: int,
) -> dict[str, Any]:
    """Full pinned call plus role-targeted feedback and revision context."""
    return {
        "call": copy.deepcopy(call.raw),
        "feedback": copy.deepcopy(list(feedback)),
        "existing_ids": list(existing_ids),
        "round": round_number,
    }


def _store_evidence(
    records: Sequence[Evidence],
    grouped: dict[str, list[dict[str, Any]]],
) -> None:
    for record in records:
        grouped.setdefault(record.item_id, []).append(copy.deepcopy(record.payload))


async def _gather_workers(
    awaitables: Sequence[Awaitable[Any]],
) -> list[Any]:
    """Run workers together, cancelling and awaiting siblings on failure."""
    tasks: list[asyncio.Future[Any]] = []
    try:
        for awaitable in awaitables:
            tasks.append(asyncio.ensure_future(awaitable))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    if not tasks:
        return []
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def analyze(
    call: Any,
    *,
    ask: Ask,
    policy: Lookup,
    fact: Lookup,
) -> dict[str, Any]:
    """Analyze one dialogue call and return a serializable supervisor report.

    ``ask`` is the model boundary for analyst/factchecker/reviewer roles;
    ``policy`` and ``fact`` are injected authoritative lookups.  Model data is
    validated strictly, tool failures become unavailable evidence, and
    cancellation is never converted into a result.
    """
    call_data = parse_call(call)
    _require_callable(ask, "ask")
    candidates: dict[str, Item] = {}
    items: list[Item] = []
    evidence: dict[str, list[dict[str, Any]]] = {}
    history: list[dict[str, Any]] = []
    feedback: dict[str, list[dict[str, Any]]] = {
        "analyst": [],
        "factchecker": [],
    }
    final_decisions: tuple[Decision, ...] = ()
    final_requests: tuple[Request, ...] = ()
    final_round = 0

    for round_number in range(1, MAX_REVIEW_ROUNDS + 1):
        roles = (
            ROLES
            if round_number == 1
            else tuple(role for role in ROLES if feedback[role])
        )
        if not roles:
            break

        payloads = [
            _worker_payload(
                call_data,
                feedback[role],
                sorted(candidates),
                round_number,
            )
            for role in roles
        ]
        results = await _gather_workers(
            [ask(role, payload) for role, payload in zip(roles, payloads)]
        )

        round_items: list[Item] = []
        for role, result in zip(roles, results):
            for item in parse_worker_items(
                role,
                result,
                call_data,
                set(candidates),
            ):
                candidates[item.item_id] = item
                items.append(item)
                round_items.append(item)

        automatic_evidence = await collect_automatic_evidence(
            round_items, call_data, policy, fact
        )
        _store_evidence(automatic_evidence, evidence)

        round_checks = []
        checks_used = False
        while True:
            reviewer_payload = build_reviewer_payload(
                call_data,
                items,
                evidence,
                history,
                round_number,
                checks_available=not checks_used,
            )
            reviewer_reply = await ask("reviewer", reviewer_payload)
            turn = parse_review_turn(
                reviewer_reply,
                call_data,
                candidates,
                allow_checks=not checks_used,
            )
            if turn.checks:
                checks_used = True
                round_checks.extend(turn.checks)
                check_evidence = await collect_reviewer_check_evidence(
                    turn.checks,
                    call_data,
                    candidates,
                    policy,
                    fact,
                )
                _store_evidence(check_evidence, evidence)
                continue
            final_decisions = turn.decisions
            final_requests = turn.requests
            break

        history.append(
            build_round_record(
                round_number,
                items,
                evidence,
                final_decisions,
                final_requests,
                round_checks,
            )
        )
        final_round = round_number
        if not final_requests:
            break

        feedback = {"analyst": [], "factchecker": []}
        for request in final_requests:
            feedback[request.role].append(copy.deepcopy(request.raw))

    return build_report(
        call_data,
        history,
        items,
        evidence,
        final_decisions,
        final_requests,
        include_pending_requests=(
            final_round == MAX_REVIEW_ROUNDS and bool(final_requests)
        ),
    )
