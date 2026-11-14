// Statistics: the eighteen numbers, each explained, and the return distribution under them.
//
// This tab is a composition of what earlier milestones shipped, plus one new thing (`charts/histogram`)
// that this screen frames rather than computes:
//
//   * `useView`/`useSlot`/`useCrashDefault`/`problemLookup`/`refusalOf` (`screens/useView.ts`) own the
//     view, the URL mirror and one fetch per slot. `stats` and `series` are module-level client
//     functions, which is what `useSlot`'s identity rule requires.
//   * `format/statistics.ts` owns the total `Record<Key, StatisticSpec>` and `formatStatistic`, so no
//     row here decides a unit for itself and a `null` is the shared em-dash rather than a zero.
//   * `Explain` already carries an entry for every `` `stat:${Key}` ``, so all eighteen numbers and
//     all four rolling returns are explained by importing nothing new.
//   * `charts/histogram.ts` is pure and `charts/Histogram.tsx` is its own self-registering mount
//     (plan D11: the line chart's mount registers no `BarChart`, and giving it one for this panel
//     would pull a bar into four screens that never draw one).
//   * `ControlBar` is reused as-is, which is what makes "changing the window re-requests and the
//     numbers change" a real gesture rather than a test-only prop.
//
// Five decisions belong to this screen:
//
// 1. **All eighteen, in the backend's own order.** `KEYS` is the declaration order `statistics`
//    arrives in and is re-exported by `format/statistics.ts`; a second list here would be a second
//    thing to keep in step, and a table that reordered itself would make two screenshots of the same
//    history disagree. The block is complete on purpose — this is the tab a reader comes to for the
//    numbers the Overview headlined three of.
//
// 2. **`null` is stated, never printed as zero.** "Not measurable on this history" is a different
//    fact from "0.00%", and `formatStatistic` already renders the em-dash. The row adds the words
//    beside it and a count above the table, because an em-dash alone reads as a rendering fault to a
//    reader who has not met the convention. `share_underwater` on a one-year window is the case:
//    honest, and not a zero.
//
// 3. **The four rolling returns get their own block as well as their own rows.** They are already in
//    the eighteen (which must stay complete and in order), and repeating them is worth it because
//    each is the **latest** trailing value as of the last observation — not a rolling series. No
//    route returns one, and the plan's §2.5 is explicit that promising a rolling-series chart would
//    be promising an endpoint that does not exist. The caption says so once, where the misreading
//    would happen.
//
// 4. **The distribution is computed in the browser from `/series`' own values, and says so.** It is
//    a picture of the observations, not a statistic (plan §2.5), which is the same footing as the
//    chart's own moving average. The caption states the bin count, that the returns are simple
//    daily returns, and how many observations became how many returns — so a reader can see that an
//    unbroken series of M values yields M − 1 returns and that a hole yields none across it.
//
// 5. **The two slots render independently.** A refused `/series` still shows eighteen numbers and an
//    honest "no distribution to draw" panel; a refused `/stats` still shows the distribution. A
//    single failure panel over the whole tab would hide a block that is already correct, and this is
//    the tab where that matters most: the numbers come from one route and the picture from another.
//
// The `yield` and never-ingested short-circuits are inherited from Overview rather than paraphrased:
// `NOT_STORED` and `YIELD_NOT_CHARTED` are imported (as `PeaksTab` already does), and the flag is
// passed to every hook as its `enabled` argument so a market with nothing to analyse issues **no
// request at all** (D12/R6).
//
// `onGlossary` is the same documented no-op `OverviewTab` passes: the glossary page is phase 8's, and
// `Explain` takes the callback as a required prop so a call site states where the link goes.
//
// What this deliberately leaves out: the control bar's crash parameters have no effect on these
// numbers, so the caption says which window produced them and makes no claim about the crash
// definition; and the rail's data-quality flags are not repeated here (they are the Data & quality
// tab's whole payload). The payload's own warnings are shown, because a stored flag changes how a
// number should be read.

import { useMemo, type CSSProperties } from 'react'

import type { Key, MarketRow, StatsResponse } from '../api/types'
import { series, stats } from '../api/client'
import { Histogram } from '../charts/Histogram'
import { HISTOGRAM_BINS, seriesHistogram, type Histogram as HistogramShape } from '../charts/histogram'
import { Explain } from '../components/Explain'
import { ControlBar } from '../controls/ControlBar'
import { dayCount, humanDate, ratio } from '../format/numbers'
import { KEYS, STATISTICS, formatStatistic } from '../format/statistics'
import type { ExplanationId } from '../glossary/model'
import { humaniseAssetClass } from '../shell/LeftRail'
import { NOT_STORED, YIELD_NOT_CHARTED, caveatFor } from './OverviewTab'
import {
  isPending,
  problemLookup,
  refusalOf,
  useCrashDefault,
  useSlot,
  useView,
} from './useView'

/**
 * What a `null` statistic says beside its em-dash.
 *
 * Spelled once because three places read it — the row, the summary line and the test — and the
 * whole point of the phrase is that it cannot be mistaken for a zero.
 */
export const NOT_MEASURABLE = 'not measurable on this history'

/** The four horizons `StatsResponse` carries as latest trailing values, in horizon order. */
export const ROLLING_KEYS = [
  'rolling_return_1y',
  'rolling_return_3y',
  'rolling_return_5y',
  'rolling_return_10y',
] as const satisfies readonly Key[]

/**
 * The caption under the four rolling returns: the one sentence that stops a series being imagined.
 *
 * Exported so the test asserts the words rather than a substring it guessed at.
 */
export const ROLLING_CAPTION =
  'Each of these is the latest trailing value as of the last observation — what "the rolling 1-year return" means on a dashboard — and not a rolling series. No route returns one, so there is no rolling chart on this tab: the distribution below is the series’ own daily returns instead.'

/** One row of the eighteen: what to call it, the number as text, and whether it was measurable. */
export interface StatisticRow {
  readonly key: Key
  readonly label: string
  readonly value: string
  /** `false` when the payload had `null`: the value is the em-dash, not a zero. */
  readonly measured: boolean
  /** The honest sentence for an unmeasurable row, or `null` when the number is real. */
  readonly note: string | null
}

/**
 * All eighteen statistics, in `KEYS` order, formatted through the shared unit table.
 *
 * Pure and exported for the same reason `headlineStats` is: "all eighteen, in this order, in these
 * units" is a fact about a function, and asserting it on the returned rows is sharper than scraping
 * forty-three DOM nodes. `[]` for no payload, so a pending tab renders no table rather than a table
 * of em-dashes.
 */
export function statisticRows(statsResponse: StatsResponse | null): readonly StatisticRow[] {
  if (statsResponse === null) return []
  return KEYS.map((key) => {
    const raw = statsResponse.statistics[key]
    return {
      key,
      label: STATISTICS[key].label,
      value: formatStatistic(key, raw),
      measured: raw !== null,
      note: raw === null ? NOT_MEASURABLE : null,
    }
  })
}

/** One rolling return: its horizon's label, the number, and whether it was measurable. */
export interface RollingReturn {
  readonly key: (typeof ROLLING_KEYS)[number]
  readonly label: string
  readonly value: string
  readonly measured: boolean
  readonly note: string | null
}

/**
 * The four rolling returns, as the recap block renders them.
 *
 * Drawn from the same `statistics` record and the same `formatStatistic` as the table above, so the
 * two blocks cannot disagree about a number — which is the failure a recap left to its own formatter
 * would eventually produce.
 */
export function rollingReturns(statsResponse: StatsResponse | null): readonly RollingReturn[] {
  if (statsResponse === null) return []
  return ROLLING_KEYS.map((key) => {
    const raw = statsResponse.statistics[key]
    return {
      key,
      label: STATISTICS[key].label,
      value: formatStatistic(key, raw),
      measured: raw !== null,
      note: raw === null ? NOT_MEASURABLE : null,
    }
  })
}

/**
 * The sentence above the table about how many numbers the history could not support.
 *
 * `null` when nothing is missing, so a complete payload gets no sentence at all rather than a "0 of
 * 18" line nobody needs. The singular is chosen from the count, for the same reason `dayCount`
 * chooses its own.
 */
export function notMeasurableCaption(count: number): string | null {
  if (count <= 0) return null
  const subject =
    count === 1
      ? '1 of the 18 statistics is'
      : `${count} of the 18 statistics are`
  return `${subject} ${NOT_MEASURABLE}: an em-dash is the honest answer for a number this history cannot support, and it is not zero.`
}

/** Where the numbers came from, as one sentence: the window the route computed them over. */
export function windowCaption(statsResponse: StatsResponse | null): string {
  if (statsResponse === null) return 'The statistics are computed by the server over the window in force.'
  return `Computed over ${humanDate(statsResponse.first_date)} to ${humanDate(statsResponse.last_date)}: ${dayCount(
    spanDays(statsResponse.first_date, statsResponse.last_date),
  )} of stored observations.`
}

/** The inclusive span between two wire dates, in days; `null` when either will not parse. */
function spanDays(first: string, last: string): number | null {
  const start = Date.parse(`${first}T00:00:00Z`)
  const end = Date.parse(`${last}T00:00:00Z`)
  if (Number.isNaN(start) || Number.isNaN(end)) return null
  return Math.round((end - start) / 86_400_000)
}

export interface StatisticsTabProps {
  readonly market: MarketRow
  /** The route's query string (`''` or `?...`), which is where the view lives. */
  readonly search?: string
  /** Where an explanation's glossary link goes. Required — see `Explain`'s decision 4. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The Statistics tab.
 *
 * The order of the page is the order of the questions: which window is this (the caption), what are
 * the eighteen numbers (the table and its absence count), what are the four the description calls
 * rolling windows (the recap), and what did the observations actually look like (the distribution).
 */
export function StatisticsTab({ market, search = '', onGlossary }: StatisticsTabProps) {
  const { view, query, patch } = useView({ marketId: market.id, tab: 'statistics', search })
  const isYield = market.measure === 'yield'
  // A yield is refused by every analysis route and a never-ingested row has no data to answer with,
  // so the flag is every hook's `enabled`: "requests nothing" is true of the network, not only of
  // the rendering (D12/R6).
  const hasNothing = isYield || market.health === null

  const statsState = useSlot(!hasNothing, market.id, query, stats)
  const seriesState = useSlot(!hasNothing, market.id, query, series)
  // The control bar needs the asset class' crash default for its slider. It changes none of the
  // eighteen numbers, which is why the caption makes no claim about the crash definition.
  const crashDefault = useCrashDefault(!hasNothing, market)

  const failure = refusalOf(statsState, seriesState)
  const problemFor = useMemo(() => problemLookup(failure), [failure])

  const rows = statisticRows(statsState.data)
  const missing = rows.filter((row) => !row.measured).length
  const rolling = rollingReturns(statsState.data)

  // The distribution: from `/series`' own values, through the pure builder. `useMemo` because a
  // 24 833-point series is binned on every render otherwise, and the deps are the payload and
  // nothing else.
  const drawnValues = seriesState.data?.values ?? null
  const histogram = useMemo(
    () => (drawnValues === null ? null : seriesHistogram(drawnValues)),
    [drawnValues],
  )
  const returnCount = histogram?.observations ?? 0

  const anchorDate = view.start ?? seriesState.data?.dates.at(0) ?? null
  const caveat = caveatFor(market)

  const warnings = new Set<string>([
    ...(statsState.data?.warnings ?? []),
    ...(seriesState.data?.warnings ?? []),
  ])

  return (
    <section aria-labelledby="statistics-heading">
      <h2 id="statistics-heading" style={headingStyle}>
        {market.name}
      </h2>
      <p style={classStyle}>
        {humaniseAssetClass(market.asset_class)} · {market.currency}
        {market.health?.last == null ? '' : ` · data to ${humanDate(market.health.last)}`}
      </p>
      <p style={noteStyle}>{market.note}</p>
      {caveat !== null && (
        <p role="note" style={caveatStyle}>
          {caveat}
        </p>
      )}

      {hasNothing ? (
        <p role="status" style={pendingStyle}>
          {isYield ? YIELD_NOT_CHARTED : NOT_STORED}
        </p>
      ) : (
        <>
          <ControlBar
            view={view}
            onChange={patch}
            crashDefault={crashDefault}
            anchorDate={anchorDate}
            onGlossary={onGlossary}
            problemFor={problemFor}
          />

          {failure !== null && (
            <p role="status" style={refusalStyle}>
              {failure.message}
            </p>
          )}

          <p style={captionStyle}>{windowCaption(statsState.data)}</p>

          {statsState.data !== null && (
            <>
              {notMeasurableCaption(missing) !== null && (
                <p role="status" style={captionStyle}>
                  {notMeasurableCaption(missing)}
                </p>
              )}

              <StatisticsTable rows={rows} onGlossary={onGlossary} />
              <RollingBlock rows={rolling} onGlossary={onGlossary} />
            </>
          )}
          {statsState.data === null && isPending(statsState) && (
            <p role="status" style={pendingStyle}>
              Loading the statistics…
            </p>
          )}

          <DistributionBlock
            histogram={histogram}
            label={`${market.name} daily return distribution`}
            observations={seriesState.data?.values.length ?? 0}
            returnCount={returnCount}
            pending={isPending(seriesState)}
            failed={seriesState.error !== null}
          />

          {warnings.size > 0 && (
            <p style={captionStyle}>
              The payloads carry these caveats: {[...warnings].join('; ')}.
            </p>
          )}
        </>
      )}
    </section>
  )
}

/** The eighteen numbers as a two-column table: the label and its "?", the value. */
function StatisticsTable({
  rows,
  onGlossary,
}: {
  readonly rows: readonly StatisticRow[]
  readonly onGlossary: (id: ExplanationId) => void
}) {
  return (
    <table aria-label="The eighteen statistics" style={tableStyle}>
      <caption style={tableCaptionStyle}>
        Every statistic the API publishes, in the order it declares them. Each carries a “?” with
        what it is, what a high or low value suggests, and what it does not tell you.
      </caption>
      <thead>
        <tr>
          <th scope="col" style={headerCellStyle}>
            Statistic
          </th>
          <th scope="col" style={headerCellStyle}>
            Value
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.key} data-statistic={row.key}>
            <th scope="row" style={rowHeaderStyle}>
              <span style={labelStyle}>
                {row.label} <Explain id={`stat:${row.key}`} onGlossary={onGlossary} />
              </span>
            </th>
            <td style={cellStyle}>
              <span style={numericStyle}>{row.value}</span>
              {row.note !== null && <span style={noteInlineStyle}> — {row.note}</span>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** The four rolling returns, recapped, with the caption that stops them being read as a series. */
function RollingBlock({
  rows,
  onGlossary,
}: {
  readonly rows: readonly RollingReturn[]
  readonly onGlossary: (id: ExplanationId) => void
}) {
  if (rows.length === 0) return null
  return (
    <section aria-labelledby="rolling-heading" style={blockStyle}>
      <h3 id="rolling-heading" style={blockHeadingStyle}>
        Rolling returns
      </h3>
      <p style={captionStyle}>{ROLLING_CAPTION}</p>
      <dl aria-label="Rolling return values" style={defListStyle}>
        {rows.map((row) => (
          <div key={row.key} style={defRowStyle} data-rolling={row.key}>
            <dt style={defLabelStyle}>
              {row.label} <Explain id={`stat:${row.key}`} onGlossary={onGlossary} />
            </dt>
            <dd style={defValueStyle}>
              <span style={numericStyle}>{row.value}</span>
              {row.note !== null && <span style={noteInlineStyle}> — {row.note}</span>}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

/**
 * The distribution, or an honest sentence about why there is none.
 *
 * Three cases, three different sentences: pending (nothing to say yet), failed (the server's refusal
 * is already on screen, so this names the consequence — no distribution) and empty (the window
 * genuinely holds no measurable return). None of them renders an empty chart frame, because a frame
 * with no bars looks like a rendering fault rather than an answer.
 */
function DistributionBlock({
  histogram,
  label,
  observations,
  returnCount,
  pending,
  failed,
}: {
  readonly histogram: HistogramShape | null
  readonly label: string
  readonly observations: number
  readonly returnCount: number
  readonly pending: boolean
  readonly failed: boolean
}) {
  return (
    <section aria-labelledby="distribution-heading" style={blockStyle}>
      <h3 id="distribution-heading" style={blockHeadingStyle}>
        Distribution of daily returns
      </h3>

      {histogram === null && pending && (
        <p role="status" style={pendingStyle}>
          Loading the curve to build the distribution…
        </p>
      )}

      {histogram === null && failed && (
        <p role="status" style={pendingStyle}>
          There is no distribution to draw: the series route refused this window, so the browser has
          no observations to bin. The statistics above come from their own route and are unaffected.
        </p>
      )}

      {histogram !== null && returnCount === 0 && (
        <p role="status" style={pendingStyle}>
          There is no distribution to draw: no two adjacent observations in this window were both
          measurable, so this history yields no daily return at all — which is not the same as a
          history of zero returns.
        </p>
      )}

      {histogram !== null && returnCount > 0 && (
        <>
          <p style={captionStyle}>
            {HISTOGRAM_BINS} equal-width bins of simple daily returns — each observation divided by
            the one before it, minus one — computed in this browser from the series route’s own
            values, not from a statistic. {ratio(observations, 0)} observations gave{' '}
            {ratio(returnCount, 0)} returns: a return needs two adjacent measurable
            observations, so a day with no value breaks the chain rather than being skipped over.
            Nothing is clipped, so the tails are the observed tails.
          </p>
          <Histogram histogram={histogram} label={label} />
        </>
      )}
    </section>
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

const caveatStyle: CSSProperties = {
  maxWidth: '48rem',
  padding: 'var(--space-2) var(--space-3)',
  borderInlineStart: 'var(--border-width-thick) solid var(--color-state-warning)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const refusalStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-3)',
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-state-negative)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
}

const pendingStyle: CSSProperties = {
  maxWidth: '48rem',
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

const tableStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-3) 0',
  borderCollapse: 'collapse',
  fontSize: 'var(--font-size-sm)',
  fontVariantNumeric: 'tabular-nums',
}

const tableCaptionStyle: CSSProperties = {
  captionSide: 'top',
  marginBlockEnd: 'var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
  textAlign: 'left',
}

const headerCellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-default)',
  textAlign: 'left',
  color: 'var(--color-text-secondary)',
  fontWeight: 'var(--font-weight-medium)',
}

const rowHeaderStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  textAlign: 'left',
  color: 'var(--color-text-secondary)',
  fontWeight: 'var(--font-weight-regular)',
}

const labelStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  color: 'var(--color-text-primary)',
  whiteSpace: 'nowrap',
}

const numericStyle: CSSProperties = {
  fontVariantNumeric: 'tabular-nums',
}

const noteInlineStyle: CSSProperties = {
  color: 'var(--color-text-muted)',
  fontVariantNumeric: 'normal',
}

const blockStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockStart: 'var(--space-4)',
}

const blockHeadingStyle: CSSProperties = {
  fontSize: 'var(--font-size-md)',
  marginBlockEnd: 'var(--space-1)',
}

const defListStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-3)',
  margin: 'var(--space-2) 0 0',
  padding: 0,
}

const defRowStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
}

const defLabelStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
}

const defValueStyle: CSSProperties = {
  margin: 0,
  fontSize: 'var(--font-size-lg)',
  fontVariantNumeric: 'tabular-nums',
}
