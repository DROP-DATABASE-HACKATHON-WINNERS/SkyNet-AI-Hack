"""Synthetic S3 boundary and public-API assertions for FINAL_SPEC v1.1 D1–8."""

import copy
import io
import json
import re
import socket
import threading
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import uuid4

from botocore.exceptions import ClientError

ROOT_PREFIX = "skynet-ai-hack/raw/recordings/"
AUDIO = b"ID3\x04\x00\x00" + bytes(range(256)) * 4
ACCESS_CODE = "synthetic-final-qa-access-code-only"
STAGES = ["asr", "emotions", "analysis", "summary", "feedback"]


def no_network(monkeypatch):
    """Fail closed: HTTP is in-process, only private libpq PG may use TCP."""
    original = socket.socket.connect
    original_ex = socket.socket.connect_ex
    original_pair = socket.socketpair
    local = threading.local()

    def permitted(address):
        return (
            not isinstance(address, tuple)
            or address[:2] == ("127.0.0.1", 55437)
            or (
                getattr(local, "creating_pair", False)
                and address[0] in ("127.0.0.1", "::1")
            )
        )

    def connect(sock, address):
        if not permitted(address):
            raise AssertionError(
                "Automated QA forbids network outside private PostgreSQL"
            )
        return original(sock, address)

    def connect_ex(sock, address):
        if not permitted(address):
            raise AssertionError(
                "Automated QA forbids network outside private PostgreSQL"
            )
        return original_ex(sock, address)

    def socketpair(*args, **kwargs):
        # CPython on Windows implements the event-loop self-pipe using a local
        # socket pair. Permit only this stdlib call, never arbitrary loopback IO.
        local.creating_pair = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            local.creating_pair = False

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "socketpair", socketpair)


class Body(io.BytesIO):
    def iter_chunks(self, chunk_size=65536):
        while chunk := self.read(chunk_size):
            yield chunk


class MemoryS3:
    """Small boto-compatible double; production HTTP and worker use this boundary."""

    bucket = "team-datasets"  # Public allowlist requires this name; never real S3.

    def __init__(self):
        self.client = self
        self.objects = {}
        self.calls = []
        self.copy_sources = []
        self.fail = None
        self.lock = threading.RLock()

    def _request(self, operation, bucket, key=None):
        assert bucket == self.bucket
        self.calls.append((operation, key))
        if self.fail and self.fail(operation, key):
            raise ClientError(
                {
                    "Error": {
                        "Code": "ServiceUnavailable",
                        "Message": "synthetic failure",
                    }
                },
                operation,
            )

    def seed(self, recording_id, metadata=None, body=AUDIO):
        key = f"{ROOT_PREFIX}{recording_id}.mp3"
        self.objects[key] = {
            "body": body,
            "Metadata": {
                "name": quote("Синтетический звонок.mp3"),
                "duration": "12.5",
                **(metadata or {}),
            },
            "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "ContentType": "audio/mpeg",
        }
        return key

    def put_object(
        self, *, Bucket, Key, Body, Metadata=None, ContentType=None, **kwargs
    ):
        with self.lock:
            self._request("put", Bucket, Key)
            body = Body.read() if hasattr(Body, "read") else Body
            assert isinstance(body, bytes)
            if "ContentLength" in kwargs:
                assert kwargs["ContentLength"] == len(body)
            self.objects[Key] = {
                "body": body,
                "Metadata": dict(Metadata or {}),
                "LastModified": datetime.now(timezone.utc),
                "ContentType": ContentType or "application/octet-stream",
            }
            return {"ETag": '"synthetic-etag"'}

    def head_object(self, *, Bucket, Key, **kwargs):
        with self.lock:
            self._request("head", Bucket, Key)
            if Key not in self.objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject")
            obj = self.objects[Key]
            return {
                "Metadata": dict(obj["Metadata"]),
                "LastModified": obj["LastModified"],
                "ContentLength": len(obj["body"]),
                "ContentType": obj["ContentType"],
            }

    def get_object(self, *, Bucket, Key, Range=None, **kwargs):
        with self.lock:
            self._request("get", Bucket, Key)
            if Key not in self.objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            obj = self.objects[Key]
            body = obj["body"]
            result = {
                "Metadata": dict(obj["Metadata"]),
                "ContentType": obj["ContentType"],
            }
            if Range:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", Range)
                assert match, f"Invalid Range reached S3: {Range}"
                left, right = match.groups()
                start = int(left) if left else max(0, len(body) - int(right))
                end = (
                    min(int(right), len(body) - 1) if left and right else len(body) - 1
                )
                if start >= len(body) or end < start or (not left and int(right) == 0):
                    raise ClientError(
                        {
                            "Error": {"Code": "InvalidRange"},
                            "ResponseMetadata": {
                                "HTTPHeaders": {"content-range": f"bytes */{len(body)}"}
                            },
                        },
                        "GetObject",
                    )
                result["ContentRange"] = f"bytes {start}-{end}/{len(body)}"
                body = body[start : end + 1]
            return {**result, "Body": Body(body), "ContentLength": len(body)}

    def list_objects_v2(
        self, *, Bucket, Prefix, MaxKeys=1000, ContinuationToken=None, **kwargs
    ):
        with self.lock:
            self._request("list", Bucket, Prefix)
            keys = sorted(k for k in self.objects if k.startswith(Prefix))
            offset = int(ContinuationToken or "0")
            chosen = keys[offset : offset + MaxKeys]
            more = offset + MaxKeys < len(keys)
            return {
                "Contents": [
                    {"Key": k, "Size": len(self.objects[k]["body"])} for k in chosen
                ],
                "IsTruncated": more,
                **({"NextContinuationToken": str(offset + MaxKeys)} if more else {}),
            }

    def delete_object(self, *, Bucket, Key, **kwargs):
        self._request("delete", Bucket, Key)
        self.objects.pop(Key, None)

    def copy_object(self, *, Bucket, Key, CopySource, **kwargs):
        with self.lock:
            self._request("copy", Bucket, Key)
            source = (
                CopySource["Key"]
                if isinstance(CopySource, dict)
                else CopySource.removeprefix(f"{self.bucket}/")
            )
            self.copy_sources.append(source)
            if source not in self.objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "CopyObject")
            self.objects[Key] = copy.deepcopy(self.objects[source])
            return {"CopyObjectResult": {"ETag": '"synthetic-etag"'}}

    def snapshot(self):
        return copy.deepcopy(self.objects)


def assert_status(response, expected):
    assert response.status_code == expected, (
        f"{response.request.method} {response.request.url.path}: expected {expected}, "
        f"got {response.status_code}: {response.text[:1200]}"
    )
    result = response.json()
    if expected >= 400:
        assert isinstance(result, dict) and "detail" in result, (
            "Errors use FastAPI detail JSON"
        )
    return result


def workspace(client, recording_id):
    state = assert_status(client.get(f"/api/calls/{recording_id}/workspace"), 200)
    assert type(state.get("revision")) is int and state["revision"] >= 0
    assert all(
        isinstance(state.get(k), list) for k in ("messages", "actions", "decisions")
    )
    assert "result" in state
    for message in state["messages"]:
        assert isinstance(message["id"], str)
        assert message["role"] in ("user", "assistant")
        assert isinstance(message["text"], str)
        assert "operatorId" in message and "operatorName" in message
        assert message["operatorId"] is None or isinstance(message["operatorId"], str)
        assert message["operatorName"] is None or isinstance(
            message["operatorName"], str
        )
    for action in state["actions"]:
        assert isinstance(action["id"], str)
        assert action["kind"] in ("rerun", "policy")
        assert action["status"] in ("pending", "running", "succeeded", "failed")
        assert action["stage"] in (STAGES if action["kind"] == "rerun" else ["policy"])
    for decision in state["decisions"]:
        assert isinstance(decision["findingId"], str)
        assert decision["decision"] in ("accept", "edit", "reject")
        assert type(decision["resultVersion"]) is int
        assert decision["text"] is None or isinstance(decision["text"], str)
    if state["result"] is not None:
        result = state["result"]
        assert type(result["version"]) is int
        assert isinstance(result["summary"], str)
        assert isinstance(result["feedback"], str)
        assert isinstance(result["segments"], list)
        assert isinstance(result["findings"], list)
        ids = set()
        for segment in result["segments"]:
            assert isinstance(segment["id"], str)
            assert isinstance(segment["speaker"], str)
            assert isinstance(segment["text"], str)
            assert segment["startMs"] is None or type(segment["startMs"]) in (
                float,
                int,
            )
            ids.add(segment["id"])
        for finding in result["findings"]:
            assert isinstance(finding["id"], str)
            assert isinstance(finding["text"], str)
            assert isinstance(finding["recommendation"], str)
            assert finding["segmentIds"] and set(finding["segmentIds"]) <= ids
    return state


def upload(client, *, operator_id=None, name="Анна", title="Проверка.mp3", extra=None):
    headers = {
        "Content-Type": "audio/mpeg",
        "X-Recording-Name": quote(title),
        "X-Recording-Duration": "12.5",
    }
    if operator_id is not None:
        headers.update({"X-Operator-Id": operator_id, "X-Operator-Name": quote(name)})
    headers.update(extra or {})
    return client.post("/api/calls", headers=headers, content=AUDIO)


def chat(client, recording_id, revision, text="Повтори распознавание", **extra):
    payload = {
        "text": text,
        "requestId": uuid4().hex,
        "expectedRevision": revision,
        **extra,
    }
    return client.post(f"/api/calls/{recording_id}/workspace/chat", json=payload)


def decide(client, recording_id, state, finding_id, decision, **extra):
    return client.post(
        f"/api/calls/{recording_id}/workspace/decision",
        json={
            "findingId": finding_id,
            "decision": decision,
            "requestId": uuid4().hex,
            "expectedRevision": state["revision"],
            **extra,
        },
    )


def reruns(state):
    return [a for a in state["actions"] if a["kind"] == "rerun"]


def database_rows(connect, *, schemas=None):
    """Read-only snapshots allow no-write/independent-call assertions without ORM coupling."""
    from psycopg import sql

    with connect() as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname NOT IN ('pg_catalog','information_schema') "
            "AND schemaname NOT LIKE 'pg_toast%' ORDER BY 1,2"
        ).fetchall()
        result = {}
        for schema, table in tables:
            if schemas is not None and schema not in schemas:
                continue
            rows = conn.execute(
                sql.SQL("SELECT row_to_json(t)::text FROM {}.{} t").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            ).fetchall()
            result[f"{schema}.{table}"] = sorted(row[0] for row in rows)
        return result


def json_payloads(s3):
    payloads = []
    for key, obj in s3.objects.items():
        if not key.endswith(".mp3"):
            try:
                payloads.append((key, json.loads(obj["body"])))
            except (ValueError, UnicodeDecodeError):
                pass
    return payloads
