"""Strict, bounded wire formats and JSON decoding for Block 5."""

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class ServiceError(Exception):
    """An explicitly safe error message suitable for the internal API."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def decode_json(raw: str | bytes) -> object:
    """Reject duplicate keys and non-JSON numbers rather than interpreting them."""

    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def constant(value: str) -> None:
        raise ValueError("Non-finite JSON number")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


Text = Annotated[str, StringConstraints(min_length=1, max_length=16384)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Index = Annotated[int, Field(ge=0, le=2**63 - 1)]
Span = Annotated[list[Index], Field(min_length=2, max_length=2)]
Scalar = str | int | float | bool | None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Condition(StrictModel):
    value: Scalar
    source: Annotated[str, StringConstraints(min_length=1, max_length=2048)]

    @field_validator("value")
    @classmethod
    def bounded_value(cls, value: Scalar) -> Scalar:
        if isinstance(value, str) and len(value) > 8192:
            raise ValueError("Condition value too long")
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise ValueError("Condition integer out of range")
        return value

    @field_validator("source")
    @classmethod
    def source_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Blank source")
        return value


class FactRequest(StrictModel):
    claim: Text
    quote: Text
    spans: Annotated[list[Span], Field(min_length=1, max_length=128)]
    conditions: Annotated[dict[Name, Condition], Field(max_length=64)]
    snapshot_id: Annotated[
        str, StringConstraints(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)
    ]

    @field_validator("claim", "quote")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Blank text")
        return value

    @field_validator("spans")
    @classmethod
    def ordered_spans(cls, value: list[list[int]]) -> list[list[int]]:
        if any(end < start for start, end in value):
            raise ValueError("Reversed span")
        return value

    @field_validator("conditions")
    @classmethod
    def named_conditions(cls, value: dict[str, Condition]) -> dict[str, Condition]:
        if any(not name.strip() for name in value):
            raise ValueError("Blank condition name")
        return value


Reason = Annotated[str, StringConstraints(min_length=1, max_length=2048)]


class Verdict(StrictModel):
    verdict: Literal["yes", "no", "unknown"]
    reason: Reason
    evidence_id: (
        Annotated[str, StringConstraints(min_length=1, max_length=64)] | None
    ) = None
    evidence_quote: (
        Annotated[str, StringConstraints(min_length=1, max_length=8192)] | None
    ) = None

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Blank reason")
        return value
