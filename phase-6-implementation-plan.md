# Phase 6 Implementation Plan — Frontend shell, design system and chart component

## 1. Where the repository actually is

Verified on this tree at `b792bfc` (`Build milestone 9 of phase 5`), working tree clean, after
`make setup` from the committed lockfiles.

| Path | State | Relevance to phase 6 |
| --- | --- | --- |
| `.agent/checks.json` | declares exactly `typecheck`, `lint`, `test` → `make <target>` | the only three tiers this phase may use |
| `frontend/package.json` | React 19.3.1 / react-dom 19.3.1 **only**; dev: `vitest` 5.1.0, `jsdom` 31.0.0, `@testing-library/react` 16.3.3 + `dom` + `jest-dom`, `oxlint` 1.93.0, `typescript` 7.0.2, `vite` 8.3.8 | **marker: this file changes.** No chart library, no router, no `user-event`. Engines pin `node >= 24.15.0`; this tree runs 24.18.0 (`.nvmrc`) |
| `frontend/src/App.tsx` | 13 lines: an `h1`, one paragraph and the not-advice footer | **marker: rewritten.** The footer sentence is the description's framing rule and must survive somewhere in the shell |
| `frontend/src/App.test.tsx` | one test: `render(<App />)` exposes a `heading, level 1` | the shell rewrite must keep an `h1`, or update this test in the same commit |
| `frontend/src/index.css` | 15 lines: `color-scheme: dark`, `#0d1117` background, `#e6edf3` text, `body { margin: 0; padding: 2rem }` | **marker: rewritten** into the design system's token layer + base styles |
| `frontend/src/main.tsx` | `createRoot` + `StrictMode`, throws if `#root` is missing | untouched unless the router needs it |
| `frontend/src/test-setup.ts` | one line: `import '@testing-library/jest-dom/vitest'` | **marker: extended** — the jsdom canvas stub of §2.2 lives here |
| `frontend/vite.config.ts` | `defineConfig` from **`vitest/config`**; `/api` proxied to `http://127.0.0.1:8000`; `environment: 'jsdom'`, `setupFiles` | dev and test both already point at the real API, so the client uses relative `/api/...` URLs with no base config |
| `frontend/tsconfig.app.json` | `strict`, `noUnusedLocals`, `noUnusedParameters`, `verbatimModuleSyntax`, `noUncheckedSideEffectImports`, `include: ["src"]` | `verbatimModuleSyntax` means every type-only import must be spelled `import type`; `noUnusedLocals` means no placeholder exports |
| `frontend/.oxlintrc.json` | plugins `react`/`typescript`/`unicorn`; correctness + suspicious at **error**; `--deny-warnings` in the tier | a `useEffect` with a missing dependency or an unused param fails `make lint` |
| `frontend/index.html` | `#root`, `color-scheme: dark`, title `Market Analysis` | no change needed |
| `frontend/src/` | **five files total.** No router, no API client, no components, no charts, no styles directory | everything in §5 is new |
| `backend/app/api/schemas.py` | `SeriesViewQuery` — 12 fields, defaults equal to `SeriesView`; `FiniteFloat` normalises `NaN`/`±inf` to `null` | the chart's `ViewState` must mirror these 12 fields exactly; `null` is already the wire's "not measurable" |
| `backend/app/api/markets.py` | `GET /api/markets` → every registry entry with `health`, `flags` and a `badge {band, score, as_of}` | the rail's whole payload; the badge is already computed server-side (1 831 ms for 20 markets per phase-5 §2.5) |
| `backend/app/api/series.py` | `GET /api/markets/{id}/series` → `{meta, view, warnings, thresholds, dates, values, basis, source_span}` | the curve. **No moving-average array** — see §2.5 |
| `backend/app/api/rules.py` | `EpisodesViewQuery(SeriesViewQuery)` adds `both: bool`; `/episodes`, `/pace`, `POST /backtest` | `both=true` returns both crash definitions in one response, which is what the crash switch needs |
| `backend/app/api/settings.py` | `GET /api/settings` → `{refresh, crash_defaults, backtest, thresholds, keys}` | `crash_defaults.thresholds` is the per-asset-class slider default the control bar must show |
| `backend/app/main.py` | `_mount_frontend`: mounts `/assets` and a catch-all returning `index.html` for anything that is not `/api/*` | already makes client-side routes work on reload; phase 6 adds the routes it falls back for |
| `backend/tests/test_static.py` | already asserts `/markets/btc` and `/markets/btc/overview` serve the shell | **the URL shape the router must use is already pinned by a passing test** |
| `backend/app/analysis/settings.py` | closed `Key` (18 members), `Basis`, `Deflation`, `Currency`, `Axis`, `CrashKind` | the vocabularies the frontend mirrors, and the 18 names the glossary must cover exhaustively |
| `backend/app/analysis/pace.py` | `PACE_BANDS` (5), `URGENCY_BANDS` (4), `PACE_INPUT_NAMES` (4), `URGENCY_INPUT_NAMES` (3), `Comparison` | nine bands and six input names the glossary must cover |
| `backend/app/ingest/health.py` | `FLAGS` — 13 closed flag names | the 13 flag explanations the glossary needs |
| `backend/app/analysis/adjust.py` | `moving_average(values, window)` = `rolling(window, min_periods=window).mean()`, leading `NaN` kept | §2.5: this is small enough to reproduce exactly in the browser, and its output can be checked against `/stats` |

Measured on this tree, each command run in this checkout:

- `make lint` → **exit 0**, `Found 0 warnings and 0 errors`, `87 files already formatted`.
- `make test` → **exit 0, 1517 passed, 2 skipped** in 157.72 s, plus vitest's one shell test.
- `make typecheck` → **exit 1. This tier is red at HEAD, on a clean tree, and phase 6 did not break it.**

```
tests/test_api_refresh.py:190: error: Returning Any from function declared to return "bool"  [no-any-return]
tests/test_api_refresh.py:271: error: "_Marker" has no attribute "name"  [attr-defined]
tests/test_api_refresh.py:279: error: "type[_Marker]" has no attribute "name"  [attr-defined]
Found 3 errors in 1 file (checked 85 source files)
```

All three are in the `_marker_source` helper phase 5 added: `finished()` returns `body["status"] !=
"running"` off a `dict[str, Any]`, and the locally-defined `_Marker` class never declares a `name`
attribute before `_Marker.name = name` assigns one. The fix is a declared `name: str` on the class
body and a `bool(...)` coercion on the return — about three lines, in a test file, with no behaviour
change. **Milestone 1 owns it,** because a `typecheck`-tier milestone that fails on a pre-existing
error proves nothing about its own work, and every later milestone would inherit a red gate.

The repository has no `node_modules` or `.venv` on a fresh checkout, so the first command of the
phase is `make setup`.

## 2. What the probes actually showed

Each claim below was executed against this checkout. The ones that change the design are marked
**decisive**.

### 2.1 ECharts installs, tree-shakes, type-checks and builds — at a known size

`npm --prefix frontend install echarts@6.1.0 --save-exact` succeeds; npm's `latest` for `echarts` is
6.1.0, so this is the current release, not a beta (`dist-tags` also lists `5.0.0-alpha.2` and
`6.0.0-beta.1`, which are not used).

A probe module importing only what the chart needs —

```ts
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, DataZoomComponent, MarkAreaComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
```

— passes `tsc -b --noEmit` under this repo's `strict` + `verbatimModuleSyntax` config, and
`vite build` reports **16 modules, `dist/assets/index-*.js` 219.87 kB / 68.76 kB gzip**. ECharts
ships `.d.cts` types and an `exports` map with per-submodule entries, so `echarts/core`,
`echarts/charts`, `echarts/components`, `echarts/renderers` all resolve as documented. Adding the
chart therefore roughly doubles the bundle of a local-only app, which is acceptable and is recorded
rather than mitigated — there is no hosting target and no mobile constraint.

### 2.2 **The canvas renderer is unusable in jsdom; the SVG renderer works. Decisive.**

The default `CanvasRenderer` throws inside `setOption` under vitest's jsdom environment:

```
TypeError: Cannot read properties of null (reading 'clearRect')
 ❯ doClear node_modules/zrender/lib/canvas/Layer.js:249
 ❯ CanvasPainter._doPaintList node_modules/zrender/lib/canvas/Painter.js:285
```

The cause is jsdom's own limitation, printed on every attempt:
`Not implemented: HTMLCanvasElement's getContext() method: without installing the @napi-rs/canvas npm package`.
With `SVGRenderer` instead, the same probe passes: `setOption` succeeds, `div.innerHTML` contains
`<svg>` (3 253 bytes of markup), `getOption()` round-trips the data, `yAxis.type: 'log'` survives,
`chart.resize({width, height})` raises nothing, and `chart.dispose()` is clean.

**Two consequences, both load-bearing:**

1. The chart component must select the renderer explicitly and never rely on the default, so that the
   component under test is the component that ships. One renderer across dev, prod and test is what
   makes the tests mean anything.
2. Even with the SVG renderer, jsdom prints ~11 `Not implemented: getContext()` lines per mount,
   because ECharts probes canvas capability regardless. A probe confirmed that setting
   `HTMLCanvasElement.prototype.getContext = () => null` in `test-setup.ts` silences them **and** the
   SVG output is unchanged. That stub is one line and belongs in the shared setup file.

### 2.3 A pure option builder is the testable seam, and DOM assertions are the exception

`chart.getOption()` is readable and faithful (`series[0].data` comes back exactly as passed), so an
integration test can assert on it. But the far better seam is a **pure function**
`buildOption(view, series) -> EChartsCoreOption` that the React component merely mounts. It needs no
DOM, no ECharts instance and no jsdom canvas at all: its tests are object comparisons, which are fast,
deterministic and can assert the exact axis type, the exact `dataZoom` pair, the exact `markArea`
spans. The probes back this: every semantic fact I checked (log axis, LTTB sampling, `markArea`
rendering, `dataZoom` round-trip) is visible in the option object.

So the split is: `buildOption` carries the semantics and gets most of the tests; `MarketChart.tsx` is
a thin mount (init → `setOption` → resize → `dispose`) with one smoke test asserting an `<svg>`
exists and a re-render does not throw.

### 2.4 **`dataZoom` ↔ date pickers round-trip on a time axis, and LTTB halves the render. Decisive.**

On `xAxis: {type: 'time'}` with `[epochMs, value]` pairs:

- `chart.dispatchAction({type: 'dataZoom', startValue, endValue})` sets the window, and
  `getOption().dataZoom[0].startValue/endValue` come back as **epoch milliseconds** that convert to
  the exact dates sent (`1928-04-09` → `1928-10-26` in the probe).
- `chart.on('datazoom')` **fires**, so dragging can push a window back into React state and into the
  two date inputs.
- With an `inside` + `slider` pair, `getOption().dataZoom` has two entries, so the component must
  address a specific index rather than assume one.

On a category axis the zoom is index-based, which cannot survive decimation or be spelled as a date.
**The chart therefore uses a time axis.** That is the decision that makes the from/to pickers and
drag-to-zoom the same control rather than two.

Rendering 24 833 points (the `sp500` full history) at 1 000 × 400 with the SVG renderer:

| series option | `setOption` |
| --- | --- |
| no sampling | **73 ms** |
| `sampling: 'lttb'` | **37 ms** |

**Decisive, and it closes phase 5's open question.** Phase 5's `SeriesResponse` docstring says
decimation is "the chart's concern, in phase 6", and its plan carried R6 with the 792 KiB payload
unsolved. The measurement says no decimation is needed: `sampling: 'lttb'` is a *rendering* hint, so
the tooltip still reads real observations, and 37 ms is not a problem to solve. The API gains **no**
`max_points` parameter, and the 762 986-byte full-history response stands.

### 2.5 The moving-average overlay is **not** in the API, and phase 6 must draw it client-side

Probed: `GET /api/markets/sp500/series?moving_average=200` returns **the same eight top-level keys**
as the default request — `meta, view, warnings, thresholds, dates, values, basis, source_span` — with
no average array anywhere. `GET /api/markets/sp500/stats?moving_average=200` adds exactly two scalars,
`moving_average_level: 7331.078…` and `moving_average_gap: 0.0259…`.

This is deliberate, and phase 5 wrote it down: *"`moving_average` is an overlay and `smooth` is a
transform … the overlay changes the printed line and deliberately leaves every statistic alone."* So
the curve is the same curve, and the overlay line is the chart's to compute.

`adjust.moving_average` is `values.rolling(window=window, min_periods=window).mean()` with the
leading `NaN` warm-up preserved. That is 4 lines in TypeScript, and — crucially — it is **checkable**:
the frontend's trailing mean, applied to the `values` the API returned, must produce a last element
equal to `/stats`'s `moving_average_level`. That equality is the test that proves the browser is not
quietly inventing a different average, and it exists because both numbers are already on the wire.

The alternative — extending `/series` to carry an overlay array — would be a backend change in a
frontend phase, and it would duplicate a number `/stats` already publishes. §3 D6 rejects it.

### 2.6 `jsdom` gives a workable environment, with three specific holes

Probed `typeof` in the vitest environment:

| Present | Absent |
| --- | --- |
| `fetch`, `Response`, `AbortController`, `AbortSignal.timeout`, `URLSearchParams`, `structuredClone` | `ResizeObserver` |
| `window.history.pushState`, `'onpopstate' in window`, `location` | `IntersectionObserver` |
| `Intl` (Node 24), `document`, form controls | `window.matchMedia` |

A stubbed `fetch` returning a `Response` works and yields parsed JSON. So: the API client can be
tested by replacing `fetch`, the router can be tested through real `pushState`/`popstate`, and only
`ResizeObserver` and `matchMedia` need stubs (both one line in `test-setup.ts`).

### 2.7 Every form control the bar needs is driveable, and `?raw` CSS imports are not

`fireEvent.change` drives `type="date"`, `<select>`, `type="range"` and `type="checkbox"` correctly
in this environment, and `getByLabelText` finds each one through a `<label htmlFor>`. That means the
whole control bar is testable through accessible names, which is also the right way to build it.

Probed and **failed**: `import cssText from './probe.css?raw'` did not yield the file's text under
this vitest config. Whatever the cause, the design system must not depend on reading its own CSS in a
test — so the tokens live in a **TypeScript module** (`styles/tokens.ts`) that is the single source,
and `index.css` consumes the same values as custom properties. The testable artefact is the TS module;
no test needs to parse CSS.

### 2.8 What each payload costs, measured on the offline-ingested committed bundle

`make offline-ingest INGEST_FLAGS="--db /tmp/probe.db"` → 21 series, 9.6 MB, ~1.6 s. Against that
database, through `TestClient`:

| Request | ms | bytes | points |
| --- | --- | --- | --- |
| `GET /api/markets` (the whole rail) | **360–650** | 14 381 | — |
| `sp500` full history | 270–528 | **762 986** | 24 833 |
| `sp500` last 2 years | 209 | 16 022 | 501 |
| `gold` last 2 years | 59 | 15 602 | 503 |
| `bitcoin` last 2 years | 31 | 20 955 | 732 |
| `dax` native / `usd` / `total_return`, 2020→ | 94 / 94 / 111 | ~51–56 K | 1 749 |
| **21 serial 1-year windows (one sparkline each)** | **1 735** | **182 KiB** | ~500 each |
| 21 serial 5-year windows | 2 871 | — | — |

Two conclusions. **The main chart is cheap**: one windowed series is 30–210 ms and ~16–20 KiB, so
every control change can simply re-fetch and stay responsive. **The rail's sparklines are not**: 21
individual series fetches cost ~1.7 s and 182 KiB on top of the rail's own 360–650 ms. §8 R2 carries
that as the phase's main performance risk; §9 Q2 asks for a decision.

### 2.9 The refusal shapes the UI must render, verified against the real app

| Request | Status | Body |
| --- | --- | --- |
| `GET /api/markets/tnx/stats` and `/series` | **409** | `{"detail": "tnx: a yield series cannot be analysed as a price series (no drawdown, return or volatility is defined on it)"}` |
| `?start=2020-01-01&end=2019-01-01` | **409**, not 422 | `{"detail": "sp500: 0 point(s) inside the comparison window; at least 2 are needed…"}` |
| `?basis=nonsense` | **422** | `{"detail": [{"type": "literal_error", "loc": ["query","basis"], "msg": "…"}]}` |

Two facts matter for the client. **An inverted date range is a 409, not a validation error** — it
comes back as `NotAnalysable` because the window holds fewer than two points — so the control bar
must not treat 409 as "the series is broken"; it must render the message beside the pickers. And a
**422's `loc` names the query parameter**, which is what lets the bar highlight the offending control
instead of showing a generic error. `tnx` is the standing case of a registry entry that exists, has
health and appears in the rail, but cannot be charted at all — §8 R6.

## 3. Decisions taken in this phase

| # | Decision | Why |
| --- | --- | --- |
| D1 | **The chart uses `SVGRenderer`, for dev, prod and test alike.** | §2.2: canvas throws in jsdom. One renderer everywhere is what makes the component under test the component that ships. |
| D2 | **Chart semantics live in a pure `buildOption(view, series)`; the React component is a thin mount.** | §2.3: the option object carries every semantic fact (axis type, zoom window, mark spans), so most chart tests need no DOM at all. |
| D3 | **The x axis is `type: 'time'` with `[epochMs, value]` pairs, never a category axis.** | §2.4: only a time axis makes drag-to-zoom and the from/to date pickers the same control, and survives a zoomed window being re-sent to the server as dates. |
| D4 | **No decimation, and no `max_points` on the API.** `sampling: 'lttb'` on the series is the whole answer. | §2.4 measures 73 ms → 37 ms for the longest series in the registry. This closes phase 5's R6 with a number instead of a new parameter. |
| D5 | **The crash definition, its threshold and `volatility_k` are one control group**, defaulting from `/api/settings`' `crash_defaults`, and the switch requests `/episodes?both=true` so flipping it is instant. | §2.9 and the `crash_defaults` probe: the per-asset-class defaults (equity 0.2, bond 0.1, crypto 0.3, …) already exist server-side; re-deriving them in the bar would be a second copy. |
| D6 | **The moving-average overlay is computed in the browser from the returned `values`, in one function, and checked against `/stats`.** | §2.5: the API deliberately does not send it, phase 5 said the overlay is the chart's, and `moving_average_level` on the wire makes the two independently checkable. |
| D7 | **`ViewState` is a 12-field mirror of `SeriesViewQuery`, with one `toQuery`/`fromQuery` pair.** | Phase 5 made the backend's query model the cache key and pinned it field-for-field to `SeriesView`. A frontend model with a different default would silently ask a different question. This is the phase-6 twin of `test_api_schemas.py`'s drift test. |
| D8 | **Routing is a hand-rolled history router (~50 lines), not `react-router-dom`.** | §2.6: `pushState`/`popstate` are present in jsdom and the URL shape is already pinned by `test_static.py`. Two dependencies (ECharts, and nothing else) is the house habit phase 1 set when it chose `oxlint` over ESLint. §9 Q1 offers the alternative. |
| D9 | **Formatting is driven by a per-statistic unit table, not by heuristics.** | The 18 keys are 16 fractions (`cagr`, `volatility`, `current_drawdown`, `percentile`…) and **2 day counts** (`all_time_high_age`, `longest_underwater`). A formatter that guessed from magnitude would print a 9 137-day underwater stretch as `913700%`. |
| D10 | **Glossary coverage is total by construction: `Record<Key, Explanation>` and siblings for flags, bands and inputs.** | `settings.py`'s `Key` docstring already says phase 6/7 "must attach a plain-language explanation to every member, so a free-text key anywhere downstream is a bug". A total `Record` makes a missing explanation a compile error. |
| D11 | **Every explanation has three fields — what it is, what high/low suggests, what it does not tell you — and the third is non-optional.** | Straight from the description's explanation requirement, and the "not advice" framing. A two-field model would let the caveat be dropped silently. |
| D12 | **The phase ends at a chart screen, not at the five tabs.** Overview hosts the chart and a small readout (point count, first/last date and level, the two MA numbers); the other four tabs are named placeholders. | The phase sentence's exit condition is "the chart control bar drives a real series with every control working". The 18-statistic block, the episode table and the backtest are phase 7's, and building them here would make phase 7 a review of phase 6. |

## 4. Scope

**In scope**, because the phase sentence names it: the layout and left rail; the tab structure; the
shared chart component with the full control bar; the explanation popover system; the glossary
content model; number and date formatting; the visual identity. It ends when the chart control bar
drives a real series with every control working.

**Out of scope, with the phase that owns it:** the five tabs' *contents* — headline stats, the
episode table with row-to-chart zooming, the full statistics block, the backtest — are phase 7; the
Compare view, the settings *screen*, add-a-market and the glossary *page* are phase 8; Playwright and
the offline verification pass are phase 9. The backend is not changed, with two exceptions named
below.

### 4.1 The two backend touches, both test-only, both stated rather than smuggled

Phase 5 is complete and phase 6 adds no route, no schema field and no analysis function. Two test-file
edits are nevertheless required, and both are stated here so the person can veto either:

1. **`backend/tests/test_api_refresh.py`** — the three mypy errors of §1. Unavoidable: the
   `typecheck` tier is red at HEAD and milestone 1 cannot prove anything while it is.
2. **`backend/tests/test_frontend_view_contract.py`** (new) — a test that reads
   `frontend/src/api/__fixtures__/view_contract.json` and asserts it lists exactly
   `SeriesViewQuery`'s 12 field names with their defaults. This is the *only* way to pin the two
   vocabularies to each other across languages without a network test, and `ViewState` drifting from
   `SeriesViewQuery` is the single failure that would break the whole control bar while every
   frontend test stayed green. §9 Q4 asks whether to keep it.

### 4.2 The control bar, spelled out against the API's own vocabulary

This table is the phase's exit condition in checkable form. Each row is one control, the query
parameter it sets, and what must change on screen. Every parameter is a field of `SeriesViewQuery`;
nothing here invents a name.

| Control | Param | Server-side effect | Visible change |
| --- | --- | --- | --- |
| from / to date pickers | `start`, `end` | the window the statistics and the curve are computed over | curve span, point count, first/last level |
| drag-to-zoom | `start`, `end` (written back) | same | the pickers move to the dragged window |
| crash definition switch | `crash` = `percentage` \| `volatility` | which rule finds episodes | episode spans (`markArea`) and the threshold readout |
| threshold slider | `crash_threshold` | the drawdown % that opens an episode | episode spans |
| K (volatility) input | `volatility_k` | the multiple of rolling volatility | episode spans, shown only when `crash=volatility` |
| log / linear | `axis` | **nothing** — display only | y-axis type; every level unchanged |
| rebase to 100 | `rebase_at` | rescales the curve | all levels; shape unchanged |
| moving average | `moving_average` | `/stats` reports level + gap; **the line is drawn client-side** (D6) | an overlay line appears |
| nominal / real | `deflation` | CPI deflation, truncating pre-1947 | curve start date and warnings |
| price / total return | `basis` | which close column the series is built from | levels, where the source distinguishes them |
| currency | `currency` = `native` \| `usd` | FX conversion, truncating to the FX history | levels; warns when truncated |

`axis` is the one control that changes no number, and `cli.py` says so out loud: *"a log axis changes
how a level is drawn, not what it is."* The bar must therefore **not** pretend it changes the
statistics — it changes the drawing, and its explanation popover (D11) is where that is stated.

## 5. The frontend layout this phase creates

Everything under `frontend/src/` is new except the five files named in §1, three of which are
rewritten or extended. The shape follows the description's "Suggested layout" (`pages, components,
charts, api client, glossary content`) with `screens/` for the tab hosts.

```
frontend/src/
  App.tsx                    # rewritten: mounts Shell, keeps an h1 and the not-advice footer
  App.test.tsx               # updated: same h1 assertion, plus a shell smoke assertion
  index.css                  # rewritten: token custom properties + base styles
  test-setup.ts              # extended: canvas getContext stub, ResizeObserver, matchMedia
  api/
    types.ts                 # mirrors: Basis, Deflation, Currency, Axis, CrashKind, Measure, Key,
                             # PACE_BANDS, URGENCY_BANDS, RuleInputName, FLAGS
    client.ts                # one typed function per route the shell uses; no fetch outside it
    client.test.ts
    __fixtures__/            # recorded from the offline ingest, committed, used by every test
      markets.json  series_sp500.json  stats_sp500.json
      episodes_sp500.json  pace_sp500.json  settings.json  view_contract.json
  format/
    numbers.ts               # percent, ratio, dayCount, level, isoDate, delta
    statistics.ts            # the 18-key unit table: label, unit, digits
    numbers.test.ts
    statistics.test.ts
  glossary/
    model.ts                 # Explanation {what, highLow, caveat, seeAlso}; total-mapping types
    entries.ts               # every Key, flag, band, rule input and control
    model.test.ts
  components/
    Explain.tsx              # the "?" popover: aria-expanded, Escape, focus, glossary link
    Explain.test.tsx
  styles/
    tokens.ts                # palette, type scale, spacing, chart colours — the source of truth
    tokens.test.ts
  shell/
    router.ts                # pushState/popstate, /markets/:id/:tab
    router.test.ts
    Shell.tsx                # header + rail + main; the layout grid
    LeftRail.tsx             # grouped by asset class, health dot, pace badge, sparkline
    Sparkline.tsx
    TabStrip.tsx             # Overview | Peaks & crashes | Statistics | Backtest | Data & quality
    Shell.test.tsx
  screens/
    OverviewTab.tsx          # phase 6's host: the chart panel; phase 7 fills the rest
    PlaceholderTab.tsx       # the four tabs phase 7 owns, named and honest
  charts/
    option.ts                # buildOption(view, series, episodes) -> EChartsCoreOption (pure)
    option.test.ts
    MarketChart.tsx          # thin mount: SVG init, setOption, ResizeObserver, dispose
    MarketChart.test.tsx
  controls/
    view.ts                  # ViewState (12 fields) + toQuery/fromQuery + DEFAULT_VIEW
    view.test.ts
    ControlBar.tsx           # the eleven controls of §4.2 in three labelled groups
    ControlBar.test.tsx
```

## Milestones

Eight milestones. The tier is what proves each one: `typecheck` for the two milestones whose work is
a typed contract (the dependency and the API surface), `test` for the six whose work is behaviour.
`test` runs vitest and pytest together, so a milestone whose tier is `test` also proves `make lint`
and the whole backend suite still pass on the way through.

### 1. The chart dependency, the jsdom test harness, and the red typecheck gate repaired

Pins `echarts@6.1.0` exactly in `package.json` and `package-lock.json` so `npm ci` stays reproducible, extends `test-setup.ts` with the `HTMLCanvasElement.getContext` stub, a `ResizeObserver` stub and a `matchMedia` stub that §2.2 and §2.6 prove are needed, and fixes the three pre-existing mypy errors in `test_api_refresh.py` so `make typecheck` is green for the first time since phase 5 landed.

**Files:** frontend/package.json, frontend/package-lock.json, frontend/src/test-setup.ts, backend/tests/test_api_refresh.py

**Tier:** typecheck

### 2. The API client and the typed payload surface

Adds `api/types.ts` mirroring the backend's closed vocabularies — `Basis`, `Deflation`, `Currency`, `Axis`, `CrashKind`, the 18-member `Key` union, the 5 pace and 4 urgency bands, the 6 rule-input names, the 13 flags — plus `api/client.ts` with one typed function per route the shell consumes (`markets`, `series`, `stats`, `episodes`, `pace`, `settings`) that builds its query string from a `ViewState` and turns a `404`/`409`/`422` body into one typed refusal the UI can render, and commits the payload fixtures recorded from the offline ingest that every later frontend test reads.

**Files:** frontend/src/api/types.ts, frontend/src/api/client.ts, frontend/src/api/client.test.ts, frontend/src/api/__fixtures__/markets.json, frontend/src/api/__fixtures__/series_sp500.json, frontend/src/api/__fixtures__/stats_sp500.json, frontend/src/api/__fixtures__/episodes_sp500.json, frontend/src/api/__fixtures__/pace_sp500.json, frontend/src/api/__fixtures__/settings.json, frontend/src/api/__fixtures__/view_contract.json, backend/tests/test_frontend_view_contract.py

**Depends-on:** 1

**Tier:** typecheck

### 3. Number, date and statistic formatting from one unit table

Adds `format/numbers.ts` (percent, ratio, day count, level with adaptive decimals, ISO and human dates, signed deltas, and an explicit em-dash for `null`) and `format/statistics.ts`, the single place that says which of the 18 statistics is a fraction and which is a day count — 16 and 2 respectively — with a label and digit count per key, so no call site ever decides a unit for itself.

**Files:** frontend/src/format/numbers.ts, frontend/src/format/statistics.ts, frontend/src/format/numbers.test.ts, frontend/src/format/statistics.test.ts

**Depends-on:** 2

**Tier:** test

### 4. The explanation system: content model, total coverage, and the popover

Adds `glossary/model.ts`, where an `Explanation` is exactly what the description demands — what it is, what a high or low value suggests, and what it does not tell you, all three required — with total-mapping types for the 18 statistics, 13 flags, 9 bands, 6 rule inputs and every control in §4.2, adds `glossary/entries.ts` filling all of them in plain language with the in-sample and not-advice framing where it belongs, and adds `components/Explain.tsx`, the "?" popover that renders all three sections and links to the glossary, keyboard-closable and reachable by accessible name.

**Files:** frontend/src/glossary/model.ts, frontend/src/glossary/entries.ts, frontend/src/glossary/model.test.ts, frontend/src/components/Explain.tsx, frontend/src/components/Explain.test.tsx

**Depends-on:** 2, 3

**Tier:** test

### 5. The visual identity: design tokens and the base layer

Adds `styles/tokens.ts` as the single source for the dark-first restrained palette, the typographic scale, the spacing scale, the border and shadow values and the categorical chart colours ECharts will read, and rewrites `index.css` to expose them as custom properties with the base reset, focus-visible ring and reduced-motion rule, so the look is deliberate rather than the browser default.

**Files:** frontend/src/styles/tokens.ts, frontend/src/styles/tokens.test.ts, frontend/src/index.css

**Depends-on:** 1

**Tier:** test

### 6. The app shell: layout, history router, left rail and tab structure

Rewrites `App.tsx` around a `Shell` with a persistent header, the left rail and the main pane, adds the hand-rolled history router for `/markets/:id/:tab` with `/` redirecting to the first curated market, the rail grouped by asset class with each row's health dot, pace badge and sparkline, and the five-tab strip with Overview live and the other four hosted by a named placeholder.

**Files:** frontend/src/App.tsx, frontend/src/App.test.tsx, frontend/src/shell/router.ts, frontend/src/shell/router.test.ts, frontend/src/shell/Shell.tsx, frontend/src/shell/LeftRail.tsx, frontend/src/shell/Sparkline.tsx, frontend/src/shell/TabStrip.tsx, frontend/src/shell/Shell.test.tsx, frontend/src/screens/PlaceholderTab.tsx

**Depends-on:** 2, 3, 4, 5

**Tier:** test

### 7. The view model and the pure chart option: every control has a defined effect

Adds `controls/view.ts` — the 12-field `ViewState` mirroring `SeriesViewQuery`, `DEFAULT_VIEW`, and one `toQuery`/`fromQuery` pair that omits defaults — and `charts/option.ts`, the pure `buildOption` that turns a view, a series and an episode list into an `EChartsCoreOption`: time axis, log or linear, rebased or absolute, the LTTB-sampled curve, the client-computed moving-average overlay of D6, the episode `markArea` spans, and a `dataZoom` pair reading the view's window.

**Files:** frontend/src/controls/view.ts, frontend/src/controls/view.test.ts, frontend/src/charts/option.ts, frontend/src/charts/option.test.ts

**Depends-on:** 2, 3, 5

**Tier:** test

### 8. The chart component and the full control bar, driving a real series

Adds `charts/MarketChart.tsx` as the thin SVG mount that re-renders on option change and disposes on unmount, `controls/ControlBar.tsx` with all eleven controls of §4.2 in three labelled groups each carrying its `Explain`, and fills `screens/OverviewTab.tsx` so the tab fetches series, stats and episodes, holds one `ViewState`, writes it to the URL, and lets every control — picker, drag-to-zoom, crash switch, slider, K, axis, rebase, moving average, real, total return and currency — change the drawn series and the readout beside it.

**Files:** frontend/src/charts/MarketChart.tsx, frontend/src/charts/MarketChart.test.tsx, frontend/src/controls/ControlBar.tsx, frontend/src/controls/ControlBar.test.tsx, frontend/src/screens/OverviewTab.tsx

**Depends-on:** 2, 3, 4, 5, 6, 7

**Tier:** test

## 6. Tests and verification

### 6.1 What each new test module asserts

| File | Asserts |
| --- | --- |
| `test-setup.ts` (extended) | not a test but the harness: `getContext` returns `null` so ECharts' capability probe is silent, `ResizeObserver` is constructible and its callback is invokable, `matchMedia` answers a `MediaQueryList`. Without these, §2.2's canvas noise masks real failures |
| `backend/tests/test_frontend_view_contract.py` | `view_contract.json`'s 12 names and defaults equal `SeriesViewQuery`'s field names and defaults, field for field — the cross-language pin of D7. A thirteenth view setting added server-side fails here rather than as a silently ignored browser control |
| `client.test.ts` | each function requests the path and query the API defines; defaults produce **no** query string at all; `null` is omitted rather than sent as `"null"`; a `409` becomes a typed refusal carrying the server's `detail`; a `422` keeps `loc` so the bar can name the offending parameter; a network failure is one error type, not a throw into React |
| `numbers.test.ts` | a fraction formats as a percent (`0.9967` → `99.7%`, `-0.0381` → `-3.81%`), a day count formats as days and never as a percent, `null` is an em-dash and never `0`, `0` formats as `0` and not as an em-dash, a large day count gets thousands separators (`9137` → `9,137 days`), and negative zero does not print as `-0` |
| `statistics.test.ts` | all 18 `Key`s resolve to a formatter, exactly 2 of them are day counts and 16 are fractions; every key's label is non-empty; a key missing from the table is a compile error, which is asserted by the type of the table rather than at runtime |
| `model.test.ts` | every one of the 18 statistics, 13 flags, 5 pace bands, 4 urgency bands, 6 rule inputs and 11 controls has an entry; every `Explanation` has a non-empty `what`, `highLow` and `caveat`; the glossary's key set equals the committed `stats_sp500.json` fixture's `statistics` keys, so the frontend cannot fall behind the backend's `Key` |
| `Explain.test.tsx` | the trigger has an accessible name naming its subject; the popover is absent until opened; all three sections render when it is; `Escape` closes it and focus returns to the trigger; clicking the glossary link emits the entry's id; the caveat section is present for every entry the component is driven with |
| `tokens.test.ts` | every colour is a valid hex/oklch value; no two categorical chart colours are identical; the contrast of each text token against its background token meets 4.5:1 for body text — computed in the test, because "readable on a laptop" is a claim and not a preference |
| `router.test.ts` | `/markets/sp500/overview` parses to `{id: "sp500", tab: "overview"}`; an unknown tab falls back to `overview`; `/` resolves to the first curated market; `navigate` calls `pushState` and a `popstate` event re-reads the location; `test_static.py`'s already-asserted `/markets/btc/overview` shape is the one produced |
| `Shell.test.tsx` | all 21 markets render grouped under their asset classes in registry order; a `measure: yield` row renders with **no** pace badge and an honest label rather than a blank; a row with `health: null` still renders (never-landed, not omitted); each row links to its market; the tab strip renders five tabs and marks the current one; the not-advice footer survives the rewrite |
| `view.test.ts` | `DEFAULT_VIEW` serialises to an empty query string; each of the 12 fields round-trips through `toQuery`→`fromQuery`; `null` is omitted; a rebase date, a moving-average window, a threshold and a `k` all survive as their own parameters and none is aliased to another |
| `option.test.ts` | the axis is `'time'` and never `'category'`; `axis: 'log'` sets `yAxis.type: 'log'` and `'linear'` sets `'value'`; the series carries `sampling: 'lttb'`; the moving-average overlay's last point **equals `/stats`'s `moving_average_level`** and its first `window-1` points are absent, not zero; the episode spans appear as `markArea` ranges on the view's dates and disappear when the list is empty; a zoomed view narrows the `dataZoom` window to that view's dates; an empty series yields an option that draws nothing rather than throwing |
| `MarketChart.test.tsx` | the component renders an `<svg>`; disposing on unmount does not throw; changing the `option` prop re-renders without re-initialising; a resize does not throw. The renderer is asserted to be SVG so a future default change cannot silently reintroduce §2.2 |
| `ControlBar.test.tsx` | each of the eleven controls is reachable by accessible name; changing the date pickers emits `start`/`end`; the crash switch reveals the K input and hides the threshold slider; the threshold slider is bounded by the resolved crash default; rebase, moving average, real, total return and currency each emit their own field and nothing else; the axis control emits `axis` and is labelled as display-only |
| `OverviewTab.test.tsx` | with a stubbed `fetch` serving the committed fixtures, the tab requests series, stats and episodes for the routed market; changing each control issues the expected request and the drawn option changes; **drag-to-zoom writes the picked window back into the two date inputs**; a `tnx` route renders the 409 message and no chart; an inverted range renders the 409 beside the pickers rather than a blank chart; a `422` highlights the control its `loc` names |

Three of these carry more weight than the rest and deserve naming:

- **The overlay equality in `option.test.ts`** is what stops the browser inventing an average the
  server disagrees with. Both numbers are already on the wire (§2.5), so this costs one assertion and
  closes a whole class of silent divergence.
- **The inverted-range 409 in `OverviewTab.test.tsx`** records §2.9's least obvious finding: a window
  with fewer than two points is `NotAnalysable`, so treating 409 as "broken series" would show a
  scary state for a perfectly ordinary user action.
- **The drag-to-zoom write-back** is the assertion that makes D3 real. A time axis is only better than
  a category axis if the zoom actually produces dates, and the probe shows it does.

### 6.2 Phase acceptance — the definition of done for phase 6

Run in this order:

1. `make typecheck` → **exit 0**. This is the first time since phase 5 landed: no new errors, and the
   three in `test_api_refresh.py` gone.
2. `make lint` → exit 0, `--deny-warnings` on the frontend, `ruff` and `ruff format --check` clean.
3. `make test` → exit 0, **above the 1517 passed / 2 skipped baseline**, with the same two still
   skipped and **no new skip**. Every new frontend test is offline: `fetch` is stubbed from the
   committed fixtures and nothing reaches the network.
4. `make build` → exit 0, and `frontend/dist` exists. `test_static.py`'s `needs_build` tests
   therefore **run** rather than skip, which is the one place this phase can change the skip count
   in the good direction.
5. `make offline-ingest` then `make run`; open `http://127.0.0.1:8000`. **The phase's transcript, by
   hand:**
   - `/` redirects to a market and the rail shows 21 markets in seven asset classes, each with a
     health dot and (where analysable) a pace badge and a sparkline.
   - Click `S&P 500` → Overview → a chart of 24 833 points draws in well under a second, with the
     episode spans shaded.
   - Move the **from** picker to 2015 → the curve, the point count and the readout change.
   - **Drag** on the chart → the two date pickers move to the dragged window, and letting go leaves
     them there.
   - Flip the **crash definition** to volatility → the K input appears, the slider hides, and the
     shaded spans change. Flip back.
   - Drag the **threshold slider** → spans appear and disappear at the boundary.
   - **Log** → the axis compresses and every level in the readout is unchanged (the one control that
     must not move a number).
   - **Rebase** → levels become ~100 at the anchor and the shape is unchanged.
   - **Moving average** 200 → an overlay line appears, and the readout's average matches it.
   - **Real** → the curve starts in 1947 with a CPI warning; **total return** and **USD** on `DAX`
     change the levels and the warnings.
   - Every one of those controls has a "?" that opens three sections and closes on Escape.
6. Reload the page on a deep link (`/markets/gold/statistics`) → the shell loads and the tab is
   selected, which is `_mount_frontend`'s fallback plus the router agreeing.
7. Click the `tnx` row (the yield context series) → an honest "a yield has no drawdown" panel, no
   chart, no console error.
8. `make test` again with the network unavailable → passes.

Step 5 is the phase's exit condition as a sequence of human actions, and step 5's log/linear line is
the one a reviewer should check most carefully: it is the only control that must change the picture
and not the numbers.

### 6.3 Gate integrity check

Per the house habit, prove each tier can fail. Inject and revert:

- an unannotated export in `api/client.ts` → must fail `typecheck`;
- an unused import in `charts/option.ts` → must fail `lint`;
- a 13th field added to `view_contract.json` → must fail the backend contract test;
- `DEFAULT_VIEW` given a non-default `axis` → must fail `view.test.ts`'s empty-query assertion;
- the overlay computed with `min_periods=1` → must fail the `moving_average_level` equality;
- the chart built with a category axis → must fail `option.test.ts`'s axis assertion **and** the
  drag-to-zoom write-back test;
- a `null` statistic formatted as `0` → must fail `numbers.test.ts`;
- a `Key` removed from `statistics.ts` → must fail `typecheck`, which is the point of D10;
- `CanvasRenderer` restored → must fail `MarketChart.test.tsx` on the thicket of §2.2.

## 7. Risks and edge cases

**R1 — `make typecheck` is red at HEAD, and this is the phase's biggest process risk.** If milestone 1
does not repair the three `test_api_refresh.py` errors, every later `typecheck` or `test` run reports
a failure that predates the phase and reviewers learn to ignore the gate. Milestone 1 owns it, and
§6.2's step 1 is where its absence is visible.

**R2 — the rail's sparklines cost ~1.7 s and 182 KiB if fetched naively** (§2.8). Twenty-one series
requests on top of a 360–650 ms `/api/markets` call is the slowest thing in the phase and the only
part a person will notice on load. Mitigations, in order of preference: fetch each sparkline lazily
as its row mounts, cap the window to one year (~16–20 KiB each), and render the badge and name first
so the rail is usable while sparklines fill in. §9 Q2 asks for the decision; a new backend endpoint is
the alternative and belongs to no phase.

**R3 — the moving-average overlay is the one number the browser computes** (§2.5, D6). If it diverges
from `adjust.moving_average`, a chart and a statistic beside it will disagree and nothing else will
notice. The `moving_average_level` equality in `option.test.ts` is the whole mitigation, and it must
test the **last** value plus the warm-up length, because those are the two places a naive
implementation differs (`min_periods=1` fills the warm-up; `rolling` centred shifts the series).

**R4 — a time axis plus `dataZoom` plus a fetch per change is a feedback loop waiting to happen.**
Dragging fires `datazoom` continuously; each event writing `start`/`end` into state and re-fetching
would issue dozens of requests per drag. Throttle the write-back and fetch on settle (the probe shows
ECharts' own `throttle: 20` on the zoom, which helps but does not solve it), and keep the drawn
window client-side while the request is in flight so the chart never stutters back.

**R5 — `tnx` is a registry entry that cannot be charted at all.** It appears in the rail (it has
health, a name and a flag `yield_series`) and every analysis route answers 409 for it (§2.9). The rail
row must render without a badge and the tab must explain why rather than showing an error. This is the
standing case of "broken series are flagged, never silently dropped" and the UI is where that
promise is kept or broken.

**R6 — `start > end` is a 409, not a 422** (§2.9), so the client's error handling must not map 409 to
"series unavailable". Two very different user actions — picking an empty window and opening a yield
series — share one status, and only the message text distinguishes them.

**R7 — `rebase_at` with no explicit date needs a convention.** The default must be the window start
(the first visible bar), computed client-side, and it must survive a window change: rebasing to a
stale anchor after the user drags would silently show a curve whose 100 is off-screen. §9 Q5.

**R8 — ECharts doubles the bundle** (§2.1: 219.87 kB / 68.76 kB gzip) and the imports must stay
submodule-scoped. `import * as echarts from 'echarts'` would pull every chart type and roughly triple
it. `option.test.ts` running on a pure function makes this a build-size concern only, but the imports
in `MarketChart.tsx` are worth a review comment.

**R9 — `verbatimModuleSyntax` and `noUnusedLocals` are strict**, and ECharts' `.d.cts` types mean
every type-only import must be `import type` while every value must not be. The probe passed, but a
`noUnusedParameters` violation on an unused React prop is a `typecheck` failure, not a warning.

**R10 — the `App.test.tsx` h1 assertion.** The rewrite keeps an `h1` in the shell header (there should
be one for accessibility anyway), so the existing test stays green. If a future design removes it,
that test is the thing that says so.

**R11 — the fixtures are the only thing standing between the tests and the server.** They are recorded
once from the offline ingest and committed. If the API's payload shape changes in a later phase, the
fixtures go stale silently and the frontend tests keep passing against yesterday's world. The
`view_contract.json` backend test covers the *query* vocabulary; the *response* shape has no such pin,
and §9 Q4 asks whether to add one.

## 8. Open questions that need a decision

**Q1 — routing: hand-rolled history router (recommended) or `react-router-dom`?** D8 proposes ~50
lines using `pushState`/`popstate`, which §2.6 proves works in jsdom and which `test_static.py` already
exercises through the SPA fallback. Adding `react-router-dom` brings nested routes, links and a
well-tested `popstate` handling for one dependency and ~15 kB. The repository's habit (phase 1 chose
`oxlint` over ESLint specifically to avoid a plugin-resolution dance) points at hand-rolled; a person
who expects to grow the route tree in phases 7 and 8 may prefer the library. **Recommend hand-rolled.**

**Q2 — the rail's sparklines: lazy per row, a fixed short window, or a new backend endpoint?** R2
measures 1.7 s and 182 KiB for 21 one-year windows on top of the rail's own cost. Lazy per row and a
capped window are both free and are what this plan assumes. A dedicated `/api/markets/sparkline`
route returning 21 decimated arrays in one response would be much faster and is a backend change that
the description does not schedule. **Recommend lazy per row, one-year window, no new route.**

**Q3 — should the moving average be drawn client-side (recommended) or added to `/series`?** D6 takes
the client-side route because phase 5 deliberately left the overlay out, the arithmetic is four lines,
and `/stats` already publishes a value to check against. The alternative is a one-field addition to
`SeriesResponse`, which is a backend change and would duplicate a number that already exists.
**Recommend client-side, with the equality test.**

**Q4 — keep the two cross-language contract pins?** `test_frontend_view_contract.py` (§4.1) pins the
*query* vocabulary. A second one pinning the *response* key set of `/stats` against
`stats_sp500.json` would close R11. Both are backend test files in a frontend phase; both are cheap.
**Recommend keeping the query pin and adding the response pin.**

**Q5 — what should "rebase to 100" anchor on by default?** Options: the window start (recomputed as
the window moves — R7), a fixed default date, or "off until the user picks a date". The window start
is the most useful and the only one that keeps 100 on-screen; it also means the control's explanation
has to say the anchor moves. **Recommend the window start, stated in the popover.**

**Q6 — does the phase-ending screen show a small readout of series facts?** D12 proposes a strip with
the point count, the first and last dates and levels, and the two moving-average numbers, so "every
control working" is *visible* without building phase 7's 18-statistic block. Without it, several
controls (real, total return, currency) change the curve but have no number beside them to confirm it.
**Recommend the strip, and explicitly not the stat block.**
