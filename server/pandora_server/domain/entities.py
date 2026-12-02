"""Domain entities (plain dataclasses, no I/O)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
_ID_RE = re.compile(ID_PATTERN)


class DomainError(Exception):
    """Base class; ``status`` is the HTTP status the API layer maps the error to."""

    status = 400


class NotFoundError(DomainError):
    status = 404


class ConflictError(DomainError):
    status = 409


class InsufficientStorageError(DomainError):
    status = 507


class ValidationError(DomainError):
    status = 422


def check_id(kind: str, value: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise ValidationError(f"{kind} must match [A-Za-z0-9_-]{{1,64}}")
    return value


def make_frame_id(file_id: str, index: int) -> str:
    return f"{file_id}:{index}"


def parse_frame_id(frame_id: str) -> tuple[str, int]:
    file_id, sep, idx = frame_id.rpartition(":")
    if not sep or not _ID_RE.match(file_id) or not idx.isdigit():
        raise ValidationError(f"malformed frame_id '{frame_id}'")
    return file_id, int(idx)


def make_trail_id(file_id: str, n: int) -> str:
    return f"{file_id}:t{n}"


@dataclass
class Video:
    file_id: str
    camera_model_type: str
    camera_model_params: dict[str, float]
    motion_type: str
    velocity: str
    filename: str | None = None
    status: str = "created"  # created | processing | ready | failed
    error: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    frame_count: int | None = None
    frames_available: int = 0
    revision: int = 0
    solution_revision: int | None = None
    # internal (not part of the API schema)
    source_key: str | None = None
    solve_id: str | None = None
    track_count: int = 0
    thumbnails_complete: bool = False


@dataclass
class Trail:
    trail_id: str
    file_id: str
    start_index: int
    end_index: int  # inclusive

    @property
    def frame_count(self) -> int:
        return self.end_index - self.start_index + 1


@dataclass
class Feature:
    feature_id: str
    object_id: str
    annotation_type: str
    geometry: dict[str, Any] | None
    free: bool = False


@dataclass
class Annotation:
    annotation_id: str
    object_id: str
    feature_id: str
    annotation_type: str
    frame_id: str
    file_id: str
    pixels: list[list[float]]
    sigma_px: float = 2.0

    @property
    def frame_index(self) -> int:
        return parse_frame_id(self.frame_id)[1]


@dataclass
class CameraObservation:
    observation_id: str
    frame_id: str
    file_id: str
    position: dict[str, Any] | None = None  # {value: [x, y, z], accuracy: m}
    tilt: dict[str, Any] | None = None  # {pitch, roll, accuracy} rad
    yaw: dict[str, Any] | None = None  # {value, accuracy} rad

    @property
    def frame_index(self) -> int:
        return parse_frame_id(self.frame_id)[1]


@dataclass
class ScaleObservation:
    observation_id: str
    object_a_id: str
    object_a_offset: list[float]
    object_b_id: str
    object_b_offset: list[float]
    distance_a_b: float
    accuracy: float = 0.01


@dataclass
class Solve:
    solve_id: str
    file_ids: list[str]
    status: str = "queued"  # queued | running | done | failed
    stage: str = "queued"
    fraction: float = 0.0
    error: str | None = None
    summary: dict[str, Any] | None = None


@dataclass
class Progress:
    stage: str  # queued | probe | decode | track | cut | init | done | failed
    fraction: float
    eta_seconds: float | None
    message: str = ""


@dataclass
class Job:
    job_id: int
    kind: str  # "process" | "solve"
    ref_id: str
    status: str = "queued"  # queued | running | done | failed | cancelled
    state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VideoInfo:
    """Result of probing a source file."""

    width: int
    height: int
    fps: float
    frame_count: int | None
