import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> origin/main
from api.recordings import router as recordings_router
from api.recordings import require_access
from api.review import router as review_router
from core.engine import run_pipeline
from core.schemas import TaskInput, TaskOutput

<<<<<<< HEAD
=======
>>>>>>> origin/dima_a1_blok1
=======
>>>>>>> origin/main
logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parents[1] / "static"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if os.getenv("SKYNET_WORKSPACE_ENABLED") == "1":
        from api.workspace import initialize_workspace

        await asyncio.to_thread(initialize_workspace)

    artifact_key = os.getenv("S3_ARTIFACT_KEY", "").strip()
    artifact_path = Path(os.getenv("S3_ARTIFACT_PATH", "").strip() or "artifacts/model")
    if artifact_key and not artifact_path.is_file():
        from core.connectors import S3Connector

        await asyncio.to_thread(lambda: S3Connector().ensure_artifact(artifact_key, artifact_path))

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        yield
        return

    from aiogram import Bot, Dispatcher

    from bot.handlers import create_router

    bot = Bot(token=token)
    dispatcher = Dispatcher()
    dispatcher.include_router(create_router())

    async def poll() -> None:
        try:
            async with bot.context():
                await dispatcher.start_polling(
                    bot, handle_signals=False, close_bot_session=False, handle_as_tasks=False
                )
        except Exception:
            logger.exception("Telegram polling stopped")

    task = asyncio.create_task(poll(), name="telegram-polling")
    app.state.bot_task = task
    try:
        yield
    finally:
        if not task.done():
            with suppress(RuntimeError, TimeoutError):
                await asyncio.wait_for(dispatcher.stop_polling(), timeout=5)
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        app.state.bot_task = None


class SPAFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        prefix = Path(path).parts[:1]
        if prefix in (("api",), ("health",)):
            raise HTTPException(status_code=404)

        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or prefix == ("assets",) or Path(path).suffix:
                raise
        return await super().get_response("index.html", scope)


def create_app(static_dir: Path = STATIC_DIR) -> FastAPI:
<<<<<<< HEAD
<<<<<<< HEAD
    app = FastAPI(lifespan=lifespan)
    app.state.bot_task = None
    app.include_router(recordings_router)
=======
    app = FastAPI(title="SkyNet QA", version="0.1.0", lifespan=lifespan)
>>>>>>> origin/dima_a1_blok1
=======
    app = FastAPI(lifespan=lifespan)
    app.state.bot_task = None
    app.include_router(recordings_router)
    app.include_router(review_router)
    if os.getenv("SKYNET_WORKSPACE_ENABLED") == "1":
        from api.workspace import create_app as create_workspace

        workspace = create_workspace(static_dir=None, api_prefix="/api/workspace")
        app.include_router(workspace.router, dependencies=[Depends(require_access)])
>>>>>>> origin/main

    @app.get("/health")
    async def health() -> dict[str, str | bool]:
        task = app.state.bot_task
        return {"status": "ok", "bot_enabled": task is not None and not task.done()}

    @app.post("/api/predict", response_model=TaskOutput)
    def predict(task: TaskInput) -> TaskOutput:
        return run_pipeline(task)

    if static_dir.is_dir():
        static = SPAFiles(directory=static_dir, html=True)
        not_found = app.router.default

        async def frontend(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http":
                await static(scope, receive, send)
            else:
                await not_found(scope, receive, send)

        app.router.default = frontend

    return app


app = create_app()
