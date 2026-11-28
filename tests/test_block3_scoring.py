"""Offline scoring and experiment-runner regressions; never read real keys."""

import asyncio
import copy
import json
import subprocess
import sys
import types
from decimal import Decimal

import pytest

from experiments.block3_eval import run


@pytest.fixture(autouse=True)
def no_network_or_keys(monkeypatch):
    from experiments.block3_eval import live

    def forbidden(*args, **kwargs):
        raise AssertionError("No live transport or key reads allowed")

    monkeypatch.setattr(live, "_api", forbidden)
    monkeypatch.setattr(live, "_load_key", forbidden)


def item(first, last, category="logical"):
    return {"category": category, "spans": [[first, last]]}


def case(case_id="synthetic", expected=None):
    return {
        "id": case_id,
        "call": {
            "words": [
                {
                    "id": index,
                    "text": "synthetic",
                    "speaker": "operator",
                    "start_ms": index * 100,
                    "end_ms": index * 100 + 90,
                }
                for index in range(20)
            ],
            "policy_version": "p1",
            "policy_prompt": "Synthetic rule.",
            "snapshot_id": "s1",
            "conditions": {},
        },
        "expected": [] if expected is None else expected,
    }


def proposal(category="logical"):
    return {
        **item(2, 4, category),
        "id": "candidate",
        "comment": "Synthetic comment",
        "action": "Synthetic action",
    }


def tools(case):
    async def unused(payload):
        raise AssertionError("Unexpected tool invocation")

    return unused, unused


class FakeSession:
    def __init__(self, modes):
        self.modes = modes
        self.requests = 0
        self.payloads = []
        self.unresolved = False
        self.remaining = "25"
        self.posts = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def usage(self):
        totals = {
            "rub": str(Decimal(self.requests) / 10),
            "requests": self.requests,
            "settled_requests": self.requests - int(self.unresolved),
            "prompt_tokens": self.requests * 10,
            "completion_tokens": self.requests * 5,
            "total_tokens": self.requests * 15,
        }
        return {
            "totals": totals,
            "delta": totals.copy(),
            "unresolved": self.unresolved,
            "remaining_rub": self.remaining,
            "charged_rub": totals["rub"],
            "reserved_rub": "1" if self.unresolved else "0",
            "budget_used_rub": totals["rub"],
            "key_usage_rub": totals["rub"],
        }

    async def ask(self, role, payload):
        self.payloads.append((role, copy.deepcopy(payload)))
        mode = self.modes[payload["call"]["snapshot_id"]]
        self.posts += 1
        if mode == "budget":
            raise run.LiveError("Cumulative 25 RUB budget exceeded: sensitive-key")
        self.requests += 1
        if mode == "unresolved":
            self.unresolved = True
            raise run.LiveError("raw HTTP sensitive-key response")
        if role == "factchecker":
            return {"items": []}
        if role == "analyst":
            if mode == "schema":
                return {"items": "sensitive raw invalid payload"}
            return {
                "items": []
                if mode == "empty"
                else [
                    proposal(
                        "recommendation" if mode == "recommendation" else "logical"
                    )
                ]
            }
        return {
            "decisions": []
            if mode == "empty"
            else [
                {
                    "ids": ["candidate"],
                    "status": "pending" if mode == "pending" else "accept",
                    "reason": "Synthetic review",
                }
            ],
            "requests": [],
        }


def test_strict_span_matching_category_and_no_duplicate_credit():
    ids = set(range(100))
    gold = [item(10, 19)]
    for prediction in (item(0, 99), item(19, 25), item(10, 19, "empathy")):
        score = run.score_findings([prediction], gold, ids)
        assert (score["tp"], score["fp"], score["fn"]) == (0, 1, 1)
    score = run.score_findings([item(10, 19)] * 2, gold, ids)
    assert (score["tp"], score["fp"], score["fn"]) == (1, 1, 0)


def test_threshold_inclusive_union_sparse_ids_and_empty_denominators():
    assert run.score_findings([item(0, 7)], [item(0, 9)], set(range(10)))["tp"] == 1
    assert run.score_findings([item(0, 6)], [item(0, 9)], set(range(10)))["tp"] == 0
    assert run.score_findings([item(0, 9)], [item(0, 7)], set(range(10)))["tp"] == 1
    sparse = {0, 100, 200, 300, 400}
    split = {"category": "logical", "spans": [[0, 100], [100, 300]]}
    assert run.score_findings([split], [item(0, 400)], sparse)["tp"] == 1
    empty = run.score_findings([], [], sparse)
    assert empty["precision"] is empty["recall"] is empty["f1"] is None


def test_maximum_matching_beats_greedy_and_one_wide_item_cannot_cover_two():
    gold = [item(0, 9), item(2, 11)]
    score = run.score_findings([item(1, 10), item(0, 8)], gold, set(range(20)))
    assert score["tp"] == 2
    assert score["matches"] == [
        {"prediction": 0, "expected": 1},
        {"prediction": 1, "expected": 0},
    ]
    assert run.score_findings([item(0, 11)], gold, set(range(20)))["fn"] == 1


@pytest.mark.parametrize("spans", [[], [[True, 2]], [[2, 1]], [[0, 99]], [[0]], "bad"])
def test_invalid_spans_are_not_silent_success(spans):
    with pytest.raises(ValueError):
        run.score_findings(
            [{"category": "logical", "spans": spans}], [], set(range(20))
        )


def test_recommendations_are_separate_optional_and_not_required():
    predictions = [item(2, 4, "recommendation")] * 2 + [item(0, 19, "recommendation")]
    result = run.score_recommendations(predictions, [[1, 6]], set(range(20)))
    assert (result["allowed"], result["unexpected"]) == (1, 2)
    assert "fn" not in result
    assert run.score_recommendations([], [[1, 6]], set(range(20)))["unexpected"] == 0
    assert (
        run.score_recommendations(predictions, None, set(range(20)))["scored"] is False
    )
    assert run.score_recommendations(predictions, [], set(range(20)))["unexpected"] == 3


def test_real_core_gold_is_local_incremental_results_and_coverage(tmp_path):
    cases = [
        case("ok", [item(2, 4)]),
        case("bad", [item(2, 4)]),
        case("pending", [item(2, 4)]),
        case("rec"),
    ]
    modes = {
        "ok": "accepted",
        "bad": "schema",
        "pending": "pending",
        "rec": "recommendation",
    }
    for entry in cases:
        entry["call"]["snapshot_id"] = entry["id"]
    cases[-1]["allowed_recommendations"] = [[1, 6]]
    session = FakeSession(modes)
    out = tmp_path / "run.json"
    original = session.ask
    snapshots = []

    async def inspect(role, payload):
        snapshot = json.loads(out.read_text(encoding="utf-8"))
        snapshots.append(snapshot)
        assert snapshot["coverage"]["selected"] == 4
        assert "expected" not in json.dumps(payload)
        assert "allowed_recommendations" not in json.dumps(payload)
        return await original(role, payload)

    session.ask = inspect
    document = asyncio.run(
        run.run_cases(cases, tools, session, out, include_report=True)
    )
    assert [row["status"] for row in document["cases"]] == [
        "completed",
        "failed",
        "pending",
        "completed",
    ]
    assert document["coverage"] == {
        "completed": 2,
        "pending": 1,
        "failed": 1,
        "not_run": 0,
        "running": 0,
        "selected": 4,
        "attempted": 4,
        "returned_reports": 3,
        "completed_fraction": 0.5,
    }
    assert document["aggregate"]["findings"]["tp"] == 1
    assert document["aggregate"]["findings"]["fn"] == 2
    assert document["aggregate"]["recommendations"]["allowed"] == 1
    assert document["status"] == "incomplete"
    assert document["cases"][0]["usage_delta"]["requests"] == 3
    assert document["cases"][0]["report"]["history"]
    assert "report" not in document["cases"][1]
    assert any(s["cases"][1]["status"] == "failed" for s in snapshots)
    assert json.loads(out.read_text(encoding="utf-8")) == document
    assert "sensitive" not in out.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".block3-eval-*"))


@pytest.mark.parametrize("mode", ["unresolved", "budget"])
def test_paid_failure_aborts_queued_workers_and_remaining_cases(tmp_path, mode):
    cases = [case("first", [item(2, 4)]), case("second", [item(2, 4)])]
    session = FakeSession({"s1": mode})
    document = asyncio.run(run.run_cases(cases, tools, session, tmp_path / "run.json"))
    assert session.posts == 1
    assert document["status"] == "aborted"
    assert [row["status"] for row in document["cases"]] == ["failed", "not_run"]
    assert document["coverage"]["selected"] == 2
    assert document["aggregate"]["findings"]["fn"] == 2
    assert "sensitive" not in json.dumps(document)


def test_preexisting_unresolved_session_does_not_ask(tmp_path):
    session = FakeSession({"s1": "empty"})
    session.unresolved = True
    session.requests = 1
    result = asyncio.run(run.run_cases([case()], tools, session, tmp_path / "run.json"))
    assert result["status"] == "aborted"
    assert result["coverage"]["not_run"] == 1
    assert session.posts == 0


def test_cancelled_guard_drains_paid_task_before_returning():
    async def scenario():
        session = FakeSession({"s1": "empty"})
        started, release = asyncio.Event(), asyncio.Event()

        async def ask(role, payload):
            started.set()
            await release.wait()
            session.requests = 1
            return {"items": []}

        session.ask = ask
        guard = run._GuardedAsk(session)
        task = asyncio.create_task(guard("analyst", {}))
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert session.requests == 1
        with pytest.raises(run.LiveError):
            await guard("factchecker", {})

    asyncio.run(scenario())


def test_cli_selection_opt_in_exit_and_no_existing_output_overwrite(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "data"
    monkeypatch.setattr(run, "DATA_ROOT", root)
    fake_cases = types.ModuleType("experiments.block3_eval.cases")
    monkeypatch.setattr(fake_cases, "CASES", [case("one"), case("two")], raising=False)
    monkeypatch.setattr(fake_cases, "make_tools", tools, raising=False)
    monkeypatch.setitem(sys.modules, fake_cases.__name__, fake_cases)
    sessions = []

    def factory(**kwargs):
        assert kwargs["ledger"] == root / "ledger.jsonl"
        assert kwargs["key_file"] == tmp_path / "nonexistent-key"
        session = FakeSession({"s1": "empty"})
        sessions.append(session)
        return session

    monkeypatch.setattr(run, "LiveSession", factory)
    args = [
        "--key-file",
        str(tmp_path / "nonexistent-key"),
        "--ledger",
        str(root / "ledger.jsonl"),
        "--out",
        str(root / "run.json"),
        "--case",
        "two",
        "--case",
        "two",
    ]
    with pytest.raises(SystemExit) as error:
        run.main(args)
    assert error.value.code == 2
    assert sessions == []
    assert run.main(["--live", *args]) == 0
    document = json.loads((root / "run.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in document["cases"]] == ["two"]
    assert "report" not in document["cases"][0]
    before = (root / "run.json").read_bytes()
    assert run.main(["--live", *args]) == 1
    assert (root / "run.json").read_bytes() == before
    assert sessions[-1].posts == 0
    assert "sensitive" not in capsys.readouterr().err


def test_cli_help_is_runnable_without_cases_or_credentials():
    result = subprocess.run(
        [sys.executable, "-B", "-m", "experiments.block3_eval.run", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0
    assert "--live" in result.stdout
    assert "--include-report" in result.stdout


def test_output_paths_reject_outside_data_aliases_and_hardlinks(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(run, "DATA_ROOT", root)
    with pytest.raises(ValueError):
        run._paths(tmp_path / "outside.json", root / "ledger", tmp_path / "key")
    with pytest.raises(ValueError):
        run._paths(root / "same", root / "same", tmp_path / "key")
    key = tmp_path / "synthetic-key"
    key.write_text("not a real key", encoding="utf-8")
    (root / "alias").hardlink_to(key)
    with pytest.raises(ValueError):
        run._paths(root / "out", root / "alias", key)
    out, _ = run._paths(
        root / ".." / "unwanted" / ".." / "data" / "out.json",
        root / "ledger",
        tmp_path / "absent-key",
    )
    assert out == root / "out.json"
    assert not (tmp_path / "unwanted").exists()


def test_selection_validates_gold_before_any_paid_call():
    with pytest.raises(ValueError):
        run._select_cases([case()], ["unknown"])
    with pytest.raises(ValueError):
        run._select_cases([case(), case()], None)
    with pytest.raises(ValueError):
        run._select_cases([case(expected=[item(0, 99)])], None)


def test_exception_type_and_usage_whitelisting_do_not_leak():
    error = type("secret_key_as_exception_name", (Exception,), {})("raw HTTP secret")
    assert run._safe_error(error) == {"type": "Exception", "category": "analysis"}
    session = FakeSession({})
    original = session.usage
    session.usage = lambda: {**original(), "secret": "sensitive"}
    assert "sensitive" not in json.dumps(run._usage(session))


def test_current_synthetic_cases_contract_is_accepted_offline():
    from experiments.block3_eval.cases import CASES, make_tools

    selected = run._select_cases(CASES, None)
    assert selected
    for entry in selected:
        policy, fact = make_tools(entry)
        assert callable(policy) and callable(fact)
        score = run.score_report(
            entry,
            {"findings": entry["expected"], "recommendations": [], "pending": []},
        )
        assert score["findings"]["tp"] == len(entry["expected"])
        assert score["findings"]["fp"] == score["findings"]["fn"] == 0


def test_session_start_failure_preserves_all_case_denominators(tmp_path):
    class BrokenSession(FakeSession):
        def __enter__(self):
            raise run.LiveError("raw key path and secret HTTP response")

    result = asyncio.run(
        run.run_cases(
            [case(expected=[item(2, 4)])],
            tools,
            BrokenSession({}),
            tmp_path / "run.json",
        )
    )
    assert result["status"] == "aborted"
    assert result["coverage"]["not_run"] == 1
    assert result["aggregate"]["findings"]["fn"] == 1
    assert result["error"] == {
        "type": "LiveError",
        "category": "live_accounting_or_budget",
    }
    assert "secret" not in json.dumps(result)


def test_checkpoint_failure_stops_before_further_paid_work(tmp_path, monkeypatch):
    original = run._persist
    writes = 0

    def persist(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes == 3:
            raise OSError("sensitive local path")
        return original(*args, **kwargs)

    monkeypatch.setattr(run, "_persist", persist)
    session = FakeSession({"s1": "empty"})
    result = asyncio.run(
        run.run_cases([case("one"), case("two")], tools, session, tmp_path / "run.json")
    )
    assert session.posts == 3  # First case only, no paid work after failed checkpoint.
    assert result["status"] == "aborted"
    assert result["coverage"]["not_run"] == 1
    assert result["error"] == {"type": "OSError", "category": "io"}


def test_runner_with_real_live_session_uses_production_prompts_offline(
    tmp_path, monkeypatch
):
    from core.block3.prompts import system_prompt
    from experiments.block3_eval import live

    spent = Decimal(0)
    posts, prompts = [], []

    def prompt(role, prefix):
        result = system_prompt(role, prefix)
        prompts.append(result)
        return result

    def api(method, path, *, key=None, body=None):
        nonlocal spent
        if path == live.ENDPOINTS:
            return {
                "data": {
                    "endpoints": [
                        {
                            "tag": live.PROVIDER,
                            "status": 0,
                            "context_length": 100000,
                            "max_completion_tokens": 8192,
                            "pricing": {"prompt": "0.000001", "completion": "0.0001"},
                            "pricing_units": {"prompt": "token", "completion": "token"},
                            "supported_parameters": ["max_tokens", "response_format"],
                        }
                    ]
                }
            }
        assert key == "offline-synthetic-key"
        if path == live.KEY_USAGE:
            return {"data": {"usage": str(spent)}}
        assert (method, path) == ("POST", live.COMPLETIONS)
        assert body is not None
        assert body["messages"][0]["content"] == prompts[-1]
        payload = json.loads(body["messages"][1]["content"])
        assert payload["call"] == synthetic["call"]
        assert "expected" not in payload
        posts.append(payload)
        spent += Decimal("0.1")
        response = (
            {"decisions": [], "requests": []} if "history" in payload else {"items": []}
        )
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(response)}}
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
            },
        }

    monkeypatch.setattr(live, "_api", api)
    monkeypatch.setattr(live, "_load_key", lambda path: "offline-synthetic-key")
    monkeypatch.setattr(live, "system_prompt", prompt)
    synthetic = case()
    session = live.LiveSession(tmp_path / "ledger.jsonl", tmp_path / "nonexistent-key")
    result = asyncio.run(
        run.run_cases([synthetic], tools, session, tmp_path / "run.json")
    )
    assert result["status"] == "complete"
    assert len(posts) == len(prompts) == 3
    assert result["usage"]["totals"]["rub"] == "0.3"
    assert result["usage"]["totals"]["settled_requests"] == 3
    assert result["usage"]["unresolved"] is False
