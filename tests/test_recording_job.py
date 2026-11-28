import json
from unittest.mock import Mock

import pytest

from api.final_review import review_action
from api.recordings import PublishedPhrase
from core.block3.validation import parse_call
from core.block7.service import _input
from core.feedback_report import feedback_issues
from core.review_store import Catalogue
from pipelines import recording_job as job


@pytest.mark.parametrize("fail_analysis", [False, True])
def test_recording_pipeline_contract(monkeypatch, fail_analysis):
    # Keep real wire formats and review projection. Only GPU, providers and S3 are replaced.
    turns = []
    for index, (role, text) in enumerate([("customer", "Сколько?"), ("operator", "Тысяча.")]):
        word = dict(text=text, start_ms=index * 500, end_ms=index * 500 + 400)
        turns.append(dict(role=role, speaker_id=str(index), sentences=[dict(**word, words=[word])]))
    transcript = {"utterances": turns, "version": "block1-v1"}
    store = Mock()
    state = Catalogue()
    monkeypatch.setattr(job, "S3Connector", lambda: store)
    monkeypatch.setattr(job, "transcribe_audio", lambda *_: transcript)
    monkeypatch.setattr(job, "acoustic_votes", lambda *_: [None, 0])
    monkeypatch.setattr(job, "update_catalogue", lambda store, update, workspace: update(state))

    def post(service, path, data):
        if service == "emotion":
            assert data == [{"id": str(i), "text": t["sentences"][0]["text"]} for i, t in enumerate(turns)]
            return {"0": {"vote": None, "quote": None}, "1": {"vote": 0, "quote": "Тысяча."}}
        if service == "summary":
            assert data[0]["speaker"] == "customer"
            return {"summary": "Стоимость подключения."}
        assert service == "analysis"
        call = dict(**data, snapshot_id="a" * 64, policy_version="v1", policy_prompt="Проверь цену.")
        assert [w.speaker for w in parse_call(call).words] == ["customer", "operator"]
        if fail_analysis:
            raise RuntimeError("provider")
        row = dict(spans=[[0, 1]], comment="Цена", reason="Расхождение", action="Уточнить тариф")
        return dict(call=call, findings=[dict(**row, category="factual")],
                    recommendations=[dict(**row, category="recommendation")], pending=[], history=[])

    monkeypatch.setattr(job, "post", post)
    audio_key = "skynet-ai-hack/raw/workspaces/w/recordings/r.mp3"
    if fail_analysis:
        with pytest.raises(RuntimeError, match="provider"):
            job.process("r", "w", audio_key)
    else:
        job.process("r", "w", audio_key)
    write = store.client.put_object.call_args.kwargs
    assert write["Key"] == job.result_key(audio_key)
    saved = json.loads(write["Body"])
    assert saved["block1"] == transcript
    if fail_analysis:
        assert saved["status"] == "error"
        assert not state.reviews
        return
    assert saved["status"] == "ready"
    review = state.reviews["r"]
    assert [r["kind"] for r in review.findings] == ["error", "opportunity"]
    phrases = [PublishedPhrase.model_validate(row) for row in saved["result"]["transcript"]]

    def feedback(service, route, body):
        segments, findings = _input(body)
        assert findings[0]["segmentIds"] == ["0", "1"]
        assert segments[1]["startMs"] == 500
        return {"feedback": "Уточните цену.", "dialogue": []}

    monkeypatch.setattr("api.final_review.invoke", feedback)
    assert review_action("feedback", phrases, review, feedback_issues(review, phrases))["answer"] == "Уточните цену."
