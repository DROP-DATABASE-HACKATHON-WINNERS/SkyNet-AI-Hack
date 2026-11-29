"""Offline, word-level A/B probe (public SPEC v1.1).

A uses the supplied track roles. B sees only the sample-aligned mean mix,
its own ASR words and exclusive diarization. Model directories are trusted local
large-v3-turbo (CTranslate2) and pyannote Community-1 snapshots, respectively.
No model download, CPU fallback, or inferred complementary role is allowed.
"""

from __future__ import annotations

import argparse
import gc
import importlib.metadata
import json
import math
import os
import re
import struct
import sys
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from itertools import pairwise
from numbers import Real
from pathlib import Path
from typing import Any, Literal, TypedDict
from unittest.mock import patch

Role = Literal["operator", "customer", "unknown"]
Turn = tuple[float, float, str]
ROLE_LABEL_VERSION = "ru-cluster-conservative-v2"
ROLE_RUN_PAUSE_MS = 1000.0


class Word(TypedDict):
    text: str
    start_ms: float
    end_ms: float


class LabeledWord(Word):
    role: Role


class SpeakerWord(LabeledWord):
    speaker: str


class ProbeError(ValueError):
    """A bounded, non-sensitive error suitable for CLI reporting."""


@dataclass(frozen=True)
class _Audio:
    pcm: bytes
    rate: int

    @property
    def frames(self) -> int:
        return len(self.pcm) // 2

    @property
    def duration_ms(self) -> float:
        return self.frames * 1000.0 / self.rate


def mix_pcm16(left: bytes, right: bytes) -> bytes:
    """Mix aligned little-endian signed PCM16 with a floor (not truncating) mean."""
    if not left or len(left) != len(right) or len(left) % 2:
        raise ValueError("PCM inputs must have equal, nonempty, even byte lengths")
    mixed = bytearray(len(left))
    for offset in range(0, len(left), 2):
        a = struct.unpack_from("<h", left, offset)[0]
        b = struct.unpack_from("<h", right, offset)[0]
        struct.pack_into("<h", mixed, offset, (a + b) // 2)
    return bytes(mixed)


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ProbeError("timestamps must be finite numbers")
    result = float(value)
    if not math.isfinite(result):
        raise ProbeError("timestamps must be finite numbers")
    return result


def _validated_turns(turns: list[Turn]) -> list[Turn]:
    checked: list[Turn] = []
    for start_ms, end_ms, speaker in turns:
        start, end = _number(start_ms), _number(end_ms)
        if start < 0 or end <= start or not isinstance(speaker, str) or not speaker:
            raise ProbeError("invalid exclusive diarization turn")
        checked.append((start, end, speaker))
    checked.sort(key=lambda turn: turn[0])
    previous_end = 0.0
    for start, end, _ in checked:
        if start < previous_end:
            raise ProbeError("diarization turns must be exclusive and disjoint")
        previous_end = end
    return checked


def speaker_for_word(start_ms: float, end_ms: float, turns: list[Turn]) -> str:
    """Sum positive overlap per anonymous speaker; ties/absence remain unknown."""
    start, end = _number(start_ms), _number(end_ms)
    if end < start:
        raise ValueError("word interval must not be reversed")
    if end == start:
        return "unknown"
    totals: dict[str, float] = {}
    for turn_start, turn_end, speaker in _validated_turns(turns):
        overlap = min(end, turn_end) - max(start, turn_start)
        if overlap > 0:
            totals[speaker] = totals.get(speaker, 0.0) + overlap
    if not totals:
        return "unknown"
    maximum = max(totals.values())
    winners = [
        speaker
        for speaker, overlap in totals.items()
        if math.isclose(overlap, maximum, rel_tol=1e-12, abs_tol=1e-9)
    ]
    return winners[0] if len(winners) == 1 else "unknown"


def _read_wav(path: Path) -> _Audio:
    """Check the complete RIFF payload, not just the header's claimed frames."""
    blob = path.read_bytes()
    if len(blob) < 12 or blob[:4] != b"RIFF" or blob[8:12] != b"WAVE":
        raise ProbeError("input must be a RIFF WAVE file")
    if struct.unpack_from("<I", blob, 4)[0] + 8 != len(blob):
        raise ProbeError("WAV RIFF size does not match its payload")
    offset = 12
    fmt: bytes | None = None
    pcm: bytes | None = None
    while offset < len(blob):
        if offset + 8 > len(blob):
            raise ProbeError("truncated WAV chunk header")
        name, size = struct.unpack_from("<4sI", blob, offset)
        offset += 8
        end = offset + size
        if end + size % 2 > len(blob):
            raise ProbeError("truncated WAV chunk payload")
        chunk = blob[offset:end]
        if name == b"fmt ":
            if fmt is not None:
                raise ProbeError("duplicate WAV format chunk")
            fmt = chunk
        elif name == b"data":
            if pcm is not None:
                raise ProbeError("duplicate WAV data chunk")
            pcm = chunk
        offset = end + size % 2
    if fmt is None or len(fmt) < 16 or not pcm or len(pcm) % 2:
        raise ProbeError("WAV must contain a format and nonempty whole PCM16 frames")
    if len(fmt) != 16 and (
        len(fmt) < 18 or 18 + struct.unpack_from("<H", fmt, 16)[0] > len(fmt)
    ):
        raise ProbeError("truncated WAV format extension")
    tag, channels, rate, byte_rate, block, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag == 0xFFFE:
        # WAVE_FORMAT_EXTENSIBLE with exactly the PCM subtype and 16 valid bits.
        if (
            len(fmt) < 40
            or struct.unpack_from("<H", fmt, 16)[0] < 22
            or struct.unpack_from("<H", fmt, 18)[0] != 16
            or fmt[24:40] != bytes.fromhex("0100000000001000800000aa00389b71")
        ):
            raise ProbeError("unsupported extensible WAV format")
        tag = 1
    if (
        tag != 1
        or channels != 1
        or bits != 16
        or rate <= 0
        or block != 2
        or byte_rate != rate * 2
    ):
        raise ProbeError("WAV must be uncompressed mono PCM16 at a valid sample rate")
    return _Audio(pcm, rate)


def _write_wav(path: Path, audio: _Audio) -> None:
    import wave

    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(audio.rate)
        wav.writeframes(audio.pcm)


def _deny_network(*args: Any, **kwargs: Any) -> Any:
    raise ProbeError("network access is disabled; complete local models are required")


@contextmanager
def _offline() -> Iterator[None]:
    """Offline flags plus a Python socket guard, including already-imported hubs."""
    flags = {
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
        "PYANNOTE_METRICS_ENABLED": "0",
    }
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, flags))
        for target in (
            "socket.create_connection",
            "socket.getaddrinfo",
            "socket.socket.connect",
            "socket.socket.connect_ex",
        ):
            stack.enter_context(patch(target, _deny_network))
        yield


def _release_models() -> None:
    gc.collect()
    # faster-whisper itself need not import torch. Clear a loaded CUDA allocator
    # only after references to the consumed models/generators have been released.
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_available():
        torch.cuda.empty_cache()


def asr_tracks(paths: list[Path], model_dir: Path) -> list[list[Word]]:
    """Consume local Russian large-v3-turbo word generators on CUDA, then release."""
    with _offline():
        from faster_whisper import WhisperModel

        model = WhisperModel(
            str(Path(model_dir).resolve(strict=True)),
            device="cuda",
            compute_type="int8_float16",
            local_files_only=True,
        )
        segments = None
        segment = None
        word = None
        try:
            tracks: list[list[Word]] = []
            for path in paths:
                segments, _ = model.transcribe(
                    str(path),
                    language="ru",
                    beam_size=5,
                    temperature=0.0,
                    word_timestamps=True,
                    vad_filter=False,
                    condition_on_previous_text=False,
                )
                words: list[Word] = []
                for segment in segments:
                    if segment.words is None:
                        if segment.text.strip():
                            raise ProbeError(
                                "ASR returned text without word timestamps"
                            )
                        continue
                    if not segment.words and segment.text.strip():
                        raise ProbeError("ASR returned text without words")
                    for word in segment.words:
                        words.append(
                            {
                                "text": word.word,
                                "start_ms": word.start * 1000.0,
                                "end_ms": word.end * 1000.0,
                            }
                        )
                tracks.append(words)
            return tracks
        finally:
            word = segment = segments = None
            del model
            _release_models()


def _asr_timestamp_ms(value: object) -> float | None:
    """Normalize finite Real seconds (including numpy scalars) to JSON floats."""
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        milliseconds = float(value) * 1000.0
    except OverflowError:
        return None
    return milliseconds if math.isfinite(milliseconds) else None


def asr_sentences(paths: list[Path], model_dir: Path) -> list[list[dict[str, Any]]]:
    """Production ASR: retain original segment text even without word timing.

    No timestamp repair or forced alignment. Called in a deadline-limited worker;
    the old asr_tracks hook intentionally retains the probe's stricter contract.
    """
    with _offline():
        import numpy as np
        from faster_whisper import WhisperModel

        model = WhisperModel(
            str(model_dir.resolve(strict=True)),
            device="cuda",
            compute_type="int8_float16",
            local_files_only=True,
        )
        segments = segment = word = None
        count = characters = 0
        try:
            tracks = []
            for path in paths:
                audio = _read_wav(path)
                samples = np.frombuffer(audio.pcm, dtype="<i2").astype(np.float32) / 32768
                segments, _ = model.transcribe(
                    samples, language="ru", beam_size=5, temperature=0.0,
                    word_timestamps=True, vad_filter=False,
                    condition_on_previous_text=False,
                )
                sentences = []
                for segment in segments:
                    characters += len(segment.text)
                    count += 1
                    words = []
                    for word in segment.words or []:
                        count += 1
                        characters += len(word.word)
                        if count > 100_000 or characters > 4_000_000:
                            raise ProbeError("ASR output exceeds safety limit")
                        times = [_asr_timestamp_ms(value) for value in (word.start, word.end)]
                        words.append({"text": word.word, "start_ms": times[0],
                                      "end_ms": times[1]})
                    if count > 100_000 or characters > 4_000_000:
                        raise ProbeError("ASR output exceeds safety limit")
                    if segment.text.strip():
                        sentences.append({"text": segment.text, "words": words})
                tracks.append(sentences)
            return tracks
        finally:
            word = segment = segments = None
            del model
            _release_models()


def diarize_mix(path: Path, model_dir: Path) -> list[Turn]:
    """Run only pyannote.audio 4 Community-1, exclusive two-speaker CUDA output."""
    with _offline():
        if importlib.metadata.version("pyannote.audio").split(".")[0] != "4":
            raise ProbeError("pyannote.audio major version 4 is required")
        import torch
        from pyannote.audio import Pipeline

        if not torch.cuda.is_available():
            raise ProbeError("CUDA is required for diarization")
        local_dir = Path(model_dir).resolve(strict=True)
        if not local_dir.is_dir():
            raise ProbeError("Community-1 must be a complete local model directory")
        audio = _read_wav(Path(path))
        # Supply the true sample clock explicitly; no hard-coded 16 kHz header
        # and no torchcodec/FFmpeg dependency for pyannote's input decoding.
        # Bounded contiguous buffers, not one Python float object per sample.
        waveform = (
            torch.frombuffer(bytearray(audio.pcm), dtype=torch.int16)
            .to(dtype=torch.float32)
            .div_(32768.0)
            .unsqueeze(0)
        )
        pipeline = None
        result = None
        try:
            # Community-1's documented offline API resolves the complete clone
            # itself. Do not rewrite or relocate its internal configuration.
            pipeline = Pipeline.from_pretrained(str(local_dir))
            pipeline.to(torch.device("cuda"))
            result = pipeline(
                {"waveform": waveform, "sample_rate": audio.rate}, num_speakers=2
            )
            turns: list[Turn] = [
                (turn.start * 1000.0, turn.end * 1000.0, str(speaker))
                for turn, _, speaker in result.exclusive_speaker_diarization.itertracks(
                    yield_label=True
                )
            ]
            return _validated_turns(turns)
        finally:
            result = pipeline = waveform = None
            _release_models()


def _bounded_words(words: list[Word], duration_ms: float) -> list[Word]:
    bounded: list[Word] = []
    for word in words:
        text = word["text"]
        start, end = _number(word["start_ms"]), _number(word["end_ms"])
        if not isinstance(text, str) or not text.strip() or end <= start:
            raise ProbeError("ASR returned an invalid word")
        start, end = max(0.0, start), min(duration_ms, end)
        if end <= start:
            raise ProbeError("ASR word lies outside the recording")
        bounded.append({"text": text, "start_ms": start, "end_ms": end})
    bounded.sort(key=lambda word: word["start_ms"])
    return bounded


_CUES: dict[str, tuple[str, ...]] = {
    "operator": (
        r"\b(?:компания|служба поддержки|техническая поддержка)\b",
        r"\b(?:меня зовут|чем (?:я )?могу (?:вам )?помочь)\b",
        r"\b(?:назовите|подскажите|уточните)\b.{0,50}\b(?:адрес|номер|имя)\b",
        r"\b(?:проверю|проверим|проверяю|оформлю|оформим|подключим)\b",
    ),
    "customer": (
        r"\b(?:у меня|у нас)\b.{0,50}\b(?:не работает|пропал|проблема|интернет)\b",
        r"\b(?:хочу|хотел|хотела|хотели)\b.{0,35}\b(?:подключить|узнать|сменить)\b",
        r"\b(?:сколько стоит|какая (?:цена|стоимость)|какие (?:у вас )?тарифы)\b",
        r"\b(?:мой адрес|проживаю|живу по адресу|мой лицевой счет)\b",
    ),
}


def _speech_runs(
    words: list[SpeakerWord], turns: list[Turn]
) -> list[tuple[str, list[list[str]]]]:
    """Split at speaker changes or pauses >=1000 ms; never splice turn text.

    An intervening diarized speaker splits a run even without recognized words.
    Separate diarization turns within one run remain separate phrase fragments,
    so short same-speaker fragments cannot manufacture multiword role cues.
    """
    runs: list[tuple[str, list[list[str]]]] = []
    previous: SpeakerWord | None = None
    previous_turn: int | None = None
    run_end = 0.0
    # The public probe/production mixed path supplies exclusive turns. Avoid
    # scanning a full 30-minute annotation for every word. Keep the historical
    # general-case semantics for callers supplying nonexclusive annotations.
    ordered = sorted(enumerate(turns), key=lambda item: item[1][0])
    exclusive = all(a[1][1] <= b[1][0] for a, b in pairwise(ordered))
    starts = [turn[0] for _, turn in ordered]
    ends = [turn[1] for _, turn in ordered]
    for word in words:
        speaker = word["speaker"]
        candidates = (
            ordered[bisect_left(ends, word["end_ms"]):bisect_right(starts, word["start_ms"])]
            if exclusive else list(enumerate(turns))
        )
        containing_turns = [
            index
            for index, (start, end, label) in candidates
            if label == speaker and start <= word["start_ms"] and word["end_ms"] <= end
        ]
        turn_index = containing_turns[0] if len(containing_turns) == 1 else None
        interruptions = (
            ordered[bisect_right(ends, previous["end_ms"]):bisect_left(starts, word["start_ms"])]
            if exclusive and previous is not None else ordered
        )
        interrupted = previous is not None and any(
            label != speaker and start < word["start_ms"] and end > previous["end_ms"]
            for _, (start, end, label) in interruptions
        )
        if (
            previous is None
            or previous["speaker"] != speaker
            or word["start_ms"] - run_end >= ROLE_RUN_PAUSE_MS
            or interrupted
        ):
            runs.append((speaker, []))
            run_end = word["end_ms"]
        fragments = runs[-1][1]
        if not fragments or turn_index is None or turn_index != previous_turn:
            fragments.append([])
        fragments[-1].append(word["text"])
        previous, previous_turn = word, turn_index
        run_end = max(run_end, word["end_ms"])
    return runs


def _cluster_roles(words: list[SpeakerWord], turns: list[Turn]) -> dict[str, Role]:
    # Only B's predictions enter here. Each family is matched within one phrase
    # fragment, and evidence must come from at least two separate speech runs.
    evidence: dict[str, dict[str, tuple[set[int], set[int]]]] = {}
    for run_index, (speaker, fragments) in enumerate(_speech_runs(words, turns)):
        if speaker == "unknown":
            continue
        by_role = evidence.setdefault(
            speaker, {label: (set(), set()) for label in _CUES}
        )
        texts = [
            re.sub(
                r"\s+",
                " ",
                re.sub(r"[^\w\s]", " ", " ".join(text).lower().replace("ё", "е")),
            )
            for text in fragments
        ]
        for label, cues in _CUES.items():
            matches = {
                index
                for index, cue in enumerate(cues)
                if any(re.search(cue, text) for text in texts)
            }
            if matches:
                families, run_ids = by_role[label]
                families.update(matches)
                run_ids.add(run_index)
    roles: dict[str, Role] = {}
    for speaker, by_role in evidence.items():
        operator_families, operator_runs = by_role["operator"]
        customer_families, customer_runs = by_role["customer"]
        role: Role = "unknown"
        if (
            len(operator_families) >= 2
            and len(operator_runs) >= 2
            and not customer_families
        ):
            role = "operator"
        elif (
            len(customer_families) >= 2
            and len(customer_runs) >= 2
            and not operator_families
        ):
            role = "customer"
        roles[speaker] = role
    for role in ("operator", "customer"):
        duplicates = [speaker for speaker, label in roles.items() if label == role]
        if len(duplicates) > 1:
            for speaker in duplicates:
                roles[speaker] = "unknown"
    return roles


def _mode_b(
    path: Path, asr_dir: Path, diar_dir: Path, duration_ms: float
) -> list[SpeakerWord]:
    tracks = asr_tracks([path], asr_dir)
    if len(tracks) != 1:
        raise ProbeError("ASR must return exactly one word list per input track")
    words = _bounded_words(tracks[0], duration_ms)
    # asr_tracks consumes and releases its model before this call.
    turns = _validated_turns(diarize_mix(path, diar_dir))
    result: list[SpeakerWord] = [
        {
            **word,
            "role": "unknown",
            "speaker": speaker_for_word(word["start_ms"], word["end_ms"], turns),
        }
        for word in words
    ]
    roles = _cluster_roles(result, turns)
    for word in result:
        word["role"] = roles.get(word["speaker"], "unknown")
    return result


def _publish(out: Path, result: dict[str, Any]) -> None:
    """Publish a fully serialized UTF-8 file atomically, without replacement."""
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    published = False
    try:
        with tempfile.TemporaryDirectory(
            prefix="block1-result-", dir=out.parent
        ) as directory:
            pending = Path(directory) / "result.json"
            with pending.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(pending, out)  # same filesystem; fails if the destination exists
            published = True
    except BaseException:
        if published:
            out.unlink()
        raise


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ProbeError("invalid command line; use --help")


def _run(argv: list[str]) -> int:
    parser = _Parser(description=__doc__)
    parser.add_argument("--left", type=Path, required=True)
    parser.add_argument("--right", type=Path, required=True)
    parser.add_argument("--left-role", choices=("operator", "customer"), required=True)
    parser.add_argument("--asr-dir", type=Path, required=True)
    parser.add_argument("--diar-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    try:
        args = parser.parse_args(argv)
        # lexists also rejects dangling destination symlinks, without following
        # one into an input or a model. Nothing is created during preflight.
        if os.path.lexists(args.out):
            raise ProbeError("output already exists")
        if not args.out.parent.is_dir():
            raise ProbeError("output parent directory does not exist")
        if not args.asr_dir.is_dir() or not args.diar_dir.is_dir():
            raise ProbeError("both local model directories must exist")
        if not args.left.is_file() or not args.right.is_file():
            raise ProbeError("both WAV inputs must be existing files")
        left, right = _read_wav(args.left), _read_wav(args.right)
        if left.rate != right.rate or left.frames != right.frames:
            raise ProbeError(
                "WAV inputs must have exactly equal sample rates and frames"
            )
        timings: dict[str, float] = {}
        with tempfile.TemporaryDirectory(prefix="block1-probe-") as directory:
            temporary = Path(directory)
            start = time.perf_counter()
            tracks = asr_tracks([args.left, args.right], args.asr_dir)
            if len(tracks) != 2:
                raise ProbeError(
                    "ASR must return exactly one word list per input track"
                )
            left_role: Role = args.left_role
            right_role: Role = "customer" if left_role == "operator" else "operator"
            mode_a: list[LabeledWord] = []
            for words, role in zip(tracks, (left_role, right_role)):
                mode_a.extend(
                    {**word, "role": role}
                    for word in _bounded_words(words, left.duration_ms)
                )
            mode_a.sort(key=lambda word: word["start_ms"])
            timings["A"] = time.perf_counter() - start
            start = time.perf_counter()
            mix_path = temporary / "mix.wav"
            _write_wav(mix_path, _Audio(mix_pcm16(left.pcm, right.pcm), left.rate))
            mode_b = _mode_b(mix_path, args.asr_dir, args.diar_dir, left.duration_ms)
            timings["B"] = time.perf_counter() - start
        result: dict[str, Any] = {
            "spec_version": "1.1",
            "role_label_version": ROLE_LABEL_VERSION,
            "A": mode_a,
            "B": mode_b,
            "timings": timings,
            "settings": {
                "left_role": args.left_role,
                "asr_dir": str(args.asr_dir.resolve()),
                "diar_dir": str(args.diar_dir.resolve()),
                "sample_rate": left.rate,
                "frames": left.frames,
                "asr": {
                    "model": "large-v3-turbo",
                    "device": "cuda",
                    "compute_type": "int8_float16",
                    "language": "ru",
                    "beam_size": 5,
                    "temperature": 0.0,
                    "word_timestamps": True,
                    "vad_filter": False,
                    "condition_on_previous_text": False,
                    "local_files_only": True,
                },
                "diarization": {
                    "model": "pyannote/speaker-diarization-community-1",
                    "pyannote_major": 4,
                    "device": "cuda",
                    "num_speakers": 2,
                    "exclusive": True,
                    "local_files_only": True,
                },
                "mix": "signed-pcm16-le-floor-mean",
                "role_labeling": {
                    "speech_run_pause_ms": ROLE_RUN_PAUSE_MS,
                    "min_evidence_runs": 2,
                    "min_cue_families": 2,
                },
                "network": False,
            },
        }
        _publish(args.out, result)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)
    except KeyboardInterrupt:
        print("block1_probe: interrupted; no result written", file=sys.stderr)
        return 130
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
        raise ProbeError(detail[:240]) from exc


def main(argv: list[str]) -> int:
    """Validate before inference; write a result only after both modes succeed."""
    try:
        return _run(argv)
    except ProbeError as exc:
        print(f"block1_probe: {exc}; no result written", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
