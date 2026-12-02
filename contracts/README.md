# Pandora ToolBox — contracts

Binding for UI, server and engine. Machine-readable files in this directory
(`openapi.yaml`, `problem.schema.json`, `solution.schema.json`, `fixtures/`) must agree with
this document; if they need to differ, change this document in the same commit.

General conventions (units, frames, pose naming) are in `docs/ARCHITECTURE.md` §4.

## 1. Geometry definitions

- Pose JSON: `{"t":[x,y,z],"q":[w,x,y,z]}`; similarity adds `"s"`. `T_a_b` maps b → a.
  A similarity acts as `p_a = s·R·p_b + t`.
- World: right-handed, Z up. Camera: x right, y down, z forward.
- `T_world_frame = S_world_trail ∘ T_trail_frame`, reported as a rigid pose:
  `R = R_wt·R_tf`, `t = s·R_wt·t_tf + t_wt` (`t` is the camera centre in world).
- Pixels: continuous, origin at the top-left corner of the top-left pixel.

Camera models (`W`,`H` = frame size in pixels):

- `equirect_360`, params `{}`:
  `lon = (u/W − 0.5)·2π`, `lat = (0.5 − v/H)·π`,
  `bearing = (cos lat·sin lon, −sin lat, cos lat·cos lon)`.
- `pinhole`, params `{"cx":…, "cy":…, "f":…}` (pixels):
  `bearing = normalize((u−cx)/f, (v−cy)/f, 1)`; projection only valid for `z > 0`.

Camera orientation angles, with `f`, `r`, `d` the camera z, x, y axes expressed in world:

- `yaw = atan2(f.y, f.x)` (heading of the forward axis, CCW from world +X)
- `pitch = asin(f.z)` (forward axis above the horizon is positive)
- `roll = atan2(−r.z, −d.z)` (zero when level; right side down is positive)
- For `equirect_360` "level" means `pitch = 0` and `roll = 0`.

Fixtures: `contracts/fixtures/camera_models/*.json`, each
`{"model":…, "params":…, "width":…, "height":…, "cases":[{"pixel":[u,v],"bearing":[x,y,z]}]}`.

## 2. HTTP API (`/api/v1`)

Auth: `Authorization: Bearer <token>`, or query parameter `access_token=<token>` (needed for
`<img>` and `EventSource`). When the server has no `PANDORA_API_TOKEN` set, auth is disabled.
`GET /healthz` and the static UI need no auth. Errors: `{"detail": "..."}` with a 4xx/5xx status
(507 when the data volume cannot hold an upload).

The machine-readable form is `openapi.yaml`, exported from the server
(`python -m pandora_server.tools.export_openapi`). A server test fails when the file is stale, and
the UI's wire types are type-checked against it (`ui/src/core/api-contract.ts`, with
`ui/src/core/api-generated.ts` generated from the file).

IDs: `file_id`, `object_id`, `feature_id` match `[A-Za-z0-9_-]{1,64}`.
`frame_id` is `{file_id}:{index}` (server-issued; clients treat it as opaque).

### Videos

| Method | Path | Body → Response |
|---|---|---|
| POST | `/videos` | `{file_id, camera_model_type, camera_model_params, motion_type, velocity}` → 201 `Video` (409 if it exists) |
| PUT | `/videos/{file_id}/content` | raw bytes (`application/octet-stream`), optional header `X-Filename` → 202 `Video`; processing starts |
| PUT | `/videos/{file_id}/content/chunks?offset=&last=` | resumable upload: raw bytes appended at byte `offset`, optional `X-Filename` → 200 `UploadStatus`; `last=true` completes the file and starts processing |
| GET | `/videos/{file_id}/content/chunks` | → `UploadStatus` (where to resume) |
| GET | `/videos` | → `Video[]` |
| GET | `/videos/{file_id}` | → `Video` |
| DELETE | `/videos/{file_id}` | → 204 |
| GET | `/videos/{file_id}/progress` | SSE, event `progress`, data `Progress`; one immediately, then every 5 s; stream ends after stage `done` or `failed` |
| GET | `/videos/{file_id}/thumbnails` | SSE, event `thumbnail`, data `{frame_id, index, url}` — replays all available, then live; event `end` (data `{}`) when no more will come |
| GET | `/videos/{file_id}/frames` | → `[{frame_id, index, timestamp, trail_id}]` (`trail_id` null until cut) |
| GET | `/videos/{file_id}/trails` | → `[{trail_id, start_index, end_index, frame_count}]` |
| GET | `/videos/{file_id}/solution` | → `VideoSolution` |
| GET | `/videos/{file_id}/poses?format=json\|blender` | file download (`blender` = Python import script with the poses embedded) |
| GET | `/thumbnails/{frame_id}` | `image/jpeg`, `Cache-Control: public, max-age=31536000, immutable` |
| GET | `/frames/{frame_id}` | `image/jpeg`, full resolution |

```
Video    = {file_id, filename, camera_model_type, camera_model_params, motion_type, velocity,
            status: "created"|"processing"|"ready"|"failed", error: string|null,
            width, height, fps, frame_count,      // null until probed
            frames_available: int,                // thumbnails written so far
            revision: int, solution_revision: int|null}
Progress = {stage: "queued"|"probe"|"decode"|"track"|"cut"|"init"|"done"|"failed",
            fraction: 0..1 (overall), eta_seconds: number|null, message: string}
UploadStatus = {received: int,          // bytes stored so far = offset of the next chunk
                video: Video|null}      // set by the last chunk
```

- `X-Filename` carries the original file name **percent-encoded as UTF-8** (header values must be
  ASCII); the server decodes it and keeps only the base name. Its extension names the stored file.
- Chunked upload: chunks must arrive in order — `offset` must equal the bytes received so far,
  otherwise 409 (ask `GET …/chunks`). `offset=0` restarts the upload. A chunk whose connection
  broke is kept up to the last byte received, so a client resumes at `received`, not at the
  chunk boundary. The UI uses chunks of 16 MiB for files larger than that.
- Uploads that cannot fit on the volume are refused with 507 before any byte is stored (when the
  request has a `Content-Length`), or end with 507 when the volume fills up.
- Thumbnail event `url` is relative to the origin (`/api/v1/thumbnails/{frame_id}`) and carries no
  token; clients add `access_token` themselves when auth is on.
- `GET /videos/{file_id}/frames` lists only frames whose thumbnail exists (it grows while the
  video is processing).
- `trail_id` is `{file_id}:t{n}`. Annotation, observation and solve ids are server-issued opaque
  strings.

Enumerations: `camera_model_type`: `equirect_360`, `pinhole`. `motion_type`: `stable_level`,
`stable_yaw`, `handheld`. `velocity`: `slow`, `fast`, `timelapse`.

### Objects, annotations, observations

Objects are global (not per video), so they can tie several videos together.

| Method | Path | Body → Response |
|---|---|---|
| GET | `/objects` | → `[{object_id, features: Feature[]}]` |
| DELETE | `/objects/{object_id}` | → 204 (cascades) |
| POST | `/objects/{object_id}/annotations` | `{annotation_type, annotation_params}` → 201 `Annotation`; creates object and feature when unknown |
| GET | `/annotations?file_id=&frame_id=&object_id=` | → `Annotation[]` (all filters optional) |
| DELETE | `/annotations/{annotation_id}` | → 204 |
| POST | `/frames/{frame_id}/camera-observations` | `CameraObservationIn` → 201 `CameraObservation` |
| GET | `/camera-observations?file_id=` | → `CameraObservation[]` |
| DELETE | `/camera-observations/{observation_id}` | → 204 |
| POST | `/scale-observations` | `ScaleObservationIn` → 201 `ScaleObservation` |
| GET | `/scale-observations` | → `ScaleObservation[]` |
| DELETE | `/scale-observations/{observation_id}` | → 204 |

```
annotation_params = {frame_id,
                     pixels: [[u,v]] (point_feature) | [[u,v],[u,v]] (edge_line, cylinder_silhouette),
                     feature_id?: string,          // omitted → server creates a new feature
                     geometry?: Geometry,          // required when the feature is new and not free
                     free?: bool = false,          // true → geometry is estimated (geometry optional, used as initial value)
                     sigma_px?: number = 2.0}
Geometry (in the object frame), by annotation_type:
  point_feature       {offset:[x,y,z]}
  edge_line           {point:[x,y,z], direction:[x,y,z]}
  cylinder_silhouette {origin:[x,y,z], axis:[x,y,z], radius: number}
Feature    = {feature_id, object_id, annotation_type, geometry: Geometry|null, free: bool}
Annotation = {annotation_id, object_id, feature_id, annotation_type, frame_id, file_id, pixels, sigma_px}

CameraObservationIn = {position?: {value:[x,y,z], accuracy: m},
                       tilt?:     {pitch: rad, roll: rad, accuracy: rad},
                       yaw?:      {value: rad, accuracy: rad}}      // at least one
CameraObservation   = CameraObservationIn + {observation_id, frame_id, file_id}
ScaleObservationIn  = {object_a_id, object_a_offset:[x,y,z], object_b_id, object_b_offset:[x,y,z],
                       distance_a_b: m, accuracy?: m = 0.01}
ScaleObservation    = ScaleObservationIn + {observation_id}
```

Every successful POST/DELETE in this section increments `revision` of the affected videos
(all videos for object-level changes).

### Solving

| Method | Path | Body → Response |
|---|---|---|
| POST | `/solves` | `{file_ids?: string[]}` (default: all `ready` videos; the body may be omitted altogether) → 202 `Solve` |
| GET | `/solves/{solve_id}` | → `Solve` |
| GET | `/solves/{solve_id}/events` | SSE, event `solve`, data `Solve`, on every change; ends after `done`/`failed` |

```
Solve = {solve_id, status: "queued"|"running"|"done"|"failed", stage: string, fraction: 0..1,
         file_ids, error: string|null, summary: object|null}
VideoSolution = {file_id, solve_id: string|null,   // null → only trail-local initial poses exist
                 revision: int|null, stale: bool,
                 frames:  [{frame_id, index, trail_id, T_world_frame: Pose}],
                 trails:  [{trail_id, S_world_trail: Sim3}],
                 objects: [{object_id, T_world_object: Pose}],
                 features:[{feature_id, object_id, annotation_type, geometry: Geometry}],
                 residuals:[{ref_id, kind: "annotation"|"camera_observation"|"scale_observation", type, chi2}],
                 gauge_notes: string[]}
```
Frames without a pose are omitted from `frames`. Before the first solve, each trail is reported
with an identity `S_world_trail`.

`residuals[].ref_id` is the `annotation_id` / `observation_id` the residual belongs to; a camera
observation with several parts has one residual per part (`type` = `camera_position`,
`camera_tilt`, `camera_yaw`). `Solve.stage` is `queued`, `build`, then the engine stages
(`init`, `local`, `align`, `global`, `report`), then `done`; `fraction` is overall and monotonic.
`Solve.summary` = the engine's `summary` plus `status` and `gauge_notes`.

A re-solve is warm-started from the previous solution when all its videos were last solved
together (see §3); large problems are solved with `options.keyframe_stride = 4`
(more than 1500 frames by default; `PANDORA_KEYFRAME_STRIDE`, `PANDORA_KEYFRAME_AUTO_FRAMES`).

### Misc

- `GET /capabilities` → `{version, camera_models:[{type, params:[name]}], motion_types:[…], velocities:[…],
  annotation_types:[{type, pixel_count, geometry_fields:[name]}], observation_types:[string…], engine: <engine capabilities>}`.
  `observation_types` is a list of strings (`camera_position`, `camera_tilt`, `camera_yaw`,
  `scale_distance`). `engine` is the output of `pandora-engine capabilities`, or
  `{version: null, available: false, error}` when the binary cannot be run.
- `GET /healthz` → `{status:"ok", version, engine_version, git_sha, engine_git_sha, ui_git_sha,
  data_total_bytes, data_free_bytes}` — served at both `/healthz` (platform health check) and
  `/api/v1/healthz`, without auth. The three `*git_sha` are the version stamps (git commit) of
  the server build, the engine binary and the UI bundle; `null` when unknown.

## 3. Engine contract

```
pandora-engine capabilities
pandora-engine init  --problem problem.json --out solution.json
pandora-engine solve --problem problem.json --out solution.json
```
stdout: NDJSON progress lines `{"stage":"init|local|align|global|report","fraction":0..1,"message":"…"}`;
`fraction` is the overall progress of the run and never decreases.
stderr: diagnostics, last line `{"error":"…"}` on failure.

Exit codes: `0` success (a `solution.json` is written, also when the iteration limit was reached:
status `max_iterations`); `1` failure — when the optimisation itself failed, a `solution.json` with
status `failed` is still written first; `2` the problem (or the command line) is invalid.

`capabilities` → `{"version":"…","git_sha":"…","format_version":1,"factors":[…],"feature_types":[…],
"commands":[…],"options":{defaults},"factor_details":[…],"vertex_types":[…],"linear_solver":"…"}`.
`pandora-engine schema problem|solution` prints the JSON Schemas (the files in this directory).

### problem.json

```
{
 "format_version": 1,
 "options": {"max_iterations": 50, "threads": 0, "track_sigma_rad": 0.003,
             "huber_delta": 2.0, "compute_covariance": false, "keyframe_stride": 0,
             "warm_start": true},
 "tracks": {"file": "tracks.bin"} | null,     // path relative to problem.json
 "trails": [{
    "id": "t0",
    "S_world_trail": Sim3?,                    // initial value / warm start
    "frames": [{"id": "vid:12", "index": 12, "T_trail_frame": Pose?}],   // ordered; index = key into tracks
    "relative_poses": [{"from": 12, "to": 13, "q": [w,x,y,z], "t_dir": [x,y,z]}]
       // R_to_from and unit translation direction of `from` centre seen from `to`
       // (p_to = R·p_from + λ·t_dir, λ unknown); t_dir may be [0,0,0] for pure rotation
 }],
 "objects":  [{"id": "o1", "T_world_object": Pose?, "fixed": false}],
 "features": [{"id": "f1", "object": "o1", "type": "point_feature"|"edge_line"|"cylinder_silhouette",
               "geometry": Geometry?, "free": false}],
 "factors":  [ Factor… ]
}
```
Frame `index` values are unique across the whole problem (the server offsets them per video).
`init` uses only `tracks`, `trails` and `options`. It initialises each trail from the relative
poses and then runs the per-trail bundle adjustment, and returns `T_trail_frame` for every frame:
central frame of each trail = identity, mean baseline between consecutive frames = 1 (set before
the bundle adjustment). `S_world_trail` is not estimated by `init`.
`solve` runs init first for trails in which not every frame has a `T_trail_frame`.

`keyframe_stride` > 1: only every n-th frame takes part in the bundle adjustments; the other
frames are refined pose-only afterwards (faster, somewhat less accurate).

Warm start (`warm_start`, default true): a supplied `S_world_trail` / `T_world_object` is used as
the initial value, and the per-trail bundle adjustment is skipped for a trail that comes with
`S_world_trail` and all frame poses. An **exact identity** counts as "not supplied" (it is what
the API reports before the first solve). Supplied `T_trail_frame` and `S_world_trail` of a trail
must come from the same solution. The engine keeps a warm world placement only if it fits the
explicit factors at least as well as a fresh closed-form alignment (it does not when the
previous solve had an arbitrary world frame and position observations were added since).

Factors — every factor has `"id"` (string, echoed in the solution) and `"type"`:

| type | fields |
|---|---|
| `point_feature` | `frame`, `feature`, `bearing:[3]`, `sigma` (rad) |
| `edge_line` | `frame`, `feature`, `bearing_start`, `bearing_end`, `sigma` (rad) |
| `cylinder_silhouette` | `frame`, `feature`, `bearing_start`, `bearing_end`, `sigma` (rad) |
| `camera_position` | `frame`, `position:[3]`, `sigma` (m) |
| `camera_tilt` | `frame`, `pitch`, `roll`, `sigma` (rad) |
| `camera_yaw` | `frame`, `yaw`, `sigma` (rad) |
| `scale_distance` | `object_a`, `offset_a:[3]`, `object_b`, `offset_b:[3]`, `distance`, `sigma` (m) |
| `level_prior` | `frame`, `sigma` (rad) — pitch = roll = 0 |
| `yaw_walk_prior` | `frame_a`, `frame_b`, `sigma` (rad) — yaw difference ≈ 0 |
| `motion_smoothness_prior` | `frame_a`, `frame_b`, `frame_c`, `sigma` (trail units) — constant velocity |

`frame*` are frame ids; `feature`/`object*` are ids from the problem. `track_bearing` factors are
implicit: one per record in the tracks file. The engine has further factor types that the server
does not emit (`plane_point`); `capabilities` lists them all with their fields.

Residuals are whitened (divided by sigma), so `chi2 = |residual|²` and a well-fitting observation
has `chi2` of the order of its dimension:

| type | residual |
|---|---|
| `point_feature`, `track_bearing` | predicted − observed unit bearing (3): for small errors its length is the angle between them |
| `edge_line` | for each of the two observed bearings: sine of its angle to the plane through the camera centre and the predicted line (2) |
| `cylinder_silhouette` | for each of the two observed bearings: sine of its angle to the nearer tangent plane of the predicted cylinder (2) |
| `camera_position` | estimated − observed camera centre (3) |
| `camera_tilt` | pitch and roll difference (2); `camera_yaw`, `yaw_walk_prior`: yaw difference wrapped to ±π (1) |
| `scale_distance` | estimated − measured distance (1) |
| `level_prior` | pitch, roll (2); `motion_smoothness_prior`: second difference of the camera centres in the trail frame (3) |

The ids the server gives its factors: `a:{annotation_id}`, `c:{observation_id}:{camera_position|camera_tilt|camera_yaw}`,
`s:{observation_id}`, `p:{n}` for priors.

### tracks.bin (little-endian)

```
char[4] magic = "PTRK"; uint32 version = 1; uint64 n_records;
n_records × { uint32 track_id; uint32 frame_index; float32 bx, by, bz; }   // 20 bytes, unit bearing
```
Sorted by `frame_index`, then `track_id`. A track never spans two trails.

### solution.json

```
{
 "format_version": 1,
 "status": "converged"|"max_iterations"|"failed",
 "summary": {"iterations":…, "initial_chi2":…, "final_chi2":…, "time_s":…, "message":"…"},
 "gauge_notes": ["scale is arbitrary: fixing it needs a scale observation, features of known size or two camera positions", …],
 "trails":  [{"id", "S_world_trail": Sim3}],
 "frames":  [{"id", "index", "trail", "T_trail_frame": Pose, "T_world_frame": Pose,
              "covariance": [36 numbers]?}],
 "objects": [{"id", "T_world_object": Pose}],
 "features":[{"id", "object", "type", "geometry": Geometry}],
 "factors": [{"id", "type", "chi2": number, "residual": [numbers]}]     // explicit factors only
}
```
