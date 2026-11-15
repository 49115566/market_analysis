// The Peaks & crashes tab, driven: the episode table, the peak list, and the rows that zoom.
//
// This file is the phase's exit condition made checkable. The chain the plan names is
// URL → `useView` → `buildOption` → `dataZoom`, and the assertion is made at the **far end** of it —
// on what ECharts was actually given — because a test that only checked the URL would pass with the
// chart disconnected, and a test that only checked the click would pass with the URL never written.
//
// Three supporting claims are pinned here too, each one a way this tab could look right and be wrong:
//
//   1. **The crash switch is served from `alternate`.** Flipping the definition changes the table
//      (12 rows → 15) while the `/episodes` request count does not move, which is what `both=true`
//      bought (D5); a changed threshold *does* re-request, because a threshold changes which
//      episodes exist.
//   2. **Sorting is a view over rows in hand.** Clicking a header reorders the rows and issues no
//      request — it is not a filter and must never cost a round trip.
//   3. **A market with nothing to analyse asks for nothing.** `tnx` and a never-ingested row issue
//      **zero** `fetch` calls and say why, reusing Overview's own two sentences (D12/R6).
//
// `fetch` is a router stub over the committed fixtures — `peaks_sp500.json` and
// `episodes_sp500.json` were recorded for this tab in milestone 2 — so nothing reaches the network,
// and the `respond` hook lets one test inject a refusal or a mutated payload without losing the
// working routes around it.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { getInstanceByDom, type EChartsType } from 'echarts/core'

import { EpisodeTable, EPISODE_SORT_DEFAULTS, crashDefinitionPhrase, sortEpisodes } from './EpisodeTable'
import { explanationFor } from '../glossary/entries'
import { humanDate } from '../format/numbers'
import { NOT_STORED, YIELD_NOT_CHARTED } from './OverviewTab'
import { PeaksTab } from './PeaksTab'
import { PEAK_SORT_DEFAULTS, sortPeakRows, windowWidthPhrase } from './PeakTable'
import type {
  EpisodeOut,
  EpisodesResponse,
  MarketRow,
  PeakTroughRowOut,
  PeaksResponse,
  SeriesResponse,
} from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import peaksFixture from '../api/__fixtures__/peaks_sp500.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import settingsFixture from '../api/__fixtures__/settings.json'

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
const EPISODES = episodesFixture as unknown as EpisodesResponse
const PEAKS = peaksFixture as unknown as PeaksResponse
const LAST_DATE = SERIES.dates.at(-1) as string

/** The 1929–1954 episode, which is the one the phase acceptance walk clicks by hand. */
const GREAT_CRASH = EPISODES.episodes[0] as EpisodeOut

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
    if (/\/episodes(\?|$)/.test(url)) return Promise.resolve(jsonResponse(EPISODES))
    // There is deliberately no `/stats` route here: this tab never asks for it, and a stub that
    // answered it would hide the one line that distinguishes this tab from Overview.
    if (/\/peaks(\?|$)/.test(url)) return Promise.resolve(jsonResponse(PEAKS))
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
  window.history.replaceState(null, '', `/markets/${market.id}/peaks${search}`)
  const onGlossary = vi.fn()
  const utils = render(<PeaksTab market={market} search={search} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

/**
 * The live chart, once it has mounted.
 *
 * Waiting for the *instance* rather than for the element is what makes the helper describe "the
 * chart is drawing" instead of "a div exists" — the same reason `OverviewTab.test.tsx` does it.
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
  readonly dataZoom: { readonly startValue?: number; readonly endValue?: number }[]
  readonly series: { readonly markArea?: { readonly data: readonly unknown[] } }[]
}

async function drawn(): Promise<DrawnOption> {
  return (await chart()).getOption() as unknown as DrawnOption
}

/** The episodes table, by the heading that names it. */
function episodeTable(): HTMLElement {
  return screen.getByRole('table', { name: 'Crash episodes' })
}

/** One table's body rows, as cell texts, in render order. */
function bodyRows(table: HTMLElement): string[][] {
  return within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell').map((cell) => cell.textContent ?? ''))
}

/** The peak/trough table, by its own accessible name (which names the payload's window width). */
function peakTable(): HTMLElement {
  return screen.getByRole('table', { name: /Peak and trough per/ })
}

/**
 * A hand-built episode, for the sorter tests.
 *
 * Module scope rather than inside the `describe`: `unicorn/consistent-function-scoping` refuses a
 * helper that captures nothing from its parent, and rightly here — this one is a constructor, not a
 * closure over test state.
 */
function asEpisode(peak: string, depth: number | null, recovery: string | null): EpisodeOut {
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

describe('the tab reads its three routes for the routed market', () => {
  // **Every case in this file that mounts a chart carries its own budget**, and this is the first of
  // them. The whole tab mounts — four route stubs and an ECharts instance over a 24 833-date
  // fixture — before the control bar's "?" exists. Alone, the heaviest case here measures ~1.2 s,
  // a quarter of vitest's 5 s default; on a 20-CPU box carrying 20 busy loops (load average ~20–30)
  // the same case has been measured at 6–7 s, past that default, where it reads as a broken callback
  // rather than as a starved machine.
  //
  // 20_000 is the house number for exactly this — thirteen cases in `ComparePage.test.tsx` already
  // carry it — and it is ~3× the worst starved measurement, not a round number. It is a
  // **deadline, not an assertion**: every `expect` below is untouched, so a genuine hang still
  // fails, and a real regression cannot be turned green by a longer budget.
  it(
    'hands the glossary id back through the prop it was given',
    async () => {
      stubApi()
      const { onGlossary } = renderTab()

      // The control bar's own "?" is enough here, and waiting for the chart as well would make this a
      // case about the chart's mount rather than about the callback. The link lands in `Shell`, which
      // navigates to `/glossary#<id>`; the tab contributes only the id `Explain` emits.
      expect(onGlossary).not.toHaveBeenCalled()
      const trigger = await screen.findByRole('button', {
        name: `Explain ${explanationFor('control:axis').title}`,
      })
      fireEvent.click(trigger)
      fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
      expect(onGlossary).toHaveBeenCalledTimes(1)
      expect(onGlossary).toHaveBeenCalledWith('control:axis')
    },
    20_000,
  )

  it('asks for the series, the episodes under both definitions, the peaks and the crash default', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/series')).toEqual([
        '/api/markets/sp500/series',
      ])
    })
    expect(urlsFor(requests, '/api/markets/sp500/peaks')).toEqual(['/api/markets/sp500/peaks'])
    // D5: both definitions in one response is what makes the crash switch instant.
    expect(urlsFor(requests, '/api/markets/sp500/episodes')).toEqual([
      '/api/markets/sp500/episodes?both=true',
    ])
    expect(urlsFor(requests, '/api/settings')).toEqual(['/api/settings?market=sp500'])
    // The sharp one-line difference from Overview: this tab has no statistics slot.
    expect(urlsFor(requests, '/stats')).toEqual([])
  }, 20_000)

  it('seeds the view from the URL, so a deep link is the same request as a control change', async () => {
    const requests = stubApi()
    renderTab(SP500, '?basis=total_return&crash=volatility&crash_threshold=0.27')
    await chart()

    await waitFor(() => {
      expect(urlsFor(requests, '/api/markets/sp500/peaks')).toEqual([
        '/api/markets/sp500/peaks?basis=total_return&crash=volatility&crash_threshold=0.27',
      ])
    })
    // The episodes request pins the crash *kind* to the default and keeps everything else, so the
    // threshold travels but the switch does not (D5, `episodesQueryView`).
    expect(urlsFor(requests, '/api/markets/sp500/episodes')).toEqual([
      '/api/markets/sp500/episodes?basis=total_return&crash_threshold=0.27&both=true',
    ])
    // The pickers agree with the URL they were seeded from.
    expect(screen.getByLabelText('Crash definition')).toHaveValue('volatility')
    expect(screen.getByLabelText('Volatility multiple (K)')).toBeInTheDocument()
    expect(screen.getByLabelText('Price or total return')).toHaveValue('total_return')
    // And the table is the alternate definition's, because the request was made under percentage.
    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.alternate?.episodes.length ?? 0)
    })
  }, 20_000)
})

describe('the episode table', () => {
  it('renders one row per episode with both dates, the depth and all three durations', async () => {
    stubApi()
    renderTab()
    await chart()

    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.episodes.length)
    })
    // The 1929–1954 episode, exactly as the plan's acceptance walk reads it. Dates go through
    // `humanDate`, the same formatter the cell uses: the house locale abbreviates September as
    // "Sept" (ICU's en-GB), and pinning that string here would be testing ICU rather than the cell.
    expect(bodyRows(episodeTable())[0]).toEqual([
      humanDate('1929-09-16'),
      humanDate('1932-06-01'),
      humanDate('1954-09-22'),
      '-86.19%',
      '989 days',
      '8,148 days',
      '9,137 days',
    ])
    expect(GREAT_CRASH.peak_date).toBe('1929-09-16')
  }, 20_000)

  it('says who produced the rows, from the payload rather than a borrowed label', async () => {
    stubApi()
    renderTab()
    await chart()

    await waitFor(() => {
      expect(screen.getByText(/Episodes found under a percentage fall of 20%/)).toBeInTheDocument()
    })
    expect(screen.getByText(/One row per episode under a percentage fall of 20%/)).toBeInTheDocument()
  }, 20_000)

  it('switches the crash definition from the alternate table without a second request', async () => {
    const requests = stubApi()
    renderTab()
    await chart()
    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.episodes.length)
    })
    const before = urlsFor(requests, '/episodes').length

    fireEvent.change(screen.getByLabelText('Crash definition'), {
      target: { value: 'volatility' },
    })

    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.alternate?.episodes.length ?? 0)
    })
    expect(EPISODES.alternate?.episodes.length).not.toBe(EPISODES.episodes.length)
    expect(urlsFor(requests, '/episodes')).toHaveLength(before)
    // The caption names the definition that produced the rows now on screen.
    expect(screen.getByText(/Episodes found under 1.5 times rolling volatility/)).toBeInTheDocument()
  }, 20_000)

  it('re-requests when the threshold moves', async () => {
    const requests = stubApi()
    renderTab()
    await chart()

    fireEvent.change(screen.getByLabelText('Crash threshold'), { target: { value: '27' } })

    await waitFor(() => {
      // `toQuery` walks `VIEW_FIELDS`' order and `both` is appended last, so the client spells it.
      expect(urlsFor(requests, '/api/markets/sp500/episodes')).toContain(
        '/api/markets/sp500/episodes?crash_threshold=0.27&both=true',
      )
    })
  }, 20_000)

  it('says "not yet recovered" for an open episode and zooms it to the last observation', async () => {
    // An injected payload rather than the recording: the committed fixture has no open episode, and
    // the words matter more than the rest of the rows here.
    const open: EpisodeOut = {
      peak_date: '2021-01-04',
      trough_date: '2022-06-16',
      recovery_date: null,
      depth: -0.25,
      peak_to_trough_days: 528,
      trough_to_recovery_days: null,
      underwater_days: 1400,
      recovered: false,
    }
    stubApi((request) =>
      request.url.includes('/episodes')
        ? jsonResponse({
            ...EPISODES,
            episodes: [open],
            alternate: { episodes: [open], threshold: null, volatility_k: 1.5 },
          })
        : null,
    )
    renderTab()
    await chart()
    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(1)
    })

    const cells = bodyRows(episodeTable())[0] ?? []
    expect(cells[2]).toBe('not yet recovered')
    // The duration genuinely is unknown, so it is the em-dash and not a zero or a date.
    expect(cells[5]).toBe('\u2014')

    fireEvent.click(within(episodeTable()).getAllByRole('cell')[2] as HTMLElement)
    await waitFor(() => {
      expect(window.location.search).toBe(`?start=2021-01-04&end=${LAST_DATE}`)
    })
  }, 20_000)

  it('reorders on a header click without re-fetching', async () => {
    const requests = stubApi()
    renderTab()
    await chart()
    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.episodes.length)
    })
    const before = requests.length

    const sortButton = screen.getByRole('button', { name: 'Sort by Peak' })
    const header = sortButton.closest('th')
    expect(header).not.toBeNull()
    fireEvent.click(sortButton)

    await waitFor(() => {
      expect(header).toHaveAttribute('aria-sort', 'descending')
    })
    const rows = bodyRows(episodeTable())
    expect(rows[0]?.[0]).toBe(humanDate('2022-01-03'))
    expect(rows.at(-1)?.[0]).toBe(humanDate('1929-09-16'))
    // Sorting is a view over rows already in hand: it must never cost a round trip.
    expect(requests).toHaveLength(before)
  }, 20_000)
})

describe('rows that zoom the chart', () => {
  it('writes the episode’s own dates into the URL and the drawn dataZoom follows', async () => {
    stubApi()
    renderTab()
    await chart()
    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.episodes.length)
    })
    const replace = vi.spyOn(window.history, 'replaceState')

    // The trough cell, so this is the row's own handler rather than the keyboard button.
    const firstRow = within(episodeTable()).getAllByRole('row')[1] as HTMLElement
    fireEvent.click(within(firstRow).getAllByRole('cell')[1] as HTMLElement)

    await waitFor(() => {
      expect(window.location.search).toBe('?start=1929-09-16&end=1954-09-22')
    })
    // Exactly one write: the row and its button must not both fire.
    expect(replace).toHaveBeenCalledTimes(1)

    // The far end of the chain: what ECharts was given, not just what the URL says.
    await waitFor(async () => {
      const zoom = (await drawn()).dataZoom[0]
      expect(zoom?.startValue).toBe(Date.parse('1929-09-16T00:00:00Z'))
      expect(zoom?.endValue).toBe(Date.parse('1954-09-22T00:00:00Z'))
    })
  }, 20_000)

  it('writes once from the keyboard button, so one gesture is one window', async () => {
    stubApi()
    renderTab()
    await chart()
    await waitFor(() => {
      expect(bodyRows(episodeTable())).toHaveLength(EPISODES.episodes.length)
    })
    const replace = vi.spyOn(window.history, 'replaceState')

    const button = screen.getByRole('button', {
      name: `Zoom to ${humanDate('1929-09-16')} – ${humanDate('1954-09-22')}`,
    })
    fireEvent.click(button)

    await waitFor(() => {
      expect(window.location.search).toBe('?start=1929-09-16&end=1954-09-22')
    })
    expect(replace).toHaveBeenCalledTimes(1)
  }, 20_000)
})

describe('the peak list', () => {
  it('states the all-time high with its date and both ages', async () => {
    stubApi()
    renderTab()
    await chart()

    const high = await screen.findByLabelText('The all-time high')
    expect(high).toHaveTextContent('7,818.9')
    expect(high).toHaveTextContent('6 Oct 2026')
    expect(high).toHaveTextContent('35 days · 25 sessions')
    // The width is the payload's own number, stated on screen.
    expect(screen.getAllByText(/1 calendar year/).length).toBeGreaterThan(0)
    await waitFor(() => {
      expect(bodyRows(peakTable())).toHaveLength(PEAKS.peak_trough.length)
    })
  }, 20_000)

  it('reads the window width from the payload, not from a literal', async () => {
    stubApi((request) =>
      request.url.includes('/peaks') ? jsonResponse({ ...PEAKS, window_years: 2 }) : null,
    )
    renderTab()
    await chart()

    await waitFor(() => {
      expect(screen.getAllByText(/2 calendar years/).length).toBeGreaterThan(0)
    })
    expect(screen.queryByText(/1 calendar year/)).not.toBeInTheDocument()
  }, 20_000)

  it('zooms to a peak row’s own window', async () => {
    stubApi()
    renderTab()
    await chart()
    await waitFor(() => {
      expect(bodyRows(peakTable())).toHaveLength(PEAKS.peak_trough.length)
    })
    const first = PEAKS.peak_trough[0] as PeakTroughRowOut

    const firstRow = within(peakTable()).getAllByRole('row')[1] as HTMLElement
    fireEvent.click(within(firstRow).getAllByRole('cell')[3] as HTMLElement)

    await waitFor(() => {
      expect(window.location.search).toBe(
        `?start=${first.window_start}&end=${first.window_end}`,
      )
    })
    await waitFor(async () => {
      const zoom = (await drawn()).dataZoom[0]
      expect(zoom?.startValue).toBe(Date.parse(`${first.window_start}T00:00:00Z`))
      expect(zoom?.endValue).toBe(Date.parse(`${first.window_end}T00:00:00Z`))
    })
  }, 20_000)

  it('says there is no row rather than rendering a partial one', async () => {
    stubApi((request) =>
      request.url.includes('/peaks') ? jsonResponse({ ...PEAKS, peak_trough: [] }) : null,
    )
    renderTab()
    await chart()

    expect(
      await screen.findByText(/No full calendar window of 1 calendar year is covered/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: /Peak and trough per/ })).not.toBeInTheDocument()
    // The all-time high is still a statement, even with no windows under it.
    expect(screen.getByLabelText('The all-time high')).toHaveTextContent('7,818.9')
  }, 20_000)
})

describe('refusals are the server’s own sentence', () => {
  it('renders a refused episode read beside the pickers, and drops only that table', async () => {
    const detail = 'sp500: the stored series has no episode to report for this window.'
    stubApi((request) =>
      request.url.includes('/episodes') ? jsonResponse({ detail }, 409) : null,
    )
    renderTab()

    expect(await screen.findByText(detail)).toBeInTheDocument()
    // R6's shape: the bar is still usable and the refusal is not a "broken series" panel.
    expect(screen.getByRole('group', { name: 'Time window' })).toBeInTheDocument()
    // The refused slot cleared, so its table is gone; the peaks are independent and still draw.
    await waitFor(() => {
      expect(screen.queryByRole('table', { name: 'Crash episodes' })).not.toBeInTheDocument()
    })
    expect(peakTable()).toBeInTheDocument()
  })
})

describe('a market with nothing to analyse says so and asks for nothing', () => {
  it('renders the yield panel with no chart and no request at all', async () => {
    const requests = stubApi()
    renderTab(TNX)

    expect(await screen.findByText(YIELD_NOT_CHARTED)).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: `${TNX.name} chart` })).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Time window' })).not.toBeInTheDocument()
    expect(urlsFor(requests, '/api/markets/tnx/')).toEqual([])
  })

  it('renders a never-ingested market as an absence, not as three refusals', async () => {
    const neverLanded: MarketRow = { ...SP500, id: 'fresh', name: 'Fresh Market', health: null }
    const requests = stubApi()
    renderTab(neverLanded)

    expect(await screen.findByText(NOT_STORED)).toBeInTheDocument()
    expect(urlsFor(requests, '/api/markets/fresh/')).toEqual([])
  })
})

describe('the pure sorting and wording helpers', () => {
  it('sorts nulls last in both directions, so an open episode is never the earliest recovery', () => {
    const rows = [
      asEpisode('2001-01-01', null, null),
      asEpisode('2002-01-01', -0.1, '2003-01-01'),
      asEpisode('2003-01-01', -0.4, '2004-01-01'),
    ]
    expect(sortEpisodes(rows, 'recovery_date', 'asc').map((row) => row.peak_date)).toEqual([
      '2002-01-01',
      '2003-01-01',
      '2001-01-01',
    ])
    expect(sortEpisodes(rows, 'recovery_date', 'desc').map((row) => row.peak_date).at(-1)).toBe(
      '2001-01-01',
    )
    // Depth is a *negative* fraction, so the deepest crash is the smallest number: the default is
    // ascending, and the unmeasurable one still sorts last either way.
    expect(EPISODE_SORT_DEFAULTS.depth).toBe('asc')
    expect(sortEpisodes(rows, 'depth', EPISODE_SORT_DEFAULTS.depth).map((row) => row.depth)).toEqual([
      -0.4, -0.1, null,
    ])
  })

  it('sorts the peak rows by high with nulls last, and copies rather than mutating', () => {
    const rows: readonly PeakTroughRowOut[] = [
      {
        window_start: '2001-01-01',
        window_end: '2001-12-31',
        high: null,
        high_date: '2001-12-31',
        low: 10,
        low_date: '2001-03-01',
      },
      {
        window_start: '2002-01-01',
        window_end: '2002-12-31',
        high: 50,
        high_date: '2002-12-31',
        low: 20,
        low_date: '2002-03-01',
      },
    ]
    const sorted = sortPeakRows(rows, 'high', PEAK_SORT_DEFAULTS.high)
    expect(sorted.map((row) => row.high)).toEqual([50, null])
    expect(rows[0]?.high).toBeNull()
  })

  it('spells the crash definition and the window width in words', () => {
    expect(crashDefinitionPhrase(0.2, null)).toBe('a percentage fall of 20%')
    expect(crashDefinitionPhrase(null, 1.5)).toBe('1.5 times rolling volatility')
    expect(crashDefinitionPhrase(null, null)).toBe('an unreported crash definition')
    expect(windowWidthPhrase(1)).toBe('1 calendar year')
    expect(windowWidthPhrase(2)).toBe('2 calendar years')
  })

  it('renders an empty episode list as a sentence, not a header-only table', () => {
    render(
      <EpisodeTable
        episodes={[]}
        threshold={0.2}
        volatilityK={null}
        lastDate={LAST_DATE}
        onZoom={() => undefined}
        onGlossary={() => undefined}
      />,
    )
    expect(screen.getByRole('status')).toHaveTextContent(
      'No crash episode meets this definition inside this window.',
    )
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })
})
