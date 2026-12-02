from __future__ import annotations

import dataclasses
from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from pandora_server.api import schemas as s
from pandora_server.api.deps import annotation_uc
from pandora_server.app.annotations import AnnotationUseCases

router = APIRouter(tags=["annotations"])


def _dump(model: Any) -> dict[str, Any] | None:
    return None if model is None else model.model_dump()


@router.get("/objects", response_model=list[s.ObjectInfo])
def list_objects(uc: AnnotationUseCases = Depends(annotation_uc)) -> Any:
    return [
        {"object_id": o["object_id"], "features": [dataclasses.asdict(f) for f in o["features"]]}
        for o in uc.list_objects()
    ]


@router.delete("/objects/{object_id}", status_code=204, summary="Delete an object with its features and annotations")
def delete_object(object_id: str, uc: AnnotationUseCases = Depends(annotation_uc)) -> Response:
    uc.delete_object(object_id)
    return Response(status_code=204)


@router.post(
    "/objects/{object_id}/annotations",
    status_code=201,
    response_model=s.Annotation,
    summary="Add an annotation; creates the object and the feature when unknown",
)
def add_annotation(object_id: str, body: s.AnnotationCreate, uc: AnnotationUseCases = Depends(annotation_uc)) -> Any:
    params = body.annotation_params.model_dump(exclude_none=True)
    return dataclasses.asdict(uc.add_annotation(object_id, str(body.annotation_type), params))


@router.get("/annotations", response_model=list[s.Annotation])
def list_annotations(
    file_id: str | None = Query(default=None),
    frame_id: str | None = Query(default=None),
    object_id: str | None = Query(default=None),
    uc: AnnotationUseCases = Depends(annotation_uc),
) -> Any:
    return [dataclasses.asdict(a) for a in uc.list_annotations(file_id or None, frame_id or None, object_id or None)]


@router.delete("/annotations/{annotation_id}", status_code=204)
def delete_annotation(annotation_id: str, uc: AnnotationUseCases = Depends(annotation_uc)) -> Response:
    uc.delete_annotation(annotation_id)
    return Response(status_code=204)


@router.post("/frames/{frame_id}/camera-observations", status_code=201, response_model=s.CameraObservation)
def add_camera_observation(
    frame_id: str, body: s.CameraObservationIn, uc: AnnotationUseCases = Depends(annotation_uc)
) -> Any:
    obs = uc.add_camera_observation(frame_id, _dump(body.position), _dump(body.tilt), _dump(body.yaw))
    return dataclasses.asdict(obs)


@router.get("/camera-observations", response_model=list[s.CameraObservation])
def list_camera_observations(
    file_id: str | None = Query(default=None), uc: AnnotationUseCases = Depends(annotation_uc)
) -> Any:
    return [dataclasses.asdict(o) for o in uc.list_camera_observations(file_id or None)]


@router.delete("/camera-observations/{observation_id}", status_code=204)
def delete_camera_observation(observation_id: str, uc: AnnotationUseCases = Depends(annotation_uc)) -> Response:
    uc.delete_camera_observation(observation_id)
    return Response(status_code=204)


@router.post("/scale-observations", status_code=201, response_model=s.ScaleObservation)
def add_scale_observation(body: s.ScaleObservationIn, uc: AnnotationUseCases = Depends(annotation_uc)) -> Any:
    return dataclasses.asdict(uc.add_scale_observation(**body.model_dump()))


@router.get("/scale-observations", response_model=list[s.ScaleObservation])
def list_scale_observations(uc: AnnotationUseCases = Depends(annotation_uc)) -> Any:
    return [dataclasses.asdict(o) for o in uc.list_scale_observations()]


@router.delete("/scale-observations/{observation_id}", status_code=204)
def delete_scale_observation(observation_id: str, uc: AnnotationUseCases = Depends(annotation_uc)) -> Response:
    uc.delete_scale_observation(observation_id)
    return Response(status_code=204)
