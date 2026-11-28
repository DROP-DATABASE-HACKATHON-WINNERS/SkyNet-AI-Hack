"""Bridge review segments to the model contracts, retaining IDs for the editor."""
import os

import httpx
from sqlalchemy import text

from core.models import Finding
from experiments.block2.core import fuse


def run_models(call, session):
    segments = list(call.segments)
    base = os.getenv("ANALYSIS_SERVICE_URL", "http://analysis:8000")
    if os.getenv("EMOTION_TEXT_URL") and segments:
        targets = [{"id": s.id, "text": s.text} for s in segments]
        reply = httpx.post(base + "/emotions", json=targets, timeout=600)
        reply.raise_for_status()
        scores = reply.json()
        for segment in segments:
            score = fuse(scores[segment.id], segment.audio_vote)
            segment.emotion = label(score)

    if not os.getenv("BLOCK3_GPT_KEY") or not segments:
        return None
    snapshot = session.scalar(text("SELECT max(snapshot_id) FROM tariff_tool.tariff_fact"))
    if snapshot is None:
        raise ValueError("Каталог тарифов ещё не опубликован")
    words, owners = [], []
    for segment in segments:
        tokens = segment.words or [dict(text=t, start_ms=segment.start_ms, end_ms=segment.end_ms,
                                        timing="segment") for t in segment.text.split()]
        for token in tokens:
            words.append(dict(token, id=len(words), speaker="customer" if segment.speaker == "client"
                              else segment.speaker, emotion=segment.emotion))
            owners.append(segment.id)
    payload = dict(words=words, snapshot_id=str(snapshot), policy_version=os.environ["BLOCK3_POLICY_VERSION"],
                   policy_prompt=os.environ["BLOCK3_POLICY_PROMPT"], conditions={})
    if call.customer_address:
        payload["conditions"]["address"] = dict(value=call.customer_address, source="Карточка звонка")
    response = httpx.post(base + "/analysis", json=payload, timeout=900)
    response.raise_for_status()
    report = response.json()
    call.model_report = report
    findings = []
    for item in report["findings"]:
        ids = list(dict.fromkeys(owners[i] for start, end in item["spans"] for i in range(start, end + 1)))
        findings.append(Finding(call_id=call.id, category=item["category"], title=item["comment"][:240],
                                explanation=item["reason"], suggestion=item["action"], evidence_ids=ids,
                                severity="unknown", confidence=None))
    return findings


def label(score):
    if score is None:
        return "unknown"
    return "friendly" if score > 0 else "irritated" if score < 0 else "neutral"
