// The settings page: one top-level route, outside the market-tab frame (plan D9).
//
// Milestone 6 gives the page its place and its heading; milestone 8 fills it with the six sections
// the description names (keys, the 21 thresholds, the backtest defaults, and the three read-only
// sections). So this file makes no request and holds no state — `client.ts`'s new PUT/DELETE writes
// belong to that milestone, not to this one.
//
// The same two conventions as `GlossaryPage`: the heading and the intro are exported constants so the
// shell's test asserts the component's own words, and the not-advice sentence stays in the shell's
// footer rather than being repeated per page.
//
// Worth stating because it is the reason this page exists at all (§2.3): two of the six sections are
// genuinely writable, one is a client gap this phase closes, and three are display-only with the file
// or environment variable that owns each named. A page that is honest about that is the goal; a page
// with an editable box and no route behind it would be worse than this one.

import type { CSSProperties } from 'react'

/** The page's heading, spelled once: the header link and the `h2` share this label. */
export const SETTINGS_HEADING = 'Settings'

/** What the page is for, in one sentence, until milestone 8 fills it. */
export const SETTINGS_INTRO =
  'API keys, the rule thresholds and the backtest defaults you can change, and the refresh policy, crash defaults and source priority shown with the file or variable that owns each.'

export function SettingsPage() {
  return (
    <section style={pageStyle}>
      <h2 style={headingStyle}>{SETTINGS_HEADING}</h2>
      <p style={introStyle}>{SETTINGS_INTRO}</p>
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
