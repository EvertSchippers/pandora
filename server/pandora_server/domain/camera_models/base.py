"""Camera model interface: ``unproject(pixel) -> bearing`` and ``project(bearing) -> pixel``.

Pixels are continuous full-resolution coordinates with the origin at the top-left corner of the
top-left pixel. Bearings are unit vectors in the camera frame (x right, y down, z forward).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

import numpy as np
import numpy.typing as npt

from pandora_server.domain.registry import Registry

FloatArray = npt.NDArray[np.float64]
BoolArray = npt.NDArray[np.bool_]


class CameraModel(ABC):
    type: ClassVar[str]
    param_names: ClassVar[tuple[str, ...]] = ()
    #: horizontally periodic image (tracks may cross the left/right border)
    wraps_horizontally: ClassVar[bool] = False

    def __init__(self, params: dict[str, Any], width: int, height: int) -> None:
        self.params = self.validate_params(params)
        self.width = int(width)
        self.height = int(height)

    @classmethod
    def validate_params(cls, params: dict[str, Any]) -> dict[str, float]:
        """Return normalised params or raise ``ValueError``."""
        unknown = set(params) - set(cls.param_names)
        missing = set(cls.param_names) - set(params)
        if unknown or missing:
            raise ValueError(
                f"camera model '{cls.type}' takes params {list(cls.param_names)}"
                + (f"; missing {sorted(missing)}" if missing else "")
                + (f"; unexpected {sorted(unknown)}" if unknown else "")
            )
        out: dict[str, float] = {}
        for name in cls.param_names:
            value = params[name]
            if isinstance(value, bool) or not isinstance(value, int | float) or not np.isfinite(value):
                raise ValueError(f"camera model param '{name}' must be a finite number")
            out[name] = float(value)
        return out

    @classmethod
    def validate_frame_size(cls, width: int, height: int) -> None:  # noqa: B027
        """Raise ``ValueError`` when a video of this size cannot use the model."""

    @abstractmethod
    def unproject(self, pixels: Any) -> FloatArray:
        """``(N, 2)`` pixels → ``(N, 3)`` unit bearings."""

    @abstractmethod
    def project(self, bearings: Any) -> tuple[FloatArray, BoolArray]:
        """``(N, 3)`` bearings → ``(N, 2)`` pixels and a validity mask."""

    @abstractmethod
    def pixel_angle(self) -> float:
        """Angle (rad) subtended by one pixel near the image centre; converts sigma_px to radians."""

    def max_trackable_latitude(self) -> float | None:
        """Bearings further than this (rad) from the horizon plane are too distorted to track."""
        return None


CAMERA_MODELS: Registry[type[CameraModel]] = Registry("camera model")


def create_camera_model(type_name: str, params: dict[str, Any], width: int, height: int) -> CameraModel:
    return CAMERA_MODELS.get(type_name)(params, width, height)
