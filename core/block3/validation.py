"""Validation and normalization for the Block 3 dialogue analysis stage.

The public boundary is JSON-only.  Everything in this module raises
``ValueError`` for malformed data; callers (the CLI adapter) translate that
into a non-zero exit instead of emitting a success report.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Final, NoReturn

Span = tuple[int, int]
JSONScalar = str | int | float | bool | None

SPEAKERS: Final[frozenset[str]] = frozenset({"operator", "customer", "unknown"})
ANALYST_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"logical", "empathy", "recommendation"}
)
FACT_CATEGORIES: Final[frozenset[str]] = frozenset({"factual"})
DECISION_STATUSES: Final[frozenset[str]] = frozenset({"accept", "dismiss", "pending"})
REQUEST_ROLES: Final[frozenset[str]] = frozenset({"analyst", "factchecker"})
CHECK_KINDS: Final[frozenset[str]] = frozenset({"policy", "fact"})


def _fail(path: str, detail: str) -> NoReturn:
    raise ValueError(f"{path}: {detail}")


def expect_object(value: Any, path: str) -> dict[str, Any]:
    """Return a JSON object or fail with a path-only error."""
    if not isinstance(value, dict):
        _fail(path, "must be a JSON object")
    return value


def expect_array(value: Any, path: str) -> list[Any]:
    """Return a JSON array or fail with a path-only error."""
    if not isinstance(value, list):
        _fail(path, "must be a JSON array")
    return value


def expect_string(value: Any, path: str, *, nonempty: bool = False) -> str:
    """Return a string, optionally requiring non-whitespace content."""
    if not isinstance(value, str):
        _fail(path, "must be a string")
    if nonempty and not value.strip():
        _fail(path, "must be a nonempty string")
    return value


def expect_integer(value: Any, path: str) -> int:
    """Return an integer while rejecting JSON booleans."""
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(path, "must be an integer")
    return value


def copy_without_evidence(raw: dict[str, Any]) -> dict[str, Any]:
    """Copy model data while dropping any model-supplied evidence field."""
    cleaned = {key: value for key, value in raw.items() if key != "evidence"}
    return copy.deepcopy(cleaned)


def require_field(container: dict[str, Any], key: str, path: str) -> Any:
    """Return a required key from a JSON object."""
    if key not in container:
        _fail(f"{path}.{key}", "is required")
    return container[key]


def _json_scalar(value: Any, path: str) -> JSONScalar:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            _fail(path, "must be a finite JSON number")
        return value
    _fail(path, "must be a JSON scalar")


@dataclass(frozen=True)
class Condition:
    value: JSONScalar
    source: str


@dataclass(frozen=True)
class Word:
    word_id: int
    text: str
    speaker: str
    start_ms: int
    end_ms: int
    raw: dict[str, Any]


@dataclass(frozen=True)
class CallData:
    raw: dict[str, Any]
    words: tuple[Word, ...]
    word_ids: frozenset[int]
    words_by_id: dict[int, Word]
    policy_version: str
    policy_prompt: str
    snapshot_id: str
    conditions: dict[str, Condition]


@dataclass(frozen=True)
class Item:
    item_id: str
    role: str
    category: str
    spans: tuple[Span, ...]
    comment: str
    action: str
    policy_question: str | None
    claim: str | None
    conditions: dict[str, Condition]
    raw: dict[str, Any]


def parse_conditions(value: Any, path: str) -> dict[str, Condition]:
    """Validate ``{name: {value, source}}`` condition provenance."""
    container = expect_object(value, path)
    conditions: dict[str, Condition] = {}
    for raw_name, raw_condition in container.items():
        name = expect_string(raw_name, f"{path} key", nonempty=True)
        if name in conditions:
            _fail(path, "duplicate condition key")
        condition = expect_object(raw_condition, f"{path}[{name!r}]")
        value_path = f"{path}[{name!r}].value"
        scalar = _json_scalar(require_field(condition, "value", value_path), value_path)
        source_path = f"{path}[{name!r}].source"
        source = expect_string(
            require_field(condition, "source", source_path),
            source_path,
            nonempty=True,
        )
        conditions[name] = Condition(value=scalar, source=source)
    return conditions


def parse_call(call: Any) -> CallData:
    """Validate the caller-supplied call and preserve it unchanged."""
    container = expect_object(call, "call")

    raw_words = expect_array(require_field(container, "words", "call"), "call.words")
    if not raw_words:
        _fail("call.words", "must be nonempty")

    words: list[Word] = []
    word_ids: set[int] = set()
    previous_id = -1
    for index, raw_word in enumerate(raw_words):
        path = f"call.words[{index}]"
        word = expect_object(raw_word, path)
        word_id = expect_integer(require_field(word, "id", path), f"{path}.id")
        if word_id < 0:
            _fail(f"{path}.id", "must be nonnegative")
        if word_id <= previous_id:
            _fail(f"{path}.id", "must be unique and strictly increasing")
        previous_id = word_id

        text = expect_string(require_field(word, "text", path), f"{path}.text")
        speaker = expect_string(
            require_field(word, "speaker", path), f"{path}.speaker", nonempty=True
        )
        if speaker not in SPEAKERS:
            _fail(f"{path}.speaker", "must be operator, customer or unknown")
        start_ms = expect_integer(
            require_field(word, "start_ms", path), f"{path}.start_ms"
        )
        end_ms = expect_integer(require_field(word, "end_ms", path), f"{path}.end_ms")
        if start_ms < 0 or start_ms >= end_ms:
            _fail(path, "requires 0 <= start_ms < end_ms")

        words.append(
            Word(
                word_id=word_id,
                text=text,
                speaker=speaker,
                start_ms=start_ms,
                end_ms=end_ms,
                raw=copy.deepcopy(word),
            )
        )
        word_ids.add(word_id)

    policy_version = expect_string(
        require_field(container, "policy_version", "call"),
        "call.policy_version",
        nonempty=True,
    )
    policy_prompt = expect_string(
        require_field(container, "policy_prompt", "call"),
        "call.policy_prompt",
        nonempty=True,
    )
    snapshot_id = expect_string(
        require_field(container, "snapshot_id", "call"),
        "call.snapshot_id",
        nonempty=True,
    )
    conditions = parse_conditions(
        require_field(container, "conditions", "call"), "call.conditions"
    )

    return CallData(
        raw=copy.deepcopy(container),
        words=tuple(words),
        word_ids=frozenset(word_ids),
        words_by_id={word.word_id: word for word in words},
        policy_version=policy_version,
        policy_prompt=policy_prompt,
        snapshot_id=snapshot_id,
        conditions=conditions,
    )


def parse_spans(
    value: Any,
    call: CallData,
    path: str,
    *,
    require_operator: bool = False,
) -> tuple[Span, ...]:
    """Validate inclusive word-ID spans against the pinned call."""
    raw_spans = expect_array(value, path)
    if not raw_spans:
        _fail(path, "must be nonempty")

    spans: list[Span] = []
    for index, raw_span in enumerate(raw_spans):
        span_path = f"{path}[{index}]"
        if not isinstance(raw_span, (list, tuple)) or len(raw_span) != 2:
            _fail(span_path, "must be a pair of word IDs")
        start = expect_integer(raw_span[0], f"{span_path}[0]")
        end = expect_integer(raw_span[1], f"{span_path}[1]")
        if start not in call.word_ids:
            _fail(f"{span_path}[0]", "must reference an existing word ID")
        if end not in call.word_ids:
            _fail(f"{span_path}[1]", "must reference an existing word ID")
        if start > end:
            _fail(span_path, "must be ordered with first <= last")
        spans.append((start, end))

    if require_operator:
        includes_operator = any(
            word.speaker == "operator"
            and any(start <= word.word_id <= end for start, end in spans)
            for word in call.words
        )
        if not includes_operator:
            _fail(path, "factual spans must include operator speech")

    return tuple(spans)


def parse_worker_items(
    role: str,
    payload: Any,
    call: CallData,
    existing_ids: set[str],
) -> list[Item]:
    """Validate one worker response and enforce globally fresh item IDs."""
    if role not in REQUEST_ROLES:
        _fail("role", "must be analyst or factchecker")
    container = expect_object(payload, f"ask({role!r})")
    raw_items = expect_array(
        require_field(container, "items", f"ask({role!r})"),
        f"ask({role!r}).items",
    )

    allowed_categories = ANALYST_CATEGORIES if role == "analyst" else FACT_CATEGORIES
    seen_ids = set(existing_ids)
    items: list[Item] = []
    for index, raw_item in enumerate(raw_items):
        path = f"ask({role!r}).items[{index}]"
        item = expect_object(raw_item, path)
        item_id = expect_string(
            require_field(item, "id", path), f"{path}.id", nonempty=True
        )
        if item_id in seen_ids:
            _fail(f"{path}.id", "must be unique across roles and rounds")

        category = expect_string(
            require_field(item, "category", path), f"{path}.category", nonempty=True
        )
        if category not in allowed_categories:
            _fail(f"{path}.category", f"is not valid for role {role}")

        spans = parse_spans(
            require_field(item, "spans", path),
            call,
            f"{path}.spans",
            require_operator=category == "factual",
        )
        comment = expect_string(
            require_field(item, "comment", path), f"{path}.comment", nonempty=True
        )
        action = expect_string(
            require_field(item, "action", path), f"{path}.action", nonempty=True
        )

        policy_question: str | None = None
        if "policy_question" in item and item["policy_question"] is not None:
            policy_question = expect_string(
                item["policy_question"], f"{path}.policy_question", nonempty=True
            )

        claim: str | None = None
        if category == "factual":
            claim = expect_string(
                require_field(item, "claim", path), f"{path}.claim", nonempty=True
            )
        elif "claim" in item and item["claim"] is not None:
            claim = expect_string(item["claim"], f"{path}.claim", nonempty=True)

        conditions: dict[str, Condition] = {}
        if "conditions" in item and item["conditions"] is not None:
            conditions = parse_conditions(item["conditions"], f"{path}.conditions")

        items.append(
            Item(
                item_id=item_id,
                role=role,
                category=category,
                spans=spans,
                comment=comment,
                action=action,
                policy_question=policy_question,
                claim=claim,
                conditions=conditions,
                raw=copy_without_evidence(item),
            )
        )
        seen_ids.add(item_id)

    return items


def _same_scalar(first: JSONScalar, second: JSONScalar) -> bool:
    """Compare JSON scalars strictly, so bool never equals int and int != float."""
    return type(first) is type(second) and first == second


def merge_conditions(
    caller: dict[str, Condition],
    proposed: dict[str, Condition],
) -> dict[str, dict[str, Any]]:
    """Augment caller provenance without overwriting it.

    New names are added with their proposed source.  An existing caller name
    must match both its complete value and its provenance source; any
    difference is a conflict, not an implicit override.
    """
    merged: dict[str, dict[str, Any]] = {
        name: {"value": condition.value, "source": condition.source}
        for name, condition in caller.items()
    }
    for name, condition in proposed.items():
        if name not in merged:
            merged[name] = {"value": condition.value, "source": condition.source}
            continue
        if not _same_scalar(merged[name]["value"], condition.value) or (
            merged[name]["source"] != condition.source
        ):
            _fail("conditions", f"conflicting value or provenance for {name!r}")
    return merged
