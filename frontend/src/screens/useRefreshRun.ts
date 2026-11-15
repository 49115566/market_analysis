// The one refresh poll: a run id in, per-series progress and an honest stopping point out.
//
// This module was extracted from `AddMarketPanel` (phase 9 plan D4), and the extraction is
// deliberately behaviour-preserving rather than a rewrite: the add flow had the only correct
// implementation of "watch a run without lying about it", and a registry-wide refresh needs exactly
// the same thing. Two copies would drift the first time either was fixed, so there is one copy here
// and `AddMarketPanel.test.tsx` — unmodified — is the proof that the move changed nothing.
//
// The rules the hook keeps, each of which is a way this can be got wrong:
//
//   1. **The first read fires immediately**, in the effect body rather than one interval later. A
//      dropped series fetch has usually finished before a person has read the panel.
//   2. **`status: 'running'` is not evidence that a run is live.** A crashed-but-open row keeps
//      `running` for ever (`refresh.py`'s `STATUS_RUNNING`), so `finished_at === null` is required as
//      well. Both halves are the stop condition, and neither alone is.
//   3. **The budget's exhaustion is reported as `expired`, not as a failure.** The hook knows only
//      that it stopped asking, and claiming the run failed would be an invention.
//   4. **A failed read is a `failure`, separate from the run failing.** The run may be perfectly
//      healthy and the process down; the panel says "could not be followed" for one and "the run
//      failed" for the other, so the two live in different fields rather than one error string.
//   5. **Nothing survives unmount.** The cleanup sets `ignore` and clears a pending timer, so a run
//      whose tab closed neither re-requests nor tries to set state on a torn-down tree.
//   6. **Progress is kept while the run is open, not only at the end.** Each answer is stored as it
//      arrives, which is what lets `RefreshPanel` show per-series rows mid-run; the add flow ignores
//      them until the ending, which is what it did before.
//
// `seriesRow`, `flagExplanations` and `NO_SOURCE_FLAGS` live here rather than in the panel because
// both surfaces read a snapshot the same way: one row for one slug, `flag:<name>` for a flag this
// build knows, and the second fallback pair for a failed row that recorded no flags of its own.
// `AddMarketPanel` re-exports them, so its own test file keeps the imports it already had.

import { useEffect, useState } from 'react'

import { refreshSnapshot } from '../api/client'
import {
  FLAGS,
  type ApiFailure,
  type Flag,
  type RefreshSeriesRowOut,
  type RefreshSnapshotOut,
} from '../api/types'
import type { ExplanationId } from '../glossary/model'

/**
 * How often the poll asks for a run's snapshot, and how many times it will ask.
 *
 * One second and 120 polls is two minutes: a single-series fetch against a throttled source finishes
 * well inside that, and a run that has not closed by then is better reported as "still running" than
 * waited on indefinitely. Exported beside `DRAG_DEBOUNCE_MS`'s precedent so a test can advance the
 * clock by the constant rather than by a copied literal.
 */
export const REFRESH_POLL_INTERVAL_MS = 1000
export const REFRESH_POLL_LIMIT = 120

/** The poll budget, in minutes, for the prose rather than for the code. */
export const POLL_BUDGET_MINUTES = (REFRESH_POLL_INTERVAL_MS * REFRESH_POLL_LIMIT) / 60_000

/** What a failed row names when the snapshot's own row carries no flags. */
export const NO_SOURCE_FLAGS: readonly Flag[] = ['unverified', 'all_sources_failed']

/** The snapshot's row for one series, or `null` for a run that has not reached it yet. */
export function seriesRow(
  snapshot: RefreshSnapshotOut,
  slug: string,
): RefreshSeriesRowOut | null {
  return snapshot.series.find((row) => row.slug === slug) ?? null
}

/**
 * The explanation ids for a set of flags.
 *
 * Unknown flags are dropped rather than guessed at: `ExplanationId` is total, so `flag:<name>` for a
 * flag this build has never heard of would be a lookup with no entry. The flag is still *named* in
 * the sentence, through `humanise`, which is what the rail does with the same drift.
 */
export function flagExplanations(flags: readonly string[]): readonly ExplanationId[] {
  return flags
    .filter((flag): flag is Flag => (FLAGS as readonly string[]).includes(flag))
    .map((flag): ExplanationId => `flag:${flag}`)
}

/**
 * What the poll knows about one run.
 *
 * `runId` is echoed back rather than left implicit, so a consumer can tell a state that belongs to
 * the run it is watching from one left over by the previous run — the trap a settle-once effect has
 * to avoid when a person refreshes twice without reloading the page.
 */
export interface RefreshRunState {
  /** The run this state belongs to, or `null` when nothing is being watched. */
  readonly runId: number | null
  /** The newest snapshot read, including the intermediate ones of a live run. */
  readonly snapshot: RefreshSnapshotOut | null
  /** Why the snapshot could not be read, when it could not. Never conflated with the run failing. */
  readonly failure: ApiFailure | null
  /** Whether the poll stopped because the budget ran out with the run still open. */
  readonly expired: boolean
  /** Whether the poll has stopped for any reason: a closed run, a failed read, or the budget. */
  readonly settled: boolean
}

/** Nothing being watched: the state of a panel that has not started a run. */
export const IDLE_REFRESH_RUN: RefreshRunState = {
  runId: null,
  snapshot: null,
  failure: null,
  expired: false,
  settled: false,
}

/**
 * Poll one run until it closes, a read fails, or the budget runs out.
 *
 * `runId === null` reads nothing at all — not an ignored request, none — which is what keeps the
 * header panel silent until somebody presses Refresh. The returned object is a snapshot of the state
 * rather than a callback API: the two surfaces that use this hook differ only in what they render,
 * so the differences belong in the render.
 */
export function useRefreshRun(runId: number | null): RefreshRunState {
  const [state, setState] = useState<RefreshRunState>(IDLE_REFRESH_RUN)

  useEffect(() => {
    // A null run id reads nothing at all — not an ignored request, none. The state below is left
    // alone rather than cleared: a *set* here would be a synchronous write in an effect, and the
    // return value masks it instead, which is the same answer with one render fewer.
    if (runId === null) return
    let ignore = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let polls = 0

    const tick = (): void => {
      void refreshSnapshot(runId).then((result) => {
        if (ignore) return
        if (!result.ok) {
          setState({ runId, snapshot: null, failure: result.error, expired: false, settled: true })
          return
        }
        const snapshot = result.data
        // Both halves of "still running": a closed run keeps a stale `running` status for a
        // crashed-but-open row, and `finished_at` is the evidence that it closed (plan R5).
        if (snapshot.status === 'running' && snapshot.finished_at === null) {
          polls += 1
          if (polls >= REFRESH_POLL_LIMIT) {
            setState({ runId, snapshot, failure: null, expired: true, settled: true })
            return
          }
          setState({ runId, snapshot, failure: null, expired: false, settled: false })
          timer = setTimeout(tick, REFRESH_POLL_INTERVAL_MS)
          return
        }
        setState({ runId, snapshot, failure: null, expired: false, settled: true })
      })
    }

    tick()
    return () => {
      ignore = true
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [runId])

  // The state is keyed by its run, and this is where that pays: a state left over from run 7 can
  // never be read as run 8's — the caller gets a fresh "just started" answer until the first of the
  // new run's reads lands. Nothing of the previous run is inherited, which is what makes a second
  // refresh in one page load correct.
  if (runId === null) return IDLE_REFRESH_RUN
  if (state.runId !== runId) {
    return { runId, snapshot: null, failure: null, expired: false, settled: false }
  }
  return state
}
