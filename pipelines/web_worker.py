"""Pull the web journal from RustFS and run ASR on this machine's GPU."""
import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from time import sleep, time
from traceback import extract_tb

from botocore.exceptions import BotoCoreError, ClientError
from dotenv import dotenv_values, load_dotenv

from api.recordings import PUBLIC_RECORDING_IDS, recording_transcript
from core.connectors import S3Connector
from core.review_store import update_catalogue
from core.web_processing import read_processing, write_processing

ROOT = Path(__file__).resolve().parents[1]
RAW = "skynet-ai-hack/raw/"
RECORDING = re.compile(r"(?:workspaces/([a-f0-9]{32})/)?recordings/([0-9]{13}-[a-f0-9]{32})\.mp3")
WORKSPACE = re.compile(r"[a-f0-9]{32}")
ROLE_NAMES = {"operator": "Оператор", "customer": "Клиент"}


class NeedsRoles(Exception):
    pass


def prepare_gpu() -> None:
    default_model = ROOT / "data/local-asr/model"
    if not os.getenv("BLOCK1_ASR_DIR"):
        os.environ["BLOCK1_ASR_DIR"] = str(default_model)
    if os.name == "nt" and (torch := importlib.util.find_spec("torch")) and torch.origin:
        library = Path(torch.origin).parent / "lib"
        os.environ["PATH"] = str(library) + os.pathsep + os.environ["PATH"]
    audio_model = ROOT / "data/block2/hubert"
    if (audio_model / "model.safetensors").is_file():
        os.environ.setdefault("EMOTION_AUDIO_MODEL", str(audio_model))


def layout(source: Path) -> str:
    import numpy as np

    try:
        probe = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=channels", "-of", "csv=p=0", str(source),
        ], timeout=10).strip()
        if probe.split(b",", 1)[0] != b"2":
            return "mixed"
        data = subprocess.check_output([
            "ffmpeg", "-v", "error", "-nostdin", "-i", str(source), "-t", "45",
            "-ar", "8000", "-ac", "2", "-f", "f32le", "-",
        ], timeout=25)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Cannot read the recording's channel layout") from error
    left, right = np.frombuffer(data, dtype="<f4").reshape(-1, 2).T
    left_norm, right_norm = float(np.linalg.norm(left)), float(np.linalg.norm(right))
    if not left_norm or not right_norm:
        return "mixed"
    correlation = abs(float(np.dot(left, right)) / (left_norm * right_norm))
    return "separate" if correlation < 0.9 else "mixed"


def localized_turns(result: dict, duration: float) -> list[dict]:
    utterances = result["utterances"]
    speakers = {row["speaker_id"] for row in utterances if row["speaker_id"] != "unknown"}
    evidence = {speaker: {row["role"] for row in utterances
                         if row["speaker_id"] == speaker and row["role"] in ROLE_NAMES}
                for speaker in speakers}
    roles = {speaker: next(iter(cues)) for speaker, cues in evidence.items() if len(cues) == 1}
    if len(speakers) == 2 and len(roles) == 1:
        other = (speakers - roles.keys()).pop()
        if not evidence[other]:
            roles[other] = (ROLE_NAMES.keys() - roles.values()).pop()
    if len(speakers) == 2 and set(roles.values()) != set(ROLE_NAMES):
        from core.web_pipeline import identify_operator

        if operator := identify_operator(utterances, speakers):
            roles = {speaker: "operator" if speaker == operator else "customer" for speaker in speakers}
    if len(speakers) != 2 or set(roles.values()) != set(ROLE_NAMES):
        raise NeedsRoles("Не удалось надёжно различить оператора и клиента.")
    turns = []
    for index, row in enumerate(utterances):
        if row["speaker_id"] == "unknown" and row["start_ms"] is None and row["end_ms"] is None:
            following = utterances[index + 1] if index + 1 < len(utterances) else None
            if turns and following and following["speaker_id"] == turns[-1]["channel"] and following["start_ms"] is not None:
                previous = turns[-1]
                fragment = row["text"].strip()
                gap = following["start_ms"] - previous["end"] * 1000
                if 0 <= gap <= 1000 and len(fragment.split()) <= 3:
                    previous["text"] = f"{previous['text']} {fragment}".strip()
                    previous["words"] = None
                    continue
        if row["speaker_id"] not in roles or row["start_ms"] is None or row["end_ms"] is None:
            raise NeedsRoles("В записи есть реплики, для которых не удалось установить говорящего или таймкод.")
        start, end = row["start_ms"] / 1000, min(row["end_ms"] / 1000, duration)
        if end <= start:
            continue
        turns.append({"at": start, "end": end, "speaker": ROLE_NAMES[roles[row["speaker_id"]]],
                      "text": row["text"].strip(), "channel": row["speaker_id"]})
        words = [dict(text=word["text"], start_ms=word["start_ms"], end_ms=word["end_ms"])
                 for sentence in row["sentences"] for word in sentence["words"]]
        turns[-1]["words"] = words if row["timing_status"] == "available" else None
    return sorted((turn for turn in turns if turn["text"]), key=lambda turn: turn["at"])


@lru_cache(maxsize=1)
def emotion_classifier(model: str):
    from transformers import AutoFeatureExtractor, AutoModelForAudioClassification

    features = AutoFeatureExtractor.from_pretrained(model, local_files_only=True)
    classifier = AutoModelForAudioClassification.from_pretrained(model, local_files_only=True).eval()
    return features, classifier


def add_audio_votes(source: Path, turns: list[dict], model: str, left_role: str | None = None) -> None:
    import numpy as np
    import torch

    from core.block1 import _decode
    from experiments.block2.core import audio_vote

    pcm, _, _ = _decode(source, "separate")
    channels = np.frombuffer(pcm, dtype="<i2").reshape(-1, 2).T.astype(np.float32) / 32768.0
    features, classifier = emotion_classifier(model)
    for turn in turns:
        channel = (int(turn["speaker"] != ROLE_NAMES[left_role]) if left_role is not None
                   else int(turn["channel"][-1]))
        clip = channels[channel, round(turn["at"] * 16000):round(turn["end"] * 16000)]
        if len(clip) >= 400:
            inputs = features(clip, sampling_rate=16000, return_tensors="pt")
            with torch.inference_mode():
                scores = classifier(**inputs).logits[0].softmax(dim=-1).tolist()
            turn["audio_vote"] = audio_vote({classifier.config.id2label[index]: score for index, score in enumerate(scores)})


def transcribe(source: Path, duration: float) -> list[dict]:
    demo_audio = ROOT / "frontend/public/demo-call.mp3"
    if source.stat().st_size == demo_audio.stat().st_size:
        with source.open("rb") as received, demo_audio.open("rb") as reference:
            if hashlib.file_digest(received, "sha256").digest() == hashlib.file_digest(reference, "sha256").digest():
                return json.loads((ROOT / "frontend/src/calls/demo-call.json").read_text(encoding="utf-8"))["transcript"]
    from core.block1 import transcribe_audio

    mode = layout(source)
    if mode == "mixed" and not os.getenv("BLOCK1_DIAR_DIR"):
        raise NeedsRoles("Для смешанной записи нужны локальные веса диаризации Community-1.")
    result = transcribe_audio(source, mode, os.getenv("BLOCK1_LEFT_ROLE") or "unknown")
    turns = localized_turns(result, duration)
    if not turns:
        raise RuntimeError("В записи не найдена речь.")
    if mode == "separate" and (model := os.getenv("EMOTION_AUDIO_MODEL")):
        try:
            add_audio_votes(source, turns, model)
        except (RuntimeError, ValueError, OSError, ImportError) as error:
            print(f"Acoustic analysis unavailable: {type(error).__name__}", flush=True)
    return turns


def transcript_key(recording_id: str, workspace: str | None) -> str:
    scope = "public" if recording_id in PUBLIC_RECORDING_IDS else f"workspaces/{workspace}" if workspace else "private"
    return f"skynet-ai-hack/features/transcripts/{scope}/{recording_id}.json"


def publish_transcript(backend, recording_id: str, workspace: str | None, turns: list[dict]) -> None:
    fields = {"at", "end", "text", "speaker", "emotion"}
    if recording_id not in PUBLIC_RECORDING_IDS:
        fields.update(("words", "audio_vote"))
    visible = [{key: value for key, value in turn.items() if key in fields} for turn in turns]
    backend.client.put_object(Bucket=backend.bucket, Key=transcript_key(recording_id, workspace),
                              Body=json.dumps(visible, ensure_ascii=False).encode(), ContentType="application/json")


def download(backend, key: str, path: Path) -> None:
    with backend.client.get_object(Bucket=backend.bucket, Key=key)["Body"] as body, path.open("wb") as target:
        shutil.copyfileobj(body, target)


def process(backend, key: str, recording_id: str, workspace: str | None, snapshot_dir: Path, retry: bool, *, reanalyze_public: bool = False) -> str:
    state, version = read_processing(backend, recording_id, workspace)
    current = state.get("status")
    has_key = bool(os.getenv("ROUTERAI_API_KEY", "").strip())
    public = recording_id in PUBLIC_RECORDING_IDS
    if current == "deleted" or (current == "ready" and not (public and reanalyze_public and has_key)) or (current == "awaiting_ai" and not has_key):
        return "unchanged"
    if current in {"failed", "awaiting_roles"} and not retry and not (has_key and state.get("retryWithKey")):
        return "unchanged"
    if current in {"transcribing", "analyzing"} and time() - state["updated"] < 7200:
        return "unchanged"
    details = backend.client.head_object(Bucket=backend.bucket, Key=key)
    if details["Metadata"].get("auto-process") == "1":
        return "unchanged"  # The PostgreSQL workspace worker owns these uploads.
    stage = "transcription"
    audio_warning = ""
    try:
        version = write_processing(backend, recording_id, workspace, version, status="transcribing")
    except ClientError as error:
        if error.response["ResponseMetadata"]["HTTPStatusCode"] in (409, 412):
            return "unchanged"
        raise
    try:
        duration = float(details["Metadata"]["duration"])
        saved = recording_transcript(backend, recording_id, duration, manager=True, workspace=workspace)
        if saved:
            turns = [row.model_dump() for row in saved]
        elif public:
            raise RuntimeError("Нет опубликованной обезличенной расшифровки.")
        else:
            with tempfile.TemporaryDirectory(prefix="skynet-call-") as directory:
                path = Path(directory) / "source.mp3"
                download(backend, key, path)
                turns = transcribe(path, duration)
            publish_transcript(backend, recording_id, workspace, turns)
        if not has_key:
            write_processing(backend, recording_id, workspace, version, status="awaiting_ai",
                             message="Расшифровка готова. На ноутбуке ожидается ключ RouterAI.")
            return "awaiting_ai"
        snapshots = sorted(snapshot_dir.glob("*.md"), key=lambda path: path.stat().st_mtime)
        if not snapshots:
            raise RuntimeError("No local fact snapshot")
        from core.web_pipeline import analyze_recording

        stage = "analysis"
        version = write_processing(backend, recording_id, workspace, version, status="analyzing")
        if (public and (model := os.getenv("EMOTION_AUDIO_MODEL"))
                and (left_role := os.getenv("SKYNET_PUBLISHED_LEFT_ROLE")) in ROLE_NAMES):
            try:
                with tempfile.TemporaryDirectory(prefix="skynet-call-") as directory:
                    path = Path(directory) / "source.mp3"
                    download(backend, key, path)
                    if layout(path) == "separate":
                        add_audio_votes(path, turns, model, left_role)
            except (RuntimeError, ValueError, OSError, ImportError):
                audio_warning = "Не удалось оценить эмоции по голосу."
        review, enriched, warnings = asyncio.run(analyze_recording(turns, snapshot_dir, snapshots[-1].stem, ROOT / "data/web-policy"))
        publish_transcript(backend, recording_id, workspace, enriched)

        def save(catalogue):
            existing = catalogue.reviews.get(recording_id)
            if public or existing is None or existing.priorityScore is None:
                catalogue.reviews[recording_id] = review if public or existing is None else existing.model_copy(update={
                    "priorityScore": review.priorityScore, "findings": review.findings,
                    "summary": existing.summary or review.summary, "corrections": {**review.corrections, **existing.corrections},
                })

        update_catalogue(backend, save, workspace, public=public)
        write_processing(backend, recording_id, workspace, version, status="ready", message=" ".join(filter(None, [audio_warning, *warnings])))
        print(f"{recording_id}: {review.priorityScore}/100, {len(review.findings)} findings", flush=True)
        return "ready"
    except NeedsRoles as error:
        write_processing(backend, recording_id, workspace, version, status="awaiting_roles", message=str(error), retryWithKey=not has_key)
        return "awaiting_roles"
    except Exception as error:
        write_processing(backend, recording_id, workspace, version, status="failed",
                         message="Ошибка обработки. Проверьте модели и настройки агента на ноутбуке.")
        location = " → ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in extract_tb(error.__traceback__)[-3:])
        print(f"{recording_id}: {stage}: {type(error).__name__} ({location})", flush=True)
        return "failed"


def scan(backend, workspaces: set[str], args, retry: bool) -> None:
    prefixes = [RAW] if args.all_workspaces else [f"{RAW}recordings/", *(f"{RAW}workspaces/{scope}/recordings/" for scope in sorted(workspaces))]
    paginator = backend.client.get_paginator("list_objects_v2")
    for prefix in prefixes:
        for page in paginator.paginate(Bucket=backend.bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = item["Key"]
                match = RECORDING.fullmatch(key.removeprefix(RAW))
                if not match:
                    continue
                workspace, recording_id = match.groups()
                if args.recording and recording_id not in args.recording:
                    continue
                state = process(backend, key, recording_id, workspace, args.snapshot_dir, retry,
                                reanalyze_public=args.reanalyze_public)
                if state != "unchanged":
                    print(f"{recording_id}: {state}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Scan existing recordings once")
    parser.add_argument("--retry", action="store_true", help="Retry failed or unlabelled jobs during the first scan")
    parser.add_argument("--workspace", action="append", default=[], help="Process uploads from this workspace ID")
    parser.add_argument("--all-workspaces", action="store_true", help="Use this machine and key for all browser workspaces")
    parser.add_argument("--recording", action="append", help="Limit this run to recording IDs")
    parser.add_argument("--reanalyze-public", action="store_true", help="Also recompute published scores; requires --once")
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "data/block5")
    args = parser.parse_args()
    if args.reanalyze_public and not args.once:
        parser.error("--reanalyze-public requires --once")
    env_file = ROOT / ".env"
    external_key = os.getenv("ROUTERAI_API_KEY", "").strip()
    load_dotenv(env_file, encoding="utf-8-sig")
    load_dotenv(Path.home() / ".codex/.env.s3", encoding="utf-8-sig")
    workspaces = set(args.workspace) | set(os.getenv("SKYNET_GPU_WORKSPACES", "").split())
    if any(not WORKSPACE.fullmatch(workspace) for workspace in workspaces):
        parser.error("Invalid workspace ID")
    os.environ.setdefault("S3_BUCKET", "team-datasets")
    prepare_gpu()
    backend = S3Connector()
    retry = args.retry
    while True:
        os.environ["ROUTERAI_API_KEY"] = external_key or (dotenv_values(env_file, encoding="utf-8-sig").get("ROUTERAI_API_KEY") or "").strip()
        try:
            scan(backend, workspaces, args, retry)
        except (BotoCoreError, ClientError) as error:
            if args.once:
                raise
            print(f"RustFS: {type(error).__name__}. Retrying.", flush=True)
            sleep(12)
            continue
        if args.once:
            return
        retry = False
        sleep(12)


if __name__ == "__main__":
    main()
