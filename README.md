# Pandora ToolBox

Camera poses for every frame of a video. Upload a 360° or ordinary (pinhole) video; the server
tracks features through it, you add a few accurate hand-made annotations and observations in the
browser, and the estimation engine combines both into one consistent set of camera poses that
you export for other tools (JSON) or load into Blender as an animated camera.

```
browser UI (ui/)  ──REST + SSE──►  server (server/, FastAPI)  ──files──►  pandora-engine (engine/, C++)
                                        │
                                   /data volume: SQLite, uploads, thumbnails, tracks, solves
```

One container holds all three; it runs on Fly.io as the app `pandora-toolbox` with one volume.
Design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Contracts between the parts:
[`contracts/README.md`](contracts/README.md). Per part: [`ui/README.md`](ui/README.md),
[`server/README.md`](server/README.md), [`engine/docs/`](engine/docs/).

## Quick start (local)

With Docker:

```sh
docker compose up --build        # or: make up
# → http://localhost:8080        state in ./data, authentication off
```

Set `PANDORA_API_TOKEN=…` in the environment (or `.env`) to require a token, as the deployed app
does. The image alone: `docker build -t pandora-toolbox .` then
`docker run --rm -p 8080:8080 -v "$PWD/data:/data" -e PANDORA_API_TOKEN=secret pandora-toolbox`.

Without Docker (needs CMake ≥ 3.24 + Ninja + GCC 13, Node 22, [uv](https://docs.astral.sh/uv/), ffmpeg):

```sh
make dev                         # builds engine/build/pandora-engine and ui/dist, runs the server on :8080
make help                        # the other targets: test, e2e, e2e-image, image, stress, …
```

For UI work, `cd ui && npm run dev` serves the UI on :5173 with hot reload and proxies `/api` to
the server on :8080; `npm run dev:demo` needs no server at all.

### Tests

| What | Command |
|---|---|
| Contract files are consistent | `cd server && uv run python ../contracts/check.py` |
| Engine: release + sanitizer builds, tests, benchmark budgets | `engine/tools/ci.sh` |
| Server: lint, types, layering, tests | `cd server && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports && uv run pytest` |
| UI: generated types current, lint, types, unit, browser (demo mode) | `cd ui && npm run api:check && npm run lint && npm run typecheck && npm test && npm run e2e` |
| End to end against the image | `make image e2e-image` — see [`e2e/README.md`](e2e/README.md) |

`make test` runs the first four. CI (`.github/workflows/ci.yml`) runs the same commands as the
jobs `contracts`, `engine`, `server`, `ui`, then builds the image and runs the end-to-end tests
against it.

## Deploying

Every push to `main` runs `.github/workflows/deploy.yml`: the whole CI, and then the image that
passed the end-to-end test is pushed to Fly's registry and deployed. On the first run it creates
the app, the machine and the volume.

What you provide (GitHub → repository → Settings → Secrets and variables → Actions):

| Kind | Name | Required | Meaning |
|---|---|---|---|
| secret | `FLY_API_TOKEN` | yes | An **org-level** Fly token (`fly tokens create org`). A per-app deploy token cannot create the app on the first run. |
| secret | `PANDORA_API_TOKEN` | no | The access token of the app. If set, every deploy sets it as the Fly secret of the same name. If not set, the first deploy generates a random one. |
| variable | `FLY_ORG` | no | Fly organisation that owns the app. Default `personal`. |
| variable | `FLY_APP` | no | App name. Default `pandora-toolbox`. Fly app names are global: if the name is taken, set another one here (the URL is then `https://<name>.fly.dev`). |
| variable | `FLY_REGION` | no | Region of the machine and its volume. Default: `primary_region` in `fly.toml` (`ams`). Choose before the first deploy — a volume cannot move. |

The deploy job ends with a smoke test of the live app: `/healthz` must report the commit that
was just deployed for server, engine and UI, the API must refuse requests without a token, and
the UI must be served.

By hand, from a checkout with `flyctl` logged in: `fly deploy --ha=false --build-arg GIT_SHA=$(git rev-parse HEAD)`.

### Access token

Everything under `/api/v1` except `/healthz` needs `Authorization: Bearer <token>`; the UI asks
for the token once and keeps it in the browser's local storage. There is one shared token; real
user accounts are out of scope.

- **Read it** (when the deploy generated it): `fly ssh console -a pandora-toolbox -C "printenv PANDORA_API_TOKEN"`.
  Fly never shows secret values in its dashboard or CLI, and the workflow masks it in its log.
- **Rotate it**: `fly secrets set -a pandora-toolbox PANDORA_API_TOKEN=$(openssl rand -hex 24)` —
  the machine restarts with the new token (a running job resumes afterwards). If the GitHub
  secret `PANDORA_API_TOKEN` is set, change it there instead and re-run the deploy workflow,
  otherwise the next deploy puts the old value back.
- Everyone who has the token must enter the new one: clear the old one with the browser's
  "site data" settings or wait for the UI to ask again after its first 401.

### Machine size

`fly.toml` asks for `performance-2x` (2 dedicated cores) with 4 GB RAM. Reasoning, from
measurements on a 4-core development VM:

- Tracking a 4K 360° video (decoded to 1920 px wide for tracking) keeps about three cores
  busy (ffmpeg decode + tracker). A synthetic 600-frame 3840 × 1920 clip through the image
  (`e2e/stress.py`): 19 frames/s on four cores for a light file, 11 frames/s for a very heavy
  one (1.1 GB for 20 s), and 9 frames/s for that heavy file with the container limited to two
  cores and 4 GB (the light file was not measured on two cores). So on `performance-2x` a
  10-minute 30 fps 4K clip takes roughly half an hour. Processing happens once per video, in the background, and the video can be browsed
  and annotated meanwhile — a cost trade-off, not a usability problem.
- Shared CPU classes are cheaper, but Fly throttles them under sustained load, and tracking is
  sustained load for many minutes. That is why the default is a `performance` class.
- Solving that clip (600 frames, 200 000 track observations) takes about 3 s, cold or warm.
- Memory: the whole container peaked at 0.9 GB in those runs (0.3 GB during tracking; the
  peak came while full-resolution 4K frames were being extracted). A 1 GB upload is streamed to disk with the
  container at about 65 MB. The engine benchmark (3000 frames × 500 tracks) peaks at 1.6 GB
  with every frame a keyframe and 0.8 GB with a keyframe stride of 4, the kind of stride the
  server chooses for a problem of that size. 4 GB leaves room for longer videos.

Faster processing: `performance-4x` / 8 GB (change `[[vm]]` in `fly.toml`). Cheaper:
`shared-cpu-4x` / 4 GB, with slower and less predictable processing.

### Why the machine never stops (and what that costs)

`auto_stop_machines = "off"`: Fly's proxy stops idle machines based on HTTP traffic only, and a
video being processed or a solve running after you closed the browser is not traffic. A stopped
machine would also lose nothing (jobs are checkpointed and resume), but it would simply not
continue until someone opens the app again. The cost is one machine billed around the clock
(see Fly's pricing for the size above) plus the volume.

The alternative, if cost matters more than convenience: set `auto_stop_machines = "stop"` and
`min_machines_running = 0`, and keep the browser tab open while a video is processing — the
progress streams are HTTP traffic and keep the machine awake. Jobs interrupted by a stop resume
at the next visit. Making the server hold the machine awake by itself while jobs run (and only
then) is possible but not implemented.

## Using the app with real footage

1. **Prepare the file.** Any container/codec ffmpeg reads works (H.264, HEVC incl. 10-bit, VP9;
   MP4/MOV/MKV/WebM; audio is ignored; phone rotation flags are honoured). 360° video must be
   **equirectangular 2:1** (stitched; e.g. 3840 × 1920 or 5760 × 2880) — a dual-fisheye or 16:9
   file is rejected with a message. Use constant frame rate: convert variable-frame-rate phone
   footage first (`ffmpeg -i in.mp4 -vf fps=30 -c:v libx264 -crf 16 out.mp4`), see limitations.
2. **Upload** (File → Upload video…): choose the file, an id, and
   - *camera model*: `equirect_360`, or `pinhole` with `f`, `cx`, `cy` in pixels of the full
     frame. Without a calibration: `cx = width/2`, `cy = height/2`,
     `f = (width/2) / tan(horizontal field of view / 2)` — e.g. a phone main camera with ~69°
     horizontal FOV at 1920 px wide: f ≈ 1400. Lens distortion is not modelled; wide-angle
     action-camera footage should be undistorted first.
   - *motion type*: `stable_level` if the camera (or its stabiliser/360° software) keeps the
     horizon level — the solver then knows "down"; `stable_yaw` if also the heading is
     stabilised and only drifts slowly; `handheld` for everything else.
   - *velocity*: `slow` (walking), `fast` (vehicle, quick pans), `timelapse` (large gaps between
     frames).
   Large files are sent in 16 MiB chunks; a dropped connection resumes where it stopped.
3. **Wait for processing.** Thumbnails appear while the video is still being tracked and you can
   already browse and annotate. When tracking is done the slider shows the *trails*: stretches
   with unbroken tracking (cuts happen at hard jumps, blackouts, or when the picture has no
   texture). Each trail is solved up to an unknown position, orientation and scale.
4. **Annotate and observe** — this is what ties trails together and to the real world:
   - *Point / edge line / cylinder silhouette*: click the same physical feature in several
     frames, far apart along the path and in every trail. Give the feature's geometry in the
     object's own frame in metres if you know it (the corners of a door, a pole of known
     radius), or tick "Estimate the geometry" and let the solver find it.
   - *Camera observation* (Observations → Camera…): where the camera was (position in metres),
     how it was tilted, or its heading, for one frame, each with its accuracy.
   - *Scale observation*: the measured distance between two annotated points.
5. **Solve.** The right pane shows one dot per camera pose; click a dot to jump to its frame.
   Annotations are coloured by how well they fit (green χ² ≤ 4, amber ≤ 16, red above): a red
   one is usually a misclick or a wrong measurement. Fix and solve again — a re-solve starts
   from the previous result and is much faster.
6. **Read the gauge notes** under the solve status. They list what your observations do *not*
   determine; whatever is listed has been fixed arbitrarily.
7. **Export** (JSON or Blender script).

### What fixes scale, position and heading

| To fix | You need (any one of) |
|---|---|
| **Scale** | a scale observation · two camera positions a known distance apart · annotated features with known geometry (two points of one object with known offsets are enough) |
| **Position** | one camera position observation · (objects only relate things to each other; they do not place the world) |
| **Level** (which way is down) | motion type `stable_level` / `stable_yaw` · tilt observations · three camera positions not in one line |
| **Heading** (yaw) | a yaw observation · two camera positions that differ horizontally |
| **Everything at once** | three or more camera positions that are **not in one line**, spread over the path — e.g. surveyed points you walked over |

Practical advice:

- One camera position fixes the position only: the scene can still turn about that point and
  have any size. Two positions fix scale and heading but leave the rotation about the line
  through them (harmless with a levelled motion type). Positions along a straight walk are
  "in one line": add a tilt observation, a levelled motion type, or a position off the line.
- Accuracy values are standard deviations and are taken seriously: a position "accurate to
  1 cm" that is really 30 cm off bends the whole trajectory. Be honest rather than optimistic.
- Spread observations out. Four positions at the corners of the path determine the world frame
  far better than four near the start.
- Every trail needs its own tie to the others: at least three annotated points shared with
  another trail (or its own camera positions). A trail without any is reported in the gauge
  notes and placed arbitrarily.
- Without any observation you still get a correct *shape* of the path — in an arbitrary frame
  and scale. That is fine for a first look, not for export.

## Export format

`GET /api/v1/videos/{file_id}/poses?format=json` (Export → JSON):

```jsonc
{
  "format": "pandora-poses", "version": 1,
  "conventions": { "units": "metres, radians, seconds", "world": "right-handed, Z up",
                   "camera": "x right, y down, z forward",
                   "pose": "T_world_frame maps camera coordinates to world: p_world = R(q)·p_cam + t; q = [w, x, y, z]" },
  "file_id": "walk", "filename": "walk.mp4",
  "camera_model_type": "pinhole", "camera_model_params": { "cx": 960, "cy": 540, "f": 1400 },
  "width": 1920, "height": 1080, "fps": 30.0,
  "solve_id": "…",            // null: never solved — the poses are trail-local, not in one world frame
  "revision": 12, "stale": false,   // stale: annotations changed after this solve
  "gauge_notes": [],          // what the observations did not determine (fixed arbitrarily)
  "trails": [ { "trail_id": "walk:t0", "S_world_trail": { "t": [x,y,z], "q": [w,x,y,z], "s": 1.0 } } ],
  "frames": [
    { "frame_id": "walk:0", "index": 0, "timestamp": 0.0, "trail_id": "walk:t0",
      "T_world_frame": { "t": [x, y, z], "q": [w, x, y, z] } }
  ]
}
```

- `T_world_frame.t` is the camera centre in world coordinates; `q` rotates camera axes into
  world axes. The camera frame is OpenCV's (x right, y down, z = viewing direction); for
  `equirect_360` the z axis is the centre of the picture. Projection formulas:
  [`contracts/README.md` §1](contracts/README.md).
- `index` is the 0-based frame number, `timestamp = index / fps`. Frames without a pose are
  absent. Pixel coordinates everywhere are continuous with the origin at the top-left corner of
  the top-left pixel.
- Check `gauge_notes` and `stale` before trusting absolute coordinates.

## Blender

Export → Blender script downloads `{file_id}_poses_blender.py` with the poses embedded.

1. In Blender: *Scripting* workspace → *Text* → *Open* → the file → *Run Script*
   (or `blender --python walk_poses_blender.py`).
2. It creates a camera `Pandora {file_id}` with one keyframe per solved frame (video frame *i* =
   Blender frame *i + 1*), makes it the scene camera, and sets the scene resolution, frame rate
   and frame range from the video.
3. Pinhole: focal length and principal point become the lens and shift of the camera. 360°: the
   camera is set to panoramic/equirectangular (rendering that needs Cycles).
4. To check the result, load the video as the camera's background (*Camera properties →
   Background Images → Movie Clip*, frame offset 0): scene geometry placed at annotated world
   positions should stick to the footage.

Blender's world is Z up like Pandora's, so coordinates carry over unchanged; only the camera
axes differ (Blender cameras look along −Z with +Y up), which the script converts.

**The script has not been run in a real Blender.** It is tested against a stand-in `bpy` module
(`server/tests/test_pose_export.py`: keyframe count, frame numbers, axis conversion, lens
settings) and the end-to-end test checks that it is valid Python. Running it once in Blender on
the synthetic clip and on real footage is still to be done (see the launch issue).

## Operations

Everything mutable lives on the volume mounted at `/data`:

```
/data/pandora.sqlite                 videos, annotations, observations, jobs, solves (SQLite, WAL)
/data/videos/{file_id}/source.*      the upload                              ← almost all of the space
/data/videos/{file_id}/thumbs/       one JPEG per frame (~15 kB each)
/data/videos/{file_id}/tracks.bin    feature tracks (+ small .f64 tables, init/)
/data/cache/frames/                  full-resolution frames, LRU, bounded (256 MB), safe to delete
/data/solves/{solve_id}/             problem.json, solution.json, refs.json, engine.stderr.log
```

- **Volume growth and the 50 GB cap.** The volume starts at 1 GB and Fly extends it by 5 GB
  whenever it is more than 70 % full, up to 50 GB (`[mounts]` in `fly.toml`; raise
  `auto_extend_size_limit` there to allow more — volumes can grow, never shrink). Besides the
  upload itself a video needs roughly 50 MB per minute of 30 fps footage (thumbnails, tracks).
  Deleting a video in the UI frees all of it. `GET /healthz` reports `data_free_bytes`.
- **A full volume.** An upload that cannot fit is refused with a clear message (HTTP 507)
  before or while it is stored; nothing else is damaged. The automatic extension reacts to
  usage, with some delay, so the *first* upload of a file larger than the free space fails:
  wait a minute and retry (the extension has usually happened by then), or extend ahead with
  `fly volumes list -a pandora-toolbox` and `fly volumes extend <volume id> -s 20`. If you
  expect multi-gigabyte files from day one, set `initial_size` to e.g. `"20gb"` before the first
  deploy. At the 50 GB cap, delete videos or raise the limit.
- **Backups.** Fly takes daily volume snapshots and keeps them 5 days (`snapshot_retention`);
  restore with `fly volumes create --snapshot-id …`. For an off-site copy of the database
  (annotations and observations — the hand-made work):
  `fly ssh console -a pandora-toolbox -C "python -m pandora_server.tools.backup /data/backup.sqlite"`
  then `fly ssh sftp get /data/backup.sqlite -a pandora-toolbox`. (Do not copy `pandora.sqlite`
  itself while the server runs: it is in WAL mode and a plain copy may be torn.)
  Uploads can be re-uploaded; tracks are recomputed from them.
- **A failed solve.** The UI shows the engine's message. Details:
  `fly ssh console -a pandora-toolbox`, then look at `/data/solves/{solve_id}/` (the id is in
  the solve's error line in `fly logs`): `engine.stderr.log` has the diagnostics per stage and
  the gauge analysis; `problem.json` is exactly what the engine got — download it (and the
  video's `tracks.bin` it refers to) and re-run locally with
  `pandora-engine solve --problem problem.json --out solution.json`; `refs.json` maps factor
  ids to annotation/observation ids. The newest 10 solve directories are kept
  (`PANDORA_KEEP_SOLVES`), plus the one each video's current solution came from.
- **A failed video.** The message is on the video (`status: failed`, `error`). Uploading again
  to the same id replaces the content. Server log: `fly logs -a pandora-toolbox`.
- **Restarts and deploys.** A deploy restarts the machine. A video that is being processed
  continues from its last checkpoint (every 200 frames); a solve that was running starts over.
- **Versions.** `/healthz` and the small label under the logo in the UI show the git commit of
  UI, server and engine; after a deploy they must all be the deployed commit.
- **Server settings** (environment variables): [`server/README.md`](server/README.md).

## Known limitations

- **Planar scenes.** Frame-to-frame motion is estimated with an 8-point method that degenerates
  when everything in view lies on one plane (a wall filling the frame, a flat field from above).
  Expect trail cuts or poor initial poses there; annotations and camera observations still help.
- **Variable frame rate.** Frame index ↔ time assumes a constant frame rate. For VFR files the
  average rate is used: thumbnails/tracks and the full-resolution frame of the same index can be
  a frame apart, and `timestamp` in the export is nominal. Convert to constant frame rate first.
- **Lens distortion and rolling shutter are not modelled.** Pinhole means ideal pinhole.
- **Covariance.** The engine can compute a 6 × 6 covariance per frame (`compute_covariance`),
  but the server does not request or export it yet. When enabled it is the marginal covariance
  of `T_trail_frame` — the pose *within its trail*, in trail units, given the gauge fixing — not
  an absolute world-frame uncertainty, and it reflects only the stated accuracies (it knows
  nothing of an unmodelled lens or a mislabelled annotation).
- **Long tracks and long videos.** For large problems only every n-th frame is a keyframe of the
  bundle adjustment (n is chosen from the track lengths; the other frames are refined
  afterwards). On the synthetic 4K test clip this cost no accuracy, but it is a trade-off;
  `PANDORA_KEYFRAME_STRIDE=0` forces every frame.
- **One job at a time**, one machine, one shared token. Objects are global across videos.
- **Uploads through Fly's proxy** were not measured at multi-gigabyte sizes; the UI uploads in
  resumable 16 MiB chunks so that a cut connection costs one chunk, not the file.
