"""OpenCvTracker on synthetic image sequences with known camera motion (both camera models)."""

from __future__ import annotations

import numpy as np
import pytest

from pandora_server.adapters.opencv_tracker import OpenCvTracker
from pandora_server.domain.geometry import Pose, quat_to_rot, rotation_angle
from pandora_server.domain.motion import VELOCITIES
from pandora_server.domain.trail_cutting import cut_trails
from tests import synth

CASES = {
    # model: (full-resolution size, tracking image size)
    "equirect_360": ((1920, 960), (960, 480)),
    "pinhole": ((640, 480), (640, 480)),
}


def run(model: str, n: int, velocity: str = "slow", scene_switch: int | None = None):  # type: ignore[no-untyped-def]
    full, track = CASES[model]
    cam = synth.make_camera(model, *full)
    scenes = [synth.Scene(0), synth.Scene(7)]
    poses = synth.trajectory(n, step=0.04)
    session = OpenCvTracker().start(cam, track, VELOCITIES.get(velocity).tracker, first_track_id=100, seed=1)
    results = []
    for i, pose in enumerate(poses):
        scene = scenes[1] if scene_switch is not None and i >= scene_switch else scenes[0]
        results.append(session.process(i, scene.render(cam, pose, track)))
    return cam, scenes[0], poses, results


@pytest.mark.parametrize("model", list(CASES))
def test_tracks_follow_the_known_motion(model: str) -> None:
    n = 10
    cam, scene, poses, results = run(model, n)
    full, track = CASES[model]
    px_angle = cam.pixel_angle() * full[0] / track[0]  # one tracking pixel, in radians

    first = results[0]
    assert first.stat.pose_ok and first.stat.tracked == 0
    assert len(first.track_ids) > 150  # uniformly spread seeds over a textured scene
    assert first.track_ids.min() >= 100  # first_track_id is honoured
    np.testing.assert_allclose(np.linalg.norm(first.bearings, axis=1), 1.0, atol=1e-5)

    # ground-truth 3D point of each track from its first sighting
    points: dict[int, np.ndarray] = {}
    errors = []
    for i, ft in enumerate(results):
        assert list(ft.track_ids) == sorted(ft.track_ids)
        if i > 0:
            assert ft.stat.pose_ok
            assert ft.stat.survived > 0.9 * ft.stat.tracked
            r_true, t_true = synth.relative(poses[i - 1], poses[i])
            assert np.degrees(rotation_angle(quat_to_rot(ft.rel_q) @ r_true.T)) < 0.25
            assert np.degrees(np.arccos(np.clip(np.dot(ft.rel_t, t_true), -1, 1))) < 25.0
        for tid, b in zip(ft.track_ids, ft.bearings.astype(float), strict=True):
            if tid not in points:
                points[tid] = scene.cast(poses[i].t, (b @ poses[i].r.T)[None])[0][0]
            else:
                expected = poses[i].inverse().apply(points[tid])
                errors.append(np.linalg.norm(expected / np.linalg.norm(expected) - b))
    errors_px = np.array(errors) / px_angle
    # bearings are those of the same scene point, to sub-pixel accuracy of the tracking image:
    # this pins down the pixel-centre convention and the full-resolution scaling
    assert np.median(errors_px) < 0.3
    assert np.percentile(errors_px, 95) < 1.0
    # long tracks exist
    last = set(results[-1].track_ids)
    assert len(last & set(first.track_ids)) > 0.6 * len(first.track_ids)


def test_equirect_tracks_cross_the_seam() -> None:
    cam = synth.make_camera("equirect_360", 960, 480)
    scene = synth.Scene(0)
    session = OpenCvTracker().start(cam, (480, 240), VELOCITIES.get("slow").tracker)
    # pure yaw: the image content shifts horizontally (about 50 full-resolution pixels in total) and wraps
    start: dict[int, float] = {}
    for i in range(12):
        pose = Pose(synth.look_rotation(0.3 + 0.03 * i), np.zeros(3))
        ft = session.process(i, scene.render(cam, pose, (480, 240)))
        px, _ = cam.project(ft.bearings.astype(float))
        if i == 0:
            start = {int(t): float(p[0]) for t, p in zip(ft.track_ids, px, strict=True)}
        else:
            assert ft.stat.pose_ok
            np.testing.assert_allclose(ft.rel_t, 0)  # pure rotation → no translation direction
    final = {int(t): float(p[0]) for t, p in zip(ft.track_ids, px, strict=True)}
    near_seam = [t for t, u in start.items() if min(u, 960 - u) < 45]
    assert len(near_seam) >= 6
    crossed = [t for t in near_seam if t in final and (start[t] < 480) != (final[t] < 480)]
    assert len(crossed) >= 3
    for t in crossed:
        shift = (final[t] - start[t] + 480) % 960 - 480  # shortest signed horizontal displacement
        assert abs(abs(shift) - 0.33 / cam.pixel_angle()) < 3.0


@pytest.mark.parametrize("model", list(CASES))
def test_scene_cut_is_detected_and_tracks_restart(model: str) -> None:
    _, _, _, results = run(model, 8, scene_switch=4)
    stats = [r.stat for r in results]
    assert cut_trails(stats) == [(0, 3), (4, 7)]
    before, after = set(results[3].track_ids), set(results[4].track_ids)
    assert len(after) > 100  # reseeded on the first frame of the new scene
    # (the pipeline's track splitting guarantees separation even if a few ids survive by chance)
    assert len(before & after) < 0.2 * len(before)


def test_velocity_parameters_differ() -> None:
    slow, fast, lapse = (VELOCITIES.get(v).tracker for v in ("slow", "fast", "timelapse"))
    assert slow.search_radius_frac < fast.search_radius_frac < lapse.search_radius_frac
    assert slow.template_refresh > fast.template_refresh > lapse.template_refresh == 1


def test_fast_velocity_follows_large_steps() -> None:
    cam = synth.make_camera("pinhole", 640, 480)
    scene = synth.Scene(0)
    poses = synth.trajectory(6, step=0.12, yaw_rate=0.02)  # ~12 px of image motion per frame
    slow = OpenCvTracker().start(cam, (640, 480), VELOCITIES.get("slow").tracker)
    fast = OpenCvTracker().start(cam, (640, 480), VELOCITIES.get("fast").tracker)
    for i, pose in enumerate(poses):
        img = scene.render(cam, pose)
        f = fast.process(i, img)
        slow.process(i, img)
        if i > 0:
            assert f.stat.pose_ok and f.stat.survived > 0.7 * f.stat.tracked
