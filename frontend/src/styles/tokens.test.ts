// `tsconfig.app.json` narrows `types` to `vite/client`, so Node's globals are not in scope by default.
// A file-scoped reference pulls `@types/node` (already a devDependency) in for this module only,
// instead of widening the app's ambient types to fix a test.
/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

import { borderWidth, chart, color, cssVariables, font, radius, seriesColors, space, tokens } from './tokens'

// The contrast helpers live here rather than in `tokens.ts`: production never needs them, and
// shipping a WCAG calculator to satisfy a test would be dead weight in the bundle (plan §2.7 says
// the testable artefact is the TS module, so this file is where the measurements belong).
//
// Everything below is a *structural* assertion — it walks the token tree instead of naming tokens —
// so a seventh text role or a ninth series colour added in a later phase is covered automatically
// rather than by someone remembering to extend a list.

type Leaf = { path: string; value: string | number }

/** Every primitive leaf under `node`, with its dotted path. Non-object, non-primitive nodes are skipped. */
function leaves(node: unknown, path = ''): Leaf[] {
  if (typeof node === 'string' || typeof node === 'number') return [{ path, value: node }]
  if (typeof node !== 'object' || node === null) return []
  const entries: [string, unknown][] = Array.isArray(node)
    ? node.map((value, index) => [String(index), value])
    : Object.entries(node)
  return entries.flatMap(([key, value]) => leaves(value, path === '' ? key : `${path}.${key}`))
}

const HEX = /^#[0-9a-f]{6}$/
const TRANSLUCENT = /^rgba?\([\d\s.,%]+\)$/

function parseHex(value: string): [number, number, number] {
  const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/.exec(value)
  if (match === null) throw new Error(`not a #rrggbb colour: ${value}`)
  return [Number.parseInt(match[1], 16), Number.parseInt(match[2], 16), Number.parseInt(match[3], 16)]
}

/** WCAG 2.1 relative luminance. The sRGB channel transfer function is the 0.04045 piecewise form. */
function luminance(value: string): number {
  const [r, g, b] = parseHex(value).map((channel) => {
    const c = channel / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** WCAG 2.1 contrast ratio, always >= 1, order-independent. */
function contrast(a: string, b: string): number {
  const [first, second] = [luminance(a), luminance(b)]
  const hi = Math.max(first, second)
  const lo = Math.min(first, second)
  return (hi + 0.05) / (lo + 0.05)
}

const surfaces = Object.entries(color.surface)

/** `[name, value]` pairs whose value is a hex colour, for one nested group. */
function hexTokens(node: Record<string, unknown>): [string, string][] {
  return leaves(node).flatMap(({ path, value }) =>
    typeof value === 'string' && HEX.test(value) ? [[path, value]] : [],
  )
}

describe('the palette', () => {
  it('holds only valid colours', () => {
    // `shadow` is deliberately excluded: its values are box-shadow shorthand (`0 1px 2px rgba(...)`),
    // which is valid CSS but is not a colour, so demanding `#rrggbb` of it would be a bad assertion.
    const walked = leaves({ color, chart })
    expect(walked.length).toBeGreaterThan(30)

    for (const { path, value } of walked) {
      // Numbers in `chart` are line widths and font sizes, not colours.
      if (typeof value === 'number') continue
      expect(HEX.test(value) || TRANSLUCENT.test(value), `${path} is not a colour: ${value}`).toBe(true)
    }
  })

  it('offers the contrast helpers themselves a sanity check', () => {
    // Guards the maths, so a broken helper cannot make every assertion below pass vacuously.
    expect(contrast('#ffffff', '#000000')).toBeCloseTo(21, 5)
    expect(contrast('#000000', '#ffffff')).toBeCloseTo(21, 5)
    expect(contrast('#767676', '#ffffff')).toBeCloseTo(4.54, 2)
    expect(contrast('#0d1117', '#0d1117')).toBe(1)
  })

  it('distinguishes every categorical chart colour', () => {
    expect(seriesColors).toHaveLength(Object.keys(chart.series).length)
    expect(seriesColors.length).toBeGreaterThanOrEqual(8)
    expect(new Set(seriesColors).size).toBe(seriesColors.length)
    for (const colour of seriesColors) expect(colour).toMatch(HEX)
  })

  it('keeps every text token readable on every surface', () => {
    // 4.5:1 is WCAG 1.4.3 for body text. It is asserted across the *product* of text roles and
    // surfaces, so a dim caption placed on the lightest surface is caught before it ships.
    for (const [role, colour] of hexTokens(color.text)) {
      for (const [surface, background] of surfaces) {
        const ratio = contrast(colour, background)
        expect(ratio, `text.${role} on surface.${surface}`).toBeGreaterThanOrEqual(4.5)
      }
    }
  })

  it('keeps every state colour readable on every surface', () => {
    // State colour is text colour: signed deltas and pace bands print in it.
    for (const [role, colour] of hexTokens(color.state)) {
      for (const [surface, background] of surfaces) {
        const ratio = contrast(colour, background)
        expect(ratio, `state.${role} on surface.${surface}`).toBeGreaterThanOrEqual(4.5)
      }
    }
  })

  it('keeps every graphical mark visible on every surface', () => {
    // 3:1 is WCAG 1.4.11: the floor for a graphical object and for a UI component boundary.
    const marks: [string, string][] = [
      ...seriesColors.map((colour, index) => [`series ${index + 1}`, colour] as [string, string]),
      ['focus ring', color.state.info],
      ['border.control', color.border.control],
    ]
    for (const [name, colour] of marks) {
      for (const [surface, background] of surfaces) {
        const ratio = contrast(colour, background)
        expect(ratio, `${name} on surface.${surface}`).toBeGreaterThanOrEqual(3)
      }
    }
  })

  it('keeps the control border stronger than the decorative ones', () => {
    // The non-obvious call: an input outline that shares the panel border's shade is invisible on
    // the panel surface, so the two must not converge.
    expect(contrast(color.border.control, color.surface.panel)).toBeGreaterThan(
      contrast(color.border.default, color.surface.panel),
    )
  })
})

describe('cssVariables', () => {
  const variables = cssVariables()

  it('covers every leaf of the token tree exactly once', () => {
    const count = Object.keys(variables).length
    expect(count).toBe(leaves(tokens).length)
    expect(new Set(Object.keys(variables)).size).toBe(count)

    for (const [name, value] of Object.entries(variables)) {
      expect(name, 'custom property names are kebab-cased and double-dashed').toMatch(/^--[a-z0-9-]+$/)
      expect(typeof value, `${name} must be a string`).toBe('string')
      expect(value.length, `${name} must not be empty`).toBeGreaterThan(0)
    }
  })

  it('names and units the awkward values the way CSS wants them', () => {
    expect(variables['--color-surface-canvas']).toBe(color.surface.canvas)
    expect(variables['--color-text-primary']).toBe(color.text.primary)
    expect(variables['--space-4']).toBe(space[4])
    expect(variables['--radius-pill']).toBe(radius.pill)
    expect(variables['--border-width-hairline']).toBe(borderWidth.hairline)
    expect(variables['--font-size-base']).toBe(font.size.base)
    // Unitless in CSS, because a line height and a font weight are ratios and counts.
    expect(variables['--font-line-height-normal']).toBe('1.5')
    expect(variables['--font-weight-semibold']).toBe('600')
    // Unitful where the number is a length: ECharts takes the number, CSS needs the px.
    expect(variables['--chart-line-width']).toBe('1.5px')
  })
})

describe('index.css', () => {
  // `import cssText from './probe.css?raw'` does not work under this vitest config (§2.7), so a
  // node:fs read is the only avenue left for holding the mirror honest. It is a *source* assertion,
  // and it exists because the single-source claim in §2.7 is otherwise unverifiable: a token renamed
  // here and not there would surface as a silently unstyled element in a later milestone.
  const css = readFileSync(join(fileURLToPath(import.meta.url), '../../index.css'), 'utf8')

  it('mirrors every token as a custom property', () => {
    const missing = Object.entries(cssVariables())
      .filter(([name, value]) => !css.includes(`${name}: ${value};`))
      .map(([name, value]) => `${name}: ${value}`)
    expect(missing).toEqual([])
  })

  it('declares no custom property the token module does not export', () => {
    // Catches the other drift direction: a property left behind in the CSS after a rename here.
    const declared = [...css.matchAll(/^\s*(--[a-z0-9-]+):/gm)].map((match) => match[1])
    const known = new Set(Object.keys(cssVariables()))
    expect(declared.filter((name) => !known.has(name))).toEqual([])
  })

  it('keeps the base layer the milestone is about', () => {
    // Each of these is a behaviour, not a value: native dark controls, a real reset, a focus ring
    // that is never reset away, and a reduced-motion rule that neutralises the motion tokens.
    expect(css).toMatch(/color-scheme:\s*dark/)
    expect(css).toMatch(/box-sizing:\s*border-box/)
    expect(css).toMatch(/:focus-visible/)
    expect(css).toMatch(/prefers-reduced-motion:\s*reduce/)
  })

  it('never resets the focus ring away and never pins the root font size', () => {
    // The two absences that matter, asserted against *declarations* rather than the file's prose:
    // the comments above say why `outline: none` is wrong, and a raw regex over the file would match
    // that explanation and fail on a correct stylesheet.
    const declarations = css.replaceAll(/\/\*[\s\S]*?\*\//g, '')

    // `*:focus { outline: none }` is the commonest way a design system destroys keyboard access.
    expect(declarations).not.toMatch(/outline:\s*none/)
    // `html { font-size: ... }` would override the reader's zoom preference.
    expect(declarations).not.toMatch(/(^|[\s,}])html\s*\{[^}]*font-size/m)
    // The ring itself is on `:focus-visible`, which browsers withhold from a pointer click.
    expect(declarations).toMatch(/:focus-visible\s*\{[^}]*outline:/)
  })
})
