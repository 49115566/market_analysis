// The "?" popover: one explanation, attached to whatever it explains.
//
// The requirement is that every number and every control can explain itself in three parts — what
// it is, what a high or low value suggests, and what it does not tell you — and that a reader who
// wants more can reach the glossary. This component is that affordance and nothing else: it takes
// an id, looks the entry up itself, renders the three sections, and hands the id back when the
// glossary link is chosen.
//
// Four decisions worth stating, because each is a way this could have been built wrong:
//
// 1. **The component owns the lookup, not the caller.** A call site passes `id="control:axis"` and
//    cannot pair the wrong prose with the wrong control; the eleven `ControlBar` call sites of
//    milestone 8 therefore need no text of their own.
//
// 2. **It follows the WAI-ARIA *disclosure* pattern, not `role="dialog"`.** A dialog captures focus
//    and expects a modal relationship, and this is a small annotation attached to a control. So the
//    trigger is a plain `<button type="button">` with `aria-expanded` and `aria-controls`, the panel
//    is an ordinary element, and the accessible name of the trigger says what it explains ("Explain
//    Distance from trend") while the visible glyph stays a question mark.
//
// 3. **Escape closes it and focus goes back to the trigger.** A keyboard user who opened the panel
//    has moved focus into it (that is where the reading is); closing without returning focus would
//    strand them at the top of the document. The listener is attached only while open and removed
//    on close and unmount, so a closed popover cannot react to a keypress aimed elsewhere.
//
// 4. **`onGlossary` is required.** The glossary *page* is phase 8's, so where an entry link goes is
//    the caller's decision; making the callback required means no shipped popover can carry a dead
//    link, and a call site that genuinely wants no link has to pass a no-op where review can see it.
//
// Styling is inline and reads the custom properties `index.css` already defines (`--space-*`,
// `--color-surface-overlay`, `--shadow-overlay`, …), rather than importing `styles/tokens.ts` or
// editing a stylesheet: this milestone depends on the API surface and the formatters, not on the
// design-token module, and a component's own CSS file is owned by no milestone. jsdom ignores the
// values, so no test depends on layout.

import { useEffect, useId, useRef, useState, type CSSProperties } from 'react'

import { explanationFor } from '../glossary/entries'
import type { ExplanationId } from '../glossary/model'

/** The three section headings, spelled once so the tests and the component cannot disagree. */
export const SECTION_HEADINGS = {
  what: 'What it is',
  highLow: 'What a high or low value suggests',
  caveat: 'What it does not tell you',
} as const

export interface ExplainProps {
  /** Which glossary entry to show. Total, so a typo is a compile error rather than a blank panel. */
  readonly id: ExplanationId
  /** Where the glossary link goes. Required on purpose — see decision 4 above. */
  readonly onGlossary: (id: ExplanationId) => void
}

const triggerStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  width: '1.25rem',
  height: '1.25rem',
  padding: 0,
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-pill)',
  background: 'transparent',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
  lineHeight: 1,
  cursor: 'pointer',
}

const panelStyle: CSSProperties = {
  position: 'absolute',
  top: 'calc(100% + var(--space-1))',
  left: 0,
  zIndex: 10,
  width: '22rem',
  maxWidth: '90vw',
  padding: 'var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-default)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-overlay)',
  boxShadow: 'var(--shadow-overlay)',
  color: 'var(--color-text-primary)',
  textAlign: 'left',
}

const titleStyle: CSSProperties = {
  marginBlockEnd: 'var(--space-2)',
  fontSize: 'var(--font-size-md)',
}

const sectionHeadingStyle: CSSProperties = {
  marginBlock: 'var(--space-3) 0',
  fontSize: 'var(--font-size-sm)',
  color: 'var(--color-text-secondary)',
}

const bodyStyle: CSSProperties = {
  marginBlock: 'var(--space-1) 0',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const listStyle: CSSProperties = {
  margin: 'var(--space-1) 0 0',
  paddingInlineStart: 'var(--space-4)',
}

const linkStyle: CSSProperties = {
  marginBlockStart: 'var(--space-3)',
  padding: 'var(--space-1) var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'transparent',
  color: 'var(--color-state-info)',
  fontSize: 'var(--font-size-sm)',
  cursor: 'pointer',
}

/**
 * A "?" button that opens the explanation for `id`.
 *
 * `open` is local state, so the component is self-contained and a call site needs no state of its
 * own. Opening moves focus into the panel, `Escape` closes it and returns focus to the trigger, and
 * a second click on the trigger closes it too.
 */
export function Explain({ id, onGlossary }: ExplainProps) {
  const entry = explanationFor(id)
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  // `useId` rather than a module counter: two popovers on one page must not share an id, and the
  // id must survive a server render and a hydration unchanged if either is ever added.
  const baseId = useId()
  const panelId = `${baseId}-panel`
  const titleId = `${baseId}-title`

  useEffect(() => {
    if (!open) return
    // Focus follows the reading: the panel is where the text is, so a keyboard user lands on it
    // rather than having to tab through the trigger again.
    panelRef.current?.focus()

    function onKeyDown(event: KeyboardEvent): void {
      if (event.key !== 'Escape') return
      setOpen(false)
      triggerRef.current?.focus()
    }

    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open])

  return (
    <div style={{ position: 'relative', display: 'inline-flex' }}>
      <button
        ref={triggerRef}
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        aria-label={`Explain ${entry.title}`}
        onClick={() => setOpen((wasOpen) => !wasOpen)}
        style={triggerStyle}
      >
        ?
      </button>
      {open && (
        <div
          id={panelId}
          ref={panelRef}
          tabIndex={-1}
          aria-labelledby={titleId}
          style={panelStyle}
        >
          <h3 id={titleId} style={titleStyle}>
            {entry.title}
          </h3>
          <h4 style={sectionHeadingStyle}>{SECTION_HEADINGS.what}</h4>
          <p style={bodyStyle}>{entry.what}</p>
          <h4 style={sectionHeadingStyle}>{SECTION_HEADINGS.highLow}</h4>
          <p style={bodyStyle}>{entry.highLow}</p>
          <h4 style={sectionHeadingStyle}>{SECTION_HEADINGS.caveat}</h4>
          <p style={bodyStyle}>{entry.caveat}</p>
          {entry.seeAlso !== undefined && entry.seeAlso.length > 0 && (
            <>
              <h4 style={sectionHeadingStyle}>See also</h4>
              <ul style={listStyle}>
                {entry.seeAlso.map((related) => (
                  <li key={related}>
                    <button type="button" onClick={() => onGlossary(related)}>
                      {explanationFor(related).title}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
          <button type="button" onClick={() => onGlossary(id)} style={linkStyle}>
            Open in glossary
          </button>
        </div>
      )}
    </div>
  )
}
