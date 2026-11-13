# Phase 8 Implementation Plan — Compare, settings, add-market and glossary

## 1. Where the repository actually is

Verified on this tree at `15a8126` (`Build milestone 9 of phase 7: The Data & quality tab, and the
shell routing all five`), after `make setup` from the committed lockfiles.

| Command | Result |
| --- | --- |
| `make typecheck` | **exit 0** — `Success: no issues found in 88 source files` (frontend `tsc -b --noEmit`, then mypy over `app tests`) |
| `make test` | **exit 0** — backend **1540 passed, 2 skipped** in 219.52 s; frontend **650 passed across 25 files** in 24.82 s |
| `make lint` | not re-run in this planning pass; phase 7's last milestone left it at `0 warnings and 0 errors` and this phase must keep it there |

The 2 skips are `test_static.py`'s `needs_build` tests, which run once `make build` has produced
`frontend/dist`. Phase 8 must not change that count.

### 1.1 What already exists and is reused unchanged

| Path | What it gives phase 8 |
| --- | --- |
| `backend/app/analysis/correlation.py` (554 lines) | `align(series_by_id)` → `AlignedSeries` (shared index, `paired_count`, `overlap_warnings()`, `incomplete_warnings()`); `correlation_matrix(panel, *, window=(start, end))` → symmetric frame with `NaN` for unmeasurable pairs; `crash_timeline(series_by_id, *, view)` → `CrashTimeline{start, end, entries, warnings}` with `TimelineEntry{series_id, episode}`; `episodes_for(series, *, view)`; `MIN_OVERLAP_OBSERVATIONS = 30`. **All unit-tested in `test_analysis_correlation.py`, and no API module imports any of it** |
| `backend/app/api/series.py`'s `compose_curve(meta, observations, view)` (line 147) | The pipeline's five-step adjustment order, public since phase 7 so `/peaks` could reuse it. The compare overlay's per-market curve is this function, not a second composition |
| `backend/app/api/refresh.py` (869 lines) | `RefreshRunner`, `start_refresh` (`POST /api/refresh`, 202 `RefreshStartedOut{run_id, status}`), `RefreshIn{full, force, only, offline, max_seconds}`, `_refuse_unknown_only` (400 naming the registry's ids), and the three polling routes `GET /api/refresh/{run_id}`, `/latest`, `/{run_id}/events` — **none used by the frontend today** |
| `backend/app/ingest/refresh.py`'s `walk_priority(entry, sources, *, start, end)` and `_report_failure` | The one fetch walk and the one failure record. `_report_failure` gives a never-landed series `unverified` + `all_sources_failed` and no health row — which is exactly the "flagged, never silently dropped" outcome the add flow needs |
| `backend/app/ingest/registry.py` | `Registry` / `RegistryEntry` (frozen), `load_registry(path=None)`, `seed_series(conn, registry)`, and the whole validation vocabulary: `ID_PATTERN`, `ASSET_CLASSES`, `MEASURES`, `BASES`, `CLASSES_WITHOUT_MIN_YEARS`, `SYMBOL_FREE_SOURCES`, `KNOWN_KEYS`, and the private `_validate_entry` / `_validate_series` / `_as_symbols` / `_as_priority` / `_as_min_years` |
| `backend/app/api/markets.py` (165 lines) | `list_markets` / `get_market` built on `collect_health`, which iterates `registry.entries` — so **the registry, not the `series` table, decides what the app lists** |
| `backend/app/api/settings.py` (449 lines) | `GET /api/settings`, `PUT /api/settings/thresholds`, `POST /api/settings/thresholds/reset`, `market_scope`, `write_connection`, and the validate-then-persist order that refuses a bad threshold set before any row lands |
| `backend/app/api/keys.py` (409 lines) | `GET`/`POST /api/settings/keys`, `POST /api/settings/keys/{provider}/test`, `DELETE /api/settings/keys/{provider}` (204) — masked end to end |
| `backend/app/db.py` (226 lines) | `SCHEMA_VERSION = 3`, `SCHEMA_V1/V2/V3`, `_migrate(conn, from_version)` with one guarded block per version, `transaction()`. Adding a version is a block plus a constant, by design |
| `backend/app/ingest/store.py` (591 lines) | `upsert_series`, `upsert_observations`, `read_health`, `save_health`, `replace_flags`, `read_rule_thresholds`, `upsert_rule_threshold`, `reset_rule_thresholds` |
| `frontend/src/screens/` | Five live tabs, `PacePanel`, `EpisodeTable`, `PeakTable`, `useView` (`useView`, `useSlot`, `loadEpisodesBoth`, `useCrashDefault`, `useWindowChange`, `problemLookup`, `refusalOf`) — every pattern phase 8's new screens inherit |
| `frontend/src/charts/` | `option.ts` (`MarketChartOption`, `MarketSeries`, `buildOption`, `movingAverage`), `MarketChart.tsx` (props `{option, label, onWindowChange, width?, height?}`), `backtestOption.ts` (a two-line option built on the same type), `histogram.ts` + `Histogram.tsx` |
| `frontend/src/glossary/` | `model.ts` with `Explanation{title, what, highLow, caveat, seeAlso?}`, `ExplanationId` = 7 namespaces, `GLOSSARY_IDS`, `buildGlossary`; `entries.ts` (719 lines) with all **70** entries filled; `model.test.ts` (428 lines) asserting 70 ids, no duplicates and a total record per family |
| `frontend/src/shell/` | `Shell.tsx` (264), `router.ts` (192) with `TABS`, `TAB_LABELS`, `Route`, `parseRoute`, `href`, `navigate`, `useRoute`, `isPlainLeftClick`; `LeftRail.tsx` (474); `TabStrip.tsx` |
| `frontend/src/api/` | `client.ts` (350) with 8 functions and one internal `request`; `types.ts` (780); 10 recorded fixtures |
| `.agent/checks.json` | `typecheck`, `lint`, `test` → `make typecheck`, `make lint`, `make test` |

## 2. What the probes showed: nine gaps that shape this plan

Each claim was checked against this checkout. The ones that change the design are marked
**decisive**.

### 2.1 **The Compare view has no data source at all. Decisive.**

The description asks the Compare view for "the overlay, correlation table and crash timeline", and
the Analysis layer for "Cross-market view ... a correlation table over the chosen window, and a
combined crash timeline ... The cheapest genuinely useful insight here". The analysis half is
written and tested (`align`, `correlation_matrix`, `crash_timeline`). A grep across `backend/app/api/`
finds **no import of `app.analysis.correlation`**; there is no schema, no route, no client function,
and no fixture. This is a phase-5 gap (its D14 says so in as many words) that phase 8 cannot finish
its screen without.

Two mechanical consequences:

- The route table in `backend/tests/test_api_contracts.py` gains a row and `DECLARED_ROUTE_COUNT`
  goes **20 → 21**. Its test is named `test_the_declared_table_is_twenty_distinct_routes` and the
  name must change with the number or the suite starts lying. That test's docstring calls itself
  "the phase's exit condition made mechanical": an app route the table omits "is a route that
  shipped without a contract test".
- **The compare route cannot use `cached_analyze`.** That cache's key is
  `(series_id, view, thresholds, backtest, fingerprint)` — one series — and
  `AnalysisCache.invalidate(series_id)` is per series. A multi-series answer has no key in that
  shape, and inventing a second key type is a cache redesign no milestone here owns. So `/compare`
  composes its series directly and is **uncached**, which must be stated in the payload's docstring
  and measured (§5 R3), not discovered later.

The market list is **not** a view field. Adding a thirteenth `SeriesView` field would break
`view_contract.json` and `test_frontend_view_contract.py` for something that is not a way of looking
at a series, and `cached_analyze`'s key is the view — the phase 7 plan's own D2 reasoning. So the
compare market list is a separate query parameter, exactly as `both=true` is.

### 2.2 **There is no write path for a market, and the registry is a tracked file. Decisive.**

Nothing in `backend/` adds a market. `create_app` does `application.state.registry =
load_registry()` once; `Registry` is a frozen dataclass; there is no `add`/`save`/`append` anywhere;
`app/data/registry.yaml` is a **tracked** file with 21 hand-written entries and a header explaining
its own traps; and every listing route iterates `registry.entries`, so a row inserted into the
`series` table alone would appear **nowhere**.

That last fact is the decisive one: `store.upsert_series` already exists and is idempotent, but the
`series` table is not what the app lists from. Whatever persists a user-added market has to end up
**inside a `Registry` the app is holding**, which means both a store and a reload.

Writing `registry.yaml` from a UI action is refused: it is tracked, so adding a market would dirty
the worktree at runtime, a second add would interleave with a `git` operation on the same file, and
the file's own hand-maintained comments and column alignment would not survive a programmatic
append. The DB is where this app's state already lives (`data/` is gitignored;
`rule_threshold` and `provider_key` are both stored state with their own schema version). Hence §3
D2: **schema version 4**, one block, two tables.

### 2.3 **The settings screen's writes are half-built, and phase 7 handed this phase the missing half.**

| Settings section the description names | Route today | Writable from the browser? |
| --- | --- | --- |
| Free API keys (add, test, remove, masked) | `POST`/`GET /api/settings/keys`, `POST …/{provider}/test`, `DELETE …/{provider}` | **Routes exist; the client cannot send them** (§2.4) |
| Rule threshold defaults | `PUT /api/settings/thresholds`, `POST …/thresholds/reset` | **Routes exist; the client cannot send them** |
| Refresh policy | read on `SettingsResponse.refresh` | **No route.** The five fields are `app.config.Settings`, read from the environment |
| Per-asset-class crash defaults + `volatility_k` | read on `SettingsResponse.crash_defaults` | **No route.** The values are `app.analysis.episodes`' own constants |
| Source priority | read per market on `MarketRow.priority` | **No route.** Phase 5's D13 records that re-prioritising is "a registry edit with its own validation and its own phase" |
| Backtest assumptions | read on `SettingsResponse.backtest` | **No route.** Phase 7's **D10** says the terms are editable in the tab "seeded from `/api/settings`' `backtest` block" and that "phase 8 owns *persisting* defaults, not running one" |

So two sections are genuinely this phase's to build (**thresholds** and **backtest defaults**), one is
a client gap (**keys**), and three are display-only unless the person asks otherwise (§8 Q3). The
plan shows them read-only and names the file or environment variable that owns each, which is
honest; a screen that rendered an editable box with no route behind it would be worse.

### 2.4 **The client can only GET, or POST one JSON body. Decisive for four routes.**

`client.ts`'s `request<T>(path, query, post?: JsonPost)` takes
`JsonPost = {method: 'POST', body: unknown}`. There is no `PUT` and no `DELETE`, so
`PUT /api/settings/thresholds`, `POST /api/settings/thresholds/reset`,
`DELETE /api/settings/keys/{provider}` (which answers **204, no body**) and `PUT /api/settings/backtest`
are unreachable from the browser today. The module's own header says "Nothing outside this file calls
`fetch`", so extending that one function is the correct seam and a second fetch path is exactly the
drift it exists to prevent.

The 204 is the sharp edge: the current parser does `await response.json()` on every 2xx and reports a
non-JSON body as `unexpected`. A `DELETE` that answers 204 would therefore be a permanent "the
response body was not JSON" error. The write shape has to say "no body is expected" rather than
leave the parser to guess.

### 2.5 **The glossary page does not exist, so "Open in glossary" is inert today.**

`components/Explain.tsx` requires `onGlossary` (its decision 4: "making the callback required means
no shipped popover can carry a dead link"), and **all five screens pass the same documented no-op** —
`OverviewTab.tsx:277`, `PeaksTab.tsx:148`, `StatisticsTab.tsx:253`, `BacktestTab.tsx:301`,
`DataQualityTab.tsx:246`, each `useCallback((_id: ExplanationId) => {}, [])`. The button labelled
"Open in glossary" and every `seeAlso` cross-reference therefore do nothing. Requirement 9 in the
description ("the glossary covers them all; a first-time reader can understand an *Overview* screen
unaided") is not met until they go somewhere.

The content already exists: 70 entries, total over 7 families. Phase 8 adds **the page**, not the
prose.

### 2.6 **Three client-side routes are unreachable, and two tests assert they stay that way.**

`parseRoute` accepts `['markets', id, tab]` only; `/settings`, `/glossary` and `/compare` all return
`{kind: 'unknown'}`. Two tests pin that deliberately, each with a comment naming this phase:
`router.test.ts` — "The forward-compatibility assertion: phase 8 adds /settings and /glossary" — and
`Shell.test.tsx`, which renders `/settings` and asserts `notFoundMessage('/settings')`. Both must be
**rewritten to assert the new routing**, not deleted.

The **server** needs no change: the SPA catch-all in `main.py` serves `index.html` for any non-`/api`
path, and `/settings`, `/glossary`, `/compare` and `/settings/` all answer `200 text/html` from a
built `dist` (verified with a throwaway dist and `TestClient`). `test_static.py` pins only
`/markets/btc` and `/markets/btc/overview`, so it needs no edit either.

Also: `TabStrip` renders for market routes only. The three new pages must not show a market tab
strip, but the rail is the app's navigation and stays.

### 2.7 **The rail has no "add market" entry point**

The description's left-rail line ends "an 'add market' entry point". `LeftRail` renders one `<a>` per
market, a health dot, a pace cell and a sparkline, and nothing else. Phase 7 did not add one because
there was nothing to add a market *to*.

### 2.8 The overlay has no legend, and that is a real limit to state

`MarketChartOption`'s shape is `{useUTC, tooltip, color, xAxis, yAxis, dataZoom, series}` — there is
**no `legend`**. The backtest's two curves already live with this (their names reach the tooltip and
the table). A compare overlay of three or four normalized markets on lines that are only
distinguishable in a tooltip is a genuine readability shortfall, and the honest answers are a
separate key rendered beside the chart rather than a second chart component. §5 R5 records it.

### 2.9 `/api/health` and the four refresh routes finally get a consumer, and no new progress machinery is needed

`POST /api/refresh` answers 202 with a `run_id`; `GET /api/refresh/{run_id}` and `/latest` return
`RefreshSnapshotOut{run_id, status, mode, started_at, finished_at, total, ok, failed, skipped,
series[], summary}`. None of it is used by any screen. The add-market flow is its first consumer:
adding a market needs exactly one scoped run (`only=<slug>`) and a status to poll, both of which
exist and are tested. That is the whole reason §3 D4 hands the fetch to the refresh runner instead of
writing a second fetch path.

## 3. Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | **One `GET /api/compare` route, carrying the overlay, the correlation matrix with its paired count and warnings, and the crash timeline** | §2.1. One registry walk, one payload, one contract test. Three routes would read the same observations three times, and the description's Analysis layer says "all computed server-side and cached" |
| D2 | **Schema version 4 adds exactly two tables, `user_series` and `app_setting`** | §2.2 and §2.3. A user-added market must survive a restart, and `registry.yaml` is tracked so a UI write to it would dirty the worktree. `app_setting` is where the backtest defaults phase 7's D10 assigned to this phase live. One version bump, two tables, following `SCHEMA_V3`'s shape |
| D3 | **A user-added market is merged into the `Registry` at load and after every add; `app.state.registry` is replaced, never mutated** | §2.2: every listing route iterates `registry.entries`. `get_registry` reads `request.app.state.registry` per request, so replacing the attribute is enough and no route changes. The frozen `Registry` stays frozen |
| D4 | **`POST /api/markets` validates, persists and seeds, then hands the one-series fetch to the existing refresh runner (`only=<slug>`)** | §2.9: one fetch path (`walk_priority`), one failure record (`_report_failure` → `unverified` + `all_sources_failed`), one progress mechanism, and a 201 that returns as soon as the row exists. A synchronous fetch would duplicate the walk and hold the request across a throttled source |
| D5 | **The compare market list is a `markets=a,b,c` query parameter, not a view field** | §2.1. A thirteenth view field breaks `view_contract.json` and changes `cached_analyze`'s key for something that is not a view |
| D6 | **The compare overlay draws each market's own dates, rebased; the correlation matrix uses `align`'s inner join** | `align` is the right answer for a paired statistic and the wrong one for a picture — sp500/dax/gold share far fewer dates than any one of them has. Both facts travel in the payload as `paired_count` plus `overlap_warnings()`, which is what stops the matrix being read as if it saw every bar |
| D7 | **A yield series, or one that never landed, in a compare request is a 409 naming it** | Consistent with every other analysis route (`NotAnalysable` → 409), cheap, and reachable only from a hand-edited URL because the picker excludes `measure: 'yield'` and `health: null` rows |
| D8 | **`client.ts`'s write shape becomes `{method: 'POST' \| 'PUT' \| 'DELETE', body?}`, and a body-less success is `204`-aware** | §2.4. One fetch path, one refusal parser. A 204 must not be parsed as a body |
| D9 | **The three new pages are top-level routes with the rail and no tab strip** | §2.6. The rail is global navigation; the tab strip is a per-market control |
| D10 | **`onGlossary` navigates to `/glossary#<id>`, threaded from `Shell` into every screen** | §2.5. The id is already what `Explain` hands back; a hash keeps the page addressable and needs no new state. The five no-ops become one real callback, and the no-op's absence is what a test can assert |
| D11 | **Thresholds and backtest defaults are writable; refresh policy, crash defaults and source priority are displayed read-only with the owning file or variable named** | §2.3. Writing the latter three would invent persistence and validation no phase assigns, and a screen that shows the number and where it comes from is honest. §8 Q3 asks if the person wants them writable |
| D12 | **A new market's `min_years` defaults to 15 and its `priority` to `[yahoo, bundled]`, matching all 21 curated entries** | `registry.yaml`'s entries all carry `priority: [yahoo, bundled]` (verified), and 15 is the description's curated-set floor. A short series is then **flagged** `short_history` by the existing health build rather than refused — "flagged, never silently dropped" |
| D13 | **No new glossary family.** The compare and settings screens explain themselves with the 70 existing ids, plus a small number of `control:`-style additions only where a control is genuinely new | The 70 ids already cover every statistic, flag, band, input, control and backtest field. A `compare:` family would restate `stat:*` prose |

## Milestones

Ten milestones. Every build turn runs `make typecheck`, `make lint` and `make test`; the tier named
below is the one that *proves* the milestone, so it is the gate a reviewer reads first. `test` runs
vitest and pytest and does **not** run lint, which is why lint is stated separately in §4.2.

### 1. The compare payload: the correlation matrix, the aligned overlay and the crash timeline reach the API

Adds `GET /api/compare` taking a repeatable market list plus the ordinary `SeriesViewQuery`, and
returning the per-market overlay curves composed through `compose_curve`, the symmetric correlation
matrix from `align` + `correlation_matrix` with its `paired_count` and both warning tuples, and the
crash timeline from `crash_timeline`, as three new response models; refuses a yield or never-landed
market with a 409 naming it, a list shorter than two with a 422, and more than the documented cap
with a 422; and registers the router plus the twenty-first row in `DECLARED_ROUTES` with
`DECLARED_ROUTE_COUNT` bumped and the count test renamed.

**Files:** backend/app/api/compare.py, backend/app/api/schemas.py, backend/app/main.py, backend/tests/test_api_contracts.py, backend/tests/test_api_compare.py

**Tier:** test

### 2. Schema version 4: a stored place for a user-added market and for the backtest defaults

Adds `SCHEMA_V4` with `user_series` (the entry a person submitted, keyed by the same slug pattern the
registry enforces) and `app_setting` (a key/value table the backtest defaults use), the guarded
migration block in `_migrate`, the store's readers and writers for both, and the merge that makes
`load_registry` return the curated entries followed by every stored one — so a restart keeps a
user-added market, and a hand-edited `registry.yaml` still means what it meant.

**Files:** backend/app/db.py, backend/app/ingest/store.py, backend/app/ingest/registry.py, backend/tests/test_db.py, backend/tests/test_store.py, backend/tests/test_registry.py

**Tier:** test

### 3. The add-market write: validate, persist, seed, and hand the fetch to the refresh runner

Promotes the registry's entry validators to a public `entry_problems(mapping)` so a submitted entry
is refused by the same rules a hand-edited file is (slug pattern, unknown source, a non-crypto entry
without `min_years`, a note that repeats the name, a duplicate id), adds `POST /api/markets`
answering 201 with the new `MarketRow` and the refresh `run_id` it started, upserts the `series` row
so observations and health have their parent, replaces `app.state.registry` with the merged registry,
and refuses a duplicate slug with a 409 and a body the validators reject with a 422 carrying their
own problems.

**Files:** backend/app/api/markets.py, backend/app/api/schemas.py, backend/app/main.py, backend/tests/test_api_markets.py, backend/tests/test_api_contracts.py

**Depends-on:** 1, 2

**Tier:** test

### 4. The backtest defaults become stored, validated and writable

Turns `SettingsResponse.backtest` from "the analysis layer's defaults, every time" into "what is
stored, falling back to the analysis layer's defaults", and adds `PUT /api/settings/backtest` that
validates the submitted terms through `BacktestAssumptions` and persists them in `app_setting` — so
phase 7's D10 promise ("phase 8 owns persisting defaults") is kept by a route rather than by a
screen's local state, and a refused term is the analysis layer's own sentence as a 422.

**Files:** backend/app/api/settings.py, backend/app/api/schemas.py, backend/tests/test_api_settings.py, backend/tests/test_api_contracts.py

**Depends-on:** 1, 3

**Tier:** test

### 5. The API client grows PUT and DELETE, and carries compare, the add flow and the settings writes

Widens `request`'s write shape to `POST`/`PUT`/`DELETE` with an optional body and makes a 204 a
successful empty answer rather than a parse failure, then adds `compare(markets, view)`,
`addMarket(entry)`, `addKey`, `testKey`, `removeKey`, `putThresholds`, `resetThresholds`,
`putBacktestDefaults`, `refresh(request)` and `refreshSnapshot(runId)`; mirrors the new payloads in
`types.ts`; and commits the recordings every later test reads — `compare_sp500_gold_dax.json` and
`settings_keys.json` — plus the route assertions in `client.test.ts`.

**Files:** frontend/src/api/client.ts, frontend/src/api/types.ts, frontend/src/api/client.test.ts, frontend/src/api/__fixtures__/compare_sp500_gold_dax.json, frontend/src/api/__fixtures__/settings_keys.json

**Depends-on:** 1, 3, 4

**Tier:** typecheck

### 6. Three top-level routes: `/settings`, `/glossary` and `/compare`

Extends the router's `Route` union and `parseRoute` with the three paths and an `href`-shaped spelling
for each, rewrites the two tests that currently assert they are `unknown` so they assert the new
routing instead, gives `Shell` a header with three links and a branch that renders a page outside the
market-tab frame (rail kept, `TabStrip` absent), and creates the three page components as real files
with their headings, introductory sentence and the not-advice footer inherited from the shell.

**Files:** frontend/src/shell/router.ts, frontend/src/shell/router.test.ts, frontend/src/shell/Shell.tsx, frontend/src/shell/Shell.test.tsx, frontend/src/screens/GlossaryPage.tsx, frontend/src/screens/SettingsPage.tsx, frontend/src/screens/ComparePage.tsx

**Depends-on:** 5

**Tier:** test

### 7. The glossary page, and every explanation links to it

Fills `GlossaryPage.tsx` with all 70 entries grouped by their seven families, each with its title and
its three prose sections, each addressable by `#<id>` so a link from a popover lands on it, with
`FRAMING.NOT_ADVICE` and `FRAMING.IN_SAMPLE` shown once as the page's framing rather than retyped; and
replaces the five documented no-ops (`OverviewTab`, `PeaksTab`, `StatisticsTab`, `BacktestTab`,
`DataQualityTab`) with one real `onGlossary` that navigates, threaded from `Shell`, so "Open in
glossary" and every `seeAlso` cross-reference finally go somewhere.

**Files:** frontend/src/screens/GlossaryPage.tsx, frontend/src/screens/GlossaryPage.test.tsx, frontend/src/screens/OverviewTab.tsx, frontend/src/screens/OverviewTab.test.tsx, frontend/src/screens/PeaksTab.tsx, frontend/src/screens/PeaksTab.test.tsx, frontend/src/screens/StatisticsTab.tsx, frontend/src/screens/StatisticsTab.test.tsx, frontend/src/screens/BacktestTab.tsx, frontend/src/screens/BacktestTab.test.tsx, frontend/src/screens/DataQualityTab.tsx, frontend/src/screens/DataQualityTab.test.tsx

**Depends-on:** 6

**Tier:** test

### 8. The settings screen: keys end to end, the 21 thresholds, the backtest defaults, and the three read-only sections

Fills `SettingsPage.tsx` with the six sections the description names: keys added through a masked
form, tested and removed with the server's own sentence on refusal; the 21 rule thresholds with their
resolved values, their `default`/`global`/`market` source, one-click reset, and a refused weight total
or non-monotone band cut rendered verbatim from the 422; the backtest terms written through the new
route; and refresh policy, per-asset-class crash defaults and source priority shown read-only with
the file or environment variable that owns each — every section carrying its `Explain`.

**Files:** frontend/src/screens/SettingsPage.tsx, frontend/src/screens/SettingsPage.test.tsx

**Depends-on:** 5, 6

**Tier:** test

### 9. The compare view: the overlay, the correlation table and the crash timeline

Fills `ComparePage.tsx` with a market picker that excludes yields and never-landed rows, the view's
own control bar, an overlay of the selected markets on one chart through a pure
`charts/compareOption.ts`, a `CorrelationTable` showing every pair with its sign and its
unmeasurable cells as the em-dash rather than `0`, the paired count and the overlap warnings beside
it, and a `CrashTimeline` placing every market's episodes on the shared axis with the timeline's own
span warnings — the description's "cheapest genuinely useful insight".

**Files:** frontend/src/screens/ComparePage.tsx, frontend/src/screens/ComparePage.test.tsx, frontend/src/charts/compareOption.ts, frontend/src/charts/compareOption.test.ts, frontend/src/screens/CorrelationTable.tsx, frontend/src/screens/CrashTimeline.tsx

**Depends-on:** 5, 6

**Tier:** test

### 10. The add-a-market flow in the rail, and the health it reports

Adds the rail's "add market" entry point and an `AddMarketPanel` form — ticker, name, asset class,
currency, optional basis hint — that posts through the client, shows the validators' own refusal
sentences field by field, polls the refresh snapshot it was handed until the run finishes, and then
re-reads the rail so the new market appears with a health dot: `unverified` and `all_sources_failed`
explained if no source answered, `short_history` if it landed short — so a broken series is flagged
where the person can see it, exactly as the description requires.

**Files:** frontend/src/screens/AddMarketPanel.tsx, frontend/src/screens/AddMarketPanel.test.tsx, frontend/src/shell/LeftRail.tsx, frontend/src/shell/Shell.tsx, frontend/src/shell/Shell.test.tsx

**Depends-on:** 3, 5, 6

**Tier:** test

## 4. Tests and verification

### 4.1 What each new test module asserts

| File | Asserts |
| --- | --- |
| `backend/tests/test_api_compare.py` | `/compare` for `sp500,gold,dax` returns one overlay curve per market and the three-corner matrix is symmetric by identity, not by near-equality; every cell equals `correlation_matrix`'s own answer over the same aligned panel; `paired_count` is `len(align(...).index)` and the overlap warnings are `overlap_warnings()`'s; the timeline's `start`/`end` are the union of the spans and each entry's dates are that market's own; a list of one market is a 422; `tnx` in the list is a 409 naming it; a never-landed slug is a 409; more than the cap is a 422; an unmeasurable pair is `null` and never `0`; the query's `crash`/`crash_threshold` change the timeline's episodes |
| `backend/tests/test_api_contracts.py` (updated) | `DECLARED_ROUTE_COUNT == 23`, no duplicates, and app and table agree in **both** directions — the twenty-fourth route fails here, not in review; the renamed count test states its own number |
| `backend/tests/test_db.py` (extended) | a v3 database migrates to v4 with every earlier row intact and `user_version == 4`; the v4 block holds exactly `user_series` and `app_setting`; migrating twice changes nothing; a failed v4 step leaves the v3 database intact and the version at 3 |
| `backend/tests/test_store.py` (extended) | a stored user series round-trips and is idempotent on re-write; `user_series` refuses a duplicate slug at the constraint, not in the caller; a setting round-trips and an absent one falls back rather than raising |
| `backend/tests/test_registry.py` (extended) | `load_registry` returns the curated entries in file order followed by the stored ones; a stored entry is validated by the same rules (a bad slug, an unknown source and a duplicate id are each reported); `entry_problems` names every problem in one message, as `RegistryError` already does; a database with no `user_series` table yields the curated registry alone rather than raising |
| `backend/tests/test_api_markets.py` (extended) | `POST /api/markets` with a valid entry answers 201, the row carries `health: null` and `flags` containing `unverified`, and the registry the app holds now lists it; the `series` row exists so a later observation write cannot fail its foreign key; a duplicate slug is a 409; an entry the validators refuse is a 422 whose `detail` lists **every** problem; `only` is passed to the runner as that slug; the request is refused when offline in the same words `_available_sources` already uses |
| `backend/tests/test_api_settings.py` (extended) | `GET /api/settings` reports stored backtest terms once written and the analysis layer's defaults when nothing is stored; `PUT /api/settings/backtest` with a non-zero `tax_rate` is the analysis layer's own 422 sentence; `written`-shaped answers re-read the state they left, as the threshold routes already do |
| `client.test.ts` (extended) | `DELETE` sends no `Content-Type` and a **204 is `ok: true` with no body parsed**; `PUT` serialises the body it was given and nothing else; `compare` puts `markets=a,b,c` on the query beside the view's own fields and percent-encodes a slug with a `/`; `addMarket` posts to `/api/markets`; each settings write hits its own method and path; a 422 from a body keeps `loc`; nothing outside `client.ts` calls `fetch` |
| `router.test.ts` (updated) | `/settings`, `/glossary` and `/compare` each parse to their own route kind; `/settings/anything` and `/compare/x` stay `unknown`; a market URL still round-trips its query verbatim; the `href` for each new route parses back to the same route |
| `Shell.test.tsx` (updated) | each of the three pages renders its own heading and **no market tab strip**, while the rail is still present; an unknown market still shows the not-found panel; `/settings` no longer shows one; the not-advice footer survives on every page; the "add market" entry point appears once, in the rail |
| `GlossaryPage.test.tsx` | all 70 ids are rendered, grouped into their 7 families, in the vocabularies' order; each entry shows its title and all three prose sections; `#stat:cagr` scopes the page to that entry; the two framing sentences appear once, verbatim, and not once per entry |
| `SettingsPage.test.tsx` | a key add sends the body, and the list afterwards shows a **mask** and never a key; a failed test renders the server's own `message`; a remove is a `DELETE` and a second remove renders the 404 sentence; all 21 thresholds render with their resolved value and their source, a write sends only the changed names, and a reset sends the scope; a refused weight total renders the server's sentence and **no** value changes on screen; a read-only section names the file or variable that owns it |
| `compareOption.test.ts` | one series per selected market, named for its market, on a time axis, with a distinct colour per market; a `null` breaks that line rather than bridging it; no `markArea` and no episode shading are emitted |
| `ComparePage.test.tsx` | selecting a market requests once with that market in `markets=`; deselecting removes it; the overlay draws one line per selection; the correlation table shows the em-dash for an unmeasurable pair and never `0.0`; the paired count and the overlap warning are both on screen; moving the crash definition changes the timeline's rows; a `tnx` row cannot be selected and a hand-edited `markets=tnx` renders the server's 409 sentence |
| `AddMarketPanel.test.tsx` | the form posts exactly the fields it holds; a 422 renders each problem **beside its own field** and the panel stays filled; a 409 duplicate renders the server's sentence; a successful add polls the returned `run_id` and then re-reads the rail; a run whose series failed shows `unverified`/`all_sources_failed` with their explanation rather than an empty row; no request is sent while a submission is in flight |

Five of these carry more than the rest:

- **`/compare`'s matrix equals `correlation_matrix`'s own answer** is the phase's "computed
  server-side, not re-derived in the browser" claim made mechanical. Without it the route could grow
  its own Pearson and pass every rendering test.
- **The 204 in `client.test.ts`** is the one that would otherwise be discovered as a permanent error
  in the settings screen's remove button.
- **The glossary's 70 ids** is requirement 9 reduced to something a machine checks, and it is where
  an entry added to `entries.ts` but missed by the page fails.
- **The add-market 422 with every problem** is the description's "validation" turned from a sentence
  into a behaviour: a person fixing a slug should not have to resubmit to discover the second fault.
- **`unverified`/`all_sources_failed` after a failed add** is the phase's exit condition — "appears
  with correct health reporting" — in its hardest case, the one where nothing landed.

### 4.2 Phase acceptance — the definition of done for phase 8

Run in this order:

1. `make typecheck` → **exit 0**, no new errors above the 88-file baseline.
2. `make lint` → exit 0, `--deny-warnings` on the frontend, `ruff check` and `ruff format --check`
   clean.
3. `make test` → exit 0, **above 1540 passed / 2 skipped** on the backend and **above 650** on the
   frontend, with the same two still skipped and no new skip. Every frontend test is offline:
   `fetch` is stubbed from the committed fixtures. **No test in this phase may take the
   `allow_network` marker**: the add-market path is exercised with an injected source, the way
   `test_api_refresh.py` already does.
4. `make build` → exit 0, `frontend/dist` exists, so `test_static.py`'s two `needs_build` tests run.
5. `make offline-ingest` then `make run`; open `http://127.0.0.1:8000`. **The phase's transcript, by
   hand:**
   - Header → `Glossary` → all 70 entries, seven groups, the not-advice sentence once at the top.
   - Back to `S&P 500` → *Overview* → open the "?" beside a statistic → **"Open in glossary" lands on
     that entry**, and a `seeAlso` link lands on a different one.
   - Header → `Compare` → pick `S&P 500`, `Gold`, `DAX` → three lines on one chart, a 3×3 table whose
     diagonal is 1.00 and whose off-diagonal cells are the same numbers read twice, the paired count
     printed beside it, and a crash timeline with 1929 under the S&P and nothing under gold.
   - Set the crash definition to volatility → the timeline's rows change.
   - Header → `Settings` → add a key → the list shows a mask; test it → the server's sentence; remove
     it → it goes, and a second remove says there is none; change `pace_drawdown` → the value and its
     source read `global`, then Reset → every threshold reads `default`; set a weight pair that does
     not total 8 → **the refusal is printed and nothing changed**.
   - Rail → `Add market` → add a real ticker → the row appears, the refresh runs, and the row's health
     dot and flags say what landed.
   - Add a deliberately wrong ticker → the row appears **flagged**, with `unverified` and
     `all_sources_failed` explained, not silently missing.
   - With `OFFLINE=1 make run`, add a ticker → the row appears flagged, and `/compare` on the 21
     bundled markets still works.
6. Reload each deep link (`/compare`, `/settings`, `/glossary#stat:cagr`) → the page loads with the
   rail, no tab strip, and the right section in view.
7. `make test` again with the network unavailable → passes.

### 4.3 Gate integrity check

Per the house habit, prove each tier can fail. Inject and revert:

- a compare response model field added without a matching `DECLARED_ROUTES` row → must fail
  `test_every_declared_route_exists_and_every_route_is_declared`;
- `correlation_matrix`'s window widened to the full aligned panel → must fail `test_api_compare.py`'s
  matrix-equality case;
- the v4 migration block added without bumping `SCHEMA_VERSION` → must fail `test_db.py`'s
  "the v4 block holds exactly two tables" case;
- `POST /api/markets` skipping the `series` upsert → must fail the foreign-key case in
  `test_api_markets.py`;
- `entry_problems` raising on the first problem → must fail the "names every problem" case;
- the 204 branch removed from `request()` → must fail `client.test.ts`'s `DELETE` case;
- `onGlossary` left as the no-op in `StatisticsTab` → must fail `GlossaryPage.test.tsx`'s
  "every screen reaches the page" case;
- a `null` correlation cell rendered as `0.00` → must fail `ComparePage.test.tsx`;
- the add panel discarding the 422's `problems` → must fail `AddMarketPanel.test.tsx`;
- `parseRoute` left treating `/settings` as `unknown` → must fail the updated `router.test.ts`.

## 5. Risks and edge cases

**R1 — this phase adds three API routes and one schema version inside a frontend phase.** The route
table, `DECLARED_ROUTE_COUNT` and `test_db.py`'s migration assertions are phase 5's contracts;
touching them is legitimate (each test exists to force the edit) but they are where a reviewer must
look twice. §8 Q1 is the fallback if the person prefers no schema change.

**R2 — `app.state.registry` becomes mutable state.** Replacing it after an add is what makes the new
market appear everywhere at once, but it is also the first time anything writes that attribute after
`create_app`. Two consequences to test rather than discover: a request already in flight keeps the
registry object it resolved, which is fine (a frozen `Registry` cannot be half-updated), and a failed
`load_registry` during a reload must leave the previous registry in place rather than emptying the
app's market list.

**R3 — `/compare` is uncached and reads N full histories per request.** `cached_analyze` cannot key a
multi-series answer (§2.1), so every compare request re-reads every selected market's observations.
Four markets over 24 833 rows each is a measurable cost that phase 9's performance check will
inherit; the milestone states the cap (`MAX_COMPARE_MARKETS`) and the acceptance run records the wall
clock rather than assuming it. The lever if it is slow is the cap or a new cache key, not a client
retry.

**R4 — a user-added market can be a series the bundle has never seen, and offline mode cannot fetch
it.** `BundledSource` keys off `id` and the committed manifest, so `OFFLINE=1` plus a new ticker is a
guaranteed fetch failure that must land as a **flag**, not an exception. That is the acceptance line
in §4.2 step 5, and it is the honest demonstration of "broken series are flagged, never silently
dropped". It is also why `min_years: 15` is a flag rather than a refusal (D12).

**R5 — the overlay has no legend.** `MarketChartOption` carries no `legend` (§2.8), so three or four
normalized lines are distinguishable only through the tooltip. The plan's answer is a colour key
rendered beside the chart from the same array the option uses, so the two cannot disagree; a second
chart component would pull `LegendComponent` into a module whose registration list phase 6 fixed on
purpose.

**R6 — the correlation caveat is the thing most likely to be misread.** `correlation.py`'s own
decision 2 says a level correlation "describes two paths and is never evidence of one common
driver", and demands the UI repeat it. The matrix is over levels, not returns, and the `stat:` family
has no entry for it — so the page needs its caveat rendered as prose beside the table, and a
glossary id may be needed after all (§8 Q5).

**R7 — two existing tests assert the opposite of the routing this phase ships.** `router.test.ts`'s
forward-compatibility case and `Shell.test.tsx`'s `/settings`-is-not-found case both name phase 8 in
their comments. They must be rewritten to assert the new routing, and a reviewer should confirm the
*new* assertions are stronger than the old ones rather than merely different.

**R8 — `DELETE` answering 204 and `GET` answering 200 share one parser.** D8 makes the write shape
carry "no body expected", but the 204 branch is the kind of thing that passes on a machine where
`response.json()` happens to be lenient and fails elsewhere. `client.test.ts`'s explicit case is the
mitigation, and the settings screen's remove button is the only caller — worth naming so a reviewer
knows where to look.

**R9 — the add flow and the refresh runner share one lock.** `POST /api/markets` claims the runner, so
an add during a manual refresh is a 409 naming the running run, exactly as a second `POST /api/refresh`
is today. The panel must render that sentence rather than a generic failure, and it must not retry
blindly.

**R10 — settings writes refuse a database they cannot write to.** `write_connection` and
`keystore_connection` answer 409 "run `make ingest` first" on a bare checkout. A settings screen on a
fresh clone therefore looks broken unless that sentence is rendered. It must be, and the acceptance
run in §4.2 starts from an ingesting checkout for that reason.

## 6. Scope boundary

**In scope**, because the phase sentence names it: the Compare view (overlay, correlation table, crash
timeline) with the route behind it; the settings screen; the add-a-market flow with validation and
flagging, including the rail's entry point; the glossary page linked from every explanation.

**Out of scope, with the phase that owns it:** the Playwright smoke test, the offline verification
pass, refresh-failure handling, the performance check on full histories, and `README.md`/`DATA.md` are
phase 9. No new statistic, no new analysis module, and no new glossary family beyond what §3 D13
allows. The curated `registry.yaml` is not re-edited: a source re-prioritisation for the 21 existing
entries remains phase 5 D13's separate job.

## 7. Open questions

**Q1 — where does a user-added market persist?** The plan takes schema version 4 with a `user_series`
table (§3 D2), because `registry.yaml` is tracked and every listing route iterates the in-memory
registry. The alternatives are (a) appending to `registry.yaml` with a sidecar so the worktree stays
clean, or (b) a `user_registry.yaml` beside the bundled data. Both keep the schema at v3 and both make
the "which file is the source of truth" question harder. **Recommend v4.**

**Q2 — should `POST /api/markets` return before the fetch, or after?** The plan returns 201 with the
row and a `run_id` and lets the panel poll (§3 D4), because the alternative holds the request open
across a throttled source and duplicates the walk. The cost is that "appears with correct health
reporting" is true a second or two after the click rather than at the click. **Recommend the
`run_id`; the panel shows the run's progress from the snapshot route that already exists.**

**Q3 — should refresh policy, crash defaults and source priority be writable in this phase?** All
three have no write route today and their values live in `app/config.py`, the analysis constants and
`registry.yaml` respectively (§2.3). The plan displays them with the owning file named (§3 D11).
Making them writable means new persistence and new validation in a phase whose exit condition is
about adding a market. **Recommend read-only here.**

**Q4 — "add their own series by ticker/search": is a search required?** The plan ships a ticker
field plus the validators' refusal, and does not add a Yahoo symbol-search call. A search endpoint is
a new adapter surface (a second HTTP route per attempt, a result list to choose from, a probe that
must not become a fetch), and the description's word "search" is satisfiable by pasting a ticker.
**Recommend ticker-only; a search is a follow-up.**

**Q5 — does the correlation table need its own glossary entry?** The 70 ids cover statistics, flags,
bands, inputs, controls and backtest fields, and a correlation coefficient is none of these. The page
must print the levels-not-returns caveat as prose either way (§5 R6). Adding one `compare:`
family would restate prose; adding a single id to the `stat:` namespace would claim a correlation is a
statistic of one series. **Recommend a small `compare:` family of two or three entries and an
`entries.ts`/`model.ts` count bump — or prose only, if the person prefers the count to stay 70.**

**Q6 — can a user-added market be removed?** The description asks only to add. A market with a typo'd
slug would then be permanent short of a database edit. A `DELETE /api/markets/{id}` restricted to
`user_series` rows is a small route but it is a route, a schema read, a cascade test and a fifth
route in this phase's table. **Recommend deferring, and naming it in `DATA.md` in phase 9.**
