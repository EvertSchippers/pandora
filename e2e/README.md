# End-to-end tests

`render.py` renders a camera moving through a textured room (`equirect_360` or `pinhole`) and
writes the clip together with its ground truth. `test_stack.py` takes those clips through the real
stack — container image, or server process + engine binary + UI bundle — over HTTP and through
the UI in a browser, and compares the exported poses with the truth.

```sh
# against the built image (what CI does)
docker build -t pandora-toolbox:ci .
cd server && PANDORA_E2E_IMAGE=pandora-toolbox:ci uv run pytest ../e2e -s

# against this checkout (needs engine/build/pandora-engine and ui/dist)
cd server && uv run pytest ../e2e -s

# against a running server; restart and cache tests are skipped
cd server && PANDORA_E2E_URL=https://pandora-toolbox.fly.dev PANDORA_E2E_TOKEN=… uv run pytest ../e2e -s
```

The browser pass needs `npm ci` in `ui/` and Playwright's Chromium (`npx playwright install chromium`).
Tolerances are stated at the top of `test_stack.py`. `stress.py` runs one long, high-resolution clip
and reports timings and disk usage (not part of CI).
