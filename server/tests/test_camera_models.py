from __future__ import annotations

import json

import numpy as np
import pytest

from pandora_server.domain.camera_models import CAMERA_MODELS, create_camera_model
from pandora_server.domain.registry import UnknownTypeError
from tests.conftest import CONTRACTS

FIXTURES = sorted((CONTRACTS / "fixtures" / "camera_models").glob("*.json"))


def test_fixtures_exist_for_every_model() -> None:
    models = {json.loads(p.read_text())["model"] for p in FIXTURES}
    assert models == set(CAMERA_MODELS.names())


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_fixture(path) -> None:  # type: ignore[no-untyped-def]
    fx = json.loads(path.read_text())
    camera = create_camera_model(fx["model"], fx["params"], fx["width"], fx["height"])
    pixels = np.array([c["pixel"] for c in fx["cases"]], dtype=float)
    bearings = np.array([c["bearing"] for c in fx["cases"]], dtype=float)
    np.testing.assert_allclose(np.linalg.norm(bearings, axis=1), 1.0, atol=1e-12)
    np.testing.assert_allclose(camera.unproject(pixels), bearings, atol=1e-12)
    projected, valid = camera.project(bearings)
    assert valid.all()
    # compare through unproject so the seam (u = 0 ≡ W) and the poles (u undefined) are handled
    # (asin loses precision next to the poles, hence the looser tolerance)
    np.testing.assert_allclose(camera.unproject(projected), bearings, atol=1e-7)
    if "edge_cases" not in path.stem:
        np.testing.assert_allclose(projected, pixels, atol=1e-6)


def test_equirect_axes_and_frame_size() -> None:
    cam = create_camera_model("equirect_360", {}, 2000, 1000)
    b = cam.unproject([[1000, 500], [1500, 500], [1000, 0], [1000, 1000]])
    np.testing.assert_allclose(b, [[0, 0, 1], [1, 0, 0], [0, -1, 0], [0, 1, 0]], atol=1e-12)
    CAMERA_MODELS.get("equirect_360").validate_frame_size(3840, 1920)
    with pytest.raises(ValueError, match="2:1"):
        CAMERA_MODELS.get("equirect_360").validate_frame_size(1920, 1080)
    with pytest.raises(ValueError):
        create_camera_model("equirect_360", {"f": 1.0}, 2000, 1000)
    assert cam.pixel_angle() == pytest.approx(2 * np.pi / 2000)


def test_pinhole_validity_and_params() -> None:
    cam = create_camera_model("pinhole", {"cx": 320, "cy": 240, "f": 500}, 640, 480)
    _, valid = cam.project([[0, 0, 1], [0, 0, -1], [1, 0, 0]])
    assert valid.tolist() == [True, False, False]
    assert cam.pixel_angle() == pytest.approx(1 / 500)
    for bad in (
        {"cx": 1, "cy": 1},
        {"cx": 1, "cy": 1, "f": 0},
        {"cx": 1, "cy": 1, "f": "x"},
        {"cx": 1, "cy": 1, "f": 2, "k1": 0},
    ):
        with pytest.raises(ValueError):
            create_camera_model("pinhole", bad, 640, 480)
    with pytest.raises(UnknownTypeError):
        create_camera_model("fisheye", {}, 640, 480)
