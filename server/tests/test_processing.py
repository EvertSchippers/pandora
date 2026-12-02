"""The processing pipeline and use-cases with in-memory fakes only (no ffmpeg, no disk, no engine)."""

from __future__ import annotations

import json

import numpy as np
import pytest

from pandora_server.adapters.memory import FakeFrameSource, FakeSolver, FakeTracker
from pandora_server.app.context import init_poses_key, tracks_key
from pandora_server.app.processing import partial_key
from pandora_server.domain import tracks as trk
from pandora_server.domain.entities import ConflictError, NotFoundError, ValidationError, VideoInfo
from pandora_server.ports import SolverUnavailableError
from tests.conftest import add_ready_video, make_fake_container


def test_pipeline_produces_thumbnails_trails_tracks_and_init_poses() -> None:
    c = make_fake_container(tracker=FakeTracker(n_tracks=20, breaks=[5]))
    add_ready_video(c)
    v = c.videos.get("vid")
    assert v.status == "ready" and v.error is None
    assert (v.width, v.height, v.fps, v.frame_count, v.frames_available) == (64, 32, 10.0, 12, 12)
    assert v.thumbnails_complete and v.filename == "clip.mp4"
    assert c.videos.thumbnail("vid:11") == b"thumb-11"
    assert c.videos.progress("vid").stage == "done"

    trails = c.videos.trails("vid")
    assert [(t.trail_id, t.start_index, t.end_index, t.frame_count) for t in trails] == [
        ("vid:t0", 0, 4, 5),
        ("vid:t1", 5, 11, 7),
    ]
    frames = list(c.videos.frames("vid"))
    assert [f["trail_id"] for f in frames] == ["vid:t0"] * 5 + ["vid:t1"] * 7
    assert frames[3] == {"frame_id": "vid:3", "index": 3, "timestamp": 0.3, "trail_id": "vid:t0"}

    records = trk.decode(c.ctx.blobs.read_bytes(tracks_key("vid")))
    assert len(records) == 12 * 20
    keys = list(zip(records["frame_index"].tolist(), records["track_id"].tolist(), strict=True))
    assert keys == sorted(keys)  # sorted by frame, then track
    first, second = records[records["frame_index"] <= 4], records[records["frame_index"] >= 5]
    assert not set(first["track_id"]) & set(second["track_id"])  # a track never spans two trails
    assert v.track_count == 40 == int(records["track_id"].max()) + 1
    np.testing.assert_allclose(
        np.linalg.norm(np.stack([records["bx"], records["by"], records["bz"]], 1), axis=1), 1, atol=1e-6
    )
    assert not c.ctx.blobs.exists(partial_key("vid"))  # working file is removed

    # init ran once per trail through the solver port, on trail-local track slices
    solver: FakeSolver = c.ctx.solver  # type: ignore[assignment]
    assert [call[0] for call in solver.calls] == ["init", "init"]
    problem, slices = solver.calls[1][1], solver.calls[1][2]
    assert [f["id"] for f in problem["trails"][0]["frames"]] == [f"vid:{i}" for i in range(5, 12)]
    assert [(r["from"], r["to"]) for r in problem["trails"][0]["relative_poses"]] == [(i, i + 1) for i in range(5, 11)]
    assert (slices[0].start_index, slices[0].end_index) == (5, 11)

    sol = c.videos.solution("vid")
    assert sol["solve_id"] is None and sol["revision"] is None and sol["stale"] is False
    assert len(sol["frames"]) == 12
    assert all(t["S_world_trail"] == {"t": [0, 0, 0], "q": [1, 0, 0, 0], "s": 1.0} for t in sol["trails"])
    # central frame of each trail is the identity; the fake camera moves along +x
    by_index = {f["index"]: f["T_world_frame"] for f in sol["frames"]}
    assert by_index[2]["t"] == [0, 0, 0] and by_index[8]["t"] == [0, 0, 0]
    assert by_index[3]["t"][0] == pytest.approx(1.0) and by_index[1]["t"][0] == pytest.approx(-1.0)


def test_equirect_must_be_two_to_one() -> None:
    c = make_fake_container(frames=FakeFrameSource(VideoInfo(64, 48, 10.0, 5)))
    add_ready_video(c)
    v = c.videos.get("vid")
    assert v.status == "failed" and "2:1" in (v.error or "")
    p = c.videos.progress("vid")
    assert p.stage == "failed" and "2:1" in p.message
    assert c.videos.thumbnail_entries("vid") == ([], True)
    # a pinhole video of the same size is fine
    c2 = make_fake_container(frames=FakeFrameSource(VideoInfo(64, 48, 10.0, 5)))
    add_ready_video(c2, model="pinhole", params={"cx": 32, "cy": 24, "f": 50})
    assert c2.videos.get("vid").status == "ready"


def test_probe_failure_and_missing_engine_fail_the_video() -> None:
    source = FakeFrameSource()
    source.probe_error = ValueError("not a readable video file")
    c = make_fake_container(frames=source)
    add_ready_video(c)
    assert c.videos.get("vid").status == "failed" and "readable" in (c.videos.get("vid").error or "")

    class NoEngine(FakeSolver):
        def init(self, *a, **k):  # type: ignore[no-untyped-def]
            raise SolverUnavailableError("engine binary 'pandora-engine' cannot be run")

    c = make_fake_container(solver=NoEngine())
    add_ready_video(c)
    assert c.videos.get("vid").status == "failed" and "pandora-engine" in (c.videos.get("vid").error or "")


def test_engine_init_failure_falls_back_to_dead_reckoning() -> None:
    c = make_fake_container(solver=FakeSolver(fail_with="singular system"))
    add_ready_video(c)
    assert c.videos.get("vid").status == "ready"
    sol = c.videos.solution("vid")
    assert len(sol["frames"]) == 12
    assert {f["index"]: f["T_world_frame"]["t"][0] for f in sol["frames"]}[7] == pytest.approx(1.0)


def test_restart_resumes_tracking_from_the_checkpoint() -> None:
    reference = make_fake_container()
    add_ready_video(reference)

    c = make_fake_container()
    source = FakeFrameSource(fail_after=7)  # the process "dies" while decoding frame 7
    c.ctx.frames = source
    c.videos.create("vid", "equirect_360", {}, "stable_level", "slow")
    key, w = c.videos.begin_upload("vid", "clip.mp4")
    w.write(b"x")
    w.close()
    c.videos.complete_upload("vid", key, "clip.mp4")
    job = c.ctx.queue.claim_next()
    assert job is not None
    with pytest.raises(KeyboardInterrupt):
        c.runner.handlers["process"](
            __import__("pandora_server.app.jobs", fromlist=["JobContext"]).JobContext(job, c.ctx.queue, lambda: False)
        )
    v = c.videos.get("vid")
    assert v.status == "processing" and 4 <= v.frames_available <= 7
    state = c.ctx.queue.jobs[job.job_id].state  # type: ignore[attr-defined]
    assert state["stage"] == "track" and state["frames_done"] == 4  # checkpoint every 4 frames

    # "restart": interrupted jobs are requeued, the worker picks the job up again
    source.fail_after = None
    assert c.ctx.queue.requeue_running() == 1
    c.runner.run_pending()
    v = c.videos.get("vid")
    assert v.status == "ready" and v.frames_available == 12
    assert source.decode_calls == [0, 2]  # resumed at frame 4 − 2 frames of overlap, not from scratch
    assert c.videos.thumbnail("vid:0") == b"thumb-0" and c.videos.thumbnail("vid:11") == b"thumb-11"

    # the restart does not cut the trail, and every frame still has tracks and an initial pose
    assert [(t.start_index, t.end_index) for t in c.videos.trails("vid")] == [(0, 11)]
    records = trk.decode(c.ctx.blobs.read_bytes(tracks_key("vid")))
    keys = list(zip(records["frame_index"].tolist(), records["track_id"].tolist(), strict=True))
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    per_frame = np.bincount(records["frame_index"], minlength=12)
    assert (
        (per_frame >= 20).all() and per_frame[2] == 40 and per_frame[3] == 40
    )  # overlap frames carry both generations
    ref_poses = reference.ctx.blobs.read_bytes(init_poses_key("vid"))
    np.testing.assert_allclose(
        np.frombuffer(c.ctx.blobs.read_bytes(init_poses_key("vid"))), np.frombuffer(ref_poses), atol=1e-9
    )


def test_resume_after_tracking_does_not_decode_again() -> None:
    c = make_fake_container()
    source: FakeFrameSource = c.ctx.frames  # type: ignore[assignment]

    class DiesInInit(FakeSolver):
        def init(self, *a, **k):  # type: ignore[no-untyped-def]
            raise KeyboardInterrupt

    good = c.ctx.solver
    c.ctx.solver = DiesInInit()
    c.videos.create("vid", "equirect_360", {}, "stable_level", "slow")
    key, w = c.videos.begin_upload("vid", None)
    w.write(b"x")
    w.close()
    c.videos.complete_upload("vid", key, None)
    with pytest.raises(KeyboardInterrupt):
        c.runner.run_pending()
    c.ctx.solver = good
    c.ctx.queue.requeue_running()
    c.runner.run_pending()
    assert c.videos.get("vid").status == "ready"
    assert source.decode_calls == [0]


def test_delete_video_removes_everything() -> None:
    c = make_fake_container()
    add_ready_video(c)
    c.annotations.add_annotation(
        "door", "point_feature", {"frame_id": "vid:1", "pixels": [[1, 2]], "geometry": {"offset": [0, 0, 0]}}
    )
    c.videos.delete("vid")
    with pytest.raises(NotFoundError):
        c.videos.get("vid")
    assert not [k for k in c.ctx.blobs.blobs if k.startswith("videos/vid/")]  # type: ignore[attr-defined]
    assert c.annotations.list_annotations() == []
    assert [o["object_id"] for o in c.annotations.list_objects()] == ["door"]  # objects are global


def test_video_validation_and_upload_conflicts() -> None:
    c = make_fake_container()
    with pytest.raises(ValidationError):
        c.videos.create("bad id", "equirect_360", {}, "handheld", "slow")
    with pytest.raises(ValidationError):
        c.videos.create("v", "pinhole", {"cx": 1}, "handheld", "slow")
    with pytest.raises(ValidationError):
        c.videos.create("v", "equirect_360", {}, "wobbly", "slow")
    c.videos.create("v", "equirect_360", {}, "handheld", "slow")
    with pytest.raises(ConflictError):
        c.videos.create("v", "equirect_360", {}, "handheld", "slow")
    assert c.videos.progress("v").stage == "queued"
    key, w = c.videos.begin_upload("v", "a.MOV")
    assert key == "videos/v/source.mov"
    w.close()
    with pytest.raises(ValidationError):  # empty body
        c.videos.complete_upload("v", key, "a.MOV")
    add_ready_video(c, "w")
    with pytest.raises(ConflictError):
        c.videos.begin_upload("w", None)


def test_annotations_observations_and_revisions() -> None:
    c = make_fake_container()
    add_ready_video(c, "a")
    add_ready_video(c, "b")
    A = c.annotations
    rev = lambda fid: c.videos.get(fid).revision  # noqa: E731
    assert (rev("a"), rev("b")) == (0, 0)

    an1 = A.add_annotation(
        "door", "point_feature", {"frame_id": "a:1", "pixels": [[10, 5]], "geometry": {"offset": [0, 0, 1]}}
    )
    assert an1.object_id == "door" and an1.file_id == "a" and an1.sigma_px == 2.0 and an1.pixels == [[10.0, 5.0]]
    assert (rev("a"), rev("b")) == (1, 0)
    objects = A.list_objects()
    assert objects[0]["object_id"] == "door" and objects[0]["features"][0].feature_id == an1.feature_id
    # a second sighting of the same feature, in another video: no geometry needed; both videos are affected
    an2 = A.add_annotation(
        "door", "point_feature", {"frame_id": "b:2", "pixels": [[3, 4]], "feature_id": an1.feature_id}
    )
    assert an2.feature_id == an1.feature_id and (rev("a"), rev("b")) == (2, 1)
    # free feature without geometry; explicit new feature id
    an3 = A.add_annotation(
        "door", "edge_line", {"frame_id": "a:0", "pixels": [[1, 1], [2, 2]], "free": True, "feature_id": "edge1"}
    )
    assert an3.feature_id == "edge1" and A.ctx.repo.get_feature("edge1").free  # type: ignore[union-attr]

    for bad, exc in [
        ({"frame_id": "a:1", "pixels": [[1, 1]]}, ValidationError),  # new feature needs geometry
        (
            {"frame_id": "a:1", "pixels": [[1, 1], [2, 2]], "geometry": {"offset": [0, 0, 0]}},
            ValidationError,
        ),  # pixel count
        ({"frame_id": "a:1", "pixels": [[1, 1]], "geometry": {"point": [0, 0, 0]}}, ValidationError),  # wrong geometry
        ({"frame_id": "a:99", "pixels": [[1, 1]], "geometry": {"offset": [0, 0, 0]}}, NotFoundError),  # no such frame
        ({"frame_id": "nope:1", "pixels": [[1, 1]], "geometry": {"offset": [0, 0, 0]}}, NotFoundError),
        ({"frame_id": "a:1", "pixels": [[1, 1]], "feature_id": "edge1"}, ConflictError),  # feature has another type
    ]:
        with pytest.raises(exc):
            A.add_annotation("door", "point_feature", bad)
    with pytest.raises(ConflictError):  # feature belongs to another object
        A.add_annotation(
            "window", "point_feature", {"frame_id": "a:1", "pixels": [[1, 1]], "feature_id": an1.feature_id}
        )
    with pytest.raises(ValidationError):
        A.add_annotation("door", "blob", {"frame_id": "a:1", "pixels": [[1, 1]]})
    with pytest.raises(ValidationError):
        A.add_annotation(
            "door",
            "cylinder_silhouette",
            {
                "frame_id": "a:1",
                "pixels": [[1, 1], [2, 2]],
                "geometry": {"origin": [0, 0, 0], "axis": [0, 0, 0], "radius": 1},
            },
        )

    assert len(A.list_annotations()) == 3 and len(A.list_annotations(file_id="a")) == 2
    assert [a.annotation_id for a in A.list_annotations(frame_id="b:2")] == [an2.annotation_id]
    assert len(A.list_annotations(object_id="door", file_id="b")) == 1

    before = (rev("a"), rev("b"))
    co = A.add_camera_observation("b:0", {"value": [1, 2, 3], "accuracy": 0.1}, None, {"value": 0.5, "accuracy": 0.01})
    assert co.file_id == "b" and co.tilt is None and (rev("a"), rev("b")) == (before[0], before[1] + 1)
    with pytest.raises(ValidationError):
        A.add_camera_observation("b:0", None, None, None)
    assert A.list_camera_observations("a") == [] and len(A.list_camera_observations()) == 1

    A.add_annotation(
        "pole", "point_feature", {"frame_id": "a:2", "pixels": [[1, 1]], "geometry": {"offset": [0, 0, 0]}}
    )
    before = (rev("a"), rev("b"))
    so = A.add_scale_observation("door", [0, 0, 0], "pole", [0, 0, 1], 2.0)
    assert so.accuracy == 0.01 and (rev("a"), rev("b")) == (before[0] + 1, before[1] + 1)  # object-level: all videos
    with pytest.raises(NotFoundError):
        A.add_scale_observation("door", [0, 0, 0], "ghost", [0, 0, 0], 1.0)

    A.delete_annotation(an2.annotation_id)
    assert (rev("a"), rev("b")) == (before[0] + 2, before[1] + 2)
    A.delete_camera_observation(co.observation_id)
    assert rev("b") == before[1] + 3 and rev("a") == before[0] + 2
    A.delete_object("pole")  # cascades to its features, annotations and scale observations
    assert A.list_scale_observations() == [] and len(A.list_annotations(object_id="pole")) == 0
    assert (rev("a"), rev("b")) == (before[0] + 3, before[1] + 4)
    for fn, arg in [
        (A.delete_annotation, "x"),
        (A.delete_object, "x"),
        (A.delete_camera_observation, "x"),
        (A.delete_scale_observation, "x"),
    ]:
        with pytest.raises(NotFoundError):
            fn(arg)


def test_solve_flow_revision_and_stale() -> None:
    c = make_fake_container()
    add_ready_video(c, "a")
    add_ready_video(c, "b", model="pinhole", params={"cx": 32, "cy": 16, "f": 40}, motion_type="handheld")
    c.videos.create("empty", "equirect_360", {}, "handheld", "slow")
    A = c.annotations
    an = A.add_annotation(
        "door", "point_feature", {"frame_id": "a:1", "pixels": [[32, 16]], "geometry": {"offset": [0, 0, 1]}}
    )
    A.add_annotation("door", "point_feature", {"frame_id": "b:2", "pixels": [[32, 16]], "feature_id": an.feature_id})
    co = A.add_camera_observation("a:0", {"value": [0, 0, 0], "accuracy": 0.1}, None, None)

    with pytest.raises(ValidationError):
        c.solves.start(["empty"])  # not ready
    with pytest.raises(NotFoundError):
        c.solves.start(["nope"])

    solve = c.solves.start(None)  # default: all ready videos
    assert solve.status == "queued" and solve.file_ids == ["a", "b"]
    c.runner.run_pending()
    done = c.solves.get(solve.solve_id)
    assert done.status == "done" and done.fraction == 1.0 and done.error is None
    assert done.summary is not None and done.summary["status"] == "converged"

    solver: FakeSolver = c.ctx.solver  # type: ignore[assignment]
    command, problem, slices, workdir = solver.calls[-1]
    assert command == "solve" and workdir == f"solves/{solve.solve_id}"
    # per-problem frame indices and track ids are unique across videos
    assert [f["index"] for t in problem["trails"] for f in t["frames"]] == list(range(24))
    assert [(s.key, s.frame_offset, s.track_offset) for s in slices] == [
        ("videos/a/tracks.bin", 0, 0),
        ("videos/b/tracks.bin", 12, 20),
    ]
    assert all("T_trail_frame" in f for t in problem["trails"] for f in t["frames"])  # init poses are passed on
    # problem and solution are kept for debugging
    assert json.loads(c.ctx.blobs.read_bytes(f"{workdir}/problem.json"))["format_version"] == 1
    assert json.loads(c.ctx.blobs.read_bytes(f"{workdir}/solution.json"))["status"] == "converged"

    for fid in ("a", "b"):
        v = c.videos.get(fid)
        assert v.solution_revision == v.revision
        sol = c.videos.solution(fid)
        assert sol["solve_id"] == solve.solve_id and sol["revision"] == v.revision and sol["stale"] is False
        assert len(sol["frames"]) == 12 and all(f["frame_id"].startswith(fid + ":") for f in sol["frames"])
        assert [t["trail_id"] for t in sol["trails"]] == [f"{fid}:t0"]
        assert [o["object_id"] for o in sol["objects"]] == ["door"]
        assert sol["features"][0]["geometry"] == {"offset": [0.0, 0.0, 1.0]}
    res_a = {(r["kind"], r["ref_id"], r["type"]) for r in c.videos.solution("a")["residuals"]}
    assert res_a == {
        ("annotation", an.annotation_id, "point_feature"),
        ("camera_observation", co.observation_id, "camera_position"),
    }
    assert len(c.videos.solution("b")["residuals"]) == 1

    # any annotation/observation change makes the stored solution stale
    A.add_camera_observation("a:3", None, {"pitch": 0, "roll": 0, "accuracy": 0.01}, None)
    assert c.videos.solution("a")["stale"] is True and c.videos.solution("b")["stale"] is False
    name, media, body = c.videos.export_poses("a", "json")
    assert name == "a_poses.json" and json.loads(body)["stale"] is True
    name, media, body = c.videos.export_poses("a", "blender")
    assert name.endswith(".py") and b"import bpy" in body
    with pytest.raises(ValidationError):
        c.videos.export_poses("a", "fbx")

    # a failing engine marks the solve failed and keeps the previous solution
    c.ctx.solver = FakeSolver(fail_with="engine exploded")
    failed = c.solves.start(["a"])
    c.runner.run_pending()
    got = c.solves.get(failed.solve_id)
    assert got.status == "failed" and got.error == "engine exploded"
    assert c.videos.solution("a")["solve_id"] == solve.solve_id
    with pytest.raises(NotFoundError):
        c.solves.get("nope")


def test_capabilities_merge_engine_capabilities() -> None:
    c = make_fake_container()
    caps = c.videos.capabilities()
    assert {m["type"]: m["params"] for m in caps["camera_models"]} == {"equirect_360": [], "pinhole": ["cx", "cy", "f"]}
    assert caps["motion_types"] == ["stable_level", "stable_yaw", "handheld"]
    assert caps["velocities"] == ["slow", "fast", "timelapse"]
    assert {a["type"]: (a["pixel_count"], a["geometry_fields"]) for a in caps["annotation_types"]} == {
        "point_feature": (1, ["offset"]),
        "edge_line": (2, ["point", "direction"]),
        "cylinder_silhouette": (2, ["origin", "axis", "radius"]),
    }
    assert caps["observation_types"] == ["camera_position", "camera_tilt", "camera_yaw", "scale_distance"]
    assert caps["engine"]["version"] == "fake-0" and "solve" in caps["engine"]["commands"]
    health = c.videos.health()
    assert (health["status"], health["version"], health["engine_version"]) == ("ok", caps["version"], "fake-0")

    class Broken(FakeSolver):
        def capabilities(self):  # type: ignore[no-untyped-def]
            raise SolverUnavailableError("no binary")

    c = make_fake_container(solver=Broken())
    assert c.videos.capabilities()["engine"]["available"] is False
    assert c.videos.health()["engine_version"] is None
