"""Request/response models of the HTTP API (contracts/README.md §2)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pandora_server.domain.annotation_types import ANNOTATION_TYPES
from pandora_server.domain.camera_models import CAMERA_MODELS
from pandora_server.domain.entities import ID_PATTERN
from pandora_server.domain.motion import MOTION_TYPES, VELOCITIES

# Enumerations follow the domain registries, so a newly registered type shows up in the schema.
CameraModelType = StrEnum("CameraModelType", {n: n for n in CAMERA_MODELS.names()})  # type: ignore[misc]
MotionType = StrEnum("MotionType", {n: n for n in MOTION_TYPES.names()})  # type: ignore[misc]
Velocity = StrEnum("Velocity", {n: n for n in VELOCITIES.names()})  # type: ignore[misc]
AnnotationType = StrEnum("AnnotationType", {n: n for n in ANNOTATION_TYPES.names()})  # type: ignore[misc]

Id = Annotated[str, Field(pattern=ID_PATTERN)]
Vec3 = Annotated[list[float], Field(min_length=3, max_length=3)]
Quat = Annotated[list[float], Field(min_length=4, max_length=4, description="[w, x, y, z]")]
Pixel = Annotated[list[float], Field(min_length=2, max_length=2, description="[u, v], full-resolution pixels")]


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Error(Model):
    detail: str


class Pose(Model):
    t: Vec3
    q: Quat


class Sim3(Pose):
    s: float


# --- videos -------------------------------------------------------------------------------------------
class VideoCreate(StrictModel):
    file_id: Id
    camera_model_type: CameraModelType
    camera_model_params: dict[str, float] = Field(default_factory=dict)
    motion_type: MotionType
    velocity: Velocity


class Video(Model):
    file_id: str
    filename: str | None
    camera_model_type: CameraModelType
    camera_model_params: dict[str, float]
    motion_type: MotionType
    velocity: Velocity
    status: Literal["created", "processing", "ready", "failed"]
    error: str | None
    width: int | None
    height: int | None
    fps: float | None
    frame_count: int | None
    frames_available: int
    revision: int
    solution_revision: int | None


class Progress(Model):
    stage: Literal["queued", "probe", "decode", "track", "cut", "init", "done", "failed"]
    fraction: float = Field(ge=0, le=1)
    eta_seconds: float | None
    message: str


class ThumbnailEvent(Model):
    frame_id: str
    index: int
    url: str


class FrameInfo(Model):
    frame_id: str
    index: int
    timestamp: float
    trail_id: str | None


class Trail(Model):
    trail_id: str
    start_index: int
    end_index: int
    frame_count: int


# --- objects / annotations ----------------------------------------------------------------------------
class PointFeatureGeometry(StrictModel):
    offset: Vec3


class EdgeLineGeometry(StrictModel):
    point: Vec3
    direction: Vec3


class CylinderSilhouetteGeometry(StrictModel):
    origin: Vec3
    axis: Vec3
    radius: float


Geometry = PointFeatureGeometry | EdgeLineGeometry | CylinderSilhouetteGeometry


class AnnotationParams(StrictModel):
    frame_id: str
    pixels: Annotated[list[Pixel], Field(min_length=1, max_length=2)]
    feature_id: Id | None = None
    geometry: Geometry | None = None
    free: bool = False
    sigma_px: float = Field(default=2.0, gt=0)


class AnnotationCreate(StrictModel):
    annotation_type: AnnotationType
    annotation_params: AnnotationParams


class Annotation(Model):
    annotation_id: str
    object_id: str
    feature_id: str
    annotation_type: AnnotationType
    frame_id: str
    file_id: str
    pixels: list[Pixel]
    sigma_px: float


class Feature(Model):
    feature_id: str
    object_id: str
    annotation_type: AnnotationType
    geometry: Geometry | None
    free: bool


class ObjectInfo(Model):
    object_id: str
    features: list[Feature]


# --- observations -------------------------------------------------------------------------------------
class PositionObservation(StrictModel):
    value: Vec3
    accuracy: float = Field(gt=0, description="metres")


class TiltObservation(StrictModel):
    pitch: float
    roll: float
    accuracy: float = Field(gt=0, description="radians")


class YawObservation(StrictModel):
    value: float
    accuracy: float = Field(gt=0, description="radians")


class CameraObservationIn(StrictModel):
    position: PositionObservation | None = None
    tilt: TiltObservation | None = None
    yaw: YawObservation | None = None


class CameraObservation(Model):
    observation_id: str
    frame_id: str
    file_id: str
    position: PositionObservation | None = None
    tilt: TiltObservation | None = None
    yaw: YawObservation | None = None


class ScaleObservationIn(StrictModel):
    object_a_id: Id
    object_a_offset: Vec3
    object_b_id: Id
    object_b_offset: Vec3
    distance_a_b: float = Field(gt=0, description="metres")
    accuracy: float = Field(default=0.01, gt=0, description="metres")


class ScaleObservation(ScaleObservationIn):
    model_config = ConfigDict(extra="ignore")
    observation_id: str


# --- solving ------------------------------------------------------------------------------------------
class SolveCreate(StrictModel):
    file_ids: list[Id] | None = None


class Solve(Model):
    solve_id: str
    status: Literal["queued", "running", "done", "failed"]
    stage: str
    fraction: float = Field(ge=0, le=1)
    file_ids: list[str]
    error: str | None
    summary: dict[str, Any] | None


class SolutionFrame(Model):
    frame_id: str
    index: int
    trail_id: str | None
    T_world_frame: Pose


class SolutionTrail(Model):
    trail_id: str
    S_world_trail: Sim3


class SolutionObject(Model):
    object_id: str
    T_world_object: Pose


class SolutionFeature(Model):
    feature_id: str
    object_id: str
    annotation_type: AnnotationType
    geometry: Geometry


class Residual(Model):
    ref_id: str
    kind: Literal["annotation", "camera_observation", "scale_observation"]
    type: str
    chi2: float


class VideoSolution(Model):
    file_id: str
    solve_id: str | None
    revision: int | None
    stale: bool
    frames: list[SolutionFrame]
    trails: list[SolutionTrail]
    objects: list[SolutionObject]
    features: list[SolutionFeature]
    residuals: list[Residual]
    gauge_notes: list[str]


# --- misc ---------------------------------------------------------------------------------------------
class CameraModelInfo(Model):
    type: str
    params: list[str]


class AnnotationTypeInfo(Model):
    type: str
    pixel_count: int
    geometry_fields: list[str]


class Capabilities(Model):
    version: str
    camera_models: list[CameraModelInfo]
    motion_types: list[str]
    velocities: list[str]
    annotation_types: list[AnnotationTypeInfo]
    observation_types: list[str]
    engine: dict[str, Any]


class Health(Model):
    status: Literal["ok"]
    version: str
    engine_version: str | None
    #: git commit of the server build, of the engine binary and of the UI bundle (null when unknown)
    git_sha: str | None = None
    engine_git_sha: str | None = None
    ui_git_sha: str | None = None
    data_total_bytes: int | None = None
    data_free_bytes: int | None = None


class UploadStatus(Model):
    """State of a chunked upload."""

    received: int = Field(ge=0, description="bytes stored so far = offset of the next chunk")
    video: Video | None = Field(default=None, description="set by the last chunk: processing has started")
