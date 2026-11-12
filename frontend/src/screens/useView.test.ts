// `useView`'s contract: the view, the URL mirror, one fetch per slot, and one debounced write-back.
//
// This is the file that makes the extraction checkable rather than merely tidy. `OverviewTab.test.tsx`
// proves the pattern still behaves the same through a whole screen; this file pins the four claims a
// second tab would want to rely on *without* rendering a chart:
//
//   1. **The mirror writes the tab it is given.** The tab id is a parameter now, and a wrong one
//      writes `/overview` from the peaks screen — which fights `TabStrip` and loops. One render with
//      `tab: 'peaks'` is the assertion, and its absence would be this milestone's worst regression.
//   2. **`replace` is the write, and an unchanged view is no write at all.** A second identical
//      `patch` must not touch the history: that is what stops a `replace` storm (plan R7).
//   3. **The slot keeps its previous payload while a request is pending and drops it on failure.**
//      The 500 case is deliberate: today's semantics clear `data` on *any* failure, and the finer
//      refusal-versus-rejection distinction the plan's §4.1 line hints at would be a behaviour
//      change that breaks `OverviewTab.test.tsx`'s "drops a curve the server refused".
//   4. **`enabled: false` issues no request.** Not an ignored one — none. That is the `hasNothing`
//      short-circuit, and it is why a `yield` market manufactures no refusals.
//
// `fetch` is a stub over the committed fixtures, following `OverviewTab.test.tsx`'s habit; the
// deferred variant below is what lets a test resolve one request *after* another and see which
// answer a slot ends up holding. Harness facts carried here because `vite.config.ts` sets no globals:
// `cleanup()`, `vi.unstubAllGlobals()`, `vi.useRealTimers()` and a reset location per test — jsdom's
// location persists across tests in a file, so a test that navigates would otherwise decide the next
// one's starting route.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'

import { series, stats } from '../api/client'
import type {
  EpisodesResponse,
  MarketRow,
  SeriesResponse,
  StatsResponse,
  ViewState,
} from '../api/types'
import { DEFAULT_VIEW } from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import settingsFixture from '../api/__fixtures__/settings.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'
import {
  DRAG_DEBOUNCE_MS,
  loadEpisodesBoth,
  useCrashDefault,
  useSlot,
  useView,
  useWindowChange,
} from './useView'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow
const TNX = ROWS.find((row) => row.id === 'tnx') as MarketRow
const SERIES = seriesFixture as unknown as SeriesResponse
const EPISODES = episodesFixture as unknown as EpisodesResponse

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/**
 * A `fetch` stub whose answers are handed over by the test, in whatever order it likes.
 *
 * Each call pushes a `settle`, so a test can hold the second request open while the first resolves —
 * which is the only way to see a slot's *pending* behaviour rather than its settled one.
 */
interface Pending {
  readonly url: string
  settle(response: () => Response): void
}

function stubDeferred(): Pending[] {
  const pending: Pending[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    return new Promise<Response>((resolve) => {
      pending.push({ url: String(input), settle: (response) => resolve(response()) })
    })
  })
  return pending
}

/** The last request made, as a URL: the assertion for "which route was asked for". */
function lastUrl(pending: readonly Pending[]): string {
  const last = pending.at(-1)
  if (last === undefined) throw new Error('no request was made')
  return last.url
}

/** Flush the microtask queue a resolved `fetch` needs before the hook's state has changed. */
async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve()
  })
}

describe('useView owns the view and mirrors it into the URL', () => {
  it('starts at the default view and writes the bare tab URL', () => {
    window.history.replaceState(null, '', '/')
    const { result } = renderHook(() =>
      useView({ marketId: 'sp500', tab: 'overview', search: '' }),
    )

    expect(result.current.query).toBe('')
    expect(result.current.view).toEqual(DEFAULT_VIEW)
    // `toQuery(DEFAULT_VIEW)` is `''`, so the default view is the bare path and not `?`.
    expect(window.location.pathname).toBe('/markets/sp500/overview')
    expect(window.location.search).toBe('')
  })

  it('seeds from the route, so a deep link is the view a control would have produced', () => {
    window.history.replaceState(null, '', '/markets/sp500/overview')
    const { result } = renderHook(() =>
      useView({ marketId: 'sp500', tab: 'overview', search: '?basis=total_return&axis=log' }),
    )

    expect(result.current.query).toBe('basis=total_return&axis=log')
    expect(result.current.view.basis).toBe('total_return')
    expect(result.current.view.axis).toBe('log')
    // The mirror puts the same string on the address bar: the URL and the view agree from the first
    // paint, which is what makes a reload (and a shared link) mean the same request.
    expect(window.location.search).toBe('?basis=total_return&axis=log')
  })

  it('reads the route once: a changed `search` prop does not rewrite the view', () => {
    // A tab switch unmounts and remounts this hook, so there is nothing to re-sync. A re-sync effect
    // would be a second pass able to disagree with the edit in flight — the mount is the read.
    window.history.replaceState(null, '', '/markets/sp500/overview')
    const { result, rerender } = renderHook(
      ({ search }: { search: string }) => useView({ marketId: 'sp500', tab: 'overview', search }),
      { initialProps: { search: '?basis=total_return' } },
    )
    expect(result.current.view.basis).toBe('total_return')

    rerender({ search: '?basis=price' })

    expect(result.current.view.basis).toBe('total_return')
    expect(result.current.query).toBe('basis=total_return')
  })

  it('writes the tab it is given, not `/overview`', () => {
    // The four-tab claim in one assertion: the same hook, a different tab id, a different URL.
    window.history.replaceState(null, '', '/markets/sp500/peaks')
    const { result } = renderHook(() => useView({ marketId: 'sp500', tab: 'peaks', search: '' }))

    expect(window.location.pathname).toBe('/markets/sp500/peaks')
    expect(result.current.query).toBe('')
  })

  it('writes a change with replace, and an identical change is no write at all', () => {
    window.history.replaceState(null, '', '/markets/sp500/overview')
    const replace = vi.spyOn(window.history, 'replaceState')
    // Captured before the first write: `history.length` is jsdom's, so it is compared rather than
    // asserted to be any particular number.
    const entries = window.history.length

    const { result } = renderHook(() =>
      useView({ marketId: 'sp500', tab: 'overview', search: '' }),
    )
    // The starting location already equals the target, so the mount itself writes nothing.
    expect(replace).toHaveBeenCalledTimes(0)

    act(() => {
      result.current.patch({ basis: 'total_return' })
    })

    expect(result.current.query).toBe('basis=total_return')
    expect(window.location.search).toBe('?basis=total_return')
    expect(window.location.pathname).toBe('/markets/sp500/overview')
    expect(window.history.length).toBe(entries)
    expect(replace).toHaveBeenCalledTimes(1)

    // The same patch again: a fresh view object, but the same string, so the mirror does not run.
    // This is the "no `?…` storm" case plan R7 names, asserted as a *count* rather than a value.
    act(() => {
      result.current.patch({ basis: 'total_return' })
    })

    expect(replace).toHaveBeenCalledTimes(1)
    expect(window.history.length).toBe(entries)
  })
})

describe('useSlot fetches one route and keeps its own answer', () => {
  it('stores the payload when the request succeeds', async () => {
    const pending = stubDeferred()
    const { result } = renderHook(() => useSlot(true, 'sp500', '', series))

    expect(result.current).toEqual({ data: null, error: null })
    expect(lastUrl(pending)).toBe('/api/markets/sp500/series')

    await act(async () => {
      pending[0]?.settle(() => jsonResponse(SERIES))
    })

    expect(result.current.data?.dates.length).toBe(SERIES.dates.length)
    expect(result.current.error).toBeNull()
  })

  it('parses the query string back itself, so a caller passes text and not a view', async () => {
    const pending = stubDeferred()
    renderHook(() => useSlot(true, 'sp500', 'basis=total_return&moving_average=200', series))

    expect(lastUrl(pending)).toBe(
      '/api/markets/sp500/series?basis=total_return&moving_average=200',
    )
  })

  it('keeps the previous payload while the next request is pending', async () => {
    const pending = stubDeferred()
    const { result, rerender } = renderHook(
      ({ query }: { query: string }) => useSlot(true, 'sp500', query, stats),
      { initialProps: { query: '' } },
    )

    await act(async () => {
      pending[0]?.settle(() => jsonResponse(statsFixture))
    })
    const first = result.current.data
    expect(first).not.toBeNull()

    rerender({ query: 'start=2015-01-02' })
    expect(lastUrl(pending)).toBe('/api/markets/sp500/stats?start=2015-01-02')
    // Still the old payload: a control change must not flash an empty box while the answer is in
    // flight.
    expect(result.current.data).toBe(first)

    await act(async () => {
      pending[1]?.settle(() => jsonResponse({ ...statsFixture, last_date: '2020-12-31' }))
    })
    expect(result.current.data).not.toBe(first)
    expect((result.current.data as StatsResponse).last_date).toBe('2020-12-31')
  })

  it('clears the payload and stores the refusal when a request is refused', async () => {
    const pending = stubDeferred()
    const { result, rerender } = renderHook(
      ({ query }: { query: string }) => useSlot(true, 'sp500', query, series),
      { initialProps: { query: '' } },
    )
    await act(async () => {
      pending[0]?.settle(() => jsonResponse(SERIES))
    })
    expect(result.current.data).not.toBeNull()

    rerender({ query: 'start=2020-01-01&end=2019-01-01' })
    await act(async () => {
      pending[1]?.settle(() =>
        jsonResponse({ detail: 'sp500: 0 point(s) inside the comparison window.' }, 409),
      )
    })

    // A curve drawn for a window the server refused is worse than no curve: the refusal is the
    // answer, so the slot holds the refusal and nothing else.
    expect(result.current.data).toBeNull()
    expect(result.current.error?.kind).toBe('refusal')
    expect(result.current.error?.message).toBe('sp500: 0 point(s) inside the comparison window.')
  })

  it('clears the payload on an unexpected failure too, which is today’s semantics', async () => {
    // Deliberately pinned: plan §4.1 describes a *refusal* clearing while a rejected request keeps
    // the stale payload, and this hook does not make that distinction. `OverviewTab.test.tsx`'s
    // "drops a curve the server refused" injects a 500 and expects the chart gone, so introducing
    // the distinction here would be a behaviour change smuggled into an extraction.
    const pending = stubDeferred()
    const { result, rerender } = renderHook(
      ({ query }: { query: string }) => useSlot(true, 'sp500', query, series),
      { initialProps: { query: '' } },
    )
    await act(async () => {
      pending[0]?.settle(() => jsonResponse(SERIES))
    })

    rerender({ query: 'start=2015-01-02' })
    await act(async () => {
      pending[1]?.settle(() => jsonResponse({ detail: 'the request could not be answered' }, 500))
    })

    expect(result.current.data).toBeNull()
    expect(result.current.error?.kind).toBe('unexpected')
  })

  it('issues no request at all when it is disabled', async () => {
    const pending = stubDeferred()
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) => useSlot(enabled, 'tnx', '', series),
      { initialProps: { enabled: false } },
    )

    await flush()
    // The short-circuit is about the network, not about rendering: `hasNothing` must mean zero
    // requests, or a yield market manufactures the 409s decision 12 exists to avoid.
    expect(pending).toHaveLength(0)
    expect(result.current).toEqual({ data: null, error: null })

    rerender({ enabled: true })
    expect(pending).toHaveLength(1)
  })

  it('does not write state when it unmounts mid-request', async () => {
    const pending = stubDeferred()
    let renders = 0
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {})

    const { unmount } = renderHook(() => {
      renders += 1
      return useSlot(true, 'sp500', '', series)
    })
    expect(pending).toHaveLength(1)
    const renderedBeforeUnmount = renders

    unmount()

    // The answer arrives after the tab is gone. The `ignore` flag is what stops it being written;
    // asserted as behaviour (no extra render, no console complaint) rather than by reading the flag.
    await act(async () => {
      pending[0]?.settle(() => jsonResponse(SERIES))
    })

    expect(renders).toBe(renderedBeforeUnmount)
    expect(errors).not.toHaveBeenCalled()
  })
})

describe('useCrashDefault reads the asset class default once per market', () => {
  it('stores the resolved default for the market’s asset class', async () => {
    const pending = stubDeferred()
    const { result } = renderHook(() => useCrashDefault(true, SP500))

    expect(lastUrl(pending)).toBe('/api/settings?market=sp500')
    await act(async () => {
      pending[0]?.settle(() => jsonResponse(settingsFixture))
    })

    // `settings.json` records 0.2 for `equity`, which is `sp500`'s asset class.
    expect(result.current).toBe(0.2)
  })

  it('stays null rather than inventing a default when it is disabled or refused', async () => {
    const pending = stubDeferred()
    const { result, rerender } = renderHook(
      ({ enabled, market }: { enabled: boolean; market: MarketRow }) =>
        useCrashDefault(enabled, market),
      { initialProps: { enabled: false, market: SP500 } },
    )
    await flush()
    expect(pending).toHaveLength(0)
    expect(result.current).toBeNull()

    rerender({ enabled: true, market: TNX })
    await act(async () => {
      pending[0]?.settle(() => jsonResponse({ detail: 'settings unavailable' }, 409))
    })
    // `ControlBar`'s slider disables itself on `null`; a fabricated 20 % for a currency would be
    // worse than a disabled control.
    expect(result.current).toBeNull()
  })
})

describe('useWindowChange debounces a drag into one write', () => {
  it('emits once, after the settle window, with the last pair', () => {
    vi.useFakeTimers()
    const patch = vi.fn<(next: Partial<ViewState>) => void>()
    const { result } = renderHook(() => useWindowChange(patch))

    act(() => {
      result.current('1990-01-01', '1991-01-01')
      result.current('1990-01-01', '1992-01-01')
      result.current('1990-01-01', '1993-01-01')
      result.current('1990-01-01', '1994-01-01')
      result.current('1990-01-01', '1995-12-31')
    })
    // A drag emits per frame; nothing may be written while the gesture is still moving.
    expect(patch).not.toHaveBeenCalled()

    act(() => {
      vi.advanceTimersByTime(DRAG_DEBOUNCE_MS)
    })

    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch).toHaveBeenCalledWith({ start: '1990-01-01', end: '1995-12-31' })
  })

  it('writes nothing after unmount, even if the timer had been set', () => {
    vi.useFakeTimers()
    const patch = vi.fn<(next: Partial<ViewState>) => void>()
    const { result, unmount } = renderHook(() => useWindowChange(patch))

    act(() => {
      result.current('1990-01-01', '1999-12-31')
    })
    unmount()

    act(() => {
      vi.advanceTimersByTime(DRAG_DEBOUNCE_MS * 2)
    })

    expect(patch).not.toHaveBeenCalled()
  })
})

describe('loadEpisodesBoth is the one spelling of the D5 request', () => {
  it('asks for both definitions in one request', async () => {
    const pending = stubDeferred()
    const { result } = renderHook(() => useSlot(true, 'sp500', '', loadEpisodesBoth))

    expect(lastUrl(pending)).toBe('/api/markets/sp500/episodes?both=true')
    await act(async () => {
      pending[0]?.settle(() => jsonResponse(EPISODES))
    })

    // `both=true` is what makes the crash switch instant instead of a round trip, so the payload a
    // tab receives carries the other definition's table.
    expect((result.current.data as EpisodesResponse).alternate).not.toBeNull()
  })
})
