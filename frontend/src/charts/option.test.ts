// The chart option's proof, offline and without a DOM: `buildOption` is pure, so every semantic
// fact is an object comparison. No ECharts instance is constructed and neither module touches the
// network, which is why `fetch` is not stubbed here.
//
// The three assertions that carry the most weight, and why:
//
//   1. **The overlay's last point equals `/stats`'s `moving_average_level`**, exactly. That is the
//      whole mitigation for D6/§2.5: the browser is allowed to compute the average only because a
//      number already on the wire can catch it inventing a different one. It holds because
//      `series_sp500.json` was recorded with no `start`/`end` window — `/series` returns windowed
//      values while the pipeline computes the level over the pre-window series, so a windowed
//      fixture would fail on a *correct* implementation (`client.test.ts`'s header records this).
//   2. **`xAxis.type` is `'time'`, never `'category'`.** The from/to pickers, drag-to-zoom and LTTB
//      all rest on it: an index cannot be spelled as a date or survive decimation (D3/§2.4).
//   3. **A `null` value stays a `null` point.** Dropping the index or coercing it to `0` would draw
//      a line through a level that does not exist — the one lie a chart can tell silently.
//
// The fixtures are recordings from `make offline-ingest`, not hand-written payloads. Their `view`
// echoes disagree on purpose and harmlessly: `series_sp500.json` asked for `moving_average=200`,
// `episodes_sp500.json` used the default view. `buildOption` takes the view as an argument, so the
// view under test is always spelled by the test; the fixtures supply data only.

import { describe, expect, it } from 'vitest'

import { buildOption, movingAverage } from './option'
import type { MarketChartOption } from './option'
import { DEFAULT_VIEW, type EpisodeOut, type SeriesResponse, type ViewState } from '../api/types'
import type { EChartsCoreOption } from 'echarts/core'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'
import { chart, seriesColors } from '../styles/tokens'

/**
 * The recorded payloads, typed.
 *
 * The casts are safe by construction — these are recordings of `schemas.SeriesResponse` and
 * `schemas.EpisodesResponse`, which `api/types.ts` mirrors — and necessary because a static JSON
 * import widens every string literal to `string`. The assertions below read real recorded numbers,
 * so a cast that hid a shape mismatch would fail them rather than pass.
 */
const SERIES = seriesFixture as unknown as SeriesResponse
const EPISODES = episodesFixture.episodes as unknown as readonly EpisodeOut[]
const STATS = statsFixture

/** The `sp500` fixture's own view echo, which is also the view the series was recorded under. */
const SERIES_VIEW = seriesFixture.view as ViewState

/**
 * A `YYYY-MM-DD` date as epoch milliseconds at UTC midnight.
 *
 * Spelled out rather than shared with the module under test on purpose: the builder's own
 * conversion must be checked against a second implementation, and `1927-12-30` is the fixture's
 * first date, so a `Date`-instead-of-UTC slip here fails instead of silently matching.
 */
function epoch(date: string): number {
  return Date.parse(`${date}T00:00:00Z`)
}

/** A view with the overlay on, over the fixture's whole (unwindowed) history. */
const OVERLAY_VIEW: ViewState = { ...DEFAULT_VIEW, moving_average: 200 }

/** The overlay series, when there is one. Named so every assertion reads the same way. */
function overlayOf(option: MarketChartOption) {
  return option.series.find((series) => series.name.startsWith('Moving average'))
}

/** The option's data series — always `series[0]` by the builder's contract. */
function dataOf(option: MarketChartOption) {
  const series = option.series[0]
  if (series === undefined) throw new Error('buildOption emitted no series')
  return series
}

describe('the axes carry the two display facts', () => {
  it('uses a time axis, never a category axis', () => {
    // D3/§2.4: the from/to pickers and drag-to-zoom are one control only on a time axis, and a
    // category axis makes the zoom index-based, which LTTB sampling would then invalidate.
    expect(buildOption(DEFAULT_VIEW, SERIES, EPISODES).xAxis.type).toBe('time')
  })

  it("draws a log view on ECharts' 'log' axis and a linear one on 'value'", () => {
    // Not 'linear': ECharts spells a continuous numeric axis 'value', and this is the pair §6.1
    // pins. The log axis is display-only — the levels drawn are the same numbers either way.
    expect(buildOption({ ...DEFAULT_VIEW, axis: 'log' }, SERIES, EPISODES).yAxis.type).toBe('log')
    expect(buildOption({ ...DEFAULT_VIEW, axis: 'linear' }, SERIES, EPISODES).yAxis.type).toBe(
      'value',
    )
  })

  it('formats the time axis in UTC, so a west-of-Greenwich browser cannot shift a date', () => {
    // Every epoch is the wire date's UTC midnight; without this flag the label is the local day,
    // which is the 29th for `1927-12-30` anywhere west of Greenwich.
    expect(buildOption(DEFAULT_VIEW, SERIES, EPISODES).useUTC).toBe(true)
  })

  it('pairs dates with values as [epochMs, value], from the fixture date', () => {
    const option = buildOption(DEFAULT_VIEW, SERIES, EPISODES)
    const data = dataOf(option).data

    expect(data).toHaveLength(SERIES.dates.length)
    // Pinned on one known date, so a `Date`-instead-of-UTC conversion fails deterministically.
    expect(epoch('1927-12-30')).toBe(-1325635200000)
    expect(data[0]).toEqual([-1325635200000, SERIES.values[0]])
    expect(data.at(-1)?.[0]).toBe(epoch(SERIES.dates.at(-1) ?? ''))
  })
})

describe('the curve is sampled, and nulls break it rather than being filled', () => {
  it("carries sampling: 'lttb' on every line", () => {
    // D4: a rendering hint, not decimation — the tooltip still reads real observations, and the
    // probe measured 73 ms -> 37 ms on the full 24 833-point history.
    for (const series of buildOption(OVERLAY_VIEW, SERIES, EPISODES).series) {
      expect(series.sampling).toBe('lttb')
    }
  })

  it('does not bridge a gap: connectNulls is false', () => {
    expect(dataOf(buildOption(DEFAULT_VIEW, SERIES, EPISODES)).connectNulls).toBe(false)
  })

  it('keeps a null value as a null point, at the right index', () => {
    // A held price with a zero in it has no log-space answer, so the wire's `null` is a point with
    // no value rather than a missing point. Dropping the index would shift every later date by one
    // and coercing to 0 would draw a crash that did not happen.
    const values = [...SERIES.values]
    values[2] = null
    const series: SeriesResponse = { ...SERIES, values }

    const data = dataOf(buildOption(DEFAULT_VIEW, series, EPISODES)).data

    expect(data).toHaveLength(SERIES.dates.length)
    expect(data[2]).toEqual([epoch(SERIES.dates[2] ?? ''), null])
    expect(data[3]?.[1]).toBe(SERIES.values[3])
  })
})

describe('the moving-average overlay is the number /stats publishes', () => {
  it('ends exactly at moving_average_level, bit for bit', () => {
    // The assertion D6 rests on. `toBe`, not `toBeCloseTo`: a trailing mean over the same window
    // that produces a different last value at *any* ulp is reproducing a different average, and the
    // gap figure in `/stats` differs from a recomputation only in the last two ulps, which is why
    // the level is the one that can be pinned this hard.
    const option = buildOption(OVERLAY_VIEW, SERIES, EPISODES)
    const overlay = overlayOf(option)

    expect(overlay).toBeDefined()
    expect(overlay?.data.at(-1)).toEqual([epoch(SERIES.dates.at(-1) ?? ''), STATS.moving_average_level])
    expect(overlay?.data.at(-1)?.[1]).toBe(7331.078413085937)
  })

  it('computes the same series the fixture was recorded under', () => {
    // The fixture's own view asked for the overlay, so its recorded window is the honest input.
    expect(SERIES_VIEW.moving_average).toBe(200)
    const overlay = overlayOf(buildOption(SERIES_VIEW, SERIES, EPISODES))

    expect(overlay?.data.at(-1)?.[1]).toBe(STATS.moving_average_level)
  })

  it('has exactly window - 1 null points of warm-up, not zeros', () => {
    // The two places a naive implementation differs: `min_periods: 1` fills the warm-up, and a
    // centred window shifts the series. Both are caught here and by the equality above.
    const overlay = overlayOf(buildOption(OVERLAY_VIEW, SERIES, EPISODES))
    const data = overlay?.data ?? []

    expect(data).toHaveLength(SERIES.dates.length)
    const leading = data.slice(0, 199)
    expect(leading).toHaveLength(199)
    expect(leading.every((point) => point[1] === null)).toBe(true)
    // Not a single zero anywhere in the warm-up: `0` is a level, `null` is "no average yet".
    expect(leading.some((point) => point[1] === 0)).toBe(false)
    expect(data[199]?.[1]).not.toBeNull()
  })

  it('emits the overlay as series[1], in the amber annotation colour and thinner', () => {
    const option = buildOption(OVERLAY_VIEW, SERIES, EPISODES)

    expect(option.series).toHaveLength(2)
    expect(option.series[1]?.name).toBe('Moving average (200)')
    expect(option.series[1]?.lineStyle).toEqual({
      width: chart.overlayLineWidth,
      color: chart.overlayLine,
    })
    expect(option.series[1]?.lineStyle.width).toBeLessThan(dataOf(option).lineStyle.width)
  })

  it('emits no overlay at all when the view asks for none', () => {
    const option = buildOption(DEFAULT_VIEW, SERIES, EPISODES)

    expect(option.series).toHaveLength(1)
    expect(overlayOf(option)).toBeUndefined()
  })

  it('emits no overlay for a window the backend would refuse', () => {
    // The bar renders the 422. Dividing by a zero or negative window here would be the client
    // inventing a number the server just declined to compute.
    expect(buildOption({ ...DEFAULT_VIEW, moving_average: 0 }, SERIES, EPISODES).series).toHaveLength(1)
    expect(
      buildOption({ ...DEFAULT_VIEW, moving_average: -5 }, SERIES, EPISODES).series,
    ).toHaveLength(1)
  })

  it('draws an all-null overlay for a window longer than the series', () => {
    // `adjust.moving_average`'s stated behaviour: "a caller asking for more history than exists
    // gets the warm-up, not a shorter window" — so the overlay exists and is empty, rather than
    // silently becoming a 5-point average of a 5-point series.
    const long = SERIES.dates.length + 1
    const option = buildOption({ ...DEFAULT_VIEW, moving_average: long }, SERIES, EPISODES)
    const overlay = overlayOf(option)

    expect(overlay).toBeDefined()
    expect(overlay?.data).toHaveLength(SERIES.dates.length)
    expect(overlay?.data.every((point) => point[1] === null)).toBe(true)
  })

  it('a window of 1 is the series itself, which is what min_periods=1 means here', () => {
    // The other side of the same guard: a one-observation average is defined, not refused.
    const option = buildOption({ ...DEFAULT_VIEW, moving_average: 1 }, SERIES, EPISODES)
    const overlay = overlayOf(option)

    expect(overlay?.data.every((point, index) => point[1] === SERIES.values[index])).toBe(true)
  })
})

describe('movingAverage mirrors adjust.moving_average', () => {
  it('is trailing, with the leading window - 1 rows null', () => {
    expect(movingAverage([1, 2, 3, 4], 2)).toEqual([null, 1.5, 2.5, 3.5])
    expect(movingAverage([1, 2, 3], 3)).toEqual([null, null, 2])
    expect(movingAverage([5], 1)).toEqual([5])
  })

  it('is all null for a window longer than the input, or below 1', () => {
    expect(movingAverage([1, 2, 3], 4)).toEqual([null, null, null])
    expect(movingAverage([1, 2, 3], 0)).toEqual([null, null, null])
    expect(movingAverage([1, 2, 3], -1)).toEqual([null, null, null])
    expect(movingAverage([], 2)).toEqual([])
  })

  it('refuses no window above the input length but reports no average', () => {
    // `window > values.length` is the all-null branch, and `window === values.length` is the one
    // value it can answer. Stated as a pair so the boundary is unambiguous.
    expect(movingAverage([2, 4], 2)).toEqual([null, 3])
    expect(movingAverage([2, 4], 3)).toEqual([null, null])
  })

  it('a null inside the window makes that row null, as NaN does in pandas', () => {
    // `rolling.mean()` skips a `NaN` in pandas only because it treats it as missing; the count of
    // non-missing observations still has to reach `min_periods`, which is what makes the row NaN.
    expect(movingAverage([1, null, 3, 4], 2)).toEqual([null, null, null, 3.5])
    expect(movingAverage([1, 2, 3, null, 5], 2)).toEqual([null, 1.5, 2.5, null, null])
  })

  it('does not drift over the full 24 833-point fixture', () => {
    // A naive `+=`/`-=` running sum loses precision over a series this long; the compensated sum
    // is what keeps the last value bit-identical to the server's. This asserts it directly, then
    // the overlay test above asserts it through `buildOption`.
    const averages = movingAverage(SERIES.values, 200)

    expect(averages.at(-1)).toBe(STATS.moving_average_level)
  })
})

describe('episode spans shade the underwater stretches', () => {
  it('emits one markArea range per episode, on its dates', () => {
    const option = buildOption(DEFAULT_VIEW, SERIES, EPISODES)
    const ranges = dataOf(option).markArea?.data ?? []

    expect(EPISODES).toHaveLength(12)
    expect(ranges).toHaveLength(12)
    expect(ranges[0]).toEqual([
      { xAxis: epoch('1929-09-16') },
      { xAxis: epoch('1954-09-22') },
    ])
  })

  it('gives every range the peak and recovery epochs, in order', () => {
    const ranges = dataOf(buildOption(DEFAULT_VIEW, SERIES, EPISODES)).markArea?.data ?? []

    for (const [index, episode] of EPISODES.entries()) {
      const range = ranges[index]
      expect(range?.[0].xAxis).toBe(epoch(episode.peak_date))
      expect(range?.[1].xAxis).toBe(epoch(episode.recovery_date ?? SERIES.dates.at(-1) ?? ''))
      // A span that runs backwards is not a span.
      expect((range?.[1].xAxis ?? 0) >= (range?.[0].xAxis ?? 0)).toBe(true)
    }
  })

  it('fills the shading with the crash token, silent and never a tooltip', () => {
    const markArea = dataOf(buildOption(DEFAULT_VIEW, SERIES, EPISODES)).markArea

    expect(markArea?.itemStyle.color).toBe(chart.crashFill)
    expect(markArea?.silent).toBe(true)
  })

  it('emits no markArea key at all when there are no episodes', () => {
    const markArea = dataOf(buildOption(DEFAULT_VIEW, SERIES, [])).markArea

    expect(markArea).toBeUndefined()
    expect('markArea' in dataOf(buildOption(DEFAULT_VIEW, SERIES, []))).toBe(false)
  })

  it('closes an open episode at the last plotted date', () => {
    // Neither fixture episode table contains an open episode (both have zero), so this branch is
    // only reachable from a hand-built one. `recovery_date: null` means "still underwater at the
    // end of the data", so the span must run to the last observation and not stop at the trough.
    const open: EpisodeOut = {
      peak_date: '2024-01-02',
      trough_date: '2024-03-04',
      recovery_date: null,
      depth: -0.12,
      peak_to_trough_days: 62,
      trough_to_recovery_days: null,
      underwater_days: 62,
      recovered: false,
    }

    const ranges = dataOf(buildOption(DEFAULT_VIEW, SERIES, [open])).markArea?.data ?? []
    const lastDate = SERIES.dates.at(-1) ?? ''

    expect(ranges).toHaveLength(1)
    expect(ranges[0]).toEqual([{ xAxis: epoch('2024-01-02') }, { xAxis: epoch(lastDate) }])
    expect(ranges[0]?.[1].xAxis).toBeGreaterThan(epoch(open.trough_date))
  })

  it('skips a range it cannot place rather than emitting a NaN corner', () => {
    const broken = [
      { ...(EPISODES[0] as EpisodeOut), peak_date: 'not-a-date' },
      { ...(EPISODES[1] as EpisodeOut), recovery_date: 'garbage' },
      // A range that would run backwards: the peak is after the recovery it claims.
      { ...(EPISODES[2] as EpisodeOut), peak_date: '2020-01-02', recovery_date: '2019-01-02' },
    ]

    const ranges = dataOf(buildOption(DEFAULT_VIEW, SERIES, broken)).markArea?.data ?? []

    expect(ranges).toHaveLength(0)
  })
})

describe('the dataZoom pair reads the view window', () => {
  it('emits two entries, so the component addresses an index rather than assuming one', () => {
    // §2.4: `inside` + `slider` is the probe's pair, and `getOption().dataZoom` comes back with
    // two entries — which is why the component must not assume `dataZoom[0]` is the only one.
    const zoom = buildOption(DEFAULT_VIEW, SERIES, EPISODES).dataZoom

    expect(zoom).toHaveLength(2)
    expect(zoom[0]?.type).toBe('inside')
    expect(zoom[1]?.type).toBe('slider')
    expect(zoom.every((entry) => entry.xAxisIndex === 0)).toBe(true)
  })

  it('spans the whole range as percentages for the default view', () => {
    for (const entry of buildOption(DEFAULT_VIEW, SERIES, EPISODES).dataZoom) {
      expect(entry).toEqual({ type: entry.type, xAxisIndex: 0, start: 0, end: 100 })
    }
  })

  it('narrows both entries to exactly the view dates, as epoch ms', () => {
    const view: ViewState = { ...DEFAULT_VIEW, start: '1928-04-09', end: '1928-10-26' }
    const zoom = buildOption(view, SERIES, EPISODES).dataZoom

    for (const entry of zoom) {
      expect(entry.startValue).toBe(epoch('1928-04-09'))
      expect(entry.endValue).toBe(epoch('1928-10-26'))
      expect(entry.start).toBeUndefined()
      expect(entry.end).toBeUndefined()
    }
  })

  it('makes a start-only view pin the left edge and free the right', () => {
    const zoom = buildOption({ ...DEFAULT_VIEW, start: '2015-01-02' }, SERIES, EPISODES).dataZoom

    for (const entry of zoom) {
      expect(entry.startValue).toBe(epoch('2015-01-02'))
      expect(entry.endValue).toBeUndefined()
      expect(entry.end).toBe(100)
    }
  })

  it('makes an end-only view pin the right edge and free the left', () => {
    const zoom = buildOption({ ...DEFAULT_VIEW, end: '2015-01-02' }, SERIES, EPISODES).dataZoom

    for (const entry of zoom) {
      expect(entry.endValue).toBe(epoch('2015-01-02'))
      expect(entry.startValue).toBeUndefined()
      expect(entry.start).toBe(0)
    }
  })

  it('treats an unparseable bound as free rather than emitting a NaN window', () => {
    // The view model refuses a bad date, but `buildOption` is callable with any `ViewState`, so it
    // must not turn a hand-built one into a `NaN` option.
    const zoom = buildOption({ ...DEFAULT_VIEW, start: 'nope', end: '2021-13-01' }, SERIES, EPISODES)
      .dataZoom

    for (const entry of zoom) {
      expect(entry.start).toBe(0)
      expect(entry.end).toBe(100)
      expect(JSON.stringify(entry)).not.toContain('null')
    }
  })
})

describe('an empty series draws nothing and throws nothing', () => {
  it('emits no points, no shading and no overlay', () => {
    // A market whose series never landed answers some shape with no dates; the chart's job is a
    // blank plot, not an exception on render.
    const empty: SeriesResponse = { ...SERIES, dates: [], values: [] }

    const option = buildOption(OVERLAY_VIEW, empty, EPISODES)

    expect(option.series).toHaveLength(1)
    expect(dataOf(option).data).toEqual([])
    expect(dataOf(option).markArea).toBeUndefined()
    expect(() => buildOption(OVERLAY_VIEW, empty, EPISODES)).not.toThrow()
  })

  it('still emits the axes and the zoom pair, so the shell has a plot to show', () => {
    const empty: SeriesResponse = { ...SERIES, dates: [], values: [] }
    const option = buildOption(DEFAULT_VIEW, empty, [])

    expect(option.xAxis.type).toBe('time')
    expect(option.yAxis.type).toBe('value')
    expect(option.dataZoom).toHaveLength(2)
  })

  it('emits no overlay even when the view asks for one', () => {
    // A window over no observations has nothing to average, and an all-null line with no x values
    // is not a line: the guard is the empty series, stated rather than left to `movingAverage`.
    const empty: SeriesResponse = { ...SERIES, dates: [], values: [] }

    expect(buildOption(OVERLAY_VIEW, empty, EPISODES).series).toHaveLength(1)
  })
})

describe('the view reaches the option only where it should', () => {
  it('does not re-apply a server-side adjustment: rebase_at only labels the series', () => {
    // `rebase_at`, `deflation`, `basis`, `currency` and `smooth` are applied by the API, and
    // `/series` returns the adjusted values. Re-rebasing here would apply the change twice, so the
    // points must be identical and only the label may differ.
    const rebased = buildOption({ ...DEFAULT_VIEW, rebase_at: '2020-01-02' }, SERIES, EPISODES)
    const plain = buildOption(DEFAULT_VIEW, SERIES, EPISODES)

    expect(dataOf(rebased).data).toEqual(dataOf(plain).data)
    expect(dataOf(rebased).name).toBe(`${SERIES.meta.name} (rebased to 2020-01-02)`)
    expect(dataOf(plain).name).toBe(SERIES.meta.name)
  })

  it('changes nothing for the four fields that never reach the builder', () => {
    // `deflation`, `basis`, `currency` and `smooth`: drawn as given, because the server drew them.
    const adjusted: ViewState = {
      ...DEFAULT_VIEW,
      deflation: 'real',
      basis: 'total_return',
      currency: 'usd',
      smooth: 21,
    }

    expect(buildOption(adjusted, SERIES, EPISODES)).toEqual(
      buildOption(DEFAULT_VIEW, SERIES, EPISODES),
    )
  })

  it('changes no number for the axis, because a log axis is display-only', () => {
    // §4.2's one control that changes the drawing and not the statistics: `cli.py` says a log axis
    // "changes how a level is drawn, not what it is", and this is that sentence as an assertion.
    const log = buildOption({ ...DEFAULT_VIEW, axis: 'log' }, SERIES, EPISODES)
    const linear = buildOption(DEFAULT_VIEW, SERIES, EPISODES)

    expect(log.yAxis.type).not.toBe(linear.yAxis.type)
    expect(dataOf(log).data).toEqual(dataOf(linear).data)
  })

  it('carries the crash definition only through the episode list it is handed', () => {
    // `crash` and `crash_threshold` reach the option as shading, not as a number it recomputes.
    const volatility = buildOption({ ...DEFAULT_VIEW, crash: 'volatility' }, SERIES, EPISODES)

    expect(volatility).toEqual(buildOption(DEFAULT_VIEW, SERIES, EPISODES))
  })
})

describe('the option is one ECharts will accept, not just one this module likes', () => {
  it('assigns to EChartsCoreOption structurally, with no cast', () => {
    // The trade-off of a narrow `MarketChartOption` is that it could drift from what `setOption`
    // takes. This assignment is the compile-time half of closing that; milestone 8's mount test is
    // the runtime half.
    const option: EChartsCoreOption = buildOption(OVERLAY_VIEW, SERIES, EPISODES)

    expect(option).toBeDefined()
  })

  it('uses only real token values, never a CSS var()', () => {
    // An SVG chart has no stylesheet to inherit from, so `var(--color-chart-grid)` would be drawn
    // as an unknown fill. Every colour here is a literal from `styles/tokens.ts`.
    const option = buildOption(OVERLAY_VIEW, SERIES, EPISODES)
    const text = JSON.stringify(option)

    expect(text).not.toContain('var(--')
    expect(option.color).toEqual([...seriesColors])
    expect(dataOf(option).lineStyle.color).toBe(chart.series.blue)
  })

  it('emits a plain JSON-serialisable object, so the component can diff it', () => {
    const option = buildOption(OVERLAY_VIEW, SERIES, EPISODES)

    expect(JSON.parse(JSON.stringify(option))).toEqual(option)
  })
})
