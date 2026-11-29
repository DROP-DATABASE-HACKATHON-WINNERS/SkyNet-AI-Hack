"""Single-attempt B7 adapter through the shared production GLM budget."""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

ENDPOINT = "https://routerai.ru/api/v1/chat/completions"
MODEL = "z-ai/glm-5.3-flash"
TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 1_048_576
UNAVAILABLE = "Сервис генерации обратной связи недоступен."


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _constant(value: str) -> Any:
    raise ValueError("Nonfinite JSON number")


def _float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Nonfinite JSON number")
    return number


def strict_json(value: str) -> Any:
    """Reject duplicate keys, NaN/Infinity, overflow and trailing content."""
    return json.loads(
        value, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_float
    )


def ask_routerai(system: str, data: dict[str, Any]) -> dict[str, Any]:
    """Never bypass the budget, retry, or leak underlying provider exceptions."""
    try:
        from core.glm_budget import complete

        envelope = asyncio.run(complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(
                    data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                )},
            ],
            json_mode=True,
            max_tokens=1800,
        ))
        choices = envelope["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("Provider choices")
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("Incomplete generation")
        message = choice["message"]
        if message.get("tool_calls") or message.get("function_call") or message.get("refusal"):
            raise ValueError("Provider message")
        content = message["content"]
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise ValueError("Provider size or content")
        result = strict_json(content)
        if not isinstance(result, dict):
            raise TypeError("Provider result")
        return result
    except Exception:  # noqa: BLE001, S110 - no provider text, even in exception context/logs
        pass
    raise RuntimeError(UNAVAILABLE)
