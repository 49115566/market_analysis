# Phase 5 Implementation Plan — API layer and settings

## 1. Where the repository actually is

Verified on this tree at `9c92542` (`Build milestone 8 of phase 4`), working tree clean, with the
environments installed from the committed lockfiles.

| Path | State | Relevance to phase 5 |
| --- | --- | --- |
| `.agent/checks.json` | declares exactly `typecheck`, `lint`, `test` → `make <target>` | the only tiers this phase may use |
| `backend/app/main.py` | `create_app(*, frontend_dist: Path \| None = None) -> FastAPI`; `_mount_frontend`; module-level `app = create_app()`; **one** router included (`health_router`) | the file every milestone below extends; its keyword-only signature is what stays backward compatible |
| `backend/app/api/health.py` | `router = APIRouter(prefix="/api")`, `GET /api/health` → `{"status": "ok"}` | the one existing route, and the shape a richer health payload must not break without a test update |
| `backend/app/api/__init__.py` | one docstring line | where the new route modules land |
| `backend/app/config.py` | frozen `Settings` dataclass: `host`, `port`, `db_path`, `offline`, `refresh_ttl_hours`, `gap_tolerance_days`, `extreme_move_pct`, `source_min_interval_s`; `settings = load_settings()` | no key storage anywhere; the extra knobs this phase needs join the same dataclass |
| `backend/app/db.py` | `SCHEMA_VERSION = 2`; `SCHEMA_V1` (5 tables) + `SCHEMA_V2` (`rule_threshold` + two partial unique indexes); `_migrate(conn, from_version)` guarded by `if from_version < n`; `connect()` sets WAL/synchronous/foreign_keys/busy_timeout | **marker: this file changes**, version goes to 3 |
| `backend/app/ingest/store.py` | `read_observations`, `count_observations`, `read_health`, `read_flags`, `read_run`, `open_runs`, `has_rule_threshold_table`, `read_rule_thresholds`, `read_rule_threshold_rows`, `upsert_rule_threshold`, `delete_rule_threshold`, `reset_rule_thresholds` | every typed read/write a route needs already exists — **no new store function is required for the analysis routes** |
| `backend/app/ingest/registry.py` | `load_registry`, `Registry` (`.entries`, `.ids`, `.markets`, `.get`, `.by_id`), `RegistryEntry` (`.spec`, `.priority`, `.min_years`, `.note`, `.is_context`), `seed_series`, `DEFAULT_REGISTRY_PATH` | the metadata source for the markets routes and for `SeriesMeta`; the analysis layer never reads the `series` table (`app/analysis/settings.py` D3) |
| `backend/app/ingest/refresh.py` | `run_refresh(registry, sources, conn, *, full, force, only, offline, ttl_hours, stale_business_days, extreme_move_pct, today, now, max_seconds, emit) -> RefreshSummary`; `RefreshEvent` with `.as_dict()` documented as "phase 5's endpoint"; `RefreshSummary.as_dict()`; `walk_priority`; `RefreshError` | the refresh trigger is a call to this with `emit=` wired to a buffer. Nothing about progress needs inventing |
| `backend/app/ingest/health.py` | `FLAGS` (13 names), `HealthRecord`, `build_health_from_store`, `save_health`, `basis_flags` | the closed flag vocabulary the health route renders |
| `backend/app/ingest/cli.py` | `collect_health(registry, conn) -> list[HealthRow]`, `HealthRow.as_dict()`, `VerifyRow`, `build_client` wiring, `print_progress` | `collect_health`'s left join is exactly the `/api/markets` join, and `HealthRow.as_dict` is already the JSON shape |
| `backend/app/analysis/__init__.py` | 78-name surface; **must not import `app.analysis.cli`** (asserted by `test_the_package_surface_imports_no_submodule_of_itself`) | the route modules may import `cli`; the package `__init__` may not. This is the one import rule to respect |
| `backend/app/analysis/cli.py` | `run_analyze(registry, conn, *, series_id, view, cpi, fx, backtest) -> AnalysisResult[AnalysisPayload]`; `AnalysisPayload` (statistics, episodes, threshold, volatility_k, first/last date+level, MA overlay, thresholds, pace, urgency, backtest); `BacktestRequest`; `_window`, `_view_from_args` | **the pipeline behind every analysis route.** It already returns data and prints nothing, which its own docstring says is "what lets phase 5 reuse the pipeline behind a route" |
| `backend/app/analysis/settings.py` | `SeriesMeta`, `SeriesView` (11 fields, all scalar), `AnalysisResult[PayloadT]`, closed `Key` (18 members) | `SeriesView` is the query-parameter set; `AnalysisResult` the envelope to serialise |
| `backend/app/analysis/rules.py` | `RuleThresholdName` (21), `SPECS`, `ThresholdSpec`, `ResolvedThresholds` (frozen, `__hash__` by content), `resolve_thresholds`, `validate_threshold`, `WEIGHT_TOTAL` | the settings route's threshold editor: validate-then-persist is already the house rule |
| `backend/app/analysis/pace.py` | `PaceRead`/`UrgencyRead` (band, score, `inputs: tuple[RuleInput, ...]`, `band_cut`, `as_of`, `thresholds`, `warnings`), `RuleInput` (name/value/threshold/comparison/fired/weight/known), `PACE_BANDS`, `URGENCY_BANDS` | the "why" breakdown payload the description demands, already typed |
| `backend/app/analysis/backtest.py` | `BacktestAssumptions`, `BacktestSummary`, `BacktestResult` (mode, series_id, assumptions, `in_sample`, two `pd.Series` curves, summary, warnings), `run_contributions`, `run_lump_sum` | the backtest route, including the in-sample label the description makes non-negotiable |
| `backend/app/analysis/reference.py` | `load_cpi`, `load_fx`, `CpiSeries`, `FxSeries`, `ReferenceDataError` | the `real` and `usd` query params load from the committed bundle |
| `backend/app/sources/http.py` | `HttpClient`, `build_client`, `_describe` (drops the query string), `HOST_MIN_INTERVAL_S` | **marker: this file changes** — see §2.1 |
| `backend/app/sources/__init__.py` | `SOURCE_NAMES`, `build_sources(http, *, fred_api_key=None)` | the one injection point a stored key reaches |
| `backend/app/sources/fred.py` | `FredSource(http, *, api_key=...)`, `FredSource.from_env`, `.keyed`, `API_KEY_ENV = "FRED_API_KEY"`; docstring: key "never logged, never written to a file, never included in an exception message" | the only adapter a stored key can drive today |
| `backend/app/data/registry.yaml` | 21 entries (20 markets + `tnx`); **every one is `priority: [yahoo, bundled]`** | see R11 — this is the phase's sharpest honesty problem |
| `backend/tests/conftest.py` | autouse socket block; `db_path`, `conn`, `price_series` | the socket block means every API test is offline by construction |
| `backend/tests/test_offline_mode.py`, `test_no_network.py`, `test_analysis_end_to_end.py` | module-scoped fixtures that ingest the committed bundle into a throwaway database once | the pattern the API test suite copies |
| `backend/tests/test_static.py` | 5 uses of `TestClient(create_app(frontend_dist=dist))`, each a plain (non-context-manager) client | **decides how the startup hook must be shaped** — see §2.6 |
| `Makefile` | `setup build run typecheck lint test ingest … rules`; `RULE_FLAGS`, `ANALYSIS_FLAGS`, `INGEST_FLAGS` | no new target is needed; `make run` already serves both halves from one uvicorn process |
| `backend/pyproject.toml` | runtime: fastapi 0.162.4, httpx 0.28.1, numpy, pandas, pyyaml, uvicorn; dev: pytest, mypy strict, ruff, pandas-stubs | **needs no change**: pydantic 2.14.3 and starlette 1.10.0 are already in `backend/uv.lock` as FastAPI's transitive dependencies, so this phase adds no package |

Measured on this tree, not assumed (each command run in this checkout):

- `make typecheck` → exit 0, `Success: no issues found in 63 source files`, 9.2 s.
- `make lint` → exit 0, `Found 0 warnings and 0 errors`, `65 files already formatted`.
- `make test` → exit 0, **1214 passed, 2 skipped** in 113.7 s.
- A full offline ingest of the committed bundle into a throwaway database: **3.49 s**, 21 series,
  9.6 MB. This is the fixture every API test module should build once.

The things this phase most needs and that do **not** exist: any route other than `GET /api/health`,
any key storage, any startup hook, any cache, and any request/response schema. Everything in §5 is
new or an extension of the files above.

## 2. What the probes actually showed

Each claim below was executed against this checkout, the committed bundle, or a throwaway database.
The ones that change the design are marked **decisive**.

### 2.1 `httpx` logs the API key at INFO level, in full, today

**Decisive, and the sharpest finding in the phase.** The description's phase-5 exit condition is
"no endpoint **or log line** can return a key". `httpx` emits an access-style line on the `httpx`
logger at INFO:

```
'HTTP Request: GET https://api.stlouisfed.org/fred/series/observations'
'?series_id=CPIAUCSL&api_key=SUPERSECRETKEY123&file_type=json "HTTP/1.1 200 OK"'
```

Reproduced directly against `backend/.venv/lib/python3.12/site-packages/httpx/_client.py:1025`,
which is `logger.info('HTTP Request: %s %s "%s" %d %s"', ..., request.url, ...)` — `request.url` is
the **full URL including the query string**. The assertion `SUPERSECRETKEY123 in captured_log` is
`True`.

The state that matters: the root logger's default level is `WARNING` (30), so this line is silent
today, and this phase must not be the thing that makes it loud. The moment anything calls
`logging.basicConfig(level=INFO)` or a `--log-level info` is passed to uvicorn, every keyed FRED
request prints its key.

Two things follow:

* `HttpClient._describe` already drops the query from the messages **this codebase writes**. That
  protection is real and stays. It does not, and cannot, cover a line written by `httpx` itself.
* The fix belongs in one place and must be tested by hostile configuration rather than by the
  default one: silence the `httpx` logger to `WARNING` at app construction **and** install a
  redaction filter on the root logger that rewrites any registered key value out of any record.
  The first is prevention, the second is the belt for a logger we do not own. M6 owns both.

The same probe also establishes the inverse: `_describe`'s behaviour is already correct, and a
`httpx.ConnectError`'s message is `ConnectError: [Errno 111] Connection refused` — no URL, no key.
So exception text from the transport is **not** a leak path; the log line is.

### 2.2 A FastAPI 422 echoes the whole request body back, key included

**Decisive.** A key-bearing body model with one malformed sibling field produces this response:

```json
{"detail": [{"type": "missing", "loc": ["body", "provider"], "msg": "Field required",
             "input": {"api_key": "SUPERSECRETKEY123"}}]}
```

`SUPERSECRETKEY123 in response.text` is `True`. FastAPI's default `RequestValidationError` handler
includes the offending `input`, and when the *other* field is the one that failed, the offending
input is the entire body — the key.

So "no endpoint can return a key" is **false by default** for any POST route that accepts a key,
and the fix is a custom handler that emits `loc`, `msg` and `type` only and never `input`. This must
be a single registered handler on the app, applied to every route, and the leak test must assert it
by sending a deliberately invalid sibling field — the exact shape probed above. M6 owns it; M9
proves it.

The corollary for the design: the key travels in a **JSON body only, never a query parameter**.
`uvicorn`'s access format is `'%(client_addr)s - "%(request_line)s" %(status_code)s'`
(`uvicorn/config.py:94`) and `request_line` includes the query string, so a `?api_key=…` route would
write the key into the access log on every request, with no logging configuration involved.

### 2.3 A Pydantic model as a query bundle works, and OpenAPI flattens it

Probed: `def route(sid: str, view: Annotated[ViewQuery, Query()])` where `ViewQuery` is a
`BaseModel` with `Literal` fields and `dt.date | None` members.

| Behaviour | Result |
| --- | --- |
| no query string at all | defaults fill in: `{"basis": "price", "deflation": "nominal", "start": null, …}` |
| `?basis=total_return&start=2000-01-03&moving_average=200` | parsed and typed: date and int converted |
| `?basis=nonsense` | `422`, `{"type": "literal_error", "loc": ["query", "basis"]}` |
| `GET /openapi.json` parameters | flattened to `["sid", "basis", "deflation", "start", "crash_threshold", "moving_average"]` |

**Decisive for the shape of M1.** `SeriesView`'s eleven scalar fields become one query model, typed
by the same `Literal`s the analysis layer already owns (`Basis`, `Deflation`, `Currency`, `Axis`,
`CrashKind` are all importable from `app.analysis.settings`), with no hand-written parser and no
second vocabulary. A refused value is a 422 with a locator that names the parameter, which is what
a UI needs to point at the right control.

### 2.4 The cache key is hashable, and both halves of it already are

`SeriesView` is frozen and all-scalar by design, and its docstring says so: *"Every field is scalar,
which is deliberate and load-bearing … so adding one here would silently break phase 5's 'cache key =
settings' (D5)"*. `ResolvedThresholds` is frozen with a content `__hash__`, added in phase 4
specifically because *"it answers plan R7's question before phase 5 asks it"*.

Probed: `hash(SeriesView()) == hash(SeriesView())` → `True`;
`hash(th) == hash(resolve_thresholds({}, {}))` → `True`;
`hash(("sp500", SeriesView(), th, (24833, "2026-11-10", "…")))` succeeds.

**Decisive.** The key is `(series_id, view, thresholds, data_fingerprint)` where the fingerprint is
`(count_observations, last_observation_date, last_refresh_at, last_refresh_status)`. Thresholds are
in the key because a threshold edit changes a band without changing the view — phase 4's R7 flagged
exactly this, and this is the phase that must honour it. The fingerprint is in the key because a
refresh changes the numbers without changing the request.

### 2.5 What each endpoint costs, measured on the real bundle

| Operation | Measured |
| --- | --- |
| `GET /api/markets` (lean pace+urgency for all 20 markets: `build_series` + resolve + two reads) | **1 831 ms** |
| `run_analyze` — `sp500` | 332 ms |
| `run_analyze` — `bonds_aggregate` | 156 ms |
| `run_analyze` — `bitcoin` | 63 ms |
| `run_analyze` over all 20 markets | 3.60 s |
| `run_analyze --backtest contributions` — `sp500` | **4.8 s** |
| `run_analyze --backtest contributions` — `bitcoin` | 0.37 s |
| `run_analyze --backtest lump_sum @2000-01-03` — `sp500` | **35.4 s** |
| `run_analyze --backtest lump_sum @2000-01-03` — `bitcoin` | 0.84 s |
| serialise `sp500`'s 24 833 points as `[[date, close], …]` | 792 KiB, 18 ms |
| `connect()` + one read + `close()` | 0.51 ms |

**Decisive in two directions.**

1. **A connection per request is free** (0.51 ms), so no connection pool and no shared-connection
   locking is warranted. Every route opens and closes its own.
2. **The lump-sum backtest is not a request-shaped operation.** 35 s against a browser is a broken
   tab, and it is worse than the numbers suggest because it is CPU-bound inside one uvicorn worker:
   while it runs, every other request waits. Contributions mode at 4.8 s is borderline. M4 addresses
   this with the cache of §2.4 and a documented ceiling; Q4 asks the person whether to go further.

The 792 KiB series payload is recorded and **not** solved here: decimation is a chart concern that
phase 6 owns (its own docstring reserves the chart component), and inventing a `max_points` parameter
now would fix a number into the API that the chart has not asked for. R6 carries it with its size.

### 2.6 A plain `TestClient` does **not** run the lifespan, and a context-managed one does

Probed with a `lifespan=` hook that appends to a list:

| Client | lifespan ran? |
| --- | --- |
| `TestClient(app).get("/x")` | `[]` — **no** |
| `with TestClient(app) as c: c.get("/x")` | `['startup', 'shutdown']` |

**Decisive, and it cuts both ways.**

* All five existing uses in `test_static.py` are the plain form, so adding a lifespan hook does not
  silently start a network refresh inside the current suite. That is good and must stay true.
* It also means a startup behaviour tested only through a plain `TestClient` is never executed at
  all, so a test written that way would pass while proving nothing. The startup staleness check is
  therefore split: a **pure function** that is tested directly (M8's main content) and a
  **one-line lifespan** that calls it. Contract tests that need the hook use the context-manager
  form explicitly.
* `@app.on_event("startup")` still exists but emits `DeprecationWarning: on_event is deprecated, use
  lifespan event handlers instead`. `FastAPI(lifespan=…)` is available. M8 uses `lifespan`.

### 2.7 A SQLite connection is thread-bound; a refresh thread must own its own

Probed: reusing the parent's connection inside a `threading.Thread` raises
`ProgrammingError: SQLite objects created in a thread can only be used in that same thread`. A
connection created *inside* the thread works and sees the schema.

**Decisive for M7.** The refresh runs off the request thread (it must: `max_seconds` defaults to 90),
so it must call `app.db.connect(settings.db_path)` itself and close it in a `finally`. Handing the
request's connection to a worker is not a style choice, it is a `ProgrammingError`.

Also probed and relied on: a sync generator dependency and a sync `def` endpoint execute **on the
same thread** (three consecutive requests, `dep_thread == ep_thread` for all), so
`connect → yield → close` in a dependency is a valid per-request connection with no thread
ambiguity. And `StreamingResponse(media_type="text/event-stream")` is consumable through
`TestClient` (`data: 1||data: 2||`), so the progress stream is testable without a live server.

### 2.8 No analysis result carries a non-finite float today — and a NaN would be a 500

Probed across every market for both backtest modes: all 18 statistics, both equity curves, and the
four level fields were scanned for non-finite values; **zero findings**. `return_statistics` and
`underwater_and_trend_statistics` already map a non-finite latest value to `None` by construction.

But Starlette's `JSONResponse.render` calls `json.dumps(..., allow_nan=False)`
(`starlette/responses.py:203`), so a single `NaN` reaching a response is a `ValueError` inside the
serialiser — a 500 with a traceback, on data the user cannot fix. The schema layer therefore
normalises `NaN`/`±inf` to `None` on the way out rather than trusting the probe to stay true. The
probe is why this is a two-line guard in one place and not a per-field argument.

## 3. Decisions taken in this phase

| # | Decision | Why |
| --- | --- | --- |
| D1 | **The routes are thin; the pipeline is `run_analyze`.** A route parses a view, opens a connection, calls `run_analyze` (or the one analysis function it needs), and maps the result to a response model. No route re-derives a statistic, re-resolves a threshold, or reads a CSV. | `run_analyze` already returns data and prints nothing, and its docstring says that exists so "phase 5 [can reuse] the pipeline behind a route". A second path would eventually disagree with the CLI about the same numbers. |
| D2 | **The query bundle is one Pydantic model built from the analysis layer's own `Literal`s.** No hand-written parser; no second copy of `Basis`/`Deflation`/`Currency`/`Axis`/`CrashKind`. | §2.3: it works, OpenAPI flattens it, and a bad value gets a locator naming the parameter. `settings.py`'s docstring already warns that a second copy of those literals is "exactly the drift that decision exists to prevent". |
| D3 | **One connection per request, opened and closed by a sync generator dependency.** No pool, no module-level connection, no `check_same_thread=False`. | §2.5 measures it at 0.51 ms; §2.7 proves the dependency and the endpoint share a thread, so a per-request connection is correct there and nowhere else. A module-level connection would be a cross-thread bug waiting for the first worker. |
| D4 | **Analysis results are cached on `(series_id, view, thresholds, data_fingerprint)`.** | §2.4 proves the key is hashable with no new type. Thresholds and the fingerprint are both in it because a threshold edit and a refresh each change the answer without changing the request — phase 4's R7 asked for exactly this. |
| D5 | **Keys live in their own SQLite table, are returned only masked, and travel only in a JSON body.** Never a query parameter, never a response field, never a log record. | §2.1 and §2.2 are two proven leaks in the default stack. A query parameter would also be written to the access log on every request by uvicorn's own format. The body-only rule removes that entire class. |
| D6 | **The 422 handler is custom and never echoes `input`.** One handler on the app; `loc`, `msg`, `type` only. | §2.2 proves the default handler returns the key in the response body. This is the single highest-value line of code in the phase. |
| D7 | **The `httpx` logger is silenced to `WARNING` and a redaction filter is installed over the root handlers.** | §2.1 proves the default INFO line carries the key and the query string. Silencing is prevention; the filter is the belt for a logger this codebase does not own and for whatever a future dependency prints. |
| D8 | **A key-bearing request model declares its key field `repr=False`, and no route logs a request model.** | `repr()` of a Pydantic model includes every field value, so an exception carrying the model, or a `logger.debug("body=%r", body)`, is the third leak path and the cheapest to close. |
| D9 | **The startup staleness check is a pure function plus a `lifespan` hook, and the auto-refresh is off unless explicitly enabled.** | §2.6: a plain `TestClient` never runs the lifespan, so a test of the hook alone proves nothing — and the same fact means enabling the hook by default cannot leak a network call into the existing suite. The check itself is what the phase sentence asks for; the auto-refresh is a knob with a default that cannot surprise a test run. |
| D10 | **Refresh runs on its own thread with its own connection, one run at a time, and a second request is a 409 carrying the running run's id.** | §2.7 (thread-bound connections) plus `run_refresh`'s existing `max_seconds` budget, which the README already says phase 5 inherits "without blocking the UI behind a throttled source". A queue would be a scheduler, which the description does not ask for. |
| D11 | **Progress is an SSE stream of the existing `RefreshEvent.as_dict()` frames, plus a polling snapshot route.** | `RefreshEvent.as_dict()`'s own docstring says it exists "for phase 5's endpoint", and its four `kind`s are fixed so the contract "cannot shift under it". SSE over `StreamingResponse` is proven testable (§2.7); the polling route is what an SSE reconnect or a strict test uses. |
| D12 | **Schema version 3 adds exactly one table, `provider_key`, and nothing else.** | Keys are state, so they belong where the rest of the state is; §1 lists no other new persistence this phase needs. Keeping the bump to one table keeps `test_db.py`'s migration assertions cheap. |
| D13 | **A stored key that no registry entry lists is reported honestly as unused, and this phase does not re-prioritise the registry.** | §1 and R11: **all 21 entries are `priority: [yahoo, bundled]`**, so a FRED key currently changes no fetch. The settings route reports `used_by: []`; changing a series' source priority is a registry edit with its own validation and its own phase. Q5 asks the person. |
| D14 | **The route set is exactly the eight nouns the phase sentence names, plus refresh.** No compare/overlay, no correlation, no add-a-market, no glossary. | "Compare" is phase 8 and "add a market" is phase 8; the description gives phase 5 its eight nouns. `correlation_matrix`, `crash_timeline` and `align` stay reachable through `app.analysis` for phase 8 to wire, exactly as phase 3 left them. |

## 4. Scope

In scope, because the phase sentence names it: routes for **markets, series, stats, episodes, pace,
backtests, health and settings**; **masked key management** with add/test/remove; a **refresh trigger
with progress**; a **startup staleness check**.

Out of scope, with the phase that owns it: the chart component and the control bar (6); the per-market
tabs and the settings *screen* (7, 8); the compare view, correlation table and crash timeline routes
(8); add-a-market (8); the glossary (8); Playwright and the offline verification pass (9). The
analysis layer is not extended: if a route needs something the pipeline does not return, the answer
is a schema change in M1, not a new statistic.

### 4.1 The route table this phase owes

Nineteen routes, and the contract test in M9 enumerates the app's own route table against this list.

| Method | Path | Answers |
| --- | --- | --- |
| GET | `/api/health` | process up, `as_of`, `stale`, per-series staleness counts, `offline`, refresh-in-progress |
| GET | `/api/markets` | every registry entry: id, name, asset class, measure, currency, note, health summary, flags, pace badge |
| GET | `/api/markets/{id}` | one market: registry metadata, health record, flags, `source_span`, `min_years` |
| GET | `/api/markets/{id}/series` | the adjusted series under a view, as `{dates, values, meta, view, warnings}` |
| GET | `/api/markets/{id}/stats` | the 18-key statistics mapping under a view, with the window that produced it |
| GET | `/api/markets/{id}/episodes` | the episode table, optionally under both crash definitions in one response |
| GET | `/api/markets/{id}/pace` | buy pace and sell urgency, each with its full "why" breakdown, plus the thresholds in force |
| POST | `/api/markets/{id}/backtest` | one of the two modes: paired curves, summary, assumptions, `in_sample` |
| GET | `/api/settings` | refresh policy, crash defaults, backtest assumptions, rule thresholds resolved with their sources, masked key list |
| PUT | `/api/settings/thresholds` | set one or more thresholds, validate-then-persist |
| POST | `/api/settings/thresholds/reset` | reset all, or one market's overrides |
| GET | `/api/settings/keys` | the masked key list (also inside `/api/settings`) |
| POST | `/api/settings/keys` | add or replace one provider key; returns the masked record only |
| POST | `/api/settings/keys/{provider}/test` | test a stored key against its provider; returns ok/failure and a message |
| DELETE | `/api/settings/keys/{provider}` | remove one key; `404` when absent |
| POST | `/api/refresh` | start a run (`full`, `force`, `only`, `offline`); `202` with the run id, or `409` |
| GET | `/api/refresh/{run_id}` | the run's snapshot: status, counts, per-series rows so far |
| GET | `/api/refresh/{run_id}/events` | SSE stream of `RefreshEvent` frames, ending with `run_done` |
| GET | `/api/refresh/latest` | the most recent run, so a page reload can resume a progress view |

`{id}` is the registry slug (`sp500`, `tnx`, …). The two `/api/settings/keys` routes are declared in
the same router as `/api/settings`, so "settings" is one module and the key routes are its writable
half.

## Milestones

Nine milestones. Every tier is `test`: this phase's work is a contract over HTTP paths, and the one
gate that proves a contract is the suite that calls it. `typecheck` and `lint` are not skipped — they
are `make` prerequisites that run over every new module on the way to `make test` — but neither alone
proves a route answers correctly, so no milestone claims either as *its* proof.

### 1. The API contract layer: view queries, response envelopes and the non-finite guard

Adds `backend/app/api/schemas.py` holding the eleven-field `SeriesView` as a Pydantic **query** model typed by the analysis layer's own `Literal`s, the response models for the series/stats/episodes/pace/backtest/health/settings payloads, the one `AnalysisResult` → JSON mapping that carries `view`, `warnings` and the thresholds in force, and a `_finite` normaliser that turns `NaN`/`±inf` into `None` on the way out — so every later route serialises from a typed model and no route can emit a `NaN` that Starlette's `allow_nan=False` would turn into a 500.

**Files:** backend/app/api/schemas.py, backend/tests/test_api_schemas.py

**Tier:** test

### 2. App wiring, per-request connections and the markets and health routes

Extends `create_app` with `db_path`, `registry`, `sources`, `refresh_on_startup` and `now` keywords (keeping `frontend_dist` first so `test_static.py` is untouched), adds `backend/app/api/deps.py` with the sync generator connection dependency and a registry dependency, registers the app-wide exception handlers that map an unknown registry slug to 404, `NotAnalysable` to 409 and `ReferenceDataError`/refused views to 422, and adds `GET /api/markets`, `GET /api/markets/{id}` and a `/api/health` that keeps its `{"status": "ok"}` field while gaining `as_of`, `stale`, counts and `offline` — using `ingest.cli.collect_health`'s existing left join so a series that never landed is still a row.

**Files:** backend/app/main.py, backend/app/api/deps.py, backend/app/api/markets.py, backend/app/api/health.py, backend/tests/test_api_markets.py, backend/tests/test_health.py

**Depends-on:** 1

**Tier:** test

### 3. The series and statistics routes, and the analysis cache

Adds `GET /api/markets/{id}/series` and `GET /api/markets/{id}/stats`, both driven by `run_analyze` so the numbers are the CLI's numbers, and `backend/app/api/cache.py`: a thread-safe bounded cache keyed on `(series_id, view, thresholds, data_fingerprint)` where the fingerprint is `(count_observations, last_observation_date, last_refresh_at, last_refresh_status)`, with an explicit invalidate the refresh and threshold routes call — because a threshold edit and a background refresh each change the answer without changing the request.

**Files:** backend/app/api/series.py, backend/app/api/cache.py, backend/tests/test_api_series.py

**Depends-on:** 1, 2

**Tier:** test

### 4. The episodes, pace and backtest routes

Adds `GET /api/markets/{id}/episodes` (with an option to return both crash definitions in one response so phase 7 can switch without a second round trip), `GET /api/markets/{id}/pace` carrying both reads with every `RuleInput`'s value, threshold, comparison, fired flag and weight plus the `ResolvedThresholds` they were computed from, and `POST /api/markets/{id}/backtest` for both modes with the assumptions and the `in_sample` label always present — all through the cache, with a measured wall-clock ceiling in the tests so the 35 s lump-sum path of §2.5 cannot be quietly made worse.

**Files:** backend/app/api/rules.py, backend/app/api/cache.py, backend/tests/test_api_rules.py

**Depends-on:** 1, 2, 3

**Tier:** test

### 5. The settings routes: thresholds, refresh policy, crash defaults and backtest assumptions

Adds `GET /api/settings` and the threshold write routes: `PUT /api/settings/thresholds` resolves the whole candidate set through `resolve_thresholds` **before** persisting any of it (the validate-then-persist rule phase 4 established, so a refused weight total or a non-monotone band cut never reaches the table), and `POST /api/settings/thresholds/reset` clears everything or one market's overrides through `reset_rule_thresholds`, with each response returning every threshold's resolved value and its source so a screen always shows the state it left behind.

**Files:** backend/app/api/settings.py, backend/tests/test_api_settings.py

**Depends-on:** 1, 2

**Tier:** test

### 6. Masked key management, schema version 3, and closing the two proven leak paths

Bumps `SCHEMA_VERSION` to 3 with a `SCHEMA_V3` block adding a `provider_key(provider, key, added_at)` STRICT table and a `from_version < 3` migration step, adds `backend/app/keystore.py` (add/replace, list-masked, read for a fetch, remove; `chmod 0600` on the database file), and adds add/list/test/remove routes where the key travels **only** in a JSON body, is never returned unmasked, and its request field is `repr=False` — plus the two fixes §2.1 and §2.2 proved necessary: a `RequestValidationError` handler that omits `input`, and the `httpx` logger at `WARNING` with a root-level redaction filter for every registered key.

**Files:** backend/app/api/keys.py, backend/app/keystore.py, backend/app/db.py, backend/app/main.py, backend/app/sources/http.py, backend/tests/test_db.py, backend/tests/test_api_keys.py

**Depends-on:** 1, 2

**Tier:** test

### 7. The refresh trigger with progress

Adds `POST /api/refresh` (starting `run_refresh` on a thread that opens its own connection, guarded by a one-run-at-a-time lock that answers 409 with the running id), `GET /api/refresh/{run_id}` for a polling snapshot, `GET /api/refresh/{run_id}/events` as an SSE stream of the existing `RefreshEvent.as_dict()` frames ending in `run_done`, and `GET /api/refresh/latest` so a reload can resume a progress view — with stored keys reaching `build_sources(fred_api_key=…)`, `max_seconds` honoured, offline forced to the bundle, and the analysis cache invalidated on completion.

**Files:** backend/app/api/refresh.py, backend/app/main.py, backend/tests/test_api_refresh.py

**Depends-on:** 1, 2, 6

**Tier:** test

### 8. The startup staleness check

Adds `backend/app/staleness.py`: a pure `staleness_report(registry, conn, *, today, stale_business_days)` returning per-series staleness, the newest `as_of`, the count stale beyond a day and whether any series never landed, reusing `validate.business_days_between` so the check and the ingest flag agree — plus a `lifespan` hook on `create_app` that computes the report at startup, stores it on `app.state`, and starts a background refresh **only** when the report is stale, the app is not offline and `refresh_on_startup` was passed, because §2.6 shows a plain `TestClient` never runs the hook and the default must not put a network call inside an existing test.

**Files:** backend/app/staleness.py, backend/app/main.py, backend/app/api/health.py, backend/tests/test_api_staleness.py

**Depends-on:** 1, 2, 6, 7

**Tier:** test

### 9. The contract sweep, the no-key-leak proof and the README section

Adds `backend/tests/test_api_contracts.py`, which builds the app once over the committed bundle and walks `app.routes` asserting every declared `(path, method)` in §4.1 has a case and every case hits a real route, so a route added without a contract test fails the suite; adds `backend/tests/test_no_key_leak.py`, which stores a sentinel key and asserts it appears in no response body, no response header and no captured log record across **every** route, including the deliberately malformed key-add request of §2.2 and an INFO-level `httpx` log capture of §2.1; and documents the endpoints and the key-handling rule in `README.md`.

**Files:** backend/tests/test_api_contracts.py, backend/tests/test_no_key_leak.py, README.md

**Depends-on:** 1, 2, 3, 4, 5, 6, 7, 8

**Tier:** test

## 6. Where each leak path is closed

The phase's exit condition is two clauses — contract tests over every route, and no endpoint or log
line returning a key — so the second clause gets a table rather than a promise. Each row is a vector,
the mechanism that closes it, and the assertion that proves it closed.

| # | Vector | Closed by | Proven in |
| --- | --- | --- | --- |
| V1 | A response body carrying the key | `keystore` returns a masked record only; no response model has an unmasked field | `test_no_key_leak.py` sweeps every route |
| V2 | A 422 echoing the request body as `input` (§2.2) | the custom `RequestValidationError` handler emitting `loc`/`msg`/`type` only | a deliberately invalid sibling field, asserted not to contain the sentinel |
| V3 | `httpx`'s INFO access line with the query string (§2.1) | `httpx` logger at `WARNING` **and** a root-level redaction filter | a log capture at INFO containing no sentinel |
| V4 | `uvicorn.access`'s `request_line`, which includes the query string | keys never travel in a query parameter; the add/test routes are POST/DELETE with a body | an access-log capture across the sweep |
| V5 | `repr()` of a request model in a message | the key field is `repr=False`; no route logs a body | `repr(KeyIn(api_key="x"))` contains no `x` |
| V6 | An exception message from the transport | already closed: `HttpClient._describe` drops the query and `ConnectError`'s message carries no URL (§2.1) | the existing `test_http.py` assertion plus a new one on a keyed attempt |
| V7 | A traceback printed by uvicorn's error handler | the redaction filter is installed on the root handlers, not only on `httpx` | the same capture as V3, at ERROR level |
| V8 | The database file readable by another user | `chmod 0600` on the file, and the key is stored locally in plaintext with that limitation documented | a mode assertion on a freshly created database |

V8 is the one row that is a **reduction** rather than an elimination, and it must be said out loud in
`README.md`: the keys are stored in plaintext in a local SQLite file readable only by the owner. This
is a single-user local app with no accounts, so encryption at rest would protect against a threat the
description explicitly excludes — but a person adding a real key deserves to be told, not reassured.

## 7. Tests and verification

### 7.1 What each new test module asserts

| File | Asserts |
| --- | --- |
| `test_api_schemas.py` | a `SeriesView` query model built from no query string equals `SeriesView()` field for field, so the route default and the analysis default cannot drift; every `Literal` member is accepted and an outsider is a 422 whose `loc` names the parameter; `NaN`/`+inf`/`-inf` normalise to `None` and a finite float survives unchanged; the series payload's `dates` and `values` are the same length, strictly ascending, and the first date matches the request's `start`; the pace payload carries one entry per `RuleInput` with all seven fields, and the thresholds in force are echoed |
| `test_api_markets.py` | `/api/markets` returns all 21 registry entries in registry order, including a series that never landed (health `null`, not absent); each row's `flags` is a subset of `health.FLAGS`; an unknown slug is a 404 naming the registry's ids; a `measure: yield` market (`tnx`) appears in the list and is *not* rejected by the list route; a refused view on `/api/markets` is never a 500 |
| `test_health.py` (extended) | `/api/health` still answers `{"status": "ok"}` as its first contract, and now also reports `as_of`, `stale` and `offline`; with a fixture database whose newest bar is old, `stale` is `True` |
| `test_api_series.py` | `/series` and `/stats` return the same numbers `run_analyze` returns for the same view, field for field, over the committed bundle — the "the route is the pipeline" assertion; a `total_return` view and a `price` view differ on a dividend-paying series and agree on an index (Trap B); a `real` view truncates to the CPI start and the warning says so; `start > end` is a 422; the cache returns an identical payload on a second call and a *changed* payload after a threshold edit that alters the view's crash definition |
| `test_api_rules.py` | `/pace` for `sp500` returns both reads with a complete why-breakdown and the thresholds echoed; `/episodes` returns the same episodes the CLI prints, by peak-date lookup rather than by position; `?crash=volatility&volatility_k=2.0` on `bitcoin` yields zero episodes, reproducing phase 3's decisive datum through the API; a `tnx` pace request is a 409 and not a fabricated band; `/backtest` in both modes always carries `in_sample: true` and a non-empty assumptions block; the wall-clock ceiling: one contributions backtest for `sp500` stays under a generous cap, so a regression towards the lump-sum cost is caught |
| `test_api_settings.py` | `/api/settings` reports every one of the 21 threshold names with its value and source; `PUT` with a single weight that breaks the total of 8 is **refused and persists nothing** (a second `GET` still shows the old value — the validate-then-persist rule as an assertion); `PUT` with a consistent re-weighting persists and a reopened connection sees it; two non-increasing pace cuts are refused with both names in the message; an unknown name is refused naming the vocabulary; `reset` with no market restores every default and reports the row count, and `reset` with a market leaves the global values visible for it |
| `test_api_keys.py` | add returns a masked record and never the key; the list returns masks only; a second add for one provider replaces rather than duplicates; `test` on a stored key drives an injected fake provider and reports ok/failure without the key in either; `test` on an unknown provider is a 404; remove returns 204 and a second remove 404; a malformed sibling field on add returns a 422 containing **no** part of the key; a key stored at 0 length or with control characters is refused; a stored key reaches a refresh as `fred_api_key` and a key *not* stored arrives as `None` |
| `test_db.py` (extended) | a v2 database migrates to 3 with `provider_key` present and every earlier row intact; `init_db` stays idempotent at 3; `EXPECTED_TABLES` gains the new table so the existing `>=` assertion keeps meaning something; the failed-init rollback test still leaves version 0 and no tables |
| `test_api_refresh.py` | `POST /api/refresh` offline runs to completion over the committed bundle through a real `run_refresh`, returns a run id, and `GET /api/refresh/{id}` reports the same counts as `RefreshSummary.as_dict()`; the SSE stream yields `series_start`/`series_done`/`run_done` frames whose `index`/`total` are 1-based and consistent, and its last frame is `run_done`; a second `POST` while one is running is a 409 naming the running id; `only=<unknown>` is a 400 naming the registry's ids rather than 21 series failures; a per-series failure still finishes the run with `status: partial` and is not a 500; the analysis cache is invalidated afterwards (a `stats` call reflects the new bars) |
| `test_api_staleness.py` | `staleness_report` on a fresh fixture is not stale; with `today` moved forward past the tolerance the affected series are named and `as_of` is their newest bar; a series with no bars is `unlanded`, not stale, which is a different fact and the report says so; the `yield` cadence uses the monthly tolerance and a daily one does not fire it; `create_app(refresh_on_startup=False)` never starts a run even when stale, and `True` starts exactly one — asserted through the context-manager client, because §2.6 shows the plain one runs no hook at all |
| `test_api_contracts.py` | every `(path, method)` in §4.1 resolves to a real route on the app, and every route on the app appears in the table — a route added without a case fails, which is the phase's exit condition made mechanical |
| `test_no_key_leak.py` | with a sentinel key stored, the sentinel is absent from every response body and header of every route, from the captured log at INFO and at ERROR, and from `repr()` of the key-bearing model — the second clause of the phase's exit condition, as one sweep |

Two of these carry more weight than the rest and deserve naming:

- **The route-equality test is what keeps §3's D1 honest.** If a route ever re-derives a statistic,
  the numbers will agree decoratively for a while and then not, and no other test would notice.
- **The validate-then-persist test asserts the *absence* of a write.** Asserting only that a bad
  `PUT` returns a 4xx would pass on an implementation that had already written the row; the second
  `GET` is the whole assertion.

### 7.2 Phase acceptance — the definition of done for Phase 5

Run in this order:

1. `make typecheck` → exit 0 over **63 existing files plus the new `api/` modules, `keystore.py`,
   `staleness.py` and `cache.py`**, under `mypy --strict`, with **no** `pyproject.toml` or `uv.lock`
   change (the three new packages this phase's features need are already transitive).
2. `make lint` → exit 0. `D`, `ANN` and `S` mean every new public function carries a docstring, full
   annotations, and no bare `assert` outside `tests/`.
3. `make test` → exit 0, count above the **1214 passed, 2 skipped** baseline, with the same two
   still skipped and **no new skip**: every API test is offline because `conftest.py` blocks sockets
   for the whole suite already.
4. `make offline-ingest` (no network) → the database holds all 21 series and their health rows.
5. `make run` in one terminal; then, from another, the phase's transcript:
   `curl -s localhost:8000/api/health`, `/api/markets`, `/api/markets/sp500`,
   `/api/markets/sp500/stats`, `/api/markets/sp500/episodes`, `/api/markets/sp500/pace`,
   `-X POST /api/markets/sp500/backtest -d '{"mode":"contributions"}'`, `/api/settings`.
6. **The key round trip, by hand, which is the phase's headline:**
   `POST /api/settings/keys {"provider":"fred","api_key":"<a real key>"}` → the response shows a
   mask and not the key; `GET /api/settings/keys` → a mask, `used_by: []`; `POST
   /api/settings/keys/fred/test` → a real provider answer; `DELETE /api/settings/keys/fred` → 204.
   Then repeat the add and grep the whole uvicorn output for the key → **no match**.
7. **The leak-path transcript, by hand, at the log level that would otherwise expose it:**
   `make run` with `--log-level info` on uvicorn, add a key, trigger a refresh, and grep both the
   console and `/api/refresh/{id}/events` for the key → no match. This is §6's V3 and V4 as a
   human check, because a test can pin a filter but only the transcript shows what the person sees.
8. `POST /api/refresh` → the run id; `curl -N /api/refresh/{id}/events` → the frames stream per
   series and end with `run_done`; `GET /api/refresh/latest` → the same run.
9. **Restart the process** and re-run step 6's `GET /api/settings/keys` → the key is still there,
   still masked, which is what "stored locally and persists" means. Stop the process, use a fixture
   database with old bars, restart → `GET /api/health` reports `stale: true`.
10. `make test` again with the network unavailable → passes.

Step 6 is the phase's transcript: it is the first time a key can be added, tested, seen masked and
removed without ever appearing in a response or a log line.

### 7.3 Gate integrity check

Per the house habit, prove each tier can fail. Inject and revert: a route function with an
unannotated parameter (must fail `typecheck`); an unused import in `api/schemas.py` (must fail
`lint`); a `SeriesView` query model whose default differs from `SeriesView()`'s (must fail the
drift test); a `PUT /api/settings/thresholds` that persists before resolving (must fail the
absence-of-write test); the default `RequestValidationError` handler restored (must fail
`test_no_key_leak` at the malformed-sibling case); the `httpx` logger left at `INFO` with the
redaction filter removed (must fail the log capture). A tier that passes on a broken tree is worse
than no tier.

## 8. Risks and edge cases

| # | Risk | Mitigation |
| --- | --- | --- |
| R1 | **The key leaks through `httpx`'s INFO log line** — proven, not hypothesised (§2.1). Every keyed fetch writes the query string, and any `--log-level info` exposes it. | D7: `httpx` at `WARNING` **and** a root redaction filter, with an INFO-level capture in `test_no_key_leak.py` and the by-hand transcript in §7.2 step 7. |
| R2 | **The key leaks through a 422 body echo** — proven (§2.2). This is the highest-severity vector because it needs no logging configuration and returns the key to the browser. | D6: one custom handler, `input` never emitted. Tested with the exact malformed shape probed. |
| R3 | **The key leaks into the access log** if any route ever takes it as a query parameter — uvicorn's format includes the query string. | D5's body-only rule, and V4's capture. The rule must be stated in `README.md`, not just obeyed, or a later route will break it. |
| R4 | **The key leaks via `repr()`** of a request model in an exception message or a debug line. | D8: `Field(repr=False)`, no route logs a body, and a `repr()` assertion. |
| R5 | **The lump-sum backtest takes 35 s** (§2.5) and blocks a uvicorn worker, so one user action stalls every other request. | D4's cache makes the repeat instant; M4's wall-clock ceiling stops it worsening; the response carries the assumptions so a caller can see what it asked for. Q4 asks whether to go further. |
| R6 | **`/series` returns 792 KiB** for `sp500` (§2.5) and there is no compression middleware. | Recorded, not solved: decimation is phase 6's chart concern and a `max_points` parameter now would fix an API shape the chart has not asked for. The route honours `start`/`end`, so a caller can bound it today. |
| R7 | **A startup refresh silently reaches the network inside a test.** A plain `TestClient` runs no lifespan — which hides the risk rather than removing it, because a future test that does use the context manager would trip it. | D9: `refresh_on_startup` defaults to off and `settings.offline` suppresses it regardless; M8 tests both settings explicitly. |
| R8 | **A connection crosses threads** and raises `ProgrammingError` (§2.7). | D3's per-request dependency and D10's own-connection rule for the refresh thread; a test asserts the refresh thread opens its own. |
| R9 | **Two refreshes run at once** and interleave writes, or one blocks the other's request thread. | D10's one-run lock answering 409 with the running id, tested. `run_refresh`'s per-series writes are already idempotent, so a crashed run is repaired by the next one. |
| R10 | **The cache serves a stale band after a threshold edit, or stale numbers after a refresh.** Phase 4's R7 named exactly this. | D4 puts `thresholds` and `data_fingerprint` in the key, and the settings and refresh routes invalidate explicitly. Tested on both: an edit changes a band, and a refresh changes the bar count. |
| R11 | **A stored key unlocks nothing.** All 21 registry entries are `priority: [yahoo, bundled]`, so a FRED key changes no fetch — and the description promises keys "unlock better/longer sources". | D13: the settings route reports `used_by: []` honestly rather than implying a benefit. **This is the phase's sharpest honesty problem and it is surfaced, not hidden.** Q5 asks the person. |
| R12 | **A `NaN` reaching a response is a 500** because Starlette uses `allow_nan=False`. Measured zero today (§2.8), which is exactly why a guard is needed rather than a hope. | D1/M1's `_finite` normaliser in one place, tested with injected non-finite values. |
| R13 | **A circular import** if `app/analysis/__init__.py` ever imports a route module, or if a route module is imported from the package surface. | Routes import `app.analysis.cli` and `app.analysis`'s names directly; `test_the_package_surface_imports_no_submodule_of_itself` already forbids `__init__` importing `cli`, and it fails loudly if this is broken. |
| R14 | **`SCHEMA_VERSION` 3 breaks an existing database** or the migration test's `EXPECTED_TABLES`. | M6's `from_version < 3` step is additive (one new table, no ALTER on an existing one), and `test_db.py` gains the v2→v3 case with its rows intact, plus the new name in `EXPECTED_TABLES`. |
| R15 | **Offline mode reaches for a key** or for the network. | The refresh route forces the bundle map when `settings.offline` or `offline=true`, exactly as `_refresh_command` already does; `test_no_network.py`'s socket block covers the route because it is autouse. |
| R16 | **A route returns a 500 on an unrefused edge** — a series with two observations, a view window that leaves one point, `tnx`. | M2's handlers map the analysis layer's three `ValueError` subclasses to 404/409/422; `tnx` and a two-point series are explicit test cases. A 500 is reserved for a genuine bug. |
| R17 | **`/api/markets` costs 1.8 s** (§2.5) because it computes a pace badge per market, and the left rail calls it on every load. | It is inside one request and one worker; the 90 s refresh budget is not involved. Phase 6 decides whether the rail needs a cheaper badge endpoint; this plan does not pre-empt it. Q7 touches this. |

## 9. Open questions

1. **Where do the keys live, and how honest is the honesty?** D5/D12 put them in a `provider_key`
   table in the local SQLite file with `chmod 0600`, plaintext, and says so in `README.md`. The
   alternative is a separate `0600` file the database never holds. **Recommend the table**: the file
   permission is the real boundary either way, one store is one backup, and the limitation is the
   same. Confirm the plaintext-at-rest disclosure is acceptable for a single-user local app — it is
   the one place this phase deliberately does less than "secure".
2. **How much of the key is shown as a mask?** D5 shows the last four characters for a key of twelve
   or more, and nothing at all below that. **Recommend last-four**: it is what lets a person tell two
   keys apart, which is the whole point of "shown masked". The stricter alternative is a fixed
   `••••` with no characters at all, which discloses nothing but also identifies nothing. Confirm.
3. **Should startup refresh the data automatically, or only offer to?** D9 defaults it off and lets
   `create_app(refresh_on_startup=True)` start one. The description says "offers/does a background
   refresh". **Recommend: on in `make run`, off by default in `create_app`**, so the app's own
   behaviour matches the description while a test can never trip a network call by accident.
   Confirm the split.
4. **Is a 35 s lump-sum backtest acceptable as a request?** §2.5 measures it on the S&P. D4's cache
   makes the second call instant and M4's ceiling stops it worsening, but the *first* call still
   holds a worker for 35 s. **Recommend shipping it synchronous with the cache and a printed
   timing**, and revisiting if phase 7's Backtest tab feels slow — moving it to the job machinery M7
   already builds for refresh is a small change then and a large one now. A cheaper alternative
   exists (phase 4's plan records a vectorised path it measured at 0.002 s against 0.32 s for the
   per-prefix approach), which is a phase-4-shaped change and outside this phase's sentence.
   Confirm synchronous-with-cache, and confirm the vectorised path stays unbuilt.
5. **Should this phase make a stored key actually unlock something?** R11: no registry entry lists
   `fred`, so a key changes no fetch, while the description promises keys "unlock better/longer
   sources". Re-prioritising one series to `[yahoo, fred, bundled]` is a one-line registry edit that
   phase 2's validator already supports. **Recommend not in phase 5**: it changes which source
   answers for a shipped market, which is a data-provenance decision with its own verification, and
   D13 reports `used_by: []` honestly meanwhile. But this is the one place where the phase can be
   complete and the feature still feel inert, so it should be a decision rather than an omission.
6. **SSE or polling for refresh progress?** D11 ships both — SSE for the live view and a snapshot
   route for a reload. **Recommend both**, because §2.7 proves the SSE path is testable and the
   snapshot route is what makes a mid-run reload possible at all. If one must go, the snapshot route
   is the one to keep: it is simpler and phase 7 can poll it.
7. **Should `/api/markets` carry the pace badge at all?** It costs 1.8 s (R17) and phase 6 owns the
   rail that displays it. **Recommend yes**, because the description puts a pace badge in the left
   rail and computing it per market in the browser would mean twenty round trips; but if phase 6
   prefers a dedicated cheaper endpoint, this is the one route in §4.1 whose payload should shrink.
   Confirm the badge belongs here.
