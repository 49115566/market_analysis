// The backtest chart's semantics, as one pure function: a response -> an ECharts option.
//
// The same argument as `charts/option.ts`, one payload later (plan §2.3, D2): every semantic fact
// this chart has — that there are exactly two lines, which one is which, that a `null` value breaks
// a line rather than being bridged — is visible in the option object, so the interesting tests need
// no DOM and no ECharts instance. `MarketChart` draws the result unchanged; two lines is still
// `LineChart`, so no new mount and no new registered module (D11's argument for the histogram does
// not apply: that panel needs a `BarChart`, this one does not).
//
// Five decisions belong here:
//
// 1. **Two paired series, in a fixed order.** `series[0]` is the rule and `series[1]` is the
//    baseline, named by the two exported constants below rather than by a literal in the component,
//    so a test and a legend cannot disagree about which line is which. The names carry no window or
//    view suffix: `BacktestResponse` has one `view` for both curves, so anything the view changed is
//    true of both and a suffix on one name would be a claim that they differ.
//
// 2. **The values are paired by index and never by date lookup.** `dates`, `rule_values` and
//    `baseline_values` are three parallel arrays over one axis — the wire's own contract
//    (`_check_curves`) — so `dates[i]` belongs to `rule_values[i]`. A short or absent value array
//    index becomes `null` rather than throwing, which is the same reading `option.ts` gives a
//    missing value: "not measurable at this point", not "the payload is broken here".
//
// 3. **`connectNulls: false`, and a date the calendar cannot parse is dropped.** The first is what
//    stops ECharts drawing a straight line through a stretch it has no value for; the second keeps
//    a `NaN` off a time axis, where it is a malformed option rather than an empty point.
//
// 4. **The zoom is emitted at full range, and the drag it allows is a documented no-op.** The
//    `MarketChartOption` type requires the `dataZoom` pair, and the gesture emits through
//    `MarketChart`'s `onWindowChange`. There is deliberately nothing to *do* with it: the backend
//    does not window these curves (`run_contributions`/`run_lump_sum` take their own dates from the
//    body, and the view reaches only a warning), so writing `view.start` would narrow nothing while
//    appearing to work. The tab therefore passes a no-op and says so, rather than a gesture that
//    silently re-requests the same 24 833 points.
//
// 5. **No `markArea` and no third series.** The episode shading belongs to the price chart, not to
//    two portfolio values — a crash span drawn behind an equity curve would suggest the curve was
//    measured against it. `backtestOption.test.ts` asserts the absence, so adding one is a test
//    failure and a decision, not a stray key.
//
// One duplication is deliberate: `epochOf` below is `option.ts`'s private helper, spelled a second
// time. Exporting it would edit `charts/option.ts`, which this milestone does not own, and importing
// it is impossible while it is private. The two spellings are two lines and are checked against each
// other by construction — both are `Date.parse(`${date}T00:00:00Z`)` — but a reviewer who prefers one
// spelling should promote the original and delete this copy.

import type { BacktestResponse } from '../api/types'
import { chart, seriesColors } from '../styles/tokens'
import type { MarketChartOption, MarketSeries, TimePoint } from './option'

/** The rule's line, named once so the legend, the table's caption and the tests agree. */
export const RULE_SERIES_NAME = 'The rule'

/** The baseline's line: always invested, or a single purchase, without the rule's trades. */
export const BASELINE_SERIES_NAME = 'Baseline'

/**
 * A `YYYY-MM-DD` date as epoch milliseconds at UTC midnight, or `null` if it is not a date.
 *
 * The second spelling of `option.ts`'s `epochOf` — see the header. `null` rather than `NaN` for the
 * same reason: a `NaN` in a time axis is a malformed option, and one bad row should drop one row.
 */
function epochOf(date: string): number | null {
  const epoch = Date.parse(`${date}T00:00:00Z`)
  return Number.isNaN(epoch) ? null : epoch
}

/** One plottable row: the epoch and the two values that belong to it. */
interface PlottedRow {
  readonly epoch: number
  readonly rule: number | null
  readonly baseline: number | null
}

/**
 * Pair the three parallel arrays row by row, dropping rows whose date does not parse.
 *
 * The index is shared across all three arrays, which is the wire's contract; a value array shorter
 * than `dates` (which the backend's validator forbids and a hand-built payload can still be) reads
 * past the end as `undefined` and becomes `null` here rather than a crash.
 */
function plottedRows(response: BacktestResponse): readonly PlottedRow[] {
  const rows: PlottedRow[] = []
  for (const [index, date] of response.dates.entries()) {
    const epoch = epochOf(date)
    if (epoch === null) continue
    rows.push({
      epoch,
      rule: response.rule_values[index] ?? null,
      baseline: response.baseline_values[index] ?? null,
    })
  }
  return rows
}

/**
 * One portfolio's equity curve, in the shape `option.ts` established.
 *
 * `sampling: 'lttb'` and `showSymbol: false` are the same two rendering hints the price chart uses:
 * 24 833 points is a drawing problem, not a data problem, and a symbol per point would be a smear.
 * The colour is written into both `lineStyle` and `itemStyle` because ECharts reads them in
 * different places — the line, and the symbol/tooltip marker — and a series coloured in only one of
 * them draws in the palette's default in the other.
 */
function curve(
  name: string,
  rows: readonly PlottedRow[],
  pick: (row: PlottedRow) => number | null,
  color: string,
): MarketSeries {
  const data: readonly TimePoint[] = rows.map((row) => [row.epoch, pick(row)])
  return {
    name,
    type: 'line',
    data,
    sampling: 'lttb',
    showSymbol: false,
    symbol: 'none',
    connectNulls: false,
    lineStyle: { width: chart.lineWidth, color },
    itemStyle: { color },
  }
}

/**
 * Turn one backtest response into the two-line chart.
 *
 * The axis is a plain `value` axis and not the price chart's `log`: two equity curves that start at
 * zero have no logarithm, and a log axis over an early all-zero stretch would drop the years before
 * the first contribution. The full-range zoom pair is decision 4; the two colours are
 * `seriesColors[0]` (blue, the primary datum) and `seriesColors[1]` (amber), so the rule reads as the
 * subject and the baseline as the comparison in the legend and on the plot alike.
 */
export function buildBacktestOption(response: BacktestResponse): MarketChartOption {
  const rows = plottedRows(response)
  const ruleColor = seriesColors[0] ?? chart.series.blue
  const baselineColor = seriesColors[1] ?? chart.series.amber

  const axisLine = { lineStyle: { color: chart.axisLine } } as const
  const axisLabel = { color: chart.axisLabel, fontSize: chart.font.axis } as const

  return {
    useUTC: true,
    tooltip: { trigger: 'axis' },
    color: [...seriesColors],
    xAxis: { type: 'time', axisLine, axisLabel, splitLine: { show: false } },
    yAxis: {
      type: 'value',
      axisLine,
      axisLabel,
      splitLine: { lineStyle: { color: chart.grid } },
    },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0, start: 0, end: 100 },
      { type: 'slider', xAxisIndex: 0, start: 0, end: 100 },
    ],
    series: [
      curve(RULE_SERIES_NAME, rows, (row) => row.rule, ruleColor),
      curve(BASELINE_SERIES_NAME, rows, (row) => row.baseline, baselineColor),
    ],
  }
}
