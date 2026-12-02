"""Synthetic footage with known camera motion: the inside of a textured box, rendered through
any camera model by ray casting (pure NumPy + OpenCV). Used by tracker, ffmpeg and end-to-end tests."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path

import cv2
import numpy as np

from pandora_server.domain.camera_models import CameraModel, create_camera_model
from pandora_server.domain.geometry import Pose

HALF = np.array([4.0, 3.0, 2.5])  # box half extents (world: Z up)
TEX = 512


def _texture(rng: np.random.Generator) -> np.ndarray:
    """Band-limited noise: trackable at several scales."""
    out = np.zeros((TEX, TEX), np.float32)
    for size, weight in ((8, 0.25), (16, 0.3), (32, 0.25), (64, 0.2)):
        coarse = rng.random((size, size)).astype(np.float32)
        out += weight * cv2.resize(coarse, (TEX, TEX), interpolation=cv2.INTER_CUBIC)
    out = (out - out.min()) / (out.max() - out.min())
    return (40 + 180 * out).astype(np.float32)


def _bilinear(tex: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Periodic bilinear lookup."""
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - x0, y - y0
    x0, y0, x1, y1 = x0 % TEX, y0 % TEX, (x0 + 1) % TEX, (y0 + 1) % TEX
    top = tex[y0, x0] * (1 - fx) + tex[y0, x1] * fx
    bottom = tex[y1, x0] * (1 - fx) + tex[y1, x1] * fx
    return np.asarray(top * (1 - fy) + bottom * fy, dtype=np.float32)


class Scene:
    def __init__(self, seed: int = 0) -> None:
        rng = np.random.default_rng(seed)
        self.textures = [_texture(rng) for _ in range(6)]  # ±x, ±y, ±z walls

    def cast(self, origin: np.ndarray, dirs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Hit points and wall index for world-frame rays starting inside the box."""
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (np.sign(dirs) * HALF - origin) / dirs
        t = np.where(np.isfinite(t) & (t > 0), t, np.inf)
        axis = np.argmin(t, axis=1)
        tmin = t[np.arange(len(t)), axis]
        hit = origin + dirs * tmin[:, None]
        face = axis * 2 + (dirs[np.arange(len(dirs)), axis] < 0)
        return hit, face

    def render(self, camera: CameraModel, pose: Pose, size: tuple[int, int] | None = None) -> np.ndarray:
        """Grayscale uint8 image of ``size`` (w, h) (default: the camera's full resolution).

        ``pose`` is T_world_camera. Each output pixel samples the scene at its centre.
        """
        w, h = size or (camera.width, camera.height)
        u = (np.arange(w) + 0.5) * camera.width / w
        v = (np.arange(h) + 0.5) * camera.height / h
        uu, vv = np.meshgrid(u, v)
        bearings = camera.unproject(np.stack([uu.ravel(), vv.ravel()], axis=1))
        dirs = bearings @ pose.r.T
        hit, face = self.cast(pose.t, dirs)
        img = np.zeros(len(hit), np.float32)
        for f in range(6):
            m = face == f
            if not m.any():
                continue
            axis = f // 2
            a, b = [i for i in range(3) if i != axis]
            # 0.35 m per texture tile
            x = (hit[m, a] / 0.35 * 64.0) % TEX
            y = (hit[m, b] / 0.35 * 64.0) % TEX
            img[m] = _bilinear(self.textures[f], x, y)
        return np.clip(img, 0, 255).astype(np.uint8).reshape(h, w)


def look_rotation(yaw: float, pitch: float = 0.0, roll: float = 0.0) -> np.ndarray:
    """R_world_camera for a camera with the contract's yaw/pitch/roll (level at pitch = roll = 0)."""
    f = np.array([np.cos(pitch) * np.cos(yaw), np.cos(pitch) * np.sin(yaw), np.sin(pitch)])
    r0 = np.array([np.sin(yaw), -np.cos(yaw), 0.0])  # right, level
    d0 = np.cross(f, r0)  # down
    r = np.cos(roll) * r0 + np.sin(roll) * d0
    d = np.cross(f, r)
    return np.stack([r, d, f], axis=1)


def trajectory(n: int, step: float = 0.03, yaw_rate: float = 0.004, yaw0: float = 0.3) -> list[Pose]:
    """A gentle curve through the box: T_world_camera per frame."""
    poses = []
    for i in range(n):
        yaw = yaw0 + yaw_rate * i
        pos = np.array([-1.0 + step * i, -0.6 + 0.4 * step * i, 0.1 * np.sin(i / 9.0)])
        poses.append(Pose(look_rotation(yaw, pitch=0.05 * np.sin(i / 11.0)), pos))
    return poses


def relative(pose_from: Pose, pose_to: Pose) -> tuple[np.ndarray, np.ndarray]:
    """Ground-truth (R_to_from, t_dir) with p_to = R·p_from + λ·t_dir."""
    rel = pose_to.inverse().compose(pose_from)
    n = np.linalg.norm(rel.t)
    return rel.r, rel.t / n if n > 1e-12 else np.zeros(3)


def make_camera(model: str, width: int, height: int) -> CameraModel:
    if model == "pinhole":
        return create_camera_model("pinhole", {"cx": width / 2, "cy": height / 2, "f": 0.6 * width}, width, height)
    return create_camera_model(model, {}, width, height)


def frames(model: str, width: int, height: int, poses: Sequence[Pose], seed: int = 0) -> Iterator[np.ndarray]:
    scene = Scene(seed)
    camera = make_camera(model, width, height)
    for pose in poses:
        yield scene.render(camera, pose)


def write_clip(path: Path, images: Iterator[np.ndarray], width: int, height: int, fps: int = 10, gop: int = 12) -> int:
    """Encode grayscale frames as H.264 in MP4; returns the number of frames written."""
    cmd = [
        "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{width}x{height}",
        "-r", str(fps), "-i", "pipe:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
        "-g", str(gop), "-bf", "2", "-pix_fmt", "yuv420p", "-threads", "2", str(path),
    ]  # fmt: skip
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    n = 0
    for img in images:
        proc.stdin.write(img.tobytes())
        n += 1
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed to encode the test clip")
    return n
