import os

ROUTERAI_URL = "https://routerai.ru/api/v1"
DEFAULT_REVIEW_MODEL = "z-ai/glm-5.3-flash"


def _workspace_allowed(workspace: str | None) -> bool:
    allowed = os.getenv("REVIEW_LLM_WORKSPACES", os.getenv("SKYNET_GPU_WORKSPACES", "")).split()
    return workspace is None or workspace in allowed


def review_provider(workspace: str | None) -> tuple[str, str, str] | None:
    if not _workspace_allowed(workspace):
        return None
    key = os.getenv("ROUTERAI_API_KEY", "").strip()
    model = os.getenv("REVIEW_LLM_MODEL", "").strip()
    if key:
        return ROUTERAI_URL, model or DEFAULT_REVIEW_MODEL, key
    if workspace is None and model and (legacy_key := os.getenv("REVIEW_LLM_API_KEY", "").strip()):
        return os.getenv("REVIEW_LLM_BASE_URL", ROUTERAI_URL), model, legacy_key
    return None


def provider_status(workspace: str | None) -> dict[str, str | None]:
    provider = review_provider(workspace)
    if provider:
        return {"state": "ready", "model": provider[1]}
    state = "workspace_not_linked" if os.getenv("ROUTERAI_API_KEY", "").strip() else "key_missing"
    return {"state": state, "model": None}
