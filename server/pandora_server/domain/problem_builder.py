"""Build the engine problem (contracts/README.md §3) — a pure function of the stored data."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import numpy.typing as npt

from pandora_server.domain.annotation_types import ANNOTATION_TYPES
from pandora_server.domain.camera_models import create_camera_model
from pandora_server.domain.entities import (
    Annotation,
    CameraObservation,
    Feature,
    ScaleObservation,
    Trail,
    Video,
    make_frame_id,
)
from pandora_server.domain.motion import MOTION_TYPES, VELOCITIES

FORMAT_VERSION = 1

#: columns of the per-video relative-pose table: row i describes the step from frame i−1 to i
RELPOSE_COLUMNS = 8  # ok, qw, qx, qy, qz, tx, ty, tz
#: columns of the per-video initial-pose table: row i is T_trail_frame of frame i
INITPOSE_COLUMNS = 8  # valid, tx, ty, tz, qw, qx, qy, qz


def default_options() -> dict[str, Any]:
    return {
        "max_iterations": 50,
        "threads": 0,
        "track_sigma_rad": 0.003,
        "huber_delta": 2.0,
        "compute_covariance": False,
        "keyframe_stride": 0,
    }


@dataclass
class VideoProblemInput:
    video: Video
    trails: Sequence[Trail]
    frame_offset: int = 0  # added to the video's frame indices to make them unique in the problem
    relposes: npt.NDArray[np.float64] | None = None  # (frame_count, RELPOSE_COLUMNS)
    init_poses: npt.NDArray[np.float64] | None = None  # (frame_count, INITPOSE_COLUMNS)


@dataclass(frozen=True)
class FactorRef:
    kind: str  # annotation | camera_observation | scale_observation
    ref_id: str
    type: str
    file_id: str | None


@dataclass
class BuiltProblem:
    problem: dict[str, Any]
    #: factor id → what it came from (priors are not listed)
    factor_refs: dict[str, FactorRef] = field(default_factory=dict)


def _r(values: Any) -> list[float]:
    return [float(v) for v in values]


def build_trail(
    trail: Trail,
    frame_offset: int,
    relposes: npt.NDArray[np.float64] | None,
    init_poses: npt.NDArray[np.float64] | None,
) -> dict[str, Any]:
    frames: list[dict[str, Any]] = []
    relative: list[dict[str, Any]] = []
    for i in range(trail.start_index, trail.end_index + 1):
        frame: dict[str, Any] = {"id": make_frame_id(trail.file_id, i), "index": i + frame_offset}
        if init_poses is not None and i < len(init_poses) and init_poses[i, 0] > 0.5:
            frame["T_trail_frame"] = {"t": _r(init_poses[i, 1:4]), "q": _r(init_poses[i, 4:8])}
        frames.append(frame)
        if i > trail.start_index and relposes is not None and i < len(relposes) and relposes[i, 0] > 0.5:
            relative.append(
                {
                    "from": i - 1 + frame_offset,
                    "to": i + frame_offset,
                    "q": _r(relposes[i, 1:5]),
                    "t_dir": _r(relposes[i, 5:8]),
                }
            )
    return {"id": trail.trail_id, "frames": frames, "relative_poses": relative}


def build_init_problem(
    trail: Trail,
    relposes: npt.NDArray[np.float64] | None,
    tracks_file: str | None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Problem for ``pandora-engine init`` on a single trail (video-local frame indices)."""
    return {
        "format_version": FORMAT_VERSION,
        "options": {**default_options(), **(options or {})},
        "tracks": {"file": tracks_file} if tracks_file else None,
        "trails": [build_trail(trail, 0, relposes, None)],
        "objects": [],
        "features": [],
        "factors": [],
    }


def build_problem(
    videos: Sequence[VideoProblemInput],
    features: Sequence[Feature],
    annotations: Sequence[Annotation],
    camera_observations: Sequence[CameraObservation],
    scale_observations: Sequence[ScaleObservation],
    tracks_file: str | None = "tracks.bin",
    options: dict[str, Any] | None = None,
) -> BuiltProblem:
    """Assemble trails, objects, features and factors for ``pandora-engine solve``.

    Annotations and camera observations on frames that are not part of any given trail are left
    out, as are features/objects that end up without a sighting and scale observations that
    refer to such objects.
    """
    trails: list[dict[str, Any]] = []
    factors: list[dict[str, Any]] = []
    refs: dict[str, FactorRef] = {}
    frame_ids: set[str] = set()
    cameras = {}
    prior_no = 0

    for vin in sorted(videos, key=lambda v: v.frame_offset):
        video = vin.video
        if video.width is None or video.height is None:
            continue
        cameras[video.file_id] = create_camera_model(
            video.camera_model_type, video.camera_model_params, video.width, video.height
        )
        motion = MOTION_TYPES.get(video.motion_type)
        velocity = VELOCITIES.get(video.velocity)
        for trail in sorted(vin.trails, key=lambda t: t.start_index):
            built = build_trail(trail, vin.frame_offset, vin.relposes, vin.init_poses)
            trails.append(built)
            ids = [f["id"] for f in built["frames"]]
            frame_ids.update(ids)
            for prior in (*motion.orientation_priors(ids), *velocity.smoothness_priors(ids)):
                factors.append({"id": f"p:{prior_no}", **prior})
                prior_no += 1

    feature_by_id = {f.feature_id: f for f in features}
    used_features: dict[str, Feature] = {}
    used_objects: set[str] = set()
    for ann in sorted(annotations, key=lambda a: a.annotation_id):
        feature = feature_by_id.get(ann.feature_id)
        camera = cameras.get(ann.file_id)
        if feature is None or camera is None or ann.frame_id not in frame_ids:
            continue
        atype = ANNOTATION_TYPES.get(ann.annotation_type)
        bearings = camera.unproject(np.asarray(ann.pixels, dtype=np.float64))
        fid = f"a:{ann.annotation_id}"
        factors.append(
            {
                "id": fid,
                "type": atype.type,
                "frame": ann.frame_id,
                "feature": feature.feature_id,
                **atype.factor_fields([_r(b) for b in bearings]),
                "sigma": float(ann.sigma_px * camera.pixel_angle()),
            }
        )
        refs[fid] = FactorRef("annotation", ann.annotation_id, atype.type, ann.file_id)
        used_features[feature.feature_id] = feature
        used_objects.add(feature.object_id)

    for obs in sorted(camera_observations, key=lambda o: o.observation_id):
        if obs.frame_id not in frame_ids:
            continue
        parts: list[dict[str, Any]] = []
        if obs.position is not None:
            parts.append(
                {
                    "type": "camera_position",
                    "position": _r(obs.position["value"]),
                    "sigma": float(obs.position["accuracy"]),
                }
            )
        if obs.tilt is not None:
            parts.append(
                {
                    "type": "camera_tilt",
                    "pitch": float(obs.tilt["pitch"]),
                    "roll": float(obs.tilt["roll"]),
                    "sigma": float(obs.tilt["accuracy"]),
                }
            )
        if obs.yaw is not None:
            parts.append({"type": "camera_yaw", "yaw": float(obs.yaw["value"]), "sigma": float(obs.yaw["accuracy"])})
        for part in parts:
            fid = f"c:{obs.observation_id}:{part['type']}"
            sigma = part.pop("sigma")
            factors.append({"id": fid, "type": part.pop("type"), "frame": obs.frame_id, **part, "sigma": sigma})
            refs[fid] = FactorRef("camera_observation", obs.observation_id, factors[-1]["type"], obs.file_id)

    for sobs in sorted(scale_observations, key=lambda o: o.observation_id):
        if sobs.object_a_id not in used_objects or sobs.object_b_id not in used_objects:
            continue
        fid = f"s:{sobs.observation_id}"
        factors.append(
            {
                "id": fid,
                "type": "scale_distance",
                "object_a": sobs.object_a_id,
                "offset_a": _r(sobs.object_a_offset),
                "object_b": sobs.object_b_id,
                "offset_b": _r(sobs.object_b_offset),
                "distance": float(sobs.distance_a_b),
                "sigma": float(sobs.accuracy),
            }
        )
        refs[fid] = FactorRef("scale_observation", sobs.observation_id, "scale_distance", None)

    problem_features = []
    for f in sorted(used_features.values(), key=lambda f: f.feature_id):
        entry: dict[str, Any] = {"id": f.feature_id, "object": f.object_id, "type": f.annotation_type}
        if f.geometry is not None:
            entry["geometry"] = f.geometry
        entry["free"] = bool(f.free)
        problem_features.append(entry)

    problem = {
        "format_version": FORMAT_VERSION,
        "options": {**default_options(), **(options or {})},
        "tracks": {"file": tracks_file} if tracks_file else None,
        "trails": trails,
        "objects": [{"id": oid, "fixed": False} for oid in sorted(used_objects)],
        "features": problem_features,
        "factors": factors,
    }
    return BuiltProblem(problem, refs)


def choose_keyframe_stride(track_lengths: Any, budget: float = 8e6, max_stride: int = 16) -> int:
    """Engine ``keyframe_stride`` for a problem whose tracks have the given lengths (frames each).

    The cost of one bundle-adjustment iteration grows with the sum of the squared track lengths
    (every landmark couples all the frames that see it), and with a stride ``s`` — only every
    s-th frame is a keyframe, the others are refined pose-only afterwards — it shrinks by about
    ``s²``. The stride is chosen so that this sum stays below ``budget``; it never leaves a
    typical track with fewer than about eight keyframes. 0 = every frame is a keyframe.

    Measured (4 cores): 600 frames of slow 360° footage, tracks ~420 frames long (sum 1.0e8):
    stride 0 → 56 s per solve, stride 4 → 1.8 s, same accuracy (0.11 cm rms on the synthetic clip).
    """
    lengths = np.asarray(track_lengths, dtype=np.float64)
    lengths = lengths[lengths > 0]
    if lengths.size == 0 or budget <= 0:
        return 0
    sum_sq = float((lengths**2).sum())
    if sum_sq <= budget:
        return 0
    wanted = int(np.ceil(np.sqrt(sum_sq / budget)))
    typical = sum_sq / float(lengths.sum())  # length of the track an average observation belongs to
    stride = min(wanted, max_stride, max(1, int(typical // 8)))
    return stride if stride > 1 else 0


def apply_warm_start(problem: dict[str, Any], previous: dict[str, Any]) -> int:
    """Seed ``problem`` with the result of an earlier engine ``solution.json`` (in place).

    A trail is warm-started only as a whole: when the earlier solution has its ``S_world_trail``
    and a ``T_trail_frame`` for every one of its frames, both replace the initial values (they
    share one gauge, so they must not be mixed with the trail-local initialisation). Objects get
    their earlier ``T_world_object`` when at least one trail was warm-started. Returns the
    number of warm-started trails.
    """
    prev_trails = {t["id"]: t.get("S_world_trail") for t in previous.get("trails", []) if isinstance(t, dict)}
    prev_frames = {f["id"]: f.get("T_trail_frame") for f in previous.get("frames", []) if isinstance(f, dict)}
    warm = 0
    for trail in problem.get("trails", []):
        sim = prev_trails.get(trail["id"])
        poses = [prev_frames.get(f["id"]) for f in trail["frames"]]
        if not isinstance(sim, dict) or any(not isinstance(p, dict) for p in poses):
            continue
        trail["S_world_trail"] = sim
        for frame, pose in zip(trail["frames"], poses, strict=True):
            frame["T_trail_frame"] = pose
        warm += 1
    if warm:
        prev_objects = {o["id"]: o.get("T_world_object") for o in previous.get("objects", []) if isinstance(o, dict)}
        for obj in problem.get("objects", []):
            pose = prev_objects.get(obj["id"])
            if isinstance(pose, dict):
                obj["T_world_object"] = pose
    return warm
