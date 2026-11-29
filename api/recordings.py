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

from core import workspace_store
from core.connectors import S3Connector

router = APIRouter(prefix="/api/calls", tags=["recordings"])
PREFIX = "skynet-ai-hack/raw/recordings/"
PUBLIC_RECORDING_IDS = (
    "8204127682709-195f59a7f3c483066f6d370be547c044",
    "8204127691386-adbcdf5c968f259767d176293d3e895f",
    "8204127685149-cb9e61f397b775a269f08b70fb770986",
)
MAX_BYTES = 30 * 1024**2
SESSION_SECONDS = 12 * 60 * 60
COOKIE = "skynet_recordings"
ID_PATTERN = re.compile(r"[0-9]{13}-[0-9a-f]{32}")
RANGE_PATTERN = re.compile(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)")
NO_CACHE = {"Cache-Control": "private, no-store"}


class AccessRequest(BaseModel):
    code: str = Field(min_length=1, max_length=512)


def storage_configured() -> bool:
    required = ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET")
    return all(os.getenv(name, "").strip() for name in required)


def public_recordings_available() -> bool:
    return storage_configured() and os.getenv("S3_BUCKET", "").strip() == "team-datasets"


def access_secret() -> str:
    secret = os.getenv("RECORDINGS_ACCESS_TOKEN", "").strip()
    return secret if len(secret) >= 24 and storage_configured() else ""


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


def require_read_access(request: Request, recording_id: str) -> None:
    if recording_id not in PUBLIC_RECORDING_IDS or not public_recordings_available():
        require_access(request)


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
    return {"configured": bool(secret), "unlocked": unlocked(request, secret),
            "publicAvailable": public_recordings_available()}


def issue_session(response: Response, secret: str, *, secure: bool) -> None:
    expires = str(int(time.time()) + SESSION_SECONDS)
    response.set_cookie(COOKIE, f"{expires}.{signature(secret, expires)}", httponly=True,
                        samesite="strict", secure=secure, path="/api/calls", max_age=SESSION_SECONDS)
    response.headers.update(NO_CACHE)


@router.post("/session")
def open_session(payload: AccessRequest, request: Request, response: Response):
    require_config = access_secret()
    if not require_config:
        raise HTTPException(503, "Хранилище записей ещё не настроено.", headers=NO_CACHE)
    if not hmac.compare_digest(payload.code.encode(), require_config.encode()):
        raise HTTPException(401, "Неверный код доступа.", headers=NO_CACHE)
    issue_session(response, require_config, secure=os.getenv("APP_ENV") == "production" or request.url.scheme == "https")
    return {"configured": True, "unlocked": True, "publicAvailable": public_recordings_available()}


@router.get("")
def list_calls(request: Request, response: Response, cursor: str | None = Query(default=None, max_length=2048)):
    response.headers.update(NO_CACHE)
    if not unlocked(request, access_secret()):
        if cursor or not public_recordings_available():
            require_access(request)
        backend = storage()
        records = []
        for recording_id in PUBLIC_RECORDING_IDS:
            try:
                details = backend.client.head_object(Bucket=backend.bucket, Key=object_key(recording_id))
            except (BotoCoreError, ClientError) as error:
                failure = s3_error(error)
                if failure.status_code != 404:
                    raise failure from error
                continue
            records.append(descriptor(recording_id, details))
        return {"records": records, "cursor": None}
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
                    x_recording_converted: bool = Header(default=False),
                    x_operator_id: str | None = Header(default=None),
                    x_operator_name: str | None = Header(default=None)):
    require_access(request)
    try:
        owner = workspace_store.operator_headers(x_operator_id, x_operator_name)
    except ValueError as error:
        raise HTTPException(422, "Укажите корректную пару идентификатора и имени оператора.", headers=NO_CACHE) from error
    filename = unquote(x_recording_name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename.lower().endswith(".mp3") or not math.isfinite(x_recording_duration):
        raise HTTPException(422, "Ожидается аудиозапись MP3.", headers=NO_CACHE)
    filename = f"{filename[:-4][:160].rstrip()}.mp3"
    if request.headers.get("content-type", "").split(";", 1)[0] != "audio/mpeg":
        raise HTTPException(415, "Ожидается аудиозапись MP3.", headers=NO_CACHE)
    reverse_millis = 9_999_999_999_999 - time.time_ns() // 1_000_000
    recording_id = f"{reverse_millis:013d}-{uuid4().hex}"
    key = object_key(recording_id)
    snapshot = workspace_store.snapshot_id()
    if not snapshot or not re.fullmatch(r"[0-9a-f]{64}", snapshot):
        raise HTTPException(503, "Снимок базы знаний для обработки ещё не настроен.", headers=NO_CACHE)
    metadata = {"name": quote(filename, safe=""), "duration": str(x_recording_duration),
                "converted": "1" if x_recording_converted else "0",
                "auto-process": "1", "block5-snapshot-id": quote(snapshot, safe="")}
    if owner:
        metadata.update({"operator-id": owner[0], "operator-name": quote(owner[1], safe="")})
    with SpooledTemporaryFile(max_size=1024**2) as audio:
        size = 0
        digest = hashlib.sha256()
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BYTES:
                raise HTTPException(413, "Запись превышает 30 МБ.", headers=NO_CACHE)
            audio.write(chunk)
            digest.update(chunk)
        audio.seek(0)
        header = audio.read(4)
        if len(header) < 4 or not (header.startswith(b"ID3") or (header[0] == 0xFF and header[1] & 0xE0 == 0xE0)):
            raise HTTPException(422, "Файл не распознан как MP3.", headers=NO_CACHE)
        audio.seek(0)

        def save():
            backend = storage()
            backend.client.put_object(Bucket=backend.bucket, Key=key, Body=audio, ContentLength=size,
                                      ContentType="audio/mpeg", Metadata=metadata, IfNoneMatch="*")
            # Launcher-only, trusted server callback. Record confirmed creation
            # before HEAD/SQL: a later failure must not lose local attribution.
            created = getattr(request.app.state, "recording_upload_created", None)
            if created is not None:
                try:
                    created(recording_id, key, size, digest.hexdigest())
                except Exception as error:
                    raise HTTPException(503, "Не удалось подтвердить локальную загрузку.", headers=NO_CACHE) from error
            return backend.client.head_object(Bucket=backend.bucket, Key=key)

        try:
            details = await run_in_threadpool(save)
        except (BotoCoreError, ClientError) as error:
            raise s3_error(error) from error
        except Exception as error:
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(503, "Рабочая область временно недоступна.", headers=NO_CACHE) from error
    response.headers.update(NO_CACHE)
    try:
        await run_in_threadpool(workspace_store.register_upload, recording_id, details)
    except Exception as error:
        # The server marker and snapshot survive in S3, with or without an owner.
        # A private workspace GET can repair interrupted registration exactly once.
        raise HTTPException(503, "Рабочая область временно недоступна.", headers=NO_CACHE) from error
    return descriptor(recording_id, details)


@router.get("/{recording_id}")
def get_call(recording_id: str, request: Request, response: Response):
    require_read_access(request, recording_id)
    backend = storage()
    try:
        details = backend.client.head_object(Bucket=backend.bucket, Key=object_key(recording_id))
    except (BotoCoreError, ClientError) as error:
        raise s3_error(error) from error
    response.headers.update(NO_CACHE)
    return descriptor(recording_id, details)


@router.get("/{recording_id}/audio")
def get_audio(recording_id: str, request: Request, range_header: str | None = Header(default=None, alias="Range")):
    require_read_access(request, recording_id)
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
