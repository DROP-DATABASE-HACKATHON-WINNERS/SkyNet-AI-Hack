"""Authenticated, bounded multipart entry point to the emotion stage."""

import hmac
import json
import os
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from core.block2 import service
from core.block2.errors import Busy, InvalidInput, NotConfigured, UpstreamFailure

router = APIRouter(prefix="/api/block2", tags=["Эмоции"])
_slot = Lock()
_max_body = 32 * 1024**2
_form = {
    "type": "object",
    "required": ["audio", "transcript"],
    "properties": {
        "audio": {"type": "string", "format": "binary", "description": "MP3 or WAV"},
        "transcript": {
            "type": "string",
            "description": "Block 1 ready JSON object or array of timestamped utterances",
        },
        "layout": {
            "type": "string",
            "enum": ["mixed", "operator_customer"],
            "default": "mixed",
        },
    },
}


@router.post(
    "/analyze",
    dependencies=[Depends(HTTPBearer(scheme_name="Block2Bearer", auto_error=False))],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"multipart/form-data": {"schema": _form}},
        }
    },
)
async def analyze(request: Request):
    """Return scored segments; requires a service Bearer token. No repeated ASR."""
    secret = os.getenv("BLOCK2_SERVICE_TOKEN", "").strip()
    if not secret:
        raise HTTPException(503, "Block 2 is not configured")
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        key.encode(), secret.encode()
    ):
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})
    if not _slot.acquire(blocking=False):
        raise HTTPException(429, "Block 2 is processing another call")
    try:
        length = 0

        async def bounded_receive():
            nonlocal length
            msg = await request.receive()
            length += len(msg.get("body", b""))
            if length > _max_body:
                raise HTTPException(413, "Request exceeds 32 MiB")
            return msg

        bounded = Request(request.scope, bounded_receive)
        async with bounded.form(
            max_files=1, max_fields=2, max_part_size=512 * 1024
        ) as form:
            if len(form.multi_items()) != len(form) or set(form) - {
                "audio",
                "transcript",
                "layout",
            }:
                raise HTTPException(422, "Duplicate or unexpected form field")
            audio, transcript = form.get("audio"), form.get("transcript")
            layout = form.get("layout", "mixed")
            if (
                not isinstance(audio, UploadFile)
                or not isinstance(transcript, str)
                or not isinstance(layout, str)
            ):
                raise HTTPException(422, "Expected audio file and transcript JSON")
            try:
                rows = json.loads(transcript)
            except (ValueError, RecursionError):
                raise HTTPException(422, "Invalid transcript JSON") from None
            payload = await audio.read()
        return await run_in_threadpool(service.analyze, payload, rows, layout)
    except InvalidInput as exc:
        raise HTTPException(422, str(exc)) from None
    except NotConfigured:
        raise HTTPException(503, "Block 2 configuration unavailable") from None
    except Busy:
        raise HTTPException(429, "Block 2 resource or budget limit") from None
    except UpstreamFailure:
        raise HTTPException(
            502, "Emotion model unavailable or invalid model response"
        ) from None
    finally:
        _slot.release()
