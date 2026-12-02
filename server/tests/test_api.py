"""HTTP API with FastAPI's test client and in-memory fakes."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator

import pytest
import yaml
from fastapi.testclient import TestClient

from pandora_server.api.deps import Container
from pandora_server.main import create_app
from pandora_server.tools.export_openapi import render
from tests.conftest import CONTRACTS, make_fake_container

V1 = "/api/v1"
VIDEO = {
    "file_id": "vid",
    "camera_model_type": "equirect_360",
    "camera_model_params": {},
    "motion_type": "stable_level",
    "velocity": "slow",
}


@pytest.fixture
def api() -> Iterator[tuple[TestClient, Container]]:
    container = make_fake_container()
    with TestClient(create_app(lambda: container)) as client:
        yield client, container


def sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def wait_ready(client: TestClient, file_id: str = "vid") -> dict:
    for _ in range(500):
        v = client.get(f"{V1}/videos/{file_id}").json()
        if v["status"] in ("ready", "failed"):
            return v
        time.sleep(0.01)
    raise AssertionError("video did not finish processing")


def upload(client: TestClient, file_id: str = "vid", **overrides: object) -> dict:
    r = client.post(f"{V1}/videos", json={**VIDEO, "file_id": file_id, **overrides})
    assert r.status_code == 201, r.text
    r = client.put(f"{V1}/videos/{file_id}/content", content=b"0123456789" * 1000, headers={"X-Filename": "walk.mp4"})
    assert r.status_code == 202, r.text
    return wait_ready(client, file_id)


# --- contract ---------------------------------------------------------------------------------------
def test_served_openapi_equals_the_contract_file(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    served = client.get(f"{V1}/openapi.json").json()
    contract = yaml.safe_load((CONTRACTS / "openapi.yaml").read_text())
    assert set(served["paths"]) == set(contract["paths"])
    for path, item in served["paths"].items():
        assert set(item) == set(contract["paths"][path]), path
    assert served == contract, "contracts/openapi.yaml is stale: run python -m pandora_server.tools.export_openapi"
    assert yaml.safe_load(render()) == contract


def test_openapi_covers_every_endpoint_of_the_contract_document(api) -> None:  # type: ignore[no-untyped-def]
    """Every row of the endpoint tables in contracts/README.md §2 exists with that method."""
    client, _ = api
    served = client.get(f"{V1}/openapi.json").json()["paths"]
    readme = (CONTRACTS / "README.md").read_text()
    rows = re.findall(r"^\| (GET|POST|PUT|DELETE) \| `([^`?]+)", readme, flags=re.M)
    assert len(rows) >= 27
    for method, path in rows:
        assert method.lower() in served[V1 + path], f"{method} {path}"
    for path in ("/capabilities", "/healthz"):
        assert "get" in served[V1 + path]
    # nothing is served that the contract does not mention
    assert {V1 + p for _, p in rows} | {f"{V1}/capabilities", f"{V1}/healthz"} == set(served)


# --- videos -----------------------------------------------------------------------------------------
def test_video_lifecycle(api) -> None:  # type: ignore[no-untyped-def]
    client, container = api
    r = client.post(f"{V1}/videos", json=VIDEO)
    assert r.status_code == 201
    created = r.json()
    assert created == {
        "file_id": "vid", "filename": None, "camera_model_type": "equirect_360", "camera_model_params": {},
        "motion_type": "stable_level", "velocity": "slow", "status": "created", "error": None, "width": None,
        "height": None, "fps": None, "frame_count": None, "frames_available": 0, "revision": 0, "solution_revision": None,
    }  # fmt: skip
    assert client.post(f"{V1}/videos", json=VIDEO).status_code == 409
    r = client.put(f"{V1}/videos/vid/content", content=b"abc" * 5000, headers={"X-Filename": "My Walk.MP4"})
    assert r.status_code == 202 and r.json()["status"] == "processing" and r.json()["filename"] == "My Walk.MP4"
    assert container.ctx.blobs.read_bytes("videos/vid/source.mp4") == b"abc" * 5000
    v = wait_ready(client)
    assert v["status"] == "ready" and v["frame_count"] == 12 and v["frames_available"] == 12 and v["width"] == 64
    assert [x["file_id"] for x in client.get(f"{V1}/videos").json()] == ["vid"]
    assert client.put(f"{V1}/videos/vid/content", content=b"again").status_code == 409

    frames = client.get(f"{V1}/videos/vid/frames").json()
    assert len(frames) == 12 and frames[5] == {"frame_id": "vid:5", "index": 5, "timestamp": 0.5, "trail_id": "vid:t0"}
    assert client.get(f"{V1}/videos/vid/trails").json() == [
        {"trail_id": "vid:t0", "start_index": 0, "end_index": 11, "frame_count": 12}
    ]
    thumb = client.get(f"{V1}/thumbnails/vid:3")
    assert thumb.content == b"thumb-3" and thumb.headers["content-type"] == "image/jpeg"
    assert thumb.headers["cache-control"] == "public, max-age=31536000, immutable"
    frame = client.get(f"{V1}/frames/vid:3")
    assert frame.content == b"frame-vid-3" and frame.headers["content-type"] == "image/jpeg"
    assert client.get(f"{V1}/frames/vid:12").status_code == 404
    assert client.get(f"{V1}/thumbnails/vid:99").status_code == 404
    assert client.get(f"{V1}/frames/garbage").status_code == 422

    sol = client.get(f"{V1}/videos/vid/solution").json()
    assert sol["solve_id"] is None and sol["stale"] is False and len(sol["frames"]) == 12
    assert sol["trails"] == [{"trail_id": "vid:t0", "S_world_trail": {"t": [0, 0, 0], "q": [1, 0, 0, 0], "s": 1.0}}]

    assert client.delete(f"{V1}/videos/vid").status_code == 204
    assert client.get(f"{V1}/videos/vid").status_code == 404
    assert client.delete(f"{V1}/videos/vid").status_code == 404


def test_errors_are_detail_strings(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    for r in (
        client.get(f"{V1}/videos/nope"),
        client.post(f"{V1}/videos", json={**VIDEO, "camera_model_type": "fisheye"}),
        client.post(f"{V1}/videos", json={**VIDEO, "file_id": "has space"}),
        client.post(f"{V1}/videos", json={**VIDEO, "camera_model_type": "pinhole"}),  # params missing
        client.post(f"{V1}/videos", json={"file_id": "x"}),
        client.put(f"{V1}/videos/nope/content", content=b"x"),
        client.get(f"{V1}/videos/nope/progress"),
        client.get(f"{V1}/videos/nope/thumbnails"),
        client.get(f"{V1}/no/such/route"),
        client.post(f"{V1}/scale-observations", json={}),
    ):
        assert 400 <= r.status_code < 500
        assert set(r.json()) == {"detail"} and isinstance(r.json()["detail"], str) and r.json()["detail"]
    client.post(f"{V1}/videos", json=VIDEO)
    assert client.put(f"{V1}/videos/vid/content", content=b"").status_code == 422  # empty upload
    assert client.get(f"{V1}/videos/vid").json()["status"] == "created"


def test_progress_sse(api) -> None:  # type: ignore[no-untyped-def]
    client, container = api
    client.post(f"{V1}/videos", json=VIDEO)
    # (the test client buffers streamed responses, so the worker is released by a timer while the
    # stream is open: the stream first reports the queued state periodically, then runs to `done`)
    container.runner.stop()
    client.put(f"{V1}/videos/vid/content", content=b"data")
    threading.Timer(0.3, container.runner.start).start()
    t0 = time.monotonic()
    r = client.get(f"{V1}/videos/vid/progress")
    assert time.monotonic() - t0 >= 0.25  # the stream stayed open until processing finished
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = sse(r.text)
    assert all(name == "progress" for name, _ in events)
    assert events[0][1] == {
        "stage": "queued",
        "fraction": 0.0,
        "eta_seconds": None,
        "message": "waiting for the worker",
    }
    # one immediately, then one per interval (0.05 s in tests) while waiting
    assert 4 <= len([d for _, d in events if d["stage"] == "queued"]) <= 9
    assert all(set(d) == {"stage", "fraction", "eta_seconds", "message"} and 0 <= d["fraction"] <= 1 for _, d in events)
    assert events[-1][1] == {"stage": "done", "fraction": 1.0, "eta_seconds": 0.0, "message": "ready"}
    assert [d["stage"] for _, d in events].count("done") == 1  # the stream ends after `done`
    # a finished video answers with a single terminal event
    again = sse(client.get(f"{V1}/videos/vid/progress").text)
    assert [d["stage"] for _, d in again] == ["done"]


def test_progress_sse_ends_after_failure() -> None:
    from pandora_server.adapters.memory import FakeFrameSource
    from pandora_server.domain.entities import VideoInfo

    container = make_fake_container(frames=FakeFrameSource(VideoInfo(100, 99, 10.0, 5)))
    with TestClient(create_app(lambda: container)) as client:
        client.post(f"{V1}/videos", json=VIDEO)
        client.put(f"{V1}/videos/vid/content", content=b"data")
        events = sse(client.get(f"{V1}/videos/vid/progress").text)
        assert events[-1][1]["stage"] == "failed" and "2:1" in events[-1][1]["message"]
        v = client.get(f"{V1}/videos/vid").json()
        assert v["status"] == "failed" and "2:1" in v["error"]
        assert sse(client.get(f"{V1}/videos/vid/thumbnails").text) == [("end", {})]


def test_thumbnail_sse_replays_then_streams_live_then_ends(api) -> None:  # type: ignore[no-untyped-def]
    client, container = api
    client.post(f"{V1}/videos", json=VIDEO)
    container.runner.stop()
    client.put(f"{V1}/videos/vid/content", content=b"data")
    threading.Timer(0.3, container.runner.start).start()
    t0 = time.monotonic()
    r = client.get(f"{V1}/videos/vid/thumbnails")  # opened before any frame exists
    assert time.monotonic() - t0 >= 0.25
    assert r.headers["content-type"].startswith("text/event-stream")
    events = sse(r.text)
    assert events[0] == ("thumbnail", {"frame_id": "vid:0", "index": 0, "url": "/api/v1/thumbnails/vid:0"})
    assert [d["index"] for name, d in events if name == "thumbnail"] == list(range(12))  # each exactly once, in order
    assert events[-1] == ("end", {})
    # after processing: full replay, then end
    events = sse(client.get(f"{V1}/videos/vid/thumbnails").text)
    assert [d["index"] for _, d in events[:-1]] == list(range(12)) and events[-1] == ("end", {})
    assert client.get(events[4][1]["url"]).content == b"thumb-4"


# --- annotations / observations ----------------------------------------------------------------------
def test_annotations_and_observations(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    upload(client)
    body = {
        "annotation_type": "point_feature",
        "annotation_params": {"frame_id": "vid:2", "pixels": [[10.5, 20.25]], "geometry": {"offset": [0, 0, 1.5]}},
    }
    r = client.post(f"{V1}/objects/door/annotations", json=body)
    assert r.status_code == 201, r.text
    ann = r.json()
    assert set(ann) == {
        "annotation_id",
        "object_id",
        "feature_id",
        "annotation_type",
        "frame_id",
        "file_id",
        "pixels",
        "sigma_px",
    }
    assert (
        ann["object_id"] == "door"
        and ann["file_id"] == "vid"
        and ann["pixels"] == [[10.5, 20.25]]
        and ann["sigma_px"] == 2.0
    )
    assert client.get(f"{V1}/videos/vid").json()["revision"] == 1

    r = client.post(
        f"{V1}/objects/door/annotations",
        json={"annotation_type": "cylinder_silhouette", "annotation_params": {
            "frame_id": "vid:3", "pixels": [[1, 2], [3, 4]], "sigma_px": 1.0, "feature_id": "trunk",
            "geometry": {"origin": [0, 0, 0], "axis": [0, 0, 1], "radius": 0.2}}},
    )  # fmt: skip
    assert r.status_code == 201 and r.json()["feature_id"] == "trunk"
    r = client.post(
        f"{V1}/objects/door/annotations",
        json={
            "annotation_type": "edge_line",
            "annotation_params": {"frame_id": "vid:3", "pixels": [[1, 2], [3, 4]], "free": True},
        },
    )
    assert r.status_code == 201

    objects = client.get(f"{V1}/objects").json()
    assert [o["object_id"] for o in objects] == ["door"]
    feats = {f["feature_id"]: f for f in objects[0]["features"]}
    assert feats[ann["feature_id"]] == {
        "feature_id": ann["feature_id"], "object_id": "door", "annotation_type": "point_feature",
        "geometry": {"offset": [0, 0, 1.5]}, "free": False,
    }  # fmt: skip
    assert feats["trunk"]["geometry"] == {"origin": [0, 0, 0], "axis": [0, 0, 1], "radius": 0.2}
    assert [f for f in feats.values() if f["free"]][0]["geometry"] is None

    assert len(client.get(f"{V1}/annotations").json()) == 3
    assert len(client.get(f"{V1}/annotations", params={"frame_id": "vid:3"}).json()) == 2
    assert len(client.get(f"{V1}/annotations", params={"file_id": "vid", "object_id": "door"}).json()) == 3
    assert client.get(f"{V1}/annotations", params={"file_id": "other"}).json() == []

    for bad in (
        {"annotation_type": "point_feature", "annotation_params": {"frame_id": "vid:2", "pixels": [[1, 2]]}},
        {
            "annotation_type": "point_feature",
            "annotation_params": {"frame_id": "vid:2", "pixels": [[1, 2], [3, 4]], "geometry": {"offset": [0, 0, 0]}},
        },
        {
            "annotation_type": "point_feature",
            "annotation_params": {"frame_id": "vid:2", "pixels": [[1]], "geometry": {"offset": [0, 0, 0]}},
        },
        {
            "annotation_type": "point_feature",
            "annotation_params": {"frame_id": "vid:2", "pixels": [[1, 2]], "geometry": {"offset": [0, 0]}},
        },
        {"annotation_type": "blob", "annotation_params": {"frame_id": "vid:2", "pixels": [[1, 2]]}},
    ):
        r = client.post(f"{V1}/objects/door/annotations", json=bad)
        assert r.status_code == 422 and isinstance(r.json()["detail"], str), r.text
    assert (
        client.post(
            f"{V1}/objects/door/annotations",
            json={**body, "annotation_params": {**body["annotation_params"], "frame_id": "vid:999"}},
        ).status_code
        == 404
    )

    r = client.post(
        f"{V1}/frames/vid:0/camera-observations",
        json={"position": {"value": [1, 2, 3], "accuracy": 0.05}, "yaw": {"value": 0.3, "accuracy": 0.02}},
    )
    assert r.status_code == 201
    obs = r.json()
    assert (
        obs["frame_id"] == "vid:0"
        and obs["file_id"] == "vid"
        and obs["tilt"] is None
        and obs["position"]["value"] == [1, 2, 3]
    )
    assert client.post(f"{V1}/frames/vid:0/camera-observations", json={}).status_code == 422
    assert (
        client.post(
            f"{V1}/frames/vid:0/camera-observations", json={"tilt": {"pitch": 0.1, "accuracy": 0.01}}
        ).status_code
        == 422
    )
    assert (
        client.post(f"{V1}/frames/nope:0/camera-observations", json={"yaw": {"value": 0, "accuracy": 1}}).status_code
        == 404
    )
    assert [o["observation_id"] for o in client.get(f"{V1}/camera-observations", params={"file_id": "vid"}).json()] == [
        obs["observation_id"]
    ]

    client.post(f"{V1}/objects/pole/annotations", json=body)
    r = client.post(
        f"{V1}/scale-observations",
        json={
            "object_a_id": "door",
            "object_a_offset": [0, 0, 0],
            "object_b_id": "pole",
            "object_b_offset": [0, 0, 1],
            "distance_a_b": 3.2,
        },
    )
    assert r.status_code == 201 and r.json()["accuracy"] == 0.01 and r.json()["distance_a_b"] == 3.2
    scale_id = r.json()["observation_id"]
    assert (
        client.post(
            f"{V1}/scale-observations",
            json={
                "object_a_id": "door",
                "object_a_offset": [0, 0, 0],
                "object_b_id": "ghost",
                "object_b_offset": [0, 0, 1],
                "distance_a_b": 1,
            },
        ).status_code
        == 404
    )
    assert len(client.get(f"{V1}/scale-observations").json()) == 1

    rev = client.get(f"{V1}/videos/vid").json()["revision"]
    assert client.delete(f"{V1}/annotations/{ann['annotation_id']}").status_code == 204
    assert client.delete(f"{V1}/annotations/{ann['annotation_id']}").status_code == 404
    assert client.delete(f"{V1}/camera-observations/{obs['observation_id']}").status_code == 204
    assert client.delete(f"{V1}/scale-observations/{scale_id}").status_code == 204
    assert client.delete(f"{V1}/objects/pole").status_code == 204
    assert client.delete(f"{V1}/objects/pole").status_code == 404
    assert client.get(f"{V1}/videos/vid").json()["revision"] == rev + 4  # every successful DELETE bumps the revision
    assert [o["object_id"] for o in client.get(f"{V1}/objects").json()] == ["door"]


# --- solving ----------------------------------------------------------------------------------------
def test_solve_with_events_and_export(api) -> None:  # type: ignore[no-untyped-def]
    client, container = api
    upload(client)
    client.post(
        f"{V1}/objects/door/annotations",
        json={
            "annotation_type": "point_feature",
            "annotation_params": {"frame_id": "vid:2", "pixels": [[10, 20]], "geometry": {"offset": [0, 0, 1]}},
        },
    )
    assert client.post(f"{V1}/solves", json={"file_ids": ["nope"]}).status_code == 404
    container.runner.stop()
    r = client.post(f"{V1}/solves", json={})
    assert r.status_code == 202
    solve = r.json()
    assert solve == {
        "solve_id": solve["solve_id"],
        "status": "queued",
        "stage": "queued",
        "fraction": 0.0,
        "file_ids": ["vid"],
        "error": None,
        "summary": None,
    }
    assert client.get(f"{V1}/solves/{solve['solve_id']}").json() == solve
    threading.Timer(0.2, container.runner.start).start()
    events = sse(client.get(f"{V1}/solves/{solve['solve_id']}/events").text)
    assert all(name == "solve" for name, _ in events)
    assert events[0][1] == solve  # current state first, then one event per change
    assert all(a != b for a, b in zip(events, events[1:], strict=False))
    assert (
        events[-1][1]["status"] == "done"
        and events[-1][1]["fraction"] == 1.0
        and events[-1][1]["summary"]["status"] == "converged"
    )
    assert (
        client.get(f"{V1}/solves/nope").status_code == 404 and client.get(f"{V1}/solves/nope/events").status_code == 404
    )

    v = client.get(f"{V1}/videos/vid").json()
    assert v["solution_revision"] == v["revision"] == 1
    sol = client.get(f"{V1}/videos/vid/solution").json()
    assert sol["solve_id"] == solve["solve_id"] and sol["revision"] == 1 and sol["stale"] is False
    assert sol["objects"] == [{"object_id": "door", "T_world_object": {"t": [0, 0, 0], "q": [1, 0, 0, 0]}}]
    assert sol["residuals"][0]["kind"] == "annotation" and sol["residuals"][0]["type"] == "point_feature"
    assert len(sol["frames"]) == 12 and set(sol["frames"][0]) == {"frame_id", "index", "trail_id", "T_world_frame"}

    r = client.get(f"{V1}/videos/vid/poses", params={"format": "json"})
    assert r.headers["content-disposition"] == 'attachment; filename="vid_poses.json"'
    assert len(r.json()["frames"]) == 12 and r.json()["solve_id"] == solve["solve_id"]
    r = client.get(f"{V1}/videos/vid/poses", params={"format": "blender"})
    assert r.headers["content-disposition"].endswith('.py"') and "import bpy" in r.text
    compile(r.text, "export.py", "exec")
    assert client.get(f"{V1}/videos/vid/poses", params={"format": "fbx"}).status_code == 422

    # POST /solves without a body solves all ready videos
    r = client.post(f"{V1}/solves")
    assert r.status_code == 202 and r.json()["file_ids"] == ["vid"]


# --- misc -------------------------------------------------------------------------------------------
def test_capabilities_and_health(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    caps = client.get(f"{V1}/capabilities").json()
    assert set(caps) == {
        "version",
        "camera_models",
        "motion_types",
        "velocities",
        "annotation_types",
        "observation_types",
        "engine",
    }
    assert caps["engine"]["version"] == "fake-0"
    for path in (f"{V1}/healthz", "/healthz"):
        health = client.get(path).json()
        assert health.pop("data_total_bytes") >= health.pop("data_free_bytes") > 0
        assert health == {
            "status": "ok",
            "version": caps["version"],
            "engine_version": "fake-0",
            "git_sha": None,
            "engine_git_sha": None,
            "ui_git_sha": None,
        }


def test_bearer_token_auth() -> None:
    container = make_fake_container()
    container.api_token = "s3cret"
    with TestClient(create_app(lambda: container)) as client:
        assert client.get(f"{V1}/healthz").status_code == 200  # no auth needed
        assert client.get("/healthz").status_code == 200
        r = client.get(f"{V1}/videos")
        assert r.status_code == 401 and r.json() == {"detail": "missing or invalid API token"}
        assert client.get(f"{V1}/videos", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get(f"{V1}/videos", params={"access_token": "wrong"}).status_code == 401
        assert client.get(f"{V1}/videos", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        assert client.get(f"{V1}/videos", params={"access_token": "s3cret"}).status_code == 200  # <img>, EventSource
        assert client.get(f"{V1}/capabilities").status_code == 401
        auth = {"Authorization": "Bearer s3cret"}
        assert client.post(f"{V1}/videos", json=VIDEO, headers=auth).status_code == 201
        assert client.put(f"{V1}/videos/vid/content", content=b"x").status_code == 401
        assert client.put(f"{V1}/videos/vid/content", content=b"x", headers=auth).status_code == 202
        assert client.get(f"{V1}/videos/vid/progress").status_code == 401
        r = client.get(f"{V1}/videos/vid/progress", params={"access_token": "s3cret"})
        assert r.status_code == 200 and r.text.startswith("event: progress")


def test_static_ui_with_spa_fallback(tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>pandora ui</html>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    container = make_fake_container()
    container.api_token = "s3cret"
    with TestClient(create_app(lambda: container, ui_dir=tmp_path)) as client:
        assert client.get("/").text == "<html>pandora ui</html>"  # no auth for the static UI
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert client.get("/some/client/route").text == "<html>pandora ui</html>"  # SPA fallback
        assert client.get("/../etc/passwd").status_code in (200, 404)
        assert "pandora ui" not in client.get(f"{V1}/nope", headers={"Authorization": "Bearer s3cret"}).text
        assert client.get(f"{V1}/nope").status_code == 404 and client.get(f"{V1}/videos").status_code == 401
        assert client.get(f"{V1}/healthz").json()["status"] == "ok"
