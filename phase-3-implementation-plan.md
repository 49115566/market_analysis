# Phase 3 Implementation Plan — Analysis core

## 1. Where the repository actually is

Verified at `f01747d` (`Build milestone 8 of phase 2`), working tree clean. Phase 2 landed all
eight of its milestones, so this plan builds on real files:

| Path | State | Relevance to phase 3 |
| --- | --- | --- |
| `.agent/checks.json` | declares exactly `typecheck`, `lint`, `test` → `make <target>` | **the only tiers this phase may use** |
| `backend/pyproject.toml` | deps `fastapi`, `httpx`, `pyyaml`, `uvicorn`; dev `httpx`, `mypy 2.4.1`, `pytest 9.2.0`, `ruff 0.17.4`, `types-pyyaml`; mypy `strict = true`; ruff selects `E,F,W,I,N,UP,B,SIM,C4,PT,RUF,ANN,D,S` | **marker 1 changes this file** and `uv.lock` |
| `backend/uv.lock` | committed, used with `--locked` | must be regenerated in M1 or every tier fails |
| `backend/app/db.py` | `SCHEMA_VERSION = 1`; tables `series`, `observations`, `refresh_runs`, `series_health`, `series_flag` | **unchanged**: phase 3 persists nothing |
| `backend/app/ingest/store.py` | `read_observations(conn, series_id, start, end) -> list[Observation]`, `read_flags`, `read_health`; **no reader for the `series` metadata table** | the analysis layer's only input from storage |
| `backend/app/ingest/store.py::Observation` | `date: dt.date`, `close: float`, `adj_close: float` | the values are floats, not Decimal — tolerance-based assertions only |
| `backend/app/data/registry.yaml` | 21 entries: 20 markets + `tnx` (`measure: yield`) | `asset_class`, `measure`, `currency` are the metadata analysis needs |
| `backend/app/ingest/registry.py` | `load_registry()`, `Registry.get()`, `RegistryEntry` with `.spec`, `.asset_class`, `.measure`, `.currency`, `.min_years` | where `SeriesMeta` comes from, at the caller |
| `backend/tests/conftest.py` | autouse socket block; fixtures `db_path`, `conn`, `price_series` | reused by the analysis tests that read from the store |
| `backend/app/data/reference/cpi_us_monthly.csv` | 957 data rows, `1947-01-01`…`2026-10-01`, three provenance comment lines, `date,close` | the deflator, already committed |
| `backend/app/data/reference/manifest.json` | 22 series incl. `cpi_us` | `BundledSource` already resolves `cpi_us` |
| `backend/tests/test_offline_mode.py` | asserts `set(manifest["series"]) == {*registry.ids, "cpi_us"}` and `len(registry.ids) == 21` | **constrains where FX data may live** (R4) |
| `backend/tests/test_registry.py` | asserts `len(registry) == 21`, `len(registry.markets) == 20`, exactly one `measure: yield` | same constraint |
| `Makefile` | targets `setup build run typecheck lint test ingest ingest-full health offline-ingest` | M12 adds `analysis` |
| `frontend/` | untouched since phase 1 | **no frontend change in phase 3** |

Confirmed by running them on this tree: `make typecheck` → exit 0 (mypy clean over 39 files),
`make test` → **450 passed, 2 skipped**.

The libraries the description names for the math are **not installed**: `import numpy` in
`backend/.venv` raises `ModuleNotFoundError`. Phase 2's plan deferred pandas/numpy to this phase
on purpose; installing them is milestone 1.

## 2. What the probes actually showed

Every claim below was executed against this machine, the committed bundle, or a throwaway copy of
`backend/` in `/tmp`. The throwaway copy is why no lockfile in this worktree changed.

### 2.1 The numeric stack installs and survives `mypy --strict`, with one condition

- `uv add numpy==2.3.4 pandas==2.3.3` resolves cleanly; the lock gains `numpy`, `pandas`,
  `python-dateutil`, `pytz`, `tzdata`.
- `mypy --strict` over a module that imports both **fails** with
  `Library stubs not installed for "pandas"  [import-untyped]`.
- Adding the dev dependency `pandas-stubs==2.3.3.251201` makes the same module pass
  `Success: no issues found in 1 source file`. `numpy` ships its own `py.typed`, so it needs no
  stub package.

**Consequence:** `pandas-stubs` is a hard dev dependency of this phase, not a nicety. Without it
`make typecheck` fails the moment the first analysis module lands.

### 2.2 `rolling("<n>YE")` raises — calendar windows must use positions

```
ValueError: <2 * YearEnds: month=12> is a non-fixed frequency
```

raised from `Series.rolling("2YE")`. The description asks for rolling 1/3/5/10-**year** windows
and rolling N-**year** highs/lows, so the obvious pandas spelling does not work. The verified
alternative is position lookup:

```python
target = index - pd.DateOffset(years=years)
starts = index.searchsorted(target, side="left")   # first position inside the window
```

Probed on a four-point series: `starts(2y) == [0, 0, 0, 2]`, `high(2y) == [100, 150, 150, 120]`,
`low(2y) == [100, 100, 90, 90]` — i.e. correct trailing calendar windows. This helper is
load-bearing for M7 and M8 and must exist once, not twice.

### 2.3 Episode arithmetic on the real bundle, and where the time goes

A running-peak drawdown pass with a 20 % threshold over the **committed** bundle gives:

| series | first…last | rows | episodes @ 20 % | deepest |
| --- | --- | --- | --- | --- |
| `sp500` | 1927-12-30…2026-11-10 | 24 833 | 12 | −86.2 %, peak 1929-09-16, trough 1932-06-01, recovery 1954-09-22 |
| `treasuries_long` (`VUSTX`, 10 %) | 1986…2026 | 10 199 | 12 (1 unrecovered) | −46.2 % |
| `bonds_aggregate` (`VBMFX`, 10 %) | 2003…2026 | 5 817 | 1 (unrecovered) | −18.8 % |
| `bitcoin` (30 %) | 2014-09-17…2026-11-11 | 4 439 | 8 (1 unrecovered) | −83.4 % |
| `gold` | 2000…2026 | 6 575 | 5 (1 unrecovered) | −44.4 % |

The second-deepest S&P episode is 2007-10-09 → 2009-03-09, −56.8 %, recovered 2013-03-28. Those
are the historical facts the M5 tests can be anchored to (see §8.2).

**Performance evidence, and it matters.** The whole 21-series pass with a *running* peak and one
precomputed volatility series takes **0.7 s**. A variant that recomputed a 252-sample stdev per
peak took **31.9 s** on the same data. Volatility-scaled episodes must therefore precompute the
rolling volatility as a series once (M6), not per episode.

### 2.4 Volatility-scaled episodes are extremely sensitive to `K`

Using a 252-session trailing sample stdev of log returns, annualised, measured **at the peak**:

| series | ann. vol | K = 1.0 | K = 1.5 | K = 2.0 |
| --- | --- | --- | --- | --- |
| `sp500` | 18.9 % | 22 episodes | 15 | 9 |
| `treasuries_long` | 11.3 % | 14 | 2 | 1 |
| `bitcoin` | 55.1 % | 3 | 1 | **0** |

`bitcoin` producing **zero** episodes at `K = 2.0` is the decisive datum: `K` is not a cosmetic
knob, and the default plus the warm-up rule need a stated decision (Q4). It also proves the
definition does what the description wants — sleepy bonds and BTC judged on the same yardstick
(`K = 1.5` gives bonds 2 episodes and BTC 1, rather than 12 and 8 from a flat 20 %).

### 2.5 The CPI reference has a hole, and it starts after the S&P does

- The committed file is missing **2025-10** (checked month by month from 1947-01 to 2026-10).
  Month-boundary arithmetic that assumes a dense monthly index will either raise or silently
  interpolate across it.
- CPI starts **1947-01** while `sp500` starts **1927-12-30**. A real (deflated) S&P series is
  therefore 20 years shorter than the nominal one, and that truncation must be reported, not
  silently applied.
- `BundledSource().fetch(SeriesSpec(id="cpi_us", …))` already works: **957 points**,
  1947-01-01…2026-10-01, `basis="price"`. Phase 3 needs no new CSV parser for CPI.

### 2.6 Keyless FX exists, and the quoting conventions disagree

Needed currencies are only **GBP** (`ftse_100`), **EUR** (`dax`, `euro_stoxx_50`) and **JPY**
(`nikkei_225`); the other 17 series are already USD.

- **FRED keyless CSV works** for the daily bilateral rates:
  `DEXUSEU` 1999-01-04…2026-11-06, `DEXUSUK` 1971-01-04…, `DEXJPUS` 1971-01-04… — all `200`, all
  `observation_date,<id>` with plain decimals.
- **Yahoo works too but flips convention per symbol**: `EURUSD=X` has `meta.currency = "USD"` and
  quotes 1.109 (USD per EUR), while `JPY=X` has `meta.currency = "JPY"` and quotes 159.88 (JPY per
  USD). A naive "fetch `<CCY>USD=X`" is wrong for JPY.

**Consequence:** the FX series must be stored in one stated convention — *USD per one unit of the
foreign currency* — and inverted at load for the JPY pair. `DEXJPUS` is already JPY per USD, so it
inverts to ≈0.00625; the probe confirms `JPYUSD=X` quotes exactly 0.00625, so the two sources agree
after conversion. This is the trap that would otherwise produce a Nikkei priced in yen-squared.

### 2.7 Cross-market alignment loses rows, and daily is not the only option

`dax` ∩ `sp500` on shared dates is **9 588** rows over the full history, and **2 715** rows in
2010–2020 against 2 785 `dax` days and 2 769 `sp500` days in the same window — an inner join
discards ~2.5 % of each side. Correlation is therefore a *paired-observation* statistic and the
overlap count must be reported with it (Q6).

## 3. Decisions to reject or bless before the build

| # | Decision | Why |
| --- | --- | --- |
| D1 | **Analysis is pure.** `adjust`, `metrics`, `episodes`, `peaks`, `correlation` do no I/O, take no clock, and never touch `sqlite3`. | The description's own end condition is "pure functions, unit-tested against hand-built series"; `validate.py` already established the injected-clock habit. |
| D2 | **`reference.py` is the only analysis module that reads a file**, and it does so by delegating to the existing `BundledSource`. | Reuses a checksum-verified, comment-header-aware reader that already resolves `cpi_us`. No second CSV parser. |
| D3 | **Series metadata is an argument, not a store read.** `SeriesMeta` carries id, name, asset_class, measure, currency; the caller takes it from the registry. | `store.py` has no reader for the `series` table and `health.py` already documented that gap. Mirroring `build_health` keeps analysis pure and `store.py` untouched. |
| D4 | **`measure: yield` is refused, not analysed.** Any price/return function raises on `tnx`. | `registry.yaml` trap 3 and `validate.py` both state a yield must never go through price maths. A −46 % "drawdown" on a yield would be a fabricated insight. |
| D5 | **No API routes, no caching layer, no persistence in phase 3.** Results are computed on demand; the cache and the routes are phase 5. | Phase 5 owns "API layer and settings". The envelope in M1 is what makes caching *safe* later (cache key = settings); building the cache now would pre-empt the route contract. |
| D6 | **No database migration.** `SCHEMA_VERSION` stays 1 and no table is added. | Nothing in phase 3 needs storage. Threshold *persistence* is phase 4/5. |
| D7 | **Defaults live as module constants in `episodes.py` / `metrics.py`, not in `config.py`.** | `config.py` is environment plumbing; a per-asset-class crash default is a domain constant, and phase 4/5 will make it editable. Keeps the write set small. |
| D8 | **Every result is an immutable envelope carrying the settings that produced it.** | The description says so explicitly ("every result carries the settings that produced it"). Frozen dataclasses also stop a caller from mutating a view under a cached result. |
| D9 | **Stat keys are a closed `Literal`, defined here.** | Phase 6/7 must attach a plain-language explanation to *every* statistic; if phase 3 hands back free-text keys, phase 7 will invent a second vocabulary and some stats will silently lack an explanation. |
| D10 | **No frontend change at all in phase 3.** | The charts that consume these numbers are phase 6/7. |
| D11 | **FX reference data is committed as plain CSVs under `app/data/reference/fx/`, outside the manifest and outside the registry.** | See R4: the registry and manifest counts are pinned by existing tests, so adding FX there breaks `test_registry.py` and `test_offline_mode.py` and forces a networked bundle rebuild. A separate directory touches neither. |
| D12 | **`year_fraction = days / 365.25`, one helper, used by CAGR and every rolling window.** | Exactly the constant `health.py` and `cli.py` already use for "how many years is this series". One definition, testable directly. |

## 4. Scope

### In this phase

- `backend/app/analysis/`: `settings.py` (view settings, `SeriesMeta`, result envelope, stat keys),
  `series.py` (`PriceSeries`, construction from observations, window and basis selection),
  `adjust.py` (deflation, rebasing, moving average, smoothing, USD conversion),
  `reference.py` (CPI and FX reference loading via `BundledSource`),
  `episodes.py` (drawdown, underwater curve, both crash definitions),
  `peaks.py` (all-time high and age, rolling N-year highs/lows, peak/trough table),
  `metrics.py` (CAGR, annualised volatility, rolling returns, underwater statistics, trend
  deviation, percentile), `correlation.py` (alignment, correlation matrix, combined crash
  timeline), `cli.py` (`analyze`, so the phase has a transcript).
- Dependency work: `numpy`, `pandas` runtime; `pandas-stubs` dev; regenerated `uv.lock`.
- Committed FX reference files and a small extension to `scripts/build_reference_data.py`.
- Tests: one module per analysis module, all hand-built series with known answers, plus an
  end-to-end pass over the committed bundle.
- A `make analysis` target and a README section.

### Explicitly out of this phase

| Deferred | Phase |
| --- | --- |
| Buy-pace / sell-urgency engines, the "why" breakdown, threshold persistence | 4 |
| Both backtest modes, assumptions, in-sample labelling | 4 |
| Any `/api/*` route, the result cache, startup staleness | 5 |
| Every chart, the control bar, the "?" popover and glossary *content* | 6, 7 |
| Compare view, settings screen, add-a-market | 8 |
| `DATA.md`, Playwright, the offline UI pass | 9 |
| A per-asset-class crash-defaults *editor* | 4/5 (phase 3 supplies the defaults and accepts an override) |

## 5. Target layout after Phase 3

New files only, plus four edits.

```text
backend/
  pyproject.toml                 # + numpy, pandas; + pandas-stubs (dev)     (M1)
  uv.lock                        # regenerated                                (M1)
  app/analysis/
    __init__.py                  # the public surface                         (M1, M12)
    settings.py                  # SeriesMeta, SeriesView, AnalysisResult, Key (M1)
    series.py                    # PriceSeries, build, window, basis, yield guard (M2)
    adjust.py                    # deflate, rebase, moving_average, smooth,
                                 #   to_usd                                  (M3, M10)
    reference.py                 # load_cpi, load_fx                          (M4, M10)
    episodes.py                  # drawdown, underwater, percentage and
                                 #   volatility-scaled episodes              (M5, M6)
    peaks.py                     # all-time high/age, rolling highs/lows      (M7)
    metrics.py                   # cagr, volatility, rolling returns,
                                 #   underwater stats, trend, percentile     (M8, M9)
    correlation.py               # align, correlation matrix, crash timeline  (M11)
    cli.py                       # analyze                                    (M12)
  data/reference/fx/
    eurusd.csv gbpusd.csv jpyusd.csv   # USD per 1 foreign unit, committed    (M10)
  scripts/build_reference_data.py      # + FX fetch                          (M10)
  tests/
    test_analysis_series.py                                          (M2)
    test_analysis_adjust.py                                          (M3, M10)
    test_analysis_reference.py                                       (M4, M10)
    test_analysis_episodes.py                                        (M5, M6)
    test_analysis_peaks.py                                           (M7)
    test_analysis_metrics.py                                         (M8, M9)
    test_analysis_correlation.py                                     (M11)
    test_analysis_end_to_end.py                                      (M12)
Makefile                         # + analysis target                          (M12)
README.md                        # + an Analysis section                      (M12)
```

Nothing is deleted and nothing outside this list is expected to change. `db.py`, `store.py`,
`config.py`, `validate.py`, `refresh.py`, `registry.yaml`, `manifest.json` and all of `frontend/`
should be untouched; if the build turn finds it needs one of them, that is a discovery to record,
not a failure.

## 6. The interfaces this phase must get right

Named so the milestones have something to build against and a reviewer has something to reject.
These are the *shape to build*, not applied code.

### 6.1 The value types (`app/analysis/settings.py`)

```python
Measure = Literal["price", "yield"]          # re-used from app.sources.base
Basis   = Literal["price", "total_return"]

@dataclass(frozen=True)
class SeriesMeta:
    id: str; name: str; asset_class: str; measure: Measure; currency: str

Deflation = Literal["nominal", "real"]
Currency  = Literal["native", "usd"]
Axis      = Literal["linear", "log"]
CrashKind = Literal["percentage", "volatility"]

@dataclass(frozen=True)
class SeriesView:
    basis: Basis = "price"
    deflation: Deflation = "nominal"
    currency: Currency = "native"
    start: dt.date | None = None      # comparison window, inclusive
    end: dt.date | None = None
    rebase_at: dt.date | None = None  # None = absolute
    moving_average: int | None = None # observations
    smooth: int | None = None         # observations
    axis: Axis = "linear"
    crash: CrashKind = "percentage"
    crash_threshold: float | None = None  # None = the asset-class default
    volatility_k: float = 1.5

@dataclass(frozen=True)
class AnalysisResult:
    meta: SeriesMeta
    view: SeriesView
    warnings: tuple[str, ...]     # e.g. "real series starts 1947-01-01 (CPI)"
```

`AnalysisResult` is generic over its payload (`payload: Mapping[str, object]` or a typed
`field`), so one envelope serves the stats block, the episode table and the correlation matrix
without each growing a settings copy of its own.

`Key: Literal[...]` is the closed set of statistic names — `cagr`, `volatility`,
`rolling_return_1y` … `percentile`, `trend_deviation`, `share_underwater`,
`longest_underwater`, `current_drawdown`, `deepest_drawdown`, `all_time_high_age`. M9's metrics
return a `Mapping[Key, float | None]`; the test asserts every `Key` appears, so phase 7 can pin an
explanation to each and cannot miss one.

### 6.2 The series bridge (`app/analysis/series.py`)

```python
@dataclass(frozen=True)
class PriceSeries:
    meta: SeriesMeta
    index: pd.DatetimeIndex            # sorted, unique
    values: pd.Series                  # float64, same order
    basis: Basis
    source_span: tuple[dt.date, dt.date]

def build_series(
    meta: SeriesMeta,
    observations: Sequence[Observation],
    *,
    basis: Basis = "price",
    start: dt.date | None = None,
    end: dt.date | None = None,
) -> PriceSeries: ...
```

Rules this function owns, each with a test:

- `basis="total_return"` reads `adj_close`, `basis="price"` reads `close`. Traps B and R4 from
  phase 2 mean a `price` basis on a `total_return` series must **not** silently fall back.
- `measure == "yield"` raises `NotAnalysable` (D4) — the one guard that keeps `tnx` out of every
  price function.
- The window is inclusive at both ends and is applied **after** construction, so a caller cannot
  get a silently different series by ordering the arguments.
- Fewer than two points after windowing raises `NotAnalysable` with the count in the message.
- Duplicate dates cannot appear (the store is `PRIMARY KEY (series_id, date)`), but a caller may
  hand a hand-built sequence: duplicates collapse to the last value, matching
  `sources.base.sorted_unique_points`.

### 6.3 `adjust.py`

`deflate(values, cpi, *, base: dt.date | None) -> pd.Series` — `real = nominal × CPI(base)/CPI(t)`,
CPI held as a monthly index keyed by month start and carried **forward** to each price date (never
interpolated across the 2025-10 hole; a missing month is a warning, not a gap to smooth over).
`rebase(values, at) -> pd.Series` — `values / value_at(at) * 100`, with a stated policy when `at`
is not a trading day (first observation on or after it). `moving_average(values, window)` and
`smooth(values, window)` — trailing, `min_periods=window`, leading `NaN` preserved rather than
backfilled. `to_usd(values, fx, *, quote_currency)` — multiplies by the *USD per foreign unit*
rate, after inverting the pair when the stored series is quoted the other way (R6).

### 6.4 `episodes.py`

```python
@dataclass(frozen=True)
class Episode:
    peak_date: dt.date
    trough_date: dt.date
    recovery_date: dt.date | None     # None == "not yet recovered"
    depth: float                      # negative fraction, e.g. -0.568
    peak_to_trough_days: int
    trough_to_recovery_days: int | None
    underwater_days: int              # peak -> recovery, or peak -> last observation
    recovered: bool

def drawdown(values) -> pd.Series                  # underwater curve, <= 0
def current_drawdown(values) -> float
def deepest_drawdown(values) -> float
def episodes(values, *, threshold) -> list[Episode]
def volatility_thresholds(values, *, k) -> pd.Series   # precomputed, per date
def episodes_by_volatility(values, *, k) -> list[Episode]
```

`DEFAULT_CRASH_THRESHOLDS = {"equity": 0.20, "bond": 0.10, "commodity": 0.20, "crypto": 0.30,
"real_asset": 0.20, "currency": 0.10, "rate": 0.10}` — the description's "roughly 20 % equities,
10 % bonds" plus a stated value for every class the registry actually uses, so no lookup can fail.
`DEFAULT_VOLATILITY_K = 1.5` (Q4).

The episode rule is the part that must be written down in the module docstring, because three
sensible readings exist and only one can be tested: an episode **starts** when the fall from the
running peak strictly exceeds the threshold; the **peak** is that running peak's date; the
**trough** is the lowest observation before recovery; **recovery** is the first observation at or
above the peak value; and the running peak resets to the recovery point. "Always computed from the
full history" (the description's phrase) means `episodes()` never receives a windowed series —
the window governs the table's *display*, not the maths.

### 6.5 `correlation.py`

`align(series_by_id) -> tuple[pd.DatetimeIndex, dict[str, pd.Series]]` — inner join on dates, with
the overlap count returned; `correlation_matrix(aligned, *, window) -> pd.DataFrame`;
`crash_timeline(series_by_id, *, view) -> list[tuple[str, Episode]]`. The timeline is the cheapest
genuinely useful insight in the description, and it is data, not a chart: the chart is phase 8.

## Milestones

### 1. Dependencies, lockfile and the analysis value types

Adds `numpy` and `pandas` as runtime dependencies and `pandas-stubs` to the dev group, regenerates `backend/uv.lock`, and creates `app/analysis/__init__.py`, `settings.py` (`SeriesMeta`, `SeriesView`, `AnalysisResult`, the closed `Key` literal) and the `PriceSeries` value type in `series.py`, so that `mypy --strict` proves the numeric stack and its stubs are wired in before a single line of maths depends on them.

**Files:** backend/pyproject.toml, backend/uv.lock, backend/app/analysis/__init__.py, backend/app/analysis/settings.py, backend/app/analysis/series.py

**Tier:** typecheck

### 2. Building an analysable series: basis, window, envelope and the yield guard

Fills in `build_series()` over `store.Observation` — price-versus-total-return selection that never silently falls back, an inclusive comparison window, duplicate collapsing, a `NotAnalysable` refusal for a `measure: yield` series and for fewer than two points — and wires the warnings tuple so the envelope records CPI truncation and stored data flags.

**Files:** backend/app/analysis/series.py, backend/tests/test_analysis_series.py

**Depends-on:** 1

**Tier:** test

### 3. Inflation adjustment, rebasing, moving average and smoothing

Implements `deflate()`, `rebase()`, `moving_average()` and `smooth()` in `adjust.py` as pure functions over a `PriceSeries` and an injected CPI series, with the deflation anchor, the non-trading-day rebase policy and the trailing-window `NaN` behaviour all pinned by hand-built series whose answers are arithmetic.

**Files:** backend/app/analysis/adjust.py, backend/tests/test_analysis_adjust.py

**Tier:** test

### 4. The committed CPI reference and monthly-to-daily deflation

Adds `reference.py` with `load_cpi()` delegating to the already-verified `BundledSource` for a `cpi_us` spec, enforcing a stated monthly-to-daily alignment (month-start key, carried forward, never interpolated across the missing 2025-10 month), reporting the 1947-01 start as a truncation warning, and refusing a non-monthly or non-positive CPI file.

**Files:** backend/app/analysis/reference.py, backend/tests/test_analysis_reference.py

**Tier:** test

### 5. Drawdown, the underwater curve and percentage-threshold crash episodes

Implements `drawdown()`, `current_drawdown()`, `deepest_drawdown()`, the per-asset-class default thresholds and `episodes()` in `episodes.py`, producing every column the description's episode table needs — peak, trough, recovery or "not yet recovered", depth, peak→trough, trough→recovery and total underwater time — with a single running-peak pass and a documented episode rule.

**Files:** backend/app/analysis/episodes.py, backend/tests/test_analysis_episodes.py

**Tier:** test

### 6. Volatility-scaled crash episodes

Adds `volatility_thresholds()` (one precomputed trailing 252-session annualised volatility series, so the pass stays O(n) rather than the 32-second per-episode variant the probe measured), the warm-up rule for the start of a series, `DEFAULT_VOLATILITY_K`, and `episodes_by_volatility()`, then proves that bonds and bitcoin are judged on the same yardstick and that the two definitions can be switched without touching the episode fields.

**Files:** backend/app/analysis/episodes.py, backend/tests/test_analysis_episodes.py

**Depends-on:** 5

**Tier:** test

### 7. Peaks and troughs: all-time high and age, rolling N-year highs and lows

Implements `peaks.py` — all-time high with its date and age in days and sessions, and rolling N-calendar-year highs and lows using the verified `searchsorted`-on-`DateOffset` window helper (because `rolling("<n>YE")` raises) — plus the peak/trough table rows that carry the dates a chart zoom will later need.

**Files:** backend/app/analysis/peaks.py, backend/tests/test_analysis_peaks.py

**Tier:** test

### 8. Return and volatility statistics: CAGR, annualised volatility, rolling 1/3/5/10-year returns

Implements the first half of the statistics block in `metrics.py`: `cagr()` over several start points, annualised volatility from log returns with a stated `ddof` and annualisation factor, and rolling 1/3/5/10-year returns on calendar windows, every result keyed by the closed `Key` literal so phase 7 can attach an explanation to each.

**Files:** backend/app/analysis/metrics.py, backend/tests/test_analysis_metrics.py

**Tier:** test

### 9. Underwater and trend statistics: time underwater, longest stretch, log-linear deviation, percentile

Implements the second half of the statistics block in `metrics.py`: share of time underwater, longest underwater stretch, deepest and current drawdown surfaced as statistics, the log-linear trend fit with its slope and distance-from-trend, and the current level as a percentile of its own history over the selected window, with the percentile rank convention pinned by a tie case.

**Files:** backend/app/analysis/metrics.py, backend/tests/test_analysis_metrics.py

**Depends-on:** 5, 8

**Tier:** test

### 10. USD conversion and the committed FX reference

Adds `to_usd()` to `adjust.py` in the stated *USD per one foreign unit* convention, `load_fx()` to `reference.py` reading committed per-pair CSVs, the three CSVs themselves (`eurusd`, `gbpusd`, `jpyusd`, with provenance headers, fetched from keyless FRED `DEX*`), and the `--fx` extension to `build_reference_data.py` that fetched them once — keeping FX out of both the registry and the manifest so no existing count assertion breaks.

**Files:** backend/app/analysis/adjust.py, backend/app/analysis/reference.py, backend/tests/test_analysis_adjust.py, backend/tests/test_analysis_reference.py, backend/scripts/build_reference_data.py, backend/app/data/reference/fx/eurusd.csv, backend/app/data/reference/fx/gbpusd.csv, backend/app/data/reference/fx/jpyusd.csv

**Depends-on:** 3, 4

**Tier:** test

### 11. Correlation, alignment and the combined crash timeline

Implements `correlation.py` — an inner-join alignment that reports its paired-observation count, a correlation matrix over the chosen window, and the combined crash timeline that places every market's episodes on shared axes — and proves the alignment arithmetic on series with deliberately different calendars.

**Files:** backend/app/analysis/correlation.py, backend/tests/test_analysis_correlation.py

**Tier:** test

### 12. The analysis surface, the acceptance run and the README section

Fills in the package's public surface in `__init__.py`, adds `analysis/cli.py` with an `analyze` subcommand that prints the statistics block and the episode table for a chosen series from the stored database, adds the `make analysis` target and the README section, and lands `test_analysis_end_to_end.py` — the acceptance test that runs the whole analysis over the committed bundle and asserts the anchor values of §8.2, plus a test that every `SeriesView` setting changes at least one output. It composes the outputs of milestones 2–11, whose numeric order already guarantees they are built first.

**Files:** backend/app/analysis/__init__.py, backend/app/analysis/cli.py, backend/tests/test_analysis_end_to_end.py, Makefile, README.md

**Depends-on:** 1

**Tier:** test

## 7. Pure-function boundary check

The phase's central claim is "pure functions, unit-tested against hand-built series". It should be
checkable, not asserted:

| Module | Allowed to import | Forbidden |
| --- | --- | --- |
| `settings.py`, `series.py` | `dataclasses`, `typing`, `numpy`, `pandas`, `app.ingest.store.Observation` | `sqlite3`, `app.sources`, file I/O |
| `adjust.py`, `episodes.py`, `peaks.py`, `metrics.py`, `correlation.py` | `numpy`, `pandas`, `settings`, `series` | any file, database, clock, or `app.sources` |
| `reference.py` | `app.sources.bundled`, `series`, `settings` | `datetime.now`, `sqlite3` |
| `cli.py` | `app.db`, `app.ingest.store`, `app.ingest.registry`, everything above | — |

A single test in `test_analysis_end_to_end.py` walks the five pure modules' source with `ast` and
fails on a `sqlite3`/`pathlib`/`datetime.now` reference. That is a cheap way to keep the claim true
after phase 3 is over, and it is the analysis-layer equivalent of phase 2's socket block.

## 8. Tests and verification

### 8.1 Hand-built series and the answers they pin

| File | Asserts |
| --- | --- |
| `test_analysis_series.py` | `basis="total_return"` reads `adj_close` and `basis="price"` reads `close`; a price-basis read of a dividend series does not fall back to the adjusted column; the window is inclusive at both ends; duplicates collapse to the last value; `measure: yield` raises `NotAnalysable` naming `tnx`; one point after windowing raises with the count |
| `test_analysis_adjust.py` | rebase `[100, 150, 50]` at the second point → `[66.67, 100, 33.33]`; moving average `[1,2,3,4,5]` window 3 → `[NaN, NaN, 2, 3, 4]`, leading `NaN` never backfilled; a price up 10 % with CPI up 10 % is **flat** in real terms; the deflation anchor date is respected; `to_usd` on a `1.10` USD-per-EUR rate multiplies by 1.10 and on a JPY-per-USD-quoted series inverts to 0.00625 before multiplying; converting a USD series is the identity |
| `test_analysis_reference.py` | the committed CPI file loads 957 points from 1947 with `basis="price"`; a price date between monthly points takes the earlier month's CPI; the missing 2025-10 month produces a warning and a carried-forward value, never `NaN`; a non-monthly or non-positive CPI file is refused; each FX file loads, covers GBP/EUR/JPY, and is in the USD-per-foreign-unit convention (EUR ≈ 1.1, JPY ≈ 0.006) |
| `test_analysis_episodes.py` | `[100,120,90,60,130]`: underwater `[0,0,-0.25,-0.50,0]`, deepest −0.50, one episode with peak 120, trough 60, recovery 130, depth −0.50, peak→trough 2 steps, trough→recovery 1 step, total underwater 3; `[100,120,60,80]` is unrecovered with `recovery_date is None` and `trough_to_recovery_days is None`; `[100,120,110,125]` yields **no** episode at 20 %; a fall **exactly** at the threshold does not start one (tested at 25 %, because `80/100 - 1` is `-0.1999…96` in binary and a 20 % boundary test would be a float trap); a per-asset-class lookup for every `asset_class` in the registry resolves; volatility: a constant-return series has zero volatility and never triggers, a hand-computed alternating series has the expected annualised value, warm-up observations produce no threshold and start no episode, and `K` scales the episode count monotonically |
| `test_analysis_peaks.py` | all-time high and age on a monotone series and on one below its high; rolling 2-year high/low on dates where the calendar window and a fixed `252`-row window **differ**, so a `252`-row implementation fails; a series shorter than the window returns `NaN`, not a partial maximum; the peak/trough table rows are ordered and carry their window bounds |
| `test_analysis_metrics.py` | `cagr` 100→200 over a 730-day span ≈ 41.4 % (tolerance, because 730/365.25 is not exactly 2); CAGR over a single point is `None`; a flat series has 0 % CAGR and 0 volatility; alternating ±1 % log returns give the expected `ddof=1` annualised volatility, and a zero-variance series gives exactly `0.0`; rolling 1/3/5/10-year returns are `NaN` until the window fills and then match a hand-computed value; the log-linear fit on an exact exponential recovers its slope and ~1.0 R²; trend deviation is 0 at the fit line; percentile of the highest observation is 1.0 and of the lowest 0.0, with the tie case pinned; share underwater and longest stretch match a hand-built series; **every `Key` appears exactly once** in the stats mapping |
| `test_analysis_correlation.py` | identical aligned series give `r = 1.0`, reversed give `-1.0`, and `[0,1,0,1]` vs `[0,0,1,1]` gives exactly `0.0`; the alignment reports the paired count and drops dates present on only one side; a window narrower than the overlap is respected; a correlation over fewer than a stated minimum overlap is `None` rather than a confident number; the timeline carries one entry per `(series, episode)` |
| `test_analysis_end_to_end.py` | the whole pipeline over the committed bundle: `sp500` nominal episodes at 20 % include peak 1929-09-16, trough 1932-06-01, recovery 1954-09-22 with depth within ±2 pp of −86.2 %, and 2007-10-09 → 2009-03-09 ≈ −56.8 %; `bonds_aggregate` at its class default has one unrecovered episode; `trend`/`percentile`/`cagr` all return finite values for all 20 markets; every `SeriesView` field changes at least one output; `tnx` raises through every price entry point; the `ast` purity walk of §7 |

Two of these deserve emphasis because they are the ones most likely to be written to pass rather
than to be right:

- **The boundary test is at 25 %, not 20 %.** `80/100 - 1` evaluates to `-0.19999999999999996` in
  float64, so a "fall exactly at 20 %" test asserts the *opposite* of the intended rule. 25 %
  divides exactly in binary and the test says what it means.
- **The rolling-window test uses dates where calendar and 252-row windows disagree**, otherwise a
  `rolling(252)` implementation would pass a test named "rolling 1 year" while being wrong about a
  decade of history.

### 8.2 Phase acceptance — the definition of done for Phase 3

Run in this order:

1. `rm -rf backend/.venv && make setup` → exit 0, proving `uv.lock` matches the new manifest.
2. `make typecheck` → exit 0 over 39 existing files plus every new analysis module, under
   `mypy --strict` with `pandas-stubs`.
3. `make lint` → exit 0 (`D` and `ANN` mean every new public function is annotated and documented).
4. `make test` → exit 0, count well above the **450 passed, 2 skipped** baseline, and the two
   skipped tests are the same two.
5. `make ingest` (or `make offline-ingest` if the network is throttled) → the store holds the
   series, so `make analysis` has something to read.
6. `make analysis --only sp500` → prints the statistics block and the episode table; the deepest
   episode reads peak 1929-09-16, trough 1932-06-01, recovery 1954-09-22, depth ≈ −86.2 %.
   `make analysis --only sp500 --real` → the same episode table over the deflated series, with a
   warning that the real series starts 1947-01-01.
7. `make analysis --only tnx` → exits non-zero with the `NotAnalysable` message, never a drawdown.
8. `make test` again with the network unavailable → passes. Every analysis test is offline by
   construction, and this is the strongest single statement the phase can make.

Step 6 is the phase's transcript: it is the first time in this project that a number in the
document's Analysis layer can be read off the terminal and checked against history.

### 8.3 Gate integrity check

Per the house habit, prove each tier can fail. Inject and revert: a `def episodes(values):` with no
annotations (must fail `typecheck`); an unused import in `metrics.py` (must fail `lint`); a
`rolling("1YE")` in `peaks.py` (must fail `test` with the `ValueError` from §2.2); a `90/100`
expectation where the truth is `0.90` (must fail `test` on the float comparison). A tier that
passes on a broken tree is worse than no tier.

## 9. Risks and edge cases

| # | Risk | Mitigation |
| --- | --- | --- |
| R1 | **`pandas-stubs` is missing and `make typecheck` fails the whole phase** — the probe reproduced `import-untyped` exactly | M1 adds it as a dev dependency in the same change as `pandas`, and M1's tier *is* `typecheck`, so the failure surfaces at the first milestone rather than the fifth |
| R2 | **`uv.lock` drifts from `pyproject.toml`** and `--locked` fails every tier at once (phase 2's R8) | M1 regenerates and commits the lock; the fix (`uv lock --directory backend`) is already in the README's troubleshooting section |
| R3 | **`rolling("<n>YE")` raises** (§2.2) and the natural implementation is wrong or crashes | One shared `window_start_positions()` helper, used by `peaks.py` and `metrics.py`, pinned by a test that distinguishes calendar from 252-row windows |
| R4 | **Adding FX (or any series) to the registry or the manifest breaks existing count assertions** — `test_registry.py` pins 21/20/one-yield, `test_offline_mode.py` pins the manifest key set — and would force a networked bundle rebuild | D11: FX lives in `app/data/reference/fx/`, read by `reference.py`, named in neither `registry.yaml` nor `manifest.json`. If the build turn decides it must go in the registry, it must also update those tests and rebuild the bundle, and that is a flagged deviation, not a quiet edit |
| R5 | **The CPI file is missing 2025-10** (§2.5), so month arithmetic can raise or silently interpolate | Carry the previous month forward, emit a warning per missing month, and test that the missing month yields the carried value and never `NaN` |
| R6 | **FX quoting conventions disagree** — Yahoo's `EURUSD=X` is USD-per-EUR while `JPY=X` is JPY-per-USD (§2.6) | One stated internal convention (*USD per one foreign unit*), normalised at load, with the JPY inversion asserted against the known ≈0.00625 |
| R7 | **`tnx` is a yield ×10 and would produce a nonsense drawdown** | `build_series` refuses `measure: yield` (D4), and the acceptance step runs it and expects a non-zero exit |
| R8 | **The episode definition has three defensible readings** (when the peak is fixed, whether recovery must exceed the prior peak or merely touch it, whether the underwater clock includes the recovery day) | The rule is written in the module docstring and every clause has a test; Q3 asks whether "touch" or "exceed" is wanted |
| R9 | **Volatility-scaled episodes are wildly sensitive to `K` and to warm-up** — the probe gives `sp500` 22/15/9 and `bitcoin` 3/1/**0** episodes at K = 1/1.5/2 | Warm-up observations produce no threshold and start no episode; `K` is a documented default with an override; a test asserts the episode count is monotone non-increasing in `K`, so a regression in the comparison direction is caught |
| R10 | **Volatility-scaled episodes are O(n·window) if the threshold is recomputed per peak** — measured at 31.9 s versus 0.7 s | Precompute the rolling volatility as one series (M6), and assert a wall-clock ceiling in the end-to-end test so a quadratic regression fails the suite rather than the user |
| R11 | **Correlation silently loses rows** on mismatched calendars — ~2.5 % in the 2010–2020 DAX/S&P window (§2.7) | `align()` returns the paired count, the result carries it, and a correlation below a stated minimum overlap is `None` rather than a confident number |
| R12 | **Stored values are `float`**, not `Decimal` (the store converts on write), so equality assertions on compounding across 24 000 rows will be wrong | Every numeric test uses hand-built series small enough to be exact or an explicit `rel=1e-9`/`±2 pp` tolerance; the acceptance anchors use ±2 pp |
| R13 | **"Exactly at the threshold" is a float trap** — `80/100 - 1` is `-0.1999…96` | Boundary tests use binary-exact fractions (25 %), and the episode rule is documented as strict "exceeds", matching `validate.py`'s wording for the extreme-move rule |
| R14 | **A deflated series is 20 years shorter than the nominal one** (CPI starts 1947, S&P starts 1927), and a user comparing the two sees a different episode table with no explanation | `AnalysisResult.warnings` carries the truncation, the M12 acceptance step prints it, and phase 7 renders it |
| R15 | **The FX reference files need the network once** (FRED `DEX*`), and a throttled build turn could fail M10 | The pure `to_usd()` and its tests are independent of the files, so the conversion *behaviour* lands regardless; the files are fetched once by the existing generator, and a missing file is a flagged, explicit failure rather than a fallback to a fabricated rate. Q1 asks whether to defer the data entirely |
| R16 | **mypy `--strict` plus ruff `D`/`ANN`/`S` makes a numeric module noisy** — numpy returns `Any`-ish types that need explicit `float(...)` casts | Keep one narrow typed boundary per function (accept `pd.Series`, return `float`/`pd.Series`), cast at the boundary, and narrow with a targeted `# noqa` plus a comment rather than weakening the rule set |

## 10. Open questions

1. **FX reference data in this phase, or defer it?** M10 fetches three committed CSVs from keyless
   FRED once. The alternative is to ship `to_usd()` with an injected FX series and let phase 5 wire
   the data. The recommendation is to fetch it: "USD conversion" is a phase-3 behaviour and a pure
   function with no data is not a demonstrable one. But it is the only milestone that needs the
   network, so it is the one to cut if the build turn is offline.
2. **Real-price alignment: carry the last CPI month forward, or interpolate?** Carrying forward is
   what CPI actually means (the deflator is a monthly index) and it makes the 2025-10 hole harmless;
   interpolation produces a smoother curve that implies knowledge the data does not have. Recommend
   carrying forward.
3. **Episode recovery: first observation at the prior peak, or strictly above it?** "At" is simpler
   and matches how a flat market is usually described; "above" avoids calling a one-day touch a
   recovery. Recommend "at or above", stated in the docstring.
4. **Default `K` for the volatility-scaled definition.** The probe says this is a real choice, not a
   formality (`bitcoin` gives 3, 1, or 0 episodes at K = 1.0, 1.5, 2.0; `sp500` gives 22, 15, 9).
   Recommend 1.5, which produces a comparable number of episodes across bonds, equities and crypto
   rather than being tuned to any one of them.
5. **Which start points for "CAGR since several start points"?** The description does not enumerate
   them. Recommend max history, 20, 15, 10, 5 and 3 years (skipped when the history is shorter, with
   the skip reported rather than a `NaN`), matching the rolling-window set so the two read together.
6. **Correlation on a daily inner join, or resampled to month-end when calendars differ?** Daily
   keeps every observation but reports ~2.5 % loss as noise; month-end is stable across DAX/S&P/
   Nikkei but throws away most of the data. Recommend daily inner join with the overlap count
   reported, and a month-end option only if a later phase shows the daily table is unreadable.
7. **Do statistics refuse a series flagged `stale`, `short_history` or `adjustment_changed`?**
   Recommend no — flags are labels, and the description's rule is "flagged, never silently dropped".
   The envelope carries them as warnings instead. Confirming this keeps M2 from growing a policy it
   was not given.
8. **Should "longest underwater stretch" be counted in calendar days or trading sessions?** The
   episode table's columns are days in the description's own wording; sessions are more comparable
   across asset classes. Recommend reporting both in the `Episode` record and using days in the
   statistics block, so nothing has to be recomputed later.
