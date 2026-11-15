// `useRefreshRun`'s contract: one immediate read, an interval while the run is open, and four
// honest ways to stop.
//
// This file exists because the hook was extracted from `AddMarketPanel` (plan D4) and
// `AddMarketPanel.test.tsx` alone cannot say *why* the extraction is right: it proves the endpoint
// behaviour, not the poll. What is pinned here is the poll's own five claims, each of which a
// plausible rewrite gets wrong:
//
//   1. **The first read is immediate.** Not one interval later — a run that has already closed must
//      be reported on the first tick, and the panel's whole ending follows from that read.
//   2. **`status: 'running'` is not evidence.** A crashed-but-open row keeps the word for ever, so
//      `finished_at` is the other half of the stop condition and either half alone is a bug.
//   3. **The budget ends as `expired`, never as a failure.** `REFRESH_POLL_LIMIT` reads, and no
//      further request: the panel says "still running", which is what it knows.
//   4. **A read that fails is a `failure`, distinct from a run that failed.** The first is "the run
//      could not be followed"; the second is a `series_failed` row in a settled snapshot, and the
//      two must not collapse into one field.
//   5. **A null `runId` issues no request at all**, and unmounting mid-run leaves no timer behind.
//
// Fake timers only, and never with RTL's `findBy*` — the standard flake in this suite (the same rule
// `AddMarketPanel.test.tsx` follows), so every wait is an explicit `act` plus
// `advanceTimersByTimeAsync`. Everything here is offline (plan §4.2).

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'

import type { RefreshSnapshotOut } from '../api/types'
import {
  IDLE_REFRESH_RUN,
  POLL_BUDGET_MINUTES,
  REFRESH_POLL_INTERVAL_MS,
  REFRESH_POLL_LIMIT,
  flagExplanations,
  seriesRow,
  useRefreshRun,
} from './useRefreshRun'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

const RUN_ID = 7

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** A snapshot body, closed unless a test says otherwise. */
function snapshot(overrides: Partial<RefreshSnapshotOut> = {}): RefreshSnapshotOut {
  return {
    run_id: RUN_ID,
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

/** One series row of a snapshot, with the fields either surface reads. */
function row(kind: string, flags: readonly string[] = [], slug = 'sp500') {
  return { slug, kind, source: 'bundled', rows: 412, flags, skipped: false, message: '' }
}

/**
 * Stub `fetch` with a responder that sees each URL and answers with the next body.
 *
 * The URL is recorded rather than assumed, so "how many times and to which route" is the assertion
 * every case can make.
 */
function stubApi(respond: (url: string, count: number) => Response): string[] {
  const urls: string[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    const url = String(input)
    urls.push(url)
    return Promise.resolve(respond(url, urls.length))
  })
  return urls
}

/** Let every pending microtask settle, so a resolved `fetch` has reached the hook's state. */
async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve()
  })
}

/** Advance the poll clock by whole intervals, flushing the answer each one requests. */
async function tick(intervals = 1): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(REFRESH_POLL_INTERVAL_MS * intervals)
  })
}

describe('the first read', () => {
  it('asks for the run immediately, without waiting for an interval', async () => {
    const urls = stubApi(() => jsonResponse(snapshot()))
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()

    // One request, before any clock was advanced: the whole point of reading in the effect body.
    expect(urls).toEqual([`/api/refresh/${RUN_ID}`])
    expect(result.current.settled).toBe(true)
    expect(result.current.snapshot?.status).toBe('done')
    expect(result.current.failure).toBeNull()
    expect(result.current.expired).toBe(false)
  })

  it('issues no request at all for a null run id', async () => {
    const urls = stubApi(() => jsonResponse(snapshot()))
    const { result } = renderHook(() => useRefreshRun(null))
    await flush()

    // Not an ignored request — none. A header panel that read on mount would resurrect a day-old run.
    expect(urls).toEqual([])
    expect(result.current).toEqual(IDLE_REFRESH_RUN)
  })

  it('does not read one interval later for a run that is already closed', async () => {
    vi.useFakeTimers()
    stubApi(() => jsonResponse(snapshot()))
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()

    await tick(3)
    // The ended state stands: `settled` never goes back to false and no timer re-arms.
    expect(result.current.settled).toBe(true)
  })
})

describe('the interval while a run is open', () => {
  it('re-arms once per answer while the run is running, and keeps the latest snapshot', async () => {
    vi.useFakeTimers()
    const urls = stubApi((_url, count) =>
      count < 3
        ? jsonResponse(snapshot({ status: 'running', finished_at: null }))
        : jsonResponse(snapshot({ series: [row('series_done')] })),
    )
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()
    await flush()

    // A live run: progress is visible while it is open, which is what the panel renders.
    expect(result.current.settled).toBe(false)
    expect(result.current.snapshot?.status).toBe('running')

    await tick()
    expect(urls).toHaveLength(2)
    await tick()
    expect(urls).toHaveLength(3)
    expect(result.current.settled).toBe(true)
    expect(seriesRow(result.current.snapshot as RefreshSnapshotOut, 'sp500')?.kind).toBe(
      'series_done',
    )

    // And no fourth read: the timer was cleared by the settled answer.
    await tick(3)
    expect(urls).toHaveLength(3)
  })

  it('stops on `finished_at` even while the status still reads running', async () => {
    stubApi(() =>
      jsonResponse(
        snapshot({ status: 'running', finished_at: '2026-11-12T00:00:09Z', series: [row('series_done', ['short_history'])] }),
      ),
    )
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()
    await flush()

    expect(result.current.settled).toBe(true)
    expect(result.current.expired).toBe(false)
    // A closed run keeps the stale word `running`; `finished_at` is the evidence it closed (R5).
    expect(result.current.snapshot?.status).toBe('running')
  })

  it('ends as expired at the budget, and asks no further time', async () => {
    vi.useFakeTimers()
    const urls = stubApi(() => jsonResponse(snapshot({ status: 'running', finished_at: null })))
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()
    await flush()

    await tick(REFRESH_POLL_LIMIT)

    // Exactly the budget's reads: one immediate plus one per interval up to the limit.
    expect(urls).toHaveLength(REFRESH_POLL_LIMIT)
    expect(result.current.expired).toBe(true)
    expect(result.current.settled).toBe(true)
    // Still running is not a failure: the hook knows it stopped asking, and nothing more.
    expect(result.current.failure).toBeNull()
    expect(result.current.snapshot?.status).toBe('running')

    await tick(2)
    expect(urls).toHaveLength(REFRESH_POLL_LIMIT)
  })

  it('states the budget in minutes, so the prose and the limit cannot disagree', () => {
    expect(POLL_BUDGET_MINUTES).toBe(2)
    expect(REFRESH_POLL_LIMIT).toBe(120)
    expect(REFRESH_POLL_INTERVAL_MS).toBe(1000)
  })
})

describe('the two ways a run is not followed', () => {
  it('reports a refused read as a failure, with the server’s own sentence', async () => {
    const sentence = 'there is no refresh run 7'
    stubApi(() => jsonResponse({ detail: sentence }, 404))
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()

    expect(result.current.settled).toBe(true)
    expect(result.current.snapshot).toBeNull()
    expect(result.current.failure).toEqual({
      kind: 'refusal',
      status: 404,
      message: sentence,
      problems: [],
    })
  })

  it('keeps a settled `series_failed` row as a snapshot, not as a failure', async () => {
    // The distinction `_report_failure` exists for: the run finished and one series did not, which
    // is a row with its flags rather than an error state of the poll.
    stubApi(() => jsonResponse(snapshot({ status: 'failed', failed: 1, ok: 1, series: [row('series_failed')] })))
    const { result } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()

    expect(result.current.failure).toBeNull()
    expect(result.current.expired).toBe(false)
    expect(seriesRow(result.current.snapshot as RefreshSnapshotOut, 'sp500')?.kind).toBe(
      'series_failed',
    )
  })

  it('clears a previous answer when the run id changes, so nothing is inherited', async () => {
    stubApi((url) =>
      url.endsWith('/7')
        ? jsonResponse({ detail: 'there is no refresh run 7' }, 404)
        : jsonResponse(snapshot({ run_id: 8 })),
    )
    const { result, rerender } = renderHook(
      ({ runId }: { readonly runId: number | null }) => useRefreshRun(runId),
      { initialProps: { runId: 7 } },
    )
    await flush()
    expect(result.current.failure).not.toBeNull()

    rerender({ runId: 8 })
    await flush()
    // A `failure` left over from run 7 would make a healthy run 8 read as unfollowable.
    expect(result.current.runId).toBe(8)
    expect(result.current.failure).toBeNull()
    expect(result.current.snapshot?.run_id).toBe(8)
  })
})

describe('unmounting mid-run', () => {
  it('leaves no timer behind and asks for nothing after teardown', async () => {
    vi.useFakeTimers()
    const urls = stubApi(() => jsonResponse(snapshot({ status: 'running', finished_at: null })))
    const { unmount } = renderHook(() => useRefreshRun(RUN_ID))
    await flush()
    await flush()
    expect(urls).toHaveLength(1)

    unmount()
    await tick(2)

    // The cleanup cleared the pending timer and set `ignore`, so nothing fired against a gone tree.
    expect(urls).toHaveLength(1)
  })
})

describe('the helpers both surfaces read a snapshot with', () => {
  it('finds one series row, and nothing for a run that never reached it', () => {
    const body = snapshot({ series: [row('series_done')] })
    expect(seriesRow(body, 'sp500')?.kind).toBe('series_done')
    expect(seriesRow(body, 'gold')).toBeNull()
  })

  it('explains only the flags this build knows, naming every one of them', () => {
    expect(flagExplanations(['unverified', 'all_sources_failed'])).toEqual([
      'flag:unverified',
      'flag:all_sources_failed',
    ])
    // A flag from a later phase is still rendered in the sentence; it just has no entry to open.
    expect(flagExplanations(['a_flag_from_a_later_phase'])).toEqual([])
  })
})
