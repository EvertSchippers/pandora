"""End to end over HTTP with the real adapters (SQLite, volume, ffmpeg, OpenCV tracker) and the
FakeSolver standing in for the engine binary; plus a kill-and-restart test of a real server process."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from pandora_server.domain import tracks as trk
from pandora_server.domain.geometry import Pose, rotation_angle
from pandora_server.main import Settings, build_container, create_app
from tests import synth

V1 = "/api/v1"


def wait_ready(client, file_id: str, timeout: float = 120.0) -> dict:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = client.get(f"{V1}/videos/{file_id}").json()
        if v["status"] in ("ready", "failed"):
            return v
        time.sleep(0.05)
    raise AssertionError("processing did not finish")


def sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((fields["event"], json.loads(fields["data"])))
    return out


def test_upload_track_annotate_solve_export(tmp_path: Path, clips) -> None:  # type: ignore[no-untyped-def]
    settings = Settings(data_dir=tmp_path / "data", engine_bin="fake", frame_cache_bytes=2_000_000)
    with TestClient(create_app(lambda: build_container(settings))) as client:
        specs = {
            "pano": {
                "camera_model_type": "equirect_360",
                "camera_model_params": {},
                "motion_type": "stable_level",
                "velocity": "slow",
            },
            "flat": {
                "camera_model_type": "pinhole",
                "camera_model_params": {"cx": 240, "cy": 180, "f": 288},
                "motion_type": "handheld",
                "velocity": "slow",
            },
        }
        for fid, spec in specs.items():
            assert client.post(f"{V1}/videos", json={"file_id": fid, **spec}).status_code == 201
            with open(clips[fid]["path"], "rb") as f:
                r = client.put(
                    f"{V1}/videos/{fid}/content",
                    content=iter(lambda: f.read(65536), b""),
                    headers={"X-Filename": f"{fid}.mp4"},
                )
            assert r.status_code == 202, r.text
        # the uploaded file is on the volume, byte for byte
        assert (settings.data_dir / "videos/pano/source.mp4").read_bytes() == clips["pano"]["path"].read_bytes()

        progress = sse(client.get(f"{V1}/videos/pano/progress").text)
        assert progress[-1][1]["stage"] == "done"
        thumbs = sse(client.get(f"{V1}/videos/flat/thumbnails").text)
        assert thumbs[-1] == ("end", {}) and [d["index"] for _, d in thumbs[:-1]] == list(range(30))

        for fid in specs:
            clip = clips[fid]
            v = wait_ready(client, fid)
            assert v["status"] == "ready", v
            w, h = clip["size"]
            assert (v["width"], v["height"], v["fps"], v["frame_count"], v["frames_available"]) == (
                w,
                h,
                clip["fps"],
                clip["n"],
                clip["n"],
            )

            # one unbroken trail over the whole clip
            trails = client.get(f"{V1}/videos/{fid}/trails").json()
            assert trails == [
                {"trail_id": f"{fid}:t0", "start_index": 0, "end_index": clip["n"] - 1, "frame_count": clip["n"]}
            ]
            frames = client.get(f"{V1}/videos/{fid}/frames").json()
            assert len(frames) == clip["n"] and frames[7]["timestamp"] == pytest.approx(7 / clip["fps"])

            thumb = client.get(f"{V1}/thumbnails/{fid}:5")
            assert thumb.headers["cache-control"] == "public, max-age=31536000, immutable"
            assert cv2.imdecode(np.frombuffer(thumb.content, np.uint8), cv2.IMREAD_COLOR).shape[1] == 320
            full = cv2.imdecode(
                np.frombuffer(client.get(f"{V1}/frames/{fid}:9").content, np.uint8), cv2.IMREAD_GRAYSCALE
            )
            assert full.shape == (h, w)
            diffs = [np.mean(np.abs(full.astype(float) - img)) for img in clip["images"]]
            assert int(np.argmin(diffs)) == 9

            # tracks.bin follows the engine contract and holds real, unit-length bearings
            data = (settings.data_dir / f"videos/{fid}/tracks.bin").read_bytes()
            records = trk.decode(data)
            assert len(data) == 16 + 20 * len(records) and len(records) > 100 * clip["n"]
            keys = list(zip(records["frame_index"].tolist(), records["track_id"].tolist(), strict=True))
            assert keys == sorted(keys) and len(set(keys)) == len(keys)
            b = np.stack([records["bx"], records["by"], records["bz"]], axis=1)
            np.testing.assert_allclose(np.linalg.norm(b, axis=1), 1.0, atol=1e-5)
            assert set(records["frame_index"].tolist()) == set(range(clip["n"]))
            _, counts = np.unique(records["track_id"], return_counts=True)
            assert counts.min() >= 2 and np.median(counts) > 8

            # the trail-local initial poses follow the true camera motion (FakeSolver chains the measured
            # frame-to-frame poses, so this checks the tracker's relative poses and their convention)
            sol = client.get(f"{V1}/videos/{fid}/solution").json()
            assert sol["solve_id"] is None and len(sol["frames"]) == clip["n"]
            centre = clip["poses"][clip["n"] // 2]
            est = {f["index"]: Pose.from_json(f["T_world_frame"]) for f in sol["frames"]}
            for i in (0, clip["n"] - 1):
                truth = centre.inverse().compose(clip["poses"][i])
                assert np.degrees(rotation_angle(est[i].r @ truth.r.T)) < 1.5
                cos = float(est[i].t @ truth.t / (np.linalg.norm(est[i].t) * np.linalg.norm(truth.t)))
                assert cos > 0.9, (fid, i, cos)

        # annotate one object in both videos, add observations, solve everything
        ann = client.post(
            f"{V1}/objects/corner/annotations",
            json={
                "annotation_type": "point_feature",
                "annotation_params": {"frame_id": "pano:3", "pixels": [[320, 160]], "geometry": {"offset": [0, 0, 0]}},
            },
        ).json()
        r = client.post(
            f"{V1}/objects/corner/annotations",
            json={
                "annotation_type": "point_feature",
                "annotation_params": {"frame_id": "flat:4", "pixels": [[200, 150]], "feature_id": ann["feature_id"]},
            },
        )
        assert r.status_code == 201
        assert (
            client.post(
                f"{V1}/frames/pano:0/camera-observations", json={"position": {"value": [0, 0, 1.6], "accuracy": 0.05}}
            ).status_code
            == 201
        )
        solve = client.post(f"{V1}/solves", json={}).json()
        events = sse(client.get(f"{V1}/solves/{solve['solve_id']}/events").text)
        assert events[-1][1]["status"] == "done", events[-1]

        solve_dir = settings.data_dir / "solves" / solve["solve_id"]
        problem = json.loads((solve_dir / "problem.json").read_text())
        assert (solve_dir / "solution.json").is_file()
        indices = [f["index"] for t in problem["trails"] for f in t["frames"]]
        assert indices == list(range(40 + 30))  # unique across videos (the second video is offset)
        types = {f["type"] for f in problem["factors"]}
        assert {"point_feature", "camera_position", "level_prior", "motion_smoothness_prior"} <= types
        assert len(problem["trails"][0]["relative_poses"]) == 39

        for fid in specs:
            sol = client.get(f"{V1}/videos/{fid}/solution").json()
            assert (
                sol["solve_id"] == solve["solve_id"] and sol["stale"] is False and len(sol["frames"]) == clips[fid]["n"]
            )
            assert any(r["ref_id"] == ann["annotation_id"] for r in sol["residuals"]) == (fid == "pano")
        exported = client.get(f"{V1}/videos/pano/poses?format=json").json()
        assert len(exported["frames"]) == 40 and exported["frames"][39]["timestamp"] == pytest.approx(39 / 12)
        script = client.get(f"{V1}/videos/pano/poses?format=blender").text
        compile(script, "pano.py", "exec")
        assert script.count('"frame":') == 40

        client.delete(f"{V1}/annotations/{ann['annotation_id']}")
        assert client.get(f"{V1}/videos/pano/solution").json()["stale"] is True

        assert client.delete(f"{V1}/videos/flat").status_code == 204
        assert not (settings.data_dir / "videos/flat").exists()

    # the SQLite file is in WAL mode and a new process sees the same state
    with TestClient(create_app(lambda: build_container(settings))) as client:
        assert [v["file_id"] for v in client.get(f"{V1}/videos").json()] == ["pano"]
        assert client.get(f"{V1}/videos/pano").json()["status"] == "ready"
        assert client.get(f"{V1}/videos/pano/solution").json()["solve_id"] == solve["solve_id"]
        assert client.get(f"{V1}/solves/{solve['solve_id']}").json()["status"] == "done"


def test_non_2_to_1_upload_is_rejected_for_360(tmp_path: Path, clips) -> None:  # type: ignore[no-untyped-def]
    settings = Settings(data_dir=tmp_path / "data", engine_bin="fake")
    with TestClient(create_app(lambda: build_container(settings))) as client:
        client.post(
            f"{V1}/videos",
            json={
                "file_id": "x",
                "camera_model_type": "equirect_360",
                "camera_model_params": {},
                "motion_type": "handheld",
                "velocity": "slow",
            },
        )
        client.put(f"{V1}/videos/x/content", content=clips["flat"]["path"].read_bytes())
        v = wait_ready(client, "x")
        assert v["status"] == "failed" and "2:1" in v["error"] and "480x360" in v["error"]
        client.post(
            f"{V1}/videos",
            json={
                "file_id": "y",
                "camera_model_type": "equirect_360",
                "camera_model_params": {},
                "motion_type": "handheld",
                "velocity": "slow",
            },
        )
        client.put(f"{V1}/videos/y/content", content=b"definitely not a video file")
        v = wait_ready(client, "y")
        assert v["status"] == "failed" and "not a readable video" in v["error"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_server(data_dir: Path, port: int, log: Path) -> subprocess.Popen:  # type: ignore[type-arg]
    env = {
        **os.environ,
        "PANDORA_DATA_DIR": str(data_dir),
        "PANDORA_ENGINE_BIN": "fake",
        "PANDORA_CHECKPOINT_FRAMES": "8",
        "PANDORA_HOST": "127.0.0.1",
        "PANDORA_PORT": str(port),
    }
    env.pop("PANDORA_API_TOKEN", None)
    env.pop("PANDORA_UI_DIR", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "pandora_server"], env=env, stdout=open(log, "ab"), stderr=subprocess.STDOUT
    )  # noqa: SIM115
    for _ in range(200):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.05)
    proc.kill()
    raise AssertionError("server did not start: " + log.read_text()[-2000:])


def test_killing_the_server_mid_tracking_and_restarting_resumes_the_job(tmp_path: Path) -> None:
    # a clip long enough to be killed in the middle: 36 rendered frames played forth and back
    w, h = 960, 480
    poses = synth.trajectory(36, step=0.04)
    images = list(synth.frames("equirect_360", w, h, poses))
    sequence = (images + images[::-1]) * 2
    clip = tmp_path / "long.mp4"
    n = synth.write_clip(clip, iter(sequence), w, h, fps=12)
    assert n == 144

    port = _free_port()
    base = f"http://127.0.0.1:{port}{V1}"
    log = tmp_path / "server.log"
    proc = _start_server(tmp_path / "data", port, log)
    try:
        httpx.post(
            f"{base}/videos",
            json={
                "file_id": "long",
                "camera_model_type": "equirect_360",
                "camera_model_params": {},
                "motion_type": "stable_level",
                "velocity": "slow",
            },
        ).raise_for_status()
        httpx.put(f"{base}/videos/long/content", content=clip.read_bytes(), timeout=30).raise_for_status()
        deadline = time.monotonic() + 60
        while True:
            v = httpx.get(f"{base}/videos/long").json()
            assert v["status"] == "processing", f"too late to interrupt: {v}"
            if v["frames_available"] >= 40:
                break
            assert time.monotonic() < deadline
            time.sleep(0.01)
    finally:
        proc.send_signal(signal.SIGKILL)  # no chance to clean up
        proc.wait()
    killed_at = v["frames_available"]
    assert 40 <= killed_at < n

    proc = _start_server(tmp_path / "data", port, log)
    try:
        v = wait_ready(httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10), "long")
        assert v["status"] == "ready" and v["frames_available"] == n and v["frame_count"] == n
        trails = httpx.get(f"{base}/videos/long/trails").json()
        thumbs = httpx.get(f"{base}/videos/long/thumbnails").text
        frame0 = httpx.get(f"{base}/thumbnails/long:0")
        last = httpx.get(f"{base}/thumbnails/long:{n - 1}")
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=20)
    text = log.read_text()
    assert "resuming 1 interrupted job(s)" in text
    resumed = [line for line in text.splitlines() if "resuming tracking at frame" in line]
    assert len(resumed) == 1, text[-3000:]
    resumed_at = int(resumed[0].split("resuming tracking at frame ")[1].split()[0])
    assert 8 <= resumed_at <= killed_at and resumed_at % 8 == 0  # continued from a checkpoint, not from frame 0
    assert frame0.status_code == 200 and last.status_code == 200
    assert thumbs.count("event: thumbnail") == n and thumbs.rstrip().endswith("data: {}")
    # the restart did not break the trail: one trail over all frames, and every frame has tracks
    assert trails == [{"trail_id": "long:t0", "start_index": 0, "end_index": n - 1, "frame_count": n}]
    records = trk.decode((tmp_path / "data/videos/long/tracks.bin").read_bytes())
    keys = list(zip(records["frame_index"].tolist(), records["track_id"].tolist(), strict=True))
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert np.bincount(records["frame_index"], minlength=n).min() > 100
