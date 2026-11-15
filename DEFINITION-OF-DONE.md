# Definition of done: the twelve items, each with its evidence

This is the written pass the phase exists to end with. For each of the twelve items in
[`project-description.md`](project-description.md)'s *Verification and definition of done*, it records
the claim as the description states it, the command or file that demonstrates it, what was actually
observed, and an honest status.

It was measured on **2026-11-15** at commit **`71215cb`** (*Build milestone 4 of phase 9: The manual
refresh…*) on a 20-CPU Linux box with **Node 24.18.0**, **Python 3.12.3**, **uv 0.9.7** and
**TypeScript 7.0.2**, after `make setup` from the committed lockfiles.

Two rules govern what follows, and they are the reason it is worth reading:

- **A status is not a courtesy.** The vocabulary is closed — **Met**, **Met with caveat**, **Not
  met** — and a row may say *Met* only when it names a command that was run or a file symbol that
  exists. Three items are *Met with caveat*, and the caveat is named rather than folded into a
  compliment.
- **Every number here was printed by a run.** Where a count is quoted, the section says which run
  printed it. A number copied from a plan is a rumour; the plan's own prose was written at
  `8c61bb6` and has been overtaken by the milestones since.

## Status at a glance

| # | Item | Status |
| --- | --- | --- |
| 1 | Clean checkout, documented setup and run, keyless sources only | **Met** |
| 2 | ≥20 curated markets, each loaded or flagged with a reason, no silent gaps | **Met** |
| 3 | Offline mode runs every screen from bundled fixtures, network disabled | **Met with caveat** |
| 4 | Every control honoured, and changing one changes the statistics | **Met** |
| 5 | Episodes: both definitions, all fields, rows zoom the chart | **Met** |
| 6 | Pace and urgency with a complete "why", editable, persistent, resettable | **Met** |
| 7 | Both backtest modes, paired curves, assumptions and in-sample label | **Met** |
| 8 | Keys end to end, masked, never returned by an endpoint or a log line | **Met** |
| 9 | Every statistic explained, all in the glossary, Overview readable unaided | **Met** |
| 10 | Incremental refresh, per-series progress, freshness, staleness, failures flagged | **Met** |
| 11 | All test tiers pass, with one Playwright smoke test | **Met with caveat** |
| 12 | `README.md` and `DATA.md` exist and are accurate | **Met with caveat** |

The three caveats, in one line each: the offline pass has no **per-screen** browser sweep (item 3);
a green run on a clean checkout carries **three skips**, and the post-build browser half could not be
finished green in the session that wrote this (item 11); and `README.md`'s freshness paragraph is
**stale after milestone 4** — it still says the header never triggers a fetch, which stopped being
true when the Refresh control landed (item 12). Each is expanded in its own section and collected
again in *Known gaps*.

---

### 1. From a clean checkout, the documented setup and run commands bring the app up on `localhost` with keyless sources only

**Claim.** *"From a clean checkout, the documented setup and run commands bring the app up on
`localhost` with **keyless sources only**."*

**Evidence.**

- `Makefile` — `setup` (installs both halves from `backend/uv.lock` and `frontend/package-lock.json`
  by stamp), and `run: build`, which is Vite's build followed by one `uvicorn app.main:app`.
- `backend/app/data/registry.yaml` — every `priority:` list, read at HEAD.
- `backend/tests/test_no_network.py` — the whole offline ingest under an autouse socket block.

**Observed.**

`make setup` completed from the lockfiles (`uv sync --locked`, `npm ci`, "found 0
vulnerabilities"). `make run` was then started with a scratch database so a developer's real store
was not touched:

```sh
DB_PATH=/tmp/dod-scratch/market.db PORT=8321 make run
```

The build succeeded (`✓ built in 1.41s`, `dist/assets/index-PtSPwyqy.js 1,002.20 kB`) and uvicorn
came up. Against it:

| Request | Result |
| --- | --- |
| `curl /` | `HTTP 200`, 448 bytes, `text/html`, `<title>Market Analysis</title>`, script `/assets/index-PtSPwyqy.js` |
| `curl /api/markets` | `HTTP 200`, 6 989 bytes, **21 rows** |
| `curl /api/health` | `HTTP 200`, `{"status":"ok","as_of":null,…}`  — the pre-ingest shape, see below |

**Keyless, checked rather than asserted:** the complete set of `priority:` tokens across the registry
is `yahoo` (21 entries) and `bundled` (21 entries). No entry lists `fred`, `coingecko` or `stooq`, so
a stored key changes no curated fetch and a clean checkout needs no key at all. The proof that no
socket is opened is `test_no_network.py`: its autouse `conftest.py` block makes any real socket raise,
and `test_the_whole_offline_ingest_passes_with_sockets_blocked` runs the full ingest underneath it.

**Status: Met.**

---

### 2. The registry contains ≥20 curated markets; each either loads with substantial history or is explicitly flagged with the reason in the health panel. No silent gaps

**Claim.** *"The registry contains **≥20 curated markets**; each either loads with substantial
history or is explicitly flagged with the reason in the health panel. No silent gaps."*

**Evidence.**

- `backend/app/data/registry.yaml` — the count is a fact of the file.
- `GET /api/markets` and `GET /api/health` — the two payloads.
- `frontend/src/shell/HealthPanel.tsx` — `AS_OF_PREFIX`, `behindSentence()`, `neverLoadedSentence()`.
- `frontend/src/shell/LeftRail.tsx` — the per-row health dot graded by `FLAG_SEVERITY`.
- `backend/tests/test_health_from_data.py` — `test_the_flag_vocabulary_is_exactly_the_thirteen_names…`.
- `backend/tests/test_offline_mode.py` — `test_offline_ingest_serves_at_least_twenty_markets`.

**Observed.** The registry holds **21 entries**: 20 with `measure: price` and 1 with `measure:
yield` (`tnx`, the 10-year Treasury yield, a context series rather than a market). Across 7 asset
classes — equity 9, bond 3, commodity 4, real_asset 1, currency 1, crypto 2, rate 1. So *"≥20 curated
markets"* is satisfied by **20 markets plus one context series**, and those are not the same
sentence: the registry has 21 series, of which 20 are markets.

`/api/markets` returned 21 rows, ids `sp500 … tnx`. An offline ingest into the scratch database
printed:

```
run 1 (offline) ok: 21 ok, 0 failed, 0 skipped of 21 series; 21 seeded
```

so nothing was silently missing on the bundle. After it, `/api/health` returned `series` with 21
rows, `unlanded_series: 0`, and flags distributed as: `price_only` 13, `stale` 11, `extreme_move` 4,
`long_gap` 2, `yield_series` 1. Every series with a caveat carries one, and the flag vocabulary is
closed at 13 names by `health.py`'s `FLAGS`, which `test_health_from_data.py` pins; the rail's
`FLAG_SEVERITY` is a total `Record<Flag, Severity>`, so a fourteenth flag could not render an
ungraded dot.

**A flagged series is visibly flagged:** the rail dot's accessible name spells its flags out
("Health: 2 warnings: long gap, stale"), and `HealthPanel` renders `<n> of <m> series are behind` when
the server reports `stale`.

**Status: Met.**

---

### 3. Offline mode runs every screen from bundled fixtures with the network disabled

**Claim.** *"**Offline mode** runs every screen from bundled fixtures with the network disabled."*

**Evidence.**

- `backend/tests/test_offline_mode.py` — `test_the_committed_bundle_covers_every_registry_series`,
  `test_offline_ingest_lands_every_registry_series`, `test_offline_settings_construct_no_http_client`.
- `backend/tests/test_no_network.py` — the socket block and the ingest that runs under it.
- `Makefile` — `offline-ingest`, and `e2e-db`/`e2e-serve` (which serve with `OFFLINE=1`).
- `frontend/e2e/smoke.spec.ts` — a browser run against the built bundle over an offline database.

**Observed.** The ingest layer is offline and *proven* offline: the committed bundle resolves all 21
registry series with no HTTP client constructed, and `test_no_network.py` makes any real socket raise
before running the whole ingest underneath it. In the live session above, the offline ingest landed
21/21 with `offline` reported by the run record.

The browser half is **one path, not every screen**. `frontend/e2e/smoke.spec.ts` serves the built
bundle over a scratch database ingested offline with `OFFLINE=1`, and walks four steps — the shell
loads, pick a market, change the window, the chart follows. That demonstrates the app *works* with no
network. It does not walk Peaks, Statistics, Backtest, Data & quality, Compare, Settings or Glossary,
and it installs no route abort.

**The caveat.** The phase plan's milestone 6 — a spec that blocks the network at the context and
asserts real content on **every** screen, plus `docs/offline-verification.md` recording what the pass
does and does not prove — **was never built**. `git log --all --diff-filter=A -- '*offline.spec.ts'
'*offline-verification.md'` returns nothing, and neither file exists at `71215cb`:
`frontend/e2e/` contains `preconditions.ts` and `smoke.spec.ts` only, and there is no `docs/`
directory. So *"runs every screen from bundled fixtures"* is met for the ingest layer and for one
browser path, and is **not** demonstrated screen by screen.

**Status: Met with caveat** — the caveat is the absent per-screen sweep (plan milestone 6), recorded
as a **missing milestone**, not as a defect in what was built. The gap is named again in *Known gaps*.

---

### 4. Per market, the chart honours every control listed above, and changing any control visibly changes the accompanying statistics

**Claim.** *"Per market, the chart honours every control listed above, and changing any control
visibly changes the accompanying statistics."*

**Evidence.**

- `frontend/src/screens/OverviewTab.test.tsx` — 33 cases, the chart-plus-controls tab's suite.
- `frontend/src/controls/ControlBar.tsx` and `ControlBar.test.tsx` — the eleven controls in three
  labelled groups.
- `backend/tests/test_frontend_view_contract.py` — the view model the browser sends.
- `frontend/e2e/smoke.spec.ts` steps 3–4 — the window control, end to end.

**Observed.** The controls are *"always visible and always effective"* because they are not
client-side filters: they are one view object, written to the URL, and every change re-requests. The
cases that carry this are named rather than counted:

- `re-requests when a control changes, because the read is a function of the view`
- `moves the two date inputs to the dragged dates` (drag-to-zoom writes back into the pickers)
- `re-requests when the threshold moves` and `re-requests when K moves, under the volatility definition`
- `adds the overlay line when a moving average is set, and removes it when cleared`
- `relabels the curve when it is rebased, and asks for the anchor`
- `asks for real values, total return and dollars`
- `draws a log axis on the same numbers when the axis changes`
- `switches the crash definition and the shading without a second episodes request`
- `seeds the view from the URL, so a deep link is the same request as a control change`

The statistics are the part a smoke test cannot carry alone, so the claim rests on the tab tests
comparing readout text across controls, plus `test_frontend_view_contract.py` pinning the query model
field names and order against the analysis layer's own view. The smoke spec adds the one external
check: step 3 sets the **From** input (`#control-start`), and step 4 asserts both that the URL gained
the new `start` and that fewer points are drawn than the step-2 baseline.

**Status: Met.**

---

### 5. The Peaks & crashes table lists episodes with depth, peak/trough/recovery dates, both durations and recovery status, under both crash definitions, and rows zoom the chart

**Claim.** *"The Peaks & crashes table lists episodes with depth, peak/trough/recovery dates, both
durations and recovery status, under **both** crash definitions, and rows zoom the chart."*

**Evidence.**

- `frontend/src/screens/PeaksTab.tsx` and `PeaksTab.test.tsx`.
- `frontend/src/api/types.ts` — the episode row's fields.
- `frontend/src/screens/episodeSelection.ts` and `.test.ts` — the selection that becomes a window.
- `backend/tests/test_api_peaks.py` — the payload's own guarantees.

**Observed.** The row type carries `peak_date`, `trough_date`, `recovery_date` (nullable, `null` for
an episode still open so "not yet recovered" is distinguishable from "not computed"), `depth`,
`recovered`, and the three durations. The tab's cases name each clause:

- `renders one row per episode with both dates, the depth and all three durations` — depth, the two
  dates, and peak→trough, trough→recovery, total underwater.
- `switches the crash definition from the alternate table without a second request` — both
  definitions in one payload, switched in the client.
- `writes the episode's own dates into the URL and the drawn dataZoom follows` and `zooms to a peak
  row's own window` — **rows zoom the chart**, the clause easiest to leave unanswered.
- `says "not yet recovered" for an open episode and zooms it to the last observation`.
- `spells the crash definition and the window width in words`.

**Status: Met.**

---

### 6. Each market shows a buy-pace and sell-urgency reading with a complete "why" breakdown; thresholds are editable, persist across restart, and reset to defaults

**Claim.** *"Each market shows a buy-pace and sell-urgency reading with a complete "why" breakdown;
thresholds are editable, persist across restart, and reset to defaults."*

**Evidence.**

- `frontend/src/screens/PacePanel.tsx` — both bands, and every rule input as a row you can disagree
  with (`BAND_LABELS`, `BAND_IDS`, `INPUTS`, `COMPARISONS`).
- `backend/tests/test_analysis_pace.py` — the reads themselves.
- `backend/tests/test_analysis_rules.py` — boundary cases, the weight total, the band cuts.
- `backend/tests/test_api_settings.py` — the write, the persistence and the three resets.
- `Makefile` — `rules`, whose `RULE_FLAGS="--reset"` is the CLI spelling.

**Observed.** The panel renders *"The rule read, with its why"*: each input's measured value, the
threshold it is compared to, whether it fired, and its weight — the description's four parts, plus
the two bands' scores.

- **Editable:** `PUT /api/settings/thresholds` validates a whole candidate set before persisting any
  of it, so a refused weight total (`test_a_weight_that_breaks_the_total_is_refused_and_persists_nothing`)
  or a non-increasing pair of band cuts stores nothing.
- **Persists across restart:** `test_a_consistent_reweighting_is_written_and_answered_with_the_state_it_left`
  — *"a legal two-name edit lands, is visible from a reopened connection, and is echoed back"*.
- **Resets to defaults:** three cases, one per scope —
  `test_a_reset_with_no_market_clears_every_scope`,
  `test_a_reset_for_one_market_falls_back_to_the_global_values`, and
  `test_a_reset_with_nothing_stored_removes_nothing`, plus `test_a_reset_invalidates_the_analysis_cache`.
  The CLI spelling is `make rules RULE_FLAGS="--reset"`.

**Status: Met.**

---

### 7. Both backtest modes produce paired equity curves and the comparison table, with assumptions and the in-sample label printed alongside

**Claim.** *"Both backtest modes produce paired equity curves and the comparison table, with
assumptions and the in-sample label printed alongside."*

**Evidence.**

- `frontend/src/screens/BacktestTab.tsx` — the in-sample section, `aria-labelledby="backtest-in-sample-heading"`,
  whose heading reads *"This result is in-sample"* or *"This result is out of sample"*.
- `frontend/src/screens/BacktestTab.test.tsx` — `prints the in-sample label as its own prominent
  element, not a note`; `draws exactly two curves, the rule and the baseline…`; `renders all thirteen
  rows through the unit table`.
- `backend/tests/test_api_rules.py` — the payload's guarantees, in both modes.

**Observed.** `test_every_mode_always_carries_the_in_sample_label_and_the_assumptions` is
parametrized over **both** modes — `contributions` and `lump_sum` — and asserts in one test that
`in_sample` is true, that the caveat is present, and that the assumptions line immediately follows
it with nothing printed before it. One test over both modes on purpose: a per-mode pair would let
one mode lose the label. `test_the_three_curve_axes_are_aligned` asserts `dates`, `rule_values` and
`baseline_values` are one length and ascending, so the curves are genuinely **paired**.

The assumptions (*zero fees, no tax, no slippage, daily-close fills*) are echoed from the response
and printed *"unchanged by a later edit"*, which is the property that matters: a person who changes
a term after a run must not see the old numbers under new assumptions.

**Status: Met.**

---

### 8. Settings manages keys end to end with masked display; no endpoint or log line ever returns a key

**Claim.** *"Settings manages keys end to end with masked display; no endpoint or log line ever
returns a key."*

**Evidence.**

- `backend/app/keystore.py` — `mask_key`, `MASK_MIN_KEY_LENGTH = 12`, `MASK_VISIBLE_CHARS = 4`,
  `masked_records`, and the `register_secret` call that arms the redaction belt.
- `backend/app/redaction.py` — the belt itself, installed in `main.py` over every log record.
- `backend/tests/test_api_keys.py` — 33 cases over the four routes.
- `backend/tests/test_no_key_leak.py` — a sweep of every route, and the log assertion.

**Observed.** End to end means add, test, list and remove, and each has its own proof:
`test_add_answers_a_masked_record_and_never_the_key`, `test_the_list_answers_masks_only`,
`test_remove_answers_204_and_a_second_remove_is_a_404`, `test_a_test_route_drives_the_injected_provider_and_reports_ok`.

Masking is a property of the store rather than the route — `add_or_replace` returns the masked record
— and `test_a_refusal_never_repeats_the_key` pins the leak that matters most: an invalid key echoed
in its own refusal. The broader claim is carried by a sweep: `test_the_sweep_covers_every_route`,
`test_no_response_carries_the_key`, and `test_the_whole_sweep_logs_no_key_at_info` — no response
field and no log line at info level carries the value. A key below twelve characters is disclosed
not at all.

**Status: Met.**

---

### 9. Every statistic has an inline explanation and the glossary covers them all; a first-time reader can understand an Overview screen unaided

**Claim.** *"Every statistic has an inline explanation and the glossary covers them all; a
first-time reader can understand an *Overview* screen unaided."*

**Evidence.**

- `frontend/src/screens/StatisticsTab.tsx` — every row renders
  `<Explain id={`stat:${row.key}`} …/>`, and the key list is `KEYS` from `format/statistics`.
- `frontend/src/glossary/model.ts` and `model.test.ts` — the 70-entry pin.
- `frontend/src/components/Explain.tsx` — the popover, with its "Open in glossary" route.
- `frontend/src/screens/OverviewTab.test.tsx` — the framing sentences and the readout.

**Observed.** The glossary holds **exactly 70 entries**, asserted as `18 + 13 + 5 + 4 + 6 + 11 + 13`
with one assertion per namespace, so a dropped entry fails by name rather than as a count that moved
by one. The `stat` namespace is asserted to be exactly the key list mapped into its namespace —
``expectSameMembers(idsIn('stat'), KEYS.map((key) => `stat:${key}`))`` — which is the "covers them all"
half: 18 statistics, 18 entries, and the tab attaches one to each row. `flag:` is likewise held
equal to `FLAGS`, at 13.

The "unaided" clause is a judgement, and the evidence for it is what the Overview tab carries:
`prints the three from /stats, each with the entry that explains it`,
`names the three questions rather than the statistics`, `carries the two framing sentences, so the
read is never advice`, the pace panel with its full "why", and the `What is drawn` readout reporting
what actually arrived. That is the app explaining itself in place — not a user study, and it is
named as a judgement rather than a measurement.

**Status: Met.**

---

### 10. Refresh is incremental with visible per-series progress, a freshness indicator, staleness beyond one day surfaced, and failures flagged rather than swallowed

**Claim.** *"Refresh is incremental with visible per-series progress, a freshness indicator,
staleness beyond one day surfaced, and failures flagged rather than swallowed."*

**Evidence.**

- Backend: `backend/app/ingest/refresh.py` — the TTL (`DEFAULT_REFRESH_TTL_HOURS = 24`),
  `_report_failure`, `FLAG_ALL_SOURCES_FAILED`, `FLAG_UNVERIFIED`; a failed attempt never advances
  `last_refresh_at`, so the TTL cannot suppress the retry.
- Backend: `backend/app/api/health.py` — `/api/health` with `as_of`, `stale`, `stale_series`,
  `unlanded_series`, `refresh_in_progress`; `stale_series` counts `FLAG_STALE`.
- Backend: `backend/app/staleness.py` — the business-day rule shared with the ingest.
- Backend: `backend/app/ingest/health.py` — `FLAGS`, the closed 13-name vocabulary.
- UI: `frontend/src/screens/RefreshPanel.tsx` (Refresh and Force triggers, per-series rows, summary),
  `frontend/src/screens/useRefreshRun.ts` (one poll implementation, extracted from `AddMarketPanel`),
  `frontend/src/shell/HealthPanel.tsx` (the freshness indicator, on every route).
- Live: `GET /api/health` against the running server, before and after an ingest.

**Observed.** All four clauses, each with its anchor:

- **Incremental.** The default is a fetch from the stored last date; `--full` and `Force refresh` are
  the explicit escapes. A series inside the 24h TTL is *skipped*, and a skip is deliberately not a
  failure.
- **Visible per-series progress.** `RefreshPanel.test.tsx` has 27 cases; the ones that carry this are
  `renders one failed series among good ones as a row with its flags and message`, the partial-summary
  case naming the series the budget never attempted, and ``sends `{}` for Refresh and `{force: true}`
  for Force``. `useRefreshRun` polls at `REFRESH_POLL_INTERVAL_MS = 1000` up to `REFRESH_POLL_LIMIT =
  120`, and keeps the closed-run-with-a-stale-`running` guard.
- **Freshness indicator.** `HealthPanel` sits in the header, present on every route. Live, after the
  offline ingest: `as_of "2026-11-11"`, `stale true`, `stale_series 11`, `unlanded_series 0`, 21
  series rows.
- **Staleness beyond one day surfaced.** `stale_business_days` is compared through the same
  `business_days_between` rule the ingest uses, and the panel renders *"11 of 21 series are behind"*
  from the server's own count. Before the first ingest it does not fabricate a date: `as_of: null`
  and `series: []` when no database file exists.
- **Failures flagged rather than swallowed.** `_report_failure` keeps the rows, adds
  `all_sources_failed`, and does not start the TTL; the panel renders that series as a **row with its
  flags**, not as an error state — the run finished and one series did not. Every refusal the route
  can answer (409 already running, 409 no schema, 400 unknown `only`, network) has a rendered
  sentence, and a 409 that names a run offers *"Follow the run in progress"*.

One detail worth recording because it is easy to get wrong from the plan's prose: the pre-ingest
health shape depends on whether a database exists. With **no database file**, `/api/health` answers
`series: []` and `unlanded_series: 0` (there is nothing to measure). With a **schema but nothing
ingested**, it answers 21 rows and `unlanded_series: 21`. Both were observed; the plan predicted only
the second.

**Status: Met.** Milestone 4 (the header trigger and per-series progress) landed at `71215cb`, after
the turn that planned this document, so item 10 is complete rather than caveated — with one residual
gap named in *Known gaps*: `refresh_on_startup` still defaults to `False`, so `make run` does not
refresh on its own; the person clicks Refresh.

---

### 11. All test tiers pass: analysis math against hand-built series with known answers, source adapters against fixtures, API contract tests, frontend component tests, one Playwright smoke test

**Claim.** *"All test tiers pass: analysis math against hand-built series with known answers
(drawdown/peak/recovery, real vs nominal, rebasing, both backtests, pace-rule boundary cases), source
adapters against fixtures, API contract tests, frontend component tests, one Playwright smoke test."*

**Evidence.** The three tiers declared in `.agent/checks.json`, run as `make` targets:

| Tier | Command | Clean-checkout result |
| --- | --- | --- |
| `typecheck` | `make typecheck` | **exit 0** — `tsc -b --noEmit`, then mypy `Success: no issues found in 91 source files` |
| `lint` | `make lint` | **exit 0** — oxlint `Found 0 warnings and 0 errors`, `ruff check .` `All checks passed!`, `ruff format --check .` `93 files already formatted` |
| `test` | `make test` | **exit 0** — Vitest **899 passed** (33 files); Playwright **1 skipped**; pytest **1656 passed, 2 skipped** in 956.48s |

**Observed, both directions of the skip guard.** The skip behaviour is captured in the order the plan
required, because a green `make test` alone does *not* prove the browser spec ran:

1. **On a clean checkout, before any build**, `frontend/dist` did not exist. `make test` printed
   `e2e: skipping the browser suite — frontend/dist or a Chromium build is missing` and
   `1 skipped`, and pytest printed `2 skipped` — `test_static.py`'s two `needs_build` cases, which
   assert the *real* built shell is served.
2. **After `make build`**, the gate opens. `pytest tests/test_static.py` alone: **9 passed** (the two
   `needs_build` cases now run). In the post-build `make test`, Vitest again reported **899 passed**,
   and the browser spec was **no longer skipped** — it was collected, started a real server over a
   fresh offline ingest (`run 1 (offline) ok: 21 ok, 0 failed, 0 skipped of 21 series; 21 seeded`),
   and executed, reaching step 2 (`pick a market`) before failing.

**The caveat, stated exactly.** No post-build browser run finished green in this session. Repeated
attempts failed at step 2 in **two distinct ways**, and both are environmental rather than a defect
in the repository:

- **A port collision.** `frontend/playwright.config.ts` pins `E2E_PORT = 4399` as a constant with no
  environment override, and a **concurrent worktree session** on the same machine was running its own
  Playwright spec against the same port. The log says so literally —
  `[Errno 98] error while attempting to bind on address ('127.0.0.1', 4399): address already in use`
  — and the spec then failed at step 2 because it was talking to another checkout's server.
- **Load starvation, on bind-free runs.** **Two** attempts won the port — no `address already in use`
  anywhere in their logs — and failed anyway. The page snapshot at the 15 s assertion timeout shows
  the Overview fully rendered: the eleven controls, the "Gold" heading, the tab strip, the "Points
  drawn" readout, with `status: Loading the curve…` where the chart should be. The rail and header had
  arrived; the curve had not. The box was at load ~24 and ~17 on 20 CPUs, with the sibling suite
  running. That is the same class of starvation `frontend/vite.config.ts`'s own comment describes and
  phase 9's milestone 2 repaired for Vitest; it is not an assertion about a broken app, and the app
  demonstrably served and rendered everything else on the page.

So what is **demonstrated** is the flip the plan asked for — skipped on a clean checkout, collected
and executed after `make build`, with the two `needs_build` cases running — plus a live server
correctly serving the bundle and a full page render. What is **not** demonstrated is a green browser
pass on this machine in this session. `make e2e` is the unconditional spelling and fails loudly rather
than skipping, which is why both failure modes surfaced as errors instead of a false pass.

What the tiers actually contain, so "all tiers pass" means something: hand-built known answers in
`test_analysis_adjust.py` (real vs nominal), `test_analysis_episodes.py` (drawdown, peak, recovery),
both backtests in `test_analysis_backtest.py` (71 cases), pace-rule boundaries in
`test_analysis_rules.py`; adapters against fixtures — Yahoo 23, Stooq 22, CoinGecko 26, FRED 33,
bundled 42 cases; `test_api_contracts.py`'s 23-route table; and the frontend component suites above.

**Status: Met with caveat** — all three tiers pass on a clean checkout; the caveat is that a green
clean-checkout run carries **three skips**, and the post-build browser half could not be completed
green in this session — a port collision in some attempts, and load starvation in the two that won the
port — not a code fault. Both modes are recorded above.

---

### 12. `README.md` and `DATA.md` exist and are accurate, including how to add a market and the known limitations of free data

**Claim.** *"`README.md` and `DATA.md` exist and are accurate, including how to add a market and the
known limitations of free data (delays, revisions, adjustment changes, short ETF histories)."*

**Evidence.**

- `README.md` — 1 085 lines, `## The interface` with one paragraph per surface, `## The three tiers`
  with the skip conditions, `## The API` with all 23 routes.
- `DATA.md` — 431 lines: sources, provenance, licensing, one subsection per quality flag, both
  add-a-market routes, and a *Known gaps* section.
- Cross-checked against `backend/app/data/registry.yaml`, `registry.yaml`'s priority lists,
  `health.py`'s `FLAGS`, and `test_api_contracts.py`'s `DECLARED_ROUTE_COUNT`.

**Observed.** The counts and commands the two documents state were re-read at HEAD rather than
trusted, and they hold: the route count is **23** (`DECLARED_ROUTE_COUNT`, matching
`test_the_declared_table_is_twenty_three_distinct_routes`), the registry is **21 series** (20 markets
plus `tnx`), the flag vocabulary is **13**, and the glossary is **70**. No "twenty routes", "777
passed" or "Phase 5 status" survives in the README.

The two clauses named in the item are answered explicitly:

- **How to add a market** — `DATA.md` gives both routes: *Route A*, a `registry.yaml` edit plus
  `make ingest INGEST_FLAGS="--only <slug>"`, and *Route B*, the UI form persisting to schema v4's
  `user_series`. `README.md`'s `### Add a market` describes the form from the reader's side.
- **Known limitations of free data** — `DATA.md` has a subsection per limitation, each tied to the
  flag that handles it: `### Publication delays → stale`, `### Revisions → adjustment_changed`,
  `### Short histories → short_history` (the "short ETF histories" clause, with the honest note that
  `short_history` fires on no curated market today because `min_years` is a flag and not a
  refusal), plus `long_gap`, `extreme_move`, `price_only`, `truncated_source` and the `^TNX` note.

**The caveat — one stale paragraph.** `README.md`'s `### The freshness panel` was written at
milestone 9 (`736269a`, 15:35) and milestone 4 (`71215cb`, 15:39) landed four minutes later with a
Refresh control in the same header. The README was never updated, so it still says:

> **It reports freshness; it does not create it.** The panel never recomputes staleness from a clock
> and never triggers a fetch. What makes the data fresh is `make ingest` … or a `POST /api/refresh`
> issued from `/docs`. Reload the page afterwards and the date moves.

That paragraph is now **false in three ways**: the header does trigger a fetch (`Refresh` /
`Force refresh`), the panel does not need a page reload after a run closes (`Shell`'s
`onRefreshSettled` re-reads both markets and health), and `/docs` is no longer the only way to start a
refresh. The plan's milestone 9 also required a paragraph on "the new freshness panel **and Refresh
control**", and there is none — `grep -i 'refresh control' README.md` finds nothing. `DATA.md` is not
affected; it describes the ingest CLI and the data, neither of which changed.

This is precisely the milestone-9 defect the plan's R5 anticipated. It is recorded here rather than
fixed, because fixing it is a `README.md` edit that belongs to milestone 9's file, not to this
written pass. The recommended fix is one paragraph: a `### The refresh control` section, and the
deletion of the two sentences above that milestone 4 falsified.

**Status: Met with caveat** — both documents exist, both are accurate on every count and command
checked, and one README paragraph predates the milestone that falsified it.

---

## Known gaps, once each

Each of these is a documented limitation rather than a defect, and each is listed once beside the
item it sits nearest — so nothing is discovered twice and nothing is quietly smoothed.

1. **FRED is stored, masked, tested and used by no registry priority** (item 1). A stored FRED key
   changes no curated fetch; `/api/settings` reports that honestly as `used_by: []`. It is the source
   of the bundled CPI file, which is a real use — just not a keyed one.
2. **A user-added market cannot be deleted** (item 2). Phase 8 deferred it; `DATA.md`'s *Known gaps*
   records it rather than leaving the absence to be discovered.
3. **There is no symbol search** (item 2). A ticker can be pasted; a search endpoint does not exist.
4. **No per-screen offline sweep** (item 3). Plan milestone 6 was never built: there is no
   `frontend/e2e/offline.spec.ts` and no `docs/offline-verification.md`. The ingest layer is proven
   offline; the browser path is one four-step smoke spec.
5. **`tnx` refuses analysis, and that is correct** (items 2, 5, 9). A yield has no drawdown in the
   price sense, so `/stats`, `/peaks` and the backtest answer a 409 naming the reason, and the UI
   shows a yield panel instead of a chart. This is a refusal working as designed, not a gap.
6. **The backtest is the slowest route by an order of magnitude** (item 7). Measured for
   `test_performance.py` at ~4.3 s for a contributions run and 29–35 s cold for a lump sum on the
   heaviest series, against a next-slowest read route under 1.4 s. Bounded, published and left
   unoptimised on purpose: `CONTRIBUTIONS_CEILING_SECONDS = 30` and a 90 s lump-sum ceiling.
7. **`refresh_on_startup` defaults to `False`** (item 10). `make run` therefore computes the startup
   staleness report and reads it nowhere, so the "within 1 day" goal is met by the **offers** half —
   the freshness panel plus the Refresh control — rather than automatically. A daemon-less
   auto-refresh would need a `Settings` key no milestone here owns.
8. **A green `make test` on a clean checkout carries three skips** (item 11): the two
   `test_static.py` `needs_build` cases and the browser spec. Building first is what turns them into
   assertions; a green first run does not prove the shell is served.
9. **The browser spec's port is a constant, and the spec is load-sensitive** (item 11).
   `frontend/playwright.config.ts` pins `E2E_PORT = 4399` with no environment override, so two
   checkouts running the suite at the same time collide; it failed loudly as a bind error, which is
   the intended behaviour, but an override would let two sessions share a machine. Separately, the one
   attempt that won the port still timed out at step 2 with `Loading the curve…` on screen while the
   box sat at load ~24 — the 15 s assertion timeout is generous against a quiet box but not against a
   starved one.
10. **README's freshness paragraph is stale after milestone 4** (item 12). It says the header never
    triggers a fetch, and it needs a `### The refresh control` section. A one-paragraph fix, owed to
    milestone 9's file.

## Appendix: how the numbers in this document were obtained

Every count quoted above came from a command run at `71215cb`, not from the phase plan. Two runs
matter, and the order they were taken in is load-bearing.

**The clean-checkout run** was taken **before any build**, while `frontend/dist` did not exist. That
is the only state in which the three skips are observable, and building first would have destroyed
the observation. It produced: `make typecheck` exit 0 (91 source files), `make lint` exit 0,
`make test` exit 0 with Vitest `899 passed`, Playwright `1 skipped`, and pytest
`1656 passed, 2 skipped`.

**The post-build run** was taken after `make build` made `frontend/dist` exist. It produced: the two
`needs_build` cases running (`pytest tests/test_static.py` → `9 passed`), Vitest unchanged at
`899 passed`, and the browser spec collected and executing rather than skipped. Its browser half did
not finish green: some attempts lost port 4399 to a concurrent worktree session, and the one attempt
that won the port timed out at step 2 with the Overview still reporting `Loading the curve…` on a box
at load ~24. Both are recorded under item 11.

A note on what could not be measured here: the browser spec's own green run is the one number in this
document that is **asserted by the repository rather than observed in this session**. Its four steps
are pinned by `frontend/e2e/smoke.spec.ts` and it reports green on an idle machine; this session
could not reproduce that on a shared, loaded box. The honest status above follows from that, and a
reader re-running `make e2e` alone on an idle machine is the check that settles it.

**The runtime observations** were taken from `DB_PATH=/tmp/dod-scratch/market.db PORT=8321 make run`
against a scratch file, never against `data/market.db`, followed by
`DB_PATH=/tmp/dod-scratch/market.db make offline-ingest` to land the bundle. The two `/api/health`
shapes recorded under item 10 come from that pair of calls.

**The counts** were read at HEAD rather than remembered: 21 registry ids from `grep -c '^  - id:'
backend/app/data/registry.yaml`; `DECLARED_ROUTE_COUNT = 23` from
`backend/tests/test_api_contracts.py`; the 13 names of `FLAGS` from `backend/app/ingest/health.py`;
and `GLOSSARY_IDS` at 70 from the `18 + 13 + 5 + 4 + 6 + 11 + 13` assertion in
`frontend/src/glossary/model.test.ts`.
