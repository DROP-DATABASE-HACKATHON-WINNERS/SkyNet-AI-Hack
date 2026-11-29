import hashlib
import hmac
import ipaddress
import logging
import math
import os
import re
import time
from functools import lru_cache
from tempfile import SpooledTemporaryFile
from typing import Literal
from urllib.parse import quote, unquote
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from core import workspace_store
from core.connectors import S3Connector
from core.review_store import Catalogue, public_review_metadata, read_catalogue, update_catalogue
from core.review_provider import provider_status
from core.web_processing import read_processing, write_processing

router = APIRouter(prefix="/api/calls", tags=["recordings"])
logger = logging.getLogger(__name__)
PREFIX = "skynet-ai-hack/raw/recordings/"
TRANSCRIPT_PREFIX = "skynet-ai-hack/features/transcripts/public/"
PRIVATE_TRANSCRIPT_PREFIX = "skynet-ai-hack/features/transcripts/private/"
PUBLIC_RECORDING_IDS = (
    "8204127682709-195f59a7f3c483066f6d370be547c044",
    "8204127691386-adbcdf5c968f259767d176293d3e895f",
    "8204127685149-cb9e61f397b775a269f08b70fb770986",
)
MAX_BYTES = 30 * 1024**2
SESSION_SECONDS = 12 * 60 * 60
COOKIE = "skynet_recordings"
WORKSPACE_COOKIE = "skynet_workspace"
WORKSPACE_SECONDS = 30 * 24 * 60 * 60
ID_PATTERN = re.compile(r"[0-9]{13}-[0-9a-f]{32}")
RANGE_PATTERN = re.compile(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)")
NO_CACHE = {"Cache-Control": "private, no-store"}


class AccessRequest(BaseModel):
    code: str = Field(min_length=1, max_length=512)


class PublishedPhrase(BaseModel):
    at: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(ge=0, allow_inf_nan=False)
    speaker: Literal["Оператор", "Клиент"]
    text: str = Field(min_length=1, max_length=3000)
    emotion: Literal["спокойно", "напряжённо", "нейтрально"] | None = None
    words: list[dict] | None = None
    audio_vote: int | None = None


published_phrases = TypeAdapter(list[PublishedPhrase])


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
    if not secret:
        return False
    scheme, _, credential = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and hmac.compare_digest(credential.encode(), secret.encode()):
        return True
    expires, _, tag = request.cookies.get(COOKIE, "").partition(".")
    return bool(re.fullmatch(r"[0-9]{1,12}", expires) and int(expires) > time.time()
                and re.fullmatch(r"[0-9a-f]{64}", tag) and hmac.compare_digest(tag, signature(secret, expires)))


def require_access(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    try:
        local_client = ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        local_client = False
    if (
        local_client
        and os.getenv("SKYNET_ALLOW_LOCAL_WORKSPACE") == "1"
        and os.getenv("APP_ENV", "development").casefold() != "production"
    ):
        return
    secret = access_secret()
    if not secret:
        raise HTTPException(503, "Хранилище записей ещё не настроено.", headers=NO_CACHE)
    if not unlocked(request, secret):
        raise HTTPException(401, "Войдите в рабочее пространство.", headers=NO_CACHE)


def workspace_signature(secret: str, scope: str) -> str:
    return hmac.new(secret.encode(), f"skynet-workspace:{scope}".encode(), hashlib.sha256).hexdigest()


def browser_workspace(request: Request, secret: str) -> str | None:
    if not secret:
        return None
    scope, _, tag = request.cookies.get(WORKSPACE_COOKIE, "").rpartition(".")
    if not re.fullmatch(r"[a-f0-9]{32}\.[0-9]{1,12}", scope) or not re.fullmatch(r"[a-f0-9]{64}", tag):
        return None
    workspace, expires = scope.split(".")
    if int(expires) > time.time() and hmac.compare_digest(tag, workspace_signature(secret, scope)):
        return workspace
    return None


def require_workspace(request: Request) -> str | None:
    secret = access_secret()
    if unlocked(request, secret):
        return None
    workspace = browser_workspace(request, secret)
    if not workspace:
        require_access(request)
    return workspace


def recording_workspace(request: Request, recording_id: str) -> str | None:
    if recording_id in PUBLIC_RECORDING_IDS and public_recordings_available():
        secret = access_secret()
        return None if unlocked(request, secret) else browser_workspace(request, secret)
    return require_workspace(request)


@lru_cache(maxsize=1)
def storage() -> S3Connector:
    return S3Connector()


def recordings_prefix(workspace: str | None) -> str:
    return f"skynet-ai-hack/raw/workspaces/{workspace}/recordings/" if workspace else PREFIX


def object_key(recording_id: str, workspace: str | None = None) -> str:
    if not ID_PATTERN.fullmatch(recording_id):
        raise HTTPException(404, "Запись не найдена.", headers=NO_CACHE)
    prefix = recordings_prefix(None if recording_id in PUBLIC_RECORDING_IDS else workspace)
    return f"{prefix}{recording_id}.mp3"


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
        "analysis": {"status": "processing" if meta.get("automation") == "1" else "unavailable"},
        "processingStage": "queued" if meta.get("automation") == "1" else None,
        "canDelete": recording_id not in PUBLIC_RECORDING_IDS,
    }


def recording_transcript(
    backend: S3Connector, recording_id: str, duration: float, *, manager: bool = False, workspace: str | None = None
) -> list[PublishedPhrase] | None:
    if recording_id in PUBLIC_RECORDING_IDS and manager and workspace:
        original = _read_transcript(backend, f"skynet-ai-hack/features/transcripts/workspaces/{workspace}/", recording_id, duration)
        if original is not None:
            return original
    if recording_id in PUBLIC_RECORDING_IDS:
        prefix = TRANSCRIPT_PREFIX
    elif manager:
        prefix = f"skynet-ai-hack/features/transcripts/workspaces/{workspace}/" if workspace else PRIVATE_TRANSCRIPT_PREFIX
    else:
        return None
    return _read_transcript(backend, prefix, recording_id, duration)


def _read_transcript(backend: S3Connector, prefix: str, recording_id: str, duration: float) -> list[PublishedPhrase] | None:
    try:
        result = backend.client.get_object(Bucket=backend.bucket, Key=f"{prefix}{recording_id}.json")
        body = result["Body"]
        try:
            limit = 2 * 1024 * 1024
            if result["ContentLength"] > limit:
                logger.warning("Transcript exceeds size limit for %s", recording_id)
                return None
            phrases = published_phrases.validate_json(body.read(limit + 1))
        finally:
            body.close()
    except (BotoCoreError, ClientError, ValidationError) as error:
        if not isinstance(error, ClientError) or s3_error(error).status_code != 404:
            logger.warning("Transcript unavailable for %s (%s)", recording_id, type(error).__name__)
        return None
    if any(phrase.at > phrase.end or phrase.end > duration for phrase in phrases):
        logger.warning("Transcript has invalid timing for %s", recording_id)
        return None
    return phrases


def manager_catalogue(backend: S3Connector, workspace: str | None = None) -> Catalogue:
    try:
        return read_catalogue(backend, workspace)[0]
    except (BotoCoreError, ClientError, ValidationError) as error:
        logger.warning("Manager catalogue unavailable (%s)", type(error).__name__)
        return Catalogue()


def describe_recordings(
    backend: S3Connector, ids: list[str], catalogue: Catalogue | None = None, workspace: str | None = None
) -> list[dict]:
    records = []
    for recording_id in ids:
        try:
            details = backend.client.head_object(Bucket=backend.bucket, Key=object_key(recording_id, workspace))
        except (BotoCoreError, ClientError) as error:
            failure = s3_error(error)
            if failure.status_code == 404:
                continue
            raise failure from error
        record = descriptor(recording_id, details)
        if catalogue is not None:
            record.update(public_review_metadata(catalogue, recording_id))
        records.append(record)
    return records


@router.get("/access")
def get_access(request: Request, response: Response):
    response.headers.update(NO_CACHE)
    secret = access_secret()
    shared = unlocked(request, secret)
    workspace = browser_workspace(request, secret)
    return {"configured": bool(secret), "unlocked": bool(shared or workspace),
            "shared": shared, "serverAI": provider_status(None if shared else workspace) if shared or workspace else None,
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
    secret = access_secret()
    workspace = browser_workspace(request, secret)
    shared = unlocked(request, secret)
    if not shared and not workspace:
        if cursor or not public_recordings_available():
            require_access(request)
        return {"records": describe_recordings(storage(), list(PUBLIC_RECORDING_IDS)), "cursor": None}
    if shared:
        workspace = None
    backend = storage()
    catalogue = manager_catalogue(backend, workspace)
    prefix = recordings_prefix(workspace)
    ranked = sorted((item for item, review in catalogue.reviews.items()
                     if review.priorityScore is not None and ID_PATTERN.fullmatch(item)),
                    key=lambda item: (-catalogue.reviews[item].priorityScore, item))
    ranked_ids = set(ranked)
    unranked_public = [item for item in PUBLIC_RECORDING_IDS if item not in ranked_ids] if workspace and public_recordings_available() else []
    try:
        if ranked and (not cursor or cursor.startswith("rank:")):
            offset = cursor.removeprefix("rank:") if cursor else "0"
            if not offset.isascii() or not offset.isdecimal() or len(offset) > 8:
                raise HTTPException(422, "Некорректная страница журнала.", headers=NO_CACHE)
            start = int(offset)
            end = start + 50
            ids = ranked[start:end]
            if end >= len(ranked):
                ids.extend(unranked_public)
            return {"records": describe_recordings(backend, ids, catalogue, workspace),
                    "cursor": f"rank:{end}" if end < len(ranked) else "s3:"}
        token = cursor.removeprefix("s3:") if cursor else None
        page = backend.client.list_objects_v2(Bucket=backend.bucket, Prefix=prefix, MaxKeys=50,
                                             **({"ContinuationToken": token} if token else {}))
        ids = [entry["Key"].removeprefix(prefix).removesuffix(".mp3")
               for entry in page.get("Contents", []) if entry["Key"].endswith(".mp3")]
        if not ranked and not token:
            ids.extend(unranked_public)
        records = describe_recordings(
            backend, [item for item in ids if ID_PATTERN.fullmatch(item) and item not in ranked_ids], catalogue, workspace
        )
    except (BotoCoreError, ClientError) as error:
        raise s3_error(error) from error
    next_token = page.get("NextContinuationToken")
    return {"records": records, "cursor": f"s3:{next_token}" if next_token else None}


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
    workspace = recording_workspace(request, recording_id)
    backend = storage()
    try:
        details = backend.client.head_object(Bucket=backend.bucket, Key=object_key(recording_id, workspace))
    except (BotoCoreError, ClientError) as error:
        raise s3_error(error) from error
    response.headers.update(NO_CACHE)
    record = descriptor(recording_id, details)
    manager = bool(workspace or unlocked(request, access_secret()))
    transcript = recording_transcript(backend, recording_id, record["duration"], manager=manager, workspace=workspace)
    record["transcript"] = [phrase.model_dump(exclude={"words", "audio_vote"}, exclude_none=True)
                            for phrase in transcript] if transcript is not None else None
    if manager:
        record.update(public_review_metadata(manager_catalogue(backend, workspace), recording_id))
        try:
            state, _ = read_processing(backend, recording_id, None if recording_id in PUBLIC_RECORDING_IDS else workspace)
        except (BotoCoreError, ClientError, ValueError):
            state = {}
        if record.get("priorityScore") is not None:
            record["processingStage"] = "ready"
            record["analysis"] = {"status": "unavailable"}
            record["processingMessage"] = state.get("message") if state.get("status") == "ready" else None
        elif state:
            record["processingStage"] = state.get("status") or record["processingStage"]
            record["processingMessage"] = state.get("message")
            if state.get("status") in {"failed", "awaiting_roles", "awaiting_ai"}:
                record["analysis"] = {"status": "error", "message": state.get("message", "Обработка ожидает настройки.")}
            elif state.get("status") in {"transcribing", "analyzing", "ready"}:
                record["analysis"] = {"status": "processing"}
    return record


@router.delete("/{recording_id}")
def delete_call(recording_id: str, workspace: str | None = Depends(require_workspace)):
    if recording_id == "demo" or recording_id in PUBLIC_RECORDING_IDS:
        raise HTTPException(403, "Общие демозаписи защищены от удаления.", headers=NO_CACHE)
    backend = storage()
    key = object_key(recording_id, workspace)
    try:
        backend.client.head_object(Bucket=backend.bucket, Key=key)
        state, version = read_processing(backend, recording_id, workspace)
        if state.get("status") in {"transcribing", "analyzing"} and time.time() - state.get("updated", 0) < 7200:
            raise HTTPException(409, "Дождитесь завершения обработки записи.", headers=NO_CACHE)
        review = read_catalogue(backend, workspace)[0].reviews.get(recording_id)
        if review and review.delivery == "sending":
            raise HTTPException(409, "Дождитесь завершения отправки письма.", headers=NO_CACHE)
        if state.get("status") != "deleted":
            write_processing(backend, recording_id, workspace, version, status="deleted")
        prefix = f"skynet-ai-hack/features/transcripts/workspaces/{workspace}/" if workspace else PRIVATE_TRANSCRIPT_PREFIX
        backend.client.delete_object(Bucket=backend.bucket, Key=f"{prefix}{recording_id}.json")
        if review:
            update_catalogue(backend, lambda catalogue: catalogue.reviews.pop(recording_id, None), workspace)
        backend.client.delete_object(Bucket=backend.bucket, Key=key)
    except (BotoCoreError, ClientError) as error:
        if isinstance(error, ClientError) and error.response.get("Error", {}).get("Code") in {"409", "412", "PreconditionFailed", "ConditionalRequestConflict"}:
            raise HTTPException(409, "Состояние записи изменилось. Повторите действие.", headers=NO_CACHE) from error
        raise s3_error(error) from error
    return {"deleted": True}


@router.get("/{recording_id}/audio")
def get_audio(recording_id: str, request: Request, range_header: str | None = Header(default=None, alias="Range")):
    workspace = recording_workspace(request, recording_id)
    if range_header and (len(range_header) > 80 or not RANGE_PATTERN.fullmatch(range_header)):
        raise HTTPException(416, "Допускается один диапазон байтов.", headers=NO_CACHE)
    backend = storage()
    try:
        result = backend.client.get_object(Bucket=backend.bucket, Key=object_key(recording_id, workspace),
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
