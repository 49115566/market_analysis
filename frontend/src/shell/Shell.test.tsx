// The shell, the rail, the sparkline and the tab strip — one file, because none of these is
// interesting alone: the rail needs the payload, the row needs the route and the strip needs both.
//
// Since milestone 8 the Overview tab also fetches: one series, one stats read, one episodes read
// (with `both=true`) and one settings read for the market it is showing, and since milestone 9 the
// Peaks tab adds a peaks read of its own. This file's stub therefore answers seven routes rather
// than two — the same fixtures the rest of the suite uses — and the assertions that used to say
// "Overview asks for nothing" now say the opposite, which is the whole point of that milestone.
//
// Milestone 9 deleted `PlaceholderTab`, so the four "names %s and says what it will hold" cases are
// gone with it. Their replacements cannot be a rename: every live tab heads its `h2` with the
// **market's** name rather than the tab's label, so each case names the panel only that tab draws,
// and a fifth case walks all 21 fixture markets across all five tabs.
//
// Everything here is offline. `fetch` is replaced by a router-shaped stub serving the committed
// fixtures and a tiny hand-written series body, because:
//
//   * jsdom would otherwise attempt a real relative request, which `client.ts` faithfully turns into
//     a `network` failure that the shell renders as an alert — a confusing way for a test to fail;
//   * the rail fetches one sparkline per analysable row, so the stub is also the thing that proves
//     *which* rows asked at all. That is the plan's R2 discipline: yield and never-ingested rows must
//     request nothing.
//
// Harness facts this file carries itself (`vite.config.ts` sets no `test.globals`, no
// `restoreMocks`):
//
//   * `afterEach(cleanup)`, or the second render finds two trees;
//   * `window.history.replaceState(null, '', '/')`, because jsdom's location persists across tests
//     in a file and a test that navigates would otherwise set the next test's starting route;
//   * `vi.unstubAllGlobals()`, to put the real `fetch` back.
//
// Phase 8 turned `/settings` into a real route, so the "not a market at all" case now uses
// `/nonsense` and the three pages get a block of their own. That is the R7 rewrite: the new
// assertions are *stronger* than the ones they replaced — a heading, an intro, a header link with
// `aria-current`, an absent tab strip, a present 21-row rail, the footer and an unchanged pathname,
// rather than a single not-found sentence.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import type { HealthResponse, MarketRow, SeriesHealthRow } from '../api/types'
import { FLAGS } from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import healthFixture from '../api/__fixtures__/health.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import paceFixture from '../api/__fixtures__/pace_sp500.json'
import peaksFixture from '../api/__fixtures__/peaks_sp500.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import settingsFixture from '../api/__fixtures__/settings.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'
import App from '../App'
import {
  ADD_MARKET_LABEL,
  ASSET_CLASS_LABELS,
  FLAG_SEVERITY,
  PACE_BAND_LABELS,
  YIELD_NO_PACE,
  groupByAssetClass,
  healthLabel,
  isGraded,
  rowSeverity,
  sparklineWindow,
  yearBefore,
} from './LeftRail'
import { FORM_HEADING, FIELD_LABELS } from '../screens/AddMarketPanel'
import { FLAGS_LABEL, NO_FLAGS_NOTE, RECORD_LABEL } from '../screens/DataQualityTab'
import { COMPARE_HEADING, COMPARE_INTRO } from '../screens/ComparePage'
import { GLOSSARY_HEADING, GLOSSARY_INTRO } from '../screens/GlossaryPage'
import { NOT_STORED, YIELD_NOT_CHARTED } from '../screens/OverviewTab'
import { SETTINGS_HEADING, SETTINGS_INTRO } from '../screens/SettingsPage'
import { humanDate } from '../format/numbers'
import { NOT_ADVICE, notFoundMessage } from './Shell'
import {
  AS_OF_PREFIX,
  HEALTH_PANEL_LABEL,
  UNAVAILABLE_PREFIX,
  behindSentence,
} from './HealthPanel'
import {
  FOLLOW_LATEST_LABEL,
  FORCE_LABEL,
  REFRESH_LABEL,
  REFRESH_PANEL_LABEL,
  REFUSED_PREFIX,
  followRunLabel,
} from '../screens/RefreshPanel'
import { Sparkline, sparklinePoints } from './Sparkline'
import { PAGE_LABELS, PAGES, TAB_LABELS, TABS, pageHref, type PageId, type TabId } from './router'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

/** The 21 recorded rows, in registry order. */
const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]

/** A `SeriesResponse`-shaped body; the sparkline reads `values` and nothing else. */
const SERIES_BODY = {
  meta: { id: 'sp500', name: 'S&P 500', asset_class: 'equity', measure: 'price', currency: 'USD' },
  view: {},
  warnings: [],
  thresholds: null,
  dates: ['2025-11-10', '2026-05-10', '2026-11-10'],
  values: [100, 90, 120],
  basis: 'price',
  source_span: ['2025-11-10', '2026-11-10'],
}

interface ApiStub {
  /** Every URL requested, in order. */
  readonly requests: string[]
  /** Just the `/series` requests, which is what the sparkline discipline is asserted on. */
  readonly seriesRequests: string[]
}

/** A JSON `Response`, at module scope so `stubApi` does not rebuild it on every call. */
function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

interface StubOptions {
  readonly rows?: readonly MarketRow[]
  /** Answer `/api/markets` with a refusal instead of a payload. */
  readonly marketsFailure?: { readonly status: number; readonly detail: string }
  /** Answer every `/series` request with the shape a yield series gets: a 409. */
  readonly seriesFailure?: boolean
  /**
   * The rows every `GET /api/markets` **after the first** answers with.
   *
   * The add flow re-reads the rail when its run closes, so a test that wants to see the new market
   * appear answers the first read with the 21 curated rows and the second with those plus the added
   * one — which is exactly what the server does once the write has landed.
   */
  readonly rowsAfterAdd?: readonly MarketRow[]
  /** Answer `POST /api/markets` with a refusal instead of a 201. */
  readonly addFailure?: { readonly status: number; readonly detail: string }
  /**
   * The payload `GET /api/health` answers with, defaulting to the recorded fixture.
   *
   * A knob rather than a constant because the panel's conditions are constructed: the recording can
   * only carry the condition its own ingest produced (see `HealthPanel.test.tsx`'s header).
   */
  readonly health?: HealthResponse
  /** Answer `GET /api/health` with a refusal instead of a payload. */
  readonly healthFailure?: { readonly status: number; readonly detail: string }
  /**
   * Answer `POST /api/refresh` with a refusal instead of a 202.
   *
   * The refresh panel's own refusals are `RefreshPanel.test.tsx`'s business; this knob exists so the
   * frame test can prove the *placement* — that the header carries the control and that the control's
   * sentence reaches the reader on whatever route they are on.
   */
  readonly refreshFailure?: { readonly status: number; readonly detail: string }
}

/** The row `POST /api/markets` answers with: the registry half present, `health: null` by design. */
const ADDED_ROW: MarketRow = {
  ...ROWS[0],
  id: 'gspc',
  name: 'S&P 500 Composite',
  health: null,
  flags: ['unverified'],
  badge: null,
}

/**
 * The snapshot a run for an added market answers with when no source could answer.
 *
 * A failed series carries no flags of its own for one that never landed, which is why the panel
 * names `unverified` + `all_sources_failed` itself — and why the row the rail re-reads carries them
 * at the top level, where the dot grades them (milestone 10's headline case).
 */
const FAILED_SNAPSHOT = {
  run_id: 7,
  status: 'failed',
  mode: 'incremental',
  started_at: '2026-11-12T00:00:00Z',
  finished_at: '2026-11-12T00:00:04Z',
  note: null,
  total: 1,
  ok: 0,
  failed: 1,
  skipped: 0,
  seeded: 0,
  series: [
    { slug: 'gspc', kind: 'series_failed', source: null, rows: 0, flags: [], skipped: false, message: '' },
  ],
  summary: null,
}

/**
 * The snapshot a live refresh answers with, for the frame's `/latest` and `POST` branches.
 *
 * `finished_at: null` with `status: 'running'` is the open-run pair, so a case can see the poll
 * still asking. Nothing here asserts this body: `RefreshPanel.test.tsx` owns the payload conditions,
 * and this file owns only that the control is in the header.
 */
const RUNNING_SNAPSHOT = {
  run_id: 7,
  status: 'running',
  mode: 'incremental',
  started_at: '2026-11-12T00:00:00Z',
  finished_at: null,
  note: null,
  total: 21,
  ok: 2,
  failed: 0,
  skipped: null,
  seeded: null,
  series: [
    { slug: 'sp500', kind: 'series_done', source: 'bundled', rows: 412, flags: [], skipped: false, message: '' },
  ],
  summary: null,
}


/**
 * The analysis bodies the Overview tab reads.
 *
 * The committed fixtures rather than hand-written minimal objects: the tab parses `first_level`,
 * `moving_average_level` and `warnings` for its readout, and a stub that omitted a field would make
 * a correct component render `undefined` and fail for the wrong reason.
 */
const STATS_BODY = statsFixture
const EPISODES_BODY = episodesFixture
const PACE_BODY = paceFixture
const PEAKS_BODY = peaksFixture
const SETTINGS_BODY = settingsFixture
/**
 * The freshness payload the header panel is handed by default: the committed recording.
 *
 * Recorded rather than written here, so the panel's default state in this file is a fact about the
 * offline ingest. Cast because a static import would infer 21 literal row types for nothing.
 */
const HEALTH_BODY = healthFixture as unknown as HealthResponse

/** Whether a `/series` URL is a rail sparkline: they are the ones that carry a window. */
function isSparkline(url: string): boolean {
  return url.includes('/series') && url.includes('start=')
}

/**
 * Replace `fetch` with a stub that answers every route the shell and its live tab use.
 *
 * Routing on the URL rather than on call order keeps each test's assertions about *what was asked*
 * rather than about how many times something was asked — which is the property that matters for the
 * rail's twenty-one rows.
 */
function stubApi(options: StubOptions = {}): ApiStub {
  const rows = options.rows ?? ROWS
  const requests: string[] = []
  const seriesRequests: string[] = []
  // How many `GET /api/markets` reads have been answered, so `rowsAfterAdd` can apply to the second.
  let marketReads = 0

  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    requests.push(url)

    if (url === '/api/markets' && method === 'POST') {
      if (options.addFailure !== undefined) {
        const failure = options.addFailure
        return Promise.resolve(jsonResponse({ detail: failure.detail }, failure.status))
      }
      return Promise.resolve(jsonResponse({ market: ADDED_ROW, run_id: 7, status: 'running' }, 201))
    }

    if (url === '/api/markets') {
      if (options.marketsFailure !== undefined) {
        const failure = options.marketsFailure
        return Promise.resolve(jsonResponse({ detail: failure.detail }, failure.status))
      }
      marketReads += 1
      const after = options.rowsAfterAdd
      const body = after !== undefined && marketReads > 1 ? [...rows, ...after] : rows
      return Promise.resolve(jsonResponse({ markets: body }))
    }

    if (/^\/api\/refresh\/\d+$/.test(url)) {
      return Promise.resolve(jsonResponse(FAILED_SNAPSHOT))
    }

    // The two refresh branches, matched before the catch-all for the reason the health branch's
    // comment gives: a missing stub would surface as a mystery 404 in a case three milestones old.
    // The run a `POST /api/refresh` starts is closed on its first read, so the panel settles at once.
    if (url === '/api/refresh' && method === 'POST') {
      if (options.refreshFailure !== undefined) {
        const failure = options.refreshFailure
        return Promise.resolve(jsonResponse({ detail: failure.detail }, failure.status))
      }
      return Promise.resolve(jsonResponse({ run_id: 7, status: 'running' }, 202))
    }
    if (url === '/api/refresh/latest') {
      return Promise.resolve(jsonResponse(RUNNING_SNAPSHOT))
    }

    if (/^\/api\/markets\/[^/?]+\/series/.test(url)) {
      seriesRequests.push(url)
      if (options.seriesFailure === true) {
        return Promise.resolve(jsonResponse({ detail: 'this series cannot be analysed' }, 409))
      }
      // The live curve is the recorded full history; a rail sparkline gets the tiny body above, so
      // a test asserting a sparkline's own URL never has to parse 24 833 points.
      return Promise.resolve(jsonResponse(isSparkline(url) ? SERIES_BODY : seriesFixture))
    }

    if (/^\/api\/markets\/[^/?]+\/stats/.test(url)) return Promise.resolve(jsonResponse(STATS_BODY))
    if (/^\/api\/markets\/[^/?]+\/episodes/.test(url)) {
      return Promise.resolve(jsonResponse(EPISODES_BODY))
    }
    if (/^\/api\/markets\/[^/?]+\/pace/.test(url)) {
      return Promise.resolve(jsonResponse(PACE_BODY))
    }
    // The Peaks tab asks for this on mount. Without it the tab renders a refusal and no table,
    // which would look like a broken tab rather than like a missing stub.
    if (/^\/api\/markets\/[^/?]+\/peaks/.test(url)) {
      return Promise.resolve(jsonResponse(PEAKS_BODY))
    }
    // The freshness panel reads this on mount, above every route branch. Matched before the
    // catch-all so a missing branch cannot masquerade as a panel failure in an unrelated case.
    if (url === '/api/health') {
      if (options.healthFailure !== undefined) {
        const failure = options.healthFailure
        return Promise.resolve(jsonResponse({ detail: failure.detail }, failure.status))
      }
      return Promise.resolve(jsonResponse(options.health ?? HEALTH_BODY))
    }

    if (url.startsWith('/api/settings')) return Promise.resolve(jsonResponse(SETTINGS_BODY))

    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })

  return { requests, seriesRequests }
}

/** Render the shell and wait for the rail, which exists only once the payload has landed. */
async function renderShell(): Promise<void> {
  render(<App />)
  await screen.findByRole('navigation', { name: 'Markets' })
  await screen.findByRole('link', { name: 'S&P 500' })
}

/** The rail's links, in DOM order. */
function railLinks(): HTMLElement[] {
  return within(screen.getByRole('navigation', { name: 'Markets' })).getAllByRole('link')
}

/**
 * The freshness panel, by its own labelled region.
 *
 * Module scope rather than inside its `describe`, because it captures nothing: the panel is found by
 * its accessible name, and a helper recreated per call is what `oxlint`'s
 * `consistent-function-scoping` objects to.
 */
function healthPanel(): HTMLElement {
  return screen.getByRole('region', { name: HEALTH_PANEL_LABEL })
}

/**
 * The refresh control, by its own labelled region.
 *
 * Scoped for a second reason beyond the usual one: the header carries two regions, and an unscoped
 * `getByRole('button', { name: 'Refresh' })` would find this panel's trigger only until something
 * else on the page grew a button with that word.
 */
function refreshPanel(): HTMLElement {
  return screen.getByRole('region', { name: REFRESH_PANEL_LABEL })
}

/**
 * The main pane.
 *
 * Needed because the rail's group headings are `h2`s too, so a bare `getByRole('heading', {level:
 * 2})` finds seven of them plus the tab panel's — and the failure reads as a duplicate-heading bug
 * rather than as a query that was not scoped.
 */
function mainPane(): HTMLElement {
  return screen.getByRole('main')
}

/**
 * The add-market panel, by its own labelled region.
 *
 * Scoped rather than queried document-wide because the Overview tab's control bar owns a
 * "Currency" control too: an unscoped `getByLabelText('Currency')` finds two nodes, and the failure
 * reads as a duplicate-label bug rather than as a query that was not scoped.
 */
function addPanel(): HTMLElement {
  return screen.getByRole('region', { name: FORM_HEADING })
}

/** A fixture row with fields overridden, for the states no recorded row is in. */
function rowWith(overrides: Partial<MarketRow>): MarketRow {
  return { ...ROWS[0], ...overrides }
}

/** A health row for a series that landed, so a constructed market can carry one. */
const LANDED_HEALTH: SeriesHealthRow = {
  slug: 'probe',
  name: 'Probe',
  source: 'bundled',
  rows: 500,
  first: '2025-11-10',
  last: '2026-11-10',
  gap_count: 0,
  worst_gap_days: 3,
  basis: 'price',
  measure: 'price',
  currency: 'USD',
  last_refresh_at: '2026-11-12T00:00:00Z',
  last_refresh_status: 'ok',
  flags: [],
}

describe('the shell frame', () => {
  it('keeps one h1 and the not-advice footer verbatim', async () => {
    stubApi()
    await renderShell()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Market Analysis')
    expect(screen.getByText(NOT_ADVICE)).toBeInTheDocument()
    expect(NOT_ADVICE).toBe(
      'A mechanical summary of past behaviour — not a forecast, and not financial advice.',
    )
  })

  it('renders a loading state before the payload lands', () => {
    // A promise that never settles: the shell stays in its first render, which is the state a slow
    // `/api/markets` (360–650 ms per the plan's measurement) actually shows.
    vi.stubGlobal('fetch', () => new Promise<Response>(() => {}))
    render(<App />)
    expect(screen.getByRole('status')).toHaveTextContent('Loading markets')
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument()
  })

  it("renders the API's own sentence when the markets read fails", async () => {
    stubApi({ marketsFailure: { status: 409, detail: 'the database is not available' } })
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent('the database is not available')
    // The frame survives a failed payload: a header, a footer and no invented rows.
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument()
    expect(screen.getByText(NOT_ADVICE)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'S&P 500' })).not.toBeInTheDocument()
  })
})

/**
 * The freshness panel, in the frame rather than on a screen (plan D2).
 *
 * These cases are about **placement and wiring**, which is all `Shell` owns: the payload conditions
 * themselves are `HealthPanel.test.tsx`'s, and the route is `client.test.ts`'s. What is proved here
 * is that the header renders the panel on a market route *and* on `/settings` — the page a reader
 * goes to when the markets read itself is broken — and that a failed health read says so without
 * pretending to be an app-level alarm.
 */
describe('the freshness panel', () => {
  it('is in the frame on a market route, showing the recorded date and verdict', async () => {
    stubApi()
    await renderShell()

    const panel = healthPanel()
    // In the header, not in the pane: the panel is a property of the frame and survives every tab.
    expect(window.document.querySelector('header')?.contains(panel)).toBe(true)
    expect(within(panel).getByText(`${AS_OF_PREFIX} ${humanDate(HEALTH_BODY.as_of)}`)).toBeVisible()
    expect(
      within(panel).getByText(behindSentence(HEALTH_BODY.stale_series, HEALTH_BODY.series.length)),
    ).toBeVisible()
  })

  it('is in the frame on /settings, where a reader goes when the markets read failed', async () => {
    // Both halves matter: the page route renders `PagePane` and skips the loading/failed/ready
    // branches, so a panel placed inside those branches would vanish exactly when it is most useful.
    stubApi({ marketsFailure: { status: 409, detail: 'the database is not available' } })
    window.history.replaceState(null, '', pageHref('settings'))
    render(<App />)

    expect(await within(mainPane()).findByText(SETTINGS_INTRO)).toBeInTheDocument()
    const panel = healthPanel()
    expect(window.document.querySelector('header')?.contains(panel)).toBe(true)
    expect(within(panel).getByText(`${AS_OF_PREFIX} ${humanDate(HEALTH_BODY.as_of)}`)).toBeVisible()
    // The markets sentence is still the page's alarm, and the health panel is not a second one.
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(screen.getAllByRole('alert')[0]).toHaveTextContent('the database is not available')
  })

  it("renders the API's own sentence when the health read fails, without an alert", async () => {
    const sentence = 'the freshness report could not be read from the store'
    stubApi({ healthFailure: { status: 409, detail: sentence } })
    await renderShell()

    const panel = healthPanel()
    expect(within(panel).getByText(`${UNAVAILABLE_PREFIX} ${sentence}`)).toBeVisible()
    // A freshness note that failed to load is not an app-level alarm, and the markets read succeeded,
    // so the document carries no alert at all. Three unscoped `queryByRole('alert')` assertions
    // elsewhere in this file depend on the same discipline.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('contributes no second live region, so the loading state stays singular', async () => {
    // The stub never settles, so both reads are in flight and every loading surface renders at once.
    // The pane's own "Loading markets…" must be the document's only `role="status"` — which is why
    // `HealthPanel` renders nothing rather than a skeleton while loading, and why `RefreshPanel`'s
    // idle state renders neither a status nor an alert.
    vi.stubGlobal('fetch', () => new Promise<Response>(() => {}))
    render(<App />)

    expect(screen.getAllByRole('status')).toHaveLength(1)
    expect(screen.getByRole('status')).toHaveTextContent('Loading markets')
    expect(screen.queryByRole('region', { name: HEALTH_PANEL_LABEL })).not.toBeInTheDocument()
    // The control is in the frame from the first render, and it says nothing until it is used.
    expect(within(refreshPanel()).getByRole('button', { name: REFRESH_LABEL })).toBeInTheDocument()
    expect(within(refreshPanel()).queryByRole('alert')).toBeNull()
  })
})

/**
 * The manual refresh, proved where the shell owns it: the placement and the wiring.
 *
 * The refusals, the per-series rows and the summary are `RefreshPanel.test.tsx`'s — this file's job
 * is that the control is in the **header on every route** (plan D2, the same reason the freshness
 * panel is there), that a 409 the route answers is actionable from the frame, and that a closed run
 * re-reads both the rail and the freshness report.
 */
describe('the manual refresh control', () => {
  it('is in the header, beside the freshness panel, on a market route and on /settings', async () => {
    stubApi()
    await renderShell()

    const control = refreshPanel()
    expect(window.document.querySelector('header')?.contains(control)).toBe(true)
    expect(within(control).getByRole('button', { name: REFRESH_LABEL })).toBeEnabled()
    expect(within(control).getByRole('button', { name: FORCE_LABEL })).toBeEnabled()

    // A page route renders `PagePane` and skips the markets branches, so a control placed inside
    // those would vanish exactly when a reader is elsewhere in the app.
    cleanup()
    window.history.replaceState(null, '', pageHref('settings'))
    await renderShell()
    expect(window.document.querySelector('header')?.contains(refreshPanel())).toBe(true)
  })

  it('names the run a 409 reports, and adopting it starts the poll', async () => {
    // The route refuses the POST because a run this browser did not start is already going — the one
    // case where a refusal is actionable rather than final.
    const stub = stubApi({
      refreshFailure: { status: 409, detail: 'a refresh is already running as run 7' },
    })
    await renderShell()

    fireEvent.click(within(refreshPanel()).getByRole('button', { name: REFRESH_LABEL }))

    const sentence = await within(refreshPanel()).findByRole('alert')
    expect(sentence).toHaveTextContent(`${REFUSED_PREFIX} `)
    expect(sentence).toHaveTextContent('a refresh is already running as run 7')

    fireEvent.click(within(refreshPanel()).getByRole('button', { name: followRunLabel(7) }))

    // `/latest` resolved it, and the panel is now polling that run's id — the refusal became a view.
    await waitFor(() => expect(stub.requests).toContain('/api/refresh/7'))
    expect(stub.requests).toContain('/api/refresh/latest')
    expect(within(refreshPanel()).queryByRole('button', { name: FOLLOW_LATEST_LABEL })).toBeNull()
  })

  it('re-reads the rail and the freshness report once a run closes', async () => {
    const stub = stubApi()
    await renderShell()

    // The two mount reads have happened, so anything further is the settle.
    const marketsBefore = stub.requests.filter((url) => url === '/api/markets').length
    const healthBefore = stub.requests.filter((url) => url === '/api/health').length

    fireEvent.click(within(refreshPanel()).getByRole('button', { name: REFRESH_LABEL }))

    // The stubbed run closes on its first read, so the run ends without a clock being advanced.
    await waitFor(() =>
      expect(stub.requests.filter((url) => url === '/api/markets').length).toBe(marketsBefore + 1),
    )
    expect(stub.requests.filter((url) => url === '/api/health').length).toBe(healthBefore + 1)
    expect(stub.requests).toContain('/api/refresh/7')
  }, 20_000)
})

describe('the left rail', () => {
  it('lists all 21 markets, grouped by asset class in first-appearance order', async () => {
    stubApi()
    await renderShell()

    const groups = within(screen.getByRole('navigation', { name: 'Markets' })).getAllByRole(
      'heading',
      { level: 2 },
    )
    expect(groups.map((group) => group.textContent)).toEqual([
      'Equity',
      'Bonds',
      'Commodities',
      'Real assets',
      'Currency',
      'Crypto',
      'Rates',
    ])
    expect(railLinks()).toHaveLength(21)
  })

  it('keeps registry order inside each group', async () => {
    stubApi()
    await renderShell()
    const names = railLinks().map((link) => link.textContent)
    expect(names.slice(0, 9)).toEqual([
      'S&P 500',
      'Nasdaq Composite',
      'Russell 2000',
      'FTSE 100',
      'DAX',
      'Nikkei 225',
      'Euro Stoxx 50',
      'MSCI World (URTH)',
      'Emerging Markets (EEM)',
    ])
    // The last group is the one-row context series, which is the interesting end of the list.
    expect(names.at(-1)).toBe('10-Year Treasury Yield (context)')
  })

  it('links every row to its market on the current tab', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/gold/statistics')
    await renderShell()

    const link = screen.getByRole('link', { name: 'S&P 500' })
    expect(link).toHaveAttribute('href', '/markets/sp500/statistics')
    expect(railLinks().map((anchor) => anchor.getAttribute('href'))).toContain(
      '/markets/tnx/statistics',
    )
  })

  it('marks the current market and only the current market', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/gold/overview')
    await renderShell()

    expect(screen.getByRole('link', { name: 'Gold' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: 'Silver' })).not.toHaveAttribute('aria-current')
    expect(railLinks().filter((link) => link.getAttribute('aria-current') === 'page')).toHaveLength(
      1,
    )
  })

  it('renders a yield series with no pace badge and the honest label', async () => {
    stubApi()
    await renderShell()

    // R5: `tnx` has health and appears in the rail, but every analysis route refuses it, so a badge
    // would be a permanent error beside a permanent row.
    expect(screen.getByText(YIELD_NO_PACE)).toBeInTheDocument()
    expect(YIELD_NO_PACE).toBe('No buy pace: a yield is not a price')
    const yieldRow = screen.getByRole('link', { name: '10-Year Treasury Yield (context)' })
      .parentElement
    expect(yieldRow).not.toBeNull()
    expect(within(yieldRow as HTMLElement).queryByLabelText(/^Buy pace/)).not.toBeInTheDocument()
  })

  it('renders a never-ingested market as a row, not as an omission', async () => {
    // No fixture row has `health: null`, so the state is constructed — which is exactly why this
    // test exists: "never landed" is a visible state and not a missing row.
    const neverLanded = rowWith({
      id: 'probe',
      name: 'Probe Market',
      health: null,
      flags: [],
      badge: null,
    })
    const stub = stubApi({ rows: [neverLanded] })
    render(<App />)
    window.history.replaceState(null, '', '/markets/probe/overview')
    expect(await screen.findByRole('link', { name: 'Probe Market' })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Health: not ingested' })).toBeInTheDocument()
    // A row with no stored bars has nothing to plot, so it must not ask for a series.
    expect(stub.seriesRequests).toEqual([])
  })

  it('says "not measurable" for a badge with no band, which is not the same as no badge', async () => {
    const unmeasured = rowWith({
      id: 'probe',
      name: 'Probe Market',
      health: LANDED_HEALTH,
      flags: [],
      badge: { band: null, score: null, as_of: null },
    })
    stubApi({ rows: [unmeasured] })
    window.history.replaceState(null, '', '/markets/probe/overview')
    render(<App />)
    expect(await screen.findByText('not measurable')).toBeInTheDocument()
  })

  it('labels a pace badge with its band, score and read date', async () => {
    // The recorded `sp500` badge is the bottom band with a zero score, read on 2026-11-10.
    stubApi({ rows: [rowWith({ health: LANDED_HEALTH, flags: [] })] })
    window.history.replaceState(null, '', '/markets/sp500/overview')
    render(<App />)
    const badge = await screen.findByRole('img', { name: /^Buy pace:/ })
    expect(badge).toHaveAccessibleName('Buy pace: very slow (score 0.00), as of 10 Nov 2026')
    expect(badge).toHaveTextContent(PACE_BAND_LABELS.very_slow)
  })

  it('gives a constructible row a humanised label for an asset class it does not know', async () => {
    const exotic = rowWith({ id: 'probe', name: 'Probe Market', asset_class: 'fine_art' })
    stubApi({ rows: [exotic] })
    render(<App />)
    expect(await screen.findByRole('heading', { level: 2, name: 'fine art' })).toBeInTheDocument()
    expect(ASSET_CLASS_LABELS['fine_art']).toBeUndefined()
  })
})

describe('the add-market entry point', () => {
  it('appears exactly once, and inside the Markets landmark', async () => {
    stubApi()
    await renderShell()

    const rail = screen.getByRole('navigation', { name: 'Markets' })
    const buttons = within(rail).getAllByRole('button', { name: ADD_MARKET_LABEL })
    expect(buttons).toHaveLength(1)
    // Once in the whole document, too: a second entry point elsewhere would pass the query above.
    expect(screen.getAllByRole('button', { name: ADD_MARKET_LABEL })).toHaveLength(1)
    // A button, not a link: it is not a market, so it must not be counted among the rail's rows.
    expect(within(rail).queryByRole('link', { name: ADD_MARKET_LABEL })).toBeNull()
    expect(railLinks()).toHaveLength(21)
  })

  it('opens the panel, which asks for nothing until it is submitted', async () => {
    const stub = stubApi()
    await renderShell()
    // R10: nothing is rendered while closed, so the pane's own heading is still the only one.
    expect(within(mainPane()).queryByRole('heading', { name: FORM_HEADING })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: ADD_MARKET_LABEL }))

    const panel = addPanel()
    expect(within(panel).getByLabelText(FIELD_LABELS.ticker)).toHaveValue('')
    expect(within(panel).getByLabelText(FIELD_LABELS.currency)).toHaveValue('')
    // Opening a form is not a request: no `/api/refresh` and no `POST /api/markets` yet, which is
    // why this test needs no route for either.
    expect(stub.requests.filter((url) => url.includes('/api/refresh'))).toEqual([])
  })

  it('closes and leaves the pane it was opened over', async () => {
    stubApi()
    await renderShell()
    fireEvent.click(screen.getByRole('button', { name: ADD_MARKET_LABEL }))

    fireEvent.click(within(addPanel()).getByRole('button', { name: 'Close' }))

    expect(screen.queryByRole('region', { name: FORM_HEADING })).toBeNull()
    // The route did not move, and the tab panel is back — the panel is a control, not a page.
    expect(window.location.pathname).toBe('/markets/sp500/overview')
    expect(
      await within(mainPane()).findByRole('img', { name: 'S&P 500 chart' }),
    ).toBeInTheDocument()
  })

  it('re-reads the rail when the run closes, so a failed fetch is flagged where it is seen', async () => {
    // The headline case, end to end: the add is accepted, the fetch fails, the rail re-reads, and
    // the new row carries the two flags with a problem dot — the market is not dropped.
    const broken = {
      ...ADDED_ROW,
      health: null,
      flags: ['unverified', 'all_sources_failed'],
    }
    const stub = stubApi({ rowsAfterAdd: [broken] })
    await renderShell()
    fireEvent.click(screen.getByRole('button', { name: ADD_MARKET_LABEL }))

    // The rail before the add has no such market.
    expect(screen.queryByRole('link', { name: ADDED_ROW.name })).toBeNull()

    const panel = addPanel()
    fireEvent.change(within(panel).getByLabelText(FIELD_LABELS.ticker), {
      target: { value: '^GSPC' },
    })
    fireEvent.change(within(panel).getByLabelText(FIELD_LABELS.name), {
      target: { value: ADDED_ROW.name },
    })
    fireEvent.change(within(panel).getByLabelText(FIELD_LABELS.currency), {
      target: { value: 'USD' },
    })
    fireEvent.change(within(panel).getByLabelText(FIELD_LABELS.note), {
      target: { value: 'the broadest US large-cap index, read against everything else' },
    })
    fireEvent.click(within(panel).getByRole('button', { name: 'Add market' }))

    // The 201 landed, so the panel polled its run; the run closed, so the rail was re-read. The
    // budget is explicit because this is six async hops — the 201, the snapshot, the ending, the
    // reload, the second `/api/markets` and a 22-row rail redraw — and RTL's 1 s default is not
    // enough for that chain when the suite is running its other files at the same time.
    expect(
      await screen.findByRole('link', { name: ADDED_ROW.name }, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(stub.requests).toContain('/api/refresh/7')

    const row = screen.getByRole('link', { name: ADDED_ROW.name }).parentElement as HTMLElement
    expect(
      within(row).getByRole('img', {
        name: 'Health: 2 problems: unverified, all sources failed',
      }),
    ).toBeInTheDocument()
  }, 20_000)
})

describe('the health dot and the flag table', () => {
  it('grades every one of the thirteen flags', () => {
    // Totality is what stops a flag added on the wire rendering as an unmarked dot.
    expect(FLAGS).toHaveLength(13)
    for (const flag of FLAGS) {
      expect(['ok', 'info', 'warning', 'problem']).toContain(FLAG_SEVERITY[flag])
    }
    expect(Object.keys(FLAG_SEVERITY)).toHaveLength(13)
  })

  it('does not read `price_only` alone as a problem', () => {
    const priceOnly = rowWith({ flags: ['price_only'], health: LANDED_HEALTH })
    expect(rowSeverity(priceOnly)).toBe('info')
    expect(healthLabel(priceOnly)).toBe('Health: 1 note: price only')
  })

  it('folds a row to its worst flag and names them all', () => {
    const sp500 = ROWS[0]
    expect(sp500.flags).toEqual(['long_gap', 'price_only'])
    expect(rowSeverity(sp500)).toBe('warning')
    expect(healthLabel(sp500)).toBe('Health: 2 warnings: long gap, price only')
  })

  it('calls a clean row good and a bad row a problem', () => {
    expect(healthLabel(rowWith({ flags: [] }))).toBe('Health: good')
    expect(healthLabel(rowWith({ flags: ['duplicate_dates'] }))).toBe(
      'Health: 1 problem: duplicate dates',
    )
  })

  it('treats a flag it has never heard of as a warning rather than ignoring it', () => {
    const drifted = rowWith({ flags: ['a_flag_from_a_later_phase'] })
    expect(rowSeverity(drifted)).toBe('warning')
    expect(healthLabel(drifted)).toBe('Health: 1 warning: a flag from a later phase')
  })

  it('grades a never-landed row by its flags, and calls a flagless one not ingested', () => {
    // Milestone 10's headline case: a source answered nothing, so the row has no health and carries
    // `unverified` + `all_sources_failed` at the top level. Calling that "not ingested" and giving
    // it the muted colour is the misreporting this milestone exists to remove.
    const broken = rowWith({ health: null, flags: ['unverified', 'all_sources_failed'], badge: null })
    expect(isGraded(broken)).toBe(true)
    expect(healthLabel(broken)).toBe('Health: 2 problems: unverified, all sources failed')
    expect(rowSeverity(broken)).toBe('problem')

    // A row that never landed and recorded nothing keeps the plain state — `Shell.test.tsx`'s own
    // never-ingested case, which must keep reading as it did.
    const quiet = rowWith({ health: null, flags: [], badge: null })
    expect(isGraded(quiet)).toBe(false)
    expect(healthLabel(quiet)).toBe('Health: not ingested')
  })

  it('draws a never-landed row’s dot in the problem colour, not the muted one', async () => {
    const broken = rowWith({
      id: 'probe',
      name: 'Probe Market',
      health: null,
      flags: ['unverified', 'all_sources_failed'],
      badge: null,
    })
    stubApi({ rows: [broken] })
    window.history.replaceState(null, '', '/markets/probe/overview')
    render(<App />)

    const dot = await screen.findByRole('img', { name: /^Health: 2 problems:/ })
    expect(dot).toHaveAccessibleName('Health: 2 problems: unverified, all sources failed')
    // The colour is the whole content of the dot, so its style is what a sighted reader sees.
    expect(dot.style.background).toContain('--color-state-negative')
  })
})

describe('the sparkline', () => {
  it('splits a hole into two segments instead of drawing through it', () => {
    const { segments, count } = sparklinePoints([1, 2, null, 3, 4], 64, 18)
    expect(count).toBe(4)
    expect(segments).toHaveLength(2)
    expect(segments[0]).toHaveLength(2)
    expect(segments[1]).toHaveLength(2)
    // The right-hand segment starts at index 3 of 5, not where the left one left off.
    expect(segments[1][0][0]).toBeCloseTo(1 + (3 / 4) * 62, 5)
  })

  it('draws a flat series through the middle, with no NaN', () => {
    const { segments } = sparklinePoints([5, 5, 5], 64, 18)
    expect(segments).toHaveLength(1)
    for (const [, y] of segments[0]) expect(y).toBeCloseTo(9, 5)
  })

  it('draws nothing for fewer than two finite values', () => {
    for (const values of [[], [1], [null, 3], [null, null]]) {
      const geometry = sparklinePoints(values, 64, 18)
      expect(geometry.segments).toEqual([])
    }
  })

  it('keeps every coordinate finite and inside the box', () => {
    const values = [0, -1e6, 3.5, null, 1e9, -0.5, 2]
    for (const segment of sparklinePoints(values, 64, 18).segments) {
      for (const [x, y] of segment) {
        expect(Number.isFinite(x)).toBe(true)
        expect(Number.isFinite(y)).toBe(true)
        expect(x).toBeGreaterThanOrEqual(0)
        expect(x).toBeLessThanOrEqual(64)
        expect(y).toBeGreaterThanOrEqual(0)
        expect(y).toBeLessThanOrEqual(18)
      }
    }
  })

  it('renders nothing at all for a single value', () => {
    const { container } = render(<Sparkline values={[1]} />)
    expect(container.querySelector('svg')).toBeNull()
  })

  it('renders one polyline per segment, hidden from assistive technology', () => {
    const { container } = render(<Sparkline values={[1, 2, null, 3, 4]} />)
    const svg = container.querySelector('svg')
    expect(svg).not.toBeNull()
    expect(svg).toHaveAttribute('aria-hidden', 'true')
    expect(container.querySelectorAll('polyline')).toHaveLength(2)
  })
})

describe('the sparkline request discipline', () => {
  it('asks for a one-year window ending at the series own last observation', async () => {
    const stub = stubApi()
    await renderShell()

    // `sp500`'s last stored observation is 2026-11-10, so the window is data-derived, never the
    // wall clock — which is what keeps this assertion from being a time bomb.
    expect(sparklineWindow(ROWS[0])).toEqual({ start: '2025-11-10', end: '2026-11-10' })
    await waitFor(() => {
      expect(stub.seriesRequests).toContain(
        '/api/markets/sp500/series?start=2025-11-10&end=2026-11-10',
      )
    })
  })

  it('asks nothing for a yield series', async () => {
    const stub = stubApi()
    await renderShell()
    await waitFor(() => {
      expect(stub.seriesRequests.length).toBeGreaterThan(0)
    })
    expect(stub.seriesRequests.some((url) => url.includes('/tnx/'))).toBe(false)
  })

  it('asks once per analysable row and no more', async () => {
    const stub = stubApi()
    await renderShell()
    // 21 rows, one of which is a yield: twenty sparklines. The windowed URLs are the sparklines —
    // the Overview tab's own curve has no window, and is asserted separately.
    await waitFor(() => {
      expect(stub.seriesRequests.filter(isSparkline)).toHaveLength(20)
    })
    expect(new Set(stub.seriesRequests.filter(isSparkline)).size).toBe(20)
  })

  it('leaves the row intact when its sparkline fails', async () => {
    stubApi({ seriesFailure: true })
    await renderShell()
    await waitFor(() => {
      expect(screen.getByRole('link', { name: 'S&P 500' })).toBeInTheDocument()
    })
    // A failed curve is decoration missing, not an error state: no alert, and the row keeps its
    // name, dot and badge.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    const sp500Row = screen.getByRole('link', { name: 'S&P 500' }).parentElement as HTMLElement
    expect(within(sp500Row).getByRole('img', { name: /^Health: 2 warnings/ })).toBeInTheDocument()
  })
})

describe('the year-before helper', () => {
  it('subtracts one calendar year', () => {
    expect(yearBefore('2026-11-10')).toBe('2025-11-10')
  })

  it('clamps 29 February to 28 February rather than rolling into March', () => {
    expect(yearBefore('2024-02-29')).toBe('2023-02-28')
    expect(yearBefore('2028-02-29')).toBe('2027-02-28')
  })
})

describe('the tab strip', () => {
  it('renders the five tabs with their labels and marks the current one', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/gold/statistics')
    await renderShell()

    const strip = within(screen.getByRole('navigation', { name: 'Market tabs' }))
    expect(strip.getAllByRole('link').map((link) => link.textContent)).toEqual([
      'Overview',
      'Peaks & crashes',
      'Statistics',
      'Backtest',
      'Data & quality',
    ])
    expect(TABS.map((tab) => TAB_LABELS[tab])).toEqual(
      strip.getAllByRole('link').map((link) => link.textContent),
    )
    expect(strip.getByRole('link', { name: 'Statistics' })).toHaveAttribute(
      'aria-current',
      'page',
    )
    expect(strip.getAllByRole('link', { name: 'Overview' })).toHaveLength(1)
    expect(strip.getByRole('link', { name: 'Overview' })).not.toHaveAttribute('aria-current')
  })

  it('carries the view query across a tab switch', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/gold/statistics?moving_average=200')
    await renderShell()

    const strip = within(screen.getByRole('navigation', { name: 'Market tabs' }))
    expect(strip.getByRole('link', { name: 'Backtest' })).toHaveAttribute(
      'href',
      '/markets/gold/backtest?moving_average=200',
    )
    // The rail keeps it too, so switching market does not drop the view either.
    expect(screen.getByRole('link', { name: 'Silver' })).toHaveAttribute(
      'href',
      '/markets/silver/statistics?moving_average=200',
    )
  })

  it('switches the main pane to the live tab when a tab is clicked, without a reload', async () => {
    stubApi()
    await renderShell()
    const strip = within(screen.getByRole('navigation', { name: 'Market tabs' }))

    fireEvent.click(strip.getByRole('link', { name: 'Backtest' }))

    // The live Backtest tab heads its `h2` with the *market's* name, not the tab's label — the
    // assertion is therefore the tab's own panel, not a heading called "Backtest" (which was the
    // placeholder's shape).
    expect(await within(mainPane()).findByRole('button', { name: 'Run backtest' })).toBeVisible()
    expect(within(mainPane()).getByRole('group', { name: 'Plan' })).toBeInTheDocument()
    expect(window.location.pathname).toBe('/markets/sp500/backtest')
  })
})

/**
 * Whether a market is one the four analysis tabs short-circuit.
 *
 * `tnx` is a yield, which every analysis route refuses, and a never-ingested row has no data to
 * answer with — so both render one honest sentence instead of a panel (plan D12/R6).
 */
function hasNothing(market: MarketRow): boolean {
  return market.measure === 'yield' || market.health === null
}

/**
 * Assert the panel a live tab renders, for a market that has data.
 *
 * Each case names something only that tab draws: the chart, the crash-episode table, the
 * eighteen-statistic table, the run button and its Plan fieldset, and the stored-record panel. A
 * `TabBody` that routed two tabs to the same component would fail here, which is the property the
 * four deleted "Phase 7 builds it." assertions cannot express.
 */
async function expectTabPanel(tab: TabId, market: MarketRow): Promise<void> {
  const pane = mainPane()
  switch (tab) {
    case 'overview':
      expect(await within(pane).findByRole('img', { name: `${market.name} chart` })).toBeVisible()
      return
    case 'peaks':
      expect(
        await within(pane).findByRole('heading', { level: 3, name: 'Crash episodes' }),
      ).toBeVisible()
      return
    case 'statistics':
      expect(
        await within(pane).findByRole('table', { name: 'The eighteen statistics' }),
      ).toBeVisible()
      return
    case 'backtest':
      expect(await within(pane).findByRole('button', { name: 'Run backtest' })).toBeVisible()
      expect(within(pane).getByRole('group', { name: 'Plan' })).toBeInTheDocument()
      return
    case 'data-quality':
      // The one tab that needs nothing beyond the `/api/markets` payload the shell already has.
      expect(await within(pane).findByLabelText(RECORD_LABEL)).toBeVisible()
      // Seven fixture markets carry no flag at all, and an empty table is not the honest answer for
      // them — the tab says so in a sentence, which is asserted here rather than skipped.
      if (market.flags.length === 0) {
        expect(within(pane).getByText(NO_FLAGS_NOTE)).toBeInTheDocument()
      } else {
        expect(within(pane).getByRole('table', { name: FLAGS_LABEL })).toBeInTheDocument()
      }
      return
  }
}

describe('the five live tabs', () => {
  it.each(TABS)('renders %s as its own panel rather than a placeholder', async (tab) => {
    stubApi()
    window.history.replaceState(null, '', `/markets/gold/${tab}`)
    await renderShell()

    // Every live tab heads its section with the market's name; the panel below is the tab's own.
    expect(within(mainPane()).getByRole('heading', { level: 2 })).toHaveTextContent('Gold')
    await expectTabPanel(tab, ROWS.find((row) => row.id === 'gold') as MarketRow)

    // The placeholder's own sentence, which no live tab may still say.
    expect(document.body.textContent).not.toContain('Phase 7 builds it.')
  }, 20_000)
})

describe('every fixture market on every tab', () => {
  // One shell mount per market, with the five tabs reached by clicking the strip — 21 mounts rather
  // than 105, and the click is the routing transition itself rather than a fresh deep link. The
  // timeout is raised because each mount draws a rail of twenty sparklines and up to three ECharts
  // panels in jsdom; the plan's R6 predicted this cost and this is its mitigation.
  it.each(ROWS.map((market) => market.id))(
    'renders all five tabs for %s',
    async (marketId) => {
      const market = ROWS.find((row) => row.id === marketId) as MarketRow
      stubApi()
      window.history.replaceState(null, '', `/markets/${marketId}/overview`)
      await renderShell()

      for (const tab of TABS) {
        const strip = within(screen.getByRole('navigation', { name: 'Market tabs' }))
        fireEvent.click(strip.getByRole('link', { name: TAB_LABELS[tab] }))
        expect(window.location.pathname).toBe(`/markets/${marketId}/${tab}`)

        // Every live tab heads its section with the market's name, so a not-found panel or a
        // placeholder is distinguishable from the real panel before anything is awaited.
        expect(within(mainPane()).getByRole('heading', { level: 2 })).toHaveTextContent(
          market.name,
        )

        // Data & quality is the exception to the short-circuit, and deliberately so: it makes no
        // request, so there is nothing to refuse, and a yield's `yield_series` flag or a
        // never-landed row's `unverified` flag is exactly what that screen exists to state.
        if (tab === 'data-quality') {
          await expectTabPanel('data-quality', market)
        } else if (hasNothing(market)) {
          // The honest short-circuit, on the four analysis tabs: one sentence, no chart, no table
          // of em-dashes, and no alert dressed up as a failure (plan D12/R6).
          expect(await within(mainPane()).findByRole('status')).toHaveTextContent(
            market.measure === 'yield' ? YIELD_NOT_CHARTED : NOT_STORED,
          )
        } else {
          await expectTabPanel(tab, market)
        }
        // A tab that threw would have taken the shell down; a refusal left in place would still let
        // the panel assertion pass, so the absence of an alert is stated on every tab.
        expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      }
    },
    30_000,
  )
})

describe('the overview tab', () => {
  it('states the market from the payload and asks for its own analysis', async () => {
    const stub = stubApi()
    window.history.replaceState(null, '', '/markets/gold/overview')
    await renderShell()

    expect(await screen.findByRole('heading', { level: 2, name: 'Gold' })).toBeInTheDocument()
    expect(screen.getByText(ROWS.find((row) => row.id === 'gold')?.note ?? '')).toBeInTheDocument()
    // Milestone 8 inverted this assertion on purpose: the tab is no longer a paragraph about the
    // registry row. It asks for the curve, the statistics, the episodes under both definitions, and
    // the crash default its slider needs — all for the market it is showing, and no other.
    await waitFor(() => {
      expect(stub.requests).toContain('/api/markets/gold/stats')
    })
    expect(stub.requests).toContain('/api/markets/gold/episodes?both=true')
    expect(stub.requests).toContain('/api/markets/gold/series')
    expect(stub.requests).toContain('/api/settings?market=gold')
    expect(stub.requests.some((url) => url.includes('/sp500/') && url.includes('stats'))).toBe(false)
  })

  it('draws the chart and the control bar for an analysable market', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/gold/overview')
    await renderShell()

    expect(await screen.findByRole('img', { name: 'Gold chart' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Time window' })).toBeInTheDocument()
    expect(screen.getByLabelText('From')).toBeInTheDocument()
  })

  it('states the yield caveat on the context series rather than pretending it is a price', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/tnx/overview')
    await renderShell()

    expect(within(mainPane()).getByRole('heading', { level: 2 })).toHaveTextContent(
      '10-Year Treasury Yield (context)',
    )
    expect(within(mainPane()).getByRole('note')).toHaveTextContent(
      'This is a yield, not a price',
    )
  })
})

describe('the root redirect', () => {
  it('replaces / with the first curated market, without pushing a history entry', async () => {
    stubApi()
    const before = window.history.length
    render(<App />)

    await waitFor(() => {
      expect(window.location.pathname).toBe('/markets/sp500/overview')
    })
    await screen.findByRole('link', { name: 'S&P 500' })
    expect(window.history.length).toBe(before)
    expect(screen.getByRole('link', { name: 'S&P 500' })).toHaveAttribute('aria-current', 'page')
    expect(within(mainPane()).getByRole('heading', { level: 2 })).toHaveTextContent('S&P 500')
  })

  it('does not redirect before the payload lands', async () => {
    vi.stubGlobal('fetch', () => new Promise<Response>(() => {}))
    render(<App />)
    // An early redirect would spell `/markets/undefined/overview`; the loading state is the proof
    // that the first market is read from the payload and not guessed.
    expect(window.location.pathname).toBe('/')
    expect(screen.getByRole('status')).toHaveTextContent('Loading markets')
  })
})

describe('routes this app does not have', () => {
  it('shows a not-found panel for an unknown market and keeps the rail', async () => {
    stubApi()
    window.history.replaceState(null, '', '/markets/no_such_market/overview')
    await renderShell()

    expect(screen.getByRole('alert')).toHaveTextContent(
      notFoundMessage('/markets/no_such_market/overview'),
    )
    expect(railLinks()).toHaveLength(21)
    // A typo must not bounce the reader somewhere they did not ask for.
    expect(window.location.pathname).toBe('/markets/no_such_market/overview')
  })

  it('shows a not-found panel for a path that is not a market at all', async () => {
    stubApi()
    window.history.replaceState(null, '', '/nonsense')
    await renderShell()

    expect(screen.getByRole('alert')).toHaveTextContent(notFoundMessage('/nonsense'))
    expect(screen.queryByRole('navigation', { name: 'Market tabs' })).not.toBeInTheDocument()
  })

  it('treats a page path with a second segment as unknown rather than as that page', async () => {
    // `/settings/x` is not a page, so it gets the not-found panel — the same panel this file used to
    // assert for `/settings` itself, which is now a real route.
    stubApi()
    window.history.replaceState(null, '', '/settings/x')
    await renderShell()

    expect(screen.getByRole('alert')).toHaveTextContent(notFoundMessage('/settings/x'))
    expect(railLinks()).toHaveLength(21)
  })
})

/**
 * What each page says, keyed by its id.
 *
 * A total `Record<PageId, …>` rather than a second parallel list: a fourth page added to `PAGES` is a
 * compile error here until someone states what it renders, and the test below derives its cases from
 * `PAGES` so reordering is one line.
 */
const PAGE_CONTENT: Record<PageId, { readonly heading: string; readonly intro: string }> = {
  settings: { heading: SETTINGS_HEADING, intro: SETTINGS_INTRO },
  glossary: { heading: GLOSSARY_HEADING, intro: GLOSSARY_INTRO },
  compare: { heading: COMPARE_HEADING, intro: COMPARE_INTRO },
}

/** The header's page links, in DOM order. */
function pageLinks(): HTMLElement[] {
  return within(screen.getByRole('navigation', { name: 'Pages' })).getAllByRole('link')
}

describe('the three top-level pages', () => {
  it.each(PAGES)('renders /%s as its own page, with the rail and no tab strip', async (page) => {
    stubApi()
    window.history.replaceState(null, '', pageHref(page))
    await renderShell()

    const pane = mainPane()
    expect(within(pane).getByRole('heading', { level: 2 })).toHaveTextContent(
      PAGE_CONTENT[page].heading,
    )
    expect(within(pane).getByText(PAGE_CONTENT[page].intro)).toBeInTheDocument()

    // D9: the rail stays because it is the app's navigation, and the tab strip does not render because
    // tabs are a per-market control.
    expect(railLinks()).toHaveLength(21)
    expect(screen.queryByRole('navigation', { name: 'Market tabs' })).not.toBeInTheDocument()

    // The shell's own furniture still applies: the not-advice footer, and no alert dressed up as a
    // failure on a screen that requested nothing.
    expect(screen.getByText(NOT_ADVICE)).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Market Analysis')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    // The header marks the page being read, exactly once — and no rail row is current on a page
    // route, because `marketId` is null there.
    const current = pageLinks().filter((link) => link.getAttribute('aria-current') === 'page')
    expect(current.map((link) => link.textContent)).toEqual([PAGE_LABELS[page]])
    expect(railLinks().filter((link) => link.getAttribute('aria-current') === 'page')).toHaveLength(
      0,
    )

    // A page must not be redirected by the `/` rule, which is the trap `parseRoute` returning
    // `unknown` for `/settings` used to be.
    expect(window.location.pathname).toBe(pageHref(page))
  })

  it.each(PAGES)('gives %s a heading that matches its header link', async (page) => {
    stubApi()
    window.history.replaceState(null, '', pageHref(page))
    await renderShell()

    // The label is spelled once in `PAGE_LABELS`, so the link and the page cannot disagree about what
    // the page is called.
    expect(within(mainPane()).getByRole('heading', { level: 2 })).toHaveTextContent(
      PAGE_LABELS[page],
    )
  })

  it('renders the three header links with their labels, in PAGES order', async () => {
    stubApi()
    await renderShell()

    // The shape the tab-strip test already uses: derived from the label map, so reordering `PAGES` is
    // one line here rather than three test edits.
    expect(pageLinks().map((link) => link.textContent)).toEqual(
      PAGES.map((page) => PAGE_LABELS[page]),
    )
    expect(pageLinks().map((link) => link.getAttribute('href'))).toEqual([
      '/settings',
      '/glossary',
      '/compare',
    ])
    // No page is current on a market route.
    expect(pageLinks().filter((link) => link.getAttribute('aria-current') === 'page')).toHaveLength(
      0,
    )
  })

  it('switches to a page when its header link is clicked, without a reload', async () => {
    stubApi()
    await renderShell()

    fireEvent.click(within(screen.getByRole('navigation', { name: 'Pages' })).getByRole('link', {
      name: PAGE_LABELS.glossary,
    }))

    expect(await within(mainPane()).findByText(GLOSSARY_INTRO)).toBeInTheDocument()
    expect(window.location.pathname).toBe(pageHref('glossary'))
    expect(within(mainPane()).getByRole('heading', { level: 2 })).toHaveTextContent(
      GLOSSARY_HEADING,
    )
    // And back to the market list, which is the other half of "the rail is global navigation".
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Pages' })).getByRole('link', {
      name: PAGE_LABELS.compare,
    }))
    expect(await within(mainPane()).findByText(COMPARE_INTRO)).toBeInTheDocument()
    expect(window.location.pathname).toBe(pageHref('compare'))
  })

  it('does not leave the page route current once a market is open again', async () => {
    stubApi()
    window.history.replaceState(null, '', pageHref('settings'))
    await renderShell()

    fireEvent.click(screen.getByRole('link', { name: 'Gold' }))

    expect(await within(mainPane()).findByRole('img', { name: 'Gold chart' })).toBeInTheDocument()
    expect(window.location.pathname).toBe('/markets/gold/overview')
    // The header link stops being current, and the strip comes back: the page route is finished.
    expect(pageLinks().filter((link) => link.getAttribute('aria-current') === 'page')).toHaveLength(
      0,
    )
    expect(screen.getByRole('navigation', { name: 'Market tabs' })).toBeInTheDocument()
  })
})

describe('the rail helpers', () => {
  it('groups in first-appearance order and keeps within-group order', () => {
    const groups = groupByAssetClass(ROWS)
    expect(groups.map((group) => group.assetClass)).toEqual([
      'equity',
      'bond',
      'commodity',
      'real_asset',
      'currency',
      'crypto',
      'rate',
    ])
    expect(groups.map((group) => group.markets.length)).toEqual([9, 3, 4, 1, 1, 2, 1])
    expect(groups[0].markets.map((market) => market.id).slice(0, 2)).toEqual([
      'sp500',
      'nasdaq_composite',
    ])
  })
})
