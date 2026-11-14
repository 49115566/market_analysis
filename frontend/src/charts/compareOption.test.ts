// The compare overlay's proof, offline and without a DOM: `buildCompareOption` is pure, so every
// semantic fact is an object comparison. No ECharts instance is constructed and neither module
// touches the network, which is why `fetch` is not stubbed here — the `backtestOption.test.ts` shape.
//
// Five assertions carry the most weight, and each is a way this chart could look right and be wrong:
//
//   1. **Exactly one series per selected market, in the payload's own order, named for its market.**
//      The plan's requirement is "the overlay of the selected markets on one chart"; a merged line,
//      a missing one, or three lines whose names are their slugs would all satisfy "a chart" and fail
//      the requirement — and the last of those is invisible on the plot, because
//      `MarketChartOption` carries no `legend` (§2.8).
//   2. **Each market's colour equals `seriesColour(index)` in both `lineStyle` and `itemStyle`.** The
//      page's key is built from the same function, so this equality *is* "the key and the plot cannot
//      disagree".
//   3. **Each market keeps its own dates, and a `null` stays a `null` point.** The inner join belongs
//      to the correlation matrix (plan D6); a builder that aligned the overlay would draw a line
//      through bars no single market holds, and one that bridged a gap would draw through a value
//      that does not exist.
//   4. **No `markArea` and no moving-average second series.** The episode shading belongs to the price
//      chart, and a same-coloured overlay per market would make "one line per market" false. Both are
//      asserted as absences, so adding either is a decision and a test failure rather than a stray key.
//   5. **The zoom carries the view's own window.** `/compare` windows the overlay server-side, so a
//      deep-linked `?start=` must look windowed; the backtest chart's full-range no-op is the wrong
//      reading here and this case is what distinguishes them.

import { describe, expect, it } from 'vitest'

import { buildCompareOption, marketName, seriesColour } from './compareOption'
import type { MarketChartOption } from './option'
import type { CompareResponse, MarketRow } from '../api/types'
import type { EChartsCoreOption } from 'echarts/core'
import { chart, seriesColors } from '../styles/tokens'
import compareFixture from '../api/__fixtures__/compare_sp500_gold_dax.json'
import marketsFixture from '../api/__fixtures__/markets.json'

/**
 * The recorded payload and the recorded rows, typed.
 *
 * The casts are safe by construction — these are recordings of `schemas.CompareResponse` and
 * `schemas.MarketsResponse`, which `api/types.ts` mirrors — and necessary because a static JSON
 * import widens every string literal to `string`.
 */
const COMPARE = compareFixture as unknown as CompareResponse
const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]

/**
 * A `YYYY-MM-DD` date as epoch milliseconds at UTC midnight.
 *
 * Spelled out rather than shared with the module under test on purpose: the builder's own conversion
 * must be checked against a second implementation, which is how `option.test.ts` and
 * `backtestOption.test.ts` pin the same rule.
 */
function epoch(date: string): number {
  return Date.parse(`${date}T00:00:00Z`)
}

/**
 * A small hand-built payload over three markets, so the pairing and null rules are read off a handful
 * of rows rather than 24 833. Each market deliberately has a **different** calendar, which is the
 * property the overlay must preserve and the matrix must not.
 */
function payloadOf(
  markets: readonly string[],
  overlay: readonly { seriesId: string; dates: readonly string[]; values: readonly (number | null)[] }[],
): CompareResponse {
  return {
    ...COMPARE,
    markets,
    overlay: overlay.map((curve) => ({
      series_id: curve.seriesId,
      dates: curve.dates,
      values: curve.values,
    })),
  }
}

/** The three recorded markets, by position, asserting there are exactly three. */
function trio(option: MarketChartOption) {
  expect(option.series).toHaveLength(3)
  const [first, second, third] = option.series
  if (first === undefined || second === undefined || third === undefined) {
    throw new Error('the three lines were not emitted')
  }
  return [first, second, third] as const
}

describe('one line per selected market', () => {
  it('draws a line for each market, in the payload’s order, named for the market', () => {
    const [sp500, gold, dax] = trio(buildCompareOption(COMPARE, ROWS, COMPARE.view))
    // The display names from `/api/markets`, not the slugs: the tooltip is the only place a line is
    // named on the plot, so a slug there would leave the reader translating.
    expect(sp500.name).toBe('S&P 500')
    expect(gold.name).toBe('Gold')
    expect(dax.name).toBe('DAX')
    expect(COMPARE.markets).toEqual(['sp500', 'gold', 'dax'])
  })

  it('follows the payload’s order rather than a sort, so the key’s order is the plot’s', () => {
    const reversed = payloadOf(
      ['dax', 'sp500', 'gold'],
      COMPARE.overlay.map((curve) => ({
        seriesId: curve.series_id,
        dates: curve.dates,
        values: curve.values,
      })),
    )
    expect(buildCompareOption(reversed, ROWS, reversed.view).series.map((s) => s.name)).toEqual([
      'DAX',
      'S&P 500',
      'Gold',
    ])
  })

  it('is a set of sampled lines with no symbols and no bridging of gaps', () => {
    for (const series of buildCompareOption(COMPARE, ROWS, COMPARE.view).series) {
      expect(series.type).toBe('line')
      expect(series.sampling).toBe('lttb')
      expect(series.showSymbol).toBe(false)
      // The one that stops a straight line being drawn through a stretch with no value.
      expect(series.connectNulls).toBe(false)
    }
  })
})

describe('the colours', () => {
  it('gives every market a distinct colour, from the palette’s order', () => {
    const option = buildCompareOption(COMPARE, ROWS, COMPARE.view)
    expect(option.series.map((series) => series.lineStyle.color)).toEqual([
      seriesColors[0],
      seriesColors[1],
      seriesColors[2],
    ])
    // ECharts reads the line and the symbol/tooltip marker in different places; a series coloured in
    // only one of them draws the palette's default in the other — which is how a key drifts from a
    // plot. The two must be equal *per series*, not merely present.
    for (const series of option.series) {
      expect(series.itemStyle.color).toBe(series.lineStyle.color)
    }
    expect(seriesColors.slice(0, 3)).toHaveLength(3)
    expect(new Set(seriesColors).size).toBe(seriesColors.length)
  })

  it('names each market’s colour through the one exported rule the key also reads', () => {
    const option = buildCompareOption(COMPARE, ROWS, COMPARE.view)
    for (const [index, series] of option.series.entries()) {
      expect(series.lineStyle.color).toBe(seriesColour(index))
    }
    // And the option's own palette list agrees, so a series that somehow lost its explicit colour
    // still lands on the same one.
    expect(option.color).toEqual([0, 1, 2].map((index) => seriesColour(index)))
  })

  it('repeats a colour rather than failing for an index past the palette', () => {
    // The cap is 8 and the palette is 8, so the backend refuses a ninth market with a 422 before a
    // chart is drawn; this is the hand-built-payload branch, and it must not throw or return
    // `undefined` into a `lineStyle`.
    expect(seriesColour(seriesColors.length)).toBe(seriesColors[0])
    expect(seriesColour(seriesColors.length + 1)).toBe(seriesColors[1])
    // An index that names nothing at all still answers a colour: `undefined` in a `lineStyle` is a
    // malformed option, so the palette's first entry is the fallback rather than a throw.
    expect(seriesColour(-1)).toBe(chart.series.blue)
  })
})

describe('the axes', () => {
  it('uses a time axis drawn in UTC, so a calendar day is not shifted by a timezone', () => {
    const option = buildCompareOption(COMPARE, ROWS, COMPARE.view)
    expect(option.xAxis.type).toBe('time')
    expect(option.useUTC).toBe(true)
    expect(option.tooltip.trigger).toBe('axis')
  })

  it('takes the y-axis kind from the view, the one field the backend calls display-only', () => {
    expect(buildCompareOption(COMPARE, ROWS, COMPARE.view).yAxis.type).toBe('value')
    expect(
      buildCompareOption(COMPARE, ROWS, { ...COMPARE.view, axis: 'log' }).yAxis.type,
    ).toBe('log')
  })
})

describe('the zoom', () => {
  it('emits the pair at full range when the view has no window', () => {
    const option = buildCompareOption(COMPARE, ROWS, COMPARE.view)
    expect(option.dataZoom).toHaveLength(2)
    expect(option.dataZoom.map((zoom) => zoom.type)).toEqual(['inside', 'slider'])
    for (const zoom of option.dataZoom) {
      expect(zoom.xAxisIndex).toBe(0)
      expect(zoom.start).toBe(0)
      expect(zoom.end).toBe(100)
    }
  })

  it('carries the view’s own window, because this route really does window the curve', () => {
    // The difference from `backtestOption`'s full-range no-op: `/compare` composes each curve through
    // `compose_curve`, so a deep-linked `?start=` narrows the data — and the zoom must say so.
    const option = buildCompareOption(COMPARE, ROWS, {
      ...COMPARE.view,
      start: '2001-01-02',
      end: '2003-04-04',
    })
    for (const zoom of option.dataZoom) {
      expect(zoom.startValue).toBe(epoch('2001-01-02'))
      expect(zoom.endValue).toBe(epoch('2003-04-04'))
      expect(zoom.start).toBeUndefined()
      expect(zoom.end).toBeUndefined()
    }
  })

  it('pins a one-sided window to the data’s free edge', () => {
    const option = buildCompareOption(COMPARE, ROWS, { ...COMPARE.view, start: '2001-01-02' })
    for (const zoom of option.dataZoom) {
      expect(zoom.startValue).toBe(epoch('2001-01-02'))
      expect(zoom.end).toBe(100)
    }
  })

  it('assigns to an ECharts option with no cast, the compile-time half', () => {
    const option: EChartsCoreOption = buildCompareOption(COMPARE, ROWS, COMPARE.view)
    expect(option).toBeDefined()
  })
})

describe('the pairing', () => {
  it('plots a hand-built payload in each market’s own dates, values paired by index', () => {
    const [sp500, gold] = trio(
      buildCompareOption(
        payloadOf(
          ['sp500', 'gold', 'dax'],
          [
            { seriesId: 'sp500', dates: ['2001-01-02', '2001-01-03'], values: [100, 101.5] },
            { seriesId: 'gold', dates: ['2001-01-02', '2001-01-04'], values: [50, 51] },
            { seriesId: 'dax', dates: ['2001-01-03'], values: [10] },
          ],
        ),
        ROWS,
        COMPARE.view,
      ),
    )
    expect(sp500.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), 101.5],
    ])
    // Its own calendar: the 3rd is absent rather than filled with the S&P's date.
    expect(gold.data).toStrictEqual([
      [epoch('2001-01-02'), 50],
      [epoch('2001-01-04'), 51],
    ])
  })

  it('keeps a `null` in a curve as a `null` point, which no bridging may hide', () => {
    const [sp500] = trio(
      buildCompareOption(
        payloadOf(
          ['sp500', 'gold', 'dax'],
          [
            { seriesId: 'sp500', dates: ['2001-01-02', '2001-01-03', '2001-01-04'], values: [100, null, 102] },
            { seriesId: 'gold', dates: [], values: [] },
            { seriesId: 'dax', dates: [], values: [] },
          ],
        ),
        ROWS,
        COMPARE.view,
      ),
    )
    // A dropped index would put 102 on the 3rd; a coerced zero would draw through the axis.
    expect(sp500.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), null],
      [epoch('2001-01-04'), 102],
    ])
  })

  it('reads a short values array as `null` rather than throwing', () => {
    // The backend's `_check_curve` forbids this; a hand-built payload can still be short, and the
    // honest reading is "not measurable here" rather than a crash on a chart.
    const [sp500] = trio(
      buildCompareOption(
        payloadOf(
          ['sp500', 'gold', 'dax'],
          [
            { seriesId: 'sp500', dates: ['2001-01-02', '2001-01-03'], values: [100] },
            { seriesId: 'gold', dates: [], values: [] },
            { seriesId: 'dax', dates: [], values: [] },
          ],
        ),
        ROWS,
        COMPARE.view,
      ),
    )
    expect(sp500.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-03'), null],
    ])
  })

  it('drops an unparseable date from one market’s line only', () => {
    const [sp500, gold] = trio(
      buildCompareOption(
        payloadOf(
          ['sp500', 'gold', 'dax'],
          [
            { seriesId: 'sp500', dates: ['2001-01-02', 'not-a-date', '2001-01-04'], values: [100, 101, 102] },
            { seriesId: 'gold', dates: ['2001-01-02', '2001-01-03', '2001-01-04'], values: [50, 51, 52] },
            { seriesId: 'dax', dates: [], values: [] },
          ],
        ),
        ROWS,
        COMPARE.view,
      ),
    )
    // One bad row drops one row from one market: gold's 3rd is untouched.
    expect(sp500.data).toStrictEqual([
      [epoch('2001-01-02'), 100],
      [epoch('2001-01-04'), 102],
    ])
    expect(gold.data).toHaveLength(3)
  })

  it('draws every selected market, with an empty line for one the payload did not carry', () => {
    // "One line per selection" must survive a payload that is one curve short, or the key and the
    // plot would disagree about how many markets are on screen.
    const option = buildCompareOption(
      payloadOf(
        ['sp500', 'gold'],
        [{ seriesId: 'sp500', dates: ['2001-01-02'], values: [100] }],
      ),
      ROWS,
      COMPARE.view,
    )
    expect(option.series).toHaveLength(2)
    expect(option.series[1]?.name).toBe('Gold')
    expect(option.series[1]?.data).toStrictEqual([])
  })

  it('draws nothing, and throws nothing, for an empty payload', () => {
    const option = buildCompareOption(payloadOf([], []), ROWS, COMPARE.view)
    expect(option.series).toStrictEqual([])
    expect(option.color).toStrictEqual([])
    expect(option.xAxis.type).toBe('time')
  })
})

describe('what the overlay deliberately does not draw', () => {
  it('carries no episode shading', () => {
    for (const series of buildCompareOption(COMPARE, ROWS, COMPARE.view).series) {
      // `MarkAreaShading` belongs to the price chart; behind three markets' lines it would suggest
      // each was measured against the same crash span.
      expect(series.markArea).toBeUndefined()
    }
  })

  it('draws one line per market even when the view asks for a moving average', () => {
    // `compare.py` says `moving_average` "changes nothing here" and the payload carries no average
    // array, so a second same-coloured line per market would be invented *and* would break the
    // one-line-per-market property the key is built on. `ComparePage` says so in words instead.
    const option = buildCompareOption(COMPARE, ROWS, { ...COMPARE.view, moving_average: 200 })
    expect(option.series).toHaveLength(3)
    expect(option.series.map((series) => series.name)).toEqual(['S&P 500', 'Gold', 'DAX'])
  })

  it('marks the data line with no `z`, because there is no overlay to sit above', () => {
    for (const series of buildCompareOption(COMPARE, ROWS, COMPARE.view).series) {
      expect(series.z).toBeUndefined()
    }
  })
})

describe('the name lookup', () => {
  it('resolves a market’s display name, and falls back to the slug rather than `undefined`', () => {
    expect(marketName(ROWS, 'sp500')).toBe('S&P 500')
    // A slug the picker does not offer — a hand-edited URL — is still readable in a tooltip.
    expect(marketName(ROWS, 'not_a_market')).toBe('not_a_market')
  })
})

describe('the recorded payload', () => {
  it('plots each market over its own full history, one pair per date', () => {
    const option = buildCompareOption(COMPARE, ROWS, COMPARE.view)
    for (const [index, seriesId] of COMPARE.markets.entries()) {
      const curve = COMPARE.overlay[index]
      if (curve === undefined) throw new Error('the payload is missing a curve')
      expect(curve.series_id).toBe(seriesId)
      const series = option.series[index]
      expect(series?.data).toHaveLength(curve.dates.length)
      expect(series?.data[0]?.[0]).toBe(epoch(curve.dates[0] as string))
      expect(series?.data.at(-1)?.[0]).toBe(epoch(curve.dates.at(-1) as string))
      // The values are the payload's own, not a re-derivation.
      expect(series?.data.at(-1)?.[1]).toBe(curve.values.at(-1))
    }
    // D6's measurement: the three histories are different lengths, so the overlay did not inner-join.
    expect(COMPARE.overlay.map((curve) => curve.dates.length)).toEqual([24833, 6575, 9830])
    expect(chart.lineWidth).toBe(1.5)
  })
})
