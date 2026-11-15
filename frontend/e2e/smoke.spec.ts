// The smoke test: the shortest end-to-end proof that the shipped bundle works in a real browser.
//
// One test, four steps in the order a person meets the app — load, pick a market, change the window,
// watch the chart follow. Each step is a `test.step`, so a failure names the step rather than the
// line, and the whole flow shares one page because that is what it is describing: a session, not
// four independent facts.
//
// Three decisions shape the assertions.
//
// 1. **It drives only surfaces that exist, and nothing from a neighbouring milestone.** No health
//    panel, no Refresh control, no "Data as of" line — those are milestones 3 and 4's, and asserting
//    them here would make this spec a second, weaker copy of their tests while failing at the commit
//    they land in.
//
// 2. **Step 2 picks a market that is not the first registry row.** `/` redirects to
//    `/markets/<first row>/overview` (`Shell.tsx`'s `firstMarketHref`), so clicking the first row
//    would assert nothing at all about picking. `Gold` is another group's row, so its URL is proof
//    the click moved the selection.
//
// 3. **Step 4 reads the drawn series from the app's own readout, not from pixels.** `OverviewTab`
//    renders `dl[aria-label="What is drawn"]`, whose `Points drawn` row is
//    `seriesResponse.dates.length` — the app stating what it drew, from the payload. The rejected
//    alternatives: an ECharts internals read would need `echarts` exposed on `window` (it is a
//    bundled module, not a global), which is a production change made for a test's benefit; and a
//    screenshot baseline fails on a font update while proving nothing about the data.
//
// The window's date is chosen inside the bundle's stored range for `gold` (2000-08-29 … 2026-11-11)
// and well away from its end. A date *past* the last observation would empty the curve rather than
// shorten it, which a naive "something changed" assertion would accept for the wrong reason — hence
// the strict decrease below, plus the URL's own `start` parameter.
//
// **Why the spec waits for the network to go quiet.** The Overview tab asks for four payloads and
// the rail for one sparkline per market — 25 requests, 21 of them cold analysis runs. The browser has
// six connections per origin, so a change made while that burst is still draining has its own
// request queued behind it and the chart does not redraw inside any sane assertion timeout. That is
// not hypothetical: before `waitForApiQuiet` existed, the trace of a failed run showed
// `gold/series?start=2010-01-01` issued and never answered while the sparkline burst finished. A
// longer timeout papers over it; waiting for quiet makes the step depend only on the one before it.

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { expect, test, type Page, type Request } from '@playwright/test'

import { E2E_SKIP_REASON, FRONTEND_DIR, e2eReady } from './preconditions'

// The skip guard, spelled as `backend/tests/test_static.py`'s `needs_build` spells it: when the
// pieces are absent the test is *reported* as skipped with the reason, rather than failing. That is
// what keeps `make test` green and offline on a clean checkout. `make e2e` sets `E2E_REQUIRE`, and
// `playwright.config.ts` throws there before any test runs.
test.skip(!e2eReady(), E2E_SKIP_REASON)

/**
 * The not-advice sentence, asserted as a literal rather than imported from `src/shell/Shell.tsx`.
 *
 * Importing it would pull `Shell.tsx` — and therefore React, the router and ECharts — into the
 * Playwright Node process for the sake of one string. A one-sentence duplication is the price of
 * that process boundary, and this comment is what stops the duplication reading as an oversight.
 * `Shell.test.tsx` asserts the same sentence against the exported constant, so a reword is caught
 * there first.
 */
const NOT_ADVICE =
  'A mechanical summary of past behaviour — not a forecast, and not financial advice.'

/** A date inside gold's stored range (2000-08-29 … 2026-11-11), well away from its end. */
const WINDOW_START = '2010-01-01'

/** The market step 2 picks: not the first registry row, so the click is what changes the page. */
const PICKED_NAME = 'Gold'
const PICKED_ID = 'gold'
const FIRST_ID = 'sp500'

/** How long a quiet window must last before the burst is declared over. */
const QUIET_MS = 400

/**
 * An in-flight counter for the app's own API calls, installed once before the first navigation.
 *
 * Returned as a function that resolves when the count has been zero for `QUIET_MS`, so a step can
 * say "the page has finished this burst" rather than "it has probably finished by now". It is
 * attached before `goto` rather than inside the waiting call because the requests worth waiting for
 * (`/api/markets` and the sparkline burst) start during the very first render.
 *
 * Bounded by its own timeout, and its failure names the count: a request that never completes is a
 * real fault and should read as one, not as an assertion that timed out elsewhere.
 */
function apiQuiet(page: Page, timeoutMs = 45_000): (quietMs?: number) => Promise<void> {
  const inFlight = new Set<Request>()
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/api/')) inFlight.add(request)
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
      if (inFlight.size === 0) {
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

test('load, pick a market, change the window, and the chart follows', async ({ page }) => {
  // The rail is a `nav` of real links; scoping to it keeps a market name from matching a link
  // anywhere else on the page.
  const rail = page.locator('nav[aria-label="Markets"]')
  const drawnPoints = page
    .locator('dl[aria-label="What is drawn"]')
    .locator('div', { has: page.locator('dt', { hasText: 'Points drawn' }) })
    .locator('dd')

  const quiet = apiQuiet(page)

  await test.step('1. the shell loads', async () => {
    await page.goto('/')

    await expect(page.locator('h1')).toHaveText('Market Analysis')
    // "Several", not an exact count: the rail is the registry, and this step is about the frame
    // arriving at all. The exact membership is `registry.yaml`'s to change, not this spec's to pin.
    // `expect.poll` rather than a bare `count()`: the rail is populated by `/api/markets`, which is a
    // fetch after first paint, and `count()` does not auto-wait the way a locator assertion does.
    await expect.poll(() => rail.getByRole('link').count()).toBeGreaterThanOrEqual(15)
    await expect(page.locator('footer')).toHaveText(NOT_ADVICE)

    // `/` redirects to the first registry row, which is *why* step 2 has to pick another one.
    await expect(page).toHaveURL(new RegExp(`/markets/${FIRST_ID}/overview$`))
  })

  await test.step('2. pick a market', async () => {
    await rail.getByRole('link', { name: PICKED_NAME, exact: true }).click()

    await expect(page).toHaveURL(new RegExp(`/markets/${PICKED_ID}/overview$`))
    const tabs = page.locator('nav[aria-label="Market tabs"]')
    await expect(tabs.getByRole('link', { name: 'Overview', exact: true })).toHaveAttribute(
      'aria-current',
      'page',
    )

    // The chart, drawn for the picked market's full history — this is what "the market is on
    // screen" means, and its `Points drawn` is the baseline step 4 compares against.
    await expect(page.getByRole('img', { name: `${PICKED_NAME} chart`, exact: true })).toBeVisible()

    // Let the opening burst finish, so step 3's change is not queued behind it (see the header).
    await quiet()
  })

  await test.step('3. change the window', async () => {
    // The baseline, read before the window moves: the full history the bundle holds for this market.
    const pointsBefore = await readPoints(drawnPoints)
    expect(pointsBefore).toBe(storedRows(PICKED_ID))

    // `#control-start`'s accessible name is "From" (`#control-end` is "To"), because the caption is
    // a real `<label for>` and that is what the control bar's tests query by too.
    const from = page.getByLabel('From', { exact: true })
    await expect(from).toBeVisible()

    await from.fill(WINDOW_START)
    await expect(from).toHaveValue(WINDOW_START)
  })

  await test.step('4. the chart updates', async () => {
    // (a) The view is written to the URL — `useView` mirrors every control into the query string.
    await expect(page).toHaveURL(new RegExp(`[?&]start=${WINDOW_START}(&|$)`))

    // (b) The chart is still drawn: it disappears, rather than merely narrowing, if the request was
    // refused or the tab fell back to its pending state.
    await expect(page.getByRole('img', { name: `${PICKED_NAME} chart`, exact: true })).toBeVisible()

    // (c) The drawn series is *shorter*. `Points drawn` is `seriesResponse.dates.length`, read out
    // of the payload by `readoutLines`, so this is the app's own answer about what it drew.
    await quiet()
    const pointsAfter = await readPoints(drawnPoints)

    expect(pointsAfter).toBeGreaterThan(0)
    expect(pointsAfter).toBeLessThan(storedRows(PICKED_ID))
  })
})

/** The readout's `Points drawn` value as a number, once the row is there and numeric. */
async function readPoints(row: ReturnType<Page['locator']>): Promise<number> {
  await expect(row).toHaveText(/^\d+$/)
  return Number(await row.innerText())
}

/**
 * The bundled row count for one series, read from `backend/app/data/reference/manifest.json`.
 *
 * Read rather than hard-coded so a re-captured bundle does not silently turn the strict "shorter"
 * assertion into a comparison against a stale number. Throws when the series is absent: the bundle
 * not covering the market this spec picks is a genuine misconfiguration, not a skip.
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
