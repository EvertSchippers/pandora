from __future__ import annotations

from typing import Any

import numpy as np

from pandora_server.domain.camera_models.base import CAMERA_MODELS, BoolArray, CameraModel, FloatArray


@CAMERA_MODELS.register("equirect_360")
class Equirect360(CameraModel):
    """2:1 equirectangular frame covering 360° × 180°.

    ``lon = (u/W − 0.5)·2π``, ``lat = (0.5 − v/H)·π``,
    ``bearing = (cos lat·sin lon, −sin lat, cos lat·cos lon)``.
    """

    type = "equirect_360"
    param_names = ()
    wraps_horizontally = True

    @classmethod
    def validate_frame_size(cls, width: int, height: int) -> None:
        if width != 2 * height:
            raise ValueError(f"equirect_360 video must be 2:1, got {width}x{height}")

    def unproject(self, pixels: Any) -> FloatArray:
        p = np.atleast_2d(np.asarray(pixels, dtype=np.float64))
        lon = (p[:, 0] / self.width - 0.5) * 2.0 * np.pi
        lat = (0.5 - p[:, 1] / self.height) * np.pi
        cl = np.cos(lat)
        return np.stack([cl * np.sin(lon), -np.sin(lat), cl * np.cos(lon)], axis=1)

    def project(self, bearings: Any) -> tuple[FloatArray, BoolArray]:
        b = np.atleast_2d(np.asarray(bearings, dtype=np.float64))
        norm = np.linalg.norm(b, axis=1)
        valid = norm > 0
        safe = np.where(valid, norm, 1.0)
        lon = np.arctan2(b[:, 0], b[:, 2])
        lat = -np.arcsin(np.clip(b[:, 1] / safe, -1.0, 1.0))
        u = (lon / (2.0 * np.pi) + 0.5) * self.width
        v = (0.5 - lat / np.pi) * self.height
        return np.stack([u, v], axis=1), valid

    def pixel_angle(self) -> float:
        return 2.0 * np.pi / self.width

    def max_trackable_latitude(self) -> float | None:
        return float(np.deg2rad(70.0))
