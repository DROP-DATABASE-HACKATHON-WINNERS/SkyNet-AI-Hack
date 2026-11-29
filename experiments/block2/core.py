"""Block 2 votes; invalid inputs raise TypeError/ValueError, None is abstention.

Text exchange: {"id": target_id, "text_score": -1 | -.5 | 0 | .5 | 1 | null,
"basis": "explicit" | "contextual" | "factual" | "unclear", "quote": str | null}.
Signed votes require explicit/contextual evidence, zero factual evidence, null an
unclear basis. A non-null score requires a nonblank verbatim target substring.
No ASR, training, online model calls, or speaker-isolation guarantees.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from numbers import Real
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    FloatArray = NDArray[np.float16 | np.float32 | np.float64 | np.longdouble]

TEXT_SCORES = (-1, -0.5, 0, 0.5, 1)


def _dictionary(value: object) -> Mapping[object, object]:
    if not isinstance(value, dict):
        raise TypeError("expected a dictionary")
    return cast("Mapping[object, object]", value)


def _string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    return value


def _routing_flags(*values: object) -> None:
    if not all(isinstance(value, bool) for value in values):
        raise TypeError("routing flags must be bool")


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise TypeError(f"{name} must be a finite number, not bool")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def audio_vote(scores: dict[str, float]) -> int | None:
    """Top >= .70 and margin >= .20; sad/other winning labels abstain.

    Each score must be in [0, 1]; scores need not sum to one. A singleton
    distribution has a zero runner-up. Label names are case-sensitive.
    """
    validated = _dictionary(scores)
    if not validated:
        raise ValueError("scores must be a nonempty label-to-score dictionary")
    checked: list[tuple[float, str]] = []
    for key, value in validated.items():
        label = _string(key, "label")
        if not label.strip():
            raise ValueError("labels must be nonempty strings")
        score = _number(value, "audio score")
        if not 0 <= score <= 1:
            raise ValueError("each audio score must be in [0, 1]")
        checked.append((score, label))
    checked.sort(reverse=True)
    top, label = checked[0]
    runner_up = checked[1][0] if len(checked) > 1 else 0
    # Compare by addition so .70 versus .50 does not lose its inclusive margin.
    if top < 0.70 or top < runner_up + 0.20:
        return None
    return {"positive": 1, "angry": -1, "neutral": 0}.get(label)


def fuse(
    t: float | None, a: int | None, w: float = 0.70, delta: float = 1.5
) -> float | None:
    """Abstain on inclusive disagreement; signed audio alone has half weight."""
    w, delta = _number(w, "w"), _number(delta, "delta")
    if not 0 <= w <= 1 or delta <= 0:
        raise ValueError("w must be in [0, 1] and delta must be positive")
    if t is not None:
        t = _number(t, "text vote")
        if t not in TEXT_SCORES:
            raise ValueError("unsupported text vote")
    audio = None if a is None else _number(a, "audio vote")
    if audio is not None and audio not in (-1, 0, 1):
        raise ValueError("unsupported audio vote")
    if t is None:
        return audio / 2 if audio is not None and audio in (-1, 1) else None
    if audio is None:
        return t
    if abs(t - audio) >= delta:
        return None
    return w * t + (1 - w) * audio


def text_vote(target_id: str, text: str, row: Mapping[str, object]) -> float | None:
    """Validate one target-grounded text judgment without inferring sentiment."""
    target_id = _string(target_id, "target_id")
    text = _string(text, "text")
    validated = _dictionary(row)
    if not target_id.strip():
        raise ValueError("target_id must be a nonempty string")
    if validated.get("id") != target_id or "text_score" not in validated:
        raise ValueError("wrong target id or missing text_score")
    raw_score = validated["text_score"]
    basis = validated.get("basis")
    if raw_score is None:
        if basis != "unclear" or validated.get("quote") is not None:
            raise ValueError("null requires unclear basis and null quote")
        return None
    score = _number(raw_score, "text_score")
    if score not in TEXT_SCORES:
        raise ValueError("unsupported text_score")
    allowed = ("factual",) if score == 0 else ("explicit", "contextual")
    if basis not in allowed:
        raise ValueError("basis does not match text_score")
    quote = validated.get("quote")
    if not isinstance(quote, str) or not quote.strip() or quote not in text:
        raise ValueError("quote must be a nonblank verbatim target substring")
    return score


def route_audio(
    samples: object,
    role: str,
    *,
    mixed: bool,
    overlap: bool,
    attributed: bool | None = None,
) -> FloatArray | None:
    """Route float frames x channels, never perform diarization or separation.

    Separated stereo: operator=channel 0, customer=channel 1, even in overlap.
    Attributed mono/non-overlapping mixed audio is usable; mixed stereo without
    overlap is averaged. Attribution is a caller assertion, not measured here.
    """
    import numpy as np

    if (
        attributed is None
        or attributed is False
        or role not in ("operator", "customer")
    ):
        return None
    _routing_flags(mixed, overlap, attributed)
    if (
        not isinstance(samples, np.ndarray)
        or samples.ndim != 2
        or samples.shape[0] == 0
        or samples.shape[1] not in (1, 2)
        or not np.issubdtype(samples.dtype, np.floating)
        or not np.isfinite(samples).all()
    ):
        raise ValueError("expected finite float frames x one/two channels")
    routed = cast("FloatArray", samples)
    channels = cast("int", routed.shape[1])
    if overlap and (mixed or channels == 1):
        return None
    if channels == 1:
        return routed[:, 0].copy()
    if mixed:
        return cast("FloatArray", routed.mean(axis=1))
    return routed[:, 0 if role == "operator" else 1].copy()
