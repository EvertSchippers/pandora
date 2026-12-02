from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from pandora_server.domain.entities import Annotation, CameraObservation, Feature, ScaleObservation, Trail, Video
from pandora_server.domain.problem_builder import (
    VideoProblemInput,
    build_init_problem,
    build_problem,
    default_options,
)

GOLDEN = Path(__file__).parent / "golden" / "problem_small.json"


def _relposes(n: int, breaks: tuple[int, ...] = ()) -> np.ndarray:
    rel = np.zeros((n, 8))
    for i in range(1, n):
        if i not in breaks:
            rel[i] = [1, 1, 0, 0, 0, -1, 0, 0]
    return rel


def _init(n: int) -> np.ndarray:
    poses = np.zeros((n, 8))
    for i in range(n):
        poses[i] = [1, 0.5 * i, 0, 0, 1, 0, 0, 0]
    return poses


def small_inputs():  # type: ignore[no-untyped-def]
    a = Video("a", "equirect_360", {}, "stable_yaw", "slow", status="ready", width=4000, height=2000, fps=30, frame_count=5, track_count=10)  # fmt: skip
    b = Video("b", "pinhole", {"cx": 320.0, "cy": 240.0, "f": 400.0}, "handheld", "timelapse", status="ready", width=640, height=480, fps=1, frame_count=3, track_count=4)  # fmt: skip
    videos = [
        VideoProblemInput(a, [Trail("a:t0", "a", 0, 2), Trail("a:t1", "a", 3, 4)], 0, _relposes(5, (3,)), _init(5)),
        VideoProblemInput(b, [Trail("b:t0", "b", 0, 2)], 5, _relposes(3), None),
    ]
    features = [
        Feature("f_pt", "door", "point_feature", {"offset": [0.0, 0.0, 1.0]}),
        Feature("f_free", "door", "point_feature", None, free=True),
        Feature("f_edge", "door", "edge_line", {"point": [0.0, 0.0, 0.0], "direction": [0.0, 0.0, 1.0]}),
        Feature(
            "f_cyl", "pole", "cylinder_silhouette", {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "radius": 0.05}
        ),
        Feature("f_unused", "ghost", "point_feature", {"offset": [1.0, 1.0, 1.0]}),
    ]
    annotations = [
        Annotation("an1", "door", "f_pt", "point_feature", "a:1", "a", [[2000.0, 1000.0]], 2.0),
        Annotation("an2", "door", "f_pt", "point_feature", "b:2", "b", [[320.0, 240.0]], 4.0),
        Annotation("an3", "door", "f_edge", "edge_line", "a:4", "a", [[3000.0, 1000.0], [3000.0, 500.0]], 2.0),
        Annotation("an4", "pole", "f_cyl", "cylinder_silhouette", "b:0", "b", [[720.0, 240.0], [320.0, 640.0]], 1.0),
        Annotation("an5", "door", "f_free", "point_feature", "a:0", "a", [[1000.0, 1000.0]], 2.0),
        Annotation("an6", "door", "f_pt", "point_feature", "zzz:0", "zzz", [[1.0, 1.0]], 2.0),  # video not in the solve
    ]
    cams = [
        CameraObservation("co1", "a:0", "a", position={"value": [1.0, 2.0, 3.0], "accuracy": 0.05}),
        CameraObservation(
            "co2", "b:1", "b", tilt={"pitch": 0.1, "roll": -0.2, "accuracy": 0.01}, yaw={"value": 1.5, "accuracy": 0.02}
        ),
    ]
    scales = [
        ScaleObservation("so1", "door", [0.0, 0.0, 0.0], "pole", [0.0, 0.0, 1.0], 2.5, 0.01),
        ScaleObservation("so2", "door", [0.0, 0.0, 0.0], "ghost", [0.0, 0.0, 0.0], 1.0, 0.01),  # ghost has no sighting
    ]
    return videos, features, annotations, cams, scales


def test_golden_problem() -> None:
    built = build_problem(*small_inputs())
    text = json.dumps(built.problem, indent=1, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(text)
    assert json.loads(text) == json.loads(GOLDEN.read_text())


def test_problem_structure_and_conventions() -> None:
    built = build_problem(*small_inputs())
    p = built.problem
    assert p["format_version"] == 1 and p["options"] == default_options() and p["tracks"] == {"file": "tracks.bin"}

    # frame indices are unique across videos: video b is offset by a's frame count
    indices = [f["index"] for t in p["trails"] for f in t["frames"]]
    assert indices == list(range(8)) and len(set(indices)) == 8
    ids = [f["id"] for t in p["trails"] for f in t["frames"]]
    assert ids == ["a:0", "a:1", "a:2", "a:3", "a:4", "b:0", "b:1", "b:2"]
    t0, t1, t2 = p["trails"]
    assert [t["id"] for t in p["trails"]] == ["a:t0", "a:t1", "b:t0"]
    # relative poses stay inside a trail and use problem indices
    assert [(r["from"], r["to"]) for r in t0["relative_poses"]] == [(0, 1), (1, 2)]
    assert [(r["from"], r["to"]) for r in t1["relative_poses"]] == [(3, 4)]
    assert [(r["from"], r["to"]) for r in t2["relative_poses"]] == [(5, 6), (6, 7)]
    assert t0["relative_poses"][0] == {"from": 0, "to": 1, "q": [1, 0, 0, 0], "t_dir": [-1, 0, 0]}
    # initial poses are passed where known
    assert t0["frames"][1]["T_trail_frame"] == {"t": [0.5, 0, 0], "q": [1, 0, 0, 0]}
    assert "T_trail_frame" not in t2["frames"][0]

    factors = {f["id"]: f for f in p["factors"]}
    # pixels → bearings with the video's camera model; sigma_px → radians
    an1 = factors["a:an1"]
    assert an1["type"] == "point_feature" and an1["frame"] == "a:1" and an1["feature"] == "f_pt"
    np.testing.assert_allclose(an1["bearing"], [0, 0, 1], atol=1e-12)  # image centre of the equirect frame
    assert an1["sigma"] == pytest.approx(2.0 * 2 * np.pi / 4000)
    an2 = factors["a:an2"]
    np.testing.assert_allclose(an2["bearing"], [0, 0, 1], atol=1e-12)
    assert an2["sigma"] == pytest.approx(4.0 / 400.0)
    an3 = factors["a:an3"]
    np.testing.assert_allclose(an3["bearing_start"], [1, 0, 0], atol=1e-12)  # 90° to the right
    np.testing.assert_allclose(an3["bearing_end"], [np.sqrt(0.5), -np.sqrt(0.5), 0], atol=1e-12)  # 45° up: y < 0
    an4 = factors["a:an4"]
    np.testing.assert_allclose(an4["bearing_start"], [np.sqrt(0.5), 0, np.sqrt(0.5)], atol=1e-12)
    np.testing.assert_allclose(an4["bearing_end"], [0, np.sqrt(0.5), np.sqrt(0.5)], atol=1e-12)
    assert "a:an6" not in factors

    assert factors["c:co1:camera_position"] == {
        "id": "c:co1:camera_position", "type": "camera_position", "frame": "a:0", "position": [1, 2, 3], "sigma": 0.05,
    }  # fmt: skip
    assert factors["c:co2:camera_tilt"]["pitch"] == 0.1 and factors["c:co2:camera_tilt"]["roll"] == -0.2
    assert factors["c:co2:camera_yaw"] == {
        "id": "c:co2:camera_yaw",
        "type": "camera_yaw",
        "frame": "b:1",
        "yaw": 1.5,
        "sigma": 0.02,
    }
    assert factors["s:so1"] == {
        "id": "s:so1", "type": "scale_distance", "object_a": "door", "offset_a": [0, 0, 0],
        "object_b": "pole", "offset_b": [0, 0, 1], "distance": 2.5, "sigma": 0.01,
    }  # fmt: skip
    assert "s:so2" not in factors

    # objects/features: only those with a sighting; free features without geometry omit it
    assert p["objects"] == [{"id": "door", "fixed": False}, {"id": "pole", "fixed": False}]
    feats = {f["id"]: f for f in p["features"]}
    assert set(feats) == {"f_pt", "f_free", "f_edge", "f_cyl"}
    assert feats["f_free"] == {"id": "f_free", "object": "door", "type": "point_feature", "free": True}
    assert feats["f_cyl"]["geometry"]["radius"] == 0.05

    # motion priors: stable_yaw + slow on video a (per trail), nothing on handheld + timelapse video b
    by_type: dict[str, list[dict]] = {}
    for f in p["factors"]:
        by_type.setdefault(f["type"], []).append(f)
    assert [f["frame"] for f in by_type["level_prior"]] == ["a:0", "a:1", "a:2", "a:3", "a:4"]
    assert [(f["frame_a"], f["frame_b"]) for f in by_type["yaw_walk_prior"]] == [
        ("a:0", "a:1"),
        ("a:1", "a:2"),
        ("a:3", "a:4"),
    ]
    assert [(f["frame_a"], f["frame_b"], f["frame_c"]) for f in by_type["motion_smoothness_prior"]] == [
        ("a:0", "a:1", "a:2")
    ]
    assert all(f["sigma"] > 0 for f in p["factors"])
    assert len({f["id"] for f in p["factors"]}) == len(p["factors"])

    # factor refs map explicit factors back to what the user entered
    assert built.factor_refs["a:an1"].kind == "annotation" and built.factor_refs["a:an1"].ref_id == "an1"
    assert (
        built.factor_refs["c:co2:camera_yaw"].ref_id == "co2" and built.factor_refs["c:co2:camera_yaw"].file_id == "b"
    )
    assert built.factor_refs["s:so1"].kind == "scale_observation" and built.factor_refs["s:so1"].file_id is None
    assert not any(k.startswith("p:") for k in built.factor_refs)


def test_motion_types_and_velocities_shape_the_priors() -> None:
    def priors(motion: str, velocity: str) -> set[str]:
        v = Video(
            "v", "equirect_360", {}, motion, velocity, status="ready", width=200, height=100, fps=1, frame_count=4
        )
        built = build_problem([VideoProblemInput(v, [Trail("v:t0", "v", 0, 3)])], [], [], [], [])
        return {f["type"] for f in built.problem["factors"]}

    assert priors("stable_level", "slow") == {"level_prior", "motion_smoothness_prior"}
    assert priors("stable_yaw", "fast") == {"level_prior", "yaw_walk_prior", "motion_smoothness_prior"}
    assert priors("handheld", "fast") == {"motion_smoothness_prior"}
    assert priors("handheld", "timelapse") == set()
    assert priors("stable_level", "timelapse") == {"level_prior"}


def test_init_problem_is_trail_local() -> None:
    p = build_init_problem(Trail("a:t1", "a", 3, 4), _relposes(5), "tracks.bin")
    assert p["tracks"] == {"file": "tracks.bin"} and p["objects"] == [] and p["factors"] == []
    assert [f["index"] for f in p["trails"][0]["frames"]] == [3, 4]
    assert [(r["from"], r["to"]) for r in p["trails"][0]["relative_poses"]] == [(3, 4)]
