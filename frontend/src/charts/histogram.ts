// The return distribution: the series' own daily returns, as equal-width bins.
//
// Why this lives beside `option.ts` rather than inside the tab: the same split the phase already
// uses for the line chart. Everything semantic about the picture — what a return *is*, how wide a
// bar is, which returns fall in it, what the axis is labelled — is a fact about these functions and
// is asserted with no DOM and no ECharts instance. `charts/Histogram.tsx` is the thin mount that
// hands the emitted option to `setOption`, and `screens/StatisticsTab.tsx` is the captioned frame
// around it.
//
// Five decisions, each one a way this could have been built wrong:
//
// 1. **Simple returns, not log returns.** `v[i] / v[i-1] - 1`, so a bar that reads `-3.81%` means
//    the same thing as the `current_drawdown` statistic beside it. The backend's own
//    `rolling_return_<n>y` is a simple return, while `annualised_volatility` is computed in log
//    space — mixing the two conventions in one panel would let a reader compare a bar against a
//    statistic that measures something else. The caption says "simple daily returns" out loud.
//
// 2. **A return needs two adjacent measurable observations, and a gap breaks the chain.** A `null`
//    in the series is "not measurable at this point" (`SeriesResponse.values`' docstring), so
//    neither the return into it nor the return out of it exists. Skipping over the hole — pairing
//    index `i` with the last good index before it — would silently turn a two-year gap into one
//    enormous "daily" return. A zero predecessor is treated the same way: `x / 0` is not a return.
//    The consequence is stated where a reader meets the number: an unbroken series of M
//    observations yields M - 1 returns, never M.
//
// 3. **Equal-width bins over the observed range, and no clipping.** The plan's §2.5 warning is that
//    this is a picture of the observations and not a statistic; clipping the tails would make it a
//    picture of a *chosen* range, and the fat tail is the thing a return distribution is read for.
//    `HISTOGRAM_BINS` is fixed rather than derived from the sample so the hand-computed tests are
//    stable and the caption can say exactly what a bar covers.
//
// 4. **The bin count is odd.** `HISTOGRAM_BINS = 41` puts a bin boundary near the middle of a
//    symmetric range, so "roughly as many up days as down days" is visible rather than straddled by
//    one wide central bar. It is a presentation choice, recorded here because nothing else states it.
//
// 5. **The final bin's upper edge is inclusive.** `Math.floor((value - lowest) / width)` maps the
//    sample maximum onto index `bins`, which would be out of range; the last bin absorbs it, so the
//    counts sum to the number of returns by construction rather than by luck. Every other bin is
//    half-open (`[lower, upper)`), which is what makes the sum exact and every return counted once.
//
// Degenerate cases are answered rather than guarded against: no returns (or one distinct value)
// divides by zero if binned naively, so no returns yields **no bins** and one distinct value yields
// exactly one bin holding every return. Neither invents a bar at zero.

import { percent } from '../format/numbers'
import { chart } from '../styles/tokens'

/**
 * How many equal-width bars the distribution is drawn with.
 *
 * Fixed and named, not derived: a rule that changed with the sample size would make two windows of
 * the same market incomparable, and a caption that said "41 bins" would be a lie on some of them.
 */
export const HISTOGRAM_BINS = 41

/** One bar: the half-open range it covers, and how many returns fell in it. */
export interface HistogramBin {
  readonly lowerEdge: number
  readonly upperEdge: number
  readonly count: number
}

/**
 * The whole distribution, plus the two facts a caption needs to be honest about it.
 *
 * `lowest`/`highest` are the observed extremes of the *returns* (not of the series), and are `null`
 * exactly when there are no bins — a `0` there would claim a return of zero on a history that has
 * none.
 */
export interface Histogram {
  readonly bins: readonly HistogramBin[]
  /** How many returns were counted. `bins`' counts sum to this, always. */
  readonly observations: number
  readonly lowest: number | null
  readonly highest: number | null
}

/**
 * Simple returns between adjacent observations: `v[i] / v[i-1] - 1`.
 *
 * Defined only where both neighbours are finite and the denominator is non-zero — decision 2. The
 * output is one shorter than the input for an unbroken series, and shorter still wherever a hole or
 * a zero interrupts it; the caller can compare the two lengths to know how much was dropped.
 */
export function dailyReturns(values: readonly (number | null)[]): readonly number[] {
  const returns: number[] = []
  for (let index = 1; index < values.length; index += 1) {
    const previous = values[index - 1]
    const current = values[index]
    // Both ends of the pair must be measurable, and the denominator must be a price that can be
    // divided by. `null`, `NaN` and `Infinity` all take the same branch, as they do everywhere.
    if (previous === null || current === null) continue
    if (!Number.isFinite(previous) || !Number.isFinite(current) || previous === 0) continue
    const value = current / previous - 1
    // A ratio that overflows is not a return either; dropping it is honest, and it cannot happen on
    // a stored price series without the data already being broken.
    if (Number.isFinite(value)) returns.push(value)
  }
  return returns
}

/** The bin count actually used, so a caller passing nonsense gets a picture rather than a crash. */
function binCount(bins: number): number {
  return Number.isFinite(bins) && bins >= 1 ? Math.floor(bins) : HISTOGRAM_BINS
}

/**
 * Bin a set of returns into equal-width ranges.
 *
 * The empty answer is `bins: []` with `lowest`/`highest` `null` — not one bin of zero width, and not
 * a bin at zero. One distinct value is the one case where a single bin is the truth: `[v, v]`
 * holding every return, because a range of no width has one bar in it by definition.
 */
export function histogramOf(returns: readonly number[], bins = HISTOGRAM_BINS): Histogram {
  const usable = returns.filter((value) => Number.isFinite(value))
  if (usable.length === 0) {
    return { bins: [], observations: 0, lowest: null, highest: null }
  }

  // A loop rather than `Math.min(...usable)`: a full-history series is ~25 000 elements and a spread
  // that size is a stack overflow waiting for the series that finally exceeds the argument limit.
  let lowest = usable[0] as number
  let highest = lowest
  for (const value of usable) {
    if (value < lowest) lowest = value
    if (value > highest) highest = value
  }
  if (lowest === highest) {
    return {
      bins: [{ lowerEdge: lowest, upperEdge: highest, count: usable.length }],
      observations: usable.length,
      lowest,
      highest,
    }
  }

  const count = binCount(bins)
  const width = (highest - lowest) / count
  const counts: number[] = Array.from({ length: count }, () => 0)
  for (const value of usable) {
    // Decision 5: the maximum lands on index `count`, so it is folded into the last bin.
    const index = Math.min(count - 1, Math.floor((value - lowest) / width))
    counts[index] += 1
  }

  const edges: HistogramBin[] = counts.map((tally, index) => ({
    lowerEdge: lowest + index * width,
    // The last upper edge is the sample maximum exactly, rather than `lowest + count * width`,
    // which can differ in the last bits of a float and would leave the axis a hair short.
    upperEdge: index === count - 1 ? highest : lowest + (index + 1) * width,
    count: tally,
  }))

  return { bins: edges, observations: usable.length, lowest, highest }
}

/**
 * The composition the tab calls: a series' values in, its return distribution out.
 *
 * Named so `StatisticsTab` does not have to remember that two steps are involved — a tab that
 * binned the *values* instead of their returns would draw a price distribution, which looks like a
 * chart and answers a different question.
 */
export function seriesHistogram(values: readonly (number | null)[]): Histogram {
  return histogramOf(dailyReturns(values))
}

/** The category axis' chrome: real values, because an SVG chart inherits no stylesheet. */
export interface HistogramAxis {
  readonly type: 'category'
  /**
   * One label per bin, plus one more for the final bin's upper edge.
   *
   * A bar's label is its own **lower** edge, so the labels read as the boundaries between bars; the
   * extra trailing entry names where the last bar ends, so the axis states the whole observed range
   * instead of stopping one bin short of the highest return. ECharts lays the bars over the first
   * `bins.length` categories and draws nothing for the extra one, which is why the series data is one
   * shorter than this array.
   */
  readonly data: readonly string[]
  readonly axisLine: { readonly lineStyle: { readonly color: string } }
  /** `auto`, so 41 labels become as many as fit; a fixed interval would go blank on a narrow chart. */
  readonly axisLabel: {
    readonly color: string
    readonly fontSize: number
    readonly interval: 'auto'
  }
  readonly splitLine: { readonly show: false }
}

/** The count axis: a *count*, so `minInterval: 1` stops ECharts printing half a return. */
export interface CountAxis {
  readonly type: 'value'
  readonly minInterval: number
  readonly axisLine: { readonly lineStyle: { readonly color: string } }
  readonly axisLabel: { readonly color: string; readonly fontSize: number }
  readonly splitLine: { readonly lineStyle: { readonly color: string } }
}

/** One bar series: the counts, and the colour they are drawn in. */
export interface HistogramSeries {
  readonly name: string
  readonly type: 'bar'
  readonly data: readonly number[]
  readonly itemStyle: { readonly color: string }
}

/**
 * Exactly what `buildHistogramOption` emits.
 *
 * A **type alias**, not an `interface`, for the reason `MarketChartOption` records: `setOption` takes
 * an option object with an index signature, and only a type alias of an object-literal type gets an
 * implicit one. Declared as an interface this would need a cast at the mount, which is the one thing
 * a narrow type exists to avoid.
 *
 * There is deliberately no `dataZoom`: a distribution is not a window on the series, and the view's
 * `start`/`end` already decide which returns are counted. Dragging it would have to mean something,
 * and the only thing it could honestly mean is "hide some of the bars".
 */
export type HistogramOption = {
  readonly tooltip: { readonly trigger: 'axis' }
  readonly grid: {
    readonly left: number
    readonly right: number
    readonly top: number
    readonly bottom: number
  }
  readonly color: string[]
  readonly xAxis: HistogramAxis
  readonly yAxis: CountAxis
  readonly series: readonly HistogramSeries[]
}

/**
 * Turn a histogram into the option the mount hands to ECharts.
 *
 * `name` is the series' name, which is what the tooltip and any future legend would read: the caller
 * passes something like "S&P 500 daily returns" rather than this module inventing a label.
 *
 * Colours are read from `styles/tokens.ts` — the same module `option.ts` reads — so the bars cannot
 * drift from the line chart's palette, gridline shade or axis type. An empty histogram emits an
 * empty category axis and an empty series rather than throwing: a window with no measurable return
 * is an honest answer, and the tab says so in words instead of leaving a frame.
 */
export function buildHistogramOption(histogram: Histogram, name: string): HistogramOption {
  const labels: string[] = []
  const counts: number[] = []
  for (const bin of histogram.bins) {
    labels.push(percent(bin.lowerEdge, 1))
    counts.push(bin.count)
  }
  const last = histogram.bins.at(-1)
  if (last !== undefined) labels.push(percent(last.upperEdge, 1))

  return {
    tooltip: { trigger: 'axis' },
    // Explicit pixel insets rather than `containLabel`, which ECharts 6 deprecates in favour of
    // `outerBounds` and warns about on every mount. The numbers leave room for the count axis labels
    // on the left and for the folded return labels under the bars.
    grid: { left: 56, right: 16, top: 16, bottom: 40 },
    color: [chart.series.blue],
    xAxis: {
      type: 'category',
      data: labels,
      axisLine: { lineStyle: { color: chart.axisLine } },
      axisLabel: { color: chart.axisLabel, fontSize: chart.font.axis, interval: 'auto' },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      axisLine: { lineStyle: { color: chart.axisLine } },
      axisLabel: { color: chart.axisLabel, fontSize: chart.font.axis },
      splitLine: { lineStyle: { color: chart.grid } },
    },
    series: [
      {
        name,
        type: 'bar',
        data: counts,
        itemStyle: { color: chart.series.blue },
      },
    ],
  }
}
