"""Solve use-cases and the ``solve`` job handler."""

from __future__ import annotations

import dataclasses
import json
import logging
from typing import Any

import numpy as np

from pandora_server.app.context import (
    AppContext,
    init_poses_key,
    keyframe_stride,
    relposes_key,
    solution_key,
    track_lengths,
    track_sigma_rad,
    tracks_key,
)
from pandora_server.app.jobs import JobCancelledError, JobContext, JobInterruptedError
from pandora_server.domain.entities import NotFoundError, Solve, ValidationError
from pandora_server.domain.problem_builder import (
    INITPOSE_COLUMNS,
    RELPOSE_COLUMNS,
    BuiltProblem,
    VideoProblemInput,
    apply_warm_start,
    build_problem,
)
from pandora_server.domain.solution import validate_solution, video_solution_from_engine
from pandora_server.ports import TrackSlice

log = logging.getLogger(__name__)


def solve_prefix(solve_id: str) -> str:
    return f"solves/{solve_id}"


class SolveUseCases:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def start(self, file_ids: list[str] | None) -> Solve:
        repo = self.ctx.repo
        if file_ids is None:
            ids = [v.file_id for v in repo.list_videos() if v.status == "ready"]
            if not ids:
                raise ValidationError("no video is ready to be solved")
        else:
            ids = list(dict.fromkeys(file_ids))
            if not ids:
                raise ValidationError("file_ids must not be empty")
            for fid in ids:
                video = repo.get_video(fid)
                if video is None:
                    raise NotFoundError(f"video '{fid}' not found")
                if video.status != "ready":
                    raise ValidationError(f"video '{fid}' is not ready (status {video.status})")
        solve = Solve(self.ctx.id_factory(), ids)
        repo.save_solve(solve)
        self.ctx.hub.set_solve(solve)
        self.ctx.queue.enqueue("solve", solve.solve_id)
        self.ctx.notify_jobs()
        return solve

    def get(self, solve_id: str) -> Solve:
        solve = self.ctx.hub.get_solve(solve_id) or self.ctx.repo.get_solve(solve_id)
        if solve is None:
            raise NotFoundError(f"solve '{solve_id}' not found")
        return solve

    def build(self, file_ids: list[str]) -> tuple[BuiltProblem, list[TrackSlice], dict[str, int]]:
        """Assemble the engine problem for the given videos from stored data."""
        ctx = self.ctx
        inputs: list[VideoProblemInput] = []
        slices: list[TrackSlice] = []
        revisions: dict[str, int] = {}
        frame_offset = 0
        track_offset = 0
        for fid in file_ids:
            video = ctx.repo.get_video(fid)
            if video is None or video.status != "ready":
                continue
            revisions[fid] = video.revision
            relposes = init = None
            if ctx.blobs.exists(relposes_key(fid)):
                relposes = np.array(ctx.blobs.read_array(relposes_key(fid), np.float64)).reshape(-1, RELPOSE_COLUMNS)
            if ctx.blobs.exists(init_poses_key(fid)):
                init = np.array(ctx.blobs.read_array(init_poses_key(fid), np.float64)).reshape(-1, INITPOSE_COLUMNS)
            inputs.append(VideoProblemInput(video, ctx.repo.list_trails(fid), frame_offset, relposes, init))
            if ctx.blobs.exists(tracks_key(fid)):
                slices.append(TrackSlice(tracks_key(fid), frame_offset, track_offset))
            frame_offset += int(video.frame_count or 0)
            track_offset += int(video.track_count)
        options = dict(ctx.settings.solver_options)
        sigmas = [s for s in (track_sigma_rad(ctx, v.video) for v in inputs) if s is not None]
        if sigmas:  # one value per problem: the coarsest video decides
            options.setdefault("track_sigma_rad", max(sigmas))
        if "keyframe_stride" not in options:
            lengths = [track_lengths(ctx, s.key) for s in slices]
            options["keyframe_stride"] = keyframe_stride(ctx, np.concatenate(lengths) if lengths else [])
        built = build_problem(
            inputs,
            ctx.repo.list_features(),
            [a for fid in revisions for a in ctx.repo.list_annotations(file_id=fid)],
            [o for fid in revisions for o in ctx.repo.list_camera_observations(fid)],
            ctx.repo.list_scale_observations(),
            tracks_file="tracks.bin" if slices else None,
            options=options,
        )
        if ctx.settings.warm_start and options.get("warm_start", True):
            self._warm_start(built.problem, [v.video.solve_id for v in inputs])
        return built, slices, revisions

    def _warm_start(self, problem: dict[str, Any], solve_ids: list[str | None]) -> None:
        """Seed a re-solve with the previous engine solution.

        Only when all videos of this solve were last solved together (one common solve): results
        of separate solves live in unrelated world frames and would be a misleading start.
        """
        previous = set(solve_ids)
        if len(previous) != 1 or None in previous:
            return
        key = f"{solve_prefix(str(solve_ids[0]))}/solution.json"
        try:
            if not self.ctx.blobs.exists(key):
                return
            solution = json.loads(self.ctx.blobs.read_bytes(key))
            validate_solution(solution, require_world=True)
            if solution.get("status") == "failed":
                return
        except (OSError, ValueError):
            log.warning("previous solution %s is unreadable; solving cold", key)
            return
        warm = apply_warm_start(problem, solution)
        log.info("warm start from solve %s: %d of %d trails", solve_ids[0], warm, len(problem["trails"]))


class RunSolve:
    """Job handler for kind ``solve``."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.use_cases = SolveUseCases(ctx)

    def _publish(self, solve: Solve, persist: bool = True) -> None:
        self.ctx.hub.set_solve(dataclasses.replace(solve))
        if persist:
            self.ctx.repo.save_solve(solve)

    def __call__(self, job: JobContext) -> None:
        ctx = self.ctx
        solve = ctx.repo.get_solve(job.job.ref_id)
        if solve is None:
            raise JobCancelledError()
        solve = dataclasses.replace(solve, status="running", stage="build", fraction=0.0, error=None)
        self._publish(solve)
        try:
            summary = self._run(job, solve)
        except (JobInterruptedError, KeyboardInterrupt, SystemExit):
            self._publish(dataclasses.replace(solve, status="queued", stage="queued", fraction=0.0))
            raise
        except Exception as exc:
            self._publish(dataclasses.replace(solve, status="failed", error=str(exc) or exc.__class__.__name__))
            raise
        self._publish(dataclasses.replace(solve, status="done", stage="done", fraction=1.0, summary=summary))
        self._prune()

    def _prune(self) -> None:
        """Delete the working directories of old solves; they would otherwise grow without bound.

        Kept: the newest ``keep_solves`` and every solve a video's current solution comes from
        (the next solve is warm-started from it). The ``Solve`` records themselves stay.
        """
        ctx = self.ctx
        try:
            ids = ctx.repo.list_solve_ids()
            keep = set(ids[-ctx.settings.keep_solves :]) | {v.solve_id for v in ctx.repo.list_videos() if v.solve_id}
            for solve_id in ids:
                if solve_id not in keep:
                    ctx.blobs.delete_prefix(solve_prefix(solve_id))
        except Exception:  # housekeeping must never fail a solve
            log.exception("pruning old solve directories failed")

    def _run(self, job: JobContext, solve: Solve) -> dict[str, Any]:
        ctx = self.ctx
        built, slices, revisions = self.use_cases.build(solve.file_ids)
        if not built.problem["trails"]:
            raise RuntimeError("nothing to solve: none of the videos has trails")
        prefix = solve_prefix(solve.solve_id)
        ctx.blobs.write_bytes(
            f"{prefix}/refs.json",
            json.dumps({k: dataclasses.asdict(v) for k, v in built.factor_refs.items()}).encode(),
        )

        def on_progress(stage: str, fraction: float, message: str) -> None:
            solve.stage, solve.fraction = stage, min(max(float(fraction), 0.0), 1.0)
            self._publish(solve, persist=False)

        job.check()
        solution = ctx.solver.solve(built.problem, slices, prefix, on_progress)
        validate_solution(solution, require_world=True)
        summary = {"status": solution["status"], **solution.get("summary", {})}
        summary["gauge_notes"] = solution.get("gauge_notes", [])
        if solution["status"] == "failed":
            raise RuntimeError(f"engine reported failure: {summary.get('message', 'no message')}")
        for fid, revision in revisions.items():
            if ctx.repo.get_video(fid) is None:
                continue
            doc = video_solution_from_engine(fid, solve.solve_id, revision, solution, built.factor_refs)
            ctx.blobs.write_bytes(solution_key(fid), json.dumps(doc).encode())
            ctx.repo.update_video(fid, solve_id=solve.solve_id, solution_revision=revision)
        return summary
