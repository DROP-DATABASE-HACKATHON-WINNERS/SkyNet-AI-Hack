from __future__ import annotations

import re

from core.models import Call, TranscriptSegment

LINE_PATTERN = re.compile(
    r"^\s*(?:(\d{1,2}:\d{2}(?::\d{2})?)\s+)?([^:]{1,40}):\s*(.+?)\s*$"
)


def time_to_ms(value: str | None, fallback: int) -> int:
    if not value:
        return fallback
    parts = [int(part) for part in value.split(":")]
    if len(parts) == 2:
        minutes, seconds = parts
        return (minutes * 60 + seconds) * 1000
    hours, minutes, seconds = parts
    return (hours * 3600 + minutes * 60 + seconds) * 1000


def normalize_speaker(value: str) -> str:
    speaker = value.casefold().strip()
    if any(token in speaker for token in ("клиент", "абонент", "customer")):
        return "client"
    if any(token in speaker for token in ("оператор", "agent", "сотрудник")):
        return "operator"
    return "unknown"


def parse_transcript(raw: str) -> list[dict[str, object]]:
    """Parse lines like `00:12 Оператор: ...`; preserve unrecognized lines as context."""
    rows: list[dict[str, object]] = []
    current_ms = 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        match = LINE_PATTERN.match(line)
        if match:
            timestamp, speaker, text = match.groups()
            start_ms = time_to_ms(timestamp, current_ms)
            rows.append({"start_ms": start_ms, "speaker": normalize_speaker(speaker), "text": text})
            current_ms = start_ms + 4000
        elif rows:
            rows[-1]["text"] = f"{rows[-1]['text']} {line.strip()}"
        else:
            rows.append({"start_ms": current_ms, "speaker": "unknown", "text": line.strip()})
            current_ms += 4000

    for index, row in enumerate(rows):
        next_start = int(rows[index + 1]["start_ms"]) if index + 1 < len(rows) else int(row["start_ms"]) + 4000
        row["end_ms"] = max(int(row["start_ms"]) + 1000, next_start - 150)
    return rows


def replace_segments(call_id: str, rows: list[dict[str, object]], session) -> None:
    session.query(TranscriptSegment).filter_by(call_id=call_id).delete()
    for row in rows:
        session.add(TranscriptSegment(call_id=call_id, **row))
    session.flush()
    session.expire(session.get(Call, call_id), ["segments"])
