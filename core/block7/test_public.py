"""Offline self-checks derived only from the public block-7 specification.

Run: python -B -m unittest core.block7.test_public
"""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock, patch

from core.block7 import generate
from core.block7.prompts import GUIDED, SHORT
from core.block7.transport import (
    ENDPOINT,
    MAX_RESPONSE_BYTES,
    MODEL,
    TIMEOUT_SECONDS,
    UNAVAILABLE,
    _NoRedirect,
    ask_routerai,
    strict_json,
)


def _payload() -> dict[str, Any]:
    return {
        "segments": [
            {"id": "c", "speaker": "customer", "text": "Расскажите о плане."},
            {"id": "o1", "speaker": "operator", "text": "Выбирайте.", "startMs": 1200},
            {"id": "u", "speaker": "unknown", "text": "Пауза.", "startMs": None},
            {"id": "o2", "speaker": "operator", "text": "Всё.", "startMs": 4500},
        ],
        # Reverse finding order deliberately: output uses transcript order.
        "findings": [
            {
                "id": "f2",
                "segmentIds": ["o2"],
                "text": "Резкое завершение.",
                "decision": "accept",
            },
            {
                "id": "f1",
                "segmentIds": ["c", "o1"],
                "text": "Нет уточнения.",
                "decision": "edit",
                "recommendation": "  Уточните, что вам важно?  ",
            },
        ],
    }


def _response() -> dict[str, Any]:
    return {
        "items": [
            {"id": "f2", "options": ["Спасибо за обращение."]},
            {"id": "f1", "options": ["Что для вас важно в плане?"]},
        ],
        "pattern": None,
        "edits": [
            {"segmentId": "o1", "text": "Уточните, что вам важно?", "ids": ["f1"]},
            {"segmentId": "o2", "text": "Спасибо за обращение.", "ids": ["f2"]},
        ],
    }


class GenerationChecks(unittest.TestCase):
    def test_normalization_order_rendering_and_override(self) -> None:
        payload = _payload()
        payload["secret_extra"] = "must not leave caller"
        payload["segments"][0]["extra"] = "omit"
        payload["findings"][0]["extra"] = "omit"
        payload["findings"].append(
            {
                "id": "ignored",
                "segmentIds": [],
                "text": "Не принято.",
                "decision": "reject",
            }
        )
        original = deepcopy(payload)
        seen: list[dict[str, Any]] = []

        def ask(system: str, data: dict[str, Any]) -> dict[str, Any]:
            self.assertEqual(system, SHORT)
            self.assertEqual(set(data), {"segments", "findings"})
            self.assertEqual(
                set(data["segments"][0]), {"id", "speaker", "text", "startMs"}
            )
            self.assertEqual(
                set(data["findings"][0]),
                {"id", "text", "segmentIds", "decision", "recommendation"},
            )
            self.assertEqual([f["id"] for f in data["findings"]], ["f1", "f2"])
            seen.append(data)
            data["segments"].clear()  # Injection cannot mutate assembly or caller.
            return _response()

        result = generate(payload, ask=ask)
        self.assertEqual(len(seen), 1)
        self.assertEqual(payload, original)
        self.assertEqual(set(result), {"feedback", "items", "pattern", "dialogue"})
        self.assertEqual([item["id"] for item in result["items"]], ["f1", "f2"])
        self.assertIn("  Уточните, что вам важно?  ", result["items"][0]["options"])
        self.assertEqual(
            result["dialogue"][0],
            {
                "id": "c",
                "speaker": "customer",
                "text": "Расскажите о плане.",
                "startMs": None,
                "ids": [],
            },
        )
        self.assertEqual(result["dialogue"][2]["speaker"], "unknown")
        self.assertEqual(result["dialogue"][1]["ids"], ["f1"])
        feedback = result["feedback"]
        for expected in [
            "Общий паттерн не выявлен",
            "1. Нет уточнения.",
            "2. Резкое",
            "«Выбирайте.»",
            "00:01.200",
            "Вариант 1:",
            "Учебный диалог",
            "Оператор [замечания: 1]",
            "Клиент:",
            "Неизвестный:",
        ]:
            self.assertIn(expected, feedback)

    def test_empty_never_calls(self) -> None:
        for decisions in [[], ["reject"], ["pending"], ["reject", "pending"]]:
            payload = _payload()
            payload["findings"] = [
                {"id": str(i), "text": "Нет.", "segmentIds": [], "decision": decision}
                for i, decision in enumerate(decisions)
            ]
            ask = MagicMock(side_effect=AssertionError("Must not call"))
            result = generate(payload, ask=ask)
            ask.assert_not_called()
            self.assertEqual(result["items"], [])
            self.assertEqual(result["dialogue"], [])
            self.assertIsNone(result["pattern"])
            self.assertIn("ошибок нет", result["feedback"])

    def test_invalid_upstream(self) -> None:
        cases: list[Any] = [None, {}, {"segments": []}, {"findings": []}]
        for entity, field, values in [
            ("segments", "id", [None, "", "  ", 2, "o2"]),
            ("segments", "speaker", [None, "client", [], ""]),
            ("segments", "text", [None, "", "  "]),
            ("segments", "startMs", [-1, True, 1.1, "0"]),
            ("findings", "id", [None, "", "  ", "f1"]),
            ("findings", "text", [None, "", "  "]),
            ("findings", "decision", [None, "", "approved", []]),
            (
                "findings",
                "segmentIds",
                [None, "o2", [], ["missing"], ["c"], ["o2", "o2"]],
            ),
        ]:
            for value in values:
                payload = _payload()
                payload[entity][0][field] = value
                cases.append(payload)
        for entity, fields in [
            ("segments", ["id", "speaker", "text"]),
            ("findings", ["id", "text", "decision", "segmentIds"]),
        ]:
            for field in fields:
                payload = _payload()
                del payload[entity][0][field]
                cases.append(payload)
        for value in [None, "", "   ", 123]:
            payload = _payload()
            payload["findings"][1]["recommendation"] = value
            cases.append(payload)
        payload = _payload()
        del payload["findings"][1]["recommendation"]
        cases.append(payload)
        payload = _payload()
        payload["segments"][3]["startMs"] = 100
        cases.append(payload)
        for payload in cases:
            with self.subTest(payload=payload):
                ask = MagicMock()
                with self.assertRaises(ValueError):
                    generate(payload, ask=ask)
                ask.assert_not_called()

    def test_invalid_model_response(self) -> None:
        cases: list[Any] = [None, {}, {**_response(), "extra": True}]
        for field in ["items", "pattern", "edits"]:
            response = _response()
            del response[field]
            cases.append(response)
        for value in [
            None,
            [],
            "bad",
            [{"id": "f1", "options": []}],
            [{"id": "f1", "options": [" "]}],
            [{"id": "other", "options": ["Текст"]}],
        ]:
            cases.append({**_response(), "items": value})
        response = _response()
        response["items"].append(deepcopy(response["items"][0]))
        cases.append(response)
        for field, values in [
            ("segmentId", ["c", "u", "missing", "o2"]),
            ("text", [None, "", "   ", "Выбирайте."]),
            ("ids", [[], ["missing"], ["f1", "f1"], ["f1", "f2"]]),
        ]:
            for value in values:
                response = _response()
                response["edits"][0][field] = value
                cases.append(response)
        for edits in [[], _response()["edits"][:1], _response()["edits"] * 2]:
            cases.append({**_response(), "edits": edits})
        for pattern in [
            {},
            {"text": "Паттерн", "ids": ["f1"]},
            {"text": "Паттерн", "ids": ["f1", "f1"]},
            {"text": " ", "ids": ["f1", "f2"]},
        ]:
            cases.append({**_response(), "pattern": pattern})
        for response in cases:
            with self.subTest(response=response):
                with self.assertRaisesRegex(RuntimeError, UNAVAILABLE) as caught:
                    generate(_payload(), ask=lambda system, data: response)
                self.assertIsNone(caught.exception.__context__)

    def test_distinct_episode_pattern_and_shared_edit(self) -> None:
        response = _response()
        response["pattern"] = {
            "text": "Недостаточно сопровождения.",
            "ids": ["f1", "f2"],
        }
        result = generate(_payload(), ask=lambda system, data: response)
        self.assertEqual(result["pattern"], response["pattern"])
        self.assertIn("Связанные замечания: 1, 2", result["feedback"])
        payload = _payload()
        payload["findings"][0]["segmentIds"] = ["o2", "o1"]
        # Earliest operator anchor, not citation-list order, defines an episode.
        with self.assertRaises(RuntimeError):
            generate(payload, ask=lambda system, data: response)
        response["pattern"] = None
        response["edits"] = [
            {"segmentId": "o1", "text": "Что вам важно?", "ids": ["f1", "f2"]}
        ]
        self.assertEqual(
            generate(payload, ask=lambda system, data: response)["dialogue"][1]["ids"],
            ["f1", "f2"],
        )

    def test_injected_errors_are_sanitized(self) -> None:
        ask = MagicMock(side_effect=ValueError("SECRET provider dialogue"))
        with self.assertRaises(RuntimeError) as caught:
            generate(_payload(), ask=ask)
        ask.assert_called_once()
        self.assertEqual(str(caught.exception), UNAVAILABLE)
        self.assertIsNone(caught.exception.__context__)

    def test_prompt_variants(self) -> None:
        self.assertNotEqual(SHORT, GUIDED)
        for prompt in [SHORT, GUIDED]:
            for term in [
                "Russian",
                "СВАТ",
                "резюме.pdf",
                "at most two",
                "Reviewer",
                "scores",
            ]:
                self.assertIn(term, prompt)


class TransportChecks(unittest.TestCase):
    def test_strict_json(self) -> None:
        for value in [
            '{"a":1,"a":2}',
            '{"a":{"x":1,"x":2}}',
            '{"a":NaN}',
            '{"a":Infinity}',
            '{"a":1e999}',
            "{} trailing",
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                strict_json(value)
        self.assertEqual(strict_json('{"a":null}'), {"a": None})

    def _wire(self, raw: bytes, status: int = 200) -> tuple[MagicMock, MagicMock]:
        response = MagicMock()
        response.status = status
        response.read.return_value = raw
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        return opener, response

    def test_single_bounded_fixed_request(self) -> None:
        wire = json.dumps(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(_response())},
                    }
                ]
            }
        ).encode()
        opener, response = self._wire(wire)
        with (
            patch(
                "core.block7.transport.os.environ", {"ROUTERAI_API_KEY": "offline-test"}
            ),
            patch("core.block7.transport.build_opener", return_value=opener) as builder,
        ):
            self.assertEqual(
                ask_routerai(SHORT, {"segments": [], "findings": []}), _response()
            )
        opener.open.assert_called_once()
        response.read.assert_called_once_with(MAX_RESPONSE_BYTES + 1)
        args, kwargs = opener.open.call_args
        self.assertEqual(args[0].full_url, ENDPOINT)
        self.assertEqual(kwargs, {"timeout": TIMEOUT_SECONDS})
        self.assertEqual(json.loads(args[0].data)["model"], MODEL)
        self.assertIsInstance(builder.call_args.args[1], _NoRedirect)

    def test_unavailable_and_malformed_wire(self) -> None:
        valid = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        for raw in [
            b"x" * (MAX_RESPONSE_BYTES + 1),
            b"not json",
            b"\xff",
            b"[]",
            b'{"choices":[],"choices":[]}',
            b'{"choices":[]}',
            json.dumps({"choices": [{"finish_reason": "length"}]}).encode(),
            json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"x":1,"x":2}'},
                        }
                    ]
                }
            ).encode(),
        ]:
            opener, _ = self._wire(raw)
            with (
                patch(
                    "core.block7.transport.os.environ",
                    {"ROUTERAI_API_KEY": "offline-test"},
                ),
                patch("core.block7.transport.build_opener", return_value=opener),
            ):
                with self.assertRaises(RuntimeError) as caught:
                    ask_routerai(SHORT, {})
                self.assertEqual(str(caught.exception), UNAVAILABLE)
                self.assertIsNone(caught.exception.__context__)
            opener.open.assert_called_once()
        opener, response = self._wire(json.dumps(valid).encode(), status=302)
        with (
            patch(
                "core.block7.transport.os.environ", {"ROUTERAI_API_KEY": "offline-test"}
            ),
            patch("core.block7.transport.build_opener", return_value=opener),
        ):
            with self.assertRaises(RuntimeError):
                ask_routerai(SHORT, {})
        response.read.assert_not_called()
        with (
            patch("core.block7.transport.os.environ", {}),
            patch("core.block7.transport.build_opener") as builder,
        ):
            with self.assertRaises(RuntimeError):
                ask_routerai(SHORT, {})
            builder.assert_not_called()
        opener.open.side_effect = OSError("SECRET provider dialogue")
        with (
            patch(
                "core.block7.transport.os.environ", {"ROUTERAI_API_KEY": "offline-test"}
            ),
            patch("core.block7.transport.build_opener", return_value=opener),
        ):
            with self.assertRaises(RuntimeError) as caught:
                ask_routerai(SHORT, {})
            self.assertEqual(str(caught.exception), UNAVAILABLE)
            self.assertIsNone(caught.exception.__context__)


if __name__ == "__main__":
    unittest.main()
