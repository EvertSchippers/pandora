"""Video use-cases: create, upload, list, delete, progress, frames, trails, solution, export."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any, BinaryIO

import numpy as np

from pandora_server import __version__
from pandora_server.app.context import AppContext, init_poses_key, solution_key, thumb_key, video_prefix
from pandora_server.domain import pose_export
from pandora_server.domain.annotation_types import ANNOTATION_TYPES, OBSERVATION_TYPES
from pandora_server.domain.camera_models import CAMERA_MODELS
from pandora_server.domain.entities import (
    ConflictError,
    InsufficientStorageError,
    NotFoundError,
    Progress,
    Trail,
    ValidationError,
    Video,
    check_id,
    make_frame_id,
    parse_frame_id,
)
from pandora_server.domain.motion import MOTION_TYPES, VELOCITIES
from pandora_server.domain.problem_builder import INITPOSE_COLUMNS
from pandora_server.domain.registry import UnknownTypeError
from pandora_server.domain.solution import initial_video_solution, trail_of_frame


def upload_part_key(file_id: str) -> str:
    return f"{video_prefix(file_id)}/upload.part"


_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")


class VideoUseCases:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._engine_caps: dict[str, Any] | None = None

    # --- CRUD -------------------------------------------------------------------------------------
    def create(
        self,
        file_id: str,
        camera_model_type: str,
        camera_model_params: dict[str, Any],
        motion_type: str,
        velocity: str,
    ) -> Video:
        check_id("file_id", file_id)
        try:
            params = CAMERA_MODELS.get(camera_model_type).validate_params(camera_model_params)
            MOTION_TYPES.get(motion_type)
            VELOCITIES.get(velocity)
        except (UnknownTypeError, ValueError) as exc:
            raise ValidationError(str(exc)) from None
        if self.ctx.repo.get_video(file_id) is not None:
            raise ConflictError(f"video '{file_id}' already exists")
        video = Video(file_id, camera_model_type, params, motion_type, velocity)
        self.ctx.repo.add_video(video)
        return video

    def get(self, file_id: str) -> Video:
        video = self.ctx.repo.get_video(file_id)
        if video is None:
            raise NotFoundError(f"video '{file_id}' not found")
        return video

    def list_all(self) -> list[Video]:
        return self.ctx.repo.list_videos()

    def delete(self, file_id: str) -> None:
        ctx = self.ctx
        self.get(file_id)
        ctx.queue.cancel("process", file_id)
        ctx.repo.delete_video(file_id)
        ctx.blobs.delete_prefix(video_prefix(file_id))
        ctx.frames.forget(file_id)
        ctx.hub.clear_progress(file_id)

    # --- upload -----------------------------------------------------------------------------------
    def _uploadable(self, file_id: str) -> Video:
        video = self.get(file_id)
        if video.status in ("processing", "ready"):
            raise ConflictError(f"video '{file_id}' already has content (status {video.status})")
        return video

    @staticmethod
    def _source_key(file_id: str, filename: str | None) -> str:
        ext = ""
        if filename:
            m = _EXT_RE.search(filename)
            ext = m.group(0).lower() if m else ""
        return f"{video_prefix(file_id)}/source{ext}"

    def check_space(self, incoming_bytes: int | None) -> None:
        """Refuse an upload that cannot fit, instead of failing somewhere in the middle of it."""
        _total, free = self.ctx.blobs.disk_usage()
        need = (incoming_bytes or 0) + self.ctx.settings.disk_reserve_bytes
        if free < need:
            raise InsufficientStorageError(
                f"not enough space on the data volume: {free / 1e9:.2f} GB free, "
                f"{(incoming_bytes or 0) / 1e9:.2f} GB incoming. Delete videos you no longer need or "
                "extend the volume (it grows automatically only after its usage threshold is passed)."
            )

    def begin_upload(self, file_id: str, filename: str | None, size: int | None = None) -> tuple[str, BinaryIO]:
        """Returns the blob key and a writer; call ``complete_upload`` after the last chunk."""
        self._uploadable(file_id)
        self.check_space(size)
        key = self._source_key(file_id, filename)
        return key, self.ctx.blobs.open_write(key)

    # Chunked (resumable) upload: chunks are appended to ``upload.part``; a chunk is accepted
    # only at the current end of that file, so a client that lost a connection asks for
    # ``upload_received`` and continues from there.
    def upload_received(self, file_id: str) -> int:
        self._uploadable(file_id)
        key = upload_part_key(file_id)
        return self.ctx.blobs.size(key) if self.ctx.blobs.exists(key) else 0

    def begin_chunk(self, file_id: str, offset: int, size: int | None = None) -> BinaryIO:
        self._uploadable(file_id)
        blobs = self.ctx.blobs
        key = upload_part_key(file_id)
        if offset == 0:
            blobs.truncate(key, 0)  # a fresh upload replaces an abandoned one
        received = blobs.size(key) if blobs.exists(key) else 0
        if offset != received:
            raise ConflictError(f"chunk offset {offset} does not match the {received} bytes received so far")
        self.check_space(size)
        return blobs.open_append(key)

    def complete_chunked_upload(self, file_id: str, filename: str | None) -> Video:
        self._uploadable(file_id)
        key = self._source_key(file_id, filename)
        self.ctx.blobs.rename(upload_part_key(file_id), key)
        return self.complete_upload(file_id, key, filename)

    def complete_upload(self, file_id: str, key: str, filename: str | None) -> Video:
        ctx = self.ctx
        if ctx.blobs.size(key) == 0:
            ctx.blobs.delete(key)
            raise ValidationError("empty upload")
        video = ctx.repo.update_video(
            file_id,
            status="processing",
            error=None,
            source_key=key,
            filename=filename,
            frames_available=0,
            thumbnails_complete=False,
        )
        ctx.hub.set_progress(file_id, Progress("queued", 0.0, None, "waiting for the worker"))
        ctx.queue.enqueue("process", file_id)
        ctx.notify_jobs()
        return video

    # --- progress / thumbnails / frames ------------------------------------------------------------
    def progress(self, file_id: str) -> Progress:
        video = self.get(file_id)
        if video.status == "ready":
            return Progress("done", 1.0, 0.0, "ready")
        if video.status == "failed":
            return Progress("failed", 1.0, None, video.error or "processing failed")
        live = self.ctx.hub.get_progress(file_id)
        if live is not None and video.status == "processing":
            return live
        message = "waiting for upload" if video.status == "created" else "waiting for the worker"
        return Progress("queued", 0.0, None, message)

    def thumbnail_entries(self, file_id: str, start: int = 0) -> tuple[list[dict[str, Any]], bool]:
        """Thumbnails with ``index >= start`` and whether no more will come."""
        video = self.get(file_id)
        entries = [
            {"frame_id": make_frame_id(file_id, i), "index": i, "url": f"/api/v1/thumbnails/{file_id}:{i}"}
            for i in range(start, video.frames_available)
        ]
        return entries, video.thumbnails_complete or video.status in ("ready", "failed")

    def thumbnail(self, frame_id: str) -> bytes:
        file_id, index = parse_frame_id(frame_id)
        try:
            return self.ctx.blobs.read_bytes(thumb_key(file_id, index))
        except FileNotFoundError:
            raise NotFoundError(f"no thumbnail for frame '{frame_id}'") from None

    def frame(self, frame_id: str) -> bytes:
        file_id, index = parse_frame_id(frame_id)
        video = self.get(file_id)
        limit = video.frame_count if video.frame_count is not None else video.frames_available
        if video.source_key is None or video.fps is None or index >= limit:
            raise NotFoundError(f"frame '{frame_id}' not found")
        return self.ctx.frames.get_frame(file_id, video.source_key, index, video.fps)

    def frames(self, file_id: str) -> Iterator[dict[str, Any]]:
        video = self.get(file_id)
        trails = self.ctx.repo.list_trails(file_id)
        fps = video.fps or 0.0
        t_iter = iter(trails)
        current: Trail | None = next(t_iter, None)
        for i in range(video.frames_available):
            while current is not None and i > current.end_index:
                current = next(t_iter, None)
            in_trail = current is not None and current.start_index <= i
            yield {
                "frame_id": make_frame_id(file_id, i),
                "index": i,
                "timestamp": i / fps if fps else 0.0,
                "trail_id": current.trail_id if (in_trail and current is not None) else None,
            }

    def trails(self, file_id: str) -> list[Trail]:
        self.get(file_id)
        return self.ctx.repo.list_trails(file_id)

    # --- solution / export ------------------------------------------------------------------------
    def solution(self, file_id: str) -> dict[str, Any]:
        ctx = self.ctx
        video = self.get(file_id)
        if video.solve_id is not None and ctx.blobs.exists(solution_key(file_id)):
            sol: dict[str, Any] = json.loads(ctx.blobs.read_bytes(solution_key(file_id)))
            sol["stale"] = video.revision != video.solution_revision
            return sol
        trails = ctx.repo.list_trails(file_id)
        poses = None
        if ctx.blobs.exists(init_poses_key(file_id)):
            poses = np.array(ctx.blobs.read_array(init_poses_key(file_id), np.float64)).reshape(-1, INITPOSE_COLUMNS)
        return initial_video_solution(video, trails, poses)

    def export_poses(self, file_id: str, fmt: str) -> tuple[str, str, bytes]:
        """Returns (download filename, media type, content)."""
        video = self.get(file_id)
        solution = self.solution(file_id)
        if fmt == "json":
            body = json.dumps(pose_export.export_json(video, solution), indent=1).encode()
            return f"{file_id}_poses.json", "application/json", body
        if fmt == "blender":
            return (
                f"{file_id}_poses_blender.py",
                "text/x-python",
                pose_export.export_blender(video, solution).encode(),
            )
        raise ValidationError(f"unknown export format '{fmt}' (known: json, blender)")

    # --- misc -------------------------------------------------------------------------------------
    def engine_capabilities(self) -> dict[str, Any]:
        if self._engine_caps is None:
            try:
                self._engine_caps = dict(self.ctx.solver.capabilities())
            except Exception as exc:  # the engine is optional for browsing and annotating
                return {"version": None, "available": False, "error": str(exc)}
        return self._engine_caps

    def capabilities(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "camera_models": [{"type": m.type, "params": list(m.param_names)} for m in CAMERA_MODELS],
            "motion_types": MOTION_TYPES.names(),
            "velocities": VELOCITIES.names(),
            "annotation_types": [
                {"type": a.type, "pixel_count": a.pixel_count, "geometry_fields": list(a.geometry_fields)}
                for a in ANNOTATION_TYPES
            ],
            "observation_types": list(OBSERVATION_TYPES),
            "engine": self.engine_capabilities(),
        }

    def health(self) -> dict[str, Any]:
        engine = self.engine_capabilities()
        version, engine_sha = engine.get("version"), engine.get("git_sha")
        total, free = self.ctx.blobs.disk_usage()
        return {
            "status": "ok",
            "version": __version__,
            "engine_version": version if isinstance(version, str) else None,
            "git_sha": self.ctx.settings.git_sha,
            "engine_git_sha": engine_sha if isinstance(engine_sha, str) else None,
            "ui_git_sha": self.ctx.settings.ui_git_sha,
            "data_total_bytes": total,
            "data_free_bytes": free,
        }


__all__ = ["VideoUseCases", "trail_of_frame"]
