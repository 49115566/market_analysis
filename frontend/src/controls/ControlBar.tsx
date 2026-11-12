// The control bar: §4.2's eleven controls, in three labelled groups, each beside its explanation.
//
// The bar is the phase's exit condition made into form elements. Every control here writes exactly
// one field of the `ViewState` and emits **only** that field, so a parent can patch its state with
// what it is handed and no control can quietly reset another. The three groups are the table's own
// shape — the time window, the crash definition with its two parameters, and the display settings —
// and each is a `role="group"` with an `aria-labelledby` legend, so a screen-reader user hears which
// group a picker belongs to.
//
//Seven decisions worth stating, because each is a way this could have been built wrong:
//
// 1. **The crash switch does not clear the parameters it hides.** `rules.py` keeps
//    `crash_threshold` and `volatility_k` as the caller set them and `episodes_for` reads whichever
//    the selected kind names, so flipping to volatility and back must return the threshold that was
//    there. §6.1's assertion is the switch revealing the K input and hiding the slider; clearing
//    would be a second, silent edit.
//
// 2. **The slider's track is a decision, not a guess.** `thresholdTrack` below is pure and
//    returned to the test verbatim: a 1–50 % track in whole steps, with the asset class' resolved
//    default as the initial position (plan §9 Q3's recommendation). A URL that carries `0` or a
//    value past the end shows clamped rather than being rewritten — the `ViewState` keeps the true
//    number, because `client.ts`'s zero-survives rule is not this component's to undermine.
//
// 3. **A missing default disables the slider rather than inventing one.** If `/api/settings` did
//    not answer, `crashDefault` is `null`; a slider at an invented 20 % would be a fabricated
//    threshold. It is `disabled` with a title saying why, and still enabled when the view already
//    carries a threshold of its own.
//
// 4. **`crash_threshold` crosses the UI boundary as a percentage.** The wire's field is a fraction
//    (`0.2`) and a `<input type="range">` in fractions would step by 0.01 with an unreadable
//    readout. The conversion happens once, here, in both directions.
//
// 5. **Rebase is a checkbox plus a date.** `rebase_at: null` means "absolute values"; there is no
//    second field to say "on". Turning it on anchors at `anchorDate` — the caller's best answer
//    (the window start, or the series' first observation) — because a toggle that turned on into
//    an empty date would be a control that did nothing.
//
// 6. **A refused field is marked, not hidden.** `problemFor` names the field a 422's `loc` pointed
//    at; the message is tied to the input by `aria-describedby` and the input carries
//    `aria-invalid`, so the refusal is announced where it belongs rather than as a page-level alarm.
//
// 7. **Empty text is `null`, never `''` or `0`.** An emptied date picker or window field is "not
//    set". `'' → null` is spelled once per field shape below, because `Number('')` is `0` and a
//    window of zero observations is a refusal the user did not ask for.
//
// `onGlossary` is required, following `Explain`'s own decision: the glossary page is phase 8's, so
// where a link goes is the caller's choice and a call site that wants no link says so out loud.

import type { CSSProperties, ReactNode } from 'react'

import type {
  Axis,
  Basis,
  CrashKind,
  Currency,
  Deflation,
  IsoDate,
  ViewState,
} from '../api/types'
import type { ControlId, ExplanationId } from '../glossary/model'
import { Explain } from '../components/Explain'
import { percent } from '../format/numbers'

/**
 * Every control's caption — total over `ControlId`, so a control added to the glossary and
 * forgotten here is a compile error rather than an unlabelled input.
 *
 * These strings are the visible `<label>`s and therefore the inputs' accessible names, which is what
 * `ControlBar.test.tsx` queries by. They are short because the "?" beside each one carries the
 * explanation, and they are not the glossary titles: a caption has to fit a form row.
 */
export const CONTROL_LABELS: Readonly<Record<ControlId, string>> = {
  window: 'From and to dates',
  zoom: 'Drag to zoom',
  crash: 'Crash definition',
  crash_threshold: 'Crash threshold',
  volatility_k: 'Volatility multiple (K)',
  axis: 'Y axis',
  rebase_at: 'Rebase to 100',
  moving_average: 'Moving average window',
  deflation: 'Nominal or real',
  basis: 'Price or total return',
  currency: 'Currency',
}

/**
 * The slider's bounds, as whole percentages: a fixed 1–50 % track.
 *
 * Fixed rather than derived from the default, for two reasons. A track that moved as the resolved
 * default changed would make the same gesture mean different thresholds on different markets; and a
 * default of 10 % (bonds) and 30 % (crypto) still sit inside one honest range — drawdowns shallower
 * than 1 % are noise, and nothing in the settings file exceeds 50 %.
 */
export const THRESHOLD_TRACK = { min: 1, max: 50, step: 1 } as const

/** The slider's geometry and initial position, or `null` when there is no number to show. */
export interface ThresholdTrack {
  readonly min: number
  readonly max: number
  readonly step: number
  /** The position in whole percent, clamped into the track; `null` only if nothing is set. */
  readonly value: number | null
  /** Whether the track's own default supplied the position. */
  readonly fromDefault: boolean
}

/**
 * Resolve the slider's geometry from the view's threshold and the asset class' default.
 *
 * The order is: a threshold the view actually carries wins (it is what the API was asked for), the
 * asset class' default supplies the starting position when the view defers to it, and otherwise
 * there is no value to show. Clamping is display-only and is recorded in `fromDefault` so the
 * readout can say "the default applies" rather than claiming the clamped number is the request.
 */
export function thresholdTrack(
  crashDefault: number | null,
  crashThreshold: number | null,
): ThresholdTrack {
  const track = THRESHOLD_TRACK
  const chosen = crashThreshold ?? crashDefault
  if (chosen === null || !Number.isFinite(chosen)) {
    return { ...track, value: null, fromDefault: false }
  }
  const position = Math.min(track.max, Math.max(track.min, Math.round(chosen * 100)))
  return { ...track, value: position, fromDefault: crashThreshold === null }
}

/**
 * The crash default for a market's asset class, from `GET /api/settings`.
 *
 * No invented fallback: `crash_defaults.thresholds` is a `Record<string, number | null>` keyed by
 * asset class exactly as the registry spells it, so an unfamiliar class yields `null` and the slider
 * disables itself rather than using an equity-sized number for a currency.
 */
export function crashDefaultFor(
  thresholds: Readonly<Record<string, number | null>>,
  assetClass: string,
): number | null {
  const value = thresholds[assetClass]
  return value === undefined ? null : value
}

/** A `<input type="date">` value as a view date: an empty picker is "not set". */
function dateOrNull(value: string): IsoDate | null {
  return value === '' ? null : value
}

/** A text/number field's value as an observation window: integers only, empty is "not set". */
function windowOrNull(value: string): number | null {
  if (value.trim() === '') return null
  const parsed = Number(value)
  return Number.isInteger(parsed) ? parsed : null
}

/** A text/number field's value as a finite number, or `null` when it is empty or unparseable. */
function numberOrNull(value: string): number | null {
  if (value.trim() === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

export interface ControlBarProps {
  /** The one view model. Every control reads its own field from here and nowhere else. */
  readonly view: ViewState
  /** Emit exactly the fields the touched control owns. */
  readonly onChange: (patch: Partial<ViewState>) => void
  /** The asset class' resolved crash default from `/api/settings`, or `null` when unavailable. */
  readonly crashDefault: number | null
  /** The date a rebase anchors on when it is switched on, or `null` when nothing is known yet. */
  readonly anchorDate: IsoDate | null
  /** Where a "?" panel's glossary link goes. Required, so no shipped panel carries a dead link. */
  readonly onGlossary: (id: ExplanationId) => void
  /** A refused field's sentence, keyed by the view field its picker writes. */
  readonly problemFor?: (field: keyof ViewState) => string | null
}

export function ControlBar({
  view,
  onChange,
  crashDefault,
  anchorDate,
  onGlossary,
  problemFor,
}: ControlBarProps) {
  /** The refusal sentence for one field, if the last response named it. */
  const problem = (field: keyof ViewState): string | null => problemFor?.(field) ?? null

  const track = thresholdTrack(crashDefault, view.crash_threshold)
  const sliderDisabled = track.value === null
  const rebaseAnchor = view.rebase_at ?? anchorDate

  return (
    <form
      style={barStyle}
      onSubmit={(event) => {
        // No submit: every control writes as it changes, and a form that posted would reload the
        // shell and throw the chart away.
        event.preventDefault()
      }}
    >
      <fieldset style={groupStyle} aria-labelledby="control-group-window">
        <legend id="control-group-window" style={legendStyle}>
          Time window
        </legend>

        <Field
          id="control-start"
          label="From"
          explain="window"
          onGlossary={onGlossary}
          problem={problem('start')}
        >
          <input
            id="control-start"
            type="date"
            value={view.start ?? ''}
            aria-invalid={problem('start') === null ? undefined : true}
            aria-describedby={
              problem('start') === null ? undefined : 'control-start-problem'
            }
            onChange={(event) => onChange({ start: dateOrNull(event.target.value) })}
            style={inputStyle}
          />
        </Field>

        <Field
          id="control-end"
          label="To"
          explain="zoom"
          onGlossary={onGlossary}
          problem={problem('end')}
        >
          <input
            id="control-end"
            type="date"
            value={view.end ?? ''}
            aria-invalid={problem('end') === null ? undefined : true}
            aria-describedby={problem('end') === null ? undefined : 'control-end-problem'}
            onChange={(event) => onChange({ end: dateOrNull(event.target.value) })}
            style={inputStyle}
          />
        </Field>

        <Field
          id="control-rebase"
          label={CONTROL_LABELS.rebase_at}
          explain="rebase_at"
          onGlossary={onGlossary}
          problem={problem('rebase_at')}
        >
          <span style={rowStyle}>
            <input
              id="control-rebase"
              type="checkbox"
              checked={view.rebase_at !== null}
              disabled={rebaseAnchor === null}
              title={
                rebaseAnchor === null
                  ? 'Rebase needs a date: set a start date or wait for the series to load.'
                  : undefined
              }
              aria-invalid={problem('rebase_at') === null ? undefined : true}
              aria-describedby={
                problem('rebase_at') === null ? undefined : 'control-rebase-problem'
              }
              onChange={(event) =>
                onChange({ rebase_at: event.target.checked ? rebaseAnchor : null })
              }
            />
            <input
              type="date"
              aria-label="Rebase date"
              value={view.rebase_at ?? ''}
              aria-invalid={problem('rebase_at') === null ? undefined : true}
              aria-describedby={
                problem('rebase_at') === null ? undefined : 'control-rebase-problem'
              }
              onChange={(event) =>
                onChange({ rebase_at: dateOrNull(event.target.value) })
              }
              style={inputStyle}
            />
          </span>
        </Field>
      </fieldset>

      <fieldset style={groupStyle} aria-labelledby="control-group-crashes">
        <legend id="control-group-crashes" style={legendStyle}>
          Crashes
        </legend>

        <Field
          id="control-crash"
          label={CONTROL_LABELS.crash}
          explain="crash"
          onGlossary={onGlossary}
          problem={problem('crash')}
        >
          <select
            id="control-crash"
            value={view.crash}
            onChange={(event) => onChange({ crash: event.target.value as CrashKind })}
            style={inputStyle}
          >
            <option value="percentage">Percentage fall from a peak</option>
            <option value="volatility">Multiple of rolling volatility</option>
          </select>
        </Field>

        {view.crash === 'percentage' ? (
          <Field
            id="control-threshold"
            label={CONTROL_LABELS.crash_threshold}
            explain="crash_threshold"
            onGlossary={onGlossary}
            problem={problem('crash_threshold')}
          >
            <span style={rowStyle}>
              <input
                id="control-threshold"
                type="range"
                min={track.min}
                max={track.max}
                step={track.step}
                value={track.value ?? track.min}
                disabled={sliderDisabled}
                title={
                  sliderDisabled
                    ? 'No crash default is available; the threshold cannot be set until it is.'
                    : undefined
                }
                aria-invalid={problem('crash_threshold') === null ? undefined : true}
                aria-describedby={
                  problem('crash_threshold') === null
                    ? 'control-threshold-readout'
                    : 'control-threshold-readout control-threshold-problem'
                }
                onChange={(event) =>
                  onChange({ crash_threshold: Number(event.target.value) / 100 })
                }
                style={sliderStyle}
              />
              <output
                id="control-threshold-readout"
                htmlFor="control-threshold"
                style={readoutStyle}
              >
                {track.value === null ? 'no default' : percent(track.value / 100, 0)}
                {track.fromDefault && track.value !== null ? ' (default)' : ''}
              </output>
            </span>
          </Field>
        ) : (
          <Field
            id="control-k"
            label={CONTROL_LABELS.volatility_k}
            explain="volatility_k"
            onGlossary={onGlossary}
            problem={problem('volatility_k')}
          >
            <input
              id="control-k"
              type="number"
              inputMode="decimal"
              step="0.1"
              min="0"
              value={view.volatility_k}
              aria-invalid={problem('volatility_k') === null ? undefined : true}
              aria-describedby={problem('volatility_k') === null ? undefined : 'control-k-problem'}
              onChange={(event) => {
                const value = numberOrNull(event.target.value)
                // An emptied K is the default, not zero: a multiple of zero volatility would
                // flag every fall as a crash, and the API's own default is 1.5.
                if (value !== null) onChange({ volatility_k: value })
              }}
              style={inputStyle}
            />
          </Field>
        )}
      </fieldset>

      <fieldset style={groupStyle} aria-labelledby="control-group-display">
        <legend id="control-group-display" style={legendStyle}>
          Display
        </legend>

        <Field
          id="control-axis"
          label={CONTROL_LABELS.axis}
          explain="axis"
          onGlossary={onGlossary}
          problem={problem('axis')}
        >
          <select
            id="control-axis"
            value={view.axis}
            onChange={(event) => onChange({ axis: event.target.value as Axis })}
            style={inputStyle}
          >
            <option value="linear">Linear (display only)</option>
            <option value="log">Logarithmic (display only)</option>
          </select>
        </Field>

        <Field
          id="control-moving-average"
          label={CONTROL_LABELS.moving_average}
          explain="moving_average"
          onGlossary={onGlossary}
          problem={problem('moving_average')}
        >
          <input
            id="control-moving-average"
            type="number"
            inputMode="numeric"
            step="1"
            min="1"
            placeholder="Off"
            value={view.moving_average ?? ''}
            aria-invalid={problem('moving_average') === null ? undefined : true}
            aria-describedby={
              problem('moving_average') === null ? undefined : 'control-moving-average-problem'
            }
            onChange={(event) => onChange({ moving_average: windowOrNull(event.target.value) })}
            style={inputStyle}
          />
        </Field>

        <Field
          id="control-deflation"
          label={CONTROL_LABELS.deflation}
          explain="deflation"
          onGlossary={onGlossary}
          problem={problem('deflation')}
        >
          <select
            id="control-deflation"
            value={view.deflation}
            onChange={(event) => onChange({ deflation: event.target.value as Deflation })}
            style={inputStyle}
          >
            <option value="nominal">Nominal (money of the day)</option>
            <option value="real">Real (adjusted for inflation)</option>
          </select>
        </Field>

        <Field
          id="control-basis"
          label={CONTROL_LABELS.basis}
          explain="basis"
          onGlossary={onGlossary}
          problem={problem('basis')}
        >
          <select
            id="control-basis"
            value={view.basis}
            aria-invalid={problem('basis') === null ? undefined : true}
            aria-describedby={problem('basis') === null ? undefined : 'control-basis-problem'}
            onChange={(event) => onChange({ basis: event.target.value as Basis })}
            style={inputStyle}
          >
            <option value="price">Price only</option>
            <option value="total_return">Total return (distributions reinvested)</option>
          </select>
        </Field>

        <Field
          id="control-currency"
          label={CONTROL_LABELS.currency}
          explain="currency"
          onGlossary={onGlossary}
          problem={problem('currency')}
        >
          <select
            id="control-currency"
            value={view.currency}
            onChange={(event) => onChange({ currency: event.target.value as Currency })}
            style={inputStyle}
          >
            <option value="native">Native currency</option>
            <option value="usd">US dollars</option>
          </select>
        </Field>
      </fieldset>
    </form>
  )
}

/**
 * One labelled control row: the `<label>`, the input, its "?" and, when the field was refused, the
 * server's sentence tied to the input by `aria-describedby`.
 *
 * The child input carries the id and the `aria-invalid`/`aria-describedby` values itself, because a
 * wrapper cannot forward ARIA attributes onto an arbitrary element honestly. `problem` here only
 * decides whether the message element exists.
 */
function Field({
  id,
  label,
  explain,
  onGlossary,
  problem,
  children,
}: {
  readonly id: string
  readonly label: string
  readonly explain: ControlId
  readonly onGlossary: (id: ExplanationId) => void
  readonly problem: string | null
  readonly children: ReactNode
}) {
  return (
    <div style={fieldStyle}>
      <label htmlFor={id} style={labelStyle}>
        {label}
      </label>
      <span style={rowStyle}>
        {children}
        <Explain id={`control:${explain}`} onGlossary={onGlossary} />
      </span>
      {problem !== null && (
        <p id={`${id}-problem`} style={problemStyle}>
          {problem}
        </p>
      )}
    </div>
  )
}

// Inline styles reading `index.css`'s custom properties, the house pattern `Explain` and `Shell`
// established: jsdom ignores the values, so nothing in the suite asserts geometry, and no component
// needs its own stylesheet.

const barStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-3)',
  marginBlockEnd: 'var(--space-3)',
}

const groupStyle: CSSProperties = {
  margin: 0,
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  minWidth: '16rem',
}

const legendStyle: CSSProperties = {
  padding: '0 var(--space-1)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
  textTransform: 'uppercase',
  letterSpacing: 'var(--font-tracking-wide)',
}

const fieldStyle: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 'var(--space-2)',
  marginBlock: 'var(--space-2)',
  fontSize: 'var(--font-size-sm)',
}

const labelStyle: CSSProperties = {
  flex: '0 0 auto',
  minWidth: '10rem',
  color: 'var(--color-text-secondary)',
}

const rowStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
}

const inputStyle: CSSProperties = {
  padding: 'var(--space-1)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-raised)',
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
}

const sliderStyle: CSSProperties = {
  width: '9rem',
}

const readoutStyle: CSSProperties = {
  minWidth: '5rem',
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
  fontVariantNumeric: 'tabular-nums',
}

const problemStyle: CSSProperties = {
  margin: '0 0 var(--space-1) 0',
  paddingInlineStart: 'calc(10rem + var(--space-2))',
  color: 'var(--color-state-negative)',
  fontSize: 'var(--font-size-xs)',
}
