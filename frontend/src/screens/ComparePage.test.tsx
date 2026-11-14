// The compare page, driven: the picker, the overlay and its key, the correlation table and the crash
// timeline.
//
// The chain the plan names is URL → the page's own view → `client.compare` → `buildCompareOption` →
// `MarketChart`, and the assertions are made at the **far end** of it — on what ECharts was actually
// given and on the text a reader actually sees — because a test that only checked the URL would pass
// with the chart disconnected, and one that only checked a click would pass with the URL never
// written.
//
// Five supporting claims are pinned here too, each one a way this page could look right and be wrong:
//
//   1. **One market is not a comparison.** A single pick issues *no* `/api/compare` request — the
//      backend's floor is two (`MIN_COMPARE_MARKETS`) — which is also what keeps `Shell.test.tsx`'s
//      `/compare` case free of a compare stub.
//   2. **The selection order is the payload order is the matrix index order.** A third pick appends
//      and a deselection removes, so the `markets=` list reads in the order the boxes were ticked.
//   3. **An unmeasurable pair is the em-dash, never `0.00`.** Without the injected-null case the
//      table would pass while printing a confident zero for a pair the history could not measure —
//      the plan's named gate-integrity check (§4.3).
//   4. **The overlap and span warnings are on screen, verbatim.** They are the honesty numbers: the
//      matrix inner-joins and the timeline deliberately does not, so a table read without them would
//      claim to have seen every bar.
//   5. **A yield in a hand-edited URL renders the server's own 409 sentence.** The picker excludes it
//      (plan D7), so hand-editing is the only way to reach that refusal — and the refusal, not a
//      paraphrase, is what a reader has to see.
//
// `fetch` is a router stub over the committed fixtures, so nothing reaches the network, and the
// `respond` hook lets one test inject a refusal or a mutated payload without losing the working routes
// around it.
//
// The recorded compare fixture is ~1.2 MB with 3 × 24 833 points, so every stub answers with a
// **trimmed overlay** (`trimmed()` below) while keeping the recorded matrix and timeline: the chart
// cases stay fast, and the table and timeline assertions still read the numbers the backend actually
// produced. The chart-mounting cases carry an explicit timeout for the same reason `PeaksTab.test.tsx`
// does.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { getInstanceByDom, type EChartsType } from 'echarts/core'

import { explanationFor } from '../glossary/entries'
import { EM_DASH, humanDate } from '../format/numbers'
import { seriesColors } from '../styles/tokens'
import {
  COMPARE_HEADING,
  ComparePage,
  MAX_COMPARE_MARKETS,
  MOVING_AVERAGE_INERT,
  ONE_MORE_PROMPT,
  PICK_PROMPT,
  comparableRows,
  compareHref,
  excludedSentence,
  exclusionReason,
  parseSelection,
  sharedCrashDefault,
} from './ComparePage'
import { LEVELS_CAVEAT, correlationText, correlationWindowPhrase } from './CorrelationTable'
import { TIMELINE_EMPTY, timelineCrashPhrase, timelineRows } from './CrashTimeline'
import { DEFAULT_VIEW, type CompareResponse, type MarketRow } from '../api/types'
import compareFixture from '../api/__fixtures__/compare_sp500_gold_dax.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import settingsFixture from '../api/__fixtures__/settings.json'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

/** The 21 recorded rows, in registry order, and the 20 the picker may offer. */
const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const COMPARE = compareFixture as unknown as CompareResponse

/** The recorded payload, with the overlay cut down so mounting it is cheap. */
function trimmed(payload: CompareResponse = COMPARE): CompareResponse {
  return {
    ...payload,
    overlay: payload.overlay.map((curve) => ({
      series_id: curve.series_id,
      dates: curve.dates.slice(0, 5),
      values: curve.values.slice(0, 5),
    })),
  }
}

/**
 * A payload whose (0,1) and (1,0) cells are unmeasurable.
 *
 * The one injected payload the plan calls its "gate-integrity case": a `null` cell rendered as `0.00`
 * would say "uncorrelated", which is a different and confident claim from "this pair could not be
 * measured".
 */
const NULL_CELL_PAYLOAD: CompareResponse = {
  ...trimmed(),
  correlation: {
    ...COMPARE.correlation,
    cells: [
      [1, null, COMPARE.correlation.cells[0]?.[2] ?? null],
      [null, 1, COMPARE.correlation.cells[1]?.[2] ?? null],
      [
        COMPARE.correlation.cells[2]?.[0] ?? null,
        COMPARE.correlation.cells[2]?.[1] ?? null,
        1,
      ],
    ],
  },
}

/** A hand-built episode, for the volatility payload the crash switch is asserted against. */
function episodeOf(peak: string, recovery: string | null, depth: number) {
  return {
    peak_date: peak,
    trough_date: peak,
    recovery_date: recovery,
    depth,
    peak_to_trough_days: 10,
    trough_to_recovery_days: recovery === null ? null : 20,
    underwater_days: 30,
    recovered: recovery !== null,
  }
}

/** What `/compare` answers once the crash definition is volatility: one episode, so the rows change. */
const VOLATILITY_PAYLOAD: CompareResponse = {
  ...trimmed(),
  view: { ...COMPARE.view, crash: 'volatility' },
  timeline: {
    start: '1927-12-30',
    end: '2026-11-11',
    entries: [
      { series_id: 'sp500', episode: episodeOf('2020-02-19', '2020-12-28', -0.3379) },
    ],
    warnings: [],
  },
}

/** The 409 a hand-edited `markets=tnx` earns, in the server's own words. */
const YIELD_REFUSAL =
  'the series tnx is a yield, not a price, so it cannot be analysed as one'

interface Request {
  readonly url: string
  readonly query: string
}

/** What the stub answers for one URL; consulted first, so one test can inject one answer. */
type Responder = (request: Request) => Response | null

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** Replace `fetch` with the fixture router, returning every URL it was asked for. */
function stubApi(respond: Responder = () => null, rows: readonly MarketRow[] = ROWS): Request[] {
  const requests: Request[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    const url = String(input)
    const split = url.indexOf('?')
    const request: Request = { url, query: split === -1 ? '' : url.slice(split + 1) }
    requests.push(request)

    const injected = respond(request)
    if (injected !== null) return Promise.resolve(injected)

    if (url === '/api/markets') return Promise.resolve(jsonResponse({ markets: rows }))
    if (/^\/api\/compare(\?|$)/.test(url)) return Promise.resolve(jsonResponse(trimmed()))
    if (url.startsWith('/api/settings')) return Promise.resolve(jsonResponse(settingsFixture))
    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })
  return requests
}

/** The `/api/compare` URLs, in request order. */
function compareRequests(requests: readonly Request[]): string[] {
  return requests.filter((request) => request.url.includes('/api/compare')).map((r) => r.url)
}

/** Render the page at a route, so the URL mirror has a real location to compare against. */
function renderPage(search = '') {
  window.history.replaceState(null, '', `/compare${search}`)
  const onGlossary = vi.fn()
  const utils = render(<ComparePage search={search} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

/** Wait for the picker, which exists only once `/api/markets` has landed. */
async function picker(): Promise<HTMLElement> {
  return screen.findByRole('region', { name: 'Markets' })
}

/** One market's checkbox, by its accessible name (the market's display name). */
async function checkbox(name: string): Promise<HTMLElement> {
  const region = await picker()
  return within(region).getByRole('checkbox', { name })
}

/** The live chart, once it has mounted. */
async function chart(): Promise<EChartsType> {
  const container = await screen.findByRole('img', { name: 'Selected markets chart' })
  await waitFor(() => {
    expect(getInstanceByDom(container)).toBeDefined()
  })
  const instance = getInstanceByDom(container)
  if (instance === undefined) throw new Error('the chart was not initialised')
  return instance
}

/** The correlation table, by the heading that names it. */
function correlationTable(): HTMLElement {
  return screen.getByRole('table', { name: 'Correlation' })
}

/** One table's body rows as cell texts, in render order. */
function bodyRows(table: HTMLElement): string[][] {
  return within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell').map((cell) => cell.textContent ?? ''))
}

/** A timeline market's own section, by its `h4`. */
function timelineRow(name: string): HTMLElement {
  return screen.getByRole('region', { name })
}

/** Tick three markets and wait for the payload, the helper every overlay case starts from. */
async function pickThree(): Promise<Request[]> {
  const requests = stubApi()
  renderPage()
  fireEvent.click(await checkbox('S&P 500'))
  fireEvent.click(await checkbox('Gold'))
  fireEvent.click(await checkbox('DAX'))
  await chart()
  return requests
}

describe('the picker', () => {
  it('offers every analysable market and no yield', async () => {
    stubApi()
    renderPage()
    const region = await picker()

    // 21 recorded rows, one of which is the `tnx` yield, so 20 boxes.
    const boxes = within(region).getAllByRole('checkbox')
    expect(boxes).toHaveLength(20)
    expect(
      within(region).queryByRole('checkbox', { name: '10-Year Treasury Yield (context)' }),
    ).not.toBeInTheDocument()
    // The exclusion is named rather than silent: a picker that lost a row without a word reads as a
    // bug in the market list.
    expect(within(region).getByText(/Not offered for comparison/)).toHaveTextContent(
      '10-Year Treasury Yield (context)',
    )
    expect(within(region).getByText(/a yield, not a price/)).toBeInTheDocument()
  })

  it('excludes a market that has never landed, too', async () => {
    // The recorded 21 rows hold no never-landed market, so the state is constructed — exactly as
    // `Shell.test.tsx` constructs its `probe` row for the same reason.
    const withProbe = [
      ...ROWS,
      { ...(ROWS[0] as MarketRow), id: 'probe', name: 'Probe', health: null },
    ]
    stubApi(() => null, withProbe)
    renderPage()

    const region = await picker()
    expect(within(region).getAllByRole('checkbox')).toHaveLength(20)
    expect(within(region).queryByRole('checkbox', { name: 'Probe' })).not.toBeInTheDocument()
    expect(within(region).getByText(/Probe \(no data has landed/)).toBeInTheDocument()
  })

  it('asks for nothing until a second market is picked', async () => {
    const requests = stubApi()
    renderPage()
    await picker()
    expect(screen.getByText(PICK_PROMPT)).toBeInTheDocument()
    expect(compareRequests(requests)).toEqual([])

    fireEvent.click(await checkbox('S&P 500'))
    await waitFor(() => {
      expect(screen.getByText(ONE_MORE_PROMPT)).toBeInTheDocument()
    })
    // The backend refuses one market with a 422 (`MIN_COMPARE_MARKETS = 2`), so no request is sent.
    expect(compareRequests(requests)).toEqual([])
    expect(screen.queryByRole('img', { name: 'Selected markets chart' })).not.toBeInTheDocument()
  })

  it(
    'requests once at two markets, appends the third, and removes on a deselection',
    async () => {
      const requests = stubApi()
      renderPage()

      fireEvent.click(await checkbox('S&P 500'))
      fireEvent.click(await checkbox('Gold'))
      await waitFor(() => {
        expect(compareRequests(requests)).toEqual([
          '/api/compare?markets=sp500,gold',
        ])
      })

      fireEvent.click(await checkbox('DAX'))
      await waitFor(() => {
        expect(compareRequests(requests).at(-1)).toBe('/api/compare?markets=sp500,gold,dax')
      })

      fireEvent.click(await checkbox('Gold'))
      await waitFor(() => {
        expect(compareRequests(requests).at(-1)).toBe('/api/compare?markets=sp500,dax')
      })
      // The order is the pick order at every step: sp500 first, dax second.
      expect(compareRequests(requests).at(-1)).not.toContain('dax,sp500')
    },
    20_000,
  )

  it('mirrors the selection into the URL, view fields first and markets last', async () => {
    stubApi()
    renderPage()
    fireEvent.click(await checkbox('S&P 500'))
    fireEvent.click(await checkbox('Gold'))

    await waitFor(() => {
      expect(window.location.pathname).toBe('/compare')
      expect(window.location.search).toBe('?markets=sp500,gold')
    })
  })

  it('refuses the ninth pick rather than sending a request the server would reject', async () => {
    // The cap is a server resource guarantee (`MAX_COMPARE_MARKETS`); the picker disables the rest so
    // a person cannot build a request that can only answer 422.
    const requests = stubApi()
    renderPage()
    const region = await picker()

    const boxes = within(region).getAllByRole('checkbox')
    for (const box of boxes.slice(0, MAX_COMPARE_MARKETS)) fireEvent.click(box)

    await waitFor(() => {
      expect(compareRequests(requests).at(-1)?.split('markets=')[1]?.split(',')).toHaveLength(
        MAX_COMPARE_MARKETS,
      )
    })
    // One request per pick from two markets up to the cap, and never a request naming more than it.
    expect(compareRequests(requests)).toHaveLength(MAX_COMPARE_MARKETS - 1)
    for (const url of compareRequests(requests)) {
      const ids = url.split('markets=')[1]?.split(',') ?? []
      expect(ids.length).toBeLessThanOrEqual(MAX_COMPARE_MARKETS)
    }
    expect(within(region).getByText(new RegExp(`^${MAX_COMPARE_MARKETS} of`))).toBeInTheDocument()
    const unchecked = within(region)
      .getAllByRole('checkbox')
      .filter((box) => !(box as HTMLInputElement).checked)
    expect(unchecked.length).toBe(20 - MAX_COMPARE_MARKETS)
    for (const box of unchecked) expect(box).toBeDisabled()
  }, 30_000)

  it('clears the selection, which is also the escape hatch for a slug the picker cannot untick', async () => {
    stubApi()
    renderPage()
    fireEvent.click(await checkbox('S&P 500'))
    fireEvent.click(await checkbox('Gold'))
    await waitFor(() => {
      expect(screen.getByText('2 of 8 selected.', { exact: false })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Clear selection' }))
    await waitFor(() => {
      expect(screen.getByText(PICK_PROMPT)).toBeInTheDocument()
    })
    expect(window.location.search).toBe('')
  })
})

describe('the overlay', () => {
  it(
    'draws one series per selected market, named for its market',
    async () => {
      await pickThree()
      const option = (await chart()).getOption() as unknown as {
        series: { name: string }[]
      }
      expect(option.series.map((series) => series.name)).toEqual(['S&P 500', 'Gold', 'DAX'])
    },
    20_000,
  )

  it(
    'keys the chart from the same colour rule the series carry, because the option has no legend',
    async () => {
      await pickThree()
      const key = screen.getByRole('list', { name: 'Markets on the chart' })
      const items = within(key).getAllByRole('listitem')
      // The names, in payload order, so a reader can match a line's colour to a market.
      expect(items.map((item) => item.textContent)).toEqual(['S&P 500', 'Gold', 'DAX'])
      // The swatch's colour is `seriesColour(index)` — the one rule the option itself uses, which
      // `compareOption.test.ts` pins from the other side. The swatch is `aria-hidden`, so its colour
      // is decorative and the name beside it is the fact.
      const swatches = key.querySelectorAll('span[data-colour]')
      expect([...swatches].map((swatch) => swatch.getAttribute('data-colour'))).toEqual(
        seriesColors.slice(0, 3),
      )
    },
    20_000,
  )

  it(
    'says that the moving-average window is inert here rather than silently ignoring it',
    async () => {
      stubApi()
      renderPage()
      fireEvent.click(await checkbox('S&P 500'))
      fireEvent.click(await checkbox('Gold'))
      expect(screen.queryByText(MOVING_AVERAGE_INERT)).not.toBeInTheDocument()

      fireEvent.change(screen.getByLabelText('Moving average window'), { target: { value: '200' } })
      await waitFor(() => {
        expect(screen.getByText(MOVING_AVERAGE_INERT)).toBeInTheDocument()
      })
    },
    20_000,
  )

  it(
    're-requests when the window moves, and the zoom follows the view',
    async () => {
      const requests = await pickThree()
      await waitFor(() => {
        expect(compareRequests(requests).at(-1)).toBe('/api/compare?markets=sp500,gold,dax')
      })

      fireEvent.change(screen.getByLabelText('From'), { target: { value: '2001-01-02' } })
      await waitFor(() => {
        expect(compareRequests(requests).at(-1)).toBe(
          '/api/compare?start=2001-01-02&markets=sp500,gold,dax',
        )
      })
      expect(window.location.search).toBe('?start=2001-01-02&markets=sp500,gold,dax')
    },
    20_000,
  )
})

describe('the correlation table', () => {
  it(
    'shows the whole square: the diagonal is 1.00 and the off-diagonal cells read twice',
    async () => {
      await pickThree()
      await waitFor(() => {
        expect(bodyRows(correlationTable())).toHaveLength(3)
      })
      const rows = bodyRows(correlationTable())
      expect(rows[0]?.[0]).toBe('+1.00')
      expect(rows[1]?.[1]).toBe('+1.00')
      expect(rows[2]?.[2]).toBe('+1.00')
      // "The same numbers read twice" — the plan's own acceptance sentence, asserted as identity.
      expect(rows[0]?.[1]).toBe(rows[1]?.[0])
      expect(rows[0]?.[2]).toBe(rows[2]?.[0])
      expect(rows[1]?.[2]).toBe(rows[2]?.[1])
      // And the recorded coefficient, signed.
      expect(rows[0]?.[1]).toBe('+0.89')
    },
    20_000,
  )

  it(
    'renders an unmeasurable pair as the em-dash and never as 0.00',
    async () => {
      // The plan's §4.3 gate-integrity case: without this injection the table would pass while
      // printing a confident zero for a pair the shared history could not measure.
      stubApi((request) =>
        request.url.startsWith('/api/compare') ? jsonResponse(NULL_CELL_PAYLOAD) : null,
      )
      renderPage()
      fireEvent.click(await checkbox('S&P 500'))
      fireEvent.click(await checkbox('Gold'))
      fireEvent.click(await checkbox('DAX'))

      await waitFor(() => {
        expect(bodyRows(correlationTable())).toHaveLength(3)
      })
      const rows = bodyRows(correlationTable())
      expect(rows[0]?.[1]).toBe(EM_DASH)
      expect(rows[1]?.[0]).toBe(EM_DASH)
      expect(correlationTable().textContent).not.toContain('0.00')
      // The caveat the backend's docstring and plan R6 require the screen to repeat.
      expect(screen.getByText(LEVELS_CAVEAT)).toBeInTheDocument()
    },
    20_000,
  )

  it(
    'prints the paired count and every overlap warning verbatim beside the table',
    async () => {
      await pickThree()
      await waitFor(() => {
        expect(screen.getByText('5,593')).toBeInTheDocument()
      })
      for (const warning of COMPARE.correlation.overlap_warnings) {
        expect(screen.getByText(warning)).toBeInTheDocument()
      }
      // The count is the inner join, so it is smaller than every line on the overlay — the sentence
      // that stops the table being read as if it saw every bar.
      expect(COMPARE.correlation.paired_count).toBeLessThan(
        Math.min(...COMPARE.overlay.map((curve) => curve.dates.length)),
      )
    },
    20_000,
  )
})

describe('the crash timeline', () => {
  it(
    'places every market’s episodes on the shared axis, with the timeline’s own span warnings',
    async () => {
      await pickThree()
      await waitFor(() => {
        expect(screen.getByRole('region', { name: 'S&P 500' })).toBeInTheDocument()
      })

      // One row per selected market, whether or not it has an episode (all three do here).
      expect(within(timelineRow('S&P 500')).getAllByRole('listitem')).toHaveLength(12)
      expect(within(timelineRow('Gold')).getAllByRole('listitem')).toHaveLength(5)
      expect(within(timelineRow('DAX')).getAllByRole('listitem')).toHaveLength(8)

      // The 1929 episode under the S&P, which is the plan's acceptance walk's own example.
      const greatCrash = within(timelineRow('S&P 500')).getByText(
        new RegExp(`^${humanDate('1929-09-16')}`),
      )
      expect(greatCrash).toHaveTextContent(humanDate('1954-09-22'))

      // The timeline's own warnings, verbatim — a different list from the matrix's, because the
      // timeline deliberately does not inner-join (plan D6).
      const warnings = screen.getByRole('list', { name: 'Timeline warnings' })
      expect(within(warnings).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
        ...COMPARE.timeline.warnings,
      ])
    },
    20_000,
  )

  it(
    'positions a bar inside the axis rather than off it',
    async () => {
      await pickThree()
      await waitFor(() => {
        expect(screen.getByRole('region', { name: 'S&P 500' })).toBeInTheDocument()
      })

      // The pure geometry, which is what jsdom can honestly check: percentages of the shared axis.
      const rows = timelineRows(COMPARE.timeline, COMPARE.markets)
      const sp500 = rows.find((row) => row.seriesId === 'sp500')
      expect(sp500?.bars).toHaveLength(12)
      for (const bar of sp500?.bars ?? []) {
        expect(bar.left).toBeGreaterThanOrEqual(0)
        expect(bar.left).toBeLessThanOrEqual(100)
        expect(bar.width).toBeGreaterThanOrEqual(0)
        expect(bar.left + bar.width).toBeLessThanOrEqual(100)
      }
      // The stage is wider than 1929–34, so the S&P's first episode starts just inside the left edge
      // rather than at it — the axis begins at the series' first observation (1927-12-30).
      const first = sp500?.bars[0]
      expect(first?.left).toBeGreaterThan(0)
      expect(first?.left).toBeLessThan(5)
      expect(COMPARE.timeline.start).toBe('1927-12-30')

      // And the drawn bar carries that percentage, so the geometry is what the DOM shows. The value
      // is compared numerically rather than as a string: jsdom (like a browser) keeps the style text
      // it was given, and an inline percentage is not a place to assert six decimal places.
      const drawn = timelineRow('S&P 500').querySelectorAll('span[style]')
      expect(drawn).toHaveLength(12)
      const firstDrawn = drawn[0] as HTMLElement
      expect(Number.parseFloat(firstDrawn.style.left)).toBeCloseTo(first?.left ?? 0, 3)
      expect(Number.parseFloat(firstDrawn.style.width)).toBeCloseTo(first?.width ?? 0, 3)
    },
    20_000,
  )

  it(
    'changes the rows when the crash definition changes',
    async () => {
      const requests = stubApi((request) =>
        request.query.includes('crash=volatility') ? jsonResponse(VOLATILITY_PAYLOAD) : null,
      )
      renderPage()
      fireEvent.click(await checkbox('S&P 500'))
      fireEvent.click(await checkbox('Gold'))
      await waitFor(() => {
        expect(within(timelineRow('S&P 500')).getAllByRole('listitem')).toHaveLength(12)
      })

      fireEvent.change(screen.getByLabelText('Crash definition'), {
        target: { value: 'volatility' },
      })

      await waitFor(() => {
        expect(compareRequests(requests).at(-1)).toContain('crash=volatility')
      })
      await waitFor(() => {
        expect(within(timelineRow('S&P 500')).getAllByRole('listitem')).toHaveLength(1)
      })
      // Gold has no episode under the injected definition, and the page says so rather than leaving a
      // bare heading.
      expect(
        within(timelineRow('Gold')).getByText(/No episode of this market meets that definition/),
      ).toBeInTheDocument()
      // The caption names the definition that produced the rows on screen.
      expect(screen.getByText(/1.5 times each market’s own rolling volatility/)).toBeInTheDocument()
    },
    20_000,
  )
})

describe('refusals are the server’s own sentence', () => {
  it('renders the 409 a hand-edited `markets=tnx` earns, verbatim', async () => {
    const requests = stubApi((request) =>
      request.url.startsWith('/api/compare')
        ? jsonResponse({ detail: YIELD_REFUSAL }, 409)
        : null,
    )
    renderPage('?markets=tnx,gold')

    await waitFor(() => {
      expect(screen.getByText(YIELD_REFUSAL)).toBeInTheDocument()
    })
    // The request did go out — this is a refusal, not a client-side veto — and no chart, table or
    // timeline was invented to fill the gap.
    expect(compareRequests(requests)).toEqual(['/api/compare?markets=tnx,gold'])
    expect(screen.queryByRole('img', { name: 'Selected markets chart' })).not.toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Correlation' })).not.toBeInTheDocument()
  })

  it('renders the markets read’s failure rather than an empty picker', async () => {
    stubApi(() => null, [])
    vi.stubGlobal('fetch', () =>
      Promise.resolve(jsonResponse({ detail: 'the database is not available' }, 409)),
    )
    renderPage()

    expect(await screen.findByText('the database is not available')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Markets' })).not.toBeInTheDocument()
  })
})

describe('the page’s own furniture', () => {
  it('keeps one h2 and the intro paragraph, so the shell’s singular query still holds', async () => {
    stubApi()
    renderPage()
    await picker()
    const headings = screen.getAllByRole('heading', { level: 2 })
    expect(headings).toHaveLength(1)
    expect(headings[0]).toHaveTextContent(COMPARE_HEADING)
    expect(screen.getByText(/^Two or more markets on one chart/)).toBeInTheDocument()
  })

  it(
    'hands the glossary id back through the prop it was given',
    async () => {
      stubApi()
      const { onGlossary } = renderPage()
      await picker()

      expect(onGlossary).not.toHaveBeenCalled()
      fireEvent.click(
        screen.getByRole('button', { name: `Explain ${explanationFor('control:axis').title}` }),
      )
      fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
      expect(onGlossary).toHaveBeenCalledTimes(1)
      expect(onGlossary).toHaveBeenCalledWith('control:axis')
    },
    20_000,
  )

  it(
    'enables the threshold slider only when the selection shares one asset class',
    async () => {
      stubApi()
      renderPage()
      // Three equity indices share the equity class, so its resolved default applies.
      fireEvent.click(await checkbox('S&P 500'))
      fireEvent.click(await checkbox('DAX'))
      fireEvent.click(await checkbox('Nikkei 225'))
      await waitFor(() => {
        expect(screen.getByLabelText('Crash threshold')).toBeEnabled()
      })
      // The value is the equity class' own default (0.2 in the recorded settings), via one read.
      expect(screen.getByLabelText('Crash threshold')).toHaveValue('20')

      // Adding a commodity makes the selection span two classes. Equity and commodity both resolve
      // 0.2, so this case is the *rule* rather than the value: a shared number from two classes is
      // not a shared default, and a disabled slider is honest where an inherited 20 % would be a
      // guess about gold.
      fireEvent.click(await checkbox('Gold'))
      await waitFor(() => {
        expect(screen.getByLabelText('Crash threshold')).toBeDisabled()
      })
    },
    20_000,
  )

  it('says so in words when no observation falls inside the window', async () => {
    stubApi((request) =>
      request.url.startsWith('/api/compare')
        ? jsonResponse({
            ...trimmed(),
            timeline: { start: null, end: null, entries: [], warnings: [] },
          })
        : null,
    )
    renderPage()
    fireEvent.click(await checkbox('S&P 500'))
    fireEvent.click(await checkbox('Gold'))

    await waitFor(() => {
      expect(screen.getByText(TIMELINE_EMPTY)).toBeInTheDocument()
    })
  })
})

describe('the pure helpers', () => {
  it('parses the selection the way the backend does, de-duplicating in first-occurrence order', () => {
    expect(parseSelection('')).toEqual([])
    expect(parseSelection('?markets=sp500,gold')).toEqual(['sp500', 'gold'])
    // Both spellings of the list are one request (plan D5), and a repeated slug is one market.
    expect(parseSelection('?markets=sp500&markets=gold,sp500')).toEqual(['sp500', 'gold'])
    // A trailing comma is a client artefact, not a market named ''.
    expect(parseSelection('?markets=sp500,')).toEqual(['sp500'])
    expect(parseSelection('?markets=%20gold%20')).toEqual(['gold'])
  })

  it('spells a page URL with the view first and the markets last, as the client composes it', () => {
    expect(compareHref('', [])).toBe('/compare')
    expect(compareHref('axis=log', [])).toBe('/compare?axis=log')
    expect(compareHref('', ['sp500', 'gold'])).toBe('/compare?markets=sp500,gold')
    expect(compareHref('axis=log', ['sp500'])).toBe('/compare?axis=log&markets=sp500')
    // A slug with a slash survives, and the separator stays a literal comma.
    expect(compareHref('', ['a/b', 'c'])).toBe('/compare?markets=a%2Fb,c')
  })

  it('splits the payload into what the picker offers and what it explains', () => {
    const { selectable, excluded } = comparableRows(ROWS)
    expect(selectable).toHaveLength(20)
    expect(excluded.map((row) => row.id)).toEqual(['tnx'])
    expect(exclusionReason(excluded[0] as MarketRow)).toMatch(/a yield, not a price/)
    expect(exclusionReason(ROWS[0] as MarketRow)).toBeNull()
    expect(excludedSentence([])).toBeNull()
    expect(excludedSentence(excluded)).toContain('10-Year Treasury Yield (context)')
  })

  it('yields a crash default only when the whole selection shares one asset class', () => {
    const thresholds = { equity: 0.2, commodity: 0.2, crypto: 0.3 }
    const sp500 = ROWS.find((row) => row.id === 'sp500') as MarketRow
    const dax = ROWS.find((row) => row.id === 'dax') as MarketRow
    const gold = ROWS.find((row) => row.id === 'gold') as MarketRow
    const bitcoin = ROWS.find((row) => row.id === 'bitcoin') as MarketRow

    expect(sharedCrashDefault(thresholds, [])).toBeNull()
    expect(sharedCrashDefault(thresholds, [sp500, dax])).toBe(0.2)
    // Two classes that happen to resolve the same number are still two classes: the *rule* is one
    // asset class, and a disabled slider is honest where an inherited 20 % would be a guess.
    expect(sharedCrashDefault(thresholds, [sp500, gold])).toBeNull()
    expect(sharedCrashDefault(thresholds, [bitcoin])).toBe(0.3)
    expect(sharedCrashDefault({}, [sp500])).toBeNull()
  })

  it('formats a coefficient with its sign, and an unmeasurable one as the em-dash', () => {
    expect(correlationText(1)).toBe('+1.00')
    expect(correlationText(0.8923012045793368)).toBe('+0.89')
    expect(correlationText(-0.12)).toBe('-0.12')
    // A genuine zero has no sign at all, and is not the em-dash.
    expect(correlationText(0)).toBe('0.00')
    expect(correlationText(null)).toBe(EM_DASH)
  })

  it('states the matrix’s window and the timeline’s crash definition in its own words', () => {
    expect(correlationWindowPhrase(null, null)).toBe('the whole aligned history')
    expect(correlationWindowPhrase('2001-01-02', '2003-04-04')).toBe(
      `${humanDate('2001-01-02')} to ${humanDate('2003-04-04')}`,
    )
    expect(correlationWindowPhrase('2001-01-02', null)).toMatch(/to the last shared observation$/)

    // `crash_threshold: null` means *each market's own asset-class default* here, not "unreported":
    // borrowing `crashDefinitionPhrase(null, null)` would have said the definition was unknown.
    expect(timelineCrashPhrase({ ...DEFAULT_VIEW })).toBe(
      'each market’s own asset-class default percentage fall',
    )
    expect(timelineCrashPhrase({ ...DEFAULT_VIEW, crash_threshold: 0.27 })).toBe(
      'a percentage fall of 27%',
    )
    expect(timelineCrashPhrase({ ...DEFAULT_VIEW, crash: 'volatility', volatility_k: 2 })).toBe(
      '2.0 times each market’s own rolling volatility',
    )
  })

  it('keeps a row for every requested market, and an empty one when nothing is on the axis', () => {
    const empty = { start: null, end: null, entries: [], warnings: [] }
    expect(timelineRows(empty, ['sp500', 'gold'])).toEqual([
      { seriesId: 'sp500', bars: [] },
      { seriesId: 'gold', bars: [] },
    ])
    // A degenerate one-day axis is the whole width rather than a division by zero.
    const oneDay = {
      start: '2020-02-19',
      end: '2020-02-19',
      entries: VOLATILITY_PAYLOAD.timeline.entries,
      warnings: [],
    }
    const [row] = timelineRows(oneDay, ['sp500'])
    expect(row?.bars[0]?.left).toBe(0)
    expect(row?.bars[0]?.width).toBe(100)
  })
})
