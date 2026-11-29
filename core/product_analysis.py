"""Bridge review segments to the model contracts, retaining IDs for the editor."""
import os
import re

import httpx
from sqlalchemy import text

from core.models import Finding
from core.pii import mask_text
from experiments.block2.core import fuse


def run_models(call, session):
    segments = list(call.segments)
    base = os.getenv("ANALYSIS_SERVICE_URL", "http://analysis:8000")
    score_emotion = bool(os.getenv("EMOTION_TEXT_URL"))
    analyze_dialogue = bool(os.getenv("BLOCK3_GPT_KEY"))
    if not segments or not (score_emotion or analyze_dialogue):
        return None
    address = call.customer_address.strip() if call.customer_address else ""
    safe_texts = {}
    for segment in segments:
        content = re.sub(re.escape(address), "[АДРЕС]", segment.text, flags=re.IGNORECASE) if address else segment.text
        safe_texts[segment.id] = mask_text(content)
    if score_emotion:
        targets = [{"id": s.id, "text": safe_texts[s.id]} for s in segments]
        reply = httpx.post(base + "/emotions", json=targets, timeout=600)
        reply.raise_for_status()
        scores = reply.json()
        for segment in segments:
            score = fuse(scores[segment.id], segment.audio_vote)
            segment.emotion = label(score)

    if not analyze_dialogue:
        return None
    snapshot = session.scalar(text("SELECT max(snapshot_id) FROM tariff_tool.tariff_fact"))
    if snapshot is None:
        raise ValueError("Каталог тарифов ещё не опубликован")
    words, owners = [], []
    for segment in segments:
        safe_text = safe_texts[segment.id]
        original_words = segment.words if safe_text == segment.text else None
        if original_words:
            word_text = " ".join(token["text"] for token in original_words)
            if mask_text(word_text) != word_text:
                original_words = None
        tokens = original_words or [dict(text=t, start_ms=segment.start_ms, end_ms=segment.end_ms,
                                         timing="segment") for t in safe_text.split()]
        for token in tokens:
            words.append(dict(token, id=len(words), speaker="customer" if segment.speaker == "client"
                              else segment.speaker, emotion=segment.emotion))
            owners.append(segment.id)
    payload = dict(words=words, snapshot_id=str(snapshot), policy_version=os.environ["BLOCK3_POLICY_VERSION"],
                   policy_prompt=os.environ["BLOCK3_POLICY_PROMPT"], conditions={})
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
