"""Use-cases for objects, features, annotations and observations."""

from __future__ import annotations

import math
from typing import Any

from pandora_server.app.context import AppContext
from pandora_server.domain.annotation_types import ANNOTATION_TYPES
from pandora_server.domain.entities import (
    Annotation,
    CameraObservation,
    ConflictError,
    Feature,
    NotFoundError,
    ScaleObservation,
    ValidationError,
    Video,
    check_id,
    parse_frame_id,
)
from pandora_server.domain.registry import UnknownTypeError


def _number(name: str, value: Any, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValidationError(f"'{name}' must be a finite number")
    if positive and value <= 0:
        raise ValidationError(f"'{name}' must be > 0")
    return float(value)


def _vec3(name: str, value: Any) -> list[float]:
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise ValidationError(f"'{name}' must be [x, y, z]")
    return [_number(name, v) for v in value]


class AnnotationUseCases:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def _frame_video(self, frame_id: str) -> tuple[Video, int]:
        file_id, index = parse_frame_id(frame_id)
        video = self.ctx.repo.get_video(file_id)
        if video is None:
            raise NotFoundError(f"video '{file_id}' not found")
        limit = video.frame_count if video.frame_count is not None else video.frames_available
        if index >= limit:
            raise NotFoundError(f"frame '{frame_id}' not found")
        return video, index

    def _videos_of_object(self, object_id: str) -> list[str]:
        return [a.file_id for a in self.ctx.repo.list_annotations(object_id=object_id)]

    # --- objects ----------------------------------------------------------------------------------
    def list_objects(self) -> list[dict[str, Any]]:
        features = self.ctx.repo.list_features()
        return [
            {"object_id": oid, "features": [f for f in features if f.object_id == oid]}
            for oid in self.ctx.repo.list_objects()
        ]

    def delete_object(self, object_id: str) -> None:
        if not self.ctx.repo.delete_object(object_id):
            raise NotFoundError(f"object '{object_id}' not found")
        self.ctx.repo.bump_revision(None)

    # --- annotations ------------------------------------------------------------------------------
    def add_annotation(self, object_id: str, annotation_type: str, params: dict[str, Any]) -> Annotation:
        repo = self.ctx.repo
        check_id("object_id", object_id)
        try:
            atype = ANNOTATION_TYPES.get(annotation_type)
        except UnknownTypeError as exc:
            raise ValidationError(str(exc)) from None
        frame_id = params.get("frame_id")
        if not isinstance(frame_id, str):
            raise ValidationError("annotation_params.frame_id is required")
        video, _ = self._frame_video(frame_id)

        pixels = params.get("pixels")
        if not isinstance(pixels, list) or len(pixels) != atype.pixel_count:
            raise ValidationError(f"'{atype.type}' needs exactly {atype.pixel_count} pixel(s) [[u, v], …]")
        clean_pixels = []
        for p in pixels:
            if not isinstance(p, list | tuple) or len(p) != 2:
                raise ValidationError("each pixel must be [u, v]")
            clean_pixels.append([_number("pixels", p[0]), _number("pixels", p[1])])
        sigma_px = _number("sigma_px", params.get("sigma_px", 2.0), positive=True)
        free = bool(params.get("free", False))
        geometry = params.get("geometry")
        if geometry is not None:
            if not isinstance(geometry, dict):
                raise ValidationError("geometry must be an object")
            try:
                geometry = atype.validate_geometry(geometry)
            except ValueError as exc:
                raise ValidationError(str(exc)) from None

        feature_id = params.get("feature_id")
        feature = None
        if feature_id is not None:
            check_id("feature_id", feature_id)
            feature = repo.get_feature(feature_id)
        if feature is not None:
            if feature.object_id != object_id:
                raise ConflictError(f"feature '{feature_id}' belongs to object '{feature.object_id}'")
            if feature.annotation_type != atype.type:
                raise ConflictError(f"feature '{feature_id}' is a '{feature.annotation_type}'")
        else:
            if geometry is None and not free:
                raise ValidationError("geometry is required for a new feature unless free=true")
            feature = Feature(feature_id or f"f_{self.ctx.id_factory()}", object_id, atype.type, geometry, free)
            repo.ensure_object(object_id)
            repo.add_feature(feature)

        annotation = Annotation(
            annotation_id=self.ctx.id_factory(),
            object_id=object_id,
            feature_id=feature.feature_id,
            annotation_type=atype.type,
            frame_id=frame_id,
            file_id=video.file_id,
            pixels=clean_pixels,
            sigma_px=sigma_px,
        )
        repo.add_annotation(annotation)
        repo.bump_revision(sorted({video.file_id, *self._videos_of_object(object_id)}))
        return annotation

    def list_annotations(
        self, file_id: str | None = None, frame_id: str | None = None, object_id: str | None = None
    ) -> list[Annotation]:
        if frame_id is not None:
            parse_frame_id(frame_id)
        return self.ctx.repo.list_annotations(file_id=file_id, frame_id=frame_id, object_id=object_id)

    def delete_annotation(self, annotation_id: str) -> None:
        repo = self.ctx.repo
        annotation = repo.get_annotation(annotation_id)
        if annotation is None:
            raise NotFoundError(f"annotation '{annotation_id}' not found")
        affected = {annotation.file_id, *self._videos_of_object(annotation.object_id)}
        repo.delete_annotation(annotation_id)
        repo.bump_revision(sorted(affected))

    # --- camera observations ----------------------------------------------------------------------
    def add_camera_observation(
        self,
        frame_id: str,
        position: dict[str, Any] | None,
        tilt: dict[str, Any] | None,
        yaw: dict[str, Any] | None,
    ) -> CameraObservation:
        video, _ = self._frame_video(frame_id)
        if position is None and tilt is None and yaw is None:
            raise ValidationError("at least one of position, tilt, yaw is required")
        if position is not None:
            position = {
                "value": _vec3("position.value", position.get("value")),
                "accuracy": _number("position.accuracy", position.get("accuracy"), positive=True),
            }
        if tilt is not None:
            tilt = {
                "pitch": _number("tilt.pitch", tilt.get("pitch")),
                "roll": _number("tilt.roll", tilt.get("roll")),
                "accuracy": _number("tilt.accuracy", tilt.get("accuracy"), positive=True),
            }
        if yaw is not None:
            yaw = {
                "value": _number("yaw.value", yaw.get("value")),
                "accuracy": _number("yaw.accuracy", yaw.get("accuracy"), positive=True),
            }
        obs = CameraObservation(self.ctx.id_factory(), frame_id, video.file_id, position, tilt, yaw)
        self.ctx.repo.add_camera_observation(obs)
        self.ctx.repo.bump_revision([video.file_id])
        return obs

    def list_camera_observations(self, file_id: str | None = None) -> list[CameraObservation]:
        return self.ctx.repo.list_camera_observations(file_id)

    def delete_camera_observation(self, observation_id: str) -> None:
        obs = self.ctx.repo.get_camera_observation(observation_id)
        if obs is None:
            raise NotFoundError(f"camera observation '{observation_id}' not found")
        self.ctx.repo.delete_camera_observation(observation_id)
        self.ctx.repo.bump_revision([obs.file_id])

    # --- scale observations -----------------------------------------------------------------------
    def add_scale_observation(
        self,
        object_a_id: str,
        object_a_offset: Any,
        object_b_id: str,
        object_b_offset: Any,
        distance_a_b: Any,
        accuracy: Any = 0.01,
    ) -> ScaleObservation:
        repo = self.ctx.repo
        known = set(repo.list_objects())
        for oid in (object_a_id, object_b_id):
            if oid not in known:
                raise NotFoundError(f"object '{oid}' not found")
        obs = ScaleObservation(
            self.ctx.id_factory(),
            object_a_id,
            _vec3("object_a_offset", object_a_offset),
            object_b_id,
            _vec3("object_b_offset", object_b_offset),
            _number("distance_a_b", distance_a_b, positive=True),
            _number("accuracy", accuracy, positive=True),
        )
        repo.add_scale_observation(obs)
        repo.bump_revision(None)
        return obs

    def list_scale_observations(self) -> list[ScaleObservation]:
        return self.ctx.repo.list_scale_observations()

    def delete_scale_observation(self, observation_id: str) -> None:
        if not self.ctx.repo.delete_scale_observation(observation_id):
            raise NotFoundError(f"scale observation '{observation_id}' not found")
        self.ctx.repo.bump_revision(None)
