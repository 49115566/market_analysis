# market_analysis

A local, single-user dashboard for tracking market behaviour over time. Built to give a
mechanical summary of past behaviour — not a forecast, and not financial advice.

**Phase 5 status:** the skeleton, a data pipeline, an analysis layer and the JSON API over it. An
API of twenty routes and an app shell served by one process, and behind it a SQLite database at
`data/market.db` filled by an ingest CLI over a curated registry of 21 series — twenty markets
plus the 10-year Treasury yield as a yield-measure context series. Every series carries a health
record and a closed set of quality flags. On top of that sits `backend/app/analysis/`: pure
functions for inflation and USD adjustment, crash episodes under two definitions, trend and
underwater statistics, and cross-market correlation — reachable from a terminal through
`make analysis`, which prints the statistics block and the episode table for one stored series.
There is still no chart; those are phase 6. See [The API](#the-api), [Data ingestion](#data-ingestion)
and [Analysis](#analysis).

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
serves both the API and the built shell. Open **http://127.0.0.1:8000**. The API answers under
`/api` — twenty routes, listed in [The API](#the-api) — and a path outside `/api` returns the
shell, so client-side routes work on a reload. An unknown `/api/*` path is a **404 JSON**, not the
shell, so an API typo cannot masquerade as a page. `/docs` is FastAPI's interactive API page.

`make build` produces `frontend/dist` without starting a server.

## The API

Twenty routes under `/api`, one per job. `/docs` serves the same table interactively, and
`backend/tests/test_api_contracts.py` asserts this list against the app's own route table in **both**
directions — a route added without a contract case fails the suite, and so does a declared route the
app does not serve.

**Markets.** The registry joined with what is stored.

| Method | Path | Answers |
| --- | --- | --- |
| `GET` | `/api/markets` | Every registry entry: id, name, asset class, measure, currency, note, health summary, flags, pace badge. |
| `GET` | `/api/markets/{id}` | One market: the same metadata, its health record, flags, `source_span` and `min_years`. |
| `GET` | `/api/markets/{id}/series` | The adjusted series under a view, as `{dates, values, meta, view, warnings}`. |
| `GET` | `/api/markets/{id}/stats` | The eighteen statistics under a view, with the window that produced them. |
| `GET` | `/api/markets/{id}/episodes` | The episode table; `both=true` adds the other crash definition in the same response. |
| `GET` | `/api/markets/{id}/pace` | Buy pace and sell urgency, each with its full why-breakdown, plus the thresholds in force. |
| `POST` | `/api/markets/{id}/backtest` | One of the two modes: paired curves, summary, assumptions, `in_sample`. |
| `GET` | `/api/markets/{id}/peaks` | The all-time high with its date and both ages, and one peak/trough row per calendar year over a one-year window. |

`{id}` is the registry slug (`sp500`, `tnx`, …). Every route above accepts the same **view query
parameters**, which are the analysis layer's own vocabulary and its own defaults: `basis`
(`price`/`total_return`), `deflation` (`nominal`/`real`), `currency` (`native`/`usd`), `start`,
`end`, `rebase_at`, `moving_average`, `smooth`, `axis` (`linear`/`log`), `crash`
(`percentage`/`volatility`), `crash_threshold`, `volatility_k`. Omitting all of them is the default
view, field for field. `POST .../backtest` takes its own JSON body for the money side
(`{"mode": "contributions"}` or `{"mode": "lump_sum", "lump_sum_date": "…"}`) and keeps the view in
the query string, so one spelling of a view serves every route.

**Settings and keys.**

| Method | Path | Answers |
| --- | --- | --- |
| `GET` | `/api/settings` | Refresh policy, crash defaults, backtest assumptions, rule thresholds with their sources, and the masked key list. |
| `PUT` | `/api/settings/thresholds` | Set one or more thresholds; validates the whole candidate set, then persists. |
| `POST` | `/api/settings/thresholds/reset` | Reset every override, or one market's. |
| `GET` | `/api/settings/keys` | The masked key list (also inside `/api/settings`). |
| `POST` | `/api/settings/keys` | Add or replace one provider key; returns the masked record only. |
| `POST` | `/api/settings/keys/{provider}/test` | Test a stored key against its provider; `ok`/failure and a message. |
| `DELETE` | `/api/settings/keys/{provider}` | Remove one key; `404` when there was none. |

**Health and refresh.**

| Method | Path | Answers |
| --- | --- | --- |
| `GET` | `/api/health` | Process up, `as_of`, `stale`, per-series staleness counts, `offline`, refresh-in-progress. |
| `POST` | `/api/refresh` | Start a run (`full`, `force`, `only`, `offline`); `202` with the run id. |
| `GET` | `/api/refresh/latest` | The most recent run, so a page reload can resume a progress view. |
| `GET` | `/api/refresh/{run_id}` | One run's snapshot: status, counts, per-series rows so far. |
| `GET` | `/api/refresh/{run_id}/events` | SSE stream of progress frames, ending with `run_done`. |

**Refusals are statuses, not prose.** A request the app declines is a small JSON body of the shape
`{"detail": "…"}` and one of:

| Status | Means |
| --- | --- |
| `404` | An unknown market slug, an unknown keyed provider, or no run/key with that id. The message names the ids that do exist. |
| `409` | The series exists but must not go through price maths (a `measure: yield` series such as `tnx`), a refresh is already running, or a write needs a database that has not been ingested yet. |
| `422` | A refused view setting, a refused backtest term, or a malformed request body. `loc` names the offending parameter so a UI can point at the right control. |
| `400` | An unknown `only` slug on a refresh trigger, naming the registry's ids. |

The handlers live in one place (`backend/app/main.py`), so they answer the same way on every route,
and none of them echoes a request body or a traceback — see [Keys](#keys-stored-locally-and-masked).

### Keys: stored locally, and masked

A provider key is the one secret this app holds. Four rules, and the first two are load-bearing:

- **A key travels in a JSON body only.** Never a query parameter and never a path segment.
  `uvicorn`'s access log records the request line, query string included, so a `?api_key=…` route
  would write the key to the console on every request with no logging configuration involved. The
  add route is a `POST` with a body; the test and remove routes name the *provider* in the path and
  read the stored key themselves. This is enforced by a test, not only by this paragraph.
- **A key is returned only masked** — a fixed bullet string and the last four characters, enough to
  tell two stored keys apart and nothing more. No response model has a field for an unmasked key.
  `GET /api/settings/keys` on a fresh install answers `{"keys": []}`; after adding a key it answers
  `{"provider": "fred", "mask": "••••Y123", "added_at": "…", "used_by": []}` and never the value.
- **It is stored in plaintext in the local SQLite file** (`provider_key`, schema version 3). That is
  a deliberate trade for a single-user local app with no accounts, but it is a trade, not a
  reassurance: anyone who can read `data/market.db` can read the key.
- **The database file and its WAL sidecars are `chmod 0600`** after a key is written. This is a
  *reduction* rather than an elimination: it keeps other users on the machine out, and it says
  nothing about a backup, a copied file, or a filesystem that ignores modes. SQLite writes to
  `market.db-wal` while a connection is open, which is why the mode is applied to the sidecars too.

`used_by` is `[]` for `fred` today, and that is an honest answer: no registry entry lists `fred` in
its source priority, so a stored FRED key currently changes no fetch. The key is accepted, stored,
masked and testable; it is unused. Making it *used* is a registry edit with its own validation and
its own phase.

The belt that keeps a key out of log lines this codebase does not write (`httpx`'s access line, a
uvicorn traceback) is `backend/app/redaction.py`: a record factory that rewrites any registered key
out of every record before a handler formats it. `backend/tests/test_no_key_leak.py` proves it by
storing a sentinel and asserting it appears in no response body, no response header and no captured
log record across every one of the twenty routes.

## The three tiers

Every tier is a `make` target run from the repository root, which is exactly how
`.agent/checks.json` invokes them.

| Command | Covers |
| --- | --- |
| `make typecheck` | TypeScript project references (`tsc -b --noEmit`) over `frontend/src`, then `mypy` in strict mode over `backend/app` and `backend/tests`. |
| `make lint` | `oxlint --deny-warnings` on the frontend, then `ruff check .` and `ruff format --check .` in the backend. |
| `make test` | Vitest (jsdom + Testing Library) on the frontend, then `pytest -q` on the backend. Both are offline and use no network. |

Note on `make test` from a clean checkout: the two tests that assert the *real* built
shell is served are skipped while `frontend/dist` does not exist (777 passed, 2 skipped).
Run `make build` — or `make run` once — and they run, for 779 passed. A green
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

`FRED_API_KEY` is read from the environment only. **The environment variable** is never written to
the database, never committed and never logged: the HTTP layer strips query strings from every error
message precisely because a keyed request carries the key there.

That is a statement about the environment variable, not about keys in general — since phase 5 a key
**can** be stored, in plaintext, in the local SQLite file through `POST /api/settings/keys`, and a
stored key is used in preference to nothing at all. See
[Keys: stored locally, and masked](#keys-stored-locally-and-masked) for what that does and does not
protect. `FRED_API_KEY` remains the CLI's path; the API and `make ingest` do not share storage.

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

## Analysis

`backend/app/analysis/` answers "what has this market actually done?" over the data `make ingest`
stored. Everything in it is pure: the maths modules take a series and return numbers, read no
clock, open no file and touch no database, and the CLI at `backend/app/analysis/cli.py` is the one
place the registry, the database and the committed reference data are wired together.

```sh
make analysis ANALYSIS_FLAGS="--only sp500"
```

Read the next paragraph before typing that: `--only` **must** travel through `ANALYSIS_FLAGS`.
`make analysis --only sp500` does not work — `make` consumes `--only` as its own option and dies
with `unrecognized option '--only'` before the CLI ever runs. This is the same house pattern as
`INGEST_FLAGS` on the ingest targets.

The target reads `data/market.db`, so run `make ingest` (or `make offline-ingest`) first. It is
strictly read-only: it opens the database and never creates a schema, so before the first ingest it
exits **2** with:

```text
no database at …/data/market.db; run `make ingest` first
```

exactly as `make health` does.

### What `analyze` prints

Up to four blocks and a trailer, narrowing from the measured history to what the rules say about it:
the statistics, the crash episodes, a **pace** read and a **sell-urgency** read, then — only when
`--backtest` is given — a backtest block. Then the header, which comes first and names the series,
its asset class and currency, the view it was analysed under, and the span the statistics cover:

```text
sp500: S&P 500 (equity, USD)
  basis=price, deflation=nominal, currency=native, axis=linear
  span 1927-12-30..2026-11-10: 17.66 -> 7520.93
```

Then the statistics block — all eighteen keys of the closed vocabulary, in reading order rather
than alphabetical, each in its own unit (`%` for returns, drawdowns and shares, `d` for day counts,
`-` for a statistic the history cannot support):

```text
statistics:
  cagr                6.32%
  cagr_20y            8.84%
  ...
  current_drawdown    -3.81%
  deepest_drawdown    -86.19%
  share_underwater    96.58%
  longest_underwater  9137 d
  all_time_high_age   35 d
  trend_deviation     71.91%
  percentile          99.67%
```

Then the episode table, whose heading states which definition produced it:

```text
episodes at 20.00%: 12 found, 12 recovered
  peak        trough      recovery    depth    peak>trough  trough>recovery  underwater
  1929-09-16  1932-06-01  1954-09-22  -86.19%  989 d        8148 d           9137 d
  1956-08-02  1957-10-22  1958-09-24  -21.47%  446 d        337 d            783 d
  ...
  2007-10-09  2009-03-09  2013-03-28  -56.78%  517 d        1480 d           1997 d
```

Peak 1929-09-16 → trough 1932-06-01 → recovery 1954-09-22 at −86.19 %, and 2007-10-09 →
2009-03-09 at −56.78 %: those two rows are the phase's proof that the definitions match history.
They are asserted by `tests/test_analysis_end_to_end.py` against the committed bundle, to ±2 pp.
A series with no episode at the chosen definition prints `episodes at …: none`, which is a finding
rather than an empty report. Finally a `warnings:` block appears when the pipeline had to shorten
the data, or when the stored flags say something about it.

### The flags

| Flag | Meaning |
| --- | --- |
| `--only SLUG` | **Required.** The registry series to analyse, e.g. `sp500`. Required rather than defaulted, because a report that does not say which series it described is worse than no report. An unknown slug lists every id the registry holds and exits 2. |
| `--real` | Deflate with the committed CPI index. The series is then truncated to the CPI's 1947-01-01 start. |
| `--total-return` | Read `adj_close` (dividends reinvested) instead of `close`. Only visible on a series whose two columns actually differ — the indices are flagged `price_only` for that reason. |
| `--usd` | Convert a non-USD series at the committed rate. Truncated to the rate's start: a USD DAX begins 1999-01-04 against its euro one's 1987-12-30. |
| `--start DATE`, `--end DATE` | The comparison window, inclusive at both ends (`YYYY-MM-DD`). Narrows the statistics block only. |
| `--rebase DATE` | Rescale so the first bar on or after `DATE` is 100. Levels change; every return, drawdown and volatility is unchanged. |
| `--moving-average N` | Add a trailing N-observation average as an **overlay**. It prints a level and a price-versus-average gap beside the series and leaves the statistics alone. |
| `--smooth N` | Analyse a trailing N-observation mean **instead of** the series. This one does change the statistics. |
| `--log` | Mark the axis as logarithmic. Display only: no statistic reads it. |
| `--crash {percentage,volatility}` | How an episode's threshold is set: a flat percentage, or a multiple of the series' own trailing volatility. |
| `--threshold F` | The flat crash threshold as a fraction (`0.2`). Defaults to the asset class' own — 20 % equities, 10 % bonds, 30 % crypto. |
| `--volatility-k F` | The multiple of trailing volatility a volatility-scaled crash needs (default `1.5`). Only read when `--crash volatility`. |
| `--backtest {contributions,lump-sum}` | Add a `backtest:` block. Without this flag no backtest runs, and no backtest block is printed. |
| `--monthly-amount F` | The contributions backtest's monthly budget (default `200`). |
| `--backtest-start DATE` | The contributions backtest's first month. A start earlier than the data changes nothing; a start after the last month is refused. |
| `--lump-sum F` | The lump-sum backtest's one-off amount (default `10000`). |
| `--lump-sum-date DATE` | **Required** by `--backtest lump-sum`, refused without it. Honoured at the first observation on or after that date, which is reported back. |
| `--registry PATH`, `--db PATH` | Read a different registry file or SQLite file. |

The `--backtest` family's four flags are refused when given without `--backtest`: a
`--monthly-amount` that silently changed nothing would leave a reader believing it had.

### Examples

The 1929 crash under the default view, and the same series in 1947 money:

```sh
make analysis ANALYSIS_FLAGS="--only sp500"
make analysis ANALYSIS_FLAGS="--only sp500 --real"
```

`--real` cannot show 1929 — the CPI starts in 1947 — so it says so instead of quietly shortening:

```text
sp500: S&P 500 (equity, USD)
  basis=price, deflation=real, currency=native, axis=linear
  span 1947-01-02..2026-11-10: 15.20 -> 478.70
...
warnings:
  real series starts 1947-01-01 (CPI)
```

Only the big ones, then the volatility-scaled definition instead:

```sh
make analysis ANALYSIS_FLAGS="--only sp500 --threshold 0.5"
make analysis ANALYSIS_FLAGS="--only sp500 --crash volatility --volatility-k 2"
```

The second is the one worth trying: `k` is a real yardstick, not a cosmetic knob. Bitcoin's own
volatility is high enough that a two-sigma fall is unreachable, so it reports **no episodes** at
`--volatility-k 2` — while sleepy bonds are judged on the same yardstick rather than against a
percentage chosen for equities.

```sh
make analysis ANALYSIS_FLAGS="--only bitcoin --crash volatility --volatility-k 2"
make analysis ANALYSIS_FLAGS="--only nikkei_225 --usd"    # warns: usd series starts 1971-01-05
```

### The pace and urgency reads

Every report now carries two rule reads, computed as of the series' **last observation** (never
today — no analysis function reads a clock):

```text
pace:
  very_slow    score 0.0000  (cut >= -inf)
  input             value      fires when    fired  weight
  drawdown          +0.0381    at least 0.1  no     2
  slope             -0.3799    at least 0    no     2
  volatility_ratio  +1.5694    at most 1     no     2
  recovery          +0.9619    at most 0.9   no     2
urgency:
  trim_faster  score 0.5000  (cut >= 0.5)
  input          value      fires when     fired  weight
  trend_stretch  +0.7191    at least 0.25  yes    2
  slope          -0.3799    at most 0      yes    2
  crash          +0.0381    at least 0     no     4
```

The buy pace has four inputs over five levels (`very_slow`, `slow`, `steady`, `fast`, `very_fast`)
and the sell urgency has three inputs over four (`hold`, `trim_slowly`, `trim_faster`, `sell_all`).
Each input line prints the number that was measured, the threshold it was compared against, the
direction of the comparison, whether it fired and the weight it carries — so a reader can disagree
with a *threshold* rather than with a verdict. The score is the weighted sum over the known inputs
against a total of 8, which makes every reachable score exact (`k/8`) and every band cut a value
rather than a float boundary.

Two states are printed explicitly rather than papered over:

- **Not measurable** — `not measurable as of <date>`. Never `very_slow` or `hold`: a band there
  would be a verdict about a market nobody measured. Short histories produce this and the warnings
  name the input (`bitcoin`'s first year has no 252-session volatility, so its
  `volatility_ratio` is unmeasurable rather than "normal").
- **Partially measurable** — an unknown input prints `-` with `unknown` beside it, fires nothing, and
  is left out of the score's denominator. The score is then over the *known* weights.

### The two backtests

```sh
make analysis ANALYSIS_FLAGS="--only sp500 --backtest contributions"
make analysis ANALYSIS_FLAGS="--only sp500 --backtest lump-sum --lump-sum-date 2000-01-03"
```

**Contributions** invests a monthly budget modulated by the buy pace: `very_slow` invests a quarter
of it, `fast` one and a half times, `very_fast` twice — and whatever is not invested stays in cash.
The un-deployed part staying in cash is what makes the comparison honest: both plans are given the
same total by construction, so "final value" compares two portfolios of the same size rather than
two different savings rates. The baseline invests the whole budget every month, with no cash.

**Lump sum** invests one amount at the entry date, then the sell urgency moves a stated fraction of
the holding to cash: `hold` nothing, `trim_slowly` a quarter, `trim_faster` half, `sell_all`
everything. The baseline buys and holds from the same date.

```text
backtest: contributions, sp500, in-sample=True
  assumptions: 200.00 a month, 10,000.00 lump sum, fees 0.00%, slippage 0.00%, cash 0.00% a year, no tax, fill daily_close
                         rule           baseline
  final value            43,972,759.25  44,200,284.27
  total contributed      237,600.00     237,600.00
  money-weighted return  7.54%          7.55%
  max drawdown           -56.74%        -56.75%
  time in market         98.31%         100.00%
  rule moves: 795  cash 6,100.00  invested 43,966,659.25
  in-sample: the rule was read from the same history it is backtested on
```

Four things in that block are worth reading carefully:

- **`total contributed` is printed twice, and is equal.** That is the budget-matching invariant
  rather than a coincidence, and printing both lets you check it instead of inferring it.
- **`time in market`** is a value-weighted exposure (the mean of invested ÷ total value), not a count
  of days. It is `100.00%` for any fully-invested baseline and moves exactly when the rule moves
  money.
- **`money-weighted return`** is the annualised IRR of the plan's own cash flows — contributions out,
  the final value back in. It is that plan's rate, not the market's, so a plan that sat in cash has a
  rate that says so. A `-` means there was no rate to report (no sign change in the flows), which is
  not the same as zero.
- **The drawdowns are on each plan's total value**, so a contribution plan's is muted by money
  flowing in. A modest plan drawdown beside a −57 % market is arithmetically true and substantively
  misleading; the number is computed this way because that is the plan's own path, and the caveat
  travels with it.

**The in-sample line is unconditional.** Both the block and the `warnings:` trailer always carry it:
the rule's thresholds were calibrated on the same history these numbers are measured against, so the
backtest describes what following the rule *would have* done to this particular past, not what it
will do. A block without that line is not a result.

**The lump-sum sell rule is one-way.** Cash raised by a sale is never re-invested, so a plan that
sells everything stays in cash for the rest of the history — which is why `--lump-sum-date` is
required rather than defaulted, and why the entry date is printed back. Re-entry on a buy signal is
a product decision nobody has made yet, and inventing it would be a rule that was never approved.

Two practical notes. A lump-sum run on a long history is slow — roughly 44 s on `sp500`'s 98.9
years, because each monthly decision rescans the crash episodes — so it is the one command in this
phase worth pointing at a shorter series or a `--start` window. And the assumptions are echoed
rather than assumed: no fee, no slippage, no tax and cash at 0 % are the defaults, printed on every
block, and a non-zero `--tax-rate` is refused outright because the project's non-goals forbid
tax-lot accounting.

### The `thresholds` command: the one thing that writes

```sh
make rules                                  # --show is the default: every value and its source
make rules RULE_FLAGS="--set pace_drawdown=0.2"
make rules RULE_FLAGS="--set pace_drawdown=0.2 --only sp500"
make rules RULE_FLAGS="--reset"
make rules RULE_FLAGS="--reset --only sp500"
```

Every threshold the two engines read is tunable — the seven input thresholds, the seven band cuts
and the seven weights, twenty-one names in all — and this is the only command that persists one.
Like `ANALYSIS_FLAGS`, `--only` has to travel through `RULE_FLAGS` or `make` eats it first.

```text
thresholds (global): 21 names
  pace_drawdown                 0.2          global
  pace_slope                    0            default
  ...
```

The **source** column is the point: `default`, `global` or `market` says who set the value in force,
so an edit is visible rather than inferred. Precedence is default → global → market.

Unlike `make analysis`, this target **does** create the schema it needs, and that separation is
deliberate: `analyze`'s read-only promise is what makes it safe on a checkout you may not write to,
so the one write path is a different subcommand rather than a flag. `--set` is validate-then-persist:
the whole resulting set is resolved *before* anything is stored, so a refused weight total or a
non-monotone pair of band cuts is reported and the table is left untouched. Because the weights must
total 8, a re-weighting is at least a two-name edit in one command:

```sh
make rules RULE_FLAGS="--set pace_weight_drawdown=3 --set pace_weight_slope=1"
```

`--reset` with no `--only` deletes every override; with `--only` it forgets just that market, so the
market falls back to the **global** values rather than to the module defaults. Those are two
different questions and the output says which was answered.

### Two caveats the analysis layer carries on purpose

- **A level correlation is not evidence of a common driver.** `correlation_matrix` is Pearson over
  the aligned *levels*, because that is what makes two rising paths correlate strongly whether or
  not they move together. Treat it as a description of two paths. (The matrix is reachable through
  the package's API, not through `analyze`; the chart is phase 8.)
- **A converted or deflated series truncates.** Deflating drops pre-1947 rows and a USD conversion
  drops pre-rate rows, so a "real" or "USD" run describes a shorter history than the nominal one and
  cannot show the same episodes. Both truncations arrive as warnings rather than as silently missing
  rows.

### `tnx` refuses, and that is correct

`tnx` is a *yield*, not a price, so a drawdown on it would be an invented insight. Every price entry
point refuses it, including the CLI:

```text
$ make analysis ANALYSIS_FLAGS="--only tnx"
tnx: a yield series cannot be analysed as a price series (no drawdown, return or volatility is defined on it)
$ echo $?
2
```

Exit is non-zero **only** for a run-level failure — a refused series, an unknown `--only` slug, an
invalid registry, or a database with no schema. A series with no episodes is not a failure.

### Verification

`tests/test_analysis_end_to_end.py` is the phase's acceptance run: it ingests the committed bundle
once into a throwaway database and asserts the anchors above, the DAX/S&P overlap arithmetic,
that every `SeriesView` setting changes an output, that `tnx` reaches a non-zero exit code, that
the ten pure modules import no database, file or clock, and that the full twenty-market pass stays
linear.

Phase 4 added the acceptance work for the rules: all five pace levels and all four urgency levels are
reachable through a real read over the committed history, the full-history contributions run matches
an independently recomputed final value, and a threshold edit is set through one process, read back
by a reopened connection, shown to change the printed band, and reset to the default band. The
threshold tests copy the bundle database first, because "persisted across a reopened connection" is
only a real claim if the write went somewhere a second file handle can see.

It is offline by construction.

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

Phase 5 state; later phases add to it.

```text
Makefile                     # setup, build, run, typecheck, lint, test + the ingest, analysis and rules targets
.agent/checks.json           # declares the three tiers as `make <target>`
README.md
.nvmrc                       # Node 24.18.0
backend/
  pyproject.toml             # runtime deps, dev group, ruff/mypy/pytest config
  uv.lock                    # committed
  app/
    config.py                # host, port, db path, offline flag, refresh and validation knobs
    db.py                    # STRICT SQLite schema, user_version, WAL pragmas
    main.py                  # FastAPI app, the five refusal handlers, lifespan, static mount
    keystore.py              # provider keys: masked records, the one unmasked read, 0600 modes
    redaction.py             # the log-record belt that rewrites a stored key out of any record
    staleness.py             # the startup staleness report, reused by /api/health
    api/
      deps.py                # per-request connection, the app's registry, the unknown-slug 404
      schemas.py             # SeriesViewQuery and every response model
      cache.py               # the analysis cache, keyed by view + thresholds + data fingerprint
      health.py              # GET /api/health
      markets.py             # GET /api/markets, /api/markets/{id}
      series.py              # GET …/series, …/stats
      rules.py               # GET …/episodes, …/pace; POST …/backtest
      settings.py            # GET /api/settings; PUT/RESET the thresholds
      keys.py                # the four masked key routes
      refresh.py             # POST /api/refresh, its snapshot and its SSE stream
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
    analysis/
      __init__.py            # the package's public surface (no CLI import)
      settings.py            # SeriesMeta, SeriesView, AnalysisResult, the closed Key literal
      series.py              # PriceSeries, build_series, the yield guard, warning vocabulary
      adjust.py              # deflate, rebase, moving_average, smooth, to_usd
      reference.py           # load_cpi, load_fx over the committed reference data
      episodes.py            # drawdown, underwater curve, both crash definitions
      peaks.py               # all-time high and age, rolling N-year highs and lows
      metrics.py             # the eighteen statistics of the block
      correlation.py         # align, correlation matrix, combined crash timeline
      rules.py               # the 21 tunable thresholds, their defaults and resolution
      pace.py                # the buy-pace and sell-urgency engines over their bands
      backtest.py            # the cash/units ledger, both modes and the MWR solver
      cli.py                 # `analyze` and `thresholds`, and their renderers
    data/
      registry.yaml          # the 21 tracked series
      reference/             # committed offline bundle: manifest.json, demo/*.csv.gz, CPI CSV
      reference/fx/          # committed EUR/GBP/JPY rates, USD per one foreign unit
  scripts/
    build_reference_data.py  # rebuilds the bundle; the one networked code path
  tests/                     # unit and integration tests; all offline
    test_analysis_end_to_end.py  # the analysis acceptance run over the committed bundle
    test_api_contracts.py        # the route table, asserted against the app's own, both ways
    test_no_key_leak.py          # a stored key in no response, header or log record, every route
    test_api_{markets,series,rules,settings,keys,refresh,staleness,schemas}.py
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
