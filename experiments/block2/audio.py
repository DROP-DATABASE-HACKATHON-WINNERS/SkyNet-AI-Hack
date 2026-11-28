"""Offline Block 2 prototype, Python 3.11; no ASR, training or online GLM.

    python -m experiments.block2.audio prepare
    python -m experiments.block2.audio infer

Requires local numpy, pyarrow, soundfile; infer also scipy, torch, transformers.
Defaults: data/block2/resd/data/*.parquet, data/block2/hubert, data/block2/run/.
Parquet columns: name, emotion, text (or transcription), speech {bytes, path},
and path (original source filename). Legacy audio payloads remain supported.
Integer emotions require Hugging Face ClassLabel metadata. Source train/test
are taken from parquet filenames, never re-randomized. RESD strata are exactly
anger, disgust, enthusiasm, fear, happiness, neutral, sadness (no merging).
HuBERT has a SEPARATE five-class output: angry, neutral, positive, sad, other.
Group by the original source parent, falling back to the name's
conversation prefix only when the source path is absent. Audio/text duplicates
do NOT union conversations: exclude them, and repeated names, during selection.
Empty/non-word transcripts are skipped before decoding.

Prepare reserves whole test groups before selecting 30 holdout clips, leaving
enough train groups for 60 calibration clips, with round-robin emotion quotas.
Within a stratum, order is SHA256('block2-v1:' + name). The annotation sheet has
an independent deterministic blind order (not the revealing label cycle).
Existing run directories
are refused, preserving selection/order and all human labels. Failed preparation
has no manifest and must not be consumed. No real-data quality claims are made.

Exchange contract: run/manifest.json is an ordered array of {id, split, text,
wav}; split is calibration|holdout and wav is relative to run. Only opaque IDs
appear in audio filenames and annotations.csv (blank human_score/text_score,
basis/quote/notes). Never give annotators selection.json: it is private provenance
including source labels/paths and checksums. Blinding removes source metadata,
not PII spoken in the recording or transcript. It does not establish isolation
accuracy or role attribution. Transcripts are provided by the dataset, not ASR.

Infer validates the immutable manifest/clips, waits for an idle CUDA GPU using
nvidia-smi every 600 seconds BEFORE allocating it, then runs one local model and
one clip at a time. Polling is advisory, not an exclusive cluster reservation;
no process is killed. Audio is mono, scipy-resampled to 16 kHz. Full softmax
probabilities are published ONLY after all 90 clips succeed, in audio.json:
{id: {label: float}}. Existing outputs/annotations are never overwritten.
WDDM display memory is not a compute reservation: zero GPU utilization and no
compute PIDs allow allocation even with display memory/N/A memory counters.
Unknown utilization or process telemetry fails closed instead of waiting forever.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import subprocess
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SOURCE_LABELS = (
    "anger",
    "disgust",
    "enthusiasm",
    "fear",
    "happiness",
    "neutral",
    "sadness",
)
MODEL_LABELS = ("angry", "neutral", "positive", "sad", "other")
SIZES = {"calibration": 60, "holdout": 30}
VERSION = "block2-v1"


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _order(name: str) -> str:
    return _digest(f"{VERSION}:{name}".encode())


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")


def _publish(path: Path, data: bytes) -> None:
    """Atomic no-clobber publication; cleanup on failure, including a race."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)  # Unlike replace(), refuses any existing destination.
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _normalized(text: str) -> str:
    return re.sub(
        r"[\W_]+", " ", unicodedata.normalize("NFKC", text).casefold()
    ).strip()


def _conversation(name: str) -> str:
    stem = PurePosixPath(name.replace("\\", "/")).stem
    prefix = re.split(r"[_-]", stem, maxsplit=1)[0]
    if not prefix:
        raise ValueError("empty source conversation prefix")
    return prefix


def _source_parent(row: dict) -> str:
    path = row.get("path")
    if isinstance(path, str) and path.strip():
        parent = str(PurePosixPath(path.replace("\\", "/")).parent)
        if parent != ".":
            return parent
    return ""


def _speech(row: dict):
    return row.get("speech") or row.get("audio")


def _quotas(size: int) -> Counter:
    return Counter(SOURCE_LABELS[i % len(SOURCE_LABELS)] for i in range(size))


@dataclass(frozen=True)
class Clip:
    name: str
    source_split: str
    label: str
    text: str
    parquet: str
    row: int
    audio_hash: str
    source_parent: str = ""


def _rows(source: Path):
    import pyarrow.parquet as pq

    files = sorted(source.glob("*.parquet"))
    if not files:
        raise ValueError("no source parquet files")
    for path in files:
        match = re.match(r"^(train|test)(?:[-_.]|$)", path.stem)
        if match is None:
            raise ValueError(f"cannot determine train/test source split: {path.name}")
        parquet = pq.ParquetFile(path)
        metadata = parquet.schema_arrow.metadata or {}
        features = json.loads(metadata.get(b"huggingface", b"{}"))
        names = (
            features.get("info", {}).get("features", {}).get("emotion", {}).get("names")
        )
        index = 0
        for batch in parquet.iter_batches(batch_size=32):
            for row in batch.to_pylist():
                yield path, index, match[1], names, row
                index += 1


def _source_label(value: object, names: list | None) -> str:
    if isinstance(value, bool):
        raise TypeError("bool is not an emotion")
    if isinstance(value, int):
        if not names or not 0 <= value < len(names):
            raise ValueError("integer emotion requires ClassLabel names")
        value = names[value]
    if not isinstance(value, str) or value not in SOURCE_LABELS:
        raise ValueError("expected one of the seven RESD emotion names")
    return value


def _model_labels(config) -> list[str]:
    """Preserve logit index order, independently of RESD sampling strata."""
    if config.num_labels != len(MODEL_LABELS):
        raise ValueError("HuBERT must have exactly five output classes")
    labels = [
        config.id2label.get(i, config.id2label.get(str(i)))
        for i in range(len(MODEL_LABELS))
    ]
    if any(not isinstance(label, str) for label in labels) or set(labels) != set(
        MODEL_LABELS
    ):
        raise ValueError(
            "HuBERT id2label must contain angry, neutral, positive, sad, other exactly once"
        )
    return labels


def _decode(audio: dict, source: Path):
    import numpy as np
    import soundfile as sf

    if not isinstance(audio, dict):
        raise TypeError("audio must have embedded bytes or a local relative path")
    if audio.get("bytes"):
        target = io.BytesIO(audio["bytes"])
    elif isinstance(audio.get("path"), str):
        target = (source / audio["path"]).resolve()
        if not target.is_relative_to(source.resolve()) or not target.is_file():
            raise ValueError("audio path must be a file inside the source directory")
    else:
        raise ValueError("missing audio")
    samples, rate = sf.read(target, dtype="float32", always_2d=True)
    if samples.size == 0 or rate <= 0 or not np.isfinite(samples).all():
        raise ValueError("empty or nonfinite source audio")
    return samples, rate


def _scan(source: Path) -> list[Clip]:
    clips = []
    for path, index, split, names, row in _rows(source):
        name = row.get("name")
        text = row.get("text") or row.get("transcription")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("each source clip needs a name")
        if not isinstance(text, str) or not any(char.isalpha() for char in text):
            continue
        samples, rate = _decode(_speech(row), source)
        fingerprint = _digest(
            f"{rate}:{samples.shape}:".encode() + samples.astype("<f4").tobytes()
        )
        clips.append(
            Clip(
                name,
                split,
                _source_label(row.get("emotion"), names),
                text,
                path.name,
                index,
                fingerprint,
                _source_parent(row),
            )
        )
    return sorted(clips, key=lambda clip: (_order(clip.name), clip.parquet, clip.row))


def _groups(clips: list[Clip]) -> dict[int, list[Clip]]:
    """Keep source conversations disjoint; common text must not join the corpus."""
    grouped = defaultdict(list)
    for clip in clips:
        parent = str(PurePosixPath(clip.name.replace("\\", "/")).parent)
        if clip.source_parent:
            key = ("source", clip.source_parent)
        elif parent not in (".", "data", "audio", "wavs", "clips"):
            key = ("folder", parent)
        else:
            key = ("conversation", _conversation(clip.name))
        grouped[key].append(clip)
    return {i: grouped[key] for i, key in enumerate(sorted(grouped))}


def _reserve(groups: dict[int, list[Clip]]) -> set[int]:
    """Deterministic bounded search: test coverage AND retained train quotas."""
    train, test = {}, {}
    for group, clips in groups.items():
        train[group] = Counter(c.label for c in clips if c.source_split == "train")
        test[group] = Counter(c.label for c in clips if c.source_split == "test")
    available = sum(train.values(), Counter())
    required_train, required_test = _quotas(60), _quotas(30)
    if any(available[label] < required_train[label] for label in SOURCE_LABELS):
        raise ValueError("insufficient deduplicated source train strata")
    visited = set()

    def search(reserved, remaining, covered):
        state = frozenset(reserved)
        if state in visited:
            return None
        visited.add(state)
        if len(visited) > 100_000:
            raise ValueError(
                "group reservation search exhausted; no selection published"
            )
        needs = {
            label: required_test[label] - covered[label]
            for label in SOURCE_LABELS
            if covered[label] < required_test[label]
        }
        if not needs:
            try:
                _pick(groups, reserved)
            except ValueError:
                # Raw counts can overestimate capacity after selected-item dedup.
                # Try additional eligible test groups, not a corpus-wide union.
                needs = dict(required_test)
            else:
                return set(reserved)
        options = [
            group
            for group in groups
            if group not in reserved
            and any(test[group][label] for label in needs)
            and all(
                remaining[label] - train[group][label] >= required_train[label]
                for label in SOURCE_LABELS
            )
        ]
        for label, need in needs.items():
            if sum(test[group][label] for group in options) < need:
                return None
        label = min(
            needs, key=lambda label: (sum(test[g][label] > 0 for g in options), label)
        )
        candidates = sorted(
            (g for g in options if test[g][label]),
            key=lambda g: (
                sum(train[g].values()),
                -sum(min(needs[k], test[g][k]) for k in needs),
                g,
            ),
        )
        for group in candidates:
            result = search(
                reserved | {group}, remaining - train[group], covered + test[group]
            )
            if result is not None:
                return result
        return None

    result = search(set(), available, Counter())
    if result is None:
        raise ValueError("no leakage-free 60/30 stratified group allocation")
    return result


def _select(clips: list[Clip]) -> list[tuple[str, Clip]]:
    clips = sorted(
        clips,
        key=lambda clip: (
            _order(clip.name),
            clip.source_parent,
            clip.parquet,
            clip.row,
        ),
    )
    groups = _groups(clips)
    reserved = _reserve(groups)
    return _pick(groups, reserved)


def _pick(groups: dict[int, list[Clip]], reserved: set[int]) -> list[tuple[str, Clip]]:
    selected = {}
    used = set()
    # Reserve the blinded test sample first, then exclude its duplicates in train.
    for split in ("holdout", "calibration"):
        size = SIZES[split]
        source_split = "train" if split == "calibration" else "test"
        pools = defaultdict(list)
        for group, members in groups.items():
            if (group in reserved) != (split == "holdout"):
                continue
            for clip in members:
                if clip.source_split == source_split:
                    pools[clip.label].append(clip)
        for pool in pools.values():
            pool.sort(
                key=lambda clip: (
                    _order(clip.name),
                    clip.source_parent,
                    clip.parquet,
                    clip.row,
                )
            )
        chosen = []
        offsets = Counter()
        for i in range(size):
            label = SOURCE_LABELS[i % len(SOURCE_LABELS)]
            while offsets[label] < len(pools[label]):
                clip = pools[label][offsets[label]]
                offsets[label] += 1
                keys = {
                    ("name", clip.name),
                    ("audio", clip.audio_hash),
                    ("text", _normalized(clip.text)),
                }
                if not used.intersection(keys):
                    used.update(keys)
                    chosen.append((split, clip))
                    break
            else:
                raise ValueError("incomplete deduplicated source emotion stratum")
        selected[split] = chosen
    return [item for split in SIZES for item in selected[split]]


def prepare(source: Path, run: Path) -> None:
    import soundfile as sf

    if run.exists():
        raise FileExistsError(
            "run already exists; selection and annotations are immutable"
        )
    selected = _select(_scan(source))
    run.mkdir(parents=True, exist_ok=False)
    (run / "clips").mkdir()
    manifest, provenance = [], []
    wanted = {(clip.parquet, clip.row): clip for _, clip in selected}
    clip_files = {}
    for path, index, split, names, row in _rows(source):
        clip = wanted.get((path.name, index))
        if clip is None:
            continue
        samples, rate = _decode(_speech(row), source)
        fingerprint = _digest(
            f"{rate}:{samples.shape}:".encode() + samples.astype("<f4").tobytes()
        )
        if (
            fingerprint != clip.audio_hash
            or row.get("name") != clip.name
            or (row.get("text") or row.get("transcription")) != clip.text
            or split != clip.source_split
            or _source_label(row.get("emotion"), names) != clip.label
            or _source_parent(row) != clip.source_parent
        ):
            raise ValueError("source changed during preparation")
        clip_id = "clip-" + _order(clip.name)[:24]
        wav = f"clips/{clip_id}.wav"
        with (run / wav).open("xb") as stream:
            sf.write(stream, samples, rate, subtype="FLOAT", format="WAV")
        clip_files[(path.name, index)] = (
            clip_id,
            wav,
            _digest((run / wav).read_bytes()),
        )
    for split, clip in selected:
        clip_id, wav, checksum = clip_files[(clip.parquet, clip.row)]
        manifest.append({"id": clip_id, "split": split, "text": clip.text, "wav": wav})
        provenance.append(
            {
                "id": clip_id,
                "source_split": clip.source_split,
                "emotion": clip.label,
                "name": clip.name,
                "parquet": clip.parquet,
                "row": clip.row,
                "audio_hash": clip.audio_hash,
                "source_parent": clip.source_parent,
                "wav_sha256": checksum,
            }
        )
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(
        ["id", "text", "human_score", "text_score", "basis", "quote", "notes"]
    )
    blind_order = sorted(
        manifest, key=lambda entry: _digest(("blind:" + entry["id"]).encode())
    )
    writer.writerows(
        [entry["id"], entry["text"], "", "", "", "", ""] for entry in blind_order
    )
    _publish(run / "annotations.csv", stream.getvalue().encode("utf-8"))
    manifest_bytes = _json_bytes(manifest)
    _publish(
        run / "selection.json",
        _json_bytes(
            {
                "version": VERSION,
                "manifest_sha256": _digest(manifest_bytes),
                "items": provenance,
            }
        ),
    )
    _publish(
        run / "manifest.json", manifest_bytes
    )  # Completion marker, published last.


def _manifest(run: Path) -> list[dict]:
    raw = (run / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    selection = json.loads((run / "selection.json").read_bytes())
    if selection.get("version") != VERSION or selection.get(
        "manifest_sha256"
    ) != _digest(raw):
        raise ValueError("manifest changed or unsupported selection version")
    if not isinstance(manifest, list) or len(manifest) != 90:
        raise ValueError("expected complete 90-clip manifest")
    items = selection.get("items", [])
    if len(items) != len(manifest):
        raise ValueError("incomplete provenance")
    counts, seen = Counter(), set()
    strata = defaultdict(Counter)
    for entry, item in zip(manifest, items, strict=True):
        clip_id = entry.get("id", "")
        if (
            not isinstance(clip_id, str)
            or not re.fullmatch(r"clip-[0-9a-f]{24}", clip_id)
            or clip_id in seen
        ):
            raise ValueError("invalid/duplicate opaque clip id")
        seen.add(clip_id)
        if (
            set(entry) != {"id", "split", "text", "wav"}
            or entry["split"] not in SIZES
            or not isinstance(entry["text"], str)
            or not entry["text"].strip()
        ):
            raise ValueError("invalid manifest exchange entry")
        if entry["wav"] != f"clips/{clip_id}.wav" or item.get("id") != clip_id:
            raise ValueError("invalid clip path/order")
        origin = "train" if entry["split"] == "calibration" else "test"
        if item.get("source_split") != origin:
            raise ValueError("source split does not match manifest split")
        strata[entry["split"]][_source_label(item.get("emotion"), None)] += 1
        path = run / entry["wav"]
        if not path.resolve().is_relative_to(run.resolve()) or _digest(
            path.read_bytes()
        ) != item.get("wav_sha256"):
            raise ValueError("clip missing, changed or outside run")
        counts[entry["split"]] += 1
    if counts != Counter(SIZES):
        raise ValueError("expected exactly 60 calibration and 30 holdout clips")
    if any(strata[split] != _quotas(size) for split, size in SIZES.items()):
        raise ValueError("source emotion strata changed or are incomplete")
    return manifest


def _wait_for_gpu(gpu: int | str) -> None:
    """Fail closed on unavailable telemetry, poll busy GPUs without killing jobs."""
    while True:

        def query(fields, kind="gpu"):
            result = subprocess.run(
                [
                    "nvidia-smi",
                    f"--id={gpu}",
                    f"--query-{kind}={fields}",
                    "--format=csv,noheader,nounits",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            return result.stdout.strip()

        values = query("memory.used,utilization.gpu,driver_model.current").split(",")
        if len(values) != 3:
            raise ValueError("invalid GPU telemetry")
        memory_raw, utilization_raw, driver = (value.strip() for value in values)
        unavailable = {"N/A", "[N/A]", "[Not Supported]", "Not Supported"}
        memory = None if memory_raw in unavailable else int(memory_raw)
        if utilization_raw in unavailable:
            raise ValueError(
                "GPU utilization unavailable; cannot safely determine idle state"
            )
        utilization = int(utilization_raw)
        processes = query("pid", "compute-apps")
        if processes.casefold() in (
            "no running processes found",
            "no running compute processes found",
        ):
            processes = ""
        if (
            (memory is not None and memory < 0)
            or not 0 <= utilization <= 100
            or any(
                not pid.strip().isdigit() or int(pid.strip()) <= 0
                for pid in processes.splitlines()
            )
        ):
            raise ValueError("unsupported GPU telemetry; refusing allocation")
        wddm = driver.upper() == "WDDM"
        if memory is None and not wddm:
            raise ValueError("GPU memory unavailable outside WDDM; refusing allocation")
        # Never query used_gpu_memory per PID: WDDM reports N/A for that field.
        # Desktop/display memory can remain allocated on a completely idle GPU.
        if (
            utilization == 0
            and not processes
            and (wddm or memory is not None and memory < 256)
        ):
            return
        print(
            "CUDA GPU busy; waiting 600 seconds (no process will be killed).",
            flush=True,
        )
        time.sleep(600)


def infer(model_dir: Path, run: Path, gpu: int = 0) -> None:
    import numpy as np
    import soundfile as sf
    import torch
    from scipy.signal import resample_poly
    from transformers import AutoFeatureExtractor, AutoModelForAudioClassification

    if (run / "audio.json").exists():
        raise FileExistsError("audio.json already exists; refusing overwrite")
    manifest = _manifest(run)
    if not model_dir.is_dir() or gpu < 0:
        raise ValueError("local model directory and nonnegative GPU index required")
    extractor = AutoFeatureExtractor.from_pretrained(
        str(model_dir.resolve()), local_files_only=True
    )
    model = AutoModelForAudioClassification.from_pretrained(
        str(model_dir.resolve()), local_files_only=True
    )
    labels = _model_labels(model.config)
    # CUDA indexes are logical; nvidia-smi uses physical indexes/UUIDs.
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    monitored = str(gpu)
    if visible is not None:
        devices = [device.strip() for device in visible.split(",")]
        if gpu >= len(devices) or not devices[gpu] or devices[gpu] == "-1":
            raise ValueError("requested GPU is not CUDA-visible")
        monitored = devices[gpu]
    _wait_for_gpu(monitored)
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA required; CPU fallback is forbidden")
    torch.cuda.set_device(gpu)
    device = torch.device(f"cuda:{gpu}")
    model.to(device).eval()
    output = {}
    with torch.inference_mode():
        for entry in manifest:
            samples, rate = sf.read(run / entry["wav"], dtype="float32", always_2d=True)
            samples = samples.mean(axis=1)
            if rate != 16_000:
                divisor = math.gcd(rate, 16_000)
                samples = resample_poly(
                    samples, 16_000 // divisor, rate // divisor
                ).astype(np.float32)
            if not samples.size or not np.isfinite(samples).all():
                raise ValueError("empty/nonfinite inference audio")
            inputs = extractor(samples, sampling_rate=16_000, return_tensors="pt")
            inputs = {key: value.to(device) for key, value in inputs.items()}
            probabilities = torch.softmax(model(**inputs).logits.float(), dim=-1)
            values = probabilities.detach().cpu().numpy()
            if values.shape != (1, len(labels)) or not np.isfinite(values).all():
                raise ValueError("invalid model probabilities")
            output[entry["id"]] = dict(zip(labels, map(float, values[0]), strict=True))
    if len(output) != 90:
        raise ValueError("incomplete inference; output not published")
    if _manifest(run) != manifest:
        raise ValueError("manifest changed during inference; output not published")
    _publish(run / "audio.json", _json_bytes(output))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("prepare", "infer"))
    parser.add_argument("--source", type=Path, default=Path("data/block2/resd/data"))
    parser.add_argument("--model", type=Path, default=Path("data/block2/hubert"))
    parser.add_argument("--run", type=Path, default=Path("data/block2/run"))
    parser.add_argument("--gpu", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.source, args.run)
        else:
            infer(args.model, args.run, args.gpu)
    except (
        ImportError,
        OSError,
        TypeError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        parser.exit(
            1,
            f"{args.command} failed ({type(error).__name__}); no complete new result published.\n",
        )
    print(f"{args.command} complete: {args.run}")


if __name__ == "__main__":
    main()
