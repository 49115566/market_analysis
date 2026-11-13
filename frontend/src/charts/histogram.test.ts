// The distribution's semantics, asserted without a DOM: hand-computed bins, the degenerate cases,
// and the invariants a caption is allowed to state.
//
// Three of these carry the weight the plan's §4.1 table names:
//
//   1. **A `null` observation is excluded and never becomes a bin at zero.** The series type says a
//      `null` is "not measurable at this point", so the honest answer is that no return exists there
//      — not that the price stood still, and not that the two neighbours are one long return.
//   2. **An empty series yields no bins.** The naive implementation divides by a range of zero and
//      emits `NaN` edges or an infinite count; this one returns `bins: []`, and the tab says so.
//   3. **One distinct value yields one bin holding every return.** That is the one case where a
//      zero-width bar is the truth rather than a division by zero.
//
// One wording note the plan flags: §4.1 asks that "bin counts sum to the number of finite
// observations". A return is *two* adjacent finite observations, so on an unbroken series of M
// values there are M - 1 returns and the counts sum to M - 1. The invariant asserted here is the
// honest one — the counts sum to `dailyReturns(values).length` — and the fixture case spells the
// arithmetic out, because asserting M would require a fabricated return.

import { describe, expect, it } from 'vitest'

import {
  HISTOGRAM_BINS,
  buildHistogramOption,
  dailyReturns,
  histogramOf,
  seriesHistogram,
} from './histogram'
import type { SeriesResponse } from '../api/types'
import seriesFixture from '../api/__fixtures__/series_sp500.json'

const SERIES = seriesFixture as unknown as SeriesResponse

/** Every count in a histogram, in bin order. */
function counts(histogram: ReturnType<typeof histogramOf>): readonly number[] {
  return histogram.bins.map((bin) => bin.count)
}

/** Whether the bins' edges ascend and exactly tile the observed range. */
function tiles(histogram: ReturnType<typeof histogramOf>): boolean {
  for (let index = 1; index < histogram.bins.length; index += 1) {
    const previous = histogram.bins[index - 1]
    const current = histogram.bins[index]
    if (previous === undefined || current === undefined) return false
    if (!(current.lowerEdge > previous.lowerEdge)) return false
    if (current.lowerEdge !== previous.upperEdge) return false
  }
  return true
}

describe('dailyReturns turns adjacent observations into simple returns', () => {
  it('computes v[i] / v[i-1] - 1 and is one shorter than an unbroken series', () => {
    const returns = dailyReturns([100, 110, 99])
    expect(returns).toHaveLength(2)
    expect(returns[0]).toBeCloseTo(0.1, 12)
    expect(returns[1]).toBeCloseTo(-0.1, 12)
  })

  it('drops a pair whose either side is unmeasurable, rather than spanning the hole', () => {
    // Three returns would be the dishonest answer here: the second pair spans a hole, so neither
    // the return into it nor out of it exists.
    expect(dailyReturns([100, 110, null, 99, 100])).toHaveLength(2)
    expect(dailyReturns([null, 100, 110])).toHaveLength(1)
    expect(dailyReturns([100, 110, null])).toHaveLength(1)
    // A zero predecessor is not a denominator, so the pair after it is not a return…
    expect(dailyReturns([0, 100])).toHaveLength(0)
    expect(dailyReturns([100, 0, 50])).toHaveLength(1)
    // …while a price *falling* to zero is a real return: -100%, and worth counting.
    expect(dailyReturns([100, 0, 50])[0]).toBeCloseTo(-1, 12)
  })

  it('yields nothing for zero or one observation, because no pair exists', () => {
    expect(dailyReturns([])).toEqual([])
    expect(dailyReturns([42])).toEqual([])
    expect(dailyReturns([null])).toEqual([])
  })

  it('drops a non-finite observation instead of propagating it', () => {
    expect(dailyReturns([100, Number.NaN, 110])).toHaveLength(0)
    expect(dailyReturns([100, Number.POSITIVE_INFINITY])).toHaveLength(0)
  })

  it('is 24 832 returns for the fixture’s 24 833 values', () => {
    expect(SERIES.values).toHaveLength(24_833)
    expect(SERIES.values.filter((value) => value === null)).toHaveLength(0)
    expect(dailyReturns(SERIES.values)).toHaveLength(24_832)
  })
})

describe('histogramOf bins equal-width, with hand-computed counts', () => {
  it('puts [0, .01, .02] into two bins as [1, 2]', () => {
    const histogram = histogramOf([0, 0.01, 0.02], 2)
    expect(counts(histogram)).toEqual([1, 2])
    expect(histogram.bins[0]?.lowerEdge).toBeCloseTo(0, 12)
    expect(histogram.bins[0]?.upperEdge).toBeCloseTo(0.01, 12)
    expect(histogram.bins[1]?.upperEdge).toBeCloseTo(0.02, 12)
    expect(histogram.observations).toBe(3)
    expect(histogram.lowest).toBeCloseTo(0, 12)
    expect(histogram.highest).toBeCloseTo(0.02, 12)
  })

  it('counts a return exactly at the maximum in the last bin rather than dropping it', () => {
    // Five values over four bins: the maximum is on a bin edge, which is the case the inclusive
    // upper edge exists for.
    const histogram = histogramOf([0, 0.25, 0.5, 0.75, 1], 4)
    expect(counts(histogram)).toEqual([1, 1, 1, 2])
    expect(counts(histogram).reduce((sum, value) => sum + value, 0)).toBe(5)
  })

  it('never drops a return, and puts every one in exactly one bin', () => {
    const returns = dailyReturns(SERIES.values)
    const histogram = histogramOf(returns)
    expect(histogram.bins).toHaveLength(HISTOGRAM_BINS)
    expect(counts(histogram).reduce((sum, value) => sum + value, 0)).toBe(returns.length)
    expect(histogram.observations).toBe(returns.length)
    expect(counts(histogram).some((value) => value > 0)).toBe(true)
  })

  it('orders its edges, tiles the range, and covers the observed extremes', () => {
    const histogram = histogramOf(dailyReturns(SERIES.values))
    expect(tiles(histogram)).toBe(true)
    expect(histogram.bins[0]?.lowerEdge).toBe(histogram.lowest)
    expect(histogram.bins.at(-1)?.upperEdge).toBe(histogram.highest)
  })
})

describe('the degenerate cases are answered, not divided by zero', () => {
  it('yields no bins at all for an empty series or a one-value series', () => {
    for (const empty of [histogramOf([]), seriesHistogram([]), seriesHistogram([42])]) {
      expect(empty.bins).toEqual([])
      expect(empty.observations).toBe(0)
      expect(empty.lowest).toBeNull()
      expect(empty.highest).toBeNull()
    }
  })

  it('yields no bins, rather than a bin at zero, when every observation is a hole', () => {
    const holes = seriesHistogram([null, null, 100, null])
    expect(holes.bins).toEqual([])
    expect(holes.highest).toBeNull()
  })

  it('yields exactly one bin holding every return when every return is identical', () => {
    // A held price: 25 observations, 24 of them an unchanging return of zero.
    const flat = seriesHistogram(Array.from({ length: 25 }, () => 100))
    expect(flat.bins).toHaveLength(1)
    expect(flat.bins[0]?.count).toBe(24)
    expect(flat.bins[0]?.lowerEdge).toBe(0)
    expect(flat.bins[0]?.upperEdge).toBe(0)
    expect(flat.observations).toBe(24)
  })
})

describe('the emitted option says what the chart draws', () => {
  it('is a category axis over one bar series, and nothing to zoom', () => {
    const histogram = histogramOf([-0.02, 0, 0.01, 0.03], 3)
    const option = buildHistogramOption(histogram, 'S&P 500 daily returns')

    expect(option.xAxis.type).toBe('category')
    expect(option.series).toHaveLength(1)
    expect(option.series[0]?.type).toBe('bar')
    expect(option.series[0]?.name).toBe('S&P 500 daily returns')
    expect(option.series[0]?.data).toHaveLength(histogram.bins.length)
    expect(option.series[0]?.data.reduce((sum, value) => sum + value, 0)).toBe(
      histogram.observations,
    )
    expect('dataZoom' in option).toBe(false)
  })

  it('labels one edge per boundary, so the axis states the whole observed range', () => {
    const histogram = histogramOf([-0.02, 0, 0.01, 0.03], 3)
    const option = buildHistogramOption(histogram, 'returns')

    // One label per bar, plus the final upper edge — the axis' right-hand end, which is the highest
    // observed return and not an invented round number past it.
    expect(option.xAxis.data).toHaveLength(histogram.bins.length + 1)
    expect(histogram.highest).toBeCloseTo(0.03, 12)
    expect(option.xAxis.data.at(-1)).toBe('3.0%')
    // Formatted through `percent`, so a bar's label is the same spelling as a statistic's value.
    expect(option.xAxis.data[0]).toBe('-2.0%')
    expect(option.series[0]?.data).toHaveLength(histogram.bins.length)
  })

  it('keeps the count axis in whole returns', () => {
    const option = buildHistogramOption(histogramOf([0, 0.01, 0.02], 2), 'returns')
    expect(option.yAxis.type).toBe('value')
    expect(option.yAxis.minInterval).toBe(1)
  })

  it('emits an empty axis and an empty series for a history with no measurable return', () => {
    const option = buildHistogramOption(histogramOf([]), 'returns')
    expect(option.xAxis.data).toEqual([])
    expect(option.series[0]?.data).toEqual([])
  })
})
