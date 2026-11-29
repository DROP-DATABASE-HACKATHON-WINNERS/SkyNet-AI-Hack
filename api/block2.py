"""Authenticated, bounded multipart entry point to the emotion stage."""

import hmac
import ipaddress
import json
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from core.block2 import service
from core.block2.contracts import MAX_TRANSCRIPT_BYTES, service_token
from core.block2.errors import Busy, InvalidInput, NotConfigured, UpstreamFailure

router = APIRouter(prefix="/api/block2", tags=["Эмоции"])
_slot = Lock()
_max_body = 35 * 1024**2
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
    # This route is private even if accidentally mounted on the public app.
    # The dedicated entrypoint disables forwarded-header trust as well.
    try:
        local = (
            request.client is not None
            and ipaddress.ip_address(request.client.host).is_loopback
        )
    except ValueError:
        local = False
    if not local:
        raise HTTPException(403, "Loopback clients only")
    try:
        secret = service_token()
    except NotConfigured:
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
                raise HTTPException(413, "Request exceeds 35 MiB")
            return msg

        bounded = Request(request.scope, bounded_receive)
        async with bounded.form(
            max_files=1, max_fields=2, max_part_size=MAX_TRANSCRIPT_BYTES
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
            if not 0 < len(payload) <= 30 * 1024**2:
                raise HTTPException(413, "Audio exceeds 30 MiB or is empty")
            if len(transcript.encode("utf-8")) > MAX_TRANSCRIPT_BYTES:
                raise HTTPException(413, "Transcript exceeds 4 MiB")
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
