// The offline verification pass: every screen, with the network blocked.
//
// Milestone 5's smoke spec asks whether the shipped bundle works at all. This spec asks a different
// question — whether it works with **no network at all**, on every route, and whether it says so.
// That is DoD 3's claim ("offline mode runs every screen"), and it is a claim about the *browser*,
// which is why it is a spec rather than a paragraph in a document.
//
// Six decisions shape the file.
//
// 1. **One test per screen, not one nine-screen walk.** Playwright gives every test a fresh context,
//    so a block installed per test cannot leak between them, and a failure names the screen that
//    failed rather than "step 5". Nine screens in one test would also make one budget carry the lot:
//    `/` alone issues ~25 requests (21 sparklines plus the tab's payloads), and Backtest's two runs
//    measure 2.1 s and 21.9 s against the same database.
//
// 2. **The block is a predicate on the hostname, not a `'**'` glob plus an allowlist.** With a
//    predicate, a request to `127.0.0.1` is never intercepted at all — the rule reads as the
//    sentence it is ("abort anything that is not the server this suite started"), and no constant
//    has to be retyped in two places. The one origin is the config's own `E2E_BASE_URL`.
//
// 3. **The block is proved installed, in every test, before anything else is believed.** A spec that
//    asserts content with no block at all would pass identically, which is the difference between
//    evidence and a green tick. So `gotoOffline` navigates and then makes the app's own page fetch an
//    external URL, and *two* facts are required before the test proceeds: the fetch rejected, **and**
//    this spec's own route handler saw that URL and aborted it. The second half is the load-bearing
//    one — without it a DNS failure on a network-less machine would satisfy the first half and prove
//    nothing about the route layer.
//
// 4. **Every assertion is content, never a status code.** The claim under test is "each screen
//    renders its real content from the bundled dataset", so each test asserts a table, a number, a
//    sentence or a drawn chart that only exists if the bundled rows reached the browser. A 200 would
//    pass for an empty page.
//
// 5. **Nothing wall-clock-dependent is asserted.** `stale`/`stale_series` are decided by the ingest
//    layer against its own clock; the bundle's `generated_at` is 2026-11-11, so the freshness panel
//    says "N of 21 series are behind" today and will stop saying it later. The panel's date line is
//    asserted to render a date; the staleness verdict is deliberately left out and named in
//    `docs/offline-verification.md` instead.
//
// 6. **The spec walks surfaces that exist, and pins no bundle-specific verdict it does not own.**
//    Data & quality's flag set is a property of the committed bundle rather than of offline mode, so
//    that screen asserts "a flag table **or** the no-flags sentence" — either is a real answer, and
//    pinning one would turn a re-captured bundle into a red test.
//
// **Two layers, and this file is only one of them.** The server under test runs with `OFFLINE=1`
// (`make e2e-serve`), so its ingest never constructs an HTTP client; that is `test_offline_mode.py`'s
// claim, not this spec's. The browser-side block below is the second, independent layer, and it
// proves nothing about the server. Conversely `OFFLINE=1` proves nothing about the browser, which is
// why the Offline marker is asserted on screen: the pass demonstrates that the app *says* it is
// offline rather than only that it happens to work.
//
// A duplicated `storedRows` reader: `smoke.spec.ts` reads `manifest.json` privately, and ~15 lines
// duplicated across two spec files is the cheaper sin than editing milestone 5's file to extract a
// shared module. It is the same boundary the smoke spec explains for `NOT_ADVICE`.

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { expect, test, type Page, type Request } from '@playwright/test'

import { E2E_SKIP_REASON, FRONTEND_DIR, e2eReady } from './preconditions'

// The skip guard, spelled as `backend/tests/test_static.py`'s `needs_build` spells it: when the
// pieces are absent the tests are *reported* as skipped with the reason rather than failing, which is
// what keeps `make test` green and offline on a clean checkout. `make e2e` sets `E2E_REQUIRE`, and
// `playwright.config.ts` throws there before any test runs.
test.skip(!e2eReady(), E2E_SKIP_REASON)

/**
 * The one host every legitimate request in this suite goes to — `E2E_BASE_URL`'s host, spelled here
 * because the predicate below is the whole rule and a constant imported from the config would hide
 * it one file away. `playwright.config.ts` owns the port; this file owns the block.
 */
const LOCAL_HOSTNAME = '127.0.0.1'

/** A URL on no allowlist, used only to prove the block is installed. Never actually fetched. */
const EXTERNAL_PROBE = 'https://example.invalid/offline-probe'

/** The freshness panel's accessible name and its offline badge (`HealthPanel`'s own strings). */
const HEALTH_PANEL = 'section[aria-label="Data freshness"]'
const OFFLINE_MARKER = 'Offline'

/**
 * What `SettingsPage` says when no provider key is stored.
 *
 * A literal rather than an import, for the reason `smoke.spec.ts` gives for `NOT_ADVICE`: importing
 * `SettingsPage.tsx` would pull React and the whole screen into this Node process for one sentence.
 * `SettingsPage.test.tsx` asserts it against the exported constant, so a reword is caught there.
 */
const NO_KEY_STORED =
  'No provider key is stored, so every source that needs one is trying without it.'

/** `DataQualityTab`'s answer when a series carries no flag. Same duplication rule as above. */
const NO_FLAGS_NOTE = 'No data-quality flag was raised for this series on its last refresh.'

/** The em-dash, which every formatter in the app prints for an absent value. */
const EM_DASH = '—'

/** How long a quiet window must last before the load burst is declared over. */
const QUIET_MS = 400

/**
 * How long a backtest *result* may take to render, on the assertions that follow a click.
 *
 * This is the one route whose latency swings by an order of magnitude, measured with `curl` against
 * the same scratch database both ways:
 *
 * | Conditions | `contributions` | `lump_sum` |
 * | --- | --- | --- |
 * | idle box | 2.1 s | 21.9 s |
 * | box at load ~19 | over 20 s | — |
 *
 * The two modes differ because the lump-sum rule decides a monthly sale against a single purchase
 * across 24 833 rows where the contribution plan only banks a fixed amount. So the config's 15 s
 * per-assertion default sits *below* the measured worst case and expires while the server is still
 * working — which is a statement about the machine, not about the screen. 90 s is ~4× the slowest
 * measurement, the house margin `playwright.config.ts` states for its own numbers.
 *
 * Applied to the result waits only. The assertions that follow them — the chart and the captions —
 * keep the default, because those read a page that has already answered.
 */
const BACKTEST_TIMEOUT_MS = 90_000

/**
 * How long a mount precondition may take: the rail rendered, and the API burst drained.
 *
 * Not the config's 15 s per-assertion default, because these two waits precede the assertion they
 * guard and cost `/api/markets` answering plus React rendering 21 rows — a page load, not a claim
 * about content. Measured on a box at load ~10, the default expired on a mount that then rendered
 * correctly. It matches `apiQuiet`'s own budget so the two halves of one wait agree.
 */
const MOUNT_TIMEOUT_MS = 60_000

/** Every external URL this spec's route handler aborted, in the order the browser asked for them. */
let blocked: string[] = []

/**
 * Install the block, once per test, on the context rather than the page.
 *
 * `context.route` rather than `page.route` because the claim is about the *session*: a page opened by
 * the app would be blocked too, and a context is what Playwright creates fresh per test, so nothing
 * here can leak into the next test. The predicate form means a `127.0.0.1` request is never
 * intercepted — no `route.continue()` branch exists, and therefore no branch can be got wrong.
 */
test.beforeEach(async ({ context }) => {
  blocked = []
  await context.route(
    (url) => url.hostname !== LOCAL_HOSTNAME,
    (route, request) => {
      blocked.push(request.url())
      return route.abort()
    },
  )
})

/**
 * An in-flight counter for the app's own API calls, installed once before the first navigation.
 *
 * This is milestone 5's `apiQuiet` helper, reused rather than reinvented — and the reason is
 * measured rather than cautious. The rail asks for one sparkline per market on mount (21 `series`
 * requests, one per registry row), and the browser opens six connections per origin. Before this
 * helper existed in the offline spec, the trace of a failing Overview run showed the rail's
 * sparklines draining while `sp500/series`, `sp500/stats` and `/api/settings` had not reached the
 * server *at all* — the tab was still rendering "Loading the curve…" 21 s after `goto`. A longer
 * assertion timeout papers over that; waiting for the burst to drain makes each assertion depend on
 * the payload it names rather than on how busy the box is.
 *
 * Returns a function that resolves when the in-flight count has been zero for `QUIET_MS`, **after at
 * least one API request has been seen**. That second half is not a detail: `page.goto` resolves at
 * the `load` event, while the rail's sparklines are fired by React's mount effects immediately
 * *after* it — so a waiter that accepted "zero in flight" on its first poll would return before the
 * burst had even begun, and the next interaction would then run while six connections were saturated.
 * Measured, not imagined: with the first-poll version, this spec's lump-sum test spent its whole
 * per-test budget inside `selectOption`, whose actionability check never saw a stable element because
 * a sparkline kept landing and reflowing the rail.
 *
 * Bounded by its own timeout, and its failure names the count: a request that never completes is a
 * real fault and should read as one rather than as an assertion that timed out elsewhere.
 */
function apiQuiet(page: Page, timeoutMs = 60_000): (quietMs?: number) => Promise<void> {
  const inFlight = new Set<Request>()
  let sawRequest = false
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/api/')) {
      sawRequest = true
      inFlight.add(request)
    }
  })
  const settle = (request: Request): void => {
    inFlight.delete(request)
  }
  page.on('requestfinished', settle)
  page.on('requestfailed', settle)

  return async (quietMs = QUIET_MS): Promise<void> => {
    const deadline = Date.now() + timeoutMs
    let quietSince: number | null = null
    while (Date.now() < deadline) {
      if (sawRequest && inFlight.size === 0) {
        quietSince ??= Date.now()
        if (Date.now() - quietSince >= quietMs) return
      } else {
        quietSince = null
      }
      await page.waitForTimeout(50)
    }
    throw new Error(
      `the app kept ${inFlight.size} API request(s) in flight for ${timeoutMs} ms`,
    )
  }
}

/**
 * Navigate, prove the block is installed, then wait for the mount burst to finish.
 *
 * The order matters: the route is installed in `beforeEach`, *before* the navigation, so the load
 * itself is covered; the probe then runs in the app's own origin, where a `fetch` is unambiguously a
 * request the routing layer sees. Every test that asserts a screen's content starts here, so no test
 * can silently run unblocked or assert against a half-drained page.
 *
 * `apiQuiet` is attached before `goto` so it counts the burst from its first request.
 */
async function gotoOffline(page: Page, path: string): Promise<void> {
  const quiet = apiQuiet(page)
  await page.goto(path)
  await proveBlocked(page)
  // The rail must be populated *before* the quiet wait, not after it. `proveBlocked`'s evaluate can
  // land in the gap between first paint and React's mount effects, at which point no API request has
  // been issued yet and a quiet check would return instantly — leaving the next interaction to race
  // the burst. A visible rail link is what proves the mount happened and its requests are on their
  // way. Measured: without this, a screen's first interaction could block for its whole budget while
  // sparklines landed one at a time.
  //
  // `MOUNT_TIMEOUT_MS`, not the default 15 s: this is a *load precondition*, and its cost is
  // `/api/markets` answering plus React rendering 21 rows — not the content assertion it precedes.
  // The default expired here on a box at load ~10, which failed a test whose screen then rendered
  // correctly. The same budget as `apiQuiet` keeps the two preconditions in step.
  await expect(page.locator('nav[aria-label="Markets"]').getByRole('link').first()).toBeVisible({
    timeout: MOUNT_TIMEOUT_MS,
  })
  await quiet()
}

/**
 * Fail unless an external fetch is refused **by this spec's route handler**.
 *
 * Two assertions, and the second is the one that makes the first mean something: a rejected `fetch`
 * is also what a machine with no DNS produces, so "it failed" alone would be satisfied by an
 * unblocked browser on an offline box. Requiring the handler to have seen and aborted the exact URL
 * is what distinguishes "the network is empty" from "this suite closed it".
 */
async function proveBlocked(page: Page): Promise<void> {
  const outcome = await page.evaluate(async (url: string) => {
    try {
      await fetch(url)
      return 'resolved'
    } catch {
      return 'rejected'
    }
  }, EXTERNAL_PROBE)

  if (outcome !== 'rejected') {
    throw new Error(
      `the network block is not installed: fetch('${EXTERNAL_PROBE}') resolved instead of being refused`,
    )
  }

  await expect
    .poll(() => blocked.filter((url) => url === EXTERNAL_PROBE).length, {
      message: `the request to ${EXTERNAL_PROBE} failed, but this spec's route handler never saw it — the failure was not this block`,
    })
    .toBeGreaterThan(0)
}

/**
 * The Overview readout's `Points drawn` value, the number the app itself says it drew.
 *
 * Spelled exactly as `smoke.spec.ts` spells it, and for its stated reason: the app's own readout is
 * a stronger witness than an ECharts internals read (which would need `echarts` on `window`, a
 * production change made for a test) and far stronger than a screenshot.
 */
function pointsDrawn(page: Page) {
  return page
    .locator('dl[aria-label="What is drawn"]')
    .locator('div', { has: page.locator('dt', { hasText: 'Points drawn' }) })
    .locator('dd')
}

// --- The nine screens --------------------------------------------------------------------------

test('the rail and Overview draw the bundle’s own history', async ({ page }) => {
  // `/` exercises the root redirect as well as the tab, so this is the path a person actually lands
  // on rather than a deep link that skips `firstMarketHref`.
  await gotoOffline(page, '/')

  await expect(page.locator('h1')).toHaveText('Market Analysis')

  const rail = page.locator('nav[aria-label="Markets"]')
  // "Several", not an exact count: the rail is the registry, and its membership is `registry.yaml`'s
  // to change. `expect.poll` because the rail is populated by `/api/markets`, a fetch after first
  // paint, and a bare `count()` does not auto-wait.
  await expect.poll(() => rail.getByRole('link').count()).toBeGreaterThanOrEqual(15)
  await expect(page).toHaveURL(/\/markets\/sp500\/overview$/)

  // The three headline statistics, a drawn chart, and the app's own count of what it drew — the last
  // compared against the bundle manifest, so "the real data arrived" is a number and not a shape.
  //
  // The `dt` count is the row count, not `div`: each row's label nests `Explain`'s wrapper, so a
  // `div` count would be six for three rows and would fail for a reason that has nothing to do with
  // the payload.
  await expect(page.locator('dl[aria-label="Headline statistics"]').locator('dt')).toHaveCount(3)
  await expect(page.getByRole('img', { name: 'S&P 500 chart', exact: true })).toBeVisible()
  await expect(pointsDrawn(page)).toHaveText(String(storedRows('sp500')))
})

test('Peaks & crashes renders the episode and peak tables from the bundle', async ({ page }) => {
  await gotoOffline(page, '/markets/sp500/peaks')

  // `EpisodeTable`'s default title names the table through `aria-labelledby`, and a full sp500
  // history has episodes under any crash definition — so a row here is a fact about the bundle
  // rather than about the threshold in force.
  const episodes = page.getByRole('table', { name: 'Crash episodes' })
  await expect(episodes).toBeVisible()
  await expect.poll(() => episodes.locator('tbody tr').count()).toBeGreaterThan(0)

  // `PeakTable`'s accessible name carries the window width the *server* states (`window_years`), so
  // matching the prefix rather than a spelled-out width keeps a server constant out of this spec.
  const peaks = page.locator('table[aria-label^="Peak and trough per "]')
  await expect(peaks).toBeVisible()
  await expect.poll(() => peaks.locator('tbody tr').count()).toBeGreaterThan(0)

  await expect(page.getByRole('img', { name: 'S&P 500 chart', exact: true })).toBeVisible()
})

test('Statistics lists all eighteen keys', async ({ page }) => {
  await gotoOffline(page, '/markets/sp500/statistics')

  const table = page.locator('table[aria-label="The eighteen statistics"]')
  await expect(table).toBeVisible()

  // Eighteen, and eighteen that carry the payload's own key — the second assertion is what stops a
  // table of eighteen placeholders passing the first.
  await expect(table.locator('tbody tr')).toHaveCount(18)
  await expect(table.locator('tbody tr[data-statistic]')).toHaveCount(18)

  // One number, read as a number: a compound annual growth rate over sp500's full history is a
  // percentage and not the em-dash, so this fails if the payload reached the table empty.
  const cagr = table.locator('tbody tr[data-statistic="cagr"] td')
  await expect(cagr).not.toHaveText(EM_DASH)
  await expect(cagr).toContainText('%')
})

// Backtest is one test covering both modes, as the plan specifies ("both modes produce curves and the
// in-sample label is on screen"). One mount, two runs.
//
// **The form controls are located by role, not by label, and that is not a style choice.**
// `BacktestTab` wraps each control in a `<label>` whose text includes the control's own option list,
// so the computed accessible name of the mode picker is "Mode Monthly contributions Lump sum" — a
// `getByLabel('Mode', { exact: true })` matches nothing at all and waits out its whole timeout
// saying so. Measured with a throwaway probe: `getByLabel('Mode', { exact: true })` → 0 elements,
// `getByRole('combobox', { name: 'Mode', exact: true })` → 1. The role-based name is the stable one,
// and it is also what a screen reader announces.
//
// The date input's label changes with the mode ("Start date" for contributions, "Lump sum date" for a
// lump sum), so it is queried *after* the mode switch, by its own name.
//
// The two result waits carry `BACKTEST_TIMEOUT_MS` rather than the config's 15 s default: this is the
// one route whose latency swings by an order of magnitude with load, and the default sits below the
// measured worst case. See that constant's comment for the numbers.

test('Backtest: both modes produce curves and the in-sample label is on screen', async ({ page }) => {
  await gotoOffline(page, '/markets/sp500/backtest')

  // The run control exists only once `/api/settings` has answered and seeded the terms — so its
  // presence is the settings read's own proof, not a guess about timing.
  const run = page.getByRole('button', { name: 'Run backtest' })
  await expect(run).toBeVisible()

  const inSample = page.getByRole('heading', { name: 'This result is in-sample' })
  const chart = page.getByRole('img', { name: 'S&P 500 backtest', exact: true })

  // (a) The default mode: monthly contributions, no dates typed, so the server's own defaults apply.
  await run.click()

  // `in_sample` is `True` on every result (`schemas.py` makes it non-nullable), so this label's
  // presence is deterministic rather than incidental.
  await expect(inSample).toBeVisible({ timeout: BACKTEST_TIMEOUT_MS })
  await expect(chart).toBeVisible()
  // The result's own table caption names the mode that produced it — a fact only a result carries,
  // unlike the mode phrase, which also renders under the form's picker.
  await expect(page.getByText('One contribution plan beside its baseline')).toBeVisible()

  // (b) Lump sum: a second run in the other mode. `lump_sum` requires its own date — a lump sum with
  // none is the server's 422 — so the input is filled rather than left to a default that does not
  // exist for this mode.
  const contributionsCaption = page.getByText('One contribution plan beside its baseline')
  const lumpSumCaption = page.getByText('One lump sum beside its baseline')

  await page.getByRole('combobox', { name: 'Mode', exact: true }).selectOption({ label: 'Lump sum' })
  await page.getByRole('textbox', { name: 'Lump sum date' }).fill('2010-01-01')
  await run.click()

  // The order here is load-bearing, and it is the one bug this test had to be rewritten for. The
  // in-sample heading and the chart are the *same* elements in both runs, so asserting them straight
  // after the second click passes instantly on the first run's result and proves nothing about the
  // second. Waiting for the previous mode's caption to be **gone** is what makes the page's state
  // observable: a result replaces the previous result, so the old caption disappearing is the signal
  // that the second response has landed — and it is the wait that needs the lump-sum budget, because
  // this mode measures 21.9 s where the first measured 2.1 s.
  await expect(contributionsCaption).toHaveCount(0, { timeout: BACKTEST_TIMEOUT_MS })
  await expect(inSample).toBeVisible({ timeout: BACKTEST_TIMEOUT_MS })
  await expect(chart).toBeVisible()
  await expect(lumpSumCaption).toBeVisible()
})

test('Data & quality states the stored record and its flags', async ({ page }) => {
  await gotoOffline(page, '/markets/sp500/data-quality')

  // The record panel, and three facts inside it that a never-landed series would print as dashes —
  // so a dash here means the ingest wrote nothing, which is exactly what this pass must not accept.
  const record = page.locator('dl[aria-label="The stored record"]')
  await expect(record).toBeVisible()
  await expect(record.locator('[data-fact="source"] dd')).not.toHaveText(EM_DASH)
  await expect(record.locator('[data-fact="first"] dd')).not.toHaveText(EM_DASH)
  await expect(record.locator('[data-fact="last"] dd')).not.toHaveText(EM_DASH)

  // The flag set is a property of the committed bundle, not of offline mode, so this asserts one of
  // the two honest answers: a table of flags, or the sentence that says there are none. Either is
  // real content; pinning a specific flag would turn a re-captured bundle into a red test.
  const flagsTable = page.getByRole('table', { name: 'Data-quality flags' })
  const noFlags = page.getByText(NO_FLAGS_NOTE)
  await expect(flagsTable.or(noFlags)).toBeVisible()
})

test('Compare draws the overlay and a correlation cell', async ({ page }) => {
  // A deep link is enough: `parseSelection` seeds the selection from the query string, so this is
  // the same request a click-driven selection would produce.
  await gotoOffline(page, '/compare?markets=sp500,gold')

  await expect(page.getByRole('heading', { level: 2, name: 'Compare' })).toBeVisible()
  await expect(page.getByRole('img', { name: 'Selected markets chart', exact: true })).toBeVisible()

  const correlation = page.getByRole('table', { name: 'Correlation' })
  await expect(correlation).toBeVisible()

  // One off-diagonal cell, read as a signed coefficient with two decimals: `+0.42`, `-0.11`, `0.00`.
  // `5&`/`gold` share a long history, so the pair is measurable rather than the em-dash — and the
  // em-dash is a different claim ("could not measure"), which this pattern deliberately rejects.
  await expect(correlation.locator('td[data-pair="sp500:gold"]')).toHaveText(/^[+-]?\d+\.\d{2}$/)
})

test('Settings renders its six sections and the 21 thresholds', async ({ page }) => {
  await gotoOffline(page, '/settings')

  await expect(page.getByRole('heading', { level: 2, name: 'Settings' })).toBeVisible()

  // Six sections, each with its own `data-section`: two writable (keys, thresholds) and the backtest
  // defaults, plus the three read-only ones that name the file which owns them.
  await expect(page.locator('[data-section]')).toHaveCount(6)
  for (const section of ['keys', 'thresholds', 'backtest', 'refresh', 'crash', 'priority']) {
    await expect(page.locator(`[data-section="${section}"]`)).toBeVisible()
  }

  // The read-only sections' whole point: a reader is told where the value lives. Without these three
  // assertions the sections could be empty headings and this test would still pass.
  await expect(page.locator('[data-section="refresh"]')).toContainText('backend/app/config.py')
  await expect(page.locator('[data-section="crash"]')).toContainText(
    'backend/app/analysis/episodes.py',
  )
  await expect(page.locator('[data-section="priority"]')).toContainText(
    'backend/app/data/registry.yaml',
  )

  // All 21 rule thresholds, each a row carrying the wire name it was resolved from.
  await expect(page.locator('[data-section="thresholds"] tr[data-threshold]')).toHaveCount(21)

  // The keys section, which on this scratch database states the honest offline answer rather than a
  // table: `make e2e` seeds no provider key, and seeding one would make the suite mutate state a
  // person never asked for. So the assertion is the sentence, not three stored-key rows.
  const storedKeys = page.getByRole('table', { name: 'Stored keys' })
  await expect(page.locator('[data-section="keys"]').getByText(NO_KEY_STORED).or(storedKeys)).toBeVisible()
})

test('a "?" on an Overview headline reaches its glossary entry', async ({ page }) => {
  await gotoOffline(page, '/')

  const headlines = page.locator('dl[aria-label="Headline statistics"]')
  await expect(headlines).toBeVisible()

  // The plan's own route into the glossary: through a popover's "Open in glossary", not a typed URL.
  // The name is matched as a prefix rather than spelled out, because it is `Explain <entry title>`
  // and the entry's title is the glossary's to change; this spec cares that *a* headline explains.
  await headlines.getByRole('button', { name: /^Explain / }).first().click()
  await page.getByRole('button', { name: 'Open in glossary' }).click()

  // The hash is read back off the URL rather than retyped, then checked against the page: the entry
  // must exist and must be the one the page focused, which is what makes "the link landed" true for
  // a keyboard reader as well as for the address bar.
  await expect(page).toHaveURL(/\/glossary#.+/)
  const hash = decodeURIComponent(new URL(page.url()).hash.replace(/^#/, ''))
  expect(hash).not.toBe('')

  const entry = page.locator(`[data-glossary-id="${hash}"]`)
  await expect(entry).toBeVisible()
  await expect
    .poll(() => page.evaluate(() => document.activeElement?.getAttribute('data-glossary-id') ?? null))
    .toBe(hash)
})

test('the header says the process is offline, on every route', async ({ page }) => {
  await gotoOffline(page, '/')

  const panel = page.locator(HEALTH_PANEL)
  await expect(panel).toBeVisible()

  // The date line renders a real date, and the marker says the process fetches nothing. The
  // *staleness* verdict is deliberately not asserted: it is decided by the ingest layer against its
  // own clock, so it changes with the calendar rather than with this milestone.
  await expect(panel).toContainText(/Data as of \d/)
  await expect(panel).toContainText(OFFLINE_MARKER)

  // The panel lives in the shell header, above every route branch — so the marker has to survive the
  // three page routes as well as the market ones. `/settings` matters most: it is where a reader goes
  // when the markets read itself failed.
  //
  // **The route changes are clicks in the app's own `nav[aria-label="Pages"]`, not fresh page loads,
  // and that is a correctness requirement rather than thrift.** A fresh load mounts the rail, which
  // asks for one sparkline per market — 21 full-history analyses the *server* has already started and
  // cannot cancel. Abandoning them by navigating away leaves them computing in the server's queue,
  // and the next test's `/api/markets` (21 more analyses) then queues behind that backlog and
  // overruns its own budget. Measured: an earlier version of this test did four full loads, and
  // `smoke.spec.ts` — which runs after it — failed its 15 s rail poll with the count at 0 while
  // `/api/health` answered in 47 ms, then passed in 18 s when run alone. The abandoned work was the
  // difference, and this test also overran its own 90 s budget paying for four bursts.
  //
  // Clicking is also the truer test of the claim: the marker must survive *route changes* within one
  // session, which is what the shell promises, rather than being re-established by a reload.
  const pages = page.locator('nav[aria-label="Pages"]')
  for (const name of ['Settings', 'Glossary', 'Compare']) {
    await pages.getByRole('link', { name, exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/${name.toLowerCase()}$`))
    await expect(page.locator(HEALTH_PANEL)).toContainText(OFFLINE_MARKER)
  }
})

// --- The bundle --------------------------------------------------------------------------------

/**
 * The bundled row count for one series, read from `backend/app/data/reference/manifest.json`.
 *
 * Read rather than hard-coded so a re-captured bundle does not silently turn an equality into a
 * comparison against a stale number; throws when the series is absent, because the bundle not
 * covering a market this spec names is a misconfiguration rather than a skip. The same reader
 * `smoke.spec.ts` keeps privately — see this file's header on the duplication.
 */
function storedRows(slug: string): number {
  const manifestPath = resolve(
    FRONTEND_DIR,
    '..',
    'backend',
    'app',
    'data',
    'reference',
    'manifest.json',
  )
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8')) as {
    readonly series: Readonly<Record<string, { readonly rows: number }>>
  }
  const entry = manifest.series[slug]
  if (entry === undefined) {
    throw new Error(`the committed bundle has no series '${slug}' in ${manifestPath}`)
  }
  return entry.rows
}
