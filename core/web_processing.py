import json
from time import time

from botocore.exceptions import ClientError

PROCESSING_PREFIX = "skynet-ai-hack/features/processing/"


def processing_key(recording_id: str, workspace: str | None) -> str:
    return f"{PROCESSING_PREFIX}{workspace or 'shared'}/{recording_id}.json"


def read_processing(backend, recording_id: str, workspace: str | None) -> tuple[dict, str | None]:
    try:
        obj = backend.client.get_object(Bucket=backend.bucket, Key=processing_key(recording_id, workspace))
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
            return {}, None
        raise
    with obj["Body"] as body:
        state = json.loads(body.read(4096))
    return (state, obj.get("ETag")) if isinstance(state, dict) else ({}, None)


def write_processing(backend, recording_id: str, workspace: str | None, version: str | None, **state) -> str:
    result = backend.client.put_object(
        Bucket=backend.bucket, Key=processing_key(recording_id, workspace), ContentType="application/json",
        Body=json.dumps({**state, "updated": int(time())}, ensure_ascii=False).encode(),
        **({"IfMatch": version} if version else {"IfNoneMatch": "*"}),
    )
    return result["ETag"]
