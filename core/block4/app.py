"""Internal loopback API; all failure responses are content-free and stable."""

import hmac
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .model import ProviderUnavailable, RouterModel
from .store import (
    MissingVersion,
    PinMismatch,
    PolicyStore,
    StaleVersion,
    StorageFailure,
)
from .validation import (
    InvalidData,
    json_object,
    valid_json_tree,
    validate_edit,
    validate_request,
    validate_verdict,
)

Ask = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def create_app(
    directory: Path, ask: Ask | None = None, *, editor_token: str | None = None
) -> FastAPI:
    """Create a standalone app; corrupt storage fails closed during construction."""
    store = PolicyStore(Path(directory))
    model = (
        ask if ask is not None else RouterModel(os.environ.get("ROUTERAI_API_KEY", ""))
    )
    app = FastAPI(title="Block 4 policy service", debug=False)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default validation response may include the original input.
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    @app.exception_handler(StorageFailure)
    async def storage_error(request: Request, exc: StorageFailure):
        return JSONResponse(
            status_code=503, content={"detail": "Policy storage unavailable"}
        )

    @app.exception_handler(MissingVersion)
    async def missing_version(request: Request, exc: MissingVersion):
        return JSONResponse(
            status_code=404, content={"detail": "Policy version unavailable"}
        )

    @app.exception_handler(PinMismatch)
    async def pin_mismatch(request: Request, exc: PinMismatch):
        return JSONResponse(status_code=409, content={"detail": "Policy pin mismatch"})

    @app.exception_handler(StaleVersion)
    async def stale_version(request: Request, exc: StaleVersion):
        return JSONResponse(status_code=409, content={"detail": "Policy base is stale"})

    async def body_for(request: Request, *, feedback: bool) -> dict[str, Any]:
        try:
            body = json_object(await request.body())
            validate_request(body, feedback=feedback)
            return body
        except (InvalidData, RecursionError):
            raise HTTPException(422, "Invalid request") from None

    async def invoke(role: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await model(role, payload)
            valid_json_tree(result)
            if not isinstance(result, dict):
                raise InvalidData("Invalid model response")
            return result
        except ProviderUnavailable:
            raise HTTPException(503, "Model unavailable") from None
        except Exception:
            raise HTTPException(502, "Model request failed") from None

    @app.get("/policy/current")
    async def current() -> dict[str, str]:
        return store.current().wire()

    @app.post("/policy/check")
    async def check(request: Request) -> dict[str, Any]:
        body = await body_for(request, feedback=False)
        call = body["call"]
        policy = store.pinned(
            body["policy_version"],
            call["policy_version"],
            call["policy_prompt"],
            editing=False,
        )
        result = await invoke(
            "checker",
            {
                "call": call,
                "spans": body["spans"],
                "question": body["question"],
                **policy.wire(),
            },
        )
        try:
            return validate_verdict(result, policy.version, policy.rule_list())
        except InvalidData:
            raise HTTPException(502, "Invalid model response") from None

    @app.post("/policy/feedback")
    async def feedback(request: Request) -> dict[str, Any]:
        if not editor_token or not editor_token.strip():
            raise HTTPException(503, "Policy editing unavailable")
        authorization = request.headers.get("authorization", "")
        scheme, separator, supplied = authorization.partition(" ")
        if (
            scheme.lower() != "bearer"
            or not separator
            or not hmac.compare_digest(
                supplied.encode("utf-8"), editor_token.encode("utf-8")
            )
        ):
            raise HTTPException(
                401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"}
            )
        body = await body_for(request, feedback=True)
        call = body["call"]
        policy = store.pinned(
            body["policy_version"],
            call["policy_version"],
            call["policy_prompt"],
            editing=True,
        )
        result = await invoke(
            "editor",
            {
                "call": call,
                "finding": body["finding"],
                "comment": body["comment"],
                **policy.wire(),
            },
        )
        try:
            op, target, text = validate_edit(result, policy.rule_list())
        except InvalidData:
            raise HTTPException(502, "Invalid model response") from None
        changed, updated = store.publish(policy.version, op, target, text)
        return {"changed": changed, **updated.wire()}

    return app


def app_from_env() -> FastAPI:
    """Uvicorn factory; read credentials at construction, never on import."""
    return create_app(
        Path(os.environ.get("BLOCK4_POLICY_DIR", "data/block4")),
        RouterModel(os.environ.get("ROUTERAI_API_KEY", "")),
        editor_token=os.environ.get("BLOCK4_EDITOR_TOKEN"),
    )
