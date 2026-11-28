"""Strict wire validation without echoing caller or model data in errors."""

import json
import math
import unicodedata
from typing import Any


class InvalidData(ValueError):
    """An invalid JSON document or contract value (no raw data in the message)."""


def _reject_constant(value: str) -> Any:
    raise InvalidData("Invalid JSON")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InvalidData("Invalid JSON")
        result[key] = value
    return result


def valid_json_tree(value: Any) -> None:
    """Reject non-JSON values and unpaired surrogates, including in metadata."""
    if isinstance(value, str):
        if any(unicodedata.category(char) == "Cs" for char in value):
            raise InvalidData("Invalid JSON")
    elif isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise InvalidData("Invalid JSON")
            valid_json_tree(key)
            valid_json_tree(child)
    elif isinstance(value, list):
        for child in value:
            valid_json_tree(child)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidData("Invalid JSON")
    elif value is not None and type(value) not in (int, bool):
        raise InvalidData("Invalid JSON")


def json_object(raw: str | bytes) -> dict[str, Any]:
    try:
        # Decode explicitly: the HTTP contract is UTF-8, not UTF-16/32 sniffing.
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        value = json.loads(
            text, parse_constant=_reject_constant, object_pairs_hook=_object
        )
        valid_json_tree(value)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise InvalidData("Invalid JSON") from None
    if not isinstance(value, dict):
        raise InvalidData("Expected an object")
    return value


def nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def has_controls(text: str) -> bool:
    return any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in text
    )


def token(value: Any) -> bool:
    return (
        nonblank(value)
        and not has_controls(value)
        and not any(char.isspace() or char == ":" for char in value)
    )


def rule_text(value: Any) -> bool:
    return nonblank(value) and not has_controls(value)


def normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def validate_request(body: dict[str, Any], *, feedback: bool) -> dict[str, Any]:
    """Validate structure first; stored-policy pin comparisons happen separately."""
    call = body.get("call")
    if not isinstance(call, dict) or not nonblank(body.get("policy_version")):
        raise InvalidData("Invalid request")
    if not all(
        nonblank(call.get(field))
        for field in ("policy_version", "policy_prompt", "snapshot_id")
    ) or not isinstance(call.get("conditions"), dict):
        raise InvalidData("Invalid call")
    words = call.get("words")
    if not isinstance(words, list) or not words:
        raise InvalidData("Invalid words")
    ids: set[int] = set()
    previous = -1
    for word in words:
        if not isinstance(word, dict):
            raise InvalidData("Invalid word")
        identifier = word.get("id")
        start, end = word.get("start_ms"), word.get("end_ms")
        if (
            type(identifier) is not int
            or identifier < 0
            or identifier <= previous
            or not isinstance(word.get("text"), str)
            or word.get("speaker") not in ("operator", "customer", "unknown")
            or type(start) is not int
            or type(end) is not int
            or not 0 <= start < end
        ):
            raise InvalidData("Invalid word")
        ids.add(identifier)
        previous = identifier
    if feedback:
        if not nonblank(body.get("finding")) or not nonblank(body.get("comment")):
            raise InvalidData("Invalid feedback")
    else:
        spans = body.get("spans")
        if (
            not nonblank(body.get("question"))
            or not isinstance(spans, list)
            or not spans
        ):
            raise InvalidData("Invalid question or spans")
        for span in spans:
            if (
                not isinstance(span, list)
                or len(span) != 2
                or any(type(item) is not int for item in span)
                or span[0] not in ids
                or span[1] not in ids
                or span[0] > span[1]
            ):
                raise InvalidData("Invalid spans")
    return call


def validate_edit(
    result: Any, rules: list[dict[str, str]]
) -> tuple[str, str | None, str]:
    if not isinstance(result, dict) or set(result) != {"op", "target", "text"}:
        raise InvalidData("Invalid editor response")
    op, target, text = result["op"], result["target"], result["text"]
    if op == "no_change" and target is None and text == "":
        return op, None, ""
    if op not in ("add", "refine") or not rule_text(text):
        raise InvalidData("Invalid editor response")
    if (op == "add" and target is not None) or (
        op == "refine"
        and (not isinstance(target, str) or target not in {r["id"] for r in rules})
    ):
        raise InvalidData("Invalid editor response")
    text = text.strip()
    label, separator, remainder = text.partition(":")
    if separator and token(label):
        # A label never assigns an identity, including on add.
        text = remainder.strip()
    if not rule_text(text):
        raise InvalidData("Invalid editor response")
    return op, target, text


def validate_verdict(
    result: Any, version: str, rules: list[dict[str, str]]
) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise InvalidData("Invalid checker response")
    verdict, reason, rule = (
        result.get("verdict"),
        result.get("reason"),
        result.get("rule"),
    )
    if (
        verdict not in ("compliant", "noncompliant", "insufficient")
        or not nonblank(reason)
        or result.get("policy_version") != version
        or (rule is not None and not isinstance(rule, str))
    ):
        raise InvalidData("Invalid checker response")
    known = {item["id"] for item in rules}
    if (rule is not None and rule not in known) or (
        verdict != "insufficient" and rule is None
    ):
        raise InvalidData("Invalid checker response")
    # Deliberately discard extra model fields; never leak the raw response.
    return {
        "verdict": verdict,
        "reason": reason,
        "rule": rule,
        "policy_version": version,
    }
