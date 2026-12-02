"""In-memory adapters and fakes: used by unit tests and by ``PANDORA_ENGINE_BIN=fake``."""

from __future__ import annotations

import copy
import dataclasses
import io
import json
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any, BinaryIO, cast

import numpy as np
import numpy.typing as npt

from pandora_server.domain.camera_models import CameraModel
from pandora_server.domain.entities import (
    Annotation,
    CameraObservation,
    Feature,
    Job,
    NotFoundError,
    ScaleObservation,
    Solve,
    Trail,
    Video,
    VideoInfo,
)
from pandora_server.domain.geometry import Pose, Sim3, chain_relative_poses, quat_to_rot
from pandora_server.domain.motion import TrackerParams
from pandora_server.domain.trail_cutting import FrameStat
from pandora_server.ports import (
    DecodedFrame,
    FrameTracks,
    ProgressCallback,
    SolverError,
    TrackingSession,
    TrackSlice,
)


class SystemClock:
    def now(self) -> float:
        return time.monotonic()


class FakeClock:
    def __init__(self, start: float = 0.0, step: float = 0.0) -> None:
        self.t = start
        self.step = step

    def now(self) -> float:
        self.t += self.step
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class InMemoryRepository:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.videos: dict[str, Video] = {}
        self.trails: dict[str, list[Trail]] = {}
        self.objects: dict[str, None] = {}
        self.features: dict[str, Feature] = {}
        self.annotations: dict[str, Annotation] = {}
        self.camera_observations: dict[str, CameraObservation] = {}
        self.scale_observations: dict[str, ScaleObservation] = {}
        self.solves: dict[str, Solve] = {}

    # videos
    def add_video(self, video: Video) -> None:
        with self._lock:
            if video.file_id in self.videos:
                raise ValueError("duplicate video")
            self.videos[video.file_id] = copy.deepcopy(video)

    def get_video(self, file_id: str) -> Video | None:
        with self._lock:
            return copy.deepcopy(self.videos.get(file_id))

    def list_videos(self) -> list[Video]:
        with self._lock:
            return copy.deepcopy(list(self.videos.values()))

    def update_video(self, file_id: str, **fields: Any) -> Video:
        with self._lock:
            if file_id not in self.videos:
                raise NotFoundError(f"video '{file_id}' not found")
            self.videos[file_id] = dataclasses.replace(self.videos[file_id], **fields)
            return copy.deepcopy(self.videos[file_id])

    def delete_video(self, file_id: str) -> None:
        with self._lock:
            self.videos.pop(file_id, None)
            self.trails.pop(file_id, None)
            self.annotations = {k: a for k, a in self.annotations.items() if a.file_id != file_id}
            self.camera_observations = {k: o for k, o in self.camera_observations.items() if o.file_id != file_id}

    def bump_revision(self, file_ids: Sequence[str] | None) -> None:
        with self._lock:
            for fid in list(self.videos) if file_ids is None else dict.fromkeys(file_ids):
                if fid in self.videos:
                    self.videos[fid].revision += 1

    # trails
    def replace_trails(self, file_id: str, trails: Sequence[Trail]) -> None:
        with self._lock:
            self.trails[file_id] = copy.deepcopy(sorted(trails, key=lambda t: t.start_index))

    def list_trails(self, file_id: str) -> list[Trail]:
        with self._lock:
            return copy.deepcopy(self.trails.get(file_id, []))

    # objects / features / annotations
    def ensure_object(self, object_id: str) -> bool:
        with self._lock:
            if object_id in self.objects:
                return False
            self.objects[object_id] = None
            return True

    def list_objects(self) -> list[str]:
        with self._lock:
            return list(self.objects)

    def delete_object(self, object_id: str) -> bool:
        with self._lock:
            existed = object_id in self.objects
            self.objects.pop(object_id, None)
            self.features = {k: f for k, f in self.features.items() if f.object_id != object_id}
            self.annotations = {k: a for k, a in self.annotations.items() if a.object_id != object_id}
            self.scale_observations = {
                k: o for k, o in self.scale_observations.items() if object_id not in (o.object_a_id, o.object_b_id)
            }
            return existed

    def add_feature(self, feature: Feature) -> None:
        with self._lock:
            self.features[feature.feature_id] = copy.deepcopy(feature)

    def get_feature(self, feature_id: str) -> Feature | None:
        with self._lock:
            return copy.deepcopy(self.features.get(feature_id))

    def list_features(self) -> list[Feature]:
        with self._lock:
            return copy.deepcopy(list(self.features.values()))

    def add_annotation(self, annotation: Annotation) -> None:
        with self._lock:
            self.annotations[annotation.annotation_id] = copy.deepcopy(annotation)

    def get_annotation(self, annotation_id: str) -> Annotation | None:
        with self._lock:
            return copy.deepcopy(self.annotations.get(annotation_id))

    def list_annotations(
        self, file_id: str | None = None, frame_id: str | None = None, object_id: str | None = None
    ) -> list[Annotation]:
        with self._lock:
            return copy.deepcopy(
                [
                    a
                    for a in self.annotations.values()
                    if (file_id is None or a.file_id == file_id)
                    and (frame_id is None or a.frame_id == frame_id)
                    and (object_id is None or a.object_id == object_id)
                ]
            )

    def delete_annotation(self, annotation_id: str) -> bool:
        with self._lock:
            return self.annotations.pop(annotation_id, None) is not None

    # observations
    def add_camera_observation(self, obs: CameraObservation) -> None:
        with self._lock:
            self.camera_observations[obs.observation_id] = copy.deepcopy(obs)

    def get_camera_observation(self, observation_id: str) -> CameraObservation | None:
        with self._lock:
            return copy.deepcopy(self.camera_observations.get(observation_id))

    def list_camera_observations(self, file_id: str | None = None) -> list[CameraObservation]:
        with self._lock:
            return copy.deepcopy(
                [o for o in self.camera_observations.values() if file_id is None or o.file_id == file_id]
            )

    def delete_camera_observation(self, observation_id: str) -> bool:
        with self._lock:
            return self.camera_observations.pop(observation_id, None) is not None

    def add_scale_observation(self, obs: ScaleObservation) -> None:
        with self._lock:
            self.scale_observations[obs.observation_id] = copy.deepcopy(obs)

    def get_scale_observation(self, observation_id: str) -> ScaleObservation | None:
        with self._lock:
            return copy.deepcopy(self.scale_observations.get(observation_id))

    def list_scale_observations(self) -> list[ScaleObservation]:
        with self._lock:
            return copy.deepcopy(list(self.scale_observations.values()))

    def delete_scale_observation(self, observation_id: str) -> bool:
        with self._lock:
            return self.scale_observations.pop(observation_id, None) is not None

    # solves
    def save_solve(self, solve: Solve) -> None:
        with self._lock:
            self.solves[solve.solve_id] = copy.deepcopy(solve)

    def get_solve(self, solve_id: str) -> Solve | None:
        with self._lock:
            return copy.deepcopy(self.solves.get(solve_id))

    def list_solve_ids(self) -> list[str]:
        with self._lock:
            return list(self.solves)


class InMemoryJobQueue:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.jobs: dict[int, Job] = {}
        self._next = 1

    def enqueue(self, kind: str, ref_id: str) -> Job:
        with self._lock:
            job = Job(self._next, kind, ref_id)
            self.jobs[job.job_id] = job
            self._next += 1
            return copy.deepcopy(job)

    def claim_next(self) -> Job | None:
        with self._lock:
            for job in self.jobs.values():
                if job.status == "queued":
                    job.status = "running"
                    return copy.deepcopy(job)
            return None

    def save_state(self, job_id: int, state: dict[str, Any]) -> None:
        with self._lock:
            self.jobs[job_id].state = copy.deepcopy(state)

    def finish(self, job_id: int, status: str) -> None:
        with self._lock:
            if self.jobs[job_id].status != "cancelled":
                self.jobs[job_id].status = status

    def requeue_running(self) -> int:
        with self._lock:
            n = 0
            for job in self.jobs.values():
                if job.status == "running":
                    job.status = "queued"
                    n += 1
            return n

    def cancel(self, kind: str, ref_id: str) -> None:
        with self._lock:
            for job in self.jobs.values():
                if job.kind == kind and job.ref_id == ref_id and job.status in ("queued", "running"):
                    job.status = "cancelled"

    def is_cancelled(self, job_id: int) -> bool:
        with self._lock:
            return job_id not in self.jobs or self.jobs[job_id].status == "cancelled"


class _MemFile(io.BytesIO):
    def __init__(self, store: InMemoryBlobStore, key: str, initial: bytes = b"") -> None:
        super().__init__()
        self.write(initial)
        self._store, self._key = store, key

        self._aborted = False

    def abort(self) -> None:
        self._aborted = True
        self.close()

    def close(self) -> None:
        if not self.closed and not self._aborted:
            self._store.blobs[self._key] = self.getvalue()
        super().close()


class InMemoryBlobStore:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def exists(self, key: str) -> bool:
        return key in self.blobs

    def size(self, key: str) -> int:
        return len(self.blobs[key])

    def read_bytes(self, key: str) -> bytes:
        try:
            return self.blobs[key]
        except KeyError:
            raise FileNotFoundError(key) from None

    def write_bytes(self, key: str, data: bytes) -> None:
        self.blobs[key] = bytes(data)

    def open_write(self, key: str) -> BinaryIO:
        return cast(BinaryIO, _MemFile(self, key))

    def open_append(self, key: str) -> BinaryIO:
        return cast(BinaryIO, _MemFile(self, key, self.blobs.get(key, b"")))

    def truncate(self, key: str, size: int) -> None:
        self.blobs[key] = self.blobs.get(key, b"")[:size]

    def read_array(self, key: str, dtype: Any, offset: int = 0) -> npt.NDArray[Any]:
        dt = np.dtype(dtype)
        data = self.read_bytes(key)
        return np.frombuffer(data, dtype=dt, count=(len(data) - offset) // dt.itemsize, offset=offset)

    def delete(self, key: str) -> None:
        self.blobs.pop(key, None)

    def delete_prefix(self, prefix: str) -> None:
        p = prefix.rstrip("/")
        for k in [k for k in self.blobs if k == p or k.startswith(p + "/")]:
            del self.blobs[k]

    def disk_usage(self) -> tuple[int, int]:
        return 1 << 40, 1 << 40

    def rename(self, src: str, dst: str) -> None:
        self.blobs[dst] = self.blobs.pop(src)


class FakeFrameSource:
    """Yields ``frame_count`` tiny synthetic frames; optionally raises after ``fail_after`` frames."""

    def __init__(self, info: VideoInfo | None = None, fail_after: int | None = None) -> None:
        self.info = info or VideoInfo(width=64, height=32, fps=10.0, frame_count=12)
        self.fail_after = fail_after
        self.decode_calls: list[int] = []
        self.probe_error: Exception | None = None

    def probe(self, source_key: str) -> VideoInfo:
        if self.probe_error is not None:
            raise self.probe_error
        return self.info

    def tracking_size(self, info: VideoInfo) -> tuple[int, int]:
        return info.width, info.height

    def decode(
        self, source_key: str, info: VideoInfo, start_index: int = 0, thumbnails_from: int = 0
    ) -> Iterator[DecodedFrame]:
        self.decode_calls.append(start_index)
        n = info.frame_count or 0
        for i in range(start_index, n):
            if self.fail_after is not None and i >= self.fail_after:
                raise KeyboardInterrupt("simulated crash")
            gray = np.full((info.height, info.width), i % 255, dtype=np.uint8)
            yield DecodedFrame(i, gray, f"thumb-{i}".encode() if i >= thumbnails_from else None)

    def get_frame(self, file_id: str, source_key: str, index: int, fps: float) -> bytes:
        return f"frame-{file_id}-{index}".encode()

    def forget(self, file_id: str) -> None:
        pass


class _FakeSession:
    def __init__(self, camera: CameraModel, n_tracks: int, breaks: set[int], first_track_id: int) -> None:
        self.camera, self.n, self.breaks = camera, n_tracks, breaks
        self.next_id = first_track_id
        self.ids = np.empty(0, dtype=np.uint32)
        self.prev: int | None = None
        rng = np.random.default_rng(1)
        pts = rng.uniform(-1, 1, (n_tracks, 3)) + np.array([0.0, 0.0, 4.0])
        self.points = pts

    def process(self, index: int, gray: npt.NDArray[np.uint8]) -> FrameTracks:
        broken = index in self.breaks
        first = self.prev is None
        tracked = len(self.ids)
        if first or broken:
            self.ids = np.arange(self.next_id, self.next_id + self.n, dtype=np.uint32)
            self.next_id += self.n
        self.prev = index
        # camera moves 0.1 along +x per frame, no rotation
        rel = self.points - np.array([0.1 * index, 0.0, 0.0])
        bearings = (rel / np.linalg.norm(rel, axis=1, keepdims=True)).astype(np.float32)
        stat = FrameStat(index, tracked, 0 if (first or broken) else tracked, not broken)
        return FrameTracks(index, self.ids.copy(), bearings, stat, (1.0, 0.0, 0.0, 0.0), (-1.0, 0.0, 0.0))


class FakeTracker:
    """Deterministic tracker: a fixed point cloud seen by a camera translating along +x.

    ``breaks`` lists frame indices where tracking is lost (pose failure, all tracks restart).
    """

    def __init__(self, n_tracks: int = 20, breaks: Sequence[int] = ()) -> None:
        self.n_tracks = n_tracks
        self.breaks = set(breaks)
        self.sessions: list[_FakeSession] = []

    def start(
        self,
        camera: CameraModel,
        image_size: tuple[int, int],
        params: TrackerParams,
        first_track_id: int = 0,
        seed: int = 0,
    ) -> TrackingSession:
        session = _FakeSession(camera, self.n_tracks, self.breaks, first_track_id)
        self.sessions.append(session)
        return session


def _default_geometry(feature_type: str) -> dict[str, Any]:
    defaults: dict[str, dict[str, Any]] = {
        "point_feature": {"offset": [0.0, 0.0, 0.0]},
        "edge_line": {"point": [0.0, 0.0, 0.0], "direction": [0.0, 0.0, 1.0]},
        "cylinder_silhouette": {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "radius": 0.1},
    }
    return defaults.get(feature_type, {})


class FakeSolver:
    """Stands in for ``pandora-engine``: dead-reckons trail poses from the relative poses and
    echoes the problem back as a contract-shaped solution (no optimisation)."""

    VERSION = "fake-0"

    def __init__(self, fail_with: str | None = None, blobs: Any = None) -> None:
        self.fail_with = fail_with
        self.blobs = blobs  # optional BlobStore: keep problem/solution like the real adapter does
        self.calls: list[tuple[str, dict[str, Any], list[TrackSlice], str]] = []

    def capabilities(self) -> dict[str, Any]:
        return {
            "version": self.VERSION,
            "format_version": 1,
            "factors": [
                "track_bearing",
                "point_feature",
                "edge_line",
                "cylinder_silhouette",
                "camera_position",
                "camera_tilt",
                "camera_yaw",
                "scale_distance",
                "level_prior",
                "yaw_walk_prior",
                "motion_smoothness_prior",
            ],  # fmt: skip
            "feature_types": ["point_feature", "edge_line", "cylinder_silhouette"],
            "commands": ["capabilities", "init", "solve"],
        }

    def _run(
        self,
        command: str,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        cb: ProgressCallback,
    ) -> dict[str, Any]:
        self.calls.append((command, copy.deepcopy(problem), list(tracks), workdir))
        if self.fail_with is not None:
            raise SolverError(self.fail_with)
        cb("init", 0.0, "fake init")
        frames_out: list[dict[str, Any]] = []
        trails_out: list[dict[str, Any]] = []
        for trail in problem["trails"]:
            frames = trail["frames"]
            pos = {f["index"]: i for i, f in enumerate(frames)}
            rel = {
                pos[r["to"]]: (quat_to_rot(r["q"]), np.asarray(r["t_dir"], dtype=np.float64))
                for r in trail.get("relative_poses", [])
                if r["to"] in pos and r["from"] in pos and pos[r["to"]] == pos[r["from"]] + 1
            }
            chained = chain_relative_poses(len(frames), rel)
            sim = Sim3.from_json(trail["S_world_trail"]) if "S_world_trail" in trail else Sim3()
            trails_out.append({"id": trail["id"], "S_world_trail": sim.to_json()})
            for f, pose in zip(frames, chained, strict=True):
                t_tf = Pose.from_json(f["T_trail_frame"]) if "T_trail_frame" in f else pose
                frames_out.append(
                    {
                        "id": f["id"],
                        "index": f["index"],
                        "trail": trail["id"],
                        "T_trail_frame": t_tf.to_json(),
                        "T_world_frame": sim.world_pose(t_tf).to_json(),
                    }
                )
        cb("report", 1.0, "fake done")
        solve = command == "solve"
        solution = {
            "format_version": 1,
            "status": "converged",
            "summary": {
                "iterations": 0,
                "initial_chi2": 0.0,
                "final_chi2": 0.0,
                "time_s": 0.0,
                "message": "fake solver",
            },
            "gauge_notes": ["fake solver: poses are dead-reckoned, nothing was optimised"],
            "trails": trails_out,
            "frames": frames_out,
            "objects": [
                {"id": o["id"], "T_world_object": o.get("T_world_object", Pose().to_json())}
                for o in (problem.get("objects", []) if solve else [])
            ],
            "features": [
                {
                    "id": f["id"],
                    "object": f["object"],
                    "type": f["type"],
                    "geometry": f.get("geometry") or _default_geometry(f["type"]),
                }
                for f in (problem.get("features", []) if solve else [])
            ],
            "factors": [
                {"id": f["id"], "type": f["type"], "chi2": 0.0, "residual": [0.0]}
                for f in (problem.get("factors", []) if solve else [])
            ],
        }
        if self.blobs is not None:
            self.blobs.write_bytes(f"{workdir}/problem.json", json.dumps(problem).encode())
            self.blobs.write_bytes(f"{workdir}/solution.json", json.dumps(solution).encode())
        return solution

    def init(
        self,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        on_progress: ProgressCallback,
    ) -> dict[str, Any]:
        return self._run("init", problem, tracks, workdir, on_progress)

    def solve(
        self,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        on_progress: ProgressCallback,
    ) -> dict[str, Any]:
        return self._run("solve", problem, tracks, workdir, on_progress)
