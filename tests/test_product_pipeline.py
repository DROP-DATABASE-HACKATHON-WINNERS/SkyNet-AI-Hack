"""The editor keeps segment evidence while the agent operates on word IDs."""

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.database import Base
from core.models import Call, TranscriptSegment
from core.product_analysis import run_models


def test_models_share_roles_emotions_and_snapshot(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        call = Call(agent_name="QA")
        session.add(call)
        session.flush()
        segment = TranscriptSegment(call_id=call.id, start_ms=50, end_ms=800,
                                    speaker="client", text="Очень обидно")
        session.add(segment)
        session.flush()
        monkeypatch.setattr(session, "scalar", lambda *_: 17)
        monkeypatch.setenv("BLOCK3_GPT_KEY", "test")
        monkeypatch.setenv("BLOCK3_POLICY_VERSION", "v1")
        monkeypatch.setenv("BLOCK3_POLICY_PROMPT", "policy")
        monkeypatch.setenv("EMOTION_TEXT_URL", "test")
        def post(url, *, json, timeout):
            if url.endswith("/emotions"):
                result = {segment.id: -1}
            else:
                assert json["snapshot_id"] == "17"
                assert [(w["speaker"], w["emotion"], w["timing"]) for w in json["words"]] == [
                    ("customer", "irritated", "segment"), ("customer", "irritated", "segment")]
                result = {"findings": [{"spans": [[0, 1]], "category": "logical",
                                        "comment": "c", "reason": "r", "action": "a"}]}
            return httpx.Response(200, json=result, request=httpx.Request("POST", url))
        monkeypatch.setattr(httpx, "post", post)
        finding, = run_models(call, session)
        assert finding.evidence_ids == [segment.id]
        assert call.model_report["findings"][0]["spans"] == [[0, 1]]
