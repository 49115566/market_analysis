// The crash episodes, as a table that sorts and that zooms the chart.
//
// This is the phase's exit condition in table form ("episode rows that zoom the chart"), and four
// decisions shape it:
//
// 1. **The unit table decides the digits, not this file.** Depth goes through
//    `formatStatistic('deepest_drawdown', …)` (`-86.19%`) and the underwater span through
//    `formatStatistic('longest_underwater', …)` (`9,137 days`), so the same number reads the same
//    here as on the Statistics tab (plan D9's reuse rather than a second digit count). The two
//    *durations* have no `Key` — `peak_to_trough_days` is not a statistic — so they use
//    `dayCount(days, 0)`, which is the same formatter underneath.
//
// 2. **"Not yet recovered" is words, not an em-dash.** An episode still open at the end of the data
//    has `recovery_date: null` and `recovered: false`, and the em-dash would read as "no data" or
//    "zero". The recovery cell says the words and the trough→recovery duration is the em-dash,
//    because that duration genuinely is unknown rather than zero.
//
// 3. **Nulls sort last in both directions.** `depth`, `recovery_date` and `trough_to_recovery_days`
//    are all nullable, and the one thing a reader must never see is an unrecovered episode
//    masquerading as the earliest recovery. The rule is stated once in `sortEpisodes` and pinned by
//    this file's test.
//
// 4. **A row is clickable, and a button in its first cell is the keyboard path.** The row's
//    `onClick` is the pointer affordance; the button carries the whole range in its accessible name
//    (`Zoom to 16 Sep 1929 – 22 Sep 1954`) so a screen-reader user hears where the click goes, and it
//    stops propagation so one click writes one window. Both paths call the same `onZoom`, which the
//    parent turns into the URL's `start`/`end`.
//
// Sorting is component state, not URL state: it is a way of looking at rows already in hand, so it
// changes no request and must not re-fetch. `sortEpisodes` is exported and pure so the nulls-last rule
// is testable without a DOM.
//
// What this file deliberately does not do: state which crash definition produced the rows in
// borrowed words. It is told, through `threshold`/`volatilityK` — the `EpisodeSelection` pair — and
// repeats it in the note above the table so a table rendered anywhere still says whose rows they are.

import { useId, useMemo, useState, type CSSProperties } from 'react'

import type { EpisodeOut, IsoDate } from '../api/types'
import { Explain } from '../components/Explain'
import { dayCount, humanDate, percent, ratio } from '../format/numbers'
import { formatStatistic } from '../format/statistics'
import type { ExplanationId } from '../glossary/model'

/** Which way a sortable column is ordered. Shared with `PeakTable` as a type alone. */
export type SortDirection = 'asc' | 'desc'

/**
 * The columns a reader can sort by: everything except the recovery *status*, which is what
 * `recovery_date` already sorts.
 */
export type EpisodeSortKey =
  | 'peak_date'
  | 'trough_date'
  | 'recovery_date'
  | 'depth'
  | 'peak_to_trough_days'
  | 'trough_to_recovery_days'
  | 'underwater_days'

/**
 * The direction a column starts in the first time it is clicked.
 *
 * `desc` for the two *positive* magnitudes a reader hunts for the longest of — the two durations and
 * the underwater span — and `asc` for the dates, where ascending *is* the payload's own oldest-first
 * order.
 *
 * `depth` is `asc`, which looks like a contradiction and is not: a depth is a **negative** fraction
 * (`-0.8619` is the 1929 crash), so the deepest crash is the smallest number. Ascending therefore puts
 * the worst episode first, which is what a reader clicking "Depth" is asking for; descending would
 * open the table with the shallowest dip. Total over the key union, so a column added without a
 * default is a compile error.
 */
export const EPISODE_SORT_DEFAULTS: Readonly<Record<EpisodeSortKey, SortDirection>> = {
  peak_date: 'asc',
  trough_date: 'asc',
  recovery_date: 'asc',
  depth: 'asc',
  peak_to_trough_days: 'desc',
  trough_to_recovery_days: 'desc',
  underwater_days: 'desc',
}

/**
 * How the crash definition reads in a sentence: `a percentage fall of 20%`, `1.5 times rolling
 * volatility`, or an honest admission that the payload did not say.
 *
 * Exported because this tab states the same fact twice — once in the table's note and once in the
 * caption that says what produced the numbers — and two spellings of it would let the two disagree.
 * The wording mirrors `OverviewTab`'s readout line on purpose.
 */
export function crashDefinitionPhrase(
  threshold: number | null,
  volatilityK: number | null,
): string {
  if (threshold !== null) return `a percentage fall of ${percent(threshold, 0)}`
  if (volatilityK !== null) return `${ratio(volatilityK, 1)} times rolling volatility`
  return 'an unreported crash definition'
}

/** One sortable value of one episode, or `null` when the payload has nothing to compare. */
function sortValue(episode: EpisodeOut, key: EpisodeSortKey): string | number | null {
  const value = episode[key]
  return value === undefined ? null : value
}

/**
 * The episodes in the order one column asks for.
 *
 * A stable copy — `[...episodes].sort` — so the payload's own order survives as the tie-break and a
 * caller's array is never mutated. Dates compare as strings, which is exact for `YYYY-MM-DD`.
 */
export function sortEpisodes(
  episodes: readonly EpisodeOut[],
  key: EpisodeSortKey,
  direction: SortDirection,
): readonly EpisodeOut[] {
  const sign = direction === 'asc' ? 1 : -1
  // `unicorn/no-array-sort` asks for `toSorted`, which is ES2023 and this project's `lib` is
  // ES2022, so it is not on the type. Spreading first is the same contract the rule wants — the
  // caller's array is never touched — and the suppression is scoped to this one line rather than
  // silencing the rule for the file.
  // oxlint-disable-next-line unicorn/no-array-sort
  return [...episodes].sort((left, right) => {
    const a = sortValue(left, key)
    const b = sortValue(right, key)
    // Nulls last in both directions, which is why this branch ignores `sign`. "Not yet recovered"
    // is not a date near 1970 and an unmeasurable depth is not a zero.
    if (a === null && b === null) return 0
    if (a === null) return 1
    if (b === null) return -1
    if (typeof a === 'number' && typeof b === 'number') return sign * (a - b)
    return sign * String(a).localeCompare(String(b))
  })
}

/** One column: what it is called, which field it sorts, and which explanation it wears. */
interface Column {
  readonly key: EpisodeSortKey
  readonly label: string
  /** Only the three columns with a faithful existing glossary id; the durations are in the note. */
  readonly explanation?: ExplanationId
}

const COLUMNS: readonly Column[] = [
  { key: 'peak_date', label: 'Peak' },
  { key: 'trough_date', label: 'Trough' },
  { key: 'recovery_date', label: 'Recovery' },
  { key: 'depth', label: 'Depth', explanation: 'stat:deepest_drawdown' },
  { key: 'peak_to_trough_days', label: 'Peak → trough' },
  { key: 'trough_to_recovery_days', label: 'Trough → recovery' },
  { key: 'underwater_days', label: 'Under water', explanation: 'stat:longest_underwater' },
]

/** Where an episode's row click sends the chart: its recovery, or the last observation if open. */
function zoomEnd(episode: EpisodeOut, lastDate: IsoDate | null): IsoDate | null {
  return episode.recovery_date ?? lastDate
}

/** The accessible name of a row's zoom button: the whole window, in words. */
function zoomLabel(start: IsoDate, end: IsoDate | null): string {
  if (end === null) {
    return `Zoom to the window from ${humanDate(start)} to the last observation`
  }
  return `Zoom to ${humanDate(start)} – ${humanDate(end)}`
}

/** One cell's text, formatted by the shared unit table. The peak cell is rendered separately. */
function cellText(episode: EpisodeOut, key: EpisodeSortKey): string {
  switch (key) {
    case 'peak_date':
      return humanDate(episode.peak_date)
    case 'trough_date':
      return humanDate(episode.trough_date)
    case 'recovery_date':
      return episode.recovered ? humanDate(episode.recovery_date) : 'not yet recovered'
    case 'depth':
      return formatStatistic('deepest_drawdown', episode.depth)
    case 'peak_to_trough_days':
      return dayCount(episode.peak_to_trough_days, 0)
    case 'trough_to_recovery_days':
      return dayCount(episode.trough_to_recovery_days, 0)
    case 'underwater_days':
      return formatStatistic('longest_underwater', episode.underwater_days)
  }
}

export interface EpisodeTableProps {
  readonly episodes: readonly EpisodeOut[]
  /** The threshold the definition that produced these rows used, or `null` under `volatility`. */
  readonly threshold: number | null
  /** The multiple that definition used, or `null` under `percentage`. */
  readonly volatilityK: number | null
  /** The series' last observation, which an open episode's zoom runs to. `null` if unknown. */
  readonly lastDate: IsoDate | null
  /** Write a row's window into the view: `end` is `null` when not even the last date is known. */
  readonly onZoom: (start: IsoDate, end: IsoDate | null) => void
  /** Where an explanation's glossary link goes. Required, following `Explain`'s own decision. */
  readonly onGlossary: (id: ExplanationId) => void
  readonly title?: string
}

/**
 * The episode table.
 *
 * An empty episode list renders one sentence rather than a header-only table: a table with no rows
 * looks like a rendering fault, while "no episode meets this definition inside this window" is the
 * honest answer — and it is a real one, because a narrow window genuinely has no crash in it.
 */
export function EpisodeTable({
  episodes,
  threshold,
  volatilityK,
  lastDate,
  onZoom,
  onGlossary,
  title = 'Crash episodes',
}: EpisodeTableProps) {
  const headingId = useId()
  const [sort, setSort] = useState<{ key: EpisodeSortKey; direction: SortDirection }>({
    key: 'peak_date',
    direction: EPISODE_SORT_DEFAULTS.peak_date,
  })

  const rows = useMemo(
    () => sortEpisodes(episodes, sort.key, sort.direction),
    [episodes, sort.key, sort.direction],
  )

  /** A header click: the same column toggles, a new one starts at its documented default. */
  function toggle(key: EpisodeSortKey): void {
    setSort((current) =>
      current.key === key
        ? { key, direction: current.direction === 'asc' ? 'desc' : 'asc' }
        : { key, direction: EPISODE_SORT_DEFAULTS[key] },
    )
  }

  /** `aria-sort` belongs only on the column that is actually sorting. */
  function ariaSortFor(key: EpisodeSortKey): 'ascending' | 'descending' | undefined {
    if (sort.key !== key) return undefined
    return sort.direction === 'asc' ? 'ascending' : 'descending'
  }

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} style={headingStyle}>
        {title}
      </h3>
      <p style={noteStyle}>
        One row per episode under {crashDefinitionPhrase(threshold, volatilityK)}. Peak → trough and
        trough → recovery are calendar-day counts between the two dates; the recovery cell reads
        &ldquo;not yet recovered&rdquo; while an episode is still open, and its trough → recovery
        duration is then unknown rather than zero. A row click zooms the chart to that episode’s own
        span.
      </p>

      {rows.length === 0 ? (
        <p role="status" style={noteStyle}>
          No crash episode meets this definition inside this window.
        </p>
      ) : (
        <div style={scrollStyle}>
          <table aria-labelledby={headingId} style={tableStyle}>
            <thead>
              <tr>
                {COLUMNS.map((column) => (
                  <th
                    key={column.key}
                    scope="col"
                    aria-sort={ariaSortFor(column.key)}
                    style={headerCellStyle}
                  >
                    <button
                      type="button"
                      onClick={() => toggle(column.key)}
                      aria-label={`Sort by ${column.label}`}
                      style={sortButtonStyle}
                    >
                      {column.label}
                    </button>
                    {column.explanation !== undefined && (
                      <Explain id={column.explanation} onGlossary={onGlossary} />
                    )}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((episode) => {
                const end = zoomEnd(episode, lastDate)
                return (
                  <tr
                    key={episode.peak_date}
                    onClick={() => onZoom(episode.peak_date, end)}
                    style={rowStyle}
                  >
                    {COLUMNS.map((column) => (
                      <td key={column.key} style={cellStyle}>
                        {column.key === 'peak_date' ? (
                          <button
                            type="button"
                            onClick={(event) => {
                              // One gesture, one write: without this the row's own handler would
                              // fire too and the window would be patched twice.
                              event.stopPropagation()
                              onZoom(episode.peak_date, end)
                            }}
                            aria-label={zoomLabel(episode.peak_date, end)}
                            style={zoomButtonStyle}
                          >
                            {cellText(episode, column.key)}
                          </button>
                        ) : (
                          cellText(episode, column.key)
                        )}
                      </td>
                    ))}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

const headingStyle: CSSProperties = {
  fontSize: 'var(--font-size-md)',
  marginBlock: 'var(--space-4) var(--space-1)',
}

const noteStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const scrollStyle: CSSProperties = {
  maxWidth: '100%',
  overflowX: 'auto',
}

const tableStyle: CSSProperties = {
  borderCollapse: 'collapse',
  fontSize: 'var(--font-size-sm)',
  fontVariantNumeric: 'tabular-nums',
}

const headerCellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-default)',
  textAlign: 'left',
  whiteSpace: 'nowrap',
  color: 'var(--color-text-secondary)',
  fontWeight: 'var(--font-weight-medium)',
}

const sortButtonStyle: CSSProperties = {
  padding: 0,
  border: 'none',
  background: 'transparent',
  color: 'inherit',
  font: 'inherit',
  cursor: 'pointer',
}

const rowStyle: CSSProperties = {
  cursor: 'pointer',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  whiteSpace: 'nowrap',
  color: 'var(--color-text-primary)',
}

const zoomButtonStyle: CSSProperties = {
  padding: 0,
  border: 'none',
  background: 'transparent',
  color: 'var(--color-state-info)',
  font: 'inherit',
  cursor: 'pointer',
  textDecoration: 'underline',
}
