from collections.abc import Callable
from uuid import NAMESPACE_URL, uuid5

from botocore.exceptions import ClientError
from pydantic import BaseModel, Field

CATALOGUE_KEY = "skynet-ai-hack/features/review/private/catalogue.json"
SEVERITY_POINTS = {"critical": 35, "high": 25, "medium": 15, "low": 5}


class Operator(BaseModel):
    id: str
    name: str
    email: str


class Review(BaseModel):
    operatorId: str | None = None
    priorityScore: int | None = None
    summary: str = ""
    subject: str = ""
    body: str = ""
    findings: list[dict] = Field(default_factory=list)
    delivery: str | None = None
    messageId: str | None = None


class Catalogue(BaseModel):
    operators: dict[str, Operator] = Field(default_factory=dict)
    reviews: dict[str, Review] = Field(default_factory=dict)


def operator_id(email: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"skynet-operator:{email.casefold()}"))


def review_priority(severities) -> int:
    return min(100, sum(SEVERITY_POINTS.get(item, 10) for item in severities))


def read_catalogue(backend) -> tuple[Catalogue, str | None]:
    try:
        result = backend.client.get_object(Bucket=backend.bucket, Key=CATALOGUE_KEY)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in {"NoSuchKey", "404", "NotFound"}:
            raise
        return Catalogue(), None
    body = result["Body"]
    try:
        return Catalogue.model_validate_json(body.read()), result["ETag"]
    finally:
        body.close()


def update_catalogue(backend, mutate: Callable[[Catalogue], None]) -> Catalogue:
    for attempt in range(4):
        data, version = read_catalogue(backend)
        mutate(data)
        try:
            backend.client.put_object(
                Bucket=backend.bucket, Key=CATALOGUE_KEY, ContentType="application/json",
                Body=data.model_dump_json().encode(),
                **({"IfMatch": version} if version else {"IfNoneMatch": "*"}),
            )
            return data
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in {"PreconditionFailed", "ConditionalRequestConflict", "412", "409"} or attempt == 3:
                raise
    raise RuntimeError("Unreachable catalogue retry state")


def public_review_metadata(catalogue: Catalogue, recording_id: str) -> dict:
    review = catalogue.reviews.get(recording_id)
    if not review:
        return {}
    operator = catalogue.operators.get(review.operatorId or "")
    return {"operatorId": operator.id if operator else None, "operatorName": operator.name if operator else None,
            "priorityScore": review.priorityScore}
