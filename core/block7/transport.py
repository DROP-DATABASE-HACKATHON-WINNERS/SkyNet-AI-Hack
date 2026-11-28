"""Bounded, single-attempt RouterAI adapter. No logging or configurable endpoint."""

from __future__ import annotations

import json
import math
import os
from typing import Any
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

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


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def ask_routerai(system: str, data: dict[str, Any]) -> dict[str, Any]:
    """Read the key at call time; never include underlying errors in the exception."""
    try:
        key = os.environ.get("ROUTERAI_API_KEY", "").strip()
        if not key:
            raise ValueError("Missing key")
        body = json.dumps(
            {
                "model": MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": json.dumps(
                            data, ensure_ascii=False, allow_nan=False
                        ),
                    },
                ],
                "response_format": {"type": "json_object"},
            },
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        request = Request(
            ENDPOINT,
            data=body,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        # Disable environment proxies as well as redirects; never retry a request.
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            if response.status != 200:
                raise ValueError("Provider status")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Provider size")
        envelope = strict_json(raw.decode("utf-8"))
        if not isinstance(envelope, dict):
            raise ValueError("Provider envelope")
        choices = envelope.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("Provider choices")
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            raise ValueError("Incomplete generation")
        message = choice.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ValueError("Provider message")
        result = strict_json(message["content"])
        if not isinstance(result, dict):
            raise ValueError("Provider result")
        return result
    except Exception:
        pass
    # Raise outside the handler, so even __context__ cannot leak provider content.
    raise RuntimeError(UNAVAILABLE)
