// The crash timeline: every selected market's episodes on one shared axis.
//
// The description calls this "the cheapest genuinely useful insight" in the cross-market view: the
// S&P's 1929 and bitcoin's 2014 sit on the same axis, so a reader can see at once which markets were
// under water together and which were not. Presentational and pure — `ComparePage` fetches the
// payload; this file decides how a timeline is read.
//
// Six decisions belong here:
//
// 1. **A hand-built positioned bar, not a chart.** `shell/Sparkline.tsx` is the precedent: it needs no
//    ECharts instance, no second registered module and no second chart builder outside this
//    milestone's files, and its geometry is a pure function testable without layout. A timeline is the
//    same shape of problem — N rows of spans on one axis — so `timelineRows` below is the same kind of
//    pure geometry, and `ComparePage.test.tsx` asserts on it and on the DOM it produces.
//
// 2. **The bar is `aria-hidden`; the text carries the facts.** Each episode is a `<li>` whose text is
//    its own span and depth, so a screen reader gets the same story without a graphic it cannot read.
//    The bar restates that text for a sighted reader — an accessible name for it would be a second,
//    poorer description of the same episode.
//
// 3. **`timeline.start`/`end` are the axis, and an open episode runs to `end`.** The payload's axis is
//    the **union** of the markets' spans clipped to the window (`CrashTimelineOut`'s own docstring),
//    which is what lets 1929 sit beside 2014. An episode with `recovery_date: null` is still under
//    water at the end of the data, so its span runs to the axis end rather than ending anywhere else.
//
// 4. **The crash definition is its own phrase, and it is *not* `EpisodeDescription`'s.**
//    `crashDefinitionPhrase(null, null)` says "an unreported crash definition", which is the right
//    reading on a single-market tab where the payload states exactly one definition fired. Here
//    `crash_threshold: null` is the **normal** case and means "each market's own asset-class default"
//    — `compare.py` resolves it per series from `episodes_for` — so borrowing that sentence would
//    mislabel every default timeline. `timelineCrashPhrase` below is that distinction, and it is
//    exported so the test pins the words.
//
// 5. **The timeline's own `warnings` render verbatim.** They name every market whose span does not
//    cover the axis, which is what stops a timeline mixing 1927 and 2014 from implying the short
//    series was quietly complete. That is a different list from the matrix's overlap warnings — the
//    matrix inner-joins and the timeline deliberately does not (plan D6) — so both are shown, each
//    beside the thing it describes.
//
// 6. **`start === null` is an honest sentence, not an empty axis.** The payload says both bounds are
//    `null` exactly when no observation of any series falls inside the window, with `entries` empty,
//    so "nothing here" is distinguishable from "a one-day axis" — and this component says so in words
//    rather than drawing a ruler with no spans on it.
//
// Heading levels: each market's row heading is an `h4` under the section's `h3`, because the page's
// `h2` is the main pane's only one (`Shell.test.tsx` asks for it singularly).

import type { CSSProperties } from 'react'

import type { CrashTimelineOut, EpisodeOut, IsoDate, ViewState } from '../api/types'
import { humanDate, percent, ratio } from '../format/numbers'
import { formatStatistic } from '../format/statistics'

/** What the timeline says when no observation of any market falls inside the window. */
export const TIMELINE_EMPTY =
  'No observation of any selected market falls inside this window, so there is no shared axis to place a crash on. Widen the window above to see their episodes.'

/**
 * How the crash definition reads in a sentence *on this screen*.
 *
 * `crash_threshold: null` under `crash: 'percentage'` is not "unreported" here: `/compare` resolves
 * each market's own asset-class default through `episodes_for`, so one selection can genuinely hold
 * three different thresholds. Saying so is the whole point of a separate helper — see decision 4.
 */
export function timelineCrashPhrase(view: ViewState): string {
  if (view.crash === 'volatility') {
    return `${ratio(view.volatility_k, 1)} times each market’s own rolling volatility`
  }
  if (view.crash_threshold !== null) {
    return `a percentage fall of ${percent(view.crash_threshold, 0)}`
  }
  return 'each market’s own asset-class default percentage fall'
}

/** One episode's bar: its position on the shared axis, as percentages of that axis. */
export interface TimelineBar {
  /** A stable key for the row: the peak date is unique within one market's episodes. */
  readonly key: string
  /** Where the span starts, as a percentage of the axis: `0`–`100`. */
  readonly left: number
  /** How much of the axis the span covers: `0`–`100`, and never past the right edge. */
  readonly width: number
}

/** One market's row: its id and the bars its episodes produce on this axis. */
export interface TimelineRow {
  readonly seriesId: string
  readonly bars: readonly TimelineBar[]
}

/** `YYYY-MM-DD` as epoch milliseconds at UTC midnight, or `null` when it is not a date. */
function epochOf(date: string): number | null {
  const epoch = Date.parse(`${date}T00:00:00Z`)
  return Number.isNaN(epoch) ? null : epoch
}

/** Clamp a percentage into `[0, 100]`, so no bar can be positioned outside its axis. */
function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.min(100, Math.max(0, value))
}

/** An episode's span on the axis, or `null` when either end is unusable. */
function barFor(episode: EpisodeOut, from: number, to: number, span: number): TimelineBar | null {
  const peak = epochOf(episode.peak_date)
  if (peak === null) return null
  // An open episode runs to the axis end: it is still under water at the last observation.
  const recovery = episode.recovery_date === null ? to : epochOf(episode.recovery_date)
  if (recovery === null) return null

  const start = Math.min(peak, recovery)
  const finish = Math.max(peak, recovery)
  // A degenerate axis (one day) is the whole width rather than a division by zero: every bar the
  // axis can hold covers all of it, which is the honest reading of a one-day ruler.
  const left = span <= 0 ? 0 : clampPercent(((start - from) / span) * 100)
  const right = span <= 0 ? 100 : clampPercent(((finish - from) / span) * 100)
  return { key: episode.peak_date, left, width: Math.max(0, right - left) }
}

/**
 * The geometry of every market's episodes on the timeline's shared axis.
 *
 * Pure, so `ComparePage.test.tsx` asserts percentages rather than pixel positions — jsdom has no
 * layout, and a bar's *proportion* is the fact that matters. One row per **requested** market, in the
 * page's order, so a market with no episodes still gets its row and the reader can see the absence
 * rather than infer it from a missing heading.
 *
 * The guards, each with a defined effect:
 *
 * - `start`/`end` absent (no observation in the window) → every row present, every row empty;
 * - an unparseable date → that episode's bar is dropped, not plotted at `NaN`;
 * - an episode outside the axis → clamped, so a payload whose axis disagrees with an entry cannot
 *   draw a bar past the ruler;
 * - a one-day axis → a zero span, guarded so nothing divides by zero.
 */
export function timelineRows(
  timeline: CrashTimelineOut,
  markets: readonly string[],
): readonly TimelineRow[] {
  const fromEpoch = timeline.start === null ? null : epochOf(timeline.start)
  const toEpoch = timeline.end === null ? null : epochOf(timeline.end)
  const usable = fromEpoch !== null && toEpoch !== null && toEpoch >= fromEpoch
  const span = usable ? toEpoch - fromEpoch : 0

  const byMarket = new Map<string, TimelineBar[]>()
  for (const market of markets) byMarket.set(market, [])

  if (usable) {
    for (const entry of timeline.entries) {
      const bars = byMarket.get(entry.series_id)
      // An entry for a market the page did not ask for is dropped: the rows are the selection.
      if (bars === undefined) continue
      const bar = barFor(entry.episode, fromEpoch, toEpoch, span)
      if (bar !== null) bars.push(bar)
    }
  }

  return markets.map((seriesId) => ({ seriesId, bars: byMarket.get(seriesId) ?? [] }))
}

/** The episodes of one market, in the payload's order (which ascends by peak date). */
export function episodesOf(
  timeline: CrashTimelineOut,
  seriesId: string,
): readonly EpisodeOut[] {
  const episodes: EpisodeOut[] = []
  for (const entry of timeline.entries) {
    if (entry.series_id === seriesId) episodes.push(entry.episode)
  }
  return episodes
}

/** An episode's span in words: peak to recovery, or peak to the axis end while it is open. */
function spanPhrase(episode: EpisodeOut, axisEnd: IsoDate | null): string {
  const start = humanDate(episode.peak_date)
  if (episode.recovery_date !== null) return `${start} – ${humanDate(episode.recovery_date)}`
  return axisEnd === null ? `${start} – still open` : `${start} – still open at ${humanDate(axisEnd)}`
}

export interface CrashTimelineProps {
  readonly timeline: CrashTimelineOut
  /** The selection, in request order: one row per market, whether or not it has an episode. */
  readonly markets: readonly string[]
  /** A series id as the market's display name. */
  readonly nameFor: (seriesId: string) => string
  /** The view in force, so the caption can name the definition that produced these rows. */
  readonly view: ViewState
  readonly title?: string
}

/**
 * The timeline: one row per market, its episodes placed on the shared axis.
 *
 * The caption states both axis ends, because "1929 to 2026" and "2000 to 2026" are different claims
 * and the reader cannot tell which ruler is on screen by looking at the bars.
 */
export function CrashTimeline({
  timeline,
  markets,
  nameFor,
  view,
  title = 'Crash timeline',
}: CrashTimelineProps) {
  const headingId = 'compare-timeline-heading'
  const rows = timelineRows(timeline, markets)
  const empty = timeline.start === null || timeline.end === null

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} style={headingStyle}>
        {title}
      </h3>

      <p style={noteStyle}>
        Every selected market’s episodes under {timelineCrashPhrase(view)}, placed on one axis.
        {empty
          ? ''
          : ` The axis runs ${humanDate(timeline.start)} to ${humanDate(timeline.end)} — the union of the selected markets’ spans, not their overlap, so an episode in a market with a short history still sits where it happened.`}
      </p>

      {empty ? (
        <p role="status" style={noteStyle}>
          {TIMELINE_EMPTY}
        </p>
      ) : (
        <>{rows.map((row) => <MarketRow key={row.seriesId} row={row} timeline={timeline} nameFor={nameFor} />)}</>
      )}

      {timeline.warnings.length > 0 && (
        <ul aria-label="Timeline warnings" style={listStyle}>
          {timeline.warnings.map((warning) => (
            <li key={warning} style={warningStyle}>
              {warning}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** One market's row: its heading, its bars, and one line of text per episode. */
function MarketRow({
  row,
  timeline,
  nameFor,
}: {
  readonly row: TimelineRow
  readonly timeline: CrashTimelineOut
  readonly nameFor: (seriesId: string) => string
}) {
  const name = nameFor(row.seriesId)
  const episodes = episodesOf(timeline, row.seriesId)

  return (
    <section aria-labelledby={`compare-timeline-${row.seriesId}`} style={rowStyle}>
      <h4 id={`compare-timeline-${row.seriesId}`} style={rowHeadingStyle}>
        {name}
      </h4>
      {episodes.length === 0 ? (
        <p style={noteStyle}>
          No episode of this market meets that definition on the shared axis.
        </p>
      ) : (
        <>
          <div aria-hidden="true" style={trackStyle}>
            {row.bars.map((bar) => (
              <span key={bar.key} style={barStyle(bar)} />
            ))}
          </div>
          <ul style={episodeListStyle}>
            {episodes.map((episode) => (
              <li key={episode.peak_date} style={episodeStyle}>
                {spanPhrase(episode, timeline.end)} · {formatStatistic('deepest_drawdown', episode.depth)}
                {episode.recovered ? '' : ' · not yet recovered'}
                {` · ${formatStatistic('longest_underwater', episode.underwater_days)} under water`}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}

/** One bar's inline position: percentages of the track, plus a hairline minimum so a 3-day crash is
 * still visible on a hundred-year axis (the geometry stays the honest percentage; only the drawn
 * width is floored). */
function barStyle(bar: TimelineBar): CSSProperties {
  return {
    position: 'absolute',
    left: `${bar.left}%`,
    width: `${bar.width}%`,
    minWidth: '2px',
    top: 0,
    bottom: 0,
    borderRadius: 'var(--radius-sm)',
    background: 'var(--color-state-negative)',
  }
}

const headingStyle: CSSProperties = {
  fontSize: 'var(--font-size-md)',
  marginBlock: 'var(--space-5) var(--space-1)',
}

const noteStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const rowStyle: CSSProperties = {
  marginBlockStart: 'var(--space-3)',
}

const rowHeadingStyle: CSSProperties = {
  margin: 0,
  fontSize: 'var(--font-size-sm)',
  color: 'var(--color-text-secondary)',
}

const trackStyle: CSSProperties = {
  position: 'relative',
  height: '0.75rem',
  marginBlock: 'var(--space-1)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-panel)',
}

const episodeListStyle: CSSProperties = {
  margin: 0,
  paddingInlineStart: 'var(--space-4)',
}

const episodeStyle: CSSProperties = {
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
  fontVariantNumeric: 'tabular-nums',
  lineHeight: 'var(--font-line-height-snug)',
}

const listStyle: CSSProperties = {
  maxWidth: '48rem',
  margin: 'var(--space-3) 0 0',
  paddingInlineStart: 'var(--space-4)',
}

const warningStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

// `TimelineEntryOut` is not imported, because nothing here needs the wrapper type: the entries are
// read for their `series_id` and their `episode`, both of which arrive typed through
// `CrashTimelineOut`. A shape change to the payload is a compile error in `api/types.ts` and here
// through that type, which is as far as this file needs to reach.
