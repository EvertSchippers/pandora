"""The video processing job: probe → decode + track → cut → init → ready.

The job is resumable: its stage and intra-stage checkpoints live in the job's persisted state.
Frames are streamed; nothing but the tracker's working set is held in memory.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from pandora_server.app.context import (
    AppContext,
    init_poses_key,
    keyframe_stride,
    relposes_key,
    thumb_key,
    track_lengths,
    track_sigma_rad,
    tracks_key,
    video_prefix,
)
from pandora_server.app.jobs import JobCancelledError, JobContext, JobInterruptedError
from pandora_server.domain import tracks as trk
from pandora_server.domain.camera_models import CAMERA_MODELS, create_camera_model
from pandora_server.domain.entities import Progress, Trail, Video, VideoInfo, make_trail_id, parse_frame_id
from pandora_server.domain.geometry import Pose, chain_relative_poses, quat_to_rot, rot_to_quat
from pandora_server.domain.motion import VELOCITIES
from pandora_server.domain.problem_builder import INITPOSE_COLUMNS, RELPOSE_COLUMNS, build_init_problem
from pandora_server.domain.solution import validate_solution
from pandora_server.domain.trail_cutting import FrameStat, cut_trails
from pandora_server.ports import FrameTracks, SolverError, SolverUnavailableError, TrackSlice

log = logging.getLogger(__name__)

# overall-progress weights of the stages
W_PROBE, W_TRACK, W_CUT, W_INIT = 0.02, 0.80, 0.03, 0.15

# per-frame statistics file: one float64 row per frame
STAT_COLUMNS = 14  # index, tracked, survived, pose_ok, qw,qx,qy,qz, tx,ty,tz, alive, record_offset, next_track_id


def partial_key(file_id: str) -> str:
    return f"videos/{file_id}/tracks.partial"


def stats_key(file_id: str) -> str:
    return f"videos/{file_id}/framestats.f64"


def _stat_row(ft: FrameTracks, record_offset: int, next_track_id: int) -> np.ndarray:
    s = ft.stat
    return np.array(
        [
            s.index,
            s.tracked,
            s.survived,
            float(s.pose_ok),
            *ft.rel_q,
            *ft.rel_t,
            len(ft.track_ids),
            record_offset,
            next_track_id,
        ],
        dtype=np.float64,
    )


class ProcessVideo:
    """Job handler for kind ``process``."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # ------------------------------------------------------------------------------------------
    def __call__(self, job: JobContext) -> None:
        ctx, file_id = self.ctx, job.job.ref_id
        video = ctx.repo.get_video(file_id)
        if video is None or video.source_key is None:
            raise JobCancelledError()
        try:
            self._run(job, video)
        except (JobInterruptedError, KeyboardInterrupt, SystemExit):
            raise
        except JobCancelledError:
            ctx.blobs.delete_prefix(video_prefix(file_id))
            ctx.hub.clear_progress(file_id)
            raise
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            if ctx.repo.get_video(file_id) is not None:
                ctx.repo.update_video(file_id, status="failed", error=message, thumbnails_complete=True)
            ctx.hub.set_progress(file_id, Progress("failed", 1.0, None, message))
            raise

    def _progress(self, file_id: str, stage: str, fraction: float, eta: float | None, message: str) -> None:
        self.ctx.hub.set_progress(file_id, Progress(stage, min(max(fraction, 0.0), 1.0), eta, message))

    def _run(self, job: JobContext, video: Video) -> None:
        ctx, file_id = self.ctx, video.file_id
        state = job.state
        stage = state.get("stage", "probe")
        assert video.source_key is not None

        if stage == "probe":
            self._progress(file_id, "probe", 0.0, None, "probing the video file")
            info = ctx.frames.probe(video.source_key)
            CAMERA_MODELS.get(video.camera_model_type).validate_frame_size(info.width, info.height)
            video = ctx.repo.update_video(
                file_id, width=info.width, height=info.height, fps=info.fps, frame_count=info.frame_count
            )
            state.update(stage="track", frames_done=0)
            job.save()
            stage = "track"
        assert video.width is not None and video.height is not None and video.fps is not None
        info = VideoInfo(video.width, video.height, video.fps, video.frame_count)

        if stage == "track":
            self._track(job, video, info)
            state.update(stage="cut")
            job.save()
            stage = "cut"
            video = ctx.repo.get_video(file_id) or video

        if stage == "cut":
            job.check()
            self._progress(file_id, "cut", W_PROBE + W_TRACK, None, "cutting trails")
            self._cut(video)
            state.update(stage="init", init_done=[])
            job.save()
            ctx.blobs.delete(partial_key(file_id))
            stage = "init"
            video = ctx.repo.get_video(file_id) or video

        if stage == "init":
            self._init(job, video)
            state.update(stage="done")
            job.save()

        ctx.repo.update_video(file_id, status="ready", error=None)
        self._progress(file_id, "done", 1.0, 0.0, "ready")

    # --- decode + track ---------------------------------------------------------------------------
    def _track(self, job: JobContext, video: Video, info: VideoInfo) -> None:
        ctx, file_id, state = self.ctx, video.file_id, job.state
        assert video.source_key is not None
        blobs = ctx.blobs
        camera = create_camera_model(video.camera_model_type, video.camera_model_params, info.width, info.height)
        params = VELOCITIES.get(video.velocity).tracker

        done = int(state.get("frames_done", 0))
        old_rows = np.empty((0, STAT_COLUMNS))
        old_records = np.empty(0, dtype=trk.RECORD_DTYPE)
        start = 0
        first_track_id = 0
        n_records = 0
        if done > 0 and blobs.exists(stats_key(file_id)) and blobs.exists(partial_key(file_id)):
            rows = np.array(blobs.read_array(stats_key(file_id), np.float64)).reshape(-1, STAT_COLUMNS)[:done]
            if len(rows) == done:
                # Re-track a short overlap so the new tracks share frames with the old ones;
                # otherwise the restart would force a trail cut.
                start = max(0, done - ctx.settings.resume_overlap_frames)
                first_track_id = int(rows[-1, 13])
                n_records = int(rows[start, 12])
                end_records = int(state.get("records_done", 0))
                old_records = np.array(blobs.read_array(partial_key(file_id), trk.RECORD_DTYPE)[n_records:end_records])
                old_rows = rows[start:]
                blobs.truncate(stats_key(file_id), start * STAT_COLUMNS * 8)
                blobs.truncate(partial_key(file_id), n_records * trk.RECORD_DTYPE.itemsize)
                log.info("video %s: resuming tracking at frame %d (re-tracking from %d)", file_id, done, start)
            else:
                done = 0
        if start == 0 and done == 0:
            blobs.truncate(stats_key(file_id), 0)
            blobs.truncate(partial_key(file_id), 0)
            old_rows = np.empty((0, STAT_COLUMNS))

        session = ctx.tracker.start(
            camera, ctx.frames.tracking_size(info), params, first_track_id, ctx.settings.tracker_seed + start
        )
        total = info.frame_count
        thumbs_from = video.frames_available
        frames_available = video.frames_available
        t0 = ctx.clock.now()
        processed = 0
        index = start - 1
        next_track_id = first_track_id
        self._progress(file_id, "decode", W_PROBE, None, "starting the decoder")

        rec_file = blobs.open_append(partial_key(file_id))
        stat_file = blobs.open_append(stats_key(file_id))
        decoder = ctx.frames.decode(video.source_key, info, start_index=start, thumbnails_from=thumbs_from)
        try:
            for frame in decoder:
                index = frame.index
                if frame.thumbnail_jpeg is not None and index >= thumbs_from:
                    blobs.write_bytes(thumb_key(file_id, index), frame.thumbnail_jpeg)
                frames_available = max(frames_available, index + 1)

                ft = session.process(index, frame.gray)
                records = trk.make_records(ft.track_ids, index, ft.bearings)
                if len(ft.track_ids):
                    next_track_id = max(next_track_id, int(ft.track_ids.max()) + 1)
                if index < done:
                    # overlap after a resume: keep the old statistics, merge old and new records
                    row = old_rows[index - start].copy()
                    old = old_records[old_records["frame_index"] == index]
                    records = np.concatenate([old, records])
                    row[11] = len(records)
                    row[12], row[13] = n_records, next_track_id
                else:
                    row = _stat_row(ft, n_records, next_track_id)
                rec_file.write(records.tobytes())
                stat_file.write(row.tobytes())
                n_records += len(records)
                processed += 1

                if index % 4 == 3:
                    ctx.repo.update_video(file_id, frames_available=frames_available)
                    elapsed = max(ctx.clock.now() - t0, 1e-6)
                    rate = processed / elapsed
                    if total:
                        remaining = max(total - index - 1, 0)
                        frac = W_PROBE + W_TRACK * min((index + 1) / total, 1.0)
                        eta: float | None = remaining / rate * (1.0 + (W_CUT + W_INIT) / W_TRACK)
                    else:
                        frac, eta = W_PROBE, None
                    self._progress(
                        file_id,
                        "track",
                        frac,
                        eta,
                        f"tracking frame {index + 1}/{total or '?'} ({rate:.1f} frames/s)",
                    )
                if index >= done and (index + 1) % ctx.settings.checkpoint_frames == 0:
                    rec_file.flush()
                    stat_file.flush()
                    ctx.repo.update_video(file_id, frames_available=frames_available)
                    state.update(frames_done=index + 1, records_done=n_records)
                    job.save()
                if index % 8 == 0:
                    job.check()
        finally:
            close = getattr(decoder, "close", None)
            if close is not None:
                close()
            rec_file.close()
            stat_file.close()

        n_frames = index + 1
        if n_frames <= 0:
            raise RuntimeError("no video frames could be decoded")
        if n_frames < done:
            raise RuntimeError("the decoder returned fewer frames than were already tracked")
        ctx.repo.update_video(file_id, frame_count=n_frames, frames_available=n_frames, thumbnails_complete=True)
        state.update(frames_done=n_frames, records_done=n_records)

    # --- cut --------------------------------------------------------------------------------------
    def _cut(self, video: Video) -> None:
        ctx, file_id = self.ctx, video.file_id
        blobs = ctx.blobs
        n = int(video.frame_count or 0)
        rows = np.array(blobs.read_array(stats_key(file_id), np.float64)).reshape(-1, STAT_COLUMNS)[:n]
        stats = [FrameStat(int(r[0]), int(r[1]), int(r[2]), bool(r[3] > 0.5)) for r in rows]
        ranges = cut_trails(stats)
        trails = [Trail(make_trail_id(file_id, k), file_id, a, b) for k, (a, b) in enumerate(ranges)]

        relposes = np.zeros((n, RELPOSE_COLUMNS))
        relposes[: len(rows), 0] = rows[:, 3]
        relposes[: len(rows), 1:8] = rows[:, 4:11]
        for t in trails:  # no relative pose across a trail boundary
            relposes[t.start_index, 0] = 0.0
        blobs.write_bytes(relposes_key(file_id), relposes.tobytes())

        records = blobs.read_array(partial_key(file_id), trk.RECORD_DTYPE)
        n_out, n_tracks = 0, 0
        with blobs.open_write(tracks_key(file_id)) as f:
            f.write(trk.header(0))
            for chunk in trk.split_by_trails(records, ranges):
                f.write(chunk.tobytes())
                n_out += len(chunk)
                n_tracks = int(chunk["track_id"].max()) + 1
            f.seek(0)
            f.write(trk.header(n_out))
        del records
        ctx.repo.replace_trails(file_id, trails)
        ctx.repo.update_video(file_id, track_count=n_tracks)

    # --- init -------------------------------------------------------------------------------------
    def _init(self, job: JobContext, video: Video) -> None:
        ctx, file_id, state = self.ctx, video.file_id, job.state
        blobs = ctx.blobs
        n = int(video.frame_count or 0)
        trails = ctx.repo.list_trails(file_id)
        relposes = np.array(blobs.read_array(relposes_key(file_id), np.float64)).reshape(-1, RELPOSE_COLUMNS)
        done: list[str] = list(state.get("init_done", []))
        if done and blobs.exists(init_poses_key(file_id)):
            poses = np.array(blobs.read_array(init_poses_key(file_id), np.float64)).reshape(-1, INITPOSE_COLUMNS)
        else:
            done = []
            poses = np.zeros((n, INITPOSE_COLUMNS))
        total_frames = max(sum(t.frame_count for t in trails), 1)
        frames_done = sum(t.frame_count for t in trails if t.trail_id in done)
        t0 = ctx.clock.now()
        run_frames = 0

        for k, trail in enumerate(trails):
            if trail.trail_id in done:
                continue
            job.check()
            base = W_PROBE + W_TRACK + W_CUT

            def report(_stage: str, fraction: float, message: str, k: int = k, trail: Trail = trail) -> None:
                frac = (frames_done + min(max(fraction, 0.0), 1.0) * trail.frame_count) / total_frames
                elapsed = ctx.clock.now() - t0
                eta = elapsed / run_frames * (total_frames - frames_done) if run_frames else None
                self._progress(
                    file_id,
                    "init",
                    base + W_INIT * frac,
                    eta,
                    f"initialising trail {k + 1}/{len(trails)} {message}".strip(),
                )

            report("init", 0.0, "")
            trail_poses = self._init_trail(trail, k, relposes, report)
            for i, pose in zip(range(trail.start_index, trail.end_index + 1), trail_poses, strict=True):
                poses[i, 0] = 1.0
                poses[i, 1:4] = pose.t
                poses[i, 4:8] = rot_to_quat(pose.r)
            blobs.write_bytes(init_poses_key(file_id), poses.tobytes())
            done.append(trail.trail_id)
            frames_done += trail.frame_count
            run_frames += trail.frame_count
            state.update(init_done=done)
            job.save()

    def _init_trail(self, trail: Trail, k: int, relposes: np.ndarray, report: Any) -> list[Pose]:
        ctx = self.ctx
        if trail.frame_count < 2:
            return [Pose()]
        options = dict(ctx.settings.solver_options)
        video = ctx.repo.get_video(trail.file_id)
        sigma = track_sigma_rad(ctx, video) if video is not None else None
        if sigma is not None:
            options.setdefault("track_sigma_rad", sigma)
        if "keyframe_stride" not in options:
            lengths = track_lengths(ctx, tracks_key(trail.file_id), trail.start_index, trail.end_index)
            options["keyframe_stride"] = keyframe_stride(ctx, lengths)
        problem = build_init_problem(trail, relposes, "tracks.bin", options)
        slices = [TrackSlice(tracks_key(trail.file_id), 0, 0, trail.start_index, trail.end_index)]
        try:
            solution = ctx.solver.init(problem, slices, f"videos/{trail.file_id}/init/{k}", report)
            validate_solution(solution, require_world=False)
            by_index = {parse_frame_id(f["id"])[1]: Pose.from_json(f["T_trail_frame"]) for f in solution["frames"]}
            if solution["status"] == "failed":
                raise SolverError(str(solution.get("summary", {}).get("message", "init failed")))
            missing = [i for i in range(trail.start_index, trail.end_index + 1) if i not in by_index]
            if missing:
                raise SolverError(f"init returned no pose for {len(missing)} frame(s)")
            return [by_index[i] for i in range(trail.start_index, trail.end_index + 1)]
        except SolverUnavailableError:
            raise
        except (SolverError, ValueError) as exc:
            # A trail the engine cannot initialise still gets usable poses: dead-reckon the
            # frame-to-frame relative poses (unit steps).
            log.warning("init of trail %s failed (%s); falling back to chained relative poses", trail.trail_id, exc)
            rel = {
                i - trail.start_index: (quat_to_rot(relposes[i, 1:5]), relposes[i, 5:8])
                for i in range(trail.start_index + 1, trail.end_index + 1)
                if relposes[i, 0] > 0.5
            }
            return chain_relative_poses(trail.frame_count, rel)
