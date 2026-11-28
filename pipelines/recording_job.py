"""Run a stored upload through the versioned blocks and publish the UI projection."""
import json
import os
import tempfile
from pathlib import Path

import httpx
from core.block1 import transcribe_audio
from core.connectors import S3Connector
from core.review_store import Review, update_catalogue
from experiments.block2.core import audio_vote, fuse


def result_key(audio_key):
    return audio_key.replace("/raw/", "/features/analysis/", 1) + ".json"


def publish(store, key, data):
    store.client.put_object(Bucket=store.bucket, Key=key, Body=json.dumps(data, ensure_ascii=False).encode(),
                            ContentType="application/json", Metadata={"status": data["status"]} if isinstance(data, dict) and "status" in data else {})


def post(service, path, data):
    response = httpx.post(f"http://{service}:8000/{path}", json=data, timeout=900)
    response.raise_for_status()
    return response.json()


def acoustic_votes(source, turns, mode, left_role):
    import av
    from faster_whisper.audio import decode_audio
    from transformers import pipeline

    with av.open(str(source)) as container:
        stereo = container.streams.audio[0].codec_context.channels == 2
    separate = mode == "separate" and stereo
    samples = decode_audio(str(source), split_stereo=separate)
    classifier = None
    votes = []
    for turn in turns:
        start, end = turn["start_ms"], turn["end_ms"]
        vote = None
        attributed = turn["role"] in {"operator", "customer"}
        if attributed and start is not None and end is not None and end > start:
            overlap = any(other["speaker_id"] != turn["speaker_id"] and other["start_ms"] is not None
                          and other["end_ms"] is not None and start < other["end_ms"] and end > other["start_ms"]
                          for other in turns)
            if separate and left_role in {"operator", "customer"}:
                signal = samples[int(turn["role"] != left_role)]
            elif separate or overlap:
                votes.append(None)
                continue
            else:
                signal = samples
            clip = signal[start * 16:end * 16]
            if len(clip) >= 400:
                if classifier is None:
                    classifier = pipeline("audio-classification", model=os.environ["HUBERT_DIR"], device=0)
                scores = classifier({"array": clip, "sampling_rate": 16000}, top_k=None)
                vote = audio_vote({row["label"]: row["score"] for row in scores})
        votes.append(vote)
    return votes


def process(recording_id, workspace, audio_key):
    store = S3Connector()
    stage = "транскрипция"
    outputs = {}
    try:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "recording.mp3"
            store.download_file(audio_key, source)
            mode = os.getenv("BLOCK1_MODE", "mixed")
            left_role = os.getenv("BLOCK1_LEFT_ROLE", "unknown")
            transcript = transcribe_audio(source, mode, left_role)
            outputs["block1"] = transcript
            publish(store, result_key(audio_key), dict(status="processing", **outputs))
            turns = [{**sentence, "speaker_id": utterance["speaker_id"], "role": utterance["role"]}
                     for utterance in transcript["utterances"] for sentence in utterance["sentences"]]
            stage = "акустические эмоции"
            votes = acoustic_votes(source, turns, mode, left_role) if turns else []
        if not turns:
            raise ValueError("Empty transcript")
        stage = "эмоции"
        scores = post("emotion", "emotions", [{"id": str(i), "text": t["text"]} for i,t in enumerate(turns)])
        dialogue, phrases, words, owners = [], [], [], []
        for i, turn in enumerate(turns):
            text = scores[str(i)]
            score = fuse(text["vote"], votes[i])
            reason = None
            if score is None:
                reason = "conflict" if text["vote"] is not None and votes[i] is not None else "insufficient_evidence"
            dialogue.append(dict(speaker=turn["role"], text=turn["text"], emotion=score, text_vote=text["vote"],
                                 audio_vote=votes[i], quote=text["quote"], reason=reason,
                                 start_ms=turn["start_ms"], end_ms=turn["end_ms"]))
            if turn["start_ms"] is None or turn["end_ms"] is None:
                raise ValueError("Missing ASR timing")
            phrase = dict(at=turn["start_ms"]/1000, end=turn["end_ms"]/1000, text=turn["text"],
                          speaker={"operator":"Оператор","customer":"Клиент"}.get(turn["role"],"Неизвестно"))
            if score is not None:
                phrase["emotion"] = "напряжённо" if score < 0 else "спокойно" if score > 0 else "нейтрально"
            phrases.append(phrase)
            for token in turn["words"]:
                words.append(dict(token, id=len(words), speaker=turn["role"], emotion=score))
                owners.append(i)
        prefix = f"workspaces/{workspace}" if workspace else "private"
        publish(store, f"skynet-ai-hack/features/transcripts/{prefix}/{recording_id}.json", phrases)
        outputs["block2"] = dialogue
        stage = "конспект"
        summary = post("summary", "summary", dialogue)["summary"]
        outputs["summary"] = summary
        stage = "анализ"
        report = post("analysis", "analysis", dict(words=words, conditions={}))
        findings = []
        for item in [*report["findings"], *report["recommendations"]]:
            segments = sorted({owners[word] for start, end in item["spans"] for word in range(start, end + 1)})
            index = next((i for i in segments if turns[i]["role"] == "operator"), segments[0])
            kind = "opportunity" if item["category"] == "recommendation" else "error"
            findings.append(dict(kind=kind, phrase=index, segments=segments, severity="unknown", title=item["comment"],
                                 detail=item["reason"], improvement=item["action"], at=phrases[index]["at"],
                                 end=phrases[index]["end"]))
        def save(state):
            review = state.reviews.setdefault(recording_id, Review())
            review.summary = summary
            review.findings = Review(findings=findings).findings
        update_catalogue(store, save, workspace)
        publish(store, result_key(audio_key), dict(status="ready", result=dict(summary=summary, findings=findings,
                transcript=phrases), block1=transcript, block2=dialogue, block3=report))
    except Exception:
        publish(store, result_key(audio_key), dict(status="error", message=f"Сбой этапа «{stage}».", **outputs))
        raise
