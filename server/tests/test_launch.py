"""Integration behaviour added for the launch: warm start, keyframe stride, chunked upload, version
stamps, disk-space handling."""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pandora_server.domain.problem_builder import apply_warm_start, choose_keyframe_stride
from pandora_server.main import Settings, create_app, read_ui_git_sha
from tests.conftest import add_ready_video, make_fake_container
from tests.test_api import V1, VIDEO, wait_ready

POSE = {"t": [1.0, 2.0, 3.0], "q": [1.0, 0.0, 0.0, 0.0]}


def _problem() -> dict:
    return {
        "trails": [
            {
                "id": "t0",
                "frames": [
                    {"id": "v:0", "index": 0, "T_trail_frame": {"t": [0, 0, 0], "q": [1, 0, 0, 0]}},
                    {"id": "v:1", "index": 1},
                ],
            },
            {"id": "t1", "frames": [{"id": "v:2", "index": 2}]},
        ],
        "objects": [{"id": "o1", "fixed": False}, {"id": "o2", "fixed": False}],
    }


def test_warm_start_takes_whole_trails_only() -> None:
    previous = {
        "trails": [
            {"id": "t0", "S_world_trail": {**POSE, "s": 2.0}},
            {"id": "t1", "S_world_trail": {**POSE, "s": 3.0}},
        ],
        "frames": [{"id": "v:0", "T_trail_frame": POSE}, {"id": "v:1", "T_trail_frame": POSE}],  # v:2 missing
        "objects": [{"id": "o1", "T_world_object": POSE}],
    }
    problem = _problem()
    assert apply_warm_start(problem, previous) == 1
    t0, t1 = problem["trails"]
    assert t0["S_world_trail"]["s"] == 2.0 and all(f["T_trail_frame"] == POSE for f in t0["frames"])
    assert "S_world_trail" not in t1 and "T_trail_frame" not in t1["frames"][0]  # incomplete: left alone
    assert problem["objects"] == [{"id": "o1", "fixed": False, "T_world_object": POSE}, {"id": "o2", "fixed": False}]


def test_warm_start_without_a_matching_trail_changes_nothing() -> None:
    problem = _problem()
    before = json.dumps(problem)
    assert (
        apply_warm_start(problem, {"trails": [], "frames": [], "objects": [{"id": "o1", "T_world_object": POSE}]}) == 0
    )
    assert json.dumps(problem) == before


def test_keyframe_stride_rule() -> None:
    assert choose_keyframe_stride([]) == 0
    assert choose_keyframe_stride([30] * 5000) == 0  # 4.5e6: cheap enough with every frame
    # the measured case: 476 tracks of ~420 frames → sum of squares 8.4e7 → stride 4
    assert choose_keyframe_stride([420] * 476) == 4
    # a long video with ordinary tracks: bounded by the budget, not by the track length
    assert choose_keyframe_stride([100] * 36_000) == 7
    # short tracks are never thinned out below ~8 keyframes per track
    assert choose_keyframe_stride([30] * 100_000) == 3
    assert choose_keyframe_stride([12] * 1_000_000) == 0
    assert choose_keyframe_stride([5000] * 5000) == 16  # capped
    assert choose_keyframe_stride([420] * 476, budget=1e9) == 0


def test_solve_problem_gets_stride_and_second_solve_is_warm_started() -> None:
    c = make_fake_container()
    add_ready_video(c)
    solves = c.solves
    built, _, _ = solves.build(["vid"])
    assert built.problem["options"]["keyframe_stride"] == 0  # a tiny video
    assert all("S_world_trail" not in t for t in built.problem["trails"])

    c.ctx.settings.keyframe_stride = 7  # PANDORA_KEYFRAME_STRIDE forces a value
    assert solves.build(["vid"])[0].problem["options"]["keyframe_stride"] == 7
    c.ctx.settings.keyframe_stride = None

    solve = solves.start(None)
    c.runner.run_pending()
    assert solves.get(solve.solve_id).status == "done"
    previous = json.loads(c.ctx.blobs.read_bytes(f"solves/{solve.solve_id}/solution.json"))
    built, _, _ = solves.build(["vid"])
    sims = {t["id"]: t["S_world_trail"] for t in previous["trails"]}
    poses = {f["id"]: f["T_trail_frame"] for f in previous["frames"]}
    for trail in built.problem["trails"]:
        assert trail["S_world_trail"] == sims[trail["id"]]
        assert all(f["T_trail_frame"] == poses[f["id"]] for f in trail["frames"])

    c.ctx.settings.warm_start = False
    assert all("S_world_trail" not in t for t in solves.build(["vid"])[0].problem["trails"])


def test_init_problem_of_a_trail_gets_the_stride() -> None:
    c = make_fake_container()
    c.ctx.settings.keyframe_stride = 5
    add_ready_video(c)
    problems = [k for k in c.ctx.blobs.blobs if k.endswith("problem.json") and "/init/" in k]  # type: ignore[attr-defined]
    assert problems
    assert all(json.loads(c.ctx.blobs.read_bytes(k))["options"]["keyframe_stride"] == 5 for k in problems)


def test_old_solve_directories_are_pruned() -> None:
    c = make_fake_container()
    c.ctx.settings.keep_solves = 2
    add_ready_video(c, "a")
    add_ready_video(c, "b")
    first = c.solves.start(["a"])  # stays referenced by video a
    c.runner.run_pending()
    ids = []
    for _ in range(4):
        ids.append(c.solves.start(["b"]).solve_id)
        c.runner.run_pending()
    kept = [i for i in [first.solve_id, *ids] if c.ctx.blobs.exists(f"solves/{i}/solution.json")]
    assert kept == [first.solve_id, ids[-2], ids[-1]]
    assert c.solves.get(ids[0]).status == "done"  # the record survives


def test_videos_solved_separately_are_not_warm_started_together() -> None:
    c = make_fake_container()
    add_ready_video(c, "a")
    add_ready_video(c, "b")
    for fid in ("a", "b"):
        c.solves.start([fid])
        c.runner.run_pending()
    assert all("S_world_trail" not in t for t in c.solves.build(["a", "b"])[0].problem["trails"])
    c.solves.start(["a", "b"])
    c.runner.run_pending()
    assert all("S_world_trail" in t for t in c.solves.build(["a", "b"])[0].problem["trails"])


def test_settings_from_env() -> None:
    s = Settings.from_env({})
    assert s.keyframe_stride is None and s.warm_start and s.git_sha is None
    s = Settings.from_env(
        {
            "PANDORA_KEYFRAME_STRIDE": "0",
            "PANDORA_WARM_START": "off",
            "PANDORA_GIT_SHA": "abc123",
            "PANDORA_KEYFRAME_BUDGET": "2e6",
            "PANDORA_KEEP_SOLVES": "3",
        }
    )
    assert (
        s.keyframe_stride == 0
        and not s.warm_start
        and s.git_sha == "abc123"
        and s.keyframe_budget == 2e6
        and s.keep_solves == 3
    )
    assert Settings.from_env({"PANDORA_KEYFRAME_STRIDE": "auto"}).keyframe_stride is None


def test_health_reports_version_stamps_and_disk(tmp_path: Path) -> None:
    (tmp_path / "version.json").write_text(json.dumps({"git_sha": "ui456"}))
    assert read_ui_git_sha(tmp_path) == "ui456"
    assert read_ui_git_sha(tmp_path / "missing") is None and read_ui_git_sha(None) is None
    c = make_fake_container()
    c.ctx.settings.git_sha, c.ctx.settings.ui_git_sha = "srv123", "ui456"
    with TestClient(create_app(lambda: c)) as client:
        h = client.get("/healthz").json()
    assert h["git_sha"] == "srv123" and h["ui_git_sha"] == "ui456"
    assert "engine_git_sha" in h and h["data_free_bytes"] > 0 and h["data_total_bytes"] >= h["data_free_bytes"]


def test_backup_tool_copies_a_live_database(tmp_path: Path) -> None:
    from pandora_server.adapters.sqlite import Database, SqliteRepository
    from pandora_server.domain.entities import Video
    from pandora_server.tools.backup import backup

    db = Database(tmp_path / "pandora.sqlite")
    repo = SqliteRepository(db)
    repo.add_video(Video("vid", "equirect_360", {}, "stable_level", "slow"))
    size = backup(tmp_path / "pandora.sqlite", tmp_path / "out" / "copy.sqlite")  # the source is still open
    assert size > 0
    copy = SqliteRepository(Database(tmp_path / "out" / "copy.sqlite"))
    assert [v.file_id for v in copy.list_videos()] == ["vid"]
    db.close()


def test_chunked_upload_resumes_and_completes() -> None:
    c = make_fake_container()
    data = bytes(range(256)) * 40
    with TestClient(create_app(lambda: c)) as client:
        assert client.post(f"{V1}/videos", json=VIDEO).status_code == 201
        url = f"{V1}/videos/vid/content/chunks"
        assert client.get(url).json() == {"received": 0, "video": None}
        r = client.put(url, params={"offset": 0}, content=data[:4000])
        assert r.status_code == 200 and r.json()["received"] == 4000
        # a chunk at the wrong place is refused and changes nothing
        r = client.put(url, params={"offset": 5000}, content=data[5000:6000])
        assert r.status_code == 409 and "4000" in r.json()["detail"]
        assert client.get(url).json()["received"] == 4000
        r = client.put(
            url, params={"offset": 4000, "last": "true"}, content=data[4000:], headers={"X-Filename": "walk.MP4"}
        )
        assert r.status_code == 200, r.text
        video = r.json()["video"]
        assert video["status"] == "processing" and video["filename"] == "walk.MP4"
        assert c.ctx.blobs.read_bytes("videos/vid/source.mp4") == data
        assert not c.ctx.blobs.exists("videos/vid/upload.part")
        assert wait_ready(client)["status"] == "ready"
        # no more content once processing started
        assert client.put(url, params={"offset": 0}, content=b"x").status_code == 409
        assert client.get(url).status_code == 409


def test_chunked_upload_restarts_at_offset_zero() -> None:
    c = make_fake_container()
    with TestClient(create_app(lambda: c)) as client:
        client.post(f"{V1}/videos", json=VIDEO)
        url = f"{V1}/videos/vid/content/chunks"
        client.put(url, params={"offset": 0}, content=b"abandoned")
        r = client.put(url, params={"offset": 0, "last": "true"}, content=b"fresh")
        assert r.status_code == 200
        assert c.ctx.blobs.read_bytes("videos/vid/source") == b"fresh"


def test_filename_header_is_percent_decoded() -> None:
    c = make_fake_container()
    with TestClient(create_app(lambda: c)) as client:
        client.post(f"{V1}/videos", json=VIDEO)
        r = client.put(
            f"{V1}/videos/vid/content", content=b"x" * 100, headers={"X-Filename": "S%C3%A4ntis%20%E5%B1%B1%2F360.mov"}
        )
        assert r.status_code == 202
        assert r.json()["filename"] == "360.mov"  # path separators never survive
        client.post(f"{V1}/videos", json={**VIDEO, "file_id": "v2"})
        r = client.put(f"{V1}/videos/v2/content", content=b"x" * 100, headers={"X-Filename": "Z%C3%BCrich%20walk.mp4"})
        assert r.json()["filename"] == "Zürich walk.mp4"


def test_upload_that_cannot_fit_is_refused_with_507(monkeypatch: pytest.MonkeyPatch) -> None:
    c = make_fake_container()
    monkeypatch.setattr(c.ctx.blobs, "disk_usage", lambda: (10_000_000, 1_000), raising=False)
    with TestClient(create_app(lambda: c)) as client:
        client.post(f"{V1}/videos", json=VIDEO)
        r = client.put(f"{V1}/videos/vid/content", content=b"x" * 5000)
        assert r.status_code == 507 and "not enough space" in r.json()["detail"]
        r = client.put(f"{V1}/videos/vid/content/chunks", params={"offset": 0}, content=b"x" * 5000)
        assert r.status_code == 507
        assert client.get(f"{V1}/videos/vid").json()["status"] == "created"


def test_disk_full_while_writing_is_a_507(monkeypatch: pytest.MonkeyPatch) -> None:
    c = make_fake_container()

    def full(_key: str) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(c.ctx.blobs, "open_write", full, raising=False)
    with TestClient(create_app(lambda: c), raise_server_exceptions=False) as client:
        client.post(f"{V1}/videos", json=VIDEO)
        r = client.put(f"{V1}/videos/vid/content", content=b"x" * 5000)
        assert r.status_code == 507 and r.json() == {"detail": "the data volume is full"}
