// The Statistics tab, driven: eighteen numbers in the backend's order, the four rolling returns, and
// a distribution built from the series' own values.
//
// Four claims carry the weight, and each is a way this tab could look right and be wrong:
//
//   1. **All eighteen render, in `KEYS` order, each with its label and its "?".** The order is the
//      backend's declaration order, so a table that reordered itself would make two screenshots of
//      one history disagree. Asserted as a row sequence, not as a set of labels present somewhere.
//   2. **A `null` statistic is the em-dash with the honest note, and never `0%` or `0 days`.** That
//      is the plan's whole point about "not measurable on this history", and it is asserted on both
//      the pure row builder and the DOM.
//   3. **The four rolling numbers are the fixture's own latest values**, with the caption that says
//      they are not a series — plan §2.5's one real misreading risk.
//   4. **The bars are the series' returns.** The bin counts are compared against the returns computed
//      independently in this file, so a distribution binned from the *values* instead of their
//      returns fails here rather than looking plausible.
//
// One wording note carried from `histogram.test.ts`: a return needs two adjacent measurable
// observations, so on the fixture's 24 833 unbroken values there are 24 832 returns. The assertion is
// against that count, not against the value count.
//
// `fetch` is a router stub over the committed fixtures, following `OverviewTab.test.tsx` and
// `PeaksTab.test.tsx`; the `respond` hook lets one test inject a refusal or a mutated payload while
// the routes around it keep answering.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { getInstanceByDom, type EChartsType } from 'echarts/core'

import {
  NOT_MEASURABLE,
  ROLLING_CAPTION,
  StatisticsTab,
  notMeasurableCaption,
  rollingReturns,
  statisticRows,
  windowCaption,
} from './StatisticsTab'
import { NOT_STORED, YIELD_NOT_CHARTED } from './OverviewTab'
import { explanationFor } from '../glossary/entries'
import { dailyReturns } from '../charts/histogram'
import { KEYS } from '../format/statistics'
import type { MarketRow, SeriesResponse, StatsResponse } from '../api/types'
import marketsFixture from '../api/__fixtures__/markets.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import settingsFixture from '../api/__fixtures__/settings.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow
const TNX = ROWS.find((row) => row.id === 'tnx') as MarketRow
const SERIES = seriesFixture as unknown as SeriesResponse
const STATS = statsFixture as unknown as StatsResponse
const RETURNS = dailyReturns(SERIES.values)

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
function stubApi(respond: Responder = () => null): Request[] {
  const requests: Request[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    const url = String(input)
    const split = url.indexOf('?')
    const request: Request = { url, query: split === -1 ? '' : url.slice(split + 1) }
    requests.push(request)

    const injected = respond(request)
    if (injected !== null) return Promise.resolve(injected)

    if (url === '/api/markets') return Promise.resolve(jsonResponse({ markets: ROWS }))
    if (/\/series(\?|$)/.test(url)) return Promise.resolve(jsonResponse(SERIES))
    if (/\/stats(\?|$)/.test(url)) return Promise.resolve(jsonResponse(STATS))
    if (/^\/api\/settings(\?|$)/.test(url)) return Promise.resolve(jsonResponse(settingsFixture))
    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })
  return requests
}

/** The URLs of one route, in request order. */
function urlsFor(requests: readonly Request[], route: string): string[] {
  return requests.filter((request) => request.url.includes(route)).map((request) => request.url)
}

/** Render the tab at a route, so the URL write-back has a real location to compare against. */
function renderTab(market: MarketRow = SP500, search = '') {
  window.history.replaceState(null, '', `/markets/${market.id}/statistics${search}`)
  const onGlossary = vi.fn()
  const utils = render(<StatisticsTab market={market} search={search} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

/** The eighteen-statistic table, by the caption that names it. */
function statsTable(): HTMLElement {
  return screen.getByRole('table', { name: 'The eighteen statistics' })
}

/** Wait for the table to exist and return its body rows. */
async function statsRows(): Promise<HTMLElement[]> {
  return within(await screen.findByRole('table', { name: 'The eighteen statistics' })).getAllByRole(
    'row',
  ) as HTMLElement[]
}

/** The live ECharts instance once the mount has run; fails loudly rather than returning `undefined`. */
async function histogramInstance(): Promise<EChartsType> {
  const container = await screen.findByRole('img', {
    name: `${SP500.name} daily return distribution`,
  })
  await waitFor(() => {
    expect(getInstanceByDom(container)).toBeDefined()
  })
  const instance = getInstanceByDom(container)
  if (instance === undefined) throw new Error('the histogram was not initialised')
  return instance
}

/** What the histogram was actually given, in the loose shape ECharts returns. */
interface DrawnHistogram {
  readonly xAxis: { readonly type: string; readonly data: readonly string[] }[]
  readonly series: { readonly type: string; readonly data: readonly number[] }[]
}

async function drawnHistogram(): Promise<DrawnHistogram> {
  return (await histogramInstance()).getOption() as unknown as DrawnHistogram
}

describe('the tab reads the stats and the series for the routed market', () => {
  it('asks for both routes and the crash default, and writes its own tab into the URL', async () => {
    const requests = stubApi()
    renderTab()
    await statsRows()

    expect(urlsFor(requests, '/api/markets/sp500/stats')).toEqual(['/api/markets/sp500/stats'])
    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toEqual([
        '/api/markets/sp500/series',
      ])
    })
    expect(urlsFor(requests, '/api/settings')).toEqual(['/api/settings?market=sp500'])
    // The mirror writes the tab it was given: `/statistics`, not `/overview`.
    expect(window.location.pathname).toBe('/markets/sp500/statistics')
  })

  it('seeds the view from the URL, so a deep link is the same request as a control change', async () => {
    const requests = stubApi()
    renderTab(SP500, '?basis=total_return&start=2015-01-02')
    await statsRows()

    expect(urlsFor(requests, '/api/markets/sp500/stats')).toEqual([
      '/api/markets/sp500/stats?basis=total_return&start=2015-01-02',
    ])
    expect(screen.getByLabelText('Price or total return')).toHaveValue('total_return')
    expect(screen.getByLabelText('From')).toHaveValue('2015-01-02')
  })
})

describe('all eighteen statistics render, in the backend’s own order', () => {
  it('renders one row per Key, in order, with its label and its explanation', async () => {
    stubApi()
    renderTab()
    const rows = await statsRows()

    // The header row, then eighteen.
    expect(rows).toHaveLength(KEYS.length + 1)
    const body = rows.slice(1)
    expect(body.map((row) => row.getAttribute('data-statistic'))).toEqual([...KEYS])

    // Each row's label is the one the unit table declares. `textContent` also carries the trigger's
    // glyph ("?"), so the comparison is on the prefix rather than on equality.
    const pure = statisticRows(STATS)
    const rendered = body.map((row) => row.querySelector('th')?.textContent ?? '')
    for (const [index, row] of pure.entries()) {
      expect(rendered[index]?.startsWith(row.label)).toBe(true)
    }
    expect(
      within(statsTable()).getAllByRole('button', { name: /^Explain / }),
    ).toHaveLength(KEYS.length)
  })

  it('prints a measurable value in its own unit: a percent, and a day count as days', async () => {
    stubApi()
    renderTab()
    const rows = await statsRows()

    const cellFor = (key: string): string =>
      rows.find((row) => row.getAttribute('data-statistic') === key)?.querySelector('td')
        ?.textContent ?? ''
    // The plan's own acceptance line: `percentile` reads 99.7%, `longest_underwater` a day count.
    expect(cellFor('percentile')).toBe('99.7%')
    expect(cellFor('longest_underwater')).toBe('9,137 days')
    expect(cellFor('current_drawdown')).toBe('-3.81%')
    expect(cellFor('all_time_high_age')).toBe('35 days')
  })

  it('states a null as the em-dash with the honest note, and never as a zero', async () => {
    const unmeasured: StatsResponse = {
      ...STATS,
      statistics: { ...STATS.statistics, share_underwater: null, longest_underwater: null },
    }
    stubApi((request) =>
      /\/stats(\?|$)/.test(request.url) ? jsonResponse(unmeasured) : null,
    )
    renderTab()
    const rows = await statsRows()

    const row = rows.find((candidate) => candidate.getAttribute('data-statistic') === 'share_underwater')
    const text = row?.textContent ?? ''
    expect(text).toContain('\u2014')
    expect(text).toContain(NOT_MEASURABLE)
    // The two ways a null is usually mis-rendered, both absent.
    expect(text).not.toContain('0.0%')
    expect(text).not.toContain('0 days')

    // And the summary above the table says how many could not be measured.
    expect(await screen.findByText(notMeasurableCaption(2) as string)).toBeInTheDocument()
  })

  it('says nothing about unmeasurable numbers when every one is measurable', async () => {
    stubApi()
    renderTab()
    await statsRows()

    expect(screen.queryByText(/of the 18 statistics/)).not.toBeInTheDocument()
  })
})

describe('the four rolling returns', () => {
  it('renders the fixture’s latest values and the caption that they are not a series', async () => {
    stubApi()
    renderTab()
    await statsRows()

    const block = await screen.findByLabelText('Rolling return values')
    expect(within(block).getByText('10.08%')).toBeInTheDocument()
    expect(within(block).getByText('70.34%')).toBeInTheDocument()
    expect(within(block).getByText('61.85%')).toBeInTheDocument()
    expect(within(block).getByText('246.99%')).toBeInTheDocument()
    // Every one of them is also still in the eighteen, in its place.
    expect(STATS.statistics.rolling_return_10y).toBeCloseTo(2.469896028361349, 12)
    expect(screen.getByText(ROLLING_CAPTION)).toBeInTheDocument()
    expect(ROLLING_CAPTION).toContain('not a rolling series')
  })

  it('is a pure read of the statistics record, in horizon order', () => {
    const rows = rollingReturns(STATS)
    expect(rows.map((row) => row.key)).toEqual([
      'rolling_return_1y',
      'rolling_return_3y',
      'rolling_return_5y',
      'rolling_return_10y',
    ])
    expect(rows.map((row) => row.value)).toEqual(['10.08%', '70.34%', '61.85%', '246.99%'])
    expect(rows.every((row) => row.measured)).toBe(true)
  })
})

describe('changing the window re-requests and changes the numbers', () => {
  it('asks /stats for the new start and shows the answered values', async () => {
    // A windowed payload with a different CAGR, so "the numbers changed" is observable rather than
    // inferred from the request alone. The value is deliberately unused by any other key: `cagr_10y`
    // happens to equal the full-history CAGR in this recording, so reusing it would make the
    // assertion below ambiguous rather than sharp.
    const windowed: StatsResponse = {
      ...STATS,
      statistics: { ...STATS.statistics, cagr: 0.0202123456789 },
      first_date: '2015-01-02',
    }
    // Scoped to `/stats`: a responder that matched on the query alone would answer the series slot's
    // own windowed request with a stats payload, and the two routes are what this test is about.
    const requests = stubApi((request) =>
      /\/stats(\?|$)/.test(request.url) && request.query.includes('start=2015-01-02')
        ? jsonResponse(windowed)
        : null,
    )
    renderTab()
    await statsRows()
    expect(
      within(statsTable()).getByText('6.32%'),
    ).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2015-01-02' } })

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/stats')).toContain(
        '/api/markets/sp500/stats?start=2015-01-02',
      )
    })
    await waitFor(() => {
      expect(within(statsTable()).getByText('2.02%')).toBeInTheDocument()
    })
    // The caption names the window the numbers were computed over.
    expect(screen.getByText(windowCaption(windowed))).toBeInTheDocument()
    expect(windowCaption(windowed)).toContain('2 Jan 2015')
  })
})

describe('the return distribution is the series’ own returns', () => {
  it('mounts a real bar chart whose counts are the returns, not the values', async () => {
    stubApi()
    renderTab()
    const drawn = await drawnHistogram()

    expect(drawn.xAxis[0]?.type).toBe('category')
    expect(drawn.series).toHaveLength(1)
    expect(drawn.series[0]?.type).toBe('bar')

    const counts = drawn.series[0]?.data ?? []
    expect(counts.reduce((sum, count) => sum + count, 0)).toBe(RETURNS.length)
    // The sharp one: the fixture is unbroken, so this is exactly one fewer than the value count —
    // and a distribution binned from the values would total 24 833 instead.
    expect(RETURNS.length).toBe(SERIES.values.length - 1)
    expect(counts.reduce((sum, count) => sum + count, 0)).not.toBe(SERIES.values.length)
  })

  it('reads the bar that drew it: 41 bins, one label per boundary', async () => {
    stubApi()
    renderTab()
    const drawn = await drawnHistogram()

    expect(drawn.series[0]?.data).toHaveLength(41)
    expect(drawn.xAxis[0]?.data).toHaveLength(42)
    // The caption states the binning and the arithmetic, so a reader can check it.
    expect(screen.getByText(/41 equal-width bins of simple daily returns/)).toBeInTheDocument()
    expect(screen.getByText(/24,833 observations gave 24,832 returns/)).toBeInTheDocument()
  })

  it('renders no distribution frame when the series route refuses, and keeps the numbers', async () => {
    const detail = 'sp500: the stored series has no observation inside this window.'
    stubApi((request) =>
      /\/series(\?|$)/.test(request.url) ? jsonResponse({ detail }, 409) : null,
    )
    renderTab()

    expect(await screen.findByText(detail)).toBeInTheDocument()
    // The eighteen still render: they come from their own route and one refusal does not blank them.
    const rows = await statsRows()
    expect(rows).toHaveLength(KEYS.length + 1)
    expect(
      screen.queryByRole('img', { name: `${SP500.name} daily return distribution` }),
    ).not.toBeInTheDocument()
    expect(
      screen.getByText(/There is no distribution to draw: the series route refused this window/),
    ).toBeInTheDocument()
  })

  it('says a history with no measurable return has no distribution, rather than drawing zero', async () => {
    stubApi((request) =>
      /\/series(\?|$)/.test(request.url)
        ? jsonResponse({ ...SERIES, dates: ['2020-01-01'], values: [null] })
        : null,
    )
    renderTab()
    await statsRows()

    expect(
      await screen.findByText(/no two adjacent observations in this window were both measurable/),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('img', { name: `${SP500.name} daily return distribution` }),
    ).not.toBeInTheDocument()
  })
})

describe('the glossary link the milestone 7 seam replaced', () => {
  it('hands the reported entry id back through the prop it was given', async () => {
    stubApi()
    const { onGlossary } = renderTab()
    await statsRows()

    // The tab owns no link target: `Explain` decides which id, and `Shell` navigates with it. The
    // no-op this replaced would leave `onGlossary` uncalled, which is exactly the failure this case
    // names.
    expect(onGlossary).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: `Explain ${explanationFor('stat:cagr').title}` }))
    fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledTimes(1)
    expect(onGlossary).toHaveBeenCalledWith('stat:cagr')
  })
})

describe('a market with nothing to analyse says so and asks for nothing', () => {
  it('renders the yield panel, no table and no chart, with zero requests', async () => {
    const requests = stubApi()
    renderTab(TNX)

    expect(await screen.findByText(YIELD_NOT_CHARTED)).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'The eighteen statistics' })).not.toBeInTheDocument()
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Time window' })).not.toBeInTheDocument()
    expect(urlsFor(requests, '/api/markets/tnx/')).toEqual([])
  })

  it('renders a never-ingested market as an absence, not as two refusals', async () => {
    const neverLanded: MarketRow = { ...SP500, id: 'fresh', name: 'Fresh Market', health: null }
    const requests = stubApi()
    renderTab(neverLanded)

    expect(await screen.findByText(NOT_STORED)).toBeInTheDocument()
    expect(urlsFor(requests, '/api/markets/fresh/')).toEqual([])
  })
})

describe('the pure row builders', () => {
  it('maps every Key through the unit table, in the backend’s order', () => {
    const rows = statisticRows(STATS)
    expect(rows.map((row) => row.key)).toEqual([...KEYS])
    expect(rows.every((row) => row.measured)).toBe(true)
    expect(rows.every((row) => row.note === null)).toBe(true)
    expect(rows.map((row) => row.value)[KEYS.indexOf('percentile')]).toBe('99.7%')
    // No payload is no rows, so a pending tab renders nothing rather than eighteen em-dashes.
    expect(statisticRows(null)).toEqual([])
  })

  it('marks a null as unmeasured with the note, and never formats it as a number', () => {
    const unmeasured: StatsResponse = {
      ...STATS,
      statistics: { ...STATS.statistics, cagr: null },
    }
    const row = statisticRows(unmeasured).find((candidate) => candidate.key === 'cagr')
    expect(row?.measured).toBe(false)
    expect(row?.value).toBe('\u2014')
    expect(row?.note).toBe(NOT_MEASURABLE)
    expect(rollingReturns(null)).toEqual([])
  })

  it('spells the summary line, its singular, and its silence at zero', () => {
    expect(notMeasurableCaption(0)).toBeNull()
    expect(notMeasurableCaption(1)).toContain('1 of the 18 statistics is')
    expect(notMeasurableCaption(3)).toContain('3 of the 18 statistics are')
    expect(notMeasurableCaption(1)).toContain('not zero')
  })
})
