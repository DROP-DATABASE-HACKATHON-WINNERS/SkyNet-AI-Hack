"""Explicit harness regressions; no app imports, services, models or pytest collection."""

import argparse
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from tests.e2e import diagnostics
from tests.e2e.artifact_checks import immutable, persisted
from tests.e2e.browser_flow import UI
from tests.e2e.isolation import clean_environment
from tests.e2e.processes import Child
from tests.e2e.runtime import command, evidence, require
from tests.e2e.ui_fixture import FINDING, ORIGIN, SEGMENTS, AccessibilityFixture


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        require(time.monotonic() < deadline, "Harness regression readiness timeout")
        time.sleep(0.02)


def alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def cleanup_probe(temp, env):
    diagnostics.mark(
        phase="regression",
        step="owned-descendant-cleanup",
        action="spawn",
        expected_role="none",
    )
    tick = temp / "unrelated-tick"
    sentinel = Child(
        [
            sys.executable,
            "-B",
            "-c",
            "import time; from pathlib import Path; time.sleep(1); Path(__import__('sys').argv[1]).touch(); time.sleep(30)",
            tick,
        ],
        env=env,
        cwd=temp,
    )
    try:
        for mode in ("early-exit", "timeout"):
            ready, late = temp / f"{mode}-ready", temp / f"{mode}-late"
            descendant = "import os,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(1.5); Path(sys.argv[2]).touch(); time.sleep(30)"
            root = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-B','-c',sys.argv[1],sys.argv[2],sys.argv[3]]); time.sleep(30 if sys.argv[4]=='timeout' else 0)"
            argv = [sys.executable, "-B", "-c", root, descendant, ready, late, mode]
            if mode == "early-exit":
                owned = Child(argv, env=env, cwd=temp)
                try:
                    require(
                        owned.process.wait(timeout=5) == 0,
                        "Owned root must exit before its descendant",
                    )
                    wait_until(ready.is_file)
                    require(
                        alive(int(ready.read_text())),
                        "Delayed descendant must outlive root before cleanup",
                    )
                    try:
                        raise AssertionError(
                            "Synthetic scenario failure after early root exit"
                        )
                    finally:
                        owned.stop()
                except AssertionError as error:
                    require(
                        str(error)
                        == "Synthetic scenario failure after early root exit",
                        "Early-exit cleanup regression failed",
                    )
                finally:
                    owned.stop()
                owned.stop()  # Idempotent; must not signal any recycled/unrelated PID.
            else:
                try:
                    command(
                        argv, env=env, cwd=temp, timeout=1, label="synthetic timeout"
                    )
                except AssertionError as error:
                    require(
                        str(error) == "synthetic timeout: subprocess timeout",
                        "Expected an actual bounded child timeout",
                    )
                else:
                    raise AssertionError("Timeout regression unexpectedly succeeded")
                require(
                    ready.is_file(), "Timeout probe must actually spawn its descendant"
                )
            require(
                not alive(int(ready.read_text())),
                "Owned delayed descendant survived cleanup",
            )
            time.sleep(1.7)
            require(
                not late.exists(), "Owned delayed descendant executed after cleanup"
            )
            require(
                sentinel.process.poll() is None and tick.is_file(),
                "Cleanup killed an unrelated sibling process",
            )
            evidence(
                "owned descendant stopped after "
                + mode
                + "; unrelated sibling remains alive"
            )
    finally:
        sentinel.stop()


def storage_probe():
    diagnostics.reset()  # The preceding expected timeout is not a gate failure.
    diagnostics.mark(
        phase="regression",
        step="artifact-packing",
        action="validate",
        expected_role="none",
    )
    result = {
        "segments": [
            {"id": "s", "speaker": "operator", "text": "Synthetic", "startMs": 0}
        ],
        "findings": [
            {
                "id": "f",
                "text": "Synthetic finding",
                "recommendation": "Synthetic advice",
                "segmentIds": ["s"],
            }
        ],
    }
    packed = {"one.json": json.dumps({"all-stages": result}).encode()}
    separate = {
        key + ".json": json.dumps({key: value}).encode()
        for key, value in result.items()
    }
    for objects in (packed, separate):
        persisted(objects, result)
        immutable(objects, {**objects, "later.json": b"{}"})
    for check in (
        lambda: persisted({}, result),
        lambda: persisted({"empty.json": b"{}"}, result),
        lambda: immutable(packed, {"one.json": b"{}"}),
        lambda: immutable(packed, {}),
    ):
        try:
            check()
        except AssertionError:
            pass
        else:
            raise AssertionError("Missing evidence or mutated artifacts were accepted")
    evidence(
        "single bundled and separate artifacts accepted; missing/empty/mutated/deleted evidence rejected"
    )


def diagnostic_timeout(ui):
    diagnostics.reset()
    diagnostics.mark(
        phase="upload",
        step="after-login-open-upload",
        action="click",
        expected_role="button-or-link",
    )
    # These deliberately sensitive-looking strings would appear in a raw driver
    # exception. They MUST NOT appear in any diagnostic output.
    ui.page.set_content(
        '<button disabled aria-label="private-model-cookie-env-response-sentinel">Upload</button>'
    )
    ui.page.set_default_timeout(150)
    ui.click(
        ui.page.get_by_role("button", name="private-model-cookie-env-response-sentinel")
    )
    raise AssertionError("Disabled button unexpectedly accepted a click")


def browser_probe(temp, env, browser_env, red):
    from playwright.sync_api import TimeoutError as BrowserTimeout
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="msedge",
            headless=True,
            env=browser_env,
            args=["--disable-background-networking"],
        )
        try:
            context = browser.new_context(service_workers="block")
            context.route("**/*", lambda route: route.abort())
            context.route_web_socket("**/*", lambda ws: ws.close())
            ui = UI(context.new_page(), "http://127.0.0.1")
            if red:
                diagnostic_timeout(ui)
                return
            output = io.StringIO()
            with redirect_stdout(output):
                try:
                    diagnostic_timeout(ui)
                except BrowserTimeout as error:
                    report = diagnostics.report("RED", error)
                else:
                    raise AssertionError("Expected a real Playwright TimeoutError")
            require(
                report
                == {
                    "status": "RED",
                    "phase": "upload",
                    "step": "after-login-open-upload",
                    "action": "click",
                    "expectedRole": "button-or-link",
                    "failure": "timeout",
                },
                "Timeout diagnostic lost the failing UI operation",
            )
            require(
                "private-model-cookie-env-response-sentinel" not in output.getvalue()
                and len(output.getvalue()) < 2048,
                "Diagnostics leaked raw text or exceeded its bound",
            )
            diagnostics.reset()
            evidence(
                "real post-login-shaped Playwright TimeoutError reports code-only step/action/role without raw text"
            )
            ffmpeg = shutil.which("ffmpeg")
            require(
                ffmpeg is not None, "Short media regression requires installed ffmpeg"
            )
            audio = temp / "short.mp3"
            command(
                [
                    ffmpeg,
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=duration=0.4",
                    "-codec:a",
                    "libmp3lame",
                    audio,
                ],
                env=env,
                cwd=temp,
            )
            source = "data:audio/mpeg;base64," + base64.b64encode(
                audio.read_bytes()
            ).decode("ascii")
            fixture = AccessibilityFixture(context, source)
            ui = UI(context.new_page(), ORIGIN)
            ui.page.goto(ORIGIN + "/calls", wait_until="networkidle")
            ui.upload(audio, "fixture-operator", "Fixture operator")
            require(
                fixture.posts == 1,
                "Delayed enabled upload button must be explicitly submitted once",
            )
            ui.visit_by_folder("Fixture operator", "Fixture recording", "fixture-call")
            require(
                urlsplit(ui.page.url).path == "/calls/fixture-call",
                "Async folder link must navigate to the call",
            )
            state = ui.chat("fixture-call", "Повтори обработку")
            ui.chat_history(state)
            ui.page.reload(wait_until="networkidle")
            require(
                not any(d.filter(visible=True).count() for d in ui.drawer_candidates()),
                "Reload fixture must begin with a closed drawer",
            )
            ui.chat_history(state)  # Must explicitly reopen before inspecting history.
            ui.review("fixture-call", FINDING, "accept")
            require(
                not any(d.filter(visible=True).count() for d in ui.drawer_candidates()),
                "Review must close the chat drawer",
            )
            ui.review("fixture-call", FINDING, "edit", "Updated fixture recommendation")
            ui.review("fixture-call", FINDING, "reject")
            evidence(
                "public upload/modal, delayed submit, async folder, reopened chat and scoped accept/edit/reject controls"
            )
            ui.playable()
            state = ui.page.locator("audio").evaluate(
                "a => ({duration:a.duration,time:a.currentTime})"
            )
            require(
                0 < state["time"] < state["duration"] < 1,
                "Seek must remain inside actual short audio duration",
            )
            evidence(
                "real Chromium button/slider playback and seek inside sub-second MP3 duration"
            )
            ui.show_evidence(FINDING, SEGMENTS)
            evidence(
                "expanded finding evidence, observed timed citation seek and no unknown-time seek button"
            )
            diagnostics.reset()
            ui.page.goto(
                ORIGIN + "/calls/fixture-call?broken-seek", wait_until="networkidle"
            )
            with redirect_stdout(io.StringIO()):
                try:
                    ui.show_evidence(FINDING, SEGMENTS)
                except BrowserTimeout as error:
                    report = diagnostics.report("RED", error)
                    require(
                        report["action"] == "wait-cited-seek",
                        "Broken citation must fail on observed seek, not another control",
                    )
                else:
                    raise AssertionError("No-op citation seek was incorrectly accepted")
            diagnostics.reset()
            ui.page.goto(
                ORIGIN + "/calls/fixture-call?unknown-seek", wait_until="networkidle"
            )
            with redirect_stdout(io.StringIO()):
                try:
                    ui.show_evidence(FINDING, SEGMENTS)
                except AssertionError as error:
                    require(
                        str(error) == "Unknown-time citation must have no seek button",
                        "Unknown-time regression failed at the wrong assertion",
                    )
                else:
                    raise AssertionError(
                        "Unknown-time seek button was incorrectly accepted"
                    )
            diagnostics.reset()
            evidence("no-op cited seek and an unknown-time seek button both rejected")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostics-red", action="store_true")
    args = parser.parse_args()
    diagnostics.reset()
    try:
        parent = Path(tempfile.gettempdir()) / "opencode"
        profile = os.environ.get("USERPROFILE")
        with tempfile.TemporaryDirectory(
            prefix="d13-regression-", dir=parent
        ) as directory:
            temp = Path(directory)
            env = clean_environment(temp)
            browser_env = dict(env)
            if os.name == "nt" and profile:
                browser_env["USERPROFILE"] = profile
            os.environ.clear()
            os.environ.update(env)
            if not args.diagnostics_red:
                cleanup_probe(temp, env)
                storage_probe()
            browser_probe(temp, env, browser_env, args.diagnostics_red)
        evidence("regression-owned processes and temporary files cleaned")
        print(json.dumps({"status": "PASS", "scope": "harness-regressions-only"}))
        return 0
    except Exception as error:
        diagnostics.report("RED", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
