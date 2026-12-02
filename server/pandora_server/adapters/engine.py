"""``EngineSubprocessSolver``: runs ``pandora-engine`` per contracts/README.md §3.

Writes ``problem.json`` (+ ``tracks.bin`` when the problem's tracks are not a single existing
file), forwards NDJSON progress from stdout, and returns the parsed ``solution.json``.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import subprocess
import threading
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pandora_server.adapters.volume import VolumeBlobStore
from pandora_server.domain import tracks as trk
from pandora_server.ports import ProgressCallback, SolverError, SolverUnavailableError, TrackSlice

log = logging.getLogger(__name__)

_CHUNK = 1 << 20  # records per copy chunk

_running: set[subprocess.Popen[str]] = set()


@atexit.register
def _kill_running_engines() -> None:
    """Do not leave an engine process behind when the server exits mid-solve."""
    for proc in list(_running):
        if proc.poll() is None:
            proc.kill()


def write_tracks(blobs: VolumeBlobStore, slices: Sequence[TrackSlice], dest: Path) -> int:
    """Concatenate track slices (with their offsets applied) into one contract-conformant file."""
    parts = []
    for s in sorted(slices, key=lambda s: s.frame_offset):
        records = blobs.read_array(s.key, trk.RECORD_DTYPE, offset=trk.HEADER_SIZE)
        if s.start_index is not None and s.end_index is not None:
            records = trk.frame_slice(records, s.start_index, s.end_index)
        parts.append((s, records))
    total = sum(len(r) for _, r in parts)
    with open(dest, "wb") as f:
        f.write(trk.header(total))
        for s, records in parts:
            for a in range(0, len(records), _CHUNK):
                f.write(trk.offset_records(records[a : a + _CHUNK], s.frame_offset, s.track_offset).tobytes())
    return total


class EngineSubprocessSolver:
    def __init__(
        self,
        binary: str,
        blobs: VolumeBlobStore,
        timeout_s: float = 6 * 3600.0,
        solution_schema: Path | None = None,
        keep_tracks: bool = False,
    ) -> None:
        self.binary = binary
        self.blobs = blobs
        self.timeout_s = timeout_s
        self.keep_tracks = keep_tracks
        self._schema: dict[str, Any] | None = None
        if solution_schema is not None and solution_schema.is_file():
            try:
                self._schema = json.loads(solution_schema.read_text())
            except (OSError, ValueError):
                log.warning("could not read solution schema %s", solution_schema)

    # --- capabilities -----------------------------------------------------------------------------
    def capabilities(self) -> dict[str, Any]:
        try:
            out = subprocess.run([self.binary, "capabilities"], capture_output=True, text=True, timeout=20)
        except (FileNotFoundError, PermissionError) as exc:
            raise SolverUnavailableError(f"engine binary '{self.binary}' cannot be run: {exc}") from None
        except subprocess.TimeoutExpired:
            raise SolverError("engine 'capabilities' timed out") from None
        if out.returncode != 0:
            raise SolverError(f"engine 'capabilities' failed: {self._error_from(out.stderr.splitlines())}")
        try:
            caps = json.loads(out.stdout)
        except ValueError:
            raise SolverError("engine 'capabilities' did not print JSON") from None
        if not isinstance(caps, dict):
            raise SolverError("engine 'capabilities' did not print an object")
        return caps

    # --- init / solve -----------------------------------------------------------------------------
    def init(
        self,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        on_progress: ProgressCallback,
    ) -> dict[str, Any]:
        return self._run("init", problem, tracks, workdir, on_progress)

    def solve(
        self,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        on_progress: ProgressCallback,
    ) -> dict[str, Any]:
        return self._run("solve", problem, tracks, workdir, on_progress)

    @staticmethod
    def _error_from(stderr_lines: Sequence[str]) -> str:
        lines = [ln.strip() for ln in stderr_lines if ln.strip()]
        if not lines:
            return "no diagnostics"
        try:
            last = json.loads(lines[-1])
            if isinstance(last, dict) and "error" in last:
                return str(last["error"])
        except ValueError:
            pass
        return lines[-1]

    def _run(
        self,
        command: str,
        problem: dict[str, Any],
        tracks: Sequence[TrackSlice],
        workdir: str,
        cb: ProgressCallback,
    ) -> dict[str, Any]:
        wd = self.blobs.path(workdir)
        wd.mkdir(parents=True, exist_ok=True)
        problem_path, solution_path, tracks_path = (
            wd / "problem.json",
            wd / "solution.json",
            wd / "tracks.bin",
        )
        solution_path.unlink(missing_ok=True)

        problem = dict(problem)
        wrote_tracks = False
        if not tracks:
            problem["tracks"] = None
        elif (
            len(tracks) == 1
            and tracks[0].frame_offset == 0
            and tracks[0].track_offset == 0
            and tracks[0].start_index is None
        ):
            # a single untouched file: reference it in place instead of copying it
            problem["tracks"] = {"file": os.path.relpath(self.blobs.path(tracks[0].key), wd)}
        else:
            write_tracks(self.blobs, tracks, tracks_path)
            wrote_tracks = True
            problem["tracks"] = {"file": "tracks.bin"}
        problem_path.write_text(json.dumps(problem))

        cmd = [self.binary, command, "--problem", str(problem_path), "--out", str(solution_path)]
        try:
            proc = subprocess.Popen(
                cmd, cwd=wd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace"
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise SolverUnavailableError(f"engine binary '{self.binary}' cannot be run: {exc}") from None
        assert proc.stdout is not None and proc.stderr is not None
        _running.add(proc)

        stderr_tail: deque[str] = deque(maxlen=50)
        stderr_log = open(wd / "engine.stderr.log", "w")  # noqa: SIM115

        def drain() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_tail.append(line)
                stderr_log.write(line)

        drainer = threading.Thread(target=drain, daemon=True)
        drainer.start()
        timed_out = threading.Event()

        def on_timeout() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(self.timeout_s, on_timeout)
        timer.start()
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and "stage" in msg:
                    try:
                        cb(str(msg["stage"]), float(msg.get("fraction", 0.0)), str(msg.get("message", "")))
                    except Exception:  # a progress listener must never break the solve
                        log.exception("progress callback failed")
            rc = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            _running.discard(proc)
            timer.cancel()
            drainer.join(timeout=5)
            stderr_log.close()
            proc.stdout.close()
            proc.stderr.close()

        if timed_out.is_set():
            raise SolverError(f"engine '{command}' timed out after {self.timeout_s:.0f} s")
        if rc != 0:
            reason = "crashed with signal %d" % -rc if rc < 0 else f"exit code {rc}"
            detail = self._error_from(list(stderr_tail))
            if rc == 2:
                # exit code 2 = the engine rejected the problem itself (a server bug or version skew)
                detail = f"invalid problem: {detail}"
            raise SolverError(f"engine '{command}' failed ({reason}): {detail}")
        try:
            solution = json.loads(solution_path.read_text())
        except FileNotFoundError:
            raise SolverError(f"engine '{command}' exited 0 but wrote no solution.json") from None
        except ValueError as exc:
            raise SolverError(f"engine '{command}' wrote an unparsable solution.json: {exc}") from None
        self._validate(solution)
        if wrote_tracks and not self.keep_tracks:
            tracks_path.unlink(missing_ok=True)
        return dict(solution)

    def _validate(self, solution: Any) -> None:
        if not isinstance(solution, dict):
            raise SolverError("solution.json is not an object")
        if self._schema is None:
            return
        import jsonschema

        try:
            jsonschema.validate(solution, self._schema)
        except jsonschema.ValidationError as exc:
            path = "/".join(str(p) for p in exc.absolute_path)
            raise SolverError(f"solution.json violates the schema at '{path}': {exc.message}") from None
        except jsonschema.SchemaError as exc:
            log.warning("solution schema is itself invalid (%s); skipping validation", exc.message)
