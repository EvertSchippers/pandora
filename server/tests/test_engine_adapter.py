"""EngineSubprocessSolver against a stand-in executable that speaks the engine contract."""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from pandora_server.adapters.engine import EngineSubprocessSolver, write_tracks
from pandora_server.adapters.volume import VolumeBlobStore
from pandora_server.domain import tracks as trk
from pandora_server.ports import SolverError, SolverUnavailableError, TrackSlice

STUB = '''\
#!{python}
"""Minimal contract-conformant stand-in for pandora-engine (test double)."""
import json, os, struct, sys, time
args = sys.argv[1:]
if args[0] == "capabilities":
    print(json.dumps({{"version": "stub-1", "format_version": 1, "factors": ["point_feature"],
                      "feature_types": ["point_feature"], "commands": ["capabilities", "init", "solve"]}}))
    sys.exit(0)
command = args[0]
problem_path = args[args.index("--problem") + 1]
out_path = args[args.index("--out") + 1]
problem = json.load(open(problem_path))
mode = problem.get("options", {{}}).get("stub_mode", "ok")
print("diagnostic chatter", file=sys.stderr)
print(json.dumps({{"stage": "init", "fraction": 0.0, "message": "start"}}), flush=True)
print("this is not json", flush=True)
n_records = -1
if problem["tracks"]:
    tracks_path = os.path.join(os.path.dirname(os.path.abspath(problem_path)), problem["tracks"]["file"])
    with open(tracks_path, "rb") as f:
        head = f.read(16)
        assert head[:4] == b"PTRK"
        n_records = struct.unpack("<IQ", head[4:])[1]
        assert len(f.read()) == 20 * n_records
if mode == "error":
    print(json.dumps({{"error": "singular normal equations"}}), file=sys.stderr)
    sys.exit(3)
if mode == "crash":
    os.kill(os.getpid(), 11)
if mode == "hang":
    time.sleep(60)
if mode == "nofile":
    sys.exit(0)
print(json.dumps({{"stage": "global", "fraction": 0.5, "message": "half way"}}), flush=True)
frames, trails = [], []
ident = {{"t": [0, 0, 0], "q": [1, 0, 0, 0]}}
for trail in problem["trails"]:
    trails.append({{"id": trail["id"], "S_world_trail": dict(ident, s=1.0)}})
    for fr in trail["frames"]:
        frames.append({{"id": fr["id"], "index": fr["index"], "trail": trail["id"],
                       "T_trail_frame": ident, "T_world_frame": ident}})
solution = {{"format_version": 1, "status": "converged" if mode != "bad" else "weird",
            "summary": {{"iterations": 2, "initial_chi2": 9.0, "final_chi2": 1.0, "time_s": 0.01,
                        "message": "%s n_records=%d" % (command, n_records)}},
            "gauge_notes": [], "trails": trails, "frames": frames, "objects": [], "features": [], "factors": []}}
json.dump(solution, open(out_path, "w"))
print(json.dumps({{"stage": "report", "fraction": 1.0, "message": "done"}}), flush=True)
'''

SCHEMA = {
    "type": "object",
    "required": ["format_version", "status", "frames"],
    "properties": {"status": {"enum": ["converged", "max_iterations", "failed"]}},
}


@pytest.fixture
def env(tmp_path: Path):  # type: ignore[no-untyped-def]
    stub = tmp_path / "pandora-engine-stub"
    stub.write_text(textwrap.dedent(STUB).format(python=sys.executable))
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    schema = tmp_path / "solution.schema.json"
    schema.write_text(json.dumps(SCHEMA))
    blobs = VolumeBlobStore(tmp_path / "data")
    for name, frames, n_tracks in (("a", 6, 3), ("b", 4, 2)):
        parts = [trk.make_records(np.arange(n_tracks), f, [[0, 0, 1]] * n_tracks) for f in range(frames)]
        blobs.write_bytes(f"videos/{name}/tracks.bin", trk.encode(np.concatenate(parts)))
    return blobs, EngineSubprocessSolver(str(stub), blobs, timeout_s=20, solution_schema=schema), tmp_path


def _problem(mode: str = "ok") -> dict:
    return {
        "format_version": 1,
        "options": {"stub_mode": mode},
        "tracks": {"file": "tracks.bin"},
        "trails": [{"id": "a:t0", "frames": [{"id": "a:0", "index": 0}, {"id": "a:1", "index": 1}], "relative_poses": []}],
        "objects": [], "features": [], "factors": [],
    }  # fmt: skip


def test_capabilities(env) -> None:  # type: ignore[no-untyped-def]
    _, solver, _ = env
    caps = solver.capabilities()
    assert caps["version"] == "stub-1" and caps["format_version"] == 1


def test_solve_writes_problem_forwards_progress_and_parses_solution(env) -> None:  # type: ignore[no-untyped-def]
    blobs, solver, _ = env
    events: list[tuple[str, float, str]] = []
    slices = [TrackSlice("videos/a/tracks.bin", 0, 0), TrackSlice("videos/b/tracks.bin", 6, 3)]
    solution = solver.solve(_problem(), slices, "solves/s1", lambda *a: events.append(a))
    assert events == [("init", 0.0, "start"), ("global", 0.5, "half way"), ("report", 1.0, "done")]
    assert solution["status"] == "converged" and [f["id"] for f in solution["frames"]] == ["a:0", "a:1"]
    # both videos' tracks were concatenated with offsets: 6·3 + 4·2 records, validated by the stub
    assert solution["summary"]["message"] == "solve n_records=26"
    wd = blobs.path("solves/s1")
    written = json.loads((wd / "problem.json").read_text())
    assert written["tracks"] == {"file": "tracks.bin"} and written["trails"][0]["id"] == "a:t0"
    assert (wd / "solution.json").is_file() and "diagnostic chatter" in (wd / "engine.stderr.log").read_text()
    assert not (wd / "tracks.bin").exists()  # the concatenated copy is not kept after a successful run


def test_single_video_tracks_are_referenced_in_place(env) -> None:  # type: ignore[no-untyped-def]
    blobs, solver, _ = env
    solution = solver.solve(_problem(), [TrackSlice("videos/a/tracks.bin")], "solves/s2", lambda *a: None)
    written = json.loads((blobs.path("solves/s2") / "problem.json").read_text())
    assert written["tracks"] == {"file": "../../videos/a/tracks.bin"}  # relative to problem.json
    assert solution["summary"]["message"] == "solve n_records=18"
    no_tracks = solver.solve(_problem(), [], "solves/s3", lambda *a: None)
    assert no_tracks["summary"]["message"] == "solve n_records=-1"
    assert json.loads((blobs.path("solves/s3") / "problem.json").read_text())["tracks"] is None


def test_init_gets_only_the_trail_slice(env) -> None:  # type: ignore[no-untyped-def]
    _, solver, _ = env
    solution = solver.init(
        _problem(), [TrackSlice("videos/a/tracks.bin", 0, 0, 2, 4)], "videos/a/init/1", lambda *a: None
    )
    assert solution["summary"]["message"] == "init n_records=9"


def test_write_tracks_applies_offsets_and_keeps_the_contract_order(env) -> None:  # type: ignore[no-untyped-def]
    blobs, _, tmp = env
    dest = tmp / "merged.bin"
    n = write_tracks(
        blobs, [TrackSlice("videos/b/tracks.bin", 6, 3), TrackSlice("videos/a/tracks.bin", 0, 0, 1, 5)], dest
    )
    records = trk.decode(dest.read_bytes())
    assert n == len(records) == 5 * 3 + 4 * 2
    keys = list(zip(records["frame_index"].tolist(), records["track_id"].tolist(), strict=True))
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert records["frame_index"].min() == 1 and records["frame_index"].max() == 9
    b_part = records[records["frame_index"] >= 6]
    assert sorted(set(b_part["track_id"].tolist())) == [3, 4]


def test_engine_failures_are_reported(env) -> None:  # type: ignore[no-untyped-def]
    blobs, solver, tmp = env
    run = lambda mode: solver.solve(_problem(mode), [], f"solves/{mode}", lambda *a: None)  # noqa: E731
    with pytest.raises(SolverError, match=r"exit code 3\): singular normal equations"):
        run("error")
    with pytest.raises(SolverError, match="crashed with signal 11"):
        run("crash")
    with pytest.raises(SolverError, match="wrote no solution.json"):
        run("nofile")
    with pytest.raises(SolverError, match="violates the schema at 'status'"):
        run("bad")
    quick = EngineSubprocessSolver(solver.binary, blobs, timeout_s=0.5)
    with pytest.raises(SolverError, match="timed out"):
        quick.solve(_problem("hang"), [], "solves/hang", lambda *a: None)
    missing = EngineSubprocessSolver(str(tmp / "no-such-binary"), blobs)
    with pytest.raises(SolverUnavailableError):
        missing.capabilities()
    with pytest.raises(SolverUnavailableError):
        missing.init(_problem(), [], "solves/x", lambda *a: None)

    def boom(*a):  # type: ignore[no-untyped-def]
        raise RuntimeError("listener bug")

    assert solver.solve(_problem(), [], "solves/cb", boom)["status"] == "converged"  # listener errors are contained
