"""Black-box acceptance tests for BLOCK3_SPEC v1.1; no production imports at collection."""

import asyncio
import json
from copy import deepcopy
from unittest.mock import patch

import pytest

DEFAULT_CALL = object()


def call_data():
    # Sparse IDs, overlapping speakers and upstream metadata must survive unchanged.
    return {
        "words": [
            {
                "id": 2,
                "text": "Сколько стоит?",
                "speaker": "customer",
                "start_ms": 0,
                "end_ms": 400,
            },
            {
                "id": 5,
                "text": "Ваш адрес Лесная?",
                "speaker": "operator",
                "start_ms": 200,
                "end_ms": 700,
                "emotion": "neutral",
            },
            {
                "id": 9,
                "text": "Да. А цена?",
                "speaker": "customer",
                "start_ms": 800,
                "end_ms": 1200,
            },
            {
                "id": 14,
                "text": "Доставка завтра.",
                "speaker": "operator",
                "start_ms": 1300,
                "end_ms": 1700,
            },
            {
                "id": 20,
                "text": "Цена 500 рублей.",
                "speaker": "operator",
                "start_ms": 1800,
                "end_ms": 2200,
            },
            {
                "id": 27,
                "text": "Спасибо",
                "speaker": "unknown",
                "start_ms": 2300,
                "end_ms": 2600,
            },
        ],
        "policy_version": "rules-v17",
        "policy_prompt": "Проверяй весь разговор и применяй правила компании.",
        "snapshot_id": "catalog-42",
        "conditions": {"city": {"value": "Москва", "source": "CRM:city"}},
        "upstream": {"opaque": [1, None, False]},
    }


def item(item_id="logic", category="logical", spans=None, **extra):
    result = {
        "id": item_id,
        "category": category,
        "spans": [[5, 9]] if spans is None else spans,
        "comment": f"Исходный комментарий {item_id}",
        "action": f"Действие {item_id}",
    }
    if category == "factual":
        result["claim"] = "Доставка будет завтра"
        result["spans"] = [[14, 14]] if spans is None else spans
    result.update(extra)
    return result


def decision(ids, status="accept", reason="Проверено по всему разговору"):
    return {"ids": ids, "status": status, "reason": reason}


def review(*decisions, requests=None, **extra):
    return {"decisions": list(decisions), "requests": requests or [], **extra}


class Script:
    """Deterministic async fake; unexpected requests are assertion failures."""

    def __init__(
        self, *, analyst=None, factchecker=None, reviews=None, policy=None, fact=None
    ):
        self.answers = {
            "analyst": deepcopy(analyst if analyst is not None else [{"items": []}]),
            "factchecker": deepcopy(
                factchecker if factchecker is not None else [{"items": []}]
            ),
            "reviewer": deepcopy(reviews if reviews is not None else [review()]),
        }
        self.tool_answers = {"policy": list(policy or []), "fact": list(fact or [])}
        self.asked = []
        self.lookups = []

    async def ask(self, role, payload):
        self.asked.append((role, deepcopy(payload)))
        assert role in self.answers, f"Unexpected role {role}"
        assert self.answers[role], f"Unexpected extra {role} invocation"
        return deepcopy(self.answers[role].pop(0))

    async def lookup(self, kind, payload):
        self.lookups.append((kind, deepcopy(payload)))
        assert self.tool_answers[kind], f"Unexpected {kind} lookup"
        answer = self.tool_answers[kind].pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            answer = answer(payload)
        return deepcopy(answer)

    async def policy(self, payload):
        return await self.lookup("policy", payload)

    async def fact(self, payload):
        return await self.lookup("fact", payload)


async def invoke(script, call=DEFAULT_CALL):
    # All scenarios stay offline, including accidental production fallback paths.
    supplied_call = call_data() if call is DEFAULT_CALL else call
    original_call = deepcopy(supplied_call)
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")),
        patch(
            "socket.socket.connect_ex", side_effect=AssertionError("Network forbidden")
        ),
        patch(
            "socket.create_connection", side_effect=AssertionError("Network forbidden")
        ),
        patch("socket.getaddrinfo", side_effect=AssertionError("Network forbidden")),
    ):
        from core.block3 import analyze

        report = await analyze(
            supplied_call,
            ask=script.ask,
            policy=script.policy,
            fact=script.fact,
        )
    assert supplied_call == original_call
    for _, payload in script.asked:
        assert payload["call"] == original_call
    return report


def run(script, call=DEFAULT_CALL):
    return asyncio.run(invoke(script, call))


def reviewer_payloads(script):
    return [payload for role, payload in script.asked if role == "reviewer"]


def evidence_for(payload, candidate_id):
    candidate = next(x for x in payload["items"] if x["id"] == candidate_id)
    return candidate["evidence"]


def assert_bucket(report, bucket, expected):
    assert len(report[bucket]) == expected
    for other in {"findings", "recommendations", "pending"} - {bucket}:
        assert report[other] == []


def test_empty_report_preserves_call_history_and_serializes():
    call = call_data()
    original = deepcopy(call)
    script = Script()
    report = run(script, call)
    assert report["call"] == original == call
    assert type(report["rounds"]) is int and report["rounds"] == 1
    assert_bucket(report, "findings", 0)
    assert len(report["history"]) == 1
    assert report["history"][0]["items"] == []
    assert report["history"][0]["decisions"] == []
    assert report["history"][0]["requests"] == []
    json.dumps(report, ensure_ascii=False, allow_nan=False)
    assert sorted(role for role, _ in script.asked) == [
        "analyst",
        "factchecker",
        "reviewer",
    ]
    for role, payload in script.asked:
        assert payload["call"] == original
        if role != "reviewer":
            assert payload["feedback"] == []


def test_first_workers_really_overlap_not_just_run_in_sequence():
    async def scenario():
        script = Script()
        entered = set()
        both = asyncio.Event()
        ask = script.ask

        async def gated(role, payload):
            if role in {"analyst", "factchecker"}:
                entered.add(role)
                if len(entered) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), timeout=1)
            else:
                assert both.is_set()
            return await ask(role, payload)

        script.ask = gated
        return await asyncio.wait_for(invoke(script), timeout=3)

    assert asyncio.run(scenario())["rounds"] == 1


@pytest.mark.parametrize("category", ["logical", "empathy", "recommendation"])
def test_directly_grounded_candidates_and_recommendations(category):
    proposal = item(category=category)
    script = Script(
        analyst=[{"items": [proposal]}], reviews=[review(decision(["logic"]))]
    )
    report = run(script)
    bucket = "recommendations" if category == "recommendation" else "findings"
    assert_bucket(report, bucket, 1)
    result = report[bucket][0]
    for key in ("category", "spans", "comment", "action"):
        assert result[key] == proposal[key]
    assert result["ids"] == ["logic"]
    assert result["reason"] == "Проверено по всему разговору"
    assert script.lookups == []


def test_grouped_duplicates_count_once_but_overlapping_independent_error_survives():
    proposals = [
        item("a", spans=[[5, 9]]),
        item("b", spans=[[9, 14]]),
        item("c", "empathy", [[5, 5]]),
    ]
    script = Script(
        analyst=[{"items": proposals}],
        reviews=[
            review(
                decision(["b", "a"], reason="Один эпизод, смысл и исправление"),
                decision(["c"]),
            )
        ],
    )
    report = run(script)
    assert_bucket(report, "findings", 2)
    grouped = next(x for x in report["findings"] if len(x["ids"]) == 2)
    assert set(grouped["ids"]) == {"b", "a"}
    assert grouped["comment"] == proposals[1]["comment"]
    assert grouped["action"] == proposals[1]["action"]
    assert grouped["reason"] == "Один эпизод, смысл и исправление"
    expected_ids = {5, 9, 14}
    actual_ids = {
        word["id"]
        for first, last in grouped["spans"]
        for word in report["call"]["words"]
        if first <= word["id"] <= last
    }
    assert actual_ids == expected_ids
    assert len({tuple(span) for span in grouped["spans"]}) == len(grouped["spans"])
    for proposal in proposals:
        stored = next(
            x for x in report["history"][0]["items"] if x["id"] == proposal["id"]
        )
        assert stored["comment"] == proposal["comment"]


def test_price_answer_later_and_address_inside_question_are_dismissed():
    proposals = [item("price", spans=[[2, 2]]), item("address", spans=[[5, 5]])]
    script = Script(
        analyst=[{"items": proposals}],
        reviews=[
            review(
                decision(["price"], "dismiss", "Цена дана позже: 20"),
                decision(["address"], "dismiss", "Адрес подтверждён вопросом: 5–9"),
            )
        ],
    )
    report = run(script)
    assert_bucket(report, "findings", 0)
    assert reviewer_payloads(script)[0]["call"] == call_data()
    assert {x["reason"] for x in report["history"][0]["decisions"]} == {
        "Цена дана позже: 20",
        "Адрес подтверждён вопросом: 5–9",
    }


def test_targeted_rechecks_preserve_prior_candidates_and_stop_without_requests():
    request = {
        "role": "analyst",
        "question": "Проверь ответ о цене в конце",
        "spans": [[20, 20]],
    }
    old, revised = item("old"), item("revised", spans=[[2, 20]])
    script = Script(
        analyst=[{"items": [old]}, {"items": [revised]}],
        reviews=[
            review(decision(["old"], "pending"), requests=[request]),
            review(decision(["old"], "dismiss"), decision(["revised"])),
        ],
    )
    report = run(script)
    assert report["rounds"] == 2
    assert [r for r, _ in script.asked].count("factchecker") == 1
    analyst_payloads = [p for r, p in script.asked if r == "analyst"]
    assert analyst_payloads[1]["feedback"] == [request]
    final_review = reviewer_payloads(script)[-1]
    assert {x["id"] for x in final_review["items"]} == {"old", "revised"}
    assert final_review["history"][0]["requests"] == [request]
    assert final_review["history"][0]["items"][0]["comment"] == old["comment"]
    assert_bucket(report, "findings", 1)
    assert report["findings"][0]["ids"] == ["revised"]
    assert len(report["history"]) == 2


def test_three_round_cap_keeps_new_missed_episode_visible_without_promotion():
    requests = [
        {
            "role": "factchecker",
            "question": "Перепроверь доставку",
            "spans": [[14, 14]],
        },
        {"role": "analyst", "question": "Проверь цену", "spans": [[2, 20]]},
        {
            "role": "factchecker",
            "question": "Новый пропущенный эпизод об адресе",
            "spans": [[5, 9]],
        },
    ]
    script = Script(
        analyst=[{"items": [item("a")]}, {"items": [item("b", "recommendation")]}],
        factchecker=[{"items": []}, {"items": []}],
        reviews=[
            review(decision(["a"], "pending"), requests=[requests[0]]),
            review(decision(["a"]), requests=[requests[1]]),
            review(
                decision(["a"], "dismiss"),
                decision(["b"], "dismiss"),
                requests=[requests[2]],
            ),
        ],
    )
    report = run(script)
    assert report["rounds"] == 3
    assert len(reviewer_payloads(script)) == 3
    assert report["findings"] == report["recommendations"] == []
    assert requests[2] in report["pending"]
    assert len(report["history"]) == 3
    assert report["history"][-1]["requests"] == [requests[2]]
    assert [p["feedback"] for r, p in script.asked if r == "factchecker"] == [
        [],
        [requests[0]],
    ]
    assert [p["feedback"] for r, p in script.asked if r == "analyst"] == [
        [],
        [requests[1]],
    ]


@pytest.mark.parametrize("worker", ["analyst", "factchecker"])
def test_only_requested_role_runs_and_receives_all_its_feedback(worker):
    requests = [
        {"role": worker, "question": "Проверь эпизод 1", "spans": [[5, 9]]},
        {"role": worker, "question": "Проверь эпизод 2", "spans": [[14, 20]]},
    ]
    script = Script(
        **{worker: [{"items": []}, {"items": []}]},
        reviews=[review(requests=requests), review()],
    )
    assert run(script)["rounds"] == 2
    assert [p["feedback"] for r, p in script.asked if r == worker] == [[], requests]
    other = "factchecker" if worker == "analyst" else "analyst"
    assert sum(r == other for r, _ in script.asked) == 1


def test_new_missed_factual_episode_can_be_added_in_last_permitted_round():
    requests = [
        {"role": "analyst", "question": "Перепроверь адрес", "spans": [[5, 9]]},
        {
            "role": "factchecker",
            "question": "Пропущено обещание доставки",
            "spans": [[14, 14]],
        },
    ]
    script = Script(
        analyst=[{"items": []}, {"items": []}],
        factchecker=[{"items": []}, {"items": [item("new", "factual")]}],
        reviews=[
            review(requests=[requests[0]]),
            review(requests=[requests[1]]),
            review(decision(["new"])),
        ],
        fact=[{"verdict": "no", "source": "snapshot:42:delivery"}],
    )
    report = run(script)
    assert report["rounds"] == 3
    assert_bucket(report, "findings", 1)
    assert report["findings"][0]["ids"] == ["new"]
    assert report["history"][0]["items"] == report["history"][1]["items"] == []
    assert report["history"][2]["items"][0]["id"] == "new"
    assert script.lookups[0][1]["snapshot_id"] == call_data()["snapshot_id"]


def test_mixed_requests_recheck_both_roles_together_and_stop_at_three_rounds():
    requests = [
        [
            {
                "role": "analyst",
                "question": "Проверь подтверждение адреса",
                "spans": [[5, 9]],
            },
            {
                "role": "factchecker",
                "question": "Проверь обещание доставки",
                "spans": [[14, 14]],
            },
        ],
        [
            {
                "role": "factchecker",
                "question": "Проверь названную цену",
                "spans": [[20, 20]],
            },
            {
                "role": "analyst",
                "question": "Перепроверь ответ о цене",
                "spans": [[2, 20]],
            },
        ],
        [
            {
                "role": "analyst",
                "question": "Остался вопрос об эмпатии",
                "spans": [[5, 9]],
            },
            {
                "role": "factchecker",
                "question": "Остался вопрос об адресе",
                "spans": [[5, 5]],
            },
        ],
    ]
    analyst_items = [item("a2"), item("a3", spans=[[2, 20]])]
    factual_items = [
        item("f2", "factual"),
        item("f3", "factual", [[20, 20]], claim="Цена 500 рублей"),
    ]
    script = Script(
        analyst=[{"items": []}] + [{"items": [proposal]} for proposal in analyst_items],
        factchecker=[{"items": []}]
        + [{"items": [proposal]} for proposal in factual_items],
        reviews=[
            review(requests=requests[0]),
            review(
                decision(["a2"], "pending"),
                decision(["f2"], "pending"),
                requests=requests[1],
            ),
            review(
                decision(["a2"], "dismiss"),
                decision(["f2"], "dismiss"),
                decision(["a3"]),
                decision(["f3"]),
                requests=requests[2],
            ),
        ],
        # Rechecking prior candidates is permitted; every answer is identical.
        fact=[{"verdict": "no", "source": "catalog-42:checked-assertion"}] * 4,
    )
    report = run(script)
    assert report["rounds"] == 3
    payloads = reviewer_payloads(script)
    assert len(payloads) == len(report["history"]) == 3
    assert [p["feedback"] for role, p in script.asked if role == "analyst"] == [
        [],
        [requests[0][0]],
        [requests[1][1]],
    ]
    assert [p["feedback"] for role, p in script.asked if role == "factchecker"] == [
        [],
        [requests[0][1]],
        [requests[1][0]],
    ]
    assert payloads[0]["items"] == []
    for index, expected in [(1, {"a2", "f2"}), (2, {"a2", "f2", "a3", "f3"})]:
        assert {entry["id"] for entry in payloads[index]["items"]} == expected
        assert {entry["id"] for entry in report["history"][index]["items"]} == expected
        for proposal in [analyst_items[index - 1], factual_items[index - 1]]:
            stored = next(
                entry
                for entry in payloads[index]["items"]
                if entry["id"] == proposal["id"]
            )
            for name, value in proposal.items():
                assert stored[name] == value
    assert [entry["requests"] for entry in report["history"]] == requests
    assert len(report["findings"]) == 2
    assert {tuple(entry["ids"]) for entry in report["findings"]} == {("a3",), ("f3",)}
    assert report["recommendations"] == []
    assert len(report["pending"]) == len(requests[2])
    assert all(request in report["pending"] for request in requests[2])
