"""Pose export: documented JSON and a self-contained Blender import script."""

from __future__ import annotations

import json
from typing import Any

import numpy as np

from pandora_server.domain.entities import Video
from pandora_server.domain.geometry import quat_to_rot, rot_to_quat

#: our camera (x right, y down, z forward) → Blender camera (x right, y up, looks along −z)
CV_TO_BLENDER_CAMERA = np.diag([1.0, -1.0, -1.0])


def export_json(video: Video, solution: dict[str, Any]) -> dict[str, Any]:
    fps = video.fps or 0.0
    return {
        "format": "pandora-poses",
        "version": 1,
        "conventions": {
            "units": "metres, radians, seconds",
            "world": "right-handed, Z up",
            "camera": "x right, y down, z forward",
            "pose": "T_world_frame maps camera coordinates to world: p_world = R(q)·p_cam + t; q = [w, x, y, z]",
        },
        "file_id": video.file_id,
        "filename": video.filename,
        "camera_model_type": video.camera_model_type,
        "camera_model_params": video.camera_model_params,
        "width": video.width,
        "height": video.height,
        "fps": video.fps,
        "solve_id": solution["solve_id"],
        "revision": solution["revision"],
        "stale": solution["stale"],
        "gauge_notes": solution["gauge_notes"],
        "trails": solution["trails"],
        "frames": [
            {
                "frame_id": f["frame_id"],
                "index": f["index"],
                "timestamp": f["index"] / fps if fps else None,
                "trail_id": f["trail_id"],
                "T_world_frame": f["T_world_frame"],
            }
            for f in solution["frames"]
        ],
    }


def blender_keyframes(solution: dict[str, Any]) -> list[dict[str, Any]]:
    """Per frame: Blender frame number, location and ``rotation_quaternion`` of a Blender camera.

    Blender's world is Z up like ours; only the camera axes differ, so
    ``R_world_blendercam = R_world_cam · diag(1, −1, −1)``. Quaternion signs are made continuous
    so that Blender's interpolation does not take the long way round.
    """
    out: list[dict[str, Any]] = []
    prev: np.ndarray | None = None
    for f in solution["frames"]:
        pose = f["T_world_frame"]
        q = rot_to_quat(quat_to_rot(pose["q"]) @ CV_TO_BLENDER_CAMERA)
        if prev is not None and float(np.dot(prev, q)) < 0:
            q = -q
        prev = q
        out.append(
            {
                "frame": int(f["index"]) + 1,  # Blender timelines start at frame 1
                "trail": f["trail_id"],
                "location": [float(v) for v in pose["t"]],
                "rotation_quaternion": [float(v) for v in q],
            }
        )
    return out


_BLENDER_TEMPLATE = '''\
# Pandora ToolBox camera import for Blender (generated; run from Blender's Text Editor or with
#   blender --python this_file.py).
# Creates a camera animated with one keyframe per solved video frame. World: Z up, metres.
# Video frame index i is Blender frame i + 1.
import json

import bpy

DATA = json.loads(r"""
__DATA__
""")


def main():
    scene = bpy.context.scene
    name = "Pandora " + DATA["file_id"]
    cam_data = bpy.data.cameras.new(name)
    cam = bpy.data.objects.new(name, cam_data)
    scene.collection.objects.link(cam)
    cam.rotation_mode = "QUATERNION"

    width, height = DATA["width"], DATA["height"]
    if width and height:
        scene.render.resolution_x = int(width)
        scene.render.resolution_y = int(height)
    if DATA["fps"]:
        scene.render.fps = max(1, round(DATA["fps"]))
        scene.render.fps_base = scene.render.fps / DATA["fps"]

    if DATA["camera_model_type"] == "pinhole" and width and height:
        p = DATA["camera_model_params"]
        cam_data.type = "PERSP"
        cam_data.sensor_fit = "HORIZONTAL" if width >= height else "VERTICAL"
        largest = max(width, height)
        cam_data.lens = p["f"] * cam_data.sensor_width / largest
        cam_data.shift_x = (width / 2.0 - p["cx"]) / largest
        cam_data.shift_y = (p["cy"] - height / 2.0) / largest
    elif DATA["camera_model_type"] == "equirect_360":
        cam_data.type = "PANO"
        for owner in (cam_data, getattr(cam_data, "cycles", None)):
            try:
                owner.panorama_type = "EQUIRECTANGULAR"
            except (AttributeError, TypeError):
                pass

    frames = DATA["keyframes"]
    for k in frames:
        cam.location = k["location"]
        cam.rotation_quaternion = k["rotation_quaternion"]
        cam.keyframe_insert(data_path="location", frame=k["frame"])
        cam.keyframe_insert(data_path="rotation_quaternion", frame=k["frame"])
    if frames:
        scene.frame_start = min(k["frame"] for k in frames)
        scene.frame_end = max(k["frame"] for k in frames)
        scene.frame_set(scene.frame_start)
    scene.camera = cam
    print("Pandora: imported %d camera keyframes for %s" % (len(frames), DATA["file_id"]))


main()
'''


def export_blender(video: Video, solution: dict[str, Any]) -> str:
    data = {
        "file_id": video.file_id,
        "camera_model_type": video.camera_model_type,
        "camera_model_params": video.camera_model_params,
        "width": video.width,
        "height": video.height,
        "fps": video.fps,
        "solve_id": solution["solve_id"],
        "stale": solution["stale"],
        "keyframes": blender_keyframes(solution),
    }
    return _BLENDER_TEMPLATE.replace("__DATA__", json.dumps(data, indent=None, separators=(",", ":")))
