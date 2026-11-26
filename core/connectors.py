import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import boto3
import httpx
from botocore.config import Config

Scope = Literal["personal", "hackathon", "team"]


class S3Connector:
    def __init__(self) -> None:
        required = ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET")
        settings = {name: os.getenv(name, "").strip() for name in required}
        missing = [name for name, value in settings.items() if not value]
        if missing:
            raise ValueError(f"Missing S3 settings: {', '.join(missing)}")

        self.bucket = settings["S3_BUCKET"]
        self.client = boto3.client(
            "s3",
            endpoint_url=settings["S3_ENDPOINT"],
            aws_access_key_id=settings["S3_ACCESS_KEY"],
            aws_secret_access_key=settings["S3_SECRET_KEY"],
            region_name="us-east-1",
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    def download_file(self, key: str, local_path: str | Path) -> None:
        path = Path(local_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket, key, str(path))

    def upload_file(self, local_path: str | Path, key: str) -> None:
        self.client.upload_file(str(local_path), self.bucket, key)

    def ensure_artifact(self, key: str, local_path: str | Path) -> Path:
        path = Path(local_path)
        if not path.is_file():
            self.download_file(key, path)
        return path


class NotifyClient:
    def __init__(self) -> None:
        url = urlsplit(os.getenv("NOTIFY_URL", "").strip() or "https://ddbaseai.ru")
        path = "/api/event" if url.path in ("", "/") else url.path
        self.url = urlunsplit((url.scheme, url.netloc, path, url.query, ""))
        self.api_key = os.getenv("NOTIFY_API_KEY", "").strip()
        if not self.api_key:
            raise ValueError("Missing NOTIFY_API_KEY")

    def send(
        self, title: str, details: str, *, scope: Scope = "personal", claimable: bool = False
    ) -> None:
        if scope not in ("personal", "hackathon", "team"):
            raise ValueError(f"Invalid notification scope: {scope}")

        response = httpx.post(
            self.url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"title": title, "details": details, "scope": scope, "claimable": claimable},
            timeout=10,
        )
        response.raise_for_status()
