# Phase 7 Implementation Plan — Per-market screens

## 1. Where the repository actually is

Verified on this tree at `c3401e2` (`Build milestone 8 of phase 6: The chart component and the full
control bar, driving a real series`), working tree clean, after `make setup` from the committed
lockfiles (`backend/uv.lock`, `frontend/package-lock.json`).

Measured baselines, each run in this checkout:

| Command | Result |
| --- | --- |
| `make typecheck` | **exit 0** — `Success: no issues found in 86 source files`. Green at HEAD, unlike the state phase 6 inherited |
| `npm --prefix frontend run test` | **exit 0**, 14 files, **412 passed**, 6.31 s |
| `uv run --directory backend --locked pytest -q` | **exit 0**, **1521 passed, 2 skipped**, 183.39 s |
| `make lint` | not re-run here; phase 6's last milestone left it at `0 warnings and 0 errors` and this phase must keep it there |

The 2 skips are `test_static.py`'s `needs_build` tests, which run once `make build` has produced
`frontend/dist`. Phase 7 must not change the skip count in the wrong direction.

### 1.1 The files phase 7 owns, and what each one already does

| Path | State | Relevance to phase 7 |
| --- | --- | --- |
| `frontend/src/screens/OverviewTab.tsx` | 568 lines, live. Owns **one** `ViewState`, mirrors it into `?query` with `navigate(..., {replace:true})`, fetches series/stats/episodes/settings into three independent `Slot<T>`, debounces drag-to-zoom at `DRAG_DEBOUNCE_MS = 120`, and renders chart + an 8-line readout | **marker: extended.** It is the pattern the other four tabs must inherit; its `useEffect`-per-query-string shape is the thing to extract, not to copy four times |
| `frontend/src/screens/PlaceholderTab.tsx` | 73 lines. A total `PLACEHOLDERS: Record<PlaceholderTabId, string>` over the four non-Overview tabs, each ending "Phase 7 builds it." | **marker: deleted** by the last milestone, together with its four assertions in `Shell.test.tsx` |
| `frontend/src/shell/Shell.tsx` | 243 lines. `TabBody` dispatches `overview` → `OverviewTab`, anything else → `PlaceholderTab` | **marker: rewritten** at `TabBody` to route all five tabs |
| `frontend/src/shell/Shell.test.tsx` | 700 lines, 44 tests. Lines ~569–583 assert each placeholder names its tab and says "Phase 7 builds it." | **marker: updated** — those four cases become "the tab renders its table/panel" |
| `frontend/src/shell/router.ts` | `TABS` = `['overview','peaks','statistics','backtest','data-quality']`, `TAB_LABELS`, `href(id, tab, search)` forwarding `search` **verbatim** | unchanged. The URL segments and labels already exist, so no router work is needed |
| `frontend/src/shell/TabStrip.tsx` | five links, each carrying the current `search` | unchanged. This is what makes one `ViewState` survive a tab switch |
| `frontend/src/api/client.ts` | 273 lines. `toQuery(view)`, `markets`, `series`, `stats`, `episodes`, `pace`, `settings`, and one internal `request<T>(path, query)` that calls `fetch(url, {headers:{Accept}})`. Never throws; maps 404/409/422 → `refusal`, other non-2xx → `unexpected` | **marker: extended — `request` takes no method and no body**, so `POST /backtest` is currently unexpressible. `pace()` exists and **is called by nothing** |
| `frontend/src/api/types.ts` | 621 lines. `ViewState` + `DEFAULT_VIEW` + `VIEW_FIELDS` (12 fields), the 6 vocabularies with their `as const` tuples, `SeriesResponse`, `StatsResponse`, `EpisodesResponse`/`EpisodeOut`, `PaceResponse`/`RuleInputOut`, `MarketRow`/`SeriesHealthRow`, `SettingsResponse`, `ApiFailure` | **marker: extended.** Has `BacktestAssumptionsOut` (settings' block) but **no `BacktestResponse`, no `BacktestSummaryOut`, no `BacktestRequestIn`, no peaks types, no `BacktestMode`** |
| `frontend/src/api/__fixtures__/` | 7 recorded payloads: `markets.json` (21 rows), `series_sp500.json` (763 KB), `stats_sp500.json`, `episodes_sp500.json`, `pace_sp500.json`, `settings.json`, `view_contract.json` | **marker: three added** — no backtest and no peaks payload is recorded today, so no test can touch either |
| `frontend/src/format/numbers.ts` | `EM_DASH`, `percent`, `ratio`, `dayCount`, `level`, `isoDate`, `humanDate`, `delta` | **marker: no money formatter.** `level()` prints a bare number with adaptive decimals and no currency symbol, which is right for an index level and wrong for a portfolio's final value |
| `frontend/src/format/statistics.ts` | `STATISTICS: Record<Key, {label, unit, digits}>` — 16 `fraction`, 2 `day_count` — and `formatStatistic(key, value)` | the unit-table pattern phase 7 repeats for the backtest summary |
| `frontend/src/glossary/model.ts` | `Explanation {title, what, highLow, caveat, seeAlso?}` with all three prose sections required; `ExplanationId` = 6 namespaced families over 57 members; `buildGlossary`; `FRAMING.NOT_ADVICE` and `FRAMING.IN_SAMPLE` | **marker: one family added.** The backtest's 13 summary numbers have no explanation id today |
| `frontend/src/glossary/entries.ts` | 590 lines, all 57 filled, `GLOSSARY`, `GLOSSARY_IDS`, `explanationFor` | **marker: extended** with the backtest family |
| `frontend/src/glossary/model.test.ts` | asserts 57 ids, no duplicates, and each family's id set equals its vocabulary | **marker: updated** to the new count |
| `frontend/src/components/Explain.tsx` | the "?" popover; `{id, onGlossary}`, `onGlossary` **required** so a call site must state where the glossary page is | unchanged. Phase 8 routes `onGlossary`; every phase-7 call site passes the same documented no-op |
| `frontend/src/controls/ControlBar.tsx` | the eleven controls in three `role="group"`s, `CONTROL_LABELS`, `thresholdTrack`, `crashDefaultFor`, `problemFor` per-field refusals | reused as-is by the Peaks tab; **no edit needed** |
| `frontend/src/charts/option.ts` | pure `buildOption(view, series, episodes)` → narrow `MarketChartOption`; `movingAverage` (the one browser-owned number, pinned against `/stats`); time axis, `sampling:'lttb'`, `markArea` episode shading, `dataZoom` pair | reused as-is by the Peaks tab |
| `frontend/src/charts/MarketChart.tsx` | thin SVG mount; registers exactly `LineChart, GridComponent, TooltipComponent, DataZoomComponent, MarkAreaComponent, SVGRenderer`; props `{option, label, onWindowChange, width?, height?}` | **reused unchanged** by the Peaks tab and the backtest tab (two lines is still `LineChart`). A **bar** chart would need `BarChart` registered — hence the separate histogram component in milestone 7 |

### 1.2 The API as it stands

`backend/tests/test_api_contracts.py` pins exactly **19** routes (`DECLARED_ROUTE_COUNT = 19`) and
fails in **both** directions: a declared route the app does not serve, and an app route the table
does not declare. The nineteen are `/api/health`, `/api/markets`, `/api/markets/{market_id}`,
`…/series`, `…/stats`, `…/episodes`, `…/pace`, `POST …/backtest`, the five settings/keys routes and
the four refresh routes.

Payloads phase 7 consumes, with the model that owns each:

| Route | Model | What the tabs need from it |
| --- | --- | --- |
| `GET /api/markets` | `MarketsResponse{markets: MarketRow[]}` | every row carries `health: SeriesHealthRow \| null` — `source, rows, first, last, gap_count, worst_gap_days, basis, measure, currency, last_refresh_at, last_refresh_status, flags` — plus top-level `flags` and `badge`. **This is the whole Data & quality payload** |
| `GET /api/markets/{id}/stats` | `StatsResponse` | `statistics: Record<Key, number \| null>` — total, 18 keys — plus `first_date/last_date/first_level/last_level`, `moving_average_level/gap`, `threshold/volatility_k` |
| `GET /api/markets/{id}/episodes?both=true` | `EpisodesResponse` | `episodes: EpisodeOut[]` (`peak_date, trough_date, recovery_date \| null, depth \| null, peak_to_trough_days, trough_to_recovery_days \| null, underwater_days, recovered`) + `alternate` for the other crash definition |
| `GET /api/markets/{id}/pace` | `PaceResponse` | `pace`/`urgency: RuleReadOut{band, score, inputs: RuleInputOut[7 fields], band_cut, as_of, warnings}` and the 21 resolved thresholds on the envelope |
| `POST /api/markets/{id}/backtest` | `BacktestResponse` | `mode, in_sample (non-nullable, always true), assumptions (7), summary (13), dates, rule_values, baseline_values` |
| `GET /api/settings` | `SettingsResponse` | `refresh{gap_tolerance_days, refresh_ttl_hours, offline, …}`, `crash_defaults`, `backtest` (the 7 default terms), `thresholds` |

`AnalysisPayload` (`backend/app/analysis/cli.py`) carries `statistics, episodes, threshold,
volatility_k, first_/last_, moving_average_*, thresholds, pace, urgency, backtest`. **It carries no
peaks.** `backend/app/analysis/peaks.py` implements `all_time_high` (value, date, `age_days`,
`age_sessions`), `rolling_high`, `rolling_low` and `peak_trough_table(values, *, years)` → rows of
`window_start, window_end, high, high_date, low, low_date` — all unit-tested in
`test_analysis_peaks.py` against dates where a calendar window and a 252-row window differ — and
**no module under `backend/app/api/` imports any of it.** A grep across `backend/` finds
`peak_trough_table` only in `peaks.py` and its own test.

## 2. What the probes showed, and the three gaps that shape this plan

Each claim below was checked against this checkout. The ones that change the design are marked
**decisive**.

### 2.1 **The Peaks & crashes tab has no data source. Decisive.**

The description asks that tab for "episode table, peak list" and the Analysis layer for "all-time
high with date and age, rolling N-year highs/lows, and a peak/trough table that sorts and jumps the
chart to that window". The episode half is served (`/episodes`). The peak half **is not served by
anything**: `peaks.py` is tested and unreachable.

Two ways to close it, and they are not equal:

1. **A peaks route that calls `peaks.py`.** Reuses the one implementation of the calendar-window
   rule; `peaks.py`'s docstring records why that rule is subtle (`rolling("2YE")` raises
   `ValueError: <2 * YearEnds: month=12> is a non-fixed frequency`, and `rolling(DateOffset(years=2))`
   raises `... is not compatible with a datetimelike index`), which is exactly why
   `window_start_positions` exists and why `metrics.rolling_return` shares it. A second
   implementation in TypeScript would be a second reading of that rule.
2. **Derive the peak table in the browser from `/series`.** Cheaper in files, and the step is small
   (a max over a trailing window), but nothing on the wire pins it: `all_time_high_age` is a
   statistic and *can* be pinned (`age_days == last_date − high_date`, the same kind of equality
   phase 6 used for `moving_average_level`), while the per-year rows have **no** wire counterpart to
   compare against. The description's own Analysis layer says "All computed server-side and cached;
   every result carries the settings that produced it", which rules against it.

**Decision: (1), a `GET /api/markets/{market_id}/peaks` route.** It is a phase-5 gap that phase 7
cannot finish its tab without, and it is the plan's largest scope call — hence §8 Q1.

Two mechanical consequences the milestone must carry:

- The route table in `backend/tests/test_api_contracts.py` gains a row and
  `DECLARED_ROUTE_COUNT` goes **19 → 20**. Its test is named
  `test_the_declared_table_is_nineteen_distinct_routes`; the name must change with the number or the
  suite starts lying. It is *the sanctioned way* to add a route: that test's docstring says an app
  route the table omits "is a route that shipped without a contract test".
- `app/api/series.py`'s `_compose_curve` is the function that turns stored observations into the
  adjusted curve, and it is **private**. `/peaks` needs the same adjusted values to scan a peak
  table, and `rules.py`'s docstring already refuses to duplicate that five-step order ("not a second
  instance worth adding"). The milestone promotes it to `compose_curve` — a rename, no behaviour
  change — and calls it. No test imports the private name today, so the rename breaks nothing.

**The window width is a constant, not a query parameter.** `peak_trough_table(values, years=N)` needs
an N. A route-level `years` parameter would be tempting (it is the `both` precedent from
`EpisodesViewQuery`) but it is **not** the same kind of thing: `both` selects which payload to build
and is deliberately kept out of the cache key, whereas `years` changes the numbers, and
`cached_analyze` keys on the frozen `SeriesView` only — so a `years` outside the key would serve one
window's table for another's request. The honest options are a fixed constant (taken) or adding a
thirteenth view field (refused: it would break `view_contract.json` and
`test_frontend_view_contract.py` for a control nobody asked for). `PEAK_WINDOW_YEARS = 1` lives in
the route module, is stated in the payload, and is rendered in the tab's caption.

### 2.2 **`POST /backtest` cannot be sent by the current client. Decisive.**

`client.ts`'s `request<T>(path, query)` builds a URL and calls `fetch(url, {headers})`. There is no
method parameter and no body, so nothing in the browser can post a `BacktestIn`. Extending that one
function is the correct seam — the module's own header says "Nothing outside this file calls
`fetch`", and a second fetch path for one route is exactly the drift it exists to prevent.

The body is `BacktestIn` in `backend/app/api/rules.py` (`extra="forbid"`, `mode:
Literal["contributions","lump_sum"]`, `start`, `lump_sum_date`, `monthly_amount=200`,
`lump_sum_amount=10_000`, `fee_rate=slippage_rate=tax_rate=cash_return=0`, `fill="daily_close"`).
Two refusal shapes reach the client through this route and both must render as the server's own
sentence, not as "something went wrong": a pydantic `extra_forbidden` (422, array `detail`) and the
analysis layer's `ValueError` — a lump sum with no date, a non-zero `tax_rate`, a `lump_sum_date`
past the last observation, a `start` that leaves no month to contribute — which `rules.py` raises
*inside the route* precisely so it arrives as `{"detail": "<sentence>"}`, the string form the
existing `refusal()` parser already handles.

### 2.3 The Data & quality tab needs **no** new endpoint

Every fact the description asks that tab for — "source, range, gaps, freshness, flags" — is on
`MarketRow.health` in the payload the shell already fetched on mount, and `markets.json` records it:
`sp500` → `source: "bundled", rows: 24833, first: "1927-12-30", last: "2026-11-10", gap_count: 1,
worst_gap_days: 12, basis: "price", currency: "USD", last_refresh_at: "2026-11-12T17:13:12Z",
last_refresh_status: "ok", flags: ["long_gap","price_only"]`. `settings.json` supplies the two rules
the flags are judged against (`gap_tolerance_days: 2`, `refresh_ttl_hours: 24`).

So the tab reads `market.health`, `market.flags` and the already-wrapped `settings()`. **`/api/health`
is deliberately not wired in this phase**: it is the process-level report behind the rail's dots and
the "'data as of' date", both of which phase 6 already renders.

### 2.4 The Overview tab has no pace read, and `pace()` has no caller

The description's Overview is "headline stats, the pace read with its 'why', and the main chart".
`OverviewTab` has the chart and an 8-line readout and **nothing else**; a grep for `pace(` across
`frontend/src` finds only the client definition. `PaceResponse`'s `RuleInputOut` is documented as
carrying exactly "the seven fields phase 7 needs to explain a band without re-deriving it", and the
`pace`/`urgency` band explanations and all six rule-input explanations are already written in
`entries.ts`. Definition-of-done item 6 ("a complete 'why' breakdown") is therefore one panel away,
not one endpoint away.

### 2.5 The Statistics tab's "rolling windows" are numbers, not a series

`return_statistics` returns each `rolling_return_<n>y` as the **latest** value of its rolling series
("the trailing n-year return as of the last observation, which is what 'the rolling 1-year return'
means on a dashboard"), and `StatsResponse` carries only those scalars. No route returns a rolling
*series*, and adding one is not in this phase. So the tab can honestly show: the 18 statistics, the
four rolling-return numbers, and a **distribution** it computes from the returned `values` — that
last one being a display of the series' own observations, not a statistic, which is the same footing
as the chart's own moving average. §8 Q2 records the alternative.

### 2.6 A one-line measurement that bounds the backtest tab

`BacktestResponse` carries `dates`, `rule_values` and `baseline_values` as three parallel arrays —
"a third of the payload for the same information" over a full 24 833-point history. The tab must
therefore state the window it ran on and default to something sane rather than silently posting the
whole history on every keystroke: the request is a `POST`, so a reload cannot replay it, and the
response is not cacheable by URL. The plan's fixtures are recorded with `start=2015-01-01` for that
reason and the full-history size is measured by hand in §6.2 rather than assumed.

### 2.7 No view field is added, so the cross-language pin is untouched

Phase 7 introduces **no** thirteenth `ViewState` field. `view_contract.json` and
`test_frontend_view_contract.py` therefore need no edit — and that is worth stating, because the
backtest's `start`/`lump_sum_date`/amounts are *questions about money*, not ways of looking at a
series, so they stay in tab-local state rather than in the URL. The trade-off is real and accepted: a
reload loses the backtest's own dates, which is honest for a `POST` that could never be deep-linked.

## 3. Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | **A `GET /api/markets/{market_id}/peaks` route** reusing `peaks.py`, with `compose_curve` promoted from `_compose_curve` | §2.1. One implementation of the calendar-window rule; the description's "all computed server-side" |
| D2 | **`PEAK_WINDOW_YEARS = 1` is a module constant**, not a query parameter and not a view field | §2.1. A number that changes the payload must be in the cache key or the key is wrong; `both` is the opposite case and its precedent does not transfer |
| D3 | **`request()` in `client.ts` gains `{method?, body?}`** rather than a second `post()` wrapper | §2.2. One fetch path, one refusal parser, one place a key cannot appear |
| D4 | **The view-ownership pattern is extracted, not copied.** `screens/useView.ts` owns the `ViewState`, the URL mirror, the per-slot `Slot<T>`, and the drag debounce; `screens/episodeSelection.ts` owns `episodesFor`/`episodesQueryView` | `OverviewTab` gets 568 → ~350 lines and its 25 tests stay green, which *is* the extraction's proof. Four copies of a fetch-effect with an `ignore` flag is four places for a dependency list to go incomplete |
| D5 | **Each tab gets the URL-forwarded `search` and writes back with `replace`** | `TabStrip` already forwards it; a row click that zooms must not push a history entry per row, and Back must not undo a control |
| D6 | **The Data & quality tab reads `market.health`, never `/api/health`** | §2.3. No new endpoint, and the per-market question is the one the tab asks |
| D7 | **Money gets its own formatter**, `format/money.ts`, taking the series' currency | `level()` prints `1234.5` — correct for an index, wrong for a portfolio value, and a `$` on a DAX backtest is a fabricated unit |
| D8 | **The backtest summary gets a total unit table**, `format/backtest.ts`: 6 money, 6 fraction, 1 count | The same reasoning as `format/statistics.ts` — a number with no unit is not a fact, and `rule_moves: 37` is not `37%` |
| D9 | **The glossary gains one family, `backtest:<13 fields>`**; the episode and peak table columns reuse the existing `stat:*` ids | The backtest's numbers are the ones that read as advice, so they get the three-section explanation the requirement demands (and `FRAMING.IN_SAMPLE`). An episode's depth *is* `deepest_drawdown` and its underwater span *is* `longest_underwater`; new ids would be the same prose twice |
| D10 | **The backtest terms are editable in the tab**, seeded from `/api/settings`' `backtest` block | The description says the assumptions are "configurable and always printed with the results"; phase 8 owns *persisting* defaults, not running one |
| D11 | **A separate `charts/Histogram.tsx` registers `BarChart` itself** | `MarketChart.tsx` registers six ECharts modules and none is a bar. Adding `BarChart` to the shared mount for one panel would pull it into every chart; a self-registering component keeps the bundle claim in §2.1 of phase 6's plan true for the main chart |
| D12 | **Every tab short-circuits `measure: 'yield'` and `health === null`** exactly as `OverviewTab`'s `hasNothing` does | `tnx` is 409 on all three analysis routes, and a never-ingested market has no rows to answer with. Requesting either manufactures refusals out of an honest absence (`NOT_STORED`, `YIELD_NOT_CHARTED` are the existing sentences to reuse) |

## Milestones

Nine milestones. Every build turn runs `make typecheck`, `make lint` and `make test`; the tier named
below is the one that *proves* the milestone, so it is the gate a reviewer reads first. `test` runs
vitest and pytest and does **not** run lint, which is why lint is stated separately rather than
assumed.

### 1. The peaks payload: the analysis layer's peak table reaches the API

Adds `GET /api/markets/{market_id}/peaks` returning the all-time high (value, date, `age_days`, `age_sessions`) and the peak/trough rows (`window_start`, `window_end`, `high`, `high_date`, `low`, `low_date`) for a documented one-year window, mapped straight from `peaks.all_time_high` and `peaks.peak_trough_table` through three new `FiniteFloat`-typed response models; promotes `series._compose_curve` to `compose_curve` so the route reuses the pipeline's five-step adjustment order instead of restating it; registers the router; and adds the twentieth row to `DECLARED_ROUTES` with `DECLARED_ROUTE_COUNT` bumped and the count test renamed.

**Files:** backend/app/api/peaks.py, backend/app/api/schemas.py, backend/app/api/series.py, backend/app/main.py, backend/tests/test_api_contracts.py, backend/tests/test_api_peaks.py

**Tier:** test

### 2. The API client grows a body, and carries the backtest and the peaks

Extends `client.ts`'s internal `request` to take `{method, body}` so a JSON `POST` is possible without a second fetch path, and adds `backtest(marketId, view, request)` and `peaks(marketId, view)` beside the existing six; adds the mirrored types `BacktestMode`, `BacktestRequestIn`, `BacktestAssumptionsOut` reuse, `BacktestSummaryOut` (13 fields), `BacktestResponse`, `PeaksResponse`, `AllTimeHighOut`, `PeakTroughRowOut`; and commits three payloads recorded from the offline ingest — `backtest_contributions_sp500.json` and `backtest_lump_sum_sp500.json` windowed to `start=2015-01-01`, and `peaks_sp500.json` — which every later test reads.

**Files:** frontend/src/api/client.ts, frontend/src/api/types.ts, frontend/src/api/client.test.ts, frontend/src/api/__fixtures__/backtest_contributions_sp500.json, frontend/src/api/__fixtures__/backtest_lump_sum_sp500.json, frontend/src/api/__fixtures__/peaks_sp500.json

**Depends-on:** 1

**Tier:** typecheck

### 3. Money, and the backtest summary's unit table

Adds `format/money.ts` — an amount in a named currency with thousands separators, a fixed digit count and the shared em-dash for `null`, falling back to a plain number rather than throwing when the currency is unfamiliar — and `format/backtest.ts`, the single place that says which of the summary's 13 fields is money, which is a fraction and which is a count (6 / 6 / 1), by the same total-`Record` pattern `format/statistics.ts` established, so no call site decides a unit for itself.

**Files:** frontend/src/format/money.ts, frontend/src/format/backtest.ts, frontend/src/format/money.test.ts, frontend/src/format/backtest.test.ts, frontend/src/format/numbers.ts

**Depends-on:** 2

**Tier:** test

### 4. The view-ownership pattern, extracted so four tabs can share it

Moves the tab's URL mirror, its per-slot fetch effects and its drag debounce out of `OverviewTab` into `screens/useView.ts`, and moves `episodesFor`/`episodesQueryView`/`EpisodeSelection` into `screens/episodeSelection.ts`, then refactors `OverviewTab` onto both with its 25 existing tests unchanged as the proof that the extraction is behaviour-preserving.

**Files:** frontend/src/screens/useView.ts, frontend/src/screens/useView.test.ts, frontend/src/screens/episodeSelection.ts, frontend/src/screens/episodeSelection.test.ts, frontend/src/screens/OverviewTab.tsx, frontend/src/screens/OverviewTab.test.tsx

**Depends-on:** 2

**Tier:** test

### 5. The Overview tab gains the pace read with its "why", and the headline stats

Adds `screens/PacePanel.tsx` — buy pace and sell urgency as band and score, and every `RuleInputOut` as a row of input name, value, threshold, comparison, fired and weight, each with its `Explain` and the `FRAMING.NOT_ADVICE`/`IN_SAMPLE` sentences — and wires it into `OverviewTab` beside the existing chart, along with three headline statistics read from `/stats`; this is the milestone that gives the already-written `pace()` client its first caller.

**Files:** frontend/src/screens/OverviewTab.tsx, frontend/src/screens/OverviewTab.test.tsx, frontend/src/screens/PacePanel.tsx, frontend/src/screens/PacePanel.test.tsx

**Depends-on:** 3, 4

**Tier:** test

### 6. The Peaks & crashes tab: the episode table, the peak list, and rows that zoom

Adds `screens/PeaksTab.tsx` with its own chart and control bar, an `EpisodeTable` carrying peak, trough, recovery-or-"not yet recovered", depth, both durations and total underwater time under both crash definitions with sortable columns, a `PeakTable` carrying the all-time high with its date and age and the one-year peak/trough rows, and the row click that writes that row's dates into the URL's `start`/`end` so the chart zooms to the window it named.

**Files:** frontend/src/screens/PeaksTab.tsx, frontend/src/screens/PeaksTab.test.tsx, frontend/src/screens/EpisodeTable.tsx, frontend/src/screens/PeakTable.tsx

**Depends-on:** 1, 2, 4

**Tier:** test

### 7. The Statistics tab: all eighteen statistics, explained, and the return distribution

Adds `screens/StatisticsTab.tsx` rendering every `Key` in the backend's own order through `formatStatistic` with its `Explain`, an honest note wherever a statistic is `null` ("not measurable on this history" is not zero), the four rolling-return numbers, and a return-distribution histogram computed from `/series`' own values by a pure `charts/histogram.ts` in its own self-registering `charts/Histogram.tsx`.

**Files:** frontend/src/screens/StatisticsTab.tsx, frontend/src/screens/StatisticsTab.test.tsx, frontend/src/charts/histogram.ts, frontend/src/charts/histogram.test.ts, frontend/src/charts/Histogram.tsx

**Depends-on:** 2, 4

**Tier:** test

### 8. The Backtest tab: both modes, both curves, the comparison table and the in-sample label

Adds `screens/BacktestTab.tsx` — a mode switch, the window and amount and date inputs and the six cost terms seeded from `/api/settings`, the `POST` through the new client, the two paired equity curves on one chart via a pure `charts/backtestOption.ts`, the 13-field comparison table through the new unit table, the assumptions block printed beside the result, and the in-sample warning as its own prominent element with the server's refusal sentence rendered verbatim when a run is refused — and adds the glossary's seventh family, `backtest:<13 fields>`, so those numbers are explained like every other.

**Files:** frontend/src/screens/BacktestTab.tsx, frontend/src/screens/BacktestTab.test.tsx, frontend/src/charts/backtestOption.ts, frontend/src/charts/backtestOption.test.ts, frontend/src/glossary/model.ts, frontend/src/glossary/entries.ts, frontend/src/glossary/model.test.ts

**Depends-on:** 2, 3, 4

**Tier:** test

### 9. The Data & quality tab, and the shell routing all five

Adds `screens/DataQualityTab.tsx` — source, rows, first and last observation, gap count and worst gap, adjustment basis, measure, currency, last refresh and its status, and every flag with its severity and its `Explain` — read from `market.health` and `market.flags` with a stated honest panel for a market that never landed, and rewrites `Shell.tsx`'s `TabBody` to route all five tabs, deleting `PlaceholderTab` and replacing the four "Phase 7 builds it." assertions in `Shell.test.tsx` with one case per tab that renders it for all 21 fixture markets.

**Files:** frontend/src/screens/DataQualityTab.tsx, frontend/src/screens/DataQualityTab.test.tsx, frontend/src/shell/Shell.tsx, frontend/src/shell/Shell.test.tsx, frontend/src/screens/PlaceholderTab.tsx

**Depends-on:** 5, 6, 7, 8

**Tier:** test

## 4. Tests and verification

### 4.1 What each new test module asserts

| File | Asserts |
| --- | --- |
| `backend/tests/test_api_peaks.py` | `/peaks` for `sp500` returns the same all-time high as `peaks.all_time_high` over the stored series (value, date and both ages), by value rather than by position; the tallies agree with `peak_trough_table`; every row's `high >= low`, both dates fall inside `window_start..window_end`, and rows arrive oldest first; a two-point series returns an empty table rather than a partial maximum; `tnx` is a 409 and an unknown slug a 404 naming the registry's ids; `make offline-ingest`'s data answers in under a generous cap so a regression towards a per-row rescan is caught |
| `backend/tests/test_api_contracts.py` (updated) | `DECLARED_ROUTE_COUNT == 20`, the table still has no duplicates, and the app and the table still agree in **both** directions — the twenty-first route fails here, not in review |
| `client.test.ts` (extended) | `backtest` posts to `/api/markets/{id}/backtest` with `Content-Type: application/json` and the body the tab built, and a view's non-default fields ride the query string; a `422` whose `detail` is a string becomes a `refusal` carrying the analysis layer's sentence; a `422` whose `detail` is the pydantic array keeps its `loc`; `peaks` requests `…/peaks` with the view's query and no body; a `409` on `peaks` for `tnx` is a refusal and not an `unexpected`; nothing outside `client.ts` calls `fetch` |
| `money.test.ts` | `1234.5` USD is `$1,234.50`; a DAX amount is not printed with `$`; `null` is the em-dash and never `0`; `0` is `0` and not the em-dash; an unknown currency code falls back to a plain number instead of throwing; negative amounts keep their sign |
| `backtest.test.ts` | all 13 summary fields resolve to a formatter; exactly 6 are money, 6 fractions and 1 a count; `rule_moves: 37` renders as `37` and not `37%`; `time_in_market: 0.62` renders as `62%`; a missing field is a compile error through the record's type |
| `useView.test.ts` | `DEFAULT_VIEW` produces an empty query; a change writes `?…` through `replace` and a second identical change is a no-op (no history storm); a rejected request leaves the previous `data` in place while a **refusal** clears it; a drag emits once after `DRAG_DEBOUNCE_MS` and not per event; unmounting mid-request does not `setState` |
| `episodeSelection.test.ts` | `both=true` payloads select the table matching the current `crash` and the `alternate` when it does not, with the two definitions' thresholds kept apart; a payload without `alternate` yields an **empty** list rather than the other definition's rows under a borrowed label |
| `PacePanel.test.tsx` | the pace and urgency bands render with their scores; every one of the seven `RuleInputOut` fields is on screen for each input; an unfired input is distinguishable from an unmeasurable one (`fired: false` with `known: false`); each band and input carries its `Explain`; the not-advice and in-sample sentences are present; a `band: null` read says "not measurable" instead of showing a fabricated band |
| `PeaksTab.test.tsx` | the episode table renders one row per episode with depth, both dates, both durations and recovery status; **flipping the crash definition swaps the table** without re-requesting, and a changed threshold does re-request; **clicking a row sets the URL's `start`/`end` to that episode's peak and recovery-or-last dates and the drawn `dataZoom` follows**; an unrecovered episode zooms to the last observation rather than nowhere; the peak list shows the all-time high's date and age; sorting a column reorders rows without re-fetching; a `tnx` route requests nothing and says why |
| `StatisticsTab.test.tsx` | all 18 statistics render, in `KEYS` order, each with its label and its `Explain`; a `null` statistic renders the em-dash with the not-measurable note and not `0%`; the four rolling-return numbers match the fixture's `statistics` values; changing the window re-requests and changes the numbers; the histogram's bin counts sum to the number of finite observations the series returned |
| `histogram.test.ts` | hand-built values give hand-computed bins; `null` observations are excluded and never counted as a bin at zero; an empty series yields no bins rather than a division by zero; one distinct value yields one bin; bin edges are ordered and cover every finite value |
| `BacktestTab.test.tsx` | the terms inputs are seeded from `/api/settings`' `backtest` block; switching mode changes which date input appears and which body field is sent; each of the six cost terms changes the request body; a successful run draws **two** line series and renders the 13-field table; **`in_sample: true` and the assumptions block are both on screen**; a lump sum with no date renders the server's 422 sentence verbatim and no table; a non-zero `tax_rate` renders the server's own explanation of why no tax is modelled; a `tnx` route posts nothing |
| `backtestOption.test.ts` | two series named for the rule and the baseline, on a time axis, with the two colours distinguished; both arrays are plotted in `dates` order; a `null` in either curve breaks that line rather than bridging it; no `markArea` and no overlay series are emitted |
| `model.test.ts` (updated) | 70 ids and no duplicates; the new `backtest:` family is total over its 13 fields; every `Explanation` still has all three non-empty sections |
| `DataQualityTab.test.tsx` | source, rows, both span ends, gap count, worst gap, basis, currency, refresh timestamp and status all render from `market.health`; every flag in `market.flags` renders with its severity and its `Explain`; a market with `health: null` states that nothing was ingested and still shows its top-level flags, rather than rendering a table of em-dashes; a `long_gap` flag is visually distinguished from `price_only` |
| `Shell.test.tsx` (updated) | each of the five tabs renders its own panel and no longer says "Phase 7 builds it."; **every one of the 21 fixture markets renders every tab** without throwing, with `tnx` and any never-landed row showing the honest short-circuit; the tab strip still marks the current tab and still forwards the query string; the not-advice footer survives |

Three of these carry more weight than the rest:

- **The row-click zoom in `PeaksTab.test.tsx`** is the phase's exit condition in one assertion
  ("episode rows that zoom the chart"). The chain is URL → `useView` → `buildOption` → `dataZoom`,
  and asserting the drawn `dataZoom` rather than the click is what proves the chain is connected.
- **The in-sample label in `BacktestTab.test.tsx`** is the framing rule. `in_sample` is
  non-nullable on the wire precisely so a client cannot drop it; the test is what makes that
  guarantee about the screen rather than about the model.
- **Every-market × every-tab in `Shell.test.tsx`** is the phase's own end condition ("complete for
  every curated market") reduced to something a machine checks, and it is where a tab that forgets
  the `yield` short-circuit fails.

### 4.2 Phase acceptance — the definition of done for phase 7

Run in this order:

1. `make typecheck` → **exit 0**, no new errors above the 86-file baseline.
2. `make lint` → exit 0, `--deny-warnings` on the frontend, `ruff check` and `ruff format --check`
   clean.
3. `make test` → exit 0, **above 1521 passed / 2 skipped** on the backend and **above 412** on the
   frontend, with the same two still skipped and no new skip. Every frontend test is offline:
   `fetch` is stubbed from the committed fixtures.
4. `make build` → exit 0, `frontend/dist` exists, so `test_static.py`'s `needs_build` tests **run**.
5. `make offline-ingest` then `make run`; open `http://127.0.0.1:8000`. **The phase's transcript, by
   hand, tab by tab:**
   - *Overview* on `S&P 500` → headline stats, the pace read with its band, its score and a row per
     rule input showing value, threshold and whether it fired, and the not-advice sentence.
   - *Peaks & crashes* → the episode table lists 1929-09-16 → 1932-06-01 → 1954-09-22 with ≈ −86 %
     depth and both durations; **click that row and the chart hugs 1929–1954**; flip the crash
     definition to volatility and the table changes; move the threshold slider and rows appear and
     disappear.
   - *Statistics* → eighteen numbers, each with its "?", `percentile` reading `99.7%` and
     `longest_underwater` reading a day count; narrow the window to 2015+ and the numbers change.
   - *Backtest* → contributions mode draws two curves and the comparison table; set monthly $200 → a
     different final value; switch to lump sum, pick a date, run; **the in-sample warning and the
     assumptions block are both visible**; set `tax_rate` to 1 % and the app prints the server's
     sentence explaining why no tax is modelled.
   - *Data & quality* → `bundled`, 24 833 rows, 1927-12-30 → 2026-11-10, 1 gap with a 12-day worst,
     price basis, and `long_gap` and `price_only` each explained.
   - Click `tnx` (the yield) and walk all five tabs → each says why there is nothing to analyse,
     with no chart, no table of em-dashes and no console error.
   - Click a never-landed market, if one exists → `NOT_STORED`, and its top-level flags still show.
6. Reload on each deep link (`/markets/gold/statistics`, `/markets/gold/backtest`, …) → the shell
   loads, the tab is selected and the market is right.
7. `make test` again with the network unavailable → passes.

Step 5's peaks line — click the 1929 row → the chart hugs 1929–1954 — is the one a reviewer should
check most carefully: it is the only place in the phase where a table drives the chart.

### 4.3 Gate integrity check

Per the house habit, prove each tier can fail. Inject and revert:

- a signature change left half-applied in `peaks.py` → must fail `typecheck` (mypy over
  `backend/app`);
- a route served without a row in `DECLARED_ROUTES` → must fail
  `test_every_declared_route_exists_and_every_route_is_declared`;
- `PEAK_WINDOW_YEARS` moved into a query parameter outside the cache key → must fail
  `test_api_peaks.py`'s two-window comparison;
- `rule_moves` formatted as a fraction → must fail `backtest.test.ts`;
- `money()` printing `$` for a EUR series → must fail `money.test.ts`;
- the backtest's `in_sample` element removed from the tab → must fail `BacktestTab.test.tsx`;
- the episode table's row click made a no-op → must fail `PeaksTab.test.tsx`'s `dataZoom`
  assertion;
- `episodesFor` returning the primary table when the view names the other definition → must fail
  `episodeSelection.test.ts`;
- `hasNothing` dropped from a tab → must fail the every-market × every-tab case on `tnx`;
- `PlaceholderTab` left imported but unrouted → must fail `typecheck` on `noUnusedLocals`.

## 5. Risks and edge cases

**R1 — the peaks route is an API change inside a frontend phase, and it edits a pinned contract.**
The route table and `DECLARED_ROUTE_COUNT` are the phase-5 contract; touching them is legitimate
(the test exists to force the edit) but it is the one place a reviewer must look twice. If the
person prefers no backend work, §8 Q1's client-side alternative is the fallback, at the cost of a
second calendar-window implementation.

**R2 — `compose_curve` is a rename of a private function that carries a documented hazard.**
`series.py` restates `run_analyze`'s five-step order and mitigates it with a test that compares the
curve's own endpoints against `first_level`/`last_level` across a view matrix. Promoting it for a
second caller does not weaken that test, but `/peaks` must go through it rather than re-composing,
and `test_api_peaks.py` must cross-check the high against `all_time_high` so a divergent order fails
loudly rather than by producing a plausible peak.

**R3 — a `years` outside the cache key would be a silent wrong answer, not a slow one.** D2's
constant is the mitigation. If a later phase wants a tunable window it must become a view field and
pay the `view_contract.json` edit, not a route parameter.

**R4 — the backtest response is large and un-cacheable by URL.** Three parallel arrays over the full
history is the largest payload in the app, on a `POST`, recomputed per run. The tab must state the
window it ran on, default to a window rather than the whole history, and not re-post on every
keystroke: fire on an explicit Run, not on each input change. §6.2 measures the real size; if it is
unacceptable, a windowed default is the lever, not a server change.

**R5 — the Statistics tab's "rolling windows" cannot be a rolling series.** §2.5 and §8 Q2. The plan
ships the four latest values plus a distribution; promising a rolling-series chart would be
promising an endpoint that does not exist.

**R6 — `tnx` and never-landed markets across five tabs.** Every analysis route answers a yield with
a 409 and a never-ingested series with a 409 too, so a tab that forgets the short-circuit renders up
to three refusals for a market that is behaving correctly. D12 and the every-market × every-tab test
are the mitigation, and `NOT_STORED`/`YIELD_NOT_CHARTED` are the sentences to reuse rather than
paraphrase.

**R7 — one `ViewState` shared across five tabs means one place to break the URL.** `TabStrip`
forwards `search` verbatim; a tab that writes its own query string without going through `useView`
would drop the others' fields. The hook is the single writer, and `useView.test.ts`'s
"second identical change is a no-op" case is what stops a `replace` storm.

**R8 — deleting `PlaceholderTab` breaks four passing tests, on purpose.** `Shell.test.tsx` lines
~569–583 assert "Phase 7 builds it."; replacing them is part of milestone 9, not cleanup after it. A
milestone that deletes the module and leaves the assertions fails with a clear message, which is the
right order.

**R9 — `Intl` currency formatting depends on the ICU the runtime ships.** Node 24 in this tree has
full `Intl`, and phase 6 probed it present, but `money.test.ts` should assert a small, fixed set of
outputs rather than a sweep, so a future runtime with a smaller ICU fails one readable test instead
of dozens.

**R10 — the strictest compiler settings in the repo.** `verbatimModuleSyntax` (`import type` for
every type-only import), `noUnusedLocals`/`noUnusedParameters`, `noUncheckedSideEffectImports` and
`--deny-warnings` mean an unused `Explain` prop or a stray import is a tier failure, not a warning.
Four new screens in one phase is where that volume of type-only imports accumulates.

**R11 — `Explain`'s `onGlossary` is required and the glossary page is phase 8's.** Every new call
site passes the same documented no-op, following `OverviewTab`'s seam. A silent
`() => undefined` inline per file would be four places to update in phase 8; one shared constant is
the shape to keep.

**R12 — fixtures are the only thing between these tests and the server.** Three new payloads are
recorded once from the offline ingest and committed. If a later phase changes `BacktestResponse`'s
shape the fixtures go stale silently while the frontend tests keep passing against yesterday's
world. `test_api_contracts.py` pins the *routes*, and nothing pins the *response* shapes; that gap is
pre-existing (phase 6's §9 Q4) and this phase does not widen it further than three files.

## 6. Open questions that need a decision

**Q1 — the peak list: a backend `/peaks` route (recommended) or a client-side derivation?**
§2.1 lays out both. The route reuses the one tested implementation of a calendar-window rule the
analysis layer went out of its way to share, and matches "all computed server-side and cached"; it
costs a new route, a contract-table edit and one private-to-public rename. The client-side version
touches no backend file and can be pinned only at the all-time high, not across the per-year rows.
**Recommend the route**, and if the answer is "no backend work in this phase", the plan's milestone 1
becomes a pure `screens/peakTable.ts` with the same tests minus the route contract, and milestone 6
loses its dependency on 1.

**Q2 — the Statistics tab's "rolling windows": numbers only (recommended) or a rolling series?**
No endpoint returns a rolling return/volatility *series*; `/stats` carries each as its latest value
only. **Recommend** the four latest values plus a return distribution computed from `/series` — real,
explainable, and honest about being a picture of the observations — and record a rolling-series chart
as out of scope rather than promising it.

**Q3 — are the rule thresholds editable from the Overview tab in this phase?**
Definition-of-done item 6 wants thresholds "editable, persist across restart, and reset to defaults",
and `PUT /api/settings/thresholds` plus `POST …/reset` exist. But the settings screen is phase 8's,
and phase 7's end condition is "all five tabs complete". **Recommend read-only in phase 7**: the pace
panel *shows* each threshold, its current value and the source scope, and editing lands with the rest
of settings in phase 8 — with DoD 6 then demonstrable at phase 8 rather than here. If the person
wants the edit surface now, it is a small addition to milestone 5 (three inputs and a reset button
against the two existing routes) and phase 8 inherits a smaller screen.

**Q4 — do the backtest's 13 numbers get their own glossary family?**
D9 says yes (13 new entries, the count test moves 57 → 70) because those numbers are the ones that
read as advice. The cheaper alternative is reusing `stat:deepest_drawdown` where it fits and leaving
`final_value`/`rule_moves`/`time_in_market` unexplained, which would be the first statistics in the
app without an explanation. **Recommend the new family.**

**Q5 — should the backtest's own dates and amounts be shareable in the URL?**
They are not view fields (§2.7), so today they live in tab-local state and a reload loses them. The
alternative is a second, backtest-specific query namespace (`?bt_mode=…&bt_start=…`), which
`toQuery` would have to learn and `view_contract.json` would not cover. **Recommend local state** for
this phase and a note in `README.md` when phase 9 writes it.
