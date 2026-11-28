"""Invalid input/model replies must raise ValueError, never silently report clean."""

from copy import deepcopy

import pytest
from test_block3_contract import Script, call_data, decision, item, review, run


def replace_path(data, path, value):
    cursor = data
    for key in path[:-1]:
        cursor = cursor[key]
    cursor[path[-1]] = value
    return data


@pytest.mark.parametrize(
    "path,value",
    [
        (("words",), []),
        (("words",), "not words"),
        (("words", 0, "id"), True),
        (("words", 0, "id"), -1),
        (("words", 0, "id"), 2.0),
        (("words", 1, "id"), 2),
        (("words", 1, "id"), 1),
        (("words", 0, "start_ms"), -1),
        (("words", 0, "start_ms"), True),
        (("words", 0, "end_ms"), False),
        (("words", 0, "end_ms"), 0),
        (("words", 0, "end_ms"), -2),
        (("words", 0, "speaker"), "manager"),
        (("words", 0, "text"), None),
        (("policy_version",), ""),
        (("policy_version",), None),
        (("policy_prompt",), ""),
        (("snapshot_id",), ""),
        (("conditions",), []),
        (("conditions", "city"), "Москва"),
        (("conditions", "city", "source"), ""),
        (("conditions", "city", "value"), ["Москва"]),
        (("conditions", "city", "value"), {"nested": "object"}),
    ],
)
def test_invalid_call_fields_raise_value_error(path, value):
    call = replace_path(call_data(), path, value)
    original = deepcopy(call)
    with pytest.raises(ValueError):
        run(Script(), call)
    assert call == original


@pytest.mark.parametrize(
    "missing", ["words", "policy_version", "policy_prompt", "snapshot_id", "conditions"]
)
def test_required_call_fields(missing):
    call = call_data()
    del call[missing]
    with pytest.raises(ValueError):
        run(Script(), call)


@pytest.mark.parametrize("value", [None, [], "not a JSON object", True])
def test_call_must_be_object(value):
    with pytest.raises(ValueError):
        run(Script(), value)


@pytest.mark.parametrize("value", [None, False, 1, "Москва", 1.5])
def test_condition_json_scalars_are_valid(value):
    call = call_data()
    call["conditions"]["city"]["value"] = value
    assert run(Script(), call)["call"] == call


@pytest.mark.parametrize("role", ["analyst", "factchecker"])
@pytest.mark.parametrize(
    "answer", [None, [], "{broken", {}, {"items": {}}, {"items": [None]}]
)
def test_worker_invalid_envelope_is_explicit(role, answer):
    script = Script(**{role: [answer]})
    with pytest.raises(ValueError):
        run(script)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", ""),
        ("id", 7),
        ("category", "emotion"),
        ("category", "factual"),
        ("spans", []),
        ("spans", [[3, 5]]),
        ("spans", [[9, 5]]),
        ("spans", [[5, 99]]),
        ("spans", [[True, 9]]),
        ("spans", [[5.0, 9]]),
        ("spans", [[5]]),
        ("spans", [[5, 9, 14]]),
        ("comment", None),
        ("action", []),
    ],
)
def test_invalid_analyst_candidates(field, value):
    proposal = item()
    proposal[field] = value
    script = Script(
        analyst=[{"items": [proposal]}], reviews=[review(decision([proposal["id"]]))]
    )
    with pytest.raises(ValueError):
        run(script)


@pytest.mark.parametrize("missing", ["id", "category", "spans", "comment", "action"])
def test_missing_candidate_fields(missing):
    proposal = item()
    del proposal[missing]
    with pytest.raises(ValueError):
        run(Script(analyst=[{"items": [proposal]}]))


@pytest.mark.parametrize(
    "change",
    ["missing_claim", "nonstring_claim", "customer_only", "wrong_role_category"],
)
def test_invalid_factual_candidates(change):
    proposal = item("f", "factual")
    if change == "missing_claim":
        del proposal["claim"]
    elif change == "nonstring_claim":
        proposal["claim"] = 42
    elif change == "customer_only":
        proposal["spans"] = [[2, 2], [9, 9]]
    else:
        proposal["category"] = "logical"
    with pytest.raises(ValueError):
        run(Script(factchecker=[{"items": [proposal]}]))


@pytest.mark.parametrize("location", ["same_response", "other_role", "next_round"])
def test_global_candidate_ids_must_be_fresh(location):
    a = item("same")
    if location == "same_response":
        script = Script(analyst=[{"items": [a, deepcopy(a)]}])
    elif location == "other_role":
        script = Script(
            analyst=[{"items": [a]}],
            factchecker=[{"items": [item("same", "factual")]}],
            fact=[{"verdict": "no", "source": "catalog"}],
        )
    else:
        request = {"role": "analyst", "question": "Исправь", "spans": [[5, 9]]}
        script = Script(
            analyst=[
                {"items": [a]},
                {"items": [item("same", comment="Исправленная версия")]},
            ],
            reviews=[
                review(decision(["same"], "pending"), requests=[request]),
                review(decision(["same"])),
            ],
        )
    with pytest.raises(ValueError):
        run(script)


@pytest.mark.parametrize(
    "conditions",
    [
        {"city": {"value": "Сочи", "source": "words:14"}},
        {"city": {"value": "Москва", "source": "different-source"}},
        {"product": {"value": "express", "source": ""}},
        {"product": {"value": [], "source": "words:14"}},
    ],
)
def test_candidate_conditions_cannot_overwrite_caller_provenance(conditions):
    script = Script(
        factchecker=[{"items": [item("f", "factual", conditions=conditions)]}],
        fact=[{"verdict": "no", "source": "catalog"}],
        reviews=[review(decision(["f"]))],
    )
    with pytest.raises(ValueError):
        run(script)


@pytest.mark.parametrize(
    "answer", [None, [], "not JSON", {}, {"decisions": {}, "requests": []}]
)
def test_invalid_reviewer_envelopes(answer):
    with pytest.raises(ValueError):
        run(Script(reviews=[answer]))


@pytest.mark.parametrize(
    "decisions",
    [
        [],
        [decision(["missing"])],
        [decision([])],
        [decision(["a", "a"])],
        [decision(["a"]), decision(["a"])],
        [decision(["a"], "approve")],
        [{"ids": ["a"], "status": "accept"}],
        [decision(["a"], reason=None)],
        [{"ids": "a", "status": "accept", "reason": "not a list"}],
    ],
)
def test_reviewer_requires_exactly_one_valid_decision_per_candidate(decisions):
    with pytest.raises(ValueError):
        run(Script(analyst=[{"items": [item("a")]}], reviews=[review(*decisions)]))


def test_reviewer_cannot_omit_one_old_candidate_in_followup_round():
    request = {"role": "analyst", "question": "Проверь снова", "spans": [[5, 9]]}
    script = Script(
        analyst=[{"items": [item("old")]}, {"items": [item("new")]}],
        reviews=[
            review(decision(["old"]), requests=[request]),
            review(decision(["new"])),
        ],
    )
    with pytest.raises(ValueError):
        run(script)


@pytest.mark.parametrize(
    "target_request",
    [
        {"role": "reviewer", "question": "Проверь", "spans": [[5, 9]]},
        {"role": "analyst", "spans": [[5, 9]]},
        {"role": "analyst", "question": "Проверь", "spans": [[3, 9]]},
        {"role": "analyst", "question": "Проверь", "spans": [[9, 5]]},
        {"role": "analyst", "question": "Проверь", "spans": [[5, True]]},
    ],
)
def test_invalid_targeted_requests(target_request):
    with pytest.raises(ValueError):
        run(Script(reviews=[review(requests=[target_request])]))


@pytest.mark.parametrize(
    "check",
    [
        {"kind": "web", "id": "a", "question": "Проверь"},
        {"kind": "policy", "id": "missing", "question": "Проверь"},
        {"kind": "policy", "id": "a"},
    ],
)
def test_invalid_reviewer_checks(check):
    with pytest.raises(ValueError):
        run(Script(analyst=[{"items": [item("a")]}], reviews=[{"checks": [check]}]))


def test_mixed_checks_and_final_decisions_are_invalid():
    answer = review(
        decision(["a"]), checks=[{"kind": "policy", "id": "a", "question": "Проверь"}]
    )
    with pytest.raises(ValueError):
        run(
            Script(
                analyst=[{"items": [item("a")]}],
                reviews=[answer],
                policy=[{"verdict": "compliant", "rule": "R", "reason": "ОК"}],
            )
        )


def test_repeated_checks_cannot_create_unbounded_reviewer_loop():
    answer = {"checks": [{"kind": "policy", "id": "a", "question": "Проверь"}]}
    script = Script(
        analyst=[{"items": [item("a")]}],
        reviews=[answer, answer],
        policy=[{"verdict": "noncompliant", "rule": "R", "reason": "Нарушено"}],
    )
    with pytest.raises(ValueError):
        run(script)
