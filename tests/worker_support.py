"""Deterministic stage payloads, NOT deployed model-accuracy substitutes."""

import copy
import importlib
from typing import Any

import pytest

from tests.support import assert_status, chat, upload, workspace

SEGMENTS = [
    {
        "id": "price-question",
        "speaker": "customer",
        "text": "Сколько стоит доставка?",
        "startMs": 1000,
    },
    {
        "id": "address-question",
        "speaker": "operator",
        "text": "Адрес доставки — улица Мира, 10, верно?",
        "startMs": 2000,
    },
    {
        "id": "address-answer",
        "speaker": "customer",
        "text": "Да, верно.",
        "startMs": 3000,
    },
    {
        "id": "price-answer",
        "speaker": "operator",
        "text": "Доставка стоит 500 рублей.",
        "startMs": 8000,
    },
    {
        "id": "unknown-time",
        "speaker": "unknown",
        "text": "Реплика без достоверного времени.",
        "startMs": None,
    },
]
FINDINGS = [
    {
        "id": "late-price",
        "text": "Цена названа позже, после уточнения адреса, а не оставлена без ответа.",
        "recommendation": "Озвучивать стоимость раньше в разговоре.",
        "segmentIds": ["price-question", "price-answer"],
    },
    {
        "id": "address",
        "text": "Предположительно не подтвержден адрес доставки.",
        "recommendation": "Подтвердить адрес доставки.",
        "segmentIds": ["address-question", "address-answer"],
    },
    {
        "id": "courtesy",
        "text": "Можно завершить разговор вежливее.",
        "recommendation": "Поблагодарить клиента в конце разговора.",
        "segmentIds": ["unknown-time"],
    },
]


class Execute:
    def __init__(self, *, fail_stage=None, marker="", findings=None, large=False):
        self.calls = []
        self.fail_stage = fail_stage
        self.marker = marker
        self.findings = copy.deepcopy(FINDINGS if findings is None else findings)
        self.large = large

    def __call__(self, stage, context) -> dict[str, Any]:
        assert isinstance(context["recordingId"], str)
        assert isinstance(context["actionId"], str)
        assert "snapshotId" in context and isinstance(context["outputs"], dict)
        self.calls.append((stage, copy.deepcopy(context)))
        if stage == self.fail_stage:
            raise RuntimeError("Synthetic upstream component unavailable")
        if stage == "asr":
            segments = copy.deepcopy(SEGMENTS)
            if self.large:
                segments[-1]["text"] = "large-artifact-only-" + "ю" * 100_000
            return {"segments": segments}
        if stage == "emotions":
            assert "asr" in context["outputs"]
            return {"emotions": []}
        if stage == "analysis":
            assert "asr" in context["outputs"] and "emotions" in context["outputs"]
            return {"findings": copy.deepcopy(self.findings)}
        if stage == "summary":
            assert "analysis" in context["outputs"]
            return {
                "summary": "Цена названа позже; адрес подтвержден в вопросе. "
                + self.marker
            }
        if stage == "feedback":
            assert "summary" in context["outputs"]
            return {"feedback": "Синтетический черновик обратной связи. " + self.marker}
        raise AssertionError(f"Unexpected stage {stage}")


def prepare_worker(client, s3, monkeypatch):
    """Missing baseline route must be assertion RED, never collection ImportError."""
    record = assert_status(
        upload(client, operator_id="worker-op", name="Оператор QA"), 201
    )
    state = workspace(client, record["id"])
    pending = [
        a for a in state["actions"] if a["kind"] == "rerun" and a["status"] == "pending"
    ]
    assert len(pending) == 1 and pending[0]["stage"] == "asr", (
        "Assigned upload must enqueue initial ASR"
    )
    try:
        jobs = importlib.import_module("core.workspace_jobs")
    except ImportError as error:
        pytest.fail(
            f"D8 public worker seam unavailable after workspace HTTP succeeded: {error}"
        )
    assert callable(getattr(jobs, "run_once", None)), (
        "D8 requires run_once(execute, *, lease_seconds=120)"
    )
    # recordings.storage is already patched; D8 permits the worker's own alias.
    if hasattr(jobs, "storage"):
        monkeypatch.setattr(jobs, "storage", lambda: s3)
    return record["id"], jobs, state


def schedule(client, recording_id, stage):
    state = workspace(client, recording_id)
    return assert_status(
        chat(
            client,
            recording_id,
            state["revision"],
            "Повтори выбранный этап",
            stage=stage,
        ),
        200,
    )


@pytest.fixture
def worker_case(client, s3, monkeypatch):
    # Defer setup to tuple-unpacking inside the test body. Baseline reports a
    # meaningful HTTP assertion FAILURE, not a fixture/import collection error.
    class Case:
        def __iter__(self):
            return iter(prepare_worker(client, s3, monkeypatch))

    return Case()
