from __future__ import annotations

import numpy as np
import pytest

from pandora_server.domain import tracks as trk
from pandora_server.domain.geometry import Pose, Sim3, chain_relative_poses, quat_to_rot, rot_to_quat, rotation_angle
from pandora_server.domain.relative_pose import estimate_relative_pose
from pandora_server.domain.trail_cutting import CutParams, FrameStat, cut_trails
from tests import synth


def random_rotation(rng: np.random.Generator) -> np.ndarray:
    q = rng.normal(size=4)
    return quat_to_rot(q / np.linalg.norm(q))


def test_quaternion_roundtrip_and_convention() -> None:
    rng = np.random.default_rng(0)
    for _ in range(50):
        r = random_rotation(rng)
        q = rot_to_quat(r)
        assert q[0] >= 0 and np.linalg.norm(q) == pytest.approx(1.0)
        np.testing.assert_allclose(quat_to_rot(q), r, atol=1e-12)
    # [w, x, y, z]: 90° about +Z maps x to y
    np.testing.assert_allclose(quat_to_rot([np.sqrt(0.5), 0, 0, np.sqrt(0.5)]) @ [1, 0, 0], [0, 1, 0], atol=1e-12)


def test_pose_compose_inverse_and_sim3_world_pose() -> None:
    rng = np.random.default_rng(1)
    a, b = Pose(random_rotation(rng), rng.normal(size=3)), Pose(random_rotation(rng), rng.normal(size=3))
    p = rng.normal(size=3)
    np.testing.assert_allclose(a.compose(b).apply(p), a.apply(b.apply(p)), atol=1e-12)
    np.testing.assert_allclose(a.inverse().apply(a.apply(p)), p, atol=1e-12)
    np.testing.assert_allclose(Pose.from_json(a.to_json()).r, a.r, atol=1e-12)
    # contracts §1: R = R_wt·R_tf, t = s·R_wt·t_tf + t_wt
    sim = Sim3(random_rotation(rng), rng.normal(size=3), 2.5)
    world = sim.world_pose(b)
    np.testing.assert_allclose(world.r, sim.r @ b.r, atol=1e-12)
    np.testing.assert_allclose(world.t, 2.5 * sim.r @ b.t + sim.t, atol=1e-12)
    assert Sim3.from_json(sim.to_json()).s == 2.5


def test_chain_relative_poses_follows_the_contract_convention() -> None:
    truth = synth.trajectory(7, step=0.2)
    rel = {i: synth.relative(truth[i - 1], truth[i]) for i in range(1, 7)}
    chained = chain_relative_poses(7, rel)
    centre = truth[3]
    np.testing.assert_allclose(chained[3].r, np.eye(3), atol=1e-12)
    np.testing.assert_allclose(chained[3].t, 0, atol=1e-12)
    for got, want in zip(chained, truth, strict=True):
        expected = centre.inverse().compose(want)
        assert rotation_angle(got.r @ expected.r.T) < 1e-6
    # direction of travel is preserved (steps here have equal length, so positions match up to scale)
    d_got = chained[6].t - chained[0].t
    d_want = centre.inverse().compose(truth[6]).t - centre.inverse().compose(truth[0]).t
    assert np.dot(d_got, d_want) / (np.linalg.norm(d_got) * np.linalg.norm(d_want)) > 0.999
    steps = [np.linalg.norm(chained[i].t - chained[i - 1].t) for i in range(1, 7)]
    assert np.mean(steps) == pytest.approx(1.0)


def _bearing_pairs(model: str, pose_a: Pose, pose_b: Pose, n: int, rng: np.random.Generator):  # type: ignore[no-untyped-def]
    scene = synth.Scene(0)
    cam = synth.make_camera(model, 1600, 800 if model == "equirect_360" else 900)
    px = np.stack([rng.uniform(0, cam.width, n), rng.uniform(cam.height * 0.15, cam.height * 0.85, n)], axis=1)
    b_a = cam.unproject(px)
    hit, _ = scene.cast(pose_a.t, b_a @ pose_a.r.T)
    b_b = pose_b.inverse().apply(hit)
    b_b /= np.linalg.norm(b_b, axis=1, keepdims=True)
    return b_a, b_b, cam


@pytest.mark.parametrize("model", ["equirect_360", "pinhole"])
def test_relative_pose_with_outliers(model: str) -> None:
    rng = np.random.default_rng(3)
    a = Pose(synth.look_rotation(0.3), np.array([-1.0, -0.5, 0.0]))
    b = Pose(synth.look_rotation(0.36, 0.02, 0.01), np.array([-0.7, -0.45, 0.05]))
    b_a, b_b, cam = _bearing_pairs(model, a, b, 300, rng)
    b_b += rng.normal(scale=0.2 * cam.pixel_angle(), size=b_b.shape)
    b_b /= np.linalg.norm(b_b, axis=1, keepdims=True)
    outliers = rng.choice(300, 60, replace=False)
    junk = rng.normal(size=(60, 3))
    b_b[outliers] = junk / np.linalg.norm(junk, axis=1, keepdims=True)
    est = estimate_relative_pose(b_a, b_b, 1.5 * cam.pixel_angle(), np.random.default_rng(0))
    r_true, t_true = synth.relative(a, b)
    assert est.ok
    assert np.degrees(rotation_angle(est.r @ r_true.T)) < 0.2
    assert np.degrees(np.arccos(np.clip(est.t_dir @ t_true, -1, 1))) < 3.0
    assert est.inliers[outliers].sum() <= 6  # a few junk bearings may land on an epipolar plane
    inlier_mask = np.ones(300, bool)
    inlier_mask[outliers] = False
    assert est.inliers[inlier_mask].mean() > 0.9


@pytest.mark.parametrize("model", ["equirect_360", "pinhole"])
def test_relative_pose_pure_rotation_reports_zero_translation(model: str) -> None:
    rng = np.random.default_rng(4)
    a = Pose(synth.look_rotation(0.3), np.zeros(3))
    b = Pose(synth.look_rotation(0.38, 0.03), np.zeros(3))
    b_a, b_b, cam = _bearing_pairs(model, a, b, 200, rng)
    est = estimate_relative_pose(b_a, b_b, 1.5 * cam.pixel_angle(), np.random.default_rng(0))
    r_true, _ = synth.relative(a, b)
    assert est.ok and est.inliers.all()
    np.testing.assert_allclose(est.t_dir, 0)
    assert np.degrees(rotation_angle(est.r @ r_true.T)) < 0.01


def test_relative_pose_fails_on_garbage_and_too_few_points() -> None:
    rng = np.random.default_rng(5)
    a = rng.normal(size=(200, 3))
    b = rng.normal(size=(200, 3))
    a /= np.linalg.norm(a, axis=1, keepdims=True)
    b /= np.linalg.norm(b, axis=1, keepdims=True)
    assert not estimate_relative_pose(a, b, 0.003, np.random.default_rng(0)).ok
    assert not estimate_relative_pose(a[:5], a[:5], 0.003, np.random.default_rng(0)).ok


def _stats(rows: list[tuple[int, int, bool]]) -> list[FrameStat]:
    return [FrameStat(i, tracked, survived, ok) for i, (tracked, survived, ok) in enumerate(rows)]


def test_cut_trails_hand_built_statistics() -> None:
    assert cut_trails([]) == []
    assert cut_trails(_stats([(0, 0, True)])) == [(0, 0)]
    steady = [(0, 0, True)] + [(300, 290, True)] * 5
    assert cut_trails(_stats(steady)) == [(0, 5)]
    # pose failure at frame 3; most tracks lost at frame 6; too few tracks at frame 8
    rows = [
        (0, 0, True), (300, 295, True), (300, 280, True), (300, 0, False), (300, 290, True), (300, 285, True),
        (300, 100, True), (300, 280, True), (20, 5, True), (300, 290, True),
    ]  # fmt: skip
    assert cut_trails(_stats(rows)) == [(0, 2), (3, 5), (6, 7), (8, 9)]
    # thresholds are parameters
    assert cut_trails(_stats(rows), CutParams(min_survival=0.2, min_tracks=3)) == [(0, 2), (3, 9)]
    # gradual loss is not a cut
    gradual = [(0, 0, True), (300, 200, True), (200, 140, True), (140, 100, True)]
    assert cut_trails(_stats(gradual)) == [(0, 3)]
    # every frame belongs to exactly one trail
    covered = [i for a, b in cut_trails(_stats(rows)) for i in range(a, b + 1)]
    assert covered == list(range(len(rows)))


def test_tracks_binary_layout_and_roundtrip() -> None:
    rec = trk.make_records([7, 9], 3, [[0, 0, 1], [1, 0, 0]])
    data = trk.encode(rec)
    assert data[:4] == b"PTRK"
    assert int.from_bytes(data[4:8], "little") == 1
    assert int.from_bytes(data[8:16], "little") == 2
    assert len(data) == 16 + 2 * 20
    # first record: track 7, frame 3, bearing (0, 0, 1) as little-endian float32
    assert data[16:24] == (7).to_bytes(4, "little") + (3).to_bytes(4, "little")
    np.testing.assert_array_equal(np.frombuffer(data[24:36], "<f4"), [0, 0, 1])
    back = trk.decode(data)
    assert back["track_id"].tolist() == [7, 9] and back["frame_index"].tolist() == [3, 3]
    with pytest.raises(ValueError):
        trk.decode(b"NOPE" + data[4:])


def test_split_by_trails_never_lets_a_track_span_two_trails() -> None:
    parts = []
    # track 0 lives in frames 0..5, track 1 in 0..2, track 2 in 3..5, track 3 only in frame 2, track 4 in 2..3
    life = {0: range(0, 6), 1: range(0, 3), 2: range(3, 6), 3: range(2, 3), 4: range(2, 4)}
    for frame in range(6):
        ids = [t for t, r in life.items() if frame in r]
        parts.append(trk.make_records(ids, frame, [[0, 0, 1]] * len(ids)))
    records = np.concatenate(parts)
    out = np.concatenate(list(trk.split_by_trails(records, [(0, 2), (3, 5)])))
    assert list(zip(out["frame_index"], out["track_id"], strict=True)) == sorted(
        zip(out["frame_index"], out["track_id"], strict=True)
    )
    first = out[out["frame_index"] <= 2]
    second = out[out["frame_index"] >= 3]
    assert not set(first["track_id"]) & set(second["track_id"])
    # trail 1 keeps tracks 0 and 1 (track 3 and 4 have a single sighting there); trail 2 keeps 0' and 2
    assert sorted(set(first["track_id"])) == [0, 1] and len(first) == 6
    assert sorted(set(second["track_id"])) == [2, 3] and len(second) == 6
    ids, counts = np.unique(out["track_id"], return_counts=True)
    assert (counts >= 2).all()
    shifted = trk.offset_records(out, 100, 50)
    assert shifted["frame_index"].min() == 100 and shifted["track_id"].min() == 50
    assert len(trk.frame_slice(out, 1, 3)) == 2 + 2 + 2
