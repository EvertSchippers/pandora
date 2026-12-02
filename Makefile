# Pandora ToolBox — common tasks. `make help` lists them.
SHELL := /bin/bash
GIT_SHA ?= $(shell git rev-parse HEAD 2>/dev/null || echo local)
JOBS ?= $(shell nproc 2>/dev/null || echo 2)
IMAGE ?= pandora-toolbox:local
DATA ?= $(CURDIR)/data

.PHONY: help dev up down image engine ui server-deps run test test-engine test-server test-ui test-contracts e2e e2e-image stress

help:
	@awk -F':.*## ' '/^[a-z0-9-]+:.*## /{printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

dev: engine ui server-deps run ## build engine + UI natively and run the server on :8080 (state in ./data)

run: ## run the server from this checkout (needs `make engine ui server-deps` once)
	cd server && PANDORA_DATA_DIR=$(DATA) PANDORA_ENGINE_BIN=$(CURDIR)/engine/build/pandora-engine \
	  PANDORA_UI_DIR=$(CURDIR)/ui/dist PANDORA_GIT_SHA=$(GIT_SHA) uv run python -m pandora_server

up: ## docker compose up --build (state in ./data)
	GIT_SHA=$(GIT_SHA) docker compose up --build

down: ## stop the compose stack
	docker compose down

image: ## build the image
	docker build --build-arg GIT_SHA=$(GIT_SHA) -t $(IMAGE) .

engine: ## Release build of the engine (engine/build/pandora-engine)
	cd engine && cmake --preset release -DPANDORA_GIT_SHA=$(GIT_SHA) && cmake --build --preset release -j$(JOBS)

ui: ## production bundle (ui/dist)
	cd ui && npm ci && VITE_PANDORA_GIT_SHA=$(GIT_SHA) npm run build

server-deps: ## create server/.venv
	cd server && uv sync

test: test-contracts test-engine test-server test-ui ## all unit/integration suites

test-contracts:
	cd server && uv run python ../contracts/check.py

test-engine:
	PANDORA_PYTHON=$(CURDIR)/server/.venv/bin/python engine/tools/ci.sh $(JOBS)

test-server:
	cd server && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports && uv run pytest

test-ui:
	cd ui && npm run api:check && npm run lint && npm run typecheck && npm test && npm run e2e

e2e: ## end-to-end tests against this checkout (engine/build + ui/dist)
	cd server && uv run pytest ../e2e -s

e2e-image: ## end-to-end tests against the built image
	cd server && PANDORA_E2E_IMAGE=$(IMAGE) uv run pytest ../e2e -s

stress: ## one 4K, 600-frame clip through the image; prints timings and disk usage
	cd server && uv run python ../e2e/stress.py --image $(IMAGE) --work $(CURDIR)/data-stress
