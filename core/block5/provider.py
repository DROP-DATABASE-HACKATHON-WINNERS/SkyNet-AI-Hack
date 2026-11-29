"""Budgeted GLM fact verification over one complete, pinned markdown snapshot.

The provider rejects oversized requests explicitly; it never selects excerpts or
silently truncates the snapshot (which could hide conflicting evidence).
"""

import asyncio
import hashlib
import json

from .schemas import ServiceError, decode_json

ROUTERAI_URL = "https://routerai.ru/api/v1/chat/completions"
MODEL = "z-ai/glm-5.3-flash"
MAX_RESPONSE_BYTES = 65536
MAX_OUTPUT_TOKENS = 1024
# Conservative UTF-8 input bound, independent of the API's larger context limit.
MAX_REQUEST_BYTES = 48_000


async def ask_routerai(messages: list[dict[str, str]]) -> dict:
    try:
        if (
            not isinstance(messages, list)
            or len(messages) != 3
            or [row.get("role") for row in messages] != ["system", "user", "user"]
            or any(not isinstance(row.get("content"), str) for row in messages)
        ):
            raise ServiceError(422, "Invalid fact provider messages")
        encoded = json.dumps(
            messages, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
        if len(encoded) > MAX_REQUEST_BYTES:
            raise ServiceError(413, "Whole snapshot exceeds fact provider request budget")
        question = decode_json(messages[1]["content"])
        snapshot = messages[2]["content"].encode("utf-8")
        if (
            not isinstance(question, dict)
            or hashlib.sha256(snapshot).hexdigest() != question.get("snapshot_id")
        ):
            raise ServiceError(422, "Fact snapshot pin mismatch")
        from core.glm_budget import complete

        envelope = await complete(
            messages, json_mode=True, max_tokens=MAX_OUTPUT_TOKENS,
        )
        choices = envelope["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("Invalid choices")
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("Incomplete response")
        message = choice["message"]
        if message.get("tool_calls") or message.get("function_call") or message.get("refusal"):
            raise ValueError("Invalid message")
        content = message["content"]
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise ValueError("Invalid content")
        verdict = decode_json(content)
        if not isinstance(verdict, dict):
            raise TypeError("Invalid verdict")
        return verdict
    except (TimeoutError, asyncio.TimeoutError):
        raise ServiceError(504, "Fact provider timed out") from None
    except ServiceError:
        raise
    except Exception:  # noqa: BLE001 - never expose provider data or credentials
        raise ServiceError(502, "Invalid fact provider response") from None
