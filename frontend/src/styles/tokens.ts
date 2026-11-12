// The design system's single source of truth (plan §2.7).
//
// Two consumers read these values and they cannot read each other's copy: `index.css` exposes them
// as custom properties, and ECharts `buildOption` (milestone 7) reads them as real JS values, because
// a chart drawn into SVG has no stylesheet to inherit from. So the values live here, in TypeScript,
// and the CSS mirror is derived from `cssVariables()` below.
//
// Rules this module keeps, so that it stays the source rather than a copy:
//   * no imports — this module must not depend on any other milestone's work;
//   * colour tokens are lowercase `#rrggbb` hex with no alpha, so `tokens.test.ts` can compute their
//     WCAG contrast with a fifteen-line parser. Translucent values (`chart.crashFill`, `shadow.*`) are
//     separate tokens that are never used for text.
//   * every value is either a CSS string with its unit or a bare number whose unit the walker adds.

/**
 * Surfaces, darkest to lightest, with the chart plot area below the canvas.
 *
 * The ladder is deliberately shallow (1.04–1.18 between the canvas and the top): the brief asks for
 * a restrained look, so a layer edge should be visible as an edge and never as a stripe.
 * `sunken` is the one inversion — it is the chart's plot well,
 * recessed *below* the canvas on purpose.
 */
export const color = {
  surface: {
    canvas: '#0d1117',
    raised: '#11161d',
    panel: '#161c24',
    overlay: '#1b222c',
    sunken: '#0a0e13',
  },
  /**
   * Text roles, lightest to dimmest. Every one clears 4.5:1 against every surface above, asserted
   * structurally in `tokens.test.ts` — including `muted`, which is for captions and never for a
   * number a reader has to act on.
   */
  text: {
    primary: '#e6edf3',
    secondary: '#a8b3bf',
    muted: '#8b949e',
  },
  /**
   * Four tiers, distinguished by job rather than by shade. `hairline` is decorative (gridlines,
   * table rules, dividers) and is exempt from the 3:1 UI-component boundary rule; `control` is not,
   * because a form control's outline is what tells a low-vision user the control is there.
   * `#3d444d` would be 1.74:1 on the panel surface — invisible — which is why controls get their own
   * token at 3.5:1 or better.
   */
  border: {
    hairline: '#30363d',
    default: '#3d444d',
    strong: '#4b535e',
    control: '#6e7781',
  },
  /**
   * State colours are *text* colours: signed deltas and pace bands print in them, so they carry the
   * same 4.5:1 floor as `text.*`. The red and the amber are both lifted from the values a GitHub-dark
   * borrow would suggest (`#f85149`, `#db6d28`) because those two fail that floor on the lightest
   * surface. Restoring them fails the suite on purpose.
   *
   * `info` is the same blue as `series.blue`: one blue reads as "the primary datum" in both roles.
   */
  state: {
    positive: '#3fb950',
    negative: '#ff7b72',
    warning: '#d29922',
    info: '#58a6ff',
  },
} as const

/**
 * The categorical series palette ECharts will read.
 *
 * Named rather than numbered so a call site can say which colour it means, and declared in the order
 * they are to be used: neighbours in this object are neighbours in a legend and on a plot, so the
 * order is chosen to keep consecutive entries in different lightness bands. Insertion order is what
 * `seriesColors` preserves.
 *
 * All eight clear 3:1 (the graphical-object floor, WCAG 1.4.11) against all five surfaces, and none
 * two are equal — both restored in `tokens.test.ts`.
 */
const series = {
  blue: '#58a6ff',
  amber: '#d29922',
  violet: '#bc8cff',
  cyan: '#39c5cf',
  orange: '#f0883e',
  green: '#3fb950',
  pink: '#e377c2',
  grey: '#8b949e',
} as const

/**
 * The ordered categorical list, for `series.color` in `buildOption` (milestone 7).
 * `readonly` on purpose: ECharts wants a mutable `string[]`, so the consumer spreads it and the
 * milestone boundary stays explicit.
 */
export const seriesColors: readonly string[] = Object.values(series)

/**
 * Chart chrome: the values ECharts cannot take from a stylesheet.
 *
 * These sit here rather than in milestone 7 because a fill alpha and a gridline shade are visual
 * identity, not chart semantics. Milestone 7 still owns building the option.
 */
export const chart = {
  series,
  /** Plot gridlines: decorative, quieter than `border.hairline`. */
  grid: '#21262d',
  axisLine: color.border.hairline,
  axisLabel: color.text.muted,
  /** Main line, in CSS pixels. ECharts wants a number here, not `'1.5px'`. */
  lineWidth: 1.5,
  /** The moving-average overlay: thinner than the data line so it reads as an annotation. */
  overlayLineWidth: 1,
  overlayLine: series.amber,
  /** `color.state.negative` at 12% — crash episodes as a `markArea` wash, never as text. */
  crashFill: 'rgba(255, 123, 114, 0.12)',
  /** Numeric px, not rem: ECharts' `textStyle.fontSize` takes a number. */
  font: {
    axis: 11,
    label: 12,
  },
} as const

/**
 * Type. UI sizes are `rem` strings so browser zoom still works — `html { font-size }` is deliberately
 * never set in `index.css`, because pinning it overrides the reader's own preference.
 *
 * No webfont: the app is local and offline, so a font file would be a bundle cost for a look the
 * system stack already gives.
 */
export const font = {
  family: {
    sans: "system-ui, -apple-system, 'Segoe UI', sans-serif",
    mono: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
  },
  size: {
    xs: '0.75rem',
    sm: '0.8125rem',
    base: '0.875rem',
    md: '1rem',
    lg: '1.25rem',
    xl: '1.5rem',
    '2xl': '2rem',
  },
  lineHeight: {
    tight: 1.2,
    snug: 1.35,
    normal: 1.5,
    data: 1.25,
  },
  /** No 700: a dashboard with three weights is already loud enough. */
  weight: {
    regular: 400,
    medium: 500,
    semibold: 600,
  },
  tracking: {
    tight: '-0.01em',
    normal: '0',
    wide: '0.02em',
  },
  /**
   * Applied to anything that changes: a price in a column must not jitter as its digits change.
   * `tabular-nums` gives every digit the same advance; the mono family is the fallback for the
   * tabular figures a proportional sans may not have.
   */
  numeric: {
    variant: 'tabular-nums',
  },
} as const

/**
 * A 4px scale in `rem`. Ten steps: a scale you cannot recite is not a scale.
 * Keys are the step count, so `space[4]` is 1rem and `--space-4` is the custom property.
 */
export const space = {
  1: '0.25rem',
  2: '0.5rem',
  3: '0.75rem',
  4: '1rem',
  5: '1.25rem',
  6: '1.5rem',
  8: '2rem',
  10: '2.5rem',
  12: '3rem',
  16: '4rem',
} as const

/** Restrained and sharp-ish: nothing here is a pill except the one thing that should be. */
export const radius = {
  sm: '3px',
  md: '5px',
  lg: '8px',
  pill: '999px',
} as const

export const borderWidth = {
  hairline: '1px',
  thick: '2px',
} as const

/**
 * Two shadows, both near-black. On a dark theme a diffuse shadow reads as haze rather than
 * elevation, so these are tight and dark.
 */
export const shadow = {
  raised: '0 1px 2px rgba(1, 4, 9, 0.6)',
  overlay: '0 8px 24px rgba(1, 4, 9, 0.7)',
} as const

/**
 * The focus ring. The colour is `color.state.info` and is deliberately *not* duplicated here: one
 * value, one name. `index.css` writes `var(--color-state-info)` and there is nothing to keep in sync.
 *
 * The offset matters: the ring sits outside the control so it cannot merge with the control's own
 * border into one 4px smear.
 */
export const focus = {
  width: '2px',
  offset: '2px',
  style: 'solid',
} as const

/**
 * Timing values, so the reduced-motion rule in `index.css` has something to neutralise instead of a
 * hard-coded duration scattered through later milestones.
 */
export const motion = {
  fast: '120ms',
  base: '160ms',
  easing: 'cubic-bezier(0.2, 0, 0, 1)',
} as const

/**
 * Every group above, in one tree, for `cssVariables()` and for consumers that want to walk the whole
 * thing (a settings screen listing the palette, say).
 */
export const tokens = {
  color,
  chart,
  font,
  space,
  radius,
  borderWidth,
  shadow,
  focus,
  motion,
} as const

export type Tokens = typeof tokens

/** Paths whose numeric leaves are unitless: a line height and a font weight have no unit. */
const unitlessRoots = new Set(['font.lineHeight', 'font.weight'])

function kebab(path: string): string {
  return path
    .replace(/([a-z0-9])([A-Z])/g, '$1-$2')
    .replaceAll('.', '-')
    .toLowerCase()
}

function cssValue(path: string, value: string | number): string {
  if (typeof value === 'string') return value
  const root = path.split('.').slice(0, 2).join('.')
  return unitlessRoots.has(root) ? String(value) : `${value}px`
}

function walk(
  node: unknown,
  path: string,
  visit: (path: string, value: string | number) => void,
): void {
  if (typeof node === 'string' || typeof node === 'number') {
    visit(path, node)
    return
  }
  if (typeof node !== 'object' || node === null) return
  const entries: [string, unknown][] = Array.isArray(node)
    ? node.map((value, index) => [String(index), value])
    : Object.entries(node)
  for (const [key, value] of entries) {
    walk(value, path === '' ? key : `${path}.${key}`, visit)
  }
}

/**
 * The whole token tree as CSS custom properties: `color.surface.canvas` becomes
 * `--color-surface-canvas`, `space[4]` becomes `--space-4`, `font.lineHeight.normal` becomes
 * `--font-line-height-normal` with the unitless `1.5`.
 *
 * This is what makes `index.css` a mechanical mirror of this module rather than a second hand-written
 * copy, and it is the only way a later milestone can read a token at runtime without re-declaring it.
 * The test asserts the walk covers every leaf, so a token added here cannot silently miss the CSS.
 */
export function cssVariables(): Record<string, string> {
  const variables: Record<string, string> = {}
  walk(tokens, '', (path, value) => {
    variables[`--${kebab(path)}`] = cssValue(path, value)
  })
  return variables
}
