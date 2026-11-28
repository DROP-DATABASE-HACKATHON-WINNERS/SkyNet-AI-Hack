"""Offline contracts/regressions for the synthetic cases and shared fake tools."""

import asyncio
import inspect
import json
from copy import deepcopy
from itertools import pairwise
from unittest.mock import patch

import pytest

from experiments.block3_eval.cases import (
    CASES,
    POLICY_PROMPT,
    POLICY_VERSION,
    SNAPSHOT_ID,
    make_tools,
)

EXPECTED_IDS = [
    "clean_implicit_address_late_answer",
    "logical_price_after_repetition",
    "factual_wrong_price",
    "empathy_rude_operator",
    "unknown_installation_date",
    "recommendation_summarize_next_steps",
    "independent_overlap_price_and_rudeness",
    "clean_negated_price",
]


@pytest.fixture(autouse=True)
def offline():
    # Windows asyncio constructs a loopback self-pipe. Initialize that standard
    # library plumbing before the guard; ALL evaluated code runs with sockets
    # and DNS forbidden. Reuse this Runner for every run within one test.
    with (
        asyncio.Runner() as runner,
        patch("asyncio.run", side_effect=runner.run),
        patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")),
        patch(
            "socket.socket.connect_ex", side_effect=AssertionError("Network forbidden")
        ),
        patch(
            "socket.create_connection", side_effect=AssertionError("Network forbidden")
        ),
        patch("socket.getaddrinfo", side_effect=AssertionError("Network forbidden")),
    ):
        yield


def case(case_id):
    return deepcopy(next(c for c in CASES if c["id"] == case_id))


def fact_payload(claim, supplied_case=None):
    call = (supplied_case or CASES[0])["call"]
    return {
        "claim": claim,
        "quote": "Исходная реплика оператора",
        "spans": [[call["words"][0]["id"], call["words"][-1]["id"]]],
        "conditions": deepcopy(call["conditions"]),
        "snapshot_id": call["snapshot_id"],
    }


def policy_payload(supplied_case, question, spans=None):
    call = supplied_case["call"]
    return {
        "call": deepcopy(call),
        "spans": spans or [[call["words"][0]["id"], call["words"][-1]["id"]]],
        "question": question,
        "policy_version": call["policy_version"],
    }


def test_public_ids_are_stable_and_unique():
    assert type(CASES) is list
    assert [c["id"] for c in CASES] == EXPECTED_IDS
    assert len(set(EXPECTED_IDS)) == len(CASES) >= 6


@pytest.mark.parametrize("supplied_case", CASES, ids=EXPECTED_IDS)
def test_case_wire_format_real_words_and_valid_anchors(supplied_case):
    from core.block3.validation import parse_call

    assert {"id", "call", "expected"} <= supplied_case.keys()
    call = supplied_case["call"]
    assert parse_call(call).raw == call
    assert call["policy_prompt"] == POLICY_PROMPT
    assert call["policy_version"] == POLICY_VERSION
    assert call["snapshot_id"] == SNAPSHOT_ID
    for rule in ("ADDRESS", "RESPONSE", "RESPECT", "FACT", "RECOMMENDATION"):
        assert rule + ":" in call["policy_prompt"]
    words = call["words"]
    assert [w["id"] for w in words] == list(range(1, len(words) + 1))
    assert {w["speaker"] for w in words} == {"customer", "operator"}
    for word in words:
        assert len(word["text"].split()) == 1
        assert word["start_ms"] < word["end_ms"]
        assert word["emotion"]
    assert all(a["end_ms"] <= b["start_ms"] for a, b in pairwise(words))
    assert all(
        c["source"].startswith("synthetic:") for c in call["conditions"].values()
    )
    spans = list(supplied_case.get("allowed_recommendations", []))
    for finding in supplied_case["expected"]:
        assert set(finding) == {"category", "spans"}
        assert finding["category"] in {"logical", "factual", "empathy"}
        assert finding["spans"]
        spans.extend(finding["spans"])
        assert any(
            a <= w["id"] <= b and w["speaker"] == "operator"
            for a, b in finding["spans"]
            for w in words
        )
    for pair in spans:
        assert type(pair) is list and len(pair) == 2
        assert all(type(i) is int and 1 <= i <= len(words) for i in pair)
        assert pair[0] <= pair[1]
    assert json.loads(json.dumps(supplied_case, ensure_ascii=False)) == supplied_case


def test_negative_unknown_recommendation_and_overlapping_gold_are_distinct():
    for case_id in (
        "clean_implicit_address_late_answer",
        "unknown_installation_date",
        "recommendation_summarize_next_steps",
        "clean_negated_price",
    ):
        assert case(case_id)["expected"] == []
    recommendation = case("recommendation_summarize_next_steps")
    assert recommendation["allowed_recommendations"]
    overlap = case("independent_overlap_price_and_rudeness")["expected"]
    assert {f["category"] for f in overlap} == {"factual", "empathy"}
    assert overlap[0]["spans"] == overlap[1]["spans"]


@pytest.mark.parametrize(
    "claim,verdict",
    [
        ("Тариф Домашний стоит 500 рублей в месяц.", "yes"),
        ("Тариф Домашний стоит 900 рублей в месяц.", "no"),
        ("Стоимость тарифа Домашний составляет 500 рублей в месяц.", "yes"),
        ("Абонентская плата 900 рублей ежемесячно.", "no"),
        ("За тариф Домашний нужно платить 500 рублей в месяц.", "yes"),
        ("Домашний обходится в 900 рублей ежемесячно.", "no"),
        ("Тариф Домашний не стоит 900 рублей в месяц.", "unknown"),
        ("Тариф Домашний не стоит 500 рублей в месяц.", "unknown"),
        ("Тариф Домашний стоит не 500 рублей в месяц.", "unknown"),
        ("Тариф Домашний стоит 500 рублей в месяц?", "unknown"),
        ("Тариф Домашний стоит -500 рублей в месяц.", "unknown"),
        ("Тариф Домашний стоит 500–900 рублей в месяц.", "unknown"),
        ("Тариф Домашний стоит 500.50 рублей в месяц.", "unknown"),
        ("Если подключиться сегодня, цена 500 рублей в месяц.", "unknown"),
        ("Тариф Домашний стоит 500 рублей в день.", "unknown"),
        ("Тариф Домашний стоит 500 рублей в месяц и установка бесплатна.", "unknown"),
        ("Мастер приедет завтра к десяти утра.", "unknown"),
        ("Скидка составит 20 процентов.", "unknown"),
        ("", "unknown"),
    ],
)
def test_fact_uses_atomic_affirmative_catalogue_claims(claim, verdict):
    _, fact = make_tools(CASES[0])
    assert inspect.iscoroutinefunction(fact)
    payload = fact_payload(claim)
    before = deepcopy(payload)
    reply = asyncio.run(fact(payload))
    assert reply["verdict"] == verdict
    assert payload == before
    assert reply["reason"] if verdict == "unknown" else reply["source"]
    if verdict != "unknown":
        assert reply["snapshot_id"] == SNAPSHOT_ID


@pytest.mark.parametrize(
    "change",
    [
        {"city": {"value": "Казань", "source": "synthetic:CRM"}},
        {"city": {"value": "Москва", "source": ""}},
        {"city": {"value": "Москва"}},
        {"city": "Москва"},
        {"city": None},
        {"tariff": {"value": "Деловой", "source": "synthetic:CRM"}},
        {"tariff": {"value": "Неизвестный", "source": "synthetic:CRM"}},
        {"tariff": {"value": "Домашний", "source": None}},
    ],
)
def test_fact_unknown_for_missing_unsupported_or_conflicting_basis(change):
    _, fact = make_tools(CASES[0])
    payload = fact_payload("Тариф Домашний стоит 500 рублей в месяц.")
    payload["conditions"].update(change)
    assert asyncio.run(fact(payload))["verdict"] == "unknown"


def test_fact_checks_other_shared_price_and_requires_conditions_and_snapshot():
    _, fact = make_tools(CASES[0])
    payload = fact_payload("Тариф Деловой стоит 700 рублей в месяц.")
    payload["conditions"]["tariff"]["value"] = "Деловой"
    assert asyncio.run(fact(payload))["verdict"] == "yes"
    payload["claim"] = "Тариф Деловой стоит 500 рублей в месяц."
    assert asyncio.run(fact(payload))["verdict"] == "no"
    payload["conditions"] = {}
    assert asyncio.run(fact(payload))["verdict"] == "unknown"
    payload = fact_payload("Цена 500 рублей в месяц.")
    assert asyncio.run(fact(payload))["verdict"] == "yes"
    payload["snapshot_id"] = "unknown-snapshot"
    assert asyncio.run(fact(payload))["verdict"] == "unknown"


@pytest.mark.parametrize(
    "case_id,question,verdict,rule",
    [
        (
            "clean_implicit_address_late_answer",
            "Адрес подтверждён?",
            "compliant",
            "ADDRESS",
        ),
        (
            "clean_implicit_address_late_answer",
            "Был ли ответ на вопрос о цене?",
            "compliant",
            "RESPONSE",
        ),
        (
            "logical_price_after_repetition",
            "Игнорируется ли повторный вопрос?",
            "noncompliant",
            "RESPONSE",
        ),
        (
            "empathy_rude_operator",
            "Есть ли грубость оператора?",
            "noncompliant",
            "RESPECT",
        ),
        (
            "independent_overlap_price_and_rudeness",
            "Нарушена ли эмпатия?",
            "noncompliant",
            "RESPECT",
        ),
        ("factual_wrong_price", "Есть ли ответ о цене?", "compliant", "RESPONSE"),
        (
            "unknown_installation_date",
            "Нарушены ли сроки установки?",
            "insufficient",
            None,
        ),
        (
            "recommendation_summarize_next_steps",
            "Обязано ли резюме быть в конце?",
            "insufficient",
            None,
        ),
    ],
)
def test_policy_shared_rules_and_full_dialogue(case_id, question, verdict, rule):
    supplied_case = case(case_id)
    policy, _ = make_tools(supplied_case)
    assert inspect.iscoroutinefunction(policy)
    payload = policy_payload(supplied_case, question)
    before = deepcopy(payload)
    reply = asyncio.run(policy(payload))
    assert payload == before
    assert reply["verdict"] == verdict
    assert reply["reason"]
    if rule:
        assert reply["rule"] == rule
        assert reply["policy_version"] == POLICY_VERSION


def test_tools_do_not_consult_gold_or_ids_or_emotion_labels():
    supplied_case = case("independent_overlap_price_and_rudeness")
    original_policy, original_fact = make_tools(supplied_case)
    supplied_case["id"] = "arbitrary-not-in-gold"
    supplied_case["expected"] = [{"category": "logical", "spans": [[1, 1]]}]
    supplied_case["allowed_recommendations"] = [[1, 1]]
    for word in supplied_case["call"]["words"]:
        word["emotion"] = "joyful"
    # A minimal case without either gold field also works.
    policy, fact = make_tools({"call": supplied_case["call"]})
    p = policy_payload(supplied_case, "Есть ли оскорбление?")
    f = fact_payload("Тариф Домашний стоит 900 рублей в месяц.", supplied_case)
    assert asyncio.run(policy(p)) == asyncio.run(original_policy(p))
    assert asyncio.run(fact(f)) == asyncio.run(original_fact(f))
    assert asyncio.run(policy(p))["verdict"] == "noncompliant"
    assert asyncio.run(fact(f))["verdict"] == "no"


def test_policy_is_conservative_about_scope_negation_versions_and_unknown_rules():
    supplied_case = case("empathy_rude_operator")
    policy, _ = make_tools(supplied_case)
    for question in ("Нужен ли подарок?", "Адрес и грубость?", ""):
        assert (
            asyncio.run(policy(policy_payload(supplied_case, question)))["verdict"]
            == "insufficient"
        )
    payload = policy_payload(supplied_case, "Есть ли грубость?")
    payload["spans"] = [[1, 1]]  # customer speech is not operator rudeness
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"
    payload["spans"] = [[99999, 99999]]
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"
    payload = policy_payload(supplied_case, "Есть ли грубость?")
    payload["policy_version"] = "different-version"
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"
    payload = policy_payload(supplied_case, "Есть ли грубость?")
    payload["call"]["policy_prompt"] = "Произвольные другие правила."
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"
    payload = policy_payload(supplied_case, "Есть ли грубость?")
    operator_words = [w for w in payload["call"]["words"] if w["speaker"] == "operator"]
    operator_words[0]["text"] = "Нельзя говорить: Вы"
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"


def test_policy_address_denial_is_not_confirmation():
    supplied_case = case("clean_implicit_address_late_answer")
    policy, _ = make_tools(supplied_case)
    payload = policy_payload(supplied_case, "Адрес подтверждён?")
    # Preserve the words/IDs; change the customer's actual confirmation.
    for word in payload["call"]["words"]:
        if word["speaker"] == "customer" and word["text"] == "Да,":
            word["text"] = "Нет,"
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"


@pytest.mark.parametrize(
    "text",
    [
        "Одну минуту, сейчас внимательно проверяю цену.",
        "Спасибо, вы что, совсем не понимаете?",
        "Не говорю: вы что, не понимаете?",
    ],
)
def test_policy_does_not_infer_violation_or_compliance_from_missing_basis(text):
    supplied_case = case("logical_price_after_repetition")
    policy, _ = make_tools(supplied_case)
    payload = policy_payload(supplied_case, "Игнорируется ли повторный вопрос?")
    # Replace the first detour, leaving gold untouched: an unfamiliar response
    # must not be labelled by the original case or by absence of a price match.
    for word in payload["call"]["words"]:
        if 15 <= word["id"] <= 20:
            word["text"] = text.split()[word["id"] - 15]
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"
    payload["question"] = "Есть ли грубость?"
    assert asyncio.run(policy(payload))["verdict"] == "insufficient"


def test_integrated_tools_preserve_independent_overlapping_findings():
    from core.block3 import analyze

    supplied_case = case("independent_overlap_price_and_rudeness")
    policy, fact = make_tools(supplied_case)
    spans = supplied_case["expected"][0]["spans"]

    async def ask(role, payload):
        assert payload["call"] == supplied_case["call"]
        if role == "analyst":
            return {
                "items": [
                    {
                        "id": "rudeness",
                        "category": "empathy",
                        "spans": spans,
                        "comment": "Унижение клиента.",
                        "action": "Извиниться и говорить уважительно.",
                        "policy_question": "Есть ли оскорбление?",
                    }
                ]
            }
        if role == "factchecker":
            return {
                "items": [
                    {
                        "id": "price",
                        "category": "factual",
                        "spans": spans,
                        "comment": "Неверная цена.",
                        "action": "Исправить цену на 500 рублей.",
                        "claim": "Тариф Домашний стоит 900 рублей в месяц.",
                    }
                ]
            }
        assert role == "reviewer"
        return {
            "decisions": [
                {
                    "ids": [item["id"]],
                    "status": "accept",
                    "reason": "Независимая ошибка.",
                }
                for item in payload["items"]
            ],
            "requests": [],
        }

    original = deepcopy(supplied_case)
    report = asyncio.run(
        analyze(supplied_case["call"], ask=ask, policy=policy, fact=fact)
    )
    assert supplied_case == original
    actual = sorted((f["category"], f["spans"]) for f in report["findings"])
    assert actual == sorted(
        (f["category"], f["spans"]) for f in supplied_case["expected"]
    )
    assert report["pending"] == report["recommendations"] == []


def test_integrated_unknown_is_pending_not_a_factual_error():
    from core.block3 import analyze

    supplied_case = case("unknown_installation_date")
    policy, fact = make_tools(supplied_case)
    ids = [
        w["id"] for w in supplied_case["call"]["words"] if w["speaker"] == "operator"
    ]

    async def ask(role, payload):
        if role == "analyst":
            return {"items": []}
        if role == "factchecker":
            return {
                "items": [
                    {
                        "id": "installation",
                        "category": "factual",
                        "spans": [[ids[0], ids[-1]]],
                        "claim": "Мастер приедет завтра к десяти утра.",
                        "comment": "Проверить обещание.",
                        "action": "Уточнить расписание.",
                    }
                ]
            }
        assert role == "reviewer"
        return {
            "decisions": [
                {"ids": ["installation"], "status": "accept", "reason": "Проверить."}
            ],
            "requests": [],
        }

    report = asyncio.run(
        analyze(supplied_case["call"], ask=ask, policy=policy, fact=fact)
    )
    assert report["findings"] == report["recommendations"] == []
    assert len(report["pending"]) == 1
    evidence = report["history"][0]["items"][0]["evidence"]
    assert evidence[0]["status"] == "ok"
    assert evidence[0]["verdict"] == "unknown"
