// The Data & quality tab: the stored record itself, and every flag it earned.
//
// This is the one tab of phase 7 that makes **no request at all**, and that is the design rather
// than an omission. Every fact the description asks it for — "source, range, gaps, freshness,
// flags" — travels on `MarketRow.health` and `MarketRow.flags`, in the payload the shell already
// fetched to draw the rail (plan D6). So there is no `useView`, no `useSlot`, no `search` prop, and
// nothing here can produce a refusal: the tab describes what was stored, and the server has already
// said what that is. `/api/health` is deliberately not wired in either — it is the process-level
// report behind the rail's dots, not a per-market one.
//
// Four decisions, each a way this screen could look right and be wrong:
//
// 1. **`gap_count` and `worst_gap_days` are two different populations, and confusing them is this
//    tab's one real lie.** `backend/app/ingest/validate.py` says so in as many words: the count is
//    breaks in the *expected publication cadence* (skipped sessions, or missed months), while the
//    worst gap is the widest **calendar** span between consecutive observations. The fixture proves
//    it — `nasdaq_composite` has `gap_count: 0` with `worst_gap_days: 7`, a weekend. So the two get
//    a caption of their own (`GAP_CAPTION`) instead of being read as one fact, and the caption
//    states no threshold, because the payload carries none: `long_gap`'s five-session constant is a
//    module constant on the server, not a number on the wire.
//
// 2. **A `null` is never `0`.** Every missing field goes through the shared em-dash and the whole
//    panel carries one sentence saying a dash means unknown. A never-ingested market is not shown
//    as a row of dashes at all (`R10`): it gets `Overview`'s own `NOT_STORED` sentence, the facts
//    the registry does hold, and its flags.
//
// 3. **The flags are one list, read from `market.flags` only** — never `health.flags`, and never a
//    merge of the two. The top-level list is the only one that survives a series that never landed,
//    so reading it in both states gives one code path instead of two, and a flag cannot be counted
//    twice or dropped by the state the reader happens to be in. Its member type on the wire is
//    `string`, not `Flag`, so an unknown flag is graded `warning` and humanised rather than
//    ignored — the same drift rule `LeftRail.rowSeverity` already sets — and it renders no `Explain`
//    rather than a popover pointed at an entry that does not exist.
//
// 4. **No `hasNothing` short-circuit.** D12 is about *requests*, and this tab makes none, so a yield
//    renders in full: its `yield_series` flag is precisely the fact this screen exists to state.
//    Copying the other four tabs' flag here would hide the row that most needs describing.
//
// The strings a reader has to trust are exported constants, so the tests assert the component's own
// words rather than a copy of them, as `ROLLING_CAPTION` and `YIELD_NO_PACE` already do.

import type { CSSProperties } from 'react'

import { FLAGS, type Flag, type MarketRow, type SeriesHealthRow } from '../api/types'
import { Explain } from '../components/Explain'
import { EM_DASH, dayCount, humanDate, instant, ratio } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'
import { explanationFor } from '../glossary/entries'
import { FLAG_SEVERITY, humanise, humaniseAssetClass, type Severity } from '../shell/LeftRail'
import { NOT_STORED } from './OverviewTab'

/** The stored-record panel's accessible name — the `<dl>`, not the section. */
export const RECORD_LABEL = 'The stored record'

/** The registry-only panel's accessible name, for a market that never landed. */
export const REGISTRY_LABEL = 'What the registry holds for it'

/** The flags table's accessible name. */
export const FLAGS_LABEL = 'Data-quality flags'

/**
 * The one sentence that stops the two gap columns being read as one fact (decision 1).
 *
 * No number appears in it on purpose: `long_gap`'s threshold lives in
 * `backend/app/ingest/validate.py` as `DEFAULT_GAP_ALERT_BUSINESS_DAYS` and is not on the wire, so
 * a caption quoting one would be inventing a rule this screen cannot see.
 */
export const GAP_CAPTION =
  'The gap count is the number of breaks in this series’ expected publication cadence — skipped sessions for a daily series, missed months for a monthly one — while the worst gap is the widest calendar span between two consecutive observations. They measure different things, so a weekend can be the widest span on a series with no gaps at all.'

/**
 * What a market that never landed gets instead of a table of em-dashes (R10).
 *
 * `NOT_STORED` is `Overview`'s own sentence, kept verbatim: the state is the same state, and two
 * screens telling a reader two different stories about "nothing has been ingested" is how a reader
 * learns to distrust both. The second sentence is the one thing this tab adds — it has a panel to
 * explain, and the facts that survive the absence are the registry's.
 */
export const NEVER_LANDED_NOTE = `${NOT_STORED} There is no record to describe below, so this panel shows what the registry holds for the series and every flag its last attempt left behind.`

/** Said once, under the record, when any field in it was not reported. */
export const UNREPORTED_NOTE =
  'A dash above means the payload did not report that fact. It is unknown, not zero, and this screen will not guess it.'

/** Said in the flags panel when a series carries no flag at all — an answer, not an empty table. */
export const NO_FLAGS_NOTE = 'No data-quality flag was raised for this series on its last refresh.'

/** Said in the Explain column for a flag this build has no glossary entry for (decision 3). */
export const UNEXPLAINED_NOTE = 'This flag has no explanation in this build.'

/** One fact about the stored record: its label, its rendered value, and whether it was measured. */
export interface Fact {
  readonly key: string
  readonly label: string
  readonly value: string
  /** `false` means the payload did not carry it; the value is the shared em-dash. */
  readonly measured: boolean
}

/** One flag, graded and addressed. `explainId` is `null` exactly when the flag is unknown. */
export interface FlagRow {
  readonly flag: string
  readonly severity: Severity
  readonly label: string
  readonly explainId: ExplanationId | null
}

/** Whether the wire's string names one of the thirteen flags this build grades. */
function isFlag(value: string): value is Flag {
  return (FLAGS as readonly string[]).includes(value)
}

/** The em-dash for an absent string, and the string otherwise. */
function text(value: string | null): string {
  return value ?? EM_DASH
}

/**
 * Every fact the stored record carries, in a fixed reading order.
 *
 * Exported and pure so "all of them, in this order, in these units" is assertable without scraping
 * eleven `<dd>`s, the way `readoutLines` and `statisticRows` are.
 *
 * **`health` is not nullable here, deliberately.** A `SeriesHealthRow | null` parameter would invite
 * `recordFacts(null)` at a call site and render exactly the table of dashes R10 forbids; the type
 * makes that mistake unrepresentable, and `registryFacts` is what the never-landed case calls.
 *
 * `last_refresh_at` goes through `instant`, never `humanDate`: it is a microsecond timestamp, and
 * `humanDate` appends `T00:00:00Z` to it, which leaves the whole string unparseable and silently
 * prints the em-dash. `currency` and `measure` are non-null on the wire (registry fields) and are
 * printed as the wire spells them; `basis` is nullable and is a property of the stored rows.
 */
export function recordFacts(health: SeriesHealthRow): readonly Fact[] {
  // Formatted once: the em-dash check below needs the same text the panel prints, and two calls
  // could only ever disagree by a bug.
  const refreshedAt = instant(health.last_refresh_at)
  return [
    { key: 'source', label: 'Source', value: text(health.source), measured: health.source !== null },
    { key: 'rows', label: 'Rows stored', value: ratio(health.rows, 0), measured: health.rows !== null },
    { key: 'first', label: 'First observation', value: humanDate(health.first), measured: health.first !== null },
    { key: 'last', label: 'Last observation', value: humanDate(health.last), measured: health.last !== null },
    {
      key: 'gap_count',
      label: 'Gap count',
      value: ratio(health.gap_count, 0),
      measured: health.gap_count !== null,
    },
    {
      key: 'worst_gap_days',
      label: 'Worst gap',
      value: dayCount(health.worst_gap_days),
      measured: health.worst_gap_days !== null,
    },
    { key: 'basis', label: 'Adjustment basis', value: text(health.basis), measured: health.basis !== null },
    { key: 'measure', label: 'Measure', value: health.measure, measured: true },
    { key: 'currency', label: 'Currency', value: health.currency, measured: true },
    {
      key: 'last_refresh_at',
      label: 'Last refresh',
      value: refreshedAt,
      measured: refreshedAt !== EM_DASH,
    },
    {
      key: 'last_refresh_status',
      label: 'Refresh status',
      value: text(health.last_refresh_status),
      measured: health.last_refresh_status !== null,
    },
  ]
}

/** `1 year` / `3 years`, from the registry's own minimum-history field. */
function years(value: number | null): string {
  if (value === null) return EM_DASH
  return `${ratio(value, 0)} ${value === 1 ? 'year' : 'years'}`
}

/**
 * The facts that outlive a missing health row: the registry's, from `MarketRow` itself.
 *
 * Five field-like facts and nothing else. `note` is deliberately absent — the header above already
 * prints it, and printing one sentence twice reads as two different claims.
 */
export function registryFacts(market: MarketRow): readonly Fact[] {
  return [
    { key: 'measure', label: 'Measure', value: market.measure, measured: true },
    { key: 'currency', label: 'Currency', value: market.currency, measured: true },
    {
      key: 'asset_class',
      label: 'Asset class',
      value: humaniseAssetClass(market.asset_class),
      measured: true,
    },
    {
      key: 'is_context',
      label: 'Context series',
      value: market.is_context ? 'Yes — here to compare against' : 'No — a market in its own right',
      measured: true,
    },
    {
      key: 'min_years',
      label: 'Minimum expected history',
      value: years(market.min_years),
      measured: market.min_years !== null,
    },
  ]
}

/**
 * Every flag on the market, graded, labelled and addressed — from `market.flags` only (decision 3).
 *
 * The order is the wire's, because registry order of the flags is the only order the payload
 * carries and re-sorting by severity would make two screenshots of one series disagree.
 */
export function flagRows(market: MarketRow): readonly FlagRow[] {
  return market.flags.map((flag) => {
    if (!isFlag(flag)) {
      // A flag from a later phase: grade it as a warning rather than ignoring it, humanise the
      // name, and render no `Explain` — the same drift policy as `LeftRail.rowSeverity`.
      return { flag, severity: 'warning', label: humanise(flag), explainId: null }
    }
    return {
      flag,
      severity: FLAG_SEVERITY[flag],
      label: explanationFor(`flag:${flag}`).title,
      explainId: `flag:${flag}`,
    }
  })
}

export interface DataQualityTabProps {
  /** The market's row from `/api/markets` — the whole payload this tab reads. */
  readonly market: MarketRow
  /**
   * Where an explanation's glossary link goes. Required, following `Explain`'s own decision 4: no
   * shipped popover may carry a dead link, so a call site that wants none has to say so out loud.
   */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The Data & quality tab.
 *
 * Two panels and no requests: what was stored, and what was flagged about it. A market that never
 * landed gets the honest absence and the registry's own facts instead of the first panel, and keeps
 * the second, because that is where `unverified` and `all_sources_failed` live.
 */
export function DataQualityTab({ market, onGlossary }: DataQualityTabProps) {
  const health = market.health
  const flags = flagRows(market)
  const facts = health === null ? registryFacts(market) : recordFacts(health)
  const unreported = facts.some((fact) => !fact.measured)

  return (
    <section aria-labelledby="data-quality-heading">
      <h2 id="data-quality-heading" style={headingStyle}>
        {market.name}
      </h2>
      <p style={classStyle}>
        {humaniseAssetClass(market.asset_class)} · {market.currency}
      </p>
      <p style={noteStyle}>{market.note}</p>

      {health === null ? (
        <>
          <p role="status" style={pendingStyle}>
            {NEVER_LANDED_NOTE}
          </p>
          <FactList facts={facts} label={REGISTRY_LABEL} />
        </>
      ) : (
        <>
          <FactList facts={facts} label={RECORD_LABEL} />
          <p style={captionStyle}>{GAP_CAPTION}</p>
          {unreported && <p style={captionStyle}>{UNREPORTED_NOTE}</p>}
        </>
      )}

      <section aria-labelledby="data-quality-flags-heading" style={flagsBlockStyle}>
        <h3 id="data-quality-flags-heading" style={blockHeadingStyle}>
          {FLAGS_LABEL}
        </h3>
        <p style={captionStyle}>
          Every flag the last refresh recorded for this series, with the severity the rail grades it
          at and the “?” that says what it does and does not tell you.
        </p>
        {flags.length === 0 ? (
          <p role="status" style={pendingStyle}>
            {NO_FLAGS_NOTE}
          </p>
        ) : (
          <table aria-label={FLAGS_LABEL} style={tableStyle}>
            <thead>
              <tr>
                <th scope="col" style={headerCellStyle}>
                  Flag
                </th>
                <th scope="col" style={headerCellStyle}>
                  Severity
                </th>
                <th scope="col" style={headerCellStyle}>
                  Explanation
                </th>
              </tr>
            </thead>
            <tbody>
              {flags.map((row) => (
                <tr key={row.flag} data-flag={row.flag}>
                  <th scope="row" style={rowHeaderStyle}>
                    {row.label}
                  </th>
                  <td style={cellStyle} data-severity={row.severity}>
                    {row.severity}
                  </td>
                  <td style={cellStyle}>
                    {row.explainId === null ? (
                      <span style={measureNoteStyle}>{UNEXPLAINED_NOTE}</span>
                    ) : (
                      <Explain id={row.explainId} onGlossary={onGlossary} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </section>
  )
}

/**
 * One panel of facts as a `<dl>`.
 *
 * A definition list rather than a table: these are label/value pairs with no columns to compare
 * across rows, and a one-column table would announce "table, 1 column, 8 rows" to a screen reader
 * for no gain.
 */
function FactList({ facts, label }: { readonly facts: readonly Fact[]; readonly label: string }) {
  return (
    <dl aria-label={label} style={defListStyle}>
      {facts.map((fact) => (
        <div key={fact.key} style={defRowStyle} data-fact={fact.key}>
          <dt style={defLabelStyle}>{fact.label}</dt>
          <dd style={fact.measured ? defValueStyle : unmeasuredValueStyle}>{fact.value}</dd>
        </div>
      ))}
    </dl>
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

const pendingStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-3) 0',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
}

const captionStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-3) 0',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const flagsBlockStyle: CSSProperties = {
  marginBlockStart: 'var(--space-4)',
}

const blockHeadingStyle: CSSProperties = {
  fontSize: 'var(--font-size-lg)',
  marginBlockEnd: 'var(--space-2)',
}

const defListStyle: CSSProperties = {
  display: 'grid',
  gridTemplateColumns: 'minmax(10rem, 14rem) 1fr',
  gap: 'var(--space-1) var(--space-3)',
  margin: 'var(--space-3) 0 0',
  maxWidth: '48rem',
}

const defRowStyle: CSSProperties = {
  display: 'contents',
}

const defLabelStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const defValueStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
  fontVariantNumeric: 'tabular-nums',
}

const unmeasuredValueStyle: CSSProperties = {
  ...defValueStyle,
  color: 'var(--color-text-muted)',
}

const tableStyle: CSSProperties = {
  borderCollapse: 'collapse',
  marginBlockStart: 'var(--space-2)',
  maxWidth: '48rem',
  fontSize: 'var(--font-size-sm)',
}

const headerCellStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
  textAlign: 'start',
}

const rowHeaderStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-normal)',
  textAlign: 'start',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  color: 'var(--color-text-primary)',
}

const measureNoteStyle: CSSProperties = {
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
}
