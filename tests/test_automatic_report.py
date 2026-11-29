"""Four-part public report and upload admission; private PG, no live inference."""

from copy import deepcopy
from urllib.parse import quote

import pytest

from tests.support import assert_status, decide, reruns, upload, workspace
from tests.worker_support import SEGMENTS, Execute

SNAPSHOT = "a" * 64


@pytest.fixture(autouse=True)
def pinned_snapshot(monkeypatch, isolated_runtime):
    # The shared fixture predates the upload's strict content-SHA pin contract.
    monkeypatch.setenv("BLOCK5_SNAPSHOT_ID", SNAPSHOT)


@pytest.fixture
def report_case(client, worker_case):
    recording_id, jobs, _ = worker_case
    execute = Execute()
    for finding, category in zip(execute.findings, ("fact", "logic", "empathy")):
        finding["category"] = category
    execute.findings[0]["evidence"] = "Доставка стоит 500 рублей."
    execute.findings.append({
        "id": "other",
        "category": "unrecognized",
        "text": "Дополнительное предположение.",
        "recommendation": "Сверить реплику с записью.",
        "segmentIds": ["unknown-time"],
    })
    # Deliberately nonchronological: neither timed nor untimed turns may be sorted away.
    segments = deepcopy([SEGMENTS[i] for i in (3, 0, 4, 1, 2)])
    # Identical text in a separate, uncited turn must not be deduplicated/filtered.
    segments.append({**deepcopy(SEGMENTS[2]), "id": "uncited"})
    segments[1].update(
        endMs=1800,
        words=[{"text": "Сколько", "startMs": 1000, "endMs": 1300,
                "char_start": 0, "char_end": 7}],
    )
    recommendations = [{
        "id": "advice-only", "category": "recommendation",
        "text": "Общий совет, не дополнительная ошибка.",
        "recommendation": "Сохранять порядок ответа.",
        "segmentIds": ["price-answer"],
    }]

    def synthetic(stage, context):
        output = execute(stage, context)
        if stage == "asr":
            output["segments"] = deepcopy(segments)
        elif stage == "emotions":
            output["emotions"] = [
                {"segmentId": "price-answer", "S": 0},
                {"segmentId": "price-question", "S": -0.5},
                {"segmentId": "address-question", "S": 0.5},
                {"segmentId": "unknown-time", "S": None},
            ]
        elif stage == "analysis":
            output["recommendations"] = deepcopy(recommendations)
        return output

    jobs.run_once(synthetic)
    state = workspace(client, recording_id)
    assert [a["status"] for a in reruns(state)] == ["succeeded"]
    return recording_id, state, segments, recommendations


def test_four_part_report_preserves_sources_and_separates_advice(client, report_case):
    recording_id, state, originals, recommendations = report_case
    result = state["result"]
    assert "Цена названа позже; адрес подтвержден в вопросе." in result["summary"]
    groups = {
        category: [f["id"] for f in result["findings"] if f["category"] == category]
        for category in ("factual", "logical", "empathy", "other")
    }
    assert groups == {
        "factual": ["late-price"], "logical": ["address"],
        "empathy": ["courtesy"], "other": ["other"],
    }
    assert result["findings"][-1]["originalCategory"] == "unrecognized"
    assert result["recommendations"] == recommendations
    assert [
        {k: v for k, v in s.items() if k not in ("emotion", "findingIds")}
        for s in result["segments"]
    ] == originals
    assert [s["emotion"] for s in result["segments"]] == [
        0, -0.5, None, 0.5, None, None,
    ]
    assert type(result["segments"][0]["emotion"]) is int  # Measured zero, not null/bool.
    assert [s["findingIds"] for s in result["segments"]] == [
        ["late-price"], ["late-price"], ["courtesy", "other"], ["address"], ["address"], [],
    ]
    draft = result["operatorDraft"]
    assert result["operatorDraftStatus"] == "preliminary"
    assert "Предварительный разбор" in draft and "Ничего не отправлено" in draft
    assert "ожидает проверки руководителем" in draft
    assert "Источник: Доставка стоит 500 рублей." in draft
    assert "фрагменты address-question, address-answer" in draft
    for finding in result["findings"]:
        assert finding["text"] in draft
        assert f"Что исправить / действие: {finding['recommendation']}" in draft
    assert recommendations[0]["text"] not in draft
    assert recommendations[0]["recommendation"] not in draft
    assert result["feedback"] == "" and result["block7Report"] is None
    assert result["feedbackReadiness"] == "not_ready"
    assert workspace(client, recording_id) == state


def test_read_rebuilds_draft_from_accept_edit_reject_without_rewriting_evidence(
    client, report_case
):
    recording_id, initial, _, _ = report_case
    state = initial
    for finding_id, decision, extra in (
        ("late-price", "accept", {}),
        ("courtesy", "edit", {"text": "Благодарите клиента за обращение."}),
        ("address", "reject", {}),
    ):
        state = assert_status(
            decide(client, recording_id, state, finding_id, decision, **extra), 200
        )
        assert workspace(client, recording_id) == state
    result = state["result"]
    for field in ("version", "summary", "segments", "findings", "recommendations"):
        assert result[field] == initial["result"][field]
    for field in ("operatorDraft", "feedback"):
        assert "Озвучивать стоимость раньше в разговоре." in result[field]
        assert "Благодарите клиента за обращение." in result[field]
        assert "Поблагодарить клиента в конце разговора." not in result[field]
        assert "Подтвердить адрес доставки." not in result[field]
    assert "Предположительно не подтвержден адрес доставки." not in result["operatorDraft"]
    assert "Дополнительное предположение." in result["operatorDraft"]
    assert "Дополнительное предположение." not in result["feedback"]
    assert result["reviewComplete"] is False  # The fourth finding is still undecided.
    assert result["operatorDraftStatus"] == "preliminary"
    assert result["feedbackReadiness"] == "not_ready" and result["block7Report"] is None


@pytest.mark.parametrize("operator_id", [None, "new-operator"])
@pytest.mark.parametrize("repair", [False, True])
def test_marked_upload_queues_initial_asr_once_even_without_operator(
    client, s3, connect, monkeypatch, operator_id, repair
):
    from core import workspace_store

    with monkeypatch.context() as patch:
        if repair:

            def unavailable(*args):
                raise RuntimeError("Synthetic SQL registration interruption")

            patch.setattr(workspace_store, "register_upload", unavailable)
        response = upload(client, operator_id=operator_id)
        assert_status(response, 503 if repair else 201)
    assert len(s3.objects) == 1
    key, obj = next(iter(s3.objects.items()))
    recording_id = key.rsplit("/", 1)[1].removesuffix(".mp3")
    assert obj["Metadata"]["auto-process"] == "1"
    assert obj["Metadata"]["block5-snapshot-id"] == SNAPSHOT
    with connect() as conn:
        count = conn.execute("SELECT count(*) FROM final_ws.action").fetchone()[0]
        assert count == (0 if repair else 1)
    state = workspace(client, recording_id)
    assert [(a["stage"], a["status"]) for a in reruns(state)] == [("asr", "pending")]
    assert workspace(client, recording_id) == state
    assert len(s3.objects) == 1  # Repair must not upload another MP3.
    with connect() as conn:
        assert conn.execute(
            "SELECT initial_asr_queued, operator_id FROM final_ws.recording"
        ).fetchone() == (True, operator_id)
        assert conn.execute(
            "SELECT stage, snapshot_id, attempt FROM final_ws.action"
        ).fetchall() == [("asr", SNAPSHOT, 0)]


@pytest.mark.parametrize("operator_id", [None, "old-operator"])
def test_viewing_preexisting_object_does_not_enqueue(client, s3, connect, operator_id):
    recording_id = "8000000000000-" + "b" * 32
    metadata = {"block5-snapshot-id": SNAPSHOT}
    if operator_id:
        metadata.update({"operator-id": operator_id, "operator-name": quote("Оператор QA")})
    s3.seed(recording_id, metadata=metadata)
    assert_status(client.get("/api/calls"), 200)
    assert_status(client.get(f"/api/calls/{recording_id}"), 200)
    state = workspace(client, recording_id)
    assert state["actions"] == [] and state["result"] is None
    assert workspace(client, recording_id) == state
    with connect() as conn:
        assert conn.execute(
            "SELECT initial_asr_queued, operator_id FROM final_ws.recording"
        ).fetchone() == (False, operator_id)
        assert conn.execute("SELECT count(*) FROM final_ws.action").fetchone()[0] == 0
