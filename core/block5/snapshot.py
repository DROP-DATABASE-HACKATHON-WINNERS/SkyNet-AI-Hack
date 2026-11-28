"""Read and pin one immutable, checksummed markdown snapshot per request."""

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .schemas import ServiceError

MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
OPEN = re.compile(r"<!-- evidence ([A-Za-z0-9][A-Za-z0-9_-]{0,63}) -->")
MARKER = re.compile(r"<!--\s*/?\s*evidence", re.IGNORECASE)
CLOSE = "<!-- /evidence -->"


@dataclass(frozen=True)
class Evidence:
    id: str
    url: str
    content: str


@dataclass(frozen=True)
class Snapshot:
    id: str
    markdown: str
    evidence: tuple[Evidence, ...]


def _unavailable() -> ServiceError:
    return ServiceError(503, "Snapshot unavailable or invalid")


def _source(line: str) -> str:
    if not line.startswith("Source: "):
        raise _unavailable()
    url = line[len("Source: ") :]
    if not url.isascii() or any(c.isspace() or ord(c) < 33 for c in url):
        raise _unavailable()
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "skynet.ru"
        or not parsed.path.startswith("/")
        or "\\" in url
        or any(c in url for c in '<>"`')
    ):
        raise _unavailable()
    return url


def parse_evidence(markdown: str) -> tuple[Evidence, ...]:
    lines = markdown.splitlines(keepends=True)
    entries: list[Evidence] = []
    ids: set[str] = set()
    active: str | None = None
    start = 0
    url = ""
    for index, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        if not MARKER.search(line):
            continue
        opening = OPEN.fullmatch(line)
        if opening:
            evidence_id = opening.group(1)
            if (
                evidence_id is None
                or active is not None
                or evidence_id in ids
                or index + 1 >= len(lines)
            ):
                raise _unavailable()
            active = evidence_id
            ids.add(evidence_id)
            url = _source(lines[index + 1].rstrip("\r\n"))
            start = index + 2
        elif line == CLOSE and active is not None:
            content = "".join(lines[start:index])
            if not content.strip():
                raise _unavailable()
            entries.append(Evidence(active, url, content))
            active = None
        else:
            raise _unavailable()
    if active is not None or not entries:
        raise _unavailable()
    return tuple(entries)


def load_snapshot(directory: Path, snapshot_id: str, byte_limit: int) -> Snapshot:
    # Validate here too: this function must never turn an ID into an arbitrary path.
    if re.fullmatch(r"[0-9a-f]{64}", snapshot_id) is None:
        raise _unavailable()
    try:
        root = directory.resolve(strict=True)
        path = root / f"{snapshot_id}.md"
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or path.resolve(strict=True).parent != root:
            raise _unavailable()
        limit = min(byte_limit, MAX_SNAPSHOT_BYTES)
        if before.st_size > limit:
            raise ServiceError(413, "Snapshot exceeds context budget")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
                before.st_dev,
                before.st_ino,
            ):
                raise _unavailable()
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ServiceError(413, "Snapshot exceeds context budget")
        if hashlib.sha256(raw).hexdigest() != snapshot_id:
            raise _unavailable()
        markdown = raw.decode("utf-8", errors="strict")
        return Snapshot(snapshot_id, markdown, parse_evidence(markdown))
    except (OSError, ValueError, UnicodeError, RuntimeError):
        raise _unavailable() from None
