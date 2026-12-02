# Pandora ToolBox — UI

Browser UI for Pandora ToolBox: browse the frames of a video, add annotations and observations,
solve, and inspect the camera poses in 3D. TypeScript (strict), React, Vite, three.js, Zustand.

The production bundle (`dist/`) is static; the server serves it at `/` and the API on the same
origin under `/api/v1` (`PANDORA_UI_DIR=ui/dist`).

## Commands

```sh
npm ci                # install
npm run dev           # dev server on :5173, /api proxied to PANDORA_API_URL (default http://localhost:8080)
npm run dev:demo      # dev server in demo mode (no server needed)
npm run build         # type-check + production build to dist/
npm run preview       # serve dist/ on :4173

npm run api:generate  # regenerate src/core/api-generated.ts from ../contracts/openapi.yaml
npm run api:check     # fail when that file is stale (CI)
npm run lint          # ESLint, including the import-direction rules
npm run typecheck     # tsc --noEmit
npm test              # Vitest: core + adapters (Node) and component tests (jsdom)
npm run e2e           # build, then Playwright against demo mode (starts `vite preview` itself)
npm run screenshots   # screenshots of demo mode into screenshots/ (needs `npm run preview` running)
node e2e/live-server.mjs <base-url> <video-file> [token] [camera-model]   # smoke test against a real server
```

Playwright uses the Chromium that matches `@playwright/test` (1.63). To use another binary set
`PW_CHROMIUM_PATH=/path/to/chromium`. A CI job `ui` runs: `npm ci`, `npm run api:check`,
`npm run lint`, `npm run typecheck`, `npm test`, `npm run e2e`, `npm run build`. The repository's
end-to-end test (`e2e/test_stack.py`) runs `e2e/live-server.mjs` against the real stack.

## Demo mode

`?demo=1` in the URL (or a bundle built with `VITE_PANDORA_DEMO=1`) swaps the HTTP client for the
in-memory `FakeApi`: two synthetic videos (a 360° walk and a 2400-frame pinhole orbit), objects, a
few annotations (one deliberately sloppy, so residual colouring shows after a solve), simulated
upload/processing and a simulated solve that returns the ground truth. `&speed=4` speeds up the
simulated processing, `&video=<file_id>` preselects a video. `?demo=0` forces the real API.

## Configuration

| Variable | When | Meaning |
|---|---|---|
| `VITE_PANDORA_API_BASE` | build | API base URL, default `/api/v1` (same origin) |
| `VITE_PANDORA_DEMO` | build | `1` → always demo mode |
| `VITE_PANDORA_GIT_SHA` | build | version stamp compiled into the bundle and written to `dist/version.json` (the Dockerfile passes the commit); shown under the logo next to the server's and engine's |
| `PANDORA_API_URL` | `npm run dev` | where the dev server proxies `/api` to |
| `PW_CHROMIUM_PATH` | e2e | Chromium executable for Playwright |

Authentication: when the server answers 401 the UI asks for the API token, keeps it in
`localStorage` (`pandora.apiToken`), sends it as `Authorization: Bearer …` on fetch calls and as
`?access_token=…` on URLs the browser loads itself (`<img>`, `EventSource`, downloads).

## Structure

```
src/core/      pure TypeScript — no React, no DOM, no three.js (lint-enforced), tests run in Node
  api-types.ts       wire types of contracts/README.md §2, hand-written, all in this one file
  api-generated.ts   the same types generated from contracts/openapi.yaml (never edited by hand)
  api-contract.ts    compile-time check that the two agree (see the comment there for what is loosened)
  api-port.ts        ApiPort: the only way the core reaches the server
  app.ts             the store (zustand/vanilla) + use-cases: selectVideo, selectFrame, startAnnotation,
                     addDraftPoint, commitAnnotation, requestSolve, uploadVideo, …
  state.ts selectors.ts
  camera-models.ts   project / unproject for equirect_360 and pinhole (registry)
  annotation-tools.ts one definition per annotation type: clicks, geometry form, reprojection, 3D shape
  annotation-request.ts observations.ts   forms → requests (degrees → radians happens here)
  reprojection.ts    solved features → pixel polylines in a frame
  scene.ts           solution → 3D scene description (+ picking); the three.js layer only draws it
  viewport.ts math.ts units.ts colors.ts
src/adapters/
  http-api.ts        ApiPort over fetch + SSE
  fake-api.ts fake/  in-memory ApiPort with a synthetic world (tests, demo mode)
src/ui/        React components: render store state, dispatch use-cases; no fetch, no geometry
  Ribbon, FrameBrowser (FrameCanvas, FrameSlider, Inspector, AnnotationForm), ThreeView (three-scene.ts),
  dialogs, overlays.ts (canvas overlay renderer per annotation type)
e2e/           Playwright flow against demo mode, screenshot and live-server scripts
```

Import direction: `ui → core`, `adapters → core`, never the reverse; only `main.tsx` wires an
adapter into the core.

The hand-written types stay the ones the code uses (open string enumerations, tuples); they are
kept in step with `contracts/openapi.yaml` by `api-contract.ts`, which `tsc` checks. `HttpApi` is
the only code that knows paths. Files larger than 16 MiB are uploaded in resumable chunks
(`uploadChunkBytes`), with retries that continue where the server says the upload got to.

### Adding an annotation type

The ribbon, stores and API layer are driven by `GET /capabilities`, so a type the server announces
is usable immediately with a generic tool (N clicks, geometry fields by name). For a proper one:

1. `registerAnnotationTool({...})` in `core/annotation-tools.ts` (label, clicks, geometry fields,
   optional `reproject` and `sceneShape`);
2. optionally an entry in `ui/overlays.ts` for a custom look on the frame.

### Using the app

- Left pane: video drop-down, the frame (drag = pan, wheel = zoom, double-click = fit, loupe at the
  cursor for sub-pixel placement), slider (trail colours, white ticks at trail boundaries, dots at
  annotated frames; thumbnails while scrubbing, the full frame 180 ms after the selection settles).
- Keys: `←`/`→` step one frame (`Shift` = 10), `Home`/`End`, `Esc` cancels the draft, then the
  tool; `Del`/`Backspace` removes the last draft point or the selected annotation.
- Annotate: pick a tool, click (1 or 2 points), then choose the object (existing or a new id) and
  the feature (existing = another sighting; new = enter the geometry in metres or tick
  "Estimate the geometry").
- After a solve, annotations are coloured by residual (green χ² ≤ 4, amber ≤ 16, red above) and
  solved features are reprojected (magenta, dashed).
- Right pane: one dot per camera pose coloured by trail, axes + viewing pyramid at the selected
  frame, objects and features; click a dot to select its frame. World is Z up.
- The UI shows degrees and metres; the API gets radians and metres.
