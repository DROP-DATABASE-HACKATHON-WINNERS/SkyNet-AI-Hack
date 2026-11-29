"""Synchronous, server-side B4 client. Dialogue analysis never publishes policy."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx


class PolicyError(RuntimeError):
    """Content-free failure; status_code is safe to inspect, unlike a response body."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PolicyConflict(PolicyError):
    """HTTP 409: stale/crossed policy pins, not technical unavailability."""


class PolicyUnavailable(PolicyError):
    """Missing configuration, transport, HTTP or invalid-response failure."""


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _constant(value: str) -> Any:
    raise ValueError("Invalid JSON number")


class PolicyClient:
    """Use an origin URL, e.g. http://127.0.0.1:8004, and fixed B4 paths.

    Construct with the server's editor token only, never a browser-supplied key.
    Successful JSON objects are returned unchanged, including unknown fields.
    Each operation has an isolated client: no cookies, retries, redirects or
    environment proxies; Authorization is attached only to /policy/feedback.
    """

    def __init__(
        self,
        base_url: str,
        editor_token: str | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            if isinstance(editor_token, str) and not editor_token.strip():
                editor_token = None
            if not isinstance(base_url, str) or any(
                char.isspace() or ord(char) < 32 or char == "\\" for char in base_url
            ):
                raise ValueError
            parsed = urlsplit(base_url)
            url = httpx.URL(base_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or "?" in base_url
                or "#" in base_url
                or parsed.path not in {"", "/"}
                or (parsed.port is not None and not 1 <= parsed.port <= 65535)
                or url.host != parsed.hostname
            ):
                raise ValueError
            if editor_token is not None and (
                not isinstance(editor_token, str)
                or not editor_token
                or any(not 33 <= ord(char) <= 126 for char in editor_token)
            ):
                raise ValueError
        except Exception:
            raise PolicyUnavailable("Policy client configuration is invalid") from None
        self._base_url = base_url.rstrip("/")
        self._editor_token = editor_token
        self._transport = transport

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        headers = {}
        if path == "/policy/feedback":
            if not self._editor_token:
                raise PolicyUnavailable("Policy editing is not configured")
            headers["Authorization"] = f"Bearer {self._editor_token}"
        try:
            with httpx.Client(
                transport=self._transport,
                timeout=30.0,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = client.request(
                    method, self._base_url + path, json=payload, headers=headers
                )
        except Exception:
            # Do not trust even PolicyError instances raised by a transport.
            raise PolicyUnavailable("Policy transport unavailable") from None
        status = response.status_code
        if status == 409:
            raise PolicyConflict("Policy version conflict", 409)
        if not 200 <= status < 300:
            raise PolicyUnavailable("Policy request failed", status)
        try:
            result = json.loads(
                response.content.decode("utf-8"),
                object_pairs_hook=_object,
                parse_constant=_constant,
            )
            if not isinstance(result, dict):
                raise ValueError
            # Reject lone surrogates as well, without normalizing the object.
            json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
            return result
        except Exception:
            # Even an injected transport may put secrets in arbitrary exceptions.
            raise PolicyUnavailable("Policy response unavailable") from None

    def current(self) -> dict[str, Any]:
        return self._request("GET", "/policy/current")

    def check(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/policy/check", payload)

    def feedback(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/policy/feedback", payload)
