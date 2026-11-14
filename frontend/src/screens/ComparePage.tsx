// The compare page: one top-level route, outside the market-tab frame (plan D9).
//
// Milestone 6 gives the page its place and its heading; milestone 9 fills it with the market picker,
// the overlay, the correlation table and the crash timeline — the description's "cheapest genuinely
// useful insight". So nothing here requests `/api/compare`, owns a picker or draws a chart.
//
// The route carries a query string (`router.ts`'s `page` member), which is this page's hook for that
// milestone: the view's own control bar writes there, and `pageHref('compare', search)` is already
// the one spelling of it, so milestone 9 does not have to touch the `Route` union to add one.
//
// The same two conventions as the other two pages: exported heading/intro constants, and the
// not-advice sentence left to the shell's footer.

import type { CSSProperties } from 'react'

/** The page's heading, spelled once: the header link and the `h2` share this label. */
export const COMPARE_HEADING = 'Compare'

/** What the page is for, in one sentence, until milestone 9 fills it. */
export const COMPARE_INTRO =
  'Two or more markets on one chart, the correlation between every pair over the chosen window, and their crash episodes on a shared timeline.'

export function ComparePage() {
  return (
    <section style={pageStyle}>
      <h2 style={headingStyle}>{COMPARE_HEADING}</h2>
      <p style={introStyle}>{COMPARE_INTRO}</p>
    </section>
  )
}

const pageStyle: CSSProperties = {
  maxWidth: '64rem',
}

const headingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-lg)',
  letterSpacing: 'var(--font-tracking-tight)',
}

const introStyle: CSSProperties = {
  marginBlockStart: 'var(--space-2)',
  marginBlockEnd: 0,
  color: 'var(--color-text-secondary)',
}
