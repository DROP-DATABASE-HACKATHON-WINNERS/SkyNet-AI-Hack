"""Private B2 process: python -m api.emotion_service.

BLOCK2_URL=http://127.0.0.1:8002/api/block2/analyze (or literal ::1/localhost)
must match the worker's exact URL; BLOCK2_SERVICE_TOKEN is environment-only.
Requires python-multipart, numpy, soundfile/libsndfile, scipy, torch,
transformers, local safetensors in BLOCK2_MODEL_DIR, and peer core.glm_budget
configured for an explicit new release with a durable aggregate 20 RUB cap.
No model is loaded or called on import or startup; no older budget is reset.
"""

from fastapi import FastAPI

from api.block2 import router
from core.block2.contracts import endpoint, service_token

app = FastAPI(title="Private B2", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)


def main() -> None:
    """Bind only loopback; never accept proxy client-IP headers or access logs."""
    import uvicorn

    _, host, port = endpoint()
    service_token()
    uvicorn.run(
        app,
        host="127.0.0.1" if host == "localhost" else host,
        port=port,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
