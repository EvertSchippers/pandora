"""ASGI application: ``pandora_server.main:app``. Wiring of adapters happens at startup."""

from __future__ import annotations

import errno
import json
import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from pandora_server import __version__
from pandora_server.api import routes_annotations, routes_solves, routes_videos
from pandora_server.api.deps import Container, require_auth
from pandora_server.app.annotations import AnnotationUseCases
from pandora_server.app.context import AppContext, AppSettings
from pandora_server.app.jobs import JobRunner
from pandora_server.app.processing import ProcessVideo
from pandora_server.app.solving import RunSolve, SolveUseCases
from pandora_server.app.videos import VideoUseCases
from pandora_server.domain.entities import DomainError

log = logging.getLogger(__name__)

API_PREFIX = "/api/v1"


@dataclass
class Settings:
    """Process configuration, read from the environment."""

    data_dir: Path = Path("/data")
    api_token: str | None = None
    engine_bin: str = "pandora-engine"
    ui_dir: Path | None = None
    frame_cache_bytes: int = 256 * 1024 * 1024
    track_max_width: int = 1920
    engine_timeout_s: float = 6 * 3600.0
    contracts_dir: Path | None = None
    checkpoint_frames: int = 200
    keyframe_stride: int | None = None  # None = automatic
    keyframe_budget: float = 8e6
    keep_solves: int = 10
    warm_start: bool = True
    git_sha: str | None = None

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env
        contracts = e.get("PANDORA_CONTRACTS_DIR")
        default_contracts = Path(__file__).resolve().parents[2] / "contracts"
        stride = (e.get("PANDORA_KEYFRAME_STRIDE") or "auto").strip().lower()
        return Settings(
            data_dir=Path(e.get("PANDORA_DATA_DIR") or "/data"),
            api_token=e.get("PANDORA_API_TOKEN") or None,
            engine_bin=e.get("PANDORA_ENGINE_BIN") or "pandora-engine",
            ui_dir=Path(e["PANDORA_UI_DIR"]) if e.get("PANDORA_UI_DIR") else None,
            frame_cache_bytes=int(e.get("PANDORA_FRAME_CACHE_BYTES") or 256 * 1024 * 1024),
            track_max_width=int(e.get("PANDORA_TRACK_MAX_WIDTH") or 1920),
            engine_timeout_s=float(e.get("PANDORA_ENGINE_TIMEOUT_S") or 6 * 3600.0),
            checkpoint_frames=max(1, int(e.get("PANDORA_CHECKPOINT_FRAMES") or 200)),
            contracts_dir=Path(contracts) if contracts else (default_contracts if default_contracts.is_dir() else None),
            keyframe_stride=None if stride in ("", "auto") else max(0, int(stride)),
            keyframe_budget=float(e.get("PANDORA_KEYFRAME_BUDGET") or 8e6),
            keep_solves=max(1, int(e.get("PANDORA_KEEP_SOLVES") or 10)),
            warm_start=(e.get("PANDORA_WARM_START") or "1").strip().lower() not in ("0", "false", "no", "off"),
            git_sha=(e.get("PANDORA_GIT_SHA") or "").strip() or None,
        )


def assemble(ctx: AppContext, api_token: str | None = None, close: Any = None) -> Container:
    """Create use-cases and the job runner around a set of ports."""
    runner = JobRunner(ctx.queue, {"process": ProcessVideo(ctx), "solve": RunSolve(ctx)})
    ctx.notify_jobs = runner.notify
    return Container(ctx, runner, VideoUseCases(ctx), AnnotationUseCases(ctx), SolveUseCases(ctx), api_token, close)


def build_container(settings: Settings) -> Container:
    """Production wiring: SQLite, the volume, ffmpeg, OpenCV and the engine binary."""
    from pandora_server.adapters.engine import EngineSubprocessSolver
    from pandora_server.adapters.ffmpeg import FfmpegFrameSource
    from pandora_server.adapters.memory import FakeSolver, SystemClock
    from pandora_server.adapters.opencv_tracker import OpenCvTracker
    from pandora_server.adapters.sqlite import Database, SqliteJobQueue, SqliteRepository
    from pandora_server.adapters.volume import VolumeBlobStore
    from pandora_server.ports import Solver

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    blobs = VolumeBlobStore(settings.data_dir)
    db = Database(settings.data_dir / "pandora.sqlite")
    solver: Solver
    if settings.engine_bin == "fake":
        log.warning("PANDORA_ENGINE_BIN=fake: using the FakeSolver (poses are dead-reckoned, not optimised)")
        solver = FakeSolver(blobs=blobs)
    else:
        schema = settings.contracts_dir / "solution.schema.json" if settings.contracts_dir else None
        solver = EngineSubprocessSolver(settings.engine_bin, blobs, settings.engine_timeout_s, schema)
    ctx = AppContext(
        repo=SqliteRepository(db),
        blobs=blobs,
        frames=FfmpegFrameSource(blobs, settings.frame_cache_bytes, settings.track_max_width),
        tracker=OpenCvTracker(),
        solver=solver,
        queue=SqliteJobQueue(db),
        clock=SystemClock(),
        settings=AppSettings(
            checkpoint_frames=settings.checkpoint_frames,
            keyframe_stride=settings.keyframe_stride,
            keyframe_budget=settings.keyframe_budget,
            keep_solves=settings.keep_solves,
            warm_start=settings.warm_start,
            git_sha=settings.git_sha,
            ui_git_sha=read_ui_git_sha(settings.ui_dir),
        ),
    )
    return assemble(ctx, settings.api_token, db.close)


def read_ui_git_sha(ui_dir: Path | None) -> str | None:
    """Version stamp of the UI bundle: ``version.json`` written next to ``index.html`` by its build."""
    if ui_dir is None:
        return None
    try:
        sha = json.loads((ui_dir / "version.json").read_text()).get("git_sha")
    except (OSError, ValueError, AttributeError):
        return None
    return sha if isinstance(sha, str) and sha else None


def _error_schema_fix(schema: dict[str, Any]) -> dict[str, Any]:
    """All errors are ``{"detail": "..."}``: point the generated 422 responses at ``Error``."""
    error_ref = {"$ref": "#/components/schemas/Error"}
    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    schemas["Error"] = {
        "type": "object",
        "title": "Error",
        "required": ["detail"],
        "properties": {"detail": {"type": "string", "title": "Detail"}},
    }
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    for item in schema.get("paths", {}).values():
        for op in item.values():
            if not isinstance(op, dict) or "responses" not in op:
                continue
            if "422" in op["responses"]:
                op["responses"]["422"] = {
                    "description": "Validation error",
                    "content": {"application/json": {"schema": error_ref}},
                }
            op["responses"].setdefault(
                "default", {"description": "Error", "content": {"application/json": {"schema": error_ref}}}
            )
    return schema


def create_app(
    container_factory: Callable[[], Container] | None = None,
    ui_dir: Path | None = None,
    start_runner: bool = True,
) -> FastAPI:
    """Build the FastAPI app. Without arguments everything is configured from the environment."""
    env_settings = Settings.from_env() if container_factory is None else None
    if env_settings is not None and ui_dir is None:
        ui_dir = env_settings.ui_dir

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if container_factory is not None:
            container = container_factory()
        else:
            assert env_settings is not None
            container = build_container(env_settings)
        app.state.container = container
        if start_runner:
            container.runner.start()
        try:
            yield
        finally:
            container.runner.stop()
            if container.close is not None:
                container.close()

    app = FastAPI(
        title="Pandora ToolBox API",
        version=__version__,
        description="HTTP API of the Pandora ToolBox server. See contracts/README.md §2. "
        'All errors are `{"detail": "..."}`. Units: metres, radians, seconds.',
        lifespan=lifespan,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
        generate_unique_id_function=lambda route: route.name,
    )

    api = APIRouter(prefix=API_PREFIX, dependencies=[Depends(require_auth)])
    api.include_router(routes_videos.router)
    api.include_router(routes_annotations.router)
    api.include_router(routes_solves.router)
    api.include_router(routes_solves.misc)
    app.include_router(api)
    app.include_router(routes_solves.health, prefix=API_PREFIX)
    app.include_router(routes_solves.health, include_in_schema=False)  # also at /healthz for platform checks

    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(LookupError)
    async def _lookup_error(_: Request, exc: LookupError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        parts = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
            parts.append(f"{loc}: {err.get('msg', 'invalid')}" if loc else str(err.get("msg", "invalid")))
        return JSONResponse({"detail": "; ".join(parts) or "invalid request"}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse({"detail": str(exc.detail)}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(OSError)
    async def _os_error(_: Request, exc: OSError) -> JSONResponse:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            log.error("the data volume is full: %s", exc)
            return JSONResponse({"detail": "the data volume is full"}, status_code=507)
        log.exception("unhandled error", exc_info=exc)
        return JSONResponse({"detail": "internal server error"}, status_code=500)

    @app.exception_handler(Exception)
    async def _unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", exc_info=exc)
        return JSONResponse({"detail": "internal server error"}, status_code=500)

    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
            app.openapi_schema = _error_schema_fix(schema)
        return app.openapi_schema

    app.openapi = custom_openapi  # type: ignore[method-assign]

    if ui_dir is not None and ui_dir.is_dir():
        root = ui_dir.resolve()

        @app.get("/{path:path}", include_in_schema=False)
        def _ui(path: str) -> FileResponse:
            if path == "api" or path.startswith("api/"):
                raise HTTPException(404, "not found")
            candidate = (root / path).resolve()
            if path and candidate.is_file() and (candidate == root or root in candidate.parents):
                return FileResponse(candidate)
            index = root / "index.html"
            if not index.is_file():
                raise HTTPException(404, "not found")
            return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def __getattr__(name: str) -> Any:
    # ``pandora_server.main:app`` is created on first access, so importing this module (tests,
    # tools) does not touch the environment or the data directory.
    if name == "app":
        instance = create_app()
        globals()["app"] = instance
        return instance
    raise AttributeError(name)
