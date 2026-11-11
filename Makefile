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

.PHONY: setup typecheck lint test

# Install both environments from their committed lockfiles.
setup:
	$(UV) sync $(UV_DIR) $(UV_FLAGS)
	$(NPM) $(FE_DIR) install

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
