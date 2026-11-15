// The freshness panel: how old the stored data is, and what the process thinks of it.
//
// It renders `GET /api/health` — the one route that carries `as_of`, staleness, the two counts, the
// offline verdict and whether a refresh is in flight — and it is deliberately a **pure presenter**.
// The fetch lives in `Shell.tsx`'s `useHealth()`, beside `useMarkets()`, for two reasons:
//
//   1. A component that tested its own fetch would need a stub to say anything, and the four payload
//      conditions worth proving (fresh, stale-with-a-count, nothing-landed, in-progress) are
//      *constructed* states rather than recorded ones. Plain props make `HealthPanel.test.tsx` a
//      component test, and `client.test.ts` the only place that pins a recording.
//   2. Milestone 4 re-reads health after a refresh run closes by calling the hook's `reload`, not by
//      reaching into a child. A panel that owned its read would either grow a refresh prop it does
//      not otherwise need, or duplicate the generation guard the hook already has.
//
// **Three decisions about the markup are load-bearing, and the first two are not cosmetic:**
//
// * **The loading state renders nothing at all** — not a `role="status"` skeleton. `Shell.test.tsx`
//   calls `screen.getByRole('status')` unscoped and singular twice, and both of those cases render
//   this header. A second live region in the header would make them fail with "found multiple
//   elements", which reads as a duplicate-element bug three milestones away from its cause. There is
//   already a `role="status"` saying "Loading markets…" in the pane; a second one would also be a
//   worse screen-reader experience than one.
// * **The failed state is not `role="alert"`.** Three unscoped `queryByRole('alert')`-absent
//   assertions exist in `Shell.test.tsx`, and a freshness note failing to load is not an app-level
//   alarm — the markets read failing is, and that one is already an alert. So a failure is a passive
//   sentence in the labelled section, carrying the API's own `message` verbatim.
// * **No `h2`/`h3`.** The section is labelled by `aria-label` instead, so `Shell.test.tsx`'s heading
//   queries keep the multiplicity they already assert.
//
// **The panel renders the server's verdict and never recomputes it.** `stale`/`stale_series` were
// decided by ingest against its own clock (see `api/types.ts`'s `HealthResponse` note), so there is
// no "N days old" arithmetic here: against the committed bundle's 2026-11 dates such a count would
// be a fabrication, and it would be a second implementation of a rule the ingest layer owns. The
// date is rendered as a date; the staleness is rendered as the server's sentence.
//
// Every string a reader has to trust is an exported constant, so the tests assert this component's
// own words rather than a copy of them — the pattern `ROLLING_CAPTION` and `NEVER_LANDED_NOTE` set.

import type { CSSProperties } from 'react'

import type { HealthResponse } from '../api/types'
import { Explain } from '../components/Explain'
import { humanDate } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'

/** The panel's accessible name. The one handle a test or a screen reader has on the region. */
export const HEALTH_PANEL_LABEL = 'Data freshness'

/** The date line's prefix: `Data as of 11 Nov 2026`. */
export const AS_OF_PREFIX = 'Data as of'

/**
 * Said under the dash when nothing has ever been stored.
 *
 * Both are needed: the em-dash is the honest glyph (`humanDate(null)` prints it, the same way every
 * other formatter here spells "not measurable"), and this sentence is the honest *fact* — a dash
 * alone could be read as "unknown to this screen" rather than "nothing has landed".
 */
export const NOTHING_STORED =
  'No observation has ever been stored, so there is no data date to report. A refresh is what would give one.'

/** What the process says about data it cannot fetch, so the state is text and not colour alone. */
export const OFFLINE_MARKER = 'Offline'

/** The sentence beside the Offline marker: what the state means, rather than only that it holds. */
export const OFFLINE_NOTE =
  'This process fetches nothing, so what is stored is only what was already ingested from the bundle.'

/** Shown while a run is in flight. The run's own rows are milestone 4's business, not this panel's. */
export const REFRESH_RUNNING_NOTE =
  'A refresh is running now. The date and the counts above will change when it finishes.'

/** Prefixed to the API's sentence when the health read failed — a report, not an alarm. */
export const UNAVAILABLE_PREFIX = 'The freshness report could not be read:'

/**
 * `<n> of <m> series are behind` — the staleness line, rendered only when the server says `stale`.
 *
 * `m` is `series.length` (every registry row, landed or not) and `n` is the server's own
 * `stale_series`, so the two halves of the sentence come from the same payload rather than from a
 * count this component invented. "series" is its own plural, so no branch is needed here.
 */
export function behindSentence(staleSeries: number, totalSeries: number): string {
  return `${staleSeries} of ${totalSeries} series are behind`
}

/**
 * `<n> series has|have never loaded` — the unlanded line, rendered only when the count is positive.
 *
 * Pluralised inline rather than through a shared helper, because `format/numbers.ts` has no
 * `pluralise` and `LeftRail.healthLabel` does the same thing at its own call site. One count with
 * two spellings is cheaper than a new export whose only caller would be this file.
 */
export function neverLoadedSentence(count: number): string {
  return `${count} series ${count === 1 ? 'has' : 'have'} never loaded`
}

/**
 * The three states `useHealth` has, in the same shape `useMarkets` uses.
 *
 * Declared here rather than in `Shell.tsx` so the panel's props and the hook's return type are one
 * type: a state the hook cannot produce is unrepresentable, and the compiler — not a test — is what
 * says so.
 */
export type HealthState =
  | { readonly status: 'loading' }
  | { readonly status: 'failed'; readonly message: string }
  | { readonly status: 'ready'; readonly health: HealthResponse }

export interface HealthPanelProps {
  readonly state: HealthState
  /** The app's one glossary callback, so both "?" popovers reach the glossary page. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * What the browser knows about the store's freshness, in one labelled region.
 *
 * Returns `null` while loading — see the file's third decision under "load-bearing". A caller must
 * therefore not rely on the panel for the loading state's markup; the pane's own live region is it.
 */
export function HealthPanel({ state, onGlossary }: HealthPanelProps) {
  if (state.status === 'loading') return null

  if (state.status === 'failed') {
    // Passive, and the server's sentence verbatim: a paraphrase would lose which failure it was
    // (a 404 for an unknown route reads very differently from a refused connection).
    return (
      <section aria-label={HEALTH_PANEL_LABEL} style={panelStyle}>
        <p style={noteStyle}>
          {UNAVAILABLE_PREFIX} {state.message}
        </p>
      </section>
    )
  }

  const health = state.health
  return (
    <section aria-label={HEALTH_PANEL_LABEL} style={panelStyle}>
      <p style={noteStyle}>
        {AS_OF_PREFIX} {humanDate(health.as_of)}
      </p>
      {health.as_of === null && <p style={noteStyle}>{NOTHING_STORED}</p>}

      {health.stale && (
        <div style={warningStyle}>
          <span>{behindSentence(health.stale_series, health.series.length)}</span>
          <Explain id="flag:stale" onGlossary={onGlossary} />
        </div>
      )}

      {health.unlanded_series > 0 && (
        <div style={warningStyle}>
          <span>{neverLoadedSentence(health.unlanded_series)}</span>
          <Explain id="flag:unverified" onGlossary={onGlossary} />
        </div>
      )}

      {health.offline && (
        <p style={noteStyle}>
          <span style={offlineBadgeStyle}>{OFFLINE_MARKER}</span> {OFFLINE_NOTE}
        </p>
      )}

      {health.refresh_in_progress && <p style={noteStyle}>{REFRESH_RUNNING_NOTE}</p>}
    </section>
  )
}

// Inline styles reading `index.css`'s custom properties, the house pattern `Explain` and the tabs
// follow: jsdom ignores the values, so no test depends on layout and no stylesheet is edited here.
const panelStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  minWidth: '16rem',
  padding: 'var(--space-1) var(--space-2)',
  borderInlineStart: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
}

const noteStyle: CSSProperties = {
  margin: 0,
}

// Staleness and unlanded counts are the two lines worth looking at, so they are marked by weight as
// well as by the "?" beside them — never by colour alone (`TabStrip` and `LeftRail`'s rule).
const warningStyle: CSSProperties = {
  margin: 0,
  display: 'flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
  fontWeight: 'var(--font-weight-semibold)',
  color: 'var(--color-text-primary)',
}

const offlineBadgeStyle: CSSProperties = {
  padding: '0 var(--space-1)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-semibold)',
  textTransform: 'uppercase',
  letterSpacing: 'var(--font-tracking-tight)',
}
