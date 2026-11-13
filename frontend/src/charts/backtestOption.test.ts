// The backtest chart's proof, offline and without a DOM: `buildBacktestOption` is pure, so every
// semantic fact is an object comparison. No ECharts instance is constructed and neither module
// touches the network, which is why `fetch` is not stubbed here.
//
// Four assertions carry the most weight, and each is a way this chart could look right and be wrong:
//
//   1. **Exactly two series, named by the two exported constants.** The plan's requirement is "the
//      two paired equity curves on one chart"; a single merged line, or a third line nobody asked
//      for, would satisfy "a chart" and fail the requirement.
//   2. **The values are paired by index.** `dates[1]` belongs to `rule_values[1]`; a builder that
//      looked a value up by date, or that lost one array's alignment, would draw one plan's numbers
//      against the other's dates and be invisible in a screenshot.
//   3. **A `null` value stays a `null` point, and `connectNulls` is `false`.** Dropping the point or
//      bridging it both draw a line through a value that does not exist.
//   4. **No `markArea` and no third series.** The episode shading belongs to the price chart; drawn
//      behind an equity curve it would suggest the curve was measured against a crash span. That is
//      asserted as an absence so it is a decision rather than a stray key.
//
// The fixtures are the two recordings from milestone 2, both windowed to `start=2015-01-01` for the
// contribution calendar but **not** windowed in their curves: `run_contributions`/`run_lump_sum`
// take their dates from the body, so `dates` runs the whole 24 833-point history. That is exactly why
// the tests that assert on the drawn option assert lengths, endpoints and a hand-built small payload
// rather than deep-comparing 24 833 pairs.

import { describe, expect, it } from 'vitest'

import { BASELINE_SERIES_NAME, RULE_SERIES_NAME, buildBacktestOption } from './backtestOption'
import type { MarketChartOption } from './option'
import type { BacktestResponse } from '../api/types'
import type { EChartsCoreOption } from 'echarts/core'
import { chart, seriesColors } from '../styles/tokens'
import contributionsFixture from '../api/__fixtures__/backtest_contributions_sp500.json'
import lumpSumFixture from '../api/__fixtures__/backtest_lump_sum_sp500.json'

/**
 * The recorded payloads, typed.
 *
 * The casts are safe by construction — these are recordings of `schemas.BacktestResponse`, which
 * `api/types.ts` mirrors — and necessary because a static JSON import widens every string literal to
 * `string`. The assertions below read recorded numbers, so a cast that hid a shape mismatch would
 * fail them rather than pass.
 */
const CONTRIBUTIONS = contributionsFixture as unknown as BacktestResponse
const LUMP_SUM = lumpSumFixture as unknown as BacktestResponse

/**
 * A `YYYY-MM-DD` date as epoch milliseconds at UTC midnight.
 *
 * Spelled out rather than shared with the module under test on purpose: the builder's own conversion
 * must be checked against a second implementation, which is how `option.test.ts` pins the same rule.
 */
function epoch(date: string): number {
  return Date.parse(`${date}T00:00:00Z`)
}

/** A small hand-built response, so the pairing and null rules are read off three rows, not 24 833. */
function responseOf(
  dates: readonly string[],
  rule: readonly (number | null)[],
  baseline: readonly (number | null)[],
): BacktestResponse {
  return {
    ...CONTRIBUTIONS,
    dates,
    rule_values: rule,
    baseline_values: baseline,
  } as unknown as BacktestResponse
}

/** The two series, by position, asserting there are exactly two. */
function pair(option: MarketChartOption) {
  expect(option.series).toHaveLength(2)
  const rule = option.series[0]
  const baseline = option.series[1]
  if (rule === undefined || baseline === undefined) throw new Error('the pair was not emitted')
  return [rule, baseline] as const
}

describe('the two curves', () => {
  it('draws exactly two lines, the rule first and the baseline second', () => {
    const [rule, baseline] = pair(buildBacktestOption(CONTRIBUTIONS))
    expect(rule.name).toBe(RULE_SERIES_NAME)
    expect(baseline.name).toBe(BASELINE_SERIES_NAME)
    expect(rule.name).not.toBe(baseline.name)
  })

  it('is a pair of lines, sampled, with no symbols and no bridging of gaps', () => {
    for (const series of buildBacktestOption(CONTRIBUTIONS).series) {
      expect(series.type).toBe('line')
      expect(series.sampling).toBe('lttb')
      expect(series.showSymbol).toBe(false)
      // The one that stops a straight line being drawn through a stretch with no value.
      expect(series.connectNulls).toBe(false)
    }
  })

  it('colours the two lines differently, from the palette’s first two entries', () => {
    const [rule, baseline] = pair(buildBacktestOption(CONTRIBUTIONS))
    expect(rule.lineStyle.color).toBe(seriesColors[0])
    expect(baseline.lineStyle.color).toBe(seriesColors[1])
    expect(rule.lineStyle.color).not.toBe(baseline.lineStyle.color)
    // ECharts reads the line and the symbol in different places; a series coloured in only one of
    // them draws the palette's default in the other.
    expect(rule.itemStyle.color).toBe(seriesColors[0])
    expect(baseline.itemStyle.color).toBe(seriesColors[1])
    // And the same width, because neither line is an annotation on the other.
    expect(rule.lineStyle.width).toBe(chart.lineWidth)
  })

  it('carries no episode shading and no third series', () => {
    const option = buildBacktestOption(CONTRIBUTIONS)
    expect(option.series).toHaveLength(2)
    for (const series of option.series) {
      // The price chart's `MarkAreaShading` belongs to episodes; an equity curve has none.
      expect(series.markArea).toBeUndefined()
    }
  })
})

describe('the axes and the zoom', () => {
  it('uses a time axis drawn in UTC, so a calendar day is not shifted by a timezone', () => {
    const option = buildBacktestOption(CONTRIBUTIONS)
    expect(option.xAxis.type).toBe('time')
    expect(option.useUTC).toBe(true)
  })

  it('uses a value axis, because an equity curve that starts at zero has no logarithm', () => {
    expect(buildBacktestOption(CONTRIBUTIONS).yAxis.type).toBe('value')
  })

  it('emits the zoom pair at full range, which the type requires', () => {
    // `MarketChartOption.dataZoom` is required and `MarketChart` takes that type, so the pair is
    // emitted at full range: the gesture exists and is a documented no-op (see the module header).
    const option = buildBacktestOption(CONTRIBUTIONS)
    expect(option.dataZoom).toHaveLength(2)
    for (const zoom of option.dataZoom) {
      expect(zoom.start).toBe(0)
      expect(zoom.end).toBe(100)
      expect(zoom.xAxisIndex).toBe(0)
    }
  })

  it('assigns to an ECharts option with no cast, the compile-time half', () => {
    // A type-level assertion: the narrow type could drift from what `setOption` accepts, and a cast
    // here is where a wrong assertion would hide.
    const option: EChartsCoreOption = buildBacktestOption(CONTRIBUTIONS)
    expect(option).toBeDefined()
  })
})

describe('the pairing', () => {
  it('plots a hand-built response in `dates` order, values paired by index', () => {
    const [rule, baseline] = pair(
      buildBacktestOption(
        responseOf(
          ['2001-01-02', '2001-01-03', '2001-01-04'],
          [100, 101.5, 99],
          [100, 99.5, 98],
        ),
      ),
    )
    expect(rule.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), 101.5],
      [epoch('2001-01-04'), 99],
    ])
    expect(baseline.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), 99.5],
      [epoch('2001-01-04'), 98],
    ])
  })

  it('keeps a `null` in either array as a `null` point, which no bridging may hide', () => {
    const [rule, baseline] = pair(
      buildBacktestOption(
        responseOf(['2001-01-02', '2001-01-03'], [100, null], [null, 99]),
      ),
    )
    // A dropped index would put 99 on the 2nd; a coerced zero would draw through the axis.
    expect(rule.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), null],
    ])
    expect(baseline.data).toStrictEqual([
      [epoch('2001-01-02'), null],
      [epoch('2001-01-03'), 99],
    ])
  })

  it('reads a short value array as `null` rather than throwing', () => {
    // The backend's `_check_curves` forbids this; a hand-built payload can still be short, and the
    // honest reading is "not measurable here" rather than a crash on a chart.
    const [rule, baseline] = pair(
      buildBacktestOption(responseOf(['2001-01-02', '2001-01-03'], [100], [100])),
    )
    expect(rule.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), null],
    ])
    expect(baseline.data).toHaveLength(2)
  })

  it('drops a date the calendar cannot parse, from both curves at once', () => {
    const [rule, baseline] = pair(
      buildBacktestOption(
        responseOf(['2001-01-02', 'not-a-date', '2001-01-04'], [100, 101, 102], [90, 91, 92]),
      ),
    )
    expect(rule.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-04'), 102],
    ])
    expect(baseline.data).toStrictEqual([
      [epoch('2001-01-02'), 90],
      [epoch('2001-01-04'), 92],
    ])
  })

  it('draws nothing, and throws nothing, for an empty response', () => {
    const option = buildBacktestOption(responseOf([], [], []))
    expect(option.series).toHaveLength(2)
    expect(option.series[0]?.data).toStrictEqual([])
    expect(option.series[1]?.data).toStrictEqual([])
  })
})

describe('the recorded payloads', () => {
  it('plots the contributions run over the whole history, one pair per date', () => {
    const [rule, baseline] = pair(buildBacktestOption(CONTRIBUTIONS))
    // The plan's §2.6 measurement: the curves are not windowed by the request's own dates.
    expect(rule.data).toHaveLength(CONTRIBUTIONS.dates.length)
    expect(baseline.data).toHaveLength(CONTRIBUTIONS.dates.length)
    expect(rule.data[0]?.[0]).toBe(epoch(CONTRIBUTIONS.dates[0] as string))
    const last = CONTRIBUTIONS.dates.at(-1) as string
    expect(rule.data.at(-1)?.[0]).toBe(epoch(last))
    // And the values are the payload's own, not a re-derivation: the final rule value is the
    // summary's `final_value`, which is the equality that makes the table and the chart one story.
    expect(rule.data.at(-1)?.[1]).toBe(CONTRIBUTIONS.rule_values.at(-1))
  })

  it('plots the lump-sum run too, whose two curves start together and then part', () => {
    const [rule, baseline] = pair(buildBacktestOption(LUMP_SUM))
    expect(rule.data).toHaveLength(LUMP_SUM.dates.length)
    // The lump sum is a single purchase, so the early years are all zero for both plans.
    expect(rule.data[0]).toStrictEqual([epoch(LUMP_SUM.dates[0] as string), 0])
    expect(baseline.data[0]).toStrictEqual([epoch(LUMP_SUM.dates[0] as string), 0])
    // By the end the baseline is a different portfolio, which is the comparison the tab exists for.
    expect(rule.data.at(-1)?.[1]).not.toBe(baseline.data.at(-1)?.[1])
  })
})
