// The compare overlay's semantics, as one pure function: a compare payload + the market rows + a
// view -> an ECharts option.
//
// The same argument as `charts/option.ts` and `charts/backtestOption.ts`, one payload later: every
// semantic fact this chart has — that there is exactly one line per selected market, in request
// order, which colour each carries, that a `null` breaks a line rather than being bridged — is
// visible in the option object, so the interesting tests need no DOM and no ECharts instance.
// `MarketChart` draws the result unchanged: N lines is still `LineChart`, so no new mount and no new
// registered module (`MarketChart`'s `echarts.use` list is unchanged, which is the point).
//
// Six decisions belong to this file:
//
// 1. **One series per market, in the payload's own order.** `CompareResponse.markets` is the
//    resolved request order, and `overlay` carries one curve per market in that same order — so the
//    builder walks `markets` and looks each curve up, rather than walking `overlay` and hoping the
//    two agree. The order is the selection order, and the page's colour key is built from the same
//    list, so a key entry and its line cannot disagree.
//
// 2. **The series name is the market's display name, resolved from `/api/markets`.** ECharts'
//    tooltip is the only place a line is named on the plot (§2.8: `MarketChartOption` has no
//    `legend`), so the name has to be the readable one — `S&P 500`, not `sp500`. `marketName` below
//    is that one rule, exported so the page's key reads the same function; the fallback is the slug
//    and never `undefined`, because a tooltip reading `undefined` is worse than one reading a slug.
//
// 3. **The colour is `seriesColour(index)` for both `lineStyle` and `itemStyle`.** ECharts reads
//    them in different places — the line, and the symbol/tooltip marker — and a series coloured in
//    only one of them draws the palette's default in the other, which is exactly how a key and a plot
//    come to disagree. `MAX_COMPARE_MARKETS` is 8 and `styles/tokens.ts` ships 8 categorical colours,
//    so the cap *is* the distinctness guarantee; the modulo below is for a hand-edited URL that names
//    more markets than the cap, which the backend refuses with a 422 before a chart is drawn.
//
// 4. **`connectNulls: false`, and an unparseable date is dropped per market.** Each market keeps
//    **its own** dates (plan D6): the overlay is a picture, and an inner join of three calendars would
//    draw a line through bars no single market holds. A row the calendar cannot parse is dropped from
//    that market's line only, because a `NaN` in a time axis is a malformed option rather than an
//    empty point. A short `values` array reads `null` at the end rather than throwing.
//
// 5. **The `yAxis` kind comes from `view.axis`, and it is the one thing the backend calls
//    display-only.** `compare.py`'s docstring says `moving_average` and `axis` "change nothing here",
//    which for `axis` is precisely why the browser is the one that applies it.
//
// 6. **No `markArea`, and no moving-average overlay.** The episode shading belongs to the price chart
//    (`option.ts`); drawn behind three markets' lines it would suggest each was measured against the
//    same crash span. `moving_average` is deliberately inert: this route sends no average array, and
//    a second, thicker line per market in the same colour would make "one line per market" — the
//    property the key is built on — false. `ComparePage` says so in words when the view sets one.
//    `compareOption.test.ts` asserts both absences, so adding either is a test failure and a decision
//    rather than a stray key.
//
// One duplication is deliberate, exactly as `backtestOption.ts` records its own: `epochOf` and
// `zoomWindow` below are `option.ts`'s private helpers, spelled again. Exporting them would edit
// `charts/option.ts`, which this milestone does not own, and importing them is impossible while they
// are private. This is the **third** spelling of each; a reviewer who prefers one should promote the
// originals in `option.ts` and delete both copies. The difference from `backtestOption.ts` is that
// this one really is windowed: `/compare` composes each curve through `compose_curve`, so the view's
// `start`/`end` narrow the overlay server-side and a deep-linked `?start=` must *look* windowed here
// rather than emitting the full-range no-op the backtest chart documents.

import type { CompareResponse, MarketRow, OverlayCurveOut, ViewState } from '../api/types'
import { chart, seriesColors } from '../styles/tokens'
import type {
  DataZoomWindow,
  MarketChartOption,
  MarketSeries,
  TimePoint,
} from './option'

/**
 * The colour of the market at `index` in the selection: the one rule the plot and the key share.
 *
 * Exported so `ComparePage`'s key renders the same value the series carries, which is what makes
 * "the key and the plot cannot disagree" a property instead of a promise.
 */
export function seriesColour(index: number): string {
  return seriesColors[index % seriesColors.length] ?? chart.series.blue
}

/**
 * A market's display name from the `/api/markets` rows, or the slug when the list does not hold it.
 *
 * The fallback is the slug rather than `undefined` or an empty string: a tooltip naming `sp500` is
 * still an answer, while one naming `undefined` is a bug the reader cannot act on. A slug the picker
 * does not offer is reachable from a hand-edited URL, which is exactly when this branch runs.
 */
export function marketName(rows: readonly MarketRow[], seriesId: string): string {
  const row = rows.find((candidate) => candidate.id === seriesId)
  return row === undefined ? seriesId : row.name
}

/**
 * A `YYYY-MM-DD` date as epoch milliseconds at UTC midnight, or `null` if it is not a date.
 *
 * The third spelling of `option.ts`'s `epochOf` — see the header. `null` rather than `NaN` for the
 * same reason: a `NaN` in a time axis is a malformed option, and one bad row should drop one row.
 */
function epochOf(date: string): number | null {
  const epoch = Date.parse(`${date}T00:00:00Z`)
  return Number.isNaN(epoch) ? null : epoch
}

/**
 * One market's curve as `[epoch, value]` pairs, dropping the rows whose date does not parse.
 *
 * The index is shared with `values`, which is the wire's contract (`_check_curve`); a values array
 * shorter than `dates` — which the backend forbids and a hand-built payload can still be — reads past
 * the end as `undefined` and becomes `null` here rather than a crash.
 */
function pointsOf(curve: OverlayCurveOut): readonly TimePoint[] {
  const points: TimePoint[] = []
  for (const [index, date] of curve.dates.entries()) {
    const epoch = epochOf(date)
    if (epoch === null) continue
    points.push([epoch, curve.values[index] ?? null])
  }
  return points
}

/** The curve for one market, or an empty one when the payload did not carry it. */
function curveFor(response: CompareResponse, seriesId: string): OverlayCurveOut | null {
  return response.overlay.find((curve) => curve.series_id === seriesId) ?? null
}

/**
 * The zoom pair's window for one view — `option.ts`'s rule, spelled again (see the header).
 *
 * The set edge becomes that date's epoch and the free edge becomes the percentage that means "this
 * edge of the data", which is what makes a `start`-only or `end`-only view coherent. An unparseable
 * date is treated as free: an epoch the calendar does not have cannot narrow anything.
 */
function zoomWindow(view: ViewState): Omit<DataZoomWindow, 'type' | 'xAxisIndex'> {
  const startEpoch = view.start === null ? null : epochOf(view.start)
  const endEpoch = view.end === null ? null : epochOf(view.end)

  const window: { startValue?: number; endValue?: number; start?: number; end?: number } = {}
  if (startEpoch === null) window.start = 0
  else window.startValue = startEpoch

  if (endEpoch === null) window.end = 100
  else window.endValue = endEpoch
  return window
}

/**
 * One market's line, in the shape `option.ts` established.
 *
 * `sampling: 'lttb'` and `showSymbol: false` are the same two rendering hints the price chart uses:
 * 24 833 points is a drawing problem, not a data problem. The colour is written into both
 * `lineStyle` and `itemStyle` for the reason decision 3 gives.
 */
function line(
  name: string,
  color: string,
  points: readonly TimePoint[],
): MarketSeries {
  return {
    name,
    type: 'line',
    data: points,
    sampling: 'lttb',
    showSymbol: false,
    symbol: 'none',
    connectNulls: false,
    lineStyle: { width: chart.lineWidth, color },
    itemStyle: { color },
  }
}

/**
 * Turn one compare payload into the overlay.
 *
 * The axis is `view.axis` (decision 5); the zoom carries the view's own window (the header's third
 * spelling); the y-axis is linear or logarithmic and nothing else, because a compare over levels has
 * no other honest scale.
 *
 * The guards, each with a defined effect rather than a silent omission:
 *
 * - no markets (an empty payload) → zero series, no throw, so a page rendering before a selection
 *   exists draws a blank plot rather than crashing;
 * - a market whose curve the payload does not carry → an empty line under its name, so the "one line
 *   per selected market" count still matches the selection;
 * - an empty curve → no points for that market only, so one thin series does not blank the others.
 */
export function buildCompareOption(
  response: CompareResponse,
  rows: readonly MarketRow[],
  view: ViewState,
): MarketChartOption {
  const axisLine = { lineStyle: { color: chart.axisLine } } as const
  const axisLabel = { color: chart.axisLabel, fontSize: chart.font.axis } as const

  const series = response.markets.map((seriesId, index) => {
    const curve = curveFor(response, seriesId)
    return line(
      marketName(rows, seriesId),
      seriesColour(index),
      curve === null ? [] : pointsOf(curve),
    )
  })

  const window = zoomWindow(view)

  return {
    useUTC: true,
    tooltip: { trigger: 'axis' },
    color: response.markets.map((_seriesId, index) => seriesColour(index)),
    xAxis: { type: 'time', axisLine, axisLabel, splitLine: { show: false } },
    yAxis: {
      type: view.axis === 'log' ? 'log' : 'value',
      axisLine,
      axisLabel,
      splitLine: { lineStyle: { color: chart.grid } },
    },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0, ...window },
      { type: 'slider', xAxisIndex: 0, ...window },
    ],
    series,
  }
}
