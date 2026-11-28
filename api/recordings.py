import hashlib
import hmac
import math
import os
import re
import time
from functools import lru_cache
from tempfile import SpooledTemporaryFile
from urllib.parse import quote, unquote
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from core.connectors import S3Connector

router = APIRouter(prefix="/api/calls", tags=["recordings"])
PREFIX = "skynet-ai-hack/raw/recordings/"
MAX_BYTES = 30 * 1024**2
SESSION_SECONDS = 12 * 60 * 60
COOKIE = "skynet_recordings"
ID_PATTERN = re.compile(r"[0-9]{13}-[0-9a-f]{32}")
RANGE_PATTERN = re.compile(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)")
NO_CACHE = {"Cache-Control": "private, no-store"}


class AccessRequest(BaseModel):
    code: str = Field(min_length=1, max_length=512)


def access_secret() -> str:
    secret = os.getenv("RECORDINGS_ACCESS_TOKEN", "").strip()
    required = ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET")
    return secret if len(secret) >= 24 and all(os.getenv(name, "").strip() for name in required) else ""


def signature(secret: str, expires: str) -> str:
    return hmac.new(secret.encode(), f"skynet-recordings:{expires}".encode(), hashlib.sha256).hexdigest()


def unlocked(request: Request, secret: str) -> bool:
    expires, _, tag = request.cookies.get(COOKIE, "").partition(".")
    return bool(secret and re.fullmatch(r"[0-9]{1,12}", expires) and int(expires) > time.time()
                and re.fullmatch(r"[0-9a-f]{64}", tag) and hmac.compare_digest(tag, signature(secret, expires)))


def require_access(request: Request) -> None:
    secret = access_secret()
    if not secret:
        raise HTTPException(503, "Хранилище записей ещё не настроено.", headers=NO_CACHE)
    if not unlocked(request, secret):
        raise HTTPException(401, "Откройте доступ к журналу записей.", headers=NO_CACHE)


@lru_cache(maxsize=1)
def storage() -> S3Connector:
    return S3Connector()


def object_key(recording_id: str) -> str:
    if not ID_PATTERN.fullmatch(recording_id):
        raise HTTPException(404, "Запись не найдена.", headers=NO_CACHE)
    return f"{PREFIX}{recording_id}.mp3"


def s3_error(error: BotoCoreError | ClientError) -> HTTPException:
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code")
        if code in {"NoSuchKey", "404", "NotFound"}:
            return HTTPException(404, "Запись не найдена.", headers=NO_CACHE)
        if code in {"InvalidRange", "416", "RequestedRangeNotSatisfiable"}:
            headers = error.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
            return HTTPException(416, "Недопустимый диапазон.", headers={**NO_CACHE, **(
                {"Content-Range": headers["content-range"]} if "content-range" in headers else {}
            )})
    return HTTPException(502, "Хранилище записей временно недоступно.", headers=NO_CACHE)


def descriptor(recording_id: str, details: dict) -> dict:
    meta = details.get("Metadata", {})
    filename = unquote(meta.get("name", "recording.mp3"))
    return {
        "id": recording_id, "fileName": filename, "title": filename.removesuffix(".mp3").strip() or "Запись звонка",
        "date": details["LastModified"].isoformat(), "duration": float(meta.get("duration", "0")),
        "audio": f"/api/calls/{recording_id}/audio", "converted": meta.get("converted") == "1",
        "analysis": {"status": "unavailable"},
    }


@router.get("/access")
def get_access(request: Request, response: Response):
    response.headers.update(NO_CACHE)
    secret = access_secret()
    return {"configured": bool(secret), "unlocked": unlocked(request, secret)}


@router.post("/session")
def open_session(payload: AccessRequest, request: Request, response: Response):
    require_config = access_secret()
    if not require_config:
        raise HTTPException(503, "Хранилище записей ещё не настроено.", headers=NO_CACHE)
    if not hmac.compare_digest(payload.code.encode(), require_config.encode()):
        raise HTTPException(401, "Неверный код доступа.", headers=NO_CACHE)
    expires = str(int(time.time()) + SESSION_SECONDS)
    response.set_cookie(COOKIE, f"{expires}.{signature(require_config, expires)}", httponly=True, samesite="strict",
                        secure=os.getenv("APP_ENV") == "production" or request.url.scheme == "https",
                        path="/api/calls", max_age=SESSION_SECONDS)
    response.headers.update(NO_CACHE)
    return {"configured": True, "unlocked": True}


@router.get("")
def list_calls(request: Request, response: Response, cursor: str | None = Query(default=None, max_length=2048)):
    require_access(request)
    response.headers.update(NO_CACHE)
    backend = storage()
    try:
        page = backend.client.list_objects_v2(Bucket=backend.bucket, Prefix=PREFIX, MaxKeys=50,
                                             **({"ContinuationToken": cursor} if cursor else {}))
        records = []
        for entry in page.get("Contents", []):
            key = entry["Key"]
            recording_id = key.removeprefix(PREFIX).removesuffix(".mp3")
            if key.endswith(".mp3") and ID_PATTERN.fullmatch(recording_id):
                details = backend.client.head_object(Bucket=backend.bucket, Key=key)
                records.append(descriptor(recording_id, details))
    except (BotoCoreError, ClientError) as error:
        raise s3_error(error) from error
    return {"records": records, "cursor": page.get("NextContinuationToken")}


@router.post("", status_code=201)
async def save_call(request: Request, response: Response,
                    x_recording_name: str = Header(max_length=1200), x_recording_duration: float = Header(gt=0),
                    x_recording_converted: bool = Header(default=False)):
    require_access(request)
    filename = unquote(x_recording_name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename.lower().endswith(".mp3") or not math.isfinite(x_recording_duration):
        raise HTTPException(422, "Ожидается аудиозапись MP3.", headers=NO_CACHE)
    filename = f"{filename[:-4][:160].rstrip()}.mp3"
    if request.headers.get("content-type", "").split(";", 1)[0] != "audio/mpeg":
        raise HTTPException(415, "Ожидается аудиозапись MP3.", headers=NO_CACHE)
    reverse_millis = 9_999_999_999_999 - time.time_ns() // 1_000_000
    recording_id = f"{reverse_millis:013d}-{uuid4().hex}"
    key = object_key(recording_id)
    metadata = {"name": quote(filename, safe=""), "duration": str(x_recording_duration),
                "converted": "1" if x_recording_converted else "0"}
    with SpooledTemporaryFile(max_size=1024**2) as audio:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BYTES:
                raise HTTPException(413, "Запись превышает 30 МБ.", headers=NO_CACHE)
            audio.write(chunk)
        audio.seek(0)
        header = audio.read(4)
        if len(header) < 4 or not (header.startswith(b"ID3") or (header[0] == 0xFF and header[1] & 0xE0 == 0xE0)):
            raise HTTPException(422, "Файл не распознан как MP3.", headers=NO_CACHE)
        audio.seek(0)

        def save():
            backend = storage()
            backend.client.put_object(Bucket=backend.bucket, Key=key, Body=audio, ContentLength=size,
                                      ContentType="audio/mpeg", Metadata=metadata)
            return backend.client.head_object(Bucket=backend.bucket, Key=key)

        try:
            details = await run_in_threadpool(save)
        except (BotoCoreError, ClientError) as error:
            raise s3_error(error) from error
    response.headers.update(NO_CACHE)
    return descriptor(recording_id, details)


@router.get("/{recording_id}")
def get_call(recording_id: str, request: Request, response: Response):
    require_access(request)
    backend = storage()
    try:
        details = backend.client.head_object(Bucket=backend.bucket, Key=object_key(recording_id))
    except (BotoCoreError, ClientError) as error:
        raise s3_error(error) from error
    response.headers.update(NO_CACHE)
    return descriptor(recording_id, details)


@router.get("/{recording_id}/audio")
def get_audio(recording_id: str, request: Request, range_header: str | None = Header(default=None, alias="Range")):
    require_access(request)
    if range_header and (len(range_header) > 80 or not RANGE_PATTERN.fullmatch(range_header)):
        raise HTTPException(416, "Допускается один диапазон байтов.", headers=NO_CACHE)
    backend = storage()
    try:
        result = backend.client.get_object(Bucket=backend.bucket, Key=object_key(recording_id),
                                           **({"Range": range_header} if range_header else {}))
    except (BotoCoreError, ClientError) as error:
        raise s3_error(error) from error
    headers = {**NO_CACHE, "Accept-Ranges": "bytes", "Content-Length": str(result["ContentLength"]),
               "X-Content-Type-Options": "nosniff"}
    if "ContentRange" in result:
        headers["Content-Range"] = result["ContentRange"]
    body = result["Body"]
    return StreamingResponse(body.iter_chunks(chunk_size=64 * 1024), media_type="audio/mpeg", headers=headers,
                             status_code=206 if "ContentRange" in result else 200, background=BackgroundTask(body.close))
