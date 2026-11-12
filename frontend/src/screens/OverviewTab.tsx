// Overview, live: the chart, the eleven controls, and the small readout beside them.
//
// This is phase 6's exit condition in one screen. The tab holds **one** `ViewState` (plan D7's
// twelve-field mirror of `SeriesViewQuery`), writes it to the URL, and lets every control change
// what is drawn and what is read out. Five decisions shape the file:
//
// 1. **The URL is the view's storage, and `replace` is how it is written.** Each change rewrites
//    `?<toQuery(view)>` with `history.replaceState` (via `navigate(..., { replace: true })`), so a
//    slider drag does not flood the back stack; the cost, accepted in the plan (§9 Q2), is that
//    Back does not undo a control. The write is guarded by comparing against
//    `pathname + search`, so the effect cannot storm: after a write the location already equals
//    the target and the next pass is a no-op.
//
// 2. **The query string is the identity of a request.** Each fetch effect depends on
//    `toQuery(view)` — a string — rather than on the `view` object, and parses it back with
//    `fromQuery` inside the effect. That is what makes the dependency list complete and stable
//    (an object literal rebuilt every render would re-request on every keystroke), and it is the
//    house pattern `LeftRail` established with its `ignore` flag.
//
// 3. **Three independent result slots.** A failed `stats` must not blank the chart, and a refused
//    `series` must not hide the bar: each of series, stats and episodes keeps its own data and its
//    own failure, and the readout renders whatever is available. The previous curve is kept while a
//    new window loads (so a control change does not flash an empty box) and cleared when the request
//    is **refused** (a curve drawn for a window the server would not answer would be a lie beside
//    the refusal).
//
// 4. **`/episodes?both=true` is fetched under the default crash *kind*.** D5 buys an instant flip
//    between the two definitions, and it only pays if flipping the switch does not re-request:
//    `episodesFor` therefore reads the payload's own table when its `view.crash` agrees with the
//    current one and the `alternate` table when it does not. A changed threshold still re-requests,
//    because a threshold changes which episodes exist.
//
// 5. **The readout reads payloads, never the view.** `axis` is display-only (§4.2), so the readout
//    is a function of the `series`/`stats`/`episodes` responses alone — which is the sharpest claim
//    `OverviewTab.test.tsx` makes: the text is identical under `linear` and `log`.
//
// What this milestone deliberately leaves out: the 18-statistic block, the episode table and the
// backtest (phase 7's tabs), and the glossary *page* — `onGlossary` is a documented no-op here and
// phase 8 routes it.
//
// A `yield` market never requests anything (plan R5): every analysis route answers it with a 409,
// so the tab says so in one honest panel rather than drawing an empty chart and three refusals.

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'

import { episodes, series, settings, stats } from '../api/client'
import type {
  ApiFailure,
  EpisodeOut,
  EpisodesResponse,
  IsoDate,
  MarketRow,
  SeriesResponse,
  StatsResponse,
  ViewState,
} from '../api/types'
import { DEFAULT_VIEW, VIEW_FIELDS } from '../api/types'
import { buildOption } from '../charts/option'
import { MarketChart } from '../charts/MarketChart'
import { ControlBar, crashDefaultFor } from '../controls/ControlBar'
import { fromQuery, toQuery } from '../controls/view'
import { delta, humanDate, level, percent, ratio } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'
import { humaniseAssetClass } from '../shell/LeftRail'
import { href, navigate } from '../shell/router'

/** How long a drag is allowed to settle before it becomes a request (plan R4). */
export const DRAG_DEBOUNCE_MS = 120

/**
 * What one request's result looks like: a payload, a refusal, or neither yet.
 *
 * There is no separate `loading` flag on purpose. "Nothing yet" is `data === null && error ===
 * null`, which cannot disagree with the payload, and which lets the effects below call `setState`
 * only from a resolved promise — never synchronously, which is the shape a lint rule (rightly)
 * refuses.
 *
 * `data` survives a pending request and is dropped by a failure, for the reason in the header: a
 * curve that is one window behind is better than a flash of nothing, while a curve drawn for a
 * window the server refused is worse than no curve.
 */
interface Slot<T> {
  readonly data: T | null
  readonly error: ApiFailure | null
}

/** The one empty slot; `never` is assignable to every payload, so no cast is needed per slot. */
const EMPTY: Slot<never> = { data: null, error: null }

/** Whether a slot has neither answered nor failed yet. */
function isPending(slot: Slot<unknown>): boolean {
  return slot.data === null && slot.error === null
}

/** The episode table the current crash definition actually produced. */
export interface EpisodeSelection {
  readonly episodes: readonly EpisodeOut[]
  /** The threshold the selected definition used: a fraction, or `null` under `volatility`. */
  readonly threshold: number | null
  /** The multiple the selected definition used, or `null` under `percentage`. */
  readonly volatilityK: number | null
}

/**
 * Pick the episode table that belongs to the current crash definition.
 *
 * The request is made with `both=true`, so the payload holds both definitions' tables and the two
 * fields that record how each was found. The primary table is the one the *request's* view named;
 * `alternate` is the other. When the current view names a different definition from the request's,
 * the alternate is the right answer — and using it is what makes the switch instant instead of a
 * round trip (plan D5).
 *
 * A payload recorded without `both=true` has `alternate: null`; then the only honest answer for a
 * definition it did not compute is an empty list, never the other definition's episodes under a
 * borrowed label.
 */
export function episodesFor(
  payload: EpisodesResponse | null,
  view: ViewState,
): EpisodeSelection {
  if (payload === null) return { episodes: [], threshold: null, volatilityK: null }
  if (payload.view.crash === view.crash) {
    return {
      episodes: payload.episodes,
      threshold: payload.threshold,
      volatilityK: payload.volatility_k,
    }
  }
  const alternate = payload.alternate
  if (alternate === null) return { episodes: [], threshold: null, volatilityK: null }
  return {
    episodes: alternate.episodes,
    threshold: alternate.threshold,
    volatilityK: alternate.volatility_k,
  }
}

/**
 * The view an episodes request is made under: the crash *kind* pinned to the default.
 *
 * Everything else — the window, the threshold, the multiple — is left exactly as the view has it,
 * because those change which episodes exist. Only the kind is pinned, and only so that switching it
 * is served from `alternate` rather than from a new request. `DEFAULT_VIEW.crash` is the pin rather
 * than a literal `'percentage'` so a changed default moves both together.
 */
export function episodesQueryView(view: ViewState): ViewState {
  return view.crash === DEFAULT_VIEW.crash ? view : { ...view, crash: DEFAULT_VIEW.crash }
}

/**
 * A lookup from a view field to the sentence a 422 named for it, or a function that always
 * returns `null` when there was no refusal.
 *
 * `ApiProblem.field` is the query parameter (`basis`), which is also the `ViewState` key — the
 * backend's names are the view's names on purpose (D7). A field this screen has no control for is
 * ignored here rather than trusted: `smooth`, for instance, is a view field §4.2 ships no control
 * for, so a refusal naming it belongs in the page-level sentence, not on a picker that is absent.
 */
export function problemLookup(
  failure: ApiFailure | null,
): (field: keyof ViewState) => string | null {
  if (failure === null || failure.kind !== 'refusal' || failure.problems.length === 0) {
    return () => null
  }
  const byField = new Map<keyof ViewState, string>()
  const known = new Set<string>(VIEW_FIELDS)
  for (const problem of failure.problems) {
    const field = problem.field
    if (field === null || !known.has(field)) continue
    if (!byField.has(field as keyof ViewState)) {
      byField.set(field as keyof ViewState, problem.msg)
    }
  }
  return (field) => byField.get(field) ?? null
}

/**
 * The sentence to render beside the pickers for this screen's failures.
 *
 * The order is the order of consequence: a refused series explains the blank chart, so it wins; a
 * refused stats read explains the missing readout; a refused episode read explains the missing
 * shading. `null` when everything succeeded (or is still loading), so the component has one place
 * to decide whether a refusal is on screen.
 */
export function refusalOf(
  seriesSlot: Slot<unknown>,
  statsSlot: Slot<unknown>,
  episodesSlot: Slot<unknown>,
): ApiFailure | null {
  return seriesSlot.error ?? statsSlot.error ?? episodesSlot.error
}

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
  // Seeded once from the URL. The mount is the read; every later change comes from a control, so a
  // reader never sees their own edit round-tripped back through `fromQuery` and normalised.
  const [view, setView] = useState<ViewState>(() => fromQuery(search))
  const query = toQuery(view)
  const isYield = market.measure === 'yield'
  // Two markets have nothing to request at all: a yield, which every analysis route refuses (R5),
  // and one that has never been ingested, whose series route has no rows to answer with. Requesting
  // either would turn an honest absence into three refusals.
  const hasNothing = isYield || market.health === null

  const [seriesState, setSeriesState] = useState<Slot<SeriesResponse>>(
    EMPTY as Slot<SeriesResponse>,
  )
  const [statsState, setStatsState] = useState<Slot<StatsResponse>>(EMPTY as Slot<StatsResponse>)
  const [episodesState, setEpisodesState] = useState<Slot<EpisodesResponse>>(
    EMPTY as Slot<EpisodesResponse>,
  )
  const [crashDefault, setCrashDefault] = useState<number | null>(null)

  const patch = useCallback((next: Partial<ViewState>) => {
    setView((previous) => ({ ...previous, ...next }))
  }, [])

  // --- The URL mirror -------------------------------------------------------------------------
  useEffect(() => {
    const target = href(market.id, 'overview', query === '' ? '' : `?${query}`)
    const current = `${window.location.pathname}${window.location.search}`
    // The location is the guard: after the replace, `current` equals `target` and every later pass
    // is a no-op — including `StrictMode`'s second mount and the re-render the popstate causes.
    if (current === target) return
    navigate(target, { replace: true })
  }, [market.id, query])

  // --- The three reads, each keyed on the query string ----------------------------------------
  const episodesKey = toQuery(episodesQueryView(view))

  useEffect(() => {
    if (hasNothing) return
    let ignore = false
    void series(market.id, fromQuery(query)).then((result) => {
      if (ignore) return
      setSeriesState(result.ok ? { data: result.data, error: null } : { data: null, error: result.error })
    })
    return () => {
      ignore = true
    }
  }, [market.id, hasNothing, query])

  useEffect(() => {
    if (hasNothing) return
    let ignore = false
    void stats(market.id, fromQuery(query)).then((result) => {
      if (ignore) return
      setStatsState(result.ok ? { data: result.data, error: null } : { data: null, error: result.error })
    })
    return () => {
      ignore = true
    }
  }, [market.id, hasNothing, query])

  useEffect(() => {
    if (hasNothing) return
    let ignore = false
    void episodes(market.id, fromQuery(episodesKey), { both: true }).then((result) => {
      if (ignore) return
      setEpisodesState(result.ok ? { data: result.data, error: null } : { data: null, error: result.error })
    })
    return () => {
      ignore = true
    }
  }, [market.id, hasNothing, episodesKey])

  // --- The crash default, once per market -----------------------------------------------------
  //
  // A failure here is not a failure of the screen: the slider disables itself (decision 3 in
  // `ControlBar`), which is why this effect stores only the number and no error.
  useEffect(() => {
    if (hasNothing) return
    let ignore = false
    void settings({ market: market.id }).then((result: Awaited<ReturnType<typeof settings>>) => {
      if (ignore || !result.ok) return
      setCrashDefault(crashDefaultFor(result.data.crash_defaults.thresholds, market.asset_class))
    })
    return () => {
      ignore = true
    }
  }, [market.id, market.asset_class, hasNothing])

  // --- Drag-to-zoom, written back after the gesture settles (plan R4) --------------------------
  const dragTimer = useRef<number | null>(null)
  const onWindowChange = useCallback(
    (start: IsoDate, end: IsoDate) => {
      if (dragTimer.current !== null) window.clearTimeout(dragTimer.current)
      dragTimer.current = window.setTimeout(() => {
        dragTimer.current = null
        patch({ start, end })
      }, DRAG_DEBOUNCE_MS)
    },
    [patch],
  )
  useEffect(
    () => () => {
      if (dragTimer.current !== null) window.clearTimeout(dragTimer.current)
    },
    [],
  )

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
