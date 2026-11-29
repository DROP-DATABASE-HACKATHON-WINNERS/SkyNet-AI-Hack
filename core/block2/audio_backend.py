"""Bounded local WAV/MP3 decoding and lazy, safetensors-only DUSHA HuBERT.

No network, ASR, diarization, experimental corpus files, or transcript logging.
``score_audio`` is a patchable model seam; it receives mono 16 kHz.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import tempfile
import threading
import wave
from functools import lru_cache
from pathlib import Path

from experiments.block2.core import route_audio

from .errors import Busy, InvalidInput, NotConfigured, UpstreamFailure

MAX_AUDIO_BYTES = 100 * 1_024 * 1_024
MAX_DURATION_SECONDS = 3_600
MIN_SAMPLE_RATE = 8_000
MAX_SAMPLE_RATE = 192_000
MAX_FRAMES = MAX_DURATION_SECONDS * MAX_SAMPLE_RATE
TARGET_RATE = 16_000
MAX_WINDOW_SECONDS = 10
MIN_WINDOW_SECONDS = 0.25
MODEL_ID = "xbgoose/hubert-large-speech-emotion-recognition-russian-dusha-finetuned"
MODEL_LABELS = ("angry", "neutral", "positive", "sad", "other")
_INFERENCE_LOCK = threading.Lock()


def _dependencies():
    try:
        import numpy as np
        import soundfile as sf
    except (ImportError, OSError):
        raise NotConfigured(
            "local numpy and soundfile/libsndfile are required"
        ) from None
    return np, sf


def block1_clock_audio(audio_bytes: bytes, source_metadata: dict) -> bytes:
    """For rich B1 MP3, use B1's pipe PCM clock, not libsndfile gapless time.

    Only the acoustic input is replaced. The caller retains original bytes for
    provenance. mixed decoding preserves physical channels; it does not mix them.
    No samples or transcript bounds are shifted, padded, cropped or repaired.
    """
    if (
        not isinstance(audio_bytes, bytes)
        or not 0 < len(audio_bytes) <= MAX_AUDIO_BYTES
    ):
        raise InvalidInput("audio must be nonempty bounded bytes")
    _, sf = _dependencies()
    try:
        with sf.SoundFile(io.BytesIO(audio_bytes)) as stream:
            if stream.format not in ("MP3", "MPEG"):
                return audio_bytes
            if stream.subtype != "MPEG_LAYER_III":
                raise InvalidInput("only MPEG layer III is supported")
    except (OSError, RuntimeError, ValueError):
        raise InvalidInput("invalid WAV/MP3 recording") from None

    from core.block1 import SAMPLE_RATE, Block1Error, _decode

    try:
        with tempfile.TemporaryDirectory(prefix="block2-clock-") as directory:
            source = Path(directory) / "original.mp3"
            source.write_bytes(audio_bytes)
            pcm, channels, duration_ms = _decode(source, "mixed")
    except Block1Error:
        raise InvalidInput("Block 1 canonical MP3 decoding failed") from None
    if (
        channels != source_metadata["source_channels"]
        or duration_ms != source_metadata["duration_ms"]
        or not pcm
        or len(pcm) % (channels * 2)
        or len(pcm) + 44 > MAX_AUDIO_BYTES
    ):
        raise InvalidInput("Block 1 metadata does not match canonical decoded audio")
    # _decode bounds both bytes and duration before returning. PCM16 WAV has a
    # fixed 44-byte header here; reject rather than truncate at B2's memory cap.
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(2)
        stream.setframerate(SAMPLE_RATE)
        stream.writeframes(pcm)
    return output.getvalue()


def _read(stream, frames: int, np):
    """Every allocation has an explicit frame bound, even for compressed files."""
    try:
        samples = stream.read(frames=frames, dtype="float32", always_2d=True)
    except (OSError, RuntimeError, ValueError):
        raise InvalidInput("audio decoding failed") from None
    if samples.shape != (frames, stream.channels) or not np.isfinite(samples).all():
        raise InvalidInput("audio is truncated, nonfinite, or has inconsistent frames")
    return samples


def _validate_recording(
    stream, rows: list[dict], layout: str, np, source_metadata: dict | None = None
) -> None:
    rate, channels, frames = stream.samplerate, stream.channels, stream.frames
    if stream.format not in ("WAV", "WAVEX", "RF64", "MP3", "MPEG"):
        raise InvalidInput("only real WAV or MP3 recordings are supported")
    if stream.format in ("MP3", "MPEG") and stream.subtype != "MPEG_LAYER_III":
        raise InvalidInput("only MPEG layer III is supported")
    if (
        not MIN_SAMPLE_RATE <= rate <= MAX_SAMPLE_RATE
        or channels not in (1, 2)
        or not 0 < frames <= MAX_FRAMES
        or frames > rate * MAX_DURATION_SECONDS
    ):
        raise InvalidInput(
            "recording sample rate, channels, frames or duration out of bounds"
        )
    if layout == "operator_customer" and channels != 2:
        raise InvalidInput(
            "operator_customer requires a physical two-channel recording"
        )
    if source_metadata is not None:
        # Block 1's sample_rate=16000 describes ASR, NOT the source file rate.
        # Its duration rounds a resampled frame count up to an integer ms.
        duration_ms = (frames * 1_000 + rate - 1) // rate
        if (
            channels != source_metadata["source_channels"]
            or abs(duration_ms - source_metadata["duration_ms"]) > 1
        ):
            raise InvalidInput("Block 1 metadata does not match the supplied recording")
    for row in rows:
        if row["end_ms"] * rate > frames * 1_000:
            raise InvalidInput("transcript interval extends beyond the recording")

    # Validate the WHOLE file before model inference or payment, but never load
    # the whole expanded recording. This also covers unknown/overlapping units.
    remaining = frames
    while remaining:
        count = min(remaining, rate)
        _read(stream, count, np)
        remaining -= count
    try:
        extra = stream.read(frames=1, dtype="float32", always_2d=True)
    except (OSError, RuntimeError, ValueError):
        raise InvalidInput("audio decoding failed") from None
    if extra.shape[0]:
        raise InvalidInput("recording frame count is inconsistent")


def _blocked(row: dict, rows: list[dict], layout: str) -> str | None:
    if row["role"] == "unknown":
        return "unknown_role"
    if layout == "mixed" and any(
        other["id"] != row["id"]
        and other["role"] != row["role"]
        and row["start_ms"] < other["end_ms"]
        and other["start_ms"] < row["end_ms"]
        for other in rows
    ):
        # Unknown overlapping speakers also make attribution unsafe.
        return "mixed_overlap"
    return None


def _safetensors_present(path: Path) -> bool:
    if (path / "model.safetensors").is_file():
        return True
    try:
        index = json.loads((path / "model.safetensors.index.json").read_bytes())
    except (OSError, ValueError):
        return False
    weights = index.get("weight_map") if isinstance(index, dict) else None
    if not isinstance(weights, dict) or not weights:
        return False
    # An index named 'safetensors' is not proof of safe shards: reject pickle
    # filenames and path traversal before transformers inspects any checkpoint.
    return all(
        isinstance(name, str)
        and name.endswith(".safetensors")
        and Path(name).name == name
        and (path / name).is_file()
        for name in weights.values()
    )


@lru_cache(maxsize=1)
def _load_model(directory: str, device: str):
    """Called only under the inference lock, at most once per configuration."""
    path = Path(directory)
    try:
        config_bytes = (path / "config.json").read_bytes()
        config = json.loads(config_bytes)
    except (OSError, ValueError):
        raise NotConfigured(
            "local HuBERT config.json is unavailable or invalid"
        ) from None
    if not isinstance(config, dict) or config.get("model_type") != "hubert":
        raise NotConfigured("BLOCK2_MODEL_DIR must contain the DUSHA HuBERT model")
    if not _safetensors_present(path):
        raise NotConfigured(
            "local safetensors weights are required; pickle weights are forbidden"
        )
    try:
        import torch
        from transformers import (
            HubertForSequenceClassification,
            Wav2Vec2FeatureExtractor,
        )
    except (ImportError, OSError):
        raise NotConfigured("local torch and transformers are required") from None
    if device == "cuda" and not torch.cuda.is_available():
        raise NotConfigured("BLOCK2_DEVICE=cuda is unavailable; no CPU fallback")
    try:
        extractor = Wav2Vec2FeatureExtractor.from_pretrained(
            directory, local_files_only=True
        )
        model, loading_info = HubertForSequenceClassification.from_pretrained(
            directory,
            local_files_only=True,
            use_safetensors=True,
            trust_remote_code=False,
            output_loading_info=True,
        )
        if any(
            loading_info.get(key)
            for key in (
                "missing_keys",
                "unexpected_keys",
                "mismatched_keys",
                "error_msgs",
            )
        ):
            raise NotConfigured("local HuBERT weights do not exactly match the model")
        labels = [
            model.config.id2label.get(i, model.config.id2label.get(str(i)))
            for i in range(len(MODEL_LABELS))
        ]
        if (
            model.config.num_labels != len(MODEL_LABELS)
            or any(not isinstance(label, str) for label in labels)
            or set(labels) != set(MODEL_LABELS)
            or extractor.sampling_rate != TARGET_RATE
        ):
            raise NotConfigured(
                "HuBERT must use the five DUSHA labels and 16 kHz features"
            )
        model.to(device).eval()
    except NotConfigured:
        raise
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
        raise UpstreamFailure("local HuBERT loading failed") from None
    version = {
        "model": MODEL_ID,
        "source": "local_safetensors",
        "device": device,
        "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
    }
    return torch, extractor, model, labels, version


def _configured_model():
    directory = os.environ.get("BLOCK2_MODEL_DIR", "")
    device = os.environ.get("BLOCK2_DEVICE", "cpu")
    if not directory or device not in ("cpu", "cuda"):
        raise NotConfigured("set local BLOCK2_MODEL_DIR and BLOCK2_DEVICE=cpu or cuda")
    path = Path(directory).expanduser()
    if str(path).startswith(("\\\\", "//")):
        raise NotConfigured("BLOCK2_MODEL_DIR must not be a network path")
    if not path.is_dir():
        raise NotConfigured("BLOCK2_MODEL_DIR must be an existing local directory")
    # Resolve a local directory, never a model repository name or URL.
    return _load_model(str(path.resolve()), device)


def score_audio(samples, rate: int = TARGET_RATE) -> dict[str, float]:
    """Return all five probabilities for one mono, already resampled window.

    Input is finite mono float32, 16 kHz, between .25 and 10 seconds. No
    truncation or padding by the feature extractor is permitted.
    """
    np, _ = _dependencies()
    if (
        rate != TARGET_RATE
        or not isinstance(samples, np.ndarray)
        or samples.ndim != 1
        or not MIN_WINDOW_SECONDS * TARGET_RATE
        <= samples.size
        <= MAX_WINDOW_SECONDS * TARGET_RATE
        or not np.isfinite(samples).all()
    ):
        raise InvalidInput("invalid acoustic model window")
    torch, extractor, model, labels, version = _configured_model()
    try:
        inputs = extractor(
            samples,
            sampling_rate=TARGET_RATE,
            return_tensors="pt",
            padding=False,
            truncation=False,
        )
        inputs = {key: value.to(version["device"]) for key, value in inputs.items()}
        with torch.inference_mode():
            probabilities = torch.softmax(model(**inputs).logits.float(), dim=-1)
        values = probabilities.detach().cpu().numpy()
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
        raise UpstreamFailure("local HuBERT inference failed") from None
    if values.shape != (1, len(labels)) or not np.isfinite(values).all():
        raise UpstreamFailure("invalid HuBERT probabilities")
    return dict(zip(labels, map(float, values[0]), strict=True))


def _distribution(value: object) -> dict[str, float]:
    if not isinstance(value, dict) or set(value) != set(MODEL_LABELS):
        raise UpstreamFailure("model must return all five DUSHA probabilities")
    if any(
        isinstance(score, bool)
        or not isinstance(score, (int, float))
        or not 0 <= score <= 1
        or not math.isfinite(score)
        for score in value.values()
    ) or not math.isclose(sum(value.values()), 1, abs_tol=1e-5):
        raise UpstreamFailure("model returned an invalid probability distribution")
    return value


def _score_interval(stream, row: dict, layout: str, np, scorer) -> dict | None:
    rate = stream.samplerate
    start = math.floor(row["start_ms"] * rate / 1_000)
    end = min(stream.frames, math.ceil(row["end_ms"] * rate / 1_000))
    count = end - start
    if count < math.ceil(MIN_WINDOW_SECONDS * rate):
        return None
    # Balanced adjacent windows cover ALL original frames, without a tiny tail
    # or repeated context. Weight distributions by source frames, not window count.
    windows = math.ceil(count / (MAX_WINDOW_SECONDS * rate))
    totals = dict.fromkeys(MODEL_LABELS, 0.0)
    for index in range(windows):
        left = start + count * index // windows
        right = start + count * (index + 1) // windows
        try:
            stream.seek(left)
        except (OSError, RuntimeError, ValueError):
            raise InvalidInput("recording is not seekable") from None
        samples = _read(stream, right - left, np)
        mono = route_audio(
            samples,
            row["role"],
            mixed=layout == "mixed",
            overlap=False,
            attributed=True,
        )
        if mono is None:
            raise UpstreamFailure("unexpected audio routing abstention")
        if rate != TARGET_RATE:
            try:
                from scipy.signal import resample_poly
            except (ImportError, OSError):
                raise NotConfigured(
                    "local scipy is required for audio resampling"
                ) from None
            divisor = math.gcd(rate, TARGET_RATE)
            mono = resample_poly(mono, TARGET_RATE // divisor, rate // divisor).astype(
                np.float32
            )
        try:
            probabilities = scorer(mono, TARGET_RATE)
        except (InvalidInput, NotConfigured, UpstreamFailure, Busy):
            raise
        except (OSError, RuntimeError, TypeError, ValueError):
            raise UpstreamFailure("acoustic model backend failed") from None
        probabilities = _distribution(probabilities)
        for label in MODEL_LABELS:
            totals[label] += probabilities[label] * (right - left)
    return {label: totals[label] / count for label in MODEL_LABELS}


def analyze_audio(
    audio_bytes: bytes,
    normalized_rows: list[dict],
    layout: str = "mixed",
    *,
    scorer=None,
    source_metadata: dict | None = None,
) -> dict:
    """Validate full media, then return id-keyed distributions or abstentions.

    Rows must come from service.normalize_transcript. The physical channels
    are always treated as a mix unless exactly two are attested as role channels.
    A nonblocking per-process lock bounds model memory and rejects contention.
    """
    if (
        not isinstance(audio_bytes, bytes)
        or not 0 < len(audio_bytes) <= MAX_AUDIO_BYTES
    ):
        raise InvalidInput("audio must be nonempty bytes within the 100 MiB limit")
    if not isinstance(layout, str) or layout not in ("mixed", "operator_customer"):
        raise InvalidInput("unsupported audio layout")
    if scorer is None:
        scorer = score_audio
    np, sf = _dependencies()
    try:
        stream = sf.SoundFile(io.BytesIO(audio_bytes))
    except (OSError, RuntimeError, ValueError):
        raise InvalidInput("invalid WAV/MP3 recording") from None
    with stream:
        _validate_recording(stream, normalized_rows, layout, np, source_metadata)
        if not _INFERENCE_LOCK.acquire(blocking=False):
            raise Busy("local acoustic inference is busy")
        try:
            segments, version = {}, None
            for row in normalized_rows:
                reason = _blocked(row, normalized_rows, layout)
                scores = None
                if reason is None:
                    scores = _score_interval(stream, row, layout, np, scorer)
                    if scores is None:
                        reason = "audio_too_short"
                    else:
                        current_version = (
                            dict(_configured_model()[4])
                            if scorer is score_audio
                            else {"source": "injected", "model": None}
                        )
                        if version is not None and version != current_version:
                            raise UpstreamFailure(
                                "acoustic model version changed during analysis"
                            )
                        version = current_version
                segments[row["id"]] = {"scores": scores, "reason": reason}
            return {"segments": segments, "model_versions": {"audio": version}}
        finally:
            _INFERENCE_LOCK.release()
