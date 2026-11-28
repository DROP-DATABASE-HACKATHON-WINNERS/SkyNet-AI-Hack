from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from core.storage import RecordingStorage


def test_parallel_recordings_never_share_download(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_AUDIO_DIR", str(tmp_path))
    monkeypatch.delenv("S3_ENDPOINT", raising=False)
    both_written = Barrier(2)

    class FakeBucket:
        bucket = "calls"

        def download_file(self, key, path):
            path.write_bytes(key.encode())
            both_written.wait(timeout=5)

    store = RecordingStorage()
    store._s3 = FakeBucket()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(store.read, ["s3://calls/one", "s3://calls/two"])) == [
            b"one", b"two",
        ]
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError):
        store.read("s3://other/one")
