// The router: `/markets/:id/:tab` plus the three top-level pages (`/settings`, `/glossary`,
// `/compare`), hand-rolled on `pushState`/`popstate` (plan D8, §9 Q1).
//
// Four rules, each of which is a way this could have been built wrong:
//
// 1. **The URL is spelled in exactly one module.** `href` is the only place that writes
//    `/markets/<id>/<tab>`, `pageHref` the only place that writes one of the three page paths, and
//    `parseRoute` the only place that reads either. A second spelling anywhere else is a bookmark
//    that breaks on the next rename, and `test_static.py` already pins the shape from the server side
//    (`/markets/btc/overview` must serve the shell; the SPA catch-all serves the pages).
//
// 2. **`/` is a route, not an absence.** It parses to `{kind: 'root'}` and the *shell* decides what
//    it means, because "the first curated market" comes from the `/api/markets` payload and this
//    module must be testable before any fetch. `firstMarketHref` is that decision, taking the rows.
//
// 3. **`unknown` is distinct from both `root` and `page`.** A single segment names a page only if
//    `PAGES` holds it; every other unrecognised path — a bare `/markets`, a fourth segment, a
//    `/settings/anything` — stays `unknown`, so it renders the not-found panel instead of being
//    silently redirected to `sp500`. That is the property the forward-compatibility assertion in the
//    tests existed for, and phase 8 keeps it while adding the three routes it was protecting.
//
// 4. **`navigate` is the only writer.** `pushState` raises no event, so a component that called it
//    directly would change the address bar and leave React on the old route. `navigate` writes the
//    history and then dispatches one `popstate`, which is exactly the event `useRoute` listens for
//    — so there is one code path for a link click, a back button and a deep link.
//
// The query string is kept **verbatim**: milestone 8 writes the whole `ViewState` into it, and
// switching tabs must not drop it (`href(id, tab, search)` forwards it unchanged).

import { useEffect, useState } from 'react'

import type { MarketRow } from '../api/types'

/**
 * The five tabs, in reading order: `TABS` is the order the strip renders and the set the router
 * accepts. The four identifiers that are not `overview` are URL segments as well as ids, so a
 * rename here is a URL change.
 */
export const TABS = ['overview', 'peaks', 'statistics', 'backtest', 'data-quality'] as const

/** One tab's identifier, which is also its URL segment. */
export type TabId = (typeof TABS)[number]

/**
 * The tab labels, spelled once.
 *
 * A `Record` rather than an array parallel to `TABS`: the compiler then refuses a sixth tab added
 * without a label, and the strip and the shell cannot disagree about what a tab is called.
 */
export const TAB_LABELS: Record<TabId, string> = {
  overview: 'Overview',
  peaks: 'Peaks & crashes',
  statistics: 'Statistics',
  backtest: 'Backtest',
  'data-quality': 'Data & quality',
}

/**
 * The three top-level pages, in the header's reading order: `PAGES` is the order the header renders
 * and the set the router accepts. Each identifier is a URL segment, so a rename here is a URL change
 * (`test_static.py`'s server side answers 200 for all three either way).
 */
export const PAGES = ['settings', 'glossary', 'compare'] as const

/** One page's identifier, which is also its URL segment. */
export type PageId = (typeof PAGES)[number]

/**
 * The page labels, spelled once — the `TAB_LABELS` precedent, for the same reason: a `Record` makes
 * a fourth page a compile error until someone names it, and the header and the shell cannot disagree
 * about what a page is called.
 */
export const PAGE_LABELS: Record<PageId, string> = {
  settings: 'Settings',
  glossary: 'Glossary',
  compare: 'Compare',
}

/**
 * What a URL means, before any payload is known.
 *
 * `search` is the query string **with** its leading `?` (or `''`), i.e. `location.search` verbatim:
 * the router stores it rather than understanding it, because the view language is milestone 7's. A
 * `page` carries it too, so `/compare?…` round-trips through `pageHref` and the compare view's own
 * controls can be mirrored into the URL without changing this union.
 */
export type Route =
  | { readonly kind: 'market'; readonly marketId: string; readonly tab: TabId; readonly search: string }
  | { readonly kind: 'page'; readonly page: PageId; readonly search: string }
  | { readonly kind: 'root' }
  | { readonly kind: 'unknown'; readonly pathname: string }

/** The first market in registry order is the one `/` means; `null` before any payload. */
export function firstMarketHref(rows: readonly MarketRow[]): string | null {
  const first = rows.at(0)
  return first === undefined ? null : href(first.id, 'overview')
}

/** Whether a segment names a tab; the narrowing a fallback needs. */
function isTab(value: string): value is TabId {
  return (TABS as readonly string[]).includes(value)
}

/** Whether a segment names one of the three top-level pages; the narrowing the parser needs. */
function isPage(value: string): value is PageId {
  return (PAGES as readonly string[]).includes(value)
}

/**
 * Parse a pathname and query string into a `Route`.
 *
 * `['markets', id]` and `['markets', id, tab]` are the only accepted market shapes; an unrecognised
 * third segment falls back to `overview` rather than 404-ing, because a stale bookmark to a renamed
 * tab should still show the market. A single segment is a page when `PAGES` holds it — so
 * `/settings/` and `//settings//` are the same page, matching the server, which answers 200 for
 * both. Anything else — a bare `/markets`, a fourth segment, a `/settings/anything` — is `unknown`.
 */
export function parseRoute(pathname: string, search = ''): Route {
  const segments = pathname.split('/').filter((segment) => segment !== '')
  if (segments.length === 0) return { kind: 'root' }
  if (segments.length === 1) {
    const only = segments[0]
    return isPage(only) ? { kind: 'page', page: only, search } : { kind: 'unknown', pathname }
  }
  if (segments[0] !== 'markets' || segments.length > 3) return { kind: 'unknown', pathname }

  const idSegment = segments.at(1)
  if (idSegment === undefined || idSegment === '') return { kind: 'unknown', pathname }
  const marketId = decodeURIComponent(idSegment)

  const tabSegment = segments.at(2)
  const tab: TabId = tabSegment !== undefined && isTab(tabSegment) ? tabSegment : 'overview'
  return { kind: 'market', marketId, tab, search }
}

/** A query string in the spelling `href` composes from: `''` or `?...`, never a bare pair. */
function searchSuffix(search: string): string {
  if (search === '') return ''
  return search.startsWith('?') ? search : `?${search}`
}

/**
 * The one spelling of a market URL: `/markets/<id>/<tab>` plus the query, verbatim.
 *
 * `search` is passed through so the view milestone 8 stores in the URL survives a tab switch. The id
 * is encoded because a registry id is free to contain anything, and a decoded id must round-trip.
 */
export function href(marketId: string, tab: TabId, search = ''): string {
  return `/markets/${encodeURIComponent(marketId)}/${tab}${searchSuffix(search)}`
}

/**
 * The one spelling of a page URL: `/<page>` plus the query, verbatim.
 *
 * `search` is passed through so a page's own view (`/compare`'s control bar, milestone 9) survives a
 * reload, and so `parseRoute(pageHref(p))` round-trips for every page.
 */
export function pageHref(page: PageId, search = ''): string {
  return `/${page}${searchSuffix(search)}`
}

/** A route as a URL. `unknown` keeps its own pathname, so writing it back changes nothing. */
function pathOf(route: Route): string {
  switch (route.kind) {
    case 'root':
      return '/'
    case 'market':
      return href(route.marketId, route.tab, route.search)
    case 'page':
      return pageHref(route.page, route.search)
    case 'unknown':
      return route.pathname
  }
}

export interface NavigateOptions {
  /** Replace the current entry instead of pushing one — the `/` redirect's spelling. */
  readonly replace?: boolean
}

/**
 * Write the address bar and tell React about it, in that order.
 *
 * The single `popstate` is what makes `useRoute` the only consumer of the current location: a
 * caller never sets route state itself, so a link click and the back button take the same path.
 */
export function navigate(target: string | Route, options: NavigateOptions = {}): void {
  const url = typeof target === 'string' ? target : pathOf(target)
  if (options.replace === true) window.history.replaceState(null, '', url)
  else window.history.pushState(null, '', url)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

/** The current location as a `Route`; the one read of `window.location` in the app. */
function readRoute(): Route {
  return parseRoute(window.location.pathname, window.location.search)
}

/**
 * The route React renders from.
 *
 * Seeded from the location so a deep link draws the right market on the first paint (no flash of
 * the root redirect), and re-read on every `popstate` — which `navigate` dispatches too, so this is
 * the single source of truth. The listener is removed on unmount because `StrictMode` mounts twice
 * and a leaked listener would re-render a dead component.
 */
export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(readRoute)

  useEffect(() => {
    function onPopState(): void {
      setRoute(readRoute())
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  return route
}

/**
 * Whether a click should be handled in-app rather than by the browser.
 *
 * Middle clicks, right clicks and any modifier mean "open somewhere else": the anchor's own `href`
 * is correct there, and running `navigate` would push a history entry into the wrong tab.
 */
export function isPlainLeftClick(event: {
  readonly button: number
  readonly metaKey: boolean
  readonly ctrlKey: boolean
  readonly shiftKey: boolean
  readonly altKey: boolean
}): boolean {
  return (
    event.button === 0 &&
    !event.metaKey &&
    !event.ctrlKey &&
    !event.shiftKey &&
    !event.altKey
  )
}
