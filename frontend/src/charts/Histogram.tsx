// The distribution's mount: an ECharts bar chart in one `<div>` and nothing else.
//
// A **separate component from `MarketChart` on purpose** (plan D11). That mount registers exactly
// `LineChart, GridComponent, TooltipComponent, DataZoomComponent, MarkAreaComponent, SVGRenderer`;
// none of them is a bar. Adding `BarChart` there for one panel would pull it into every chart in the
// app, and phase 6's bundle claim — "the chart imports what it draws and nothing else" — would stop
// being true for the four screens that never draw a bar. So this file registers its own small set
// and shares nothing with the line mount but `echarts/core`, whose `use` is idempotent.
//
// Four things this does, and each one is a decision:
//
//   1. **`init` once, with `SVGRenderer` and explicit pixels.** The canvas renderer throws under
//      jsdom (`test-setup.ts` returns `null` from `getContext`), so a default renderer would make the
//      tested component a different component from the one that ships. jsdom also measures 0×0, so
//      an auto-sized chart would have nothing to lay out.
//   2. **`setOption(option, { notMerge: true })` on every new option.** `notMerge` because the option
//      is the chart: a merge would leave a previous window's bars behind when the bin count changed,
//      which is exactly the wrong claim on a screen whose captions describe the binning.
//   3. **A `ResizeObserver`, disconnected on unmount**, with the zero-size guard the line chart also
//      carries: a measured 0×0 is a hidden panel, and resizing to it would collapse the surface.
//   4. **`dispose` on unmount**, so a tab switch cannot leak an instance holding 41 bars and their
//      labels. (Cheaper than the line chart's 24 833 points, and the same rule.)
//
// What it deliberately does **not** have: `dataZoom` and `onWindowChange`. A distribution is not a
// window on the series — the view's `start`/`end` already decided which returns are counted — so
// there is no window for a drag to mean, and `histogram.ts` emits no `dataZoom` to listen to. That is
// the one sentence that distinguishes this mount from `MarketChart`'s fifth feature, and leaving it
// out is the point rather than an omission.
//
// The accessible story is the container's `role="img"` and `aria-label`: an SVG chart is a picture,
// and a reader who cannot see it gets the tab's caption and the 18 numbers beside it, not a table
// invented here.

import { useEffect, useRef, type CSSProperties } from 'react'
import * as echarts from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'

import { buildHistogramOption, type Histogram } from './histogram'

// Registered once, at module scope, exactly like `MarketChart`'s list: `use` is idempotent and doing
// it per mount would repeat the work on every tab switch. `GridComponent` is what a cartesian bar
// chart needs; `TooltipComponent` is what makes a bar's count readable; there is no `DataZoomComponent`
// and no `MarkAreaComponent` because this chart draws neither.
echarts.use([BarChart, GridComponent, TooltipComponent, SVGRenderer])

/** The default surface, in CSS pixels. Explicit because jsdom measures an unmounted box as 0×0. */
export const DEFAULT_HISTOGRAM_WIDTH = 640
export const DEFAULT_HISTOGRAM_HEIGHT = 260

export interface HistogramProps {
  /** What to draw. A new object re-renders the chart; the same object does not. */
  readonly histogram: Histogram
  /** The series' name, which is what the tooltip reads. */
  readonly label: string
  /** Initial and minimum surface size in CSS pixels. */
  readonly width?: number
  readonly height?: number
}

/**
 * The distribution, mounted.
 *
 * Two effects, split by what they depend on: the instance lives for the component's lifetime and the
 * option is re-applied whenever it is a new object. That split is what makes a control change a
 * `setOption` rather than a re-`init`, which is the same shape `MarketChart` uses and the reason a
 * window change does not throw the chart away.
 *
 * The option is rebuilt from the histogram on every change rather than being passed in, so this file
 * cannot disagree with `histogram.ts` about what the axis is: the builder is the only place that
 * decides, and the mount is handed the picture rather than the semantics.
 */
export function Histogram({
  histogram,
  label,
  width = DEFAULT_HISTOGRAM_WIDTH,
  height = DEFAULT_HISTOGRAM_HEIGHT,
}: HistogramProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<echarts.EChartsType | null>(null)

  useEffect(() => {
    const container = containerRef.current
    if (container === null) return

    const chart = echarts.init(container, undefined, { renderer: 'svg', width, height })
    chartRef.current = chart

    const observer = new ResizeObserver(() => {
      const rect = container.getBoundingClientRect()
      // A hidden panel measures 0×0; resizing to that would ask for nothing and collapse the chart.
      if (rect.width > 0 && rect.height > 0) {
        chart.resize({ width: rect.width, height: rect.height })
      }
    })
    observer.observe(container)

    return () => {
      observer.disconnect()
      chart.dispose()
      chartRef.current = null
    }
  }, [width, height])

  useEffect(() => {
    // The option depends on the histogram and the label, so this effect re-applies on every change
    // and never re-`init`s. `notMerge` makes "the option is the chart" true — a shrinking distribution
    // must not keep the taller window's bars.
    chartRef.current?.setOption(buildHistogramOption(histogram, label), { notMerge: true })
  }, [histogram, label])

  return (
    <div
      ref={containerRef}
      role="img"
      aria-label={label}
      style={{ ...frameStyle, width: `${width}px`, height: `${height}px` }}
    />
  )
}

const frameStyle: CSSProperties = {
  maxWidth: '100%',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-sunken)',
}
