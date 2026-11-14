// The router's proof: parsing, the one spelling of a URL, and the history round trip.
//
// Most of this file is pure — `parseRoute`, `href`, `firstMarketHref` and `isPlainLeftClick` need no
// DOM — and the last block uses jsdom's real `pushState`/`popstate`, which §2.6 records as present.
// That split matters: the URL *shape* is pinned by `backend/tests/test_static.py` from the server
// side, so the shape assertions here are a cross-check rather than a restatement of the code.
//
// Harness facts this file carries itself, because `vite.config.ts` sets no `test.globals` and no
// `restoreMocks`:
//
//   * `afterEach(cleanup)` — a second `render` would otherwise leave the first tree in the document.
//   * `window.history.replaceState(null, '', '/')` — jsdom's location persists across tests in a
//     file, so a test that navigates to `/markets/gold/...` would otherwise decide the next test's
//     starting route. This is the trap that makes an ordering-dependent suite.
//   * `vi.unstubAllGlobals()` — for the one test that replaces `fetch` indirectly (it does not, but
//     `renderHook` costs nothing to leave clean) and for any future stub.

import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, renderHook, waitFor } from '@testing-library/react'

import type { MarketRow } from '../api/types'
import marketsFixture from '../api/__fixtures__/markets.json'
import {
  PAGES,
  PAGE_LABELS,
  TABS,
  firstMarketHref,
  href,
  isPlainLeftClick,
  navigate,
  pageHref,
  parseRoute,
  useRoute,
} from './router'

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '', '/')
})

/** The 21 recorded rows, as the rail receives them. */
const rows = marketsFixture.markets as unknown as readonly MarketRow[]

/** A click event shape with every modifier off, so a test flips one field at a time. */
const PLAIN_CLICK = {
  button: 0,
  metaKey: false,
  ctrlKey: false,
  shiftKey: false,
  altKey: false,
} as const

describe('parseRoute', () => {
  it('reads a market with an explicit tab', () => {
    expect(parseRoute('/markets/sp500/overview')).toEqual({
      kind: 'market',
      marketId: 'sp500',
      tab: 'overview',
      search: '',
    })
  })

  it('reads the two shapes other parts of the repo already pin', () => {
    // `backend/tests/test_static.py` asserts this first one serves the shell, and §6.2 step 6
    // deep-links to the second, so both must parse to a market rather than fall back to root.
    expect(parseRoute('/markets/btc/overview')).toMatchObject({
      kind: 'market',
      marketId: 'btc',
      tab: 'overview',
    })
    expect(parseRoute('/markets/gold/statistics')).toMatchObject({
      kind: 'market',
      marketId: 'gold',
      tab: 'statistics',
    })
  })

  it('treats a missing tab as overview', () => {
    expect(parseRoute('/markets/sp500')).toMatchObject({ kind: 'market', tab: 'overview' })
  })

  it('falls back to overview for a tab it does not know', () => {
    // A stale bookmark to a renamed tab must still show the market, not a 404.
    expect(parseRoute('/markets/sp500/nonsense')).toMatchObject({
      kind: 'market',
      marketId: 'sp500',
      tab: 'overview',
    })
  })

  it('tolerates a trailing slash and repeated separators', () => {
    expect(parseRoute('/markets/sp500/overview/')).toMatchObject({ kind: 'market' })
    expect(parseRoute('//markets//sp500//statistics')).toMatchObject({
      kind: 'market',
      tab: 'statistics',
    })
  })

  it('reads / and the empty path as root', () => {
    expect(parseRoute('/')).toEqual({ kind: 'root' })
    expect(parseRoute('')).toEqual({ kind: 'root' })
  })

  it('does not treat another route as root', () => {
    // The forward-compatibility assertion, now that phase 8 has shipped the routes it was protecting:
    // a parser that called every unrecognised path "root" would silently redirect them to sp500. The
    // three pages are asserted below; what stays here is everything that must *not* become one.
    expect(parseRoute('/nonsense')).toEqual({ kind: 'unknown', pathname: '/nonsense' })
    expect(parseRoute('/markets')).toEqual({ kind: 'unknown', pathname: '/markets' })
    expect(parseRoute('/markets/sp500/overview/extra')).toEqual({
      kind: 'unknown',
      pathname: '/markets/sp500/overview/extra',
    })
  })

  it('keeps the query string verbatim', () => {
    expect(parseRoute('/markets/sp500/statistics', '?moving_average=200')).toMatchObject({
      search: '?moving_average=200',
    })
  })

  it('round-trips an id that needed encoding', () => {
    const target = href('a b/c', 'peaks')
    expect(parseRoute(target)).toMatchObject({ kind: 'market', marketId: 'a b/c', tab: 'peaks' })
  })
})

describe('the three top-level pages', () => {
  it.each(PAGES)('parses /%s as its own page route', (page) => {
    expect(parseRoute(`/${page}`)).toEqual({ kind: 'page', page, search: '' })
  })

  it.each(PAGES)('round-trips the href for %s', (page) => {
    // The property the shell's header links depend on: a page's spelling parses back to itself, so a
    // click and a deep link cannot disagree.
    expect(parseRoute(pageHref(page))).toEqual({ kind: 'page', page, search: '' })
  })

  it('spells each page and its query once', () => {
    expect(PAGES.map((page) => pageHref(page))).toEqual(['/settings', '/glossary', '/compare'])
    expect(pageHref('compare', '?moving_average=200')).toBe('/compare?moving_average=200')
    expect(pageHref('compare', 'moving_average=200')).toBe('/compare?moving_average=200')
  })

  it('names every page, so the header and the router cannot disagree', () => {
    expect(PAGES.map((page) => PAGE_LABELS[page])).toEqual(['Settings', 'Glossary', 'Compare'])
  })

  it('keeps a page’s query string verbatim', () => {
    expect(parseRoute('/compare', '?moving_average=200')).toEqual({
      kind: 'page',
      page: 'compare',
      search: '?moving_average=200',
    })
  })

  it('reads a trailing slash and repeated separators as the same page', () => {
    // The server answers 200 for `/settings/`, so the parser must not disagree with it.
    expect(parseRoute('/settings/')).toEqual({ kind: 'page', page: 'settings', search: '' })
    expect(parseRoute('//glossary//')).toEqual({ kind: 'page', page: 'glossary', search: '' })
  })

  it('does not turn a page path with a second segment into a page', () => {
    // A page is exactly one segment: a deeper path is `unknown`, which renders the not-found panel.
    expect(parseRoute('/settings/x')).toEqual({ kind: 'unknown', pathname: '/settings/x' })
    expect(parseRoute('/compare/x')).toEqual({ kind: 'unknown', pathname: '/compare/x' })
  })

  it('does not treat /markets as a page', () => {
    // `'markets'` is deliberately not a `PageId`, which is what makes this true by construction.
    expect(PAGES).not.toContain('markets')
    expect(parseRoute('/markets')).toEqual({ kind: 'unknown', pathname: '/markets' })
  })
})

describe('href', () => {
  it('is the only spelling of a market URL', () => {
    expect(href('sp500', 'overview')).toBe('/markets/sp500/overview')
    expect(href('gold', 'data-quality')).toBe('/markets/gold/data-quality')
  })

  it('carries the query string across a tab switch', () => {
    expect(href('sp500', 'backtest', '?moving_average=200')).toBe(
      '/markets/sp500/backtest?moving_average=200',
    )
  })

  it('accepts a query with or without its leading ?', () => {
    expect(href('sp500', 'backtest', 'moving_average=200')).toBe(
      '/markets/sp500/backtest?moving_average=200',
    )
  })

  it('names every tab in the strip', () => {
    // The five segments the strip links to, spelled once, so a rename shows up as a failing test
    // rather than as a tab whose URL nobody updated.
    const urls = TABS.map((tab) => href('sp500', tab))
    expect(urls).toEqual([
      '/markets/sp500/overview',
      '/markets/sp500/peaks',
      '/markets/sp500/statistics',
      '/markets/sp500/backtest',
      '/markets/sp500/data-quality',
    ])
  })
})

describe('firstMarketHref', () => {
  it('points at the first curated market, in registry order', () => {
    expect(rows.at(0)?.id).toBe('sp500')
    expect(firstMarketHref(rows)).toBe('/markets/sp500/overview')
  })

  it('is null before any payload', () => {
    expect(firstMarketHref([])).toBeNull()
  })
})

describe('navigate and useRoute', () => {
  it('writes the location and notifies React once', async () => {
    const { result } = renderHook(() => useRoute())
    expect(result.current).toEqual({ kind: 'root' })

    const before = window.history.length
    navigate('/markets/gold/statistics')

    await waitFor(() => {
      expect(result.current).toMatchObject({ kind: 'market', marketId: 'gold', tab: 'statistics' })
    })
    expect(window.location.pathname).toBe('/markets/gold/statistics')
    expect(window.history.length).toBe(before + 1)
  })

  it('replaces rather than pushes when asked, which is the / redirect', async () => {
    const { result } = renderHook(() => useRoute())
    const before = window.history.length

    navigate('/markets/sp500/overview', { replace: true })

    await waitFor(() => {
      expect(result.current).toMatchObject({ kind: 'market', marketId: 'sp500' })
    })
    // `replaceState` keeps the history length, which is the observable difference from pushState.
    expect(window.history.length).toBe(before)
  })

  it('accepts a Route as well as a URL', async () => {
    const { result } = renderHook(() => useRoute())
    navigate({ kind: 'market', marketId: 'btc', tab: 'backtest', search: '' })

    await waitFor(() => {
      expect(result.current).toMatchObject({ marketId: 'btc', tab: 'backtest' })
    })
  })

  it('re-reads the location on a popstate it did not itself dispatch', async () => {
    window.history.pushState(null, '', '/markets/tips/peaks')
    window.dispatchEvent(new PopStateEvent('popstate'))

    const { result } = renderHook(() => useRoute())
    await waitFor(() => {
      expect(result.current).toMatchObject({ kind: 'market', marketId: 'tips', tab: 'peaks' })
    })
  })

  it('seeds from a deep link on the first render, so there is no flash of the root redirect', () => {
    window.history.replaceState(null, '', '/markets/gold/statistics')
    const { result } = renderHook(() => useRoute())
    expect(result.current).toMatchObject({ kind: 'market', marketId: 'gold', tab: 'statistics' })
  })

  it('reads a page deep link, and the hash is not the router’s', async () => {
    // Milestone 7 lands on an entry through `#<id>`, which lives in `location.hash` and never reaches
    // `parseRoute` — so the route is the bare page and the hash is the page's own business.
    window.history.replaceState(null, '', '/glossary#stat:cagr')
    const { result } = renderHook(() => useRoute())
    expect(result.current).toEqual({ kind: 'page', page: 'glossary', search: '' })
    expect(window.location.hash).toBe('#stat:cagr')
  })
})

describe('isPlainLeftClick', () => {
  it('is true for an unmodified left click', () => {
    expect(isPlainLeftClick(PLAIN_CLICK)).toBe(true)
  })

  it('is false for another button', () => {
    expect(isPlainLeftClick({ ...PLAIN_CLICK, button: 1 })).toBe(false)
    expect(isPlainLeftClick({ ...PLAIN_CLICK, button: 2 })).toBe(false)
  })

  it('is false when any modifier is held, because those mean "open elsewhere"', () => {
    for (const modifier of ['metaKey', 'ctrlKey', 'shiftKey', 'altKey'] as const) {
      expect(isPlainLeftClick({ ...PLAIN_CLICK, [modifier]: true }), modifier).toBe(false)
    }
  })
})
