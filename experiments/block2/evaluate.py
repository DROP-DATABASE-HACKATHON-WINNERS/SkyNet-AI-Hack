"""Calibration-only selection followed by a separately invoked frozen holdout.

  python experiments/block2/evaluate.py calibrate \
      --labels data/block2/run/calibration.labels.json
  python experiments/block2/evaluate.py holdout \
      --labels data/block2/run/holdout.labels.json

Defaults: --run-dir data/block2/run; --audio defaults to <run-dir>/audio.json.
Default --manifest: <run-dir>/manifest.json (data/block2/run/manifest.json).
Reads requests.json/text.json produced by text.py. Audio schema is an object
mapping EVERY manifest id to a nonempty {model_emotion: probability} dictionary;
probabilities must be finite and in [0,1] (core does not require sum-to-one).

Labels schema (separate file for EACH split):
{"version":1,"split":"calibration","source":"manual","blind":true,
 "labels":[{"id":"clip1","score":-1},{"id":"clip2","score":"undetermined"}]}
Every split target must have exactly one explicit manual label. No null/missing
labels; numeric labels are -1,-0.5,0,0.5,1. At least 60 calibration and 30 holdout
targets. Blind/source declarations
are human attestations, not proof of a genuinely blinded annotation process.

Core contract, supplied separately in experiments/block2/core.py:
audio_vote(scores), text_vote(target_id,text,row), fuse(t,a,w=.70,delta=1.5).
Votes and fusion must return a finite number in [-1,1], or None (abstention).
Text rows use id/text_score/basis/quote, with the core's discrete rubric or null.
Invalid inputs or core results raise errors, NEVER become model abstentions.

Outputs: calibration.metrics.json, calibration.freeze.json, holdout.metrics.json.
All are exclusive-create: no overwriting previous evaluations/freezes. Freeze
pins manifest, plan, text/audio files, core and both script bytes, plus calibration
label fingerprint. Holdout validates these BEFORE opening its label file; it
never reselects. Hashes detect accidental changes, not malicious file replacement.
No production integration, remote calls, or credential access.
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import sys
from pathlib import Path

if __package__:
    from . import text
else:
    import text

VERSION = "block2-evaluation-v1"
BASELINE = "w0.70-d1.5"
CONFIGS = [
    {"name": f"w{w:.2f}-d{d:g}", "w": w, "delta": d}
    for w in (0.50, 0.70, 0.85)
    for d in (1.5, 2.0)
]
CONFIGS.append({"name": "text-only", "w": 1.0, "delta": None})
CORE_PATH = Path(__file__).with_name("core.py")


def load_core():
    if not CORE_PATH.is_file():
        raise ValueError("experiments/block2/core.py is required for evaluation")
    spec = importlib.util.spec_from_file_location("_block2_experiment_core", CORE_PATH)
    if spec is None or spec.loader is None:
        raise ValueError("cannot load experiment core")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if any(
        not callable(getattr(module, name, None))
        for name in ("audio_vote", "text_vote", "fuse")
    ):
        raise ValueError("core must implement audio_vote, text_vote and fuse")
    return module


def numeric_vote(value):
    if value is not None and (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or not -1 <= value <= 1
    ):
        raise ValueError(
            "core returned invalid vote; expected number in [-1,1] or None"
        )
    return value


def load_labels(path, split, expected):
    labels = text.read_json(path)
    if not isinstance(labels, dict) or set(labels) != {
        "version",
        "split",
        "source",
        "blind",
        "labels",
    }:
        raise ValueError("wrong manual labels schema")
    if (
        type(labels["version"]) is not int
        or labels["version"] != 1
        or labels["split"] != split
    ):
        raise ValueError("wrong labels version/split")
    if (
        labels["source"] != "manual"
        or labels["blind"] is not True
        or not isinstance(labels["labels"], list)
    ):
        raise ValueError("explicit blind/manual annotation declaration required")
    minimum = 60 if split == "calibration" else 30
    if len(expected) < minimum:
        raise ValueError(f"at least {minimum} complete {split} targets required")
    result = {}
    for row in labels["labels"]:
        if not isinstance(row, dict) or set(row) != {"id", "score"}:
            raise ValueError("each label must explicitly contain id and score")
        target, score = row["id"], row["score"]
        if not isinstance(target, str) or target not in expected or target in result:
            raise ValueError("extra/wrong/duplicate label target")
        if score != "undetermined" and not (
            type(score) in (int, float) and score in text.SCORES
        ):
            raise ValueError(
                "manual score must be -1,-.5,0,.5,1 or explicit 'undetermined', not null"
            )
        result[target] = None if score == "undetermined" else score
    if set(result) != set(expected):
        raise ValueError("missing manual labels; missing never means undetermined")
    return result


def load_inputs(args):
    manifest = text.manifest_rows(args.manifest)
    plan = text.load_plan(args.run_dir)
    rebuilt = text.build_plan(manifest, plan["batch_size"], plan["max_tokens"])
    if rebuilt != plan:
        raise ValueError("manifest does not match prepared requests")
    if not (args.run_dir / "text.json").is_file():
        raise ValueError("validated text cache required")
    cache = text.load_cache(args.run_dir, plan)
    audio = text.read_json(args.audio)
    ids = {row["id"] for row in manifest}
    if (
        sum(r["split"] == "calibration" for r in manifest) < 60
        or sum(r["split"] == "holdout" for r in manifest) < 30
    ):
        raise ValueError(
            "manifest requires at least 60 calibration and 30 holdout targets"
        )
    if not isinstance(audio, dict) or set(audio) != ids or set(cache["results"]) != ids:
        raise ValueError(
            "complete exact audio/text target sets required; transport gaps are errors"
        )
    for scores in audio.values():
        if (
            not isinstance(scores, dict)
            or not scores
            or any(not isinstance(k, str) or not k for k in scores)
        ):
            raise ValueError("audio requires nonempty probability dictionaries")
        if any(
            type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1
            for p in scores.values()
        ):
            raise ValueError("invalid audio probability")
    return manifest, cache["results"], audio


def input_fingerprints(args):
    return {
        "manifest": text.file_fingerprint(args.manifest),
        "requests": text.file_fingerprint(args.run_dir / "requests.json"),
        "text": text.file_fingerprint(args.run_dir / "text.json"),
        "audio": text.file_fingerprint(args.audio),
        "core": text.file_fingerprint(CORE_PATH),
        "text_code": text.file_fingerprint(Path(text.__file__)),
        "evaluate_code": text.file_fingerprint(Path(__file__)),
    }


def item_loss(expected, predicted):
    if expected is None:
        return 0.0 if predicted is None else 1.0
    return 1.0 if predicted is None else abs(expected - predicted)


def metrics(labels, predictions):
    if not labels or set(labels) != set(predictions):
        raise ValueError("metrics require identical nonempty target sets")
    items = [
        {
            "id": target,
            "expected": labels[target],
            "predicted": predictions[target],
            "loss": item_loss(labels[target], predictions[target]),
        }
        for target in sorted(labels)
    ]
    known = [r for r in items if r["expected"] is not None]
    numeric_known = [r for r in known if r["predicted"] is not None]
    numeric = sum(r["predicted"] is not None for r in items)
    correct_abstentions = sum(
        r["expected"] is None and r["predicted"] is None for r in items
    )
    incorrect_abstentions = sum(
        r["expected"] is not None and r["predicted"] is None for r in items
    )
    return {
        "n": len(items),
        "known_n": len(known),
        "unknown_n": len(items) - len(known),
        "known_numeric_n": len(numeric_known),
        "known_numeric_mae": (
            sum(r["loss"] for r in numeric_known) / len(numeric_known)
        )
        if numeric_known
        else None,
        "coverage": numeric / len(items),
        "known_coverage": len(numeric_known) / len(known) if known else None,
        "correct_abstentions": correct_abstentions,
        "incorrect_abstentions": incorrect_abstentions,
        "incorrect_numeric_on_unknown": sum(
            r["expected"] is None and r["predicted"] is not None for r in items
        ),
        "mean_loss_per_item": sum(r["loss"] for r in items) / len(items),
        "items": items,
    }


def evaluate_configs(core, manifest, rows, audio, labels, configs):
    votes = {}
    for row in manifest:
        target = row["id"]
        if target in labels:
            t = numeric_vote(core.text_vote(target, row["text"], rows[target]))
            # A core rejecting a structurally valid row is not a new null result.
            if t != rows[target]["text_score"]:
                raise ValueError(
                    "core.text_vote disagrees with validated score contract"
                )
            a = numeric_vote(core.audio_vote(audio[target]))
            votes[target] = (t, a)
    reports = {}
    for config in configs:
        predicted = {
            target: (
                t
                if config["delta"] is None
                else numeric_vote(core.fuse(t, a, w=config["w"], delta=config["delta"]))
            )
            for target, (t, a) in votes.items()
        }
        reports[config["name"]] = metrics(labels, predicted)
    return reports


def tie_rank(config):
    return (
        config["name"] != BASELINE,
        abs(config["w"] - 0.70),
        config["delta"] if config["delta"] is not None else math.inf,
    )


def select(reports):
    best_loss = min(report["mean_loss_per_item"] for report in reports.values())
    tied = [
        c
        for c in CONFIGS
        if math.isclose(
            reports[c["name"]]["mean_loss_per_item"],
            best_loss,
            rel_tol=0,
            abs_tol=1e-12,
        )
    ]
    winner = min(tied, key=tie_rank)
    baseline = next(c for c in CONFIGS if c["name"] == BASELINE)
    baseline_losses = {r["id"]: r["loss"] for r in reports[BASELINE]["items"]}
    gains = sorted(
        (
            (baseline_losses[r["id"]] - r["loss"], r["id"])
            for r in reports[winner["name"]]["items"]
        ),
        key=lambda pair: (-pair[0], pair[1]),
    )
    remaining_gain = sum(gain for gain, _ in gains[2:])
    robust = winner["name"] != BASELINE and remaining_gain > 1e-12
    return (winner if robust else baseline), {
        "best_before_robustness": winner["name"],
        "dropped_ids": [target for _, target in gains[:2]],
        "remaining_total_gain": remaining_gain,
        "robust_improvement": robust,
        "rule": "min calibration mean loss; baseline ties, closest weight, smaller delta; drop top two gains",
    }


def calibrate(args):
    metrics_path = args.run_dir / "calibration.metrics.json"
    freeze_path = args.run_dir / "calibration.freeze.json"
    if metrics_path.exists() or freeze_path.exists():
        raise ValueError("calibration outputs already exist; never overwrite a freeze")
    before = input_fingerprints(args)
    manifest, rows, audio = load_inputs(args)
    ids = {r["id"] for r in manifest if r["split"] == "calibration"}
    labels_hash = text.file_fingerprint(args.labels)
    labels = load_labels(args.labels, "calibration", ids)
    core = load_core()
    reports = evaluate_configs(core, manifest, rows, audio, labels, CONFIGS)
    selected, selection = select(reports)
    if before != input_fingerprints(args) or labels_hash != text.file_fingerprint(
        args.labels
    ):
        raise ValueError("inputs changed while calibrating")
    report = {
        "version": VERSION,
        "split": "calibration",
        "fingerprints": before,
        "labels_fingerprint": labels_hash,
        "configs": reports,
        "selected": selected,
        "selection": selection,
    }
    freeze = {
        "version": VERSION,
        "selected": selected,
        "selection": selection,
        "fingerprints": before,
        "calibration_labels_fingerprint": labels_hash,
        "calibration_report_fingerprint": text.fingerprint(report),
    }
    freeze["fingerprint"] = text.fingerprint(freeze)
    text.write_json(metrics_path, report, exclusive=True)
    text.write_json(freeze_path, freeze, exclusive=True)
    print(
        f"frozen {selected['name']} using calibration only; holdout labels not opened"
    )


def holdout(args):
    output = args.run_dir / "holdout.metrics.json"
    if output.exists():
        raise ValueError(
            "holdout output already exists; do not repeatedly tune on holdout"
        )
    freeze = text.read_json(args.run_dir / "calibration.freeze.json")
    if not isinstance(freeze, dict):
        raise TypeError("invalid calibration freeze schema")
    unsigned = {k: v for k, v in freeze.items() if k != "fingerprint"}
    if freeze.get("version") != VERSION or text.fingerprint(unsigned) != freeze.get(
        "fingerprint"
    ):
        raise ValueError("invalid calibration freeze")
    if freeze.get("selected") not in CONFIGS:
        raise ValueError("unknown frozen configuration")
    before = input_fingerprints(args)
    if freeze.get("fingerprints") != before:
        raise ValueError("frozen input/code fingerprints changed")
    calibration = text.read_json(args.run_dir / "calibration.metrics.json")
    if text.fingerprint(calibration) != freeze.get("calibration_report_fingerprint"):
        raise ValueError("calibration report changed")
    selected, selection = select(calibration["configs"])
    if selected != freeze["selected"] or selection != freeze["selection"]:
        raise ValueError("frozen selection does not match calibration")
    manifest, rows, audio = load_inputs(args)
    core = load_core()
    ids = {r["id"] for r in manifest if r["split"] == "holdout"}
    # First access to the holdout label file is AFTER all freeze checks above.
    labels_hash = text.file_fingerprint(args.labels)
    labels = load_labels(args.labels, "holdout", ids)
    # Baseline and text-only are fixed comparisons, never candidates for reselection.
    names = {BASELINE, "text-only", selected["name"]}
    reports = evaluate_configs(
        core, manifest, rows, audio, labels, [c for c in CONFIGS if c["name"] in names]
    )
    if before != input_fingerprints(args) or labels_hash != text.file_fingerprint(
        args.labels
    ):
        raise ValueError("inputs changed while evaluating holdout")
    report = {
        "version": VERSION,
        "split": "holdout",
        "selected": selected,
        "freeze_fingerprint": freeze["fingerprint"],
        "fingerprints": before,
        "labels_fingerprint": labels_hash,
        "configs": reports,
        "reselected": False,
    }
    text.write_json(output, report, exclusive=True)
    print(f"holdout evaluated with frozen {selected['name']}; no reselection")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("calibrate", "holdout"):
        command = commands.add_parser(name)
        command.add_argument(
            "--manifest", type=Path, help="default: <run-dir>/manifest.json"
        )
        command.add_argument("--labels", type=Path, required=True)
        command.add_argument("--run-dir", type=Path, default=text.DEFAULT_RUN)
        command.add_argument("--audio", type=Path)
    args = parser.parse_args(argv)
    if args.manifest is None:
        args.manifest = args.run_dir / "manifest.json"
    if args.audio is None:
        args.audio = args.run_dir / "audio.json"
    try:
        with text.single_writer():
            {"calibrate": calibrate, "holdout": holdout}[args.command](args)
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError, ImportError):
        print(
            "error: invalid/incomplete inputs, incompatible core, or changed freeze; no result accepted",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
