from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

QUEUE_NAME = "audio"
# Decode (20 + 120 s) + lock wait (900 s) + two model phases (2 x 900 s)
# leaves a ~460 s margin below this default outer timeout.
DEFAULT_JOB_TIMEOUT_SECONDS = 3300
MIN_JOB_TIMEOUT_SECONDS = 3300
MAX_JOB_TIMEOUT_SECONDS = 7200
LEASE_MARGIN_SECONDS = 300
MAX_LEASE_SECONDS = 8000


def _bounded_env_seconds(name: str, default: int, low: int, high: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(low, min(value, high))


def job_timeout_seconds() -> int:
    """RQ timeout with enough room for bounded decode plus two 900 s phases."""
    return _bounded_env_seconds(
        "BLOCK1_JOB_TIMEOUT_SECONDS",
        DEFAULT_JOB_TIMEOUT_SECONDS,
        MIN_JOB_TIMEOUT_SECONDS,
        MAX_JOB_TIMEOUT_SECONDS,
    )


def processing_lease_seconds() -> int:
    """Recovery lease longer than any live RQ execution window."""
    minimum = job_timeout_seconds() + LEASE_MARGIN_SECONDS
    return _bounded_env_seconds(
        "BLOCK1_PROCESSING_LEASE_SECONDS",
        minimum,
        minimum,
        MAX_LEASE_SECONDS,
    )


def configured_backend(mode: str) -> str | None:
    """Return the ASR backend that can serve the requested mode.

    ``BLOCK1_ASR_DIR`` is enough on its own and is the only backend accepted for
    explicit ``separate`` requests. Legacy ``ASR_MODEL`` and RouterAI are
    optional mixed-mode paths and are never used for separate audio.
    """
    if os.getenv("BLOCK1_ASR_DIR", "").strip():
        return "block1"
    if mode == "mixed" and os.getenv("ASR_MODEL", "").strip():
        return "legacy"
    if mode == "mixed" and os.getenv("ROUTERAI_API_KEY", "").strip():
        return "routerai"
    return None


def enqueue_transcription(
    call_id: str,
    request_id: str | None = None,
    mode: str = "mixed",
    left_role: str = "unknown",
) -> bool:
    """Queue audio work when Redis and a suitable backend are configured."""
    redis_url = os.getenv("REDIS_URL", "").strip()
    if not redis_url or configured_backend(mode) is None:
        return False
    try:
        from redis import Redis
        from rq import Queue

        queue = Queue(QUEUE_NAME, connection=Redis.from_url(redis_url))
        queue.enqueue(
            "pipelines.worker.transcribe_call",
            call_id,
            request_id,
            job_timeout=job_timeout_seconds(),
        )
        return True
    except Exception as error:  # noqa: BLE001 - do not log Redis credentials
        logger.warning(
            "Could not queue audio transcription for %s (%s)",
            call_id,
            type(error).__name__,
        )
        return False
