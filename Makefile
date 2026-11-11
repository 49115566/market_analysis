# Local gates for the market analysis project.
# Every tier is `make <target>`, so `.agent/checks.json` stays shell-free.
#
# `--locked` (not `--frozen`) is deliberate: it is the flag that makes a lockfile
# drifting from pyproject.toml fail loudly, which is what the plan's D2 promises.

UV := uv
UV_DIR := --directory backend
UV_FLAGS := --locked
UV_RUN := $(UV) run $(UV_DIR) $(UV_FLAGS)

NPM := npm
FE_DIR := --prefix frontend
FE_RUN := $(NPM) $(FE_DIR) run

# Defaults mirror DEFAULT_HOST/DEFAULT_PORT in backend/app/config.py; override with
# `PORT=9000 make run`.
HOST ?= 127.0.0.1
PORT ?= 8000

.PHONY: setup build run typecheck lint test

# Install both environments from their committed lockfiles.
setup:
	$(UV) sync $(UV_DIR) $(UV_FLAGS)
	$(NPM) $(FE_DIR) install

# Produce frontend/dist for the FastAPI process to serve.
build:
	$(FE_RUN) build

# One command: build the frontend, then serve both halves from one uvicorn process.
run: build
	$(UV_RUN) uvicorn app.main:app --host $(HOST) --port $(PORT)

# Static types over the app and the tests. The frontend half runs first so a
# broken JS/TS config fails before the slower Python pass.
typecheck:
	$(FE_RUN) typecheck
	$(UV_RUN) mypy app tests

# Lint and formatting are separate lines so the failing half is named.
lint:
	$(FE_RUN) lint
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .

# The suite is offline; nothing in this phase touches the network.
test:
	$(FE_RUN) test
	$(UV_RUN) pytest -q
