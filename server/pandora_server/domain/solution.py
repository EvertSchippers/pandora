"""Turn engine solutions (or the trail-local initialisation) into the API's ``VideoSolution``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import numpy.typing as npt

from pandora_server.domain.annotation_types import ANNOTATION_TYPES
from pandora_server.domain.entities import Trail, Video, make_frame_id, parse_frame_id
from pandora_server.domain.geometry import Sim3
from pandora_server.domain.problem_builder import FactorRef


class SolutionFormatError(ValueError):
    pass


def _check_pose(where: str, pose: Any, sim: bool = False) -> None:
    ok = (
        isinstance(pose, dict)
        and isinstance(pose.get("t"), list)
        and len(pose["t"]) == 3
        and isinstance(pose.get("q"), list)
        and len(pose["q"]) == 4
        and all(isinstance(v, int | float) and np.isfinite(v) for v in (*pose["t"], *pose["q"]))
        and (not sim or (isinstance(pose.get("s"), int | float) and np.isfinite(pose["s"])))
    )
    if not ok:
        raise SolutionFormatError(f"{where}: malformed pose")


def validate_solution(solution: Any, *, require_world: bool) -> None:
    """Structural check of a ``solution.json`` (the parts the server relies on)."""
    if not isinstance(solution, dict):
        raise SolutionFormatError("solution is not an object")
    if solution.get("format_version") != 1:
        raise SolutionFormatError(f"unsupported format_version {solution.get('format_version')!r}")
    if solution.get("status") not in ("converged", "max_iterations", "failed"):
        raise SolutionFormatError(f"invalid status {solution.get('status')!r}")
    frames = solution.get("frames")
    if not isinstance(frames, list):
        raise SolutionFormatError("'frames' missing")
    for f in frames:
        if not isinstance(f, dict) or not isinstance(f.get("id"), str):
            raise SolutionFormatError("frame without id")
        _check_pose(f"frame {f['id']} T_trail_frame", f.get("T_trail_frame"))
        if require_world:
            _check_pose(f"frame {f['id']} T_world_frame", f.get("T_world_frame"))
    if require_world:
        for t in solution.get("trails", []):
            _check_pose(f"trail {t.get('id')}", t.get("S_world_trail"), sim=True)
        for o in solution.get("objects", []):
            _check_pose(f"object {o.get('id')}", o.get("T_world_object"))


def trail_of_frame(trails: Sequence[Trail], index: int) -> Trail | None:
    for t in trails:
        if t.start_index <= index <= t.end_index:
            return t
    return None


def initial_video_solution(
    video: Video, trails: Sequence[Trail], init_poses: npt.NDArray[np.float64] | None
) -> dict[str, Any]:
    """``VideoSolution`` before the first solve: trail-local poses, identity similarities."""
    frames = []
    for trail in trails:
        for i in range(trail.start_index, trail.end_index + 1):
            if init_poses is None or i >= len(init_poses) or init_poses[i, 0] < 0.5:
                continue
            frames.append(
                {
                    "frame_id": make_frame_id(video.file_id, i),
                    "index": i,
                    "trail_id": trail.trail_id,
                    "T_world_frame": {
                        "t": [float(v) for v in init_poses[i, 1:4]],
                        "q": [float(v) for v in init_poses[i, 4:8]],
                    },
                }
            )
    return {
        "file_id": video.file_id,
        "solve_id": None,
        "revision": None,
        "stale": False,
        "frames": frames,
        "trails": [{"trail_id": t.trail_id, "S_world_trail": Sim3().to_json()} for t in trails],
        "objects": [],
        "features": [],
        "residuals": [],
        "gauge_notes": ["not solved yet: poses are trail-local (each trail has its own origin and scale)"],
    }


def video_solution_from_engine(
    file_id: str,
    solve_id: str,
    revision: int,
    solution: dict[str, Any],
    factor_refs: dict[str, FactorRef],
) -> dict[str, Any]:
    """Extract one video's ``VideoSolution`` (without ``stale``) from an engine solution."""
    frames = []
    trail_ids: set[str] = set()
    for f in solution.get("frames", []):
        fid, index = parse_frame_id(f["id"])
        if fid != file_id:
            continue
        trail_ids.add(f.get("trail", ""))
        frames.append(
            {
                "frame_id": f["id"],
                "index": index,
                "trail_id": f.get("trail"),
                "T_world_frame": f["T_world_frame"],
            }
        )
    frames.sort(key=lambda f: f["index"])
    residuals = []
    for fac in solution.get("factors", []):
        ref = factor_refs.get(fac.get("id", ""))
        if ref is None or (ref.file_id is not None and ref.file_id != file_id):
            continue
        residuals.append(
            {"ref_id": ref.ref_id, "kind": ref.kind, "type": ref.type, "chi2": float(fac.get("chi2", 0.0))}
        )
    return {
        "file_id": file_id,
        "solve_id": solve_id,
        "revision": revision,
        "frames": frames,
        "trails": [
            {"trail_id": t["id"], "S_world_trail": t["S_world_trail"]}
            for t in solution.get("trails", [])
            if t["id"] in trail_ids
        ],
        "objects": [{"object_id": o["id"], "T_world_object": o["T_world_object"]} for o in solution.get("objects", [])],
        "features": [
            {
                "feature_id": f["id"],
                "object_id": f["object"],
                "annotation_type": f["type"],
                "geometry": {
                    k: v for k, v in f["geometry"].items() if k in ANNOTATION_TYPES.get(f["type"]).geometry_fields
                },
            }
            for f in solution.get("features", [])
            if isinstance(f.get("geometry"), dict) and f.get("type") in ANNOTATION_TYPES
        ],
        "residuals": residuals,
        "gauge_notes": [str(n) for n in solution.get("gauge_notes", [])],
    }
