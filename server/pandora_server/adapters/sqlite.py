"""SQLite (WAL) adapters: ``SqliteRepository`` and ``SqliteJobQueue`` sharing one database file."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypeVar

from pandora_server.domain.entities import (
    Annotation,
    CameraObservation,
    Feature,
    Job,
    NotFoundError,
    ScaleObservation,
    Solve,
    Trail,
    Video,
    parse_frame_id,
)

T = TypeVar("T")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (file_id TEXT PRIMARY KEY, seq INTEGER, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trails (
    trail_id TEXT PRIMARY KEY, file_id TEXT NOT NULL, start_index INTEGER NOT NULL, end_index INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS trails_file ON trails(file_id, start_index);
CREATE TABLE IF NOT EXISTS objects (object_id TEXT PRIMARY KEY, seq INTEGER);
CREATE TABLE IF NOT EXISTS features (feature_id TEXT PRIMARY KEY, object_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS annotations (
    annotation_id TEXT PRIMARY KEY, seq INTEGER, object_id TEXT NOT NULL, feature_id TEXT NOT NULL,
    file_id TEXT NOT NULL, frame_index INTEGER NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS annotations_file ON annotations(file_id, frame_index);
CREATE TABLE IF NOT EXISTS camera_observations (
    observation_id TEXT PRIMARY KEY, seq INTEGER, file_id TEXT NOT NULL, frame_index INTEGER NOT NULL,
    data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scale_observations (
    observation_id TEXT PRIMARY KEY, seq INTEGER, object_a_id TEXT NOT NULL, object_b_id TEXT NOT NULL,
    data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS solves (solve_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    job_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref_id TEXT NOT NULL,
    status TEXT NOT NULL, state TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, job_id);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


def _load(cls: type[T], data: str) -> T:
    raw = json.loads(data)
    names = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: v for k, v in raw.items() if k in names})


def _dump(entity: Any) -> str:
    return json.dumps(dataclasses.asdict(entity), separators=(",", ":"))


class Database:
    """One serialised connection; ``path`` may be ``:memory:``."""

    def __init__(self, path: str | Path) -> None:
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(_SCHEMA)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def change(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.lock:
            return self.conn.execute(sql, params).rowcount

    def next_seq(self) -> int:
        with self.lock:
            self.conn.execute(
                "INSERT INTO counters(name, value) VALUES('seq', 1) ON CONFLICT(name) DO UPDATE SET value = value + 1"
            )
            return int(self.conn.execute("SELECT value FROM counters WHERE name='seq'").fetchone()[0])

    def close(self) -> None:
        with self.lock:
            self.conn.close()


class SqliteRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # --- videos ------------------------------------------------------------------------------
    def add_video(self, video: Video) -> None:
        self.db.change(
            "INSERT INTO videos(file_id, seq, data) VALUES(?,?,?)",
            (video.file_id, self.db.next_seq(), _dump(video)),
        )

    def get_video(self, file_id: str) -> Video | None:
        rows = self.db.execute("SELECT data FROM videos WHERE file_id=?", (file_id,))
        return _load(Video, rows[0][0]) if rows else None

    def list_videos(self) -> list[Video]:
        return [_load(Video, r[0]) for r in self.db.execute("SELECT data FROM videos ORDER BY seq")]

    def update_video(self, file_id: str, **fields: Any) -> Video:
        with self.db.lock:
            video = self.get_video(file_id)
            if video is None:
                raise NotFoundError(f"video '{file_id}' not found")
            video = dataclasses.replace(video, **fields)
            self.db.change("UPDATE videos SET data=? WHERE file_id=?", (_dump(video), file_id))
            return video

    def delete_video(self, file_id: str) -> None:
        with self.db.lock:
            for table in ("videos", "trails", "annotations", "camera_observations"):
                self.db.change(f"DELETE FROM {table} WHERE file_id=?", (file_id,))

    def bump_revision(self, file_ids: Sequence[str] | None) -> None:
        with self.db.lock:
            ids = [v.file_id for v in self.list_videos()] if file_ids is None else list(dict.fromkeys(file_ids))
            for fid in ids:
                video = self.get_video(fid)
                if video is not None:
                    self.update_video(fid, revision=video.revision + 1)

    # --- trails ------------------------------------------------------------------------------
    def replace_trails(self, file_id: str, trails: Sequence[Trail]) -> None:
        with self.db.lock:
            self.db.change("DELETE FROM trails WHERE file_id=?", (file_id,))
            self.db.conn.executemany(
                "INSERT INTO trails(trail_id, file_id, start_index, end_index) VALUES(?,?,?,?)",
                [(t.trail_id, t.file_id, t.start_index, t.end_index) for t in trails],
            )

    def list_trails(self, file_id: str) -> list[Trail]:
        rows = self.db.execute(
            "SELECT trail_id, file_id, start_index, end_index FROM trails WHERE file_id=? ORDER BY start_index",
            (file_id,),
        )
        return [Trail(*r) for r in rows]

    # --- objects / features / annotations ----------------------------------------------------
    def ensure_object(self, object_id: str) -> bool:
        with self.db.lock:
            if self.db.execute("SELECT 1 FROM objects WHERE object_id=?", (object_id,)):
                return False
            self.db.change("INSERT INTO objects(object_id, seq) VALUES(?,?)", (object_id, self.db.next_seq()))
            return True

    def list_objects(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT object_id FROM objects ORDER BY seq")]

    def delete_object(self, object_id: str) -> bool:
        with self.db.lock:
            n = self.db.change("DELETE FROM objects WHERE object_id=?", (object_id,))
            self.db.change("DELETE FROM features WHERE object_id=?", (object_id,))
            self.db.change("DELETE FROM annotations WHERE object_id=?", (object_id,))
            self.db.change(
                "DELETE FROM scale_observations WHERE object_a_id=? OR object_b_id=?", (object_id, object_id)
            )
            return n > 0

    def add_feature(self, feature: Feature) -> None:
        self.db.change(
            "INSERT INTO features(feature_id, object_id, data) VALUES(?,?,?)",
            (feature.feature_id, feature.object_id, _dump(feature)),
        )

    def get_feature(self, feature_id: str) -> Feature | None:
        rows = self.db.execute("SELECT data FROM features WHERE feature_id=?", (feature_id,))
        return _load(Feature, rows[0][0]) if rows else None

    def list_features(self) -> list[Feature]:
        return [_load(Feature, r[0]) for r in self.db.execute("SELECT data FROM features ORDER BY rowid")]

    def add_annotation(self, annotation: Annotation) -> None:
        a = annotation
        self.db.change(
            "INSERT INTO annotations(annotation_id, seq, object_id, feature_id, file_id, frame_index, data) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                a.annotation_id,
                self.db.next_seq(),
                a.object_id,
                a.feature_id,
                a.file_id,
                a.frame_index,
                _dump(a),
            ),
        )

    def get_annotation(self, annotation_id: str) -> Annotation | None:
        rows = self.db.execute("SELECT data FROM annotations WHERE annotation_id=?", (annotation_id,))
        return _load(Annotation, rows[0][0]) if rows else None

    def list_annotations(
        self, file_id: str | None = None, frame_id: str | None = None, object_id: str | None = None
    ) -> list[Annotation]:
        where: list[str] = ["1=1"]
        params: list[Any] = []
        if file_id is not None:
            where.append("file_id=?")
            params.append(file_id)
        if frame_id is not None:
            fid, index = parse_frame_id(frame_id)
            where.append("file_id=? AND frame_index=?")
            params += [fid, index]
        if object_id is not None:
            where.append("object_id=?")
            params.append(object_id)
        rows = self.db.execute(f"SELECT data FROM annotations WHERE {' AND '.join(where)} ORDER BY seq", params)
        return [_load(Annotation, r[0]) for r in rows]

    def delete_annotation(self, annotation_id: str) -> bool:
        return self.db.change("DELETE FROM annotations WHERE annotation_id=?", (annotation_id,)) > 0

    # --- observations ------------------------------------------------------------------------
    def add_camera_observation(self, obs: CameraObservation) -> None:
        self.db.change(
            "INSERT INTO camera_observations(observation_id, seq, file_id, frame_index, data) VALUES(?,?,?,?,?)",
            (obs.observation_id, self.db.next_seq(), obs.file_id, obs.frame_index, _dump(obs)),
        )

    def get_camera_observation(self, observation_id: str) -> CameraObservation | None:
        rows = self.db.execute("SELECT data FROM camera_observations WHERE observation_id=?", (observation_id,))
        return _load(CameraObservation, rows[0][0]) if rows else None

    def list_camera_observations(self, file_id: str | None = None) -> list[CameraObservation]:
        if file_id is None:
            rows = self.db.execute("SELECT data FROM camera_observations ORDER BY seq")
        else:
            rows = self.db.execute("SELECT data FROM camera_observations WHERE file_id=? ORDER BY seq", (file_id,))
        return [_load(CameraObservation, r[0]) for r in rows]

    def delete_camera_observation(self, observation_id: str) -> bool:
        return self.db.change("DELETE FROM camera_observations WHERE observation_id=?", (observation_id,)) > 0

    def add_scale_observation(self, obs: ScaleObservation) -> None:
        self.db.change(
            "INSERT INTO scale_observations(observation_id, seq, object_a_id, object_b_id, data) VALUES(?,?,?,?,?)",
            (obs.observation_id, self.db.next_seq(), obs.object_a_id, obs.object_b_id, _dump(obs)),
        )

    def get_scale_observation(self, observation_id: str) -> ScaleObservation | None:
        rows = self.db.execute("SELECT data FROM scale_observations WHERE observation_id=?", (observation_id,))
        return _load(ScaleObservation, rows[0][0]) if rows else None

    def list_scale_observations(self) -> list[ScaleObservation]:
        return [
            _load(ScaleObservation, r[0]) for r in self.db.execute("SELECT data FROM scale_observations ORDER BY seq")
        ]

    def delete_scale_observation(self, observation_id: str) -> bool:
        return self.db.change("DELETE FROM scale_observations WHERE observation_id=?", (observation_id,)) > 0

    # --- solves ------------------------------------------------------------------------------
    def save_solve(self, solve: Solve) -> None:
        self.db.change(
            "INSERT INTO solves(solve_id, data) VALUES(?,?) ON CONFLICT(solve_id) DO UPDATE SET data=excluded.data",
            (solve.solve_id, _dump(solve)),
        )

    def get_solve(self, solve_id: str) -> Solve | None:
        rows = self.db.execute("SELECT data FROM solves WHERE solve_id=?", (solve_id,))
        return _load(Solve, rows[0][0]) if rows else None

    def list_solve_ids(self) -> list[str]:
        return [str(r[0]) for r in self.db.execute("SELECT solve_id FROM solves ORDER BY rowid")]


class SqliteJobQueue:
    def __init__(self, db: Database) -> None:
        self.db = db

    def enqueue(self, kind: str, ref_id: str) -> Job:
        with self.db.lock:
            cur = self.db.conn.execute("INSERT INTO jobs(kind, ref_id, status) VALUES(?,?,'queued')", (kind, ref_id))
            return Job(int(cur.lastrowid or 0), kind, ref_id)

    def claim_next(self) -> Job | None:
        with self.db.lock:
            rows = self.db.execute(
                "SELECT job_id, kind, ref_id, state FROM jobs WHERE status='queued' ORDER BY job_id LIMIT 1"
            )
            if not rows:
                return None
            job_id, kind, ref_id, state = rows[0]
            self.db.change("UPDATE jobs SET status='running' WHERE job_id=?", (job_id,))
            return Job(job_id, kind, ref_id, "running", json.loads(state))

    def save_state(self, job_id: int, state: dict[str, Any]) -> None:
        self.db.change("UPDATE jobs SET state=? WHERE job_id=?", (json.dumps(state), job_id))

    def finish(self, job_id: int, status: str) -> None:
        self.db.change("UPDATE jobs SET status=? WHERE job_id=? AND status!='cancelled'", (status, job_id))

    def requeue_running(self) -> int:
        return self.db.change("UPDATE jobs SET status='queued' WHERE status='running'")

    def cancel(self, kind: str, ref_id: str) -> None:
        self.db.change(
            "UPDATE jobs SET status='cancelled' WHERE kind=? AND ref_id=? AND status IN ('queued','running')",
            (kind, ref_id),
        )

    def is_cancelled(self, job_id: int) -> bool:
        rows = self.db.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,))
        return not rows or rows[0][0] == "cancelled"
