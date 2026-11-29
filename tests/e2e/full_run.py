"""Explicit D13 gate: python -m tests.e2e.full_run --mode offline.

No TestClient, pytest collection, paid calls by default, production edits or
shared services. Exit 0 PASS, 1 assertion/implementation RED, 2 prerequisite BLOCKED.
"""

import argparse
import base64
import ipaddress
import json
import math
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

from tests.e2e import diagnostics
from tests.e2e.artifact_checks import immutable, persisted
from tests.e2e.browser_flow import UI
from tests.e2e.runtime import (
    BUCKET,
    RAW_PREFIX,
    Blocked,
    Runtime,
    evidence,
    prerequisites,
    require,
)

STAGES = ["asr", "emotions", "analysis", "summary", "feedback"]
OWNER = "Изолированный оператор D13"
OPERATOR_ID = "d13-" + uuid4().hex[:12]
EDIT = "Сначала сообщать цену, затем уточнять детали заказа."


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("offline", "live"))
    parser.add_argument(
        "--browser-channel", choices=("chrome", "msedge"), default="msedge"
    )
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--worker-timeout", type=int, default=None)
    parser.add_argument("--spoken-mp3", type=Path)
    parser.add_argument("--confirm-synthetic-speech", action="store_true")
    parser.add_argument("--authorize-live", action="store_true")
    parser.add_argument("--budget-usd", type=float)
    parser.add_argument("--weights", type=Path, action="append", default=[])
    parser.add_argument(
        "--live-env", action="append", default=[], metavar="PRODUCTION_ENV_NAME"
    )
    for field in (
        "provider-url",
        "provider-key",
        "provider-model",
        "block4-url",
        "block5-url",
    ):
        parser.add_argument(f"--{field}-env", metavar="PRODUCTION_ENV_NAME")
    args = parser.parse_args()
    if args.worker_timeout is None:
        args.worker_timeout = 180 if args.mode == "offline" else 900
    if not 1 <= args.worker_timeout <= 1800:
        parser.error("--worker-timeout must be 1..1800 seconds")
    return args


def live_preflight(args):
    """Explicit opt-in BEFORE launching any service or production worker.

    Names are supplied rather than guessed from private stage implementation.
    Values never appear in output. A budget is authorization, not a provider-side
    enforced spending cap; the operator must configure that separately.
    """
    if args.mode == "offline":
        if args.live_env or args.authorize_live or args.spoken_mp3 or args.weights:
            raise Blocked(
                "Offline refuses live credentials, weights and external audio inputs"
            )
        return {}
    if (
        not args.authorize_live
        or not args.budget_usd
        or not math.isfinite(args.budget_usd)
        or args.budget_usd <= 0
    ):
        raise Blocked(
            "Live requires --authorize-live and a positive explicit --budget-usd"
        )
    if (
        not args.confirm_synthetic_speech
        or not args.spoken_mp3
        or not args.spoken_mp3.is_file()
    ):
        raise Blocked(
            "Live requires an explicitly authorized synthetic spoken MP3, not the offline tone"
        )
    if (
        args.spoken_mp3.suffix.lower() != ".mp3"
        or not 1000 < args.spoken_mp3.stat().st_size <= 30 * 1024 * 1024
    ):
        raise Blocked(
            "Live synthetic speech fixture must be a playable MP3 below 30 MiB"
        )
    if not args.weights:
        raise Blocked(
            "Live requires explicit --weights paths for all required local models"
        )
    for path in args.weights:
        candidates = (
            [path]
            if path.is_file()
            else list(path.glob("**/*"))
            if path.is_dir()
            else []
        )
        if not any(
            p.is_file()
            and p.suffix.lower()
            in (".pt", ".pth", ".bin", ".onnx", ".safetensors", ".ckpt")
            and p.stat().st_size > 0
            for p in candidates
        ):
            raise Blocked("Live required model weights are absent or empty")
    slots = [
        args.provider_url_env,
        args.provider_key_env,
        args.provider_model_env,
        args.block4_url_env,
        args.block5_url_env,
    ]
    if not all(slots):
        raise Blocked(
            "Live requires explicit provider URL/key/model and internal B4/B5 environment names"
        )
    names = set(args.live_env + slots)
    names.add("BLOCK5_SNAPSHOT_ID")
    forbidden = re.compile(
        r"^(PG.*|AWS.*|S3.*|PYTHON.*|PATH|HOME.*|USER.*|APPDATA|LOCALAPPDATA|TMP.*|TEMP|E2E_.*|.*DATABASE.*|.*DSN.*|.*PROXY.*|.*TELEGRAM.*|.*SMTP.*|.*MAIL.*|.*NOTIFY.*|RECORDINGS_.*|APP_ENV|LD_.*|DYLD_.*|NODE.*|UVICORN.*|COMSPEC|PATHEXT|SYSTEM.*|WINDIR|PROGRAM.*|VIRTUAL_ENV|BASH_ENV|COMPLUS.*)$",
        re.I,
    )
    if any(
        not re.fullmatch(r"[A-Z][A-Z0-9_]*", n) or forbidden.fullmatch(n) for n in names
    ):
        raise Blocked(
            "Live environment may not override isolation, routing, notifications or Python settings"
        )
    if any(not os.environ.get(n, "").strip() for n in names):
        raise Blocked(
            "Live required production settings or pinned B5 snapshot are missing"
        )
    env = {n: os.environ[n] for n in names}
    for name in (args.provider_url_env, args.block4_url_env, args.block5_url_env):
        url = urlsplit(env[name])
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise Blocked(
                "Live service URLs must be explicit HTTP(S), without embedded credentials or query"
            )
        if name != args.provider_url_env:
            try:
                address = ipaddress.ip_address(url.hostname)
                internal = (
                    address.is_private
                    or address.is_loopback
                    or address in ipaddress.ip_network("100.64.0.0/10")
                )
            except ValueError:
                internal = url.hostname == "localhost" or url.hostname.endswith(
                    (".internal", ".local", ".ts.net")
                )
            if not internal:
                raise Blocked("B4/B5 must be explicit internal service URLs")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", env["BLOCK5_SNAPSHOT_ID"]):
        raise Blocked(
            "Live B5 snapshot must be its pinned content SHA, not a catalogue numeric ID"
        )
    # No provider/model request. Only explicitly authorized internal TCP readiness;
    # wire contract, pinned policy and model compatibility remain real worker checks.
    for name in (args.block4_url_env, args.block5_url_env):
        url = urlsplit(env[name])
        port = url.port or (443 if url.scheme == "https" else 80)
        try:
            addresses = socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)
            for address in addresses:
                ip = ipaddress.ip_address(str(address[4][0]))
                if (
                    not (
                        (ip.is_private or ip.is_loopback)
                        or ip in ipaddress.ip_network("100.64.0.0/10")
                    )
                    or ip.is_unspecified
                    or ip.is_multicast
                    or ip.is_link_local
                ):
                    raise Blocked("B4/B5 DNS must resolve only to internal addresses")
            with socket.create_connection((url.hostname, port), timeout=3):
                pass
        except (OSError, ValueError):
            raise Blocked("Required internal B4/B5 endpoint is unreachable") from None
    return env


def response_json(response, expected, label):
    require(
        response.status == expected,
        f"{label}: expected HTTP {expected}, got {response.status}",
    )
    return response.json()


def get(context, runtime, path, expected=200):
    with diagnostics.operation(action="http-get", expected_role="none"):
        return response_json(
            context.request.get(runtime.base + path, timeout=10_000, max_redirects=0),
            expected,
            "GET " + path,
        )


def workspace(context, runtime, recording_id):
    state = get(context, runtime, f"/api/calls/{recording_id}/workspace")
    require(
        type(state.get("revision")) is int and state["revision"] >= 0,
        "Revision must be a persisted integer",
    )
    require(
        all(
            isinstance(state.get(k), list) for k in ("messages", "actions", "decisions")
        ),
        "Workspace envelope missing ordered arrays",
    )
    require(
        "result" in state,
        "Workspace must distinguish status from last successful result",
    )
    return state


def new_action(before, after, stage, kind="rerun"):
    ids = {a["id"] for a in before["actions"]}
    added = [a for a in after["actions"] if a["id"] not in ids]
    require(len(added) == 1, "One user request must enqueue exactly one action")
    action = added[0]
    require(
        action["kind"] == kind
        and action["stage"] == stage
        and action["status"] == "pending",
        "New action must be pending with the requested kind/stage",
    )
    require(
        after["revision"] == before["revision"] + 1,
        "Chat mutation must increment revision once",
    )
    return action


def process_action(
    runtime, context, recording_id, action, *, stages, fail_stage=None, prior=None
):
    """Observe durable claim and terminal state while an actual worker runs."""
    diagnostics.mark(
        phase="worker",
        step="process-queued-action",
        action="poll-action",
        expected_role="none",
    )
    queued = workspace(context, runtime, recording_id)
    require(
        next(a for a in queued["actions"] if a["id"] == action["id"])["status"]
        == "pending",
        "Only the separately started worker may claim this pending action",
    )
    deadline = time.monotonic() + runtime.args.worker_timeout
    worker = runtime.start_worker(fail_stage=fail_stage)
    attempts = 1  # At most three launches total, never three additional retries.
    observed = {"pending"}
    unchanged = True
    while True:
        require(time.monotonic() < deadline, "Production worker action timeout")
        state = workspace(context, runtime, recording_id)
        current = next(a for a in state["actions"] if a["id"] == action["id"])
        observed.add(current["status"])
        unchanged = unchanged and (
            state["revision"] == queued["revision"]
            and state["result"] == queued["result"]
        )
        if current["status"] == "running":
            require(
                state["revision"] > queued["revision"],
                "Worker claim must persist a new revision",
            )
        if current["status"] in ("failed", "succeeded"):
            break
        worker_exit = worker.process.poll()
        if worker_exit is not None:
            # --once means at most one claim. A locked recording can produce a
            # legal effect-free exit; HTTP may also have observed stale status.
            fresh = workspace(context, runtime, recording_id)
            fresh_current = next(a for a in fresh["actions"] if a["id"] == action["id"])
            if fresh_current["status"] in ("failed", "succeeded"):
                state, current = fresh, fresh_current
                observed.add(current["status"])
                break  # Publication is never a reason to launch another worker.
            require(
                runtime.args.mode == "offline"
                and worker_exit == 0
                and observed == {"pending"}
                and unchanged
                and fresh_current["status"] == "pending"
                and fresh["revision"] == queued["revision"]
                and fresh["result"] == queued["result"]
                and not runtime.audit.exists(),
                "Exited worker must prove an effect-free offline no-claim attempt",
            )
            require(
                attempts < 3 and time.monotonic() < deadline,
                "Bounded no-claim attempts exhausted",
            )
            time.sleep(0.1)
            require(time.monotonic() < deadline, "Production worker action timeout")
            worker = runtime.start_worker(fail_stage=fail_stage)
            attempts += 1
            continue
        require(time.monotonic() < deadline, "Production worker action timeout")
        if prior is not None:
            require(
                state["result"] == prior,
                "Prior successful result must survive while rerun is pending/running",
            )
        time.sleep(0.1)
    remaining = deadline - time.monotonic()
    require(remaining > 0, "Production worker action timeout")
    try:
        exitcode = worker.process.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        raise AssertionError("Production --once worker did not exit") from None
    # Some CLIs use nonzero for a persisted failure; successful actions must exit 0.
    if fail_stage is None:
        require(
            exitcode == 0 and current["status"] == "succeeded",
            "Real worker must publish successful action, not merely start",
        )
    else:
        require(
            current["status"] == "failed" and state["result"] == prior,
            "Inference failure must preserve the prior successful result",
        )
    if runtime.args.mode == "offline":
        require(
            "running" in observed,
            "Worker claim must be observable as running before completion",
        )
        audit = [
            json.loads(line)
            for line in runtime.audit.read_text(encoding="utf-8").splitlines()
        ]
        require(
            [event["stage"] for event in audit] == stages,
            "Actual production run_once must invoke exactly the dependent stages",
        )
        require(
            all(
                e["recordingId"] == recording_id and e["actionId"] == action["id"]
                for e in audit
            ),
            "Stage execution must belong to the queued call/action",
        )
    require(
        state["revision"] >= queued["revision"] + 2,
        "Worker claim/publication must persist revision transitions",
    )
    evidence(
        "worker durable pending/running/"
        + current["status"]
        + "; stage path "
        + ",".join(stages)
    )
    return state


def wait_rendered_result(ui, state):
    """Observe the UI's polling catch-up; never rewrite/retry its mutations."""
    with diagnostics.operation(
        phase="rerun",
        step="wait-current-ui-state",
        action="assert-visible",
        expected_role="text-or-textarea",
    ):
        ui.close_chat()
        ui.visible_text(f"Ревизия {state['revision']}")
        ui.visible_text(f"Версия результата {state['result']['version']}")


def validate_result(result):
    require(
        isinstance(result, dict) and type(result.get("version")) is int,
        "Worker must publish a versioned result",
    )
    require(
        isinstance(result.get("summary"), str) and bool(result["summary"].strip()),
        "A real supervisor summary is required",
    )
    require(
        isinstance(result.get("feedback"), str),
        "Saved feedback must have a separate result field",
    )
    segments = result.get("segments")
    findings = result.get("findings")
    if not isinstance(segments, list) or not segments:
        raise AssertionError("Result must contain the original ordered transcript")
    if not isinstance(findings, list) or not findings:
        raise AssertionError(
            "This synthetic acceptance fixture must produce a reviewable cited finding"
        )
    ids = {s["id"] for s in segments}
    require(
        all(
            isinstance(s["text"], str)
            and s["text"].strip()
            and (s["startMs"] is None or isinstance(s["startMs"], (int, float)))
            for s in segments
        ),
        "Transcript text/timing shape invalid",
    )
    require(
        all(
            f["segmentIds"]
            and set(f["segmentIds"]) <= ids
            and f["recommendation"].strip()
            for f in findings
        ),
        "Every finding must cite actual transcript segments",
    )


def artifacts(runtime):
    paginator = runtime.s3.get_paginator("list_objects_v2")
    objects = {}
    for page in paginator.paginate(Bucket=BUCKET):
        for item in page.get("Contents", []):
            key = item["Key"]
            if not key.endswith(".mp3"):
                reply = runtime.s3.get_object(Bucket=BUCKET, Key=key)
                try:
                    body = reply["Body"].read()
                finally:
                    reply["Body"].close()
                objects[key] = body
    return objects


@diagnostics.traced(
    phase="session", step="fresh-browser", action="validate", expected_role="none"
)
def start_session(context, runtime, ui):
    require(
        not any(cookie["name"] == "skynet_recordings" for cookie in context.cookies()),
        "Fresh browser must not have a preseeded private session cookie",
    )
    require(
        get(context, runtime, "/api/calls/access")["unlocked"] is False,
        "Fresh browser must start without private access",
    )
    ui.open_workspace()
    require(
        get(context, runtime, "/api/calls/access")["unlocked"] is True,
        "UI automatic bootstrap must unlock the private HTTP client",
    )
    evidence("actual production frontend/dist loaded in real Chromium")
    evidence("UI automatic workspace bootstrap creates real private session")


def protected(context, runtime, recording_id, public_id, private_texts=()):
    diagnostics.mark(
        phase="authorization",
        step="anonymous-separation",
        action="http-get",
        expected_role="none",
    )
    require(
        get(context, runtime, "/api/calls/access")["unlocked"] is False,
        "Separate anonymous context must not share the UI session",
    )
    for rid in (recording_id, public_id):
        denied = get(context, runtime, f"/api/calls/{rid}/workspace", 401)
        require(
            all(
                text not in json.dumps(denied, ensure_ascii=False)
                for text in (OWNER, EDIT, *private_texts)
            ),
            "Anonymous workspace denial must not reveal private content",
        )
        for endpoint, payload in (
            (
                "chat",
                {"text": "Нельзя", "expectedRevision": 0, "requestId": uuid4().hex},
            ),
            (
                "decision",
                {
                    "findingId": "absent",
                    "decision": "accept",
                    "expectedRevision": 0,
                    "requestId": uuid4().hex,
                },
            ),
        ):
            response_json(
                context.request.post(
                    runtime.base + f"/api/calls/{rid}/workspace/{endpoint}",
                    data=payload,
                    timeout=10_000,
                    max_redirects=0,
                ),
                401,
                "anonymous workspace mutation",
            )
    get(context, runtime, "/api/calls/workspace/folders", 401)
    get(context, runtime, f"/api/calls/workspace/folders/{OPERATOR_ID}", 401)
    response = context.request.get(
        runtime.base + f"/api/calls/{recording_id}/audio",
        timeout=10_000,
        max_redirects=0,
    )
    require(response.status == 401, "Private uploaded MP3 must not be public")
    response = context.request.get(
        runtime.base + f"/api/calls/{public_id}/audio", timeout=10_000, max_redirects=0
    )
    require(response.status == 200, "Existing public playback must remain available")
    descriptor = get(context, runtime, f"/api/calls/{public_id}")
    require(
        OWNER not in json.dumps(descriptor, ensure_ascii=False)
        and "operatorName" not in descriptor,
        "Public descriptor must not reveal assigned operator",
    )
    # Do not navigate this context to the SPA: a trusted loopback UI visit now
    # deliberately grants an initial session. Exercise anonymous HTTP only.
    require(
        get(context, runtime, "/api/calls/access")["unlocked"] is False,
        "Anonymous HTTP checks must not acquire a private session",
    )
    evidence(
        "anonymous public playback separated from private folders/chat/decisions/audio"
    )


def ranges(context, runtime, recording_id):
    diagnostics.mark(
        phase="playback", step="byte-ranges", action="http-get", expected_role="none"
    )
    path = runtime.base + f"/api/calls/{recording_id}/audio"
    for value, expected, content_range in (
        ("bytes=0-127", runtime.audio[:128], f"bytes 0-127/{len(runtime.audio)}"),
        (
            "bytes=-23",
            runtime.audio[-23:],
            f"bytes {len(runtime.audio) - 23}-{len(runtime.audio) - 1}/{len(runtime.audio)}",
        ),
    ):
        reply = context.request.get(
            path, headers={"Range": value}, timeout=10_000, max_redirects=0
        )
        require(
            reply.status == 206 and reply.body() == expected,
            "Authenticated range must return exact MP3 bytes with 206",
        )
        require(
            reply.headers.get("content-range") == content_range
            and reply.headers.get("accept-ranges") == "bytes",
            "Ranged playback headers invalid",
        )
    reply = context.request.get(
        path, headers={"Range": "bytes=999999999-"}, timeout=10_000, max_redirects=0
    )
    require(reply.status == 416, "Unsatisfiable audio range must return 416")
    evidence("exact raw MP3 prefix/suffix byte ranges and 416")


def reload_page(page, step, ui):
    with diagnostics.operation(
        phase="reload", step=step, action="wait-navigation", expected_role="document"
    ):
        page.reload(wait_until="networkidle")
        ui.open_chat()


def scenario(runtime):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        diagnostics.mark(
            phase="browser", step="launch", action="launch", expected_role="none"
        )
        try:
            browser = playwright.chromium.launch(
                channel=runtime.args.browser_channel,
                headless=not runtime.args.headed,
                timeout=30_000,
                env=runtime.browser_env,
                args=[
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--no-proxy-server",
                ],
            )
        except Exception:
            raise Blocked(
                "Installed system Chrome/Edge could not start; no browser download attempted"
            ) from None
        try:
            context = browser.new_context(
                base_url=runtime.base, service_workers="block"
            )
            anonymous = browser.new_context(
                base_url=runtime.base, service_workers="block"
            )
            for ctx in (context, anonymous):
                ctx.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if urlsplit(route.request.url).netloc
                        == urlsplit(runtime.base).netloc
                        else route.abort()
                    ),
                )
                ctx.route_web_socket("**/*", lambda ws: ws.close())
            page = context.new_page()
            ui = UI(page, runtime.base)
            # Decode prerequisite only. Playback/seek acceptance below MUST use
            # the product's actual buttons/slider, never media-property writes.
            ui.decode_fixture(
                "data:audio/mpeg;base64,"
                + base64.b64encode(runtime.audio).decode("ascii")
            )
            evidence("system Chromium decodes the synthetic MP3")
            start_session(context, runtime, ui)
            diagnostics.mark(
                phase="workspace",
                step="read-private-folders",
                action="http-get",
                expected_role="none",
            )
            # Baseline RED is a feature assertion here (404 != 200), after actual
            # PG/migrations/S3/browser/MP3/static serving/session have worked.
            folders = get(context, runtime, "/api/calls/workspace/folders")["folders"]
            require(folders == [], "A fresh private database must not inherit folders")

            public_ids = json.loads(runtime.manifest.read_text(encoding="utf-8"))
            require(
                bool(public_ids), "Documented public recording allowlist must exist"
            )
            public_id = public_ids[0]
            runtime.s3.put_object(
                Bucket=BUCKET,
                Key=f"{RAW_PREFIX}{public_id}.mp3",
                Body=runtime.audio,
                ContentType="audio/mpeg",
                Metadata={
                    "name": quote("Публичный синтетический пример.mp3"),
                    "duration": "12",
                    "operator-id": "public-e2e-owner",
                    "operator-name": quote(OWNER),
                },
            )
            record = ui.upload(runtime.audio_path, OPERATOR_ID, OWNER)
            diagnostics.mark(
                phase="upload",
                step="verify-raw-and-owner",
                action="validate",
                expected_role="none",
            )
            recording_id = record["id"]
            raw_key = f"{RAW_PREFIX}{recording_id}.mp3"
            reply = runtime.s3.get_object(Bucket=BUCKET, Key=raw_key)
            try:
                require(
                    reply["Body"].read() == runtime.audio,
                    "Actual HTTP upload must preserve original raw S3 MP3",
                )
            finally:
                reply["Body"].close()
            initial = workspace(context, runtime, recording_id)
            pending = [
                a
                for a in initial["actions"]
                if a["kind"] == "rerun" and a["status"] == "pending"
            ]
            require(
                len(pending) == 1
                and pending[0]["stage"] == "asr"
                and initial["result"] is None,
                "Assigned UI upload must enqueue initial ASR, not fake an immediate result",
            )
            folders = get(context, runtime, "/api/calls/workspace/folders")["folders"]
            require(
                any(
                    f["operatorId"] == OPERATOR_ID
                    and f["operatorName"] == OWNER
                    and f["count"] == 1
                    for f in folders
                ),
                "Uploaded recording must belong to persistent owner folder",
            )
            folder = get(
                context, runtime, f"/api/calls/workspace/folders/{OPERATOR_ID}"
            )["records"]
            require(
                any(r["id"] == recording_id for r in folder),
                "Folder must contain actual S3 recording",
            )
            evidence(
                "UI operator assignment/upload, exact raw S3 bytes, durable owner folder, pending ASR"
            )
            protected(anonymous, runtime, recording_id, public_id)
            ui.visit_by_folder(OWNER, record["title"], recording_id)
            ui.playable()
            ranges(context, runtime, recording_id)

            before = initial
            diagnostics.mark(
                phase="chat",
                step="clarify-rerun",
                action="validate",
                expected_role="none",
            )
            question = ui.chat(recording_id, "Повтори обработку")
            require(
                question["actions"] == before["actions"],
                "Ambiguous rerun must not schedule a guessed stage",
            )
            clarification = question["messages"][-1]
            require(
                clarification["role"] == "assistant"
                and "?" in clarification["text"]
                and re.search(
                    r"этап|стади|распозна|эмоци|анализ|сводк|содержан",
                    clarification["text"],
                    re.I,
                ),
                "Ambiguous rerun requires a plausible stage clarification, not a generic acknowledgement",
            )
            ui.chat_history(question)
            runtime.restart()
            reload_page(page, "clarification", ui)
            require(
                workspace(context, runtime, recording_id) == question,
                "Clarification must survive server restart + UI reload",
            )
            ui.chat_history(question)
            evidence(
                "UI ambiguous chat and plausible clarification survive actual server restart/reload"
            )

            missing = ui.chat(recording_id, "Измени правила компании")
            diagnostics.mark(
                phase="policy",
                step="propose-without-publication",
                action="validate",
                expected_role="none",
            )
            require(
                missing["actions"] == question["actions"]
                and "?" in missing["messages"][-1]["text"],
                "Incomplete policy proposal must ask for details",
            )
            proposed = ui.chat(
                recording_id,
                "Измени правило компании: оператор должен назвать цену до подтверждения заказа.",
            )
            policy = new_action(missing, proposed, "policy", "policy")
            require(
                not re.search(
                    r"правило применено|правила обновлены|успешно опубликовано",
                    proposed["messages"][-1]["text"],
                    re.I,
                ),
                "Shared UI must not claim global policy publication",
            )
            evidence(
                "UI policy details question and concrete pending proposal, not publication"
            )

            done = process_action(
                runtime, context, recording_id, pending[0], stages=STAGES
            )
            diagnostics.mark(
                phase="artifacts",
                step="published-evidence",
                action="validate",
                expected_role="none",
            )
            validate_result(done["result"])
            require(
                next(a for a in done["actions"] if a["id"] == policy["id"])["status"]
                == "pending",
                "Worker must not publish shared-user policy proposal",
            )
            old_artifacts = artifacts(runtime)
            persisted(old_artifacts, done["result"])
            result = done["result"]
            reload_page(page, "published-result", ui)
            ui.chat_history(done)
            ui.close_chat()
            ui.visible_text(result["summary"])
            evidence_findings = (
                result["findings"]
                if runtime.args.mode == "offline"
                else result["findings"][:1]
            )
            for finding in evidence_findings:
                ui.show_evidence(finding, result["segments"])
            evidence(
                "versioned result, expanded citation evidence and timed seeks; actual JSON artifacts in S3"
            )

            diagnostics.mark(
                phase="review",
                step="decisions-and-feedback",
                action="validate",
                expected_role="none",
            )
            if runtime.args.mode == "offline":
                by_id = {f["id"]: f for f in result["findings"]}
                state = ui.review(recording_id, by_id["late-price"], "accept")
                require(
                    "Озвучивать стоимость раньше." in state["result"]["feedback"],
                    "Accepted finding must enter saved human feedback",
                )
                state = ui.review(recording_id, by_id["late-price"], "edit", EDIT)
                require(
                    EDIT in state["result"]["feedback"],
                    "Edited recommendation must replace accepted feedback",
                )
                state = ui.review(recording_id, by_id["address"], "reject")
                require(
                    by_id["address"]["recommendation"]
                    not in state["result"]["feedback"],
                    "Dismissed address finding must not enter saved feedback",
                )
                state = ui.review(recording_id, by_id["courtesy"], "reject")
            else:
                # No wording, exact count, finding ID, timestamp or stage output
                # expectation is borrowed from the offline inference fixtures.
                state = ui.review(recording_id, result["findings"][0], "accept")
                require(
                    result["findings"][0]["recommendation"]
                    in state["result"]["feedback"],
                    "Live accepted recommendation must be saved as feedback",
                )
            feedback = state["result"]["feedback"]
            require(
                bool(feedback.strip()),
                "Review must produce persisted nonempty human feedback",
            )
            ui.visible_text(feedback)
            evidence(
                "UI cited finding accept/edit/reject and saved feedback"
                if runtime.args.mode == "offline"
                else "UI live cited finding acceptance and saved feedback"
            )
            runtime.restart()
            reload_page(page, "human-feedback", ui)
            require(
                workspace(context, runtime, recording_id) == state,
                "Saved decisions and exact human feedback must survive server restart before rerun",
            )
            ui.chat_history(state)
            ui.close_chat()
            ui.visible_text(feedback)
            evidence(
                "human feedback and decisions survive server restart + reload before rerun"
            )

            # Explicit named selection through UI chat, not a direct mutation API.
            diagnostics.mark(
                phase="rerun",
                step="selected-summary",
                action="validate",
                expected_role="none",
            )
            before = workspace(context, runtime, recording_id)
            queued = ui.chat(recording_id, "Пересоздай краткое содержание звонка")
            action = new_action(before, queued, "summary")
            require(
                queued["result"] == before["result"],
                "Queued rerun must retain last successful reviewed result",
            )
            rerun = process_action(
                runtime,
                context,
                recording_id,
                action,
                stages=["summary", "feedback"],
                prior=before["result"],
            )
            validate_result(rerun["result"])
            require(
                rerun["result"]["version"] > before["result"]["version"],
                "Successful rerun must publish a new result version",
            )
            require(
                rerun["result"]["segments"] == before["result"]["segments"]
                and rerun["result"]["findings"] == before["result"]["findings"],
                "Summary-only rerun must reuse immutable upstream evidence",
            )
            require(
                all(d in rerun["decisions"] for d in state["decisions"]),
                "Prior version decisions must remain retained",
            )
            after_artifacts = artifacts(runtime)
            immutable(old_artifacts, after_artifacts)
            persisted(after_artifacts, rerun["result"])
            evidence(
                "UI selected summary rerun, dependent stages, prior evidence/artifacts/decisions retained"
            )
            wait_rendered_result(ui, rerun)

            if runtime.args.mode == "offline":
                before = rerun
                queued = ui.chat(recording_id, "Пересоздай краткое содержание звонка")
                action = new_action(before, queued, "summary")
                rerun = process_action(
                    runtime,
                    context,
                    recording_id,
                    action,
                    stages=["summary"],
                    fail_stage="summary",
                    prior=before["result"],
                )
                require(
                    all(d in rerun["decisions"] for d in state["decisions"]),
                    "Failed rerun must retain prior review history",
                )

            durable_artifacts = artifacts(runtime)
            immutable(after_artifacts, durable_artifacts)
            runtime.restart()
            reload_page(page, "final-state", ui)
            require(
                workspace(context, runtime, recording_id) == rerun,
                "Result/actions/chat/decisions/feedback must survive actual restart",
            )
            require(
                artifacts(runtime) == durable_artifacts,
                "S3 artifact bytes must survive restart",
            )
            ui.chat_history(rerun)
            ui.close_chat()
            ui.visible_text(rerun["result"]["summary"])
            ui.visible_text(rerun["result"]["feedback"])
            ui.visit_by_folder(OWNER, record["title"], recording_id)
            ranges(context, runtime, recording_id)
            ui.playable()
            protected(
                anonymous,
                runtime,
                recording_id,
                public_id,
                private_texts=(rerun["result"]["summary"], feedback),
            )
            evidence(
                "final actual server restart/reload + folder revisit + durable state + ranged playable audio"
            )
        finally:
            browser.close()


def main():
    args = arguments()
    diagnostics.reset()
    try:
        diagnostics.mark(
            phase="preflight",
            step="live-prerequisites",
            action="validate",
            expected_role="none",
        )
        live_env = live_preflight(args)
        diagnostics.mark(step="installed-prerequisites")
        prerequisites()
        # Parent exists; all generated audio, browser profiles, PG and audit data
        # are disposable and removed after children have been shut down.
        scratch_parent = Path(tempfile.gettempdir()) / "opencode"
        if not scratch_parent.is_dir():
            raise Blocked(
                "An approved existing temporary opencode directory is required"
            )
        temporary = None
        try:
            with tempfile.TemporaryDirectory(
                prefix="final-e2e-", dir=scratch_parent
            ) as directory:
                temporary = Path(directory)
                with Runtime(temporary, args, live_env) as runtime:
                    with diagnostics.operation(phase="browser", step="scenario"):
                        scenario(runtime)
        finally:
            if temporary is not None and not temporary.exists():
                evidence("disposable runtime removed after owned-process cleanup")
        print(
            json.dumps(
                {
                    "status": "PASS",
                    "mode": args.mode,
                    "scope": "offline inference substitutes only; not ML accuracy"
                    if args.mode == "offline"
                    else "real configured stages; one synthetic fixture, not general model quality",
                }
            )
        )
        return 0
    except Blocked as error:
        diagnostics.report("BLOCKED", error)
        return 2
    except AssertionError as error:
        diagnostics.report("RED", error)
        return 1
    except KeyboardInterrupt as error:
        diagnostics.report("RED", error)
        return 1
    except Exception as error:
        # Driver/SDK exceptions may embed headers, bodies, env, entered access
        # code or child logs. Deliberately never print their message/traceback.
        diagnostics.report("RED", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
