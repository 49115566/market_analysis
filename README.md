# market_analysis

A local, single-user dashboard for tracking market behaviour over time. Built to give a
mechanical summary of past behaviour — not a forecast, and not financial advice.

**Phase 2 status:** the skeleton plus a data pipeline. One API route (`GET /api/health`) and
an app shell served by one process, and behind it a SQLite database at `data/market.db`
filled by an ingest CLI over a curated registry of 21 series — twenty markets plus the
10-year Treasury yield as a yield-measure context series. Every series carries a health
record and a closed set of quality flags. There is no chart and no analysis yet; those
arrive in later phases. See [Data ingestion](#data-ingestion).

## Prerequisites

- **Python 3.12 or newer** (`backend/pyproject.toml` requires `>=3.12`).
- **Node 24.15 or newer.** `frontend/package.json` declares `>=24.15.0`; this repository
  was tested on 24.18.0, which is what `.nvmrc` pins (`nvm use`).
- **GNU `make`**.
- **`uv`** for the Python side. See [Without `uv`](#without-uv) if it is not installed.

The first run of anything installs from the committed lockfiles
(`backend/uv.lock`, `frontend/package-lock.json`), so **it needs network access**. After
that the environments are reused and the test tier is entirely offline.

## Setup

```sh
make setup
```

Installs both halves from their lockfiles: `uv sync --directory backend --locked` and
`npm --prefix frontend ci`. It is idempotent — the work happens through install stamps,
so a second `make setup` does nothing. The targets fail loudly (rather than re-resolving)
if a lockfile has drifted from its manifest; the fix is `uv lock --directory backend` or
`npm --prefix frontend install`.

## Build and serve

```sh
make run
```

One command: builds `frontend/dist` with Vite, then starts a single uvicorn process that
serves both the API and the built shell. Open **http://127.0.0.1:8000**. The API answers
at `/api/health` (`{"status":"ok"}`); any other path returns the shell, so client-side
routes work on a reload. `/docs` is FastAPI's interactive API page.

`make build` produces `frontend/dist` without starting a server.

## The three tiers

Every tier is a `make` target run from the repository root, which is exactly how
`.agent/checks.json` invokes them.

| Command | Covers |
| --- | --- |
| `make typecheck` | TypeScript project references (`tsc -b --noEmit`) over `frontend/src`, then `mypy` in strict mode over `backend/app` and `backend/tests`. |
| `make lint` | `oxlint --deny-warnings` on the frontend, then `ruff check .` and `ruff format --check .` in the backend. |
| `make test` | Vitest (jsdom + Testing Library) on the frontend, then `pytest -q` on the backend. Both are offline and use no network. |

Note on `make test` from a clean checkout: the two tests that assert the *real* built
shell is served are skipped while `frontend/dist` does not exist (450 passed, 2 skipped).
Run `make build` — or `make run` once — and they run, for 452 passed. A green
first run therefore does not by itself prove the shell is served.

## Data ingestion

The app tracks a curated registry of **21 series** — twenty markets and the 10-year Treasury
yield — from `backend/app/data/registry.yaml`. Each entry carries its id, name, asset class,
per-source symbols, currency, basis hint, measure, minimum history and a one-line note, and a
per-series source priority. The registry is the source of truth: adding a market is an edit
there, not a code change.

Four `make` targets drive it. They are thin wrappers around one CLI
(`backend/app/ingest/cli.py`), which is the only place the behaviour lives.

| Target | Runs | Use it when |
| --- | --- | --- |
| `make ingest` | `refresh` | Bringing the database up to date. Respects the TTL: a series refreshed inside `REFRESH_TTL_HOURS` (default 24) is skipped, not refetched. 90-second budget, so a throttled run covers fewer than 21 series and says which. |
| `make ingest-full` | `refresh --full --max-seconds 600` | You want every series' whole history re-fetched, ignoring both the TTL and the stored last date. This is the idempotence check — two of these must leave identical `make health` counts. |
| `make health` | `health` | You want to see what is actually stored. Read-only, and creates nothing. |
| `make offline-ingest` | `refresh --offline` | You want data without the network. Resolves everything from the committed bundle. |

`INGEST_FLAGS` appends to either refresh target, which is how you reach the flags the targets
do not spell out:

```sh
make ingest INGEST_FLAGS="--only gold"
make ingest INGEST_FLAGS="--force"
make ingest INGEST_FLAGS="--db /tmp/scratch.db"
make ingest-full INGEST_FLAGS="--max-seconds 0"   # no budget at all
```

### The three commands

```text
python -m app.ingest.cli refresh [--full] [--force] [--only SLUG] [--offline]
                                 [--max-seconds N] [--registry PATH] [--db PATH]
python -m app.ingest.cli health  [--json] [--registry PATH] [--db PATH]
python -m app.ingest.cli verify  [--min-years N] [--json] [--registry PATH] [--db PATH]
```

| Flag | Commands | Meaning |
| --- | --- | --- |
| `--full` | `refresh` | Re-fetch each series' whole history instead of appending since its last stored date. |
| `--force` | `refresh` | Refresh even a series whose last *successful* refresh is inside the TTL. A failed attempt never starts the TTL, so a broken series is retried without this. |
| `--only SLUG` | `refresh` | One registry series by id, e.g. `--only tnx`. An unknown slug is a run-level failure (exit 2). |
| `--offline` | `refresh` | Resolve every series from the bundled dataset with no HTTP source at all. `OFFLINE=1` in the environment does the same thing. |
| `--max-seconds N` | `refresh` | Wall-clock budget for the whole run, checked *between* series. Default `90`; `0` means no limit. See the note below. |
| `--min-years N` | `verify` | Apply this history threshold to every series instead of each entry's own `min_years`. Must be at least 1. |
| `--json` | `health`, `verify` | Print the rows as JSON instead of a table. The table's columns plus the fields it flattens away: `health` adds `name` and splits `last_refresh_at` from `last_refresh_status`; `verify` adds `basis_hint`, `threshold_years`, `note` and the per-source `attempts`. |
| `--registry PATH` | all three | Read a different registry file (default: the committed `registry.yaml`). |
| `--db PATH` | all three | Use a different SQLite file (default: `DB_PATH`, i.e. `data/market.db`). |

All three exit non-zero **only** on a run-level failure: an invalid registry, an unreachable
database, an unknown `--only` slug, or `health` against a database with no schema. A series
that no source could answer for is printed with its reason, recorded in the database, and the
command still exits 0. That distinction is the point — one throttled symbol out of twenty-one
is a data problem, not a broken command.

### What `verify` prints

`verify` fetches every registry series through its own source priority and prints one row per
series, **including the ones that failed**, which is the whole point of the table. It writes no
observations — a bar with no health record beside it is the half-state `refresh_runs` exists to
prevent — and it seeds only the `series` metadata table.

Ten columns:

| Column | Shows |
| --- | --- |
| `slug` | The registry id. |
| `source` | The adapter that answered, or `-`. |
| `rows` | Observations in the fetched history. |
| `first`, `last` | First and last date in it. |
| `years` | Span in years, to one decimal. |
| `basis` | `price` or `total_return`, decided by comparing `adjclose` to `close` in the payload. If the computed value disagrees with the registry's `basis_hint`, the cell reads `price (hint: total_return)` — the disagreement is shown, not resolved, because the hint is a statement about the instrument and the computed value is a statement about the payload. |
| `measure` | `price` or `yield`. |
| `currency` | ISO code from the payload, falling back to the registry. |
| `flags` | Comma-separated health flags, or `-`. |

Below the table comes a `notes:` block with one line per series that has something to explain:
the registry's own note, and one line per source that refused (`yahoo: GET ^GSPC: HTTP 429
after 3 attempts`). Failure text lives there rather than in a column because one long message
would push the table off the screen and hide the other twenty rows.

The last line is the count:

```text
21 series: 21 verified, 14 flagged
```

`verified` counts series that any source answered for; `flagged` counts series carrying at
least one flag. A flagged series is not a failed one — `price_only` on the S&P 500 is correct
and expected. Do not read `14 flagged` as fourteen problems.

### What `health` prints

`health` joins the registry against the stored health records and flags, in registry order. It
is a *left* join, so a series that never landed still gets a row — a missing series must be
visible rather than absent. It is strictly read-only: it opens the database but never creates
or migrates a schema, so a report cannot claim "0 rows" about data that was simply never
ingested. Before the first ingest it exits **2** with:

```text
no database at …/data/market.db; run `make ingest` first
```

That is correct behaviour, not breakage. Twelve columns: `slug`, `source`, `rows`, `first`,
`last`, `gaps`, `worst` (the longest gap, in days), `basis`, `measure`, `currency`,
`last_refresh` (timestamp plus that attempt's `ok`/`failed` status), and `flags`. It closes
with `21 series: 21 with data, 14 flagged`.

### The flags

The set is closed — `FLAGS` in `backend/app/ingest/health.py` — so a typo cannot invent a flag
no renderer knows. Thirteen strings:

| Flag | Means |
| --- | --- |
| `non_positive_price` | A price at or below zero. Not applied to yields, where `0.00%` is a real print. |
| `extreme_move` | A single-day move beyond `EXTREME_MOVE_PCT` (default 25%). |
| `duplicate_dates` | The same date appears more than once. |
| `out_of_order_dates` | Dates are not in ascending order. |
| `long_gap` | A stretch with more skipped sessions than the tolerance (5 business days for a daily series, 1 month for a monthly one). |
| `stale` | The last bar is more than 2 business days behind the expected last session (2 months for a monthly series). A series whose last bar is in the future is never stale. |
| `short_history` | The stored span is under the series' `min_years`. |
| `truncated_source` | The adapter capped its history — CoinGecko's keyless window, typically. |
| `price_only` | `adj_close` equals `close` throughout, so the series carries no dividends. The honest label for an index. Never set on a yield. |
| `adjustment_changed` | A 10-day overlap disagreed with what was stored, so the source rewrote its adjusted history and a full backfill was triggered. |
| `yield_series` | `measure: yield` — this is a rate, not a price, and it skips price validation and drawdown maths. |
| `all_sources_failed` | Every source in the series' priority refused. Always travels with `unverified`. |
| `unverified` | No source produced an answer. |

### Offline mode

`make offline-ingest`, `refresh --offline` and `OFFLINE=1` are the same run. It is structural,
not a filter: the command constructs only `BundledSource` and never builds an HTTP client, so
no code path that could reach the network exists during an offline run. A test blocks sockets
outright and proves it.

**What it does.** Reads the committed bundle in `backend/app/data/reference/` — per-series
`.csv.gz` plus a `manifest.json` that carries each file's SHA-256, row count, date range,
originating source and fetch timestamp. Every file's hash is checked against the manifest
before it is parsed, so a corrupt or hand-edited file raises rather than silently ingesting
wrong numbers. It resolves all 21 registry series.

**What it does not do.** It fetches nothing, and it cannot serve anything newer than the
manifest's capture time — offline data is as fresh as the bundle, and says so: each series'
`last_refresh` reports when the data was really collected, not when you ran the command. A
series missing from the manifest is flagged and counted, not crashed on. And it is not a
substitute for a real refresh: the bundle is a snapshot, so a long-running offline-only setup
will drift stale while `stale` tells you it has.

Rebuilding the bundle needs network and is a deliberate, separate act — the generator is
`backend/scripts/build_reference_data.py`, which fetches politely, resumes series already
present and fresh, writes deterministic gzip so a pure resume leaves the tree byte-identical,
and exits non-zero on a partial bundle. Its output is committed. Note that pytest does not
collect it, and that it is the one networked code path in the repository.

### Environment knobs

Settings are read once from the environment at import time (`backend/app/config.py`). Relative
paths resolve against the repository root, not the working directory.

| Variable | Default | Effect |
| --- | --- | --- |
| `DB_PATH` | `data/market.db` | The SQLite file every command reads and writes. |
| `OFFLINE` | off | Same as `--offline`. Truthy values are `1`, `true`, `yes`, `on`. |
| `REFRESH_TTL_HOURS` | `24` | How long a *successful* refresh keeps a series out of the next run. |
| `GAP_TOLERANCE_DAYS` | `2` | Business days of staleness before `stale` fires. Two is enough that an exchange holiday is not a false alarm. |
| `EXTREME_MOVE_PCT` | `25.0` | Single-day move, in percent, that earns `extreme_move`. |
| `SOURCE_MIN_INTERVAL_S` | `1.0` | Minimum spacing between requests to one host. Yahoo is always paced at 2 s regardless. |
| `FRED_API_KEY` | unset | Optional. Enables the keyed FRED requests; the keyless CSV path works without it. |

`FRED_API_KEY` is read from the environment only. It is never written to the database, never
committed, and never logged: the HTTP layer strips query strings from every error message
precisely because a keyed request carries the key there.

### A note on the clock and the budget

`--max-seconds` (default 90) stops a run cleanly *between* series, leaving untouched series'
health rows exactly as they were, so a half-updated series is not a possible outcome. This is
why phase 5 can call a refresh on app open without blocking the UI behind a throttled source.
The consequence to know about: a run cut short by the budget emits **no progress line at all**
for the series it never reached, so a short run can look shorter than the registry. The
closing summary names them:

```text
run 21/21: stopped on the 90s budget after 16 of 21 series; not attempted: reits, dollar_index, bitcoin, ethereum, tnx
run 1 (incremental) partial: 16 ok, 0 failed, 0 skipped of 21 series; 21 seeded
```

and the run row records `partial`. It is resumable, not lost: run `make ingest` again and the
series that already landed are skipped by the TTL while the ones never reached are fetched.
Raise the budget with `INGEST_FLAGS="--max-seconds 600"`, or `--max-seconds 0` for no limit at
all; on a throttled source, no limit can mean a long wait.

## Port and host

The server listens on `127.0.0.1:8000` by default, matching `DEFAULT_HOST`/`DEFAULT_PORT`
in `backend/app/config.py`. Both are env-overridable:

```sh
make run PORT=9000          # or: PORT=9000 make run
make run HOST=0.0.0.0 PORT=9000
```

The frontend dev server (`npm --prefix frontend run dev`, with a `/api` proxy) is pinned
to `http://127.0.0.1:8000` in `frontend/vite.config.ts`; if you move the backend port,
edit that proxy to match. `make run` does not use the dev server — it serves the build.

## Directory layout

Phase 2 state; later phases add to it.

```text
Makefile                     # setup, build, run, typecheck, lint, test + the ingest targets
.agent/checks.json           # declares the three tiers as `make <target>`
README.md
.nvmrc                       # Node 24.18.0
backend/
  pyproject.toml             # runtime deps, dev group, ruff/mypy/pytest config
  uv.lock                    # committed
  app/
    config.py                # host, port, db path, offline flag, refresh and validation knobs
    db.py                    # STRICT SQLite schema, user_version, WAL pragmas
    main.py                  # FastAPI app, health route, static mount, SPA fallback
    api/health.py            # GET /api/health
    ingest/
      cli.py                 # `refresh`, `health`, `verify` subcommands and their printers
      registry.py            # loads and validates registry.yaml, seeds the series table
      refresh.py             # TTL, per-series source walk, overlap check, progress events
      validate.py            # the five data-quality rules
      health.py              # the closed flag set and the health record
      store.py               # upserts, range reads, health and run bookkeeping
    sources/
      base.py                # Point/SourceSeries/Source contract and the two error classes
      http.py                # the one httpx client: UA, timeout, pacing, backoff
      yahoo.py               # primary source, full-history via negative period1
      stooq.py               # fixture-tested; behind a JS proof-of-work wall
      coingecko.py           # one-year crypto cross-check
      fred.py                # FRED, keyless CSV or keyed JSON
      bundled.py             # the committed offline dataset, checksum-verified
    data/
      registry.yaml          # the 21 tracked series
      reference/             # committed offline bundle: manifest.json, demo/*.csv.gz, CPI CSV
  scripts/
    build_reference_data.py  # rebuilds the bundle; the one networked code path
  tests/                     # unit and integration tests; all offline
frontend/
  package.json               # scripts: dev, build, typecheck, lint, test
  package-lock.json          # committed
  vite.config.ts             # react plugin, /api proxy, Vitest config
  index.html
  src/                       # main.tsx, App.tsx, App.test.tsx, index.css, test-setup.ts
  tsconfig*.json             # project references
backend/.venv/               # generated by `make setup`, gitignored
frontend/node_modules/       # generated by `make setup`, gitignored
frontend/dist/               # generated by `make build` / `make run`, gitignored
data/                        # runtime database from the ingest targets, gitignored
```

## Without `uv`

The `make` targets invoke `uv` directly, so this path means running the underlying
commands yourself. `--group` needs a current pip: the one bundled with Python 3.12's
`venv` (24.0) rejects it, hence the upgrade step:

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e . --group dev
```

Then run the pieces individually: `.venv/bin/mypy app tests`, `.venv/bin/ruff check .`,
`.venv/bin/ruff format --check .`, `.venv/bin/pytest -q`, and
`.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000`. The frontend half needs
only Node: `npm --prefix frontend ci`, then `run build`, `run typecheck`, `run lint`,
`run test`.

## Troubleshooting

- **Install fails offline.** The first run needs network; see Prerequisites.
- **`--locked` error from `uv`, or `npm ci` says the lockfile is out of sync.** The
  lockfile drifted from its manifest. Regenerate it with `uv lock --directory backend`
  or `npm --prefix frontend install`, and commit the result.
- **`address already in use` on port 8000.** Something else holds the port; stop it or
  run with `PORT=9000`.
- **A `StarletteDeprecationWarning` about `httpx` in the test output.** Expected and
  harmless in this phase.
