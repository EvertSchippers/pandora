"""End to end against the real stack: upload → track → annotate → solve → export, with the exported
poses compared to the ground truth of a rendered clip. See conftest.py for how the stack is chosen.

Stated tolerances (60-frame clips, 640 px wide, path length 3 m in an 8 × 6 × 5 m room):

  gauge fixed by camera observations → poses compared directly in the world frame:
      camera centre: rms < 2 cm, max < 4 cm;  orientation: max < 1.0°
  gauge free (annotations only) → compared after the best similarity alignment:
      camera centre: rms < 2 cm;  scale within 3 % (features of known size fix it)
  annotated objects: position < 5 cm of the truth

Measured on the development machine (2026-12): 0.2–0.3 cm rms, 0.3 cm max, 0.05° (360°) and 0.5°
(pinhole, whose world orientation rests on four position observations of 1 cm accuracy only).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import numpy as np
import pytest
import render
from conftest import FRAME_CACHE_BYTES, ROOT, Stack

from pandora_server.domain.geometry import Pose, rotation_angle

POS_RMS_M, POS_MAX_M, ROT_MAX_RAD = 0.02, 0.04, np.radians(1.0)
OBJECT_POS_M = 0.05


# --- helpers ----------------------------------------------------------------------------------------
def unique(prefix: str) -> str:
    return f"{prefix}-{int(time.time() * 1000) % 10_000_000:07d}"


def create_video(c: httpx.Client, file_id: str, truth: dict[str, Any]) -> None:
    r = c.post("/videos", json={
        "file_id": file_id,
        "camera_model_type": truth["camera_model_type"],
        "camera_model_params": truth["camera_model_params"],
        "motion_type": truth["motion_type"],
        "velocity": truth["velocity"],
    })  # fmt: skip
    assert r.status_code == 201, r.text


def upload_single(c: httpx.Client, file_id: str, path: Path, name: str) -> dict[str, Any]:
    with open(path, "rb") as f:
        r = c.put(
            f"/videos/{file_id}/content", content=iter(lambda: f.read(1 << 16), b""), headers={"X-Filename": name}
        )
    assert r.status_code == 202, r.text
    return dict(r.json())


def upload_chunked(c: httpx.Client, file_id: str, path: Path, name: str, chunk: int = 200_000) -> dict[str, Any]:
    data = path.read_bytes()
    url = f"/videos/{file_id}/content/chunks"
    offset = 0
    while True:
        end = min(len(data), offset + chunk)
        last = end == len(data)
        r = c.put(
            url,
            params={"offset": offset, **({"last": "true"} if last else {})},
            content=data[offset:end],
            headers={"X-Filename": name},
        )
        assert r.status_code == 200, r.text
        if last:
            return dict(r.json()["video"])
        assert r.json()["received"] == end
        assert c.get(url).json()["received"] == end
        offset = end


def wait_ready(c: httpx.Client, file_id: str, timeout: float = 600.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    video: dict[str, Any] = {}
    while time.time() < deadline:
        video = c.get(f"/videos/{file_id}").json()
        if video["status"] in ("ready", "failed"):
            return video
        time.sleep(0.25)
    raise AssertionError(f"processing did not finish: {video}")


def solve(c: httpx.Client, file_ids: list[str], timeout: float = 600.0) -> dict[str, Any]:
    r = c.post("/solves", json={"file_ids": file_ids})
    assert r.status_code == 202, r.text
    solve_id = r.json()["solve_id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = c.get(f"/solves/{solve_id}").json()
        if s["status"] in ("done", "failed"):
            assert s["status"] == "done", s
            return dict(s)
        time.sleep(0.2)
    raise AssertionError("solve did not finish")


def exported_poses(c: httpx.Client, file_id: str) -> tuple[dict[str, Any], dict[int, Pose]]:
    r = c.get(f"/videos/{file_id}/poses", params={"format": "json"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    doc = r.json()
    assert doc["format"] == "pandora-poses" and doc["version"] == 1
    return doc, {f["index"]: Pose.from_json(f["T_world_frame"]) for f in doc["frames"]}


def similarity(src: np.ndarray, dst: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """Umeyama: s, R, t minimising |s·R·src + t − dst|."""
    mu_s, mu_d = src.mean(0), dst.mean(0)
    a, b = src - mu_s, dst - mu_d
    u, d, vt = np.linalg.svd(b.T @ a / len(src))
    sign = np.diag([1.0, 1.0, np.sign(np.linalg.det(u @ vt))])
    r = u @ sign @ vt
    s = float(np.trace(np.diag(d) @ sign) / (a**2).sum() * len(src))
    return s, r, mu_d - s * r @ mu_s


def pose_errors(got: dict[int, Pose], truth: list[Pose]) -> tuple[float, float, float]:
    """(rms position error, max position error, max rotation error) in the world frame."""
    dp = np.array([np.linalg.norm(got[i].t - truth[i].t) for i in sorted(got)])
    dr = np.array([rotation_angle(got[i].r.T @ truth[i].r) for i in sorted(got)])
    return float(np.sqrt((dp**2).mean())), float(dp.max()), float(dr.max())


def annotate_from_truth(c: httpx.Client, file_id: str, clip: render.Clip, frames: list[int]) -> int:
    """Point annotations of the truth's objects in the given frames (pixels from the true poses)."""
    count = 0
    for obj in clip.truth["objects"]:
        t_world_object = Pose.from_json(obj["T_world_object"])
        for point in obj["points"]:
            world = t_world_object.apply(np.array(point["offset"]))
            for index in frames:
                pixel = render.project(clip.camera, clip.poses[index], world)
                if pixel is None:
                    continue
                r = c.post(f"/objects/{obj['object_id']}/annotations", json={
                    "annotation_type": "point_feature",
                    "annotation_params": {
                        "frame_id": f"{file_id}:{index}",
                        "pixels": [list(pixel)],
                        "feature_id": point["feature_id"],
                        "geometry": {"offset": point["offset"]},
                        "sigma_px": 1.0,
                    },
                })  # fmt: skip
                assert r.status_code == 201, r.text
                count += 1
    return count


def clear_objects(c: httpx.Client) -> None:
    for obj in c.get("/objects").json():
        assert c.delete(f"/objects/{obj['object_id']}").status_code == 204
    for obs in c.get("/scale-observations").json():
        c.delete(f"/scale-observations/{obs['observation_id']}")


# --- tests ------------------------------------------------------------------------------------------
def test_health_capabilities_ui_and_auth(stack: Stack) -> None:
    health = stack.wait_healthy(10)
    assert health["status"] == "ok" and health["version"]
    assert health["engine_version"], "the real engine must be wired in, not the FakeSolver"
    assert health["data_free_bytes"] > 0
    if stack.kind == "docker":  # the image carries the three version stamps
        assert health["git_sha"] and health["git_sha"] == health["engine_git_sha"] == health["ui_git_sha"], health
    assert httpx.get(f"{stack.url}/api/v1/healthz").json()["status"] == "ok"

    if stack.token:
        assert httpx.get(f"{stack.url}/api/v1/videos").status_code == 401
        assert httpx.get(f"{stack.url}/api/v1/videos", params={"access_token": stack.token}).status_code == 200
    with stack.client() as c:
        caps = c.get("/capabilities").json()
    engine = caps["engine"]
    assert engine["version"] == health["engine_version"] and engine["format_version"] == 1
    assert {"point_feature", "edge_line", "cylinder_silhouette", "camera_position", "scale_distance"} <= set(
        engine["factors"]
    )
    assert {a["type"] for a in caps["annotation_types"]} <= set(engine["feature_types"])

    index = httpx.get(f"{stack.url}/")
    if index.status_code == 200:  # the UI bundle is served from the same origin, without a token
        assert '<div id="root">' in index.text or "root" in index.text
        assert httpx.get(f"{stack.url}/some/deep/link").text == index.text  # SPA fallback
    else:
        assert stack.kind != "docker", "the image must serve the UI"


@pytest.mark.parametrize("model", ["equirect_360", "pinhole"])
def test_upload_track_annotate_solve_export_matches_ground_truth(
    stack: Stack, clips: dict[str, render.Clip], model: str
) -> None:
    clip = clips[model]
    truth = clip.truth
    n = len(clip.poses)
    file_id = unique("e2e-" + ("pano" if model == "equirect_360" else "flat"))
    with stack.client() as c:
        clear_objects(c)
        create_video(c, file_id, truth)
        # one model goes through the single streamed PUT, the other through the resumable chunks
        if model == "pinhole":
            uploaded = upload_chunked(c, file_id, clip.path, quote("Flät clip.mp4"))  # percent-encoded UTF-8
            assert uploaded["filename"] == "Flät clip.mp4"
        else:
            upload_single(c, file_id, clip.path, "pano.mp4")
        video = wait_ready(c, file_id)
        assert video["status"] == "ready", video
        assert (video["width"], video["height"], video["frame_count"]) == (truth["width"], truth["height"], n)
        assert video["frames_available"] == n and video["fps"] == pytest.approx(truth["fps"])

        frames = c.get(f"/videos/{file_id}/frames").json()
        trails = c.get(f"/videos/{file_id}/trails").json()
        assert len(frames) == n and all(f["trail_id"] for f in frames)
        assert len(trails) == 1 and trails[0]["frame_count"] == n, trails  # steady motion: nothing to cut

        thumb = c.get(f"/thumbnails/{file_id}:3")
        assert (
            thumb.status_code == 200
            and thumb.content[:2] == b"\xff\xd8"
            and "immutable" in thumb.headers["cache-control"]
        )
        full = c.get(f"/frames/{file_id}:{n - 1}")
        assert full.status_code == 200 and full.content[:2] == b"\xff\xd8"

        # before any solve: trail-local poses of the engine's `init` for every frame
        initial = c.get(f"/videos/{file_id}/solution").json()
        assert initial["solve_id"] is None and len(initial["frames"]) == n

        # --- 1. annotations only: scale known from the feature geometry, world frame arbitrary ---
        count = annotate_from_truth(c, file_id, clip, frames=[4, 18, 32, 46, 57])
        assert count >= 20, f"only {count} annotations were visible"
        assert c.get(f"/videos/{file_id}").json()["revision"] > video["revision"]
        solve(c, [file_id])
        doc, poses = exported_poses(c, file_id)
        assert len(poses) == n and not doc["stale"]
        assert any("arbitrary" in note for note in doc["gauge_notes"]), doc["gauge_notes"]
        assert not any(note.startswith("scale is arbitrary") for note in doc["gauge_notes"]), doc["gauge_notes"]
        got = np.array([poses[i].t for i in range(n)])
        want = np.array([p.t for p in clip.poses])
        s, r, t = similarity(got, want)
        aligned_rms = float(np.sqrt((((s * (r @ got.T)).T + t - want) ** 2).sum(1).mean()))
        print(f"\n[{model}] annotations only: rms after similarity alignment {aligned_rms * 100:.2f} cm, scale {s:.4f}")
        assert aligned_rms < POS_RMS_M and abs(s - 1.0) < 0.03

        # --- 2. camera observations fix the world frame; the re-solve is warm-started ---
        for index in (2, 20, 39, 58):
            pose = clip.poses[index]
            r_obs = c.post(
                f"/frames/{file_id}:{index}/camera-observations",
                json={"position": {"value": list(pose.t), "accuracy": 0.01}},
            )
            assert r_obs.status_code == 201, r_obs.text
        dist = float(
            np.linalg.norm(
                np.array(truth["objects"][0]["T_world_object"]["t"])
                - np.array(truth["objects"][1]["T_world_object"]["t"])
            )
        )
        r_scale = c.post("/scale-observations", json={
            "object_a_id": "crate", "object_a_offset": [0, 0, 0], "object_b_id": "post", "object_b_offset": [0, 0, 0],
            "distance_a_b": dist, "accuracy": 0.01,
        })  # fmt: skip
        assert r_scale.status_code == 201, r_scale.text
        assert c.get(f"/videos/{file_id}/solution").json()["stale"] is True
        summary = solve(c, [file_id])["summary"]
        doc, poses = exported_poses(c, file_id)
        assert not any("arbitrary" in note for note in doc["gauge_notes"]), doc["gauge_notes"]
        rms, worst, rot = pose_errors(poses, clip.poses)
        print(f"[{model}] world frame: position rms {rms * 100:.2f} cm, max {worst * 100:.2f} cm, rotation max {np.degrees(rot):.2f}°; "
              f"engine {summary.get('status')} in {summary.get('iterations')} iterations, {summary.get('time_s', 0):.2f} s")  # fmt: skip
        assert rms < POS_RMS_M and worst < POS_MAX_M and rot < ROT_MAX_RAD

        solution = c.get(f"/videos/{file_id}/solution").json()
        assert solution["stale"] is False and len(solution["frames"]) == n
        for obj in truth["objects"]:
            est = next(o for o in solution["objects"] if o["object_id"] == obj["object_id"])
            err = float(np.linalg.norm(np.array(est["T_world_object"]["t"]) - np.array(obj["T_world_object"]["t"])))
            assert err < OBJECT_POS_M, f"{obj['object_id']} is {err:.3f} m off"
        kinds = {res["kind"] for res in solution["residuals"]}
        assert kinds == {"annotation", "camera_observation", "scale_observation"}
        assert len([res for res in solution["residuals"] if res["kind"] == "annotation"]) == count
        worst_res = sorted(solution["residuals"], key=lambda res: -res["chi2"])[:3]
        print(
            f"[{model}] largest residuals: "
            + ", ".join(f"{res['kind']}/{res['type']} chi2={res['chi2']:.1f}" for res in worst_res)
        )
        assert worst_res[0]["chi2"] < 25.0  # the truth has no outliers

        # the solve directory is kept for debugging; the Blender script is valid Python with all frames
        script = c.get(f"/videos/{file_id}/poses", params={"format": "blender"})
        assert script.status_code == 200
        compile(script.text, "poses_blender.py", "exec")
        assert script.text.count("\n") > 20 and str(n - 1) in script.text

        assert c.delete(f"/videos/{file_id}").status_code == 204
        clear_objects(c)
    if stack.data_dir is not None and stack.kind == "process":
        solves = list((stack.data_dir / "solves").iterdir())
        assert solves and all((d / "problem.json").exists() and (d / "solution.json").exists() for d in solves)


def test_wrong_aspect_ratio_and_garbage_uploads_fail_cleanly(stack: Stack, clips: dict[str, render.Clip]) -> None:
    with stack.client() as c:
        bad = unique("e2e-bad")
        create_video(c, bad, {**clips["equirect_360"].truth})  # a 4:3 file declared as a 360° video
        upload_single(c, bad, clips["pinhole"].path, "flat.mp4")
        video = wait_ready(c, bad)
        assert video["status"] == "failed" and "2:1" in video["error"], video
        junk = unique("e2e-junk")
        create_video(c, junk, {**clips["pinhole"].truth})
        r = c.put(f"/videos/{junk}/content", content=os.urandom(50_000), headers={"X-Filename": "holiday.mov"})
        assert r.status_code == 202
        video = wait_ready(c, junk)
        assert video["status"] == "failed" and video["error"], video
        # a failed video can be given new content
        upload_single(c, junk, clips["pinhole"].path, "flat.mp4")
        assert wait_ready(c, junk)["status"] == "ready"
        for fid in (bad, junk):
            assert c.delete(f"/videos/{fid}").status_code == 204


def test_killed_during_processing_resumes_after_restart(stack: Stack, long_clip: render.Clip) -> None:
    if not stack.can_restart:
        pytest.skip("needs control over the server process")
    n = len(long_clip.poses)
    file_id = unique("e2e-restart")
    with stack.client() as c:
        create_video(c, file_id, long_clip.truth)
        upload_single(c, file_id, long_clip.path, "long.mp4")
        deadline = time.time() + 300
        while True:  # let it get well into tracking (past at least one checkpoint)
            video = c.get(f"/videos/{file_id}").json()
            assert video["status"] == "processing", f"too late or failed: {video}"
            if video["frames_available"] >= 60:
                break
            assert time.time() < deadline
            time.sleep(0.05)
    stack.kill()  # SIGKILL: no chance to clean up
    with pytest.raises(httpx.HTTPError):
        httpx.get(f"{stack.url}/healthz", timeout=2)
    stack.start()
    stack.wait_healthy()
    with stack.client() as c:
        after = c.get(f"/videos/{file_id}").json()
        assert after["status"] == "processing" and 0 < after["frames_available"] < n, after
        video = wait_ready(c, file_id)
        assert video["status"] == "ready" and video["frames_available"] == n, video
        frames = c.get(f"/videos/{file_id}/frames").json()
        trails = c.get(f"/videos/{file_id}/trails").json()
        assert len(frames) == n and all(f["trail_id"] for f in frames)
        assert len(trails) == 1, f"the restart must not cut the trail: {trails}"
        assert len(c.get(f"/videos/{file_id}/solution").json()["frames"]) == n
        for index in (0, 59, 60, n - 1):
            assert c.get(f"/thumbnails/{file_id}:{index}").status_code == 200
        # the resumed job produced a usable result: it solves
        solve(c, [file_id])
        _, poses = exported_poses(c, file_id)
        got = np.array([poses[i].t for i in range(n)])
        want = np.array([p.t for p in long_clip.poses])
        s, r, t = similarity(got, want)
        rms = float(np.sqrt((((s * (r @ got.T)).T + t - want) ** 2).sum(1).mean()))
        print(f"\n[restart] {n} frames, rms after similarity alignment {rms * 100:.2f} cm")
        assert rms < 0.10
        assert c.delete(f"/videos/{file_id}").status_code == 204


def _dir_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def test_frame_cache_evicts_instead_of_growing(stack: Stack, clips: dict[str, render.Clip]) -> None:
    if stack.data_dir is None:
        pytest.skip("needs access to the data directory")
    clip = clips["equirect_360"]
    file_id = unique("e2e-cache")
    with stack.client() as c:
        create_video(c, file_id, clip.truth)
        upload_single(c, file_id, clip.path, "pano.mp4")
        assert wait_ready(c, file_id)["status"] == "ready"
        cache = stack.data_dir / "cache" / "frames"
        sizes, served = [], 0
        for index in range(0, 60, 2):
            r = c.get(f"/frames/{file_id}:{index}")
            assert r.status_code == 200
            served += len(r.content)
            sizes.append(_dir_bytes(cache))
        largest = max(len(c.get(f"/frames/{file_id}:{i}").content) for i in (0, 30))
        print(
            f"\n[cache] served {served / 1e6:.2f} MB of frames; cache peaked at {max(sizes) / 1e6:.2f} MB (budget {FRAME_CACHE_BYTES / 1e6:.2f} MB)"
        )
        assert served > 2 * FRAME_CACHE_BYTES, "the test must request more than the cache can hold"
        assert max(sizes) <= FRAME_CACHE_BYTES + largest, "the cache grew past its budget"
        assert c.get(f"/frames/{file_id}:0").status_code == 200  # an evicted frame is extracted again
        assert c.delete(f"/videos/{file_id}").status_code == 204
        assert not (cache / file_id).exists()


def test_ui_flow_in_a_browser(stack: Stack, clips: dict[str, render.Clip]) -> None:
    """Playwright through the real UI: token prompt, upload, scrub, annotate, solve, click a pose dot."""
    ui = ROOT / "ui"
    if shutil.which("node") is None or not (ui / "node_modules/@playwright/test").is_dir():
        pytest.skip("node and ui/node_modules (npm ci) are needed for the browser pass")
    if httpx.get(f"{stack.url}/").status_code != 200:
        pytest.skip("this stack does not serve the UI bundle (build ui/ first)")
    out = subprocess.run(
        ["node", "e2e/live-server.mjs", stack.url, str(clips["equirect_360"].path), stack.token or "", "equirect_360"],
        cwd=ui, capture_output=True, text=True, timeout=900,
    )  # fmt: skip
    print(out.stdout[-4000:], out.stderr[-2000:])
    assert out.returncode == 0, f"browser flow failed:\n{out.stdout[-4000:]}\n{out.stderr[-2000:]}"
    report = json.loads(out.stdout.strip().splitlines()[-1])
    assert report["frames"] == 60 and report["dot_selected_frame"] == report["dot_clicked_frame"]
    assert report["solve_status_ok"] and report["token_prompt"] == bool(stack.token)
    assert "server ?" not in report["version"] and "engine ?" not in report["version"], report["version"]
