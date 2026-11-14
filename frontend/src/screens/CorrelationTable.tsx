// The correlation table: every pair of the selection, its sign, and the honesty numbers beside it.
//
// Presentational and pure: it fetches nothing, owns no state and formats through `format/numbers.ts`
// like every other screen. `ComparePage` decides which payload to hand it; this file decides how a
// matrix is read.
//
// Five decisions belong here, and each is a way this table could look right and be wrong:
//
// 1. **The whole square, not a triangle.** Plan §4.2's acceptance walk reads the table as "off-
//    diagonal cells are the same numbers read twice", which is only visible if both readings are on
//    screen — and `correlation.py`'s `_check_matrix` refuses anything but *identity*-symmetric, so a
//    `cells[0][1]` that differed from `cells[1][0]` would be a payload bug this rendering shows
//    rather than hides. `scope="col"` and `scope="row"` headers name both ends of every pair.
//
// 2. **An unmeasurable pair is the em-dash, never `0.00`.** `api/types.ts` records why: `null` means
//    "the overlap could not measure this pair", while `0` means "uncorrelated" — a different and
//    confident claim. `delta`'s own guard supplies the em-dash for `null`, so there is no branch here
//    that could print a zero for an absence, and a *genuine* zero still prints `0.00` (no sign, per
//    `numbers.ts`'s signed-zero rule).
//
// 3. **The sign is part of the number.** `delta(cell, (value) => ratio(value, 2))` spells `+0.89`,
//    `-0.12`, `0.00`: a negative correlation reads as negative at a glance rather than as a number a
//    reader has to parse. The diagonal therefore reads `+1.00`, which is the truthful sign of a series
//    against itself.
//
// 4. **The paired count is the headline honesty number, so it is stated in words beside the table.**
//    `paired_count` is measured on the **full overlap, before the window narrows which rows the
//    statistic sees** (`CorrelationMatrixOut`'s own docstring), while the overlay draws each market's
//    own dates — so a reader who adds up the lines' lengths would get a bigger number than the
//    statistic used. The overlap and incomplete warnings are rendered **verbatim** for the same
//    reason: they name which markets paid for the join.
//
// 5. **The levels-not-returns caveat is prose here, because it cannot be read off a number.** The
//    backend's docstring (and plan R6) requires the screen to repeat it, and the glossary has no
//    entry for correlation — the `stat:` family covers statistics of one series. So the sentence is
//    the screen's own, and there is deliberately no `Explain` beside this table: a "?" pointing at an
//    unrelated entry would be worse than an explanation that is only prose.
//
// Heading levels: this component's heading is an `h3`, because the page's `h2` is the main pane's only
// one and `Shell.test.tsx` asks for it *singularly*.

import type { CSSProperties } from 'react'

import type { CorrelationMatrixOut, IsoDate } from '../api/types'
import { delta, humanDate, ratio } from '../format/numbers'

/**
 * The caveat the table must carry, spelled once.
 *
 * Exported so `ComparePage.test.tsx` asserts the page's own words rather than a copy of them, and so
 * a reviewer can compare it against `schemas.CorrelationMatrixOut`'s docstring — which is where the
 * claim comes from.
 */
export const LEVELS_CAVEAT =
  'Over levels, not returns: each cell is Pearson’s r on the aligned price levels over the shared history, so two markets that merely trend upwards over the same window correlate strongly without moving together. A cell describes two paths and is never evidence of a common driver.'

/** What the note under the table says about an em-dash cell. */
export const EM_DASH_NOTE =
  'An em-dash marks a pair the shared history could not measure — never a zero, which would read as “uncorrelated”.'

/**
 * One cell's text: the coefficient with its sign, or the em-dash.
 *
 * Pure and exported for the same reason `readoutLines` is in `OverviewTab`: "the em-dash is not a
 * zero" is a fact about this function, and asserting it on the returned strings is sharper than
 * scraping a cell twice.
 */
export function correlationText(value: number | null): string {
  return delta(value, (cell) => ratio(cell, 2))
}

/** The window the statistic was measured over, in one clause. */
export function correlationWindowPhrase(
  start: IsoDate | null,
  end: IsoDate | null,
): string {
  if (start === null && end === null) return 'the whole aligned history'
  if (start !== null && end !== null) return `${humanDate(start)} to ${humanDate(end)}`
  if (start !== null) return `${humanDate(start)} to the last shared observation`
  return `the first shared observation to ${humanDate(end)}`
}

export interface CorrelationTableProps {
  readonly correlation: CorrelationMatrixOut
  /** A series id as the market's display name; falls back to the slug in `ComparePage`. */
  readonly nameFor: (seriesId: string) => string
  /** The section's heading, so the page and the table do not spell it twice. */
  readonly title?: string
}

/**
 * The matrix, its paired count, both warning lists and the caveat.
 *
 * A malformed payload (a row of the wrong width, which the backend refuses) renders short rather than
 * throwing: a cell that does not exist is the em-dash, because a table is not the place to argue with
 * the wire.
 */
export function CorrelationTable({
  correlation,
  nameFor,
  title = 'Correlation',
}: CorrelationTableProps) {
  const headingId = 'compare-correlation-heading'
  const size = correlation.series.length
  const warnings = [...correlation.overlap_warnings, ...correlation.incomplete_warnings]

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} style={headingStyle}>
        {title}
      </h3>

      <p style={noteStyle}>
        Every pair of the {size} selected markets, read twice: the cell at a row and a column is the
        same number as the cell at that column and that row. {EM_DASH_NOTE}
      </p>

      <div style={scrollStyle}>
        <table aria-labelledby={headingId} style={tableStyle}>
          <thead>
            <tr>
              <th scope="col" style={cornerCellStyle}>
                {''}
              </th>
              {correlation.series.map((seriesId) => (
                <th key={seriesId} scope="col" style={headerCellStyle}>
                  {nameFor(seriesId)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {correlation.series.map((rowId, row) => (
              <tr key={rowId}>
                <th scope="row" style={headerCellStyle}>
                  {nameFor(rowId)}
                </th>
                {correlation.series.map((columnId, column) => {
                  const value = correlation.cells[row]?.[column] ?? null
                  return (
                    <td
                      key={columnId}
                      data-pair={`${rowId}:${columnId}`}
                      style={row === column ? diagonalCellStyle : cellStyle}
                    >
                      {correlationText(value)}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <p style={noteStyle}>
        Measured over the shared history of all {size} markets:{' '}
        <strong style={strongStyle}>{ratio(correlation.paired_count, 0)}</strong> paired observations,
        over {correlationWindowPhrase(correlation.window_start, correlation.window_end)}. That count
        is the inner join, measured before the window narrows which rows the statistic sees — so it is
        smaller than any one line on the overlay above, and it is the number every cell was computed
        from.
      </p>

      {warnings.length === 0 ? (
        <p style={noteStyle}>
          No overlap warning: every selected market covers the whole shared axis.
        </p>
      ) : (
        <ul aria-label="Overlap warnings" style={listStyle}>
          {warnings.map((warning) => (
            <li key={warning} style={warningStyle}>
              {warning}
            </li>
          ))}
        </ul>
      )}

      <p style={caveatStyle}>{LEVELS_CAVEAT}</p>
    </section>
  )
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

const strongStyle: CSSProperties = {
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-medium)',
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

const cornerCellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-default)',
}

const headerCellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-default)',
  textAlign: 'left',
  whiteSpace: 'nowrap',
  color: 'var(--color-text-secondary)',
  fontWeight: 'var(--font-weight-medium)',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  textAlign: 'right',
  color: 'var(--color-text-primary)',
}

// The diagonal is 1.00 by definition, so it is marked as a reference row rather than as a result —
// by weight and a background, never by colour alone (WCAG 1.4.1, as `TabStrip` and the rail do).
const diagonalCellStyle: CSSProperties = {
  ...cellStyle,
  background: 'var(--color-surface-panel)',
  fontWeight: 'var(--font-weight-medium)',
}

const listStyle: CSSProperties = {
  maxWidth: '48rem',
  margin: '0 0 var(--space-2)',
  paddingInlineStart: 'var(--space-4)',
}

const warningStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const caveatStyle: CSSProperties = {
  maxWidth: '48rem',
  padding: 'var(--space-2) var(--space-3)',
  borderInlineStart: 'var(--border-width-thick) solid var(--color-state-warning)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}
