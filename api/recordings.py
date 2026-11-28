import json
import hashlib
import hmac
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

from core.connectors import S3Connector
from core.review_store import Catalogue, public_review_metadata, read_catalogue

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
    speaker: Literal["Оператор", "Клиент", "Неизвестно"]
    text: str = Field(min_length=1, max_length=3000)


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
        "analysis": {"status": "unavailable"},
    }


def recording_transcript(
    backend: S3Connector, recording_id: str, duration: float, *, manager: bool = False, workspace: str | None = None
) -> list[PublishedPhrase] | None:
    if recording_id in PUBLIC_RECORDING_IDS:
        prefix = TRANSCRIPT_PREFIX
    elif manager:
        prefix = f"skynet-ai-hack/features/transcripts/workspaces/{workspace}/" if workspace else PRIVATE_TRANSCRIPT_PREFIX
    else:
        return None
    try:
        result = backend.client.get_object(Bucket=backend.bucket, Key=f"{prefix}{recording_id}.json")
        body = result["Body"]
        try:
            limit = 8 * 1024**2 if manager and os.getenv("FINAL_PIPELINE") else 128 * 1024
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
        if catalogue is not None and os.getenv("FINAL_PIPELINE"):
            from pipelines.recording_job import result_key
            try:
                head = backend.client.head_object(Bucket=backend.bucket, Key=result_key(object_key(recording_id, workspace)))
                status = head.get("Metadata", {}).get("status")
                # List cards carry only status. The detail route loads the full report.
                if status in {"ready", "processing", "error"}:
                    record["pipelineStatus"] = status
            except ClientError as error:
                if s3_error(error).status_code != 404:
                    raise s3_error(error) from error
        if catalogue is not None:
            record.update(public_review_metadata(catalogue, recording_id))
        records.append(record)
    return records


@router.get("/access")
def get_access(request: Request, response: Response):
    response.headers.update(NO_CACHE)
    secret = access_secret()
    return {"configured": bool(secret), "unlocked": bool(unlocked(request, secret) or browser_workspace(request, secret)),
            "shared": unlocked(request, secret),
            "publicAvailable": public_recordings_available()}


@router.post("/workspace")
def open_workspace(request: Request, response: Response):
    secret = access_secret()
    if secret and not unlocked(request, secret):
        workspace = browser_workspace(request, secret) or uuid4().hex
        scope = f"{workspace}.{int(time.time()) + WORKSPACE_SECONDS}"
        response.set_cookie(WORKSPACE_COOKIE, f"{scope}.{workspace_signature(secret, scope)}", httponly=True,
                            samesite="strict", secure=os.getenv("APP_ENV") == "production" or request.url.scheme == "https",
                            path="/api", max_age=WORKSPACE_SECONDS)
        response.headers.update(NO_CACHE)
        return {"configured": True, "unlocked": True, "shared": False, "publicAvailable": public_recordings_available()}
    return get_access(request, response)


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
                        path="/api", max_age=SESSION_SECONDS)
    response.headers.update(NO_CACHE)
    return {"configured": True, "unlocked": True, "shared": True, "publicAvailable": public_recordings_available()}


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
                    workspace: str | None = Depends(require_workspace)):
    filename = unquote(x_recording_name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename.lower().endswith(".mp3") or not math.isfinite(x_recording_duration):
        raise HTTPException(422, "Ожидается аудиозапись MP3.", headers=NO_CACHE)
    filename = f"{filename[:-4][:160].rstrip()}.mp3"
    if request.headers.get("content-type", "").split(";", 1)[0] != "audio/mpeg":
        raise HTTPException(415, "Ожидается аудиозапись MP3.", headers=NO_CACHE)
    reverse_millis = 9_999_999_999_999 - time.time_ns() // 1_000_000
    recording_id = f"{reverse_millis:013d}-{uuid4().hex}"
    key = object_key(recording_id, workspace)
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
    record = descriptor(recording_id, details)
    if os.getenv("FINAL_PIPELINE"):
        from redis import Redis
        from rq import Queue
        from pipelines.recording_job import result_key, publish
        backend = storage()
        record["analysis"] = {"status": "processing"}
        publish(backend, result_key(key), record["analysis"])
        try:
            Queue("recordings", connection=Redis.from_url(os.environ["REDIS_URL"])).enqueue(
                "pipelines.recording_job.process", recording_id, workspace, key, job_timeout=3600)
        except Exception:
            record["analysis"] = {"status": "error", "message": "Очередь обработки недоступна."}
            publish(backend, result_key(key), record["analysis"])
    return record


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
    record["transcript"] = recording_transcript(backend, recording_id, record["duration"], manager=manager, workspace=workspace)
    if manager and os.getenv("FINAL_PIPELINE"):
        from pipelines.recording_job import result_key
        try:
            obj = backend.client.get_object(Bucket=backend.bucket, Key=result_key(object_key(recording_id, workspace)))
            with obj["Body"] as stream:
                data = json.load(stream)
            record["analysis"] = {k: data[k] for k in ("status", "message", "result") if k in data}
            if report := data.get("block3"):
                record["analysis"]["result"]["reviewHistory"] = report["history"]
                record["analysis"]["result"]["pending"] = report["pending"]
        except ClientError as exc:
            if s3_error(exc).status_code != 404:
                raise s3_error(exc) from exc
    if manager:
        record.update(public_review_metadata(manager_catalogue(backend, workspace), recording_id))
    return record


@router.get("/{recording_id}/block1")
def get_block1(recording_id: str, response: Response, workspace: str | None = Depends(require_workspace)):
    from pipelines.recording_job import result_key
    backend = storage()
    key = result_key(object_key(recording_id, workspace))
    try:
        obj = backend.client.get_object(Bucket=backend.bucket, Key=key)
        with obj["Body"] as stream:
            data = json.load(stream)
    except (BotoCoreError, ClientError) as exc:
        raise s3_error(exc) from exc
    response.headers.update(NO_CACHE)
    if "block1" in data:
        return data["block1"]
    response.status_code = 202 if data["status"] == "processing" else 409
    return {"status": data["status"]}


class PolicyComment(BaseModel):
    finding_index: int = Field(ge=0)
    comment: str = Field(min_length=1, max_length=4000)


@router.post("/{recording_id}/policy-feedback", dependencies=[Depends(require_access)])
def policy_feedback(recording_id: str, payload: PolicyComment, request: Request):
    import httpx
    from pipelines.recording_job import result_key
    workspace = recording_workspace(request, recording_id)
    backend = storage()
    try:
        obj = backend.client.get_object(Bucket=backend.bucket, Key=result_key(object_key(recording_id, workspace)))
        with obj["Body"] as stream:
            report = json.load(stream).get("block3")
    except ClientError as exc:
        raise s3_error(exc) from exc
    if not report or payload.finding_index >= len(report["findings"]):
        raise HTTPException(409, "Замечание из завершённого разбора не найдено.")
    call = report["call"]
    body = dict(call=call, policy_version=call["policy_version"], comment=payload.comment,
                finding=report["findings"][payload.finding_index]["comment"])
    try:
        reply = httpx.post("http://policy:8000/policy/feedback", json=body, timeout=120,
                           headers={"Authorization": "Bearer " + os.getenv("BLOCK4_EDITOR_TOKEN", "")})
        reply.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, "Изменение политики отклонено.") from exc
    except httpx.RequestError as exc:
        raise HTTPException(503, "Сервис политики недоступен.") from exc
    return reply.json()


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
