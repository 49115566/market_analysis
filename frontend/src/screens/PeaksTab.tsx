// Peaks & crashes: the episode table, the peak list, and rows that zoom the chart.
//
// This is the phase's exit condition in one screen — "episode rows that zoom the chart" — and it is
// assembled almost entirely from what earlier milestones shipped:
//
//   * `useView`, `useSlot`, `useCrashDefault`, `useWindowChange` (`screens/useView.ts`) own the view,
//     the URL mirror, one fetch per slot and the drag debounce. Nothing about a request is spelled
//     here, and the loaders are module-level client functions (`series`, `peaks`,
//     `loadEpisodesBoth`) because `useSlot` depends on the query string rather than on the view.
//   * `episodesFor`/`episodesQueryView` (`screens/episodeSelection.ts`) own D5: `/episodes?both=true`
//     is fetched under the default crash kind and the switch is served from `alternate`, so flipping
//     the definition is instant and a changed threshold is the only thing that re-requests.
//   * `buildOption`/`MarketChart` draw the same chart Overview draws, unchanged, with the episodes'
//     shading coming from the table the reader is looking at.
//   * `ControlBar` is reused as-is, including its per-field refusal marking.
//
// Four decisions belong to this screen:
//
// 1. **There are three slots, and there is deliberately no `stats` slot.** This tab reads series,
//    peaks and episodes; the 18 statistics live on their own tab. `useView`'s `refusalOf` is
//    variadic for exactly this shape, and the absence is also why this tab does not wear the
//    "Moving average, as reported by /stats" caveat Overview does — but it still passes the view's
//    `moving_average` to the chart, which computes the overlay itself.
//
// 2. **A row click writes `start`/`end` through `patch`, not through `useWindowChange`.** The
//    debounce exists for a drag's frame storm; a click is one discrete gesture, and delaying it would
//    make the zoom feel broken. `end: null` clears the end when an episode is unrecovered and not even
//    the last observation is known.
//
// 3. **Each slot renders independently.** The episode table draws as soon as the episodes land even
//    if the peaks are still in flight, and vice versa, each pending block naming what it is waiting
//    for. A single "loading" panel over the whole tab would hide a table that is already correct.
//
// 4. **The caption states what produced the numbers** — which crash definition (from the
//    `EpisodeSelection` pair, never a borrowed label), which window is in force, and how wide the peak
//    window is (from the payload's `window_years`, never a literal). That is the visible half of the
//    plan's D2: a changed server constant changes the sentence on this screen.
//
// The `yield` and never-ingested short-circuits are inherited from Overview rather than paraphrased:
// `NOT_STORED` and `YIELD_NOT_CHARTED` are imported, and the flag is handed to every hook as its
// `enabled` argument so a market with nothing to analyse issues **no request at all** (D12/R6).
//
// `onGlossary` is a documented no-op here, following `OverviewTab`'s seam: the glossary page is
// phase 8's, and `Explain` takes the callback as a required prop precisely so a call site says where
// the link goes out loud.
//
// What this deliberately leaves out: the warnings line. The rail carries the data-quality flags and
// Overview carries the merged series/stats warnings; repeating them here would be a fourth place to
// keep in step without adding a fact this tab's reader needs.

import { useCallback, useMemo, type CSSProperties } from 'react'

import type { IsoDate, MarketRow } from '../api/types'
import { peaks, series } from '../api/client'
import { buildOption } from '../charts/option'
import { MarketChart } from '../charts/MarketChart'
import { ControlBar } from '../controls/ControlBar'
import { toQuery } from '../controls/view'
import { humanDate, percent, ratio } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'
import { humaniseAssetClass } from '../shell/LeftRail'
import { EpisodeTable } from './EpisodeTable'
import { caveatFor, NOT_STORED, YIELD_NOT_CHARTED } from './OverviewTab'
import { PeakTable, windowWidthPhrase } from './PeakTable'
import { episodesFor, episodesQueryView } from './episodeSelection'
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

/** How the crash definition reads in a sentence, or an honest admission that it was not reported. */
function crashPhrase(threshold: number | null, volatilityK: number | null): string {
  if (threshold !== null) return `a percentage fall of ${percent(threshold, 0)}`
  if (volatilityK !== null) return `${ratio(volatilityK, 1)} times rolling volatility`
  return 'not reported by this payload'
}

/** The window in force, as the caption states it. */
function windowPhrase(start: IsoDate | null, end: IsoDate | null): string {
  if (start === null && end === null) return 'the whole stored history'
  if (start !== null && end !== null) return `${humanDate(start)} to ${humanDate(end)}`
  if (start !== null) return `${humanDate(start)} to the last observation`
  return `the first observation to ${humanDate(end)}`
}

export interface PeaksTabProps {
  readonly market: MarketRow
  /** The route's query string (`''` or `?...`), which is where the view lives. */
  readonly search?: string
  /** Where an explanation's glossary link goes. Required — see `Explain`'s decision 4. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The Peaks & crashes tab.
 *
 * The dates a row click writes are the row's own — an episode's peak and recovery (or the series'
 * last observation while it is still open), a peak/trough row's `window_start`/`window_end` — because
 * those are observation dates from the series, so the chart lands on a bar rather than between two.
 */
export function PeaksTab({ market, search = '', onGlossary }: PeaksTabProps) {
  const { view, query, patch } = useView({ marketId: market.id, tab: 'peaks', search })
  const isYield = market.measure === 'yield'
  // Two markets have nothing to request: a yield, which every analysis route refuses (R6), and one
  // that has never been ingested, whose routes have no rows to answer with. The flag is every hook's
  // `enabled`, so "requests nothing" is true of the network and not only of the rendering.
  const hasNothing = isYield || market.health === null

  // The episodes request keeps its own key: `both=true` is fetched under the *default* crash kind, so
  // the request string and the view `episodesFor` is asked about disagree about exactly one field.
  const episodesKey = toQuery(episodesQueryView(view))

  const seriesState = useSlot(!hasNothing, market.id, query, series)
  const peaksState = useSlot(!hasNothing, market.id, query, peaks)
  const episodesState = useSlot(!hasNothing, market.id, episodesKey, loadEpisodesBoth)
  const crashDefault = useCrashDefault(!hasNothing, market)
  const onWindowChange = useWindowChange(patch)

  const selection = useMemo(
    () => episodesFor(episodesState.data, view),
    [episodesState.data, view],
  )
  const drawnSeries = seriesState.data
  const option = useMemo(
    () => (drawnSeries === null ? null : buildOption(view, drawnSeries, selection.episodes)),
    [view, drawnSeries, selection.episodes],
  )

  const failure = refusalOf(seriesState, peaksState, episodesState)
  const problemFor = useMemo(() => problemLookup(failure), [failure])
  const anchorDate = view.start ?? seriesState.data?.dates.at(0) ?? null
  const lastDate = seriesState.data?.dates.at(-1) ?? null
  const caveat = caveatFor(market)

  // A row's window, written straight into the view: one gesture, one write, no debounce.
  const onZoom = useCallback(
    (start: IsoDate, end: IsoDate | null) => {
      patch({ start, end })
    },
    [patch],
  )

  return (
    <section aria-labelledby="peaks-heading">
      <h2 id="peaks-heading" style={headingStyle}>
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

          {/* What produced the numbers: the definition, the window and the peak window's width. */}
          <p style={captionStyle}>
            Episodes found under {crashPhrase(selection.threshold, selection.volatilityK)}, over{' '}
            {windowPhrase(view.start, view.end)}. The peak/trough rows are scanned over one calendar
            window of{' '}
            {peaksState.data === null
              ? 'the width this payload states'
              : windowWidthPhrase(peaksState.data.window_years)}{' '}
            each, so a narrow enough window has no row in it — and flipping the crash definition
            swaps the episode table without asking the server again.
          </p>

          {episodesState.data !== null && (
            <EpisodeTable
              episodes={selection.episodes}
              threshold={selection.threshold}
              volatilityK={selection.volatilityK}
              lastDate={lastDate}
              onZoom={onZoom}
              onGlossary={onGlossary}
            />
          )}
          {episodesState.data === null && isPending(episodesState) && drawnSeries !== null && (
            <p role="status" style={pendingStyle}>
              Loading the episodes…
            </p>
          )}

          {peaksState.data !== null && (
            <PeakTable
              windowYears={peaksState.data.window_years}
              allTimeHigh={peaksState.data.all_time_high}
              rows={peaksState.data.peak_trough}
              onZoom={onZoom}
              onGlossary={onGlossary}
            />
          )}
          {peaksState.data === null && isPending(peaksState) && drawnSeries !== null && (
            <p role="status" style={pendingStyle}>
              Loading the peak list…
            </p>
          )}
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
