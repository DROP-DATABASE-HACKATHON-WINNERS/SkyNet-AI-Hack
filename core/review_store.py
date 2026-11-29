from collections.abc import Callable
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from botocore.exceptions import ClientError
from pydantic import BaseModel, Field, field_validator

CATALOGUE_KEY = "skynet-ai-hack/features/review/private/catalogue.json"
PUBLIC_AUTOMATION_KEY = "skynet-ai-hack/features/review/public-automation/catalogue.json"
SEVERITY_POINTS = {"critical": 35, "high": 25, "medium": 15, "low": 5}
DEFAULT_MAIL_NOTE = "Здравствуйте! Разбор звонка во вложении."


class Operator(BaseModel):
    id: str
    name: str
    email: str | None = None


class TranscriptRange(BaseModel):
    phrase: int = Field(ge=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=3000)


class TranscriptMark(BaseModel):
    id: str
    ranges: list[TranscriptRange] = Field(min_length=1, max_length=20)


def identify_finding(finding: dict) -> dict:
    if finding.get("id"):
        return finding
    identity = repr((finding["phrase"], finding["kind"], finding["title"]))
    return {**finding, "id": sha256(identity.encode()).hexdigest()}


class Review(BaseModel):
    demoVersion: int | None = None
    operatorId: str | None = None
    demoRecipient: str | None = None
    priorityScore: int | None = None
    summary: str = ""
    subject: str = ""
    body: str = ""
    mailNote: str = DEFAULT_MAIL_NOTE
    findings: list[dict] = Field(default_factory=list)
    marks: list[TranscriptMark] = Field(default_factory=list)
    dismissedFindings: list[dict] = Field(default_factory=list)
    corrections: dict[str, str] = Field(default_factory=dict)
    delivery: str | None = None
    messageId: str | None = None

    @field_validator("findings", "dismissedFindings")
    @classmethod
    def identify_findings(cls, findings: list[dict]) -> list[dict]:
        return [identify_finding(finding) for finding in findings]


class Catalogue(BaseModel):
    operators: dict[str, Operator] = Field(default_factory=dict)
    reviews: dict[str, Review] = Field(default_factory=dict)


def operator_id(email: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"skynet-operator:{email.casefold()}"))


def operator_name_id(name: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"skynet-operator-name:{name.casefold()}"))


def review_priority(severities) -> int:
    return min(100, sum(SEVERITY_POINTS.get(item, 10) for item in severities))


def _read_catalogue(backend, key: str) -> tuple[Catalogue, str | None]:
    try:
        result = backend.client.get_object(Bucket=backend.bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in {"NoSuchKey", "404", "NotFound"}:
            raise
        return Catalogue(), None
    body = result["Body"]
    try:
        return Catalogue.model_validate_json(body.read()), result["ETag"]
    finally:
        body.close()


def read_catalogue(backend, workspace: str | None = None) -> tuple[Catalogue, str | None]:
    catalogue, version = _read_catalogue(backend, catalogue_key(workspace))
    defaults, _ = _read_catalogue(backend, PUBLIC_AUTOMATION_KEY)
    for recording_id, automatic in defaults.reviews.items():
        existing = catalogue.reviews.get(recording_id)
        if existing is None:
            catalogue.reviews[recording_id] = automatic
        elif existing.priorityScore is None:
            catalogue.reviews[recording_id] = existing.model_copy(update={
                "findings": automatic.findings, "priorityScore": automatic.priorityScore,
                "summary": existing.summary or automatic.summary,
                "corrections": {**automatic.corrections, **existing.corrections},
            })
    return catalogue, version


def catalogue_key(workspace: str | None) -> str:
    return f"skynet-ai-hack/features/review/workspaces/{workspace}/catalogue.json" if workspace else CATALOGUE_KEY


def update_catalogue(backend, mutate: Callable[[Catalogue], None], workspace: str | None = None, *, public: bool = False) -> Catalogue:
    key = PUBLIC_AUTOMATION_KEY if public else catalogue_key(workspace)
    for attempt in range(4):
        data, version = _read_catalogue(backend, key) if public else read_catalogue(backend, workspace)
        mutate(data)
        try:
            backend.client.put_object(
                Bucket=backend.bucket, Key=key, ContentType="application/json",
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
