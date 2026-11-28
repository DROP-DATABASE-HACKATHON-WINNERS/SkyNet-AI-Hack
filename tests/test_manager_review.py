from datetime import datetime, timezone
from io import BytesIO
from json import dumps
from types import SimpleNamespace

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from httpx import Request, Response

from api import recordings, review
from api.main import create_app
from core.review_store import CATALOGUE_KEY


class Store:
    def __init__(self):
        self.version = 0
        self.content = None

    def get_object(self, *, Bucket, Key):
        if Key == CATALOGUE_KEY:
            if self.content is None:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return {"Body": BytesIO(self.content), "ETag": f'"{self.version}"'}
        payload = dumps([{"at": 2, "end": 4, "text": "Есть ли цена после акции?", "speaker": "Клиент"}], ensure_ascii=False).encode()
        return {"Body": BytesIO(payload), "ContentLength": len(payload)}

    def head_object(self, **kwargs):
        return {"Metadata": {"duration": "30", "name": "Test.mp3"}, "LastModified": datetime.now(timezone.utc)}

    def put_object(self, *, Body, **kwargs):
        condition = {"IfMatch": f'"{self.version}"'} if self.version else {"IfNoneMatch": "*"}
        assert all(kwargs.get(key) == value for key, value in condition.items())
        self.version += 1
        self.content = Body


def test_manager_import_review_and_send_without_exposing_operator_email(monkeypatch):
    secret = "test-only-recording-access-12345"
    for name in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "RECORDINGS_ACCESS_TOKEN"):
        monkeypatch.setenv(name, secret)
    monkeypatch.setenv("S3_BUCKET", "team-datasets")
    monkeypatch.setenv("REVIEW_LLM_API_KEY", secret)
    monkeypatch.setenv("REVIEW_LLM_MODEL", "test-model")
    monkeypatch.setenv("FEEDBACK_SERVICE_URL", "http://feedback")
    monkeypatch.setenv("FEEDBACK_SERVICE_TOKEN", secret)
    monkeypatch.delenv("SKYNET_WORKSPACE_ENABLED", raising=False)
    backend = SimpleNamespace(client=Store(), bucket="team-datasets")
    monkeypatch.setattr(recordings, "storage", lambda: backend)
    monkeypatch.setattr(review, "storage", lambda: backend)
    sent = []

    def post(url, *, json, **kwargs):
        if url.endswith("/send"):
            sent.append(json)
            return Response(200, json={"status": "sent"})
        finding = {"phrase": 0, "kind": "error", "severity": "high", "title": "Цена не уточнена",
                   "detail": "Вопрос остался открытым", "improvement": "Назовите цену после акции"}
        return Response(200, json={"choices": [{"message": {"content": dumps({
            "answer": "Нашёл вопрос в начале разговора", "findings": [finding], "summary": "Новый итог",
            "subject": "Разбор звонка", "body": "00:02 — уточните цену после акции",
        }, ensure_ascii=False)}}]}, request=Request("POST", url))

    monkeypatch.setattr(review.httpx, "post", post)
    target = recordings.PUBLIC_RECORDING_IDS[0]
    private_target = "1234567890123-" + "a" * 32
    app = create_app()
    client = TestClient(app, base_url="https://test")
    path = f"/api/review/calls/{target}"
    assert client.get(path).status_code == 401
    assert client.get(f"/api/calls/{private_target}").status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer incorrect"}).status_code == 401
    proxy = TestClient(app, base_url="https://test", headers={"Authorization": f"Bearer {secret}"})
    assert proxy.get("/api/calls/access").json()["unlocked"] is True
    assert proxy.get(path).is_success
    public_detail = client.get(f"/api/calls/{target}")
    assert len(public_detail.json()["transcript"]) == 1
    assert client.post("/api/calls/session", json={"code": secret}).is_success
    assert len(client.get(f"/api/calls/{private_target}").json()["transcript"]) == 1
    private_chat = f"/api/review/calls/{private_target}/chat"
    assert client.post(private_chat, json={"message": "Что спросил клиент?", "action": "question"}).is_success
    roster = client.post("/api/review/operators/import", json={"csv": "Имя;Email\nТест;test@example.com"})
    assert roster.status_code == 200
    operator_id = roster.json()[0]["id"]
    assert client.post(path + "/chat", json={"message": "Найди ошибки", "action": "review"}).json()["review"]["priorityScore"] == 25

    def add_scored_calls(state):
        state.reviews[private_target] = review.Review(priorityScore=76)
        state.reviews[recordings.PUBLIC_RECORDING_IDS[1]] = review.Review(priorityScore=0)

    review.persist(add_scored_calls)
    ranked = proxy.get("/api/calls").json()
    assert [item["id"] for item in ranked["records"]] == [private_target, target, recordings.PUBLIC_RECORDING_IDS[1]]
    assert [item["priorityScore"] for item in ranked["records"]] == [76, 25, 0]
    assert ranked["cursor"] == "s3:"
    for action, field in [("summary", "summary"), ("feedback", "body"), ("question", "answer")]:
        assert client.post(path + "/chat", json={"message": "Проверь запись", "action": action}).json()[field]
    assert client.put(path, json={"operatorId": operator_id, "subject": "Проверка", "body": "Отредактированный текст"}).is_success
    assert client.post(path + "/send").json()["delivery"] == "sent"
    assert client.post(path + "/send").status_code == 409
    assert len(sent) == 1 and sent[0]["body"] == "Отредактированный текст" and sent[0]["recipient"] == "test@example.com"
    outsider = TestClient(app, base_url="https://test")
    assert "test@example.com" not in outsider.get(f"/api/calls/{target}").text
