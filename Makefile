# Local gates for the market analysis project.
# Every tier is `make <target>`, so `.agent/checks.json` stays shell-free.
#
# `--locked` (not `--frozen`) is deliberate: it is the flag that makes a lockfile
# drifting from pyproject.toml fail loudly, which is what the plan's D2 promises.

UV := uv
UV_DIR := --directory backend
UV_FLAGS := --locked
UV_RUN := $(UV) run $(UV_DIR) $(UV_FLAGS)

.PHONY: setup typecheck lint test

# Install the backend environment from the committed lock.
setup:
	$(UV) sync $(UV_DIR) $(UV_FLAGS)

# Static types over the app and the tests.
typecheck:
	$(UV_RUN) mypy app tests

# Lint and formatting are separate lines so the failing half is named.
lint:
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .

# The suite is offline; nothing in this phase touches the network.
test:
	$(UV_RUN) pytest -q
