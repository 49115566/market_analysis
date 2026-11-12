// The chart mount: an ECharts instance that lives in one `<div>` and nothing else.
//
// Every semantic decision about what is drawn already happened in `charts/option.ts` (milestone 7),
// which is pure and carries the axis kind, the zoom window, the episode shading and the overlay.
// This file's whole job is the four things a live chart needs and a pure function cannot do:
//
//   1. **init** — once, on mount, with `SVGRenderer` named explicitly (plan D1/§2.2). The canvas
//      renderer throws inside `setOption` under jsdom, so a renderer chosen by default would make
//      the component under test a different component from the one that ships.
//   2. **`setOption` on every option change**, with `notMerge: true`. This is load-bearing rather
//      than stylistic: a merge keeps series an earlier option had, so turning the moving-average
//      overlay *off* would leave the old overlay drawn. `notMerge` makes "the option is the chart"
//      true, which is what the re-render test asserts by checking the overlay's absence.
//   3. **resize** — a `ResizeObserver` on the container calling `chart.resize()`, disconnected on
//      unmount. Width and height are passed to `init` as explicit pixels as well, because jsdom
//      measures 0×0 and an auto-sized chart would then have nothing to lay out.
//   4. **dispose** — on unmount, so a tab switch cannot leak an instance holding 24 833 points.
//
// The fifth thing, the one that makes drag-to-zoom real: a `datazoom` listener that turns ECharts'
// zoom event into two `YYYY-MM-DD` dates and hands them to `onWindowChange` (plan D3/§2.4). The
// derivation is the pure `datesFromZoom` below, tested without a chart; the listener is the thin
// part. A window equal to the one the current option already draws is ignored, so the write-back
// cannot echo itself into a loop.
//
// Imports are the per-submodule ones §2.1 measured: `echarts/core` plus exactly the chart, the four
// components and the renderer this option uses. `import * as echarts from 'echarts'` would pull the
// whole library (~3× the bundle) for a screen that draws one line chart.

import { useEffect, useRef, type CSSProperties } from 'react'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import {
  DataZoomComponent,
  GridComponent,
  MarkAreaComponent,
  TooltipComponent,
} from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'

import type { IsoDate } from '../api/types'
import type { MarketChartOption, TimePoint } from './option'

// Registered once, at module scope: `use` is idempotent, and doing it per mount would be work
// repeated on every tab switch.
echarts.use([
  LineChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkAreaComponent,
  SVGRenderer,
])

/** The default surface, in CSS pixels. Explicit because jsdom measures an unmounted box as 0×0. */
export const DEFAULT_CHART_WIDTH = 960
export const DEFAULT_CHART_HEIGHT = 420

/**
 * The part of an ECharts `datazoom` event this component reads.
 *
 * Both spellings are present in the event: `startValue`/`endValue` are data coordinates (epoch
 * milliseconds on a time axis) and `start`/`end` are percentages of the series. The probe confirmed
 * the value form arrives as a number for a `[epochMs, value]` series; the percentage form is kept
 * as the fallback because a zoom event raised before the axis has data carries only that.
 */
export interface ZoomEvent {
  readonly startValue?: unknown
  readonly endValue?: unknown
  readonly start?: unknown
  readonly end?: unknown
}

/** One derived window, in the wire's own date spelling. */
export interface DerivedWindow {
  readonly start: IsoDate
  readonly end: IsoDate
}

/** An ECharts bound as an epoch, accepting a number or a `Date` and nothing else. */
function epochOf(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (value instanceof Date) {
    const epoch = value.getTime()
    return Number.isNaN(epoch) ? null : epoch
  }
  return null
}

/** A percentage of the series, mapped onto the data's own first and last epochs. */
function epochAtPercent(percent: unknown, firstEpoch: number, lastEpoch: number): number | null {
  if (typeof percent !== 'number' || !Number.isFinite(percent)) return null
  const clamped = Math.min(100, Math.max(0, percent))
  return firstEpoch + ((lastEpoch - firstEpoch) * clamped) / 100
}

/** An epoch as the wire's `YYYY-MM-DD`, always UTC so the calendar day cannot shift. */
function isoOf(epoch: number): IsoDate {
  return new Date(epoch).toISOString().slice(0, 10)
}

/**
 * Turn a zoom event into the two dates it means, or `null` when it means nothing usable.
 *
 * Rules, each a test in `MarketChart.test.tsx`:
 *
 * - a `startValue`/`endValue` epoch wins; a percentage (`start`/`end`) is the fallback, mapped onto
 *   the data's first and last epochs;
 * - a bound that is absent at both spellings is the data's own edge, which is what ECharts sends
 *   for a one-sided zoom;
 * - an inverted window (`start > end`) is refused rather than normalised: the server answers a
 *   reversed range with a 409, and inventing a direction here would hide the user's own gesture;
 * - epochs before the first observation or after the last are clamped to the data, because the
 *   window the curve can show cannot exceed what is stored.
 *
 * Dates, not epochs, because the URL and `<input type="date">` both spell days: the component never
 * hands a caller a number it would have to convert again.
 */
export function datesFromZoom(
  event: ZoomEvent | null | undefined,
  firstEpoch: number,
  lastEpoch: number,
): DerivedWindow | null {
  if (!Number.isFinite(firstEpoch) || !Number.isFinite(lastEpoch)) return null
  if (lastEpoch < firstEpoch) return null

  const start =
    epochOf(event?.startValue) ??
    epochAtPercent(event?.start, firstEpoch, lastEpoch) ??
    firstEpoch
  const end =
    epochOf(event?.endValue) ?? epochAtPercent(event?.end, firstEpoch, lastEpoch) ?? lastEpoch

  if (start > end) return null

  const clampedStart = Math.max(firstEpoch, start)
  const clampedEnd = Math.min(lastEpoch, end)
  if (clampedStart > clampedEnd) return null

  return { start: isoOf(clampedStart), end: isoOf(clampedEnd) }
}

/** The data's first and last plottable epochs, from the option's first series. */
function boundsOf(option: MarketChartOption): readonly [number, number] | null {
  const points: readonly TimePoint[] = option.series[0]?.data ?? []
  const first = points.at(0)?.[0]
  const last = points.at(-1)?.[0]
  if (first === undefined || last === undefined) return null
  return [first, last]
}

/**
 * The window the option itself already draws, in dates.
 *
 * Read out of the emitted `dataZoom` pair rather than from any React state, so it is a fact about
 * what is on screen: the loop guard compares a dragged window against this and does nothing when
 * they agree.
 */
function windowOf(option: MarketChartOption): DerivedWindow | null {
  const bounds = boundsOf(option)
  const zoom = option.dataZoom[0]
  if (bounds === null || zoom === undefined) return null
  return datesFromZoom(zoom, bounds[0], bounds[1])
}

export interface MarketChartProps {
  /** The complete option. A new object re-renders the chart; the same object does not. */
  readonly option: MarketChartOption
  /** The chart's accessible name, worn by the container's `role="img"`. */
  readonly label: string
  /** A dragged window, as the two dates the pickers and the URL hold. */
  readonly onWindowChange: (start: IsoDate, end: IsoDate) => void
  /** Initial and minimum surface size in CSS pixels. */
  readonly width?: number
  readonly height?: number
}

/**
 * The chart, mounted.
 *
 * Three effects, split by what they depend on: the instance lives for the component's lifetime, the
 * option is re-applied whenever it is a new object, and the zoom listener is bound once and reads
 * the latest option and callback through refs. Splitting the option away from the mount is what
 * makes a re-render a `setOption` and not a re-`init` — which the re-render test pins by comparing
 * the `<svg>` node's identity before and after.
 */
export function MarketChart({
  option,
  label,
  onWindowChange,
  width = DEFAULT_CHART_WIDTH,
  height = DEFAULT_CHART_HEIGHT,
}: MarketChartProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<echarts.EChartsType | null>(null)

  // The latest option and callback, so the listener bound once at mount reads current values
  // without the mount effect depending on them (which would dispose and rebuild the instance on
  // every control change).
  const optionRef = useRef(option)
  const onWindowChangeRef = useRef(onWindowChange)
  /** The last window this component emitted, so a burst of one drag's events emits once. */
  const lastEmittedRef = useRef<DerivedWindow | null>(null)

  useEffect(() => {
    optionRef.current = option
    // A new option is the parent's answer to an earlier drag: forget the last emitted window, so a
    // later drag back to it is not mistaken for a repeat.
    lastEmittedRef.current = null
    chartRef.current?.setOption(option, { notMerge: true })
  }, [option])

  useEffect(() => {
    onWindowChangeRef.current = onWindowChange
  }, [onWindowChange])

  useEffect(() => {
    const container = containerRef.current
    if (container === null) return

    const chart = echarts.init(container, undefined, {
      renderer: 'svg',
      width,
      height,
    })
    chartRef.current = chart
    chart.setOption(optionRef.current, { notMerge: true })

    function onDataZoom(event: unknown): void {
      const bounds = boundsOf(optionRef.current)
      if (bounds === null) return
      const derived = datesFromZoom(event as ZoomEvent, bounds[0], bounds[1])
      if (derived === null) return

      const shown = windowOf(optionRef.current)
      const alreadyDrawn =
        shown !== null && shown.start === derived.start && shown.end === derived.end
      const lastEmitted = lastEmittedRef.current
      const repeated =
        lastEmitted !== null &&
        lastEmitted.start === derived.start &&
        lastEmitted.end === derived.end
      if (alreadyDrawn || repeated) return

      lastEmittedRef.current = derived
      onWindowChangeRef.current(derived.start, derived.end)
    }

    chart.on('datazoom', onDataZoom)

    const observer = new ResizeObserver(() => {
      // jsdom reports 0×0, so `resize()` with no arguments would ask for nothing; passing the
      // container's measured size back is what a real browser does too. The guard keeps a
      // zero-sized measurement from collapsing the surface.
      const rect = container.getBoundingClientRect()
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
