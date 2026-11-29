"""Production job runner in another process; ONLY inference is synthetic.

The tone has no speech. These stage payloads exercise orchestration/review, never
recognition quality. No storage, database, job claim or publication is patched.
"""

import argparse
import copy
import importlib
import json
import time
from pathlib import Path

from tests.e2e.isolation import install_network_guard

STAGES = ("asr", "emotions", "analysis", "summary", "feedback")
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
        "text": "Улица Мира, 10, верно?",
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
        "text": "Спасибо за разговор.",
        "startMs": None,
    },
]
FINDINGS = [
    {
        "id": "late-price",
        "text": "Цена названа позже, но вопрос не оставлен без ответа.",
        "recommendation": "Озвучивать стоимость раньше.",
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
        "recommendation": "Поблагодарить клиента.",
        "segmentIds": ["unknown-time"],
    },
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--fail-stage", choices=STAGES)
    args = parser.parse_args()
    install_network_guard()
    run_once = importlib.import_module("core.workspace_jobs").run_once

    def execute(stage, context):
        assert stage in STAGES
        assert all(isinstance(context[k], str) for k in ("recordingId", "actionId"))
        assert "snapshotId" in context
        outputs = context["outputs"]
        assert isinstance(outputs, dict)
        assert set(STAGES[: STAGES.index(stage)]) <= set(outputs), (
            "Missing upstream artifacts"
        )
        with args.audit.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    {
                        "stage": stage,
                        "actionId": context["actionId"],
                        "recordingId": context["recordingId"],
                        "upstream": sorted(outputs),
                    }
                )
                + "\n"
            )
        # Makes running/lease state observable over HTTP, not just pending -> done.
        time.sleep(0.35)
        if stage == args.fail_stage:
            raise RuntimeError(
                "Synthetic inference unavailable (offline failure probe)"
            )
        return copy.deepcopy(
            {
                "asr": {"segments": SEGMENTS},
                "emotions": {"emotions": []},
                "analysis": {"findings": FINDINGS},
                "summary": {
                    "summary": "Цена названа позже; адрес подтвержден в вопросе."
                },
                "feedback": {
                    "feedback": "Черновик синтетического анализа, не оценка качества ML."
                },
            }[stage]
        )

    run_once(execute, lease_seconds=120)


if __name__ == "__main__":
    main()
