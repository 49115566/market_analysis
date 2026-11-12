// Overview, live: what the market row already knows, before any chart exists.
//
// This tab is the milestone-6 half of a file milestone 8 fills. Milestone 8 gives it the chart, the
// eleven-control bar and its own series/stats/episodes fetches; here it states the one thing the
// shell can already say without a second request — the registry's own record of the market.
//
// Everything on the page comes from the `MarketRow` the shell fetched for the rail, so:
//
//   * **no request**, which means no loading state, no refusal panel and no way for this tab to be
//     the reason a deep link is slow;
//   * **no invented numbers**, because there is nothing here a person could mistake for an
//     analysis: a name, a class, the curated `note` (per-market prose already on the wire), and the
//     two caveats that a first-time reader needs — a context series and a yield cannot be analysed
//     as a price;
//   * **an explicit sentence about what is missing**, so "Overview" being live does not read as
//     "the chart is broken".
//
// The 409 panel for `tnx` is deliberately *not* here: it belongs to the screen that requests an
// analysis, and building it here would put phase 8's work in this milestone and this milestone's
// work in phase 8.

import type { CSSProperties } from 'react'

import type { MarketRow } from '../api/types'
import { humanDate } from '../format/numbers'
import { humaniseAssetClass } from '../shell/LeftRail'

export interface OverviewTabProps {
  readonly market: MarketRow
}

/**
 * The caveat a market's own record implies, or `null` when it implies none.
 *
 * Two facts, stated in one line each rather than folded into a footnote: `is_context` marks a series
 * that is in the rail to be *compared against* rather than bought, and `measure: 'yield'` marks one
 * whose analysis routes all answer 409. Both are properties of the registry entry, not of this
 * milestone's rendering, so they are read off the row.
 */
export function caveatFor(market: MarketRow): string | null {
  if (market.measure === 'yield') {
    return 'This is a yield, not a price: drawdown, return and volatility are not defined on it, so the analysis tabs will refuse it rather than guess.'
  }
  if (market.is_context) {
    return 'This is a context series: it is here to be compared against, not as something to own.'
  }
  return null
}

export function OverviewTab({ market }: OverviewTabProps) {
  const caveat = caveatFor(market)
  const last = market.health?.last ?? null

  return (
    <section aria-labelledby="overview-heading">
      <h2 id="overview-heading" style={headingStyle}>
        {market.name}
      </h2>
      <p style={classStyle}>
        {humaniseAssetClass(market.asset_class)} · {market.currency}
        {last === null ? '' : ` · data to ${humanDate(last)}`}
      </p>
      <p style={noteStyle}>{market.note}</p>
      {caveat !== null && (
        <p role="note" style={caveatStyle}>
          {caveat}
        </p>
      )}
      <p role="status" style={pendingStyle}>
        The chart and the control bar that drive it arrive in this phase's final milestone; the
        statistics, episodes and backtest live on the other tabs.
      </p>
    </section>
  )
}

const headingStyle: CSSProperties = {
  fontSize: 'var(--font-size-xl)',
  marginBlockEnd: 'var(--space-1)',
}

const classStyle: CSSProperties = {
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
  marginBlockEnd: 'var(--space-3)',
}

const noteStyle: CSSProperties = {
  maxWidth: '48rem',
  color: 'var(--color-text-secondary)',
  lineHeight: 'var(--font-line-height-snug)',
}

const caveatStyle: CSSProperties = {
  maxWidth: '48rem',
  padding: 'var(--space-2) var(--space-3)',
  borderInlineStart: 'var(--border-width-thick) solid var(--color-state-warning)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const pendingStyle: CSSProperties = {
  maxWidth: '48rem',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
}
