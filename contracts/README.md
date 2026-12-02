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
`GET /healthz` and the static UI need no auth. Errors: `{"detail": "..."}` with a 4xx/5xx status.

IDs: `file_id`, `object_id`, `feature_id` match `[A-Za-z0-9_-]{1,64}`.
`frame_id` is `{file_id}:{index}` (server-issued; clients treat it as opaque).

### Videos

| Method | Path | Body → Response |
|---|---|---|
| POST | `/videos` | `{file_id, camera_model_type, camera_model_params, motion_type, velocity}` → 201 `Video` (409 if it exists) |
| PUT | `/videos/{file_id}/content` | raw bytes (`application/octet-stream`), optional header `X-Filename` → 202 `Video`; processing starts |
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
```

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
| POST | `/solves` | `{file_ids?: string[]}` (default: all `ready` videos) → 202 `Solve` |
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

### Misc

- `GET /capabilities` → `{version, camera_models:[{type, params:[name]}], motion_types:[…], velocities:[…],
  annotation_types:[{type, pixel_count, geometry_fields:[name]}], observation_types:[…], engine: <engine capabilities>}`
- `GET /healthz` → `{status:"ok", version, engine_version}`

## 3. Engine contract

```
pandora-engine capabilities
pandora-engine init  --problem problem.json --out solution.json
pandora-engine solve --problem problem.json --out solution.json
```
stdout: NDJSON progress lines `{"stage":"init|local|align|global|report","fraction":0..1,"message":"…"}`.
stderr: diagnostics. Exit 0 on success (a `solution.json` is written, also when not converged);
non-zero on failure with a last stderr line `{"error":"…"}`.

`capabilities` → `{"version":"…","format_version":1,"factors":[…],"feature_types":[…],"commands":[…]}`.

### problem.json

```
{
 "format_version": 1,
 "options": {"max_iterations": 50, "threads": 0, "track_sigma_rad": 0.003,
             "huber_delta": 2.0, "compute_covariance": false, "keyframe_stride": 0},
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
`init` uses only `tracks`, `trails` and `options`, and returns `T_trail_frame` for every frame
(central frame of each trail = identity, unit-norm baseline scale).
`solve` runs init first for frames that have no `T_trail_frame`.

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
implicit: one per record in the tracks file.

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
 "gauge_notes": ["scale is arbitrary: no scale or position observation", …],
 "trails":  [{"id", "S_world_trail": Sim3}],
 "frames":  [{"id", "index", "trail", "T_trail_frame": Pose, "T_world_frame": Pose,
              "covariance": [36 numbers]?}],
 "objects": [{"id", "T_world_object": Pose}],
 "features":[{"id", "object", "type", "geometry": Geometry}],
 "factors": [{"id", "type", "chi2": number, "residual": [numbers]}]     // explicit factors only
}
```
