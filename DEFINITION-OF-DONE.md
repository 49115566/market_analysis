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
  exists. The vocabulary has not changed, and **no item now uses its middle word**: three did, and
  each caveat is closed in the section that raised it rather than papered over.
- **Every number here was printed by a run.** Where a count is quoted, the section says which run
  printed it. A number copied from a plan is a rumour; the plan's own prose was written at
  `8c61bb6` and has been overtaken by the milestones since.

**An amended record, not a re-measurement.** Everything above and the body of every item records what
was observed at `71215cb`. Items 3, 11 and 12 were *Met with caveat* at that commit and are *Met* now;
each of the three carries an amendment paragraph, immediately below its status line, naming the
command and quoting the summary line that answered it. Those later numbers come from
[`docs/phase-10-verification.md`](docs/phase-10-verification.md), the log of the phase-10
re-measurement taken at `9a7d23b`. The historical bodies are left as they were written — a document
that quietly corrects its own past is a document whose past cannot be trusted.

## Status at a glance

| # | Item | Status |
| --- | --- | --- |
| 1 | Clean checkout, documented setup and run, keyless sources only | **Met** |
| 2 | ≥20 curated markets, each loaded or flagged with a reason, no silent gaps | **Met** |
| 3 | Offline mode runs every screen from bundled fixtures, network disabled | **Met** |
| 4 | Every control honoured, and changing one changes the statistics | **Met** |
| 5 | Episodes: both definitions, all fields, rows zoom the chart | **Met** |
| 6 | Pace and urgency with a complete "why", editable, persistent, resettable | **Met** |
| 7 | Both backtest modes, paired curves, assumptions and in-sample label | **Met** |
| 8 | Keys end to end, masked, never returned by an endpoint or a log line | **Met** |
| 9 | Every statistic explained, all in the glossary, Overview readable unaided | **Met** |
| 10 | Incremental refresh, per-series progress, freshness, staleness, failures flagged | **Met** |
| 11 | All test tiers pass, with one Playwright smoke test | **Met** |
| 12 | `README.md` and `DATA.md` exist and are accurate | **Met** |

**The three caveats, in one line each, all three now resolved.** The offline pass had no
**per-screen** browser sweep (item 3) — `46b74e1` added one, nine screen tests with the network
blocked, and it ran green at `9a7d23b`. A green run on a clean checkout was caveated for its skip
count, and the post-build browser half could not be finished green in the session that wrote this
(item 11) — the count is **twelve** for the reason given there, and the browser half has since
finished green twice. `README.md`'s freshness paragraph was **stale after milestone 4**, still saying
the header never triggers a fetch (item 12) — `e171324` rewrote it and added the section the plan
asked for. Each is expanded in its own section and collected again in *Known gaps*, where the entries
are kept and marked resolved rather than deleted.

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
- `frontend/e2e/offline.spec.ts` — nine tests, one per screen, each installing a route abort for every
  host except the suite's own server and asserting real content behind it.
- `docs/offline-verification.md` — what the pass does and does not prove.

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

**Status: Met.**

**Amended after `9a7d23b`:** the caveat above is closed, and the paragraph that states it stays as
written because it is the history of a missing milestone. `46b74e1` added both files it says do not
exist — `frontend/e2e/offline.spec.ts`, a spec asking the question the smoke spec does not ("does it
work with **no network at all**, on every route, and does it say so?"), and
`docs/offline-verification.md`, the record of what that pass does and does not prove. Both are tracked
at `9a7d23b`, the commit this amendment's numbers were taken at.

The sweep is **nine** screen tests, one per screen rather than one nine-screen walk: the rail and
Overview, Peaks & crashes, Statistics, Backtest, Data & quality, Compare, Settings, a glossary entry
reached from an Overview headline, and the header's offline statement on every route. Each test aborts
every host except the suite's own server and then requires **two** facts before it believes anything —
that a fetch of an external URL rejected, and that this spec's own route handler saw that URL and
aborted it. The second half is the load-bearing one: without it, a network-less machine's DNS failure
would satisfy the first and prove nothing about the block.

So this row rests on the sweep **passing**, not on its existence. At `9a7d23b` it ran green twice, in
two separate runs: inside `make test`, Playwright **`10 passed (2.0m)`** — the nine plus the four-step
smoke spec — and again in `make e2e`, **`10 passed (2.1m)`**. Both summary lines are quoted verbatim in
[`docs/phase-10-verification.md`](docs/phase-10-verification.md)'s step 2. The rest of that document's
honest limits apply to this row too: the box was quiet (load 1.6–10.3), so green here is a property of
the machine, not a fix for the load sensitivity item 11 and gap 9 still record. The amendment itself
landed in the phase-10 milestone-4 commit.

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

**Status: Met.**

**Amended after `9a7d23b`:** all three tiers are green, and the browser half is green with them. The
load caveat is restated below rather than dropped. The clean-checkout tiers, taken with
`frontend/dist` absent, each exited 0:

| Command | Result |
| --- | --- |
| `make typecheck` | **exit 0** — `Success: no issues found in 91 source files` |
| `make lint` | **exit 0** — `Found 0 warnings and 0 errors.` / `All checks passed!` |
| `make test` | **exit 0** — Vitest `899 passed (899)`, Playwright `10 skipped`, pytest `1656 passed, 2 skipped` |

**The clean-run skip count is twelve, not three, and the difference is chronology, not error.** The
run printed Playwright **`10 skipped`** and pytest **`2 skipped`** — a total of **12**. The old figure
was right for the commit it was written at: `71215cb`'s `frontend/e2e/` held only `smoke.spec.ts`, and
that file had **one** test. The guard is still one `test.skip(!e2eReady(), E2E_SKIP_REASON)` per file,
but `46b74e1` added `offline.spec.ts` with **nine** tests, and Playwright reports a file-level skip as
every test in the file being skipped. So the same guard, unchanged, now prints **ten** browser skip
lines where it used to print **one**, and **twelve** skips in total where it used to print **three**.
The shape — two `test_static.py` `needs_build` cases plus the whole browser suite — has not moved. The
observation is only available **before** a build: `dist` now exists in a working tree that has been
built once, and `git clean -xdf frontend/dist` is the way back.

**The post-build browser half did finish green, twice, in two separate runs.** After `make build`,
`pytest tests/test_static.py` printed **`9 passed`** — the two `needs_build` cases running, which is
the guard flipping independently of the full tier — and `make test` printed Vitest `899 passed (899)`,
Playwright **`10 passed (2.0m)`**, pytest **`1658 passed`** with zero skips. `make e2e` then ran the
browser suite a second time, **`10 passed (2.1m)`**. Two runs of the same claim observed twice rather
than one reused. Note that **`1658` is the built count and `1656` the clean one**: the phase plan's
`1658 passed, 2 skipped` pairs a built count with a clean skip count, and is not one achievable pair.

**The port half of the caveat is closed by a run, not by a constant.** `make e2e E2E_PORT=4501` printed
`Uvicorn running on http://127.0.0.1:4501` and then **`10 passed (1.9m)`**, so the config's `baseURL`,
the `webServer`'s `PORT` and `e2e-serve`'s `--port` move together. The honest limit: that proves the
plumbing, not that two checkouts ran concurrently — a two-process condition nothing here can test.

**The load-sensitivity half of the caveat is not fixed, and nothing here raised a timeout.** These runs
were green on a quiet box, load **1.6–10.3** on 20 CPUs, where the failure recorded above happened at
load ~24 with a sibling suite running. Green here is a property of the machine, not a repair of the
15 s assertion timeout against a starved one. A reader who needs that number still does not have it.

Both summary lines and the port run are quoted verbatim in
[`docs/phase-10-verification.md`](docs/phase-10-verification.md), whose per-row load averages are what
make the last paragraph checkable. The amendment itself landed in the phase-10 milestone-4 commit.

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

**Status: Met.**

**Amended after `9a7d23b`:** `e171324` fixed the README paragraph, point by point against the
recommended fix above. The quoted paragraph and the "false in three ways" analysis stay as the record
of what was wrong. What the file says now:

- **A `### The refresh control` section exists**, at `README.md:107` — the section the plan's
  milestone 9 required and that was missing.
- **The two falsified sentences are gone.** `grep -ic 'never triggers a fetch' README.md` → **0**, and
  `grep -ic 'Reload the page afterwards' README.md` → **0**.
- **The control is named instead.** `grep -ic 'refresh control' README.md` → **4**, where it was 0.
- **The frame sentence no longer claims report-only.** `README.md:14` now reads *"**Data freshness is
  reported, never recomputed from a clock:** the panel says how old the stored data is, the header's
  refresh control can ask for newer…"* — the clause the old paragraph broke, kept, without the fetch
  claim attached to it.
- **The browser suite is described as two specs.** `grep -ic 'offline.spec.ts' README.md` → **2**, so
  the per-screen sweep is visible to a reader of the README rather than only to a reader of this file.
- **The directory layout has a `docs/` entry.** `grep -ic 'docs/' README.md` → **2**.

`DATA.md` is still unaffected: it describes the ingest CLI and the data, neither of which changed, so
the resolution reaches one README section and no other document. The line count at the top of this
item, 1 085, is the dated measurement taken at `71215cb` and is left as measured rather than restated:
the claim it supports is "the two documents exist and every count they state holds", not the file's
size, and correcting the count would need its own run and its own attribution. The amendment itself
landed in the phase-10 milestone-4 commit.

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
4. **No per-screen offline sweep** (item 3) — **resolved by `46b74e1`.** Plan milestone 6 was
   missing when this document was written: there was no `frontend/e2e/offline.spec.ts` and no
   `docs/offline-verification.md`. Both now exist and are tracked, the sweep is nine screen tests with
   the network blocked, and it passed at `9a7d23b` in both `make test` and `make e2e`. The entry is
   kept rather than deleted because a gap that vanished silently is exactly what this document exists
   to prevent.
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
8. **A green `make test` on a clean checkout carries twelve skips, and that is the guard working**
   (item 11). Listed as 2 + 10: the two `test_static.py` `needs_build` cases, plus the ten browser
   tests — `smoke.spec.ts`'s one and `offline.spec.ts`'s nine, each file-level `test.skip` printing one
   line per test. The figure was three when this document was written, because only `smoke.spec.ts`
   existed; the count moved with `46b74e1`, not with a defect. Building first is what turns all twelve
   into assertions, so a green first run still does not prove the shell is served or that the browser
   suite executes — and the observation is only available before a build.
9. **The browser spec is load-sensitive; its port is no longer a constant** (item 11). *Resolved half:*
   `frontend/playwright.config.ts` now reads `E2E_PORT` from the environment through `resolveE2EPort()`,
   with `DEFAULT_E2E_PORT` (4399) used only when the variable is unset, and the Makefile passes
   `E2E_PORT` to both `e2e-serve` and `test:e2e`. Proven by a run rather than by the config:
   `make e2e E2E_PORT=4501` reported `Uvicorn running on http://127.0.0.1:4501` and
   `10 passed (1.9m)`. *What that does not prove:* that two checkouts ran concurrently — one run on
   4501 is plumbing, not a shared machine. *Standing half:* the spec is load-sensitive and this is
   unchanged. It failed at step 2 with `Loading the curve…` on screen while the box sat at load ~24 on
   20 CPUs; the later green runs were on a quiet box at load 1.6–10.3, which is a property of the
   machine rather than a fix. No timeout was raised. *A third limit, from the re-measurement:* a
   malformed override still **fails fast** rather than falling back — `E2E_PORT=45o1` exits **2** in
   2.30 s, because `playwright.config.ts` rejects it and prints its `e2e: ignoring E2E_PORT=…` line
   while the `e2e` recipe passes the raw value to `e2e-serve`, where uvicorn refuses it. The override
   is therefore proven for **valid** ports only, and
   [`docs/offline-verification.md`](docs/offline-verification.md)'s "How a half-landed override looks"
   paragraph still states the opposite ("the run proceeds on 4399"); that sentence is falsified by the
   measurement above, recorded here rather than edited, and owed a one-line correction in that file.
10. **README's freshness paragraph was stale after milestone 4** (item 12) — **resolved by
    `e171324`.** It said the header never triggers a fetch and it needed a `### The refresh control`
    section; the section now exists at `README.md:107`, the two falsified sentences are gone, and
    `refresh control` appears four times where it appeared none. `DATA.md` was not affected.

## Appendix: how the numbers in this document were obtained

Every count quoted in the body of this document came from a command run at `71215cb`, not from the
phase plan. Two runs matter, and the order they were taken in is load-bearing. (The three amendment
paragraphs in items 3, 11 and 12 are the exception: they quote the phase-10 re-measurement taken at
`9a7d23b`, and that document is cited below.)

**The clean-checkout run** was taken **before any build**, while `frontend/dist` did not exist. That
is the only state in which the skips are observable, and building first would have destroyed the
observation. It produced: `make typecheck` exit 0 (91 source files), `make lint` exit 0,
`make test` exit 0 with Vitest `899 passed`, Playwright `1 skipped`, and pytest
`1656 passed, 2 skipped`. The skip count was later re-measured at **12** — Playwright `10 skipped` plus
pytest `2 skipped` — and the difference is chronology rather than error: `71215cb`'s
`frontend/e2e/` held one spec with one test, `offline.spec.ts` added nine more in `46b74e1`, and a
file-level `test.skip` prints one line per test. Same guard, more tests behind it. The figure above
stays as the observation it was.

**The post-build run** was taken after `make build` made `frontend/dist` exist. It produced: the two
`needs_build` cases running (`pytest tests/test_static.py` → `9 passed`), Vitest unchanged at
`899 passed`, and the browser spec collected and executing rather than skipped. Its browser half did
not finish green: some attempts lost port 4399 to a concurrent worktree session, and the one attempt
that won the port timed out at step 2 with the Overview still reporting `Loading the curve…` on a box
at load ~24. Both are recorded under item 11.

**The green browser run is now observed, not asserted.** This paragraph used to say the browser suite's
own green run was asserted by the repository rather than seen. It has since been seen, at `9a7d23b`,
twice in two separate runs: `make test` → Playwright **`10 passed (2.0m)`** and `make e2e` →
**`10 passed (2.1m)`**, with the nine-screen offline sweep among them. The load caveat is restated
rather than dropped: those runs were on a quiet box at load 1.6–10.3 on 20 CPUs, and the failure above
was at load ~24. Green there is a property of the machine, not a fix, and **no timeout was raised** in
arriving at it.

**The runtime observations** were taken from `DB_PATH=/tmp/dod-scratch/market.db PORT=8321 make run`
against a scratch file, never against `data/market.db`, followed by
`DB_PATH=/tmp/dod-scratch/market.db make offline-ingest` to land the bundle. The two `/api/health`
shapes recorded under item 10 come from that pair of calls.

**The counts** were read at HEAD rather than remembered: 21 registry ids from `grep -c '^  - id:'
backend/app/data/registry.yaml`; `DECLARED_ROUTE_COUNT = 23` from
`backend/tests/test_api_contracts.py`; the 13 names of `FLAGS` from `backend/app/ingest/health.py`;
and `GLOSSARY_IDS` at 70 from the `18 + 13 + 5 + 4 + 6 + 11 + 13` assertion in
`frontend/src/glossary/model.test.ts`.

**Where the later numbers live.** Every figure the amendment paragraphs quote — `10 skipped`,
`2 skipped`, `10 passed (2.0m)`, `10 passed (2.1m)`, `9 passed`, `1656`, `1658`, `91 source files`,
`4501` — is recorded verbatim, with its command's exit status and wall time, in
[`docs/phase-10-verification.md`](docs/phase-10-verification.md), which also carries the per-row load
averages that make the load caveat checkable and names the one number it cannot supply: a green browser
run taken on a loaded box.
