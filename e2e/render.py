"""Synthetic clips with known camera poses for the end-to-end tests.

A camera moves through a textured room (the ray-cast scene of ``server/tests/synth.py``: six
walls with band-limited noise textures, so the tracker sees real parallax) and the frames are
encoded with ffmpeg. The ground truth is written next to the clip:

    python e2e/render.py --model equirect_360 --frames 60 --out /tmp/clip        # clip.mp4 + truth.json
    python e2e/render.py --model pinhole --width 640 --height 480 --out /tmp/pin
    python e2e/render.py --model equirect_360 --width 1920 --height 960 --encode-size 3840x1920 \
        --frames 400 --fps 30 --out /tmp/stress                                  # 4K file, rendered at 2K

``truth.json``::

    {"camera_model_type", "camera_model_params", "width", "height", "fps", "motion_type",
     "frames":  [{"index", "T_world_frame": {"t", "q"}}],              # contracts conventions
     "objects": [{"object_id", "T_world_object": {"t", "q"},
                  "points": [{"feature_id", "offset": [x, y, z]}]}]}

Run it with the server's environment (``cd server && uv run python ../e2e/render.py …``): it needs
NumPy, OpenCV and the server's camera models.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

SERVER = Path(__file__).resolve().parents[1] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from pandora_server.domain.camera_models import CameraModel, create_camera_model  # noqa: E402
from pandora_server.domain.geometry import Pose  # noqa: E402
from tests import synth  # noqa: E402

#: where the pinhole camera looks (roughly): the annotated objects stand around this point
TARGET = np.array([3.0, 0.4, -0.4])


@dataclass
class Clip:
    path: Path
    truth: dict[str, Any]
    poses: list[Pose]
    camera: CameraModel


def camera_params(model: str, width: int, height: int) -> dict[str, float]:
    if model == "pinhole":
        return {"cx": width / 2, "cy": height / 2, "f": 0.6 * width}
    return {}


def trajectory(model: str, n: int, length: float = 3.0) -> list[Pose]:
    """T_world_camera per frame: an S-curve of ``length`` metres through the room.

    ``equirect_360``: the camera stays level (pitch = roll = 0, as a stabilised 360° camera) and
    its heading follows the path. ``pinhole``: hand-held — it looks towards ``TARGET`` with a
    slow wobble in pitch and roll.
    """
    poses = []
    for i in range(n):
        s = i / max(1, n - 1)
        pos = np.array([-1.6 + length * s, 0.9 * np.sin(2.4 * s) - 0.5, 0.15 * np.sin(5.0 * s)])
        if model == "pinhole":
            to = TARGET - pos
            yaw = float(np.arctan2(to[1], to[0])) + 0.05 * np.sin(7.0 * s)
            pitch = float(np.arctan2(to[2], np.hypot(to[0], to[1]))) + 0.03 * np.sin(9.0 * s)
            roll = 0.04 * np.sin(6.0 * s + 1.0)
        else:
            yaw, pitch, roll = 0.35 + 0.5 * np.sin(1.7 * s), 0.0, 0.0
        poses.append(Pose(synth.look_rotation(yaw, pitch, roll), pos))
    return poses


def objects() -> list[dict[str, Any]]:
    """Things to annotate, with known geometry and world pose."""
    crate = Pose(synth.look_rotation(0.5, 0.0, 0.0) @ np.diag([1.0, 1.0, 1.0]), np.array([3.2, 0.2, -0.9]))
    post = Pose(np.eye(3), np.array([2.6, 1.6, -0.2]))
    return [
        {
            "object_id": "crate",
            "T_world_object": crate.to_json(),
            "points": [
                {"feature_id": "crate-a", "offset": [0.0, 0.0, 0.0]},
                {"feature_id": "crate-b", "offset": [0.8, 0.0, 0.0]},
                {"feature_id": "crate-c", "offset": [0.0, 0.6, 0.0]},
                {"feature_id": "crate-d", "offset": [0.0, 0.0, 0.7]},
                {"feature_id": "crate-e", "offset": [0.8, 0.6, 0.7]},
            ],
        },
        {
            "object_id": "post",
            "T_world_object": post.to_json(),
            "points": [
                {"feature_id": "post-top", "offset": [0.0, 0.0, 0.9]},
                {"feature_id": "post-foot", "offset": [0.0, 0.0, 0.0]},
                {"feature_id": "post-arm", "offset": [0.0, -0.5, 0.5]},
            ],
        },
    ]


def project(camera: CameraModel, pose: Pose, world_point: Any) -> tuple[float, float] | None:
    """Pixel of a world point in a frame, or None when it is not inside the image."""
    p_cam = pose.inverse().apply(np.asarray(world_point, dtype=np.float64))
    bearing = p_cam / np.linalg.norm(p_cam)
    pixels, valid = camera.project(bearing[None, :])
    u, v = float(pixels[0, 0]), float(pixels[0, 1])
    if not bool(valid[0]) or not (2 <= u <= camera.width - 2 and 2 <= v <= camera.height - 2):
        return None
    return u, v


_SCENE: synth.Scene | None = None


def _render_one(args: tuple[str, int, int, dict[str, list[float]], int]) -> bytes:
    global _SCENE
    model, width, height, pose_json, seed = args
    if _SCENE is None:
        _SCENE = synth.Scene(seed)
    camera = create_camera_model(model, camera_params(model, width, height), width, height)
    return _SCENE.render(camera, Pose.from_json(pose_json)).tobytes()


def render_clip(
    out_dir: Path,
    model: str = "equirect_360",
    width: int = 640,
    height: int = 320,
    frames: int = 60,
    fps: int = 15,
    seed: int = 7,
    encode_size: tuple[int, int] | None = None,
    workers: int = 2,
    length: float = 3.0,
    name: str = "clip",
    noise: int = 0,
    codec_args: tuple[str, ...] = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", "30", "-bf", "2"),
) -> Clip:
    """Render and encode a clip; ``encode_size`` upscales in the encoder (a big file from a cheap render)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    poses = trajectory(model, frames, length)
    full_w, full_h = encode_size or (width, height)
    path = out_dir / f"{name}.mp4"
    # optional sensor noise (temporal, per frame): makes the file as heavy to decode as camera footage
    filters = ([f"scale={full_w}:{full_h}:flags=bicubic"] if encode_size else []) + (
        [f"noise=alls={noise}:allf=t"] if noise else []
    )
    cmd = [
        "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{width}x{height}",
        "-r", str(fps), "-i", "pipe:0",
        *(("-vf", ",".join(filters)) if filters else ()),
        *codec_args, "-pix_fmt", "yuv420p", "-threads", str(max(1, workers)), str(path),
    ]  # fmt: skip
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    jobs = [(model, width, height, p.to_json(), seed) for p in poses]
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            for image in pool.map(_render_one, jobs, chunksize=4):
                proc.stdin.write(image)
    else:
        for job in jobs:
            proc.stdin.write(_render_one(job))
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed to encode the clip")

    # ground truth refers to the encoded (full) resolution
    params = camera_params(model, full_w, full_h)
    truth = {
        "camera_model_type": model,
        "camera_model_params": params,
        "width": full_w,
        "height": full_h,
        "fps": fps,
        "motion_type": "handheld" if model == "pinhole" else "stable_level",
        "velocity": "slow",
        "frames": [{"index": i, "T_world_frame": p.to_json()} for i, p in enumerate(poses)],
        "objects": objects(),
    }
    (out_dir / f"{name}.truth.json").write_text(json.dumps(truth, indent=1))
    return Clip(path, truth, poses, create_camera_model(model, params, full_w, full_h))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="equirect_360", choices=["equirect_360", "pinhole"])
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=None)
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--length", type=float, default=3.0, help="path length in metres")
    ap.add_argument("--encode-size", default=None, help="WxH of the encoded file (upscaled from the render)")
    ap.add_argument(
        "--noise", type=int, default=0, help="strength of temporal sensor noise added before encoding (0-100)"
    )
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--name", default="clip")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    height = a.height or (a.width // 2 if a.model == "equirect_360" else a.width * 3 // 4)
    size = tuple(int(v) for v in a.encode_size.split("x")) if a.encode_size else None
    clip = render_clip(
        a.out,
        a.model,
        a.width,
        height,
        a.frames,
        a.fps,
        encode_size=size,
        workers=a.workers,  # type: ignore[arg-type]
        length=a.length,
        name=a.name,
        noise=a.noise,
    )
    print(f"{clip.path} ({clip.path.stat().st_size / 1e6:.1f} MB, {a.frames} frames) + {a.name}.truth.json")


if __name__ == "__main__":
    main()
