"""Offline acceptance of the opt-in, launcher-only browser session bridge.

Contract assumption: SKYNET_LOCAL_BROWSER_SESSION=1 opts in, APP_ENV=development.
No launcher execution, private runtime files, PostgreSQL or storage requests.
"""

import importlib
import importlib.util
import os
from http.cookies import SimpleCookie

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from tests.support import ACCESS_CODE, MemoryS3, no_network

PORT = 43189
ORIGIN = f"http://127.0.0.1:{PORT}"
PATH = "/api/calls/workspace"
ENABLE = "SKYNET_LOCAL_BROWSER_SESSION"


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch):
    """Override conftest's PG fixture and use only synthetic configuration."""
    monkeypatch.setattr(os, "environ", {
        ENABLE: "1",
        "APP_ENV": "development",
        "S3_ENDPOINT": "http://storage.invalid",
        "S3_ACCESS_KEY": "synthetic-only",
        "S3_SECRET_KEY": "synthetic-only",
        "S3_BUCKET": "team-datasets",
        "RECORDINGS_ACCESS_TOKEN": ACCESS_CODE,
        "AWS_EC2_METADATA_DISABLED": "true",
        "TELEGRAM_BOT_TOKEN": "",
        "S3_ARTIFACT_KEY": "",
    })
    no_network(monkeypatch)
    import psycopg
    from api import recordings

    def deny_database(*args, **kwargs):
        raise AssertionError("Browser session tests must not connect to PostgreSQL")

    monkeypatch.setattr(psycopg, "connect", deny_database)
    backend = MemoryS3()
    monkeypatch.setattr(recordings, "storage", lambda: backend)
    yield
    assert not backend.calls, "Session bootstrap must not access storage objects"


def local_app():
    assert importlib.util.find_spec("api.local_session") is not None, (
        "Missing public entrypoint api.local_session.create_router(port)"
    )
    factory = getattr(importlib.import_module("api.local_session"), "create_router", None)
    assert callable(factory), "Missing public callable create_router(port)"
    router = factory(PORT)
    assert router is None or isinstance(router, APIRouter)
    from api.recordings import router as recordings_router

    app = FastAPI()
    if router is not None:
        app.include_router(router)
    app.include_router(recordings_router)
    return app, router


def browser(app, peer="127.0.0.1"):
    return TestClient(app, base_url=ORIGIN, client=(peer, 32123))


def assert_no_grant(response):
    assert "set-cookie" not in response.headers
    assert ACCESS_CODE not in response.text
    assert ACCESS_CODE not in str(response.headers)


@pytest.mark.parametrize("fetch_site", [None, "same-origin"])
def test_same_origin_bootstrap_issues_existing_private_cookie(fetch_site):
    app, router = local_app()
    assert router is not None, "Configured opt-in must expose the local router"
    headers = {"Origin": ORIGIN}
    if fetch_site is not None:
        headers["Sec-Fetch-Site"] = fetch_site
    with browser(app) as client:
        assert client.get("/api/calls/access").json()["unlocked"] is False
        response = client.post(PATH, headers=headers)
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        from api.recordings import COOKIE, SESSION_SECONDS, signature

        cookies = SimpleCookie()
        cookies.load(response.headers["set-cookie"])
        assert set(cookies) == {COOKIE}
        cookie = cookies[COOKIE]
        assert cookie["httponly"] and cookie["samesite"].lower() == "strict"
        assert cookie["path"] == "/api/calls" and not cookie["domain"]
        assert not cookie["secure"], "Loopback HTTP cookie must be usable"
        assert int(cookie["max-age"]) == SESSION_SECONDS
        expires, tag = cookie.value.split(".")
        assert tag == signature(ACCESS_CODE, expires)
        assert ACCESS_CODE not in response.text
        assert ACCESS_CODE not in str(response.headers)
        access = client.get("/api/calls/access")
        assert access.status_code == 200
        assert access.json()["configured"] is True
        assert access.json()["unlocked"] is True
        assert "no-store" in access.headers["cache-control"]


@pytest.mark.parametrize(
    "changes",
    [
        {"Origin": None},
        {"Origin": "null"},
        {"Origin": "https://127.0.0.1:43189"},
        {"Origin": "http://127.0.0.1:43190"},
        {"Host": "localhost:43189"},
        {"Host": "127.0.0.1:43190"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Forwarded": "for=127.0.0.1;host=127.0.0.1:43189;proto=http"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Forwarded-Host": "127.0.0.1:43189"},
        {"X-Forwarded-Proto": "http"},
        {"Authorization": "Bearer synthetic-untrusted"},
    ],
    ids=[
        "missing-origin", "opaque-origin", "wrong-scheme", "wrong-origin-port",
        "wrong-host", "wrong-host-port", "same-site", "cross-site", "forwarded",
        "forwarded-for", "forwarded-host", "forwarded-proto", "credentials",
    ],
)
def test_untrusted_browser_request_cannot_issue_cookie(changes):
    app, router = local_app()
    assert router is not None
    headers = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
    headers.update(changes)
    headers = {key: value for key, value in headers.items() if value is not None}
    with browser(app) as client:
        response = client.post(PATH, headers=headers)
        assert response.status_code == 403
        assert_no_grant(response)
        assert client.get("/api/calls/access").json()["unlocked"] is False


def test_remote_socket_peer_cannot_spoof_local_browser_headers():
    app, router = local_app()
    assert router is not None
    with browser(app, peer="192.0.2.9") as client:
        response = client.post(PATH, headers={"Origin": ORIGIN})
        assert response.status_code == 403
        assert_no_grant(response)


@pytest.mark.parametrize(
    ("setting", "value"),
    [(ENABLE, None), (ENABLE, "0"), ("APP_ENV", "production")]
    + [(name, None) for name in (
        "S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET",
        "RECORDINGS_ACCESS_TOKEN",
    )]
    + [("RECORDINGS_ACCESS_TOKEN", "too-short")],
)
def test_disabled_or_unconfigured_bridge_fails_closed(monkeypatch, setting, value):
    if value is None:
        monkeypatch.delenv(setting, raising=False)
    else:
        monkeypatch.setenv(setting, value)
    app, _ = local_app()
    with browser(app) as client:
        response = client.post(PATH, headers={"Origin": ORIGIN})
        # Factory omission and explicit denial both satisfy fail-closed behavior.
        assert response.status_code in {403, 404, 405, 503}
        assert_no_grant(response)
        assert client.get("/api/calls/access").json()["unlocked"] is False


def test_default_api_does_not_mount_local_browser_bridge():
    from api.main import create_app

    app = create_app()
    assert not any(
        getattr(route, "path", None) == PATH
        and "POST" in (getattr(route, "methods", None) or set())
        for route in app.routes
    )
    with browser(app) as client:
        response = client.post(PATH, headers={"Origin": ORIGIN})
        assert response.status_code in {404, 405}
        assert_no_grant(response)
