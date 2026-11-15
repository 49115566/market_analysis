// The glossary page, driven: 70 entries, seven families, one anchor each, and a link from a popover
// that finally lands on one.
//
// This file is the assertion milestone 7 exists for, and it is written against the page rather than
// against `entries.ts` because the content was already proved by `model.test.ts` — what is new here
// is that *the page renders all of it*, under the headings the popovers use, at addresses a
// fragment can reach.
//
// Four claims carry the weight, and each is a way this page could look right and be wrong:
//
//   1. **All 70 ids are rendered, in the flat map's own order.** Every `GLOSSARY_IDS` member is
//      resolved through `document.getElementById` (never `querySelector('#stat:cagr')` — a colon is
//      not valid in a CSS selector and would throw), and the entry sections' `data-glossary-id`
//      sequence equals `GLOSSARY_IDS` exactly. So an entry added to `entries.ts` and missed by the
//      page fails here, which is the plan's §6 "70 ids" check.
//   2. **Seven families, in `FAMILIES` order, holding the ids the flat map gives them.** Asserted two
//      ways: the flattened per-family filter equals `GLOSSARY_IDS`, and the family headings' text
//      sequence is `FAMILY_LABELS`' sequence — so a heading that stopped rendering fails by name.
//   3. **Each entry shows its title and all three prose sections, in `SECTION_HEADINGS`' words.**
//      Scoped with `within(section)` for representative ids, so the test cannot pass on a
//      neighbour's text, and the section headings are the *constants* — re-wording one in either
//      place fails here, which is what makes "the same words the popovers use" mechanical.
//   4. **The two framing sentences appear once, verbatim.** `getByText` (singular) is precisely the
//      proof: a caveat that merely *contains* the sentence among other words does not match a
//      whole-text query, so a second standalone rendering — or a retyped copy — is what breaks it.
//
// The last block is the cross-screen case the plan's §4.3 names: render the shell at a market route,
// open a "?", choose "Open in glossary", and land on the page at `#stat:cagr` with that entry
// focused. That is the case that fails if any tab is left passing milestone 6's documented no-op,
// and it is why the callback is threaded from `Shell` rather than defaulted per screen.
//
// Nothing here reaches the network: the page makes no request at all, and the cross-screen case stubs
// `fetch` from the committed fixtures exactly as `Shell.test.tsx` does.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'

import App from '../App'
import {
  FAMILIES,
  FAMILY_LABELS,
  FRAMING_HEADING,
  GLOSSARY_HEADING,
  GLOSSARY_INTRO,
  GlossaryPage,
  glossaryHref,
  glossaryIdsIn,
} from './GlossaryPage'
import { SECTION_HEADINGS } from '../components/Explain'
import { GLOSSARY_IDS, explanationFor } from '../glossary/entries'
import { FRAMING } from '../glossary/model'
import { navigate } from '../shell/router'
import type { MarketRow } from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import paceFixture from '../api/__fixtures__/pace_sp500.json'
import seriesFixture from '../api/__fixtures__/series_sp500.json'
import settingsFixture from '../api/__fixtures__/settings.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow

/** Every entry section, in DOM order. */
function entrySections(container: HTMLElement): HTMLElement[] {
  return [...container.querySelectorAll<HTMLElement>('[data-glossary-id]')]
}

/** The ids of the entry sections, in DOM order. */
function renderedIds(container: HTMLElement): string[] {
  return entrySections(container).map((section) => section.dataset.glossaryId ?? '')
}

/** One entry's section, resolved the way a fragment link resolves it. */
function sectionFor(id: string): HTMLElement {
  const element = document.getElementById(id)
  if (element === null) throw new Error(`no element at #${id}`)
  return element
}

describe('all 70 entries, grouped into their seven families', () => {
  it('renders one addressable section per id, in the flat map’s own order', () => {
    const { container } = render(<GlossaryPage />)

    expect(GLOSSARY_IDS).toHaveLength(70)
    expect(entrySections(container)).toHaveLength(70)
    expect(renderedIds(container)).toEqual([...GLOSSARY_IDS])

    // Every id is reachable by `getElementById`, which is how the hash and a `#<id>` link resolve
    // it. `querySelector('#stat:cagr')` would throw — a colon is not valid in a CSS selector.
    for (const id of GLOSSARY_IDS) {
      expect(document.getElementById(id), id).not.toBeNull()
    }
  })

  it('partitions the ids by family, in FAMILIES order, with nothing left out', () => {
    // The filter over the flat map is the whole reason the page needs no second list of entries: a
    // family that dropped an id or reordered one fails here without any count being written down.
    expect(FAMILIES.flatMap((family) => glossaryIdsIn(family))).toEqual([...GLOSSARY_IDS])
    expect(glossaryIdsIn('stat')).toHaveLength(18)
    expect(glossaryIdsIn('backtest')).toHaveLength(13)
    expect(glossaryIdsIn('control')).toHaveLength(11)
  })

  it('heads the seven families in FAMILIES order, under the page’s single h2', () => {
    const { container } = render(<GlossaryPage />)

    // The page's own heading is the main pane's **only** `h2`: `Shell.test.tsx` queries it
    // singularly, so a family heading at that level would fail there as a duplicate-heading bug.
    expect(within(container).getAllByRole('heading', { level: 2 })).toHaveLength(1)
    expect(within(container).getByRole('heading', { level: 2 })).toHaveTextContent(GLOSSARY_HEADING)

    // The `h3`s are the framing block's heading followed by one per family, in `FAMILIES` order.
    const familyHeadings = within(container)
      .getAllByRole('heading', { level: 3 })
      .slice(1)
      .map((heading) => heading.textContent)
    expect(familyHeadings).toEqual(FAMILIES.map((family) => FAMILY_LABELS[family]))
  })

  it('keeps the intro a single paragraph holding exactly GLOSSARY_INTRO', () => {
    // `Shell.test.tsx` matches this whole string; folding it into the framing block or lengthening it
    // would break that file rather than this one, which is why the shape is pinned here too.
    const { container } = render(<GlossaryPage />)
    const intro = within(container).getByText(GLOSSARY_INTRO)
    expect(intro.tagName).toBe('P')
    expect(intro.textContent).toBe(GLOSSARY_INTRO)
  })
})

describe('each entry carries its title and its three prose sections', () => {
  it('renders the title and all three sections, in the popovers’ own words', () => {
    render(<GlossaryPage />)

    // Two representative entries from different families, each asserted only inside its own section
    // so the check cannot pass on a neighbour's text.
    for (const id of ['stat:cagr', 'control:axis'] as const) {
      const entry = explanationFor(id)
      const section = within(sectionFor(id))

      expect(section.getByRole('heading', { level: 4 })).toHaveTextContent(entry.title)
      expect(
        section.getAllByRole('heading', { level: 5 }).map((heading) => heading.textContent),
      ).toEqual([
        SECTION_HEADINGS.what,
        SECTION_HEADINGS.highLow,
        SECTION_HEADINGS.caveat,
      ])
      expect(section.getByText(entry.what)).toBeInTheDocument()
      expect(section.getByText(entry.highLow)).toBeInTheDocument()
      expect(section.getByText(entry.caveat)).toBeInTheDocument()
    }
  })

  it('uses SECTION_HEADINGS for every entry, so the page and the “?” cannot disagree', () => {
    const { container } = render(<GlossaryPage />)
    const expected = [SECTION_HEADINGS.what, SECTION_HEADINGS.highLow, SECTION_HEADINGS.caveat]

    for (const section of entrySections(container)) {
      expect(
        within(section)
          .getAllByRole('heading', { level: 5 })
          .map((heading) => heading.textContent),
      ).toEqual(expected)
    }
  })

  it('addresses each section by its raw id, with no percent-encoding in the attribute', () => {
    // `glossaryHref` must not encode: `encodeURIComponent('stat:cagr')` is `stat%3Acagr`, which
    // would neither equal this attribute nor match `location.hash === '#stat:cagr'`.
    render(<GlossaryPage />)
    expect(sectionFor('stat:cagr')).toHaveAttribute('data-glossary-id', 'stat:cagr')
    expect(glossaryHref('stat:cagr')).toBe('/glossary#stat:cagr')
  })
})

describe('the framing is stated once, as the page’s own words', () => {
  it('prints each sentence as its own paragraph, once', () => {
    render(<GlossaryPage />)

    // Singular `getByText`: a second standalone rendering throws "found multiple elements". The 18
    // and 22 caveats that *contain* these sentences do not match a whole-text query, which is what
    // makes this an assertion about the page's framing rather than about a substring count.
    expect(screen.getByText(FRAMING.NOT_ADVICE).tagName).toBe('P')
    expect(screen.getByText(FRAMING.IN_SAMPLE).tagName).toBe('P')
    expect(screen.getByRole('heading', { level: 3, name: FRAMING_HEADING })).toBeInTheDocument()
  })
})

describe('a fragment lands on its entry', () => {
  it('focuses and marks the section a deep link names, still rendering all 70', () => {
    window.history.replaceState(null, '', glossaryHref('stat:cagr'))
    const { container } = render(<GlossaryPage />)

    expect(sectionFor('stat:cagr')).toHaveFocus()
    // "Scopes the page to that entry" means scroll-and-focus, not filtering: all 70 are still here.
    expect(entrySections(container)).toHaveLength(70)
  })

  it('lands on the entry when a popover navigates here from a market route', () => {
    // The real flow, at the router's own door: `navigate` pushes the state and dispatches `popstate`,
    // never `hashchange` — so a `hashchange`-only listener would leave the page unfocused here while
    // passing a hand-written `location.hash` assignment.
    window.history.replaceState(null, '', '/markets/sp500/overview')
    render(<GlossaryPage />)
    expect(sectionFor('stat:cagr')).not.toHaveFocus()

    act(() => {
      navigate(glossaryHref('stat:cagr'))
    })

    expect(window.location.pathname).toBe('/glossary')
    expect(window.location.hash).toBe('#stat:cagr')
    expect(sectionFor('stat:cagr')).toHaveFocus()
  })
})

/** A JSON `Response`, at module scope so the stub does not rebuild it on every call. */
function jsonResponse(body: unknown, status = 200): Promise<Response> {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  )
}

/**
 * The shell's stub, the shape `Shell.test.tsx` uses: every route the Statistics tab reads, served
 * from the committed fixtures. A tiny `SeriesResponse` stands in for the rail's sparkline requests,
 * so a test that clicks one "?" never has to parse 24 833 points.
 */
function stubApi(): void {
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    const url = String(input)

    if (url === '/api/markets') return jsonResponse({ markets: ROWS })
    if (/^\/api\/markets\/[^/?]+\/series/.test(url)) {
      return jsonResponse(
        url.includes('start=')
          ? {
              meta: {
                id: 'sp500',
                name: 'S&P 500',
                asset_class: 'equity',
                measure: 'price',
                currency: 'USD',
              },
              view: {},
              warnings: [],
              thresholds: null,
              dates: ['2025-11-10', '2026-05-10', '2026-11-10'],
              values: [100, 90, 120],
              basis: 'price',
              source_span: ['2025-11-10', '2026-11-10'],
            }
          : seriesFixture,
      )
    }
    if (/^\/api\/markets\/[^/?]+\/stats/.test(url)) return jsonResponse(statsFixture)
    if (/^\/api\/markets\/[^/?]+\/episodes/.test(url)) return jsonResponse(episodesFixture)
    if (/^\/api\/markets\/[^/?]+\/pace/.test(url)) return jsonResponse(paceFixture)
    if (url.startsWith('/api/settings')) return jsonResponse(settingsFixture)
    return jsonResponse({ detail: `no stub for ${url}` }, 404)
  })
}

describe('every screen reaches the page', () => {
  it('opens the entry a Statistics popover chose, through Shell’s own onGlossary', async () => {
    stubApi()
    window.history.replaceState(null, '', `/markets/${SP500.id}/statistics`)
    render(<App />)

    // A "?" on the statistics table, then its "Open in glossary" — the two clicks the plan's §4.1
    // acceptance walk makes by hand. If any tab were left passing milestone 6's no-op, this is the
    // case that goes nowhere. The budget is explicit because the whole shell paints 21 rail rows and
    // an eighteen-row table before the trigger exists.
    const trigger = await screen.findByRole(
      'button',
      { name: `Explain ${explanationFor('stat:cagr').title}` },
      { timeout: 15_000 },
    )
    fireEvent.click(trigger)
    fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))

    expect(window.location.pathname).toBe('/glossary')
    expect(window.location.hash).toBe('#stat:cagr')
    // And the page really is the destination: its heading is the main pane's, and the entry the
    // popover named is in the document and focused.
    expect(
      await screen.findByRole('heading', { level: 2, name: GLOSSARY_HEADING }, { timeout: 15_000 }),
    ).toBeInTheDocument()
    expect(sectionFor('stat:cagr')).toHaveFocus()
  }, 20_000)
})
