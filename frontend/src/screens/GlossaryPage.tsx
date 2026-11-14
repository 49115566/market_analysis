// The glossary page: one top-level route, outside the market-tab frame (plan D9), and the place
// every "?" popover's "Open in glossary" and every `seeAlso` cross-reference finally lands.
//
// Milestone 6 gave the page its place and its one sentence. This milestone gives it its content:
// all 70 entries, grouped into their seven families, each addressable at `#<id>` so a link from a
// popover lands on it. No prose is added here — `glossary/entries.ts` already holds every word, and
// this file only decides how it is read.
//
// Five decisions worth stating, because each is a way this page could look right and be wrong:
//
// 1. **The family groups come from the flat map's own order.** `buildGlossary` walks the seven
//    vocabularies in order (`KEYS`, `FLAGS`, `PACE_BANDS`, …), so filtering `GLOSSARY_IDS` by a
//    namespace prefix gives each family in the vocabulary's order with **no second list** to keep
//    in step. `FAMILIES` names the seven namespaces and `FAMILY_LABELS` gives each a heading, as a
//    total `Record` — the `TABS`/`TAB_LABELS`/`FLAG_SEVERITY` precedent, so a namespace without a
//    heading is a compile error rather than a silently unrendered family.
//
// 2. **The three section headings are `SECTION_HEADINGS`, imported from `components/Explain.tsx`.**
//    That import is what makes "the same words the “?” popovers use" mechanical instead of a
//    promise: re-wording one heading in either place fails the page's test.
//
// 3. **The two framing sentences appear once, as the page's framing.** `entries.ts` interpolates
//    `FRAMING.NOT_ADVICE` into 18 caveats and `FRAMING.IN_SAMPLE` into 22, so "once" cannot mean a
//    page-wide occurrence count — it means one standalone paragraph each, holding exactly the
//    constant. `getByText(FRAMING.NOT_ADVICE)` is the assertion that proves it, because a caveat
//    that contains the sentence among other words does not match a whole-text query.
//
// 4. **The hash is listened for on `popstate` *and* `hashchange`.** `router.ts`'s `navigate` writes
//    history and dispatches one `PopStateEvent` — never a `hashchange` — so a `hashchange`-only
//    listener would leave this page stale every time a popover sent it here. `popstate` covers
//    in-app navigation and a back button; `hashchange` covers a pasted or hand-edited fragment.
//
// 5. **`glossaryHref` is the one spelling of a fragment link.** `pageHref` has no hash parameter and
//    adding one would give `router.ts` a second job (milestone 6's module), so the page that owns its
//    own anchors exports the composition instead and `Shell` imports it rather than retyping a
//    `#`. The id is **not** percent-encoded: `encodeURIComponent('stat:cagr')` is `stat%3Acagr`,
//    which would not equal the raw `id` attribute and would break `location.hash === '#stat:cagr'`.
//
// What this page deliberately does not do: render `seeAlso` as links. 70 unique titles is a property
// `model.test.ts` relies on, and a link labelled with a *related* entry's title would make that
// title appear twice, so any whole-text assertion for an entry would fail on a duplicate match. The
// cross-references are already reachable — they are the buttons inside `Explain`'s panel, and they
// come here through the same `onGlossary` the "Open in glossary" button uses.
//
// The page renders all 70 entries, always, with no windowing: 70 entries of three paragraphs is a
// large DOM and that is correct for a page a reader arrives on deliberately. The hash focuses and
// marks one entry rather than filtering the rest away, because "scroll to the section" and "all 70
// are here" are both things the reader is promised.

import { useEffect, useState, type CSSProperties } from 'react'

import { SECTION_HEADINGS } from '../components/Explain'
import { GLOSSARY_IDS, explanationFor } from '../glossary/entries'
import { FRAMING, type ExplanationId } from '../glossary/model'
import { pageHref } from '../shell/router'

/** The page's heading, spelled once: the header link and the `h2` share this label. */
export const GLOSSARY_HEADING = 'Glossary'

/** What the page is for, in one sentence. Rendered as its own paragraph, verbatim. */
export const GLOSSARY_INTRO =
  'Every statistic, flag, band, control and backtest field this dashboard shows, explained in the same words the “?” popovers use — so a first-time reader can understand a screen unaided.'

/** The framing block's heading: the two sentences below it are about *every* entry. */
export const FRAMING_HEADING = 'How to read this page'

/**
 * The seven namespaces, in the order `buildGlossary` writes them.
 *
 * Each member is an `ExplanationId` prefix, so `glossaryIdsIn(family)` is a filter rather than a
 * second copy of the 70 ids. The order matches `entries.ts`'s commented blocks, which is the order
 * a reader of that file meets them in.
 */
export const FAMILIES = [
  'stat',
  'flag',
  'pace',
  'urgency',
  'input',
  'control',
  'backtest',
] as const

/** One glossary family's namespace prefix. */
export type Family = (typeof FAMILIES)[number]

/**
 * The seven family headings, spelled once.
 *
 * A total `Record` rather than an array parallel to `FAMILIES`: the compiler then refuses a family
 * added without a heading, and the page cannot render an unlabelled group.
 */
export const FAMILY_LABELS: Record<Family, string> = {
  stat: 'Statistics',
  flag: 'Data-quality flags',
  pace: 'Buy-pace bands',
  urgency: 'Sell-urgency bands',
  input: 'Rule inputs',
  control: 'Controls',
  backtest: 'Backtest summary fields',
}

/**
 * The one spelling of a link to an entry: `/glossary#<id>`.
 *
 * Exported from the page rather than from `router.ts` because the page is the authority on its own
 * anchors, and imported by `Shell` so no call site retypes the fragment. See decision 5 for why the
 * id is not encoded.
 */
export function glossaryHref(id: ExplanationId): string {
  return `${pageHref('glossary')}#${id}`
}

/**
 * Every id in the flat map that belongs to one family, in the vocabulary's own order.
 *
 * The filter is the whole reason this page needs no second list of entries: `GLOSSARY_IDS` is the
 * built map's key order, which `buildGlossary` writes vocabulary by vocabulary.
 */
export function glossaryIdsIn(family: Family): readonly ExplanationId[] {
  const prefix = `${family}:`
  return GLOSSARY_IDS.filter((id) => id.startsWith(prefix))
}

/** The current fragment, without its `#`. `''` when there is none. */
function readHash(): string {
  return window.location.hash.replace(/^#/, '')
}

/**
 * The current fragment, re-read on every navigation.
 *
 * Seeded from the location so a deep link (`/glossary#stat:cagr`) focuses its entry on the first
 * paint, and re-read on `popstate` **and** `hashchange` — see decision 4. The listener is removed on
 * unmount for the reason `useRoute`'s is: `StrictMode` mounts twice and a leaked listener would
 * re-render a dead component.
 */
function useHash(): string {
  const [hash, setHash] = useState<string>(readHash)

  useEffect(() => {
    function update(): void {
      setHash(readHash())
    }
    window.addEventListener('popstate', update)
    window.addEventListener('hashchange', update)
    return () => {
      window.removeEventListener('popstate', update)
      window.removeEventListener('hashchange', update)
    }
  }, [])

  return hash
}

export function GlossaryPage() {
  const hash = useHash()

  useEffect(() => {
    if (hash === '') return
    const element = document.getElementById(hash)
    if (element === null) return
    // Focus first: it is what makes "the link lands on that entry" true for a keyboard and a screen
    // reader, and it is the half a test can assert. `scrollIntoView` is guarded because jsdom does
    // not implement it — the suite must not have to stub a browser API to render this page.
    element.focus()
    if (typeof element.scrollIntoView === 'function') {
      element.scrollIntoView({ block: 'start' })
    }
  }, [hash])

  return (
    <section aria-labelledby="glossary-heading" style={pageStyle}>
      <h2 id="glossary-heading" style={headingStyle}>
        {GLOSSARY_HEADING}
      </h2>
      {/* One paragraph holding exactly `GLOSSARY_INTRO`: the shell's test matches it whole. */}
      <p style={introStyle}>{GLOSSARY_INTRO}</p>

      <section aria-labelledby="glossary-framing-heading" style={framingStyle}>
        <h3 id="glossary-framing-heading" style={familyHeadingStyle}>
          {FRAMING_HEADING}
        </h3>
        {/* Each sentence once, as its own paragraph — decision 3. */}
        <p style={framingBodyStyle}>{FRAMING.NOT_ADVICE}</p>
        <p style={framingBodyStyle}>{FRAMING.IN_SAMPLE}</p>
      </section>

      {FAMILIES.map((family) => (
        <section key={family} aria-labelledby={`glossary-${family}-heading`} style={familyStyle}>
          <h3 id={`glossary-${family}-heading`} style={familyHeadingStyle}>
            {FAMILY_LABELS[family]}
          </h3>
          {glossaryIdsIn(family).map((id) => (
            <EntrySection key={id} id={id} isActive={id === hash} />
          ))}
        </section>
      ))}
    </section>
  )
}

/**
 * One entry: its `#<id>` anchor, its title, and its three prose sections.
 *
 * `tabIndex={-1}` makes the section focusable by script without putting it in the tab order, which
 * is what lets the hash land on it. `data-glossary-id` is how the page's test counts entries
 * without parsing ids out of an `id` attribute.
 *
 * The heading levels start at `h4` because the page's own heading is the main pane's only `h2` — a
 * second one fails `Shell.test.tsx`'s singular `getByRole('heading', { level: 2 })` and reads like a
 * duplicate-heading bug rather than like an unscoped query.
 */
function EntrySection({ id, isActive }: { readonly id: ExplanationId; readonly isActive: boolean }) {
  const entry = explanationFor(id)
  return (
    <section
      id={id}
      tabIndex={-1}
      aria-labelledby={`${id}-title`}
      data-glossary-id={id}
      style={isActive ? activeEntryStyle : entryStyle}
    >
      <h4 id={`${id}-title`} style={entryTitleStyle}>
        {entry.title}
      </h4>
      <h5 style={sectionHeadingStyle}>{SECTION_HEADINGS.what}</h5>
      <p style={bodyStyle}>{entry.what}</p>
      <h5 style={sectionHeadingStyle}>{SECTION_HEADINGS.highLow}</h5>
      <p style={bodyStyle}>{entry.highLow}</p>
      <h5 style={sectionHeadingStyle}>{SECTION_HEADINGS.caveat}</h5>
      <p style={bodyStyle}>{entry.caveat}</p>
    </section>
  )
}

const pageStyle: CSSProperties = {
  maxWidth: '64rem',
}

const headingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-lg)',
  letterSpacing: 'var(--font-tracking-tight)',
}

const introStyle: CSSProperties = {
  marginBlockStart: 'var(--space-2)',
  marginBlockEnd: 0,
  color: 'var(--color-text-secondary)',
}

const framingStyle: CSSProperties = {
  marginBlockStart: 'var(--space-4)',
  padding: 'var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-raised)',
}

const framingBodyStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const familyStyle: CSSProperties = {
  marginBlockStart: 'var(--space-5)',
}

const familyHeadingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-md)',
}

const entryStyle: CSSProperties = {
  marginBlockStart: 'var(--space-4)',
  paddingBlockStart: 'var(--space-2)',
  borderBlockStart: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  outlineOffset: 'var(--space-1)',
}

// The entry a fragment points at. Marked by a border colour *and* an outline (which focus also
// draws), never by colour alone — the same "not colour alone" rule `TabStrip` follows.
const activeEntryStyle: CSSProperties = {
  ...entryStyle,
  borderInlineStart: 'var(--border-width-thick) solid var(--color-state-info)',
  paddingInlineStart: 'var(--space-3)',
}

const entryTitleStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-sm)',
}

const sectionHeadingStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  fontSize: 'var(--font-size-xs)',
  color: 'var(--color-text-secondary)',
}

const bodyStyle: CSSProperties = {
  marginBlock: 'var(--space-1) 0',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}
