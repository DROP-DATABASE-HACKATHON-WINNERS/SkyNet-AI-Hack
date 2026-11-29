"""Private workspace routes. Even the public sample recordings require access here."""

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from api import recordings
from core import workspace_store as store

NO_CACHE = recordings.NO_CACHE
MAX_RESULT_BYTES = 16 * 1024 * 1024
Stage = Literal["asr", "emotions", "analysis", "summary", "feedback"]
RequestId = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100),
]
ChatText = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=4000
    ),
]
FindingId = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200),
]


class WorkspaceRoute(APIRoute):
    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def protected(request: Request) -> Response:
            try:
                # Run before body parsing/validation, also on public sample IDs.
                recordings.require_access(request)
                response = await handler(request)
            except RequestValidationError:
                # Never reflect raw request bodies/identities in error details.
                response = JSONResponse(
                    {"detail": "Некорректный запрос рабочей области."}, status_code=422
                )
            except HTTPException as error:
                response = JSONResponse(
                    {"detail": error.detail},
                    status_code=error.status_code,
                    headers=error.headers,
                )
            except store.WorkspaceError as error:
                response = JSONResponse(
                    {"detail": error.detail}, status_code=error.status
                )
            except Exception:
                response = JSONResponse(
                    {"detail": "Рабочая область временно недоступна."}, status_code=503
                )
            response.headers.update(NO_CACHE)
            return response

        return protected


router = APIRouter(prefix="/api/calls", tags=["workspace"], route_class=WorkspaceRoute)


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: RequestId
    expectedRevision: int = Field(ge=0, strict=True)


class ChatRequest(Mutation):
    text: ChatText
    stage: Stage | None = None


class DecisionRequest(Mutation):
    findingId: FindingId
    decision: Literal["accept", "edit", "reject"]
    text: (
        Annotated[
            str, StringConstraints(strict=True, strip_whitespace=True, max_length=4000)
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def nonblank_edit(self) -> "DecisionRequest":
        if self.decision == "edit" and not self.text:
            raise ValueError("Для исправления нужен непустой текст.")
        return self


def head(backend: Any, recording_id: str) -> dict[str, Any]:
    try:
        return backend.client.head_object(
            Bucket=backend.bucket, Key=recordings.object_key(recording_id)
        )
    except (BotoCoreError, ClientError) as error:
        raise recordings.s3_error(error) from error


def context(recording_id: str) -> tuple[Any, dict[str, Any]]:
    backend = recordings.storage()
    return backend, head(backend, recording_id)


def result_loader(backend: Any) -> store.ResultLoader:
    def load(key: str) -> dict[str, Any]:
        response = backend.client.get_object(Bucket=backend.bucket, Key=key)
        body = response["Body"]
        try:
            raw = body.read(MAX_RESULT_BYTES + 1)
        finally:
            body.close()
        if len(raw) > MAX_RESULT_BYTES:
            raise ValueError("Result artifact exceeds limit")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Invalid result artifact")
        return value

    return load


def existing_assigned(operator_id: str | None = None) -> list[dict[str, Any]]:
    backend = recordings.storage()
    rows = []
    for row in store.assigned_recordings(operator_id):
        try:
            head(backend, row["id"])
        except HTTPException as error:
            if error.status_code == 404:
                continue
            raise
        rows.append(row)
    return rows


@router.get("/workspace/folders")
def folders() -> dict[str, Any]:
    groups: dict[str, dict[str, Any]] = {}
    for row in existing_assigned():
        item = groups.setdefault(
            row["operator_id"],
            {
                "operatorId": row["operator_id"],
                "operatorName": row["operator_name"],
                "count": 0,
            },
        )
        item["count"] += 1
    return {"folders": list(groups.values())}


@router.get("/workspace/folders/{operator_id}")
def folder(operator_id: str) -> dict[str, Any]:
    if not store.OPERATOR_ID.fullmatch(operator_id):
        raise HTTPException(
            422, "Некорректный идентификатор оператора.", headers=NO_CACHE
        )
    return {
        "records": [
            {"id": row["id"], "title": row["title"]}
            for row in existing_assigned(operator_id)
        ]
    }


@router.get("/{recording_id}/workspace")
def get_workspace(recording_id: str) -> dict[str, Any]:
    backend, details = context(recording_id)
    return store.get_workspace(recording_id, details, result_loader(backend))


@router.post("/{recording_id}/workspace/chat")
def chat(payload: ChatRequest, recording_id: str) -> dict[str, Any]:
    backend, details = context(recording_id)
    return store.mutate(
        recording_id, details, "chat", payload.model_dump(), result_loader(backend)
    )


@router.post("/{recording_id}/workspace/decision")
def decision(payload: DecisionRequest, recording_id: str) -> dict[str, Any]:
    backend, details = context(recording_id)
    return store.mutate(
        recording_id, details, "decision", payload.model_dump(), result_loader(backend)
    )
