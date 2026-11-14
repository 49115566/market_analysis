// The left rail: every curated market, grouped by asset class, one row each.
//
// The rail is the app's navigation and its at-a-glance health report at the same time, so a row
// carries four things in a fixed order — the name (a link), a health dot, a pace badge and a
// sparkline. Three constraints shaped the markup and are worth stating because each is a way it
// could have been built wrongly:
//
// 1. **The link wraps the name only.** A `<button>` or a second `<a>` nested inside an anchor is
//    invalid HTML, and a browser that repairs it produces a row whose accessible name is the whole
//    sentence and whose hit target is the whole row. So the row is a `<li>` of sibling cells, and
//    the only anchor is the name.
//
// 2. **`health: null` is a state, not an omission.** A registry entry that has never been ingested
//    still gets a row: the promise phase 1 made (broken series are flagged, never silently dropped)
//    is kept here or broken here. A row that never landed and has *no* flags gets a muted dot that
//    says "not ingested" and no sparkline request, because there is nothing to plot — and nothing
//    recorded either. A row that never landed but *does* carry flags is graded by them (milestone
//    10): `flags` sits at the top level of `MarketRow` precisely because it is the only record of a
//    failed attempt on a series with no health row, and reading that row as a grey "not ingested"
//    would hide the one thing an operator most needs to see. `isGraded` is the single predicate the
//    dot's colour and its accessible name share, so the two cannot disagree.
//
// 3. **`measure: 'yield'` gets no pace badge (plan R5).** Every analysis route answers 409 for such
//    a series, so the badge would be a permanent error beside a permanent row. Instead the cell
//    carries `YIELD_NO_PACE`, which says the honest thing rather than leaving a blank that reads as
//    "not loaded yet".
//
// The grouping is by first appearance in the payload, not by a hard-coded class order: registry
// order is the only ordering the wire carries (`MarketsResponse`'s docstring says so), and inventing
// a second one here would let the rail disagree with the curated file. `asset_class` is typed
// `string` rather than a union on the wire, so the label map is deliberately partial and the
// fallback humanises whatever an eighth class is called instead of rendering a blank heading.
//
// Sparklines fetch one row at a time, on mount, over a one-year window (plan R2/§9 Q2). The window
// is derived from `health.last` rather than `Date.now()`: a series' own last observation is what
// "one year" means for it, and a wall-clock window would make every test that asserts a URL a time
// bomb. A failed sparkline renders nothing and leaves the row intact — the name, dot and badge are
// the row's content and the curve is decoration.

import { useEffect, useState, type CSSProperties } from 'react'

import { DEFAULT_VIEW, type Flag, type MarketRow, type PaceBand } from '../api/types'
import { series } from '../api/client'
import { humanDate, ratio } from '../format/numbers'
import { href, isPlainLeftClick, navigate, type TabId } from './router'
import { Sparkline } from './Sparkline'

/**
 * How much a data-quality flag matters, as four levels plus the never-ingested case.
 *
 * `Missing` is a separate member rather than a fifth severity because it is not a property of any
 * flag: it is the absence of a health row, and it should not be able to collide with a flag name.
 */
export type Severity = 'ok' | 'info' | 'warning' | 'problem'

/**
 * Every one of the thirteen flags, with its severity — **total by construction**.
 *
 * A `Record<Flag, …>` rather than a partial map: a flag added to the backend and mirrored in
 * `api/types.ts` is a compile error here until someone decides how bad it is, which is exactly the
 * review moment a new flag deserves. Without totality a new flag would render as an unmarked dot.
 *
 * The judgement: a flag is a `problem` when the stored numbers are wrong or missing
 * (`non_positive_price`, `duplicate_dates`, `out_of_order_dates`, `all_sources_failed`), a `warning`
 * when the record is thinner or rougher than it should be, and `info` when it is a known,
 * documented property of the source that a reader should know but not fear — `price_only` and
 * `yield_series` are the two that matter most, because they are on most rows and on the one row
 * that cannot be analysed at all.
 */
export const FLAG_SEVERITY: Readonly<Record<Flag, Severity>> = {
  non_positive_price: 'problem',
  extreme_move: 'warning',
  duplicate_dates: 'problem',
  out_of_order_dates: 'problem',
  long_gap: 'warning',
  stale: 'warning',
  short_history: 'info',
  truncated_source: 'warning',
  price_only: 'info',
  adjustment_changed: 'warning',
  yield_series: 'info',
  all_sources_failed: 'problem',
  unverified: 'info',
}

/** Severity ordering, worst last, for folding a row's flags into one dot. */
const SEVERITY_RANK: Readonly<Record<Severity, number>> = {
  ok: 0,
  info: 1,
  warning: 2,
  problem: 3,
}

/** The dot's colour per severity; `missing` has no severity and gets the muted text colour. */
const SEVERITY_COLOUR: Readonly<Record<Severity, string>> = {
  ok: 'var(--color-state-positive)',
  info: 'var(--color-state-info)',
  warning: 'var(--color-state-warning)',
  problem: 'var(--color-state-negative)',
}

/** The noun a row's flags are counted with, per worst severity. */
const SEVERITY_NOUN: Readonly<Record<Severity, string>> = {
  ok: 'note',
  info: 'note',
  warning: 'warning',
  problem: 'problem',
}

/**
 * The seven asset classes the curated registry holds, and their display names.
 *
 * Partial on purpose: `MarketRow.asset_class` is `string` on the wire, so a total `Record<string,
 * string>` is impossible and a closed union would be a second copy of the registry. An eighth class
 * falls through to `humaniseAssetClass` rather than to a blank heading.
 */
export const ASSET_CLASS_LABELS: Readonly<Record<string, string>> = {
  equity: 'Equity',
  bond: 'Bonds',
  commodity: 'Commodities',
  real_asset: 'Real assets',
  currency: 'Currency',
  crypto: 'Crypto',
  rate: 'Rates',
}

/**
 * What a yield series' badge cell says instead of a band (plan R5).
 *
 * Exported so the test asserts the same string the component renders rather than a copy of it, and
 * so a later screen showing the same refusal can reuse the wording.
 */
export const YIELD_NO_PACE = 'No buy pace: a yield is not a price'

/** A band's short label. Short because the cell is ~6rem wide; the "?" explains the band itself. */
export const PACE_BAND_LABELS: Readonly<Record<PaceBand, string>> = {
  very_slow: 'very slow',
  slow: 'slow',
  steady: 'steady',
  fast: 'fast',
  very_fast: 'very fast',
}

/** `real_asset` → `Real asset`; the fallback for an asset class this module has no label for. */
export function humaniseAssetClass(assetClass: string): string {
  return ASSET_CLASS_LABELS[assetClass] ?? humanise(assetClass)
}

/**
 * `long_gap` → `long gap`. Used for flags, which are the other free-text-ish names on the wire.
 *
 * Exported because the Data & quality tab shows flags this build has no glossary entry for — a flag
 * added to the backend before the frontend knows it — and it must spell such a name the way the
 * rail's health label already does. A second three-line copy there would be the drift this module
 * exists to prevent; two spellings of one flag name would let two screens disagree about it.
 */
export function humanise(name: string): string {
  return name.replaceAll('_', ' ')
}

export interface AssetGroup {
  /** The wire's own spelling of the class, kept for a key or a filter. */
  readonly assetClass: string
  readonly label: string
  readonly markets: readonly MarketRow[]
}

/**
 * Group rows by asset class, in first-appearance order, keeping within-group payload order.
 *
 * Exported and pure so the grouping is tested without a render: registry order is a fact about the
 * payload, and a component test would have to re-derive it from the DOM to say so.
 */
export function groupByAssetClass(markets: readonly MarketRow[]): readonly AssetGroup[] {
  const groups = new Map<string, MarketRow[]>()
  for (const market of markets) {
    const existing = groups.get(market.asset_class)
    if (existing === undefined) groups.set(market.asset_class, [market])
    else existing.push(market)
  }
  return [...groups].map(([assetClass, rows]) => ({
    assetClass,
    label: humaniseAssetClass(assetClass),
    markets: rows,
  }))
}

/** A row's overall severity: the worst of its flags, or `ok` when it has none. */
export function rowSeverity(market: MarketRow): Severity {
  let worst: Severity = 'ok'
  for (const flag of market.flags) {
    const severity = FLAG_SEVERITY[flag as Flag]
    // A flag the frontend does not know about cannot be graded, so it is treated as a warning
    // rather than silently ignored: an unknown flag is a drift between the two vocabularies.
    if (severity === undefined) return 'warning'
    if (SEVERITY_RANK[severity] > SEVERITY_RANK[worst]) worst = severity
  }
  return worst
}

/**
 * Whether a row's flags are the thing to grade, or whether it is simply "not ingested".
 *
 * The one predicate `healthLabel` and `HealthDot` share, so the dot's colour and its spoken name
 * cannot disagree about which state a row is in.
 *
 * `health === null` with **no** flags is the plain never-ingested state: nothing landed and nothing
 * was recorded as failing, so there is no severity to grade and the dot is muted. `health === null`
 * *with* flags is a row whose fetch was attempted and failed — `unverified` +
 * `all_sources_failed`, in the one case the top-level `flags` array exists for — and grading it is
 * the whole point (milestone 10): a market a source never answered for must be flagged where the
 * person can see it rather than shown as a quiet grey row.
 */
export function isGraded(market: MarketRow): boolean {
  return market.health !== null || market.flags.length > 0
}

/**
 * The health dot's accessible name.
 *
 * A row that is not graded at all (`isGraded` false) is "not ingested" — the state, not a warning
 * about the data. Otherwise the name counts the flags and names them, so a screen-reader user gets
 * the same information the colour gives a sighted one. `price_only` alone therefore reads as one
 * note, never as a problem, and a never-landed row with `unverified` + `all_sources_failed` reads as
 * one problem naming both.
 */
export function healthLabel(market: MarketRow): string {
  if (!isGraded(market)) return 'Health: not ingested'
  if (market.flags.length === 0) return 'Health: good'
  const severity = rowSeverity(market)
  const noun = SEVERITY_NOUN[severity]
  const plural = market.flags.length === 1 ? noun : `${noun}s`
  const names = market.flags.map(humanise).join(', ')
  return `Health: ${market.flags.length} ${plural}: ${names}`
}

/** The ISO date one calendar year before `value`, clamping 29 February to 28 February. */
export function yearBefore(value: string): string {
  const date = new Date(`${value}T00:00:00Z`)
  if (Number.isNaN(date.getTime())) return value
  const year = date.getUTCFullYear() - 1
  const month = date.getUTCMonth()
  const day = date.getUTCDate()
  // 29 February in a non-leap year would roll to 1 March, which would be a *later* start.
  const clamped = month === 1 && day === 29 ? 28 : day
  return new Date(Date.UTC(year, month, clamped)).toISOString().slice(0, 10)
}

/** Whether a row can be plotted at all: it landed, and it is a price rather than a yield. */
function canSparkline(market: MarketRow): boolean {
  return market.health?.last != null && market.measure !== 'yield'
}

/**
 * The one-year window a row's sparkline is drawn over, or `null` when there is nothing to ask for.
 *
 * Derived from the data's last observation, never the wall clock — see the module comment.
 */
export function sparklineWindow(market: MarketRow): { start: string; end: string } | null {
  if (!canSparkline(market)) return null
  const last = market.health?.last
  if (last === null || last === undefined) return null
  return { start: yearBefore(last), end: last }
}

interface SparklineState {
  readonly status: 'loading' | 'failed' | 'ready'
  readonly values: readonly (number | null)[]
}

const LOADING: SparklineState = { status: 'loading', values: [] }

/**
 * One row's sparkline: fetch once on mount, then draw.
 *
 * The state machine has three members so the row's height does not jump as the curve arrives: a
 * loading row and a failed one both occupy the same box. `client.ts` takes no `AbortSignal`, so the
 * effect's `ignore` flag is what keeps a late response from setting state on an unmounted row —
 * the fetch still completes, it is simply not listened to.
 */
function RailSparkline({ market }: { readonly market: MarketRow }) {
  const [state, setState] = useState<SparklineState>(LOADING)
  // Named `span` rather than `window`: the global is what `client.ts` reads, and shadowing it in a
  // component is the kind of thing a later edit trips over.
  const span = sparklineWindow(market)
  const start = span?.start
  const end = span?.end

  useEffect(() => {
    if (start === undefined || end === undefined) return
    let ignore = false
    void series(market.id, { ...DEFAULT_VIEW, start, end }).then((result) => {
      if (ignore) return
      setState(
        result.ok
          ? { status: 'ready', values: result.data.values }
          : { status: 'failed', values: [] },
      )
    })
    return () => {
      ignore = true
    }
  }, [market.id, start, end])

  if (!canSparkline(market)) return <span style={sparklineBoxStyle} aria-hidden="true" />
  return (
    <span style={sparklineBoxStyle} data-status={state.status}>
      {state.status === 'ready' && <Sparkline values={state.values} />}
    </span>
  )
}

const sparklineBoxStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  width: '4rem',
  height: '1.125rem',
  flex: '0 0 auto',
}

const rowStyle: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 'var(--space-2)',
  padding: 'var(--space-1) var(--space-2)',
  borderRadius: 'var(--radius-sm)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-data)',
}

const nameStyle: CSSProperties = {
  flex: '1 1 auto',
  minWidth: 0,
  overflow: 'hidden',
  textOverflow: 'ellipsis',
  whiteSpace: 'nowrap',
  color: 'var(--color-text-primary)',
  textDecoration: 'none',
}

const currentNameStyle: CSSProperties = {
  ...nameStyle,
  color: 'var(--color-state-info)',
  fontWeight: 'var(--font-weight-semibold)',
}

const dotStyle: CSSProperties = {
  display: 'inline-block',
  width: '0.5rem',
  height: '0.5rem',
  borderRadius: 'var(--radius-pill)',
  flex: '0 0 auto',
}

const badgeStyle: CSSProperties = {
  flex: '0 0 auto',
  padding: '0 var(--space-1)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-pill)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
  whiteSpace: 'nowrap',
}

const noBadgeStyle: CSSProperties = {
  flex: '0 0 auto',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
  whiteSpace: 'nowrap',
}

/** The health dot. `role="img"` because the colour is the whole content and needs a name. */
function HealthDot({ market }: { readonly market: MarketRow }) {
  // `null` severity is the muted never-ingested dot, and it is reachable only for a row with no
  // flags to grade — see `isGraded`, which the label reads too.
  const severity = isGraded(market) ? rowSeverity(market) : null
  const colour = severity === null ? 'var(--color-text-muted)' : SEVERITY_COLOUR[severity]
  return (
    <span
      role="img"
      aria-label={healthLabel(market)}
      title={healthLabel(market)}
      style={{ ...dotStyle, background: colour }}
    >
      {/* The dot is drawn by its background so it keeps its shape at any font size. */}
    </span>
  )
}

/** The pace badge, or the yield note, or a `null`-band note — three different facts. */
function PaceCell({ market }: { readonly market: MarketRow }) {
  const badge = market.badge
  if (badge === null) {
    // A yield series has no badge at all (plan R5); anything else with no badge is unmeasured.
    const label = market.measure === 'yield' ? YIELD_NO_PACE : 'No buy pace'
    return (
      <span style={noBadgeStyle} title={label}>
        {label}
      </span>
    )
  }
  const band = badge.band
  const label = band === null ? 'not measurable' : PACE_BAND_LABELS[band]
  const score = badge.score === null ? 'unscored' : ratio(badge.score, 2)
  const asOf = badge.as_of === null ? 'no read date' : humanDate(badge.as_of)
  const spoken = band === null ? label : `${label} (score ${score})`
  return (
    <span
      role="img"
      aria-label={`Buy pace: ${spoken}, as of ${asOf}`}
      title={`Buy pace: ${spoken}, as of ${asOf}`}
      style={badgeStyle}
    >
      {label}
    </span>
  )
}

export interface LeftRailProps {
  readonly markets: readonly MarketRow[]
  readonly currentMarketId: string | null
  /** The query string to preserve on every link — milestone 8's view, verbatim. */
  readonly search?: string
  /** Which tab a row's link should open; the shell keeps the reader on the tab they were on. */
  readonly tab?: TabId
  /** Open the add-market panel. Required on purpose: see `ADD_MARKET_LABEL`. */
  readonly onAddMarket: () => void
}

/**
 * The rail's add-market entry point, spelled once.
 *
 * Required rather than optional, following `Explain`'s decision 4: the description's left-rail line
 * ends "an 'add market' entry point", so a rail without one is a rail that does not do its job, and
 * an optional prop would let a call site ship that silently. A call site that genuinely wants no
 * entry point has to pass a no-op where review can see it.
 */
export const ADD_MARKET_LABEL = 'Add a market'

/**
 * The rail: seven groups, one row per market, and the add-market entry point.
 *
 * The rows are real anchors carrying real `href`s, so a middle click, a copy-link and a deep link
 * all work without JavaScript. A plain left click is intercepted and routed (`isPlainLeftClick`),
 * which is the only place the app takes over from the browser.
 *
 * The entry point is a `<button type="button">` and deliberately **not** a `<li>` in any group and
 * not an `<a>`: it is not a market, so it must not be reachable by "the rail's links" (the spike's
 * counts and the tests' link assertions both mean markets) and it must not appear as a row with a
 * health dot it has no health for. It sits above the first group, where a navigation list's "new"
 * action belongs.
 */
export function LeftRail({
  markets,
  currentMarketId,
  search = '',
  tab = 'overview',
  onAddMarket,
}: LeftRailProps) {
  const groups = groupByAssetClass(markets)

  return (
    <nav aria-label="Markets" style={railStyle}>
      <button type="button" onClick={onAddMarket} style={addButtonStyle}>
        {ADD_MARKET_LABEL}
      </button>
      {groups.map((group) => (
        <section key={group.assetClass} aria-labelledby={`rail-${group.assetClass}`}>
          <h2 id={`rail-${group.assetClass}`} style={groupHeadingStyle}>
            {group.label}
          </h2>
          <ul style={listStyle}>
            {group.markets.map((market) => {
              const current = market.id === currentMarketId
              const target = href(market.id, tab, search)
              return (
                <li key={market.id} style={rowStyle}>
                  <a
                    href={target}
                    aria-current={current ? 'page' : undefined}
                    onClick={(event) => {
                      if (!isPlainLeftClick(event)) return
                      event.preventDefault()
                      navigate(target)
                    }}
                    style={current ? currentNameStyle : nameStyle}
                  >
                    {market.name}
                  </a>
                  <HealthDot market={market} />
                  <PaceCell market={market} />
                  <RailSparkline market={market} />
                </li>
              )
            })}
          </ul>
        </section>
      ))}
    </nav>
  )
}

const railStyle: CSSProperties = {
  gridArea: 'rail',
  overflowY: 'auto',
  padding: 'var(--space-3) var(--space-2)',
  borderInlineEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  background: 'var(--color-surface-raised)',
}

// Full width and first in the rail, so it reads as the list's own action rather than as one row's.
const addButtonStyle: CSSProperties = {
  display: 'block',
  width: '100%',
  padding: 'var(--space-1) var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'transparent',
  color: 'var(--color-text-secondary)',
  font: 'inherit',
  fontSize: 'var(--font-size-sm)',
  textAlign: 'left',
  cursor: 'pointer',
}

// `h2` rather than a heading level faked with a div: the groups are what the rail's landmarks are
// labelled by, and a screen-reader user can jump between them.
const groupHeadingStyle: CSSProperties = {
  marginBlock: 'var(--space-3) var(--space-1)',
  paddingInlineStart: 'var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
  fontWeight: 'var(--font-weight-medium)',
  letterSpacing: 'var(--font-tracking-wide)',
  textTransform: 'uppercase',
}

const listStyle: CSSProperties = {
  margin: 0,
  padding: 0,
  listStyle: 'none',
}
