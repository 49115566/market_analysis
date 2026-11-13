// The app shell: one header, the left rail, the main pane, one footer.
//
// The shell owns three things and delegates everything else:
//
//   1. **The markets fetch.** One `GET /api/markets` on mount is the rail's whole payload and the
//      source of every market's name, health and badge. Three states — loading, failed, ready — and
//      the failure renders the API's own sentence (`ApiFailure.message`) rather than a paraphrase,
//      because a 409 for `tnx` and a refused connection are different problems and the server's
//      text is what distinguishes them. `client.ts` never throws, so this component needs no error
//      boundary and `main.tsx` stays untouched.
//
//   2. **The route.** `useRoute()` gives one of three shapes; the four rules below are what make
//      them total:
//
//        * `root` with no payload yet → the loading state, and nothing is redirected. Redirecting
//          before the payload exists would send a reader to `/markets/undefined/overview`.
//        * `root` with a payload → the first market in registry order, marked current, and the URL
//          rewritten with `replace` **once**. `replaceState` raises no `popstate`, so the id is
//          derived from the payload on every render *and* written in an effect guarded by a compare
//          and set of what has been written — which is what stops `StrictMode`'s double mount from
//          pushing a second entry and stops a re-render from looping.
//        * `market` with an unknown id → the not-found panel with the rail still intact. A typo must
//          not bounce the reader to a market they did not ask for.
//        * `unknown` → the not-found panel too (phase 8 adds `/settings` and `/glossary`).
//
//   3. **The layout.** A CSS grid via inline styles, the house pattern established by
//      `components/Explain.tsx` and the reason `index.css` is unchanged apart from the one-line
//      `body` padding it asks for. Inline `style` reading `var(--…)` keeps jsdom's (absent) layout
//      out of the tests: nothing here asserts geometry, and the phase acceptance run is what proves
//      the grid looks right.
//
// The header keeps the `h1` the original bare `App` had (plan R10) and the footer keeps the
// not-advice sentence **verbatim**, because it is the description's framing rule and not decoration.

import { useEffect, useState, type CSSProperties } from 'react'

import { markets } from '../api/client'
import { DEFAULT_VIEW, type MarketRow } from '../api/types'
import { BacktestTab } from '../screens/BacktestTab'
import { DataQualityTab } from '../screens/DataQualityTab'
import { OverviewTab } from '../screens/OverviewTab'
import { PeaksTab } from '../screens/PeaksTab'
import { StatisticsTab } from '../screens/StatisticsTab'
import { LeftRail } from './LeftRail'
import { TabStrip } from './TabStrip'
import { firstMarketHref, navigate, useRoute, type TabId } from './router'

/** The framing sentence. Verbatim from the pre-shell `App.tsx`: it is a rule, not a caption. */
export const NOT_ADVICE =
  'A mechanical summary of past behaviour — not a forecast, and not financial advice.'

/** The subtitle the bare App carried, kept because it says what the app is for in one line. */
export const SUBTITLE = 'Local dashboard for tracking market behaviour over time.'

/** What the `main` pane says when a URL names something this app does not have. */
export function notFoundMessage(pathname: string): string {
  return `There is nothing at ${pathname}. Pick a market from the list on the left.`
}

type MarketsState =
  | { readonly status: 'loading' }
  | { readonly status: 'failed'; readonly message: string }
  | { readonly status: 'ready'; readonly rows: readonly MarketRow[] }

/** One fetch on mount; the rail and every tab read from the result. */
function useMarkets(): MarketsState {
  const [state, setState] = useState<MarketsState>({ status: 'loading' })

  useEffect(() => {
    let ignore = false
    void markets(DEFAULT_VIEW).then((result) => {
      if (ignore) return
      setState(
        result.ok
          ? { status: 'ready', rows: result.data.markets }
          : { status: 'failed', message: result.error.message },
      )
    })
    return () => {
      ignore = true
    }
  }, [])

  return state
}

export function Shell() {
  const route = useRoute()
  const marketsState = useMarkets()
  const rows = marketsState.status === 'ready' ? marketsState.rows : []

  const rootTarget = route.kind === 'root' ? firstMarketHref(rows) : null
  const marketId =
    route.kind === 'market' ? route.marketId : rootTarget === null ? null : (rows.at(0)?.id ?? null)

  useEffect(() => {
    if (rootTarget === null) return
    // The location *is* the guard: after the replace, the pathname equals the target and this
    // effect is a no-op on every later pass — including `StrictMode`'s second mount, a re-render,
    // and a genuine return to `/` (which must redirect again, so a remembered ref would be wrong).
    if (window.location.pathname === rootTarget) return
    navigate(rootTarget, { replace: true })
  }, [rootTarget])

  const market = rows.find((row) => row.id === marketId) ?? null
  const search = route.kind === 'market' ? route.search : ''
  const tab = route.kind === 'market' ? route.tab : 'overview'

  return (
    <div style={shellStyle}>
      <header style={headerStyle}>
        <h1 style={titleStyle}>Market Analysis</h1>
        <p style={subtitleStyle}>{SUBTITLE}</p>
      </header>

      <LeftRail markets={rows} currentMarketId={marketId} search={search} tab={tab} />

      <main style={mainStyle}>
        {marketsState.status === 'loading' && (
          <p role="status" style={noteStyle}>
            Loading markets…
          </p>
        )}
        {marketsState.status === 'failed' && (
          <p role="alert" style={alertStyle}>
            {marketsState.message}
          </p>
        )}
        {marketsState.status === 'ready' && (
          <>
            {market !== null && <TabStrip marketId={market.id} current={tab} search={search} />}
            <TabBody
              market={market}
              tab={tab}
              search={search}
              pathname={route.kind === 'unknown' ? route.pathname : null}
            />
          </>
        )}
      </main>

      <footer style={footerStyle}>{NOT_ADVICE}</footer>
    </div>
  )
}

interface TabBodyProps {
  readonly market: MarketRow | null
  readonly tab: TabId
  /** The route's query string, forwarded to the four tabs that own a view. */
  readonly search: string
  /** The unknown route's own pathname, when the route was not a market URL at all. */
  readonly pathname: string | null
}

/**
 * The tab panel: one of the five live tabs, or the not-found panel.
 *
 * A `market` route with an id the payload does not hold is *not* a crash and not a redirect: the
 * rail is still there, so the reader can see which market they meant. An `unknown` pathname gets
 * the same panel, naming the path it was asked for.
 *
 * A `switch` rather than a table from `TabId` to component, because the five props are **not**
 * uniform: `DataQualityTab` reads `market.health` and `market.flags` off the row it is given and
 * requests nothing (plan D6), so it declares no `search` at all — and `noUnusedParameters` plus
 * `verbatimModuleSyntax` make that a compile error rather than a warning if this function forwards
 * one anyway. A tuple of components would have to widen every tab's props to a common shape to
 * express that, which is exactly the prop an unused `search` would be. The shape mirrors
 * `router.ts`'s `pathOf`: one `return` per case, so `noFallthroughCasesInSwitch` is satisfied and
 * the compiler is what proves every tab is routed.
 */
function TabBody({ market, tab, search, pathname }: TabBodyProps) {
  if (market === null) {
    return (
      <p role="alert" style={alertStyle}>
        {notFoundMessage(pathname ?? window.location.pathname)}
      </p>
    )
  }
  if (pathname !== null) {
    return (
      <p role="alert" style={alertStyle}>
        {notFoundMessage(pathname)}
      </p>
    )
  }
  switch (tab) {
    case 'overview':
      return <OverviewTab market={market} search={search} />
    case 'peaks':
      return <PeaksTab market={market} search={search} />
    case 'statistics':
      return <StatisticsTab market={market} search={search} />
    case 'backtest':
      return <BacktestTab market={market} search={search} />
    case 'data-quality':
      // No `search`: this tab owns no view, reads no query string and must not strip one — the
      // `replace` a chart tab writes and a return to it restores is that tab's business.
      return <DataQualityTab market={market} />
  }
}

// A named `grid-area`-based layout, so the order of the DOM (header, rail, main, footer) is the
// reading order of the page and the visual order is the grid's business.
const shellStyle: CSSProperties = {
  display: 'grid',
  gridTemplateAreas: '"header header" "rail main" "footer footer"',
  gridTemplateColumns: 'minmax(16rem, 20rem) 1fr',
  gridTemplateRows: 'auto 1fr auto',
  minHeight: '100dvh',
  background: 'var(--color-surface-canvas)',
  color: 'var(--color-text-primary)',
}

const headerStyle: CSSProperties = {
  gridArea: 'header',
  display: 'flex',
  alignItems: 'baseline',
  gap: 'var(--space-3)',
  flexWrap: 'wrap',
  padding: 'var(--space-3) var(--space-4)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  background: 'var(--color-surface-raised)',
}

const titleStyle: CSSProperties = {
  margin: 0,
  fontSize: 'var(--font-size-lg)',
  letterSpacing: 'var(--font-tracking-tight)',
}

const subtitleStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
}

const mainStyle: CSSProperties = {
  gridArea: 'main',
  minWidth: 0,
  padding: 'var(--space-4)',
  overflowY: 'auto',
}

const footerStyle: CSSProperties = {
  gridArea: 'footer',
  padding: 'var(--space-2) var(--space-4)',
  borderBlockStart: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
}

const noteStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
}

const alertStyle: CSSProperties = {
  maxWidth: '48rem',
  padding: 'var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-state-negative)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-primary)',
}
