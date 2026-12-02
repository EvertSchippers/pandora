"""Annotation type registry. Each type knows its sighting size, its geometry in the object frame
and how a sighting becomes an engine factor. Adding a type = one class here + tests."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, ClassVar

from pandora_server.domain.registry import Registry


def _vec3(name: str, value: Any, *, nonzero: bool = False) -> list[float]:
    if (
        not isinstance(value, list | tuple)
        or len(value) != 3
        or any(isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) for v in value)
    ):
        raise ValueError(f"geometry field '{name}' must be [x, y, z]")
    out = [float(v) for v in value]
    if nonzero and not any(out):
        raise ValueError(f"geometry field '{name}' must not be the zero vector")
    return out


class AnnotationType:
    type: ClassVar[str]
    pixel_count: ClassVar[int]
    geometry_fields: ClassVar[tuple[str, ...]]

    def validate_geometry(self, geometry: dict[str, Any]) -> dict[str, Any]:
        """Return normalised geometry or raise ``ValueError``."""
        if set(geometry) != set(self.geometry_fields):
            raise ValueError(f"geometry of '{self.type}' needs exactly the fields {list(self.geometry_fields)}")
        return self._normalise(geometry)

    def _normalise(self, geometry: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def factor_fields(self, bearings: Sequence[Sequence[float]]) -> dict[str, Any]:
        """Type-specific factor fields from the sighting's bearings."""
        raise NotImplementedError


ANNOTATION_TYPES: Registry[AnnotationType] = Registry("annotation type")


class _TwoBearingType(AnnotationType):
    pixel_count = 2

    def factor_fields(self, bearings: Sequence[Sequence[float]]) -> dict[str, Any]:
        return {"bearing_start": list(bearings[0]), "bearing_end": list(bearings[1])}


class PointFeature(AnnotationType):
    type = "point_feature"
    pixel_count = 1
    geometry_fields = ("offset",)

    def _normalise(self, geometry: dict[str, Any]) -> dict[str, Any]:
        return {"offset": _vec3("offset", geometry["offset"])}

    def factor_fields(self, bearings: Sequence[Sequence[float]]) -> dict[str, Any]:
        return {"bearing": list(bearings[0])}


class EdgeLine(_TwoBearingType):
    type = "edge_line"
    geometry_fields = ("point", "direction")

    def _normalise(self, geometry: dict[str, Any]) -> dict[str, Any]:
        return {
            "point": _vec3("point", geometry["point"]),
            "direction": _vec3("direction", geometry["direction"], nonzero=True),
        }


class CylinderSilhouette(_TwoBearingType):
    type = "cylinder_silhouette"
    geometry_fields = ("origin", "axis", "radius")

    def _normalise(self, geometry: dict[str, Any]) -> dict[str, Any]:
        radius = geometry["radius"]
        if isinstance(radius, bool) or not isinstance(radius, int | float) or not radius > 0:
            raise ValueError("geometry field 'radius' must be a number > 0")
        return {
            "origin": _vec3("origin", geometry["origin"]),
            "axis": _vec3("axis", geometry["axis"], nonzero=True),
            "radius": float(radius),
        }


for _cls in (PointFeature, EdgeLine, CylinderSilhouette):
    ANNOTATION_TYPES.register(_cls.type)(_cls())

#: observation → engine factor types (for ``GET /capabilities``)
OBSERVATION_TYPES: tuple[str, ...] = ("camera_position", "camera_tilt", "camera_yaw", "scale_distance")
