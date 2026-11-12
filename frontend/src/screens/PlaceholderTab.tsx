// The four tabs phase 7 owns, named and honest about it.
//
// A placeholder in a dashboard has to do one thing well: say what will be here, so a reader can
// tell "not built yet" from "broken" and from "empty". So each of the four carries a sentence
// saying which question it answers and what it will hold — the episode table and peak list, the
// full 18-statistic block, both backtest modes with their assumptions, and the source, range, gaps,
// freshness and flags — plus one line saying which phase builds it.
//
// What it deliberately does not do: render a demo chart, a greyed-out table or a fake number. A
// skeleton that looks populated is the one state a reader cannot distinguish from real data, and
// §6.2's transcript is checked by hand against a running app.
//
// The copy is a total `Record` over the four non-Overview tabs rather than a default string, so a
// sixth tab added to `router.ts` without a sentence is a compile error here — the same totality
// habit as `FLAG_SEVERITY` and `STATISTICS`.

import type { CSSProperties } from 'react'

import { TAB_LABELS, type TabId } from '../shell/router'

/** The four tabs this milestone hands to phase 7, with the question each one will answer. */
export type PlaceholderTabId = Exclude<TabId, 'overview'>

/**
 * One honest sentence per tab: what it will hold, and which phase owns it.
 *
 * Written as whole sentences rather than noun phrases because the note is read by a person deciding
 * whether the app is finished, and "Episode table" does not answer that.
 */
export const PLACEHOLDERS: Readonly<Record<PlaceholderTabId, string>> = {
  peaks:
    'This tab will hold the crash-episode table — every peak, trough and recovery the selected crash definition finds, with each row able to zoom the chart to its span — and the list of all-time and rolling peaks. Phase 7 builds it.',
  statistics:
    'This tab will hold the full block of 18 statistics for the current window and view, each with its unit, its comparison with the long-run picture, and a "?" explaining what it does and does not tell you. Phase 7 builds it.',
  backtest:
    'This tab will hold both backtest modes, monthly buying and a lump sum, with the terms they ran on — fees, slippage, tax and the cash return — stated beside the result rather than assumed. Phase 7 builds it.',
  'data-quality':
    'This tab will hold the stored record itself: the source, the first and last observation, the gaps, the freshness of the last refresh, and every data-quality flag with its explanation. Phase 7 builds it.',
}

export interface PlaceholderTabProps {
  readonly tab: PlaceholderTabId
}

/**
 * What a tab that has not been built shows: its name, and the sentence saying so.
 *
 * `role="status"` on the note rather than on the heading: a live region announces its own content
 * when it appears, and the note is the part a reader needs read out when they switch tabs.
 */
export function PlaceholderTab({ tab }: PlaceholderTabProps) {
  return (
    <section aria-labelledby={`tab-${tab}-heading`}>
      <h2 id={`tab-${tab}-heading`} style={headingStyle}>
        {TAB_LABELS[tab]}
      </h2>
      <p role="status" style={noteStyle}>
        {PLACEHOLDERS[tab]}
      </p>
    </section>
  )
}

const headingStyle: CSSProperties = {
  fontSize: 'var(--font-size-lg)',
  marginBlockEnd: 'var(--space-2)',
}

const noteStyle: CSSProperties = {
  maxWidth: '48rem',
  color: 'var(--color-text-secondary)',
  lineHeight: 'var(--font-line-height-snug)',
}
