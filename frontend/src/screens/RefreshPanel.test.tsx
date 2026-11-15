// The refresh panel, driven: both triggers, the run's rows, and every refusal the route answers.
//
// The panel is the surface definition-of-done item 10 was missing, so what is asserted here is the
// part that makes it honest rather than merely present:
//
//   1. **Both triggers post the body they claim.** `Refresh` sends `{}` (the process' own settings)
//      and `Force` sends `{force: true}` (the TTL override), and neither is disabled into a lie.
//   2. **A 409 that names a run is actionable, and one that does not is not.** The two 409s share a
//      status and differ in their sentence, so the branch is on the text. Adopting run 7 must start
//      watching run 7 — a second `GET /api/refresh/7`, not a dead link.
//   3. **`/latest`'s own refusal replaces the control.** A 404 "nothing recorded yet" is a real
//      answer and a button that cannot work would be worse than the sentence.
//   4. **A refusal that arrives as `unexpected` is still rendered.** The unknown-`only` 400 and the
//      503 both reach the client as `unexpected` (`client.ts` maps 404/409/422 to `refusal` only),
//      so a panel rendering only refusals would swallow them. This control never sends `only`, which
//      is precisely why the render must not rely on that.
//   5. **A failed series is a row, not an error.** The run finished, one series did not, and the row
//      says so with its flags and its message — the distinction `_report_failure` exists for.
//   6. **A null count is an em-dash.** `skipped`/`seeded` are `number | null`, and a zero would be a
//      measurement neither a live run nor a stored one has.
//   7. **Nothing live while idle.** The header carries this panel on every route, and `Shell.test.tsx`
//      has unscoped, singular `status` and `alert` assertions — so the idle state renders neither.
//
// `fetch` is a router stub recording `{url, method, body}` the way `AddMarketPanel.test.tsx` does.
// Fake timers only where a poll needs a second interval, and never with RTL's `findBy*`.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'

import type { HealthResponse, RefreshSnapshotOut } from '../api/types'
import healthFixture from '../api/__fixtures__/health.json'
import type { ExplanationId } from '../glossary/model'
import { REFRESH_POLL_INTERVAL_MS } from './useRefreshRun'
import {
  COULD_NOT_FOLLOW,
  EXPIRED_NOTE,
  FOLLOW_LATEST_LABEL,
  FORCE_CAPTION,
  FORCE_LABEL,
  IN_PROGRESS_NOTE,
  REFRESH_LABEL,
  REFRESH_PANEL_LABEL,
  REFRESHING_LABEL,
  REFUSED_PREFIX,
  RUN_ROWS_LABEL,
  RefreshPanel,
  countOrDash,
  followRunLabel,
  gradedFlags,
  rowState,
  runningRunId,
  summarySentence,
} from './RefreshPanel'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

/** The recorded freshness payload, which is what the shell would really hand this panel. */
const HEALTH = healthFixture as unknown as HealthResponse

/** The health the shell hands the panel; the recording, unless a test needs a run in flight. */
function healthState(overrides: Partial<HealthResponse> = {}) {
  return { status: 'ready', health: { ...HEALTH, ...overrides } } as const
}

/** One recorded request: the URL, the method and the parsed body, which is what this panel asserts. */
interface Request {
  readonly url: string
  readonly method: string
  readonly body: Record<string, unknown> | null
}

type Responder = (request: Request) => Response | Promise<Response> | null

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** One per-series row, with the fields this panel reads spelled out. */
function row(
  slug: string,
  kind: string,
  overrides: Partial<RefreshSnapshotOut['series'][number]> = {},
) {
  return {
    slug,
    kind,
    source: 'bundled',
    rows: 412,
    flags: [] as readonly string[],
    skipped: false,
    message: '',
    ...overrides,
  }
}

/** A closed snapshot, with `series` and counts as the test gives them. */
function snapshot(overrides: Partial<RefreshSnapshotOut> = {}): RefreshSnapshotOut {
  return {
    run_id: 7,
    status: 'done',
    mode: 'incremental',
    started_at: '2026-11-12T00:00:00Z',
    finished_at: '2026-11-12T00:00:04Z',
    note: null,
    total: 2,
    ok: 2,
    failed: 0,
    skipped: 0,
    seeded: 0,
    series: [],
    summary: null,
    ...overrides,
  }
}

/**
 * Replace `fetch` with the router this panel talks to, returning every request it was asked for.
 *
 * The default answers are the happy path — a 202 and a closed run — so a test that only wants to see
 * the body posted needs no responder at all.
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

    if (url === '/api/refresh' && method === 'POST') {
      return Promise.resolve(jsonResponse({ run_id: 7, status: 'running' }, 202))
    }
    if (url === '/api/refresh/latest') {
      return Promise.resolve(jsonResponse(snapshot({ status: 'running', finished_at: null })))
    }
    if (/^\/api\/refresh\/\d+$/.test(url)) {
      return Promise.resolve(jsonResponse(snapshot({ series: [row('sp500', 'series_done')] })))
    }
    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })
  return requests
}

/** The write to `POST /api/refresh`. */
function posts(requests: readonly Request[]): Request[] {
  return requests.filter((request) => request.url === '/api/refresh')
}

/** The per-run snapshot reads, in order. */
function polls(requests: readonly Request[]): Request[] {
  return requests.filter((request) => /^\/api\/refresh\/\d+$/.test(request.url))
}

/** The `/latest` reads, in order. */
function latestReads(requests: readonly Request[]): Request[] {
  return requests.filter((request) => request.url === '/api/refresh/latest')
}

interface PanelProps {
  readonly health?: ReturnType<typeof healthState>
  readonly onSettled?: () => void
  readonly onGlossary?: (id: ExplanationId) => void
}

/** Render the panel with the three things the shell passes, the callbacks spied by default. */
function renderPanel(props: PanelProps = {}) {
  const onSettled = vi.fn(props.onSettled ?? (() => {}))
  const onGlossary = vi.fn(props.onGlossary ?? (() => {}))
  render(
    <RefreshPanel
      health={props.health ?? healthState()}
      onSettled={onSettled}
      onGlossary={onGlossary}
    />,
  )
  return { onSettled, onGlossary }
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

/** The panel's own region, so a query cannot match the health panel beside it. */
function panel(): HTMLElement {
  return screen.getByRole('region', { name: REFRESH_PANEL_LABEL })
}

describe('the two triggers', () => {
  it('sends `{}` for Refresh and `{force: true}` for Force', async () => {
    const requests = stubApi()
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    expect(posts(requests)).toHaveLength(1)
    expect(posts(requests)[0]?.method).toBe('POST')
    // `{}` is "refresh with the process' settings"; nothing here invents a budget or a scope.
    expect(posts(requests)[0]?.body).toEqual({})
  })

  it('sends the TTL override on the Force trigger, and explains it in a caption', async () => {
    const requests = stubApi()
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: FORCE_LABEL }))
    await flush()

    expect(posts(requests)[0]?.body).toEqual({ force: true })
    // The glossary has no entry for a TTL override (Q4), so the caption is where it is explained.
    expect(within(panel()).getByText(FORCE_CAPTION)).toBeVisible()
  })

  it('disables both triggers and says why while a run is in flight', async () => {
    // The authority is the health payload, answered by the live runner: an ungated control would let
    // a second POST through to a 409 the reader did not ask for.
    stubApi()
    renderPanel({ health: healthState({ refresh_in_progress: true }) })

    expect(within(panel()).getByRole('button', { name: REFRESH_LABEL })).toBeDisabled()
    expect(within(panel()).getByRole('button', { name: FORCE_LABEL })).toBeDisabled()
    expect(within(panel()).getByText(IN_PROGRESS_NOTE)).toBeVisible()
  })

  it('replaces the trigger label while the POST is in flight', async () => {
    stubApi((request) =>
      request.url === '/api/refresh' ? new Promise<Response>(() => {}) : null,
    )
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    const busy = within(panel()).getByRole('button', { name: REFRESHING_LABEL })
    expect(busy).toBeDisabled()
  })
})

describe('the refusals, one per sentence the route answers', () => {
  it('renders "already running as run 7" and offers to adopt that run', async () => {
    vi.useFakeTimers()
    const sentence = 'a refresh is already running as run 7'
    const requests = stubApi((request) => {
      if (request.url === '/api/refresh') return jsonResponse({ detail: sentence }, 409)
      // A live run: the answer says so, so the poll re-arms and a second read is observable.
      if (request.url === '/api/refresh/7') {
        return jsonResponse(snapshot({ status: 'running', finished_at: null }))
      }
      return null
    })
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    expect(within(panel()).getByRole('alert')).toHaveTextContent(`${REFUSED_PREFIX} ${sentence}`)

    fireEvent.click(within(panel()).getByRole('button', { name: followRunLabel(7) }))
    await flush()
    await flush()

    // `/latest` resolved the run, and the panel is now watching *that* id — a second read of run 7.
    expect(latestReads(requests)).toHaveLength(1)
    expect(polls(requests).map((request) => request.url)).toEqual(['/api/refresh/7'])
    await tick()
    expect(polls(requests)).toHaveLength(2)
  })

  it('renders `/latest`’s own refusal in place of a control that cannot work', async () => {
    const latestSentence = 'no refresh run has been recorded yet'
    const requests = stubApi((request) => {
      if (request.url === '/api/refresh') {
        return jsonResponse({ detail: 'a refresh is already running as run 7' }, 409)
      }
      if (request.url === '/api/refresh/latest') {
        return jsonResponse({ detail: latestSentence }, 404)
      }
      return null
    })
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    fireEvent.click(within(panel()).getByRole('button', { name: followRunLabel(7) }))
    await flush()
    await flush()

    expect(latestReads(requests)).toHaveLength(1)
    // The adopt control is gone and the sentence is the server's: a dead button is worse than a word.
    expect(within(panel()).queryByRole('button', { name: followRunLabel(7) })).toBeNull()
    expect(within(panel()).getByRole('alert')).toHaveTextContent(latestSentence)
    expect(polls(requests)).toEqual([])
  })

  it('renders the no-database 409 verbatim, with no adoption control', async () => {
    const sentence =
      'there is no database at /tmp/x.db, so a refresh has nowhere to record its run; run `make ingest` first'
    stubApi((request) => (request.url === '/api/refresh' ? jsonResponse({ detail: sentence }, 409) : null))
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    expect(within(panel()).getByRole('alert')).toHaveTextContent(sentence)
    // There is no run to adopt, so an adoption control would be a link to nothing.
    expect(within(panel()).queryByRole('button', { name: /^Follow run / })).toBeNull()
  })

  it('renders the no-`refresh_runs`-table 409 verbatim', async () => {
    const sentence =
      'the database at /tmp/x.db has no refresh_runs table (it predates recorded runs); run `make ingest` first'
    stubApi((request) => (request.url === '/api/refresh' ? jsonResponse({ detail: sentence }, 409) : null))
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    // The second spelling of the schema refusal: same status, different sentence, both rendered.
    expect(within(panel()).getByRole('alert')).toHaveTextContent(sentence)
  })

  it('renders a 400 unknown-`only` refusal even though it arrives as unexpected', async () => {
    const sentence = "unknown series 'nope'; the registry holds: sp500, gold, dax"
    stubApi((request) => (request.url === '/api/refresh' ? jsonResponse({ detail: sentence }, 400) : null))
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    // Not a `refusal` by the client's mapping, which is why rendering only refusals would swallow it.
    expect(within(panel()).getByRole('alert')).toHaveTextContent(sentence)
  })

  it('renders the 503 `has not allocated a run id yet` sentence', async () => {
    const sentence =
      'the refresh started but has not allocated a run id yet; poll `/api/refresh/latest` for its progress'
    stubApi((request) => (request.url === '/api/refresh' ? jsonResponse({ detail: sentence }, 503) : null))
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    expect(within(panel()).getByRole('alert')).toHaveTextContent(sentence)
  })

  it('renders the fetch error’s own text when the process is not there', async () => {
    vi.stubGlobal('fetch', () => Promise.reject(new Error('Failed to fetch')))
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()

    // No unhandled rejection: `client.ts` resolves a network failure, and this is its sentence.
    expect(within(panel()).getByRole('alert')).toHaveTextContent('Failed to fetch')
  })

  it('offers to ask `/latest` again after a 503, and adopts the run it finds', async () => {
    vi.useFakeTimers()
    const sentence =
      'a refresh has started but has not recorded its run yet; poll `/api/refresh/latest` again'
    let latestCount = 0
    const requests = stubApi((request) => {
      if (request.url === '/api/refresh/latest') {
        latestCount += 1
        return latestCount === 1
          ? jsonResponse({ detail: sentence }, 503)
          : jsonResponse(snapshot({ status: 'running', finished_at: null }))
      }
      // The run the second read finds is live, so the poll re-arms and a second read is observable.
      if (request.url === '/api/refresh/7') {
        return jsonResponse(snapshot({ status: 'running', finished_at: null }))
      }
      return null
    })
    // The process says a run is alive, so the panel resumes it on mount — and the run's id has not
    // been recorded yet, which is exactly the 503's own "poll again" case.
    renderPanel({ health: healthState({ refresh_in_progress: true }) })

    await flush()
    await flush()
    expect(latestCount).toBe(1)
    // The 503's sentence is shown, and the control stays because the server said to poll again.
    expect(within(panel()).getByRole('alert')).toHaveTextContent(sentence)

    fireEvent.click(within(panel()).getByRole('button', { name: FOLLOW_LATEST_LABEL }))
    await flush()
    await flush()

    expect(latestCount).toBe(2)
    expect(polls(requests).map((request) => request.url)).toEqual(['/api/refresh/7'])
    await tick()
    expect(polls(requests)).toHaveLength(2)
  })
})

describe('the run it shows', () => {
  it('shows one row per series, with the state and the row count', async () => {
    const requests = stubApi()
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()

    expect(polls(requests).map((request) => request.url)).toEqual(['/api/refresh/7'])
    const list = within(panel()).getByRole('list', { name: RUN_ROWS_LABEL })
    expect(within(list).getByText('sp500')).toBeInTheDocument()
    expect(within(list).getByText(/ok, 412 rows/)).toBeInTheDocument()
  })

  it('renders one failed series among good ones as a row with its flags and message', async () => {
    stubApi((request) => {
      if (request.url === '/api/refresh') return jsonResponse({ run_id: 7, status: 'running' }, 202)
      if (/^\/api\/refresh\/\d+$/.test(request.url)) {
        return jsonResponse(
          snapshot({
            status: 'failed',
            ok: 1,
            failed: 1,
            series: [
              row('sp500', 'series_done'),
              row('gold', 'series_failed', {
                flags: ['all_sources_failed', 'unverified'],
                rows: 0,
                message: 'every source refused: yahoo timed out',
              }),
            ],
          }),
        )
      }
      return null
    })
    const { onGlossary } = renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()

    // The run finished, so this is a row and not an error state of the panel.
    expect(within(panel()).queryByText(new RegExp(COULD_NOT_FOLLOW))).toBeNull()
    const failed = within(panel()).getByText('gold').closest('li') as HTMLElement
    expect(failed).toHaveAttribute('data-state', 'failed')
    // Named with the glossary's own title, which is the entry the "?" beside it opens — the same
    // spelling `DataQualityTab.flagRows` uses, so two screens cannot disagree about a flag's words.
    expect(within(failed).getByText('No source answered')).toBeInTheDocument()
    expect(within(failed).getByText('Never verified')).toBeInTheDocument()
    expect(within(failed).getByText('every source refused: yahoo timed out')).toBeInTheDocument()
    // Graded, and the grade is text as well as colour.
    expect(within(failed).getByText('(problem)')).toBeInTheDocument()

    const explain = within(failed).getByRole('button', { name: 'Explain No source answered' })
    fireEvent.click(explain)
    fireEvent.click(within(failed).getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledWith('flag:all_sources_failed')
  })

  it('prints the closing summary, with a partial run naming what was never attempted', async () => {
    const note =
      'stopped on the 30s budget after 2 of 21 series; not attempted: dax, nikkei, ftse'
    stubApi((request) => {
      if (request.url === '/api/refresh') return jsonResponse({ run_id: 7, status: 'running' }, 202)
      if (/^\/api\/refresh\/\d+$/.test(request.url)) {
        return jsonResponse(
          snapshot({ status: 'partial', total: 21, ok: 1, failed: 1, skipped: 0, note }),
        )
      }
      return null
    })
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()

    expect(
      within(panel()).getByText(
        summarySentence({ ok: 1, failed: 1, skipped: 0, total: 21 }),
      ),
    ).toBeVisible()
    // The `not attempted: …` sentence is the route's `note`, not a field of `summary` — which is why
    // it is printed from `note` and the counts from the typed top-level fields.
    expect(within(panel()).getByText(note)).toBeVisible()
  })

  it('renders a null `skipped` as an em-dash rather than a zero', async () => {
    stubApi((request) => {
      if (request.url === '/api/refresh') return jsonResponse({ run_id: 7, status: 'running' }, 202)
      if (/^\/api\/refresh\/\d+$/.test(request.url)) {
        // A stored run the process never watched: `skipped` and `seeded` are both `null`.
        return jsonResponse(
          snapshot({ status: 'done', skipped: null, seeded: null, total: 21, ok: 19, failed: 2 }),
        )
      }
      return null
    })
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()

    const expected = summarySentence({ ok: 19, failed: 2, skipped: null, total: 21 })
    expect(expected).toBe('19 ok, 2 failed, — skipped of 21')
    expect(within(panel()).getByText(expected)).toBeVisible()
  })

  it('says the run could not be followed, distinctly from the run failing', async () => {
    const sentence = 'there is no refresh run 7'
    stubApi((request) => {
      if (request.url === '/api/refresh') return jsonResponse({ run_id: 7, status: 'running' }, 202)
      if (/^\/api\/refresh\/\d+$/.test(request.url)) {
        return jsonResponse({ detail: sentence }, 404)
      }
      return null
    })
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()

    const notice = within(panel()).getByText(new RegExp(COULD_NOT_FOLLOW))
    expect(notice).toHaveTextContent(sentence)
  })

  it('says it stopped asking at the budget’s end, not that the run failed', async () => {
    vi.useFakeTimers()
    stubApi((request) => {
      if (request.url === '/api/refresh') return jsonResponse({ run_id: 7, status: 'running' }, 202)
      if (/^\/api\/refresh\/\d+$/.test(request.url)) {
        return jsonResponse(snapshot({ status: 'running', finished_at: null }))
      }
      return null
    })
    renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()
    await tick(120)

    expect(within(panel()).getByText(EXPIRED_NOTE)).toBeVisible()
  })

  it('calls `onSettled` once when the run closes, so the rail and the date are re-read', async () => {
    stubApi((request) =>
      request.url === '/api/refresh' ? jsonResponse({ run_id: 7, status: 'running' }, 202) : null,
    )
    const { onSettled } = renderPanel()

    fireEvent.click(within(panel()).getByRole('button', { name: REFRESH_LABEL }))
    await flush()
    await flush()
    await flush()

    // Once, not once per render: a second `/api/markets` read per refresh is the eager extra request
    // this effect's ref exists to prevent.
    expect(onSettled).toHaveBeenCalledTimes(1)
  })
})

describe('the idle state, which sits in the header beside the freshness panel', () => {
  it('renders neither a status nor an alert before anything is started', () => {
    stubApi()
    renderPanel()

    // `Shell.test.tsx` asserts both roles unscoped and singular on a rendered header. A live region
    // here would break two cases three milestones old, and read as a duplicate-element bug.
    expect(within(panel()).queryByRole('status')).toBeNull()
    expect(within(panel()).queryByRole('alert')).toBeNull()
    expect(within(panel()).getByRole('button', { name: REFRESH_LABEL })).toBeEnabled()
  })

  it('reads `/latest` once on mount when the process says a run is alive', async () => {
    const requests = stubApi((request) =>
      request.url === '/api/refresh/latest'
        ? jsonResponse(snapshot({ status: 'running', finished_at: null }))
        : null,
    )
    renderPanel({ health: healthState({ refresh_in_progress: true }) })

    await flush()
    await flush()
    expect(latestReads(requests)).toHaveLength(1)
  })

  it('reads no `/latest` at all when nothing is in flight', async () => {
    const requests = stubApi()
    renderPanel()
    await flush()

    // An ungated mount read would be one extra request per page load *and* would resurrect a
    // day-old `running` row that crashed without closing.
    expect(latestReads(requests)).toEqual([])
  })
})

describe('the helpers the panel renders through', () => {
  it('reads a row’s state from its kind and its skipped flag', () => {
    expect(rowState(row('a', 'series_failed', { skipped: true }))).toBe('failed')
    expect(rowState(row('b', 'series_done', { skipped: true }))).toBe('skipped')
    expect(rowState(row('c', 'series_done'))).toBe('ok')
  })

  it('falls back to the two flags a series that never landed leaves', () => {
    const graded = gradedFlags(row('a', 'series_failed', { flags: [], rows: 0 }))
    expect(graded.map((flag) => flag.flag)).toEqual(['unverified', 'all_sources_failed'])
    expect(graded.map((flag) => flag.severity)).toEqual(['info', 'problem'])
    // A done row with no flags has nothing wrong with it, so it gains no fallback pair.
    expect(gradedFlags(row('b', 'series_done'))).toEqual([])
  })

  it('grades a flag it has never heard of as a warning, with no entry to open', () => {
    const [unknown] = gradedFlags(row('a', 'series_done', { flags: ['a_flag_from_a_later_phase'] }))
    expect(unknown?.severity).toBe('warning')
    expect(unknown?.label).toBe('a flag from a later phase')
    expect(unknown?.explainId).toBeNull()
  })

  it('names the run a 409 mentions, and nothing when it mentions none', () => {
    expect(runningRunId('a refresh is already running as run 7')).toBe(7)
    expect(runningRunId('a refresh is already running')).toBeNull()
    // A sentence that merely contains a number is not a run id.
    expect(runningRunId('there is no database at /tmp/run2.db')).toBeNull()
  })

  it('prints a null count as the em-dash', () => {
    expect(countOrDash(null)).toBe('—')
    expect(countOrDash(0)).toBe('0')
  })
})
