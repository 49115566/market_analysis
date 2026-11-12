// The peak list: the all-time high with its date and age, and the calendar-window peak/trough rows.
//
// Two blocks in one component because they are one payload (`GET /api/markets/{id}/peaks`), and
// three decisions shape what each block says:
//
// 1. **The all-time high is a statement, not a row.** It carries a level, the date it was first made
//    and *both* ages the payload went out of its way to compute — calendar days and trading sessions
//    — because a level with no date says nothing and an age is what makes the level a statement about
//    now. It is not clickable: there is no window in it to zoom to.
//
// 2. **The peak/trough rows are clickable, and each names its own window.** `PeakTroughRowOut`'s
//    docstring says `window_start`/`window_end` are observation dates chosen precisely so "a row
//    click can write them into a chart's `start`/`end` and land on a bar". The rows are inclusive at
//    both ends, so consecutive rows share an edge date (`1928-12-31` ends one and starts the next);
//    the note says so, because a zoom landing on a shared bar is correct rather than a data error.
//
// 3. **The window width comes from the payload, never from a literal.** "1 calendar year" is
//    `window_years: 1` read back from the server, so a changed server constant changes the sentence
//    on this screen (plan D2's visible half). A hard-coded "one year" would keep claiming a width the
//    numbers no longer had.
//
// The empty case is a sentence, never a partial row and never a table of em-dashes: a window narrower
// than the peak window (or a smoothing warm-up that eats it) genuinely has no full calendar year in
// it, and `peak_trough: []` is the payload's own honest answer.
//
// Sorting is component state here for the same reason as `EpisodeTable`'s: it reorders rows already
// in hand, so it must not re-fetch. The comparator is a small duplicate of that file's rather than a
// shared module, because a shared helper would be a sixth file this milestone's plan does not name;
// the rule both follow — nulls last in both directions — is stated in each and pinned in the tab's
// test.

import { useId, useMemo, useState, type CSSProperties } from 'react'

import type { AllTimeHighOut, IsoDate, PeakTroughRowOut } from '../api/types'
import { Explain } from '../components/Explain'
import { humanDate, level, ratio } from '../format/numbers'
import { formatStatistic } from '../format/statistics'
import type { ExplanationId } from '../glossary/model'
import type { SortDirection } from './EpisodeTable'

/** The peak/trough columns a reader can sort by. */
export type PeakSortKey = 'window_end' | 'high' | 'low'

/** Where each column starts on its first click; totals `PeakSortKey`, so a new column must say. */
export const PEAK_SORT_DEFAULTS: Readonly<Record<PeakSortKey, SortDirection>> = {
  window_end: 'asc',
  high: 'desc',
  low: 'asc',
}

/** How the window width reads in a sentence, with the singular chosen from the number itself. */
export function windowWidthPhrase(windowYears: number): string {
  return windowYears === 1 ? '1 calendar year' : `${windowYears} calendar years`
}

/** One sortable value of one row, or `null` where the payload has nothing to compare. */
function sortValue(row: PeakTroughRowOut, key: PeakSortKey): string | number | null {
  switch (key) {
    case 'window_end':
      return row.window_end
    case 'high':
      return row.high
    case 'low':
      return row.low
  }
}

/**
 * The peak/trough rows in the order one column asks for, nulls last in both directions.
 *
 * Same contract as `sortEpisodes`: a copy is sorted, so the payload's oldest-first order stays the
 * tie-break, and an unmeasurable `high`/`low` never sorts as if it were zero — or, worse, as if it
 * were the earliest window.
 */
export function sortPeakRows(
  rows: readonly PeakTroughRowOut[],
  key: PeakSortKey,
  direction: SortDirection,
): readonly PeakTroughRowOut[] {
  const sign = direction === 'asc' ? 1 : -1
  // Same ES2022/ES2023 mismatch as `EpisodeTable.sortEpisodes`: `toSorted` is not in this project's
  // `lib`, and spreading first already gives the non-mutating contract the rule asks for.
  // oxlint-disable-next-line unicorn/no-array-sort
  return [...rows].sort((left, right) => {
    const a = sortValue(left, key)
    const b = sortValue(right, key)
    if (a === null && b === null) return 0
    if (a === null) return 1
    if (b === null) return -1
    if (typeof a === 'number' && typeof b === 'number') return sign * (a - b)
    return sign * String(a).localeCompare(String(b))
  })
}

/** One peak/trough column: its caption, its sort field, and its explanation if it has a faithful id. */
interface Column {
  readonly key: PeakSortKey | 'window_start' | 'high_date' | 'low_date'
  readonly label: string
  readonly sortable: boolean
  readonly explanation?: ExplanationId
}

const COLUMNS: readonly Column[] = [
  { key: 'window_start', label: 'Window start', sortable: false },
  { key: 'window_end', label: 'Window end', sortable: true },
  { key: 'high', label: 'High', sortable: true, explanation: 'stat:all_time_high_age' },
  { key: 'high_date', label: 'High date', sortable: false },
  { key: 'low', label: 'Low', sortable: true },
  { key: 'low_date', label: 'Low date', sortable: false },
]

/** Is this column's key one the comparator knows? The narrowing `toggle` needs. */
function isSortable(column: Column): column is Column & { readonly key: PeakSortKey; readonly sortable: true } {
  return column.sortable && (column.key === 'window_end' || column.key === 'high' || column.key === 'low')
}

/** One ordinary cell's text. */
function cellText(row: PeakTroughRowOut, key: Column['key']): string {
  switch (key) {
    case 'window_start':
      return humanDate(row.window_start)
    case 'window_end':
      return humanDate(row.window_end)
    case 'high':
      return level(row.high)
    case 'high_date':
      return humanDate(row.high_date)
    case 'low':
      return level(row.low)
    case 'low_date':
      return humanDate(row.low_date)
  }
}

export interface PeakTableProps {
  /** The width the table was scanned over, as the payload states it. */
  readonly windowYears: number
  readonly allTimeHigh: AllTimeHighOut
  readonly rows: readonly PeakTroughRowOut[]
  /** Write a row's own window into the view, so the chart lands on a bar. */
  readonly onZoom: (start: IsoDate, end: IsoDate) => void
  /** Where an explanation's glossary link goes. Required, following `Explain`'s own decision. */
  readonly onGlossary: (id: ExplanationId) => void
  readonly title?: string
}

/**
 * The peak list: the all-time high, then one row per calendar window.
 *
 * A pending/refused payload is the parent's business — this component is total over an
 * `AllTimeHighOut` and a row list, so it has nothing to say about a request.
 */
export function PeakTable({
  windowYears,
  allTimeHigh,
  rows,
  onZoom,
  onGlossary,
  title = 'All-time and calendar-window peaks',
}: PeakTableProps) {
  const headingId = useId()
  const [sort, setSort] = useState<{ key: PeakSortKey; direction: SortDirection }>({
    key: 'window_end',
    direction: PEAK_SORT_DEFAULTS.window_end,
  })

  const sorted = useMemo(
    () => sortPeakRows(rows, sort.key, sort.direction),
    [rows, sort.key, sort.direction],
  )

  /** The same column toggles, a new one starts at its documented default. */
  function toggle(key: PeakSortKey): void {
    setSort((current) =>
      current.key === key
        ? { key, direction: current.direction === 'asc' ? 'desc' : 'asc' }
        : { key, direction: PEAK_SORT_DEFAULTS[key] },
    )
  }

  function ariaSortFor(key: Column['key']): 'ascending' | 'descending' | undefined {
    if (sort.key !== key) return undefined
    return sort.direction === 'asc' ? 'ascending' : 'descending'
  }

  const width = windowWidthPhrase(windowYears)

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} style={headingStyle}>
        {title}
      </h3>

      <dl aria-label="The all-time high" style={highListStyle}>
        <div style={highRowStyle}>
          <dt style={highLabelStyle}>All-time high</dt>
          <dd style={highValueStyle}>{level(allTimeHigh.value)}</dd>
        </div>
        <div style={highRowStyle}>
          <dt style={highLabelStyle}>First reached</dt>
          <dd style={highValueStyle}>{humanDate(allTimeHigh.date)}</dd>
        </div>
        <div style={highRowStyle}>
          <dt style={highLabelStyle}>
            Age of the high
            {/* The day count is `all_time_high_age`, so it wears that statistic's own explanation
                rather than a second id for the same prose (plan D9). */}
            <Explain id="stat:all_time_high_age" onGlossary={onGlossary} />
          </dt>
          <dd style={highValueStyle}>
            {formatStatistic('all_time_high_age', allTimeHigh.age_days)}
            {' · '}
            {ratio(allTimeHigh.age_sessions, 0)} sessions
          </dd>
        </div>
      </dl>
      <p style={noteStyle}>
        Both ages run to the series’ last observation rather than to today, and the date is the
        earliest observation that touched the level.
      </p>

      <p style={noteStyle}>
        One row per calendar window of {width}, oldest first. Windows are inclusive at both ends, so
        two consecutive rows share an edge date; a row click zooms the chart to that row’s own
        window.
      </p>

      {sorted.length === 0 ? (
        <p role="status" style={noteStyle}>
          No full calendar window of {width} is covered inside this window, so there is no
          peak/trough row to show.
        </p>
      ) : (
        <div style={scrollStyle}>
          <table aria-label={`Peak and trough per ${width}`} style={tableStyle}>
            <thead>
              <tr>
                {COLUMNS.map((column) => (
                  <th
                    key={column.key}
                    scope="col"
                    aria-sort={column.sortable ? ariaSortFor(column.key) : undefined}
                    style={headerCellStyle}
                  >
                    {isSortable(column) ? (
                      <button
                        type="button"
                        onClick={() => toggle(column.key)}
                        aria-label={`Sort by ${column.label}`}
                        style={sortButtonStyle}
                      >
                        {column.label}
                      </button>
                    ) : (
                      column.label
                    )}
                    {column.explanation !== undefined && (
                      <Explain id={column.explanation} onGlossary={onGlossary} />
                    )}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sorted.map((row) => (
                <tr
                  key={`${row.window_start}-${row.window_end}`}
                  onClick={() => onZoom(row.window_start, row.window_end)}
                  style={rowStyle}
                >
                  {COLUMNS.map((column) => (
                    <td key={column.key} style={cellStyle}>
                      {column.key === 'window_start' ? (
                        <button
                          type="button"
                          onClick={(event) => {
                            event.stopPropagation()
                            onZoom(row.window_start, row.window_end)
                          }}
                          aria-label={`Zoom to the ${windowWidthPhrase(windowYears)} from ${humanDate(
                            row.window_start,
                          )} to ${humanDate(row.window_end)}`}
                          style={zoomButtonStyle}
                        >
                          {cellText(row, column.key)}
                        </button>
                      ) : (
                        cellText(row, column.key)
                      )}
                    </td>
                  ))}
                </tr>
              ))}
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
  marginBlock: 'var(--space-1) var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const highListStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-4)',
  margin: 0,
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
}

const highRowStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
}

const highLabelStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
}

const highValueStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-lg)',
  fontVariantNumeric: 'tabular-nums',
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
