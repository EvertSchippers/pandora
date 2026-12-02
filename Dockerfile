# syntax=docker/dockerfile:1.7
#
# Pandora ToolBox: UI + server + estimation engine in one image.
#
#   docker build -t pandora-toolbox --build-arg GIT_SHA=$(git rev-parse HEAD) .
#   docker run --rm -p 8080:8080 -v "$PWD/data:/data" -e PANDORA_API_TOKEN=secret pandora-toolbox
#
# Stages: (1) engine — static Release binary, (2) ui — production bundle, (3) runtime — slim
# Python with ffmpeg. GIT_SHA is the version stamp shown by /healthz and in the UI; it is applied
# late in each stage so that the expensive layers stay cached when only the commit changes.

# ---- 1. estimation engine ---------------------------------------------------------------------
# Ubuntu 24.04 = the toolchain the engine is developed and tested with (GCC 13, CMake 3.28).
# The binary is linked fully statically, so the runtime image needs nothing from this stage.
FROM ubuntu:24.04 AS engine
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      build-essential cmake ninja-build git ca-certificates xz-utils \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src/engine
COPY engine/ ./
# Parallel compile jobs: all cores the build is allowed to use, unless told otherwise.
ARG ENGINE_JOBS=""
# Third-party sources (Eigen, g2o, nlohmann/json; pinned in cmake/deps.cmake) are fetched and built
# here by CMake FetchContent. This layer is reused as long as nothing under engine/ changes.
RUN cmake -S . -B /build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release -DPANDORA_LTO=ON -DPANDORA_STATIC=ON -DPANDORA_BUILD_TESTS=OFF \
 && cmake --build /build --target pandora-engine -j "${ENGINE_JOBS:-$(nproc)}"
ARG GIT_SHA=unknown
# Version stamp: recompiles one translation unit and relinks (dependencies stay built).
RUN cmake -S . -B /build -DPANDORA_GIT_SHA="${GIT_SHA}" \
 && cmake --build /build --target pandora-engine -j "${ENGINE_JOBS:-$(nproc)}" \
 && strip /build/pandora-engine \
 && /build/pandora-engine capabilities | grep -q '"format_version"'

# ---- 2. UI bundle -----------------------------------------------------------------------------
FROM node:22-bookworm-slim AS ui
WORKDIR /src/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
ARG GIT_SHA=unknown
RUN VITE_PANDORA_GIT_SHA="${GIT_SHA}" npm run build

# ---- 3. runtime -------------------------------------------------------------------------------
FROM python:3.12-slim-trixie AS runtime
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv

# The server process runs as this unprivileged user (see docker-entrypoint.sh).
RUN groupadd --system --gid 10001 pandora \
 && useradd --system --uid 10001 --gid pandora --home-dir /app --no-create-home pandora \
 && mkdir -p /data && chown pandora:pandora /data

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
# dependencies first (cached until the lock file changes), then the package itself
COPY server/pyproject.toml server/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY server/pandora_server ./pandora_server
RUN uv sync --frozen --no-dev --no-editable

COPY contracts/solution.schema.json contracts/problem.schema.json /app/contracts/
COPY --from=engine /build/pandora-engine /usr/local/bin/pandora-engine
COPY --from=ui /src/ui/dist /app/ui
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# Strip CRs in case the build context came from a Windows checkout (a CRLF shebang fails to exec).
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
 && chmod 0755 /usr/local/bin/docker-entrypoint.sh /usr/local/bin/pandora-engine

ARG GIT_SHA=unknown
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PANDORA_DATA_DIR=/data \
    PANDORA_ENGINE_BIN=/usr/local/bin/pandora-engine \
    PANDORA_UI_DIR=/app/ui \
    PANDORA_CONTRACTS_DIR=/app/contracts \
    PANDORA_HOST=0.0.0.0 \
    PANDORA_PORT=8080 \
    PANDORA_GIT_SHA=${GIT_SHA}
LABEL org.opencontainers.image.title="Pandora ToolBox" \
      org.opencontainers.image.revision="${GIT_SHA}"

VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "pandora_server"]
