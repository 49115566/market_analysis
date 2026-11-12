# Phase 4 Implementation Plan — Pace rules and backtests

## 1. Where the repository actually is

Verified on this tree at `d41537a` (`Build milestone 12 of phase 3`), working tree clean.

| Path | State | Relevance to phase 4 |
| --- | --- | --- |
| `.agent/checks.json` | declares exactly `typecheck`, `lint`, `test` → `make <target>` | the only tiers this phase may use |
| `backend/app/analysis/settings.py` | `SeriesMeta`, `SeriesView` (11 fields), `AnalysisResult[PayloadT]`, closed `Key` literal with **18** members | the envelope and the settings the pace read must travel with |
| `backend/app/analysis/episodes.py` | `drawdown`, `current_drawdown`, `deepest_drawdown`, `episodes`, `volatility_thresholds`, `episodes_by_volatility`, `default_threshold`, `Episode`, `DEFAULT_CRASH_THRESHOLDS`, `DEFAULT_VOLATILITY_K`, `VOLATILITY_WINDOW=252`, `SESSIONS_PER_YEAR=252` | the "is a crash under way" input, and the drawdown curve the plan's own drawdown reuses |
| `backend/app/analysis/metrics.py` | `cagr`, `annualised_volatility(values, *, window=VOLATILITY_WINDOW)`, `rolling_return`, `return_statistics`, `linear_trend`, `trend_deviation`, `percentile_rank`, `share_underwater`, `longest_underwater`, `underwater_and_trend_statistics`, `TrendFit`, `DAYS_PER_YEAR=365.25`, `SESSIONS_PER_YEAR`, `VOLATILITY_WINDOW`, `STDEV_DDOF=1` | three of the seven pace inputs are these functions, unchanged and un-restated |
| `backend/app/analysis/peaks.py` | `all_time_high`, `window_start_positions`, `full_window_mask`, `rolling_high`, `rolling_low`, `peak_trough_table`, `AllTimeHigh` | the recovery-fraction input |
| `backend/app/analysis/correlation.py` | `episodes_for(series, *, view)` — the one place `crash`/`crash_threshold`/`volatility_k` are resolved | the sell rule's crash input, through this and no second copy |
| `backend/app/analysis/series.py` | `PriceSeries`, `build_series`, `build_warnings`, `NotAnalysable`, `WARNING_FLAG_TEMPLATE`, `WARNING_CPI_TRUNCATION_TEMPLATE` | the data carrier and the warning vocabulary the in-sample label must join |
| `backend/app/analysis/cli.py` | `run_analyze`, `render_report`, `AnalysisPayload`, `build_parser`, `main`, `_analyze_command`, `_has_schema`, `_view_from_args`; **one** subcommand, `analyze` | the transcript, and the read-only contract a write path must not break |
| `backend/app/db.py` | `SCHEMA_VERSION = 1`; `SCHEMA_V1` with 5 tables; `_migrate(conn, from_version)` keyed on `if from_version < 1` | **marker: this file changes**, and the version goes to 2 |
| `backend/app/ingest/store.py` | the typed read/write layer (`read_observations`, `read_flags`, `read_health`, `upsert_*`); 397 lines, no rule tables | where the new persistence lives, per its own docstring |
| `backend/tests/conftest.py` | autouse socket block; `db_path`, `conn`, `price_series` fixtures | reused by both new persistence and engine tests |
| `backend/tests/test_db.py` | asserts `_user_version == SCHEMA_VERSION`, `_tables(conn) >= EXPECTED_TABLES`, idempotence, and that a failed init rolls back **both** tables and the version | the constraints a v2 migration must satisfy, and the file to extend |
| `backend/tests/test_analysis_metrics.py` | asserts `len(set(get_args(Key))) == 18` and that the two mappings partition `Key` exactly | **pace and backtest outputs must not enter `Key`** (D1) |
| `backend/tests/test_analysis_end_to_end.py` | the acceptance run: bundle ingested once, `cli.AnalysisPayload` used as a *type* only; `PURE_MODULES` purity walk over 7 modules | the file M8 extends, and the walk the new pure modules must pass |
| `backend/app/data/registry.yaml` | 21 series: 20 markets + `tnx` (`measure: yield`); classes equity, bond, commodity, real_asset, currency, crypto, rate | the 21 ids a per-market threshold override can name |
| `Makefile` | `typecheck lint test setup build run ingest ingest-full health offline-ingest analysis`; `ANALYSIS_FLAGS` | M8 adds a target and its flag variable |
| `backend/pyproject.toml` | runtime `numpy==2.3.4`, `pandas==2.3.3`; dev `pandas-stubs`, `mypy`, `ruff` (`E,F,W,I,N,UP,B,SIM,C4,PT,RUF,ANN,D,S`); mypy `strict` | **needs no change**: phase 4 introduces no dependency (D2) |
| `frontend/` | untouched since phase 1 | no frontend change in phase 4 |

Measured on this tree, not assumed:

- `make typecheck` → exit 0, `Success: no issues found in 57 source files`.
- `make test` → **777 passed, 2 skipped** in 57 s.
- `uv sync --directory backend --locked` → resolves and installs from the committed lock; this phase needs no new package, so `--locked` cannot fail for a lockfile reason.

The two functions this phase most needs are the two that do **not** exist: there is no pace module, no backtest module, no rule-threshold table and no `rule_threshold` reader. Everything below is new or an extension of the files in the table.

## 2. What the probes actually showed

Each claim was executed against this checkout, the committed bundle, or a throwaway in-memory database. Several of them change the design; the ones that do are marked **decisive**.

### 2.1 Six of the seven pace inputs are already exact one-line calls

The description names seven inputs across the two engines. Six map onto functions that exist and are already tested:

| Input (description's words) | Existing function | Returns |
| --- | --- | --- |
| "how far below its recent peak" | `episodes.current_drawdown` | fraction `≤ 0` |
| "volatility versus its own normal" | `metrics.annualised_volatility(values, window=21)` / `(…, window=252)` | two floats, ratio |
| "how far through a recovery it is" | `peaks.all_time_high(values).value` | fraction `≤ 1` |
| "how stretched against its long-run trend" | `metrics.trend_deviation` | signed fraction |
| "whether a crash condition is currently met" | `correlation.episodes_for(series, view=…)`, last episode's `recovered` | bool |
| "whether it is still falling or has flattened/turned up" | **nothing** — needs a new trailing slope | new |

Verified numerically on a 600-observation deterministic walk:

```
expanding OLS trend deviation (last) : -0.0673387173578468
metrics.trend_deviation(values)      : -0.06733871735784969   → agree to < 1e-12
vol ratio via metrics (21 / 252)     : 0.8643512282559975
vol ratio via vectorised rolling     : 0.8643512282559975      → identical
drawdown via cummax                  : -0.5352780601421692
episodes.current_drawdown(values)    : -0.5352780601421692    → identical
```

**Consequence:** one new primitive only — a causal trailing slope. Everything else is a call, so the engines' risk is in the *arithmetic and thresholds*, not in six re-derivations of statistics that phase 3 already pinned.

### 2.2 The weights can be made binary-exact, and that removes every boundary float trap

`episodes.py` clause 1 and metrics clause 6 both record the same lesson: `80/100 - 1` is `-0.19999999999999996`, so a boundary test at 20 % asserts the opposite of the intended rule. The pace bands are boundaries by construction, so they must not inherit that trap.

```
0.25 * 4 == 1.0                      → True
0.5 + 0.25 + 0.25                    → 1.0 exactly
200 * 0.25, 200 * 1.5                → 50.0, 300.0 exactly
1/8, 3/8, 5/8, 7/8                   → 0.125, 0.375, 0.625, 0.875, all exact in binary
```

**Decisive.** Weights are **integers summing to 8** (buy pace `2,2,2,2`; sell urgency `2,2,4`) and the score is `(Σ wᵢ·firedᵢ)/8`. Every reachable score is a dyadic rational `k/8`, so no score a rule can produce is ever a float approximation. The band cuts are `1/8, 3/8, 5/8, 7/8` for buy pace and `2/8, 4/8, 6/8` for sell urgency — all exact — so the boundary test can assert a *cut* (a value) rather than straddle it. The DB stores weights and cuts as `REAL`, but resolution reads them into this exact grid by default.

### 2.3 A per-date recompute is affordable; a vectorised version exists if it is not

The backtest must read the pace at every rebalance date **using only data up to that date**, which is the one place a look-ahead bug can enter the whole phase. Two implementations were timed over a 24 833-row series (the S&P's own length):

| Approach | Cost |
| --- | --- |
| Vectorised whole-series inputs (cumulative-sum OLS, `rolling(...).std()`) | 0.002 s |
| Naive per-prefix recompute, 1 169 monthly prefixes | **0.32 s** |

**Decisive for the design, not for the milestone.** 0.32 s per series is fine, so the backtest may call the ordinary scalar functions on a *prefix slice* — which makes causality structural and impossible to get wrong — rather than maintain parallel vectorised input series that must be kept equal to the scalars by a test. The vectorised path is recorded here as the fallback if a wall-clock assertion ever fails; it is not built now.

### 2.4 A cumulative-sum expanding OLS is exactly the existing trend fit, so "no look-ahead" is testable two ways

The probe above computed the trend deviation at every date from cumulative sums of `x, y, x², xy` and it agreed with `metrics.trend_deviation` to < 1e-12 on the full series. That gives M5 a second, independent check: the expanding series' last value must equal the scalar function on the full series, *and* the value at row `i` must equal the scalar function on `values[:i+1]`. The second is the causality assertion; the first is the correctness assertion.

### 2.5 A partial unique index gives "global and per-market" in one STRICT table, with FK cascade intact

Tried against an in-memory STRICT database with `foreign_keys = ON`:

```sql
CREATE TABLE rule_threshold (
    series_id  TEXT REFERENCES series (id) ON DELETE CASCADE,   -- NULL = the global default
    name       TEXT NOT NULL,
    value      REAL NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX rule_threshold_global ON rule_threshold (name) WHERE series_id IS NULL;
CREATE UNIQUE INDEX rule_threshold_series ON rule_threshold (series_id, name) WHERE series_id IS NOT NULL;
```

| Behaviour probed | Result |
| --- | --- |
| one global row + one per-series row for the same name | **accepted** (they coexist, which is the whole point) |
| a second **global** row for the same name | refused: `UNIQUE constraint failed: rule_threshold.name` |
| a second **per-series** row for the same `(series, name)` | refused: `UNIQUE constraint failed: rule_threshold.series_id, rule_threshold.name` |
| an override naming an unknown series | refused: `FOREIGN KEY constraint failed` |
| `DELETE FROM series` with a global and a per-series row present | per-series row cascaded away; **global row survived** (`rows: 1`) |
| `'not-a-number'` into `value` | refused: `cannot store TEXT value in REAL column` |

**Decisive.** One table, no nullable-key switch in SQL, and the two scopes cannot be confused. The `WHERE series_id IS NULL` index is the piece that makes "global" a real constraint rather than a convention, because a plain `UNIQUE (name)` would have admitted one global row *per NULL* in some engines and a plain `UNIQUE (series_id, name)` admits many NULLs.

### 2.6 The money-weighted return is a bisection whose answer equals `cagr` on a single flow

```
flows [(2020-01-01, -100), (2020-12-31, +110)] → 0.10007181138351051
(1.1) ** (365.25/365) - 1                      → 0.10007181138351062    (agree to ~1e-16)
flows [(2020-01-01, -100), (2022-12-31, +100)] → -5.551115123125783e-17  (a flat outcome)
```

**Decisive, twice.** The solver needs no library, no clock and no tolerance loop — a **fixed** iteration count on `Σ cfᵢ/(1+r)^(tᵢ/365.25)` is deterministic and reproducible. And the algebra gives the phase its cleanest hand-checked test: *a plan with exactly one contribution and a terminal value has `money_weighted_return == cagr` on that pair*. That test ties the new solver to a phase-3 function with its own hand-checked test, so neither can drift silently.

### 2.7 Warm-up is a real state, not a degenerate input

```
volatility_thresholds(4-point series, k=1.0) → [nan, nan, nan, nan]
metrics.annualised_volatility(series < 253 obs) → None
peaks.linear_trend(1 point) → None
drawdown on [0.0, 100, 50] → [nan, 0.0, -0.5]        # a non-positive price poisons the curve
```

The committed bundle's crypto series are short (bitcoin starts 2014), so a 252-session volatility is unmeasurable for a real, curated market's early years — not a hypothetical. **Decisive:** every pace input carries `known: bool`, an unknown input fires nothing and says so in the payload, and **a read in which no input is known is `None`, not a band.** `episodes_by_volatility` already states the rule this mirrors ("not measurable", not "no crash"), so the vocabulary is the repo's, not a new one.

## 3. Decisions to reject or bless before the build

| # | Decision | Why |
| --- | --- | --- |
| D1 | **Pace and backtest outputs do not join the `Key` literal.** They get their own closed vocabularies: `RuleThresholdName`, `RuleInputName`, `PaceBand`, `UrgencyBand`. | `Key` is the *statistics block*'s vocabulary and `test_analysis_metrics.py` pins it at exactly 18 members partitioned between two functions. A pace band is not a statistic; adding it to `Key` would break that test and, worse, promise phase 7 a plain-language explanation for a member no statistics function produces. |
| D2 | **No dependency change.** No `pyproject.toml` edit, no lockfile regeneration. | The math is numpy/pandas, already present; a solver is 20 lines of arithmetic; the schema is stdlib `sqlite3`. `--locked` therefore cannot fail for a lockfile reason, and the phase does not risk the whole tier set on a resolution. |
| D3 | **The engines are pure and live in `app/analysis/pace.py`; the backtests are pure and live in `app/analysis/backtest.py`.** Neither imports `sqlite3`, opens a file or reads a clock — the same deny-list the existing purity walk applies. | The description's own phase-3 precedent ("pure functions, unit-tested against hand-built series") and the phase-4 end condition ("boundary cases tested", "hand-checked results") both want arithmetic that can be driven without a database. It also keeps them on the right side of the walk in `test_analysis_end_to_end.py`. |
| D4 | **Persistence is `store.py`'s, validation is `pace.py`'s, wiring is the CLI's.** `store` reads and writes floats and knows nothing about what a threshold means; `rules.py` validates a candidate value; the CLI calls validate-then-persist. | Exactly the split phase 3 used for the yield guard (`build_series` refuses, `store` persists, `cli` wires). Making `store.py` import the analysis vocabulary would invert the dependency `app.ingest → app.analysis`, which no module does today. |
| D5 | **A score is a normalised weighted sum of "raises" flags, and every input's weight is a positive integer over a total of 8.** | The description asks for "whether it fired, and its weight" — one arithmetic, one explanation, no per-input special cases. Integers over a power of two make every reachable score exact (§2.2), which is what makes "boundary cases for each pace level" testable rather than float-lottery. "Still falling" needs no negative weight: it is simply the *absence* of the "flattened or turned up" flag, which is what makes a deep-and-falling read slow and a deep-and-stabilised read fast. |
| D6 | **Band cuts are closed at the bottom.** Band `b` is selected when `score >= cut_b`, and the lowest band has an implicit cut of `−∞`. | A cut is a threshold, and "at least the threshold" is the same comparison `episodes()` uses for a crash and `metrics` uses for a percentile. Open/closed is the one thing a boundary test cannot infer, so it is stated once and probed at an exactly representable cut. |
| D7 | **The band cuts are tunable thresholds too, so the vocabulary has 14 names: 7 inputs + 4 pace cuts + 3 urgency cuts.** | The owner decision says "every threshold tunable" and the description says the pace rules ship with "every threshold tunable". A band boundary *is* the threshold that decides a level. The cost is one closed Literal and a monotonicity rule; the benefit is that no threshold in the pace read is concealed as a constant. |
| D8 | **Resolved cuts must be strictly increasing, or the read is refused.** | Editing `pace_cut_3` above `pace_cut_4` would otherwise make a band unreachable and silently reorder the scale. A refused read is recoverable; a reordered scale reported as an answer is the failure this project exists to avoid. |
| D9 | **Reading thresholds from a database that has no `rule_threshold` table returns "everything at its default" rather than raising.** | `analyze` is documented read-only and never calls `init_db`, so on a v1 database it must still print a pace read. The check is an explicit `sqlite_master` lookup — the same shape as `_has_schema` — not a `try/except OperationalError` that would swallow a real corruption. |
| D10 | **The contributions backtest is budget-matched: the un-deployed part of each month's amount stays in cash at a stated 0 % return.** | Otherwise the rule plan contributes less money and "final value" compares two different portfolios — the comparison would be dominated by total contributed, and the money-weighted return would be the only honest column. Budget-matching makes total contributed equal *by construction*, makes cash a real position, and makes "time in market vs cash" meaningful in both modes instead of trivially 100 %. |
| D11 | **The lump-sum sell rule is one-way: it moves value to cash and never re-enters.** | The description says "with the sell rule able to move money to cash" and says nothing about the buy rule moving it back. Inventing re-entry would be a rule the owner never approved; the limitation is printed with the results instead (Q2). |
| D12 | **No tax modelling. A non-zero `tax_rate` is refused, and "no tax" is a printed assumption.** | The project's non-goals forbid tax-lot accounting, so a positive tax rate could only be modelled as a number that is not the owner's tax. Refusing it keeps the assumption honest; printing it keeps it visible. |
| D13 | **The in-sample label is a module constant, a payload field `in_sample: bool` and a line the renderer always prints.** | The description says the backtests "must be labelled in-sample" and appears in two places ("Framing" and the Analysis layer). A label that can be omitted by a caller is not a label, so a report test asserts the rendered text and the payload field is not optional. |
| D14 | **A pace read as of a date is computed from the prefix, never from the full series plus a mask.** | The only reliable defence against look-ahead in a backtest is that the future is not in the data structure. `read_pace(values, as_of=t)` slices, and a test asserts that appending later observations cannot change any past read. |
| D15 | **The per-asset-class crash defaults stay where phase 3 put them** (`DEFAULT_CRASH_THRESHOLDS` + `SeriesView.crash_threshold`); phase 4 persists *rule* thresholds only. | Phase 3's plan placed the crash-defaults *editor* at "4/5" and the description places it on the Settings screen, which is phase 5/8. Persisting rule thresholds is what the phase-4 sentence asks for ("threshold persistence and reset-to-default" directly after the engines). Q1 asks the person to confirm. |

## 4. Scope

### In this phase

- `backend/app/analysis/rules.py`: the closed `RuleThresholdName` vocabulary, defaults, per-name validation, and `resolve_thresholds(sources) -> ResolvedThresholds` with global→market precedence and the monotonicity rule.
- `backend/app/analysis/pace.py`: the buy pace engine (4 named inputs, score, 5 bands) and the sell urgency engine (3 named inputs, score, 4 bands), the `RuleInput`/`PaceRead`/`UrgencyRead` payloads that carry the "why" breakdown, the one new primitive (`recent_slope`), and `read_pace`/`read_urgency` with the causal `as_of` slice.
- `backend/app/analysis/backtest.py`: `BacktestAssumptions`, the shared cash/units ledger, the contributions mode, the lump-sum mode, `money_weighted_return`, and `BacktestResult` with its paired curves and summary.
- `backend/app/db.py`: `SCHEMA_VERSION = 2`, a `SCHEMA_V2` block and the `from_version < 2` migration step.
- `backend/app/ingest/store.py`: `RuleThreshold` value type, `read_rule_thresholds`, `upsert_rule_threshold`, `delete_rule_threshold`, `reset_rule_thresholds`.
- `backend/app/analysis/cli.py`: a `pace:` block and a `backtest:` block in the report, the `--backtest`/`--monthly-amount`/`--lump-sum`/`--lump-sum-date`/`--backtest-start` flags, and a new `thresholds` subcommand with `--show`/`--set`/`--reset`.
- `backend/app/analysis/__init__.py`: the new public surface.
- Tests: `test_analysis_rules.py`, `test_analysis_pace.py`, `test_analysis_backtest.py`, extensions to `test_db.py` and `test_store.py`, and the acceptance work in `test_analysis_end_to_end.py`.
- `Makefile` (`rules` target + `RULE_FLAGS`) and a README section.

### Explicitly out of this phase

| Deferred | Phase |
| --- | --- |
| Any `/api/*` route for pace, backtest or thresholds; the result cache | 5 |
| The Settings screen's threshold editor and its "reset" button (this phase supplies the persistence and the reset *function*) | 5, 8 |
| Any chart, badge or "?" popover for a pace band or a backtest curve | 6, 7 |
| The Backtest tab's UI, assumptions display and in-sample banner | 7 |
| Per-asset-class crash-default persistence (Q1) | 5/8 |
| `DATA.md`, Playwright, the offline UI pass | 9 |

## 5. Target layout after Phase 4

New files plus five edits.

```text
backend/
  app/analysis/
    rules.py        # RuleThresholdName, defaults, validate_*, ResolvedThresholds,
                    #   resolve_thresholds                                (M1)
    pace.py         # recent_slope, buy_pace, sell_urgency, read_pace,
                    #   read_urgency, RuleInput, PaceRead, UrgencyRead    (M3, M4, M5)
    backtest.py     # BacktestAssumptions, run_contributions, run_lump_sum,
                    #   money_weighted_return, BacktestResult, Ledger      (M6, M7)
    __init__.py     # + the new surface                                    (M8)
    cli.py          # + the pace and backtest blocks, + a `thresholds`
                    #   subcommand                                        (M8)
  app/db.py         # + SCHEMA_VERSION = 2, SCHEMA_V2, the v2 migrate step (M2)
  app/ingest/store.py  # + RuleThreshold and the four threshold functions  (M2)
  tests/
    test_analysis_rules.py                       (M1)
    test_analysis_pace.py                        (M3, M4, M5)
    test_analysis_backtest.py                    (M6, M7)
    test_db.py        # + the v1→v2 migration tests                (M2)
    test_store.py     # + the threshold round-trip and reset        (M2)
    test_analysis_end_to_end.py  # + the acceptance work            (M8)
Makefile              # + the `rules` target and RULE_FLAGS          (M8)
README.md             # + a Pace and backtests section               (M8)
```

Nothing is deleted. `adjust.py`, `episodes.py`, `metrics.py`, `peaks.py`, `correlation.py`, `series.py`, `settings.py`, `reference.py`, `registry.yaml`, the bundle and all of `frontend/` should be untouched; if the build turn finds it needs one of them — the most likely being a one-line export in `settings.py` — that is a discovery to record, not a failure.

## 6. The interfaces this phase must get right

Named so the milestones have something to build against and a reviewer has something to reject. This is the shape to build, not applied code.

### 6.1 The threshold vocabulary (`app/analysis/rules.py`)

```python
ThresholdScope = Literal["market", "global"]
ThresholdSource = Literal["default", "global", "market"]

RuleThresholdName = Literal[
    # the four buy-pace inputs
    "pace_drawdown", "pace_slope", "pace_volatility_ratio", "pace_recovery",
    # the three sell-urgency inputs
    "urgency_trend_stretch", "urgency_slope", "urgency_crash",
    # the band cuts: 4 for five pace levels, 3 for four urgency levels
    "pace_cut_1", "pace_cut_2", "pace_cut_3", "pace_cut_4",
    "urgency_cut_1", "urgency_cut_2", "urgency_cut_3",
    # the weights, so a re-weighting is a threshold edit rather than a code change
    "pace_weight_drawdown", "pace_weight_slope",
    "pace_weight_volatility_ratio", "pace_weight_recovery",
    "urgency_weight_stretch", "urgency_weight_slope", "urgency_weight_crash",
]

@dataclass(frozen=True)
class ThresholdSpec:
    name: RuleThresholdName
    default: float
    kind: Literal["fraction", "signed", "weight"]

@dataclass(frozen=True)
class ResolvedThresholds:
    values: Mapping[RuleThresholdName, float]
    sources: Mapping[RuleThresholdName, ThresholdSource]

def validate_threshold(name: RuleThresholdName, value: float) -> float: ...
def resolve_thresholds(
    global_overrides: Mapping[str, float] = {},
    market_overrides: Mapping[str, float] = {},
    *,
    series_id: str | None = None,
) -> ResolvedThresholds: ...
```

Defaults (each a decision, each pinned by a test):

| Name | Default | Kind | Rationale |
| --- | --- | --- | --- |
| `pace_drawdown` | `0.10` | fraction | a fall of ≥10 % from the running peak is a real opportunity, not noise (the bond class' own crash default) |
| `pace_slope` | `0.0` | signed | "flattened or turned up" is exactly a non-negative recent slope |
| `pace_volatility_ratio` | `1.0` | fraction | at or below the series' own normal volatility |
| `pace_recovery` | `0.90` | fraction | within 10 % of the all-time high is late in a recovery |
| `pace_cut_1..4` | `0.125, 0.375, 0.625, 0.875` | fraction | midpoints between the five reachable scores `0, .25, .5, .75, 1.0`, so a small re-weighting does not flip a band (§2.2) |
| `pace_weight_*` | `2, 2, 2, 2` | weight | total 8; equal weight for four comparable signals |
| `urgency_trend_stretch` | `0.25` | fraction | 25 % above the log-linear trend is "stretched" |
| `urgency_slope` | `0.0` | signed | fires when the recent slope is **at or below** zero, i.e. no longer rising |
| `urgency_crash` | `0.0` | fraction | fires when the view's crash definition reports an unrecovered episode; `0.0` means "use the view", a positive number overrides the flat threshold |
| `urgency_cut_1..3` | `0.25, 0.5, 0.75` | fraction | the reachable scores are `0, .25, .5, .75, 1.0`; these cuts give hold / trim slowly / trim faster / sell all with the top band covering `.75` and `1.0` |
| `urgency_weight_*` | `2, 2, 4` | weight | total 8; a crash weighs as much as the other two together, which is what "everything when a crash is underway" means in one arithmetic |

Rules the module owns: every member of `RuleThresholdName` has exactly one `ThresholdSpec` (a completeness test, the same discipline `Key` gets); a weight is a finite positive number; a fraction is in `(0, 1)` except `urgency_crash`, which may be `0.0`; the three resolved pace cuts and the three resolved urgency cuts must each be strictly increasing (D8); and validation happens **before** persistence, so an invalid value can never reach the table.

### 6.2 The pace engines (`app/analysis/pace.py`)

```python
PaceBand = Literal["very_slow", "slow", "steady", "fast", "very_fast"]
UrgencyBand = Literal["hold", "trim_slowly", "trim_faster", "sell_all"]
RuleInputName = Literal[
    "drawdown", "slope", "volatility_ratio", "recovery",
    "trend_stretch", "crash",
]
Direction = Literal["raises"]

@dataclass(frozen=True)
class RuleInput:
    name: RuleInputName
    value: float | None            # None == not measurable at this date
    threshold: float
    comparison: Literal["at_least", "at_most"]
    fired: bool
    weight: int
    known: bool

@dataclass(frozen=True)
class PaceRead:
    band: PaceBand | None          # None == not measurable
    score: float | None
    inputs: tuple[RuleInput, ...]  # insertion order: the description's own order
    band_cut: float | None         # the cut that selected the band
    as_of: dt.date
    thresholds: ResolvedThresholds
    warnings: tuple[str, ...]

@dataclass(frozen=True)
class UrgencyRead:
    band: UrgencyBand | None
    score: float | None
    inputs: tuple[RuleInput, ...]
    band_cut: float | None
    as_of: dt.date
    thresholds: ResolvedThresholds
    warnings: tuple[str, ...]

def recent_slope(values: pd.Series[float], *, window: int) -> float | None: ...
def buy_pace(values: pd.Series[float], *, thresholds: ResolvedThresholds,
             as_of: dt.date | None = None) -> PaceRead: ...
def sell_urgency(series: PriceSeries, *, view: SeriesView,
                 thresholds: ResolvedThresholds) -> UrgencyRead: ...
```

`recent_slope` is the phase's one new primitive: the OLS slope of `log(value)` on calendar days over the trailing `SLOPE_WINDOW` observations, annualised the way `metrics.linear_trend` annualises (`exp(slope*DAYS_PER_YEAR) - 1`), returning `None` below `MIN_POINTS_FOR_SLOPE`. It is the same closed-form fit `metrics.linear_trend` uses, over a window rather than the whole history, and it reuses `peaks.window_start_positions` for the window arithmetic — `rolling("<n>YE")` raises, as `peaks.py` records.

The two engines, in the description's own words:

- **Buy pace** — four inputs: `drawdown` (fires when the current drawdown is **at least** `pace_drawdown`), `slope` (fires when the trailing slope is **at least** `pace_slope`), `volatility_ratio` (fires when the 21-session annualised volatility divided by the 252-session one is **at most** `pace_volatility_ratio`), `recovery` (fires when `value / all-time high` is **at most** `pace_recovery`). Score `= Σ wᵢ·firedᵢ / Σ wᵢ`. This reproduces the intended behaviour without a special case: deep and still falling fires only `drawdown` (+ `recovery`) → `0.25`–`0.5` → **slow**; deep and turned up fires `drawdown`, `slope`, `volatility_ratio`, `recovery` → `1.0` → **very fast**; at the high and rising fires `slope` and `volatility_ratio` → `0.5` → **steady**.
- **Sell urgency** — three inputs: `trend_stretch` (fires when `metrics.trend_deviation` is **at least** `urgency_trend_stretch`), `slope` (fires when the trailing slope is **at most** `urgency_slope`), `crash` (fires when `correlation.episodes_for(series, view=view)` ends in an unrecovered episode). A stretched market that is still rising fires `trend_stretch` alone → `0.25` → **trim slowly**; add "no longer rising" → `0.5` → **trim faster**; a crash fires `crash` and usually `slope` → `0.75` → **sell all**.

Three states the payload must express, and each needs a test:

1. **Not measurable.** `band is None` when no input is `known`; the read names which input is unknown in `warnings` (D, and §2.7's evidence).
2. **Partially measurable.** An unknown input fires nothing but the score is normalised over the *known* weights, and `warnings` names it — `bitcoin`'s first 252 sessions are exactly this case on real data.
3. **Boundary.** `score >= cut` (D6), probed at an exactly representable cut.

### 6.3 Threshold persistence (`app/db.py`, `app/ingest/store.py`)

```python
SCHEMA_VERSION = 2
SCHEMA_V2: tuple[str, ...] = (  # the CREATE TABLE plus its two partial indexes (§2.5)
    ..., ...
)

@dataclass(frozen=True)
class RuleThreshold:
    series_id: str | None     # None == the global default
    name: str
    value: float
    updated_at: dt.datetime

def read_rule_thresholds(conn, series_id: str | None) -> dict[ThresholdScope, dict[str, float]]: ...
def upsert_rule_threshold(conn, *, series_id: str | None, name: str, value: float,
                          updated_at: dt.datetime | None = None) -> None: ...
def delete_rule_threshold(conn, *, series_id: str | None, name: str) -> bool: ...
def reset_rule_thresholds(conn, *, series_id: str | None = None) -> int: ...
```

`reset_rule_thresholds(conn)` with no series id deletes **every** row and returns the count — the "reset to defaults in one click" behaviour, made a pure function of the database so phase 5's route and phase 8's button are both a call. `reset_rule_thresholds(conn, series_id="sp500")` deletes only that market's overrides, so the market falls back to the global scope rather than to the module default; both behaviours are tested, because they are different questions and the answer to "reset this market" is not "forget the global default".

`read_rule_thresholds` checks `sqlite_master` for the table (D9) and returns two empty mappings on a v1 database, so `analyze` keeps its read-only promise.

### 6.4 The backtests (`app/analysis/backtest.py`)

```python
BacktestMode = Literal["contributions", "lump_sum"]

@dataclass(frozen=True)
class BacktestAssumptions:
    monthly_amount: float = 200.0
    lump_sum_amount: float = 10_000.0
    fee_rate: float = 0.0            # of the traded amount, per trade
    slippage_rate: float = 0.0       # of the traded amount, per trade
    tax_rate: float = 0.0            # must be 0.0 (D12)
    cash_return: float = 0.0         # annual; 0 % by default (D10)
    fill: Literal["daily_close"] = "daily_close"

@dataclass(frozen=True)
class BacktestSummary:
    final_value: float
    baseline_final_value: float
    total_contributed: float
    baseline_total_contributed: float
    money_weighted_return: float | None
    baseline_money_weighted_return: float | None
    max_drawdown: float
    baseline_max_drawdown: float
    time_in_market: float
    baseline_time_in_market: float
    rule_moves: int
    cash_value: float
    invested_value: float

@dataclass(frozen=True)
class BacktestResult:
    mode: BacktestMode
    series_id: str
    assumptions: BacktestAssumptions
    in_sample: bool                  # always True (D13)
    rule_curve: pd.Series[float]     # total plan value: invested + cash
    baseline_curve: pd.Series[float]
    summary: BacktestSummary
    warnings: tuple[str, ...]

def money_weighted_return(
    flows: Sequence[tuple[dt.date, float]], *, iterations: int = MWR_ITERATIONS
) -> float | None: ...

def run_contributions(series: PriceSeries, *, view: SeriesView,
                      thresholds: ResolvedThresholds,
                      assumptions: BacktestAssumptions,
                      start: dt.date | None = None) -> BacktestResult: ...

def run_lump_sum(series: PriceSeries, *, view: SeriesView,
                 thresholds: ResolvedThresholds,
                 assumptions: BacktestAssumptions,
                 at: dt.date) -> BacktestResult: ...
```

Mechanics, stated because each is a reading a reviewer will want to reject:

- **One ledger, two modes.** `units` and `cash` are carried per observation; `value = units*price + cash`; a buy converts cash to units at the day's price net of `fee_rate + slippage_rate`; a sell converts units to cash the same way. Cash accrues at `cash_return` between observations. This is the shared arithmetic, so the two modes cannot disagree about what a trade costs.
- **Contributions, budget-matched (D10).** On the first observation of each calendar month the plan's budget is `monthly_amount`; the buy pace **as of that date** selects a multiplier from a stated band→multiplier table (`very_slow 0.25`, `slow 0.5`, `steady 1.0`, `fast 1.5`, `very_fast 2.0` — all exact, §2.2); `budget × multiplier` is invested and `budget × (1 - multiplier)` stays in cash. The baseline invests `monthly_amount` every month, no cash. `total_contributed` is therefore **equal in both plans by construction** and the run asserts it.
- **Lump sum, one-way (D11).** At the first observation on or after `at` the plan invests `lump_sum_amount`. At each subsequent monthly decision point the sell urgency as of that date selects a **fraction of the held units to sell**: `hold 0`, `trim_slowly 0.25`, `trim_faster 0.50`, `sell_all 1.0`. The baseline buys and holds from the same date.
- **`rule_moves`** counts decisions whose action differs from the baseline's — a month whose multiplier is not `1.0` in contributions mode, a non-zero sell in lump-sum mode — so it is a count of rule-driven trades, not a count of decision points.
- **`time_in_market`** is the mean over observations of `invested_value / total_value`, i.e. a value-weighted exposure rather than a day count (Q4). It is `1.0` for a baseline with no cash and it moves exactly when the rule moves money, which is what makes it a check on the rule rather than a restatement of the calendar.
- **`max_drawdown`** is `episodes.drawdown(...).min()` over the plan's **total value** curve, reusing the phase-3 curve rather than restating `value/cummax - 1`. A contribution plan's drawdown is muted by the contributions flowing in, so the result carries that caveat as a warning line (Q5).
- **`money_weighted_return`** is the annualised IRR of the plan's cash flows (each contribution or lump sum negative, the terminal value positive) by a **fixed** iteration count of bisection on `Σ cfᵢ/(1+r)^(tᵢ/DAYS_PER_YEAR)`, returning `None` when no sign change exists and for a single flow with no terminal value (§2.6).
- **Assumptions are echoed, never optional.** `BacktestResult.assumptions` is a required field, and `warnings` always begins with `WARNING_IN_SAMPLE` (D13) and a second line naming the fees/slippage/cash-return values in force, so a reader can never see a curve without the terms that produced it.

### 6.5 The report surface (`app/analysis/cli.py`)

`AnalysisPayload` gains two optional fields with `None` defaults — `pace: PaceRead | None`, `urgency: UrgencyRead | None` and `backtest: BacktestResult | None` — so the existing end-to-end test's use of `cli.AnalysisPayload` as a type parameter is unaffected, and a caller that asks for no backtest gets none. `render_report` prints a `pace:` block (band, score, and one line per input: name, value, threshold, comparison, fired, weight) and a `backtest:` block (assumptions, both final values, contributed, MWR, drawdowns, exposure, moves, and the in-sample line) — or omits the backtest block when the flag was not given.

`analyze` stays **read-only**: the write path is a new `thresholds` subcommand —

```text
python -m app.analysis.cli thresholds --show [--only SLUG]
python -m app.analysis.cli thresholds --set NAME=VALUE [--only SLUG]
python -m app.analysis.cli thresholds --reset [--only SLUG]
```

— which *does* call `init_db` (a write path may migrate), validates before persisting (D4), and prints the resolved value and its source for every name. That separation is deliberate: `analyze`'s documented "opens the database and never creates a schema" promise is what makes it safe on a read-only checkout, and a test keeps it true.

## Milestones

### 1. The rule-threshold vocabulary: names, defaults, validators and precedence

Defines the closed `RuleThresholdName` literal (7 inputs, 7 weights, 7 band cuts) with one `ThresholdSpec` default per member, per-kind validation, and `resolve_thresholds` implementing precedence default → global → market with the strictly-increasing band cuts enforced, so that every threshold the pace rules read has one name, one default and one refusal.

**Files:** backend/app/analysis/rules.py, backend/tests/test_analysis_rules.py

**Tier:** test

### 2. Threshold persistence: schema v2, typed store access and reset-to-default

Bumps `SCHEMA_VERSION` to 2 with a `SCHEMA_V2` block holding the `rule_threshold` table and both partial unique indexes, adds the `from_version < 2` migration step, and adds `RuleThreshold`, `read_rule_thresholds`, `upsert_rule_threshold`, `delete_rule_threshold` and `reset_rule_thresholds` to the store — including the `sqlite_master` check that makes a v1 database read as "all defaults" instead of raising.

**Files:** backend/app/db.py, backend/app/ingest/store.py, backend/tests/test_db.py, backend/tests/test_store.py

**Tier:** test

### 3. The buy pace engine: four named inputs, five bands and the "why" breakdown

Adds `recent_slope` (the one new primitive, reusing the closed-form log-linear fit and `peaks.window_start_positions`) and `buy_pace`, producing a `PaceRead` whose `RuleInput` tuple carries each input's current value, threshold, comparison, whether it fired and its weight, whose score is the integer-weighted sum over the resolved thresholds, and whose band is one of the five named levels — with all 16 flag combinations asserted to land on the level the module docstring says they should.

**Files:** backend/app/analysis/pace.py, backend/tests/test_analysis_pace.py

**Depends-on:** 1

**Tier:** test

### 4. The sell urgency engine: three named inputs, four bands and the "why" breakdown

Adds `sell_urgency`, reusing the sell inputs on the same `RuleInput`/score arithmetic — the trend stretch from `metrics.trend_deviation`, "no longer rising" from `recent_slope`, and "a crash is under way" from `correlation.episodes_for`'s last episode — and asserting all 8 flag combinations land on hold, trim slowly, trim faster or sell all, with the stretched-but-rising case reading slower than the crash case as the description requires.

**Files:** backend/app/analysis/pace.py, backend/tests/test_analysis_pace.py

**Depends-on:** 3

**Tier:** test

### 5. The resolved read: thresholds applied per market and globally, and no look-ahead

Adds `read_pace` and `read_urgency` as the entry points the CLI, the backtest and phase 5 all call: they take the resolved thresholds, accept an `as_of` date and compute from the **prefix** only, express the three measurability states (not measurable → `None`, partially measurable with the unknown input named, fully measurable) and prove the causality both by construction and by asserting that appending later observations cannot change an earlier read.

**Files:** backend/app/analysis/pace.py, backend/tests/test_analysis_pace.py

**Depends-on:** 3, 4

**Tier:** test

### 6. Backtest assumptions, the shared ledger and the contributions mode

Adds `BacktestAssumptions` with the refused non-zero tax and the applied fee/slippage rates, the one cash/units `Ledger` both modes share, `run_contributions` (budget-matched monthly contributions modulated by the buy pace read as of each decision date, versus a fixed-pace baseline) and `money_weighted_return`, and pins the hand-checkable arithmetic: twelve $200 contributions into a flat series end at exactly $2 400 in both plans with an MWR of 0, and a single contribution's MWR equals `metrics.cagr` on the same pair.

**Files:** backend/app/analysis/backtest.py, backend/tests/test_analysis_backtest.py

**Depends-on:** 5

**Tier:** test

### 7. The lump-sum mode, the cash position and the paired comparison

Adds `run_lump_sum` (one amount invested at the chosen date, the sell urgency moving a stated fraction of the holding to cash and never re-entering) and completes `BacktestResult`/`BacktestSummary` for both modes — paired curves, both final values, total contributed, both money-weighted returns, both plan drawdowns, exposure, moves, and the assumptions plus the in-sample label that always travel with them.

**Files:** backend/app/analysis/backtest.py, backend/tests/test_analysis_backtest.py

**Depends-on:** 6

**Tier:** test

### 8. The report surface, the `thresholds` command and the acceptance run

Extends `AnalysisPayload` and `render_report` with a pace block (band, score and every input's why) and a backtest block (assumptions, both sides of the comparison and the in-sample line), adds the `--backtest` family of flags, adds the `thresholds` subcommand with `--show`/`--set`/`--reset` as the phase's one write path, extends the package surface, adds the `rules` make target and `RULE_FLAGS` plus a README section, and lands the acceptance work — both backtests reproducing hand-checked results over hand-built series, all five pace levels and all four urgency levels reachable and tested, a threshold edit persisting across a reopened connection and resetting to defaults — while keeping the existing purity walk passing over the two new pure modules.

**Files:** backend/app/analysis/__init__.py, backend/app/analysis/cli.py, backend/tests/test_analysis_end_to_end.py, Makefile, README.md

**Tier:** test

## 7. Pure-function boundary check

The phase's claim is that the engines and backtests are arithmetic, and it should be checkable rather than asserted:

| Module | Allowed to import | Forbidden |
| --- | --- | --- |
| `rules.py` | `dataclasses`, `typing`, `math` | numpy, pandas, any file, database or clock |
| `pace.py` | `numpy`, `pandas`, `settings`, `series`, `episodes`, `metrics`, `peaks`, `correlation`, `rules` | any file, database or clock |
| `backtest.py` | `numpy`, `pandas`, `settings`, `series`, `episodes`, `rules`, `pace` | any file, database or clock |
| `store.py` | stdlib + `app.db` (unchanged rule) | `app.analysis` — **the dependency must not invert** (D4) |
| `cli.py` | `app.db`, `app.ingest.store`, `app.ingest.registry`, everything above | — |

`pace.py` and `backtest.py` are added to `PURE_MODULES` in `test_analysis_end_to_end.py`; the existing deny-list walk (`sqlite3`/`pathlib`/`os`/`subprocess`, `.now()`/`.today()`/`.utcnow()`/`open()`) covers them with no change other than the tuple. `rules.py` imports no numeric library at all, so it passes the same walk trivially.

## 8. Tests and verification

### 8.1 Hand-built series and the answers they pin

| File | Asserts |
| --- | --- |
| `test_analysis_rules.py` | every member of `RuleThresholdName` has exactly one `ThresholdSpec` (a completeness test, by `get_args`); every default validates; a fraction of `0.0`, `1.0` or a negative is refused; a weight of `0`, a negative or an infinity is refused; a non-increasing pair of pace cuts is refused and a non-increasing pair of urgency cuts is refused; precedence — a market override beats a global override beats the default, and `sources` names which of the three produced each value; an unknown name in either override mapping is refused, not ignored |
| `test_db.py` | a v1 database opened by this build migrates to version 2 with `rule_threshold` present **and its existing rows intact**; `init_db` stays idempotent at version 2; a second global row for one name is refused; a second per-series row for one `(series, name)` is refused (both are §2.5's probe, turned into assertions); deleting a series cascades its overrides and leaves the globals; `EXPECTED_TABLES` gains the new table so the existing `>=` assertion keeps meaning something; the failed-init rollback test still leaves version 0 and no tables |
| `test_store.py` | a global and a per-series value round-trip and read back in their two scopes; `upsert_rule_threshold` on an existing `(scope, name)` updates in place rather than duplicating; `delete_rule_threshold` returns `True` once and `False` after; `reset_rule_thresholds(conn)` clears everything and returns the count; `reset_rule_thresholds(conn, series_id=…)` clears only that market's rows and leaves the global value visible for it; a non-finite value is refused by `_to_real`; `read_rule_thresholds` against a **v1** schema returns two empty mappings rather than raising (D9) |
| `test_analysis_pace.py` | `recent_slope` on an exact exponential recovers its annualised slope to 1e-9, is `None` below the minimum window, and a falling series gives a negative slope; **all 16 buy-pace flag combinations** land on the band the module docstring names, so all five levels are reachable; **all 8 urgency combinations** land on the band it names, so all four levels are reachable; the score→band boundary is closed at the bottom, tested at the exactly representable cut `0.5` with a score of exactly `0.5`, and one step below it in the band beneath (§2.2's discipline); a deep-and-falling read is strictly slower than a deep-and-turned-up read on the same drawdown, which is the description's intended behaviour as an assertion rather than a comment; a stretched-but-rising market reads slower than the same market with a crash under way; no input known → `band is None`, not the lowest band; a 200-observation series → `volatility_ratio` is `known=False`, the score is normalised over the known weights, and the warning names it; appending 100 later observations changes **no** earlier `read_pace(…, as_of=t)` (D14); a market override of `pace_drawdown` changes a band a global override of the same name does not, and vice versa |
| `test_analysis_backtest.py` | flat series at 100, twelve $200 contributions → both plans end at exactly `2400.0`, `cash_value == 0.0`, MWR `0.0`, `max_drawdown == 0.0`; a plan with one contribution has `money_weighted_return == metrics.cagr` on the same pair to 1e-12 (§2.6), and a single flow with no terminal value is `None`; on a designed series where the pace is `steady` throughout, the rule curve **equals** the baseline curve exactly (the multiplier is 1.0, so any difference is a bug); a 2× rise then a fall to half shows the `fast`/`very_fast` months buying more units than the baseline at the same total contributed, which is the mechanism stated as a test; lump sum: 1 000 invested at a date on a series that goes 100 → 110 → 100 with `sell_all` firing at 110 leaves the plan at 1 100 all in cash while buy-and-hold ends at 1 000; the same fixture with `hold` throughout equals buy-and-hold exactly; `total_contributed` is equal in both plans in contributions mode (D10); a non-zero `tax_rate` is refused (D12); every result's `warnings` contains the in-sample line and the fees/slippage/cash-return line (D13); `rule_moves` counts a `steady` month as zero moves |
| `test_analysis_end_to_end.py` | over the committed bundle: `sp500` gives a measurable pace and a measurable urgency at its last observation; every one of the 20 markets gives `in_sample is True` and a non-empty assumptions line for **both** modes; the full-history contributions run for `sp500` matches an independently recomputed final value (cash + units × last price) to 1e-9, which is the hand-check at bundle scale; a threshold set through `store.upsert_rule_threshold`, read back through `read_rule_thresholds` on a **reopened** connection, changes a band, and `reset_rule_thresholds` restores the default band — the persistence and reset requirement, end to end; `make analysis` with `--backtest contributions` prints the assumptions block and the in-sample line (asserted on the rendered text); `tnx` refuses through `read_pace` as it already does through `build_series`; the `ast` purity walk over the two new modules; a wall-clock ceiling on the 20-market pace pass, so a per-date recompute regression fails the suite rather than the user |

Two of these deserve emphasis because they are the ones most likely to be written to pass rather than to be right:

- **The band-boundary test asserts a cut, not a value straddling one.** §2.2's arithmetic makes every reachable score a dyadic rational and every default cut one too, so the test at a cut of `0.5` with a score of exactly `0.5` states the `>=` rule instead of accidentally testing the wrong side of a float.
- **The causality test appends and re-reads.** A look-ahead bug is invisible to every other test in the suite — the numbers look plausible and the backtest is merely optimistic. Asserting that a past read is unchanged by later data is the only test that catches it.

### 8.2 Phase acceptance — the definition of done for Phase 4

Run in this order:

1. `make typecheck` → exit 0 over 57 existing files plus three new modules, under `mypy --strict`, with **no** `pyproject.toml` or `uv.lock` change (D2).
2. `make lint` → exit 0 (`D` and `ANN` mean every new public function carries a docstring and annotations).
3. `make test` → exit 0, count above the **777 passed, 2 skipped** baseline, and the same two tests still skipped.
4. `make ingest` (or `make offline-ingest` with no network) → the store holds the series and, after step 5, the rule table.
5. `make rules RULE_FLAGS="--set pace_drawdown=0.2"` → prints the resolved value and its source as `global`; a second run of `make analysis ANALYSIS_FLAGS="--only sp500"` shows a pace band that a default run does not; `make rules RULE_FLAGS="--reset"` restores the default band. This is the phase's transcript for persistence and reset.
6. `make rules RULE_FLAGS="--set pace_drawdown=0.2 --only sp500"` → a `market`-sourced value for `sp500` only, with every other market still default.
7. `make analysis ANALYSIS_FLAGS="--only sp500 --backtest contributions"` → the pace block with all four inputs and their thresholds, the backtest block with both final values, both money-weighted returns, total contributed (equal on both sides), exposure, moves, the assumptions line and the **in-sample** line. Then the same with `--backtest lump-sum --lump-sum-date 2000-01-03`.
8. **Restart** the process (or a new shell) and re-run step 7 → the edited threshold and its band are unchanged, which is what "persist across restart" means.
9. `make test` again with the network unavailable → passes. Every new test is offline by construction.

Step 7 is the phase's transcript: it is the first time the project can read a buy pace, a sell urgency and what following them would have done, off the terminal.

### 8.3 Gate integrity check

Per the house habit, prove each tier can fail. Inject and revert: a `def buy_pace(values):` with no annotations (must fail `typecheck`); an unused import in `backtest.py` (must fail `lint`); a band cut of `0.2` with a score of `0.2` written as `score > cut` (must fail `test` at the closed-lower boundary); a `read_pace` that slices `values[i:]` instead of `values[:i+1]` (must fail the causality test). A tier that passes on a broken tree is worse than no tier.

## 9. Risks and edge cases

| # | Risk | Mitigation |
| --- | --- | --- |
| R1 | **Look-ahead in the backtest** — the phase's fatal bug. Every other test passes; the plan is merely optimistic, and the in-sample warning is then a lie. | D14's prefix slice makes the future absent rather than masked; the causality test appends later observations and asserts no earlier read moves; and the backtest never receives an `as_of`-less read at a decision date. |
| R2 | **Adding pace outputs to the `Key` literal** breaks `test_analysis_metrics.py`'s `len(set(get_args(Key))) == 18` and promises phase 7 an explanation for a member no function emits | D1: separate closed vocabularies, and M1's completeness test makes "one spec per name" the invariant instead of "one `Key` per name". |
| R3 | **The schema bump breaks an existing test** — `test_db.py` pins the version, the table set and the rollback behaviour | The version assertions are relative to `SCHEMA_VERSION`, the table assertion is `>=`, and the rollback test uses `SCHEMA_V1[0]` only. M2 extends `EXPECTED_TABLES` and adds the v1→v2 migration test, so the bump is proved rather than assumed. |
| R4 | **`analyze` reads `rule_threshold` on a v1 database** and dies with `no such table`, breaking its documented read-only contract | D9's explicit `sqlite_master` check returns "all defaults"; a `test_store.py` case drives `read_rule_thresholds` against a v1 schema. |
| R5 | **Float traps at band boundaries** — `episodes.py` R13 and `metrics` clause 6 both record this exact failure | Dyadic weights over a total of 8 and dyadic cuts (§2.2), so every reachable score and every default cut is exact; the boundary test asserts the cut itself, never a value that approximates it. |
| R6 | **The band cuts become non-monotone** after an edit, making a level unreachable and silently reordering the scale | D8: resolution refuses non-increasing cuts, and `test_analysis_rules.py` covers both families. A refused read is recoverable; a reordered scale is an answer nobody can trust. |
| R7 | **The pace read is cached against the wrong key** — phase 5 will cache on `SeriesView`, but thresholds live in the database and are not in the view, so a threshold edit could serve a stale band | Flagged for phase 5, and the payload carries `thresholds: ResolvedThresholds`, so the value in force is *in* the result the cache would hold. Phase 5 must key on it; this plan supplies the value that makes that possible. |
| R8 | **A per-date recompute becomes quadratic** as calendars and history grow (§2.3: 0.32 s for 1 169 prefixes today) | The naive prefix path is the design; an end-to-end wall-clock ceiling catches a regression, and §2.3's 0.002 s vectorised path is the recorded fallback if the ceiling is ever breached. |
| R9 | **The MWR solver does not converge, or converges differently on a re-run** | A fixed iteration count on a monotone NPV, `None` for no sign change, and the single-flow-equals-`cagr` test as an anchor with an independent implementation behind it (§2.6). |
| R10 | **The in-sample label is droppable** by a caller that renders its own block | D13: a required payload field, a pinned constant, and a rendered-text assertion in the acceptance run. |
| R11 | **A contribution plan's max drawdown is muted by contributions**, so a "−5 %" plan drawdown flatters a −50 % market | The number is computed the way the description asks (on the plan's value curve) and the caveat travels in `warnings`; Q5 asks whether a unit-value companion is wanted. |
| R12 | **The default calibration is a judgement call** — weights and cuts are not derivable from the description | Every default is a module constant with its rationale in §6.1, and the exhaustive combination tests pin the band for each of the 24 flag combinations, so a change is deliberate and visible rather than accidental. |
| R13 | **`AnalysisPayload` growth breaks the existing acceptance test** | The new fields default to `None`, and the existing test uses `cli.AnalysisPayload` only as a type parameter, which the file was read to confirm. |
| R14 | **The lump-sum rule never re-enters** (D11), so a plan can sit in cash for decades and look safe | Stated in the payload's warnings and the README, and Q2 asks whether re-entry on a buy signal is wanted. Silently adding it would be a rule the owner never approved. |
| R15 | **`store.py` imports the analysis vocabulary**, inverting `app.ingest → app.analysis` | D4's split, and §7's table names it as a forbidden import. If the build turn finds it needs a shared literal, the literal belongs in `rules.py` and the CLI passes a validated float. |
| R16 | **mypy `--strict` plus ruff `D`/`ANN` over numeric modules** — numpy returns `Any`-ish values that need casts | One typed boundary per function (accept `pd.Series`, return `float`/`pd.Series`/a frozen record), cast at the boundary, and narrow with a commented `# noqa` rather than weakening the rule set — the same stance phase 3's R16 took. |
| R17 | **A `measure: yield` series reaches the pace engines** and produces a fabricated urgency on `tnx` | `sell_urgency` takes a `PriceSeries`, which only `build_series` produces, and that refuses a yield; `test_analysis_end_to_end.py` asserts `tnx` refuses through `read_pace` too. |

## 10. Open questions

1. **Do per-asset-class crash defaults get persisted in this phase too?** Phase 3's plan placed the crash-defaults *editor* at "4/5", and the description places it on the Settings screen (phase 5/8). This plan persists only rule thresholds (D15) and leaves `DEFAULT_CRASH_THRESHOLDS` + `SeriesView.crash_threshold` as phase 3 built them. **Recommend not now** — the phase-4 sentence is about the pace rules' thresholds, and a `(scope, name)` table asked to hold a per-class value as well becomes a three-scope key that phase 5's settings screen is the right place to design.
2. **Should the lump-sum plan be able to re-enter on a buy signal?** D11 keeps the sell rule one-way, because the description says "the sell rule able to move money to cash" and no more. **Recommend one-way with the limitation printed.** A two-way rule is a different product decision — it couples the two engines inside one backtest — and it should be asked for explicitly.
3. **Are the band cuts tunable, or module constants?** D7 makes all 14 names tunable, on the strength of "every threshold tunable". The cost is the monotonicity rule and three more names per engine. **Recommend tunable**, because a band boundary is the most consequential threshold in the pace read and hiding it as a constant would be exactly the concealment the description's "rules visible" clause is against.
4. **Is `time_in_market` a value-weighted exposure or a count of days?** This plan reports the mean of `invested/total` (D, §6.4), which moves when the rule moves money and reduces to `1.0` for a hold-only baseline. A day count would read `1.0` for any plan holding a single unit. **Recommend exposure, named and explained as such**, with the label's plain-language explanation deferred to phase 7.
5. **What should the plan drawdown be for a contribution plan?** Contributions mask losses, so a "−4 %" drawdown beside a market that fell 50 % is arithmetically true and substantively misleading. This plan computes it on the plan's value curve and warns. **Recommend** keeping that, and adding a unit-value companion series only if phase 7's UI shows the number prominently enough to mislead.
6. **Are the proposed default weights and cuts accepted?** Sell urgency weights `2, 2, 4` make a crash alone "trim faster" and a crash plus anything else "sell all", which is a reading of "everything when a crash is underway", not the literal strongest reading. **Recommend** these defaults, with the exhaustive combination test making a later change a deliberate edit rather than a drift.
7. **Should `tax_rate` exist at all if it must be zero?** D12 keeps it in the assumptions so "no tax" is printed rather than assumed, and refuses a non-zero value because the non-goals forbid lot accounting. **Recommend** keeping it visible and refused, on the principle that a printed zero is an assumption and an absent field is a silence.
