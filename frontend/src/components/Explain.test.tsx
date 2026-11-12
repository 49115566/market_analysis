// The popover's accessible contract.
//
// §6.1 asks for six things of this component, and each has a test here: the trigger is reachable by
// an accessible name that names its subject; the panel is absent until opened; all three sections
// render when it is; `Escape` closes it and returns focus to the trigger; the glossary link emits the
// entry's id; and the caveat section is present for every entry the component is driven with.
//
// Two harness facts this file has to carry itself:
//
// * **`vite.config.ts` sets no `test.globals`**, so RTL does not clean up between tests. Without the
//   `afterEach(cleanup)` below, the second `render` in this file leaves the first tree in the
//   document and the role queries find duplicates — which looks like a component bug and is not one.
// * **No `user-event` in the dependency list**, so interactions go through `fireEvent`. A click and a
//   keydown are both plain DOM events here; nothing in this component reads pointer timing or focus
//   trapping that `user-event` would model better.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'

import { Explain, SECTION_HEADINGS } from './Explain'
import { explanationFor } from '../glossary/entries'
import type { ExplanationId } from '../glossary/model'

afterEach(cleanup)

/** Render one popover and hand back its trigger. */
function renderExplain(id: ExplanationId): { onGlossary: ReturnType<typeof vi.fn> } {
  const onGlossary = vi.fn()
  render(<Explain id={id} onGlossary={onGlossary} />)
  return { onGlossary }
}

/** The trigger, found the way a screen-reader user would: by the name it announces. */
function triggerFor(id: ExplanationId): HTMLElement {
  return screen.getByRole('button', { name: `Explain ${explanationFor(id).title}` })
}

/** The three section headings of an opened panel, in the order they appear. */
const ALL_SECTIONS = [SECTION_HEADINGS.what, SECTION_HEADINGS.highLow, SECTION_HEADINGS.caveat]

describe('Explain', () => {
  it('is reachable by an accessible name that names its subject', () => {
    renderExplain('stat:trend_deviation')
    const trigger = triggerFor('stat:trend_deviation')
    // The visible glyph is a question mark; the name carries the subject, so two popovers on one
    // page are distinguishable in a screen reader's control list.
    expect(trigger).toHaveTextContent('?')
    expect(trigger).toHaveAccessibleName('Explain Distance from trend')
  })

  it('is closed until it is clicked: no sections, and aria-expanded says so', () => {
    renderExplain('stat:percentile')
    const trigger = triggerFor('stat:percentile')
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    for (const heading of ALL_SECTIONS) {
      expect(screen.queryByRole('heading', { name: heading })).not.toBeInTheDocument()
    }
  })

  it('renders all three sections and the entry own text when opened', () => {
    renderExplain('stat:percentile')
    const entry = explanationFor('stat:percentile')
    fireEvent.click(triggerFor('stat:percentile'))

    expect(triggerFor('stat:percentile')).toHaveAttribute('aria-expanded', 'true')
    for (const heading of ALL_SECTIONS) {
      expect(screen.getByRole('heading', { name: heading })).toBeInTheDocument()
    }
    expect(screen.getByRole('heading', { name: entry.title })).toBeInTheDocument()
    expect(screen.getByText(entry.what)).toBeInTheDocument()
    expect(screen.getByText(entry.highLow)).toBeInTheDocument()
    expect(screen.getByText(entry.caveat)).toBeInTheDocument()
  })

  it('links the panel to the trigger with aria-controls', () => {
    renderExplain('control:axis')
    const trigger = triggerFor('control:axis')
    fireEvent.click(trigger)
    const controls = trigger.getAttribute('aria-controls')
    expect(controls).toBeTruthy()
    expect(document.getElementById(controls ?? '')).toContainElement(
      screen.getByRole('heading', { name: SECTION_HEADINGS.caveat }),
    )
  })

  it('closes on Escape and puts focus back on the trigger', () => {
    renderExplain('stat:volatility')
    const trigger = triggerFor('stat:volatility')
    fireEvent.click(trigger)
    // Opening moves focus into the panel, which is where the reading is.
    const panel = screen.getByText(explanationFor('stat:volatility').what).closest('div')
    expect(panel).toHaveFocus()

    fireEvent.keyDown(document, { key: 'Escape' })

    expect(triggerFor('stat:volatility')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('heading', { name: SECTION_HEADINGS.what })).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('closes on a second click on the trigger', () => {
    renderExplain('stat:cagr')
    const trigger = triggerFor('stat:cagr')
    fireEvent.click(trigger)
    expect(screen.getByRole('heading', { name: SECTION_HEADINGS.what })).toBeInTheDocument()
    fireEvent.click(trigger)
    expect(screen.queryByRole('heading', { name: SECTION_HEADINGS.what })).not.toBeInTheDocument()
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
  })

  it('emits the entry id through onGlossary when the glossary link is chosen', () => {
    const { onGlossary } = renderExplain('stat:longest_underwater')
    fireEvent.click(triggerFor('stat:longest_underwater'))
    fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledTimes(1)
    expect(onGlossary).toHaveBeenCalledWith('stat:longest_underwater')
  })

  it('emits a related entry id when a see-also link is chosen', () => {
    const { onGlossary } = renderExplain('stat:share_underwater')
    fireEvent.click(triggerFor('stat:share_underwater'))
    const related = explanationFor('stat:longest_underwater').title
    fireEvent.click(screen.getByRole('button', { name: related }))
    expect(onGlossary).toHaveBeenCalledWith('stat:longest_underwater')
  })

  it('stops listening for Escape once closed', () => {
    renderExplain('stat:cagr')
    const trigger = triggerFor('stat:cagr')
    fireEvent.click(trigger)
    fireEvent.keyDown(document, { key: 'Escape' })
    // Focus stays wherever the reader left it: a closed popover must not grab the keyboard back.
    const elsewhere = document.createElement('input')
    document.body.append(elsewhere)
    elsewhere.focus()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(elsewhere).toHaveFocus()
    elsewhere.remove()
  })

  it('renders the caveat section for an entry from every one of the six families', () => {
    // The plan's "the caveat section is present for every entry the component is driven with",
    // sampled across all six namespaces — including a band and a control, whose entries are the ones
    // the framing sentences are attached to.
    const ids: readonly ExplanationId[] = [
      'stat:deepest_drawdown',
      'flag:long_gap',
      'pace:steady',
      'urgency:sell_all',
      'input:slope',
      'control:axis',
    ]
    for (const id of ids) {
      render(<Explain id={id} onGlossary={() => {}} />)
      fireEvent.click(triggerFor(id))
      expect(screen.getByRole('heading', { name: SECTION_HEADINGS.caveat }), id).toBeInTheDocument()
      expect(screen.getByText(explanationFor(id).caveat), id).toBeInTheDocument()
      cleanup()
    }
  })
})
