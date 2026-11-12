// The five-tab strip: one row of links above the market's content.
//
// Two markup decisions, both deliberate:
//
// 1. **`nav` + `aria-current`, not `role="tablist"`/`role="tab"`.** The ARIA tabs pattern obliges a
//    `tabpanel` relationship and arrow-key navigation between tabs, and these are real URLs that
//    reload the shell (`test_static.py` pins `/markets/btc/overview` as a served page). Using the
//    tabs roles without the keyboard model would describe a widget this is not; a labelled `nav`
//    with `aria-current="page"` describes exactly what it is — a set of links to pages.
//
// 2. **Each tab keeps the current query string.** Milestone 8 writes the whole `ViewState` into the
//    URL, so a reader comparing two windows who clicks Statistics must not silently get the default
//    window back. The `search` prop is forwarded verbatim, and `router.ts` is the only place it is
//    spelled.
//
// The labels come from `TAB_LABELS` rather than from a literal here, so the strip, the placeholder
// copy and the router cannot disagree about what a tab is called.

import type { CSSProperties } from 'react'

import { href, isPlainLeftClick, navigate, TAB_LABELS, TABS, type TabId } from './router'

export interface TabStripProps {
  readonly marketId: string
  readonly current: TabId
  /** The query string to carry across tabs (`''` or `?...`). */
  readonly search?: string
}

export function TabStrip({ marketId, current, search = '' }: TabStripProps) {
  return (
    <nav aria-label="Market tabs" style={stripStyle}>
      <ul style={listStyle}>
        {TABS.map((tab) => {
          const selected = tab === current
          const target = href(marketId, tab, search)
          return (
            <li key={tab}>
              <a
                href={target}
                aria-current={selected ? 'page' : undefined}
                onClick={(event) => {
                  if (!isPlainLeftClick(event)) return
                  event.preventDefault()
                  navigate(target)
                }}
                style={selected ? selectedTabStyle : tabStyle}
              >
                {TAB_LABELS[tab]}
              </a>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}

const stripStyle: CSSProperties = {
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  marginBlockEnd: 'var(--space-4)',
}

const listStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-1)',
  margin: 0,
  padding: 0,
  listStyle: 'none',
}

const tabStyle: CSSProperties = {
  display: 'inline-block',
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEndWidth: 'var(--border-width-thick)',
  borderBlockEndStyle: 'solid',
  borderBlockEndColor: 'transparent',
  color: 'var(--color-text-secondary)',
  textDecoration: 'none',
  fontSize: 'var(--font-size-base)',
}

// The current tab is marked by colour *and* by a rule under it, so the state is not carried by
// colour alone (WCAG 1.4.1). Every border longhand is spelled out in both styles rather than mixing
// the `borderBlockEnd` shorthand with `borderBlockEndColor`: React warns about that mix, and the
// warning is genuine — the shorthand resets the colour on a re-render.
const selectedTabStyle: CSSProperties = {
  ...tabStyle,
  borderBlockEndColor: 'var(--color-state-info)',
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-semibold)',
}
