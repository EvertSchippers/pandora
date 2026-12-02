"""EngineSubprocessSolver against the real ``pandora-engine`` binary and the real contract files.

Skipped when no engine binary is available (``PANDORA_ENGINE_BIN``, ``engine/build/pandora-engine``
or ``pandora-engine`` on PATH). CI builds the engine before the image tests; see .github/workflows.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import jsonschema
import numpy as np
import pytest

from pandora_server.adapters.engine import EngineSubprocessSolver
from pandora_server.adapters.volume import VolumeBlobStore
from pandora_server.domain.motion import MOTION_TYPES, VELOCITIES
from pandora_server.domain.problem_builder import FORMAT_VERSION, apply_warm_start, default_options
from pandora_server.domain.solution import validate_solution
from pandora_server.ports import SolverError, TrackSlice
from tests.conftest import CONTRACTS, REPO_ROOT

PROBLEMS = CONTRACTS / "fixtures" / "problems"


def find_engine() -> str | None:
    candidates = [os.environ.get("PANDORA_ENGINE_BIN"), str(REPO_ROOT / "engine/build/pandora-engine")]
    for c in candidates:
        if c and c != "fake" and os.access(c, os.X_OK):
            return c
    return shutil.which("pandora-engine")


ENGINE = find_engine()
pytestmark = pytest.mark.skipif(
    ENGINE is None, reason="no pandora-engine binary (build engine/ or set PANDORA_ENGINE_BIN)"
)


@pytest.fixture
def solver(tmp_path: Path) -> tuple[VolumeBlobStore, EngineSubprocessSolver]:
    blobs = VolumeBlobStore(tmp_path / "data")
    assert ENGINE is not None
    return blobs, EngineSubprocessSolver(
        ENGINE, blobs, timeout_s=300, solution_schema=CONTRACTS / "solution.schema.json"
    )


def _load(blobs: VolumeBlobStore, name: str) -> tuple[dict, list[TrackSlice]]:
    src = PROBLEMS / name
    problem = json.loads((src / "problem.json").read_text())
    slices = []
    if problem.get("tracks"):
        blobs.write_bytes(f"golden/{name}/tracks.bin", (src / problem["tracks"]["file"]).read_bytes())
        slices.append(TrackSlice(f"golden/{name}/tracks.bin", 0, 0))
    return problem, slices


def _positions(solution: dict) -> dict[str, np.ndarray]:
    return {f["id"]: np.array(f["T_world_frame"]["t"]) for f in solution["frames"]}


def test_capabilities_agree_with_the_server(solver) -> None:  # type: ignore[no-untyped-def]
    _, engine = solver
    caps = engine.capabilities()
    assert isinstance(caps["version"], str) and caps["version"]
    assert caps["format_version"] == FORMAT_VERSION, "server and engine disagree on the problem/solution format"
    assert {"init", "solve", "capabilities"} <= set(caps["commands"])
    # every factor and option the server can emit is known to this engine
    emitted = {"point_feature", "edge_line", "cylinder_silhouette", "camera_position", "camera_tilt", "camera_yaw"}
    emitted |= {"scale_distance"}
    ids = [f"v:{i}" for i in range(4)]
    for motion in MOTION_TYPES:
        emitted |= {p["type"] for p in motion.orientation_priors(ids)}
    for velocity in VELOCITIES:
        emitted |= {p["type"] for p in velocity.smoothness_priors(ids)}
    assert emitted <= set(caps["factors"]), emitted - set(caps["factors"])
    assert set(default_options()) | {"warm_start"} <= set(caps["options"])


@pytest.mark.parametrize("name", sorted(p.name for p in PROBLEMS.iterdir() if p.is_dir()))
def test_golden_problem_through_the_adapter(solver, name: str) -> None:  # type: ignore[no-untyped-def]
    blobs, engine = solver
    problem, slices = _load(blobs, name)
    stages: list[tuple[str, float]] = []
    solution = engine.solve(problem, slices, f"solves/{name}", lambda s, f, m: stages.append((s, f)))

    # the adapter validated against contracts/solution.schema.json; make that explicit here
    jsonschema.validate(solution, json.loads((CONTRACTS / "solution.schema.json").read_text()))
    validate_solution(solution, require_world=True)
    assert solution["status"] in ("converged", "max_iterations")
    assert stages and stages[-1][1] == pytest.approx(1.0)
    fractions = [f for _, f in stages]
    assert fractions == sorted(fractions), "progress fraction must be monotonic"
    assert blobs.exists(f"solves/{name}/problem.json") and blobs.exists(f"solves/{name}/engine.stderr.log")

    expected = json.loads((PROBLEMS / name / "expected_solution.json").read_text())
    got, want = _positions(solution), _positions(expected)
    assert got.keys() == want.keys()
    extent = float(np.ptp(np.array(list(want.values())), axis=0).max()) or 1.0
    worst = max(float(np.linalg.norm(got[k] - want[k])) for k in want)
    assert worst < 0.02 * extent + 1e-6, f"positions differ from the golden solution by {worst:.4f}"
    assert solution["gauge_notes"] == expected["gauge_notes"]


def test_warm_started_resolve_reproduces_the_solution(solver) -> None:  # type: ignore[no-untyped-def]
    blobs, engine = solver
    name = "equirect_three_trails_annotations"
    problem, slices = _load(blobs, name)
    first = engine.solve(problem, slices, "solves/cold", lambda *a: None)
    warm_problem = json.loads(json.dumps(problem))
    assert apply_warm_start(warm_problem, first) == len(problem["trails"])
    assert all("S_world_trail" in t for t in warm_problem["trails"])
    second = engine.solve(warm_problem, slices, "solves/warm", lambda *a: None)
    a, b = _positions(first), _positions(second)
    extent = float(np.ptp(np.array(list(a.values())), axis=0).max())
    assert max(float(np.linalg.norm(a[k] - b[k])) for k in a) < 0.02 * extent
    assert second["summary"]["iterations"] <= first["summary"]["iterations"]


def test_invalid_problem_is_reported_with_the_engines_message(solver) -> None:  # type: ignore[no-untyped-def]
    _, engine = solver
    with pytest.raises(SolverError, match="exit code 2.*invalid problem"):
        engine.solve({"format_version": 99, "trails": []}, [], "solves/bad", lambda *a: None)
