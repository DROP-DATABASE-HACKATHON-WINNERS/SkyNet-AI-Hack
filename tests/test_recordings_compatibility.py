"""D5/D7: real HTTP upload/session/journal/ranges remain backward compatible."""

from urllib.parse import quote

import pytest

from tests.support import ACCESS_CODE, AUDIO, ROOT_PREFIX, assert_status, upload


def test_legacy_raw_upload_and_exact_audio_roundtrip(client, s3):
    record = assert_status(upload(client, title="Старый клиент.mp3"), 201)
    assert record["title"] == "Старый клиент"
    assert record["fileName"] == "Старый клиент.mp3"
    assert record["duration"] == 12.5
    assert record["audio"] == f"/api/calls/{record['id']}/audio"
    assert (
        assert_status(client.get(f"/api/calls/{record['id']}"), 200)["id"]
        == record["id"]
    )
    audio = client.get(record["audio"])
    assert audio.status_code == 200 and audio.content == AUDIO
    assert audio.headers["accept-ranges"] == "bytes"
    assert "no-store" in audio.headers["cache-control"]
    assert s3.objects[f"{ROOT_PREFIX}{record['id']}.mp3"]["body"] == AUDIO


@pytest.mark.parametrize(
    ("value", "slice_", "content_range"),
    [
        ("bytes=0-3", slice(0, 4), f"bytes 0-3/{len(AUDIO)}"),
        ("bytes=12-", slice(12, None), f"bytes 12-{len(AUDIO) - 1}/{len(AUDIO)}"),
        (
            "bytes=-7",
            slice(-7, None),
            f"bytes {len(AUDIO) - 7}-{len(AUDIO) - 1}/{len(AUDIO)}",
        ),
    ],
)
def test_single_byte_ranges(client, recording, value, slice_, content_range):
    response = client.get(f"/api/calls/{recording}/audio", headers={"Range": value})
    assert response.status_code == 206
    assert response.content == AUDIO[slice_]
    assert response.headers["content-range"] == content_range
    assert int(response.headers["content-length"]) == len(response.content)


@pytest.mark.parametrize(
    "value", ["bytes=999999-", "bytes=9-2", "bytes=0-1,4-6", "items=0-2", "bytes=-0"]
)
def test_unsatisfiable_or_multiple_ranges(client, recording, value):
    assert_status(
        client.get(f"/api/calls/{recording}/audio", headers={"Range": value}), 416
    )


def test_session_cookie_is_private_scoped_and_invalid_code_does_not_unlock(anonymous):
    assert_status(anonymous.post("/api/calls/session", json={"code": "wrong"}), 401)
    assert not assert_status(anonymous.get("/api/calls/access"), 200)["unlocked"]
    response = anonymous.post("/api/calls/session", json={"code": ACCESS_CODE})
    assert_status(response, 200)
    cookie = response.headers["set-cookie"].lower()
    assert (
        "httponly" in cookie
        and "samesite=strict" in cookie
        and "path=/api/calls" in cookie
    )
    assert ACCESS_CODE not in cookie


def test_https_cookie_is_secure(app):
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="https://testserver") as secure:
        response = secure.post("/api/calls/session", json={"code": ACCESS_CODE})
        assert_status(response, 200)
        assert "secure" in response.headers["set-cookie"].lower()


def test_private_audio_and_upload_require_session(anonymous, client, recording):
    assert_status(anonymous.get(f"/api/calls/{recording}"), 401)
    assert_status(anonymous.get(f"/api/calls/{recording}/audio"), 401)
    assert_status(upload(anonymous), 401)


def test_public_allowlist_only_and_no_private_assignment_leak(anonymous, s3):
    from api.recordings import PUBLIC_RECORDING_IDS

    for recording_id in PUBLIC_RECORDING_IDS:
        s3.seed(
            recording_id,
            {"operator-id": "secret-owner", "operator-name": quote("Секретное имя")},
        )
    private_id = "8111111111111-" + "a" * 32
    s3.seed(private_id)
    page = assert_status(anonymous.get("/api/calls"), 200)
    assert {r["id"] for r in page["records"]} == set(PUBLIC_RECORDING_IDS)
    assert page["cursor"] is None
    for recording_id in PUBLIC_RECORDING_IDS:
        descriptor = anonymous.get(f"/api/calls/{recording_id}")
        assert_status(descriptor, 200)
        assert (
            "secret-owner" not in descriptor.text
            and "Секретное имя" not in descriptor.text
        )
        assert (
            "operatorName" not in descriptor.json()
            and "messages" not in descriptor.json()
        )
        audio = anonymous.get(
            f"/api/calls/{recording_id}/audio", headers={"Range": "bytes=0-3"}
        )
        assert audio.status_code == 206 and audio.content == AUDIO[:4]
    assert_status(anonymous.get(f"/api/calls/{private_id}/audio"), 401)
    assert_status(anonymous.get("/api/calls?cursor=50"), 401)


def test_cursor_journal_keeps_unindexed_legacy_on_later_pages(client, s3):
    expected = set()
    for index in range(57):
        recording_id = f"{8000000000000 + index:013d}-{index:032x}"
        expected.add(recording_id)
        s3.seed(recording_id)
    seen = []
    cursor = None
    for _ in range(3):
        response = client.get("/api/calls", params={"cursor": cursor} if cursor else {})
        page = assert_status(response, 200)
        seen.extend(record["id"] for record in page["records"])
        cursor = page["cursor"]
        if cursor is None:
            break
    assert cursor is None
    assert len(seen) == 57 and set(seen) == expected


@pytest.mark.parametrize(
    ("extra", "body", "status"),
    [
        ({"Content-Type": "audio/wav"}, AUDIO, 415),
        ({"X-Recording-Duration": "0"}, AUDIO, 422),
        ({"X-Recording-Name": "wrong.wav"}, AUDIO, 422),
        ({}, b"not an mp3", 422),
    ],
)
def test_invalid_legacy_upload_never_puts_s3(client, s3, extra, body, status):
    headers = {
        "Content-Type": "audio/mpeg",
        "X-Recording-Name": "test.mp3",
        "X-Recording-Duration": "3",
        **extra,
    }
    assert_status(client.post("/api/calls", content=body, headers=headers), status)
    assert not s3.objects


def test_s3_failure_is_sanitized_and_does_not_report_upload_success(client, s3):
    s3.fail = lambda operation, key: operation == "put"
    response = upload(client)
    assert_status(response, 502)
    assert not s3.objects
    assert (
        "synthetic-only" not in response.text
        and "forbidden.invalid" not in response.text
    )
