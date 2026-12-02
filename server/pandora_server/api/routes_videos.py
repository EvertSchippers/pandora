from __future__ import annotations

import asyncio
import dataclasses
import os
from collections.abc import AsyncIterator
from typing import Any, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from pandora_server.api import schemas as s
from pandora_server.api.deps import Container, get_container, video_uc
from pandora_server.api.sse import KEEPALIVE, KEEPALIVE_INTERVAL_S, SSE_RESPONSE, sse_event, sse_response
from pandora_server.app.videos import VideoUseCases
from pandora_server.domain.entities import DomainError

router = APIRouter(tags=["videos"])

_TERMINAL = ("done", "failed")


def _filename(header: str | None) -> str | None:
    """Base name from the ``X-Filename`` header (percent-encoded UTF-8; plain ASCII passes through)."""
    if not header:
        return None
    name = os.path.basename(unquote(header.strip()).replace("\\", "/"))
    name = "".join(ch for ch in name if ch.isprintable())[:255]
    return name or None


def _content_length(request: Request) -> int | None:
    value = request.headers.get("content-length", "")
    return int(value) if value.isdigit() else None


_JPEG: dict[int | str, dict[str, Any]] = {
    200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}
}


@router.post("/videos", status_code=201, response_model=s.Video, summary="Register a video (metadata)")
def create_video(body: s.VideoCreate, uc: VideoUseCases = Depends(video_uc)) -> Any:
    return dataclasses.asdict(
        uc.create(
            body.file_id,
            str(body.camera_model_type),
            body.camera_model_params,
            str(body.motion_type),
            str(body.velocity),
        )
    )


@router.put(
    "/videos/{file_id}/content",
    status_code=202,
    response_model=s.Video,
    summary="Upload the video file (raw bytes, streamed to disk); processing starts",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_content(
    file_id: str,
    request: Request,
    x_filename: str | None = Header(default=None, description="Original file name, percent-encoded UTF-8"),
    uc: VideoUseCases = Depends(video_uc),
) -> Any:
    filename = _filename(x_filename)
    key, writer = await run_in_threadpool(uc.begin_upload, file_id, filename, _content_length(request))
    try:
        async for chunk in request.stream():
            if chunk:
                await run_in_threadpool(writer.write, chunk)
    except BaseException:
        getattr(writer, "abort", writer.close)()
        raise
    await run_in_threadpool(writer.close)
    video = await run_in_threadpool(uc.complete_upload, file_id, key, filename)
    return dataclasses.asdict(video)


@router.get(
    "/videos/{file_id}/content/chunks",
    response_model=s.UploadStatus,
    summary="Chunked upload: how many bytes have been received (where to resume)",
)
def upload_status(file_id: str, uc: VideoUseCases = Depends(video_uc)) -> Any:
    return {"received": uc.upload_received(file_id), "video": None}


@router.put(
    "/videos/{file_id}/content/chunks",
    response_model=s.UploadStatus,
    summary="Chunked upload: append raw bytes at `offset`; `last=true` completes the file and starts processing",
    description="Resumable alternative to `PUT /videos/{file_id}/content` for large files. Chunks must arrive in "
    "order: `offset` has to equal the number of bytes received so far (409 otherwise; `GET` this path to learn "
    "it). `offset=0` restarts the upload. A chunk that was cut off is kept up to the last byte received.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_chunk(
    file_id: str,
    request: Request,
    offset: int = Query(ge=0, description="Byte offset of this chunk in the file"),
    last: bool = Query(default=False, description="This is the final chunk"),
    x_filename: str | None = Header(default=None, description="Original file name, percent-encoded UTF-8"),
    uc: VideoUseCases = Depends(video_uc),
) -> Any:
    writer = await run_in_threadpool(uc.begin_chunk, file_id, offset, _content_length(request))
    try:
        async for chunk in request.stream():
            if chunk:
                await run_in_threadpool(writer.write, chunk)
    finally:
        await run_in_threadpool(writer.close)  # what arrived stays: the client resumes after it
    if last:
        video = await run_in_threadpool(uc.complete_chunked_upload, file_id, _filename(x_filename))
        return {"received": 0, "video": dataclasses.asdict(video)}
    return {"received": await run_in_threadpool(uc.upload_received, file_id), "video": None}


@router.get("/videos", response_model=list[s.Video])
def list_videos(uc: VideoUseCases = Depends(video_uc)) -> Any:
    return [dataclasses.asdict(v) for v in uc.list_all()]


@router.get("/videos/{file_id}", response_model=s.Video)
def get_video(file_id: str, uc: VideoUseCases = Depends(video_uc)) -> Any:
    return dataclasses.asdict(uc.get(file_id))


@router.delete("/videos/{file_id}", status_code=204)
def delete_video(file_id: str, uc: VideoUseCases = Depends(video_uc)) -> Response:
    uc.delete(file_id)
    return Response(status_code=204)


@router.get(
    "/videos/{file_id}/progress",
    summary="SSE: event `progress` (data: Progress) immediately, then every 5 s; ends after `done`/`failed`",
    response_class=StreamingResponse,
    responses=SSE_RESPONSE,
)
def progress_stream(
    file_id: str, uc: VideoUseCases = Depends(video_uc), container: Container = Depends(get_container)
) -> StreamingResponse:
    uc.get(file_id)
    settings = container.ctx.settings

    async def events() -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        last_emit: float | None = None
        while True:
            try:
                progress = await run_in_threadpool(uc.progress, file_id)
            except DomainError:
                return  # the video was deleted
            terminal = progress.stage in _TERMINAL
            now = loop.time()
            if last_emit is None or terminal or now - last_emit >= settings.progress_interval_s:
                yield sse_event("progress", dataclasses.asdict(progress))
                last_emit = now
            if terminal:
                return
            await asyncio.sleep(min(settings.sse_poll_s, settings.progress_interval_s))

    return sse_response(events())


@router.get(
    "/videos/{file_id}/thumbnails",
    summary="SSE: event `thumbnail` (data: ThumbnailEvent) for every available frame, then live; "
    "event `end` (data: {}) when no more will come",
    response_class=StreamingResponse,
    responses=SSE_RESPONSE,
)
def thumbnail_stream(
    file_id: str, uc: VideoUseCases = Depends(video_uc), container: Container = Depends(get_container)
) -> StreamingResponse:
    uc.get(file_id)
    settings = container.ctx.settings

    async def events() -> AsyncIterator[bytes]:
        sent = 0
        loop = asyncio.get_running_loop()
        last_write = loop.time()
        while True:
            try:
                entries, complete = await run_in_threadpool(uc.thumbnail_entries, file_id, sent)
            except DomainError:
                return
            for i in range(0, len(entries), 256):
                yield b"".join(sse_event("thumbnail", e) for e in entries[i : i + 256])
                last_write = loop.time()
            sent += len(entries)
            if loop.time() - last_write >= KEEPALIVE_INTERVAL_S:
                yield KEEPALIVE
                last_write = loop.time()
            if complete:
                yield sse_event("end", {})
                return
            await asyncio.sleep(settings.sse_poll_s)

    return sse_response(events())


@router.get("/videos/{file_id}/frames", response_model=list[s.FrameInfo])
def list_frames(file_id: str, uc: VideoUseCases = Depends(video_uc)) -> Any:
    return list(uc.frames(file_id))


@router.get("/videos/{file_id}/trails", response_model=list[s.Trail])
def list_trails(file_id: str, uc: VideoUseCases = Depends(video_uc)) -> Any:
    return [
        {
            "trail_id": t.trail_id,
            "start_index": t.start_index,
            "end_index": t.end_index,
            "frame_count": t.frame_count,
        }
        for t in uc.trails(file_id)
    ]


@router.get("/videos/{file_id}/solution", response_model=s.VideoSolution)
def get_solution(file_id: str, uc: VideoUseCases = Depends(video_uc)) -> Any:
    return uc.solution(file_id)


@router.get(
    "/videos/{file_id}/poses",
    summary="Download the camera poses (`json`, or `blender` = Python import script)",
    response_class=Response,
    responses={
        200: {
            "description": "File download",
            "content": {
                "application/json": {"schema": {"type": "object"}},
                "text/x-python": {"schema": {"type": "string"}},
            },
        }
    },
)
def export_poses(
    file_id: str,
    format: Literal["json", "blender"] = Query(default="json"),
    uc: VideoUseCases = Depends(video_uc),
) -> Response:
    name, media_type, body = uc.export_poses(file_id, format)
    return Response(body, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/thumbnails/{frame_id}", response_class=Response, responses=_JPEG, summary="Thumbnail (immutable)")
def get_thumbnail(frame_id: str, uc: VideoUseCases = Depends(video_uc)) -> Response:
    return Response(
        uc.thumbnail(frame_id),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@router.get("/frames/{frame_id}", response_class=Response, responses=_JPEG, summary="Full-resolution frame")
def get_frame(frame_id: str, uc: VideoUseCases = Depends(video_uc)) -> Response:
    return Response(uc.frame(frame_id), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
