from __future__ import annotations

from typing import Any

import numpy as np

from pandora_server.domain.camera_models.base import CAMERA_MODELS, BoolArray, CameraModel, FloatArray


@CAMERA_MODELS.register("pinhole")
class Pinhole(CameraModel):
    """Distortion-free pinhole: ``bearing = normalize((u−cx)/f, (v−cy)/f, 1)``; valid for ``z > 0``."""

    type = "pinhole"
    param_names = ("cx", "cy", "f")

    @classmethod
    def validate_params(cls, params: dict[str, Any]) -> dict[str, float]:
        out = super().validate_params(params)
        if out["f"] <= 0:
            raise ValueError("pinhole param 'f' must be > 0")
        return out

    def unproject(self, pixels: Any) -> FloatArray:
        p = np.atleast_2d(np.asarray(pixels, dtype=np.float64))
        f = self.params["f"]
        d = np.stack([(p[:, 0] - self.params["cx"]) / f, (p[:, 1] - self.params["cy"]) / f, np.ones(len(p))], axis=1)
        return d / np.linalg.norm(d, axis=1, keepdims=True)

    def project(self, bearings: Any) -> tuple[FloatArray, BoolArray]:
        b = np.atleast_2d(np.asarray(bearings, dtype=np.float64))
        valid = b[:, 2] > 1e-12
        z = np.where(valid, b[:, 2], 1.0)
        f = self.params["f"]
        u = f * b[:, 0] / z + self.params["cx"]
        v = f * b[:, 1] / z + self.params["cy"]
        return np.stack([u, v], axis=1), valid

    def pixel_angle(self) -> float:
        return 1.0 / self.params["f"]
