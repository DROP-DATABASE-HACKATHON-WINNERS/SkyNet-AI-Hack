"""Bounded offline Block 1 service (no database/API integration).

Only explicit ``separate`` treats stereo as independently recorded participants.
Model paths are trusted local pretrained snapshots: BLOCK1_ASR_DIR and, for
mixed audio only, BLOCK1_DIAR_DIR. CUDA inference runs in sequential disposable
workers, with a 15 minute deadline per phase; no model dependency loads on import.

Accepted media: WAV, MP3, FLAC, Ogg, AAC, MP4 and Matroska, one audio stream,
one/two channels, <=256 MiB input and <=30 minutes decoded. Non-seekable MP4
variants may be rejected: the decoder intentionally has only its input pipe,
never filesystem/network access for secondary resources. Audio is resampled to
16 kHz without cutting silence; timestamps refer to the original media clock
relative to its start. FFmpeg must be installed on PATH.

Speaker/ASR turn grouping is unchanged. Inside each utterance, sentences are exact
text slices split only between ASR words separated by whitespace: !/? allow a
following letter/digit; a period or ellipsis requires an uppercase letter/digit.
Closing/opening quotes and brackets are allowed. Common Russian abbreviations
and Latin/Cyrillic initials suppress period boundaries; decimals/internal dots
are not split. This conservative word-end policy can miss lowercase starts or a
sentence ending in an abbreviation; abbreviations outside its finite list may
still cause false boundaries. It never splits inside one ASR word or joins
across speaker/ASR turn boundaries.
Whitespace belongs to the preceding sentence, except original leading whitespace.
Untimed words are ordering barriers, not fake timed words or a trailing bucket.
Utterance bounds enclose only measured words: timing_status is "available" when
all words are timed, "partial" when only some are timed, and "unavailable" with
both bounds None when none are timed. Partial bounds are not an estimate of the
full textual utterance's extent; individual untimed words always retain None.
Sentence bounds/status follow the same measured-word-only semantics.
"""

from __future__ import annotations

import array
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import wave
from bisect import bisect_left, bisect_right
from pathlib import Path
from typing import Any, BinaryIO

from core import block1_runtime as runtime

MAX_DURATION_SECONDS = 1800
MAX_INPUT_BYTES = 256 * 1024 * 1024
SAMPLE_RATE = 16000
MODEL_TIMEOUT_SECONDS = 900
MAX_MODEL_OUTPUT_BYTES = 32 * 1024 * 1024
_MODEL_LOCK = threading.Lock()
_FORMATS = "wav,mp3,flac,ogg,aac,mov,matroska,webm"
_CODECS = (
    "pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be,pcm_s32le,pcm_s32be,"
    "pcm_u8,pcm_f32le,pcm_f64le,pcm_alaw,pcm_mulaw,mp3,mp3float,"
    "aac,aac_fixed,flac,vorbis,opus,alac"
)


class Block1Error(ValueError):
    """Sanitized input/configuration/inference failure (no partial transcript)."""


def _bounded_process(
    command: list[str], *, limit: int, timeout: float,
    source: BinaryIO | None = None, cwd: Path | None = None,
) -> bytes:
    """Drain into a capped buffer; kill/reap on size, timeout or any failure."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               PYANNOTE_METRICS_ENABLED="0")
    try:
        process = subprocess.Popen(
            command, stdin=source if source is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=cwd, env=env,
        )
    except OSError:
        raise Block1Error("required executable could not be started") from None
    output = bytearray()
    failures: list[str] = []

    def drain() -> None:
        try:
            assert process.stdout is not None
            while chunk := process.stdout.read(65536):
                if len(output) + len(chunk) > limit:
                    failures.append("subprocess output exceeds safety limit")
                    process.kill()
                    return
                output.extend(chunk)
        except (OSError, ValueError):
            failures.append("subprocess output could not be read")
            process.kill()

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        try:
            status = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Block1Error("subprocess deadline exceeded") from None
        reader.join(timeout=5)
        if reader.is_alive():
            raise Block1Error("subprocess output deadline exceeded")
        if failures:
            raise Block1Error(failures[0])
        if status:
            raise Block1Error("media or model subprocess failed")
        return bytes(output)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        reader.join(timeout=5)


def _input_options() -> list[str]:
    # No file/http/concat/subfile/crypto protocols: even local secondary fetches
    # are impossible. Also exclude playlist/concat/image demuxers explicitly.
    return [
        "-max_alloc", "67108864", "-protocol_whitelist", "pipe",
        "-format_whitelist", _FORMATS, "-codec_whitelist", _CODECS,
        "-probesize", "1048576", "-analyzeduration", "10000000",
        "-threads", "1",
    ]


def _decode(source: Path, mode: str) -> tuple[bytes, int, int]:
    try:
        if str(source).startswith(("\\\\", "//")) or "://" in str(source):
            raise Block1Error("source must not be a URL or network share")
        original = source.lstat()
        if source.is_symlink() or not stat.S_ISREG(original.st_mode):
            raise Block1Error("source must be a regular local media file")
        if not 0 < original.st_size <= MAX_INPUT_BYTES:
            raise Block1Error("source is empty or exceeds 256 MiB")
        with source.open("rb") as stream:
            pinned = os.fstat(stream.fileno())
            if (not stat.S_ISREG(pinned.st_mode)
                    or (pinned.st_dev, pinned.st_ino, pinned.st_size, pinned.st_mtime_ns)
                    != (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns)):
                raise Block1Error("source changed while opening")
            metadata = json.loads(_bounded_process(
                ["ffprobe", "-v", "error", *_input_options(),
                 "-show_entries", "stream=index,codec_type,channels,sample_rate,duration,start_time:format=duration,start_time",
                 "-of", "json", "-i", "pipe:0"],
                source=stream, limit=65536, timeout=20,
            ))
            streams = metadata.get("streams", [])
            audio = [item for item in streams if item.get("codec_type") == "audio"]
            if len(audio) != 1 or len(streams) > 16:
                raise Block1Error("exactly one audio stream is required")
            channels = audio[0].get("channels")
            rate = int(audio[0].get("sample_rate", 0))
            if channels not in (1, 2) or not 1000 <= rate <= 192000:
                raise Block1Error("unsupported channel count or sample rate")
            if mode == "separate" and channels != 2:
                raise Block1Error("separate mode requires exactly two channels")
            for info in (audio[0], metadata.get("format", {})):
                for key in ("duration", "start_time"):
                    value = info.get(key)
                    if value not in (None, "N/A"):
                        seconds = float(value)
                        if not math.isfinite(seconds) or abs(seconds) > MAX_DURATION_SECONDS:
                            raise Block1Error("media clock exceeds 30 minute limit")
            stream.seek(0)
            maximum = MAX_DURATION_SECONDS * SAMPLE_RATE * channels * 2
            # One extra frame is a sentinel: reject oversized decoded audio,
            # never return a silently truncated 30-minute transcript.
            pcm = _bounded_process(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
                 "-xerror", "-err_detect", "explode", *_input_options(),
                 "-copyts", "-start_at_zero", "-i", "pipe:0",
                 "-map", f"0:{audio[0]['index']}", "-vn", "-sn", "-dn",
                 "-filter_threads", "1", "-af", "aresample=16000:async=1:first_pts=0",
                 "-t", str(MAX_DURATION_SECONDS + 1 / SAMPLE_RATE),
                 "-ar", str(SAMPLE_RATE), "-ac", str(channels),
                 "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
                source=stream, limit=maximum + channels * 2, timeout=120,
            )
            current = os.fstat(stream.fileno())
            if (current.st_size, current.st_mtime_ns) != (pinned.st_size, pinned.st_mtime_ns):
                raise Block1Error("source changed during decoding")
        if len(pcm) > maximum or len(pcm) % (channels * 2):
            raise Block1Error("decoded media exceeds safety limit or has partial frames")
        # Integer rounding never manufactures word timing; this is sample-count
        # duration only, rounded upwards to enclose the final sample interval.
        frames = len(pcm) // (channels * 2)
        duration_ms = (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
        return pcm, channels, duration_ms
    except Block1Error:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise Block1Error("invalid or unreadable local media") from None


def _write_tracks(pcm: bytes, channels: int, mode: str, directory: Path) -> list[Path]:
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    if mode == "separate":
        tracks = [samples[0::2], samples[1::2]]
    elif channels == 2:
        # Same signed floor mean as the verified probe; never infer dual mono.
        tracks = [array.array("h", ((a + b) // 2 for a, b in zip(samples[0::2], samples[1::2])))]
    else:
        tracks = [samples]
    paths = []
    for index, track in enumerate(tracks):
        if sys.byteorder != "little":
            track.byteswap()
        path = directory / f"track-{index}.wav"
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(SAMPLE_RATE)
            output.writeframes(track.tobytes())
        paths.append(path)
    return paths


def _model_dir(name: str) -> Path:
    value = os.environ.get(name, "")
    if not value or not Path(value).is_dir():
        raise Block1Error(f"{name} must name a complete local pretrained directory")
    return Path(value).resolve()


def _infer(phase: str, paths: list[Path], model_dir: Path) -> Any:
    blob = _bounded_process(
        [sys.executable, "-B", "-m", "core.block1", "--worker", phase,
         str(model_dir), *(str(path) for path in paths)],
        cwd=Path(__file__).resolve().parents[1], limit=MAX_MODEL_OUTPUT_BYTES,
        timeout=MODEL_TIMEOUT_SECONDS,
    )
    try:
        return json.loads(blob)
    except (ValueError, UnicodeError):
        raise Block1Error("model returned an invalid result") from None


def _timing(word: dict[str, Any], duration: int) -> tuple[int | None, int | None]:
    start, end = word.get("start_ms"), word.get("end_ms")
    if (type(start) in (int, float) and type(end) in (int, float)
            and math.isfinite(start) and math.isfinite(end)
            and 0 <= start < end <= duration):
        # No clamping, interpolation or positive-duration fabrication.
        first, last = round(start), round(end)
        if first < last:
            return first, last
    return None, None


def _sentence_words(sentence: dict[str, Any], duration: int, warnings: set[str]) -> list[dict[str, Any]]:
    text = sentence["text"]
    aligned = []
    cursor = 0
    for word in sentence.get("words") or []:
        token = word["text"].strip()
        position = text.find(token, cursor) if token else -1
        if position < 0 or text[cursor:position].strip():
            aligned = []
            break
        start, end = _timing(word, duration)
        aligned.append({"text": token, "start_ms": start, "end_ms": end,
                        "char_start": position, "char_end": position + len(token),
                        "timing_status": "available" if start is not None else "unavailable"})
        cursor = position + len(token)
    if not aligned or text[cursor:].strip():
        # Original sentence remains authoritative if the model's word stream
        # cannot be aligned losslessly. Never search case-folded/normalized text
        # and accidentally expose offsets from a different Unicode string.
        warnings.add("word_alignment_unavailable")
        aligned = [{"text": m.group(), "start_ms": None, "end_ms": None,
                    "char_start": m.start(), "char_end": m.end(),
                    "timing_status": "unavailable"}
                   for m in re.finditer(r"\S+", text)]
    if any(word["start_ms"] is None for word in aligned):
        warnings.add("word_timing_unavailable")
    return aligned


_RU_ABBREVIATIONS = frozenset((
    "г", "гг", "ул", "д", "кв", "корп", "стр", "пр", "просп", "пер", "пл",
    "обл", "р-н", "пос", "с", "дер", "им", "тел", "доб", "руб", "коп", "тыс",
    "млн", "млрд", "мес", "ч", "мин", "сек", "рис", "табл", "см", "ср", "напр",
    "проф", "доц", "акад", "тов", "гр", "ст", "в", "вв", "ред", "сост", "рус",
    "англ", "т", "е", "п", "н", "к", "др", "проч", "т.е", "т.д", "т.п", "т.н", "т.к",
))


def _sentence_boundary(text: str, end: int, next_start: int) -> bool:
    """Conservative textual evidence only: never inspect/repair word timing."""
    if next_start <= end or not text[end:next_start].isspace():
        return False
    # Bounded context, including punctuation that ASR emitted as separate words.
    preceding = text[max(0, end - 128):end].rstrip("\"'»”’)]} \t\r\n")
    terminal = re.search(r"[.!?…]+$", preceding)
    following = text[next_start:next_start + 128].lstrip("\"'«“‘([{—– \t\r\n")
    if terminal is None or not following:
        return False
    punctuation = terminal.group()
    first = following[0]
    if "!" in punctuation or "?" in punctuation:
        return first.isalpha() or first.isdigit()
    if not (first.isupper() or first.isdigit()):
        return False
    if punctuation == ".":
        token = re.search(r"([\w.-]+)\.$", preceding)
        if token is not None:
            stem = token.group(1)
            if (stem.casefold() in _RU_ABBREVIATIONS
                    or re.fullmatch(r"(?:[A-ZА-ЯЁ]\.)+", stem + ".")
                    or (stem.isdecimal() and first.isdigit())):
                return False
    return True


def _split_sentences(text: str, words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Partition an utterance without altering its words, text or measured times."""
    cuts = [
        (index + 1, words[index + 1]["char_start"])
        for index in range(len(words) - 1)
        if _sentence_boundary(text, words[index]["char_end"], words[index + 1]["char_start"])
    ]
    cuts.append((len(words), len(text)))
    sentences = []
    word_begin = text_begin = 0
    for word_end, text_end in cuts:
        part = [
            {**word, "char_start": word["char_start"] - text_begin,
             "char_end": word["char_end"] - text_begin}
            for word in words[word_begin:word_end]
        ]
        measured = [word for word in part if word["start_ms"] is not None]
        sentences.append({
            "text": text[text_begin:text_end], "words": part,
            "start_ms": min(w["start_ms"] for w in measured) if measured else None,
            "end_ms": max(w["end_ms"] for w in measured) if measured else None,
            "timing_status": ("available" if len(measured) == len(part)
                              else "partial" if measured else "unavailable"),
        })
        word_begin, text_begin = word_end, text_end
    return sentences


def _ordered(tracks: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    # Sort timed runs, but NEVER cross an untimed token in recognition order.
    # Merge separate channels at the head of each stream. A missing clock uses
    # the nearest preceding/following anchor only for scheduling, not as timing.
    for track in tracks:
        index = 0
        while index < len(track):
            end = index
            while end < len(track) and track[end]["start_ms"] is not None:
                end += 1
            track[index:end] = sorted(track[index:end], key=lambda w: w["start_ms"])
            index = end + 1
        anchor = next((w["start_ms"] for w in track if w["start_ms"] is not None), 0)
        for word in track:
            if word["start_ms"] is not None:
                anchor = word["start_ms"]
            word["_order_time"] = anchor
    indices = [0] * len(tracks)
    result = []
    while candidates := [i for i, track in enumerate(tracks) if indices[i] < len(track)]:
        selected = min(candidates, key=lambda i: (tracks[i][indices[i]]["_order_time"], i))
        result.append(tracks[selected][indices[selected]])
        indices[selected] += 1
    return result


def _roles(words: list[dict[str, Any]], turns: list[runtime.Turn]) -> dict[str, str]:
    # Untimed words cannot be role evidence. An unknown placeholder interrupts
    # cue matching across a missing-clock token without exposing guessed timing.
    evidence = []
    previous_end = 0
    for word in words:
        valid = word["start_ms"] is not None
        evidence.append({"text": word["text"] if valid else "",
                         "start_ms": word["start_ms"] if valid else previous_end,
                         "end_ms": word["end_ms"] if valid else previous_end,
                         "speaker": word["speaker_id"] if valid else "unknown",
                         "role": "unknown"})
        if valid:
            previous_end = word["end_ms"]
    return runtime._cluster_roles(evidence, turns)


def _assemble(tracks: list[list[dict[str, Any]]], turns: list[runtime.Turn],
              duration: int, mode: str, left_role: str, warnings: set[str]) -> list[dict[str, Any]]:
    # Exclusive/disjoint intervals have monotonic start and end arrays. Bound
    # the verified overlap helper to just intervals intersecting this word.
    turn_starts = [turn[0] for turn in turns]
    turn_ends = [turn[1] for turn in turns]
    word_tracks = []
    for track_index, sentences in enumerate(tracks):
        words = []
        for sentence_index, sentence in enumerate(sentences):
            for index, word in enumerate(_sentence_words(sentence, duration, warnings)):
                overlaps = (
                    turns[bisect_right(turn_ends, word["start_ms"]):bisect_left(turn_starts, word["end_ms"])]
                    if mode == "mixed" and word["start_ms"] is not None else []
                )
                speaker = (f"channel_{track_index}" if mode == "separate" else
                           runtime.speaker_for_word(word["start_ms"], word["end_ms"], overlaps)
                           if word["start_ms"] is not None else "unknown")
                words.append({**word, "speaker_id": speaker,
                              "_sentence": (track_index, sentence_index),
                              "_text": sentence["text"], "_index": index})
        word_tracks.append(words)
    words = _ordered(word_tracks)
    if mode == "separate" and left_role != "unknown":
        roles = {"channel_0": left_role,
                 "channel_1": "customer" if left_role == "operator" else "operator"}
    elif mode == "separate":
        roles = {}
        for track in word_tracks:
            timed = [w for w in track if w["start_ms"] is not None]
            spans = ([(min(w["start_ms"] for w in timed), max(w["end_ms"] for w in timed),
                       timed[0]["speaker_id"])] if timed else [])
            roles.update(_roles(track, spans))
        for role in ("operator", "customer"):
            duplicates = [speaker for speaker, value in roles.items() if value == role]
            if len(duplicates) > 1:
                roles.update(dict.fromkeys(duplicates, "unknown"))
    else:
        roles = _roles(words, turns)
    groups: list[list[dict[str, Any]]] = []
    for word in words:
        previous = groups[-1][-1] if groups else None
        if (previous is None or previous["speaker_id"] != word["speaker_id"]
                or previous["_sentence"] != word["_sentence"]
                or previous["_index"] + 1 != word["_index"]):
            groups.append([])
        groups[-1].append(word)
    utterances = []
    for group in groups:
        first, last = group[0], group[-1]
        text = first["_text"]
        begin = first["char_start"] if first["_index"] else 0
        # Attach separator whitespace to the preceding token's fragment.
        finish = last["char_end"]
        while finish < len(text) and text[finish].isspace():
            finish += 1
        public_words = [{key: value for key, value in word.items()
                         if not key.startswith("_") and key != "speaker_id"} for word in group]
        for word in public_words:
            word["char_start"] -= begin
            word["char_end"] -= begin
        measured = [w for w in group if w["start_ms"] is not None]
        all_timed = len(measured) == len(group)
        utterances.append({
            "speaker_id": first["speaker_id"],
            "role": roles.get(first["speaker_id"], "unknown"),
            "text": text[begin:finish],
            "start_ms": min(w["start_ms"] for w in measured) if measured else None,
            "end_ms": max(w["end_ms"] for w in measured) if measured else None,
            "timing_status": "available" if all_timed else "partial" if measured else "unavailable",
            "sentences": _split_sentences(text[begin:finish], public_words),
        })
    return utterances


def transcribe_audio(source: Path, mode: str = "mixed", left_role: str = "unknown") -> dict:
    """Transcribe a local recording, or raise Block1Error without partial output.

    Known left_role maps its counterpart ONLY in separate mode. Mixed receives
    just the mean mix; channel roles/individual waveforms never reach its models.
    Caller must not mutate source while reading. Temporary PCM, bounded to
    115.2 MB for stereo, is deleted on success and failure.
    """
    if mode not in ("mixed", "separate"):
        raise Block1Error("mode must be mixed or separate")
    if left_role not in ("operator", "customer", "unknown"):
        raise Block1Error("left_role must be operator, customer or unknown")
    if not isinstance(source, Path):
        raise Block1Error("source must be a local pathlib.Path")
    warnings: set[str] = set()
    if mode == "mixed" and left_role != "unknown":
        warnings.add("left_role_ignored_for_mixed")
    pcm, channels, duration = _decode(source, mode)
    result = {"version": "block1-v1", "mode": mode, "duration_ms": duration,
              "utterances": [], "warnings": [], "sample_rate": SAMPLE_RATE,
              "source_channels": channels, "role_label_version": runtime.ROLE_LABEL_VERSION}
    if not pcm or not any(pcm):
        warnings.add("empty_audio" if not pcm else "silent_audio")
    else:
        asr_dir = _model_dir("BLOCK1_ASR_DIR")
        diar_dir = _model_dir("BLOCK1_DIAR_DIR") if mode == "mixed" else None
        with tempfile.TemporaryDirectory(prefix="block1-") as temporary:
            paths = _write_tracks(pcm, channels, mode, Path(temporary))
            del pcm
            if not _MODEL_LOCK.acquire(timeout=MODEL_TIMEOUT_SECONDS):
                raise Block1Error("model worker busy deadline exceeded")
            try:
                tracks = _infer("asr", paths, asr_dir)
                if not isinstance(tracks, list) or len(tracks) != len(paths):
                    raise Block1Error("ASR must return one sentence list per track")
                turns = []
                if mode == "mixed" and any(tracks):
                    turns = runtime._validated_turns(_infer("diar", paths, diar_dir))
            finally:
                _MODEL_LOCK.release()
            result["utterances"] = _assemble(tracks, turns, duration, mode, left_role, warnings)
            if not result["utterances"]:
                warnings.add("no_speech_recognized")
    result["warnings"] = sorted(warnings)
    return result


def _worker(argv: list[str]) -> int:
    """Private subprocess boundary: its exit releases all CUDA allocations."""
    from contextlib import redirect_stdout

    if len(argv) < 3 or argv[0] not in ("asr", "diar"):
        return 2
    phase, model, *inputs = argv
    # Some model versions log to stdout; only JSON may cross the boundary.
    # Exceptions terminate this private worker. Its stderr is discarded and
    # its nonzero status becomes a sanitized Block1Error in the public caller.
    with redirect_stdout(sys.stderr):
        if phase == "asr":
            result = runtime.asr_sentences([Path(p) for p in inputs], Path(model))
        else:
            if len(inputs) != 1:
                return 2
            result = runtime.diarize_mix(Path(inputs[0]), Path(model))
    sys.stdout.write(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_worker(sys.argv[2:]) if sys.argv[1:2] == ["--worker"] else 2)
