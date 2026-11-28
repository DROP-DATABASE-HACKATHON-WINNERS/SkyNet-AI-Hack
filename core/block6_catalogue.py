"""Optional, query-only terminology lookup; never send dialogue to the catalogue.

Enable with BLOCK6_FACT_URL (an HTTP(S) /fact endpoint without credentials or
query parameters) and BLOCK6_SNAPSHOT_ID (a positive decimal snapshot ID).
At most three 20-row pages, 64 KiB per response and four projected matches are
used. Every catalogue failure discards enrichment, leaving dialogue-only input.
"""

import json
import os
import re
import unicodedata

import httpx

_RESOURCE = "tariff_fact"
_PAGE_SIZE = 20
_MAX_PAGES = 3
_MAX_MATCHES = 4
_MAX_RESPONSE_BYTES = 64 * 1024
_GENERIC_TERMS = frozenset(
    {
        "тариф",
        "тарифы",
        "интернет",
        "связь",
        "телефон",
        "услуга",
        "услуги",
        "пакет",
        "безлимит",
        "все",
        "всё",
        "нет",
        "the",
        "tariff",
        "internet",
    }
)


def _snapshot_id(value: object) -> str:
    if type(value) is int:
        value = str(value)
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[0-9]{1,32}", value)
        or int(value) <= 0
    ):
        raise ValueError("Invalid catalogue snapshot.")
    return str(int(value))


def _safe_text(value: object, max_length: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > max_length
        or any(unicodedata.category(char).startswith("C") for char in value)
    ):
        raise ValueError("Invalid catalogue text.")
    return value.strip()


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFC", value.casefold())


def _mentioned(term: str, utterances: list[str]) -> bool:
    term = _normalized(term)
    if sum(char.isalnum() for char in term) < 3 or term in _GENERIC_TERMS:
        return False
    pattern = re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)")
    for utterance in utterances:
        for match in pattern.finditer(utterance):
            # Python's Unicode \w excludes combining marks; do not split those
            # off a neighbouring token either.
            neighbours = utterance[max(0, match.start() - 1) : match.start()]
            neighbours += utterance[match.end() : match.end() + 1]
            if not any(
                unicodedata.category(char).startswith("M") for char in neighbours
            ):
                return True
    return False


def _project_row(row: object, snapshot: str) -> dict[str, str | None] | None:
    if (
        not isinstance(row, dict)
        or _snapshot_id(row.get("snapshot_id")) != snapshot
        or not isinstance(row.get("fact_key"), str)
        or "region" not in row
    ):
        raise ValueError("Invalid catalogue row.")
    if row["fact_key"] != "name":
        return None  # Never expose other fact types, even on a mixed page.
    region = row["region"]
    return {
        "snapshot_id": snapshot,
        "tariff_code": _safe_text(row.get("tariff_code"), 128),
        "region": None if region is None else _safe_text(region, 128),
        "fact_key": "name",
        "value": _safe_text(row.get("value"), 256),
    }


def _reject_constant(value: str) -> None:
    raise ValueError("Invalid JSON constant.")


def _read_page(
    client: httpx.Client, url: httpx.URL, snapshot: str, offset: int
) -> object:
    client.cookies.clear()
    with client.stream(
        "POST",
        url,
        json={
            "snapshot_id": snapshot,
            "catalogue_query": {
                "resource": _RESOURCE,
                "filters": {"fact_key": "name"},
                "offset": offset,
            },
        },
        headers={"Accept-Encoding": "identity"},
        timeout=2.0,
        follow_redirects=False,
    ) as response:
        if not response.is_success:
            raise ValueError("Unsuccessful catalogue response.")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("Encoded catalogue response.")
        length = response.headers.get("content-length")
        if length is not None and not 0 <= int(length) <= _MAX_RESPONSE_BYTES:
            raise ValueError("Oversized catalogue response.")
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=4096):
            if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                raise ValueError("Oversized catalogue response.")
            body.extend(chunk)
        return json.loads(body.decode("utf-8"), parse_constant=_reject_constant)


def catalogue_context(
    client: httpx.Client, turns: list[dict[str, object]]
) -> list[dict[str, str | None]]:
    """Return bounded terminology references, or [] on disabled/invalid lookup.

    The caller's credential-free client must disable environment proxies and
    retries. Authentication belongs only on the separate LLM request.
    """
    try:
        raw_url = os.getenv("BLOCK6_FACT_URL", "").strip()
        raw_snapshot = os.getenv("BLOCK6_SNAPSHOT_ID", "").strip()
        if not raw_url or not raw_snapshot:
            return []
        snapshot = _snapshot_id(raw_snapshot)
        if len(raw_url) > 2048 or any(char.isspace() for char in raw_url):
            return []
        url = httpx.URL(raw_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or url.path != "/fact"
        ):
            return []

        utterances = [
            _normalized(turn["text"]) for turn in turns if isinstance(turn["text"], str)
        ]
        matches: list[dict[str, str | None]] = []
        for page in range(_MAX_PAGES):
            offset = page * _PAGE_SIZE
            data = _read_page(client, url, snapshot, offset)
            if (
                not isinstance(data, dict)
                or data.get("snapshot_id") != snapshot
                or data.get("resource") != _RESOURCE
                or not isinstance(data.get("rows"), list)
                or len(data["rows"]) > _PAGE_SIZE
                or "next_offset" not in data
            ):
                return []
            next_offset = data["next_offset"]
            if next_offset is not None and (
                type(next_offset) is not int
                or next_offset != offset + _PAGE_SIZE
                or len(data["rows"]) != _PAGE_SIZE
            ):
                return []
            # Validate the entire page before trusting any of its matches.
            rows = [_project_row(row, snapshot) for row in data["rows"]]
            for row in rows:
                if row is None or row in matches:
                    continue
                if any(
                    _mentioned(term, utterances)
                    for term in (row["value"], row["tariff_code"])
                    if term is not None
                ):
                    matches.append(row)
                    if len(matches) == _MAX_MATCHES:
                        return matches
            if next_offset is None:
                break
        return matches
    except Exception:  # noqa: BLE001 - Optional lookup must fail closed, without logging.
        return []
