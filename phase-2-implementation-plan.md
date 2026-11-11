# Phase 2 Implementation Plan — Data ingestion, registry and quality

## 1. Where the repository actually is

Verified at `9f3c2e1` (`Build milestone 5 of phase 1`), working tree clean. Phase 1 landed
all five of its milestones, so this plan builds on real files, not on the suggested layout:

| Path | State | Relevance to phase 2 |
| --- | --- | --- |
| `Makefile` | 6 targets: `setup`, `build`, `run`, `typecheck`, `lint`, `test` | gains ingest targets in M8 |
| `.agent/checks.json` | declares exactly `typecheck`, `lint`, `test`, each `["make", <target>]` | **the only tiers this phase may use** |
| `backend/pyproject.toml` | deps `fastapi`, `uvicorn`; dev group `httpx`, `mypy`, `pytest`, `ruff`; mypy `strict`; ruff selects `E,F,W,I,N,UP,B,SIM,C4,PT,RUF,ANN,D,S` | M1 changes dependencies; `ANN`+`D` mean every new function needs annotations and a docstring; `S` (bandit) constrains network code |
| `backend/uv.lock` | committed, used with `--locked` | **must be regenerated in M1** or every tier fails |
| `backend/app/config.py` | frozen `Settings(host, port)`, module-level `settings`, `REPO_ROOT`, `FRONTEND_DIST` | extended with DB path, offline flag, refresh tuning |
| `backend/app/main.py` | `create_app()`, health router, static mount, SPA fallback | **untouched in this phase** |
| `backend/app/api/health.py` | `GET /api/health` | untouched; no new routes in phase 2 |
| `backend/tests/` | `test_health.py`, `test_static.py`; **no `conftest.py` yet** | M1 adds `conftest.py` |
| `backend/tests/test_static.py` | 8 passed, 2 skipped on a clean tree | expected baseline count |
| `.gitignore` | ignores `/data/`, `backend/.venv/`, caches, `frontend/dist` | `/data/` already correct; bundled reference data lives outside it |
| `frontend/` | Vite/React shell | **no changes in phase 2** |

Confirmed by running them: `make typecheck` → exit 0 (`mypy` clean over 7 files),
`make test` → `8 passed, 2 skipped`.

Interpreter and libraries actually installed in `backend/.venv` today:

| | |
| --- | --- |
| Python | 3.12.12 (uv-managed); 3.12.3 system |
| `sqlite3` | library **3.50.4** — `ON CONFLICT … DO UPDATE`, `STRICT` and `WITHOUT ROWID` all available |
| `httpx` | 0.28.1 (dev group only today) — `MockTransport` verified working for offline fixtures |
| `pyyaml` | **not installed** — must be added |
| `pandas`, `numpy` | **not installed** — deliberately not needed until phase 3 |

## 2. What the probes actually showed

Everything below was executed against the live sources from this machine. It is the most
important section in this plan, because three findings invalidate assumptions the
description makes about the sources.

### 2.1 Yahoo is the only keyless source that works, and it rate-limits

`https://query1.finance.yahoo.com/v8/finance/chart/<sym>?period1=…&period2=…&interval=1d`

Per-symbol probes (successful pass, ~1 s apart, with a browser `User-Agent`):

| Symbol | Rows | First date | Last | `meta.currency` | `instrumentType` |
| --- | --- | --- | --- | --- | --- |
| `^GSPC` | 14 337 | 1970-01-02 | 2026-11-10 | USD | INDEX |
| `^IXIC` | 14 059 | 1971-02-05 | 2026-11-10 | USD | INDEX |
| `^RUT` | 9 867 | 1987-09-10 | 2026-11-10 | USD | INDEX |
| `^FTSE` | 11 010 | 1984-01-03 | 2026-11-10 | GBP | INDEX |
| `^GDAXI` | 9 997 | 1987-12-30 | 2026-11-10 | EUR | INDEX |
| `^N225` | 14 525 | 1970-01-05 | 2026-11-11 | JPY | INDEX |
| `^STOXX50E` | 4 932 | 2007-03-30 | 2026-11-10 | **None** | INDEX |
| `URTH` | 3 729 | 2012-01-12 | 2026-11-10 | USD | ETF |
| `EEM` | 5 933 | 2003-04-14 | 2026-11-10 | USD | ETF |
| `^TNX` | 14 337 | 1970-01-02 | 2026-11-10 | USD | INDEX |
| `AGG` | 5 817 | 2003-09-29 | 2026-11-10 | USD | ETF |
| `^TYX` | 12 537 | 1977-02-15 | 2026-11-10 | USD | INDEX |
| `GC=F` | 6 659 | 2000-08-30 | 2026-11-11 | USD | FUTURE |
| `SI=F` | 6 659 | 2000-08-30 | 2026-11-11 | USD | FUTURE |
| `CL=F` | 6 664 | 2000-08-23 | 2026-11-11 | USD | FUTURE |
| `DBC` | 5 224 | 2006-02-06 | 2026-11-10 | USD | ETF |
| `VNQ` | 5 565 | 2004-09-29 | 2026-11-10 | USD | ETF |
| `DX-Y.NYB` | 17 310 | 1971-01-04 | 2026-11-11 | USD | INDEX |
| `BTC-USD` | 4 439 | 2014-09-17 | 2026-11-11 | USD | CRYPTOCURRENCY |
| `ETH-USD` | 3 290 | 2017-11-09 | 2026-11-11 | USD | CRYPTOCURRENCY |
| `VBMFX` | 10 055 | 1986-12-11 | 2026-11-10 | USD | MUTUALFUND |
| `^VIX` | 9 616 | 1990-01-02 | 2026-11-10 | USD | INDEX |

**Trap A — `period1=0` silently truncates history at 1970-01-02.** `^GSPC` with
`period1=0` returns 14 337 rows starting 1970-01-02; with `period1=-2208988800` it returns
**24 833 rows starting 1927-12-30**. A full-history request must use a negative `period1`
(or a fixed early epoch), or the "full history" in the app is quietly shorter than the
source offers.

**Trap B — `adjclose` equals `close` exactly for indices.** For `^GSPC`, `adj_close/close`
was `1.0` at every one of 2 730 sampled points (min = max = 1.0). A naive "we got an
adjclose, so this is total return" rule would label the S&P 500 "total return", which the
description explicitly forbids ("price-only where it does not"). Basis must be decided by
*comparing* the two columns, not by the presence of the key.

**Trap C — 429 without a browser `User-Agent`, and 429 under load.** No `UA` header → `429`
with body `Edge: Too Many Requests`. A ~25-request burst also produced `429` that persisted
for several minutes across every symbol and both `query1`/`query2`. Any adapter test that
touches the network will flake; any verification run must pace itself. This is the single
biggest build-time risk (see R1).

**Trap D — dates must be computed in the exchange's own offset.** `meta.gmtoffset` is
present (e.g. `-18000` for `^GSPC`, timezone `EST`). Converting a bar timestamp to a date in
UTC works for most sessions but silently shifts the day for exchanges whose open is near
UTC midnight. The rule must be
`datetime.fromtimestamp(ts, tz=timezone(timedelta(seconds=gmtoffset))).date()`.

Other shapes confirmed: `quote.close` contains `null`s on some bars (must be skipped, not
zero-filled); `chart.error` carries failed-symbol payloads; an unknown symbol returns `429`
under load and `{"chart":{"result":null,"error":{...}}}` otherwise; an incremental request
(`period1` = 2026-11-01) returned exactly 7 rows, so incremental fetches genuinely work.

### 2.2 Stooq is behind a JavaScript proof-of-work challenge

Every path tried returned **796 bytes of HTML**, not CSV:

`/q/d/l/?s=^spx&i=d`, `/q/d/l/?s=%5Espx&i=d`, `?s=spy.us`, `?s=spy.us&i=d&f=sd2t2ohlcv`,
`?s=^spx&i=d&d1=20200101&d2=20210101`, `https://stooq.pl/q/d/l/…`, `https://stooq.com/db/h/`,
with and without a browser `User-Agent` and an `Accept: text/csv` header. The body is a
`<noscript>This site requires JavaScript to verify your browser` page that runs a SHA-256
proof-of-work and POSTs to `/__verify`.

**Consequence for the plan:** the Stooq adapter must exist, be fixture-tested, and be
correct — but it **cannot be relied on as the working fallback** from this machine, and it
must not be circumvented (implementing the PoW is not something this project should do).
Its job in phase 2 is: parse Stooq CSV when it is CSV; detect the challenge page and raise
`SourceUnavailable` in one clear flag. The end condition "registry loads end to end keyless"
is carried by Yahoo + bundled data, not by a working Stooq.

### 2.3 CoinGecko's free tier caps history at 365 days

Three attempts all returned `error_code 10012`:

> `Your request exceeds the allowed time range. Public API users are limited to querying
> historical data within the past 365 days.`

- `/coins/bitcoin/market_chart?vs_currency=usd&days=max&interval=daily` → 10012
- `/coins/bitcoin/market_chart/range?…&from=1388534400&to=1400000000` (2014) → 10012
- `/coins/bitcoin/history?date=01-02-2014` → 10012
- `/coins/bitcoin/market_chart?…&days=365` → **200**, daily points
- `/coins/list` → **200**, 1.5 MB
- `/ping` → **200**

So the description's premise that CoinGecko "offers longer history for a pair than Yahoo"
is **no longer true on the free tier** — Yahoo gives BTC from 2014-09-17 and ETH from
2017-11-09, while CoinGecko keyless gives one year. Priority for crypto must be
**Yahoo first, CoinGecko as a one-year cross-check / short-range fallback**, with the
truncation recorded as a flag rather than passed off as a long series.

### 2.4 FRED works keyless, and is the CPI answer

- `https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCSL` → **200**, 17 782 bytes,
  **959 rows**, `1947-01-01` (21.480) to `2026-10-01` (337.476), monthly.
- `https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10` → **200**, 269 347 bytes,
  `1962-01-02` … `2026-11-09`.
- Multiple ids in one request (`?id=CPIAUCSL,DGS10`) → a **ZIP** (`PK\x03\x04`), so the
  adapter must request one id at a time.
- `https://api.stlouisfed.org/fred/series?series_id=CPIAUCSL` → **400** without a key.

CPI is therefore available keyless for the bundled file *and* refreshable keyless later.
`FRED_API_KEY`, when present, only upgrades the path (JSON API, revisions, more series).

### 2.5 Sizes, so the bundled dataset decision is informed

- `^GSPC` 2010→2026: 2 730 rows, 119 574 bytes of `date,close,adj_close` CSV = **43.8 B/row**.
- Same content gzipped (level 9): 24 165 bytes = **8.9 B/row**, ratio **4.95**.
- Using the verified row counts above, the 20-series curated set plus `^TNX` is roughly
  **185 000 rows** at full available history → ≈ 5.5–8 MB raw CSV, **≈ 1.2–1.7 MB gzipped**.
  Restricted to 1990+, roughly 150 000 rows → ≈ 4.5 MB raw, ≈ 1 MB gzipped.

Bundling full history costs ~1.5 MB of committed binary. It buys "offline mode computes the
same numbers as online mode", which matters because the description says episodes are
"always computed from the full history". See Q1.

### 2.6 The registry arithmetic does not reach 20

Count the description's own list: equities 9 (S&P 500, Nasdaq, Russell 2000, FTSE 100, DAX,
Nikkei 225, Euro Stoxx 50, world, emerging markets) + bonds 2 (long Treasuries, US
aggregate) + commodities 4 (gold, silver, WTI, broad index) + real assets/currency 2 (REITs,
dollar index) + crypto 2 (BTC, ETH) = **19 markets**. The rate series is context, not a
market. The description also requires **≥20 curated markets**.

The plan therefore adds exactly one market that the description's own themes already imply:
**`TIP` (US TIPS)** — inflation-protected Treasuries, in the *real assets* group, directly
serving the document's first-class inflation toggle. `^TNX` stays as the "rate series for
context". That gives 20 markets + 1 context series = 21 registry entries. This is a
deliberate, flagged addition, not a silent one.

Also note `^STOXX50E` reports `currency: None` and `^TNX` is a **yield × 10**, not a price
(`4.88 %` appears as `48.8`). A yield series in the same table as prices would produce
nonsense drawdowns in phase 3, so the registry needs a `measure: price | yield` field and
validation must refuse to run price validation on a yield series without saying so.

## 3. Decisions to reject or bless before the build

| # | Decision | Why |
| --- | --- | --- |
| D1 | **No API routes in phase 2.** All ingestion is reachable through a CLI (`python -m app.ingest.cli`) and `make` targets; "progress" is CLI progress events plus rows in a `refresh_runs` table | Phase 5 owns "API layer … refresh trigger with progress". Building routes now would pre-empt it and duplicate the progress contract. |
| D2 | **No frontend change at all in phase 2** | The UI that displays health is phase 7; the offline switch is a backend flag. |
| D3 | **No pandas/numpy in phase 2.** The store speaks plain `list[tuple[date, float, float]]` | Ingestion needs no dataframe. This also keeps the store's read API stable for phase 3 to wrap. |
| D4 | **Add `pyyaml` and promote `httpx` to runtime dependencies** (keep `httpx` in the dev group too) | The registry is `app/data/registry.yaml` per the description, and 20+ hand-edited entries with comments are much better in YAML than JSON. `httpx` is needed at runtime for fetching and its `MockTransport` is what makes every adapter test offline (verified). |
| D5 | **Every adapter takes an injected `httpx.Client`**; production builds one, tests pass `httpx.MockTransport` | This is the mechanism behind "adapter tests run against fixtures". No monkeypatching of module globals. |
| D6 | **Prices are parsed with `decimal.Decimal` at the boundary, stored as SQLite `REAL`** | "Decimal-safe" is about parse fidelity, canonical dedup (`Decimal("1.10") == Decimal("1.1")`) and rejecting `NaN`/`inf` — not about decimal arithmetic in phase 3, whose math is float by the description's own choice of pandas/numpy. Alternative in Q3. |
| D7 | **Source priority is per series and lives in the registry**, not in code; the winning source is recorded per series | Straight from the description: "Selection is per series: the first source in priority that returns a usable series wins, and the choice is recorded". |
| D8 | **`FRED_API_KEY` is read from the environment only in phase 2**, never stored, never logged | Phase 5 owns the masked key store. This satisfies "FRED-if-keyed" without pre-building settings. |
| D9 | **Yahoo is primary for every series class; CoinGecko and Stooq are fallbacks that this machine cannot currently reach** | Evidence in §2.2, §2.3. The plan does not pretend otherwise. |
| D10 | **Bundled demo dataset is generated by a committed script and fetched once, then committed** | Tests must be offline (§2 evidence above), so the network work happens once, at build time, and the result is reviewed as data. |
| D11 | **`^TNX` is registered as a context series with `measure: yield`** and excluded from price validation and (later) drawdown analysis | A yield has no drawdown in the price sense. Storing it without this label is a data-quality bug waiting for phase 3. |

## 4. Scope

### In this phase

- `backend/app/db.py`: connection, pragmas, schema, `PRAGMA user_version` migration hook.
- `backend/app/ingest/store.py`: idempotent upsert keyed on `(series_id, date)`, range reads,
  health read/write, refresh-run bookkeeping.
- `backend/app/sources/`: `base.py` (the one interface), `http.py` (client, pacing, backoff),
  `yahoo.py`, `stooq.py`, `coingecko.py`, `fred.py`, `bundled.py`.
- `backend/app/data/registry.yaml`: 20 markets + 1 rate series, each with per-source symbols,
  currency, basis hint, `min_years`, and the required one-line "why this is a reliable
  long-term market" note.
- `backend/app/ingest/registry.py`: load + validate the registry, seed the `series` table.
- `backend/app/ingest/validate.py`: the five validation rules from the description.
- `backend/app/ingest/health.py`: build and persist the per-series health record.
- `backend/app/ingest/refresh.py`: incremental refresh, TTL, forced refresh, per-series
  failure tolerance, progress events.
- `backend/app/ingest/cli.py`: `refresh`, `health`, `verify` subcommands.
- `backend/app/data/reference/cpi_us_monthly.csv` + `demo/` bundled dataset + `manifest.json`
  + `backend/scripts/build_reference_data.py`.
- Tests: fixture-driven adapter tests, store/validation/health/refresh tests, a
  network-blocking guarantee, an offline-mode test.
- `Makefile` ingest targets; a short README section.

### Explicitly out of this phase

| Deferred | Phase |
| --- | --- |
| Any `/api/*` route beyond the existing `/api/health`; refresh progress over HTTP | 5 |
| Masked key store, settings UI, add-a-market flow | 5, 8 |
| Inflation adjustment, USD conversion, rebasing, stats, episodes, pace, backtests — **all** analysis | 3, 4 |
| Any use of stored data in the UI; Data & quality tab; health panel | 6, 7 |
| Alpha Vantage / Tiingo adapters | not this phase; the description lists them as keyed sources but the phase text names only "Yahoo, Stooq, CoinGecko, FRED-if-keyed, bundled" |
| `DATA.md` | 9 |
| Playwright, offline *verification pass* over the UI | 9 |

## 5. Target layout after Phase 2

New files only; nothing existing is deleted.

```text
backend/
  pyproject.toml                 # + pyyaml, + httpx runtime            (M1)
  uv.lock                        # regenerated                          (M1)
  app/
    config.py                    # + DB_PATH, OFFLINE, refresh tuning    (M1)
    db.py                        # connection, pragmas, schema, user_version (M1)
    ingest/
      __init__.py                                                       (M1)
      store.py                   # upsert, range read, health, run log   (M1)
      registry.py                # YAML load + validation + seeding      (M4)
      validate.py                # five rules -> flags                   (M5)
      health.py                  # health record build/persist           (M5)
      refresh.py                 # incremental orchestration + progress  (M6)
      cli.py                     # refresh | health | verify            (M4/M6)
    sources/
      __init__.py
      base.py                    # Source protocol + typed payloads      (M2)
      http.py                    # client, pacing, backoff, UA           (M2)
      yahoo.py                                                          (M2)
      stooq.py                   # + JS-challenge detection              (M3)
      coingecko.py               # + 365-day clamp                       (M3)
      fred.py                    # keyless CSV, keyed JSON               (M3)
      bundled.py                 # reads app/data/reference              (M3, data in M7)
    data/
      registry.yaml                                                     (M4)
      reference/
        cpi_us_monthly.csv                                              (M7)
        demo/<slug>.csv.gz  + manifest.json                             (M7)
  scripts/
    build_reference_data.py      # network, run once, output committed   (M7)
  tests/
    conftest.py                  # fixtures + network block              (M1)
    test_db.py test_store.py                                            (M1)
    test_sources_base.py test_yahoo.py test_http.py                     (M2)
    test_stooq.py test_coingecko.py test_fred.py test_bundled.py        (M3)
    test_registry.py                                                    (M4)
    test_validate.py test_health_from_data.py                           (M5)
    test_refresh.py                                                     (M6)
    test_offline_mode.py test_no_network.py                             (M7)
    fixtures/
      yahoo/*.json  stooq/*.csv  stooq/challenge.html
      coingecko/*.json  fred/*.csv  bundled/*.csv
Makefile                         # + ingest / ingest-full / health / offline-ingest (M8)
README.md                        # + a Data ingestion section           (M8)
```

`data/market.db` is created at runtime at the repo root and is already gitignored.

## 6. The interfaces this phase must get right

Named here so the milestones have something to build against and a reviewer has something
to reject.

### 6.1 The one adapter interface (`app/sources/base.py`)

```python
Measure = Literal["price", "yield"]
Basis = Literal["price", "total_return"]

@dataclass(frozen=True)
class Point:
    date: dt.date
    close: Decimal
    adj_close: Decimal

@dataclass(frozen=True)
class SourceSeries:
    points: list[Point]          # sorted, de-duplicated, positive
    source: str                  # 'yahoo', 'stooq', ...
    currency: str
    basis: Basis
    measure: Measure
    truncated: bool              # e.g. CoinGecko's 365-day cap
    fetched_at: dt.datetime
    note: str = ""

class SourceError(Exception): ...
class SourceUnavailable(SourceError):
    """The source could not be reached or refused the request (429, challenge page, 5xx)."""
class SourceEmpty(SourceError):
    """The source answered, but with no usable observations."""

class Source(Protocol):
    name: str
    def supports(self, spec: SeriesSpec) -> bool: ...
    def fetch(self, spec: SeriesSpec, *, start: dt.date | None = None,
              end: dt.date | None = None) -> SourceSeries: ...
```

`SourceUnavailable` and `SourceEmpty` are the two failure classes the refresh loop
distinguishes: the first means "try the next source", the second means "this source has
nothing for us — flag it". Anything else propagates as a per-series failure without
stopping the run.

### 6.2 Health record and flags (`app/ingest/health.py`)

A closed set of flag strings, because phase 7 renders them and phase 9 writes them up:

`non_positive_price`, `extreme_move`, `duplicate_dates`, `out_of_order_dates`, `long_gap`,
`stale`, `short_history`, `truncated_source`, `price_only`, `adjustment_changed`,
`yield_series`, `all_sources_failed`, `unverified`.

`price_only` is set whenever `adj_close == close` across the series — the honest label for
indices, per Trap B. `adjustment_changed` is set when an overlap check disagrees (R4).

### 6.3 The CLI contract (`app/ingest/cli.py`)

```text
python -m app.ingest.cli refresh [--full] [--force] [--only SLUG] [--offline]
python -m app.ingest.cli health  [--json]
python -m app.ingest.cli verify  [--min-years 15] [--json]
```

All three exit non-zero only on a *run-level* failure (registry invalid, DB unavailable).
Per-series failure is exit 0 with the failure printed and recorded — that is what "tolerates
per-series failure" means. `verify` prints one row per series: slug, source used, rows,
first, last, years, basis, measure, currency, flags.

## Milestones

### 1. Dependencies, database schema and the idempotent store

Adds `pyyaml` and promotes `httpx` to runtime dependencies (regenerating `uv.lock`), extends `Settings` with `db_path`, `offline`, `refresh_ttl_hours`, `gap_tolerance_days`, `extreme_move_pct` and `source_min_interval_s`, creates `app/db.py` with a `STRICT` schema guarded by `PRAGMA user_version` plus WAL pragmas, and `app/ingest/store.py` with `upsert_observations()` doing `ON CONFLICT (series_id, date) DO UPDATE`, range reads, and health and run bookkeeping. Adds `tests/conftest.py` with a `tmp_path` database fixture and the autouse socket block, and proves idempotence by upserting the same rows twice.

**Files:** backend/pyproject.toml, backend/uv.lock, backend/app/config.py, backend/app/db.py, backend/app/ingest/__init__.py, backend/app/ingest/store.py, backend/tests/conftest.py, backend/tests/test_db.py, backend/tests/test_store.py

**Tier:** test

### 2. Adapter interface, HTTP layer and the Yahoo adapter

Creates `app/sources/base.py` (the `Point`/`SourceSeries`/`Source` contract in §6.1) and `app/sources/http.py` (a shared `httpx.Client` with a browser `User-Agent`, a 20-second timeout, a per-host minimum interval, and exponential backoff honouring `Retry-After` on 429 and raising `SourceUnavailable`), then `app/sources/yahoo.py` handling the chart endpoint: negative `period1` for full history (Trap A), exchange-offset date mapping (Trap D), null closes skipped, `chart.error` to `SourceEmpty`, HTML or non-JSON to `SourceUnavailable`, missing `meta.currency` falling back to the registry, and basis decided by comparing `adjclose` to `close` (Trap B). Tests use `httpx.MockTransport` over committed fixtures only.

**Files:** backend/app/sources/__init__.py, backend/app/sources/base.py, backend/app/sources/http.py, backend/app/sources/yahoo.py, backend/tests/test_sources_base.py, backend/tests/test_http.py, backend/tests/test_yahoo.py, backend/tests/fixtures/yahoo/gspc_1y.json, backend/tests/fixtures/yahoo/stoxx50e_no_currency.json, backend/tests/fixtures/yahoo/not_found.json, backend/tests/fixtures/yahoo/adjclose_equals_close.json

**Tier:** typecheck

### 3. Stooq, CoinGecko, FRED and bundled adapters

Four adapters against fixtures. Stooq parses `date,open,high,low,close,volume` CSV and detects the JavaScript challenge page by content sniffing (796 bytes of HTML, not CSV), raising `SourceUnavailable`. CoinGecko converts epoch-millisecond points, clamps the request to its keyless 365-day window, and marks the result `truncated=True` with a `truncated_source` flag instead of presenting one year as a long history. FRED reads the keyless `fredgraph.csv` one id at a time (multiple ids return a ZIP), treats `.` as missing, and uses the keyed JSON API only when `FRED_API_KEY` is set. Bundled reads the committed reference CSVs and asserts their checksums.

**Files:** backend/app/sources/stooq.py, backend/app/sources/coingecko.py, backend/app/sources/fred.py, backend/app/sources/bundled.py, backend/tests/test_stooq.py, backend/tests/test_coingecko.py, backend/tests/test_fred.py, backend/tests/test_bundled.py, backend/tests/fixtures/stooq/spx.csv, backend/tests/fixtures/stooq/challenge.html, backend/tests/fixtures/coingecko/btc_365.json, backend/tests/fixtures/coingecko/range_10012.json, backend/tests/fixtures/fred/cpiaucsl.csv

**Tier:** test

### 4. The curated registry, its loader and `verify`

Writes `app/data/registry.yaml` with the 20 markets of §2.6 plus `^TNX` as a `measure: yield` context series, each entry carrying `id`, `name`, `asset_class`, per-source `symbols`, `currency`, `basis_hint`, `measure`, `min_years`, the one-line reliability note, and a per-series source priority list. Adds `app/ingest/registry.py` to load and validate it (unique ids, known asset class, known source names, non-empty note, `min_years` for non-crypto) and to seed the `series` table, and the `verify` subcommand that fetches each series and prints the verification table so "each symbol fetched and verified" is a command rather than a claim. The loader test is offline; `verify` itself is the networked acceptance step.

**Files:** backend/app/data/registry.yaml, backend/app/ingest/registry.py, backend/app/ingest/cli.py, backend/tests/test_registry.py

**Tier:** test

### 5. Validation rules and per-series health records

Implements the description's five checks in `app/ingest/validate.py` — non-positive prices, single-day moves beyond a configurable threshold, duplicated or out-of-order dates, gaps longer than a configurable number of trading days, and staleness against the expected last trading day (computed from an injected `today`, with a business-day tolerance so a foreign exchange holiday is not a false alarm, and a monthly rule for the CPI series). Adds `app/ingest/health.py` to assemble and persist the record: source, rows, first and last date, gap count, worst gap, basis, currency, last successful refresh, and the flag set from §6.2.

**Files:** backend/app/ingest/validate.py, backend/app/ingest/health.py, backend/tests/test_validate.py, backend/tests/test_health_from_data.py, backend/tests/fixtures/bundled/gappy.csv, backend/tests/fixtures/bundled/unsorted.csv, backend/tests/fixtures/bundled/extreme_move.csv

**Tier:** test

### 6. Incremental refresh with progress and per-series tolerance

Adds `app/ingest/refresh.py`: for each registry series decide full versus incremental from the last stored date, skip a series fresher than the TTL **unless** it is forced or its last attempt failed, walk the per-series source priority catching `SourceUnavailable` to fall through and `SourceEmpty` to flag, verify the adjustment basis across a 10-day overlap window and trigger a full backfill when it moved (R4), then persist observations, health and the run row. Emits `RefreshEvent` progress records (`series_start`, `series_done`, `series_failed`, `run_done` with index and total) consumed by the CLI printer and, in phase 5, by the endpoint. Extends `cli.py` with `refresh` and `health`.

**Files:** backend/app/ingest/refresh.py, backend/app/ingest/cli.py, backend/tests/test_refresh.py

**Tier:** test

### 7. Bundled CPI, offline demo dataset and offline mode

Ships `app/data/reference/cpi_us_monthly.csv` (from FRED `CPIAUCSL`, with a provenance header and the retrieval date), the generator `backend/scripts/build_reference_data.py` that fetches every registry series politely and writes `demo/<slug>.csv.gz` plus a `manifest.json` carrying per-series rows, first and last date, gzip checksum, source and fetch timestamp, and resumes rather than refetching series already present and fresh. Wires `OFFLINE=1` so the source priority collapses to `bundled`, refresh becomes a re-ingest from the bundled files, and no HTTP client is constructed. Two tests prove it: one runs a full offline ingest from the committed dataset and asserts every registry series lands with health rows, the other makes any socket call an immediate failure so the offline path cannot be silently online.

**Files:** backend/app/data/reference/cpi_us_monthly.csv, backend/app/data/reference/demo/manifest.json, backend/scripts/build_reference_data.py, backend/app/sources/bundled.py, backend/app/ingest/refresh.py, backend/app/config.py, backend/tests/test_offline_mode.py, backend/tests/test_no_network.py

**Tier:** test

### 8. Ingest targets, README section and the phase acceptance run

Adds `ingest`, `ingest-full`, `health` and `offline-ingest` targets to the `Makefile`, documents them in a new README section (what `verify` prints, what the flags mean, what offline mode does and does not do), then executes the acceptance sequence of §8.2 once and records the resulting per-series table. No new tier and no new code path: this milestone exists so the phase's end condition is a transcript, not an opinion.

**Files:** Makefile, README.md

**Tier:** none

## 8. Tests and verification

### 8.1 Tests written in this phase

| File | Asserts |
| --- | --- |
| `test_db.py` | schema creation is idempotent (`user_version` unchanged on re-init); `STRICT` rejects a text price; FK cascade removes observations |
| `test_store.py` | upserting the same `(series_id, date)` twice leaves one row with the newer value; out-of-order inserts read back sorted; `Decimal("1.10")` and `Decimal("1.1")` collapse to one row; range reads are inclusive both ends |
| `test_sources_base.py` | `SourceSeries` rejects unsorted or non-positive points; `Basis`/`Measure` literals are exhaustive |
| `test_http.py` | 429 then 200 retries and succeeds; persistent 429 raises `SourceUnavailable`; `Retry-After` is honoured; no request leaves without a UA and a timeout |
| `test_yahoo.py` | full-history request uses a negative `period1`; bar dates use `gmtoffset`; null closes skipped; `adjclose == close` yields `basis="price"`; missing `meta.currency` falls back; `chart.error` → `SourceEmpty`; HTML body → `SourceUnavailable`; incremental request carries the right `period1` |
| `test_stooq.py` | CSV parses to the same shape; the 796-byte challenge page raises `SourceUnavailable`, never a parse crash |
| `test_coingecko.py` | epoch-ms converted to dates; a request older than the keyless window is clamped and flagged `truncated`; error `10012` maps to `SourceUnavailable` |
| `test_fred.py` | keyless CSV parses; `.` becomes a gap not a zero; a keyed request is used only when `FRED_API_KEY` is set; a ZIP response is rejected with a clear error |
| `test_bundled.py` | a fixture CSV is read, checksummed and parsed; a checksum mismatch raises |
| `test_registry.py` | the committed registry loads; **≥20 entries with `asset_class != "rate"`**; ids unique; every entry has a note and ≥1 source; `^TNX` is `measure: yield`; the loader rejects a duplicate id and a missing note |
| `test_validate.py` | each of the five rules fires exactly once on a purpose-built series, with boundary values (a move exactly at the threshold does not fire; a gap exactly at the tolerance does not fire) |
| `test_health_from_data.py` | a synthetic series produces the expected record; `price_only` set for an index-shaped series and absent for an ETF-shaped one; a yield series is flagged `yield_series` and skips price validation |
| `test_refresh.py` | first run is full and second is incremental from the last stored date; TTL skips a fresh series but `--force` does not; a 429 on the first source falls through to the second; all-sources-fail flags the series, records the error and does not stop the run; an overlap disagreement forces a backfill; progress events arrive in series order with a matching total |
| `test_offline_mode.py` | `OFFLINE=1` ingests every registry series from `app/data/reference/` with no HTTP client constructed |
| `test_no_network.py` | with sockets blocked, the whole offline ingest path still passes — the guarantee that "offline" means offline |

Every one of these runs with no network access: adapters are driven by
`httpx.MockTransport`, and an autouse `conftest.py` fixture makes any real socket call raise.

### 8.2 Phase acceptance — the definition of done for Phase 2

Run in this order, with network available for steps 1–4 and removed for 5–7:

1. `rm -rf data && make setup` → exit 0 (this also proves `uv.lock` and `package-lock.json`
   are consistent with the changed manifests).
2. `make typecheck`, `make lint`, `make test` → all exit 0, `pytest` count above the phase-1
   baseline of `8 passed, 2 skipped`.
3. `make ingest` → prints 21 series, exit 0. `^TNX` and every market present; any series that
   could not be fetched is printed as **flagged with its reason**, not omitted.
4. `make health` → a table of 21 rows, each with source, rows, first and last date, flags; at
   least 20 rows with `asset_class != "rate"` and `rows > 0`.
5. `make ingest` **again** → identical row counts in `make health` (idempotence at the whole-
   pipeline level, not just the store).
6. `make offline-ingest` with network unavailable (`unshare -rn` if permitted, otherwise
   `HTTPS_PROXY` pointed at a dead port plus `OFFLINE=1`) → exit 0 and the same 21 series
   land from the bundled dataset.
7. `make test` with network unavailable → passes. This is the strongest single statement this
   phase can make.
8. Record the `verify` table (per-symbol rows, dates, basis, flags) in the milestone report,
   because "each symbol fetched and verified" has to be evidence.

Steps 3–7 are the scriptable form of the phase's end condition. There is no browser step in
this phase: nothing user-facing changed.

### 8.3 Gate integrity check

Per phase 1's habit, prove each gate can fail. Inject and revert: a price stored as text into a
`STRICT` column (must fail `test`); a wrong payload key in the registry loader (must fail
`typecheck`); an untyped `def fetch(x):` in `app/sources/` (must fail `typecheck` under
`--strict`); a print-and-continue in place of a `raise` in `validate.py` (must fail `test`).
A tier that passes on a broken tree is worse than no tier.

## 9. Risks and edge cases

| # | Risk | Mitigation |
| --- | --- | --- |
| R1 | **Yahoo rate-limits** — observed `429` after a ~25-request burst, persisting for minutes, and instantly without a browser `User-Agent` | Pacing (≥1 s/host, ≥2 s for Yahoo), exponential backoff honouring `Retry-After`, per-series failure isolation, and a resumable generator that skips series already fetched. The bundled dataset in M7 is the escape hatch: if the verification run is throttled, the offline path still satisfies the phase's end condition, and un-fetched series are flagged `unverified` rather than dropped. Budget for the build turn: ~20 series × ~2 s + retries ≈ 1–3 minutes. |
| R2 | **Stooq is unreachable** behind a JS proof-of-work challenge (§2.2) | The adapter is written and fixture-tested, detects the challenge and fails cleanly. The plan does **not** claim a working keyless fallback for indices; the registry priority is `[yahoo, stooq, bundled]` and `bundled` is what actually carries the fallback. Implementing the PoW is out of scope and a bad trade. |
| R3 | **CoinGecko cannot supply long crypto history keyless** (§2.3), contradicting the description | Yahoo is primary for BTC/ETH; CoinGecko is a one-year cross-check with `truncated_source` flagged. The description's stated preference is superseded by the source's own limits, recorded here and in a test. |
| R4 | **Dividend and split adjustments rewrite history.** Incremental refresh of an `adj_close` series is subtly wrong: a new dividend changes every historical adjusted value, so "append since last date" leaves a discontinuity at the seam | Fetch a 10-day overlap and compare stored against fetched `adj_close`; if the relative difference exceeds `1e-6`, flag `adjustment_changed` and backfill the full history in the same run. Tested by `test_refresh.py`. This is the correctness trap most likely to slip through. |
| R5 | **Foreign-exchange date drift** (Trap D) would put `^N225` bars on the wrong calendar day and make gap detection lie | Dates always derived with `meta.gmtoffset`; fixtures pin one negative-offset and one positive-offset symbol. |
| R6 | `period1=0` truncates history (Trap A) | Full-history requests use a negative epoch; a test asserts a full request never starts at 1970-01-02 for a symbol whose real start precedes it. |
| R7 | `mypy --strict` plus ruff `ANN`,`D`,`S` over HTTP code becomes noisy fast | Timeouts set explicitly (satisfies `S113`), every public function documented, `httpx` calls funnelled through `app/sources/http.py` so there is one place to annotate. If `S310` or `S113` still fire on the URL builder, narrow with a targeted `# noqa` and a comment rather than weakening the rule set. |
| R8 | Changing `pyproject.toml` without regenerating `uv.lock` fails **every** tier at once (`--locked`) | M1 regenerates and commits the lock in the same milestone; the failure mode is explicit and the fix (`uv lock --directory backend`) is already in the README's troubleshooting section. |
| R9 | An autouse socket block breaks a future legitimately-networked test | It is a fixture in `conftest.py` with an explicit opt-out marker; the generator lives in `scripts/`, is not collected by pytest, and is the only networked code path. |
| R10 | The bundled dataset is ~1.2–1.7 MB of gzipped binary, unreviewable as a diff | Per-series `.csv.gz` plus a `manifest.json` with checksums and provenance; the manifest is the reviewable artifact and `test_bundled.py` verifies the checksums. Q1 asks whether a shorter window is preferred. |
| R11 | Staleness false positives: a foreign exchange holiday, a monthly CPI series, or a source that lags a day | Tolerance is a business-day count (default 2) rather than an exact-date comparison, monthly series get their own rule, and `today` is injected so tests are not time bombs. |
| R12 | The 20-market arithmetic (§2.6) is a judgement call that changes the registry | Flagged explicitly; `TIP` is the proposed addition because it is the only one that serves an existing first-class feature (the inflation toggle). Q2 asks for confirmation. |
| R13 | `data/market.db` left in a half-written state by a killed ingest | WAL pragma, one transaction per series, and a `refresh_runs` row closed with a status — so a crashed run is visible as an unfinished run rather than silent corruption. |
| R14 | The build turn cannot fetch some symbols at all (R1 worst case) and the phase looks unfinished | The description's own rule applies: broken series are **flagged, never silently dropped**. `verify` prints the failure with the reason, the health record carries `unverified` or `all_sources_failed`, and the milestone report states the count. The end condition still holds for the series that loaded, plus offline. |

## 10. Open questions

**Q1 — How much history goes in the bundled demo dataset?** Options: (a) full available
history for all 21 series, ≈ 1.2–1.7 MB gzipped, and offline numbers match online numbers
exactly; (b) 1990 onward, ≈ 1 MB, honest about a shorter window but disagreeing with online
for indices; (c) full history only for pre-1990 series, 1990+ elsewhere. Recommend **(a)**:
it is the only option where "always computed from the full history" is true in offline mode,
and ~1.5 MB of committed gzip is a small price. If binary in git is unwelcome, (b) is the
fallback and the manifest records the window.

**Q2 — Is adding `TIP` the right way to reach 20 markets?** The description's own list totals
19 (§2.6) while the definition of done requires ≥20. Recommend `TIP` (US TIPS) in the
real-assets group, because it serves the inflation toggle that the document calls
first-class. Alternatives: a second bond fund (`VBMFX`, 1986, longer and cleaner — but then
bonds are double-counted), `SHY` (short Treasuries), or accepting 19 and recording the
shortfall. This changes `registry.yaml` and nothing else.

**Q3 — Store prices as `REAL` or as canonical decimal `TEXT`?** D6 recommends `REAL` with
`Decimal` at the parse boundary, because phase 3's math is float by construction. The
alternative — `TEXT` holding a canonical decimal string, converted on read — is strictly more
faithful and makes the upsert's equality test exact, at the cost of a conversion on every read
and a `CAST` in any future SQL aggregation. If "decimal-safe" is meant literally end to end,
say so now; it is a schema decision and expensive later.

**Q4 — Should `verify` write a committed verification snapshot?** A committed
`backend/tests/fixtures/registry_verification.json` (per-symbol rows, first and last date,
fetch date) would catch source drift — a symbol that changes its history window — at `test`
time, offline. The cost is a file that goes stale and must be regenerated whenever a source
changes its data. Recommend committing it: it is the cheapest regression test this phase can
buy, and the only way the "verified" claim survives past the run that made it.

**Q5 — Is a browser `User-Agent` on the Yahoo and Stooq requests acceptable?** It is what the
endpoints expect and what makes keyless access work at all (no UA → immediate `429`). But it
is mildly impolite to present as a browser. The alternative — a descriptive UA naming the
project — may be rate-limited harder or refused. Recommend a descriptive UA
(`market_analysis/0.1 (+local single-user dashboard)`), accept the higher chance of `429`, and
let the backoff and the bundled dataset carry it; this is a one-line change if the owner
prefers to present as a browser.

**Q6 — Should `FRED_API_KEY` be the only keyed source in this phase?** The phase text says
"FRED-if-keyed", and adding Alpha Vantage and Tiingo now would mean three keyed adapters built
against three APIs with no UI to enter the keys until phase 5. Recommend FRED only, with the
adapter registry written so a keyed source is a class and an entry, not a refactor. Confirm.

**Q7 — Should refresh record a per-run wall-clock budget?** A refresh that starts on app open
(phase 5's staleness check) must not block the UI for minutes if Yahoo is throttling.
Recommend the refresh loop take a `max_seconds` (default ~90) and stop cleanly between series,
leaving the rest for the next run with their health rows untouched. Cheap now, awkward to
retrofit once phase 5's startup hook exists. Confirm the default.
