"""The same behavioural checks against the in-memory fake and real SQLite (incl. reopen)."""

from __future__ import annotations

import pytest

from pandora_server.adapters.memory import InMemoryJobQueue, InMemoryRepository
from pandora_server.adapters.sqlite import Database, SqliteJobQueue, SqliteRepository
from pandora_server.domain.entities import (
    Annotation,
    CameraObservation,
    Feature,
    NotFoundError,
    ScaleObservation,
    Solve,
    Trail,
    Video,
)


@pytest.fixture(params=["memory", "sqlite"])
def stores(request, tmp_path):  # type: ignore[no-untyped-def]
    if request.param == "memory":
        return InMemoryRepository(), InMemoryJobQueue()
    db = Database(tmp_path / "test.sqlite")
    return SqliteRepository(db), SqliteJobQueue(db)


def test_repository_contract(stores) -> None:  # type: ignore[no-untyped-def]
    repo, _ = stores
    repo.add_video(Video("b", "pinhole", {"cx": 1.0, "cy": 2.0, "f": 3.0}, "handheld", "fast"))
    repo.add_video(Video("a", "equirect_360", {}, "stable_level", "slow"))
    assert [v.file_id for v in repo.list_videos()] == ["b", "a"]  # insertion order
    assert repo.get_video("zzz") is None
    got = repo.get_video("b")
    got.status = "mutated copy"
    assert repo.get_video("b").status == "created"
    v = repo.update_video("b", status="processing", width=640, frames_available=3)
    assert (v.status, v.width, v.frames_available) == ("processing", 640, 3)
    assert repo.get_video("b").camera_model_params == {"cx": 1.0, "cy": 2.0, "f": 3.0}
    with pytest.raises(NotFoundError):
        repo.update_video("zzz", status="x")
    repo.bump_revision(["a", "a", "zzz"])
    repo.bump_revision(None)
    assert (repo.get_video("a").revision, repo.get_video("b").revision) == (2, 1)

    repo.replace_trails("a", [Trail("a:t1", "a", 5, 9), Trail("a:t0", "a", 0, 4)])
    assert [t.trail_id for t in repo.list_trails("a")] == ["a:t0", "a:t1"]
    repo.replace_trails("a", [Trail("a:t0", "a", 0, 9)])
    assert [(t.start_index, t.end_index, t.frame_count) for t in repo.list_trails("a")] == [(0, 9, 10)]

    assert repo.ensure_object("door") is True and repo.ensure_object("door") is False
    repo.ensure_object("pole")
    repo.add_feature(Feature("f1", "door", "point_feature", {"offset": [0.0, 0.0, 1.0]}))
    repo.add_feature(Feature("f2", "pole", "edge_line", None, True))
    assert repo.get_feature("f2").free is True and repo.get_feature("nope") is None
    repo.add_annotation(Annotation("n1", "door", "f1", "point_feature", "a:3", "a", [[1.0, 2.0]]))
    repo.add_annotation(Annotation("n2", "pole", "f2", "edge_line", "b:0", "b", [[1.0, 2.0], [3.0, 4.0]], 1.5))
    repo.add_annotation(Annotation("n3", "door", "f1", "point_feature", "a:4", "a", [[5.0, 6.0]]))
    assert [a.annotation_id for a in repo.list_annotations()] == ["n1", "n2", "n3"]
    assert [a.annotation_id for a in repo.list_annotations(file_id="a")] == ["n1", "n3"]
    assert [a.annotation_id for a in repo.list_annotations(frame_id="a:4")] == ["n3"]
    assert [a.annotation_id for a in repo.list_annotations(object_id="pole")] == ["n2"]
    assert repo.get_annotation("n2").pixels == [[1.0, 2.0], [3.0, 4.0]] and repo.get_annotation("n2").sigma_px == 1.5
    assert repo.delete_annotation("n3") is True and repo.delete_annotation("n3") is False

    repo.add_camera_observation(
        CameraObservation("c1", "a:0", "a", position={"value": [1.0, 2.0, 3.0], "accuracy": 0.1})
    )
    repo.add_camera_observation(CameraObservation("c2", "b:1", "b", yaw={"value": 1.0, "accuracy": 0.1}))
    assert [o.observation_id for o in repo.list_camera_observations("b")] == ["c2"]
    assert repo.get_camera_observation("c1").position["value"] == [1.0, 2.0, 3.0]
    repo.add_scale_observation(ScaleObservation("s1", "door", [0.0, 0.0, 0.0], "pole", [0.0, 0.0, 1.0], 2.0))
    assert repo.get_scale_observation("s1").distance_a_b == 2.0

    assert repo.delete_object("pole") is True and repo.delete_object("pole") is False
    assert repo.list_objects() == ["door"]
    assert [f.feature_id for f in repo.list_features()] == ["f1"]
    assert [a.annotation_id for a in repo.list_annotations()] == ["n1"]
    assert repo.list_scale_observations() == []

    repo.delete_video("a")
    assert repo.get_video("a") is None and repo.list_trails("a") == []
    assert repo.list_annotations() == [] and [o.observation_id for o in repo.list_camera_observations()] == ["c2"]
    assert repo.delete_camera_observation("c2") is True and repo.delete_scale_observation("s1") is False

    solve = Solve("s", ["a"])
    repo.save_solve(solve)
    solve.status, solve.summary = "done", {"iterations": 3}
    repo.save_solve(solve)
    assert repo.get_solve("s").summary == {"iterations": 3} and repo.get_solve("nope") is None


def test_job_queue_contract(stores) -> None:  # type: ignore[no-untyped-def]
    _, queue = stores
    assert queue.claim_next() is None
    j1 = queue.enqueue("process", "a")
    j2 = queue.enqueue("solve", "s1")
    first = queue.claim_next()
    assert (first.job_id, first.kind, first.ref_id, first.status, first.state) == (
        j1.job_id,
        "process",
        "a",
        "running",
        {},
    )
    queue.save_state(j1.job_id, {"stage": "track", "frames_done": 40})
    # a restart puts the interrupted job back at the front of the queue, checkpoint included
    assert queue.requeue_running() == 1
    again = queue.claim_next()
    assert again.job_id == j1.job_id and again.state == {"stage": "track", "frames_done": 40}
    queue.finish(j1.job_id, "done")
    assert queue.claim_next().job_id == j2.job_id
    assert queue.is_cancelled(j2.job_id) is False
    queue.cancel("solve", "s1")
    assert queue.is_cancelled(j2.job_id) is True
    queue.finish(j2.job_id, "done")  # finishing a cancelled job keeps it cancelled
    assert queue.is_cancelled(j2.job_id) is True
    assert queue.claim_next() is None and queue.requeue_running() == 0


def test_sqlite_is_wal_and_survives_reopen(tmp_path) -> None:  # type: ignore[no-untyped-def]
    db = Database(tmp_path / "p.sqlite")
    assert db.execute("PRAGMA journal_mode")[0][0] == "wal"
    repo, queue = SqliteRepository(db), SqliteJobQueue(db)
    repo.add_video(Video("a", "equirect_360", {}, "stable_level", "slow"))
    job = queue.enqueue("process", "a")
    queue.claim_next()
    queue.save_state(job.job_id, {"stage": "init"})
    db.close()
    db2 = Database(tmp_path / "p.sqlite")
    assert SqliteRepository(db2).get_video("a").motion_type == "stable_level"
    assert SqliteJobQueue(db2).requeue_running() == 1
    assert SqliteJobQueue(db2).claim_next().state == {"stage": "init"}
