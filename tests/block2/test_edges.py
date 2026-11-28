"""Public fail-closed cases; no implementation internals or real labels.

A refusal is None, ValueError, or TypeError. These checks do not require score
normalization, rejection of zero delta, or any extra policy for valid inputs.
Offline CLI tests use only the public input schemas and flags. All data, manual
fixture labels, responses, and relative ledger/lock outputs stay under tmp_path.
"""

import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import pytest


def _assert_refused(operation, *args, **kwargs):
    try:
        result = operation(*args, **kwargs)
    except (ValueError, TypeError):
        return
    assert result is None


@pytest.mark.parametrize("scores", [None, [], "positive", {}])
def test_audio_vote_refuses_missing_or_malformed_scores(scores):
    from experiments.block2.core import audio_vote

    _assert_refused(audio_vote, scores)


@pytest.mark.parametrize("value", [None, "0.90", True, False, [], {}])
def test_audio_vote_refuses_nonnumeric_scores(value):
    from experiments.block2.core import audio_vote

    _assert_refused(audio_vote, {"positive": value, "neutral": 0.10})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
@pytest.mark.parametrize("label", ["positive", "neutral", "other"])
def test_audio_vote_refuses_nonfinite_score_in_any_position(value, label):
    from experiments.block2.core import audio_vote

    scores = {"positive": 0.90, "neutral": 0.05, "other": 0.05}
    scores[label] = value
    _assert_refused(audio_vote, scores)


@pytest.mark.parametrize(
    "score",
    [True, False, "1", 0.25, 2, -2, float("nan"), float("inf"), -float("inf")],
)
def test_text_vote_refuses_invalid_and_nonfinite_scores(score):
    from experiments.block2.core import text_vote

    row = {
        "id": "edge-turn-1",
        "text_score": score,
        "basis": "explicit",
        "quote": "Спасибо!",
    }
    _assert_refused(text_vote, "edge-turn-1", "Спасибо!", row)


@pytest.mark.parametrize("slot", ["text", "audio"])
@pytest.mark.parametrize(
    "score",
    [True, False, "1", [], {}, 2, -2, float("nan"), float("inf"), -float("inf")],
)
def test_fuse_refuses_invalid_and_nonfinite_votes(slot, score):
    from experiments.block2.core import fuse

    t, a = (score, 0) if slot == "text" else (0, score)
    _assert_refused(fuse, t, a)


@pytest.mark.parametrize(
    "weight",
    [-0.01, 1.01, None, "0.70", [], {}, float("nan"), float("inf"), -float("inf")],
)
def test_fuse_refuses_invalid_weight(weight):
    from experiments.block2.core import fuse

    _assert_refused(fuse, 1, 0, w=weight)


@pytest.mark.parametrize("delta", [-0.001, -1.0])
def test_fuse_refuses_negative_delta(delta):
    from experiments.block2.core import fuse

    _assert_refused(fuse, 1, 0, delta=delta)


@pytest.fixture
def separated_stereo():
    import numpy as np

    return np.array([[0.2, 0.0], [-0.4, 0.0], [0.0, 0.3], [0.0, -0.6]])


@pytest.mark.parametrize("role", [None, "", "unknown", True, 1, [], {}])
def test_route_audio_refuses_unrecognized_role(separated_stereo, role):
    from experiments.block2.core import route_audio

    _assert_refused(
        route_audio,
        separated_stereo,
        role,
        mixed=False,
        overlap=False,
        attributed=True,
    )


@pytest.mark.parametrize("role", ["operator", "customer"])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("mixed", [False, True])
def test_route_audio_refuses_unattributed_interval(
    separated_stereo, role, channels, mixed
):
    from experiments.block2.core import route_audio

    samples = (
        separated_stereo if channels == 2 else separated_stereo.sum(axis=1)[:, None]
    )
    _assert_refused(
        route_audio, samples, role, mixed=mixed, overlap=False, attributed=False
    )


@pytest.mark.parametrize("role", ["operator", "customer"])
@pytest.mark.parametrize(
    "shape",
    [(), (4,), (4, 1, 1), (0, 1), (0, 2), (4, 0), (4, 3), (4, 4)],
    ids=[
        "scalar",
        "flat",
        "three-dimensional",
        "empty-mono",
        "empty-stereo",
        "zero-channels",
        "three-channels",
        "four-channels",
    ],
)
def test_route_audio_refuses_bad_shapes_and_unsupported_channels(shape, role):
    import numpy as np

    from experiments.block2.core import route_audio

    _assert_refused(
        route_audio,
        np.zeros(shape, dtype=float),
        role,
        mixed=False,
        overlap=False,
        attributed=True,
    )


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _run_cli(run, script_name, command, *arguments):
    script = (
        Path(__file__).resolve().parents[2] / "experiments" / "block2" / script_name
    )
    # Only OS essentials are inherited, never API credentials or injection vars.
    # Relative global locks/ledgers must resolve in the isolated fixture cwd.
    env = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP")
        if key in os.environ
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(script), command, *map(str, arguments)],
        cwd=run["cwd"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def _assert_cli_success(completed):
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.fixture
def offline_run(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    manifest = []
    for split, count, number_base in [("calibration", 60, 1000), ("holdout", 30, 2000)]:
        for index in range(count):
            source_id = f"synthetic-{split}-{index:03d}"
            manifest.append(
                {
                    "id": source_id,
                    "split": split,
                    "text": f"Оператор: Подтверждаю номер заказа {number_base + index}.",
                    "wav": f"{source_id}.wav",
                }
            )
            # Fake silence, not a recording or an emotion model input. The CLI
            # receives independently fixed audio scores below, never real labels.
            with wave.open(str(tmp_path / f"{source_id}.wav"), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(b"\x00\x00" * 1600)

    assert len({row["id"] for row in manifest}) == 90
    paths = {
        "cwd": tmp_path,
        "run_dir": run_dir,
        "manifest": tmp_path / "manifest.json",
        "audio": run_dir / "audio.json",
    }
    _write_json(paths["manifest"], manifest)
    _write_json(
        paths["audio"],
        {
            row["id"]: {"neutral": 0.90, "angry": 0.05, "positive": 0.05}
            for row in manifest
        },
    )
    for split in ("calibration", "holdout"):
        path = tmp_path / f"{split}.labels.json"
        paths[f"{split}_labels"] = path
        _write_json(
            path,
            {
                "version": 1,
                "split": split,
                "source": "manual",
                "blind": True,
                "labels": [
                    {"id": row["id"], "score": 0}
                    for row in manifest
                    if row["split"] == split
                ],
            },
        )
    return paths


def _prepare_and_verify(run):
    _assert_cli_success(
        _run_cli(
            run,
            "text.py",
            "prepare",
            "--run-dir",
            run["run_dir"],
            "--manifest",
            run["manifest"],
        )
    )
    batches = _read_json(run["run_dir"] / "requests.json")["batches"]
    expected_text = {row["id"]: row["text"] for row in _read_json(run["manifest"])}
    seen = set()
    for index, batch in enumerate(batches):
        response = []
        for target in batch["targets"]:
            assert target["text"] == expected_text[target["id"]]
            seen.add(target["id"])
            response.append(
                {
                    "id": target["id"],
                    "text_score": 0,
                    "basis": "factual",
                    "quote": target["text"],
                }
            )
        response_path = run["cwd"] / f"response-{index:04d}.json"
        _write_json(response_path, response)
        _assert_cli_success(
            _run_cli(
                run,
                "text.py",
                "verify",
                "--run-dir",
                run["run_dir"],
                "--batch",
                batch["id"],
                "--response",
                response_path,
            )
        )
    assert seen == set(expected_text)


def _evaluate(run, command, labels=None):
    split = "calibration" if command == "calibrate" else "holdout"
    return _run_cli(
        run,
        "evaluate.py",
        command,
        "--run-dir",
        run["run_dir"],
        "--manifest",
        run["manifest"],
        "--audio",
        run["audio"],
        "--labels",
        labels if labels is not None else run[f"{split}_labels"],
    )


def _calibrate(run):
    _assert_cli_success(_evaluate(run, "calibrate"))
    _read_json(run["run_dir"] / "calibration.metrics.json")
    return _read_json(run["run_dir"] / "calibration.freeze.json")


def _configurations(value):
    # Public knobs are w/delta; the contract does not fix their JSON nesting.
    if isinstance(value, dict):
        if "w" in value and "delta" in value:
            yield value["w"], value["delta"]
        for child in value.values():
            yield from _configurations(child)
    elif isinstance(value, list):
        for child in value:
            yield from _configurations(child)


def _snapshot(run):
    paths = [
        run["manifest"],
        run["calibration_labels"],
        run["holdout_labels"],
        *(path for path in run["run_dir"].rglob("*") if path.is_file()),
    ]
    return {path: path.read_bytes() for path in paths}


def _assert_unchanged(snapshot):
    for path, expected in snapshot.items():
        assert path.read_bytes() == expected, f"CLI mutated {path.name}"


def test_offline_cli_neutral_tie_selects_baseline_and_freezes_holdout(offline_run):
    run = offline_run
    _prepare_and_verify(run)
    assert _evaluate(run, "holdout").returncode != 0
    assert not (run["run_dir"] / "calibration.freeze.json").exists()
    assert not (run["run_dir"] / "holdout.metrics.json").exists()

    frozen = _calibrate(run)
    configs = list(_configurations(frozen))
    assert configs, "Freeze must identify the selected public w/delta configuration"
    assert any(
        weight == pytest.approx(0.70) and delta == pytest.approx(1.5)
        for weight, delta in configs
    ), "Neutral calibration ties must freeze the baseline w=0.70, delta=1.5"

    snapshot = _snapshot(run)
    _assert_cli_success(_evaluate(run, "holdout"))
    _read_json(run["run_dir"] / "holdout.metrics.json")
    _assert_unchanged(snapshot)


@pytest.mark.parametrize("split", ["calibration", "holdout"])
def test_offline_cli_refuses_missing_manual_labels(offline_run, split):
    run = offline_run
    _prepare_and_verify(run)
    if split == "holdout":
        _calibrate(run)
    incomplete = _read_json(run[f"{split}_labels"])
    incomplete["labels"] = incomplete["labels"][:-1]
    labels_path = run["cwd"] / f"{split}.missing-label.json"
    _write_json(labels_path, incomplete)
    snapshot = _snapshot(run)
    command = "calibrate" if split == "calibration" else "holdout"
    assert _evaluate(run, command, labels_path).returncode != 0
    _assert_unchanged(snapshot)
    if split == "calibration":
        assert not (run["run_dir"] / "calibration.freeze.json").exists()


@pytest.mark.parametrize("changed_input", ["manifest", "audio"])
def test_offline_cli_holdout_refuses_changed_frozen_inputs(offline_run, changed_input):
    run = offline_run
    _prepare_and_verify(run)
    _calibrate(run)
    manifest = _read_json(run["manifest"])
    if changed_input == "manifest":
        manifest[0]["text"] += " Оператор: Номер подтверждён."
        _write_json(run["manifest"], manifest)
    else:
        audio = _read_json(run["audio"])
        audio[manifest[0]["id"]] = {"neutral": 0.05, "angry": 0.05, "positive": 0.90}
        _write_json(run["audio"], audio)
    snapshot = _snapshot(run)
    assert _evaluate(run, "holdout").returncode != 0
    _assert_unchanged(snapshot)
    assert not (run["run_dir"] / "holdout.metrics.json").exists()
