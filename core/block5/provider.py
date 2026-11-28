"""Fixed RouterAI adapter: one bounded POST, no redirects, retries or fallback."""

import os

import httpx

from .schemas import ServiceError, decode_json

ROUTERAI_URL = "https://routerai.ru/api/v1/chat/completions"
MODEL = "z-ai/glm-5.3-flash"
MAX_RESPONSE_BYTES = 65536
MAX_OUTPUT_TOKENS = 1024


async def ask_routerai(messages: list[dict[str, str]]) -> dict:
    key = os.environ.get("ROUTERAI_API_KEY", "").strip()
    if not key:
        raise ServiceError(503, "Fact provider is not configured")
    try:
        transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        async with (
            httpx.AsyncClient(
                transport=transport,
                follow_redirects=False,
                trust_env=False,
                # Per-operation timeouts; the API also enforces a 25-second total
                # model deadline, below B3's default 30-second HTTP read timeout.
                timeout=httpx.Timeout(20.0, connect=5.0),
            ) as client,
            client.stream(
                "POST",
                ROUTERAI_URL,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Accept-Encoding": "identity",
                },
                json={
                    "model": MODEL,
                    "messages": messages,
                    "temperature": 0,
                    "max_tokens": MAX_OUTPUT_TOKENS,
                    "response_format": {"type": "json_object"},
                },
            ) as response,
        ):
            if response.status_code != 200:
                raise ServiceError(502, "Fact provider request failed")
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ServiceError(502, "Invalid fact provider response")
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ServiceError(502, "Invalid fact provider response")
                raw.extend(chunk)
        envelope = decode_json(bytes(raw).decode("utf-8"))
        if not isinstance(envelope, dict):
            raise TypeError("Invalid envelope")
        choices = envelope["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("Invalid choices")
        choice = choices[0]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete response")
        content = choice["message"]["content"]
        if not isinstance(content, str):
            raise TypeError("Invalid content")
        verdict = decode_json(content)
        if not isinstance(verdict, dict):
            raise TypeError("Invalid verdict")
        return verdict
    except httpx.TimeoutException:
        raise ServiceError(504, "Fact provider timed out") from None
    except ServiceError:
        raise
    except Exception:  # noqa: BLE001 - sanitize all transport and decoding failures
        # Never propagate URLs, provider bodies, headers or exception text.
        raise ServiceError(502, "Invalid fact provider response") from None
