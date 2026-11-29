from base64 import b64decode
from datetime import datetime, timezone
from io import BytesIO
from json import dumps, loads
from types import SimpleNamespace

from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from fastapi.testclient import TestClient
from httpx import Request, Response

from api import recordings, review
from api.main import create_app
from core.review_store import CATALOGUE_KEY
from pipelines import feedback_service

PRIVATE_TARGET = "1234567890123-" + "a" * 32
SECRET = "test-only-recording-access-12345"


class Store:
    def __init__(self):
        self.catalogues = {}
        self.recordings = {recordings.object_key(item) for item in (*recordings.PUBLIC_RECORDING_IDS, PRIVATE_TARGET)}
        self.uploads = {}
        self.transcripts = {}

    def get_object(self, *, Bucket, Key, Range=None):
        if Key.endswith("/catalogue.json") or "/processing/" in Key:
            if Key not in self.catalogues:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            version, content = self.catalogues[Key]
            return {"Body": BytesIO(content), "ETag": f'"{version}"', "ContentLength": len(content)}
        if Key.endswith(".mp3"):
            self.head_object(Key=Key)
            audio = self.uploads[Key][1] if Key in self.uploads else b"ID3\x00"
            if Range:
                begin, end = Range.removeprefix("bytes=").split("-")
                length = len(audio)
                start = int(begin)
                stop = int(end) if end else length - 1
                audio = audio[start:stop + 1]
                return {"Body": StreamingBody(BytesIO(audio), len(audio)), "ContentLength": len(audio),
                        "ContentRange": f"bytes {start}-{stop}/{length}"}
            return {"Body": StreamingBody(BytesIO(audio), len(audio)), "ContentLength": len(audio)}
        if Key in self.transcripts:
            payload = self.transcripts[Key]
        elif "/workspaces/" in Key:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        else:
            payload = dumps([{"at": 2, "end": 4, "text": "Есть ли цена после акции?", "speaker": "Клиент"}], ensure_ascii=False).encode()
        return {"Body": BytesIO(payload), "ContentLength": len(payload)}

    def head_object(self, *, Key, **kwargs):
        if Key not in self.recordings:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject")
        metadata = self.uploads[Key][0] if Key in self.uploads else {"duration": "30", "name": "Test.mp3"}
        return {"Metadata": metadata, "LastModified": datetime.now(timezone.utc)}

    def list_objects_v2(self, *, Prefix, **kwargs):
        return {"Contents": [{"Key": key} for key in self.recordings if key.startswith(Prefix)]}

    def put_object(self, *, Key, Body, **kwargs):
        if Key.endswith(".mp3"):
            self.recordings.add(Key)
            self.uploads[Key] = kwargs["Metadata"], Body.read()
            return
        if "/transcripts/" in Key:
            self.transcripts[Key] = Body
            return
        version = self.catalogues.get(Key, (0, None))[0]
        condition = {"IfMatch": f'"{version}"'} if version else {"IfNoneMatch": "*"}
        assert all(kwargs.get(key) == value for key, value in condition.items())
        self.catalogues[Key] = version + 1, Body
        return {"ETag": f'"{version + 1}"'}

    def delete_object(self, *, Bucket, Key):
        self.recordings.discard(Key)
        self.uploads.pop(Key, None)
        self.transcripts.pop(Key, None)


def configure_backend(monkeypatch):
    for name in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "RECORDINGS_ACCESS_TOKEN"):
        monkeypatch.setenv(name, SECRET)
    monkeypatch.setenv("S3_BUCKET", "team-datasets")
    monkeypatch.delenv("SKYNET_WORKSPACE_ENABLED", raising=False)
    backend = SimpleNamespace(client=Store(), bucket="team-datasets")
    monkeypatch.setattr(recordings, "storage", lambda: backend)
    monkeypatch.setattr(review, "storage", lambda: backend)
    return backend


def test_web_transcript_keeps_short_untimed_words_between_turns_of_same_speaker():
    from pipelines.web_worker import localized_turns

    utterances = [
        ("channel_0", "operator", "Проверю", 0, 1000),
        ("unknown", "unknown", "адрес", None, None),
        ("channel_0", "operator", "Секунду.", 1200, 2000),
        ("channel_1", "customer", "Спасибо.", 2100, 3000),
    ]
    result = localized_turns({"utterances": [
        {"speaker_id": speaker, "role": role, "text": text, "start_ms": start, "end_ms": end,
         "timing_status": "available" if start is not None else "unavailable", "sentences": []}
        for speaker, role, text, start, end in utterances
    ]}, 3)
    assert [(turn["text"], turn["speaker"], turn["at"], turn["end"]) for turn in result] == [
        ("Проверю адрес", "Оператор", 0, 1), ("Секунду.", "Оператор", 1.2, 2), ("Спасибо.", "Клиент", 2.1, 3),
    ]


def test_uploaded_audio_is_transcribed_and_scored_in_its_workspace(monkeypatch, tmp_path):
    from core import web_pipeline
    from core.block4.model import RouterModel
    from pipelines import web_worker

    backend = configure_backend(monkeypatch)
    monkeypatch.setattr(web_worker, "ROOT", tmp_path)
    (tmp_path / "snapshot.md").write_text("Catalogue", encoding="utf-8")
    monkeypatch.delenv("ROUTERAI_API_KEY", raising=False)
    client = TestClient(create_app(), base_url="https://test")
    workspace = client.post("/api/calls/workspace").json()["workspaceId"]
    roster = client.post("/api/review/operators/import", json={"text": "Ирина Иванова\nПётр Петров"})
    assert [(item["name"], item["email"]) for item in roster.json()] == [("Ирина Иванова", None), ("Пётр Петров", None)]
    uploaded = client.post("/api/calls", content=b"ID3\x00", headers={
        "Content-Type": "audio/mpeg", "X-Recording-Name": "test.mp3", "X-Recording-Duration": "3",
    })
    assert uploaded.is_success and uploaded.json()["processingStage"] == "queued"
    recording_id = uploaded.json()["id"]
    key = recordings.object_key(recording_id, workspace)
    path = f"/api/calls/{recording_id}"
    transcriptions = []

    def transcribe(source, duration):
        transcriptions.append(source.read_bytes())
        return [
            {"at": 0, "end": 1.4, "speaker": "Оператор", "text": "Сам виноват.",
             "words": [{"text": "Сам", "start_ms": 100.3, "end_ms": 300.3}]},
            {"at": 1.5, "end": duration, "speaker": "Клиент", "text": "Пишите на exam@example.com."},
        ]

    monkeypatch.setattr(web_worker, "transcribe", transcribe)
    assert web_worker.process(backend, key, recording_id, workspace, tmp_path, False) == "awaiting_ai"
    detail = client.get(path).json()
    assert detail["processingStage"] == "awaiting_ai"
    assert [turn["speaker"] for turn in detail["transcript"]] == ["Оператор", "Клиент"]

    async def emotion_votes(targets, **provider):
        assert "exam@example.com" not in str(targets)
        assert provider["model"] == "z-ai/glm-5.3-flash"
        return {"0": -1, "1": 0}

    async def ask(self, role, payload):
        assert self.config.gpt_model == "openai/gpt-4o-mini"
        assert "exam@example.com" not in str(payload)
        if role == "analyst":
            return {"items": [{"id": "logic", "category": "empathy", "spans": [[0, 0]],
                               "comment": "Обвинение клиента", "action": "Предложите помощь",
                               "policy_question": "Можно ли обвинять клиента?"},
                              {"id": "unchecked", "category": "recommendation", "spans": [[0, 0]],
                               "comment": "Предложить иной канал связи", "action": "Уточнить доступный канал", "policy_question": ""}]}
        if role == "factchecker":
            return {"items": []}
        return {"decisions": [{"ids": ["logic"], "status": "accept", "reason": "Противоречит регламенту"}], "requests": []}

    async def policy(self, role, payload):
        return {"verdict": "noncompliant", "reason": "Прямое обвинение", "rule": "RESPECT", "policy_version": payload["policy_version"]}

    def generate(payload):
        return {"dialogue": [{"text": "Давайте разберёмся вместе.", "ids": [payload["findings"][0]["id"]]}]}

    monkeypatch.setenv("ROUTERAI_API_KEY", "test-only")
    monkeypatch.delenv("BLOCK3_GPT_MODEL", raising=False)
    monkeypatch.setattr(web_pipeline, "score_emotions", emotion_votes)
    monkeypatch.setattr(web_pipeline.HTTPAdapters, "ask", ask)
    monkeypatch.setattr(RouterModel, "__call__", policy)
    monkeypatch.setattr(web_pipeline, "summarize", lambda turns: "Оператор не предложил помощь.")
    monkeypatch.setattr(web_pipeline, "generate", generate)
    assert web_worker.process(backend, key, recording_id, workspace, tmp_path, False) == "ready"
    assert transcriptions == [b"ID3\x00"]
    detail = client.get(path).json()
    assert detail["processingStage"] == "ready" and detail["priorityScore"] == 15
    assert "осталась на проверке" in detail["processingMessage"]
    assert detail["transcript"][0]["emotion"] == "напряжённо"
    saved = client.get(f"/api/review/calls/{recording_id}").json()["review"]
    assert saved["summary"] == "Оператор не предложил помощь."
    assert saved["corrections"][saved["findings"][0]["id"]] == "Давайте разберёмся вместе."
    isolated = TestClient(create_app(), base_url="https://test")
    isolated.post("/api/calls/workspace")
    assert isolated.get(path).status_code == 404


def test_manager_import_review_and_send_without_exposing_operator_email(monkeypatch):
    configure_backend(monkeypatch)
    secret = SECRET
    monkeypatch.setenv("REVIEW_LLM_API_KEY", SECRET)
    monkeypatch.setenv("REVIEW_LLM_MODEL", "test-model")
    monkeypatch.setenv("FEEDBACK_SERVICE_URL", "http://feedback")
    monkeypatch.setenv("FEEDBACK_SERVICE_TOKEN", secret)
    sent = []
    model_inputs = []

    def post(url, *, json, **kwargs):
        if url.endswith("/send-with-attachments"):
            sent.append(json)
            return Response(200, json={"status": "sent"})
        context = loads(json["messages"][-1]["content"])
        model_inputs.append(context)
        finding = {"phrase": 0, "kind": "error", "severity": "high", "title": "Цена не уточнена",
                   "detail": "Вопрос остался открытым", "improvement": "Назовите цену после акции"}
        return Response(200, json={"choices": [{"message": {"content": dumps({
            "answer": "Нашёл вопрос в начале разговора", "findings": [finding], "summary": "Новый итог",
            "subject": "Разбор звонка", "body": "00:02 — уточните цену после акции",
            "corrections": {item["id"]: "Сейчас уточню цену после акции." for item in context["feedbackErrors"]},
        }, ensure_ascii=False)}}]}, request=Request("POST", url))

    monkeypatch.setattr(review.httpx, "post", post)
    target = recordings.PUBLIC_RECORDING_IDS[0]
    private_target = PRIVATE_TARGET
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

    annotations = path + "/annotations"
    finding_id = proxy.get(path).json()["review"]["findings"][0]["id"]
    marked = client.patch(annotations, json={"action": "add_mark", "ranges": [
        {"phrase": 0, "start": 8, "end": 12, "text": "цена"},
    ]}).json()
    assert marked["marks"][0]["ranges"][0]["text"] == "цена"
    assert client.patch(annotations, json={"action": "add_mark", "ranges": [
        {"phrase": 0, "start": 8, "end": 12, "text": "дата"},
    ]}).status_code == 409
    dismissed = client.patch(annotations, json={"action": "dismiss_finding", "id": finding_id}).json()
    assert dismissed["priorityScore"] == 0 and dismissed["findings"] == []
    assert dismissed["dismissedFindings"][0]["id"] == finding_id
    rerun = client.post(path + "/chat", json={"message": "Повтори разбор", "action": "review"}).json()
    assert rerun["review"]["priorityScore"] == 0
    assert not rerun["review"]["findings"]
    assert model_inputs[-1]["markedForReview"][0][0]["text"] == "цена"
    assert model_inputs[-1]["dismissedErrors"][0]["id"] == finding_id
    mark_id = marked["marks"][0]["id"]
    suggestions = client.post(path + "/chat", json={"message": "Исправь ошибки", "action": "corrections"})
    assert suggestions.json()["review"]["corrections"] == {mark_id: "Сейчас уточню цену после акции."}
    assert model_inputs[-1]["feedbackErrors"] == [
        {"id": mark_id, "at": 2.0, "original": "цена", "problem": "Ошибка отмечена вручную", "replyGroup": "0:1"},
    ]
    refreshed = client.post(path + "/chat", json={"message": "Обнови", "action": "summary", "persistSummary": True})
    assert refreshed.json()["review"]["summary"] == "Новый итог"
    saved = proxy.get(path).json()["review"]
    assert saved["summary"] == "Новый итог" and saved["marks"]
    assert client.patch(annotations, json={"action": "restore_finding", "id": finding_id}).json()["priorityScore"] == 25
    removed = client.patch(annotations, json={"action": "remove_mark", "id": mark_id}).json()
    assert removed["marks"] == [] and removed["corrections"] == {}
    for action, field in [("summary", "summary"), ("feedback", "body"), ("question", "answer")]:
        assert client.post(path + "/chat", json={"message": "Проверь запись", "action": action}).json()[field]
    assert client.put(path, json={"operatorId": operator_id, "subject": "Проверка", "body": "Старый длинный текст",
                                  "mailNote": "Разбор во вложении."}).is_success
    assert client.post(path + "/send").status_code == 422
    assert client.put(path, json={"operatorId": operator_id, "subject": "Проверка", "mailNote": "Разбор во вложении.",
                                  "corrections": {finding_id: "Сейчас уточню полную стоимость."}}).is_success
    report = client.get(path + "/report.pdf")
    assert report.is_success and report.content.startswith(b"%PDF")
    assert client.post(path + "/send").json()["delivery"] == "sent"
    assert client.post(path + "/send").status_code == 409
    assert len(sent) == 1 and sent[0]["body"].startswith("Разбор во вложении.\n\n") and sent[0]["recipient"] == "test@example.com"
    assert "Старый длинный текст" not in sent[0]["body"]
    assert [item["media_type"] for item in sent[0]["attachments"]] == ["application/pdf", "audio/mpeg"]
    assert b64decode(sent[0]["attachments"][0]["data"]).startswith(b"%PDF")
    assert b64decode(sent[0]["attachments"][1]["data"]) == b"ID3\x00"
    outsider = TestClient(app, base_url="https://test")
    assert "test@example.com" not in outsider.get(f"/api/calls/{target}").text


def test_browser_admin_isolated_and_can_send_from_own_mailbox(monkeypatch):
    backend = configure_backend(monkeypatch)
    monkeypatch.delenv("FEEDBACK_SERVICE_URL", raising=False)
    monkeypatch.delenv("FEEDBACK_SERVICE_TOKEN", raising=False)
    app = create_app()
    first = TestClient(app, base_url="https://test")
    second = TestClient(app, base_url="https://test")
    for browser in (first, second):
        access = browser.post("/api/calls/workspace").json()
        assert access["unlocked"] and not access["shared"]
        assert len(browser.get("/api/calls").json()["records"]) == len(recordings.PUBLIC_RECORDING_IDS)
        assert browser.get(f"/api/calls/{PRIVATE_TARGET}").status_code == 404

    upload = first.post("/api/calls", content=b"ID3\x00", headers={
        "Content-Type": "audio/mpeg", "X-Recording-Name": "Sample.mp3", "X-Recording-Duration": "30",
    }).json()
    assert first.get(upload["audio"]).status_code == 200
    assert first.get(upload["audio"], headers={"Range": "bytes=0-1"}).content == b"ID"
    assert second.get(upload["audio"]).status_code == 404
    assert second.get(f"/api/review/calls/{upload['id']}").status_code == 404

    operator = first.post("/api/review/operators/import", json={"csv": "Имя;Email\nОператор;op@example.com"}).json()[0]
    assert second.get("/api/review/operators").json() == []
    path = f"/api/review/calls/{recordings.PUBLIC_RECORDING_IDS[0]}"
    workspace_cookie = first.cookies[recordings.WORKSPACE_COOKIE]
    workspace_id = workspace_cookie.split(".")[0]
    target = recordings.PUBLIC_RECORDING_IDS[0]
    review.persist(lambda state: state.reviews.update({target: review.Review(priorityScore=50)}), workspace_id)
    ranked = first.get("/api/calls").json()["records"]
    assert ranked[0]["id"] == target and ranked[0]["priorityScore"] == 50
    assert {item["id"] for item in ranked} == set(recordings.PUBLIC_RECORDING_IDS)
    assert all(item.get("priorityScore") is None for item in second.get("/api/calls").json()["records"])
    assert first.post("/api/calls/workspace").is_success
    assert first.cookies[recordings.WORKSPACE_COOKIE].split(".")[0] == workspace_cookie.split(".")[0]
    assert first.get(path).json()["requiresMailProfile"]
    assert first.put(path, json={"operatorId": operator["id"], "subject": "Обратная связь", "mailNote": "Текст"}).is_success
    assert second.get(path).json()["review"]["body"] == ""
    assert first.post(path + "/send").status_code == 422
    captured = []

    class SMTP:
        def __init__(self, host, port, **kwargs):
            assert (host, port) == ("smtp.yandex.ru", 465)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def login(self, user, password):
            assert (user, password) == ("team@yandex.ru", "application-password")

        def send_message(self, message):
            captured.append(message)

    monkeypatch.setattr(feedback_service.smtplib, "SMTP_SSL", SMTP)
    mail = {
        "provider": "yandex", "sender": "team@yandex.ru", "name": "Начальник",
        "replyTo": "reply@example.com", "signature": "С уважением", "password": "application-password",
    }
    objects = backend.client.get_object

    def oversize_audio(**kwargs):
        result = objects(**kwargs)
        if kwargs["Key"].endswith(".mp3"):
            result["ContentLength"] = review.MAX_AUDIO_ATTACHMENT + 1
        return result

    monkeypatch.setattr(backend.client, "get_object", oversize_audio)
    oversized = first.post(path + "/send", json={"mail": mail})
    assert oversized.status_code == 413
    assert first.get(path).json()["review"]["delivery"] is None
    assert not captured
    send = first.post(path + "/send", json={"includeAudio": False, "mail": mail})
    assert send.json()["delivery"] == "sent"
    assert captured[0]["To"].addresses[0].addr_spec == "op@example.com"
    assert captured[0]["From"].addresses[0].display_name == "Начальник"
    assert captured[0]["Reply-To"].addresses[0].addr_spec == "reply@example.com"
    assert captured[0].get_body(preferencelist=("plain",)).get_content().strip() == "Текст\n\nС уважением"
    attachments = list(captured[0].iter_attachments())
    assert [part.get_content_type() for part in attachments] == ["application/pdf"]
    assert attachments[0].get_payload(decode=True).startswith(b"%PDF")
    assert CATALOGUE_KEY not in backend.client.catalogues
    assert all(b"application-password" not in contents for _, contents in backend.client.catalogues.values())


def test_demo_annotations_and_test_email_are_scoped_to_browser(monkeypatch):
    configure_backend(monkeypatch)
    monkeypatch.delenv("FEEDBACK_SERVICE_URL", raising=False)
    monkeypatch.delenv("FEEDBACK_SERVICE_TOKEN", raising=False)
    sent = []
    monkeypatch.setattr(review, "deliver_message", sent.append)
    app = create_app()
    client = TestClient(app, base_url="https://test")
    second = TestClient(app, base_url="https://test")
    for browser in (client, second):
        assert browser.post("/api/calls/workspace").json()["unlocked"]
    path = "/api/review/calls/demo"
    initial = client.get(path).json()["review"]
    assert len(initial["findings"]) == 2
    assert initial["demoRecipient"] is None
    finding = initial["findings"][0]
    edited = client.patch(path + "/annotations", json={"action": "dismiss_finding", "id": finding["id"]}).json()
    assert len(edited["findings"]) == 1
    assert edited["priorityScore"] < initial["priorityScore"]
    selected = {"phrase": 0, "start": 0, "end": 12, "text": "Здравствуйте"}
    assert client.patch(path + "/annotations", json={"action": "add_mark", "ranges": [selected]}).is_success
    assert client.get(path).json()["review"]["marks"][0]["ranges"] == [selected]
    assert second.get(path).json()["review"] == initial

    mail = {"mail": {"provider": "yandex", "sender": "sender@yandex.ru", "password": "fake-app-password"}}
    assert client.post(path + "/send", json=mail).status_code == 422
    draft = {"demoRecipient": "test@example.com", "subject": initial["subject"], "body": initial["body"]}
    assert client.put(path, json=draft).is_success
    assert client.post(path + "/send", json=mail).status_code == 422
    mark_id = client.get(path).json()["review"]["marks"][0]["id"]
    draft["corrections"] = {mark_id: "Здравствуйте! Меня зовут Ирина, чем вам помочь?"}
    assert client.put(path, json=draft).is_success
    assert client.post(path + "/send", json=mail).json()["delivery"] == "sent"
    assert sent[0].recipient == "test@example.com" and sent[0].subject == initial["subject"]
    assert [part.media_type for part in sent[0].attachments] == ["application/pdf", "audio/mpeg"]
    assert client.post(path + "/send", json=mail).status_code == 409
    real = f"/api/review/calls/{recordings.PUBLIC_RECORDING_IDS[0]}"
    assert client.put(real, json=draft).status_code == 422


def test_configured_workspace_uses_server_router_and_plain_letter(monkeypatch):
    configure_backend(monkeypatch)
    app = create_app()
    client = TestClient(app, base_url="https://test")
    other = TestClient(app, base_url="https://test")
    workspace = client.post("/api/calls/workspace").json()["workspaceId"]
    other.post("/api/calls/workspace")
    monkeypatch.setenv("SKYNET_GPU_WORKSPACES", workspace)
    monkeypatch.setenv("ROUTERAI_API_KEY", "test-managed-key")
    monkeypatch.delenv("REVIEW_LLM_WORKSPACES", raising=False)
    monkeypatch.delenv("REVIEW_LLM_MODEL", raising=False)
    personal = "Лидия Иванова, улица тестовая 52, +7931334823"
    turn = recordings.PublishedPhrase(at=0, end=3, speaker="Клиент", text=personal,
                                     words=[{"text": "Лидия Иванова", "start_ms": 0, "end_ms": 1000}])
    monkeypatch.setattr(review, "transcript_for_review", lambda *args: [turn])

    def post(url, *, headers, json, **kwargs):
        assert url == "https://routerai.ru/api/v1/chat/completions"
        assert headers["Authorization"] == "Bearer test-managed-key"
        assert json["model"] == "z-ai/glm-5.3-flash"
        sent = json["messages"][-1]["content"]
        assert all(value not in sent for value in ("Лидия", "Иванова", "тестовая", "7931334823", "words"))
        assert all(label in sent for label in ("[ФИО]", "[АДРЕС]", "[НОМЕР ТЕЛЕФОНА]"))
        assert "Лидия" not in json["messages"][1]["content"]
        return Response(200, request=Request("POST", url), json={"choices": [{"message": {"content": dumps({
            "answer": "Готово", "subject": "**Разбор**", "body": "Здравствуйте! *Отчёт во вложении.*",
        })}}]})

    monkeypatch.setattr(review.httpx, "post", post)
    path = "/api/review/calls/demo"
    detail = client.get(path)
    assert detail.json()["aiConfigured"] is True and "test-managed-key" not in detail.text
    assert other.get(path).json()["aiConfigured"] is False
    request = {"action": "feedback", "message": f"Подготовь письмо: {personal}",
               "history": [{"role": "user", "text": "Меня зовут лидия иванова."}]}
    assert other.post(path + "/chat", json=request).status_code == 503
    letter = client.post(path + "/chat", json=request).json()
    assert letter["subject"] == "Разбор" and letter["body"] == "Здравствуйте! Отчёт во вложении."
    assert turn.text == personal
    draft = client.put(path, json={"subject": "**Тема**", "mailNote": "*Сообщение*"}).json()
    assert draft["subject"] == "Тема" and draft["mailNote"] == "Сообщение"


def test_private_transcript_copy_and_recording_deletion_are_scoped(monkeypatch):
    from core.feedback_report import timecode
    from core.web_processing import read_processing, write_processing

    backend = configure_backend(monkeypatch)
    first = TestClient(create_app(), base_url="https://test")
    second = TestClient(create_app(), base_url="https://test")
    scope = first.post("/api/calls/workspace").json()["workspaceId"]
    second.post("/api/calls/workspace")
    shared = recordings.PUBLIC_RECORDING_IDS[0]
    private_text = dumps([{"at": 0, "end": 1, "speaker": "Клиент", "text": "original"}], ensure_ascii=False).encode()
    backend.client.transcripts[f"skynet-ai-hack/features/transcripts/workspaces/{scope}/{shared}.json"] = private_text
    assert first.get(f"/api/calls/{shared}").json()["transcript"][0]["text"] == "original"
    assert second.get(f"/api/calls/{shared}").json()["transcript"][0]["text"] != "original"
    assert first.delete(f"/api/calls/{shared}").status_code == 403

    upload = first.post("/api/calls", headers={"X-Recording-Name": "fixture.mp3", "X-Recording-Duration": "3",
                                             "Content-Type": "audio/mpeg"}, content=b"ID3\x00").json()
    ident = upload["id"]
    path = f"/api/calls/{ident}"
    assert upload["canDelete"] is True
    assert second.delete(path).status_code == 404
    version = write_processing(backend, ident, scope, None, status="analyzing")
    assert first.delete(path).status_code == 409
    write_processing(backend, ident, scope, version, status="ready")
    transcript_key = f"skynet-ai-hack/features/transcripts/workspaces/{scope}/{ident}.json"
    backend.client.transcripts[transcript_key] = private_text
    assert first.put(f"/api/review/calls/{ident}", json={"summary": "fixture"}).is_success
    assert first.delete(path).json() == {"deleted": True}
    assert first.get(path).status_code == 404 and transcript_key not in backend.client.transcripts
    assert read_processing(backend, ident, scope)[0]["status"] == "deleted"
    assert timecode(9.999) == "00:09" and timecode(69.999) == "01:09"
