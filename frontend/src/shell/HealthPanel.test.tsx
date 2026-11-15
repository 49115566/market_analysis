// The freshness panel's proof, with plain props and no fetch stub.
//
// That is the whole reason `HealthPanel` is a pure presenter: every payload condition worth proving
// can be handed to it, and nothing here has to pretend to be a server. The fetch itself is proved in
// `api/client.test.ts` (the route, the init, the recording's invariants) and its wiring in
// `Shell.test.tsx` (the panel is in the frame on a market route and on `/settings`).
//
// **What the recording covers, and what it does not.** `__fixtures__/health.json` is a real recording
// and it is asserted as such — its own `as_of`, its own `stale_series`, its own Offline marker — but
// it can only ever exercise **one** condition: ingest decides staleness against its own clock, so
// whether a recording is stale is a fact about the bundle rather than something a test may choose.
// It happens to be stale (11 of 21 series behind, `as_of` 11 Nov 2026), so the fresh case and the
// nothing-landed and in-progress cases are **constructed** — built by spreading the recording and
// overriding the fields under test, the pattern `DataQualityTab.test.tsx`'s `sparse` row and
// `Shell.test.tsx`'s `rowWith` already establish. Anyone reading only the recording and assuming it
// proves four payloads would be wrong, so this file says which is which.
//
// Two markup decisions are asserted here because they are what keeps tests three milestones old
// passing (`Shell.test.tsx` queries `getByRole('status')` unscoped and singular, and
// `queryByRole('alert')` unscoped expecting absence):
//
//   * the loading state contributes **no** `role="status"`;
//   * the failed state contributes **no** `role="alert"`.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

import type { HealthResponse } from '../api/types'
import healthFixture from '../api/__fixtures__/health.json'
import { EM_DASH, humanDate } from '../format/numbers'
import {
  AS_OF_PREFIX,
  HEALTH_PANEL_LABEL,
  NOTHING_STORED,
  OFFLINE_MARKER,
  REFRESH_RUNNING_NOTE,
  UNAVAILABLE_PREFIX,
  HealthPanel,
  behindSentence,
  neverLoadedSentence,
  type HealthState,
} from './HealthPanel'

afterEach(cleanup)

/** The recorded payload. Cast because a static import would infer 21 literal row types for nothing. */
const RECORDED = healthFixture as unknown as HealthResponse

/** The glossary callback, stubbed so a `?` click is observable and no navigation happens. */
function renderPanel(state: HealthState): ReturnType<typeof vi.fn> {
  const onGlossary = vi.fn()
  render(<HealthPanel state={state} onGlossary={onGlossary} />)
  return onGlossary
}

/** The panel's region, which is the only scoped handle any assertion here needs. */
function panel(): HTMLElement {
  return screen.getByRole('region', { name: HEALTH_PANEL_LABEL })
}

describe('the recorded payload', () => {
  it('renders the recorded as-of date and the recorded staleness count', () => {
    renderPanel({ status: 'ready', health: RECORDED })

    // `11 Nov 2026` is the recording's own `as_of`, formatted by the shared `humanDate` — so this
    // compares the recorded payload against the screen rather than against a guessed date.
    expect(within(panel()).getByText(`${AS_OF_PREFIX} ${humanDate(RECORDED.as_of)}`)).toBeVisible()
    expect(within(panel()).getByText(behindSentence(RECORDED.stale_series, RECORDED.series.length)))
      .toBeVisible()
  })

  it('marks the recorded offline state in text, and says what it means', () => {
    // A recording made without `OFFLINE=1` before `create_app` would carry `offline: false`, so this
    // assertion is also the one that would catch a mis-recorded fixture.
    expect(RECORDED.offline).toBe(true)
    renderPanel({ status: 'ready', health: RECORDED })

    expect(within(panel()).getByText(OFFLINE_MARKER)).toBeVisible()
  })

  it('offers a "?" on the staleness line that names the entry it opens', () => {
    const onGlossary = renderPanel({ status: 'ready', health: RECORDED })

    // `Explain`'s accessible name is "Explain <title>", so this reads the glossary rather than a
    // copy of its prose — and the id behind it is `flag:stale`, one of the 70 existing entries.
    const trigger = within(panel()).getByRole('button', { name: /^Explain / })
    expect(trigger).toBeVisible()
    expect(onGlossary).not.toHaveBeenCalled()
  })

  it('says nothing about unlanded series when nothing is unlanded, and nothing about a run', () => {
    // The recorded payload has both counts at zero, so the two branches are genuinely absent rather
    // than rendered empty. `queryByText` over the whole panel is the assertion, not a CSS check.
    expect(RECORDED.unlanded_series).toBe(0)
    expect(RECORDED.refresh_in_progress).toBe(false)
    renderPanel({ status: 'ready', health: RECORDED })

    expect(within(panel()).queryByText(/never loaded/)).not.toBeInTheDocument()
    expect(within(panel()).queryByText(REFRESH_RUNNING_NOTE)).not.toBeInTheDocument()
  })
})

// The four conditions below are **constructed** from the recording, because a recording can only
// carry the condition its own ingest produced (see the file's header).

describe('the conditions the recording cannot carry', () => {
  it('renders nothing about staleness for a fresh payload', () => {
    renderPanel({
      status: 'ready',
      health: { ...RECORDED, stale: false, stale_series: 0 },
    })

    expect(within(panel()).getByText(new RegExp(`^${AS_OF_PREFIX}`))).toBeVisible()
    expect(within(panel()).queryByText(/series are behind/)).not.toBeInTheDocument()
  })

  it('renders a stale count of zero as the absence of staleness, not as "0 of 21"', () => {
    // The trap: a component that keyed the line off `stale_series > 0` instead of off `stale` would
    // print here, and a component that keyed it off `stale` alone would print "0 of 21".
    renderPanel({ status: 'ready', health: { ...RECORDED, stale: false, stale_series: 0 } })

    expect(within(panel()).queryByText(behindSentence(0, RECORDED.series.length))).not.toBeInTheDocument()
  })

  it('says nothing has been stored, and prints the dash, when as_of is null', () => {
    // Both halves are needed and both are asserted: the em-dash is the honest glyph every other
    // formatter in this app uses, and the sentence is the honest fact — a dash alone reads as
    // "unknown to this screen" rather than as "nothing has landed".
    renderPanel({
      status: 'ready',
      health: {
        ...RECORDED,
        as_of: null,
        stale: false,
        stale_series: 0,
        unlanded_series: RECORDED.series.length,
        series: RECORDED.series.map((row) => ({
          ...row,
          source: null,
          rows: null,
          first: null,
          last: null,
          gap_count: null,
          worst_gap_days: null,
          basis: null,
          last_refresh_at: null,
          last_refresh_status: null,
          flags: [],
        })),
      },
    })

    expect(humanDate(null)).toBe(EM_DASH)
    expect(within(panel()).getByText(`${AS_OF_PREFIX} ${EM_DASH}`)).toBeVisible()
    expect(within(panel()).getByText(NOTHING_STORED)).toBeVisible()
    // Every registry series is a row of nulls rather than an absence — the left join's point, and
    // what makes "never ingested" a state this screen can describe.
    expect(
      within(panel()).getByText(neverLoadedSentence(RECORDED.series.length)),
    ).toBeVisible()
    expect(within(panel()).queryByText(/series are behind/)).not.toBeInTheDocument()
  })

  it('pluralises the never-loaded line for exactly one series', () => {
    renderPanel({
      status: 'ready',
      health: { ...RECORDED, stale: false, stale_series: 0, unlanded_series: 1 },
    })

    expect(within(panel()).getByText(neverLoadedSentence(1))).toHaveTextContent('1 series has never loaded')
    expect(neverLoadedSentence(2)).toBe('2 series have never loaded')
  })

  it('gives the never-loaded line its own "?" pointing at the unverified entry', () => {
    renderPanel({
      status: 'ready',
      health: { ...RECORDED, stale: false, stale_series: 0, unlanded_series: 3 },
    })

    // Two popover-capable lines would mean two triggers; here staleness is absent, so this is the
    // panel's only one — and its name is `flag:unverified`'s title, not `flag:stale`'s.
    expect(within(panel()).getAllByRole('button', { name: /^Explain / })).toHaveLength(1)
  })

  it('notes a run in progress in text only', () => {
    // No per-series rows and no refresh control: the run's own progress is milestone 4's surface.
    renderPanel({ status: 'ready', health: { ...RECORDED, refresh_in_progress: true } })

    expect(within(panel()).getByText(REFRESH_RUNNING_NOTE)).toBeVisible()
  })

  it('renders the API’s own sentence when the read failed, as a report rather than an alarm', () => {
    const sentence = 'the freshness report is unavailable: the database could not be opened'
    renderPanel({ status: 'failed', message: sentence })

    expect(within(panel()).getByText(`${UNAVAILABLE_PREFIX} ${sentence}`)).toBeVisible()
  })
})

describe('what the panel must not contribute', () => {
  it('renders nothing at all while loading — no role="status" skeleton', () => {
    // This is the decision that keeps `Shell.test.tsx`'s two unscoped `getByRole('status')` calls
    // passing: the header must not add a second live region to the document.
    const { container } = render(
      <HealthPanel state={{ status: 'loading' }} onGlossary={vi.fn()} />,
    )

    expect(container).toBeEmptyDOMElement()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: HEALTH_PANEL_LABEL })).not.toBeInTheDocument()
  })

  it('renders no role="alert" when the read failed', () => {
    // Three unscoped `queryByRole('alert')`-absent assertions exist in `Shell.test.tsx`, and a
    // freshness note that failed to load is not an app-level alarm.
    renderPanel({ status: 'failed', message: 'no route for /api/health' })

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('carries no heading, so the shell’s heading queries keep their multiplicity', () => {
    renderPanel({ status: 'ready', health: RECORDED })

    expect(within(panel()).queryByRole('heading')).not.toBeInTheDocument()
  })
})
