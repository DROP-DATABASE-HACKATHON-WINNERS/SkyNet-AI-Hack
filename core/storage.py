from __future__ import annotations

import os
import re
from tempfile import TemporaryDirectory
from pathlib import Path

from core.connectors import S3Connector


class RecordingStorage:
    """Use RustFS when configured; otherwise keep development files under ./data."""

    def __init__(self) -> None:
        self.local_root = Path(os.getenv("LOCAL_AUDIO_DIR", "data/audio"))
        self.local_root.mkdir(parents=True, exist_ok=True)
        self._s3: S3Connector | None = None
        if all(os.getenv(key, "").strip() for key in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET")):
            self._s3 = S3Connector()

    @staticmethod
    def safe_name(filename: str) -> str:
        name = Path(filename).name
        return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:180] or "recording.mp3"

    def save(self, data: bytes, filename: str, call_id: str) -> str:
        key = f"skynet-ai-hack/raw/{call_id}/{self.safe_name(filename)}"
        if self._s3:
            temporary = self.local_root / f"{call_id}-{self.safe_name(filename)}"
            temporary.write_bytes(data)
            try:
                self._s3.upload_file(temporary, key)
            finally:
                temporary.unlink(missing_ok=True)
            return f"s3://{self._s3.bucket}/{key}"
        target = self.local_root / call_id / self.safe_name(filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return str(target)

    def read(self, audio_key: str) -> bytes:
        if audio_key.startswith("s3://"):
            if not self._s3:
                raise RuntimeError("RustFS is not configured for this recording.")
            prefix = f"s3://{self._s3.bucket}/"
            if not audio_key.startswith(prefix) or len(audio_key) == len(prefix):
                raise ValueError("Unexpected recording bucket or empty object key.")
            # Playback and transcription may read different calls simultaneously.
            with TemporaryDirectory(dir=self.local_root, prefix="read-") as directory:
                temporary = Path(directory) / "audio"
                self._s3.download_file(audio_key[len(prefix):], temporary)
                return temporary.read_bytes()
        return Path(audio_key).read_bytes()
