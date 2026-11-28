"""Frozen SPEC v1: no models/network; only the two public inference hooks mocked.

ASR returns one word list per input path, in input order. JSON must expose A/B
and settings; timed text records may live inside word/segment containers. Phase
wall times may be inside A/B or a top-level timings mapping (seconds or ms).
"""

from __future__ import annotations

import importlib
import inspect
import json
import math
import random
import struct
import wave
from pathlib import Path
from typing import get_type_hints
from unittest.mock import Mock

import pytest


@pytest.fixture
def probe():
    return importlib.import_module("experiments.block1_probe")


def pcm(samples):
    return struct.pack(f"<{len(samples)}h", *samples)


def write_wav(path, data, *, rate=8000, channels=1, width=2):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(width)
        stream.setframerate(rate)
        stream.writeframes(data)


@pytest.fixture
def inputs(tmp_path):
    left, right = tmp_path / "left.wav", tmp_path / "right.wav"
    write_wav(left, pcm([-32768, 32767, -1, 0] * 2000))
    write_wav(right, pcm([32767, 32767, -2, 3] * 2000))
    asr, diar = tmp_path / "asr", tmp_path / "diar"
    asr.mkdir()
    diar.mkdir()
    return {
        "left": left,
        "right": right,
        "left_role": "operator",
        "asr_dir": asr,
        "diar_dir": diar,
        "out": tmp_path / "result.json",
    }


def argv(inputs):
    return [
        value
        for key, item in inputs.items()
        for value in ("--" + key.replace("_", "-"), str(item))
    ]


def invoke(probe, args):
    try:
        status = probe.main(args)
    except SystemExit as exc:
        status = exc.code
    assert type(status) is int, "main(argv) must return an integer exit status"
    return status


def test_typed_public_contract():
    probe = importlib.import_module("experiments.block1_probe")
    contracts = {
        "mix_pcm16": (["left", "right"], bytes),
        "speaker_for_word": (["start_ms", "end_ms", "turns"], str),
        "main": (["argv"], int),
        "asr_tracks": (["paths", "model_dir"], None),
        "diarize_mix": (["path", "model_dir"], None),
    }
    for name, (parameters, result) in contracts.items():
        function = getattr(probe, name)
        assert list(inspect.signature(function).parameters) == parameters
        hints = get_type_hints(function)
        assert all(parameter in hints for parameter in parameters), name
        assert "return" in hints, name
        if result is not None:
            assert hints["return"] is result
    hints = get_type_hints(probe.mix_pcm16)
    assert hints["left"] is bytes and hints["right"] is bytes
    assert get_type_hints(probe.main)["argv"] == list[str]


def test_mix_signed_little_endian_floor_without_overflow(probe):
    extremes = [-32768, -32767, -256, -1, 0, 1, 255, 32766, 32767]
    pairs = [(left, right) for left in extremes for right in extremes]
    rng = random.Random(104)
    pairs += [
        (rng.randint(-32768, 32767), rng.randint(-32768, 32767)) for _ in range(512)
    ]
    left, right = zip(*pairs)
    expected = pcm([(a + b) // 2 for a, b in pairs])
    actual = probe.mix_pcm16(pcm(left), pcm(right))
    assert type(actual) is bytes
    assert actual == expected
    assert probe.mix_pcm16(pcm(right), pcm(left)) == expected


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (b"", b""),
        (b"", b"\x00\x00"),
        (b"\x00\x00", b""),
        (b"\x00", b"\x00"),
        (b"\x00\x00\x00", b"\x00\x00\x00"),
        (b"\x00\x00", b"\x00\x00\x00\x00"),
        (b"\x00\x00\x00\x00", b"\x00\x00"),
    ],
)
def test_mix_rejects_empty_odd_and_unequal_buffers(probe, left, right):
    with pytest.raises(ValueError):
        probe.mix_pcm16(left, right)


@pytest.mark.parametrize(
    ("start", "end", "turns", "expected"),
    [
        (0, 105, [(0, 30, "a"), (30, 75, "b"), (75, 105, "a")], "a"),
        (0, 80, [(0, 20, "a"), (20, 60, "b"), (60, 80, "a")], "unknown"),
        (10, 20, [(0, 10, "a"), (20, 30, "b")], "unknown"),
        (10, 20, [(0, 10, "a"), (10, 20, "b")], "b"),
        (10, 10, [(0, 20, "a")], "unknown"),
        (0, 20, [], "unknown"),
        (5, 15, [(0, 10, "a"), (10, 20, "b")], "unknown"),
        (5, 16, [(0, 10, "a"), (10, 20, "b")], "b"),
    ],
)
def test_speaker_positive_aggregate_overlap(probe, start, end, turns, expected):
    original = list(turns)
    assert probe.speaker_for_word(start, end, turns) == expected
    assert turns == original
    assert probe.speaker_for_word(start, end, list(reversed(turns))) == expected


def tree(root):
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


@pytest.mark.parametrize(
    "fault",
    [
        "missing_left",
        "missing_right",
        "left_directory",
        "corrupt_left",
        "corrupt_right",
        "zero_byte_left",
        "truncated_left",
        "empty_left",
        "empty_right",
        "both_empty",
        "stereo_left",
        "stereo_right",
        "pcm8_left",
        "pcm24_right",
        "rate_mismatch",
        "length_mismatch",
        "missing_asr_dir",
        "missing_diar_dir",
        "asr_is_file",
        "diar_is_file",
        "existing_out",
        "out_is_left",
        "out_is_right",
        "out_is_directory",
        "invalid_role",
        "omit_left",
        "omit_right",
        "omit_left_role",
        "omit_asr_dir",
        "omit_diar_dir",
        "omit_out",
        "unknown_option",
    ],
)
def test_cli_rejects_before_inference_without_writes(
    probe, inputs, tmp_path, monkeypatch, fault
):
    if fault.startswith("missing_"):
        inputs[fault.removeprefix("missing_")] = tmp_path / "absent"
    elif fault == "left_directory":
        inputs["left"] = inputs["asr_dir"]
    elif fault.startswith("corrupt_"):
        inputs[fault.removeprefix("corrupt_")].write_bytes(b"not a wave file")
    elif fault == "zero_byte_left":
        inputs["left"].write_bytes(b"")
    elif fault == "truncated_left":
        path = inputs["left"]
        path.write_bytes(path.read_bytes()[:-4])
    elif fault in {"empty_left", "empty_right", "both_empty"}:
        sides = ("left", "right") if fault == "both_empty" else [fault[6:]]
        for side in sides:
            write_wav(inputs[side], b"")
    elif fault.startswith("stereo_"):
        write_wav(inputs[fault[7:]], pcm([0] * 16000), channels=2)
    elif fault == "pcm8_left":
        write_wav(inputs["left"], b"\x80" * 8000, width=1)
    elif fault == "pcm24_right":
        write_wav(inputs["right"], b"\x00" * 24000, width=3)
    elif fault == "rate_mismatch":
        write_wav(inputs["right"], pcm([0] * 8000), rate=16000)
    elif fault == "length_mismatch":
        write_wav(inputs["right"], pcm([0] * 7999))
    elif fault in {"asr_is_file", "diar_is_file"}:
        inputs[fault.split("_")[0] + "_dir"] = inputs["left"]
    elif fault == "existing_out":
        inputs["out"].write_bytes(b"existing output: preserve byte for byte\x00")
    elif fault in {"out_is_left", "out_is_right"}:
        inputs["out"] = inputs[fault.removeprefix("out_is_")]
    elif fault == "out_is_directory":
        inputs["out"] = inputs["asr_dir"]
    elif fault == "invalid_role":
        inputs["left_role"] = "agent"
    args = argv(inputs)
    if fault.startswith("omit_"):
        index = args.index("--" + fault.removeprefix("omit_").replace("_", "-"))
        args = args[:index] + args[index + 2 :]
    elif fault == "unknown_option":
        args += ["--not-a-probe-option"]
    asr = Mock(side_effect=AssertionError("ASR ran before validation"))
    diar = Mock(side_effect=AssertionError("diarization ran before validation"))
    monkeypatch.setattr(probe, "asr_tracks", asr)
    monkeypatch.setattr(probe, "diarize_mix", diar)
    before = tree(tmp_path)
    assert invoke(probe, args) != 0
    asr.assert_not_called()
    diar.assert_not_called()
    assert tree(tmp_path) == before


def records(node, inherited=None):
    """Read timed text leaves, permitting segment-level role/speaker metadata."""
    inherited = dict(inherited or {})
    if isinstance(node, list):
        return [record for child in node for record in records(child, inherited)]
    if not isinstance(node, dict):
        return []
    inherited.update({key: node[key] for key in ("role", "speaker") if key in node})
    children = [
        record
        for child in node.values()
        if isinstance(child, (dict, list))
        for record in records(child, inherited)
    ]
    if children:
        return children
    if {"text", "start_ms", "end_ms"} <= node.keys():
        return [{**inherited, **node}]
    return []


def assert_phase_wall_time(payload, phase):
    def wall_values(node, timing_context=False):
        if not isinstance(node, dict):
            return []
        values = []
        for key, value in node.items():
            context = timing_context or any(
                marker in key.lower() for marker in ("wall", "timing", "elapsed")
            )
            if context and type(value) in (int, float):
                values.append(value)
            elif isinstance(value, dict):
                values.extend(wall_values(value, context))
        return values

    values = wall_values(payload[phase])
    for key, value in payload.items():
        if isinstance(value, dict) and any(
            marker in key.lower() for marker in ("wall", "timing", "elapsed")
        ):
            phase_times = value.get(phase)
            if type(phase_times) in (int, float):
                values.append(phase_times)
            elif isinstance(phase_times, dict):
                values.extend(wall_values(phase_times, True))
    assert values, f"missing phase {phase} wall times"
    assert all(math.isfinite(value) and value >= 0 for value in values)


@pytest.mark.parametrize("sample_rate", [8000, 16000])
def test_mock_e2e_real_mix_and_role_mapping_reversal(
    probe, inputs, tmp_path, monkeypatch, sample_rate
):
    for side, samples in (
        ("left", [-32768, 32767, -1, 0]),
        ("right", [32767, 32767, -2, 3]),
    ):
        write_wav(inputs[side], pcm(samples * (sample_rate // 4)), rate=sample_rate)
    words = {
        "left": [
            {"text": "left_late", "start_ms": 700, "end_ms": 850},
            {"text": "left_early", "start_ms": -20, "end_ms": 100},
        ],
        "right": [
            {"text": "right_tail", "start_ms": 900, "end_ms": 1100},
            {"text": "right_early", "start_ms": 200, "end_ms": 300},
        ],
        "mix": [
            {"text": "mix_tail", "start_ms": 900, "end_ms": 1100},
            {"text": "mix_second", "start_ms": 400, "end_ms": 450},
            {"text": "mix_aggregate", "start_ms": 0, "end_ms": 105},
            {"text": "mix_tie", "start_ms": 105, "end_ms": 185},
            {"text": "mix_gap", "start_ms": 200, "end_ms": 250},
            {"text": "mix_clip", "start_ms": -20, "end_ms": 20},
        ],
    }
    turns = [
        (0, 30, "s0"),
        (30, 75, "s1"),
        (75, 125, "s0"),
        (125, 165, "s1"),
        (165, 185, "s0"),
        (400, 600, "s1"),
        (850, 1000, "s2"),
    ]
    originals = {side: inputs[side].read_bytes() for side in ("left", "right")}
    expected_mix = pcm([-1, 32767, -2, 1] * (sample_rate // 4))
    calls = []
    mixture_paths = set()

    def check_mix(path):
        path = Path(path).resolve()
        assert path not in {inputs["left"].resolve(), inputs["right"].resolve()}
        with wave.open(str(path), "rb") as stream:
            assert (stream.getnchannels(), stream.getsampwidth()) == (1, 2)
            assert (stream.getframerate(), stream.getnframes()) == (
                sample_rate,
                sample_rate,
            )
            assert stream.getcomptype() == "NONE"
            assert stream.readframes(sample_rate + 1) == expected_mix
        mixture_paths.add(path)
        return path

    def asr_tracks(paths, model_dir):
        assert Path(model_dir).resolve() == inputs["asr_dir"].resolve()
        tracks = []
        for path in paths:
            path = Path(path).resolve()
            side = next(
                (s for s in ("left", "right") if path == inputs[s].resolve()),
                "mix",
            )
            if side == "mix":
                check_mix(path)
            calls.append(("asr", side))
            tracks.append([dict(word) for word in words[side]])
        return tracks

    def diarize_mix(path, model_dir):
        assert Path(model_dir).resolve() == inputs["diar_dir"].resolve()
        calls.append(("diar", check_mix(path)))
        return list(turns)

    monkeypatch.setattr(probe, "asr_tracks", asr_tracks)
    monkeypatch.setattr(probe, "diarize_mix", diarize_mix)
    previous_b = None
    for left_role in ("operator", "customer"):
        calls.clear()
        mixture_paths.clear()
        inputs["left_role"] = left_role
        inputs["out"] = tmp_path / f"{left_role}.json"
        status = probe.main(argv(inputs))
        assert type(status) is int
        assert status == 0
        payload = json.loads(inputs["out"].read_text(encoding="utf-8"))
        assert {"A", "B", "settings"} <= payload.keys()
        assert isinstance(payload["A"], list)
        assert isinstance(payload["B"], list)
        settings = payload["settings"]
        assert settings["left_role"] == left_role
        for key in ("asr_dir", "diar_dir"):
            assert Path(settings[key]).resolve() == inputs[key].resolve()
        result = {}
        for phase in ("A", "B"):
            rows = records(payload[phase])
            assert rows, f"phase {phase} has no timed text records"
            assert [row["start_ms"] for row in rows] == sorted(
                row["start_ms"] for row in rows
            )
            for row in rows:
                start, end = row["start_ms"], row["end_ms"]
                assert type(start) in (int, float) and type(end) in (int, float)
                assert 0 <= start < end <= 1000
            result[phase] = {row["text"]: row for row in rows}
            assert len(result[phase]) == len(rows), "duplicate text records"
            assert_phase_wall_time(payload, phase)
        assert set(result["A"]) == {
            word["text"] for side in ("left", "right") for word in words[side]
        }
        for side, role in (
            ("left", left_role),
            ("right", "customer" if left_role == "operator" else "operator"),
        ):
            for word in words[side]:
                row = result["A"][word["text"]]
                assert row["role"] == role
                assert row["start_ms"] == max(0, word["start_ms"])
                assert row["end_ms"] == min(1000, word["end_ms"])
        expected_speakers = {
            "mix_aggregate": "s0",
            "mix_tie": "unknown",
            "mix_gap": "unknown",
            "mix_second": "s1",
            "mix_clip": "s0",
            "mix_tail": "s2",
        }
        assert set(result["B"]) == set(expected_speakers)
        b_signature = []
        for text, speaker in expected_speakers.items():
            row = result["B"][text]
            assert row["speaker"] == speaker
            assert row["role"] == "unknown", "anonymous voice is not role evidence"
            word = next(word for word in words["mix"] if word["text"] == text)
            assert row["start_ms"] == max(0, word["start_ms"])
            assert row["end_ms"] == min(1000, word["end_ms"])
            b_signature.append((text, row["speaker"], row["role"]))
        if previous_b is not None:
            assert b_signature == previous_b, "B leaked the known A channel roles"
        previous_b = b_signature
        assert sorted(side for kind, side in calls if kind == "asr") == [
            "left",
            "mix",
            "right",
        ]
        assert len([call for call in calls if call[0] == "diar"]) == 1
        assert len(mixture_paths) == 1, "ASR and diarization must use the same mix"
        for side, original in originals.items():
            assert inputs[side].read_bytes() == original
