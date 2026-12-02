# Pandora ToolBox — Architecture

Status: **implemented** — this is the design the four issues (UI, server, estimation engine,
launch) were built from. Where the implementation refined a detail, `contracts/README.md` is
authoritative for interfaces and the root `README.md` for deployment and operations; the
differences worth knowing are listed in §12.

## 1. Goal

Establish accurate camera poses for every frame of a video, by combining automatic feature
tracks with more accurate hand-made annotations and observations, so the video can be used to
indicate/triangulate positions in other tools (video + camera poses) or for augmented reality
in e.g. Blender.

## 2. Guiding principles

1. **Three deployables, one machine.** UI (static bundle), server (API + orchestration +
   tracking), engine (native executable). They only meet through versioned contracts.
2. **Contracts first.** Everything crossing a boundary is described in `contracts/` (OpenAPI for
   UI↔server, JSON Schema for server↔engine, numeric fixtures for camera models). Each side is
   built and tested against the contract, not against the other side.
3. **Business logic never imports I/O.** Server and UI both use a ports-and-adapters layout:
   a pure core that can be unit tested without HTTP, disk, ffmpeg, a browser or WebGL.
4. **The engine is a pure function**: `problem → solution`. No database, no network, no state.
   That makes it trivially testable, replaceable and benchmarkable.
5. **Open for extension.** New camera models, annotation types and observation types are added
   by registering one new unit (plus its tests) — never by editing a central `switch`.

## 3. System overview

```
┌──────────────── browser ────────────────┐
│ UI (TypeScript, React, three.js)        │
│  core/  pure state + use-cases          │
│  ui/    components (frame browser, 3D)  │
└───────────────┬─────────────────────────┘
                │ HTTPS: REST + SSE            contracts/openapi.yaml
┌───────────────▼─────────────────────────┐
│ Server (Python, FastAPI) — Fly machine  │
│  api/      thin HTTP routes             │
│  app/      use-cases, job orchestration │
│  domain/   entities, trail cutting,     │
│            problem building (pure)      │
│  ports/    interfaces                   │
│  adapters/ sqlite, fs, ffmpeg, opencv   │
│            tracker, engine subprocess   │
└──────┬──────────────────────┬───────────┘
       │ files + NDJSON       │
       │ contracts/problem    │ SQLite + files
┌──────▼───────────┐   ┌──────▼───────────┐
│ pandora-engine   │   │ Fly volume /data │
│ (C++20, g2o)     │   │ auto-extending   │
└──────────────────┘   └──────────────────┘
```

### Repository layout (monorepo)

```
contracts/   openapi.yaml, problem.schema.json, solution.schema.json, fixtures/
engine/      C++ estimation engine (CMake)
server/      Python package `pandora_server`
ui/          TypeScript app (Vite)
docs/        this document, ADRs
Dockerfile, fly.toml, .github/workflows/
```

### Technology choices

| Part | Choice | Why |
|---|---|---|
| UI | TypeScript, React, Vite, three.js, Zustand | Typed, large ecosystem; three.js for the 3D view |
| Server | Python 3.12, FastAPI, SQLite (WAL), OpenCV, ffmpeg | OpenAPI for free, OpenCV does the heavy lifting in native code, SQLite fits a single machine |
| Engine | C++20, g2o, Eigen, nlohmann/json, CMake | Fast sparse graph optimisation; g2o has SE3/Sim3 types and custom edges |
| Hosting | Fly.io, one machine, one auto-extending volume | As specified |

## 4. Conventions (binding for all parts)

- **Units:** metres, radians, seconds in every contract. The UI converts for display.
- **World frame:** right-handed, **Z up** (matches Blender).
- **Camera frame:** x right, y down, z forward (OpenCV convention).
- **Pose naming:** `T_a_b` transforms a point expressed in `b` into `a`. Serialised as
  `{ "t": [x,y,z], "q": [w,x,y,z] }`; a similarity adds `"s"`.
- **Pixel coordinates:** continuous, full-resolution, origin at the top-left corner of the
  top-left pixel, x right, y down. Sub-pixel values allowed.
- **Bearings:** unit vectors in the camera frame. All geometry downstream of the camera model
  works on bearings, so 360° and pinhole video share one code path.
- **IDs:** opaque strings. `file_id` and `object_id` are client-supplied; `frame_id` is
  server-issued (`{file_id}:{frame_index}`), clients must not parse it.

### Camera models

A camera model is `project(bearing) → pixel` and `unproject(pixel) → bearing`.

| `camera_model_type` | params | notes |
|---|---|---|
| `equirect_360` | none | 2:1 frame covering 360°×180° |
| `pinhole` | `cx, cy, f` (pixels) | no distortion in v1 |

Models are implemented in Python (server) and TypeScript (UI overlays). Both must pass the
shared numeric fixtures in `contracts/fixtures/camera_models/`. Adding a model (fisheye,
distorted pinhole) = one class per language + fixture rows.

### Motion metadata

| `motion_type` | meaning | effect |
|---|---|---|
| `stable_level` | levelled and smoothed, free yaw | strong roll/pitch-is-level prior |
| `stable_yaw` | levelled and stabilised, yaw may drift slowly | level prior + yaw random-walk prior |
| `handheld` | shaky, unknown orientation | no orientation prior |

| `velocity` | effect |
|---|---|
| `slow`, `fast`, `timelapse` | tracker search radius and template refresh rate; weight of the motion-smoothness prior (timelapse ≈ none) |

## 5. Domain model

```
Video ──< Frame >── Trail            Trail: contiguous run of frames with unbroken tracking
  │         │
  │         └──< TrackObservation >── Track      (bulk, stored in binary files)
  │
Object ──< Feature ──< Annotation >── Frame      hand-made
Frame  ──< CameraObservation                     position / tilt / yaw + accuracy, each optional
ScaleObservation (object A + offset, object B + offset, distance)
Solve ── Solution (poses per frame, objects, residuals), tagged with the input revision
```

- **Trail-in-world is a similarity (7 DoF).** A monocular trail has no absolute scale, so each
  trail carries `S_world_trail` (rotation, translation, scale); frames carry `T_trail_frame`.
  `T_world_frame = S_world_trail ∘ T_trail_frame`. Annotations and observations are what tie the
  trails together and fix scale.
- **Object / Feature / Annotation.** The public endpoint stays `add_annotation(object_id,
  annotation_type, annotation_params)`. Internally an annotation is *one sighting* (frame +
  pixels) of a *feature* (geometry in the object frame). `annotation_params` therefore contains
  `frame_id`, the pixel coordinates, the geometry, and an optional `feature_id` so the same
  feature can be sighted in several frames. Geometry components may be marked *free* (estimated)
  instead of given.
- **Revision counter.** Every mutation of annotations/observations bumps a revision. A solution
  records the revision it was computed from, so the UI can show "poses are stale".

### Annotation types (v1)

| type | geometry in object frame | sighting | residual (in bearing space) |
|---|---|---|---|
| `point_feature` | 3D offset | 1 pixel | angle between observed and predicted bearing |
| `edge_line` | 3D line (point + direction) | start/stop pixels | the viewing plane spanned by the two bearings must contain the line |
| `cylinder_silhouette` | axis origin + direction + radius | start/stop pixels | the viewing plane must be tangent to the cylinder |

## 6. Server

### Layers

- `api/` — FastAPI routers. Parse, call one use-case, serialise. No logic.
- `app/` — use-cases (`UploadVideo`, `AddAnnotation`, `RunSolve`, …) and the job runner.
- `domain/` — pure Python: entities, camera models, trail cutting, problem building, pose
  export. No imports of FastAPI, sqlite, cv2 or subprocess.
- `ports/` — `VideoRepository`, `BlobStore`, `FrameSource`, `Tracker`, `Solver`, `JobQueue`,
  `Clock`.
- `adapters/` — `SqliteRepository`, `VolumeBlobStore`, `FfmpegFrameSource`, `OpenCvTracker`,
  `EngineSubprocessSolver`, plus in-memory fakes used by tests.

### HTTP API (`/api/v1`, defined in `contracts/openapi.yaml`)

| Spec endpoint | HTTP |
|---|---|
| `upload_video_file` | `POST /videos` (metadata: `file_id`, camera model + params, motion type, velocity) then `PUT /videos/{file_id}/content` (streamed body, never buffered in memory). Processing starts when the content is complete. |
| `get_processing_progress` | `GET /videos/{file_id}/progress` — SSE, one event every 5 s: stage, fraction, expected seconds remaining |
| `get_thumbnails` | `GET /videos/{file_id}/thumbnails` — SSE, replays already-available frames then streams new ones while processing: `{frame_id, index, url}`. Images at `GET /thumbnails/{frame_id}` with immutable cache headers, so the browser cache is the client cache. |
| `get_frame` | `GET /frames/{frame_id}` — full-resolution image |
| `add_annotation` | `POST /objects/{object_id}/annotations` (creates the object when unknown) |
| `add_camera_observation` | `POST /frames/{frame_id}/camera-observations` |
| `add_scale_observation` | `POST /scale-observations` |

Additions needed to make the tool usable: list/get/delete for videos, objects, annotations and
observations; `GET /videos/{file_id}/trails`; `POST /solves` + `GET /solves/{id}` (+ SSE
progress); `GET /videos/{file_id}/poses?format=json|blender`; `GET /healthz`;
`GET /capabilities` (camera models, annotation types, observation types — the UI builds its
menus from this).

Access is protected with a single bearer token from a Fly secret (`PANDORA_API_TOKEN`).

### Processing pipeline (background job per video)

1. **Probe** — `ffprobe`: frame count, fps, resolution. Validates the 2:1 ratio for 360°.
2. **Decode** — one `ffmpeg` process pipes decoded frames to the pipeline. Thumbnails are written
   as they pass. Full frames are **not** stored eagerly: `get_frame` extracts on demand into a
   size-bounded LRU cache on the volume (`FrameSource` port; an eager adapter can replace it).
   This keeps a 1 GB volume viable.
3. **Track** — uniformly spread random points per frame; template matching to the next frame;
   frame-to-frame relative pose (RANSAC on bearings) to reject outliers; new points are seeded
   where tracks are lost or coverage drops.
4. **Cut** — pure function over per-frame statistics: cut where most tracks are lost at once or
   the frame-to-frame pose failed. Each piece is a **trail**.
5. **Initialise** — engine call per trail: frame-in-trail poses relative to the central frame,
   from the frame-to-frame poses and triangulated tracks.
6. **Ready** — the video is browsable from step 2 onward; annotation does not wait for tracking.

Jobs are persisted in SQLite with stage checkpoints, so a machine restart resumes instead of
restarting. One worker at a time (single machine); the queue is a port.

### Storage (volume mounted at `/data`)

```
/data/pandora.sqlite                     metadata, annotations, observations, jobs, solutions
/data/videos/{file_id}/source.*          original upload
/data/videos/{file_id}/thumbs/{n}.jpg
/data/videos/{file_id}/tracks.bin        columnar track observations
/data/cache/frames/…                     LRU, safe to delete
/data/solves/{solve_id}/                 problem + solution, kept for debugging
```

## 7. Estimation engine

`pandora-engine` — a C++ executable, invoked by the server as a subprocess.

```
pandora-engine capabilities                      → JSON: version, supported factor types
pandora-engine init   --problem p.json --out s.json   trail-local initialisation
pandora-engine solve  --problem p.json --out s.json   full estimation
```

Progress is NDJSON on stdout, diagnostics on stderr, non-zero exit code on failure.

### Contract

- `problem.json` (schema-validated): trails with frames and initial poses, objects, a list of
  `factors` (`{ "type": "...", ...params }`), priors, options. Bulk track observations live in a
  binary sidecar referenced from the JSON.
- **The engine consumes bearings**, not pixels: the server applies the camera model once. The
  format reserves a `cameras` section so pixel-space factors with estimated intrinsics can be
  added later without a format break.
- `solution.json`: `T_trail_frame` and `T_world_frame` per frame, `S_world_trail` per trail,
  `T_world_object` per object, estimated free feature geometry, **per-factor residuals** (so the
  UI can flag a bad annotation), optional pose covariances, convergence summary.

### Graph

| Vertices | |
|---|---|
| `S_world_trail` | Sim(3) per trail |
| `T_trail_frame` | SE(3) per frame |
| track landmark | 3D point in the trail frame |
| `T_world_object` | SE(3) per annotated object |
| free feature geometry | only when marked free |

| Factors (v1) | connects |
|---|---|
| `track_bearing` | frame, landmark |
| `point_feature`, `edge_line`, `cylinder_silhouette` | trail, frame, object (+ free geometry) |
| `camera_position`, `camera_tilt`, `camera_yaw` | trail, frame (unary on the world pose) |
| `scale_distance` | object A, object B |
| `level_prior`, `yaw_walk_prior`, `motion_smoothness_prior` | from motion type / velocity |

### Extensibility

A factor is one self-contained translation unit that registers itself:

```cpp
PANDORA_REGISTER_FACTOR("cylinder_silhouette", CylinderSilhouetteFactor);
```

It declares its type name, parses its own params from JSON, names the vertices it connects, and
implements the error function (auto-diff by default, analytic Jacobians only where profiling
says so). The registry drives parsing, graph building, `capabilities` output and residual
reporting. Adding an exotic observation = one `.cpp`, one test file, one schema fragment.

### Solve stages

1. Per-trail local bundle adjustment (trails in parallel).
2. Trail alignment: closed-form Sim(3) from annotations/observations where possible.
3. Joint optimisation of everything with robust kernels.
4. Optional: covariance recovery.

Gauge freedom that the observations do not fix is fixed explicitly and reported in the solution
(e.g. "scale is arbitrary: no scale observation").

## 8. UI

### Layers

- `core/` — pure TypeScript, no React, no DOM, no three.js: domain types, generated API client,
  stores (video list, current frame, selection, tool mode, annotation drafts), use-cases
  (`selectFrame`, `commitAnnotation`, …), camera-model math. 100 % unit-testable in Node.
- `ui/` — React components that render store state and dispatch use-cases. No fetch calls, no
  geometry.
- `adapters/` — HTTP/SSE client behind an `ApiPort`; a fake implementation backs tests and a
  demo mode.

### Layout

- **Ribbon** on top: File (upload, video settings), Annotate (point / edge line / cylinder
  silhouette), Observations (camera, scale), Solve, Export, View. Modes and menus are data
  driven from `GET /capabilities`.
- **Left pane — frame browser:** video drop-down, frame slider (thumbnails while scrubbing,
  full frame on settle), pan/zoom canvas with annotation tools and overlays, object/feature
  list.
- **Right pane — 3D view:** one dot per camera pose (coloured per trail), an axis helper at the
  frame selected in the frame browser, objects and features. Clicking a dot selects that frame.
  Selection is a single store value, so both panes stay in sync by construction.

## 9. Deployment

- One multi-stage `Dockerfile`: build engine → build UI → runtime image (Python, ffmpeg,
  `pandora-engine`, UI bundle served as static files by the server).
- `fly.toml`: app `pandora-toolbox`, one machine, volume at `/data` with `initial_size = "1gb"`
  and auto-extend settings. Auto-stop must not kill a machine that is processing in the
  background with no client connected.
- GitHub Actions: `ci.yml` (contracts, engine, server, UI — each independently) and
  `deploy.yml` on merge to `main`: create the Fly app if it does not exist, then deploy, using
  the org-level token.

## 10. Testing strategy

| Level | What | How |
|---|---|---|
| Contract | OpenAPI + schemas + camera fixtures | schema validation in CI; generated UI client must compile; both camera-model implementations pass the fixtures |
| Engine | each factor, each stage, whole solves | Jacobian checks, synthetic scenes with ground truth, golden problems, benchmark budget, sanitizers |
| Server | domain + use-cases | pure unit tests with in-memory fakes; adapter tests against real ffmpeg/SQLite/engine on tiny fixtures |
| UI | core + components | Vitest on `core/`; component tests with the fake `ApiPort`; Playwright for the main flows |
| System | upload → track → annotate → solve → export | one end-to-end test on a synthetic clip with known poses, run in CI against the built image |

## 11. Open decisions

1. **Tilt definition.** Proposed: `camera_tilt` = (pitch, roll) relative to level, both optional.
2. **Volume ceiling.** Auto-extend needs an upper limit (cost). Proposed: 50 GB.
3. **Access control.** Proposed: one shared bearer token. Real accounts are out of scope.
4. **g2o solver backend.** Proposed: Eigen sparse backend to stay BSD-licensed; CHOLMOD/CSparse
   backends carry (L)GPL terms and should be a conscious choice.
5. **Export formats.** Proposed for v1: JSON (documented) + a Blender import script.

## 12. Refinements made during implementation

- **Upload.** Besides the single streamed `PUT`, the server accepts resumable chunks
  (`PUT /videos/{file_id}/content/chunks?offset=`); the UI uses them for files over 16 MiB.
- **Init stage.** `pandora-engine init` also runs the per-trail bundle adjustment, so the
  trail-local poses shown before the first solve are already optimised.
- **Keyframes.** For long or densely tracked videos the server sets `options.keyframe_stride`
  (chosen from the track lengths) for both init and solve.
- **Warm start.** A re-solve is seeded with the previous solution; the engine keeps a warm world
  placement only if it still fits the observations better than a fresh alignment.
- **Auto-stop.** Disabled on Fly (`auto_stop_machines = "off"`): simplest way to guarantee that
  background jobs are never stopped. Cost and alternative: root `README.md`.
- **Deployment pipeline.** `deploy.yml` runs the CI workflow and deploys the image that passed
  the end-to-end test (pushed to Fly's registry), instead of building again on Fly.
- **Non-root.** The container starts as root only to hand a fresh volume to the unprivileged
  user `pandora`, then drops privileges for the server process (`docker-entrypoint.sh`).
- **Version stamp.** Git commit of UI, server and engine in `/healthz` and in the UI.
