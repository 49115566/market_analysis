// Overview, live: the chart, the eleven controls, and the small readout beside them.
//
// This is phase 6's exit condition in one screen. The tab holds **one** `ViewState` (plan D7's
// twelve-field mirror of `SeriesViewQuery`), writes it to the URL, and lets every control change
// what is drawn and what is read out. Five decisions shape what it renders — and the first four are
// now *implemented elsewhere*, so each one points at the module that owns it rather than restating
// it here:
//
// 1. **The URL is the view's storage, and `replace` is how it is written** — `useView` in
//    `screens/useView.ts`. The `replace`, the location compare that stops the effect storming and
//    the mount-is-the-read seeding all live there, because every tab of phase 7 writes the same
//    mirror and four copies of it would be four places for the guard to go missing.
//
// 2. **The query string is the identity of a request** — `useSlot` in `screens/useView.ts`. The
//    hook depends on `toQuery(view)` (a string) and parses it back with `fromQuery` inside the
//    effect, so the dependency list is complete and stable. The consequence is a rule for this
//    file: the loaders passed to `useSlot` are module-level client functions (`series`, `stats`,
//    `loadEpisodesBoth`), never closures built in render.
//
// 3. **Three independent result slots** — one `useSlot` per route, also in `screens/useView.ts`. A
//    failed `stats` must not blank the chart, and a refused `series` must not hide the bar; each
//    slot keeps its own data and its own failure, and the readout renders whatever is available. A
//    slot keeps its previous payload while a request is pending and drops it on **any** failure.
//
// 4. **`/episodes?both=true` is fetched under the default crash *kind*** — `episodesQueryView` and
//    `episodesFor` in `screens/episodeSelection.ts`. D5 buys an instant flip between the two
//    definitions, and it only pays if flipping the switch does not re-request: `episodesFor` reads
//    the payload's own table when its `view.crash` agrees with the current one and the `alternate`
//    table when it does not. A changed threshold still re-requests, because a threshold changes
//    which episodes exist. That is why the tab still computes its own `episodesKey`.
//
// 5. **The readout reads payloads, never the view** — and this one stays here, because
//    `readoutLines` is this screen's text. `axis` is display-only (§4.2), so the readout is a
//    function of the `series`/`stats`/`episodes` responses alone — which is the sharpest claim
//    `OverviewTab.test.tsx` makes: the text is identical under `linear` and `log`.
//
// What stays in the file deliberately, with the extraction behind it: `hasNothing` (each tab
// decides what it has to ask for, and this screen's answer is a `yield` or a never-ingested row),
// the two honest-absence sentences, `caveatFor`, `readoutLines` and the whole render.
//
// What this milestone deliberately leaves out: the 18-statistic block, the episode table and the
// backtest (phase 7's other tabs), and the glossary *page* — `onGlossary` is a documented no-op here
// and phase 8 routes it.
//
// A `yield` market never requests anything (plan R5): every analysis route answers it with a 409,
// so the tab says so in one honest panel rather than drawing an empty chart and three refusals.
// Passing `hasNothing` to the hooks as their `enabled` flag is what makes "requests nothing" true of
// the network rather than only of the rendering.


import { useCallback, useMemo, type CSSProperties } from 'react'

import type { IsoDate, MarketRow, StatsResponse } from '../api/types'
import { series, stats } from '../api/client'
import { buildOption } from '../charts/option'
import { MarketChart } from '../charts/MarketChart'
import { ControlBar } from '../controls/ControlBar'
import { toQuery } from '../controls/view'
import { delta, humanDate, level, percent, ratio } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'
import { humaniseAssetClass } from '../shell/LeftRail'
import { episodesFor, episodesQueryView, type EpisodeSelection } from './episodeSelection'
import {
  isPending,
  loadEpisodesBoth,
  problemLookup,
  refusalOf,
  useCrashDefault,
  useSlot,
  useView,
  useWindowChange,
} from './useView'

/** What the tab says when the market has never landed a bar, so there is nothing to ask for. */
export const NOT_STORED =
  'No data has been ingested for this market yet, so there is no curve, no statistics and no episodes to show. It stays in the rail so the gap is visible; running the ingest is what fills it.'

/** What the tab says instead of charting a yield (plan R5). */
export const YIELD_NOT_CHARTED =
  'This is a yield, not a price, so there is no curve to draw here: the series, statistics and episode routes all refuse it rather than treat a rate as a price. The chart, the control bar and the readout are therefore absent, and this is the honest answer rather than a failure.'

/** A number the readout prints beside its label, formatted once by `format/numbers`. */
interface ReadoutLine {
  readonly label: string
  readonly value: string
}

/**
 * Everything the readout says, as label/value pairs, from payloads only.
 *
 * Exported and pure for the same reason `caveatFor` is: the claim "the readout does not change with
 * the axis" is a fact about this function, and asserting it on the returned lines is sharper than
 * scraping the DOM twice.
 *
 * The moving-average line is deliberately labelled "as reported by /stats". `/series` returns the
 * **windowed** values while the pipeline computes `moving_average_level` over the pre-window
 * series, so the drawn overlay's last point equals this number exactly when the view has no
 * `start` (the gap `option.ts` records). Printing the published figure under that label and the
 * drawn endpoint under another would make the difference visible; printing the published figure and
 * claiming it is the line's endpoint would not.
 */
export function readoutLines(
  seriesResponse: {
    readonly dates: readonly IsoDate[]
    readonly warnings: readonly string[]
  } | null,
  statsResponse: StatsResponse | null,
  selection: EpisodeSelection,
): readonly ReadoutLine[] {
  const lines: ReadoutLine[] = []
  if (seriesResponse !== null) {
    lines.push({ label: 'Points drawn', value: String(seriesResponse.dates.length) })
  }
  if (statsResponse !== null) {
    lines.push({
      label: 'First observation',
      value: `${humanDate(statsResponse.first_date)} at ${level(statsResponse.first_level)}`,
    })
    lines.push({
      label: 'Last observation',
      value: `${humanDate(statsResponse.last_date)} at ${level(statsResponse.last_level)}`,
    })
    lines.push({
      label: 'Moving average, as reported by /stats',
      value:
        statsResponse.moving_average_level === null
          ? 'no overlay in this view'
          : `${level(statsResponse.moving_average_level)} (${delta(statsResponse.moving_average_gap, (value) => percent(value, 2))} from the last level)`,
    })
  }
  lines.push({ label: 'Episodes in this window', value: String(selection.episodes.length) })
  lines.push({
    label: 'Crash definition',
    value:
      selection.threshold !== null
        ? `percentage fall of ${percent(selection.threshold, 0)}`
        : selection.volatilityK !== null
          ? `${ratio(selection.volatilityK, 1)} times rolling volatility`
          : 'not reported by this payload',
  })

  const warnings = new Set<string>([
    ...(seriesResponse?.warnings ?? []),
    ...(statsResponse?.warnings ?? []),
  ])
  lines.push({
    label: 'Warnings',
    value: warnings.size === 0 ? 'none' : [...warnings].join('; '),
  })
  return lines
}

/**
 * The caveat a market's own record implies, or `null` when it implies none.
 *
 * Two facts, stated in one line each rather than folded into a footnote: `is_context` marks a series
 * that is in the rail to be *compared against* rather than bought, and `measure: 'yield'` marks one
 * whose analysis routes all answer 409. Both are properties of the registry entry, not of this
 * milestone's rendering, so they are read off the row.
 */
export function caveatFor(market: MarketRow): string | null {
  if (market.measure === 'yield') {
    return 'This is a yield, not a price: drawdown, return and volatility are not defined on it, so the analysis tabs will refuse it rather than guess.'
  }
  if (market.is_context) {
    return 'This is a context series: it is here to be compared against, not as something to own.'
  }
  return null
}

export interface OverviewTabProps {
  readonly market: MarketRow
  /** The route's query string (`''` or `?...`), which is where the view lives. */
  readonly search?: string
}

export function OverviewTab({ market, search = '' }: OverviewTabProps) {
  // One view, one URL mirror, one fetch per slot: all four come from `useView`, the pattern this
  // tab's tests proved and the other four tabs inherit (plan D4).
  const { view, query, patch } = useView({ marketId: market.id, tab: 'overview', search })
  const isYield = market.measure === 'yield'
  // Two markets have nothing to request at all: a yield, which every analysis route refuses (R5),
  // and one that has never been ingested, whose series route has no rows to answer with. Requesting
  // either would turn an honest absence into three refusals — so the flag is handed to every hook
  // rather than checked after a request is in flight.
  const hasNothing = isYield || market.health === null

  // The episodes request keeps its own key: `both=true` is fetched under the *default* crash kind,
  // so the request string and the view `episodesFor` is asked about deliberately disagree about
  // exactly one field (D5, `episodeSelection.ts`).
  const episodesKey = toQuery(episodesQueryView(view))

  const seriesState = useSlot(!hasNothing, market.id, query, series)
  const statsState = useSlot(!hasNothing, market.id, query, stats)
  const episodesState = useSlot(!hasNothing, market.id, episodesKey, loadEpisodesBoth)
  const crashDefault = useCrashDefault(!hasNothing, market)
  const onWindowChange = useWindowChange(patch)

  // --- What is drawn --------------------------------------------------------------------------
  const selection = useMemo(
    () => episodesFor(episodesState.data, view),
    [episodesState.data, view],
  )
  const drawnSeries = seriesState.data
  const option = useMemo(
    () =>
      drawnSeries === null
        ? null
        : buildOption(view, drawnSeries, selection.episodes),
    [view, drawnSeries, selection.episodes],
  )

  const failure = refusalOf(seriesState, statsState, episodesState)
  const problemFor = useMemo(() => problemLookup(failure), [failure])
  const lines = readoutLines(seriesState.data, statsState.data, selection)
  const anchorDate = view.start ?? seriesState.data?.dates.at(0) ?? null
  const caveat = caveatFor(market)

  // The phase-8 seam: the glossary *page* does not exist yet, so the link is a documented no-op
  // rather than a dead route. `Explain` takes it as a required prop precisely so a call site has to
  // say this out loud.
  const onGlossary = useCallback((_id: ExplanationId) => {}, [])

  return (
    <section aria-labelledby="overview-heading">
      <h2 id="overview-heading" style={headingStyle}>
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

          {option !== null && (
            <MarketChart
              option={option}
              label={`${market.name} chart`}
              onWindowChange={onWindowChange}
            />
          )}

          {option === null && isPending(seriesState) && (
            <p role="status" style={pendingStyle}>
              Loading the curve…
            </p>
          )}

          {seriesState.data !== null && (
            <dl aria-label="What is drawn" style={readoutStyle}>
              {lines.map((line) => (
                <div key={line.label} style={readoutRowStyle}>
                  <dt style={readoutLabelStyle}>{line.label}</dt>
                  <dd style={readoutValueStyle}>{line.value}</dd>
                </div>
              ))}
            </dl>
          )}

          <p style={pendingStyle}>
            The 18-statistic block, the episode table and the backtest live on the other tabs, and
            phase 7 builds them.
          </p>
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

const readoutStyle: CSSProperties = {
  maxWidth: '48rem',
  margin: 0,
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  fontSize: 'var(--font-size-sm)',
}

const readoutRowStyle: CSSProperties = {
  display: 'flex',
  gap: 'var(--space-2)',
  lineHeight: 'var(--font-line-height-data)',
}

const readoutLabelStyle: CSSProperties = {
  flex: '0 0 16rem',
  color: 'var(--color-text-secondary)',
}

const readoutValueStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text-primary)',
  fontVariantNumeric: 'tabular-nums',
}
