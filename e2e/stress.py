"""One realistic run through the full stack: a long, high-resolution clip.

    cd server && uv run python ../e2e/stress.py --image pandora-toolbox:local \
        --frames 600 --render-width 1920 --encode-size 3840x1920 --work /tmp/pandora-stress

Renders the clip (or reuses it), starts the image with a fresh data directory, uploads in 16 MiB
chunks like the UI, waits for processing, solves twice (cold, then warm with observations), and
prints timings, memory and disk usage as JSON. Not part of CI: it takes minutes and gigabytes.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import render  # noqa: E402
import test_stack as ts  # noqa: E402
from conftest import DockerStack  # noqa: E402

from pandora_server.domain.camera_models import create_camera_model  # noqa: E402
from pandora_server.domain.geometry import Pose  # noqa: E402

CHUNK = 16 * 1024 * 1024


def du(stack: DockerStack) -> dict[str, int]:
    """Bytes per top-level area of the data directory (measured inside the container)."""
    out = subprocess.run(
        ["docker", "exec", stack.name, "sh", "-c", "cd /data && du -sb pandora.sqlite* videos/*/source* videos/*/thumbs videos/*/tracks.bin videos/*/*.f64 videos/*/init cache solves 2>/dev/null"],
        capture_output=True, text=True,
    )  # fmt: skip
    sizes: dict[str, int] = {}
    for line in out.stdout.splitlines():
        size, name = line.split("\t")
        key = name.split("/")[-1] if name.startswith("videos/") else name.split("/")[0]
        key = "source" if key.startswith("source") else "sqlite" if key.startswith("pandora.sqlite") else key
        sizes[key] = sizes.get(key, 0) + int(size)
    return sizes


class MemorySampler(threading.Thread):
    def __init__(self, name: str) -> None:
        super().__init__(daemon=True)
        self.name_, self.peak, self.phase_peaks, self.phase, self.stop_ = name, 0.0, {}, "idle", threading.Event()

    def run(self) -> None:
        while not self.stop_.is_set():
            out = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", self.name_],
                capture_output=True,
                text=True,
            )
            try:
                text = out.stdout.split("/")[0].strip()
                value = float(text[:-3]) * {"KiB": 1 / 1024, "MiB": 1.0, "GiB": 1024.0}[text[-3:]]
                self.peak = max(self.peak, value)
                self.phase_peaks[self.phase] = max(self.phase_peaks.get(self.phase, 0.0), value)
            except (ValueError, KeyError, IndexError):
                pass
            self.stop_.wait(1.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="pandora-toolbox:local")
    ap.add_argument("--model", default="equirect_360")
    ap.add_argument("--frames", type=int, default=600)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--render-width", type=int, default=1920)
    ap.add_argument("--encode-size", default="3840x1920")
    ap.add_argument("--length", type=float, default=5.0)
    ap.add_argument(
        "--noise",
        type=int,
        default=12,
        help="sensor noise added to the clip (file size and decode cost of real footage)",
    )
    ap.add_argument("--cpus", default=None, help="limit the container, e.g. 4")
    ap.add_argument("--memory", default=None, help="limit the container, e.g. 8g")
    ap.add_argument("--work", type=Path, required=True)
    a = ap.parse_args()

    report: dict[str, Any] = {
        "frames": a.frames,
        "fps": a.fps,
        "encoded": a.encode_size,
        "cpus": a.cpus,
        "memory": a.memory,
    }
    full = tuple(int(v) for v in a.encode_size.split("x"))
    name = f"stress_{a.model}_{a.frames}_{a.encode_size}_n{a.noise}"
    clip_path, truth_path = a.work / "clip" / f"{name}.mp4", a.work / "clip" / f"{name}.truth.json"
    t0 = time.time()
    if clip_path.exists() and truth_path.exists():
        truth = json.loads(truth_path.read_text())
        poses = [Pose.from_json(f["T_world_frame"]) for f in truth["frames"]]
        camera = create_camera_model(a.model, truth["camera_model_params"], truth["width"], truth["height"])
        clip = render.Clip(clip_path, truth, poses, camera)
    else:
        h = a.render_width // 2 if a.model == "equirect_360" else a.render_width * 9 // 16
        clip = render.render_clip(
            a.work / "clip",
            a.model,
            a.render_width,
            h,
            a.frames,
            a.fps,
            encode_size=full,
            workers=4,
            length=a.length,
            name=name,
            noise=a.noise,
        )  # type: ignore[arg-type]
        report["render_s"] = round(time.time() - t0, 1)
    report["file_mb"] = round(clip.path.stat().st_size / 1e6, 1)

    data = a.work / "data"
    data.mkdir(parents=True, exist_ok=True)
    stack = DockerStack(a.image, data)
    extra = (["--cpus", a.cpus] if a.cpus else []) + (["--memory", a.memory] if a.memory else [])
    stack._docker("run", "-d", "--name", stack.name, "--init", *extra, "-p", f"127.0.0.1:{stack.port}:8080",
                  "-v", f"{data}:/data", "-e", "PANDORA_API_TOKEN=" + (stack.token or ""), a.image)  # fmt: skip
    mem = MemorySampler(stack.name)
    try:
        stack.wait_healthy()
        mem.start()
        with stack.client(timeout=600) as c:
            ts.create_video(c, "stress", clip.truth)
            mem.phase = "upload"
            t = time.time()
            with open(clip.path, "rb") as f:
                offset, size = 0, clip.path.stat().st_size
                while True:
                    chunk = f.read(CHUNK)
                    last = offset + len(chunk) >= size
                    r = c.put(
                        "/videos/stress/content/chunks",
                        params={"offset": offset, **({"last": "true"} if last else {})},
                        content=chunk,
                        headers={"X-Filename": "stress.mp4"},
                    )
                    assert r.status_code == 200, r.text
                    offset += len(chunk)
                    if last:
                        break
            report["upload_s"] = round(time.time() - t, 1)

            mem.phase = "processing"
            t = time.time()
            stages: dict[str, float] = {}
            last_stage, t_stage, first_thumb = "", t, None
            while True:
                v = c.get("/videos/stress").json()
                if first_thumb is None and v["frames_available"] > 0:
                    first_thumb = time.time() - t
                with c.stream("GET", "/videos/stress/progress") as s:
                    for line in s.iter_lines():
                        if line.startswith("data:"):
                            stage = json.loads(line[5:])["stage"]
                            break
                if stage != last_stage:
                    if last_stage:
                        stages[last_stage] = stages.get(last_stage, 0) + time.time() - t_stage
                    last_stage, t_stage = stage, time.time()
                if v["status"] in ("ready", "failed"):
                    break
                time.sleep(0.5)
            assert v["status"] == "ready", v
            report["processing_s"] = round(time.time() - t, 1)
            report["processing_fps"] = round(a.frames / (time.time() - t), 1)
            report["first_thumbnail_s"] = round(first_thumb or 0, 1)
            report["stage_s"] = {k: round(x, 1) for k, x in stages.items()}
            report["video"] = {k: v[k] for k in ("width", "height", "fps", "frame_count", "frames_available")}
            trails = c.get("/videos/stress/trails").json()
            report["trails"] = len(trails)

            mem.phase = "frames"
            lat = []
            for index in np.linspace(0, a.frames - 1, 12).astype(int):
                t = time.time()
                r = c.get(f"/frames/stress:{index}")
                assert r.status_code == 200
                lat.append(time.time() - t)
            report["full_frame_s"] = {
                "median": round(float(np.median(lat)), 2),
                "max": round(max(lat), 2),
                "bytes": len(r.content),
            }

            mem.phase = "solve_cold"
            n = ts.annotate_from_truth(c, "stress", clip, frames=list(np.linspace(5, a.frames - 6, 8).astype(int)))
            t = time.time()
            summary = ts.solve(c, ["stress"], timeout=3600)["summary"]
            report["solve_cold"] = {
                "wall_s": round(time.time() - t, 1),
                "engine_s": round(summary["time_s"], 1),
                "iterations": summary["iterations"],
                "status": summary["status"],
                "annotations": n,
            }
            for index in np.linspace(3, a.frames - 4, 6).astype(int):
                c.post(
                    f"/frames/stress:{index}/camera-observations",
                    json={"position": {"value": list(clip.poses[index].t), "accuracy": 0.01}},
                )
            mem.phase = "solve_warm"
            t = time.time()
            summary = ts.solve(c, ["stress"], timeout=3600)["summary"]
            report["solve_warm"] = {
                "wall_s": round(time.time() - t, 1),
                "engine_s": round(summary["time_s"], 1),
                "iterations": summary["iterations"],
                "status": summary["status"],
            }
            doc, poses = ts.exported_poses(c, "stress")
            report["gauge_notes"] = doc["gauge_notes"]
            if len(trails) == 1:
                rms, worst, rot = ts.pose_errors(poses, clip.poses)
                report["accuracy"] = {
                    "position_rms_cm": round(rms * 100, 2),
                    "position_max_cm": round(worst * 100, 2),
                    "rotation_max_deg": round(float(np.degrees(rot)), 3),
                }
            problem = subprocess.run(
                [
                    "docker",
                    "exec",
                    stack.name,
                    "sh",
                    "-c",
                    "ls -t /data/solves | head -1 | xargs -I{} cat /data/solves/{}/problem.json",
                ],
                capture_output=True,
                text=True,
            ).stdout
            report["options"] = json.loads(problem)["options"] if problem else None
        sizes = du(stack)
        minutes = a.frames / a.fps / 60
        report["disk_mb"] = {k: round(x / 1e6, 2) for k, x in sorted(sizes.items())}
        derived = sum(x for k, x in sizes.items() if k not in ("source", "cache"))
        report["disk_mb_per_video_minute"] = {
            "source": round(sizes.get("source", 0) / 1e6 / minutes, 1),
            "derived_without_frame_cache": round(derived / 1e6 / minutes, 1),
        }
        report["memory_peak_mib"] = {"overall": round(mem.peak), **{k: round(x) for k, x in mem.phase_peaks.items()}}
    finally:
        mem.stop_.set()
        print(stack.logs()[-1500:], file=sys.stderr)
        stack.stop()
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
