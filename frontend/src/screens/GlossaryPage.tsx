// The glossary page: one top-level route, outside the market-tab frame (plan D9).
//
// This milestone gives the page its place in the app — the route, the header link, the rail kept and
// no tab strip — and this file only what that place has to stand on: a heading and one sentence
// saying what the page is for. The 70 entries, their seven families and the `#<id>` anchors are
// milestone 7's, which is why nothing here fetches, reads `window.location.hash`, or threads an
// `onGlossary` callback.
//
// Two house conventions it does follow, both because the alternative is a test that asserts a copy of
// the component's words:
//
//   * the heading and the intro are **exported constants**, the way `RECORD_LABEL` and `NOT_STORED`
//     are, so `Shell.test.tsx` can assert what the page actually renders;
//   * the not-advice sentence is **not** repeated here. It belongs to the shell's footer, which
//     renders on every route, and a second copy would be the drift `FRAMING`'s docstring warns about.
//
// No "coming soon" note: milestones 7–9 fill these three pages, and a placeholder sentence would have
// to be deleted by each of them. An intro-only page is honest — it says what the page will hold
// without promising a feature it cannot yet show.

import type { CSSProperties } from 'react'

/** The page's heading, spelled once: the header link and the `h2` share this label. */
export const GLOSSARY_HEADING = 'Glossary'

/** What the page is for, in one sentence, until milestone 7 fills it. */
export const GLOSSARY_INTRO =
  'Every statistic, flag, band, control and backtest field this dashboard shows, explained in the same words the “?” popovers use — so a first-time reader can understand a screen unaided.'

export function GlossaryPage() {
  return (
    <section style={pageStyle}>
      <h2 style={headingStyle}>{GLOSSARY_HEADING}</h2>
      <p style={introStyle}>{GLOSSARY_INTRO}</p>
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
