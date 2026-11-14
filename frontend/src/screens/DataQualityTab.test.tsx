// The Data & quality tab, driven — and the one tab of phase 7 whose test needs **no `fetch` stub at
// all**. It renders a `MarketRow` and asks the server for nothing: every fact it shows travelled in
// the `/api/markets` payload the shell already fetched (plan D6). That absence is the point of the
// file, so nothing here stubs the network; if the tab ever starts requesting, `fetch` is undefined
// and the failure says so.
//
// Four claims carry the weight, and each is a way this screen could look right and be wrong:
//
//   1. **The nine record facts render, in order, in their own units.** Asserted on the pure builder
//      (order, labels, formatting) *and* on the DOM, because a `<dl>` a render dropped a row from
//      would still pass a builder-only assertion. The refresh timestamp is the case to watch: it is a
//      microsecond instant, and `humanDate` renders it as an em-dash silently — so the test asserts
//      the time of day, which no day-only formatter can print.
//   2. **A never-ingested market is stated, not tabulated.** No fixture row has `health: null`, so
//      the state is constructed. It must say nothing has been ingested, show the registry's own
//      facts, keep its top-level flags, and render no row of em-dashes.
//   3. **The flags come from `market.flags` and nowhere else.** A constructed row whose
//      `health.flags` is empty while the top-level list holds a flag is the case that pins the single
//      list: a merge would show it twice, a `health.flags` read would drop it.
//   4. **Severity is graded, and an unknown flag is a warning with no `Explain`.** `long_gap` and
//      `price_only` must be distinguishable by severity alone, and a flag this build has never heard
//      of must not crash the render or point a popover at a glossary entry that does not exist.
//
// The gap caption gets its own case: `gap_count` and `worst_gap_days` are different measurements
// (`validate.py` says so), and the caption is the only thing stopping them being read as one fact.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'

import {
  DataQualityTab,
  FLAGS_LABEL,
  GAP_CAPTION,
  NEVER_LANDED_NOTE,
  NO_FLAGS_NOTE,
  RECORD_LABEL,
  REGISTRY_LABEL,
  UNEXPLAINED_NOTE,
  UNREPORTED_NOTE,
  flagRows,
  recordFacts,
  registryFacts,
} from './DataQualityTab'
import { NOT_STORED } from './OverviewTab'
import type { MarketRow, SeriesHealthRow } from '../api/types'
import marketsFixture from '../api/__fixtures__/markets.json'

afterEach(() => {
  cleanup()
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow
const NASDAQ = ROWS.find((row) => row.id === 'nasdaq_composite') as MarketRow
const TNX = ROWS.find((row) => row.id === 'tnx') as MarketRow

/** A fact's value by its key, so an assertion names the fact rather than a row index. */
function valueOf(facts: readonly { key: string; value: string }[], key: string): string {
  const fact = facts.find((candidate) => candidate.key === key)
  if (fact === undefined) throw new Error(`no fact called ${key}`)
  return fact.value
}

/** A fixture row with fields overridden, for the states no recorded row is in. */
function rowWith(overrides: Partial<MarketRow>): MarketRow {
  return { ...SP500, ...overrides }
}

/** A landed health row for a constructed market; `sp500`'s own, which is the recorded record. */
const SP500_HEALTH = SP500.health as SeriesHealthRow

/** Render the tab on its own: no route, no shell, no fetch. */
function renderTab(market: MarketRow = SP500) {
  const onGlossary = vi.fn()
  const utils = render(<DataQualityTab market={market} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

describe('the record facts', () => {
  it('carries every stored fact, in the order the panel prints them', () => {
    expect(recordFacts(SP500_HEALTH).map((fact) => fact.key)).toEqual([
      'source',
      'rows',
      'first',
      'last',
      'gap_count',
      'worst_gap_days',
      'basis',
      'measure',
      'currency',
      'last_refresh_at',
      'last_refresh_status',
    ])
  })

  it('renders the recorded sp500 record in its own units', () => {
    const facts = recordFacts(SP500_HEALTH)
    expect(valueOf(facts, 'source')).toBe('bundled')
    expect(valueOf(facts, 'rows')).toBe('24,833')
    expect(valueOf(facts, 'first')).toBe('30 Dec 1927')
    expect(valueOf(facts, 'last')).toBe('10 Nov 2026')
    expect(valueOf(facts, 'gap_count')).toBe('1')
    expect(valueOf(facts, 'worst_gap_days')).toBe('12 days')
    expect(valueOf(facts, 'basis')).toBe('price')
    expect(valueOf(facts, 'measure')).toBe('price')
    expect(valueOf(facts, 'currency')).toBe('USD')
    expect(valueOf(facts, 'last_refresh_status')).toBe('ok')
  })

  it('prints the refresh as an instant with its time of day, not as a silent em-dash', () => {
    // `humanDate` appends `T00:00:00Z` to this microsecond timestamp, which leaves it unparseable
    // and returns the em-dash — so a day-only assertion would pass on a broken tab. The time is the
    // assertion that fails when the wrong formatter is used.
    const value = valueOf(recordFacts(SP500_HEALTH), 'last_refresh_at')
    expect(value).toBe('12 Nov 2026, 17:13')
    expect(value).not.toBe('\u2014')
  })

  it('is the em-dash, and measured: false, for a field the payload did not report', () => {
    const sparse: SeriesHealthRow = {
      ...SP500_HEALTH,
      source: null,
      gap_count: null,
      worst_gap_days: null,
      last_refresh_at: null,
    }
    const facts = recordFacts(sparse)
    expect(valueOf(facts, 'source')).toBe('\u2014')
    expect(valueOf(facts, 'gap_count')).toBe('\u2014')
    // Never `0` and never `0 days`: an unreported gap count is not a measurement of no gaps.
    expect(valueOf(facts, 'gap_count')).not.toBe('0')
    expect(valueOf(facts, 'worst_gap_days')).not.toBe('0 days')
    expect(facts.filter((fact) => !fact.measured).map((fact) => fact.key)).toEqual([
      'source',
      'gap_count',
      'worst_gap_days',
      'last_refresh_at',
    ])
  })

  it('keeps a zero gap count as a measurement, which is not the same statement as unknown', () => {
    const facts = recordFacts(NASDAQ.health as SeriesHealthRow)
    expect(valueOf(facts, 'gap_count')).toBe('0')
    // The same series' worst span is a weekend: the two columns are not one fact, and this pair is
    // the fixture's own proof of it.
    expect(valueOf(facts, 'worst_gap_days')).toBe('7 days')
  })
})

describe('the tab', () => {
  it('renders the stored record and the two flags of the recorded sp500 row', () => {
    renderTab()

    const record = screen.getByLabelText(RECORD_LABEL)
    expect(within(record).getByText('24,833')).toBeInTheDocument()
    expect(within(record).getByText('bundled')).toBeInTheDocument()
    expect(within(record).getByText('10 Nov 2026')).toBeInTheDocument()

    const flags = screen.getByRole('table', { name: FLAGS_LABEL })
    expect(within(flags).getAllByRole('row')).toHaveLength(3) // one header, two flags
    expect(within(flags).getByText('Gap in the history')).toBeInTheDocument()
    expect(within(flags).getByText('Price only, no distributions')).toBeInTheDocument()
  })

  it('states the market it is describing and asks the server for nothing', () => {
    renderTab()
    expect(screen.getByRole('heading', { level: 2, name: 'S&P 500' })).toBeInTheDocument()
    // No stub is installed in this file, so a request would reject with `fetch is not defined` and
    // this assertion would be the least of the failures — the panel rendering at all is the proof.
    expect(screen.getByLabelText(RECORD_LABEL)).toBeInTheDocument()
  })

  it('grades each flag with its severity and gives it an Explain', () => {
    renderTab()
    const flags = screen.getByRole('table', { name: FLAGS_LABEL })

    const longGap = within(flags).getByText('Gap in the history').closest('tr') as HTMLElement
    const priceOnly = within(flags)
      .getByText('Price only, no distributions')
      .closest('tr') as HTMLElement

    // Two flags a reader must be able to tell apart, distinguished by the severity word itself.
    expect(within(longGap).getByText('warning')).toBeInTheDocument()
    expect(within(priceOnly).getByText('info')).toBeInTheDocument()
    expect(within(longGap).getByRole('button', { name: /^Explain / })).toBeInTheDocument()
    expect(within(priceOnly).getByRole('button', { name: /^Explain / })).toBeInTheDocument()
  })

  it('names the glossary entry its Explain opens, before it is opened', () => {
    renderTab()
    const flags = screen.getByRole('table', { name: FLAGS_LABEL })
    // The trigger's own accessible name is the entry's title, which is how a reader knows what the
    // "?" is about before opening it.
    expect(within(flags).getByRole('button', { name: 'Explain Gap in the history' })).toBeVisible()
  })

  it('hands the flag id back through the prop it was given', () => {
    const { onGlossary } = renderTab()

    // This is the only tab whose popovers are all `flag:` ids, so it is the family the other four
    // cannot cover. Milestone 7 replaced the documented no-op that used to sit here.
    expect(onGlossary).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Explain Gap in the history' }))
    fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledTimes(1)
    expect(onGlossary).toHaveBeenCalledWith('flag:long_gap')
  })

  it('shows a yield series in full, because this tab makes no request to refuse', () => {
    // Every other tab short-circuits a yield (D12). This one must not: `yield_series` is exactly the
    // fact the screen exists to state, and hiding it would hide the most informative row in the rail.
    renderTab(TNX)
    expect(screen.getByRole('heading', { level: 2, name: '10-Year Treasury Yield (context)' })).toBeVisible()
    expect(screen.getByLabelText(RECORD_LABEL)).toBeInTheDocument()
    expect(screen.getByRole('table', { name: FLAGS_LABEL })).toBeInTheDocument()
    expect(screen.getByText('A rate, not a price')).toBeInTheDocument()
  })
})

describe('a market that never landed', () => {
  const neverLanded = rowWith({
    id: 'probe',
    name: 'Probe Market',
    health: null,
    flags: ['unverified', 'all_sources_failed'],
    badge: null,
  })

  it('states that nothing was ingested instead of tabulating thirteen em-dashes', () => {
    renderTab(neverLanded)

    const status = screen.getByRole('status')
    expect(status).toHaveTextContent(NEVER_LANDED_NOTE)
    // The sentence is `Overview`'s, verbatim: one state, one story.
    expect(NEVER_LANDED_NOTE).toContain(NOT_STORED)

    // The stored-record panel does not exist at all — the failure R10 names is a `<dl>` of dashes
    // that reads as a record of an empty series rather than as an absence.
    expect(screen.queryByLabelText(RECORD_LABEL)).not.toBeInTheDocument()
    expect(screen.queryByText('Worst gap')).not.toBeInTheDocument()
    expect(screen.queryByText('Adjustment basis')).not.toBeInTheDocument()
  })

  it('still shows the registry facts that exist without a stored row', () => {
    renderTab(neverLanded)
    const registry = screen.getByLabelText(REGISTRY_LABEL)
    expect(within(registry).getByText('price')).toBeInTheDocument()
    expect(within(registry).getByText('USD')).toBeInTheDocument()
    expect(registryFacts(neverLanded).map((fact) => fact.key)).toEqual([
      'measure',
      'currency',
      'asset_class',
      'is_context',
      'min_years',
    ])
  })

  it('still shows its top-level flags, which is where unverified lives', () => {
    renderTab(neverLanded)
    const flags = screen.getByRole('table', { name: FLAGS_LABEL })
    expect(within(flags).getByText('Never verified')).toBeInTheDocument()
    expect(within(flags).getByText('No source answered')).toBeInTheDocument()
    expect(within(flags).getAllByRole('button', { name: /^Explain / })).toHaveLength(2)
  })
})

describe('the flag list', () => {
  it('reads `market.flags` and not `health.flags`', () => {
    // A merge would print this flag twice; a `health.flags` read would drop it entirely.
    const split = rowWith({ flags: ['long_gap'], health: { ...SP500_HEALTH, flags: [] } })
    const rows = flagRows(split)
    expect(rows.map((row) => row.flag)).toEqual(['long_gap'])

    renderTab(split)
    const flags = screen.getByRole('table', { name: FLAGS_LABEL })
    expect(within(flags).getAllByRole('row')).toHaveLength(2)
  })

  it('says so, rather than rendering an empty table, when a series carries no flag', () => {
    renderTab(rowWith({ flags: [] }))
    expect(screen.getByText(NO_FLAGS_NOTE)).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: FLAGS_LABEL })).not.toBeInTheDocument()
  })

  it('treats a flag from a later phase as a warning, with a humanised name and no Explain', () => {
    const drifted = rowWith({ flags: ['a_flag_from_a_later_phase'] })
    const rows = flagRows(drifted)
    expect(rows).toHaveLength(1)
    expect(rows[0].severity).toBe('warning')
    expect(rows[0].label).toBe('a flag from a later phase')
    // No id, because the glossary has no entry for it: a popover pointed at a missing entry would
    // render `undefined` prose.
    expect(rows[0].explainId).toBeNull()

    renderTab(drifted)
    const flags = screen.getByRole('table', { name: FLAGS_LABEL })
    expect(within(flags).getByText('a flag from a later phase')).toBeInTheDocument()
    expect(within(flags).getByText('warning')).toBeInTheDocument()
    expect(within(flags).getByText(UNEXPLAINED_NOTE)).toBeInTheDocument()
    expect(within(flags).queryByRole('button', { name: /^Explain / })).not.toBeInTheDocument()
  })
})

describe('the caption that keeps two columns apart', () => {
  it('says the gap count is cadence breaks and the worst gap is a calendar span', () => {
    renderTab()
    expect(screen.getByText(GAP_CAPTION)).toBeInTheDocument()
    // The two halves, asserted on the component's own sentence: swapping them is the mistake, and
    // it is a swap no other assertion in this file can see.
    expect(GAP_CAPTION).toContain('expected publication cadence')
    expect(GAP_CAPTION).toContain('widest calendar span')
    expect(GAP_CAPTION.indexOf('expected publication cadence')).toBeLessThan(
      GAP_CAPTION.indexOf('widest calendar span'),
    )
  })

  it('states no threshold, because the payload carries none', () => {
    // `long_gap`'s five-skipped-sessions rule is a backend module constant, and quoting a number
    // here would be inventing a rule this screen cannot see (plan R2).
    expect(GAP_CAPTION).not.toMatch(/\d/)
  })

  it('is absent for a market with no stored rows, where there are no gaps to describe', () => {
    renderTab(rowWith({ health: null, flags: [] }))
    expect(screen.queryByText(GAP_CAPTION)).not.toBeInTheDocument()
  })
})

describe('the unreported note', () => {
  it('appears only when a fact in the record is unknown', () => {
    renderTab()
    expect(screen.queryByText(UNREPORTED_NOTE)).not.toBeInTheDocument()

    cleanup()
    renderTab(rowWith({ health: { ...SP500_HEALTH, basis: null } }))
    expect(screen.getByText(UNREPORTED_NOTE)).toBeInTheDocument()
  })
})
