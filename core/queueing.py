from __future__ import annotations

import os
import logging

logger = logging.getLogger(__name__)


def enqueue_transcription(call_id: str) -> bool:
    """Queue audio work when Redis is configured; manual transcripts still work without it."""
    redis_url = os.getenv("REDIS_URL", "").strip()
    has_routerai = bool(os.getenv("ROUTERAI_API_KEY", "").strip())
    has_local_asr = bool(os.getenv("ASR_MODEL", "").strip())
    if not redis_url or not (has_routerai or has_local_asr):
        return False
    try:
        from redis import Redis
        from rq import Queue

        queue = Queue("audio", connection=Redis.from_url(redis_url))
        queue.enqueue("pipelines.worker.transcribe_call", call_id, job_timeout=900)
        return True
    except Exception:
        logger.exception("Could not queue audio transcription for %s", call_id)
        return False
