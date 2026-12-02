from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from pandora_server.api import schemas as s
from pandora_server.api.deps import Container, get_container, solve_uc, video_uc
from pandora_server.api.sse import KEEPALIVE, KEEPALIVE_INTERVAL_S, SSE_RESPONSE, sse_event, sse_response
from pandora_server.app.solving import SolveUseCases
from pandora_server.app.videos import VideoUseCases
from pandora_server.domain.entities import DomainError

router = APIRouter(tags=["solving"])
misc = APIRouter(tags=["misc"])


@router.post("/solves", status_code=202, response_model=s.Solve, summary="Start a solve (default: all ready videos)")
def start_solve(body: s.SolveCreate | None = None, uc: SolveUseCases = Depends(solve_uc)) -> Any:
    return dataclasses.asdict(uc.start(body.file_ids if body is not None else None))


@router.get("/solves/{solve_id}", response_model=s.Solve)
def get_solve(solve_id: str, uc: SolveUseCases = Depends(solve_uc)) -> Any:
    return dataclasses.asdict(uc.get(solve_id))


@router.get(
    "/solves/{solve_id}/events",
    summary="SSE: event `solve` (data: Solve) on every change; ends after `done`/`failed`",
    response_class=StreamingResponse,
    responses=SSE_RESPONSE,
)
def solve_events(
    solve_id: str, uc: SolveUseCases = Depends(solve_uc), container: Container = Depends(get_container)
) -> StreamingResponse:
    uc.get(solve_id)
    settings = container.ctx.settings

    async def events() -> AsyncIterator[bytes]:
        last: dict[str, Any] | None = None
        loop = asyncio.get_running_loop()
        last_write = loop.time()
        while True:
            try:
                current = dataclasses.asdict(await run_in_threadpool(uc.get, solve_id))
            except DomainError:
                return
            if current != last:
                yield sse_event("solve", current)
                last = current
                last_write = loop.time()
            elif loop.time() - last_write >= KEEPALIVE_INTERVAL_S:
                yield KEEPALIVE
                last_write = loop.time()
            if current["status"] in ("done", "failed"):
                return
            await asyncio.sleep(settings.sse_poll_s)

    return sse_response(events())


@misc.get("/capabilities", response_model=s.Capabilities)
def capabilities(uc: VideoUseCases = Depends(video_uc)) -> Any:
    return uc.capabilities()


health = APIRouter(tags=["misc"])


@health.get("/healthz", response_model=s.Health, summary="Liveness (no auth)")
def healthz(uc: VideoUseCases = Depends(video_uc)) -> Any:
    return uc.health()
