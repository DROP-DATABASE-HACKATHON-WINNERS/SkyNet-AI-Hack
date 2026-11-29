"""Automatic session for the single-user loopback launcher, never a public login."""

import os

from fastapi import APIRouter, HTTPException, Request, Response

from api.recordings import NO_CACHE, access_secret, issue_session, public_recordings_available


def create_router(port: int) -> APIRouter:
    if not 1 <= port <= 65535:
        raise ValueError("Invalid local server port")
    host = f"127.0.0.1:{port}"
    router = APIRouter()

    @router.post("/api/calls/workspace", include_in_schema=False)
    def open_local_workspace(request: Request, response: Response):
        if os.getenv("APP_ENV") != "development" or os.getenv("SKYNET_LOCAL_BROWSER_SESSION") != "1":
            raise HTTPException(403, "Локальная сессия отключена.", headers=NO_CACHE)
        headers = request.headers
        if (
            request.client is None or request.client.host != "127.0.0.1"
            or request.scope.get("scheme") != "http"
            or headers.getlist("host") != [host]
            or headers.getlist("origin") != [f"http://{host}"]
            or headers.getlist("sec-fetch-site") not in ([], ["same-origin"])
            or any(k in {"authorization", "forwarded", "x-real-ip"} or k.startswith("x-forwarded-") for k in headers)
        ):
            raise HTTPException(403, "Доступно только из локального приложения.", headers=NO_CACHE)
        secret = access_secret()
        if not secret:
            raise HTTPException(503, "Рабочее пространство не настроено.", headers=NO_CACHE)
        issue_session(response, secret, secure=False)
        return {"configured": True, "unlocked": True, "publicAvailable": public_recordings_available(), "workspaceId": "local"}

    return router
