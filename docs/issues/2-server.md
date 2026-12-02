Design reference: `docs/ARCHITECTURE.md` (on branch `claude/stoic-bell-32e68n` until merged to `main`). Conventions in §4 (units, frames, pose naming, pixel coordinates) are binding.

## Goal

The Pandora ToolBox server: HTTP API, storage, background processing (frame extraction, feature tracking, trail cutting) and orchestration of the estimation engine. Business logic is independent of HTTP, disk, ffmpeg and the engine binary, so it can be tested with in-memory fakes.

## Stack

Python 3.12, FastAPI, SQLite (WAL), OpenCV + NumPy, ffmpeg/ffprobe. Lives in `server/`.

## Structure (ports and adapters)

- `api/` — routers only: parse, call one use-case, serialise
- `app/` — use-cases and the job runner
- `domain/` — pure Python: entities, camera models, trail cutting, engine-problem building, pose export. Must not import FastAPI, sqlite3, cv2 or subprocess (enforced with import-linter)
- `ports/` — `Repository`, `BlobStore`, `FrameSource`, `Tracker`, `Solver`, `JobQueue`, `Clock`
- `adapters/` — SQLite, volume file store, ffmpeg, OpenCV tracker, engine subprocess; plus in-memory fakes

## API

This issue owns `contracts/openapi.yaml` (versioned under `/api/v1`). Write it first so the UI can generate its client.

Specified endpoints:

- [ ] `upload_video_file(file_id, file_content, camera_model_type, camera_model_params, motion_type, velocity)` → `POST /videos` (metadata) + `PUT /videos/{file_id}/content` (streamed to disk, never buffered in memory). Processing starts in the background when the content is complete
- [ ] `get_processing_progress(file_id)` → SSE, an event every 5 s with stage, fraction and expected time remaining
- [ ] `get_thumbnails(file_id)` → SSE; replays frames already available, then streams new ones while processing. Thumbnail images are served from immutable, cacheable URLs
- [ ] `get_frame(frame_id)` → full-resolution frame
- [ ] `add_annotation(object_id, annotation_type, annotation_params)` → stores the annotation; creates the object when the id is unknown. `annotation_params` carries `frame_id`, pixel coordinates, geometry w.r.t. the object, optional `feature_id`
- [ ] `add_camera_observation(frame_id, position / tilt / yaw + accuracy)` → each component optional
- [ ] `add_scale_observation(object_a_id, object_a_offset, object_b_id, object_b_offset, distance_a_b)`

Additions needed for a usable tool:

- [ ] List / get / delete for videos, objects, annotations, observations
- [ ] `GET /videos/{file_id}/trails`
- [ ] `POST /solves`, `GET /solves/{id}` (+ SSE progress), latest solution per video
- [ ] `GET /videos/{file_id}/poses?format=json|blender`
- [ ] `GET /capabilities` (camera models, motion types, velocities, annotation and observation types — merged with `pandora-engine capabilities`)
- [ ] `GET /healthz`
- [ ] Bearer-token auth from env `PANDORA_API_TOKEN`

Enumerations: camera models `equirect_360` (no params), `pinhole` (`cx, cy, f` in pixels); motion types `stable_level`, `stable_yaw`, `handheld`; velocity `slow`, `fast`, `timelapse`; annotation types `point_feature`, `edge_line`, `cylinder_silhouette`. Each is a registry (one class per entry), not an if/else chain.

## Processing pipeline

- [ ] **Probe** with ffprobe; reject 360° uploads that are not 2:1
- [ ] **Decode** with one ffmpeg process piping frames into the pipeline; write thumbnails as frames pass
- [ ] **Frames on demand:** `get_frame` extracts the requested frame and keeps it in a size-bounded LRU cache on the volume. Full frames are not stored eagerly (a 1 GB volume would not survive it). Behind the `FrameSource` port so an eager adapter can replace it
- [ ] **Feature tracking:** uniformly spread random points per frame, tracked by template matching; frame-to-frame relative pose (RANSAC on bearings, works for both camera models) to discard outliers; seed new points when tracks are lost. Parameters (search radius, template refresh) derive from `velocity`
- [ ] **Trail cutting:** pure function over per-frame statistics — cut where most tracks are suddenly lost or the frame-to-frame pose failed
- [ ] **Trail initialisation:** call `pandora-engine init` per trail to get frame-in-trail poses relative to the central frame
- [ ] Tracks stored as a columnar binary file per video, in the layout the engine contract specifies
- [ ] Jobs persisted in SQLite with stage checkpoints: a machine restart resumes the job. One job at a time
- [ ] Progress estimate from measured throughput per stage

## Solving

- [ ] `domain` builds the engine problem (trails, tracks as bearings, annotations, observations, motion priors from `motion_type`/`velocity`) — a pure function with golden-file tests
- [ ] `EngineSubprocessSolver` runs the binary, forwards NDJSON progress, validates the solution against the schema, handles crash/timeout
- [ ] Revision counter bumped on every annotation/observation change; solutions record the revision they were computed from
- [ ] Problem + solution kept under `/data/solves/{id}/` for debugging

## Testing

- [ ] Unit tests for `domain` and `app` using only in-memory fakes (no ffmpeg, no disk, no engine)
- [ ] Camera models pass `contracts/fixtures/camera_models/`
- [ ] Tracker tests on synthetic image sequences with known motion (both camera models); trail-cutting tests on hand-built statistics
- [ ] Adapter tests against real ffmpeg / SQLite on a tiny generated clip
- [ ] API tests with FastAPI's test client, including the two SSE streams
- [ ] Contract test: the served OpenAPI document equals `contracts/openapi.yaml`
- [ ] A `FakeSolver` so the server is developed and tested without the engine binary

## Acceptance criteria

- Uploading a clip yields streaming thumbnails within seconds, progress events every 5 s, and trails when tracking completes.
- Killing the process mid-tracking and restarting resumes the job.
- `domain/` passes the import-linter contract.
- Adding a camera model or annotation type touches one new module + its registration + tests.
- CI job `server`: ruff, mypy, pytest.

## Depends on

Engine contract (`contracts/problem.schema.json`, `solution.schema.json`, owned by the engine issue). Develop against `FakeSolver` until the binary exists.


---
_Generated by [Claude Code](https://claude.ai/code)_
