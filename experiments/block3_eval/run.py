"""Synthetic Block 3 evaluation, with explicit paid opt-in and no paid retries.

Run from the checkout::

    py -3.11 -B -m experiments.block3_eval.run --live --key-file KEY_FILE \
        --ledger data/block3_eval/ledger.jsonl --out data/block3_eval/run.json

Repeat --case ID to select cases; --include-report retains successful synthetic
reports for manual inspection. Gold is used only locally, after analyze().
Findings match iff categories agree and the union of inclusive word spans has
both word precision AND recall >= 0.8. Count actual transcript word IDs, not gaps
between IDs. Maximum cardinality bipartite matching prevents duplicate credit.
Recommendations must fit wholly inside one allowed range, at most one per range;
allowed ranges are permissions, not required findings (no recommendation FN).

Exit 0 means every selected case returned without pending work, NOT perfect
accuracy. Exit 1 means failed/pending/not-run work; exit 2 is CLI misuse. Every
checkpoint includes the entire selected denominator, even before the first call.
Failed/not-run cases contribute their gold as FN to end-to-end finding counts.
These are small synthetic localization checks, not semantic/production accuracy,
quality-of-remedy checks, or a substitute for inspecting the report manually.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.block3 import analyze
from core.block3.validation import parse_call

from .live import LiveError, LiveSession

DATA_ROOT = Path(__file__).resolve().parents[2] / "data"
FINDING_CATEGORIES = {"logical", "empathy", "factual"}
LIMITATIONS = [
    "Synthetic cases only; no production accuracy or semantic correctness claim.",
    "Findings: same category, >=80% word precision and recall, maximum matching.",
    "Recommendations: containment in allowed ranges, one-to-one; no required FN.",
    "Missing allowed_recommendations means unscored, not automatically allowed.",
    "Pending is not accepted; failed/not-run gold counts as FN end-to-end.",
    "Empty precision/recall denominators are null, never a fabricated perfect score.",
    "Full reports are optional synthetic model text; review manually before sharing.",
    "No paid retries; accounting/budget uncertainty stops further model calls.",
]


def _word_set(spans: Any, word_ids: set[int]) -> set[int]:
    if not isinstance(spans, list) or not spans:
        raise ValueError("Invalid spans")
    result: set[int] = set()
    for pair in spans:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(value) is not int for value in pair)
            or pair[0] not in word_ids
            or pair[1] not in word_ids
            or pair[0] > pair[1]
        ):
            raise ValueError("Invalid span endpoints")
        result.update(word for word in word_ids if pair[0] <= word <= pair[1])
    return result


def _maximum_matching(edges: list[list[int]]) -> list[dict[str, int]]:
    """Deterministic augmenting paths, not order-dependent greedy assignment."""
    owners: dict[int, int] = {}

    def augment(prediction: int, visited: set[int]) -> bool:
        for expected in edges[prediction]:
            if expected in visited:
                continue
            visited.add(expected)
            if expected not in owners or augment(owners[expected], visited):
                owners[expected] = prediction
                return True
        return False

    for prediction in range(len(edges)):
        augment(prediction, set())
    return [
        {"prediction": prediction, "expected": expected}
        for expected, prediction in sorted(owners.items(), key=lambda pair: pair[1])
    ]


def _counts(tp: int, fp: int, fn: int) -> dict[str, Any]:
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
    }


def _require(condition: bool, message: str) -> None:
    """All malformed wire data is a recoverable ValueError, like core.block3."""
    if not condition:
        raise ValueError(message)


def score_findings(
    predictions: Any, expected: Any, word_ids: set[int]
) -> dict[str, Any]:
    def unpack(items: list[dict]) -> list[tuple[str, set[int]]]:
        _require(isinstance(items, list), "Invalid findings")
        result = []
        for item in items:
            if (
                not isinstance(item, dict)
                or item.get("category") not in FINDING_CATEGORIES
            ):
                raise ValueError("Invalid finding category")
            result.append((item["category"], _word_set(item.get("spans"), word_ids)))
        return result

    proposed, gold = unpack(predictions), unpack(expected)
    edges = []
    for category, words in proposed:
        edges.append(
            [
                index
                for index, (gold_category, gold_words) in enumerate(gold)
                if category == gold_category
                and 5 * len(words & gold_words) >= 4 * len(words)
                and 5 * len(words & gold_words) >= 4 * len(gold_words)
            ]
        )
    matches = _maximum_matching(edges)
    tp = len(matches)
    return {**_counts(tp, len(proposed) - tp, len(gold) - tp), "matches": matches}


def score_recommendations(
    predictions: Any, allowed: list | None, word_ids: set[int]
) -> dict[str, Any]:
    _require(isinstance(predictions, list), "Invalid recommendations")
    proposed = []
    for item in predictions:
        if not isinstance(item, dict) or item.get("category") != "recommendation":
            raise ValueError("Invalid recommendation category")
        proposed.append(_word_set(item.get("spans"), word_ids))
    if allowed is None:
        return {
            "scored": False,
            "total": len(proposed),
            "allowed": None,
            "unexpected": None,
        }
    _require(isinstance(allowed, list), "Invalid allowed recommendations")
    ranges = [_word_set([pair], word_ids) for pair in allowed]
    matches = _maximum_matching(
        [
            [index for index, words in enumerate(ranges) if span <= words]
            for span in proposed
        ]
    )
    return {
        "scored": True,
        "total": len(proposed),
        "allowed": len(matches),
        "unexpected": len(proposed) - len(matches),
        "matches": matches,
    }


def score_report(case: dict, report: dict) -> dict[str, Any]:
    _require(
        isinstance(report, dict) and isinstance(report.get("pending"), list),
        "Invalid report",
    )
    word_ids = {word["id"] for word in case["call"]["words"]}
    return {
        "findings": score_findings(report.get("findings"), case["expected"], word_ids),
        "recommendations": score_recommendations(
            report.get("recommendations"), case.get("allowed_recommendations"), word_ids
        ),
        "pending_count": len(report["pending"]),
    }


def _safe_error(error: BaseException, category: str | None = None) -> dict[str, str]:
    # Never persist str/repr, traceback, HTTP data, arbitrary exception class names,
    # or the path of a failed key/output/ledger operation.
    if isinstance(error, LiveError):
        name, default = "LiveError", "live_accounting_or_budget"
    elif isinstance(error, ValueError):
        name, default = "ValueError", "schema"
    elif isinstance(error, OSError):
        name, default = "OSError", "io"
    elif isinstance(error, KeyboardInterrupt):
        name, default = "KeyboardInterrupt", "interrupted"
    else:
        name, default = "Exception", "analysis"
    return {"type": name, "category": category or default}


def _usage(session: Any) -> dict:
    """Whitelist and validate accounting before using it to permit further calls."""
    raw = session.usage()
    if not isinstance(raw, dict) or type(raw.get("unresolved")) is not bool:
        raise ValueError("Invalid accounting")
    result: dict[str, Any] = {"unresolved": raw["unresolved"]}
    for group in ("totals", "delta"):
        result[group] = {}
        for key in (
            "rub",
            "requests",
            "settled_requests",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
        ):
            value = raw[group][key]
            if key == "rub":
                number = Decimal(value)
                if not number.is_finite() or number < 0:
                    raise ValueError("Invalid accounting")
                value = str(number)
            elif type(value) is not int or value < 0:
                raise ValueError("Invalid accounting")
            result[group][key] = value
    for key in (
        "charged_rub",
        "reserved_rub",
        "budget_used_rub",
        "remaining_rub",
        "key_usage_rub",
    ):
        value = raw.get(key)
        if value is None and key == "key_usage_rub":
            result[key] = None
            continue
        if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
            raise TypeError("Invalid numeric accounting")
        number = Decimal(value)
        if not number.is_finite() or number < 0:
            raise ValueError("Invalid accounting")
        result[key] = str(number)
    return result


class _GuardedAsk:
    """Serialize core's parallel workers; drain cancellation before reading usage.

    A cancelled asyncio.to_thread does not cancel the underlying paid request.
    Shield/drain it so no later case races unsettled billing. Any ask exception
    blocks this case's queued workers; LiveError also aborts the whole run.
    """

    def __init__(self, session: Any) -> None:
        self.session = session
        self.lock = asyncio.Lock()
        self.blocked = False

    async def __call__(self, role: str, payload: dict) -> dict:
        async with self.lock:
            if self.blocked:
                raise LiveError("Experiment call blocked")
            try:
                usage = _usage(self.session)
                if usage["unresolved"] or Decimal(usage["remaining_rub"]) <= 0:
                    raise LiveError("Experiment accounting blocks spending")
                task = asyncio.create_task(self.session.ask(role, payload))
                try:
                    return await asyncio.shield(task)
                except asyncio.CancelledError:
                    await asyncio.gather(task, return_exceptions=True)
                    raise
            except BaseException:
                self.blocked = True
                raise


def _refresh(document: dict) -> None:
    rows = document["cases"]
    statuses = ("completed", "pending", "failed", "not_run", "running")
    coverage: dict[str, Any] = {
        status: sum(row["status"] == status for row in rows) for status in statuses
    }
    coverage.update(
        selected=len(rows),
        attempted=len(rows) - coverage["not_run"],
        returned_reports=coverage["completed"] + coverage["pending"],
        completed_fraction=coverage["completed"] / len(rows),
    )
    totals = _counts(
        *(sum(row["findings"][key] for row in rows) for key in ("tp", "fp", "fn"))
    )
    recommendations = {
        "scored_cases": sum(
            row["recommendations"] is not None and row["recommendations"]["scored"]
            for row in rows
        ),
        "unscored_cases": sum(
            row["recommendations"] is not None and not row["recommendations"]["scored"]
            for row in rows
        ),
        "allowed": sum(
            (row["recommendations"] or {}).get("allowed") or 0 for row in rows
        ),
        "unexpected": sum(
            (row["recommendations"] or {}).get("unexpected") or 0 for row in rows
        ),
    }
    document["coverage"] = coverage
    document["aggregate"] = {"findings": totals, "recommendations": recommendations}


def _persist(out: Path, document: dict, *, initial: bool = False) -> None:
    _refresh(document)
    encoded = json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if initial:
        with out.open("x", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=out.parent,
            prefix=".block3-eval-",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, out)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def run_cases(
    cases: list[dict],
    make_tools: Any,
    session: Any,
    out: Path,
    *,
    include_report: bool = False,
) -> dict:
    """Run the real core with injected transport/tools; no gold in ask payloads."""
    document: dict[str, Any] = {
        "schema_version": 1,
        "status": "running",
        "limitations": LIMITATIONS,
        "cases": [
            {
                "number": index + 1,
                "id": case["id"],
                "status": "not_run",
                "findings": {**_counts(0, 0, len(case["expected"])), "matches": []},
                "recommendations": None,
                "pending_count": None,
            }
            for index, case in enumerate(cases)
        ],
    }
    _persist(out, document, initial=True)
    try:
        with session:
            for case, row in zip(cases, document["cases"]):
                document["usage"] = before = _usage(session)
                if before["unresolved"] or Decimal(before["remaining_rub"]) <= 0:
                    document["status"] = "aborted"
                    document["error"] = {
                        "type": "LiveError",
                        "category": "unresolved_or_budget",
                    }
                    break
                row["status"] = "running"
                row["usage_before"] = before
                _persist(out, document)
                failure = None
                try:
                    policy, fact = make_tools(case)
                    report = await analyze(
                        copy.deepcopy(case["call"]),
                        ask=_GuardedAsk(session),
                        policy=policy,
                        fact=fact,
                    )
                    scored = score_report(case, report)
                    if include_report:
                        # Ensure an unserializable report is a failure before publication.
                        json.dumps(report, ensure_ascii=False, allow_nan=False)
                    row.update(scored)
                    row["status"] = (
                        "pending" if scored["pending_count"] else "completed"
                    )
                    if include_report:
                        row["report"] = report
                except Exception as error:  # noqa: BLE001 - persist only safe diagnostics
                    failure = error
                    row["status"] = "failed"
                    row["error"] = _safe_error(error)
                after = _usage(session)
                row["usage_after"] = document["usage"] = after
                row["usage_delta"] = {
                    key: str(Decimal(value) - Decimal(before["totals"][key]))
                    if key == "rub"
                    else value - before["totals"][key]
                    for key, value in after["totals"].items()
                }
                abort = (
                    after["unresolved"]
                    or Decimal(after["remaining_rub"]) <= 0
                    or (
                        failure is not None
                        and (
                            isinstance(failure, LiveError)
                            or not isinstance(failure, ValueError)
                        )
                    )
                )
                if abort:
                    document["status"] = "aborted"
                    document["error"] = (
                        _safe_error(failure, "spending_stopped")
                        if failure
                        else {"type": "LiveError", "category": "unresolved_or_budget"}
                    )
                _persist(out, document)
                if abort:
                    break
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 - no raw traceback
        document["status"] = "aborted"
        document["error"] = _safe_error(error)
        for row in document["cases"]:
            if row["status"] == "running":
                row["status"] = "failed"
                row["error"] = _safe_error(error)
    if document["status"] != "aborted":
        document["status"] = (
            "incomplete"
            if any(row["status"] != "completed" for row in document["cases"])
            else "complete"
        )
    _persist(out, document)
    return document


def _select_cases(cases: Any, selected: list[str] | None) -> list[dict]:
    indexed = {}
    for case in cases:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", case["id"])
            or case["id"] in indexed
        ):
            raise ValueError("Invalid or duplicate case ID")
        indexed[case["id"]] = case
    ids = list(indexed) if selected is None else list(dict.fromkeys(selected))
    if not ids or any(case_id not in indexed for case_id in ids):
        raise ValueError("Empty or unknown case selection")
    result = [indexed[case_id] for case_id in ids]
    for case in result:
        parse_call(case["call"])
        score_report(case, {"findings": [], "recommendations": [], "pending": []})
    return result


def _paths(out: Path, ledger: Path, key_file: Path) -> tuple[Path, Path]:
    root = DATA_ROOT.absolute()
    if root.resolve() != root:
        raise ValueError("Data path must not be redirected")
    paths = [out.absolute(), ledger.absolute()]
    for path in paths:
        if not path.resolve().is_relative_to(root) or path.resolve() == root:
            raise ValueError("Artifacts must be under ignored data directory")
        if path.is_symlink():
            raise ValueError("Artifact must not be a symlink")
    if len({paths[0].resolve(), paths[1].resolve(), key_file.resolve()}) != 3:
        raise ValueError("Key and artifact paths must differ")
    for left, right in (
        (paths[0], paths[1]),
        (paths[0], key_file),
        (paths[1], key_file),
    ):
        if left.exists() and right.exists() and left.samefile(right):
            raise ValueError("Key and artifacts must not alias")
    paths = [path.resolve() for path in paths]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
    return paths[0], paths[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Explicitly authorize paid calls; no retries",
    )
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument(
        "--ledger",
        type=Path,
        required=True,
        help="Cumulative accounting ledger under data/",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="New JSON checkpoint under data/ (never overwrite an existing run)",
    )
    parser.add_argument(
        "--case",
        action="append",
        dest="cases",
        help="Select case ID; repeatable, preserves requested order",
    )
    parser.add_argument(
        "--include-report",
        action="store_true",
        help="Include full synthetic reports for manual review",
    )
    args = parser.parse_args(argv)
    if not args.live:
        parser.error("Paid evaluation requires explicit --live")
    try:
        from .cases import CASES, make_tools

        cases = _select_cases(CASES, args.cases)
        out, ledger = _paths(args.out, args.ledger, args.key_file)
        document = asyncio.run(
            run_cases(
                cases,
                make_tools,
                LiveSession(ledger=ledger, key_file=args.key_file),
                out,
                include_report=args.include_report,
            )
        )
        summary = {key: document[key] for key in ("status", "coverage", "aggregate")}
        summary["cases"] = [
            {
                key: row[key]
                for key in (
                    "number",
                    "id",
                    "status",
                    "findings",
                    "recommendations",
                    "pending_count",
                )
            }
            for row in document["cases"]
        ]
        print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
        return 0 if document["status"] == "complete" else 1
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 - CLI secret boundary
        print(
            json.dumps(
                {"status": "aborted", "error": _safe_error(error)}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
