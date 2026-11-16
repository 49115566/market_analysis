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

.PHONY: setup build run typecheck lint test ingest ingest-full health offline-ingest analysis rules e2e e2e-db e2e-serve

# Extra flags for the refresh targets, empty by default: `INGEST_FLAGS="--only gold" make
# ingest`, or `make ingest INGEST_FLAGS="--db /tmp/scratch.db"`.
INGEST_FLAGS ?=

# Extra flags for `make analysis`. This variable exists because make swallows the CLI's own
# `--only`: `make analysis --only sp500` is parsed by make and dies with
# `unrecognized option '--only'` before the recipe runs. `ANALYSIS_FLAGS="--only sp500" make
# analysis` is the spelling that works, and it is the same house pattern as INGEST_FLAGS.
ANALYSIS_FLAGS ?=

# Extra flags for `make rules`, and for the same reason: `make rules --show` would be parsed by make
# and die before the recipe runs. `RULE_FLAGS="--show" make rules`, or
# `make rules RULE_FLAGS="--set pace_drawdown=0.2"`. A re-weighting needs two names in one command
# because the weights must total 8: RULE_FLAGS="--set pace_weight_drawdown=3 --set pace_weight_slope=1".
RULE_FLAGS ?= --show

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

# The suite is offline; nothing in this phase touches the network. The browser suite runs third in
# the frontend half — after `vitest run` and before the slower Python pass — and is skip-guarded by
# its own preconditions, so on a clean checkout it starts no server and passes with one skip.
test: | $(ENV_STAMPS)
	$(FE_RUN) test
	$(FE_RUN) test:e2e
	$(UV_RUN) pytest -q

# --- Operator commands: these reach the network, unless the target says otherwise. ---------
# Every one of them runs the single CLI in `backend/app/ingest/cli.py`; there is no shell logic
# and no second code path here, so the behaviour a target has is the behaviour the CLI has.

# Bring the stored series up to date. TTL-respecting on purpose: a series refreshed inside
# `REFRESH_TTL_HOURS` (default 24) is skipped, which is the same plan the phase-5 startup hook
# will follow. The budget stays at the CLI default (90 s, checked between series) because that is
# what phase 5 will inherit: a throttled source must not hold the terminal for minutes.
#
# A run cut short by the budget is resumable, not lost — run `make ingest` again and the series
# that already landed are skipped by the TTL while the ones never reached are fetched. The
# closing `run ... N of 21 series; not attempted: ...` line names them.
ingest: | $(ENV_STAMPS)
	$(UV_RUN) python -m app.ingest.cli refresh $(INGEST_FLAGS)

# Re-fetch every series' whole history, ignoring both the TTL and the stored last date. This is
# the idempotence check: two of these must leave identical `make health` counts.
#
# Its purpose is a *complete* re-fetch, so the budget is deliberately generous rather than the
# CLI's 90 s: twenty-one series at >= 2 s/host against a throttled Yahoo exceeds 90 s on its own,
# and an idempotence check that quietly stopped at sixteen series would prove nothing. A
# `--max-seconds` in INGEST_FLAGS overrides it, since argparse keeps the last occurrence.
ingest-full: | $(ENV_STAMPS)
	$(UV_RUN) python -m app.ingest.cli refresh --full --max-seconds 600 $(INGEST_FLAGS)

# What is actually stored, per registry series. Read-only: it opens the database but never
# creates a schema, so before the first ingest it exits 2 naming `make ingest`.
health: | $(ENV_STAMPS)
	$(UV_RUN) python -m app.ingest.cli health

# Re-ingest every series from the committed bundle in `backend/app/data/reference/`, with no
# HTTP client constructed at all. `OFFLINE=1 make ingest` is the same run by environment.
offline-ingest: | $(ENV_STAMPS)
	$(UV_RUN) python -m app.ingest.cli refresh --offline

# Statistics and crash episodes for one stored series, read off the database `make ingest`
# filled. Read-only, so it opens the database and never creates a schema: before the first
# ingest it exits 2 naming `make ingest`, like `make health` does.
#
# `--only` is required by the CLI and must travel through ANALYSIS_FLAGS, not after the target
# name (see the comment on that variable): `ANALYSIS_FLAGS="--only sp500" make analysis`.
analysis: | $(ENV_STAMPS)
	$(UV_RUN) python -m app.analysis.cli analyze $(ANALYSIS_FLAGS)

# Show, set or reset the tunable rule thresholds behind the pace and urgency reads. **This is the
# one target that writes to the database**: unlike `analysis` and `health` it creates the schema it
# needs, and it validates a whole candidate set before persisting any of it, so a refused weight
# total or a non-monotone band cut is reported rather than stored.
#
# With no flags it prints every threshold's resolved value and its source (`default`, `global` or
# `market`). The editing spellings, all through RULE_FLAGS for the `--only` reason above:
#
#   make rules RULE_FLAGS="--set pace_drawdown=0.2"                     # global
#   make rules RULE_FLAGS="--set pace_drawdown=0.2 --only sp500"        # that market only
#   make rules RULE_FLAGS="--set pace_weight_drawdown=3 --set pace_weight_slope=1"
#   make rules RULE_FLAGS="--reset"                                     # back to the defaults
#   make rules RULE_FLAGS="--reset --only sp500"    # forget one market, keep the global values
rules: | $(ENV_STAMPS)
	$(UV_RUN) python -m app.analysis.cli thresholds $(RULE_FLAGS)

# --- The browser suite (`frontend/e2e/`): an operator target, not a tier. --------------------
#
# `make test` runs the spec too, but only when its prerequisites are present; it skips with a reason
# otherwise, which is what keeps a clean checkout's tier green and offline. This target is the
# *unconditional* spelling (plan D5): it sets E2E_REQUIRE=1, so a missing `dist` or browser fails
# with the actionable sentence rather than reporting a skip as a pass.
#
# Prerequisites, once per machine: `make build` (Playwright serves the built bundle) and
# `npx playwright install chromium`. Then, offline and with no flags: `make e2e`.
#
# The scratch database is `data/e2e.db` — gitignored, beside the real one, and deleted before each
# run so a run never inherits a database an older bundle filled. Its `-wal`/`-shm` siblings go with
# it: SQLite recreates them, and a leftover WAL from a killed run would be read as part of the new
# database.
#
# The path is **absolute**, and that is load-bearing rather than tidiness: `UV_RUN` is
# `uv run --directory backend`, so a relative `--db` would land at `backend/data/e2e.db`, while the
# server resolves a relative `DB_PATH` against the repository root (`config.py`'s `_env_path`) and
# would open `<repo>/data/e2e.db`. Two halves of one run reading two different databases is a smoke
# test against an empty store, which is how this was found.
#
# **The port is overridable, and that is what lets two checkouts share a machine.** The database path
# is per-worktree by construction (`$(CURDIR)`), so the port is the one resource two concurrent runs
# would fight over: the second one fails to bind 4399. `make e2e E2E_PORT=4501` (or
# `E2E_PORT=4501 make e2e`) moves all three halves of the run together — `playwright.config.ts` reads
# the variable for its `baseURL` and the `webServer`'s `PORT`, and `e2e-serve` passes it to uvicorn.
# All three, or none: a run where only some of them moved points the browser at an origin nothing
# answers on, which reads as a `webServer` timeout rather than as a port mistake.
E2E_DB := $(CURDIR)/data/e2e.db
E2E_PORT ?= 4399
# `?=` yields an empty value for an empty override (`E2E_PORT= make e2e`), which would hand
# `e2e-serve` a `--port ` with no number while the config fell back to 4399 — the same split-brain.
# `override` so this wins over a command-line assignment too, not just an environment one.
ifeq ($(strip $(E2E_PORT)),)
override E2E_PORT := 4399
endif

e2e-db: | $(ENV_STAMPS)
	rm -f $(E2E_DB) $(E2E_DB)-wal $(E2E_DB)-shm
	$(UV_RUN) python -m app.ingest.cli refresh --offline --db $(E2E_DB)

# Serve the built bundle over that database, offline. Deliberately **not** `make run`: that target is
# `run: build`, and rebuilding on every browser run would both slow it and make the "frontend/dist
# exists" precondition circular. Both `PORT` (what `config.py` reads) and `--port` (what uvicorn binds)
# come from `$(E2E_PORT)`, which is the same variable `playwright.config.ts` reads for its `baseURL`,
# so the whole run lands on one port.
e2e-serve: e2e-db
	DB_PATH=$(E2E_DB) OFFLINE=1 PORT=$(E2E_PORT) $(UV_RUN) uvicorn app.main:app --host 127.0.0.1 --port $(E2E_PORT)

# `E2E_PORT` is passed explicitly rather than left to make's own export rule. make does export a
# variable that came from the environment or the command line, so this line is redundant for those
# two spellings — but not for the default, and not for a reader. Spelled here, the variables a run
# needs are visible in one recipe, and a makefile whose export policy changed would not silently
# point the browser at a port the server is not on.
e2e: | $(ENV_STAMPS)
	E2E_REQUIRE=1 E2E_PORT=$(E2E_PORT) $(FE_RUN) test:e2e
