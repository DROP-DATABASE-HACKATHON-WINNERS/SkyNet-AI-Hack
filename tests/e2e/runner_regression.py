"""Explicit runner guard checks; no production reads, workers or model calls."""

import io
import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.e2e import full_run as runner
from tests.e2e import server
from tests.e2e.browser_flow import UI
from tests.e2e.runtime import Runtime

STAGES = ["summary", "feedback"]


def state(status="pending", revision=10, version=1):
    return {
        "revision": revision,
        "result": {"version": version},
        "actions": [{"id": "a", "kind": "rerun", "stage": "summary", "status": status}],
        "messages": [],
        "decisions": [],
    }


class Audit:
    def __init__(self, present=False):
        self.present = present

    def exists(self):
        return self.present

    def read_text(self, *, encoding):
        return "\n".join(
            json.dumps({"stage": stage, "recordingId": "r", "actionId": "a"})
            for stage in STAGES
        )


class ScriptedRuntime:
    def __init__(
        self, states, exits, *, mode="offline", audits=(), advances=(), timeout=2.0
    ):
        self.args = SimpleNamespace(mode=mode, worker_timeout=timeout)
        self.states, self.exits = states, exits
        self.audits, self.advances = audits, advances
        self.reads, self.now = 0, 0.0
        self.starts, self.waits = [], []
        self.audit = Audit()

    def sleep(self, seconds):
        self.now += seconds

    def read(self, *_):
        index = self.reads
        self.reads += 1
        self.now += self.advances[index] if index < len(self.advances) else 0.01
        current = deepcopy(self.states[min(index, len(self.states) - 1)])
        if self.starts and current["actions"][0]["status"] in (
            "running",
            "succeeded",
            "failed",
        ):
            self.audit.present = True
        return current

    def start_worker(self, *, fail_stage):
        index = len(self.starts)
        if index >= len(self.exits):
            raise AssertionError("Unexpected extra worker launch")
        self.starts.append(self.now)
        self.audit = Audit(index < len(self.audits) and self.audits[index])
        exitcode = self.exits[index]

        def wait(*, timeout):
            self.waits.append(timeout)
            return 0 if exitcode is None else exitcode

        return SimpleNamespace(
            process=SimpleNamespace(poll=lambda: exitcode, wait=wait)
        )

    def execute(self):
        with (
            redirect_stdout(io.StringIO()),
            patch.object(runner, "workspace", side_effect=self.read),
            patch.object(runner.time, "monotonic", side_effect=lambda: self.now),
            patch.object(runner.time, "sleep", side_effect=self.sleep),
        ):
            return runner.process_action(
                self,
                None,
                "r",
                state()["actions"][0],
                stages=STAGES,
                prior=state()["result"],
            )


class RunnerChecks(unittest.TestCase):
    def test_fresh_session_requires_ui_bootstrap_between_access_checks(self):
        context = Mock()
        context.cookies.return_value = []
        events = []
        ui = SimpleNamespace(open_workspace=lambda: events.append("ui-bootstrap"))

        def access(*_):
            events.append("access")
            return {"unlocked": len(events) > 1}

        with redirect_stdout(io.StringIO()), patch.object(runner, "get", access):
            runner.start_session(context, None, ui)
        self.assertEqual(events, ["access", "ui-bootstrap", "access"])
        for cookie, statuses in (
            ([{"name": "skynet_recordings"}], [False, True]),
            ([], [True, True]),
            ([], [False, False]),
        ):
            with self.subTest(cookie=bool(cookie), statuses=statuses):
                context.cookies.return_value = cookie
                with (
                    redirect_stdout(io.StringIO()),
                    patch.object(
                        runner, "get", side_effect=[{"unlocked": s} for s in statuses]
                    ),
                    self.assertRaises(AssertionError),
                ):
                    runner.start_session(context, None, ui)

    def test_bootstrap_response_wait_is_installed_before_navigation(self):
        page = Mock()
        ui = UI(page, "http://127.0.0.1:8123")
        response = Mock(status=200)
        response.json.return_value = {"unlocked": True}
        wait = page.expect_response.return_value
        wait.__enter__ = Mock(return_value=SimpleNamespace(value=response))
        wait.__exit__ = Mock(return_value=False)

        def navigate():
            wait.__enter__.assert_called_once()

        with (
            redirect_stdout(io.StringIO()),
            patch.object(ui, "open", side_effect=navigate) as opened,
        ):
            ui.open_workspace()
        opened.assert_called_once_with()
        predicate = page.expect_response.call_args.args[0]
        reply = SimpleNamespace(
            url=ui.base + "/api/calls/workspace",
            request=SimpleNamespace(method="POST"),
        )
        self.assertTrue(predicate(reply))
        reply.request.method = "GET"
        self.assertFalse(predicate(reply))
        reply.request.method = "POST"
        reply.url = ui.base + "/api/calls/session"
        self.assertFalse(predicate(reply))
        for status, unlocked in ((403, False), (200, False)):
            response.status = status
            response.json.return_value = {"unlocked": unlocked}
            with (
                redirect_stdout(io.StringIO()),
                patch.object(ui, "open"),
                self.assertRaises(AssertionError),
            ):
                ui.open_workspace()

    def test_launcher_uses_actual_port_and_untrusted_proxy_headers(self):
        args = SimpleNamespace(port=8123, dist=Path("dist"), public_manifest=Mock())
        app, router, uvicorn = Mock(), object(), Mock()
        create_app, create_router = Mock(return_value=app), Mock(return_value=router)
        with (
            patch.object(server.argparse.ArgumentParser, "parse_args", return_value=args),
            patch.object(server, "install_network_guard"),
            patch.dict(
                "sys.modules",
                {
                    "uvicorn": uvicorn,
                    "api.main": SimpleNamespace(create_app=create_app),
                    "api.local_session": SimpleNamespace(create_router=create_router),
                    "api.recordings": SimpleNamespace(PUBLIC_RECORDING_IDS=("public",)),
                },
            ),
        ):
            server.main()
        create_router.assert_called_once_with(args.port)
        create_app.assert_called_once_with(static_dir=args.dist)
        app.include_router.assert_called_once_with(router)
        uvicorn.run.assert_called_once_with(
            app,
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            log_level="critical",
            proxy_headers=False,
        )

    def test_only_api_child_opts_in_to_local_session(self):
        runtime = Runtime.__new__(Runtime)
        runtime.temp, runtime.app_port = Path("disposable"), 8123
        runtime.base = "http://127.0.0.1:8123"
        runtime.env = {"APP_ENV": "test"}
        runtime.spawn, runtime.wait_http = Mock(), Mock()
        with redirect_stdout(io.StringIO()):
            runtime.start_server()
        self.assertEqual(runtime.env, {"APP_ENV": "test"})
        self.assertEqual(
            runtime.spawn.call_args.kwargs["env"],
            {"APP_ENV": "development", "SKYNET_LOCAL_BROWSER_SESSION": "1"},
        )

    def test_anonymous_checks_never_open_ui_or_bootstrap(self):
        runtime = SimpleNamespace(base="http://127.0.0.1:8123")
        context = Mock(spec=["request"])

        def get(url, **_):
            path = url.removeprefix(runtime.base)
            if path == "/api/calls/access":
                status, body = 200, {"unlocked": False}
            elif path in ("/api/calls/public", "/api/calls/public/audio"):
                status, body = 200, {"id": "public"}
            else:
                status, body = 401, {"detail": "Private access required"}
            return SimpleNamespace(status=status, json=lambda: body)

        context.request.get.side_effect = get
        context.request.post.return_value = SimpleNamespace(status=401, json=dict)
        with redirect_stdout(io.StringIO()):
            runner.protected(context, runtime, "private", "public", ("private text",))
        self.assertEqual(context.request.post.call_count, 4)
        self.assertTrue(
            all(
                call.args[0].endswith(("/workspace/chat", "/workspace/decision"))
                for call in context.request.post.call_args_list
            )
        )

    def test_two_proven_no_claims_then_processing(self):
        case = ScriptedRuntime(
            [state()] * 5 + [state("running", 11), state("succeeded", 12, 2)],
            [0, 0, None],
        )
        self.assertEqual(case.execute(), state("succeeded", 12, 2))
        self.assertEqual(len(case.starts), 3)
        self.assertEqual(case.reads, 7)  # Includes a fresh read after EACH exit.
        self.assertTrue(
            all(t < case.starts[0] + case.args.worker_timeout for t in case.starts)
        )
        self.assertLess(case.waits[0], case.args.worker_timeout)

    def test_three_total_no_claim_launches_is_the_limit(self):
        case = ScriptedRuntime([state()], [0, 0, 0, 0])
        with self.assertRaises(AssertionError):
            case.execute()
        self.assertEqual(len(case.starts), 3)
        self.assertEqual(case.reads, 7)

    def test_retry_requires_fresh_effect_free_state(self):
        for fresh in (
            state("pending", 11),
            state("pending", 10, 2),
            state("running", 11),
        ):
            with self.subTest(status=fresh["actions"][0]["status"]):
                case = ScriptedRuntime([state(), state(), fresh], [0, None])
                with self.assertRaises(AssertionError):
                    case.execute()
                self.assertEqual(len(case.starts), 1)
                self.assertEqual(case.reads, 3)

    def test_observed_running_or_transient_effect_forbids_retry(self):
        for observed in (
            state("running", 11),
            state("pending", 11),
            state("pending", 10, 2),
        ):
            case = ScriptedRuntime([state(), observed, state()], [0, None])
            with self.assertRaises(AssertionError):
                case.execute()
            self.assertEqual(len(case.starts), 1)

    def test_audit_even_without_observed_running_forbids_retry(self):
        case = ScriptedRuntime([state()], [0, None], audits=[True])
        with self.assertRaises(AssertionError):
            case.execute()
        self.assertEqual(len(case.starts), 1)

    def test_crash_and_live_no_claim_are_not_retried(self):
        for mode, exitcode in (("offline", 1), ("live", 0)):
            case = ScriptedRuntime([state()], [exitcode, None], mode=mode)
            with self.assertRaises(AssertionError):
                case.execute()
            self.assertEqual(len(case.starts), 1)
            self.assertEqual(case.reads, 3)

    def test_publication_found_on_fresh_read_is_never_retried(self):
        for status in ("succeeded", "failed"):
            case = ScriptedRuntime([state(), state(), state(status, 12, 2)], [0, None])
            with self.assertRaises(AssertionError):
                case.execute()  # Offline still requires observed running.
            self.assertEqual(len(case.starts), 1)
            self.assertEqual(case.reads, 3)

    def test_retries_do_not_reset_deadline(self):
        case = ScriptedRuntime(
            [state()], [0, 0, None], advances=[0] + [0.25] * 6, timeout=0.9
        )
        with self.assertRaises(AssertionError):
            case.execute()
        self.assertEqual(len(case.starts), 2)
        self.assertGreaterEqual(case.now, 0.9)

    def test_backoff_cannot_launch_after_deadline(self):
        case = ScriptedRuntime([state()], [0, None], advances=[0, 0, 0.95], timeout=1)
        with self.assertRaises(AssertionError):
            case.execute()
        self.assertEqual(len(case.starts), 1)

    def test_ui_labels_observed_before_next_mutation(self):
        for delayed in (False, True):
            events = []

            def visible(text):
                events.append(text)
                if delayed and text == "Версия результата 2":
                    raise TimeoutError()

            ui = SimpleNamespace(
                close_chat=lambda: events.append("close"), visible_text=visible
            )
            with redirect_stdout(io.StringIO()):
                try:
                    runner.wait_rendered_result(ui, state("succeeded", 12, 2))
                    events.append("next-mutation")
                except TimeoutError:
                    self.assertTrue(delayed)
            expected = ["close", "Ревизия 12", "Версия результата 2"]
            self.assertEqual(
                events, expected if delayed else expected + ["next-mutation"]
            )


def main():
    # Keep unittest's captured state/exception diagnostics out of public output.
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RunnerChecks)
    result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
    print(
        json.dumps(
            {
                "status": "PASS" if result.wasSuccessful() else "RED",
                "scope": "runner-regressions-only",
                "checks": result.testsRun,
            }
        )
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
