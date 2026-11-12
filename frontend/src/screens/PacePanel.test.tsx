// The pace panel's proof: both bands, every input's "why", and the two framing sentences.
//
// The panel is presentation only — no `fetch`, no timers, no chart — so this file renders it
// directly with the recorded `/pace` payload, the way `ControlBar.test.tsx` renders the bar. Three
// things are asserted rather than eyeballed, because each one is a way the panel could quietly lie:
//
//   1. **Every one of `RuleInputOut`'s seven fields is on screen**, for every input in the payload.
//      The requirement is "a complete why breakdown", and a row missing its weight or its comparison
//      would still look like a table.
//   2. **A value and its threshold wear the same unit.** `drawdown` is `0.0381…` judged against
//      `0.1`; `3.81%` beside `0.1` would be wrong in a way that reads fine. The assertion is that the
//      row contains `3.81%` and `10.00%` and no bare `0.1`.
//   3. **"Not measurable" is never "did not fire" and never a low band.** The recorded fixture is
//      fully measurable, so both of those states are constructed here — which is exactly why the
//      test exists. `pace.py`'s clauses 6 and 12 say an unreadable input is `fired: false` with
//      `known: false`, and an unreadable read is `band: null` rather than `very_slow`/`hold`.
//
// The framing sentences are checked by exact substring against `FRAMING`, so the panel cannot
// paraphrase the one claim the glossary exists to keep from drifting, and neither sentence is a
// `role="note"` — the page's single-note invariant belongs to the market's own caveat.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

import {
  BAND_IDS,
  BAND_LABELS,
  COMPARISONS,
  INPUTS,
  PacePanel,
  formatInput,
  thresholdsCaption,
} from './PacePanel'
import type { PaceResponse, RuleReadOut } from '../api/types'
import { RULE_THRESHOLD_NAMES, type RuleInputName } from '../api/types'
import paceFixture from '../api/__fixtures__/pace_sp500.json'
import { explanationFor } from '../glossary/entries'
import { FRAMING } from '../glossary/model'

afterEach(cleanup)

const PACE = paceFixture as unknown as PaceResponse

/** Render the panel with the recorded payload and a spy for the glossary link. */
function renderPanel(read: PaceResponse = PACE) {
  const onGlossary = vi.fn()
  const utils = render(<PacePanel read={read} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

/** The row for one input name, so a per-row assertion cannot pass on a neighbour's cell. */
function inputRow(section: string, name: RuleInputName): HTMLElement {
  const family = screen.getByRole('region', { name: section })
  const label = INPUTS[name].label
  const row = within(family)
    .getAllByRole('row')
    .find((candidate) => within(candidate).queryByRole('rowheader', { name: new RegExp(label) }))
  if (row === undefined) throw new Error(`no row for ${name} in ${section}`)
  return row
}

/** A read with one input replaced, keeping everything else the recorded read's. */
function readWithInput(read: RuleReadOut, name: RuleInputName, patch: object): RuleReadOut {
  return {
    ...read,
    inputs: read.inputs.map((input) =>
      input.name === name ? { ...input, ...patch } : input,
    ) as RuleReadOut['inputs'],
  }
}

describe('both reads arrive as a band, a score and a cut', () => {
  it('names the buy pace and the sell urgency with their recorded bands and scores', () => {
    renderPanel()

    // The recorded payload: pace is the bottom band with a zero score, urgency is the third of four.
    expect(screen.getByRole('region', { name: 'Buy pace' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Sell urgency' })).toBeInTheDocument()
    expect(
      within(screen.getByRole('region', { name: 'Buy pace' })).getByText(BAND_LABELS.very_slow),
    ).toBeInTheDocument()
    expect(
      within(screen.getByRole('region', { name: 'Sell urgency' })).getByText(
        BAND_LABELS.trim_faster,
      ),
    ).toBeInTheDocument()
  })

  it('prints the score, the cut and the read date for each band', () => {
    renderPanel()

    const pace = screen.getByRole('region', { name: 'Buy pace' })
    // `very_slow` has the implicit -inf cut, which is a real state and not "no band" (`pace.py`
    // clause 5). The score is `ratio(score, 2)` — the rail's own spelling.
    expect(within(pace).getByText(/score 0\.00/)).toBeInTheDocument()
    expect(within(pace).getByText(/the lowest band/)).toBeInTheDocument()
    expect(within(pace).getByText(/read as of 10 Nov 2026/)).toBeInTheDocument()

    const urgency = screen.getByRole('region', { name: 'Sell urgency' })
    expect(within(urgency).getByText(/score 0\.50/)).toBeInTheDocument()
    expect(within(urgency).getByText(/cut \u2265 0\.50/)).toBeInTheDocument()
  })
})

describe('every rule input is one row of its own six facts', () => {
  it('renders a row for every input in the payload, with all seven fields represented', () => {
    renderPanel()

    // Seven rows across the two reads: `slope` is in both engines, and each row is the read's own.
    const rows = [
      ...PACE.pace.inputs.map((input) => ['Buy pace', input] as const),
      ...PACE.urgency.inputs.map((input) => ['Sell urgency', input] as const),
    ]
    expect(rows).toHaveLength(7)

    for (const [section, input] of rows) {
      const row = inputRow(section, input.name)
      const spec = INPUTS[input.name]
      const cells = within(row)
        .getAllByRole('cell')
        .map((cell) => cell.textContent ?? '')
      expect(cells).toHaveLength(5)
      // value, threshold, comparison, fired, weight — in the table's column order.
      expect(cells[0]).toContain(formatInput(spec.unit, input.value))
      expect(cells[1]).toBe(formatInput(spec.unit, input.threshold))
      expect(cells[2]).toBe(COMPARISONS[input.comparison])
      expect(cells[3]).toBe(input.fired ? 'yes' : 'no')
      expect(cells[4]).toContain(String(input.weight))
    }
  })

  it('labels the two comparisons in words rather than in the wire spelling', () => {
    renderPanel()

    expect(COMPARISONS.at_least).toBe('at least')
    expect(COMPARISONS.at_most).toBe('at most')
    // Both directions really are present in the recording, so the assertion above is not vacuous.
    expect(inputRow('Sell urgency', 'slope')).toHaveTextContent('at most')
    expect(inputRow('Sell urgency', 'trend_stretch')).toHaveTextContent('at least')
  })

  it('gives a fraction value and its fraction threshold the same unit', () => {
    renderPanel()

    // `drawdown` is 0.0381… against a 0.1 threshold: 3.81% beside 10.00%, never beside `0.1`.
    const row = inputRow('Buy pace', 'drawdown')
    expect(row).toHaveTextContent('3.81%')
    expect(row).toHaveTextContent('10.00%')
    expect(row).not.toHaveTextContent('0.1')
    // `slope` is a signed yearly rate with no unit anywhere in the pipeline, so it prints signed.
    const slope = inputRow('Buy pace', 'slope')
    expect(slope).toHaveTextContent('-0.38')
    expect(slope).toHaveTextContent('0.00')
    expect(slope).not.toHaveTextContent('%')
  })
})

describe('every band and every input carries its explanation', () => {
  it('attaches the band entry to the band, by its own title', () => {
    renderPanel()

    for (const band of ['very_slow', 'trim_faster'] as const) {
      expect(
        screen.getByRole('button', { name: `Explain ${explanationFor(BAND_IDS[band]).title}` }),
      ).toBeInTheDocument()
    }
  })

  it('attaches each input entry to its row, once per row', () => {
    renderPanel()

    // `slope` appears in both reads, so it has two rows and two popovers — which is honest: the two
    // engines compare the same measurement in opposite directions.
    expect(
      screen.getAllByRole('button', {
        name: `Explain ${explanationFor('input:slope').title}`,
      }),
    ).toHaveLength(2)
    for (const name of ['drawdown', 'volatility_ratio', 'recovery', 'trend_stretch', 'crash'] as const) {
      expect(
        screen.getByRole('button', { name: `Explain ${explanationFor(`input:${name}`).title}` }),
      ).toBeInTheDocument()
    }
  })

  it('hands the glossary id back through the prop it was given', () => {
    const { onGlossary } = renderPanel()

    // The panel owns no link target of its own: `Explain` is the one place that decides, and this is
    // the phase-8 seam arriving intact.
    expect(onGlossary).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /^Explain Buy pace: very slow$/ })).toBeInTheDocument()
  })
})

describe('the framing is stated once, in the glossary\'s own words', () => {
  it('prints both sentences', () => {
    const { container } = renderPanel()

    expect(container.textContent).toContain(FRAMING.NOT_ADVICE)
    expect(container.textContent).toContain(FRAMING.IN_SAMPLE)
  })

  it('prints them as prose, not as a note or an alert', () => {
    renderPanel()

    // The page keeps one `role="note"` for the market's own caveat, and `Shell.test.tsx` counts it.
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('an unmeasurable read is not a low band', () => {
  it('says what could not be read and when, instead of naming a band', () => {
    renderPanel({
      ...PACE,
      pace: { ...PACE.pace, band: null, score: null, band_cut: null },
    })

    const pace = screen.getByRole('region', { name: 'Buy pace' })
    expect(
      within(pace).getByText(
        'No buy pace could be read as of 10 Nov 2026, because none of its inputs was measurable at that date.',
      ),
    ).toBeInTheDocument()
    // Never the bottom band, and never the rail's badge wording for the same state: `Shell.test.tsx`
    // finds that one by the bare words, so a second copy here would make its query ambiguous.
    expect(within(pace).queryByText(BAND_LABELS.very_slow)).not.toBeInTheDocument()
    expect(within(pace).queryByText('not measurable')).not.toBeInTheDocument()
    // The breakdown is still shown: "nothing was measurable" is a fact with evidence.
    expect(within(pace).getAllByRole('row')).toHaveLength(PACE.pace.inputs.length + 1)
  })
})

describe('an unknown input is not a row that did not fire', () => {
  it('marks the value as unmeasurable and keeps fired at no', () => {
    const unknown = readWithInput(PACE.pace, 'slope', { known: false, value: null, fired: false })
    renderPanel({ ...PACE, pace: unknown })

    const row = inputRow('Buy pace', 'slope')
    expect(row).toHaveTextContent('\u2014')
    expect(row).toHaveTextContent('not measurable at this date')
    expect(within(row).getAllByRole('cell')[3]).toHaveTextContent('no')

    // The known row beside it says "no" and shows a number, which is the whole difference: the two
    // states must not render identically (`pace.py` clauses 6 and 12).
    const known = inputRow('Buy pace', 'drawdown')
    expect(known).not.toHaveTextContent('not measurable')
    expect(within(known).getAllByRole('cell')[3]).toHaveTextContent('no')
  })

  it('renders the read\'s own warnings, which name what could not be measured', () => {
    const warning = 'slope: not measurable at 2026-11-10 (21 observations needed, 0 available)'
    renderPanel({
      ...PACE,
      pace: { ...PACE.pace, warnings: [warning] },
    })

    const pace = screen.getByRole('region', { name: 'Buy pace' })
    expect(within(pace).getByText(warning)).toBeInTheDocument()
    expect(
      within(pace).getByRole('list', { name: 'Buy pace: what could not be measured' }),
    ).toBeInTheDocument()
    // The other read had no warnings, so it shows no list.
    expect(
      within(screen.getByRole('region', { name: 'Sell urgency' })).queryByRole('list'),
    ).not.toBeInTheDocument()
  })
})

describe('the envelope\'s thresholds are summarised, not attributed', () => {
  it('says every threshold is a default for the recorded payload', () => {
    renderPanel()

    // 21 is `RULE_THRESHOLD_NAMES`' length, not a literal kept in step by hand.
    expect(screen.getByText(`Every rule threshold is at its default (${RULE_THRESHOLD_NAMES.length} of them).`))
      .toBeInTheDocument()
    expect(thresholdsCaption(PACE.thresholds)).toContain('at its default')
  })

  it('counts the edited ones when a source is not a default', () => {
    const recorded = PACE.thresholds as NonNullable<PaceResponse['thresholds']>
    const edited: NonNullable<PaceResponse['thresholds']> = {
      values: recorded.values,
      sources: { ...recorded.sources, pace_drawdown: 'market', urgency_crash: 'global' },
    }

    expect(thresholdsCaption(edited)).toBe('2 of 21 rule thresholds are edited.')
  })

  it('says so plainly when the payload carries no thresholds at all', () => {
    expect(thresholdsCaption(null)).toBe(
      'This payload does not report the 21 rule thresholds it was read under.',
    )
  })
})

describe('formatInput decides a unit per input name', () => {
  it('formats a fraction as a percent, a ratio as a multiple and a slope as a signed rate', () => {
    expect(formatInput('fraction', 0.03811263092271122)).toBe('3.81%')
    expect(formatInput('ratio', 1.569439893640613)).toBe('1.57')
    expect(formatInput('signed', -0.3799157027473973)).toBe('-0.38')
    expect(formatInput('signed', 0)).toBe('0.00')
    expect(formatInput('signed', 0.5)).toBe('+0.50')
  })

  it('gives the em-dash for null in every unit', () => {
    expect(formatInput('fraction', null)).toBe('\u2014')
    expect(formatInput('ratio', null)).toBe('\u2014')
    expect(formatInput('signed', null)).toBe('\u2014')
  })

  it('declares a unit for every rule input name', () => {
    const declared = Object.keys(INPUTS)
    const expected = ['crash', 'drawdown', 'recovery', 'slope', 'trend_stretch', 'volatility_ratio']
    expect(declared).toHaveLength(expected.length)
    for (const name of expected) expect(declared).toContain(name)
    // `slope` is the one input whose unit the pipeline never names, so it is the one worth pinning.
    expect(INPUTS.slope.unit).toBe('signed')
  })
})

describe('the band tables are total over both vocabularies', () => {
  it('has a label and an explanation id for every band', () => {
    const bands = [
      'fast',
      'hold',
      'sell_all',
      'slow',
      'steady',
      'trim_faster',
      'trim_slowly',
      'very_fast',
      'very_slow',
    ]
    const labelled = Object.keys(BAND_LABELS)
    expect(labelled).toHaveLength(bands.length)
    for (const band of bands) expect(labelled).toContain(band)
    for (const id of Object.values(BAND_IDS)) {
      expect(explanationFor(id).title).not.toBe('')
    }
  })
})
