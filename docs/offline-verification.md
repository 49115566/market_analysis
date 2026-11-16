# Offline verification

**What this document is.** A record of one pass that walks every screen of the application in a
browser whose network is closed, asserting that each screen renders its real content from the
committed dataset — plus, and this is the more important half, an account of what that pass does
**not** prove.

**The run date:** 2026-11-15, on the development box (Node 24.18.0, Python 3.12.3, Chromium 1194 from
`~/.cache/ms-playwright`).

**The bundle's capture time:** `backend/app/data/reference/manifest.json` → `generated_at`
`2026-11-11T08:48:21.689510+00:00`, covering 22 series (20 markets, the `cpi_us` deflator and the
`tnx` context yield) and 24 833 rows for `sp500` alone. Every number this pass asserts comes from that
snapshot.

## Why this is a spec and not a paragraph

The plan's D6 is explicit: "DoD 3 asks that offline mode runs **every screen**, which is a claim about
the browser. A spec that walks each route with the network aborted and asserts content is evidence; a
paragraph is an assertion." So the pass lives in `frontend/e2e/offline.spec.ts` and this document
records its result. If the two ever disagree, the spec is the truth and this file is stale.

## The procedure

```sh
make setup                                  # both environments, from the committed lockfiles
make build                                  # frontend/dist — the bundle the server serves
npx --prefix frontend playwright install chromium   # once per machine
make e2e                                    # E2E_REQUIRE=1: fails rather than skipping
```

**If `4399` is already taken** — by a second checkout of this repository, or by anything else — run the
same target with a free port: `make e2e E2E_PORT=4501` (or `E2E_PORT=4501 make e2e`). The override is
one value read in three places, so it moves the config's `baseURL`, the `webServer`'s `PORT` and
uvicorn's `--port` together. The database needs no equivalent: `data/e2e.db` is per-worktree (the
Makefile builds the path from `$(CURDIR)`), so the port is the only resource two concurrent runs share.

**How a half-landed override looks**, because it is worth recognising rather than debugging: the run
hangs and then fails with the `webServer` timing out after 120 s, while the server itself is up. That is
a browser polling an origin nothing answers on — one of the three places moved and the others did not.
An override that is not a port number at all (`E2E_PORT=45o1`) is the different, better case: the config
prints one `e2e: ignoring E2E_PORT=…` line and the run proceeds on 4399.

`make e2e` runs the whole browser suite (this spec and milestone 5's smoke test) against a server it
starts itself: `make e2e-serve` deletes `data/e2e.db`, ingests the committed bundle into it with no
HTTP client constructed at all (`--offline`), and then runs uvicorn with `OFFLINE=1` on port 4399 — the
default, overridable with `E2E_PORT`, which moves the server, the browser and the base URL together. The
database is a scratch file, gitignored, rebuilt every run.

**The order in `make e2e` matters.** `make test` also runs this spec, but only when `frontend/dist`
and a Chromium build are both present; otherwise it reports a skip with the reason, which is what keeps
a clean checkout's `test` tier green and offline. A green `make test` on a tree with no `dist`
therefore means the browser suite **declined to run** — it is not evidence of anything. `make e2e` is
the unconditional spelling, and the numbers below come from it.

### Two independent layers, and which one each proves

| Layer | Where it is set | What it proves | What proves it |
| --- | --- | --- | --- |
| Server | `OFFLINE=1` in the `e2e-serve` recipe | The ingest constructs no HTTP client, so nothing in the run could fetch | `backend/tests/test_offline_mode.py`, and `test_no_network.py`'s autouse socket block |
| Browser | `context.route` in the spec's `beforeEach` | The page's own `fetch` to any host other than `127.0.0.1` is refused | The spec's own first assertion, in every test |

Neither layer proves the other. The browser block says nothing about the server, and `OFFLINE=1` says
nothing about the browser — a screen could still have reached a CDN. Both are exercised in one run,
which is why the pass is worth recording.

**The block is proved installed before anything else is asserted.** `gotoOffline` navigates, then has
the *app's own page* call `fetch('https://example.invalid/offline-probe')` and requires two facts: the
fetch rejected, **and** this spec's route handler saw and aborted that exact URL. The second is
load-bearing — a rejected fetch is also what a machine with no DNS produces, so "it failed" alone
would be satisfied by an unblocked browser on an offline box. Without this, the rest of the spec would
pass identically with no block at all, which is the difference between evidence and a green tick.

The rule is a predicate, not a glob plus allowlist: `(url) => url.hostname !== '127.0.0.1'`. With a
predicate, the local origin is never intercepted at all, so there is no `route.continue()` branch that
could be got wrong.

## What was checked, screen by screen

Nine tests, one per screen (Backtest's single test covers both of its modes). Each
asserts **content**, never a status code: a 200 passes for an empty page.

| Route | The assertion | Result |
| --- | --- | --- |
| `/` (→ `/markets/sp500/overview`) | `h1` "Market Analysis"; the rail (`nav[aria-label="Markets"]`) has ≥15 links; three headline statistics; a drawn `S&P 500 chart`; **`Points drawn` equals the manifest's 24 833 rows** for `sp500` | pass |
| `/markets/sp500/peaks` | An `Crash episodes` table with at least one row; a `Peak and trough per …` table with at least one row; the chart still drawn | pass |
| `/markets/sp500/statistics` | `table[aria-label="The eighteen statistics"]` with exactly 18 rows, all carrying `data-statistic`; `cagr` is a percentage, not the em-dash | pass |
| `/markets/sp500/backtest`, contributions (default) | `Run backtest` appears only once `/api/settings` has seeded the terms; after the click, the heading **"This result is in-sample"**, the `S&P 500 backtest` curve, and the result's own caption `One contribution plan beside its baseline` | pass |
| `/markets/sp500/backtest`, lump sum | The same label and curve in the other mode, with the `One lump sum beside its baseline` caption present and the contributions caption **absent** — a result replaces the previous one rather than stacking | pass |
| `/markets/sp500/data-quality` | `dl[aria-label="The stored record"]` with non-dash `Source`, `First observation` and `Last observation`; then **either** a `Data-quality flags` table **or** the no-flags sentence | pass |
| `/compare?markets=sp500,gold` | The `Compare` heading; the `Selected markets chart`; a `Correlation` table whose `sp500:gold` cell is a signed two-decimal number | pass |
| `/settings` | The `Settings` heading; **six** `data-section` blocks; the three read-only sections each naming their owner (`backend/app/config.py`, `backend/app/analysis/episodes.py`, `backend/app/data/registry.yaml`); **21** `tr[data-threshold]` rows | pass |
| `/` → a headline's `?` → `Open in glossary` | The URL gains `/glossary#<id>`; `[data-glossary-id="<id>"]` exists; the page **focused** that entry (its `document.activeElement` carries the id) | pass |
| `/`, then `/settings`, `/glossary`, `/compare` via the shell's own `nav[aria-label="Pages"]` | `section[aria-label="Data freshness"]` contains a `Data as of <date>` line and the **Offline** marker on all four; the route changes are **clicks within one session**, not reloads | pass |

Two details in that table are worth naming because they are the ones a later reader would otherwise
misread:

- **`Points drawn` is compared against the manifest, not merely asserted to be a number.** The value
  is `seriesResponse.dates.length` — the app's own answer about what it drew — read from
  `backend/app/data/reference/manifest.json` at test time. So a re-captured bundle does not silently
  turn the assertion into a comparison against a stale constant, and `24 833` is checked against the
  rows the bundle actually holds.
- **`Settings` means what the app renders here, not "the three key rows".** The plan's phrase assumes
  keys are stored; on the e2e scratch database none is, and `SettingsPage` correctly renders "No
  provider key is stored…" and no `Stored keys` table. Seeding a key to make three rows appear would
  make `make e2e` mutate state a person never asked for, and the empty sentence is itself the honest
  offline answer. So the assertion accepts the sentence **or** the table.

## What this pass does not prove

This is the honest half of the claim, and it is longer than the claim itself.

1. **The data is as fresh as the manifest, and no fresher.** Every screen here renders the committed
   snapshot captured at `2026-11-11T08:48:21Z`. "Offline works" therefore means "the app renders the
   bundle", never "the app has current prices". A reader who wants current data is running a refresh
   against a live source, which is the opposite mode.

2. **A user-added ticker the bundle has never seen cannot load offline at all.** Phase 8's R4: the add
   flow persists the row to `user_series` and hands its first fetch to the refresh runner. With no
   network, that fetch fails, the series keeps its `unverified` and `all_sources_failed` flags, and
   its analysis tabs honestly say there is nothing to analyse. That is the correct behaviour and it is
   **not** exercised by this spec — this spec walks the registry, whose members are all in the bundle.
   The visible consequence is stated by the rail's health dots and rendered by milestone 4's refresh
   panel; neither is asserted here.

3. **Neither layer is OS-level isolation.** The browser block closes the page's request layer; a
   browser bug or an extension could in principle bypass it. `OFFLINE=1` closes this process's ingest
   path; it does not partition the network stack. If the claim needed to be "this machine cannot reach
   the internet", that would be a firewall rule or a network namespace, and it is neither of these.

4. **The server being offline is proven elsewhere.** That claim belongs to
   `backend/tests/test_offline_mode.py` (the bundle resolves all 21 series with no source consulted)
   and `backend/tests/test_no_network.py` (an autouse fixture makes any real socket raise). This
   document records the browser half; it does not restate theirs as its own evidence.

5. **The staleness verdict is deliberately not asserted.** `stale` and `stale_series` are decided by
   the ingest layer against its own clock. On the day of this run the panel read "11 of 21 series are
   behind", because the bundle's `generated_at` (2026-11-11) is a few days older than the run — and
   that number moves with the calendar, so pinning it would be a test that fails for a reason unrelated
   to any code change. The spec asserts that the date line renders a date and that the Offline marker
   is present; it says nothing about how many series are behind.

6. **Failure modes offline are out of scope.** A refresh attempt refused because the process is
   offline, and an add whose first fetch cannot happen, are genuinely interesting — and they are
   milestone 4's refresh-failure handling, already built and already tested there. Asserting them here
   would make this spec a weaker second copy of that work. The claim this milestone owns is narrower:
   *every screen renders its real content offline*. These two cases are named here so their absence is
   a decision rather than an oversight.

7. **It asserts rendering, not appearance.** Nothing here looks at layout, colour or a screenshot
   baseline. A pixel comparison fails on a font update while proving nothing about the data; the drawn
   series is read from the app's own `Points drawn` readout instead.

## Measured costs

Recording these because they are the numbers the spec's structure was checked against.

| Measurement | Plan's figure | Measured on an idle box |
| --- | --- | --- |
| `POST …/backtest`, `{"mode":"contributions"}` | 4 346 ms | **2 115 ms** |
| `POST …/backtest`, `{"mode":"lump_sum","lump_sum_date":"2010-01-01"}` | 4 346 ms | **21 867 ms** |
| A screen's mount (the rail's 21 sparklines plus the tab's payloads) | — | 5–20 s, because the rail issues one `series` request per registry row on mount and the browser opens six connections per origin |
| `GET /api/health` | 87 ms | 24 ms |

**The two backtest modes are an order of magnitude apart**, and the plan's single 4 346 ms figure
describes neither. The contribution plan banks a fixed monthly amount; the lump-sum rule has to decide
a sale every month against a single purchase across 24 833 rows, and pays for it.

Load moves that number too, and by more than it moves anything else in the app: on the same scratch
database, `contributions` measured **2 115 ms** idle and **over 20 s** while another session held this
box at load ~19. So the spec gives the two result waits 90 s (`BACKTEST_TIMEOUT_MS`, ~4× the slowest
measurement) rather than the config's 15 s default, which sits *below* the worst case and expires while
the server is still working. The chart and caption assertions after them keep the default, because
they read a page that has already answered. The same reasoning applies to the mount preconditions in
`gotoOffline` (`MOUNT_TIMEOUT_MS`, 60 s): they cost a page load plus 21 rendered rows, not a claim
about content. Measured, the nine screens' tests run 5.8–34.3 s end to end with the mount included, so
the config's 15 s ceiling on the *mount alone* sits inside the real range rather than comfortably
above it — close enough to fail on a busy box without meaning anything.

**`playwright.config.ts` is unchanged by this milestone**, which is what the plan asked for. It needed
no edit at all: `testDir: './e2e'` already collects this spec alongside the smoke test, and per-screen
tests keep each case inside the config's budgets. Saying so matters because the alternative — a
cosmetic diff to a file milestone 5 had just landed — would have made the history claim a change that
was not needed.

### One measurement worth a warning

Timings taken while the machine is busy are misleading, and this milestone's first draft was measured
under exactly that condition: 60 s and 300 s timeout overrides, a two-test split for the Backtest
screen, and a document claiming the backtest took 20 s. All of it came from a box held at load ~19 by
another session. On an idle box the two backtest modes answer in 2.1 s and 21.9 s, so most of that was
wrong and was cut back to the two constants whose comments carry the numbers.

The lesson worth keeping is narrower than "the box was busy": **two of the failures this milestone
chased were caused by this spec, not by the machine.** The next subsection is the important one.

### The bug this milestone caused in the suite next door

An earlier version of the last test ("the header says the process is offline, on every route") walked
its four routes with a helper that navigated, proved the block, and asserted the marker — without
waiting for the mount burst to drain. That looked free, because the freshness panel rides the first
`/api/health` request, which is issued before the rail's sparklines begin. It was not free:

- Every route mounts the rail, which asks for one sparkline per market: 21 full-history analyses that
  the **server** has already started.
- A full page load abandons the responses, but nothing cancels the work. The server keeps computing,
  and the requests stay in its queue.
- `smoke.spec.ts` runs *after* this spec and issues `/api/markets` — itself 21 more analyses — then
  waits for the rail behind that backlog inside a 15 s poll.

Measured on an otherwise idle box: `smoke.spec.ts` failed with its rail count stuck at 0 while
`/api/health` answered in 47 ms, and passed in 18 s when run alone. Isolated with `--grep` to just the
marker test and the smoke test, the failure reproduced every run. With the marker test's navigations
replaced by clicks in the shell's own `nav[aria-label="Pages"]` — one session, one mount, no abandoned
work — that pair passes in 48 s and the full suite in 2.0 min.

Two things follow, and both belong here rather than in a quiet fix:

1. **A spec that walks routes must not abandon work it started.** Playwright hands each test a fresh
   browser context, but not a fresh server, so a navigation that leaves 21 analyses running spends the
   *next* test's budget. Client-side navigation is the right fix where the claim allows it — it is
   also the truer test of a header that must survive route changes within a session — and draining is
   the right fix where it does not.
2. **An earlier draft of this document called that failure "pre-existing in milestone 5's spec", and
   that was wrong.** Moving this spec's two files out of the tree made the failure disappear, which is
   the definition of *not* pre-existing. The observation (the failure is real, and it only happens
   in-suite) was correct; the attribution was not, and it was made without the isolation step that
   would have settled it in one run. "The other test is flaky" is exactly the conclusion to check by
   isolation before writing it down.

The selector bug those runs also surfaced is a separate lesson, and unrelated to load: `BacktestTab`
wraps each control in a `<label>`, so the mode picker's computed accessible name includes its option
text (`"Mode Monthly contributions Lump sum"`). A `getByLabel('Mode', { exact: true })` therefore
matches **nothing**, and the failure reads as a timeout rather than as a bad selector. The spec locates
the control by `getByRole('combobox', { name: 'Mode', exact: true })` instead — which is also what a
screen reader announces.

## How to read a failure

The spec is built so a red run names its cause rather than its line:

- A block failure says `the network block is not installed: fetch(…) resolved` or `this spec's route
  handler never saw it` — the two halves of the installed check, which are different problems (an
  unblocked browser versus a request that failed for another reason).
- A timeout inside `apiQuiet` says `the app kept N API request(s) in flight` — a request that never
  completes is a real fault, not a slow assertion.
- Every content assertion names the screen, the selector and the expected value, because there is one
  test per screen.
- **A red `smoke.spec.ts` after a green `offline.spec.ts` is not smoke's fault until isolation says
  so.** Run smoke alone (`--grep "load, pick a market"`); if it passes alone and fails in-suite, look
  for this spec leaving analyses queued rather than for a flake in the older test. That is the exact
  mistake recorded above.

If a screen ever fails here for a reason that looks like the block, **stop**: either the block is
wrong, or the app has acquired a hidden dependency on a third-party host. That is a finding to report,
not a test to loosen. Today nothing in `frontend/src` fetches a third-party URL at all — the block is a
guarantee against a future dependency rather than something the current app trips over, and saying so
is more honest than implying this pass caught a live leak.
