# Pandora ToolBox — server

HTTP API, storage, background processing (frame extraction, feature tracking, trail cutting) and
orchestration of the estimation engine. Spec: `docs/issues/2-server.md`, `docs/ARCHITECTURE.md` §4–6,
`contracts/README.md` (binding).

Python 3.12 · FastAPI · SQLite (WAL) · OpenCV + NumPy · ffmpeg/ffprobe on `PATH`.

## Run

```sh
cd server
uv sync                                   # creates .venv (Python 3.12) with all dependencies
PANDORA_DATA_DIR=/tmp/pandora-data uv run python -m pandora_server      # http://0.0.0.0:8080
# or: uv run uvicorn pandora_server.main:app --host 0.0.0.0 --port 8080
```

API under `/api/v1` (interactive docs at `/api/v1/docs`), health at `/healthz` and `/api/v1/healthz`.
Uploads: one streamed `PUT …/content`, or resumable chunks `PUT …/content/chunks?offset=` (what the
UI uses for large files); neither is buffered in memory and there is no size limit other than the
free space on the volume (checked up front, HTTP 507).

| Variable | Default | Meaning |
|---|---|---|
| `PANDORA_DATA_DIR` | `/data` | volume: SQLite file, uploads, thumbnails, tracks, frame cache, solves |
| `PANDORA_API_TOKEN` | unset → auth off | bearer token (`Authorization: Bearer …` or `?access_token=…`) |
| `PANDORA_ENGINE_BIN` | `pandora-engine` | engine executable; `fake` selects the built-in `FakeSolver` (no optimisation) |
| `PANDORA_UI_DIR` | unset | if it exists: served as static files at `/` with SPA fallback |
| `PANDORA_FRAME_CACHE_BYTES` | 268435456 | size bound of the on-demand full-frame LRU cache |
| `PANDORA_TRACK_MAX_WIDTH` | 1920 | frames are downscaled to at most this width for tracking |
| `PANDORA_CHECKPOINT_FRAMES` | 200 | tracking checkpoint cadence (frames) |
| `PANDORA_ENGINE_TIMEOUT_S` | 21600 | kill an engine run after this long |
| `PANDORA_CONTRACTS_DIR` | `../contracts` if present | where `solution.schema.json` is looked up (engine output is validated against it when it exists; the image sets `/app/contracts`) |
| `PANDORA_KEYFRAME_STRIDE` | `auto` | engine `keyframe_stride` for init and solve: `auto` chooses it from the track lengths (`domain/problem_builder.choose_keyframe_stride`), a number forces it (`0` = every frame is a keyframe) |
| `PANDORA_KEYFRAME_BUDGET` | `8e6` | `auto` keeps the sum of squared track lengths, divided by stride², below this |
| `PANDORA_WARM_START` | `1` | `0`: never seed a re-solve with the previous solution |
| `PANDORA_KEEP_SOLVES` | `10` | newest solve directories kept under `solves/` (plus those videos refer to) |
| `PANDORA_GIT_SHA` | unset | version stamp reported by `/healthz` (the image sets it from the build argument `GIT_SHA`) |
| `PANDORA_HOST`, `PANDORA_PORT`, `PANDORA_LOG_LEVEL` | `0.0.0.0`, `8080`, `INFO` | `python -m pandora_server` only |

## Test and lint

```sh
uv run pytest            # needs ffmpeg/ffprobe; tests/test_real_engine.py runs when an engine binary is found
                         # (PANDORA_ENGINE_BIN, ../engine/build/pandora-engine or PATH), else it is skipped
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run lint-imports      # domain/ purity and layering contracts
```

Database backup while running: `uv run python -m pandora_server.tools.backup /path/copy.sqlite`.

Regenerate contract files owned by the server (tests fail when they are stale):

```sh
uv run python -m pandora_server.tools.export_openapi          # → contracts/openapi.yaml
uv run python -m pandora_server.tools.gen_camera_fixtures     # → contracts/fixtures/camera_models/
UPDATE_GOLDEN=1 uv run pytest tests/test_problem_builder.py   # → tests/golden/problem_small.json
```

## Layout (ports and adapters)

```
pandora_server/
  domain/     pure: entities, camera_models/ (registry), motion.py and annotation_types.py (registries),
              relative_pose.py (RANSAC on bearings), trail_cutting.py, tracks.py (tracks.bin codec),
              problem_builder.py, solution.py, pose_export.py (JSON + Blender script), geometry.py
  ports/      Repository, JobQueue, BlobStore, FrameSource, Tracker, Solver, Clock
  app/        use-cases (videos.py, annotations.py, solving.py), processing.py (the pipeline job),
              jobs.py (one-at-a-time runner), context.py
  adapters/   sqlite.py, volume.py, ffmpeg.py, opencv_tracker.py, engine.py, memory.py (fakes)
  api/        routers, schemas, SSE helpers, auth
  main.py     wiring + ASGI app (`pandora_server.main:app`)
  tools/      export_openapi.py, gen_camera_fixtures.py
tests/        synth.py renders a textured box through any camera model (ground-truth motion)
```

`domain/` may not import FastAPI, sqlite3, cv2, subprocess or any outer layer; `app/` may not import
adapters. Both rules are import-linter contracts in `pyproject.toml`.

Adding a camera model: one module in `domain/camera_models/`, its import in that package's `__init__`,
fixture rows and tests. Adding an annotation type: one class in `domain/annotation_types.py` (+ its
geometry schema in `api/schemas.py` if the UI should see it typed). The API enumerations follow the registries.

## Processing pipeline

One background job per upload, one job at a time, persisted in SQLite (`jobs` table) with checkpoints:

1. **probe** — ffprobe; `equirect_360` uploads must be 2:1.
2. **decode + track** — a single ffmpeg process pipes downscaled YUV frames; each frame's thumbnail is
   written as it passes, its luma plane goes to the tracker. Tracker: one random, well-textured point per
   empty grid cell, template matching (normalised cross-correlation, sub-pixel), frame-to-frame relative
   pose by RANSAC on bearings (8-point essential + rotation-only model, non-linear polish) to reject
   outliers, reseeding. Bearings are computed with the full-resolution camera model. Search radius and
   template refresh come from `velocity` (`domain/motion.py`). Nothing but the tracker's working set is
   kept in memory; records are appended to a file. Checkpoint every `PANDORA_CHECKPOINT_FRAMES` frames.
3. **cut** — `cut_trails` over the per-frame statistics; tracks are split so that none spans two trails;
   `tracks.bin` is written in the engine's layout.
4. **init** — `pandora-engine init` per trail (frame indices are video-local here). If the engine fails
   on a trail the poses are dead-reckoned from the relative poses instead (logged); if the binary cannot
   be run at all the video fails.

After a restart the job continues from its last checkpoint: tracking resumes 15 frames before the
checkpointed frame with fresh tracks, so old and new tracks overlap and the restart does not cut the trail.

Full frames are extracted on demand (`ffmpeg -ss` accurate seek) into `cache/frames/` (LRU by mtime).

## Data directory

```
pandora.sqlite                         metadata, annotations, observations, jobs, solves
videos/{file_id}/source.*              upload
videos/{file_id}/thumbs/{n}.jpg
videos/{file_id}/tracks.bin            engine layout, video-local frame indices
videos/{file_id}/framestats.f64        per-frame tracking statistics (debugging)
videos/{file_id}/relposes.f64, init_poses.f64, init/{trail}/…, solution.json
cache/frames/{file_id}/{n}.jpg         LRU, safe to delete
videos/{file_id}/upload.part           a chunked upload in progress
solves/{solve_id}/problem.json, solution.json, refs.json, engine.stderr.log    (old ones are pruned)
```

## Known limits

- Frame index ↔ time assumes a constant frame rate (`index / fps`); variable-frame-rate uploads may be
  off by a frame between thumbnails/tracks and on-demand full frames.
- The relative-pose solver is a linear 8-point method: it is degenerate for purely planar scenes.
- The test client buffers streamed responses, so SSE tests assert on complete streams.
