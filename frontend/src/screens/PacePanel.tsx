// The pace read with its "why": two bands, and every rule input as a row you can disagree with.
//
// Definition-of-done item 6 asks for "a complete 'why' breakdown", and `PaceResponse` is already
// documented as carrying exactly the fields that makes possible: `RuleInputOut` has name, value,
// threshold, comparison, fired, weight and `known` — no re-deriving, no second fit. So this file is
// presentation only: it fetches nothing, holds no state, and is driven entirely by props. That is
// also why its test renders it directly, with a fixture, like `ControlBar.test.tsx`.
//
// Five decisions shape it, and each one is a way this could have been built wrong:
//
// 1. **One formatter per input, applied to the value and to the threshold alike.** `drawdown` is
//    `0.0381…` judged against a `0.1` threshold; printing `3.81%` beside `0.1` would be wrong in a
//    way that looks fine. `INPUTS` is a total `Record<RuleInputName, InputSpec>` — the same pattern
//    `format/statistics.ts` established — so a row cannot pick its own unit, and a seventh input
//    added in `pace.py` is a compile error here rather than an unexplained row.
//
// 2. **`slope` is a signed rate, not a percentage.** `pace.py` reports
//    `metrics.linear_trend(...).annualised_slope` of the logarithm of price, a bare number, and the
//    backend CLI prints it `+.4f` with no unit. Calling it a percent would be a fabrication, so it
//    gets the `signed` unit — two decimals, sign kept, zero unsigned — and the label the glossary
//    entry already uses ("recent slope", "reported as a yearly rate"). The threshold is formatted the
//    same way, so `0` reads `0.00` and not `0%`.
//
// 3. **The twin model is narrowed by a total record, not by a cast.** `RuleReadOut.band` is
//    `PaceBand | UrgencyBand | null`, and `api/types.ts` says consumers narrow. `BAND_IDS` is total
//    over the nine literals and keys the `ExplanationId` directly, so a tenth band is a compile
//    error and no call site says "this is really a pace band".
//
// 4. **An unmeasurable read is not a low band, and an unknown input is not `fired: false`.** A
//    `band` of `null` renders a sentence naming the read and its date — never `very_slow`, never
//    `hold` — and an input with `known: false` renders the em-dash with "not measurable" beside it,
//    which is textually distinct from the "no" of a row that was measured and did not fire. Both are
//    `pace.py` clauses 6 and 12 rendered rather than restated.
//
// 5. **The framing sentences are ordinary paragraphs.** `FRAMING.NOT_ADVICE` and `FRAMING.IN_SAMPLE`
//    are printed once each at the foot of the panel, in prose rather than `role="note"`: the page
//    already has a single-note invariant (`Shell.test.tsx` counts it for `tnx`), and a note role here
//    would make that count meaningless. They are not paraphrased — the whole reason `FRAMING` exists
//    is that the same claim retyped per entry drifts.
//
// What it deliberately does not do: no per-row threshold provenance (Q3 of the plan keeps the panel
// read-only; one "N of 21 are edited" caption from the envelope is the honest summary), and no
// glossary *page* — `onGlossary` is passed straight through to `Explain`, so the phase-8 seam stays
// the single no-op `OverviewTab` owns.

import type { CSSProperties } from 'react'

import type {
  Comparison,
  PaceBand,
  PaceResponse,
  RuleInputName,
  RuleReadOut,
  ThresholdsOut,
  UrgencyBand,
} from '../api/types'
import { RULE_THRESHOLD_NAMES } from '../api/types'
import { Explain } from '../components/Explain'
import { EM_DASH, delta, humanDate, percent, ratio } from '../format/numbers'
import { FRAMING, type ExplanationId } from '../glossary/model'
import { PACE_BAND_LABELS } from '../shell/LeftRail'

/**
 * A band's short label, over both vocabularies at once.
 *
 * The five buy-pace labels are the rail's own (`PACE_BAND_LABELS`), spread rather than re-typed so
 * the badge in the rail and the band in the panel cannot disagree. The four urgency labels have no
 * table anywhere else — the rail has no urgency badge — so this is where they are spelled.
 */
export const BAND_LABELS: Readonly<Record<PaceBand | UrgencyBand, string>> = {
  ...PACE_BAND_LABELS,
  hold: 'hold',
  trim_slowly: 'trim slowly',
  trim_faster: 'trim faster',
  sell_all: 'sell all',
}

/**
 * Which explanation belongs to each band — the narrowing decision 3 describes.
 *
 * Total over the nine literals, so `BAND_IDS[band]` is an `ExplanationId` with no cast, and a band
 * added to either vocabulary fails the build here instead of rendering an unexplained word.
 */
export const BAND_IDS: Readonly<Record<PaceBand | UrgencyBand, ExplanationId>> = {
  very_slow: 'pace:very_slow',
  slow: 'pace:slow',
  steady: 'pace:steady',
  fast: 'pace:fast',
  very_fast: 'pace:very_fast',
  hold: 'urgency:hold',
  trim_slowly: 'urgency:trim_slowly',
  trim_faster: 'urgency:trim_faster',
  sell_all: 'urgency:sell_all',
}

/**
 * How a rule input's number becomes text.
 *
 * Three units, deliberately: a fraction of one (a percent), a ratio of two volatilities (a bare
 * multiple), and a signed rate in log-price per year — the only one of the six with no natural
 * display unit, and therefore the only one whose formatter is a judgement call recorded here.
 */
export type InputUnit = 'fraction' | 'ratio' | 'signed'

/** One input's presentation: what to call it, and what unit it is in. */
export interface InputSpec {
  readonly label: string
  readonly unit: InputUnit
}

/**
 * Every `RuleInputName`, label and unit. Total by construction (decision 1).
 *
 * `crash` is a fraction like `drawdown` because `pace.py` reports the same quantity for both — the
 * depth below the running peak, positive — and the glossary entry says so out loud.
 */
export const INPUTS: Readonly<Record<RuleInputName, InputSpec>> = {
  drawdown: { label: 'drawdown', unit: 'fraction' },
  slope: { label: 'recent slope', unit: 'signed' },
  volatility_ratio: { label: 'volatility ratio', unit: 'ratio' },
  recovery: { label: 'recovery', unit: 'fraction' },
  trend_stretch: { label: 'trend stretch', unit: 'fraction' },
  crash: { label: 'crash depth', unit: 'fraction' },
}

/** The comparison's own words. Total over the two literals, so a third is a compile error. */
export const COMPARISONS: Readonly<Record<Comparison, string>> = {
  at_least: 'at least',
  at_most: 'at most',
}

/**
 * One input's number in its own unit: `formatInput('fraction', 0.0381)` → `3.81%`,
 * `formatInput('signed', -0.3799)` → `-0.38`, `formatInput('ratio', 1.5694)` → `1.57`.
 *
 * `null` is the em-dash for all three, from `numbers.ts`, so "not measurable" has one spelling.
 */
export function formatInput(unit: InputUnit, value: number | null): string {
  if (unit === 'fraction') return percent(value, 2)
  if (unit === 'ratio') return ratio(value, 2)
  return delta(value, (number) => ratio(number, 2))
}

/**
 * The caption for the envelope's resolved thresholds.
 *
 * A count, not a per-row attribution (Q3): the per-input line already carries the one threshold each
 * input was judged against, and what those numbers cannot show is whether any of them is still a
 * default. `RULE_THRESHOLD_NAMES` rather than `Object.values` so the total is the vocabulary's, not
 * whatever the payload happened to send.
 */
export function thresholdsCaption(thresholds: ThresholdsOut | null): string {
  const total = RULE_THRESHOLD_NAMES.length
  if (thresholds === null) {
    return `This payload does not report the ${total} rule thresholds it was read under.`
  }
  const edited = RULE_THRESHOLD_NAMES.filter(
    (name) => thresholds.sources[name] !== 'default',
  ).length
  return edited === 0
    ? `Every rule threshold is at its default (${total} of them).`
    : `${edited} of ${total} rule thresholds are edited.`
}

/** The cut that selected the band, or the implicit `-inf` of the bottom band (never "no band"). */
function cutText(cut: number | null): string {
  return cut === null ? 'cut \u2265 \u2212\u221e (the lowest band)' : `cut \u2265 ${ratio(cut, 2)}`
}

interface RuleReadSectionProps {
  /** The family's heading text: `Buy pace` or `Sell urgency`. */
  readonly title: string
  /** The same family in a sentence: `buy pace` or `sell urgency`. */
  readonly noun: string
  readonly read: RuleReadOut
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * One rule read: the band and its score, then every input as a row of its own six facts.
 *
 * Used twice, for the two engines, because `RuleReadOut` is one model for both. The band is narrowed
 * through `BAND_IDS` (decision 3); `null` is a distinct sentence (decision 4).
 */
function RuleReadSection({ title, noun, read, onGlossary }: RuleReadSectionProps) {
  const band = read.band
  return (
    <section aria-label={title} style={sectionStyle}>
      <h4 style={familyStyle}>{title}</h4>
      {band === null ? (
        <p style={unmeasuredStyle}>
          {`No ${noun} could be read as of ${humanDate(read.as_of)}, because none of its inputs was measurable at that date.`}
        </p>
      ) : (
        <>
          {/* A `<div>`, not a `<p>`: `Explain`'s root is a `<div>`, and a block inside a paragraph
              is markup a browser would reparent. The band is still prose, styled the same way. */}
          <div style={bandStyle}>
            <strong>{BAND_LABELS[band]}</strong> <Explain id={BAND_IDS[band]} onGlossary={onGlossary} />
          </div>
          <p style={metaStyle}>
            {`score ${ratio(read.score, 2)} · ${cutText(read.band_cut)} · read as of ${humanDate(read.as_of)}`}
          </p>
        </>
      )}

      {read.inputs.length > 0 && (
        <table style={tableStyle}>
          <caption style={captionStyle}>{`${title}: each input, its threshold and whether it fired`}</caption>
          <thead>
            <tr>
              <th scope="col" style={headerStyle}>Input</th>
              <th scope="col" style={headerStyle}>Value</th>
              <th scope="col" style={headerStyle}>Threshold</th>
              <th scope="col" style={headerStyle}>Comparison</th>
              <th scope="col" style={headerStyle}>Fired</th>
              <th scope="col" style={headerStyle}>Weight</th>
            </tr>
          </thead>
          <tbody>
            {read.inputs.map((input) => {
              const spec = INPUTS[input.name]
              return (
                <tr key={input.name} style={rowStyle}>
                  <th scope="row" style={rowHeaderStyle}>
                    {spec.label} <Explain id={`input:${input.name}`} onGlossary={onGlossary} />
                  </th>
                  <td style={cellStyle}>
                    {input.known ? (
                      formatInput(spec.unit, input.value)
                    ) : (
                      <>
                        {EM_DASH}{' '}
                        <span style={unmeasuredCellStyle}>not measurable at this date</span>
                      </>
                    )}
                  </td>
                  <td style={cellStyle}>{formatInput(spec.unit, input.threshold)}</td>
                  <td style={cellStyle}>{COMPARISONS[input.comparison]}</td>
                  <td style={cellStyle}>{input.fired ? 'yes' : 'no'}</td>
                  <td style={cellStyle}>{ratio(input.weight, 2)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}

      {read.warnings.length > 0 && (
        <ul aria-label={`${title}: what could not be measured`} style={listStyle}>
          {read.warnings.map((warning) => (
            <li key={warning} style={warningStyle}>
              {warning}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export interface PacePanelProps {
  /** The `/pace` payload: both reads, plus the envelope's thresholds and warnings. */
  readonly read: PaceResponse
  /** Where the glossary link goes. Required, as `Explain`'s own prop is — the phase-8 seam. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The pace read, beside the chart: both bands with their scores, every input's "why", and the two
 * framing sentences.
 *
 * `aria-label` rather than a heading id: the panel is one region inside Overview, which already owns
 * the page's `h2`, so a second heading id would be a second thing to keep unique.
 */
export function PacePanel({ read, onGlossary }: PacePanelProps) {
  return (
    <aside aria-label="Buy pace and sell urgency" style={panelStyle}>
      <h3 style={headingStyle}>The rule read, with its why</h3>
      <RuleReadSection title="Buy pace" noun="buy pace" read={read.pace} onGlossary={onGlossary} />
      <RuleReadSection
        title="Sell urgency"
        noun="sell urgency"
        read={read.urgency}
        onGlossary={onGlossary}
      />
      <p style={captionStyle}>{thresholdsCaption(read.thresholds)}</p>
      <p style={framingStyle}>{FRAMING.NOT_ADVICE}</p>
      <p style={framingStyle}>{FRAMING.IN_SAMPLE}</p>
    </aside>
  )
}

const panelStyle: CSSProperties = {
  minWidth: 0,
  padding: 'var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-default)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
}

const headingStyle: CSSProperties = {
  marginBlock: '0 var(--space-2)',
  fontSize: 'var(--font-size-md)',
}

const sectionStyle: CSSProperties = {
  marginBlockEnd: 'var(--space-3)',
}

const familyStyle: CSSProperties = {
  marginBlock: '0 var(--space-1)',
  fontSize: 'var(--font-size-sm)',
  color: 'var(--color-text-secondary)',
}

const bandStyle: CSSProperties = {
  margin: 0,
  fontSize: 'var(--font-size-lg)',
}

const metaStyle: CSSProperties = {
  margin: '0 0 var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
}

const unmeasuredStyle: CSSProperties = {
  margin: '0 0 var(--space-2)',
  padding: 'var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-state-warning)',
  borderRadius: 'var(--radius-sm)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const tableStyle: CSSProperties = {
  width: '100%',
  borderCollapse: 'collapse',
  fontSize: 'var(--font-size-xs)',
}

const captionStyle: CSSProperties = {
  textAlign: 'left',
  paddingBlockEnd: 'var(--space-1)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
}

const headerStyle: CSSProperties = {
  textAlign: 'left',
  padding: 'var(--space-1)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-default)',
  color: 'var(--color-text-secondary)',
  fontWeight: 600,
}

const rowStyle: CSSProperties = {
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-subtle)',
}

const rowHeaderStyle: CSSProperties = {
  textAlign: 'left',
  padding: 'var(--space-1)',
  fontWeight: 400,
  verticalAlign: 'top',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-1)',
  verticalAlign: 'top',
  fontVariantNumeric: 'tabular-nums',
}

const unmeasuredCellStyle: CSSProperties = {
  color: 'var(--color-text-muted)',
}

const listStyle: CSSProperties = {
  margin: 'var(--space-2) 0 0',
  paddingInlineStart: 'var(--space-4)',
}

const warningStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
}

const framingStyle: CSSProperties = {
  marginBlockEnd: 'var(--space-1)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
  lineHeight: 'var(--font-line-height-snug)',
}
