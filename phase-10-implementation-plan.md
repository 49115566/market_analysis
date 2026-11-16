# Phase 10 Implementation Plan — Caveat Resolution

## 1. What this phase owns

The phase sentence is one line: *"The caveats marked in the Definition of Done"*. That is a closed set,
and it is written down. [`DEFINITION-OF-DONE.md`](DEFINITION-OF-DONE.md) uses a three-word vocabulary —
**Met**, **Met with caveat**, **Not met** — and exactly three items carry the middle one:

| Item | Caveat, in the DoD's own words |
| --- | --- |
| 3 | the offline pass has no **per-screen** browser sweep |
| 11 | a green run on a clean checkout carries **three skips**, and the post-build browser half could not be finished green in the session that wrote this |
| 12 | `README.md`'s freshness paragraph is **stale after milestone 4** — it still says the header never triggers a fetch |

Items 1, 2, 4–10 are **Met** and are not touched. The ten **Known gaps** are *documented limitations,
not defects* — the DoD says so twice — so they are not caveats either. Two of them (gap 4, the missing
offline sweep; gap 10, the stale README paragraph) are the *same facts* as caveats 3 and 12 and move
with them. Gaps 1–3, 5–7 and 8 describe behaviour nobody asked to change in this phase.

So the phase is small, and it is lopsided in a way that is worth stating before the milestones, because
a reader who counts three caveats will expect three pieces of work and there are fewer:

- **Caveat 3 is already resolved, and the DoD is out of date about it.** The per-screen offline sweep
  landed in `46b74e1` (*Build milestone 6 of phase 9: The offline verification pass: every screen, with
  the network blocked*), which is **after** the DoD was written at `e1c0cc6`. The DoD's evidence for the
  caveat is a command whose answer has changed: it says
  `git log --all --diff-filter=A -- '*offline.spec.ts' '*offline-verification.md'` "returns nothing".
  Re-run at HEAD, it returns `46b74e1` and `d01b334`. `frontend/e2e/offline.spec.ts` is 574 lines with
  nine screen tests, and `docs/offline-verification.md` is 246 lines. **No build work is owed for this
  caveat** — only a re-run, and a corrected record.
- **Caveat 12 is a documentation fix with a precise target.** Three sentences in one `README.md`
  paragraph, plus a missing section the DoD names.
- **Caveat 11 has exactly one code defect inside it.** Everything else in it is either by design (the
  skip guard) or environmental (load starvation, which phase 9 already mitigated and which the DoD
  recorded as not a code fault). The defect is the hardcoded port.

The plan is therefore four milestones, only one of which changes a line of code.

## 2. Where the repository actually is

Measured **this turn** at `f46cae0` (*Land project-description.md*), after `make setup` from the
committed lockfiles. Node 24.18.0, Python 3.12.3, uv 0.9.7.

| Command | Result |
| --- | --- |
| `make setup` | ok — `uv sync --locked`, `npm ci` ("found 0 vulnerabilities") |
| `make typecheck` | **exit 0** — `tsc -b --noEmit`, then mypy `Success: no issues found in 91 source files` |
| `make lint` | **exit 0** — oxlint `Found 0 warnings and 0 errors` (83 files), `ruff check .` passed, `ruff format --check .` `93 files already formatted` |
| `make build` | **exit 0** — `✓ built in 304ms` |
| `make e2e` (the unconditional spelling) | **exit 0 — `10 passed (1.9m)`**, which is the nine `offline.spec.ts` screens plus the one `smoke.spec.ts` session |
| `make test` on that built tree | **exit 0** — Vitest `33 passed (33)` / `899 passed (899)`; Playwright `10 passed (1.9m)`; pytest `1658 passed, 1 warning in 322.88s` |
| `npx playwright test` with `frontend/dist` moved aside | `10 skipped` |

**So all three declared tiers are green at HEAD, and the browser suite is green on this machine** —
which is the single most important fact for caveat 11 and the one thing the DoD could not observe.
Two caveats about that number, stated rather than smoothed:

- **The `make test` row was measured on a tree that had `frontend/dist`.** That is why it carries
  **zero** skips: the browser suite ran. A *clean* checkout was **not** re-measured this turn, and the
  DoD's "three skips" figure (two `test_static.py` `needs_build` cases plus the browser suite) is
  therefore **unverified at HEAD**. Milestone 3 exists to measure exactly that, in the order that makes
  it observable.
- **One green browser run does not retire a load-sensitivity finding.** The DoD's failure was at
  load ~24 on a shared box; this box was quiet. That is a difference in the machine, not a fix.

### 2.1 The three caveats, each located

**Caveat 3 — the per-screen sweep.** Present and green. `frontend/e2e/offline.spec.ts`:

- `test.skip(!e2eReady(), E2E_SKIP_REASON)` at line 67, the same guard `test_static.py`'s `needs_build`
  spells for the backend.
- `test.beforeEach` installs `context.route((url) => url.hostname !== LOCAL_HOSTNAME, …)`, so the block
  is a predicate rather than a glob plus allowlist and the local origin is never intercepted.
- Before asserting any content it proves the block is *installed*: the app's own page fetches
  `EXTERNAL_PROBE = 'https://example.invalid/offline-probe'` and the test requires both that the fetch
  rejected **and** that this spec's handler saw it — the second half distinguishes a closed network from
  a box with no DNS.
- Nine `test(...)` cases, one per screen: `/` Overview, Peaks, Statistics, Backtest (both modes in one
  test), Data & quality, Compare, Settings, the `?` → glossary link, and the Offline marker across four
  routes by clicking the shell's own `nav[aria-label="Pages"]`.
- Every assertion is on content, never a status code; `Points drawn` is compared against
  `backend/app/data/reference/manifest.json` (24 833 rows for `sp500`) rather than a literal.

`docs/offline-verification.md` records it, and its **"What this pass does not prove"** section is seven
numbered items — the honest half the DoD asked for, including that a user-added ticker cannot load
offline and that the staleness verdict is deliberately not asserted.

**Caveat 11 — the port.** The one real defect, and it is small and exact:

- `frontend/playwright.config.ts:50` is `export const E2E_PORT = 4399` — a module constant with **no
  environment read**. Line 53 derives `E2E_BASE_URL` from it, and line ~99 passes
  `env: { PORT: String(E2E_PORT) }` to the `webServer`.
- `Makefile:174` has `E2E_PORT ?= 4399`, used **only** by the `e2e-serve` recipe at line 185
  (`PORT=$(E2E_PORT)`). The `e2e` recipe (lines 188–189) is `E2E_REQUIRE=1 $(FE_RUN) test:e2e` and does
  **not** pass `E2E_PORT` at all.
- Net effect: `make e2e E2E_PORT=4501` sets a make variable that reaches `e2e-serve` but **not** the
  Playwright process, and the config ignores it anyway. Two checkouts on one machine collide on 4399
  exactly as the DoD recorded (`[Errno 98] … address already in use`).

**Caveat 12 — the README.** Four separate inaccuracies, all checkable:

| Where | Says | Repository says |
| --- | --- | --- |
| `README.md:100–103` | "**It reports freshness; it does not create it.** The panel never recomputes staleness from a clock and never triggers a fetch. … or a `POST /api/refresh` issued from `/docs`. Reload the page afterwards and the date moves." | `frontend/src/screens/RefreshPanel.tsx` renders `Refresh` / `Force refresh` in the same header as the panel; `Shell.tsx:224`'s `onRefreshSettled` calls `reloadMarkets()` and `reloadHealth()`, so no reload is needed |
| `README.md:14` | "Data freshness is reported, **never maintained by the browser**" | the header starts refresh runs |
| `README.md:369` | "runs **one spec** — `frontend/e2e/smoke.spec.ts`" | there are two specs; `offline.spec.ts` landed in `46b74e1` |
| `README.md:994–995` (the directory layout) | `e2e/` holds `preconditions.ts` and `smoke.spec.ts` | also `offline.spec.ts`; and the layout has **no `docs/` entry at all** — `grep -c 'docs/' README.md` is **0** |

`grep -ic 'refresh control' README.md` returns **0**, which is the DoD's own test for the missing
section (item 12 recommends "a `### The refresh control` section, and the deletion of the two sentences
above that milestone 4 falsified"). No inbound anchor to `#the-freshness-panel` exists anywhere, so
adding a heading beside it breaks no link.

### 2.2 What is reused unchanged

| Path | What it gives this phase |
| --- | --- |
| `.agent/checks.json` | The three tiers, each a `make` target — the only tiers a milestone may name |
| `frontend/e2e/preconditions.ts` | `e2eReady()`, `assertE2EReady()`, `E2E_SKIP_REASON`, `DIST_INDEX`, `chromiumPath()` — the one predicate behind both the skip and `make e2e`'s refusal |
| `backend/tests/test_static.py` | `needs_build` and `SKIP_REASON`; 9 passed on a built tree |
| `frontend/vite.config.ts` | `include: ['src/**/*…']`, which is why the `e2e/` specs are not Vitest files — and the long comment saying that importing `@playwright/test` inside jsdom throws |
| `docs/offline-verification.md` | The record of the pass; line 34's "port 4399" is the one sentence milestone 1 touches |
| `frontend/src/screens/RefreshPanel.tsx` | `REFRESH_PANEL_LABEL = 'Refresh the stored data'`, `REFRESH_LABEL`, `FORCE_LABEL`, `REFRESHING_LABEL`, `FORCE_CAPTION`, `REFUSED_PREFIX` — the strings milestone 2's README prose must match |
| `frontend/src/screens/useRefreshRun.ts` | `REFRESH_POLL_INTERVAL_MS = 1000`, `REFRESH_POLL_LIMIT = 120` — the poll the README should describe |

## 3. Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | **The port becomes an environment read in `playwright.config.ts`, with 4399 as the fallback, and the `e2e` recipe passes the make variable through** | §2.1. The fix is only real if both halves move together: the config decides `baseURL` and the `webServer`'s `PORT`, and the recipe is what `make e2e` runs. Changing one and not the other leaves a green default and a still-colliding override |
| D2 | **The README fix is one milestone that covers all four inaccuracies, not one per sentence** | §2.1's table. They are four edits to one file, three of which are in the same two sections; splitting them would produce milestones whose reviews cannot be read independently |
| D3 | **The Definition of Done is amended in place, per item, with a dated amendment note — not rewritten and not superseded** | It is a measurement document dated at `71215cb`. Rewriting its numbers would make it read as if those numbers were measured at HEAD, which is the exact dishonesty it exists to avoid. An amendment names the commit and the command that closed each caveat, and leaves the `71215cb` figures labelled with their own commit |
| D4 | **The re-measurement is its own milestone, before the amendment** | The DoD's appendix is explicit that "the order they were taken in is load-bearing": the clean-checkout run is only observable **before** `frontend/dist` exists, and building first destroys it. A milestone that measures and writes in one pass invites numbers written from memory |
| D5 | **The e2e files stay outside `tsc`** | `frontend/tsconfig.json` references `tsconfig.app.json` (`include: ["src"]`) and `tsconfig.node.json` (`include: ["vite.config.ts"]`), so neither `e2e/*.ts` nor `playwright.config.ts` is typechecked today. A probe config over the four files typechecks **cleanly (exit 0)**, so adding a third reference is cheap and safe — but it changes `make typecheck` for a gap no caveat names. It is §6 Q2, not a milestone |
| D6 | **No milestone is added for the items already marked Met** | §1. The phase sentence is a closed set. Touching items 1–10 to "improve" them would make the phase unbounded and would let a reviewer think a caveat was hiding elsewhere |

## Milestones

### 1. The browser suite's port becomes overridable, so two checkouts can share a machine

Makes `E2E_PORT` an environment read in `playwright.config.ts` with 4399 as the fallback, and makes the `e2e` recipe pass it through, so the config, the server and the base URL move together.

**Files:** frontend/playwright.config.ts, Makefile, docs/offline-verification.md
**Tier:** test

Four edits, and the point is that they are one change:

1. `frontend/playwright.config.ts` — `E2E_PORT` becomes a parse of `process.env.E2E_PORT` falling back
   to `4399`, keeping the export name so `E2E_BASE_URL` (line 53) and the `webServer`'s
   `env: { PORT: … }` (line ~99) follow without further edits. An unparseable or empty value must fall
   back to 4399 rather than reach `Number()` as `NaN` and produce a `baseURL` of `:NaN`; the config's
   existing comment style wants the reason recorded, not just the code.
2. `Makefile` — the `e2e` recipe becomes `E2E_REQUIRE=1 E2E_PORT=$(E2E_PORT) $(FE_RUN) test:e2e`, so
   `make e2e E2E_PORT=4501` reaches the Playwright process. `?=` already picks the value up from the
   environment, so `E2E_PORT=4501 make e2e` works too. `e2e-serve` needs no change: it already reads
   `$(E2E_PORT)`.
3. `docs/offline-verification.md` — line 34's "port 4399" becomes "port 4399 by default, overridable
   with `E2E_PORT`". Its procedure block also gains the override as the remedy for the collision it
   does not currently mention.
4. The `Makefile`'s comment block above the `e2e` target (lines ~155–173) gains a sentence saying what
   the override is for, since that comment is where this repository explains its own traps.

**Why the tier is `test` and what it does and does not prove.** `make test` is the regression gate: it
runs the browser suite on the default port and would fail if the config edit broke the default path.
The override itself is proven by **a run**, not by an assertion — `make e2e E2E_PORT=<some free port>`
must pass, and that run is recorded in the milestone's commit message and quoted in milestone 4. There
is deliberately no automated test: a Vitest case cannot own it, because `playwright.config.ts` imports
`@playwright/test` and `frontend/vite.config.ts`'s own comment records that doing so inside jsdom throws.
The honest limit — that this cannot prove *two simultaneous checkouts* — is §4 R4.

### 2. `README.md` learns about the refresh control, the second spec and `docs/`

Corrects the four checkable inaccuracies in §2.1, adding the `### The refresh control` section the DoD names.

**Files:** README.md
**Tier:** none

The four edits, each with an acceptance check the build turn can run:

| Edit | Acceptance |
| --- | --- |
| Replace `README.md:100–103`'s "It reports freshness; it does not create it" paragraph with a description of what the header actually does: `Refresh` and `Force refresh` (the strings are `REFRESH_LABEL` / `FORCE_LABEL` in `RefreshPanel.tsx`), the one line of `FORCE_CAPTION` under them, per-series rows mid-run, the poll (`REFRESH_POLL_INTERVAL_MS`, `REFRESH_POLL_LIMIT` in `useRefreshRun.ts` — one second, up to two minutes), and that a closed run refreshes both the markets and the health reads without a page reload (`Shell.tsx`'s `onRefreshSettled`) | `grep -i 'never triggers a fetch' README.md` and `grep -i 'Reload the page afterwards' README.md` both return nothing |
| Correct `README.md:14`'s "never maintained by the browser" | the sentence no longer claims the browser cannot start a refresh |
| Correct `README.md:369`'s "runs **one spec**" and its four-step description, so the section describes **two** specs and says which claim each owns: `smoke.spec.ts` is the session, `offline.spec.ts` is the per-screen sweep with the network blocked, and `docs/offline-verification.md` records what the sweep does not prove | `grep -c 'offline.spec.ts' README.md` ≥ 1 |
| Add `offline.spec.ts` under `frontend/e2e/` and a `docs/` entry to the directory layout (`README.md:912–1042`), beside the existing `DEFINITION-OF-DONE.md` line | `grep -c 'docs/' README.md` ≥ 1 |

Two constraints on the prose, both because this repository's documentation is load-bearing:

- **Do not restate counts.** `README.md:339` says on purpose why it quotes no totals. Where a number is
  unavoidable — 21 series, 23 routes — it is already there; the refresh sentences need none.
- **The framing rule still applies.** The footer's not-advice sentence and the in-sample label are the
  description's non-negotiable framing; a new sentence about the refresh must not read as a promise
  that the data is current. The honest phrasing is that the header can *ask* for fresh data, and the
  panel then reports how old what actually landed is.

Tier `none` because no declared tier reads Markdown — verified: no test in `backend/tests/` opens
`README.md` (the three mentions in `test_api_contracts.py` and `test_stooq.py` are prose about rules
that were *turned into* tests elsewhere). The check is the four `grep`s above, and milestone 4 re-reads
the result against the description's item 12.

### 3. Re-measure all three tiers and the browser suite, clean then built

Produces the numbers milestone 4 will quote, in the order that makes them observable.

**Tier:** test
**Depends-on:** 1

No `**Files:**` line, deliberately: this milestone changes no tracked file. Its product is measurements,
recorded verbatim in the commit message so milestone 4 has a source that is not memory.

The order is the whole method, and `DEFINITION-OF-DONE.md`'s appendix argues it better than this plan
can: *"The clean-checkout run was taken before any build, while `frontend/dist` did not exist. That is
the only state in which the three skips are observable, and building first would have destroyed the
observation."*

1. `git clean -xdf frontend/dist` (or a fresh checkout) → `make typecheck`, `make lint`, `make test`.
   Expect: Vitest 899, Playwright **10 skipped**, pytest **1658 passed, 2 skipped**. **This figure is
   currently unverified** — §2 measured the built tree only — so if it differs from the DoD's numbers,
   the difference is the finding and belongs in the record.
2. `make build` → `pytest tests/test_static.py` alone (the two `needs_build` cases must now run: 9
   passed), then `make test` again (expect zero skips), then `make e2e` (expect `10 passed`).
3. `make e2e E2E_PORT=<a free port>` → expect `10 passed` on the override. This is milestone 1's
   evidence, and it is taken here rather than there so one run prints every number the amendment needs.

Record for each: the command, the exit code, and the summary line exactly as printed. Where a figure
moves, the record says so rather than rounding it to the DoD's.

### 4. `DEFINITION-OF-DONE.md`: the three caveats resolved, and the record amended

Turns items 3, 11 and 12 from *Met with caveat* to their true status, and corrects the four Known gaps that move with them.

**Files:** DEFINITION-OF-DONE.md
**Tier:** none
**Depends-on:** 1, 2, 3

The amendment convention, applied to every changed item:

- The item's existing text stays. Its `**Status:**` line changes only where a caveat's named work is
  now demonstrably done, and immediately after it comes a paragraph opening
  `**Amended at `<commit>`:**` that names the command run and quotes its summary line. A reader can
  therefore tell the `71215cb` measurements from the later ones without cross-referencing anything.
- The **Status at a glance** table (lines 23–37) is updated for the changed rows.
- The paragraph at lines 39–44 that lists "the three caveats, in one line each" is rewritten to say
  what remains, and to name `46b74e1` as the commit that closed caveat 3 after this document was
  written — the same honesty the item-10 note already shows about milestone 4 landing after the plan.
- The **Known gaps** list (lines 529–566) is updated for the four entries that move: **4** (the missing
  sweep) is resolved; **9** (the port is a constant) is resolved; **10** (the stale README paragraph) is
  resolved; **8** (three skips on a clean checkout) **stays**, because it is by design — and it is
  re-worded to say that the skips are the *guard working*, with the measured counts beside them. Gaps
  1–3, 5–7 are not touched.
- The appendix's claim that "the browser spec's own green run is the one number in this document that is
  **asserted by the repository rather than observed**" is amended: it was observed at milestone 3's
  commit, with the load caveat restated rather than dropped.

Two things this milestone must **not** do, both of which are the failure mode D3 exists to prevent:

- It must not claim the load-starvation finding was fixed. It was not: the box was quiet for the run
  that closed the caveat. The gap keeps that sentence, with the port half marked resolved and the
  starvation half marked as a property of a shared machine.
- It must not re-quote a number without naming the run that printed it. Every figure in the amended
  text traces to milestone 3's record or to the existing `71215cb` runs, and the appendix says which.

Tier `none` because no declared tier reads a Markdown file (§2 M2). The check is the reviewer's:
each amended status names a command, and each quoted number appears in milestone 3's record.

## 4. Tests and verification

**The gate is the three declared tiers, unchanged.** `.agent/checks.json` stays at three:
`typecheck` → `make typecheck`, `lint` → `make lint`, `test` → `make test`. No fourth tier is added, and
no milestone needs one — the only code change in the phase (milestone 1) is covered by `make test`, which
runs the browser suite whenever `frontend/dist` exists.

**What each milestone's tier actually proves, and what it does not:**

| Milestone | Tier | Proves | Does not prove |
| --- | --- | --- | --- |
| 1 | `test` | the default port still works end to end after the config edit | the override — that is `make e2e E2E_PORT=…`, run in milestone 3; and *two simultaneous* checkouts, which nothing here can test |
| 2 | `none` | nothing automated; four `grep`s in the milestone text | that the prose is *true* — that is milestone 4's re-read against item 12 |
| 3 | `test` | the post-fix state of all three tiers, clean and built, plus the override | that the box stays quiet for the next reader (§4 R2) |
| 4 | `none` | nothing automated; the reviewer traces each number to a run | — |

**Final verification, in the order the phase-9 appendix establishes:**

1. `make typecheck` → exit 0.
2. `make lint` → exit 0.
3. `make build`, then `make test` → exit 0, zero skips, and the browser suite collected and green.
4. `make e2e E2E_PORT=<free port>` → `10 passed`.
5. The four `README.md` greps from milestone 2.
6. A read of `DEFINITION-OF-DONE.md` at HEAD with one question per amended item: *does this status name a
   command, and does that command exist?*

## 5. Risks and edge cases

- **R1 — the port fix can be half-landed.** If `playwright.config.ts` reads the environment but the
  `e2e` recipe does not pass it, `make e2e E2E_PORT=4501` fails confusingly (server on 4501 or 4399, and
  browser on the other). If the recipe passes it but the config does not read it, the default run is
  green and the override silently does nothing — the worst outcome, because it looks like a fix. D1 and
  milestone 1's step 3 exist for this; the override run in milestone 3 is the check that catches it.
- **R2 — the browser suite is load-sensitive, and this plan cannot fix that.** The DoD's failure was
  `Loading the curve…` at a 15 s timeout on a box at load ~24. Phase 9 already raised the per-case
  budgets (`BACKTEST_TIMEOUT_MS = 90_000`, `MOUNT_TIMEOUT_MS = 60_000`) and fixed the spec that
  abandoned in-flight analyses (`46b74e1`). If milestone 3's browser run fails on a loaded box, the
  honest handling is to record both outcomes exactly as the DoD did, and **not** to raise a timeout to
  buy a green tick — that would turn a machine finding into a weakened assertion.
- **R3 — measuring in the wrong order destroys the observation.** A build before the clean-checkout run
  silently converts "three skips" into "zero skips" and there is no way back except `git clean`. This is
  R1's neighbour and the reason milestone 3 is separate from milestone 4.
- **R4 — the collision the fix targets is a two-process condition.** One run on one port proves the
  plumbing, not the shared machine. Recorded as the honest limit; the remedy for a person hitting it is
  the override itself.
- **R5 — the DoD can be over-edited.** Its value is that a status is not a courtesy. The risk is an
  amendment that *asserts* a fix. Mitigation: every amended status carries a command and a quoted
  summary line (D3), and milestone 4's tier check is a reviewer asking for the command.
- **R6 — `README.md` edits cascade into anchors.** No inbound link to `#the-freshness-panel` exists
  (checked), and `### The refresh control` is a new heading that shifts nothing. But the README is 1 096
  lines with an explicit contents-by-heading structure; milestone 2 must not renumber or rename an
  existing heading, only add one and edit paragraph text.
- **R7 — a claim that the data is now current.** The description's framing rule is absolute: the pace
  read is not advice, backtests are in-sample. A new README paragraph about refresh is the one place in
  this phase where a sentence could imply freshness is guaranteed. Milestone 2's constraint

## 6. Open questions

- **Q1 — should the DoD be amended in place, or should this phase write a separate resolution
  document?** D3 recommends amending in place with dated, attributed amendments, because a README-style
  stale document is exactly the defect item 12 criticises. The alternative — leaving the DoD frozen as a
  `71215cb` measurement and adding `CAVEAT-RESOLUTION.md` — has the virtue of never editing a
  measurement, and the cost that a reader at HEAD must open two files to learn the current status.
- **Q2 — should the `e2e/` specs and `playwright.config.ts` join `make typecheck`?** They are outside
  `tsc` today (D5). A probe config over the four files typechecked **cleanly, exit 0**, so adding a
  third project reference to `frontend/tsconfig.json` is low-risk and would make a typo in the config
  fail at `typecheck` rather than only at e2e runtime — which matters more now that milestone 1 edits
  that file. It is a coverage gap, not a caveat, so it is out of this phase unless you say otherwise.
- **Q3 — does caveat 3 need the sweep re-run at HEAD, or is `46b74e1`'s record sufficient?** Milestone 3
  re-runs it as part of `make e2e`, which costs about two minutes and turns "the file exists" into "the
  sweep passes at this commit". Recommended, and cheap — but it is a judgement about how much evidence
  an already-built milestone needs.
- **Q4 — should `DATA.md` gain a pointer to `docs/offline-verification.md`?** The DoD says DATA.md is not
  affected by item 12's caveat, and it is not: its statements about the ingest, the bundle and the
  startup refresh all still hold at HEAD. The only argument for touching it is discoverability of the
  new document, which `README.md`'s layout entry (milestone 2) already provides. Recommended: leave
  DATA.md alone; this plan does not list it in any write set.
- **Q5 — is the offline sweep's coverage an acceptable closure for item 3?** It does not walk the
  add-a-market panel (a user ticker cannot load offline at all — gap 2's neighbour), and it does not
  assert the staleness verdict, both deliberately and both recorded in
  `docs/offline-verification.md`'s "what this does not prove". Recommended: yes — item 3 asks that every
  *screen* render from bundled fixtures, and nine screens do. Flagged because a reader could reasonably
  require the add flow too.
