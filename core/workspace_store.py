"""Persistent, row-locked workspace metadata; large results live exclusively in S3."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeAlias
from urllib.parse import unquote
from uuid import uuid4

from core.workspace_chat import plan_chat
from core.workspace_jobs import SAFE_FAILURES
from core.workspace_report import apply_review, public_findings, public_segments

Row = dict[str, Any]
if TYPE_CHECKING:
    import psycopg

    Connection: TypeAlias = psycopg.Connection[Row]

ResultLoader = Callable[[str], Row]
OPERATOR_ID = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)
RESULT_STAGES = ("asr", "emotions", "analysis", "summary", "feedback", "policy")
RESULT_STATUSES = frozenset(
    {
        "ready",
        "partial",
        "pending",
        "queued",
        "running",
        "succeeded",
        "completed",
        "failed",
        "error",
        "unavailable",
        "not_ready",
        "awaiting_block7",
        "empty",
        "draft",
    }
)
FEEDBACK_READINESS = frozenset(
    {"not_ready", "awaiting_block7", "empty", "draft", "ready"}
)
NOTICE_FIELDS = RESULT_STAGES + (
    "code",
    "message",
    "text",
    "reason",
    "severity",
    "stage",
)
PRIVATE_NOTICE = re.compile(
    r"[a-z][a-z0-9+.-]*://|[a-z]:[\\/]|\\\\|[\w.-]+/[\w./-]+|"
    r"\b(?:authorization|bearer)\s+|"
    r"\b[\w-]*(?:api[_-]?key|access[_-]?key|secret|token|password|credential|"
    r"signature|authorization|пароль|секрет|токен)[\w-]*\s*(?:[:=]|\s+)|"
    r"\b(?:storage[_-]?key|result[_-]?key|output[_-]?key|s3[_-]?key|bucket|dsn)\s*[:=]|"
    r"\b(?:sk[_-]|AKIA|ASIA)[A-Za-z0-9_-]{8,}|"
    r"\b[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b",
    re.IGNORECASE,
)


def safe_notice(value: Any, budget: list[int], depth: int = 0) -> Any:
    """Project diagnostics: <=128 nodes, depth 3, and 8192 text characters."""
    if depth > 3 or budget[0] <= 0 or budget[1] <= 0:
        return None
    budget[0] -= 1
    if isinstance(value, str):
        text = value[:4096]
        inspected = text
        for _ in range(2):
            inspected = unquote(inspected)
        if PRIVATE_NOTICE.search(inspected):
            text = "Диагностика скрыта: содержит служебные данные."
        text = "".join(char for char in text if char.isprintable() or char in "\n\t")
        text = text[: min(512, budget[1])]
        budget[1] -= len(text)
        return text
    if isinstance(value, list):
        return [
            item
            for raw in value[:16]
            if (item := safe_notice(raw, budget, depth + 1)) is not None
        ]
    if isinstance(value, dict):
        projected = {
            key: item
            for key in NOTICE_FIELDS
            if key in value
            and (item := safe_notice(value[key], budget, depth + 1)) is not None
        }
        if value and not projected:
            return safe_notice(
                "Диагностика скрыта: неподдерживаемая структура.", budget, depth
            )
        return projected
    return None


def result_metadata(value: Row) -> Row:
    """Optional safe metadata only; missing legacy fields imply no completion."""
    metadata: Row = {}
    status = value.get("status")
    if isinstance(status, str) and status in RESULT_STATUSES:
        metadata["status"] = status
    stages = value.get("stageStatus")
    if isinstance(stages, dict):
        metadata["stageStatus"] = {
            name: stages[name]
            for name in RESULT_STAGES
            if isinstance(stages.get(name), str) and stages[name] in RESULT_STATUSES
        }
    for key in ("warnings", "limitations"):
        if key in value:
            notices = safe_notice(value[key], [128, 8192])
            if notices is not None or value[key] is None:
                metadata[key] = notices
    for key in ("reviewComplete", "analysisPending"):
        if isinstance(value.get(key), bool):
            metadata[key] = value[key]
    for key in ("feedbackReadiness", "feedbackStatus"):
        readiness = value.get(key)
        if isinstance(readiness, str) and readiness in FEEDBACK_READINESS:
            metadata[key] = readiness
    return metadata


class WorkspaceError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def operator_headers(
    operator_id: str | None, encoded_name: str | None
) -> tuple[str, str] | None:
    if operator_id is None and encoded_name is None:
        return None
    if (
        operator_id is None
        or encoded_name is None
        or not OPERATOR_ID.fullmatch(operator_id)
    ):
        raise ValueError("Укажите пару X-Operator-Id и X-Operator-Name.")
    if re.search(r"%(?![0-9a-fA-F]{2})", encoded_name):
        raise ValueError("Некорректное URL-кодирование имени оператора.")
    name = unquote(encoded_name, errors="strict").strip()
    if not 1 <= len(name) <= 120 or any(
        ord(char) < 32 or ord(char) == 127 for char in name
    ):
        raise ValueError("Имя оператора должно содержать от 1 до 120 символов.")
    return operator_id, name


def connect() -> Connection:
    # Import lazily; merely importing the API does not connect to PostgreSQL.
    import psycopg
    from psycopg.rows import dict_row

    # libpq reads PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD (or PGSERVICE).
    return psycopg.Connection[Row].connect(row_factory=dict_row, connect_timeout=5)


def snapshot_id(metadata: Row | None = None) -> str | None:
    if metadata is not None and "block5-snapshot-id" in metadata:
        return unquote(metadata["block5-snapshot-id"], errors="strict") or None
    return os.getenv("BLOCK5_SNAPSHOT_ID", "").strip() or None


def enqueue(
    conn: Connection, recording_id: str, stage: str, snapshot: str | None
) -> str:
    action_id = str(uuid4())
    conn.execute(
        "INSERT INTO final_ws.action (id, recording_id, kind, stage, status, snapshot_id) "
        "VALUES (%s, %s, %s, %s, 'pending', %s)",
        (
            action_id,
            recording_id,
            "policy" if stage == "policy" else "rerun",
            stage,
            snapshot,
        ),
    )
    return action_id


def locked_recording(conn: Connection, recording_id: str, details: Row) -> Row:
    metadata = details.get("Metadata", {})
    owner = operator_headers(metadata.get("operator-id"), metadata.get("operator-name"))
    filename = unquote(metadata.get("name", "recording.mp3"))
    title = filename.removesuffix(".mp3").strip() or "Запись звонка"
    conn.execute(
        "INSERT INTO final_ws.recording (id, operator_id, operator_name, title) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
        (recording_id, owner[0] if owner else None, owner[1] if owner else None, title),
    )
    row = conn.execute(
        "SELECT * FROM final_ws.recording WHERE id = %s FOR UPDATE", (recording_id,)
    ).fetchone()
    if row is None:
        raise RuntimeError("Recording disappeared under row lock")
    if owner and row["operator_id"] is None:
        conn.execute(
            "UPDATE final_ws.recording SET operator_id = %s, operator_name = %s WHERE id = %s",
            (*owner, recording_id),
        )
        row["operator_id"], row["operator_name"] = owner
    # Only newly admitted server uploads opt in. Old assigned recordings must
    # not enqueue inference merely because somebody opens their workspace.
    if metadata.get("auto-process") == "1" and not row["initial_asr_queued"]:
        snapshot = snapshot_id(metadata) if "block5-snapshot-id" in metadata else None
        if not snapshot or not re.fullmatch(r"[0-9a-f]{64}", snapshot):
            raise WorkspaceError(503, "Не найден закреплённый снимок для обработки записи.")
        enqueue(conn, recording_id, "asr", snapshot)
        conn.execute(
            "UPDATE final_ws.recording SET initial_asr_queued = true WHERE id = %s",
            (recording_id,),
        )
        row["initial_asr_queued"] = True
    return row


def register_upload(recording_id: str, details: Row) -> None:
    with connect() as conn:
        locked_recording(conn, recording_id, details)


def assigned_recordings(operator_id: str | None = None) -> list[Row]:
    with connect() as conn:
        if operator_id is None:
            return conn.execute(
                "SELECT id, title, operator_id, operator_name FROM final_ws.recording "
                "WHERE operator_id IS NOT NULL ORDER BY id"
            ).fetchall()
        return conn.execute(
            "SELECT id, title, operator_id, operator_name FROM final_ws.recording "
            "WHERE operator_id = %s ORDER BY id",
            (operator_id,),
        ).fetchall()


def read_result(row: Row, load: ResultLoader) -> Row | None:
    if row["result_key"] is None:
        return None
    value = load(row["result_key"])
    if (
        not isinstance(value.get("version"), int)
        or isinstance(value["version"], bool)
        or value["version"] != row["result_version"]
        or not isinstance(value.get("segments"), list)
        or not isinstance(value.get("findings"), list)
        or any(
            not isinstance(finding, dict) or "id" not in finding
            for finding in value["findings"]
        )
    ):
        raise ValueError("Invalid result artifact")
    ids = [str(finding["id"]) for finding in value["findings"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate finding identifiers")
    findings = public_findings(value["findings"])
    # An allowlist prevents outputs (internal S3 keys) or worker diagnostics leaking.
    result = {
        "version": value["version"],
        "segments": public_segments(value["segments"], findings),
        "summary": value.get("summary", ""),
        "findings": findings,
        "recommendations": value.get("recommendations", []),
        "feedback": "",
        "block7Report": None,
        **result_metadata(value),
    }
    report = value.get("block7Report")
    if isinstance(report, dict):
        result["block7Report"] = {
            key: report[key]
            for key in ("feedback", "items", "pattern", "dialogue", "decisions")
            if key in report
        }
    return result


def current_decisions(conn: Connection, recording_id: str) -> list[Row]:
    return conn.execute(
        "SELECT result_version, finding_id, decision, body FROM final_ws.decision "
        "WHERE recording_id = %s ORDER BY result_version, finding_id",
        (recording_id,),
    ).fetchall()


def result_with_feedback(conn: Connection, row: Row, load: ResultLoader) -> Row | None:
    result = read_result(row, load)
    if result is not None:
        apply_review(result, current_decisions(conn, row["id"]))
    return result


def workspace(conn: Connection, row: Row, result: Row | None) -> Row:
    recording_id = row["id"]
    messages = conn.execute(
        'SELECT id, role, body AS text, operator_id AS "operatorId", '
        'operator_name AS "operatorName" FROM final_ws.message '
        "WHERE recording_id = %s ORDER BY ordinal",
        (recording_id,),
    ).fetchall()
    actions = conn.execute(
        "SELECT id, kind, stage, status, error FROM final_ws.action "
        "WHERE recording_id = %s ORDER BY ordinal",
        (recording_id,),
    ).fetchall()
    for action in actions:
        # Do not return arbitrary DB/SDK/model messages even for older actions.
        code = action.get("error")
        action["error"] = (
            code
            if action["status"] == "failed"
            and isinstance(code, str)
            and code in SAFE_FAILURES | {"pipeline_failed"}
            else "pipeline_failed" if action["status"] == "failed" else None
        )
    # API edits retain an audit trail. Also include decisions copied by the worker
    # for unchanged evidence, even though those have no API audit event.
    history = conn.execute(
        'SELECT finding_id AS "findingId", decision, body AS text, '
        'result_version AS "resultVersion" FROM final_ws.decision_history '
        "WHERE recording_id = %s ORDER BY ordinal",
        (recording_id,),
    ).fetchall()
    for decision in current_decisions(conn, recording_id):
        item = {
            "findingId": decision["finding_id"],
            "decision": decision["decision"],
            "text": decision["body"],
            "resultVersion": decision["result_version"],
        }
        if item not in history:
            history.append(item)
    value = {
        "revision": row["revision"],
        "messages": messages,
        "actions": actions,
        "result": result,
        "decisions": history,
    }
    # Validate before commit, not in FastAPI after committing a mutation. Reject
    # NaN/Infinity and unpaired Unicode surrogates from malformed S3 artifacts.
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value


def get_workspace(recording_id: str, details: Row, load: ResultLoader) -> Row:
    with connect() as conn:
        row = locked_recording(conn, recording_id, details)
        return workspace(conn, row, result_with_feedback(conn, row, load))


def message(conn: Connection, row: Row, role: str, body: str) -> None:
    conn.execute(
        "INSERT INTO final_ws.message (id, recording_id, role, body, operator_id, operator_name) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (str(uuid4()), row["id"], role, body, row["operator_id"], row["operator_name"]),
    )


def save_decision(conn: Connection, row: Row, payload: Row, result: Row | None) -> None:
    finding_id = payload["findingId"]
    if result is None or not any(
        str(item["id"]) == finding_id for item in result["findings"]
    ):
        raise WorkspaceError(404, "Замечание не найдено в текущем результате.")
    if payload["decision"] == "edit" and not (payload.get("text") or "").strip():
        raise WorkspaceError(422, "Для исправления замечания нужен непустой текст.")
    values = (
        row["id"],
        row["result_version"],
        finding_id,
        payload["decision"],
        payload.get("text"),
    )
    conn.execute(
        "INSERT INTO final_ws.decision (recording_id, result_version, finding_id, decision, body) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (recording_id, result_version, finding_id) "
        "DO UPDATE SET decision = EXCLUDED.decision, body = EXCLUDED.body",
        values,
    )
    conn.execute(
        "INSERT INTO final_ws.decision_history "
        "(recording_id, result_version, finding_id, decision, body) VALUES (%s, %s, %s, %s, %s)",
        values,
    )


def mutate(
    recording_id: str, details: Row, kind: str, payload: Row, load: ResultLoader
) -> Row:
    fingerprint = hashlib.sha256(
        json.dumps(
            {"kind": kind, "payload": payload}, ensure_ascii=False, sort_keys=True
        ).encode()
    ).hexdigest()
    with connect() as conn:
        row = locked_recording(conn, recording_id, details)
        previous = conn.execute(
            "SELECT payload_hash FROM final_ws.request WHERE recording_id = %s AND request_id = %s",
            (recording_id, payload["requestId"]),
        ).fetchone()
        # Must precede optimistic revision validation: retries return CURRENT state.
        if previous is not None:
            if previous["payload_hash"] != fingerprint:
                raise WorkspaceError(
                    409, "requestId уже использован с другим запросом."
                )
            return workspace(conn, row, result_with_feedback(conn, row, load))
        if row["revision"] != payload["expectedRevision"]:
            raise WorkspaceError(
                409, "Рабочая область изменена. Загрузите актуальную ревизию."
            )
        result = result_with_feedback(conn, row, load)
        if kind == "decision":
            save_decision(conn, row, payload, result)
            if result is not None:
                apply_review(result, current_decisions(conn, recording_id))
        elif kind == "chat":
            plan = plan_chat(
                payload["text"], payload.get("stage"), row["clarification"], result
            )
            message(conn, row, "user", payload["text"])
            message(conn, row, "assistant", plan.reply)
            if plan.stage:
                action_id = enqueue(conn, recording_id, plan.stage, snapshot_id())
                if plan.proposal:
                    conn.execute(
                        "INSERT INTO final_ws.policy_proposal (action_id, body) VALUES (%s, %s)",
                        (action_id, plan.proposal),
                    )
            conn.execute(
                "UPDATE final_ws.recording SET clarification = %s WHERE id = %s",
                (plan.clarification, recording_id),
            )
        else:
            raise ValueError("Unknown workspace operation")
        conn.execute(
            "INSERT INTO final_ws.request (recording_id, request_id, payload_hash) VALUES (%s, %s, %s)",
            (recording_id, payload["requestId"], fingerprint),
        )
        conn.execute(
            "UPDATE final_ws.recording SET revision = revision + 1 WHERE id = %s",
            (recording_id,),
        )
        row["revision"] += 1
        # Serialization errors also roll back messages, actions and the request receipt.
        return workspace(conn, row, result)
