// The chart's semantics, as one pure function: view + series + episodes -> an ECharts option.
//
// Why a pure builder rather than a component (plan D2, §2.3): every semantic fact this chart has —
// the axis kind, the zoom window, the shaded ranges, the overlay — is visible in the option object,
// so the interesting tests need no DOM and no ECharts instance at all. `MarketChart` (milestone 8) is
// the thin mount that hands the result to `setOption`.
//
// **What this function does not do, and must not.** Five of the view's twelve fields are applied
// server-side and arrive already applied: `api/adjust.py`'s `rebase`, `deflate`, `smooth` and
// `to_usd` decide the numbers in `series.values`. Re-applying `rebase_at` here would rebase twice;
// deflating again would compound. The builder draws `values` **as given**, and `rebase_at` reaches it
// only as a label on the series name. `crash`/`crash_threshold`/`volatility_k` likewise reach it only
// through the episode list it is handed, and `basis`/`deflation`/`currency`/`smooth` not at all.
//
// What it does compute is the one number the browser owns (plan D6, §2.5): the moving-average
// overlay. The API deliberately sends no average array — `moving_average` is an overlay and changes
// no statistic — so `movingAverage` below reproduces `adjust.moving_average`'s trailing mean with
// `min_periods = window`, and `option.test.ts` pins its last value against `/stats`'s
// `moving_average_level` from the committed fixtures. That equality is the whole reason the browser
// is allowed to compute it.
//
// One caveat the reader should know, recorded in `client.test.ts`'s header too: `/series` returns the
// **windowed** values while `/stats` computes the level over the pre-window series. The overlay is
// therefore the average of what is drawn, and it equals the published figure exactly when the view
// has no `start`. That is a semantic gap in D6 rather than a defect here: both numbers are honest
// about the span they describe, and this module draws the one for the span on screen.
//
// The option is also **narrow on purpose**: `MarketChartOption` below describes exactly what this
// builder emits, because `EChartsCoreOption` is loose enough that every assertion through it would
// need a cast, and a cast is where a wrong assertion hides. `MarketChartOption` is structurally
// accepted by `setOption`; `option.test.ts` proves the assignment rather than asserting it.

import type { EpisodeOut, IsoDate, SeriesResponse, ViewState } from '../api/types'
import { chart, seriesColors } from '../styles/tokens'

/** One data point on a time axis: epoch milliseconds and the value, `null` where unmeasurable. */
export type TimePoint = readonly [number, number | null]

/** A `markArea` corner. On a time axis a corner is an epoch, which is what the probes confirmed. */
export interface MarkAreaCorner {
  readonly xAxis: number
}

/** One shaded span: its start corner and its end corner. */
export type MarkAreaRange = readonly [MarkAreaCorner, MarkAreaCorner]

/** The crash-episode shading: a wash behind the data line, never text, never a tooltip. */
export interface MarkAreaShading {
  readonly silent: true
  readonly itemStyle: { readonly color: string }
  readonly data: readonly MarkAreaRange[]
}

/** The line style ECharts needs as real values: a number for the width, a token for the colour. */
export interface LineStyle {
  readonly width: number
  readonly color: string
}

/** One line on the plot: the data series, or the moving-average overlay. */
export interface MarketSeries {
  readonly name: string
  readonly type: 'line'
  readonly data: readonly TimePoint[]
  /** D4: a rendering hint, so the tooltip still reads real observations. */
  readonly sampling: 'lttb'
  readonly showSymbol: false
  readonly symbol: 'none'
  /** `false` so a `null` value breaks the line instead of being bridged by a guess. */
  readonly connectNulls: false
  readonly lineStyle: LineStyle
  readonly itemStyle: { readonly color: string }
  /** Lower draws in front; only the data series carries this, to sit above the overlay. */
  readonly z?: number
  readonly markArea?: MarkAreaShading
}

/** The x-axis: time, never category — an index cannot be decimated or spelled as a date (D3). */
export interface TimeAxis {
  readonly type: 'time'
  readonly axisLine: { readonly lineStyle: { readonly color: string } }
  readonly axisLabel: { readonly color: string; readonly fontSize: number }
  readonly splitLine: { readonly show: false }
}

/** The y-axis: a log scale is still a *value* axis; the literal `'value'` is ECharts' linear. */
export interface ValueAxis {
  readonly type: 'log' | 'value'
  readonly axisLine: { readonly lineStyle: { readonly color: string } }
  readonly axisLabel: { readonly color: string; readonly fontSize: number }
  readonly splitLine: { readonly lineStyle: { readonly color: string } }
}

/**
 * One zoom control. There are two, `inside` and `slider`, and they carry the same window.
 *
 * A bound is either a date spread into epoch milliseconds or a percentage of the whole series:
 * the pair exists because a one-sided view (`start` only, or `end` only) has to pin one edge to the
 * data and let the other float.
 */
export interface DataZoomWindow {
  readonly type: 'inside' | 'slider'
  readonly xAxisIndex: number
  readonly startValue?: number
  readonly endValue?: number
  readonly start?: number
  readonly end?: number
}

/**
 * Exactly what `buildOption` emits.
 *
 * Narrow rather than `EChartsCoreOption`, so tests read `option.yAxis.type` and
 * `option.series[0].markArea.data` with no casts. The trade-off is that this type could drift from
 * what `setOption` accepts; `option.test.ts` closes the compile-time half by assigning the result
 * to an `EChartsCoreOption` local, and milestone 8's mount test closes the runtime half.
 *
 * A **type alias**, not an `interface`, for one specific reason: `EChartsCoreOption` carries an
 * index signature, and only a type alias of an object-literal type gets an implicit index
 * signature. Declared as an interface, this object would need a cast to reach `setOption` — which
 * is the one thing the narrow type exists to avoid.
 */
export type MarketChartOption = {
  /**
   * Format the time axis in UTC.
   *
   * The wire's dates are calendar days, and every epoch here is that day's UTC midnight. Without
   * this, a machine west of Greenwich would label `1927-12-30` as the 29th — a one-day lie whose
   * cause is a timezone, not the data.
   */
  readonly useUTC: true
  readonly tooltip: { readonly trigger: 'axis' }
  /**
   * The categorical palette, in token order, for any series without an explicit colour.
   *
   * Mutable on purpose: ECharts' own type wants a `ZRColor[]`, and the whole point of this narrow
   * interface is that it assigns to `EChartsCoreOption` without a cast. The builder spreads
   * `styles/tokens.ts`'s `readonly` list into a fresh array, so the token module stays immutable.
   */
  readonly color: string[]
  readonly xAxis: TimeAxis
  readonly yAxis: ValueAxis
  readonly dataZoom: readonly DataZoomWindow[]
  readonly series: readonly MarketSeries[]
}

/**
 * A trailing mean over `window` observations, `null` for the warm-up — `adjust.moving_average`'s
 * `rolling(window=window, min_periods=window).mean()` in four lines of TypeScript.
 *
 * The rules, each mirroring the Python:
 *
 * - row `i` is the mean of rows `i - window + 1 .. i`; trailing, never centred, so there is no
 *   look-ahead and the last row of the input is the last row of the output;
 * - the leading `window - 1` rows are `null`, not backfilled: a mean of one observation presented
 *   as a 200-day average is a fabricated statistic;
 * - a window longer than the series is all `null` — the warm-up, not a shorter window;
 * - a window below 1 is all `null` as well. The backend refuses it with a 422 the bar renders, so
 *   there is no average to draw; inventing one here would be the client overruling the server;
 * - a `null` anywhere inside the window makes that row `null`, as a `NaN` does in pandas, rather
 *   than being skipped over as if the observation did not exist.
 *
 * The sum is a compensated (Neumaier) running sum, so the result is O(n) and the last value is
 * computed from the same window the fixture equality test pins: on `series_sp500.json` with
 * `window = 200` it is bit-for-bit `/stats`'s `moving_average_level`.
 */
export function movingAverage(
  values: readonly (number | null)[],
  window: number,
): readonly (number | null)[] {
  const averages: (number | null)[] = values.map(() => null)
  if (window < 1 || window > values.length) return averages

  let sum = 0
  let compensation = 0
  const add = (value: number): void => {
    const next = sum + value
    // Neumaier: keep the rounding error of each step instead of letting it accumulate over 24 833
    // additions and subtractions.
    compensation += Math.abs(sum) >= Math.abs(value) ? sum - next + value : value - next + sum
    sum = next
  }

  let missing = 0
  for (let index = 0; index < values.length; index += 1) {
    const entering = values[index]
    if (entering === null) missing += 1
    else add(entering)

    if (index >= window) {
      const leaving = values[index - window]
      if (leaving === null) missing -= 1
      else add(-leaving)
    }

    if (index >= window - 1 && missing === 0) averages[index] = (sum + compensation) / window
  }
  return averages
}

/**
 * A `YYYY-MM-DD` date as epoch milliseconds at UTC midnight, or `null` if it is not a date.
 *
 * `null` rather than `NaN`: a `NaN` in a time axis is a malformed option, and letting one through
 * would turn a bad hand-built episode into a chart that draws nothing for no stated reason.
 */
function epochOf(date: string): number | null {
  const epoch = Date.parse(`${date}T00:00:00Z`)
  return Number.isNaN(epoch) ? null : epoch
}

/** The epochs of the series' dates, aligned with `values`; unparseable dates are dropped. */
interface PlottedRow {
  readonly index: number
  readonly epoch: number
}

/**
 * Pair the dates with their values, keeping the index.
 *
 * The index is kept because the overlay must be computed over `values` (which is what the API's
 * average is defined on) and then paired back onto the rows that can be drawn. A date the calendar
 * cannot parse has no place on a time axis, so its row is dropped rather than plotted at `NaN`.
 */
function plottedRows(dates: readonly IsoDate[]): readonly PlottedRow[] {
  const rows: PlottedRow[] = []
  for (const [index, date] of dates.entries()) {
    const epoch = epochOf(date)
    if (epoch !== null) rows.push({ index, epoch })
  }
  return rows
}

/** The axis chrome, shared by both axes: tokens are real values here, not CSS variables. */
const axisLine = { lineStyle: { color: chart.axisLine } } as const
const axisLabel = { color: chart.axisLabel, fontSize: chart.font.axis } as const

/**
 * The zoom pair's window for one view.
 *
 * Both entries carry the same window: a bound that is set becomes that date's epoch, and a bound
 * that is `null` becomes the percentage that means "this edge of the data" (`0` at the start,
 * `100` at the end). That is what makes a `start`-only or `end`-only view coherent — the set edge is
 * a date and the free edge still shows the whole remaining series.
 *
 * The percentage form is a percentage of the *data*, not a padded axis, because zoom bounds are
 * data coordinates. If a view names an unparseable date the bound is treated as free, since an
 * epoch the calendar does not have cannot narrow anything.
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
 * One shaded range per episode: peak to recovery, or peak to the last observation while open.
 *
 * An episode is drawn from `peak_date` because that is where the underwater stretch begins — the
 * episode *is* the period below the previous high, and shading only the fall to the trough would
 * hide the recovery half of the same story. `recovery_date`'s `null` means "still underwater at the
 * end of the data", so the span runs to the last plotted date rather than ending anywhere else.
 *
 * Ranges whose dates do not parse, or which would run backwards, are skipped: an inverted `markArea`
 * is not a span, and a chart is not the place to argue with the payload.
 */
function episodeRanges(
  episodes: readonly EpisodeOut[],
  lastEpoch: number,
): readonly MarkAreaRange[] {
  const ranges: MarkAreaRange[] = []
  for (const episode of episodes) {
    const peak = epochOf(episode.peak_date)
    const end = episode.recovery_date === null ? lastEpoch : epochOf(episode.recovery_date)
    if (peak === null || end === null || end < peak) continue
    ranges.push([{ xAxis: peak }, { xAxis: end }])
  }
  return ranges
}

/**
 * Turn a view, a series and an episode list into the chart's option.
 *
 * Order of the emitted series matters and is asserted: the data line is `series[0]` so the component
 * and the tests can name it, and the overlay — when there is one — is `series[1]`.
 *
 * The guards, each with a defined effect rather than a silent omission:
 *
 * - no moving average (`moving_average: null`) → no overlay series at all;
 * - a window the backend would refuse (`< 1`) → no overlay series, because a 422 is the answer;
 * - a window longer than the series → an all-`null` overlay, which is that same refusal in data
 *   terms and is what `adjust.moving_average` says it does ("a caller asking for more history than
 *   exists gets the warm-up, not a shorter window");
 * - an empty series → no points, no shading, no overlay: the option draws nothing and throws
 *   nothing, so a market with no stored data is a blank plot rather than a crash;
 * - no episodes → no `markArea` key at all, rather than an empty shading object.
 */
export function buildOption(
  view: ViewState,
  series: SeriesResponse,
  episodes: readonly EpisodeOut[],
): MarketChartOption {
  const rows = plottedRows(series.dates)
  const lastEpoch = rows.length === 0 ? null : (rows.at(-1)?.epoch ?? null)

  const data: readonly TimePoint[] = rows.map((row) => [row.epoch, series.values[row.index] ?? null])

  const markArea: MarkAreaShading | undefined =
    lastEpoch === null
      ? undefined
      : (() => {
          const ranges = episodeRanges(episodes, lastEpoch)
          return ranges.length === 0
            ? undefined
            : { silent: true, itemStyle: { color: chart.crashFill }, data: ranges }
        })()

  const plotted: MarketSeries = {
    name:
      view.rebase_at === null
        ? series.meta.name
        : `${series.meta.name} (rebased to ${view.rebase_at})`,
    type: 'line',
    data,
    sampling: 'lttb',
    showSymbol: false,
    symbol: 'none',
    connectNulls: false,
    lineStyle: { width: chart.lineWidth, color: chart.series.blue },
    itemStyle: { color: chart.series.blue },
    z: 2,
    ...(markArea === undefined ? {} : { markArea }),
  }

  const out: MarketSeries[] = [plotted]

  const window = view.moving_average
  if (window !== null && window >= 1 && rows.length > 0) {
    const averages = movingAverage(series.values, window)
    out.push({
      name: `Moving average (${window})`,
      type: 'line',
      data: rows.map((row) => [row.epoch, averages[row.index] ?? null]),
      sampling: 'lttb',
      showSymbol: false,
      symbol: 'none',
      connectNulls: false,
      lineStyle: { width: chart.overlayLineWidth, color: chart.overlayLine },
      itemStyle: { color: chart.overlayLine },
    })
  }

  const zoom = zoomWindow(view)

  return {
    useUTC: true,
    tooltip: { trigger: 'axis' },
    color: [...seriesColors],
    xAxis: { type: 'time', axisLine, axisLabel, splitLine: { show: false } },
    yAxis: {
      type: view.axis === 'log' ? 'log' : 'value',
      axisLine,
      axisLabel,
      splitLine: { lineStyle: { color: chart.grid } },
    },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0, ...zoom },
      { type: 'slider', xAxisIndex: 0, ...zoom },
    ],
    series: out,
  }
}
