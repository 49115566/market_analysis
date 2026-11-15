# Phase 9 Implementation Plan — Hardening, end-to-end verification and docs

## 1. Where the repository actually is

Measured on this tree at `8c61bb6` (*Build milestone 10 of phase 8: The add-a-market flow in the
rail, and the health it reports*), after `make setup` from the committed lockfiles. Node 24.18.0,
Python 3.12.3, `uv` present, 20 CPUs.

| Command | Result |
| --- | --- |
| `make typecheck` | **exit 0** — `tsc -b --noEmit`, then mypy `Success: no issues found in 90 source files` (22 s) |
| `make lint` | **exit 1** — oxlint reports `0 warnings and 0 errors`, then ruff fails with **3 × E501**: `app/api/compare.py:217` and `:218` (102 and 101 > 100), `tests/test_api_compare.py:399` (101 > 100) |
| `make test`, backend half | **exit 0** — `1644 passed, 2 skipped, 1 warning in 343.04s` |
| `make test`, frontend half | **exit 1 under load** — `831 passed, 1 failed` of 832. `src/screens/PeaksTab.test.tsx` → *"switches the crash definition from the alternate table without a second request"* `Test timed out in 5000ms`, at 30 spawned workers on a 20-CPU box. The same file passes **22/22 isolated** in 10.8 s. This is the load starvation `frontend/vite.config.ts`'s own comment describes, not a regression of the assertion |

The 2 skips are `test_static.py`'s `needs_build` tests, which run once `frontend/dist` exists.

**So the honest starting position is: one tier is red, and another is green only when the machine is
idle.** Definition-of-done item 11 ("all test tiers pass") is therefore false at this commit, and
phase 9 cannot claim it without repairing both. That is hardening work, and it comes first
(milestones 1 and 2) because every later milestone's proof runs on these tiers.

### 1.1 Measured performance on full histories

An offline ingest into a scratch database (21 series, 3.6 s) then one `TestClient` call per route,
`sp500` carrying 24 833 rows:

| Route | Cold | Warm | Payload |
| --- | --- | --- | --- |
| `GET /api/markets` | 1 376 ms | — | 14 KiB |
| `GET /api/health` | 87 ms | — | 6 KiB |
| `GET /api/markets/sp500/series` | 1 097 ms | 254 ms | 745 KiB |
| `GET /api/markets/sp500/stats` | 17 ms | 16 ms | 2 KiB |
| `GET /api/markets/sp500/episodes?both=true` | 442 ms | — | 7 KiB |
| `GET /api/markets/sp500/peaks` | 392 ms | — | 16 KiB |
| `GET /api/markets/sp500/pace` | 19 ms | — | 2 KiB |
| `POST /api/markets/sp500/backtest` (contributions) | **4 346 ms** | — | 1 205 KiB |
| `GET /api/compare?markets=sp500,gold,dax` | 513 ms | — | 1 216 KiB |
| `GET /api/compare` (8 markets, the cap) | 1 056 ms | — | 2 530 KiB |

Every read route is under 1.4 s cold. **The backtest is the one outlier at 4.3 s**, ten times the
next-slowest route, and it is the single number phase 9's performance check has to confront rather
than round off.

### 1.2 What already exists and is reused unchanged

| Path | What it gives phase 9 |
| --- | --- |
| `backend/app/api/health.py` (130 lines) | `GET /api/health` → `HealthResponse{status, as_of, stale, offline, stale_series, unlanded_series, refresh_in_progress, series[]}`. Complete, tested, and **unused by the browser** |
| `backend/app/api/refresh.py` (869 lines) | `POST /api/refresh` (202 `{run_id, status}`), `GET /api/refresh/{run_id}`, `GET /api/refresh/latest`, SSE `/{run_id}/events`. `RefreshSnapshotOut{run_id, status, mode, started_at, finished_at, note, total, ok, failed, skipped, seeded, series[], summary}`, and `RefreshSeriesRowOut{slug, kind, source, rows, flags, skipped, message}` |
| `backend/app/ingest/refresh.py`'s `_report_failure`, `FLAG_ALL_SOURCES_FAILED`, `FLAG_UNVERIFIED` | The one failure record: a series no source answered keeps its rows, gains the flags, and its failed status never starts the TTL, so the next run retries it |
| `frontend/src/screens/AddMarketPanel.tsx` | The one existing progress surface: `REFRESH_POLL_INTERVAL_MS = 1000`, `REFRESH_POLL_LIMIT = 120`, `endingFor()`, `seriesRow()`, and the "a closed run keeps a stale `running` status" guard (`status === 'running' && finished_at === null`) |
| `frontend/src/api/client.ts` (470 lines) | `request<T>(path, query, write?)` with one `JsonWrite = {method: 'POST'|'PUT'|'DELETE', body?}`, the 204 branch, and 19 exported functions. `refresh()` and `refreshSnapshot()` exist; **`health()` and `refreshLatest()` do not** |
| `frontend/src/shell/Shell.tsx` (456 lines) | `useMarkets()` with a generation counter, `PageNav`, `TabBody`, and `onGlossary` — the one real glossary callback |
| `frontend/src/shell/LeftRail.tsx` | `FLAG_SEVERITY: Record<Flag, Severity>` — total by construction, so a 13-flag vocabulary cannot render an ungraded dot |
| `frontend/src/glossary/` | 70 entries over 7 namespaces, `model.test.ts` pinning **exactly 70**, and `Explanation`'s four-part shape |
| `backend/tests/test_offline_mode.py`, `test_no_network.py` | Offline proven at the ingest layer: the bundle resolves all 21 series, and `conftest.py`'s autouse block makes any real socket raise |
| `backend/tests/test_static.py`'s `needs_build` | The house precedent for a test that skips until `frontend/dist` exists — the pattern milestone 5 reuses for Playwright |
| `.agent/checks.json` | Three tiers: `typecheck`, `lint`, `test` → `make typecheck`, `make lint`, `make test` |

## 2. What the probes showed: the gaps that shape this plan

### 2.1 **Definition-of-done 10 has no user interface at all. Decisive.**

Item 10 asks for "refresh … with visible per-series progress, a freshness indicator, staleness
beyond one day surfaced, and failures flagged rather than swallowed". The backend does all four.
The browser does **none** of them:

- `frontend/src/api/client.ts` has **no `health()` function**. `/api/health` — the route that carries
  `as_of`, `stale`, `stale_series` and `unlanded_series` — is reachable from no screen.
- A grep for `refresh(` across the frontend's `.tsx` files finds **no caller**. `client.ts`'s own
  docstring says so: *"Nothing in phase 8 calls this … so its only proof today is a route
  assertion."*
- There is no "data as of" date anywhere in the UI. `as_of` appears only as a *pace badge's* read
  date (`LeftRail.tsx:405`, `PacePanel.tsx:192`), which is the date of an observation, not the
  freshness of the store.
- The only per-series progress in the app is inside `AddMarketPanel`, and it is scoped to the one
  market just added. Nothing shows a refresh of the registry.
- There is no global health panel. The description asks for one twice (§*Data layer*: "Displayed in
  a *Data & quality* tab **and in a global health panel**"; DoD 2: "flagged with the reason **in the
  health panel**"). The rail's per-row dots are the closest thing and they are per market.

This is not a polish item. It is the largest missing behaviour in the phase, and it is the reason
milestones 3 and 4 exist.

### 2.2 **The startup refresh is inert in the one command a person actually runs. Decisive for DoD 1.**

The description's *Data layer* says: "On startup, if anything is more than one day stale, the app
offers/does a background refresh — this is how the 'within 1 day' goal is met without a daemon."
`main.py`'s `_startup_staleness` implements it — but `refresh_on_startup` defaults to `False`, and
`make run` runs `uvicorn app.main:app`, which reaches `app = create_app()` at import with every
keyword defaulted. Phase 5's own module docstring records the consequence: *"`make run` therefore
leaves the knob at its default `False` — plan Q3's 'on in `make run`' needs a `Settings` key this
milestone does not own."*

So today the report is computed and stored on `app.state` and then read by nobody. Phase 9's
answer is the "**offers**" half of "offers/does": the panel from milestone 3 surfaces staleness and
offers a Refresh action. Whether `make run` should also *do* it is §8 Q2.

### 2.3 **`DATA.md` does not exist and the README has never described the interface. Decisive for DoD 12.**

`DATA.md` is absent. `README.md` is 812 lines and stops at phase 5: line 6 still reads "**Phase 5
status:**", and its section list — Prerequisites, Setup, Build and serve, The API, The three tiers,
Data ingestion, Analysis, Port and host, Directory layout, Without `uv`, Troubleshooting — contains
**no description of any screen**. The description's README contract is "setup, one-command run,
**what each screen does**", and three phases of interface work (6, 7, 8) have never been written up.

It is also now factually wrong in a checkable way:

| README says | Repository says |
| --- | --- |
| "twenty routes", four times (lines 7, 49, 57, 149) | `DECLARED_ROUTE_COUNT = 23` (`test_api_contracts.py:105`), and the test is named `test_the_declared_table_is_twenty_three_distinct_routes` |
| "777 passed, 2 skipped … for 779 passed" (lines 162–165) | backend alone is `1644 passed, 2 skipped`; frontend is 832 tests |
| "**Phase 5 status:**" (line 6) | eight phases are built |

A wrong README is worse than a short one, because DoD 12 asks for docs that are *accurate*.

### 2.4 There is no Playwright anything

No `@playwright/test` in `frontend/package.json` (the two `playwright` strings in
`package-lock.json` are Vitest's optional *peer*), no `playwright.config.ts`, no `frontend/e2e/`
directory, no `test:e2e` script, no `make e2e`. Browsers *are* cached in `~/.cache/ms-playwright`
(chromium 1194/1243/1248), so a run is possible locally — but the dependency still needs one
networked `npm install`, and after that the test must run with no network, per the description's
"Tests must run **without network access**, against committed fixtures".

### 2.5 `GET /api/refresh/latest` has a route and no client function

`client.ts` exports `refresh()` and `refreshSnapshot(runId)` and nothing for `/latest`. That route is
exactly what a page reload needs in order to resume watching a run somebody else started, and it is
what makes a "refresh already running as run 7" 409 actionable rather than a dead end.

### 2.6 The backtest is the performance outlier

§1.1: 4 346 ms against a next-slowest 1 376 ms. The existing ceilings are
`PACE_PASS_CEILING_SECONDS = 60`, `FULL_PASS_CEILING_SECONDS = 120`, `COMPARE_CEILING_SECONDS = 20`,
`PEAKS_CEILING_SECONDS = 5`, `CONTRIBUTIONS_CEILING_SECONDS = 30` — all analysis-layer or
single-route, and none of them bounds *every* route the browser calls on a full history. Phase 9's
job is to measure the set and record the numbers, not to optimize on a hunch.

### 2.7 The glossary's 70-entry pin constrains any new explanation

`frontend/src/glossary/model.test.ts` asserts `GLOSSARY_IDS` is **exactly 70** (18 + 13 + 5 + 4 + 6
+ 11 + 13). `ExplanationId` is a union of seven namespaced template types. A new freshness or
refresh surface that wants a "?" popover must therefore either reuse an existing id or
deliberately bump that pin and every total-by-construction record behind it. Milestones 3 and 4 are
written to **reuse** `flag:stale` and `flag:unverified`, whose prose already says what stillness and
a failed attempt mean, so the count stays 70. §8 Q3 records the alternative.

### 2.8 The description's phase-9 scope is wide, and most of it is verification

The phase sentence names six deliverables: the Playwright smoke test, an offline verification pass,
refresh-failure handling, a performance check, `README.md`/`DATA.md`, and a written pass over the
Definition of done. Two of those (docs, the DoD pass) are prose ending in a document, and three
measure something already built. **The build work is genuinely one feature — the freshness and
refresh surface of §2.1–2.2 — plus two baseline repairs.** The plan is therefore 10 milestones with
the feature in the middle, not an even spread.

## 3. Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | **Repair the baseline first, as two milestones with their own tiers** — the lint errors (tier `lint`) and the load flake (tier `test`) | §1. One tier is red and one is green only on an idle machine. Both are cheap to fix, and every later milestone's evidence runs through these commands. A phase whose last act is "all tiers pass" cannot start by inheriting two failures |
| D2 | **The freshness surface goes in the shell header, not on a screen** — one `HealthPanel` reading `/api/health`, visible on every route | The description asks for a *global* health panel and a prominent "data as of" date. The header is the only element every route shares (`Shell.tsx` renders it above the `page`/`market`/`unknown` branches), so "prominent" is a property of the frame rather than of one tab a reader may never open |
| D3 | **Two client functions complete the API surface: `health()` and `refreshLatest()`** | §2.1, §2.5. Both routes exist, are contract-tested and have no browser path. Adding them to `client.ts`'s one `request` is the only seam that does not create a second fetch path — the module's own header forbids one |
| D4 | **One poll implementation, extracted from `AddMarketPanel` into `useRefreshRun`** | The add flow already owns the exact logic a registry-wide refresh needs — interval, limit, the closed-run-with-`running` guard, the terminal `series_failed` row, the budget expiry. A second copy would drift the first time either is fixed. `AddMarketPanel`'s existing tests are the regression harness for the extraction, and they must pass untouched |
| D5 | **The Playwright smoke test runs inside `make test`, skip-guarded exactly as `test_static.py`'s `needs_build` does, and gets a `make e2e` target for running it alone** | Keeps `.agent/checks.json` at three tiers, keeps `make test` offline on a clean checkout (it skips rather than fails when `frontend/dist` or the browsers are absent), and still satisfies DoD 11's "one Playwright smoke test" when the pieces are present. No fourth tier, no new required setup |
| D6 | **The offline verification pass is a Playwright spec with the network blocked at the context, not a checklist** | §1.2's backend tests already prove the *ingest* is offline. DoD 3 asks that "offline mode runs **every screen**", which is a claim about the browser. A spec that walks each route with `context.route('**', abort)` and asserts content is evidence; a paragraph is an assertion |
| D7 | **The performance milestone measures and records; it optimizes only a route that breaches its ceiling** | §2.6. 4.3 s for a backtest is the number to publish and bound, not a call to optimise a working, tested, hand-checked path in a hardening phase. If a ceiling is breached, the plan names the lever (§8 Q4) rather than pulling it |
| D8 | **`DATA.md` is new; `README.md` is corrected and extended, not rewritten** | §2.3. The README's ingestion, API and analysis sections are detailed and correct apart from the counts; its failure is that it stops at phase 5 and never described a screen. Deleting good prose to write a shorter version would lose the most useful documentation in the repo |
| D9 | **The Definition-of-done pass is its own file, `DEFINITION-OF-DONE.md`, per item 1–12** | The phase must "end with a written pass over every item". Twelve items each needing a claim, a command and an observed result is a document, not a README section — and giving it its own path keeps milestone 10 from re-opening the file milestone 9 signs off |

## Milestones

### 1. The three lint errors: ruff is red at HEAD, and every later milestone runs through it

Fixes the 3 × E501 failures — `app/api/compare.py:217` and `:218`, `tests/test_api_compare.py:399` — by rewrapping the lines, with no change to behaviour and `ruff format --check` still clean. The oxlint half already reports 0 warnings and 0 errors.
**Files:** backend/app/api/compare.py, backend/tests/test_api_compare.py
**Tier:** lint

Work: rewrap three over-long lines (two in `compare.py`'s `_refuse_market_count` region, one in
`test_api_compare.py`'s expected-cells block) so no expression changes. Then confirm `make lint`
reports oxlint `0 warnings and 0 errors`, `ruff check .` clean, and `ruff format --check .` clean.

Proof: `make lint` exits 0. `make typecheck` still exits 0 — the rewrap must not change a type.
`test_api_compare.py`'s 40-odd cases still pass, because the one edited line is an expectation.

### 2. The test tier's load flake: one frontend file must not decide whether "all tiers pass" is true

Makes `make test` green on a loaded 20-CPU box by measuring the three levers in `frontend/vite.config.ts` and picking the smallest one that survives repeated full runs, recording the measured numbers in the comment that already explains the trade-off.
**Files:** frontend/vite.config.ts, frontend/src/screens/PeaksTab.test.tsx
**Tier:** test

The failure is specific and already diagnosed in the repository: `PeaksTab.test.tsx`'s "switches the
crash definition…" draws a real ECharts option, takes ~1.3 s alone, and is starved past the 5 s
default when 30 workers spawn for 30 files on 20 CPUs. `maxWorkers: '50%'` is already set and was
enough through phase 7; phase 8's twenty-sixth file tipped it over.

Work: reproduce it first (`make test` with the box loaded), then try, in order of least change —
(a) that one test's own `{ timeout }` argument, which is the narrowest fix and leaves the suite's
parallelism alone; (b) `isolate: false` in the Vitest config, which the runner itself reports as
~7 s faster; (c) a lower `maxWorkers`. Accept only a change that keeps the suite green over
**three consecutive full `make test` runs**, and put the measured before/after wall clock in the
config comment beside the existing `maxWorkers` rationale. If the chosen fix is (a), the file
already carries the precedent: `Shell.test.tsx:220` passes an explicit `{ timeout: 5000 }` to
`findByRole`.

Proof: `make test` exits 0 three times in a row on a loaded machine, with the frontend count
unchanged at 832 passing. A retry-only "fix" is not acceptable and the docstring must say why.

### 3. The freshness panel: `/api/health` reaches the browser, and the frame says how old the data is

Adds `health()` to the client with a recorded fixture, a `HealthPanel` in the shell header showing data-as-of, staleness, unlanded counts, offline state and refresh-in-progress, and a re-read after a refresh closes.
**Files:** frontend/src/api/client.ts, frontend/src/api/types.ts, frontend/src/api/client.test.ts, frontend/src/api/__fixtures__/health.json, frontend/src/shell/HealthPanel.tsx, frontend/src/shell/HealthPanel.test.tsx, frontend/src/shell/Shell.tsx, frontend/src/shell/Shell.test.tsx
**Tier:** test
**Depends-on:** 2

Work:

- `client.ts` gains `health(): Promise<ApiResult<HealthResponse>>` through the existing `request`
  with an empty query, plus a `HealthResponse` interface in `types.ts` mirroring
  `schemas.HealthResponse` field for field — `status`, `as_of`, `stale`, `offline`, `stale_series`,
  `unlanded_series`, `refresh_in_progress`, `series`. The `series` rows reuse the existing
  `SeriesHealthRow`.
- `frontend/src/api/__fixtures__/health.json` is **recorded, not hand-written**, per the house rule
  in `client.test.ts`: one `TestClient` call against a `make offline-ingest` database. `client.test.ts`
  gains the round-trip case that pins the fixture to the type.
- `HealthPanel.tsx` renders, from that payload: `Data as of <date>` (or an honest "no data stored"
  when `as_of === null`), a `N of M series are behind` line when `stale`, `<n> series have never
  loaded` when `unlanded_series > 0`, an **Offline** marker when `offline`, and a progress note when
  `refresh_in_progress`. Every string routes through `humanDate`/`pluralise`-style helpers from
  `format/numbers.ts`, and a null renders the em-dash rather than a fabricated zero — the rule
  `DataQualityTab` and `SettingsPage` already follow.
- Its "?" popovers reuse `flag:stale` and `flag:unverified` (§2.7), so `GLOSSARY_IDS` stays at 70 and
  `model.test.ts` is untouched. `onGlossary` is threaded from `Shell`, which already owns the one real
  callback.
- `Shell.tsx` renders `<HealthPanel …/>` in the header beside `PageNav`, so it is present on every
  route — including `/settings`, which is where a reader goes when the markets read itself failed.
- Three states, the same three `useMarkets` has: loading (silent or a one-line skeleton), failed (the
  API's own sentence, not a paraphrase), ready.

Proof: `HealthPanel.test.tsx` covers all four payload conditions — fresh, stale with a count,
nothing landed, offline — plus `refresh_in_progress`, and asserts `null` renders as a dash. A
`Shell.test.tsx` case asserts the panel appears on a market route **and** on `/settings`. The stub
in `Shell.test.tsx` gains a `/api/health` branch, which is what keeps every existing case honest.

### 4. The manual refresh: a trigger, per-series progress, and failures flagged rather than swallowed

Wires `POST /api/refresh` to a header control, shows the run's per-series rows and closing summary through a shared `useRefreshRun` extracted from `AddMarketPanel`, resumes a run via `/api/refresh/latest`, and renders every refusal the route can answer with.
**Files:** frontend/src/api/client.ts, frontend/src/api/types.ts, frontend/src/api/client.test.ts, frontend/src/screens/useRefreshRun.ts, frontend/src/screens/useRefreshRun.test.ts, frontend/src/screens/RefreshPanel.tsx, frontend/src/screens/RefreshPanel.test.tsx, frontend/src/screens/AddMarketPanel.tsx, frontend/src/shell/Shell.tsx, frontend/src/shell/Shell.test.tsx
**Tier:** test
**Depends-on:** 3

Work:

- `client.ts` gains `refreshLatest(): Promise<ApiResult<RefreshSnapshotOut>>` (§2.5), so a 409 that
  says "a refresh is already running as run 7" can be turned into a link to that run.
- **The extraction (D4).** `useRefreshRun` takes a `run_id` (or `null`), polls
  `refreshSnapshot` at `REFRESH_POLL_INTERVAL_MS`, stops on `REFRESH_POLL_LIMIT`, and returns
  `{snapshot, ending, expired}` with the existing `endingFor`/`seriesRow` helpers moved beside it.
  `AddMarketPanel` is rewritten onto it **with its behaviour unchanged** — its test file must pass
  without a single edit, and that is the milestone's real proof that the extraction was faithful.
- `RefreshPanel.tsx`: a Refresh button calling `refresh({})`, a "Force" variant calling
  `refresh({force: true})` for the TTL case, a disabled state while `refresh_in_progress`, and the
  run rendered as a list of `slug → ok | skipped | failed`, each failed row showing its `flags`
  (graded by the existing `FLAG_SEVERITY`) and its `message`. The closing summary prints
  `ok / failed / skipped of total`, and a partial run names what the budget never attempted — the
  `not attempted: …` sentence the CLI already composes.
- **Refresh-failure handling, enumerated.** Every refusal the route can answer gets a rendered
  sentence and no unhandled rejection: **409** "a refresh is already running" (plus the link to
  `/api/refresh/latest`), **409** "no schema, run `make ingest` first" on a fresh checkout, **400**
  for an unknown `only` (not reachable from this control, but the client returns the server's text
  either way), and a `network` failure when the process is offline. A per-series failure is **not** an
  error state of the panel: the run finished, one series did not, and the row says so with its
  reasons — which is the distinction `_report_failure` was built for.
- After a run closes, the panel asks parent to reload markets **and** re-reads health, so the
  freshness panel from milestone 3 reflects the new `as_of` without a page reload.

Proof: `useRefreshRun.test.ts` covers interval, limit expiry, the closed-run-with-`running` guard,
and a `series_failed` terminal row. `RefreshPanel.test.tsx` covers the 409-already-running path, a
`partial` summary naming unattempted series, one failed series among good ones, and the no-schema
409 sentence. The untouched `AddMarketPanel.test.tsx` is the extraction's regression gate.

### 5. The Playwright smoke test: load → pick market → change window → the chart updates

Adds `@playwright/test`, a config that serves the app offline from a built `dist` and an ingested scratch database, one four-step spec, a `make e2e` target, and a skip guard so `make test` stays green and offline on a clean checkout.
**Files:** frontend/package.json, frontend/package-lock.json, frontend/playwright.config.ts, frontend/e2e/smoke.spec.ts, Makefile
**Tier:** test

Work:

- One devDependency (`@playwright/test`), one script (`test:e2e`), and a `frontend/e2e/`
  directory outside `tsconfig.app.json`'s `include` so `tsc -b --noEmit` does not typecheck it
  against the browser `lib` — either a third project reference or an `exclude`. This is the one place
  the harness can accidentally break `make typecheck`, so it is stated rather than discovered.
- `playwright.config.ts`'s `webServer` runs a scratch database into existence and then the real
  process, offline: offline ingest into `DB_PATH`, then `make run PORT=<free port>` with `OFFLINE=1`.
  The `dist` the server serves is the `make build` output, so the smoke test exercises the shipped
  bundle rather than the dev server.
- `smoke.spec.ts`, the four steps the description names, in order: (1) the shell loads — `h1` "Market
  Analysis", the rail's markets, the not-advice footer verbatim; (2) pick a market — click a rail
  row and assert the URL and the Overview tab; (3) change the window — set the **From** date input
  (`#control-start`, whose accessible name is "From"; `#control-end` is "To"); (4) the chart updates —
  assert the change is observable *and specific*: the URL carries the new `start`, and the drawn
  series is shorter than before. The honest way to read the drawn option is the ECharts instance on
  the container (`role="img"`, `aria-label` from `MarketChart`'s `label` prop), not a screenshot
  diff — a pixel baseline is a test that fails on a font update and proves nothing about the data.
- **The skip guard (D5).** The spec is collected only when `frontend/dist` exists and a Chromium
  build is present; otherwise it skips, exactly as `test_static.py`'s `needs_build` does, and the
  README's tier table says so. `make e2e` is the unconditional spelling, and it *fails* rather than
  skipping.

Proof: `make e2e` runs the four steps green against a real server. `make test` stays exit 0 on a
clean checkout with the spec reported as skipped, and stays exit 0 after `make build` with it
running. Both directions are asserted, because only one of them is the common case.

### 6. The offline verification pass: every screen, with the network blocked

Walks every route in a browser context whose network is aborted at the `fetch`/route layer, asserting each screen renders its real content from the bundled dataset, and records the pass as a document with what was checked and what it does not prove.
**Files:** frontend/e2e/offline.spec.ts, frontend/playwright.config.ts, docs/offline-verification.md
**Tier:** test
**Depends-on:** 3, 4, 5

Work:

- The spec reuses milestone 5's `webServer`, but every test blocks the network at the context:
  `page.route('**', …)` aborts anything that is not `127.0.0.1`. The app is served with `OFFLINE=1`,
  so `health().offline` is true and milestone 3's Offline marker is on screen — the pass demonstrates
  that the app *says* it is offline rather than only that it happens to work.
- Screens covered, one assertion each that is content rather than a 200: the rail and Overview (a
  real headline statistic and a drawn chart), Peaks & crashes (an episode row), Statistics (the 18
  keys), Backtest (both modes produce curves and the **in-sample** label is on screen), Data &
  quality (source, range, flags), Compare (an overlay and a correlation cell), Settings (the three
  key rows), Glossary (an entry, reached through a "?" popover's "Open in glossary").
- `docs/offline-verification.md` records the procedure, the date, the bundle's
  `manifest.json` capture time, and — importantly — what the pass does **not** prove: the bundle is a
  snapshot, so offline data is as fresh as the manifest, and a user-added ticker the bundle has never
  seen cannot load offline at all (phase 8's R4). That sentence is the honest half of the claim.

Proof: `make e2e` runs the offline spec green with the network aborted; a deliberately un-aborted run
is not accepted as evidence and the spec's first assertion pins that the block is installed.

### 7. Performance on full histories: measure every route, bound it, publish the numbers

Adds one test that times every read route plus both backtest modes against the committed bundle on the heaviest series, gives each a documented ceiling in the house style (a measured value quoted beside it), and surfaces the backtest's 4.3 s as a recorded finding rather than a silent outlier.
**Files:** backend/tests/test_performance.py
**Tier:** test

Work:

- One module-scoped offline ingest (the `test_analysis_end_to_end.py` pattern), then a cold call to
  each of: `/api/markets`, `/api/health`, `/series`, `/stats`, `/episodes?both=true`, `/peaks`,
  `/pace`, `POST /backtest` in both modes, and `/api/compare` at `MIN` and at `MAX_COMPARE_MARKETS`.
- A ceiling constant per route, each with the measured value in the comment beside it — never a tight
  bound that fails on a busy machine (§1.1's numbers are 3–20× inside what the ceilings will be, the
  house rule the five existing ceilings state in their own comments).
- The payload sizes are asserted too: `sp500/series` at ~745 KiB and compare-8 at ~2.5 MiB are facts
  a regression should break loudly, and a route that quietly grew a per-observation object would
  otherwise pass a wall-clock test on a fast machine.
- The backtest is measured **and reported**. If it fits a ceiling — it does, at 4.3 s against a
  documented 30 s — the milestone's summary states the number and the note that it is the slowest
  route by an order of magnitude, so the DoD pass and `DATA.md` can quote it instead of a reader
  discovering it. If it breaches, that is a finding for the person (§8 Q4), not a silent rewrite.

Proof: the new test passes inside `make test`, and its measured table appears in the milestone
summary. No existing ceiling is loosened; a loosened ceiling is a deleted test wearing a comment.

### 8. `DATA.md`: sources, provenance, licensing, limitations, and how to add a market

Writes the missing data document: every source and what it is actually allowed to provide here, how provenance is recorded, the free-data limitations in plain terms, and both ways to add a market.
**Files:** DATA.md
**Tier:** none

The content is already determined by the code and must be checked against it, not invented:

- **Sources, in the registry's real priority order** — Yahoo (keyless, `adjclose`, incremental via
  `period1`/`period2`), Stooq (adapter exists, **no registry entry**, because §*Trap 1* of
  `registry.yaml` records the JavaScript proof-of-work wall), CoinGecko (keyless, its own keyless
  window is why `truncated_source` exists), FRED (keyed only; **no registry priority lists it**, so a
  stored FRED key currently changes no fetch — phase 5's honest `used_by: []`), and the committed
  bundle with its per-file SHA-256 manifest.
- **Provenance** — `registry.yaml` is the source of truth and a market is an edit there rather than a
  code change; `manifest.json` records each file's hash, rows, date range, originating source and
  fetch time; each series carries `source`, `basis`, `last_refresh_at` and a closed flag set.
- **Licensing** — plainly: these are free third-party endpoints used by a local single-user app, no
  data is redistributed, the bundle is committed for offline use with its source attributed, and
  anyone running this at scale should read each provider's terms. It must not overstate a licence
  the repository has not actually verified.
- **Limitations**, each tied to the flag or code that handles it: publication delays and `stale`;
  revisions and `adjustment_changed` (a 10-day overlap disagreement triggers a full backfill);
  indices where `adjclose == close` and therefore `price_only`; short ETF histories and
  `short_history`; CoinGecko's cap and `truncated_source`; `^TNX` being a yield ×10 and the reason
  FRED's `DGS10` is never mixed with it; holiday gaps and `long_gap`.
- **Adding a market**, both routes: the registry edit plus
  `make ingest INGEST_FLAGS="--only <slug>"`, and the UI form, which persists to schema v4's
  `user_series` and hands its first fetch to the refresh runner. Plus the three honest gaps: no
  delete for a user-added market (phase 8 Q6 deferred it to here — so it is documented here), no
  symbol *search* (a ticker can be pasted; a search endpoint does not exist), and `min_years` being a
  flag rather than a refusal.

Proof: `none` — but every factual claim is cross-checked against `registry.yaml`,
`reference/manifest.json`, `ingest/health.py`'s `FLAGS` and `sources/`. Milestone 10 re-reads it
against the DoD items that quote it.

### 9. `README.md` brought up to date: what each screen does, and the counts corrected

Corrects the four "twenty routes" claims, the phase-5 status header and the stale pass counts, and adds the missing section the description asks for — what each screen does, from a reader's side, plus the e2e target and how to run it.
**Files:** README.md
**Tier:** none

Work:

- The header becomes a phase-9 status in the same voice the phase-5 one used, and stops claiming a
  phase that is eight milestones behind.
- The route count: "twenty routes" → **23**, in all four places (lines 7, 49, 57, 149), matching
  `DECLARED_ROUTE_COUNT`. The keys paragraph's "every one of the twenty routes" becomes 23 as well.
- The tier table gains the third frontend command and the `make e2e` target with its prerequisites
  (`make build`, `npx playwright install chromium`), and the "777 passed / 779 passed" note is
  replaced with the measured counts and the skip condition as it now stands.
- **A new "The interface" section** — the description's "what each screen does" — covering: the left
  rail and its grouping, dot, badge and sparkline; the five tabs and what each answers; the always
  visible control bar and the promise that every control changes the numbers; Compare; Settings; the
  Glossary; the new freshness panel and Refresh control from milestones 3 and 4; and the not-advice
  framing as a rule rather than a caption. One paragraph per screen, in the app's own words.
- It links `DATA.md` and `DEFINITION-OF-DONE.md`, so the three documents form a set.

Proof: `none` — but every count and command it states is re-run before it is written, and milestone
10 checks the README's claims as part of its pass.

### 10. The written pass over the Definition of done

Produces `DEFINITION-OF-DONE.md`: for each of the twelve items, the claim, the command or file that demonstrates it, the observed result, and an honest status — including the items that are met with a stated caveat.
**Files:** DEFINITION-OF-DONE.md
**Tier:** none

Twelve entries, each with **claim → evidence → observed → status**, and the residual caveats stated
rather than smoothed:

- Items 1, 3, 11 are command-backed: `make setup && make run`, the offline spec, the three tiers.
- Item 2 is backed by `/api/markets`' rows plus milestone 3's panel; the "≥20 curated markets" count
  is 21 registry entries, 20 markets plus the `tnx` context series — the distinction must be stated,
  because "≥20 markets" and "21 series" are not the same sentence.
- Item 4's "changing any control visibly changes the statistics" is the one claim a smoke test cannot
  carry alone; it is evidenced by the existing tab tests (which compare readout text across controls)
  and the milestone 5 spec for the window control specifically.
- Item 6 quotes the restart-persistence test for thresholds and the reset path.
- Item 7 quotes the in-sample label's presence in both the payload and the rendered tab.
- Item 10 is the one that depends on milestones 3 and 4, and it says so by naming them.
- **The honest section**: FRED is stored, masked, testable and unused by any registry priority
  (§2.3); a user-added market cannot be deleted; there is no symbol search; `tnx` refuses analysis
  and that is correct; the backtest is the slowest route at ~4.3 s. Each is a documented limitation,
  not a defect, and each is listed once with the item it sits nearest.

Proof: `none` is the tier, but the document is reviewable in exactly the way the phase's sentence
asks — a person can read the twelve rows and check any one of them against the command it names.

## 5. Verification

`.agent/checks.json` stays at three tiers. Every milestone above declares one of them, or `none`
where the deliverable is prose.

| Tier | Command | What phase 9 leans on it for |
| --- | --- | --- |
| `typecheck` | `make typecheck` → `tsc -b --noEmit`, `mypy app tests` | 90 source files clean today; milestones 3–5 add files to it, and milestone 5's `e2e/` directory is the one place it can regress (§5) |
| `lint` | `make lint` → `oxlint --deny-warnings`, `ruff check .`, `ruff format --check .` | **Red at HEAD.** Milestone 1 is its repair, and every later milestone must keep it at `0 warnings and 0 errors` |
| `test` | `make test` → `vitest run`, then `pytest -q` | **832 frontend / 1646 backend today**, one frontend case flaky under load. Milestone 2 is its repair; milestones 3, 4, 6, 7 add cases; milestone 5 adds a skip-guarded Playwright run |

`make e2e` is an operator target, not a tier: it needs `frontend/dist` and a Chromium build, and it
is the unconditional spelling of the spec that `make test` runs only when those exist (D5).

Per-milestone gates, in the order they run:

1. `make lint` exit 0, `make typecheck` exit 0, `make test` still green.
2. `make test` exit 0 **three consecutive times** on a loaded machine; frontend count unchanged.
3. `make typecheck`, `make lint`, `make test`; `HealthPanel.test.tsx` and the new `Shell.test.tsx`
   cases green; `model.test.ts` still asserting 70.
4. Same three, plus `AddMarketPanel.test.tsx` **unedited** and green.
5. `make e2e` green; `make test` green on a clean checkout (spec skipped) and after `make build`
   (spec run).
6. `make e2e` green with the network aborted.
7. `make test` green including the new performance module.
8–10. `none`; milestone 10 re-runs all three tiers once, at the end, and quotes the results.

## 6. Risks and edge cases

**R1 — the freshness panel re-reads `/api/markets`' ground twice.** `MarketsResponse` already carries
per-series `health`, and `/api/health` carries the same records plus the verdict. Two payloads, two
fetch paths, one truth. The mitigation is the same one the app already uses: the panel reads only the
*verdict* (`as_of`, `stale`, counts, `offline`) and never the per-series rows, so the rail and the
panel cannot disagree about a number — they report different things.

**R2 — a health read on a fresh checkout must not look like a broken app.** `/api/health` answers
`series: []`, `as_of: null`, `unlanded_series: 21` before the first ingest, by design. The panel must
render that as "no data stored yet — run `make ingest`" rather than as "0 series stale" or an error,
and §6 of milestone 3's tests is exactly that case. This is the single most likely way the new panel
makes the app *worse* on a clean clone.

**R3 — extracting `useRefreshRun` can silently change the add flow.** The add panel's poll semantics
are load-bearing and subtle: a closed run keeps a stale `running` status, and a row the run never
reached is reported as running because failure would be a guess. D4's gate is that
`AddMarketPanel.test.tsx` passes with **no edit**; if a test needs changing, the extraction was not
behaviour-preserving and the milestone is not done.

**R4 — Playwright can break `make typecheck` and `make test` in the specific way D5 exists to prevent.**
`tsconfig.app.json` includes `src` only, so `frontend/e2e/` is outside it today — but a fourth
`*.test.ts`-shaped file, or a `lib` that carries `DOM` into Node code, makes either tier fail on a
machine that never installs browsers. The spec must be excluded from `tsc -b` deliberately and skip
(rather than fail) when `dist` or Chromium is absent. Both directions are in milestone 5's proof.

**R5 — `make e2e`'s `webServer` writes a database.** It must use a scratch `DB_PATH` (a temp file),
never `data/market.db`, or a verification run silently replaces the developer's real store with a
bundle snapshot. The config's command is the place to get that right, and the README must say it.

**R6 — the offline pass is the claim most likely to be overstated.** "Every screen works offline"
is true for the 21 bundled series and **false** for a user-added ticker the bundle does not carry
(phase 8's R4), and the freshness panel will correctly say the data is old. The document must say the
bundle is a snapshot rather than implying the app is live while offline.

**R7 — the performance test is the newest way for the suite to become flaky.** Wall-clock assertions
on a shared machine are exactly what §2.2's failure looks like. Every ceiling must be a measured
value with an order of magnitude of headroom, quoted in the comment, per the five existing ceilings'
house rule; a tight bound is a test that fails on a busy Tuesday.

**R8 — the glossary's 70-entry pin is a tripwire, not a nuisance.** Reusing `flag:stale` and
`flag:unverified` keeps it intact (D5 of milestone 3). If a reviewer decides the new surface deserves
its own family, `model.test.ts`'s count, its per-family records and `entries.ts`'s totals all move
together — §8 Q3.

**R9 — a wrong `DATA.md` is worse than a missing one.** Every claim is checkable against
`registry.yaml`'s trap list, `manifest.json`, `health.py`'s 13 flags and `sources/`. The two most
tempting errors are claiming a licence the repository has not verified, and describing FRED as a
working fallback when no registry priority lists it.

**R10 — the DoD pass can become a victory lap.** Twelve items marked "met" with no evidence is the
failure mode. Each row names a command or a `file:line`, and the residual-gaps section is not
optional — an item that is met with a caveat says so in the same row.

## 7. Scope boundary

**In scope**, because the phase sentence names it: the Playwright smoke test (load → pick market →
change window → chart updates), the offline verification pass, refresh-failure handling, the
performance check on full histories, completion of `README.md` and `DATA.md`, and the written pass
over the Definition of done. Plus — because the phase cannot meet its own DoD otherwise — the
freshness and refresh surface (DoD 10, §2.1) and the repair of the two red/flaky tiers (DoD 11, §1).

**Out of scope, with where it belongs:** no new statistic, analysis module, chart type, glossary
family or API route. The compare route stays uncached (phase 8's R3) and its cap stays at 8. Stooq
stays out of the registry (its proof-of-work wall is `registry.yaml`'s own recorded trap). A FRED
priority remains a registry edit with its own validation, not a phase-9 change. Deleting a
user-added market and symbol *search* stay unbuilt and get written into `DATA.md` as known gaps
(phase 8's Q4/Q6), not implemented here.

## 8. Open questions

**Q1 — should the Playwright smoke test run inside `make test`, or as a fourth `e2e` tier?** The plan
takes D5: inside `make test`, skip-guarded like `test_static.py`'s `needs_build`, plus `make e2e` for
running it alone. It keeps `.agent/checks.json` at three tiers and keeps `make test` offline on a
clean checkout. The alternative — a fourth declared tier — makes "all tiers pass" include a check
that needs a build and a browser download on a fresh machine, which is the one thing the description
asks the tests not to need. **Recommend D5.**

**Q2 — should `make run` start the app with the startup refresh enabled?** `main.py` implements the
hook and `make run` leaves it off (§2.2), so the description's "offers/does a background refresh" is
today an offer nobody sees. The plan's answer is milestone 3's staleness surface, which is the
*offer*. Turning the *do* on needs a `REFRESH_ON_STARTUP` knob in `app/config.py` and a line in the
`Makefile`'s `run` target — a small, testable change that would make DoD 1's "within 1 day" true
without a click. **Recommend the offer only, and `DATA.md` naming the knob as the way to enable the
background run** — a first launch that silently starts twenty-odd fetches is a surprise, and the
description says "offers/does", which the offer satisfies.

**Q3 — does the new freshness surface need its own glossary entries?** The count is pinned at exactly
70. The plan reuses `flag:stale` and `flag:unverified`, whose prose already explains a still series
and a failed attempt. A dedicated family would restate that prose for the count to stay meaningful.
**Recommend reuse; if the person prefers a `refresh:` family, milestone 3 owns the count bump.**

**Q4 — is the backtest's 4.3 s a ceiling to document or a cost to reduce?** It is ten times the
next-slowest route (§1.1, §2.6). Milestone 7 measures and bounds it; the lever if the person wants it
fast is `app.api.cache`'s `AnalysisKey`, which **already carries the backtest request as a fifth
field**, so a second backtest at the same terms is already a cache hit and the 4.3 s is a genuinely
cold run. **Recommend document, do not optimise**: the number is a cold-cache single-call cost on the
longest history in the registry, and phase 9 is not the place to reshape a hand-checked path
(phase 4's own backtests are asserted to close within cents).

**Q5 — how much of the interface should `README.md` describe, and to whom?** The description asks for
"what each screen does"; the app's framing is a reader who does not want to learn the jargon. The
plan writes one paragraph per screen in that voice and links the glossary rather than duplicating it.
**Recommend a screen-level walkthrough, not a control-by-control reference** — the controls already
have their "?" popovers, and a second prose copy is a second thing to go stale.

**Q6 — is `docs/offline-verification.md` the right home for the pass, or should it fold into
`DATA.md`?** The plan gives it its own file because it records a dated run against a specific
manifest, which is evidence rather than reference material, and `DATA.md` is reference. Folding it in
would put a timestamped log inside a document whose job is to stay true. **Recommend the separate
file, linked from both.**
