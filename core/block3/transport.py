"""Configured, non-redirecting HTTP adapters; no environment reads on import."""

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .prompts import system_prompt


class TransportError(ValueError):
    """A sanitized transport failure, safe for the analysis history."""


class InvalidJSONError(ValueError):
    """Invalid wire JSON; ValueError is required by the public contract."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("Non-finite JSON number")


def decode_object(text: str) -> dict[str, Any]:
    """Decode strict JSON, rejecting duplicate keys and non-object roots."""
    value = json.loads(
        text, object_pairs_hook=_unique_object, parse_constant=_reject_constant
    )
    if not isinstance(value, dict):
        raise InvalidJSONError("Expected a JSON object")
    return value


def _endpoint(value: str, name: str) -> str:
    error = f"Invalid {name}: HTTPS or strict loopback HTTP required"
    try:
        if not value or any(c.isspace() or ord(c) < 32 for c in value):
            raise ValueError(error)
        if "\\" in value:
            raise ValueError(error)
        parsed = urlsplit(value)
        host = parsed.hostname
        if (
            not host
            or parsed.scheme not in ("https", "http")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)
        ):
            raise ValueError(error)
        if (
            parsed.scheme == "http"
            and host != "localhost"
            and not ip_address(host).is_loopback
        ):
            raise ValueError(error)
        # Validate with the same parser that will send the request.
        url = httpx.URL(value)
        if url.host != host or url.scheme != parsed.scheme:
            raise ValueError(error)
    except (ValueError, httpx.InvalidURL):
        raise ValueError(error) from None
    return value


@dataclass(frozen=True)
class Config:
    """All endpoint settings are fixed before analysis starts."""

    gpt_url: str
    gpt_model: str
    gpt_key: str = field(repr=False)
    policy_url: str
    fact_url: str
    timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        for name in ("gpt_url", "policy_url", "fact_url"):
            _endpoint(getattr(self, name), f"BLOCK3_{name.upper()}")
        if not re.fullmatch(r"(?:openai/)?gpt-[a-z0-9][a-z0-9._-]*", self.gpt_model, re.IGNORECASE):
            raise ValueError("BLOCK3_GPT_MODEL must be a GPT model name (gpt-...)")
        if not self.gpt_key or any(not 33 <= ord(c) <= 126 for c in self.gpt_key):
            raise ValueError("Invalid BLOCK3_GPT_KEY")
        if (
            isinstance(self.timeout_seconds, bool)
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("BLOCK3_TIMEOUT_SECONDS must be positive and finite")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        values = os.environ if env is None else env

        def required(name: str) -> str:
            value = values.get(name, "").strip()
            if not value:
                raise ValueError(f"Missing {name}")
            return value

        try:
            timeout = float(values.get("BLOCK3_TIMEOUT_SECONDS", "30"))
        except ValueError:
            raise ValueError(
                "BLOCK3_TIMEOUT_SECONDS must be positive and finite"
            ) from None
        return cls(
            gpt_url=required("BLOCK3_GPT_URL"),
            gpt_model=required("BLOCK3_GPT_MODEL"),
            gpt_key=required("BLOCK3_GPT_KEY"),
            policy_url=required("BLOCK3_POLICY_URL"),
            fact_url=required("BLOCK3_FACT_URL"),
            timeout_seconds=timeout,
        )


class HTTPAdapters:
    """Async ask/policy/fact callables; injectable HTTPX transport for offline QA."""

    def __init__(
        self, config: Config, *, transport: httpx.AsyncBaseTransport | None = None, catalogue=None
    ) -> None:
        self.config = config
        self._transport = transport
        self.catalogue = catalogue

    async def _post(
        self,
        kind: str,
        url: str,
        payload: dict[str, Any],
        *,
        gpt_auth: bool = False,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.config.gpt_key}"} if gpt_auth else {}
        try:
            # Separate clients prevent provider cookies/auth leaking to tool calls,
            # including when the three configured endpoints share an origin.
            async with httpx.AsyncClient(
                timeout=self.config.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(url, json=payload, headers=headers)
                response.raise_for_status()
                return decode_object(response.content.decode("utf-8"))
        except httpx.TimeoutException:
            raise TransportError(f"{kind} request timed out") from None
        except httpx.HTTPError:
            raise TransportError(f"{kind} request failed") from None
        except (ValueError, UnicodeError):
            raise TransportError(f"{kind} returned invalid JSON") from None

    async def ask(self, role: str, payload: dict[str, Any]) -> dict[str, Any]:
        prompt = system_prompt(role, f"{role}-{uuid4().hex}-")
        body = {
            "model": self.config.gpt_model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": json.dumps(payload, ensure_ascii=False, allow_nan=False),
                },
            ],
        }
        async def complete(request):
            return await self._post("GPT", self.config.gpt_url, request, gpt_auth=True)

        if role == "factchecker" and self.catalogue is not None:
            response = await self.catalogue(body, payload["call"]["snapshot_id"], complete)
        else:
            response = await complete(body)
        try:
            content = response["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise InvalidJSONError("Expected model JSON text")
            return decode_object(content)
        except (KeyError, IndexError, TypeError, ValueError):
            raise TransportError("GPT returned invalid model JSON") from None

    async def policy(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("Policy", self.config.policy_url, payload)

    async def fact(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("Fact", self.config.fact_url, payload)
