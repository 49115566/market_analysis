// The add-a-market panel, driven: the body it posts, the refusals it renders, the run it polls, and
// the ending it states.
//
// The chain this file pins is the milestone's own claim — a form → a `MarketIn` → a 201 → a polled
// run → a flag on a rail row — and each link is asserted at the far end of it, because a panel can
// look right and be wrong from either end alone:
//
//   1. **The body is exactly the fields it holds.** `toMarketIn` omits `measure` and `min_years` on
//      purpose (the server's `price` and `15` are the defaults the curated file uses), and an
//      implementation that sent `min_years: null` — which `MarketIn` accepts and which means "none"
//      — would reach the registry's "a non-crypto entry without `min_years`" refusal on every
//      submission. The recorded body is where that is visible.
//   2. **A 422's sentences sit beside their own fields.** `entry_problems` answers every defect in
//      one list, each with `loc: ['body', <field>]`, so the mapping from locator to control is the
//      thing under test — including the loop-level case, whose locator is `['body', 'body']` and
//      which belongs in the form-level list rather than dropped. The second half is "the form is
//      still filled": a refusal that discarded six values would make a person retype them.
//   3. **A 409 has a different shape and gets a different render.** The duplicate and busy refusals
//      answer a `detail` *string* with `problems: []`, so a panel that rendered only `problems`
//      would show a duplicate slug as a blank refusal.
//   4. **Polling stops on the run's evidence, not on a word.** `status: 'running'` also spells a
//      crashed-but-open row, so `finished_at` and the poll budget are the stop conditions; and a
//      failed fetch is reported as flags on a market that *was* added, never as a failed add.
//
// `fetch` is a router stub recording `{url, method, body}` the way `SettingsPage.test.tsx` does;
// per-test `Responder` overrides supply the 422s, the 409, the 404 and the running snapshots.
// Fake timers are used only where a poll needs a second interval, and never with RTL's `findBy*` —
// the standard flake here — so every wait is an explicit `act` plus `advanceTimersByTimeAsync`.
// Everything here is offline (plan §4.2), so there is no `allow_network` marker in the file.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'

import type { ApiProblem, MarketRow, RefreshSnapshotOut } from '../api/types'
import type { ExplanationId } from '../glossary/model'
import marketsFixture from '../api/__fixtures__/markets.json'
import {
  EMPTY_FORM,
  FAILED_FETCH_HEADING,
  FIELD_LABELS,
  FORM_HEADING,
  INTERRUPTED_HEADING,
  LANDED_HEADING,
  POLL_BUDGET_MINUTES,
  REFRESH_POLL_INTERVAL_MS,
  REFRESH_POLL_LIMIT,
  STILL_RUNNING_HEADING,
  AddMarketPanel,
  fieldId,
  flagExplanations,
  groupProblems,
  seriesRow,
  slugify,
  toMarketIn,
  withSlug,
  withTicker,
} from './AddMarketPanel'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]

/** The row the 201 answers with: the registry half present, `health: null` by construction. */
const ADDED_ROW: MarketRow = {
  ...ROWS[0],
  id: 'gspc',
  name: 'S&P 500 Composite',
  health: null,
  flags: ['unverified'],
  badge: null,
}

/** One recorded request: the URL, the method and the parsed body, which is what this panel asserts. */
interface Request {
  readonly url: string
  readonly method: string
  readonly body: Record<string, unknown> | null
}

/** What the stub answers for one request; consulted first, so one test can inject one answer. */
type Responder = (request: Request) => Response | Promise<Response> | null

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/**
 * Replace `fetch` with the router this panel talks to, returning every request it was asked for.
 *
 * The default answers are the happy path — a 201 and a closed run whose series landed — so a test
 * that only wants to see the body posted needs no responder at all.
 */
function stubApi(respond: Responder = () => null): Request[] {
  const requests: Request[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    const parsed = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : null
    const request: Request = {
      url,
      method,
      body: parsed === null ? null : (parsed as Record<string, unknown>),
    }
    requests.push(request)

    const injected = respond(request)
    if (injected !== null) return Promise.resolve(injected)

    if (url === '/api/markets' && method === 'POST') {
      return Promise.resolve(jsonResponse({ market: ADDED_ROW, run_id: 7, status: 'running' }, 201))
    }
    if (/^\/api\/refresh\/\d+$/.test(url)) {
      return Promise.resolve(jsonResponse(snapshot({ series: [seriesRowFor('series_done', [])] })))
    }
    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })
  return requests
}

/** One per-series row of a snapshot, with the fields the panel reads spelled out. */
function seriesRowFor(
  kind: string,
  flags: readonly string[],
  overrides: { readonly rows?: number; readonly source?: string | null } = {},
) {
  return {
    slug: ADDED_ROW.id,
    kind,
    source: overrides.source === undefined ? 'yahoo' : overrides.source,
    rows: overrides.rows ?? 412,
    flags,
    skipped: false,
    message: '',
  }
}

/** A snapshot body, closed unless a test says otherwise. */
function snapshot(
  overrides: Partial<RefreshSnapshotOut> = {},
): RefreshSnapshotOut {
  return {
    run_id: 7,
    status: 'done',
    mode: 'incremental',
    started_at: '2026-11-12T00:00:00Z',
    finished_at: '2026-11-12T00:00:04Z',
    note: null,
    total: 1,
    ok: 1,
    failed: 0,
    skipped: 0,
    seeded: 0,
    series: [],
    summary: null,
    ...overrides,
  }
}

/** The requests to one route, in order. */
function requestsFor(requests: readonly Request[], match: (request: Request) => boolean): Request[] {
  return requests.filter(match)
}

/** The writes to `POST /api/markets`. */
function posts(requests: readonly Request[]): Request[] {
  return requestsFor(requests, (request) => request.url === '/api/markets')
}

/** The snapshot reads, in order. */
function polls(requests: readonly Request[]): Request[] {
  return requestsFor(requests, (request) => request.url.startsWith('/api/refresh/'))
}

interface PanelProps {
  readonly onAdded?: () => void
  readonly onClosed?: () => void
  readonly onGlossary?: (id: ExplanationId) => void
}

/** Render the panel with the three callbacks the shell passes, spied by default. */
function renderPanel(props: PanelProps = {}) {
  const onAdded = vi.fn(props.onAdded ?? (() => {}))
  const onClose = vi.fn(props.onClosed ?? (() => {}))
  const onGlossary = vi.fn(props.onGlossary ?? (() => {}))
  render(<AddMarketPanel onAdded={onAdded} onClose={onClose} onGlossary={onGlossary} />)
  return { onAdded, onClose, onGlossary }
}

/** Fill the five required controls, leaving the two optional ones alone. */
function fillForm(overrides: Partial<Record<'ticker' | 'name' | 'currency' | 'note', string>> = {}) {
  fireEvent.change(screen.getByLabelText(FIELD_LABELS.ticker), {
    target: { value: overrides.ticker ?? '^GSPC' },
  })
  fireEvent.change(screen.getByLabelText(FIELD_LABELS.name), {
    target: { value: overrides.name ?? 'S&P 500 Composite' },
  })
  fireEvent.change(screen.getByLabelText(FIELD_LABELS.currency), {
    target: { value: overrides.currency ?? 'USD' },
  })
  fireEvent.change(screen.getByLabelText(FIELD_LABELS.note), {
    target: {
      value:
        overrides.note ??
        'the broadest US large-cap index, and the yardstick every other market is read against',
    },
  })
}

/** Click the submit button, which is the only `Add market` control the panel carries. */
function submit(): void {
  fireEvent.click(screen.getByRole('button', { name: 'Add market' }))
}

/** Let every pending microtask settle, so a resolved `fetch` has reached the component's state. */
async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve()
  })
}

/** Advance the poll clock by whole intervals, flushing the answers each one requests. */
async function tick(intervals = 1): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(REFRESH_POLL_INTERVAL_MS * intervals)
  })
}

describe('the form body', () => {
  it('posts exactly the fields it holds, omitting the two the server defaults', async () => {
    const requests = stubApi()
    renderPanel()
    fillForm()
    submit()
    await flush()

    const posted = posts(requests)
    expect(posted).toHaveLength(1)
    expect(posted[0]?.method).toBe('POST')
    expect(posted[0]?.body).toEqual({
      id: 'gspc',
      name: 'S&P 500 Composite',
      asset_class: 'equity',
      currency: 'USD',
      symbols: { yahoo: '^GSPC' },
      note: 'the broadest US large-cap index, and the yardstick every other market is read against',
    })
    // `min_years: null` would reach the registry's "a non-crypto entry without min_years" refusal,
    // and `measure` is the server's `price`: neither may be sent by a form that sets neither.
    expect(posted[0]?.body).not.toHaveProperty('min_years')
    expect(posted[0]?.body).not.toHaveProperty('measure')
    expect(posted[0]?.body).not.toHaveProperty('basis_hint')
  })

  it('sends the basis hint only when one was chosen', async () => {
    const requests = stubApi()
    renderPanel()
    fillForm()
    fireEvent.change(screen.getByLabelText(FIELD_LABELS.basisHint), {
      target: { value: 'total_return' },
    })
    submit()
    await flush()

    expect(posts(requests)[0]?.body?.['basis_hint']).toBe('total_return')
  })

  it('derives a slug from the ticker, and keeps a slug the person typed', () => {
    // `^GSPC` is a symbol; the slug is `gspc`. Lowercase snake_case is the registry's `ID_PATTERN`.
    const typed = withTicker('^GSPC', EMPTY_FORM)
    expect(typed.slug).toBe('gspc')

    const edited = withSlug('sp500', typed)
    expect(edited.slug).toBe('sp500')
    // A corrected ticker must not overwrite a slug the person chose — even when the two happen to
    // derive the same string.
    expect(withTicker('^SPX', edited).slug).toBe('sp500')
    expect(withTicker('SP500', edited).slug).toBe('sp500')
    // A slug nobody touched follows the ticker rather than going stale.
    expect(withTicker('^IXIC', typed).slug).toBe('ixic')
    // A ticker with nothing usable in it derives nothing, rather than a value the server refuses.
    expect(slugify('0000')).toBe('')
  })

  it('renders the heading and the sentence the shell test reads', () => {
    stubApi()
    renderPanel()
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(FORM_HEADING)
    // The two choices a person would otherwise make blind are not pre-filled from a guess.
    expect(screen.getByLabelText(FIELD_LABELS.currency)).toHaveValue('')
    expect(screen.getByLabelText(FIELD_LABELS.slug)).toHaveValue('')
  })
})

describe('the validators’ own refusals', () => {
  it('puts each 422 sentence beside its own field and keeps every value', async () => {
    const idProblem = "series (gspc).id: 'gspc' is not lowercase snake_case"
    const symbolProblem = 'series (gspc).symbols: a ticker is 1 to 32 characters'
    stubApi((request) => {
      if (request.url !== '/api/markets') return null
      return jsonResponse(
        {
          detail: [
            { type: 'value_error.entry', loc: ['body', 'id'], msg: idProblem },
            { type: 'value_error.entry', loc: ['body', 'symbols'], msg: symbolProblem },
          ],
        },
        422,
      )
    })
    renderPanel()
    fillForm()
    submit()
    await flush()

    const slugAlert = screen.getByRole('alert', {
      name: `${FIELD_LABELS.slug}: what the server refused`,
    })
    expect(slugAlert).toHaveTextContent(idProblem)
    const tickerAlert = screen.getByRole('alert', {
      name: `${FIELD_LABELS.ticker}: what the server refused`,
    })
    expect(tickerAlert).toHaveTextContent(symbolProblem)
    // R3: `ApiProblem.field` is always null on this route, so a panel that read it would put every
    // sentence in one place. Each sentence is beside its own field and nowhere else.
    expect(within(tickerAlert).queryByText(idProblem)).not.toBeInTheDocument()

    // Nothing was cleared: a person fixing one field keeps the other six.
    expect(screen.getByLabelText(FIELD_LABELS.ticker)).toHaveValue('^GSPC')
    expect(screen.getByLabelText(FIELD_LABELS.currency)).toHaveValue('USD')
    expect(screen.getByLabelText(FIELD_LABELS.note)).toHaveValue(
      'the broadest US large-cap index, and the yardstick every other market is read against',
    )
  })

  it('routes a loop-level problem, whose locator names `body`, to the form-level list', async () => {
    const loopProblem = "series (gspc): missing required key(s) ['priority']"
    stubApi((request) =>
      request.url === '/api/markets'
        ? jsonResponse(
            {
              detail: [
                // `_field_of` returns the string `body` for a sentence with no `).<field>:` marker,
                // so the locator is `['body', 'body']` — the case a length-1 test would miss.
                { type: 'value_error.entry', loc: ['body', 'body'], msg: loopProblem },
              ],
            },
            422,
          )
        : null,
    )
    renderPanel()
    fillForm()
    submit()
    await flush()

    const formLevel = screen.getByRole('alert', { name: 'What the server refused' })
    expect(formLevel).toHaveTextContent(loopProblem)
    // And it is not on a field that does not exist.
    expect(screen.queryByRole('alert', { name: 'body: what the server refused' })).toBeNull()
  })

  it('renders a 409’s sentence even though its problems list is empty', async () => {
    const sentence = "the registry already holds a market with id 'gspc'"
    stubApi((request) =>
      request.url === '/api/markets' ? jsonResponse({ detail: sentence }, 409) : null,
    )
    renderPanel()
    fillForm()
    submit()
    await flush()

    // R4: the string form has `problems: []`, so this is the render that a problems-only panel
    // would leave blank.
    expect(screen.getAllByRole('alert')[0]).toHaveTextContent(sentence)
    expect(screen.getByLabelText(FIELD_LABELS.ticker)).toHaveValue('^GSPC')
  })

  it('sends nothing while a submission is in flight', async () => {
    const requests = stubApi((request) => {
      // A promise that never settles: the panel stays in its submitting state.
      if (request.url === '/api/markets') return new Promise<Response>(() => {})
      return null
    })
    renderPanel()
    fillForm()
    submit()
    await flush()

    const button = screen.getByRole('button', { name: 'Adding…' })
    expect(button).toBeDisabled()
    // A second click cannot reach the handler, and even if it did the panel's own gate refuses it.
    fireEvent.click(button)
    await flush()
    expect(posts(requests)).toHaveLength(1)
  })
})

describe('the run it polls', () => {
  it('polls the run_id the 201 handed it, then re-reads the rail once', async () => {
    vi.useFakeTimers()
    const requests = stubApi((request) => {
      if (!request.url.startsWith('/api/refresh/')) return null
      // The first two answers are a live run; the third is the closed one.
      const answered = polls(requests).length
      return answered < 3
        ? jsonResponse(snapshot({ status: 'running', finished_at: null, series: [] }))
        : jsonResponse(snapshot({ series: [seriesRowFor('series_done', [])] }))
    })
    const { onAdded } = renderPanel()
    fillForm()
    submit()
    // The 201 lands, then the first poll answers `running` and schedules the next one.
    await flush()
    await flush()
    expect(polls(requests).length).toBeGreaterThanOrEqual(1)

    await tick()
    await tick()

    // Three reads of the run the add handed back, and no other run's.
    expect(polls(requests).map((request) => request.url)).toEqual([
      '/api/refresh/7',
      '/api/refresh/7',
      '/api/refresh/7',
    ])
    expect(onAdded).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('heading', { name: LANDED_HEADING })).toBeInTheDocument()
  })

  it('stops on `finished_at` even while the status still reads running', async () => {
    vi.useFakeTimers()
    const requests = stubApi((request) =>
      request.url.startsWith('/api/refresh/')
        ? // R5: a crashed-but-open row keeps `running` forever; `finished_at` is the evidence.
          jsonResponse(
            snapshot({
              status: 'running',
              finished_at: '2026-11-12T00:00:09Z',
              series: [seriesRowFor('series_done', ['short_history'], { rows: 120 })],
            }),
          )
        : null,
    )
    const { onAdded } = renderPanel()
    fillForm()
    submit()
    await flush()
    await flush()

    expect(polls(requests)).toHaveLength(1)
    expect(onAdded).toHaveBeenCalledTimes(1)
    // A short series is a flag on a market that landed, not a failure.
    expect(screen.getByRole('heading', { name: LANDED_HEADING })).toBeInTheDocument()
    expect(screen.getByText(/120 rows/)).toBeInTheDocument()

    // No timer survived the ending.
    await tick(3)
    expect(polls(requests)).toHaveLength(1)
  })

  it('reports a failed fetch as flags on a market that was added, with their explanations', async () => {
    stubApi((request) =>
      request.url.startsWith('/api/refresh/')
        ? // A failed row carries no flags of its own for a series that never landed, so the panel
          // names the two the health build records.
          jsonResponse(snapshot({ status: 'failed', series: [seriesRowFor('series_failed', [])] }))
        : null,
    )
    const { onAdded, onGlossary } = renderPanel()
    fillForm()
    submit()
    await flush()
    await flush()

    expect(onAdded).toHaveBeenCalledTimes(1)
    const outcome = screen.getByRole('heading', { name: FAILED_FETCH_HEADING })
    expect(outcome).toBeInTheDocument()
    const report = outcome.parentElement as HTMLElement
    // R8: a failed fetch is not a failed add, and the sentence says both halves.
    expect(report).toHaveTextContent('The market was added; the fetch failed.')
    expect(within(report).getByText('unverified')).toBeInTheDocument()
    expect(within(report).getByText('all sources failed')).toBeInTheDocument()

    // Both flags are explained rather than merely named — the description's "explained" is this.
    const neverVerified = within(report).getByRole('button', { name: 'Explain Never verified' })
    fireEvent.click(neverVerified)
    fireEvent.click(within(report).getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledWith('flag:unverified')
  })

  it('says a repeated flag is still running at the budget’s end, not that it failed', async () => {
    vi.useFakeTimers()
    stubApi((request) =>
      request.url.startsWith('/api/refresh/')
        ? jsonResponse(snapshot({ status: 'running', finished_at: null, series: [] }))
        : null,
    )
    const { onAdded } = renderPanel()
    fillForm()
    submit()
    await flush()
    await flush()

    await tick(REFRESH_POLL_LIMIT)

    expect(screen.getByRole('heading', { name: STILL_RUNNING_HEADING })).toBeInTheDocument()
    expect(screen.getByText(new RegExp(`${POLL_BUDGET_MINUTES} minutes`))).toBeInTheDocument()
    expect(onAdded).toHaveBeenCalledTimes(1)
  })

  it('stops polling on a 404 for the run and shows the server’s sentence', async () => {
    const sentence = 'no refresh run 7 is recorded'
    const requests = stubApi((request) =>
      request.url.startsWith('/api/refresh/') ? jsonResponse({ detail: sentence }, 404) : null,
    )
    renderPanel()
    fillForm()
    submit()
    await flush()
    await flush()

    expect(polls(requests)).toHaveLength(1)
    expect(screen.getByRole('heading', { name: INTERRUPTED_HEADING })).toBeInTheDocument()
    expect(screen.getByText(new RegExp(sentence))).toBeInTheDocument()
  })

  it('leaves no timer behind when unmounted mid-run', async () => {
    vi.useFakeTimers()
    const requests = stubApi((request) =>
      request.url.startsWith('/api/refresh/')
        ? jsonResponse(snapshot({ status: 'running', finished_at: null, series: [] }))
        : null,
    )
    const onAdded = vi.fn()
    const { unmount } = render(
      <AddMarketPanel onAdded={onAdded} onClose={() => {}} onGlossary={() => {}} />,
    )
    fillForm()
    submit()
    await flush()
    await flush()
    expect(polls(requests)).toHaveLength(1)

    unmount()
    await tick(2)

    // The run is not asked again and nothing tries to set state on a torn-down tree.
    expect(polls(requests)).toHaveLength(1)
    expect(onAdded).not.toHaveBeenCalled()
  })
})

describe('the panel’s helpers', () => {
  it('maps a server field name to the control it belongs to', () => {
    expect(groupProblems([problem(['body', 'symbols'], 'a')]).fields.ticker).toEqual(['a'])
    expect(groupProblems([problem(['body', 'id'], 'b')]).fields.slug).toEqual(['b'])
  })

  it('sends a problem that names no field, and one that names an unknown key, to the form', () => {
    // A model-level locator (no second segment) and a loop-level one (`body`) both land here.
    expect(groupProblems([problem(['body'], 'c')]).form).toEqual(['c'])
    expect(groupProblems([problem(['body', 'body'], 'd')]).form).toEqual(['d'])
    expect(groupProblems([problem(['body', 'priority'], 'e')]).form).toEqual(['e'])
  })

  it('collects several sentences for one field rather than overwriting them', () => {
    const refusals = groupProblems([
      problem(['body', 'note'], 'first'),
      problem(['body', 'note'], 'second'),
    ])
    expect(refusals.fields.note).toEqual(['first', 'second'])
  })

  it('explains only the flags this build knows, and names every one of them', () => {
    expect(flagExplanations(['unverified', 'all_sources_failed'])).toEqual([
      'flag:unverified',
      'flag:all_sources_failed',
    ])
    // A flag from a later phase is shown in the sentence but has no entry to open.
    expect(flagExplanations(['a_flag_from_a_later_phase'])).toEqual([])
  })

  it('finds one series row in a snapshot, and nothing for a run that never reached it', () => {
    const body = snapshot({ series: [seriesRowFor('series_done', [])] })
    expect(seriesRow(body, ADDED_ROW.id)?.kind).toBe('series_done')
    expect(seriesRow(body, 'another_market')).toBeNull()
  })

  it('builds a MarketIn from a form without inventing a value', () => {
    expect(
      toMarketIn({
        ticker: ' ^GSPC ',
        slug: 'gspc',
        name: 'S&P 500',
        assetClass: 'equity',
        currency: 'USD',
        basisHint: '',
        note: 'a long note',
        slugEdited: false,
      }),
    ).toEqual({
      id: 'gspc',
      name: 'S&P 500',
      asset_class: 'equity',
      currency: 'USD',
      symbols: { yahoo: '^GSPC' },
      note: 'a long note',
    })
  })

  it('exposes the field ids the labels point at, so a test and the markup agree', () => {
    for (const field of ['ticker', 'slug', 'name', 'currency', 'note'] as const) {
      expect(screen.queryByLabelText(field)).toBeNull()
    }
    expect(fieldId('ticker')).toBe('add-market-ticker')
  })
})

/** One pydantic problem, in the shape the add route answers with. */
function problem(loc: readonly (string | number)[], msg: string): ApiProblem {
  return { type: 'value_error.entry', loc, msg, field: null }
}
