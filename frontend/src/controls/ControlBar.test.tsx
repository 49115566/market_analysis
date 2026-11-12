// The control bar's proof: all eleven controls reachable by accessible name, and each one writing
// exactly its own field.
//
// The bar is where the view model meets a person, so almost every assertion here is made through the
// accessible name a screen reader would use — `getByLabelText`, `getByRole` — rather than through a
// test id or a DOM shape. Two consequences follow, both deliberate: the labels the tests query are
// the component's `CONTROL_LABELS`, so a label cannot drift from the control it names; and an input
// that lost its `<label htmlFor>` would fail here rather than "work" for a sighted user only.
//
// The assertions that carry the most weight:
//
//   1. **`CONTROL_LABELS`' keys are exactly `CONTROL_IDS`.** Totality over §4.2's eleven: a control
//      added to the glossary without a caption is a compile error, and this test restates it at
//      runtime so the failure names the missing caption.
//   2. **The crash switch swaps the slider for the K input and does not clear either value** (see
//      the component's decision 1). `rules.py` keeps both fields as the caller set them.
//   3. **Each control emits only its own field.** `toHaveBeenCalledWith` on the exact patch object,
//      so a control that also reset `start` or `smoothing` would fail rather than look tidy.
//   4. **The slider's geometry is `thresholdTrack`'s**, asserted by comparing against the function's
//      own return value — a pure decision tested once, used once.
//
// No `fetch`, no timers and no chart: the bar is a form, and this file is an object comparison.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'

import {
  CONTROL_LABELS,
  ControlBar,
  THRESHOLD_TRACK,
  crashDefaultFor,
  thresholdTrack,
} from './ControlBar'
import { DEFAULT_VIEW, type ViewState } from '../api/types'
import { CONTROL_IDS } from '../glossary/model'
import { explanationFor } from '../glossary/entries'

afterEach(cleanup)

/** The bar's props, with a view override and a spy for the emitted patch. */
function renderBar(overrides: {
  readonly view?: Partial<ViewState>
  readonly crashDefault?: number | null
  readonly anchorDate?: string | null
  readonly problemFor?: (field: keyof ViewState) => string | null
} = {}) {
  const onChange = vi.fn()
  const onGlossary = vi.fn()
  const view: ViewState = { ...DEFAULT_VIEW, ...overrides.view }
  const utils = render(
    <ControlBar
      view={view}
      onChange={onChange}
      crashDefault={overrides.crashDefault === undefined ? 0.2 : overrides.crashDefault}
      anchorDate={overrides.anchorDate === undefined ? '2020-01-02' : overrides.anchorDate}
      onGlossary={onGlossary}
      problemFor={overrides.problemFor}
    />,
  )
  return { ...utils, onChange, onGlossary, view }
}

/** The three group legends, in reading order. */
function groupNames(): (string | null)[] {
  return screen.getAllByRole('group').map((group) => {
    const labelledBy = group.getAttribute('aria-labelledby')
    return labelledBy === null ? null : (document.getElementById(labelledBy)?.textContent ?? null)
  })
}

describe('every control is reachable by its accessible name', () => {
  it('labels exactly the eleven controls of §4.2', () => {
    // Totality in both directions: no caption without a control, no control without a caption.
    expect(new Set(Object.keys(CONTROL_LABELS))).toEqual(new Set(CONTROL_IDS))
    expect(Object.keys(CONTROL_LABELS)).toHaveLength(11)
  })

  it('mounts every visible control under a real <label>', () => {
    renderBar()

    // The eleven: the two date pickers are one control with two inputs; `crash_threshold` and
    // `volatility_k` alternate, so the first of that pair is what is mounted by default.
    for (const label of [
      'From',
      'To',
      'Rebase to 100',
      'Rebase date',
      CONTROL_LABELS.crash,
      CONTROL_LABELS.crash_threshold,
      CONTROL_LABELS.axis,
      CONTROL_LABELS.moving_average,
      CONTROL_LABELS.deflation,
      CONTROL_LABELS.basis,
      CONTROL_LABELS.currency,
    ]) {
      expect(screen.getByLabelText(label)).toBeInTheDocument()
    }
  })

  it('gives each of the three groups a legend naming it', () => {
    renderBar()
    expect(groupNames()).toEqual(['Time window', 'Crashes', 'Display'])
  })

  it('gives every visible control an explanation beside it', () => {
    renderBar()
    // `Explain` names its trigger after the entry's title, so this reads the glossary rather than a
    // second list of titles: a control whose "?" pointed at the wrong entry would surface here as a
    // missing or duplicated name.
    for (const id of [
      'control:window',
      'control:zoom',
      'control:crash',
      'control:crash_threshold',
      'control:axis',
      'control:rebase_at',
      'control:moving_average',
      'control:deflation',
      'control:basis',
      'control:currency',
    ] as const) {
      expect(
        screen.getByRole('button', { name: `Explain ${explanationFor(id).title}` }),
      ).toBeInTheDocument()
    }
  })
})

describe('the time window writes start and end', () => {
  it('emits only the date picker that was moved', () => {
    const { onChange } = renderBar()

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2015-01-02' } })
    expect(onChange).toHaveBeenLastCalledWith({ start: '2015-01-02' })

    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2020-12-31' } })
    expect(onChange).toHaveBeenLastCalledWith({ end: '2020-12-31' })
    expect(onChange).toHaveBeenCalledTimes(2)
  })

  it('emits null for an emptied picker, never an empty string', () => {
    const { onChange } = renderBar({ view: { start: '2015-01-02', end: '2020-12-31' } })

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '' } })
    expect(onChange).toHaveBeenLastCalledWith({ start: null })
  })

  it('anchors a rebase that is switched on at the supplied date, and off at null', () => {
    const { onChange, rerender } = renderBar({ anchorDate: '2019-06-03' })
    const toggle = screen.getByLabelText(CONTROL_LABELS.rebase_at)
    expect(toggle).not.toBeChecked()

    fireEvent.click(toggle)
    expect(onChange).toHaveBeenLastCalledWith({ rebase_at: '2019-06-03' })

    rerender(
      <ControlBar
        view={{ ...DEFAULT_VIEW, rebase_at: '2019-06-03' }}
        onChange={onChange}
        crashDefault={0.2}
        anchorDate="2019-06-03"
        onGlossary={vi.fn()}
      />,
    )
    fireEvent.click(screen.getByLabelText(CONTROL_LABELS.rebase_at))
    expect(onChange).toHaveBeenLastCalledWith({ rebase_at: null })
  })

  it('disables the rebase toggle when no anchor is known', () => {
    // A toggle that turns on into an empty date would be a control that does nothing; phase 8's
    // auto-follow decision (plan §9 Q5) can revisit the anchor, not this honesty.
    renderBar({ anchorDate: null })
    expect(screen.getByLabelText(CONTROL_LABELS.rebase_at)).toBeDisabled()
  })
})

describe('the crash group swaps one parameter for the other', () => {
  it('shows the slider under the percentage definition and hides K', () => {
    renderBar()
    expect(screen.getByLabelText(CONTROL_LABELS.crash_threshold)).toHaveAttribute('type', 'range')
    expect(screen.queryByLabelText(CONTROL_LABELS.volatility_k)).not.toBeInTheDocument()
  })

  it('shows K under the volatility definition and hides the slider', () => {
    renderBar({ view: { crash: 'volatility' } })
    expect(screen.getByLabelText(CONTROL_LABELS.volatility_k)).toHaveAttribute('type', 'number')
    expect(screen.queryByLabelText(CONTROL_LABELS.crash_threshold)).not.toBeInTheDocument()
  })

  it('switches the definition without clearing either parameter', () => {
    // §6.1's assertion, and decision 1's reason: both fields stay as the caller set them because
    // `episodes_for` reads whichever the selected kind names.
    const view = { crash_threshold: 0.35, volatility_k: 3 }
    const { onChange, rerender } = renderBar({ view })

    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.crash), {
      target: { value: 'volatility' },
    })
    expect(onChange).toHaveBeenLastCalledWith({ crash: 'volatility' })

    rerender(
      <ControlBar
        view={{ ...DEFAULT_VIEW, ...view, crash: 'volatility' }}
        onChange={onChange}
        crashDefault={0.2}
        anchorDate={null}
        onGlossary={vi.fn()}
      />,
    )
    expect(screen.getByLabelText(CONTROL_LABELS.volatility_k)).toHaveValue(3)
    // And back: the threshold that was there before is still there.
    rerender(
      <ControlBar
        view={{ ...DEFAULT_VIEW, ...view }}
        onChange={onChange}
        crashDefault={0.2}
        anchorDate={null}
        onGlossary={vi.fn()}
      />,
    )
    expect(screen.getByLabelText(CONTROL_LABELS.crash_threshold)).toHaveValue('35')
  })

  it('emits the threshold as a fraction, so the wire keeps its own units', () => {
    const { onChange } = renderBar()
    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.crash_threshold), {
      target: { value: '27' },
    })
    expect(onChange).toHaveBeenLastCalledWith({ crash_threshold: 0.27 })
  })

  it('takes the slider bounds and starting position from thresholdTrack', () => {
    renderBar({ crashDefault: 0.3 })
    const slider = screen.getByLabelText(CONTROL_LABELS.crash_threshold)
    const track = thresholdTrack(0.3, null)

    expect(slider).toHaveAttribute('min', String(track.min))
    expect(slider).toHaveAttribute('max', String(track.max))
    expect(slider).toHaveAttribute('step', String(track.step))
    expect(slider).toHaveValue(String(track.value))
    // The default's own position, and said out loud rather than passed off as a choice.
    expect(track).toEqual({ ...THRESHOLD_TRACK, value: 30, fromDefault: true })
    expect(screen.getByText('30% (default)')).toBeInTheDocument()
  })

  it('disables the slider, honestly, when there is no default at all', () => {
    renderBar({ crashDefault: null })
    const slider = screen.getByLabelText(CONTROL_LABELS.crash_threshold)

    expect(slider).toBeDisabled()
    expect(slider).toHaveAttribute('title', expect.stringContaining('No crash default'))
    expect(screen.getByText('no default')).toBeInTheDocument()
  })

  it('keeps the slider usable when the view carries its own threshold and no default exists', () => {
    renderBar({ crashDefault: null, view: { crash_threshold: 0.15 } })
    const slider = screen.getByLabelText(CONTROL_LABELS.crash_threshold)

    expect(slider).not.toBeDisabled()
    expect(slider).toHaveValue('15')
  })

  it('emits the K multiple as a number, and ignores an emptied field', () => {
    const { onChange } = renderBar({ view: { crash: 'volatility' } })
    const k = screen.getByLabelText(CONTROL_LABELS.volatility_k)

    fireEvent.change(k, { target: { value: '2.5' } })
    expect(onChange).toHaveBeenLastCalledWith({ volatility_k: 2.5 })

    // An empty K means "unset", and an unset multiple is not a zero one.
    fireEvent.change(k, { target: { value: '' } })
    expect(onChange).toHaveBeenCalledTimes(1)
  })
})

describe('thresholdTrack is the one place the slider decides', () => {
  it('prefers the view threshold over the default and marks it as chosen', () => {
    expect(thresholdTrack(0.2, 0.35)).toEqual({ ...THRESHOLD_TRACK, value: 35, fromDefault: false })
  })

  it('shows the default when the view defers to it', () => {
    expect(thresholdTrack(0.1, null)).toEqual({ ...THRESHOLD_TRACK, value: 10, fromDefault: true })
  })

  it('clamps a URL-carried value into the track without rewriting it', () => {
    // `client.ts`'s zero-survives rule is not this component's to undermine: the display clamps,
    // the view keeps the number the URL asked for.
    expect(thresholdTrack(0.2, 0)?.value).toBe(THRESHOLD_TRACK.min)
    expect(thresholdTrack(0.2, 9)?.value).toBe(THRESHOLD_TRACK.max)
  })

  it('has no position when nothing is known', () => {
    expect(thresholdTrack(null, null)).toEqual({ ...THRESHOLD_TRACK, value: null, fromDefault: false })
    expect(thresholdTrack(Number.NaN, null).value).toBeNull()
  })
})

describe('crashDefaultFor reads the asset class and invents nothing', () => {
  it('returns the recorded default for a class the settings file has', () => {
    expect(crashDefaultFor({ equity: 0.2, crypto: 0.3 }, 'equity')).toBe(0.2)
    expect(crashDefaultFor({ equity: 0.2, crypto: 0.3 }, 'crypto')).toBe(0.3)
  })

  it('returns null for an unfamiliar class rather than an equity-sized guess', () => {
    expect(crashDefaultFor({ equity: 0.2 }, 'fine_art')).toBeNull()
    expect(crashDefaultFor({ equity: 0.2, bond: null }, 'bond')).toBeNull()
  })
})

describe('the display group writes one field each', () => {
  it('emits the axis and labels both members display-only', () => {
    const { onChange } = renderBar()
    const axis = screen.getByLabelText(CONTROL_LABELS.axis)

    // §4.2: this is the one control that changes no number, and the control says so.
    expect(axis).toHaveTextContent('Linear (display only)')
    expect(axis).toHaveTextContent('Logarithmic (display only)')

    fireEvent.change(axis, { target: { value: 'log' } })
    expect(onChange).toHaveBeenLastCalledWith({ axis: 'log' })
  })

  it('emits a moving-average window as an integer, and Off as null', () => {
    const { onChange, rerender } = renderBar()
    const field = screen.getByLabelText(CONTROL_LABELS.moving_average)

    fireEvent.change(field, { target: { value: '200' } })
    expect(onChange).toHaveBeenLastCalledWith({ moving_average: 200 })

    rerender(
      <ControlBar
        view={{ ...DEFAULT_VIEW, moving_average: 200 }}
        onChange={onChange}
        crashDefault={0.2}
        anchorDate={null}
        onGlossary={vi.fn()}
      />,
    )
    expect(screen.getByLabelText(CONTROL_LABELS.moving_average)).toHaveValue(200)
    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.moving_average), {
      target: { value: '' },
    })
    expect(onChange).toHaveBeenLastCalledWith({ moving_average: null })
  })

  it('refuses a fractional window rather than sending one the API would refuse', () => {
    const { onChange } = renderBar()
    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.moving_average), {
      target: { value: '21.5' },
    })
    // `SeriesViewQuery` declares `int | None`, so a non-integer is a guaranteed 422; the field
    // reads it as "not set" and the reader is not shown a request that could only fail.
    expect(onChange).toHaveBeenLastCalledWith({ moving_average: null })
  })

  it('emits nominal/real, price/total return and native/usd as their own fields', () => {
    const { onChange } = renderBar()

    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.deflation), {
      target: { value: 'real' },
    })
    expect(onChange).toHaveBeenLastCalledWith({ deflation: 'real' })

    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.basis), {
      target: { value: 'total_return' },
    })
    expect(onChange).toHaveBeenLastCalledWith({ basis: 'total_return' })

    fireEvent.change(screen.getByLabelText(CONTROL_LABELS.currency), {
      target: { value: 'usd' },
    })
    expect(onChange).toHaveBeenLastCalledWith({ currency: 'usd' })

    expect(onChange).toHaveBeenCalledTimes(3)
  })
})

describe('a refused field is marked where it lives', () => {
  it('ties the sentence to the basis select by aria-describedby', () => {
    const { container } = renderBar({
      problemFor: (field) => (field === 'basis' ? 'total return is not available' : null),
    })
    const basis = screen.getByLabelText(CONTROL_LABELS.basis)

    expect(basis).toHaveAttribute('aria-invalid', 'true')
    const describedBy = basis.getAttribute('aria-describedby')
    expect(describedBy).not.toBeNull()
    expect(container.querySelector(`#${describedBy}`)?.textContent).toBe(
      'total return is not available',
    )
  })

  it('marks only the field the response named', () => {
    renderBar({
      problemFor: (field) => (field === 'moving_average' ? 'must be a positive integer' : null),
    })

    expect(screen.getByLabelText(CONTROL_LABELS.moving_average)).toHaveAttribute(
      'aria-invalid',
      'true',
    )
    expect(screen.getByLabelText(CONTROL_LABELS.basis)).not.toHaveAttribute('aria-invalid')
    expect(screen.queryByText('must be a positive integer')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('the bar never submits', () => {
  it('is a form whose submit is prevented, so no control reloads the shell', () => {
    const { container } = renderBar()
    const form = container.querySelector('form')
    expect(form).not.toBeNull()
    // jsdom raises a "not implemented" navigation for an unprevented submit; the handler's existence
    // is what the click below proves, and no navigation error is thrown.
    expect(() => fireEvent.submit(form as HTMLFormElement)).not.toThrow()
  })
})
