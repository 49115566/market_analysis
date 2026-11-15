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
//   2. **The route.** `useRoute()` gives one of four shapes; the five rules below are what make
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
//        * `page` (`/settings`, `/glossary`, `/compare`) → that page, inside the frame and **outside**
//          the market-tab frame: the rail stays because it is the app's navigation, and `TabStrip`
//          does not render because tabs are a per-market control (plan D9). The branch comes **first**
//          in `main`, before the loading/failed/ready states, because `/settings` is exactly where a
//          reader goes when the markets read is broken — and `marketId` is null on a page route, so
//          no rail row is current and the `/` redirect effect is already inert.
//        * `unknown` → the not-found panel too, naming the path.
//
//   3. **The layout.** A CSS grid via inline styles, the house pattern established by
//      `components/Explain.tsx` and the reason `index.css` is unchanged apart from the one-line
//      `body` padding it asks for. Inline `style` reading `var(--…)` keeps jsdom's (absent) layout
//      out of the tests: nothing here asserts geometry, and the phase acceptance run is what proves
//      the grid looks right.
//
// The header keeps the `h1` the original bare `App` had (plan R10) and the footer keeps the
// not-advice sentence **verbatim**, because it is the description's framing rule and not decoration.

import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'

import { health, markets } from '../api/client'
import { DEFAULT_VIEW, type MarketRow } from '../api/types'
import { AddMarketPanel } from '../screens/AddMarketPanel'
import { BacktestTab } from '../screens/BacktestTab'
import { ComparePage } from '../screens/ComparePage'
import { DataQualityTab } from '../screens/DataQualityTab'
import { GlossaryPage, glossaryHref } from '../screens/GlossaryPage'
import { OverviewTab } from '../screens/OverviewTab'
import { PeaksTab } from '../screens/PeaksTab'
import { RefreshPanel } from '../screens/RefreshPanel'
import { SettingsPage } from '../screens/SettingsPage'
import { StatisticsTab } from '../screens/StatisticsTab'
import type { ExplanationId } from '../glossary/model'
import { HealthPanel, type HealthState } from './HealthPanel'
import { LeftRail } from './LeftRail'
import { TabStrip } from './TabStrip'
import {
  PAGES,
  PAGE_LABELS,
  firstMarketHref,
  isPlainLeftClick,
  navigate,
  pageHref,
  useRoute,
  type PageId,
  type TabId,
} from './router'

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

/** The markets payload, and the one way to ask for it again after a market is added. */
interface MarketsRead {
  readonly state: MarketsState
  readonly reload: () => void
}

/** The health payload, and the one way to ask for it again after a refresh run closes. */
interface HealthRead {
  readonly state: HealthState
  readonly reload: () => void
}

/**
 * One fetch on mount, and one per `reload`; the rail and every tab read from the result.
 *
 * `reload` exists because adding a market must show it in the rail (milestone 10). The mount fetch
 * and a reload's fetch can be in flight at once — a reload during the first read is reachable — and
 * a per-effect `ignore` flag cannot order two of them, so a **generation counter** does: each
 * request carries the generation it was started in and only the newest one is allowed to set state.
 * That is what stops a slow mount answer clobbering the rows a reload already delivered.
 */
function useMarkets(): MarketsRead {
  const [state, setState] = useState<MarketsState>({ status: 'loading' })
  const [generation, setGeneration] = useState(0)
  // The newest generation that has been started, so a reply from an older one is droppable even
  // before React has re-run the effect.
  const started = useRef(0)

  useEffect(() => {
    const mine = generation
    started.current = Math.max(started.current, mine)
    let ignore = false
    void markets(DEFAULT_VIEW).then((result) => {
      if (ignore || mine !== started.current) return
      setState(
        result.ok
          ? { status: 'ready', rows: result.data.markets }
          : { status: 'failed', message: result.error.message },
      )
    })
    return () => {
      ignore = true
    }
  }, [generation])

  const reload = useCallback(() => {
    setGeneration((previous) => previous + 1)
  }, [])

  return { state, reload }
}

/**
 * The freshness report, fetched once on mount and again per `reload`.
 *
 * Deliberately the same shape as `useMarkets`, generation counter included, rather than a second
 * pattern: milestone 4's re-read after a refresh run closes races the mount read exactly as
 * `useMarkets.reload` does today, and a per-effect `ignore` flag alone cannot order two replies. One
 * difference is stated rather than shared: the failure here is **not** an app-level alert, so the
 * state carries the API's sentence and `HealthPanel` renders it passively.
 *
 * No refresh is triggered from this hook — `refresh_in_progress` is displayed here and the control
 * that sets it is milestone 4's.
 */
function useHealth(): HealthRead {
  const [state, setState] = useState<HealthState>({ status: 'loading' })
  const [generation, setGeneration] = useState(0)
  const started = useRef(0)

  useEffect(() => {
    const mine = generation
    started.current = Math.max(started.current, mine)
    let ignore = false
    void health().then((result) => {
      if (ignore || mine !== started.current) return
      setState(
        result.ok
          ? { status: 'ready', health: result.data }
          : { status: 'failed', message: result.error.message },
      )
    })
    return () => {
      ignore = true
    }
  }, [generation])

  const reload = useCallback(() => {
    setGeneration((previous) => previous + 1)
  }, [])

  return { state, reload }
}

export function Shell() {
  const route = useRoute()
  const marketsRead = useMarkets()
  const healthRead = useHealth()
  const marketsState = marketsRead.state
  const rows = marketsState.status === 'ready' ? marketsState.rows : []
  // Whether the add-market panel is open. Local state, not a route: the panel is a control on the
  // page being read, and closing it must leave the reader exactly where they were (`Shell.test.tsx`
  // asserts the pane is restored).
  const [addOpen, setAddOpen] = useState(false)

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

  // The one real glossary callback. Every tab passes it to every `Explain`, so "Open in glossary"
  // and each `seeAlso` cross-reference navigate to the page and its anchor. `navigate` is the app's
  // only writer of the address bar (router.ts rule 4), and `glossaryHref` the only place that spells
  // a fragment, so neither the tabs nor this component retypes a URL.
  const onGlossary = useCallback((id: ExplanationId) => {
    navigate(glossaryHref(id))
  }, [])

  // One refresh run closing invalidates two reads: the rail's dots and badges (flags the run
  // recorded) and the freshness panel's date and counts. The two reloads are taken out of their
  // read objects as locals first, because they are the stable `useCallback`s this needs: depending on
  // `marketsRead` itself would rebuild the callback on every state change, and the panel's settle
  // effect depends on this identity.
  const reloadMarkets = marketsRead.reload
  const reloadHealth = healthRead.reload
  const onRefreshSettled = useCallback(() => {
    reloadMarkets()
    reloadHealth()
  }, [reloadMarkets, reloadHealth])

  return (
    <div style={shellStyle}>
      <header style={headerStyle}>
        <h1 style={titleStyle}>Market Analysis</h1>
        <p style={subtitleStyle}>{SUBTITLE}</p>
        {/* Between the subtitle and `PageNav` on purpose: `PageNav`'s `marginInlineStart: 'auto'`
            keeps the page links at the right edge, so the panel sits beside the subtitle in both DOM
            and visual order rather than being pushed past the links. It renders above every route
            branch, which is what makes it present on `/settings` too — the page a reader goes to
            when the markets read itself is broken. */}
        <HealthPanel state={healthRead.state} onGlossary={onGlossary} />
        {/* Beside the freshness panel, and above every route branch, so a run started on one tab is
            visible on the next. Its idle state renders no live region — `Shell.test.tsx` asserts the
            `status` and `alert` roles unscoped and singular, and both cases render this header. */}
        <RefreshPanel
          health={healthRead.state}
          onSettled={onRefreshSettled}
          onGlossary={onGlossary}
        />
        <PageNav current={route.kind === 'page' ? route.page : null} />
      </header>

      <LeftRail
        markets={rows}
        currentMarketId={marketId}
        search={search}
        tab={tab}
        onAddMarket={() => setAddOpen(true)}
      />

      <main style={mainStyle}>
        {/* Rendered only while open: `Shell.test.tsx`'s pane queries are unscoped and expect one
            `h2` and one `role="status"` at a time, so a panel that was merely hidden would break
            tests three milestones old — and an always-mounted panel would poll a run nobody asked
            for. */}
        {addOpen && (
          <AddMarketPanel
            onAdded={marketsRead.reload}
            onClose={() => setAddOpen(false)}
            onGlossary={onGlossary}
          />
        )}
        {route.kind === 'page' ? (
          <PagePane page={route.page} search={route.search} onGlossary={onGlossary} />
        ) : (
          <>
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
                  onGlossary={onGlossary}
                />
              </>
            )}
          </>
        )}
      </main>

      <footer style={footerStyle}>{NOT_ADVICE}</footer>
    </div>
  )
}

/**
 * The header's three links to the top-level pages.
 *
 * A `nav` with `aria-label="Pages"`, not a fourth item in the rail: the rail is the market list and
 * these are not markets. The name is distinct from `Markets` and `Market tabs` on purpose — the
 * tests scope their queries by it, so a second landmark with a third name is what keeps them honest.
 *
 * `aria-current` marks the page being read, the same spelling `TabStrip` and `LeftRail` use. The
 * links are ordinary anchors with a real `href` and only take the click over for a plain left click,
 * so a middle click or a modifier still opens a new tab at the right URL.
 */
function PageNav({ current }: { readonly current: PageId | null }) {
  return (
    <nav aria-label="Pages" style={pageNavStyle}>
      <ul style={pageNavListStyle}>
        {PAGES.map((page) => {
          const selected = page === current
          const target = pageHref(page)
          return (
            <li key={page}>
              <a
                href={target}
                aria-current={selected ? 'page' : undefined}
                onClick={(event) => {
                  if (!isPlainLeftClick(event)) return
                  event.preventDefault()
                  navigate(target)
                }}
                style={selected ? selectedPageStyle : pageStyle}
              >
                {PAGE_LABELS[page]}
              </a>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}

/**
 * The three top-level pages, one per `PageId`.
 *
 * A `switch` rather than a table, for the reason `TabBody`'s docstring gives: one `return` per case
 * satisfies `noFallthroughCasesInSwitch`, and the compiler — not a test — is what proves every page
 * in `PAGES` is routed.
 *
 * Since milestone 9 `compare` reads the query string: its view and its market list live there, so the
 * page owns both and mirrors them back through `pageHref`. `search` is passed to that page **only** —
 * `SettingsPage` and `GlossaryPage` still take no props, and forwarding one anyway would be a
 * `noUnusedParameters` compile error under this tsconfig, which is the guard milestone 6's comment
 * named. `onGlossary` goes the same way and for the same reason: so no explanation on this page
 * carries a dead link.
 */
function PagePane({
  page,
  search,
  onGlossary,
}: {
  readonly page: PageId
  /** The page route's query string (`''` or `?…`), which only `compare` reads. */
  readonly search: string
  readonly onGlossary: (id: ExplanationId) => void
}) {
  switch (page) {
    case 'settings':
      return <SettingsPage />
    case 'glossary':
      return <GlossaryPage />
    case 'compare':
      return <ComparePage search={search} onGlossary={onGlossary} />
  }
}

interface TabBodyProps {
  readonly market: MarketRow | null
  readonly tab: TabId
  /** The route's query string, forwarded to the four tabs that own a view. */
  readonly search: string
  /** The unknown route's own pathname, when the route was not a market URL at all. */
  readonly pathname: string | null
  /** The app's one glossary callback, forwarded to every tab so no "?" carries a dead link. */
  readonly onGlossary: (id: ExplanationId) => void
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
function TabBody({ market, tab, search, pathname, onGlossary }: TabBodyProps) {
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
      return <OverviewTab market={market} search={search} onGlossary={onGlossary} />
    case 'peaks':
      return <PeaksTab market={market} search={search} onGlossary={onGlossary} />
    case 'statistics':
      return <StatisticsTab market={market} search={search} onGlossary={onGlossary} />
    case 'backtest':
      return <BacktestTab market={market} search={search} onGlossary={onGlossary} />
    case 'data-quality':
      // No `search`: this tab owns no view, reads no query string and must not strip one — the
      // `replace` a chart tab writes and a return to it restores is that tab's business. It does
      // take `onGlossary`, because its flag table carries the only `flag:` popovers in the app.
      return <DataQualityTab market={market} onGlossary={onGlossary} />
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

// The page links sit at the end of the header's baseline-aligned row. `marginInlineStart: 'auto'`
// is what pushes them there without a second flex container.
const pageNavStyle: CSSProperties = {
  marginInlineStart: 'auto',
}

const pageNavListStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-1)',
  margin: 0,
  padding: 0,
  listStyle: 'none',
}

const pageStyle: CSSProperties = {
  display: 'inline-block',
  padding: 'var(--space-1) var(--space-2)',
  borderRadius: 'var(--radius-sm)',
  color: 'var(--color-text-secondary)',
  textDecoration: 'none',
  fontSize: 'var(--font-size-sm)',
}

// The current page is marked by colour *and* weight, the same "not colour alone" rule `TabStrip`
// follows. Both styles spell every property out rather than spreading a partial map.
const selectedPageStyle: CSSProperties = {
  ...pageStyle,
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-semibold)',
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
