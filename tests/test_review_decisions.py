"""D3: citation-backed, versioned accept/edit/reject and saved feedback semantics."""

import copy
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.support import assert_status, chat, decide, upload, workspace
from tests.worker_support import Execute, schedule


def reviewed_result(client, worker_case):
    recording_id, jobs, _ = worker_case
    jobs.run_once(Execute())
    state = workspace(client, recording_id)
    assert state["result"] is not None
    return recording_id, jobs, state


def current_decisions(state):
    return [
        d
        for d in state["decisions"]
        if d["resultVersion"] == state["result"]["version"]
    ]


def test_citations_preserve_late_price_answer_and_question_address_context(
    client, worker_case
):
    recording_id, _, state = reviewed_result(client, worker_case)
    segments = {s["id"]: s for s in state["result"]["segments"]}
    findings = {f["id"]: f for f in state["result"]["findings"]}
    assert findings["late-price"]["segmentIds"] == ["price-question", "price-answer"]
    assert "500" in segments["price-answer"]["text"]
    assert "никогда не ответил" not in findings["late-price"]["text"].lower()
    assert "?" in segments["address-question"]["text"]
    assert "Да" in segments["address-answer"]["text"]
    assert segments["unknown-time"]["startMs"] is None
    assert segments["unknown-time"]["speaker"] == "unknown"
    assert workspace(client, recording_id) == state


def test_accept_edit_reject_recomputes_saved_feedback_atomically(client, worker_case):
    recording_id, _, initial = reviewed_result(client, worker_case)
    # No reviewed findings yet: draft model output cannot silently count as accepted.
    assert not initial["result"]["feedback"].strip()
    accepted = assert_status(
        decide(client, recording_id, initial, "late-price", "accept"), 200
    )
    assert accepted["revision"] == initial["revision"] + 1
    recommendation = next(
        f["recommendation"]
        for f in initial["result"]["findings"]
        if f["id"] == "late-price"
    )
    assert recommendation in accepted["result"]["feedback"]
    edited = assert_status(
        decide(
            client,
            recording_id,
            accepted,
            "courtesy",
            "edit",
            text="  Благодарите клиента за обращение.  ",
        ),
        200,
    )
    assert edited["revision"] == accepted["revision"] + 1
    assert "Благодарите клиента за обращение." in edited["result"]["feedback"]
    assert (
        "Поблагодарить клиента в конце разговора." not in edited["result"]["feedback"]
    )
    rejected = assert_status(
        decide(client, recording_id, edited, "address", "reject"), 200
    )
    assert rejected["revision"] == edited["revision"] + 1
    assert "Подтвердить адрес доставки." not in rejected["result"]["feedback"]
    assert recommendation in rejected["result"]["feedback"]
    assert "Благодарите клиента за обращение." in rejected["result"]["feedback"]
    decisions = {d["findingId"]: d for d in current_decisions(rejected)}
    assert {key: value["decision"] for key, value in decisions.items()} == {
        "late-price": "accept",
        "courtesy": "edit",
        "address": "reject",
    }
    assert decisions["courtesy"]["text"] == "Благодарите клиента за обращение."
    assert rejected["result"]["version"] == initial["result"]["version"]
    assert workspace(client, recording_id) == rejected


def test_reject_previously_accepted_finding_removes_it_from_feedback(
    client, worker_case
):
    recording_id, _, initial = reviewed_result(client, worker_case)
    accepted = assert_status(
        decide(client, recording_id, initial, "address", "accept"), 200
    )
    assert "Подтвердить адрес доставки." in accepted["result"]["feedback"]
    rejected = assert_status(
        decide(client, recording_id, accepted, "address", "reject"), 200
    )
    assert "Подтвердить адрес доставки." not in rejected["result"]["feedback"]
    assert workspace(client, recording_id) == rejected


@pytest.mark.parametrize("decision", ["accept", "edit", "reject"])
def test_unknown_finding_is_404_with_no_mutation(client, worker_case, decision):
    recording_id, _, before = reviewed_result(client, worker_case)
    assert_status(
        decide(client, recording_id, before, "does-not-exist", decision, text="Правка"),
        404,
    )
    assert workspace(client, recording_id) == before


@pytest.mark.parametrize(
    ("decision", "text"),
    [
        ("edit", None),
        ("edit", ""),
        ("edit", " \n\t "),
        ("publish", "Правка"),
        ("add", "Правка"),
    ],
)
def test_invalid_decision_input_has_no_effect(client, worker_case, decision, text):
    recording_id, _, before = reviewed_result(client, worker_case)
    assert_status(
        decide(client, recording_id, before, "address", decision, text=text), 422
    )
    assert workspace(client, recording_id) == before


@pytest.mark.parametrize(
    "missing", ["findingId", "decision", "requestId", "expectedRevision"]
)
def test_decision_fields_are_required(client, worker_case, missing):
    recording_id, _, before = reviewed_result(client, worker_case)
    payload = {
        "findingId": "address",
        "decision": "reject",
        "requestId": "required",
        "expectedRevision": before["revision"],
    }
    del payload[missing]
    assert_status(
        client.post(f"/api/calls/{recording_id}/workspace/decision", json=payload), 422
    )
    assert workspace(client, recording_id) == before


def test_decision_retry_is_one_effect_and_conflicting_reuse_is_409(client, worker_case):
    recording_id, _, before = reviewed_result(client, worker_case)
    path = f"/api/calls/{recording_id}/workspace/decision"
    payload = {
        "findingId": "address",
        "decision": "reject",
        "requestId": "retry",
        "expectedRevision": before["revision"],
    }
    first = assert_status(client.post(path, json=payload), 200)
    current = assert_status(
        chat(client, recording_id, first["revision"], "Привет"), 200
    )
    assert assert_status(client.post(path, json=payload), 200) == current
    assert_status(client.post(path, json={**payload, "decision": "accept"}), 409)
    assert workspace(client, recording_id) == current


@pytest.mark.parametrize("chat_first", [True, False])
def test_request_id_namespace_shared_between_chat_and_decision(
    client, worker_case, chat_first
):
    recording_id, _, before = reviewed_result(client, worker_case)
    if chat_first:
        current = assert_status(
            chat(
                client,
                recording_id,
                before["revision"],
                "Привет",
                requestId="cross-endpoint",
            ),
            200,
        )
        response = decide(
            client,
            recording_id,
            current,
            "address",
            "reject",
            requestId="cross-endpoint",
        )
    else:
        current = assert_status(
            decide(
                client,
                recording_id,
                before,
                "address",
                "reject",
                requestId="cross-endpoint",
            ),
            200,
        )
        response = chat(
            client,
            recording_id,
            current["revision"],
            "Привет",
            requestId="cross-endpoint",
        )
    assert_status(response, 409)
    assert workspace(client, recording_id) == current


def test_concurrent_chat_and_decision_cas_one_winner(app, client, worker_case):
    from fastapi.testclient import TestClient

    recording_id, _, before = reviewed_result(client, worker_case)

    def mutate(kind):
        with TestClient(app, raise_server_exceptions=False) as parallel:
            parallel.cookies.update(client.cookies)
            if kind == "chat":
                return chat(parallel, recording_id, before["revision"], "Привет")
            return decide(parallel, recording_id, before, "address", "reject")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(mutate, ["chat", "decision"]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    after = workspace(client, recording_id)
    assert after["revision"] == before["revision"] + 1


def test_new_evidence_never_silently_inherits_previous_version_decisions(
    client, worker_case
):
    recording_id, jobs, initial = reviewed_result(client, worker_case)
    accepted = assert_status(
        decide(client, recording_id, initial, "late-price", "accept"), 200
    )
    old_decisions = accepted["decisions"]
    schedule(client, recording_id, "asr")
    # Same finding ID but altered evidence text must still require a new review.
    execute = Execute()
    execute.findings[0]["text"] = "Новое основание после повторного распознавания."
    jobs.run_once(execute)
    fresh = workspace(client, recording_id)
    assert fresh["result"]["version"] > initial["result"]["version"]
    assert all(d in fresh["decisions"] for d in old_decisions)
    assert current_decisions(fresh) == []
    assert not fresh["result"]["feedback"].strip()
    assert_status(decide(client, recording_id, accepted, "address", "reject"), 409)
    assert workspace(client, recording_id) == fresh


def test_changed_cited_segment_with_identical_findings_requires_new_review_and_feedback(
    client, worker_case
):
    recording_id, jobs, initial = reviewed_result(client, worker_case)
    accepted = assert_status(
        decide(client, recording_id, initial, "late-price", "accept"), 200
    )
    edited = assert_status(
        decide(
            client,
            recording_id,
            accepted,
            "courtesy",
            "edit",
            text="Сохранённая ручная рекомендация.",
        ),
        200,
    )
    reviewed = assert_status(
        decide(client, recording_id, edited, "address", "reject"), 200
    )
    assert "Озвучивать стоимость раньше в разговоре." in reviewed["result"]["feedback"]
    assert "Сохранённая ручная рекомендация." in reviewed["result"]["feedback"]
    assert "Подтвердить адрес доставки." not in reviewed["result"]["feedback"]
    assert workspace(client, recording_id) == reviewed
    old_result = copy.deepcopy(reviewed["result"])
    old_decisions = copy.deepcopy(reviewed["decisions"])
    queued = schedule(client, recording_id, "asr")
    assert queued["result"] == old_result
    execute = Execute(findings=old_result["findings"])
    changed_text = "Доставка стоит 700 рублей, а не 500."

    def changed_source(stage, context):
        output = execute(stage, context)
        if stage == "asr":
            next(s for s in output["segments"] if s["id"] == "price-answer")["text"] = (
                changed_text
            )
        return output

    jobs.run_once(changed_source)
    fresh = workspace(client, recording_id)
    assert fresh["result"]["findings"] == old_result["findings"]
    expected_segments = copy.deepcopy(old_result["segments"])
    next(s for s in expected_segments if s["id"] == "price-answer")["text"] = (
        changed_text
    )
    assert fresh["result"]["segments"] == expected_segments
    assert fresh["result"]["version"] > old_result["version"]
    assert all(d in fresh["decisions"] for d in old_decisions)
    assert all(d["resultVersion"] == old_result["version"] for d in old_decisions)
    assert current_decisions(fresh) == []
    assert not fresh["result"]["feedback"].strip()
    assert workspace(client, recording_id) == fresh


def test_feedback_only_rerun_preserves_review_of_unchanged_evidence(
    client, worker_case
):
    recording_id, jobs, initial = reviewed_result(client, worker_case)
    accepted = assert_status(
        decide(client, recording_id, initial, "late-price", "accept"), 200
    )
    reviewed = assert_status(
        decide(client, recording_id, accepted, "address", "reject"), 200
    )
    schedule(client, recording_id, "feedback")
    execute = Execute(marker="feedback-rerun")
    jobs.run_once(execute)
    after = workspace(client, recording_id)
    assert [stage for stage, _ in execute.calls] == ["feedback"]
    active = {d["findingId"]: d["decision"] for d in current_decisions(after)}
    assert active == {"late-price": "accept", "address": "reject"}
    assert after["result"]["findings"] == reviewed["result"]["findings"]
    assert "Озвучивать стоимость раньше в разговоре." in after["result"]["feedback"]
    assert "Подтвердить адрес доставки." not in after["result"]["feedback"]


def test_finding_from_other_call_cannot_be_decided_on_this_call(client, worker_case):
    recording_id, _, _ = reviewed_result(client, worker_case)
    other = assert_status(upload(client), 201)["id"]
    before = workspace(client, other)
    assert before["result"] is None
    original = workspace(client, recording_id)
    assert_status(decide(client, other, before, "address", "reject"), 404)
    assert workspace(client, other) == before
    assert workspace(client, recording_id) == original
