"""Ports: the interfaces the application layer depends on. Adapters implement them."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, BinaryIO, Protocol

import numpy as np
import numpy.typing as npt

from pandora_server.domain.camera_models import CameraModel
from pandora_server.domain.entities import (
    Annotation,
    CameraObservation,
    Feature,
    Job,
    ScaleObservation,
    Solve,
    Trail,
    Video,
    VideoInfo,
)
from pandora_server.domain.motion import TrackerParams
from pandora_server.domain.trail_cutting import FrameStat


class Clock(Protocol):
    def now(self) -> float:
        """Monotonic seconds."""
        ...


class Repository(Protocol):
    """Metadata store. Returned entities are copies; persist changes with the ``save_*`` methods."""

    # videos
    def add_video(self, video: Video) -> None: ...
    def get_video(self, file_id: str) -> Video | None: ...
    def list_videos(self) -> list[Video]: ...
    def update_video(self, file_id: str, **fields: Any) -> Video: ...
    def delete_video(self, file_id: str) -> None: ...
    def bump_revision(self, file_ids: Sequence[str] | None) -> None:
        """Increment ``revision`` of the given videos (``None`` = all videos)."""
        ...

    # trails
    def replace_trails(self, file_id: str, trails: Sequence[Trail]) -> None: ...
    def list_trails(self, file_id: str) -> list[Trail]: ...

    # objects / features / annotations
    def ensure_object(self, object_id: str) -> bool: ...
    def list_objects(self) -> list[str]: ...
    def delete_object(self, object_id: str) -> bool: ...
    def add_feature(self, feature: Feature) -> None: ...
    def get_feature(self, feature_id: str) -> Feature | None: ...
    def list_features(self) -> list[Feature]: ...
    def add_annotation(self, annotation: Annotation) -> None: ...
    def get_annotation(self, annotation_id: str) -> Annotation | None: ...
    def list_annotations(
        self, file_id: str | None = None, frame_id: str | None = None, object_id: str | None = None
    ) -> list[Annotation]: ...
    def delete_annotation(self, annotation_id: str) -> bool: ...

    # observations
    def add_camera_observation(self, obs: CameraObservation) -> None: ...
    def get_camera_observation(self, observation_id: str) -> CameraObservation | None: ...
    def list_camera_observations(self, file_id: str | None = None) -> list[CameraObservation]: ...
    def delete_camera_observation(self, observation_id: str) -> bool: ...
    def add_scale_observation(self, obs: ScaleObservation) -> None: ...
    def get_scale_observation(self, observation_id: str) -> ScaleObservation | None: ...
    def list_scale_observations(self) -> list[ScaleObservation]: ...
    def delete_scale_observation(self, observation_id: str) -> bool: ...

    # solves
    def save_solve(self, solve: Solve) -> None: ...
    def get_solve(self, solve_id: str) -> Solve | None: ...
    def list_solve_ids(self) -> list[str]:
        """All solve ids, oldest first."""
        ...


class JobQueue(Protocol):
    """Persistent FIFO of background jobs; at most one is running at a time."""

    def enqueue(self, kind: str, ref_id: str) -> Job: ...
    def claim_next(self) -> Job | None:
        """Mark the oldest queued job as running and return it."""
        ...

    def save_state(self, job_id: int, state: dict[str, Any]) -> None: ...
    def finish(self, job_id: int, status: str) -> None: ...
    def requeue_running(self) -> int:
        """After a restart: put interrupted jobs back in the queue (keeping their checkpoints)."""
        ...

    def cancel(self, kind: str, ref_id: str) -> None: ...
    def is_cancelled(self, job_id: int) -> bool: ...


class BlobStore(Protocol):
    """Bulk files addressed by ``/``-separated keys."""

    def exists(self, key: str) -> bool: ...
    def size(self, key: str) -> int: ...
    def read_bytes(self, key: str) -> bytes: ...
    def write_bytes(self, key: str, data: bytes) -> None:
        """Atomic replace."""
        ...

    def open_write(self, key: str) -> BinaryIO:
        """Streamed write to a temporary name; becomes visible atomically on ``close()``."""
        ...

    def open_append(self, key: str) -> BinaryIO: ...
    def truncate(self, key: str, size: int) -> None: ...
    def read_array(self, key: str, dtype: Any, offset: int = 0) -> npt.NDArray[Any]:
        """Read-only array view of a file (memory-mapped where possible)."""
        ...

    def delete(self, key: str) -> None: ...
    def delete_prefix(self, prefix: str) -> None: ...
    def rename(self, src: str, dst: str) -> None: ...
    def disk_usage(self) -> tuple[int, int]:
        """(total, free) bytes of the underlying volume."""
        ...


@dataclass
class DecodedFrame:
    index: int
    gray: npt.NDArray[np.uint8]  # tracking image (possibly downscaled)
    thumbnail_jpeg: bytes | None


class FrameSource(Protocol):
    def probe(self, source_key: str) -> VideoInfo: ...
    def tracking_size(self, info: VideoInfo) -> tuple[int, int]:
        """Width/height of the images ``decode`` yields."""
        ...

    def decode(
        self, source_key: str, info: VideoInfo, start_index: int = 0, thumbnails_from: int = 0
    ) -> Iterator[DecodedFrame]:
        """Decode sequentially from ``start_index`` with a single decoder process.

        Thumbnails are produced for frames with ``index >= thumbnails_from``.
        """
        ...

    def get_frame(self, file_id: str, source_key: str, index: int, fps: float) -> bytes:
        """Full-resolution JPEG of one frame."""
        ...

    def forget(self, file_id: str) -> None:
        """Drop cached frames of a deleted video."""
        ...


@dataclass
class FrameTracks:
    """Tracker output for one frame."""

    index: int
    track_ids: npt.NDArray[np.uint32]  # tracks alive in this frame, ascending
    bearings: npt.NDArray[np.float32]  # (N, 3) unit bearings, camera frame
    stat: FrameStat
    #: relative pose of the step from the previous frame: R_to_from (as [w,x,y,z]) and t_dir
    rel_q: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)
    rel_t: tuple[float, float, float] = (0.0, 0.0, 0.0)


class TrackingSession(Protocol):
    def process(self, index: int, gray: npt.NDArray[np.uint8]) -> FrameTracks: ...


class Tracker(Protocol):
    def start(
        self,
        camera: CameraModel,
        image_size: tuple[int, int],
        params: TrackerParams,
        first_track_id: int = 0,
        seed: int = 0,
    ) -> TrackingSession:
        """``camera`` is the full-resolution model; ``image_size`` the tracking image's (w, h)."""
        ...


@dataclass(frozen=True)
class TrackSlice:
    """Part of a video's tracks file to feed to the engine."""

    key: str  # blob key of a tracks.bin
    frame_offset: int = 0
    track_offset: int = 0
    start_index: int | None = None  # video-local inclusive frame range; None = everything
    end_index: int | None = None


ProgressCallback = Callable[[str, float, str], None]


class SolverError(RuntimeError):
    pass


class SolverUnavailableError(SolverError):
    """The engine cannot be run at all (binary missing)."""


class Solver(Protocol):
    def capabilities(self) -> dict[str, Any]: ...
    def init(
        self,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        on_progress: ProgressCallback,
    ) -> dict[str, Any]:
        """Run trail-local initialisation; ``workdir`` is a blob-key prefix for problem/solution files."""
        ...

    def solve(
        self,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        on_progress: ProgressCallback,
    ) -> dict[str, Any]: ...
