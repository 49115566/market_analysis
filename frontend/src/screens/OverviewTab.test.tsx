// The Overview tab, driven: one `ViewState`, eleven controls, a real chart and a readout.
//
// This file is the assertion the milestone exists for, and it is written against the whole tab —
// not the bar in isolation — because "every control changes the drawn series and the readout" is a
// claim about the page. Three things make that checkable:
//
//   1. **`fetch` is a router stub over the committed fixtures.** Every request is recorded, so a
//      control's effect is asserted as a URL (`/stats?basis=total_return`) as well as on screen.
//      Nothing reaches the network.
//   2. **`getInstanceByDom(container).getOption()` reads what ECharts was actually given.** The
//      drawn option is the component's output, not the builder's — a broken mount or a missing
//      `setOption` would leave the option stale here while `option.test.ts` stayed green.
//   3. **The readout is compared as text.** The sharpest claim of the plan (§6.2) is that the
//      display-only axis changes no number, and the way to prove it is to read the same `<dl>`
//      twice and find it byte-identical.
//
// The slowest part is honest: the `sp500` fixture is 24 833 points and each control change redraws
// them. That is exactly what the phase acceptance run does by hand, so the cost is the point.
//
// **So every case here that mounts the chart carries an explicit budget of 20 000 ms** (a case with
// no third argument runs at vitest's 5 s default). Alone the heaviest case measures ~1.3 s; on a
// 20-CPU box carrying 20 busy loops this file was measured with cases past 5 s and timing out. The
// budget is a deadline, not an assertion — no `expect` below changed — and it is the same 20_000
// `ComparePage.test.tsx` and `PeaksTab.test.tsx` already use for chart-mounting cases. A file of
// 24 833-point redraws is not a file whose timing a busy machine decides.
//
// Two behaviours pinned here that the plan's prose names but a casual reading might miss: a `tnx`
// route requests **nothing at all** (a yield is refused by every analysis route, R5, so asking would
// manufacture three 409s), and the 409 for an inverted window renders beside the pickers with the bar
// still usable (R6) rather than as a "broken series" panel.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { getInstanceByDom, type EChartsType } from 'echarts/core'

import { NOT_STORED, OverviewTab, YIELD_NOT_CHARTED, headlineStats, readoutLines } from './OverviewTab'
import { episodesFor, episodesQueryView } from './episodeSelection'
import type {
  EpisodesResponse,
  MarketRow,
  PaceResponse,
  SeriesResponse,
  StatsResponse,
  ViewState,
} from '../api/types'
import { DEFAULT_VIEW } from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import paceFixture from '../api/__fixtures__/pace_sp500.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import settingsFixture from '../api/__fixtures__/settings.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'
import { explanationFor } from '../glossary/entries'
import { FRAMING } from '../glossary/model'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow
const TNX = ROWS.find((row) => row.id === 'tnx') as MarketRow
const SERIES = seriesFixture as unknown as SeriesResponse
const EPISODES = episodesFixture as unknown as EpisodesResponse
const PACE = paceFixture as unknown as PaceResponse

interface Request {
  readonly url: string
  readonly query: string
}

/**
 * What the stub answers for one URL.
 *
 * `respond` is consulted first, so a test can inject one refusal without losing the working routes
 * around it; everything else is served from the committed fixtures.
 */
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
    const request: Request = {
      url,
      query: split === -1 ? '' : url.slice(split + 1),
    }
    requests.push(request)

    const injected = respond(request)
    if (injected !== null) return Promise.resolve(injected)

    if (url === '/api/markets') return Promise.resolve(jsonResponse({ markets: ROWS }))
    if (/\/series(\?|$)/.test(url)) return Promise.resolve(jsonResponse(SERIES))
    if (/\/stats(\?|$)/.test(url)) return Promise.resolve(jsonResponse(statsFixture))
    if (/\/episodes(\?|$)/.test(url)) return Promise.resolve(jsonResponse(EPISODES))
    if (/\/pace(\?|$)/.test(url)) return Promise.resolve(jsonResponse(PACE))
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
  window.history.replaceState(null, '', `/markets/${market.id}/overview${search}`)
  const onGlossary = vi.fn()
  const utils = render(<OverviewTab market={market} search={search} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

/**
 * The live chart, once it has mounted.
 *
 * `findByRole` alone is not enough: the container is in the DOM on the first render, while the
 * instance is created in `MarketChart`'s mount effect. Waiting for the instance rather than for the
 * element is what makes the helper describe "the chart is drawing" instead of "a div exists".
 */
async function chart(): Promise<EChartsType> {
  const container = await screen.findByRole('img', { name: `${SP500.name} chart` })
  await waitFor(() => {
    expect(getInstanceByDom(container)).toBeDefined()
  })
  const instance = getInstanceByDom(container)
  if (instance === undefined) throw new Error('the chart was not initialised')
  return instance
}

/** What the chart was actually given, in the loose shape ECharts returns. */
interface DrawnOption {
  readonly xAxis: { readonly type: string }[]
  readonly yAxis: { readonly type: string }[]
  readonly series: {
    readonly name: string
    readonly markArea?: { readonly data: readonly unknown[] }
  }[]
  readonly dataZoom: { readonly startValue?: number; readonly endValue?: number }[]
}

async function drawn(): Promise<DrawnOption> {
  return (await chart()).getOption() as unknown as DrawnOption
}

/** The readout's rendered text, one line per pair, for the axis-invariance assertion. */
function readoutText(): string {
  const list = screen.getByLabelText('What is drawn')
  return [...list.querySelectorAll('div')]
    .map((row) => `${row.querySelector('dt')?.textContent ?? ''}: ${row.querySelector('dd')?.textContent ?? ''}`)
    .join('\n')
}

/** Wait until the last drawn series count is `count`. */
async function expectSeriesCount(count: number): Promise<void> {
  await waitFor(async () => {
    expect((await drawn()).series).toHaveLength(count)
  })
}

describe('the tab reads the three analysis routes for the routed market', () => {
  it('asks for the series, the stats, the episodes under both definitions, the pace read and the crash default', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toEqual([
        '/api/markets/sp500/series',
      ])
    })
    expect(urlsFor(requests, '/api/markets/sp500/stats')).toEqual(['/api/markets/sp500/stats'])
    // D5: both definitions in one response is what makes the crash switch instant.
    expect(urlsFor(requests, '/api/markets/sp500/episodes')).toEqual([
      '/api/markets/sp500/episodes?both=true',
    ])
    // The milestone that gives `pace()` its first caller: once, under the view's own query.
    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/pace')).toEqual([
        '/api/markets/sp500/pace',
      ])
    })
    expect(urlsFor(requests, '/api/settings')).toEqual(['/api/settings?market=sp500'])
  }, 20_000)

  it('seeds the view from the URL, so a deep link is the same request as a control change', async () => {
    const requests = stubApi()
    renderTab(SP500, '?basis=total_return&moving_average=200&axis=log')
    await chart()

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toEqual([
        '/api/markets/sp500/series?basis=total_return&moving_average=200&axis=log',
      ])
    })
    expect(screen.getByLabelText('Price or total return')).toHaveValue('total_return')
    expect(screen.getByLabelText('Y axis')).toHaveValue('log')
    expect(screen.getByLabelText('Moving average window')).toHaveValue(200)
    // Two lines: the curve and the overlay the view asked for.
    await expectSeriesCount(2)
  }, 20_000)

  it('writes the view into the URL with replace, so a control change is not a history entry', async () => {
    stubApi()
    renderTab()
    await chart()
    const entries = window.history.length

    fireEvent.change(screen.getByLabelText('Price or total return'), {
      target: { value: 'total_return' },
    })

    await waitFor(() => {
      expect(window.location.search).toBe('?basis=total_return')
    })
    expect(window.location.pathname).toBe('/markets/sp500/overview')
    expect(window.history.length).toBe(entries)
  }, 20_000)
})

describe('the pace read sits beside the chart with its why', () => {
  it('re-requests when a control changes, because the read is a function of the view', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    fireEvent.change(screen.getByLabelText('Price or total return'), {
      target: { value: 'total_return' },
    })

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/pace')).toContain(
        '/api/markets/sp500/pace?basis=total_return',
      )
    })
  }, 20_000)

  it('renders both bands and every input row while the chart is live', async () => {
    stubApi()
    renderTab()
    await chart()

    const paceRegion = await screen.findByRole('region', { name: 'Buy pace' })
    const urgencyRegion = screen.getByRole('region', { name: 'Sell urgency' })
    // Both bands, from the recording: the bottom buy band and the third urgency band.
    expect(paceRegion).toHaveTextContent('very slow')
    expect(urgencyRegion).toHaveTextContent('trim faster')
    // One row per `RuleInputOut` in the payload, plus the header row — and the chart is still drawn,
    // which is what "beside" means here.
    expect(within(paceRegion).getAllByRole('row')).toHaveLength(PACE.pace.inputs.length + 1)
    expect(within(urgencyRegion).getAllByRole('row')).toHaveLength(
      PACE.urgency.inputs.length + 1,
    )
    expect(screen.getByRole('img', { name: `${SP500.name} chart` })).toBeInTheDocument()
  }, 20_000)

  it('carries the two framing sentences, so the read is never advice', async () => {
    stubApi()
    renderTab()
    await chart()

    expect(await screen.findByText(FRAMING.NOT_ADVICE)).toBeInTheDocument()
    expect(screen.getByText(FRAMING.IN_SAMPLE)).toBeInTheDocument()
  }, 20_000)

  it('renders a pace-only refusal as the server sentence and leaves the page intact', async () => {
    const detail = 'sp500: no rule thresholds are available for this view.'
    stubApi((request) => (/\/pace(\?|$)/.test(request.url) ? jsonResponse({ detail }, 409) : null))
    renderTab()
    await chart()

    expect(await screen.findByText(detail)).toBeInTheDocument()
    // The other slots answered, so the chart, the bar and the readout are all still there: one
    // refused route does not blank a screen (`useView`'s decision 4, per slot).
    expect(screen.getByRole('img', { name: `${SP500.name} chart` })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Time window' })).toBeInTheDocument()
    expect(within(screen.getByLabelText('What is drawn')).getByText('Points drawn'))
      .toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Buy pace' })).not.toBeInTheDocument()
  }, 20_000)
})

describe('the headline statistics', () => {
  it('prints the three from /stats, each with the entry that explains it', async () => {
    stubApi()
    renderTab()
    await chart()

    const headlines = await screen.findByLabelText('Headline statistics')
    // Through `formatStatistic`: the signed drawdown, the full-history CAGR, and the rank of the
    // current level at the plan's pinned 1dp.
    expect(within(headlines).getByText('-3.81%')).toBeInTheDocument()
    expect(within(headlines).getByText('6.32%')).toBeInTheDocument()
    expect(within(headlines).getByText('99.7%')).toBeInTheDocument()
    for (const key of ['current_drawdown', 'cagr', 'percentile'] as const) {
      expect(
        within(headlines).getByRole('button', {
          name: `Explain ${explanationFor(`stat:${key}`).title}`,
        }),
      ).toBeInTheDocument()
    }
  }, 20_000)

  it('names the three questions rather than the statistics', () => {
    // Pure, so the "these three, in this unit" claim is asserted on the function and not on a DOM.
    const stats = statsFixture as unknown as StatsResponse
    const headlines = headlineStats(stats)

    expect(headlines.map((stat) => stat.key)).toEqual(['current_drawdown', 'cagr', 'percentile'])
    expect(headlines.map((stat) => stat.label)).toEqual([
      'How far below its peak',
      'How fast it has grown',
      'Where this level ranks in its own history',
    ])
    expect(headlines.map((stat) => stat.value)).toEqual(['-3.81%', '6.32%', '99.7%'])
  })

  it('says nothing rather than zero when a statistic is not measurable', () => {
    const stats = statsFixture as unknown as StatsResponse
    const unmeasured = {
      ...stats,
      statistics: { ...stats.statistics, percentile: null },
    }
    expect(headlineStats(unmeasured)[2]?.value).toBe('\u2014')
    // And no stats payload is no headline block at all, rather than three em-dashes.
    expect(headlineStats(null)).toEqual([])
  })
})

describe('every control changes what is asked for, drawn or read out', () => {
  it('hands the glossary id back through the prop it was given', async () => {
    stubApi()
    const { onGlossary } = renderTab()
    await chart()

    // The link has no target of the tab's own: `Explain` decides, and `Shell` navigates. This is the
    // seam milestone 7 replaced the no-op with, asserted at the call site that owns the prop.
    expect(onGlossary).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: `Explain ${explanationFor('stat:cagr').title}` }))
    fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledTimes(1)
    expect(onGlossary).toHaveBeenCalledWith('stat:cagr')
  }, 20_000)

  it('moves the window when a date picker does', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2015-01-02' } })

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/stats')).toContain(
        '/api/markets/sp500/stats?start=2015-01-02',
      )
    })
  }, 20_000)

  it('draws a log axis on the same numbers when the axis changes', async () => {
    const requests = stubApi()
    renderTab()
    await chart()
    const before = readoutText()

    fireEvent.change(screen.getByLabelText('Y axis'), { target: { value: 'log' } })

    await waitFor(async () => {
      expect((await drawn()).yAxis[0]?.type).toBe('log')
    })
    // §4.2: `axis` is display-only, so the readout is byte-identical under both settings. This is
    // the sharpest claim the plan makes about the control bar, made checkable.
    expect(readoutText()).toBe(before)
    // The request goes out with the setting, because the URL is the view's storage.
    expect(urlsFor(requests, '/api/markets/sp500/stats')).toContain(
      '/api/markets/sp500/stats?axis=log',
    )
  }, 20_000)

  it('switches the crash definition and the shading without a second episodes request', async () => {
    const requests = stubApi()
    renderTab()
    await chart()
    const before = await drawn()
    const episodesRequestsBefore = urlsFor(requests, '/episodes').length

    fireEvent.change(screen.getByLabelText('Crash definition'), {
      target: { value: 'volatility' },
    })

    // The 12 percentage episodes become the 15 the alternate table holds, from the payload already
    // in hand — which is what `both=true` bought (D5).
    await waitFor(async () => {
      const after = await drawn()
      expect(after.series[0]?.markArea?.data).toHaveLength(
        EPISODES.alternate?.episodes.length ?? 0,
      )
    })
    expect(before.series[0]?.markArea?.data).toHaveLength(EPISODES.episodes.length)
    expect(EPISODES.alternate?.episodes.length).not.toBe(EPISODES.episodes.length)
    expect(urlsFor(requests, '/episodes')).toHaveLength(episodesRequestsBefore)
    // And the K input is the parameter now on screen.
    expect(screen.getByLabelText('Volatility multiple (K)')).toBeInTheDocument()
  }, 20_000)

  it('re-requests when the threshold moves', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    fireEvent.change(screen.getByLabelText('Crash threshold'), { target: { value: '27' } })

    await waitFor(() => {
      // `toQuery` walks `VIEW_FIELDS`' order and `both` is appended last, so the string is spelled
      // by the client rather than by this test.
      expect(urlsFor(requests, '/api/markets/sp500/episodes')).toContain(
        '/api/markets/sp500/episodes?crash_threshold=0.27&both=true',
      )
    })
  }, 20_000)

  it('re-requests when K moves, under the volatility definition', async () => {
    const requests = stubApi()
    renderTab(SP500, '?crash=volatility')
    await chart()

    fireEvent.change(screen.getByLabelText('Volatility multiple (K)'), {
      target: { value: '2.5' },
    })

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/stats')).toContain(
        '/api/markets/sp500/stats?crash=volatility&volatility_k=2.5',
      )
    })
  }, 20_000)

  it('adds the overlay line when a moving average is set, and removes it when cleared', async () => {
    const requests = stubApi()
    renderTab()
    await chart()
    await expectSeriesCount(1)

    fireEvent.change(screen.getByLabelText('Moving average window'), {
      target: { value: '200' },
    })

    await expectSeriesCount(2)
    expect(urlsFor(requests, '/api/markets/sp500/series')).toContain(
      '/api/markets/sp500/series?moving_average=200',
    )

    fireEvent.change(screen.getByLabelText('Moving average window'), { target: { value: '' } })

    // The absence is the assertion that `notMerge` exists: a merge would leave the line drawn.
    await expectSeriesCount(1)
  }, 20_000)

  it('relabels the curve when it is rebased, and asks for the anchor', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    fireEvent.click(screen.getByLabelText('Rebase to 100'))

    await waitFor(async () => {
      expect((await drawn()).series[0]?.name).toContain('rebased to')
    })
    expect(urlsFor(requests, '/api/markets/sp500/stats').some((url) => url.includes('rebase_at=')))
      .toBe(true)
  }, 20_000)

  it('asks for real values, total return and dollars', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    fireEvent.change(screen.getByLabelText('Nominal or real'), { target: { value: 'real' } })
    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toContain(
        '/api/markets/sp500/series?deflation=real',
      )
    })

    fireEvent.change(screen.getByLabelText('Price or total return'), {
      target: { value: 'total_return' },
    })
    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toContain(
        '/api/markets/sp500/series?basis=total_return&deflation=real',
      )
    })

    fireEvent.change(screen.getByLabelText('Currency'), { target: { value: 'usd' } })
    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toContain(
        '/api/markets/sp500/series?basis=total_return&deflation=real&currency=usd',
      )
    })
  }, 20_000)
})

describe('drag-to-zoom writes the picked window back into the pickers', () => {
  it('moves the two date inputs to the dragged dates', async () => {
    const requests = stubApi()
    renderTab()
    const instance = await chart()

    instance.dispatchAction({
      type: 'dataZoom',
      startValue: Date.parse('1990-01-01T00:00:00Z'),
      endValue: Date.parse('1999-12-31T00:00:00Z'),
    })

    // The bar debounces a drag (R4), so the write-back lands a beat later.
    await waitFor(() => {
      expect(screen.getByLabelText('From')).toHaveValue('1990-01-01')
    })
    expect(screen.getByLabelText('To')).toHaveValue('1999-12-31')
    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/stats')).toContain(
        '/api/markets/sp500/stats?start=1990-01-01&end=1999-12-31',
      )
    })
    // The URL is the shared state: the pickers and the address bar now describe the same window.
    expect(window.location.search).toBe('?start=1990-01-01&end=1999-12-31')
  }, 20_000)
})

describe('refusals are rendered where they belong', () => {
  it('shows the server sentence beside the pickers for an inverted window, with the bar intact', async () => {
    const detail =
      'sp500: 0 point(s) inside the comparison window; at least 2 are needed to compute anything.'
    stubApi((request) =>
      request.query.includes('start=2020-01-01') ? jsonResponse({ detail }, 409) : null,
    )
    renderTab(SP500, '?start=2020-01-01&end=2019-01-01')

    expect(await screen.findByText(detail)).toBeInTheDocument()
    // R6 in one line: an inverted range is an ordinary user action, not a broken series.
    expect(screen.getByRole('group', { name: 'Time window' })).toBeInTheDocument()
    expect(screen.getByLabelText('From')).toHaveValue('2020-01-01')
    expect(screen.queryByRole('img', { name: `${SP500.name} chart` })).not.toBeInTheDocument()
  })

  it('marks the control a 422 names, so the refusal points at the picker', async () => {
    stubApi((request) =>
      request.query.includes('basis=total_return')
        ? jsonResponse(
            {
              detail: [
                {
                  type: 'literal_error',
                  loc: ['query', 'basis'],
                  msg: 'Input should be price or total_return',
                },
              ],
            },
            422,
          )
        : null,
    )
    renderTab(SP500, '?basis=total_return')

    await waitFor(() => {
      expect(screen.getByLabelText('Price or total return')).toHaveAttribute('aria-invalid', 'true')
    })
    // Two places say it: the page-level sentence beside the pickers, and the field's own message
    // tied to the select by `aria-describedby`. Both are the server's text, neither is invented.
    expect(screen.getAllByText(/Input should be price or total_return/).length).toBeGreaterThan(0)
    // The other controls are not accused of anything.
    expect(screen.getByLabelText('Currency')).not.toHaveAttribute('aria-invalid')
  })

  it('drops a curve the server refused, and keeps the bar usable', async () => {
    // A refused series is the one case where the previous curve is *not* kept: a curve drawn for a
    // window the server would not answer would be a lie beside the refusal.
    stubApi((request) =>
      request.url.includes('/series') && request.query.includes('start=')
        ? jsonResponse({ detail: 'the request could not be answered' }, 500)
        : null,
    )
    renderTab()
    await chart()

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2015-01-02' } })

    await waitFor(() => {
      expect(screen.getByText('the request could not be answered')).toBeInTheDocument()
    })
    expect(screen.queryByRole('img', { name: `${SP500.name} chart` })).not.toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Time window' })).toBeInTheDocument()
    expect(screen.getByLabelText('From')).toHaveValue('2015-01-02')
  }, 20_000)
})

describe('a market with nothing to analyse says so and asks for nothing', () => {
  it('renders the yield panel, no chart and no request at all', async () => {
    const requests = stubApi()
    renderTab(TNX)

    expect(await screen.findByText(YIELD_NOT_CHARTED)).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: `${TNX.name} chart` })).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Time window' })).not.toBeInTheDocument()
    // R5: every analysis route answers 409 for a yield, so asking would manufacture three refusals.
    expect(urlsFor(requests, '/api/markets/tnx/')).toEqual([])
    // The registry's own facts are still stated, and exactly one note is on the page.
    expect(screen.getByRole('note')).toHaveTextContent('This is a yield, not a price')
  })

  it('renders a never-ingested market as an absence, not as three refusals', async () => {
    const neverLanded: MarketRow = { ...SP500, id: 'fresh', name: 'Fresh Market', health: null }
    const requests = stubApi()
    renderTab(neverLanded)

    expect(await screen.findByText(NOT_STORED)).toBeInTheDocument()
    expect(urlsFor(requests, '/api/markets/fresh/')).toEqual([])
  })
})

describe('the readout reads payloads, never the view', () => {
  it('prints the published moving average under its own label', () => {
    const lines = readoutLines(
      { dates: ['1927-12-30', '2026-11-10'], warnings: ['stored flag: long_gap'] },
      statsFixture as unknown as Parameters<typeof readoutLines>[1],
      { episodes: EPISODES.episodes, threshold: EPISODES.threshold, volatilityK: null },
    )
    const byLabel = new Map(lines.map((line) => [line.label, line.value]))

    expect(byLabel.get('Points drawn')).toBe('2')
    // The number is `/stats`'s own, and the label says which payload it came from — because the
    // drawn overlay over a *windowed* series is a different average (the gap `option.ts` records).
    expect(byLabel.get('Moving average, as reported by /stats')).toContain('7,331.1')
    expect(byLabel.get('Crash definition')).toBe('percentage fall of 20%')
    // The warnings are the union of what `/series` and `/stats` reported, deduplicated: both
    // payloads carry the stored flags, and printing them twice would read as two problems.
    expect(byLabel.get('Warnings')).toBe('stored flag: long_gap; stored flag: price_only')
    // Nothing about the axis is in here, which is what makes the axis invariance structural.
    expect(lines.map((line) => line.label)).not.toContain('Y axis')
  })

  it('changes with the payload and the selection, and takes no view at all', () => {
    // The axis-invariance claim is structural: `readoutLines` has no `ViewState` parameter, so the
    // only way it could print an axis-dependent number is by reading one off a payload — and no
    // payload carries the view's `axis` into a level. What this test can show is the other half:
    // the readout is not simply ignoring its arguments.
    const stats = statsFixture as unknown as Parameters<typeof readoutLines>[1]
    const seriesLike = { dates: ['1927-12-30', '2026-11-10'], warnings: [] as string[] }
    const percentage = { episodes: EPISODES.episodes, threshold: 0.2, volatilityK: null }
    const volatility = {
      episodes: EPISODES.episodes,
      threshold: null,
      volatilityK: 1.5,
    }

    const asPercentage = readoutLines(seriesLike, stats, percentage)
    const asVolatility = readoutLines(seriesLike, stats, volatility)

    expect(asPercentage).not.toEqual(asVolatility)
    expect(asPercentage.find((line) => line.label === 'Crash definition')?.value).toBe(
      'percentage fall of 20%',
    )
    expect(asVolatility.find((line) => line.label === 'Crash definition')?.value).toBe(
      '1.5 times rolling volatility',
    )
  })
})

describe('episodesFor picks the definition the view names', () => {
  it('reads the primary table when the payload was built for the same kind', () => {
    const same: ViewState = { ...DEFAULT_VIEW, crash: 'percentage' }
    expect(episodesFor(EPISODES, same).episodes).toHaveLength(EPISODES.episodes.length)
  })

  it('reads the alternate table when the switch has moved, with its own threshold and K', () => {
    const flipped: ViewState = { ...DEFAULT_VIEW, crash: 'volatility' }
    const selection = episodesFor(EPISODES, flipped)

    expect(selection.episodes).toEqual(EPISODES.alternate?.episodes)
    expect(selection.threshold).toBe(EPISODES.alternate?.threshold)
    expect(selection.volatilityK).toBe(EPISODES.alternate?.volatility_k)
    // The two tables really do differ, so the assertion above is not vacuous.
    expect(selection.episodes).not.toEqual(EPISODES.episodes)
  })

  it('answers nothing rather than borrowing a table it does not have', () => {
    const withoutAlternate: EpisodesResponse = { ...EPISODES, alternate: null }
    const flipped: ViewState = { ...DEFAULT_VIEW, crash: 'volatility' }

    expect(episodesFor(withoutAlternate, flipped)).toEqual({
      episodes: [],
      threshold: null,
      volatilityK: null,
    })
    expect(episodesFor(null, flipped).episodes).toEqual([])
  })

  it('pins only the crash kind in the request, so a window still re-requests', () => {
    const view: ViewState = { ...DEFAULT_VIEW, crash: 'volatility', start: '2015-01-02' }
    expect(episodesQueryView(view)).toEqual({ ...view, crash: 'percentage' })
    expect(episodesQueryView({ ...DEFAULT_VIEW, crash: 'percentage' })).toEqual(DEFAULT_VIEW)
  })
})

describe('the page keeps one note and no phase-7 furniture', () => {
  it('keeps the pace breakdown as the only table, with no statistic block and no episode list', async () => {
    stubApi()
    renderTab()
    await chart()

    // The pace breakdown is legitimately a table now — six columns of "why" are what a table is
    // for. What must still be absent are the other tabs' furniture: the 18-statistic block and the
    // episode table. Exactly two tables exist, one per rule read, and neither holds an episode.
    const tables = screen.getAllByRole('table')
    expect(tables).toHaveLength(2)
    const text = tables.map((table) => table.textContent ?? '').join('\n')
    expect(text).not.toMatch(/Longest stretch under water/)
    expect(text).not.toMatch(/Peak to trough/)
    // `sp500` is neither a context series nor a yield, so its panel carries no note at all — and
    // the tab never adds a second one, which is what keeps `Shell.test.tsx`'s single-note
    // assertion for `tnx` meaningful.
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  }, 20_000)

  it('names the tabs the other numbers live on, rather than faking them', async () => {
    stubApi()
    renderTab()
    await chart()

    expect(screen.getByText(/is on Statistics/)).toBeInTheDocument()
    expect(screen.getByText(/episode table on Peaks & crashes/)).toBeInTheDocument()
    expect(screen.getByText(/backtest on Backtest/)).toBeInTheDocument()
    expect(within(screen.getByLabelText('What is drawn')).getByText('Points drawn')).toBeInTheDocument()
  }, 20_000)
})
