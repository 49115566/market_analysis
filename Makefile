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

# Both environments are installed from their committed lockfiles, and only when one is
# missing, so a checkout with no `.venv` and no `node_modules` still runs every tier.
# The stamp is a file the installer writes on success rather than the directory itself:
# an existing-but-empty `node_modules` would otherwise look like a finished install.
# Both stamps live inside gitignored trees, so neither can be committed.
UV_STAMP := backend/.venv/pyvenv.cfg
NPM_STAMP := frontend/node_modules/.package-lock.json
ENV_STAMPS := $(UV_STAMP) $(NPM_STAMP)

.PHONY: setup build run typecheck lint test

# Install both environments from their committed lockfiles. Idempotent: the work is in
# the two stamp rules below, so a second `make setup` does nothing.
setup: $(ENV_STAMPS)
	@echo "environments are installed from backend/uv.lock and frontend/package-lock.json"

# Re-install only when the lockfile or the manifest is newer than the stamp. `npm ci`
# (not `install`) so a lockfile that drifted from package.json fails instead of being
# silently rewritten; `--locked` is uv's equivalent.
$(UV_STAMP): backend/uv.lock backend/pyproject.toml
	$(UV) sync $(UV_DIR) $(UV_FLAGS)

$(NPM_STAMP): frontend/package-lock.json frontend/package.json
	$(NPM) $(FE_DIR) ci

# Produce frontend/dist for the FastAPI process to serve.
build: | $(NPM_STAMP)
	$(FE_RUN) build

# One command: build the frontend, then serve both halves from one uvicorn process.
run: build
	$(UV_RUN) uvicorn app.main:app --host $(HOST) --port $(PORT)

# The environment stamps are order-only prerequisites: they run when an environment is
# missing, but their timestamps never make the tier itself look out of date.

# Static types over the app and the tests. The frontend half runs first so a
# broken JS/TS config fails before the slower Python pass.
typecheck: | $(ENV_STAMPS)
	$(FE_RUN) typecheck
	$(UV_RUN) mypy app tests

# Lint and formatting are separate lines so the failing half is named.
lint: | $(ENV_STAMPS)
	$(FE_RUN) lint
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .

# The suite is offline; nothing in this phase touches the network.
test: | $(ENV_STAMPS)
	$(FE_RUN) test
	$(UV_RUN) pytest -q
