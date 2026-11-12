// The rail's sparkline: a shape, not a chart.
//
// A row's sparkline answers "which way has this gone, roughly" in ~64×18 pixels. That is a
// different job from the main chart, and it is deliberately done with a hand-built `<polyline>`
// rather than ECharts (plan §2.8/§9 Q2): twenty-one ECharts instances in a sidebar would each pay
// an init, a capability probe and an SVG render, and §2.2 records that jsdom makes the library
// hostile to test. A sparkline has no axis, no tooltip, no interaction and no labels, so the whole
// of it is the geometry below, which is a pure function and therefore testable without a DOM.
//
// Two rules carried over from the chart's code:
//   * **`null` is a hole, not a zero.** `charts/option.ts` (milestone 7) draws a gap for a point the
//     backend could not measure; coercing it to 0 here would invent a plunge to the floor.
//   * **A flat series is a flat line.** `max === min` divides by zero, so a series with one value
//     repeated maps to the vertical centre — a real answer, and never `NaN` in a coordinate.
//
// Accessibility: the sparkline is `aria-hidden`. It restates the row's own name and health dot in a
// form only a sighted reader can use, and an accessible name for it would be a second, poorer
// description of the same market in a screen reader's list.

/**
 * One continuous run of points, in SVG user units: `[[x, y], [x, y], …]`.
 *
 * A polyline per segment rather than one path with subpaths, because a segment is the unit a test
 * can count: `null` in the middle of a series must produce two segments, and that is the assertion
 * that proves the hole was not filled.
 */
export type SparklineSegment = readonly (readonly [number, number])[]

export interface SparklineGeometry {
  readonly segments: readonly SparklineSegment[]
  /** The number of finite values the geometry was built from — 0 or 1 means "nothing to draw". */
  readonly count: number
}

/**
 * Turn values into segments, in a `width` × `height` box with `padding` user units of margin.
 *
 * Pure, so the tests assert the geometry directly. `>= 2` finite values are required for anything
 * to be drawn: one point is not a line, and drawing a dot would claim more than the data says.
 */
export function sparklinePoints(
  values: readonly (number | null)[],
  width: number,
  height: number,
  padding = 1,
): SparklineGeometry {
  const finite = values.filter((value): value is number => value !== null && Number.isFinite(value))
  if (finite.length < 2) return { segments: [], count: finite.length }

  const min = Math.min(...finite)
  const max = Math.max(...finite)
  const innerWidth = Math.max(width - 2 * padding, 0)
  const innerHeight = Math.max(height - 2 * padding, 0)
  const centreY = padding + innerHeight / 2

  const segments: (readonly [number, number][])[] = []
  let current: [number, number][] = []
  // The x coordinate is the *index* in the full series, so a hole makes the two sides of the gap
  // sit where they belong horizontally rather than closing up.
  for (const [index, value] of values.entries()) {
    if (value === null || !Number.isFinite(value)) {
      if (current.length > 0) segments.push(current)
      current = []
      continue
    }
    const x = values.length === 1 ? padding : padding + (index / (values.length - 1)) * innerWidth
    const y = max === min ? centreY : padding + ((max - value) / (max - min)) * innerHeight
    current.push([x, y])
  }
  if (current.length > 0) segments.push(current)

  // A single finite value in a series of holes yields one-point segments, which draw nothing.
  const drawable = segments.filter((segment) => segment.length >= 2)
  return { segments: drawable, count: finite.length }
}

export interface SparklineProps {
  readonly values: readonly (number | null)[]
  readonly width?: number
  readonly height?: number
  /** The line colour; defaults to the current text colour so a row can dim it. */
  readonly color?: string
}

/**
 * The rail's miniature curve: one `<polyline>` per gap-free run.
 *
 * The viewBox is the pixel box, so the SVG scales with the row without a measure pass
 * (`ResizeObserver` is absent from jsdom and would buy nothing here).
 */
export function Sparkline({ values, width = 64, height = 18, color }: SparklineProps) {
  const geometry = sparklinePoints(values, width, height)
  if (geometry.segments.length === 0) return null

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="presentation"
      aria-hidden="true"
      focusable="false"
      style={{ display: 'block', overflow: 'visible' }}
    >
      {geometry.segments.map((segment, index) => (
        <polyline
          key={index}
          points={segment.map(([x, y]) => `${x},${y}`).join(' ')}
          fill="none"
          stroke={color ?? 'var(--chart-series-blue)'}
          strokeWidth={1}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      ))}
    </svg>
  )
}
