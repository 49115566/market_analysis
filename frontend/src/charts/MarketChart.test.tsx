// The mount's proof: a real ECharts instance, in jsdom, drawing SVG.
//
// This is the one file in the chart's tests that touches the DOM, and it does so deliberately — the
// pure option is `option.test.ts`'s, and everything semantic stays there. What only a mounted
// component can prove, and what each assertion below is for:
//
//   1. **The renderer is SVG.** Asserted as a DOM fact (`<svg>` present, `<canvas>` absent) rather
//      than as a spy on the renderer name: §2.2's canvas failure is a jsdom limitation, so a future
//      ECharts default change must fail here rather than silently reintroduce a chart the suite
//      cannot see.
//   2. **A re-render is a `setOption`, not an `init`.** The root `<svg>` node keeps its identity
//      while `getOption()` changes — the difference between updating a chart and rebuilding it, and
//      the reason the moving-average overlay can be switched off at all.
//   3. **Unmount disposes.** `getInstanceByDom` is `undefined` afterwards, and nothing throws.
//   4. **A drag becomes two dates.** `dispatchAction({type: 'dataZoom', …})` fires the real event
//      the component listens to, and `onWindowChange` receives the exact ISO dates the gesture
//      named — plan D3 made checkable.
//
// Nothing here stubs `fetch` or anything else: the component makes no requests. The jsdom holes it
// needs (a silent `getContext`, a constructible `ResizeObserver`) are filled by the shared
// `test-setup.ts`, which is where a chart under test should not have to look.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { getInstanceByDom, type EChartsType } from 'echarts/core'
import { fireResize } from '../test-setup'

import { MarketChart, datesFromZoom } from './MarketChart'
import { buildOption, type MarketChartOption } from './option'
import { DEFAULT_VIEW, type EpisodeOut, type SeriesResponse, type ViewState } from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'

afterEach(cleanup)

const SERIES = seriesFixture as unknown as SeriesResponse
const EPISODES = episodesFixture.episodes as unknown as readonly EpisodeOut[]

/** A small view over the fixture's own first year, so a mounted chart has few points to draw. */
const SMALL_VIEW: ViewState = { ...DEFAULT_VIEW, start: '1927-12-30', end: '1928-12-31' }

function optionFor(view: ViewState = SMALL_VIEW): MarketChartOption {
  return buildOption(view, SERIES, EPISODES)
}

/** The chart's container, found by the accessible name it wears. */
function containerOf(): HTMLElement {
  return screen.getByRole('img', { name: 'S&P 500 chart' })
}

/** The live instance in the rendered container. Fails loudly rather than returning `undefined`. */
function instanceOf(): EChartsType {
  const chart = getInstanceByDom(containerOf())
  if (chart === undefined) throw new Error('the chart was not initialised')
  return chart
}

/** Render the chart with the two props every test needs, plus any overrides. */
function renderChart(overrides: Partial<Parameters<typeof MarketChart>[0]> = {}) {
  const onWindowChange = vi.fn()
  const view = overrides.option === undefined ? SMALL_VIEW : null
  const utils = render(
    <MarketChart
      option={optionFor(view ?? SMALL_VIEW)}
      label="S&P 500 chart"
      onWindowChange={onWindowChange}
      {...overrides}
    />,
  )
  return { ...utils, onWindowChange }
}

describe('the chart draws with the SVG renderer', () => {
  it('mounts an <svg> and no <canvas>', () => {
    renderChart()
    const container = containerOf()

    expect(container.querySelector('svg')).not.toBeNull()
    // D1/§2.2: the canvas renderer throws under jsdom, so a canvas here would mean the component
    // under test is not the one that ships.
    expect(container.querySelector('canvas')).toBeNull()
  })

  it('wears role="img" and the label it was given', () => {
    renderChart({ label: 'Gold chart' })
    expect(screen.getByRole('img', { name: 'Gold chart' })).toBeInTheDocument()
  })

  it('hands the option to a real instance, which round-trips it', () => {
    const option = optionFor()
    renderChart({ option })

    const drawn = instanceOf().getOption() as { xAxis: { type: string }[] }
    expect(drawn.xAxis[0]?.type).toBe('time')
    expect(instanceOf().getOption()).toBeDefined()
  })
})

describe('a new option re-renders without re-initialising', () => {
  it('keeps the root <svg> node across a setOption and changes what is drawn', () => {
    const { rerender } = renderChart()
    const container = containerOf()
    const before = container.querySelector('svg')
    expect(instanceOf().getOption()).toBeDefined()

    const overlay = optionFor({ ...SMALL_VIEW, moving_average: 20 })
    rerender(
      <MarketChart option={overlay} label="S&P 500 chart" onWindowChange={vi.fn()} />,
    )

    expect(container.querySelector('svg')).toBe(before)
    const drawn = instanceOf().getOption() as { series: { name: string }[] }
    expect(drawn.series.map((line) => line.name)).toContain('Moving average (20)')
  })

  it('removes the overlay when the new option has none, because setOption does not merge', () => {
    // The load-bearing half of `notMerge: true`: a merge would leave the overlay drawn for ever.
    const { rerender } = renderChart({ option: optionFor({ ...SMALL_VIEW, moving_average: 20 }) })
    const overlayDrawn = instanceOf().getOption() as { series: { name: string }[] }
    expect(overlayDrawn.series.map((line) => line.name)).toContain('Moving average (20)')

    rerender(
      <MarketChart
        option={optionFor()}
        label="S&P 500 chart"
        onWindowChange={vi.fn()}
      />,
    )

    const redrawn = instanceOf().getOption() as { series: { name: string }[] }
    expect(redrawn.series.map((line) => line.name)).not.toContain('Moving average (20)')
    expect(redrawn.series).toHaveLength(1)
  })
})

describe('unmount disposes', () => {
  it('leaves no instance behind and raises nothing', () => {
    const { unmount } = renderChart()
    const container = containerOf()
    expect(getInstanceByDom(container)).toBeDefined()

    expect(() => unmount()).not.toThrow()
    expect(getInstanceByDom(container)).toBeUndefined()
  })
})

describe('a resize is survivable', () => {
  it('raises nothing when the observer fires', () => {
    renderChart()
    expect(() => fireResize(containerOf())).not.toThrow()
    expect(containerOf().querySelector('svg')).not.toBeNull()
  })
})

describe('a drag becomes two dates', () => {
  it('reports the exact ISO dates the zoom named', () => {
    const { onWindowChange } = renderChart()

    instanceOf().dispatchAction({
      type: 'dataZoom',
      startValue: Date.parse('1928-03-01T00:00:00Z'),
      endValue: Date.parse('1928-09-01T00:00:00Z'),
    })

    expect(onWindowChange).toHaveBeenCalledWith('1928-03-01', '1928-09-01')
  })

  it('reports once for a burst of the same window', () => {
    // A drag raises many events; the component emits only when the window actually changes, which
    // is also what stops the write-back echoing into the parent and back into the chart.
    const { onWindowChange } = renderChart()
    const chart = instanceOf()

    for (let index = 0; index < 3; index += 1) {
      chart.dispatchAction({
        type: 'dataZoom',
        startValue: Date.parse('1928-02-01T00:00:00Z'),
        endValue: Date.parse('1928-08-01T00:00:00Z'),
      })
    }

    expect(onWindowChange).toHaveBeenCalledTimes(1)
  })
})

describe('datesFromZoom, the pure derivation', () => {
  const FIRST = Date.parse('1927-12-30T00:00:00Z')
  const LAST = Date.parse('2026-11-10T00:00:00Z')

  it('prefers epoch bounds', () => {
    expect(
      datesFromZoom(
        {
          startValue: Date.parse('1990-01-01T00:00:00Z'),
          endValue: Date.parse('2000-01-01T00:00:00Z'),
          start: 10,
          end: 20,
        },
        FIRST,
        LAST,
      ),
    ).toEqual({ start: '1990-01-01', end: '2000-01-01' })
  })

  it('falls back to percentages of the data span', () => {
    // `start: 0`/`end: 100` is the whole series, which is what a reset zoom sends.
    expect(datesFromZoom({ start: 0, end: 100 }, FIRST, LAST)).toEqual({
      start: '1927-12-30',
      end: '2026-11-10',
    })
    // 50% of the fixture's span lands on its midpoint, computed here from the same two epochs.
    const middle = new Date(FIRST + (LAST - FIRST) / 2).toISOString().slice(0, 10)
    expect(datesFromZoom({ start: 50, end: 100 }, FIRST, LAST)).toEqual({
      start: middle,
      end: '2026-11-10',
    })
  })

  it('treats a missing bound as the data edge', () => {
    expect(datesFromZoom({ startValue: FIRST }, FIRST, LAST)).toEqual({
      start: '1927-12-30',
      end: '2026-11-10',
    })
    expect(datesFromZoom({}, FIRST, LAST)).toEqual({ start: '1927-12-30', end: '2026-11-10' })
  })

  it('refuses an inverted window rather than guessing a direction', () => {
    expect(
      datesFromZoom(
        {
          startValue: Date.parse('2000-01-01T00:00:00Z'),
          endValue: Date.parse('1990-01-01T00:00:00Z'),
        },
        FIRST,
        LAST,
      ),
    ).toBeNull()
  })

  it('clamps a window that runs past the data', () => {
    expect(
      datesFromZoom(
        {
          startValue: Date.parse('1900-01-01T00:00:00Z'),
          endValue: Date.parse('2100-01-01T00:00:00Z'),
        },
        FIRST,
        LAST,
      ),
    ).toEqual({ start: '1927-12-30', end: '2026-11-10' })
  })

  it('refuses bounds that are not a span at all', () => {
    expect(datesFromZoom({}, LAST, FIRST)).toBeNull()
    expect(datesFromZoom({}, Number.NaN, LAST)).toBeNull()
    expect(datesFromZoom({ startValue: 'yesterday' }, FIRST, LAST)).toEqual({
      start: '1927-12-30',
      end: '2026-11-10',
    })
  })
})
