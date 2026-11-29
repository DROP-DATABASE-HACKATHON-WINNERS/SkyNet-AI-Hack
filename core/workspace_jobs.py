"""Synchronous, fenced final_ws worker; no inference runs in a SQL transaction.

Run with native libpq PG* settings. Enqueue owns snapshot selection; this worker
never substitutes the latest policy snapshot. Human writes must increment the
recording revision while holding its row lock, as does result publication here.
"""

import copy
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Any, Self

from core.workspace_artifacts import (
    APPROVED,
    STAGES,
    WorkspaceError,
    approved_findings,
    put_json,
    read_bytes,
    read_json,
    validate,
)
from core.workspace_report import (
    apply_review,
    public_findings,
    public_segments,
    review_decisions,
)

Execute = Callable[[str, dict[str, Any]], dict[str, Any]]
SAFE_FAILURES = frozenset(
    {
        "invalid_stage_output",
        "invalid_stage",
        "artifact_unavailable",
        "artifact_write_failed",
        "prior_result_unavailable",
        "prior_stage_unavailable",
        "invalid_human_decision",
        "recording_changed",
        "lease_lost_or_revision_changed",
        "attempt_deadline_exceeded",
        "invalid_checkpoint",
        "claim_not_authorized",
    }
)


def connect() -> Any:
    """No application DSN or fallback credentials: libpq reads PG* natively."""
    import psycopg
    from psycopg.rows import DictRow, dict_row

    return psycopg.Connection[DictRow].connect(row_factory=dict_row, connect_timeout=5)


@dataclass(frozen=True)
class Claim:
    recording_id: str
    action_id: str
    stage: str
    snapshot_id: str | None
    attempt: int
    revision: int
    version: int
    result_key: str | None
    clarification: str | None
    decisions: list[dict[str, Any]]


def _decisions(conn: Any, recording_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT result_version, finding_id, decision, body
           FROM final_ws.decision WHERE recording_id = %s
           ORDER BY result_version, finding_id""",
        (recording_id,),
    ).fetchall()
    return [
        {
            "resultVersion": row["result_version"],
            "findingId": row["finding_id"],
            "decision": row["decision"],
            "body": row["body"],
        }
        for row in rows
    ]


def _claim(lease_seconds: int, *, recording_id: str | None = None) -> Claim | None:
    with connect() as conn:
        # Recording first is also the publish/failure lock order. SKIP LOCKED
        # lets other workers process different calls without duplicate claims.
        recording = conn.execute(
            """SELECT r.* FROM final_ws.recording r
               WHERE (%s::text IS NULL OR r.id = %s) AND EXISTS (
                   SELECT 1 FROM final_ws.action a
                   WHERE a.recording_id = r.id AND a.kind = 'rerun' AND a.stage <> 'policy'
                     AND (a.status = 'pending' OR (a.status = 'running'
                          AND (a.lease_until IS NULL OR a.lease_until <= clock_timestamp())))
               ) AND NOT EXISTS (
                   SELECT 1 FROM final_ws.action busy
                   WHERE busy.recording_id = r.id AND busy.kind = 'rerun'
                     AND busy.status = 'running' AND busy.lease_until > clock_timestamp()
               )
               ORDER BY r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED""",
            (recording_id, recording_id),
        ).fetchone()
        if recording is None:
            return None
        action = conn.execute(
            """SELECT a.* FROM final_ws.action a
               WHERE a.recording_id = %s AND a.kind = 'rerun' AND a.stage <> 'policy'
                 AND (a.status = 'pending' OR (a.status = 'running'
                      AND (a.lease_until IS NULL OR a.lease_until <= clock_timestamp())))
                 AND NOT EXISTS (
                     SELECT 1 FROM final_ws.action busy
                     WHERE busy.recording_id = a.recording_id AND busy.kind = 'rerun'
                       AND busy.status = 'running' AND busy.lease_until > clock_timestamp()
                 )
               ORDER BY a.created_at, a.id LIMIT 1 FOR UPDATE OF a SKIP LOCKED""",
            (recording["id"],),
        ).fetchone()
        if action is None:
            return None
        updated = conn.execute(
            """UPDATE final_ws.action SET status = 'running', attempt = attempt + 1,
                   lease_until = clock_timestamp() + %s * interval '1 second', error = NULL
               WHERE id = %s RETURNING attempt""",
            (lease_seconds, action["id"]),
        ).fetchone()
        conn.execute(
            "UPDATE final_ws.recording SET revision = revision + 1 WHERE id = %s",
            (recording["id"],),
        )
        return Claim(
            recording_id=recording["id"],
            action_id=action["id"],
            stage=action["stage"],
            snapshot_id=action["snapshot_id"],
            attempt=updated["attempt"],
            revision=recording["revision"] + 1,
            version=recording["result_version"],
            result_key=recording["result_key"],
            clarification=recording["clarification"],
            decisions=_decisions(conn, recording["id"]),
        )


def _renew(claim: Claim, lease_seconds: float) -> bool:
    with connect() as conn:
        row = conn.execute(
            """UPDATE final_ws.action a
               SET lease_until = clock_timestamp() + %s * interval '1 second'
               WHERE a.id = %s AND a.attempt = %s AND a.status = 'running'
                 AND a.lease_until > clock_timestamp()
                 AND EXISTS (SELECT 1 FROM final_ws.recording r
                             WHERE r.id = a.recording_id AND r.revision = %s)
               RETURNING a.id""",
            (lease_seconds, claim.action_id, claim.attempt, claim.revision),
        ).fetchone()
        return row is not None


class _Lease:
    """Only observed progress renews a lease, never a background liveness timer.

    A callback without checkpoints must finish within ``seconds``. A callback
    with real incremental progress may call its stage-scoped checkpoint(n), with
    strictly increasing integers. Neither mechanism can exceed the attempt's
    absolute monotonic deadline or resurrect an expired/reclaimed SQL lease.
    """

    def __init__(self, claim: Claim, seconds: int, *, attempt_seconds: int):
        self.claim = claim
        self.seconds = seconds
        now = monotonic()
        self.deadline = now + attempt_seconds
        self.expires = min(now + seconds, self.deadline)
        self.closed = False
        self.lost = False
        self.generation = 0
        self.lock = Lock()

    def _check_locked(self) -> None:
        now = monotonic()
        if now >= self.deadline:
            self.lost = True
            raise WorkspaceError("attempt_deadline_exceeded")
        if self.closed or self.lost or now >= self.expires:
            self.lost = True
            raise WorkspaceError("lease_lost_or_revision_changed")
        ttl = min(self.seconds, self.deadline - now)
        if not _renew(self.claim, ttl):
            self.lost = True
            raise WorkspaceError("lease_lost_or_revision_changed")
        self.expires = now + ttl

    def check(self) -> None:
        """Checkpoint at a worker-observed I/O or completed-stage boundary."""
        with self.lock:
            self._check_locked()

    def stage_checkpoint(self) -> Callable[[int], None]:
        with self.lock:
            self.generation += 1
            generation = self.generation
        previous = -1

        def checkpoint(progress: int) -> None:
            nonlocal previous
            with self.lock:
                if (
                    self.closed
                    or generation != self.generation
                    or type(progress) is not int
                    or progress <= previous
                ):
                    raise WorkspaceError("invalid_checkpoint")
                self._check_locked()
                previous = progress

        return checkpoint

    def close_checkpoint(self) -> None:
        with self.lock:
            self.generation += 1

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        with self.lock:
            self.closed = True
            self.generation += 1


def _finish(claim: Claim, key: str, *, preserve_decisions: bool) -> bool:
    with connect() as conn:
        recording = conn.execute(
            "SELECT revision FROM final_ws.recording WHERE id = %s FOR UPDATE",
            (claim.recording_id,),
        ).fetchone()
        if recording is None or recording["revision"] != claim.revision:
            raise WorkspaceError("recording_changed")
        if _decisions(conn, claim.recording_id) != claim.decisions:
            raise WorkspaceError("recording_changed")
        # Fence is checked after obtaining the publication lock, using wall time,
        # not transaction-start now(). A stale attempt cannot touch any version.
        action = conn.execute(
            """UPDATE final_ws.action SET status = 'succeeded', lease_until = NULL, error = NULL
               WHERE id = %s AND attempt = %s AND status = 'running'
                 AND lease_until > clock_timestamp() RETURNING id""",
            (claim.action_id, claim.attempt),
        ).fetchone()
        if action is None:
            return False
        if preserve_decisions:
            conn.execute(
                """INSERT INTO final_ws.decision
                       (recording_id, result_version, finding_id, decision, body)
                   SELECT recording_id, %s, finding_id, decision, body
                   FROM final_ws.decision WHERE recording_id = %s AND result_version = %s""",
                (claim.version + 1, claim.recording_id, claim.version),
            )
        conn.execute(
            """UPDATE final_ws.recording SET result_key = %s, result_version = %s,
                   revision = revision + 1 WHERE id = %s""",
            (key, claim.version + 1, claim.recording_id),
        )
        return True


def _fail(claim: Claim, code: str) -> None:
    with connect() as conn:
        conn.execute(
            "SELECT id FROM final_ws.recording WHERE id = %s FOR UPDATE",
            (claim.recording_id,),
        ).fetchone()
        action = conn.execute(
            """UPDATE final_ws.action SET status = 'failed', lease_until = NULL, error = %s
               WHERE id = %s AND attempt = %s AND status = 'running'
                 AND lease_until > clock_timestamp() RETURNING id""",
            (code, claim.action_id, claim.attempt),
        ).fetchone()
        if action is not None:
            conn.execute(
                "UPDATE final_ws.recording SET revision = revision + 1 WHERE id = %s",
                (claim.recording_id,),
            )


def _validated_output(
    stage: str, value: Any, outputs: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    result = validate(stage, value, outputs)
    statuses = {"ready", "partial"}
    if stage == "feedback":
        statuses |= {"draft", "not_ready", "awaiting_block7", "empty"}
    if result.get("status", "ready") not in statuses:
        # A queued/running/unknown response is not a completed stage handoff.
        raise WorkspaceError("invalid_stage_output")
    if stage == "feedback" and "block7" in result:
        report = result["block7"]
        if (
            not isinstance(report, dict)
            or report.get("feedback") != result["feedback"]
            or not isinstance(report.get("items"), list)
            or not isinstance(report.get("dialogue"), list)
            or "pattern" not in report
            or (report["pattern"] is not None and not isinstance(report["pattern"], dict))
        ):
            raise WorkspaceError("invalid_stage_output")
    return result


def _prepare(claim: Claim, execute: Execute, lease: _Lease) -> tuple[str, bool]:
    from api import recordings

    backend = recordings.storage()
    outputs: dict[str, dict[str, Any]] = {}
    keys: dict[str, str] = {}
    prior: dict[str, Any] | None = None
    lease.check()
    if claim.version:
        if not claim.result_key:
            raise WorkspaceError("prior_result_unavailable")
        prior = read_json(backend, claim.result_key)
        if prior.get("version") != claim.version:
            raise WorkspaceError("prior_result_unavailable")
    # A first result always starts at ASR, even for a feedback-only request.
    stage = claim.stage if claim.version else "asr"
    if stage not in STAGES:
        raise WorkspaceError("invalid_stage")
    start = STAGES.index(stage)
    if prior is not None:
        prior_keys = prior.get("outputs")
        if not isinstance(prior_keys, dict):
            raise WorkspaceError("prior_result_unavailable")
        # Read all old artifacts: absent/corrupt prior stages must not silently
        # disappear, even when the request would recompute them.
        prior_outputs: dict[str, dict[str, Any]] = {}
        for name in STAGES:
            key = prior_keys.get(name)
            if not isinstance(key, str) or not key:
                raise WorkspaceError("prior_stage_unavailable")
            lease.check()
            prior_outputs[name] = _validated_output(name, read_json(backend, key), prior_outputs)
            if STAGES.index(name) < start:
                outputs[name] = prior_outputs[name]
                keys[name] = key
    current_decisions = [
        item for item in claim.decisions if item["resultVersion"] == claim.version
    ]
    audio: bytes | None = None
    preserve = False
    approved: list[dict[str, Any]] = []
    review_complete = False
    for name in STAGES[start:]:
        lease.check()
        if name in {"asr", "emotions"} and audio is None:
            audio = read_bytes(
                backend,
                recordings.object_key(claim.recording_id),
                limit=30 * 1024 * 1024,
            )
        decisions = current_decisions
        if name == "feedback":
            preserve = prior is not None and (
                outputs["asr"]["segments"] == prior_outputs["asr"]["segments"]
                and outputs["analysis"]["findings"] == prior_outputs["analysis"]["findings"]
            )
            decisions = current_decisions if preserve else []
            approved = approved_findings(outputs["analysis"]["findings"], decisions)
            reviewed = {
                item["findingId"]
                for item in decisions
                if item["decision"] in APPROVED | {"reject", "rejected"}
            }
            analysis = outputs["analysis"]
            report = analysis.get("report")
            review_complete = (
                all(item["id"] in reviewed for item in analysis["findings"])
                and analysis.get("status", "ready") == "ready"
                and not analysis.get("limitations")
                and not analysis.get("warnings")
                and not (isinstance(report, dict) and report.get("pending"))
            )
        context: dict[str, Any] = {
            "recordingId": claim.recording_id,
            "actionId": claim.action_id,
            "snapshotId": claim.snapshot_id,
            "outputs": copy.deepcopy(outputs),
            "decisions": copy.deepcopy(decisions),
            "clarification": claim.clarification,
        }
        if name in {"asr", "emotions"}:
            context["audio"] = audio
        if name == "feedback":
            context["approvedFindings"] = copy.deepcopy(approved)
            context["reviewComplete"] = review_complete
        context["checkpoint"] = lease.stage_checkpoint()
        try:
            result = execute(name, context)
        finally:
            lease.close_checkpoint()
        value = _validated_output(name, result, outputs)
        lease.check()
        keys[name] = put_json(backend, claim.recording_id, name, value)
        outputs[name] = value
    feedback = outputs["feedback"]
    if not review_complete:
        readiness = "not_ready"
    elif not approved:
        readiness = "empty"
    elif feedback.get("status") in {"not_ready", "awaiting_block7"}:
        readiness = feedback["status"]
    elif not feedback["feedback"].strip() or not isinstance(feedback.get("block7"), dict):
        readiness = "awaiting_block7"
    else:
        readiness = "draft"
    stage_status = {
        name: value.get("status", "ready")
        for name, value in outputs.items()
        if name != "feedback"
    }
    # The stage produced a valid handoff, not necessarily a B7 letter. Keep B7
    # readiness separate so partial analysis remains readable by the API/UI.
    stage_status["feedback"] = (
        "ready"
        if readiness in {"draft", "empty"} and feedback.get("status") != "partial"
        else "partial"
    )
    warnings = {
        name: copy.deepcopy(value["warnings"])
        for name, value in outputs.items()
        if "warnings" in value
    }
    limitations = {
        name: copy.deepcopy(value["limitations"])
        for name, value in outputs.items()
        if "limitations" in value
    }
    partial = (
        any(status != "ready" for status in stage_status.values())
        or any(warnings.values())
        or any(limitations.values())
    )
    findings = public_findings(outputs["analysis"]["findings"])
    analysis_report = outputs["analysis"].get("report")
    projection = {
        "version": claim.version + 1,
        "segments": public_segments(
            outputs["asr"]["segments"], findings, outputs["emotions"]["emotions"]
        ),
        "summary": outputs["summary"]["summary"],
        "findings": findings,
        "recommendations": copy.deepcopy(outputs["analysis"].get("recommendations", [])),
        "feedback": "",
        "block7Report": None,
        "feedbackStatus": readiness,
        "feedbackReadiness": readiness,
        "reviewComplete": review_complete,
        "analysisPending": bool(isinstance(analysis_report, dict) and analysis_report.get("pending")),
        "status": "partial" if partial else "ready",
        "stageStatus": stage_status,
        "warnings": warnings,
        "limitations": limitations,
        "outputs": keys,
        "decisionHistory": claim.decisions,
    }
    carried_decisions = (
        [{**item, "resultVersion": claim.version + 1} for item in current_decisions]
        if preserve else []
    )
    if readiness == "draft":
        # Model polish is separate from confirmed-only human feedback and the
        # immediately available deterministic operatorDraft. Never send it.
        block7 = feedback.get("block7", {})
        projection["block7Report"] = {
            "feedback": feedback["feedback"],
            **{
                key: copy.deepcopy(block7[key])
                for key in ("items", "pattern", "dialogue")
                if isinstance(block7, dict) and key in block7
            },
            "decisions": review_decisions(claim.version + 1, carried_decisions),
        }
    apply_review(projection, carried_decisions)
    lease.check()
    return put_json(backend, claim.recording_id, "manifest", projection), preserve


def run_once(
    execute: Execute,
    *,
    lease_seconds: int = 120,
    attempt_seconds: int | None = None,
    recording_id: str | None = None,
    on_claim: Callable[[Claim], None] | None = None,
) -> bool:
    """Claim at most one rerun. True means work claimed, not necessarily success.

    Callback: execute(stage, context) -> stage dictionary. Fixed errors are stored
    in action.error; raw model/storage/SQL exceptions must never reach clients.
    An expired/reclaimed attempt leaves both action and recording untouched.

    outputs always contains canonical stage data. Feedback additionally receives
    approvedFindings, all current decisions (including reject), and reviewComplete
    computed against ALL findings, never just the approved subset. A valid empty
    B7 handoff may be published as partial with separate feedbackReadiness.
    Partial B3 or unresolved B3 warnings/limitations prevent reviewComplete.

    There is no automatic heartbeat. context["checkpoint"](n) is optional:
    call it only on real progress, with increasing integers within that stage.
    Without progress, each callback must finish within lease_seconds. Even with
    checkpoints, attempt_seconds bounds the entire attempt (default: five leases).
    recording_id scopes the SQL claim, not a post-claim filter. on_claim runs
    after claim commit but before any artifact/audio I/O or stage execution; a
    raised exception fails closed and is recorded as claim_not_authorized.
    """
    if type(lease_seconds) is not int or lease_seconds <= 0:
        raise ValueError("lease_seconds must be a positive integer")
    if attempt_seconds is None:
        attempt_seconds = lease_seconds * len(STAGES)
    if type(attempt_seconds) is not int or attempt_seconds <= 0:
        raise ValueError("attempt_seconds must be a positive integer")
    if recording_id is not None and (not isinstance(recording_id, str) or not recording_id):
        raise ValueError("recording_id must be a nonempty string or None")
    if on_claim is not None and not callable(on_claim):
        raise ValueError("on_claim must be callable or None")
    try:
        seconds = min(lease_seconds, attempt_seconds)
        claim = (
            _claim(seconds) if recording_id is None
            else _claim(seconds, recording_id=recording_id)
        )
    except Exception:  # noqa: BLE001 -- sanitize connection/configuration failures
        raise WorkspaceError("queue_unavailable") from None
    if claim is None:
        return False
    authorized = on_claim is None
    try:
        with _Lease(claim, lease_seconds, attempt_seconds=attempt_seconds) as lease:
            if on_claim is not None:
                on_claim(claim)
                authorized = True
            key, preserve = _prepare(claim, execute, lease)
            lease.check()
        _finish(claim, key, preserve_decisions=preserve)
    except Exception as error:  # noqa: BLE001 -- arbitrary callbacks are a security boundary
        # Never trust exception messages, including exceptions from callbacks.
        # Failure recording itself is fenced; DB outage leaves an expiring lease.
        code = "pipeline_failed" if authorized else "claim_not_authorized"
        if (
            authorized
            and isinstance(error, WorkspaceError)
            and len(error.args) == 1
            and isinstance(error.args[0], str)
            and error.args[0] in SAFE_FAILURES
        ):
            code = error.args[0]
        try:
            _fail(claim, code)
        except Exception:  # noqa: BLE001 -- no raw database exceptions in reports
            raise WorkspaceError("queue_unavailable") from None
    return True
