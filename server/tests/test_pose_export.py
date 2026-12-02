from __future__ import annotations

import json
import sys
import types
from typing import Any

import numpy as np

from pandora_server.domain.entities import Video
from pandora_server.domain.geometry import Pose, quat_to_rot, rot_to_quat
from pandora_server.domain.pose_export import blender_keyframes, export_blender, export_json
from tests import synth


def _solution(poses: list[Pose]) -> dict[str, Any]:
    return {
        "file_id": "vid", "solve_id": "s1", "revision": 3, "stale": False, "gauge_notes": [],
        "trails": [{"trail_id": "vid:t0", "S_world_trail": {"t": [0, 0, 0], "q": [1, 0, 0, 0], "s": 1.0}}],
        "frames": [
            {"frame_id": f"vid:{i}", "index": i, "trail_id": "vid:t0", "T_world_frame": p.to_json()}
            for i, p in enumerate(poses)
        ],
        "objects": [], "features": [], "residuals": [],
    }  # fmt: skip


VIDEO = Video(
    "vid", "pinhole", {"cx": 900.0, "cy": 500.0, "f": 1500.0}, "handheld", "slow", width=1920, height=1080, fps=29.97
)


def test_blender_camera_convention() -> None:
    # Our camera: x right, y down, z forward. Blender camera: x right, y up, looks along −z.
    poses = [Pose(synth.look_rotation(yaw, 0.2, 0.1), np.array([1.0, 2.0, 3.0])) for yaw in (0.0, 1.0, 2.5, 3.5, 5.0)]
    keys = blender_keyframes(_solution(poses))
    for pose, key in zip(poses, keys, strict=True):
        rb = quat_to_rot(key["rotation_quaternion"])
        np.testing.assert_allclose(rb @ [0, 0, -1], pose.r @ [0, 0, 1], atol=1e-12)  # viewing direction
        np.testing.assert_allclose(rb @ [0, 1, 0], pose.r @ [0, -1, 0], atol=1e-12)  # up
        np.testing.assert_allclose(rb @ [1, 0, 0], pose.r @ [1, 0, 0], atol=1e-12)  # right
        assert key["location"] == [1.0, 2.0, 3.0]
    assert [k["frame"] for k in keys] == [1, 2, 3, 4, 5]
    # a level camera heading along world +X looks along +X in Blender too, with Z up
    level = blender_keyframes(_solution([Pose(synth.look_rotation(0.0), np.zeros(3))]))[0]
    rb = quat_to_rot(level["rotation_quaternion"])
    np.testing.assert_allclose(rb @ [0, 0, -1], [1, 0, 0], atol=1e-12)
    np.testing.assert_allclose(rb @ [0, 1, 0], [0, 0, 1], atol=1e-12)
    # quaternion signs are continuous (no flips between neighbouring keyframes)
    qs = np.array([k["rotation_quaternion"] for k in keys])
    assert (np.einsum("ij,ij->i", qs[:-1], qs[1:]) > 0).all()


class _Recorder:
    def __init__(self) -> None:
        self.keyframes: list[tuple[str, int, Any]] = []
        self.location: Any = None
        self.rotation_quaternion: Any = None
        self.rotation_mode = ""

    def keyframe_insert(self, data_path: str, frame: int) -> None:
        self.keyframes.append((data_path, frame, list(getattr(self, data_path))))


def _fake_bpy() -> tuple[types.ModuleType, _Recorder, Any]:
    cam_obj = _Recorder()
    cam_data = types.SimpleNamespace(sensor_width=36.0)
    render = types.SimpleNamespace()
    scene = types.SimpleNamespace(
        render=render, collection=types.SimpleNamespace(objects=types.SimpleNamespace(link=lambda o: None)),
        frame_set=lambda f: None,
    )  # fmt: skip
    bpy = types.ModuleType("bpy")
    bpy.context = types.SimpleNamespace(scene=scene)  # type: ignore[attr-defined]
    bpy.data = types.SimpleNamespace(  # type: ignore[attr-defined]
        cameras=types.SimpleNamespace(new=lambda name: cam_data),
        objects=types.SimpleNamespace(new=lambda name, d: cam_obj),
    )
    return bpy, cam_obj, (scene, cam_data)


def test_blender_script_is_self_contained_and_runs(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    poses = [Pose(synth.look_rotation(0.1 * i), np.array([float(i), 0.0, 1.5])) for i in range(4)]
    script = export_blender(VIDEO, _solution(poses))
    bpy, cam, (scene, cam_data) = _fake_bpy()
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    exec(compile(script, "pandora_blender.py", "exec"), {"__name__": "__main__"})  # only needs bpy + stdlib
    assert cam.rotation_mode == "QUATERNION"
    locs = [k for k in cam.keyframes if k[0] == "location"]
    rots = [k for k in cam.keyframes if k[0] == "rotation_quaternion"]
    assert [k[1] for k in locs] == [1, 2, 3, 4] and locs[2][2] == [2.0, 0.0, 1.5]
    np.testing.assert_allclose(rots[0][2], rot_to_quat(poses[0].r @ np.diag([1, -1, -1])), atol=1e-12)
    assert (scene.frame_start, scene.frame_end) == (1, 4) and scene.camera is cam
    assert scene.render.resolution_x == 1920 and scene.render.fps == 30
    assert scene.render.fps / scene.render.fps_base == 29.97
    # intrinsics: f [px] → mm on a 36 mm sensor; principal point → lens shift
    assert cam_data.lens == 1500.0 * 36.0 / 1920
    assert cam_data.shift_x == (960 - 900.0) / 1920 and cam_data.shift_y == (500.0 - 540) / 1920


def test_blender_script_for_equirect(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    video = Video("pano", "equirect_360", {}, "stable_level", "slow", width=3840, height=1920, fps=30.0)
    sol = _solution([Pose()])
    sol["file_id"] = "pano"
    bpy, cam, (_scene, cam_data) = _fake_bpy()
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    exec(compile(export_blender(video, sol), "pandora_blender.py", "exec"), {})
    assert cam_data.type == "PANO" and cam_data.panorama_type == "EQUIRECTANGULAR"
    assert len(cam.keyframes) == 2


def test_json_export() -> None:
    poses = [Pose(synth.look_rotation(0.2), np.array([1.0, 0.0, 0.0])), Pose()]
    doc = export_json(VIDEO, _solution(poses))
    json.dumps(doc)
    assert doc["format"] == "pandora-poses" and doc["file_id"] == "vid" and doc["solve_id"] == "s1"
    assert doc["frames"][1]["timestamp"] == 1 / 29.97 and doc["frames"][0]["T_world_frame"]["t"] == [1.0, 0.0, 0.0]
    assert doc["camera_model_params"]["f"] == 1500.0 and "camera" in doc["conventions"]
