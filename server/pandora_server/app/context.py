"""Application context: the ports and settings every use-case works with."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from pandora_server.domain import tracks as trk
from pandora_server.domain.camera_models import create_camera_model
from pandora_server.domain.entities import Progress, Solve, Video, VideoInfo
from pandora_server.domain.problem_builder import choose_keyframe_stride
from pandora_server.ports import BlobStore, Clock, FrameSource, JobQueue, Repository, Solver, Tracker


@dataclass
class AppSettings:
    progress_interval_s: float = 5.0  # cadence of the progress SSE
    sse_poll_s: float = 0.25  # how often SSE streams look for changes
    checkpoint_frames: int = 200  # tracking checkpoint cadence
    resume_overlap_frames: int = 15  # frames re-tracked after a restart to keep trails connected
    tracker_seed: int = 0
    solver_options: dict[str, Any] = field(default_factory=dict)
    #: engine ``keyframe_stride``: None = automatic (from the track lengths, see
    #: ``choose_keyframe_stride``), a number forces that stride
    keyframe_stride: int | None = None
    keyframe_budget: float = 8e6
    #: solve directories kept for debugging (the newest ones, plus those videos still refer to)
    keep_solves: int = 10
    #: feed the previous solution back as initial values of a re-solve
    warm_start: bool = True
    #: version stamps (git commit) of the server build and of the UI bundle it serves
    git_sha: str | None = None
    ui_git_sha: str | None = None
    #: uploads are refused when they would leave less than this free on the volume
    disk_reserve_bytes: int = 64 * 1024 * 1024


class ProgressHub:
    """Live (in-memory) progress of running jobs; durable state lives in the repository."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: dict[str, Progress] = {}
        self._solves: dict[str, Solve] = {}

    def set_progress(self, file_id: str, progress: Progress) -> None:
        with self._lock:
            self._progress[file_id] = progress

    def get_progress(self, file_id: str) -> Progress | None:
        with self._lock:
            return self._progress.get(file_id)

    def clear_progress(self, file_id: str) -> None:
        with self._lock:
            self._progress.pop(file_id, None)

    def set_solve(self, solve: Solve) -> None:
        with self._lock:
            self._solves[solve.solve_id] = solve

    def get_solve(self, solve_id: str) -> Solve | None:
        with self._lock:
            return self._solves.get(solve_id)


def new_id() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class AppContext:
    repo: Repository
    blobs: BlobStore
    frames: FrameSource
    tracker: Tracker
    solver: Solver
    queue: JobQueue
    clock: Clock
    settings: AppSettings = field(default_factory=AppSettings)
    hub: ProgressHub = field(default_factory=ProgressHub)
    id_factory: Callable[[], str] = new_id
    #: called after a job was enqueued (wakes the job runner)
    notify_jobs: Callable[[], None] = lambda: None


def track_sigma_rad(ctx: AppContext, video: Video) -> float | None:
    """1-sigma bearing noise of a video's tracks: half a pixel of its tracking image."""
    if video.width is None or video.height is None or video.fps is None:
        return None
    info = VideoInfo(video.width, video.height, video.fps, video.frame_count)
    track_width, _ = ctx.frames.tracking_size(info)
    camera = create_camera_model(video.camera_model_type, video.camera_model_params, video.width, video.height)
    return max(5e-4, 0.5 * camera.pixel_angle() * video.width / track_width)


def track_lengths(ctx: AppContext, key: str, start_index: int | None = None, end_index: int | None = None) -> Any:
    """Number of observations of each track in a tracks file (optionally of a frame range)."""
    records = ctx.blobs.read_array(key, trk.RECORD_DTYPE, offset=trk.HEADER_SIZE)
    if start_index is not None and end_index is not None:
        records = trk.frame_slice(records, start_index, end_index)
    if len(records) == 0:
        return np.zeros(0, dtype=np.int64)
    counts = np.bincount(np.asarray(records["track_id"], dtype=np.int64))
    return counts[counts > 0]


def keyframe_stride(ctx: AppContext, lengths: Any) -> int:
    """The configured stride, or the automatic one for tracks of these lengths."""
    if ctx.settings.keyframe_stride is not None:
        return ctx.settings.keyframe_stride
    return choose_keyframe_stride(lengths, ctx.settings.keyframe_budget)


def video_prefix(file_id: str) -> str:
    return f"videos/{file_id}"


def thumb_key(file_id: str, index: int) -> str:
    return f"videos/{file_id}/thumbs/{index}.jpg"


def tracks_key(file_id: str) -> str:
    return f"videos/{file_id}/tracks.bin"


def relposes_key(file_id: str) -> str:
    return f"videos/{file_id}/relposes.f64"


def init_poses_key(file_id: str) -> str:
    return f"videos/{file_id}/init_poses.f64"


def solution_key(file_id: str) -> str:
    return f"videos/{file_id}/solution.json"
