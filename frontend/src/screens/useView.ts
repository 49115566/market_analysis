// The view-ownership pattern, extracted: one `ViewState`, one URL mirror, one fetch per result slot
// and one debounced write-back — the four things every tab of phase 7 needs and none of them should
// spell for itself (plan D4).
//
// It is extracted from `OverviewTab`, where the pattern was written once and proved by that tab's
// tests. The point of the extraction is not brevity: four copies of a fetch effect with an `ignore`
// flag are four places for a dependency list to go incomplete, and a dependency list that is one
// field short re-requests on every keystroke. Four decisions shape this file, and the first three
// are the ones `OverviewTab`'s header states for the tab:
//
// 1. **The URL is the view's storage, and `replace` is how it is written.** Each change rewrites
//    `?<toQuery(view)>` with `history.replaceState` (via `navigate(..., { replace: true })`), so a
//    slider drag does not flood the back stack; the cost, accepted in the plan (§9 Q2), is that
//    Back does not undo a control. The write is guarded by comparing against `pathname + search`,
//    so the effect cannot storm: after a write the location already equals the target and the next
//    pass is a no-op — including `StrictMode`'s second mount and the re-render a popstate causes.
//
// 2. **The query string is the identity of a request.** `useSlot` depends on `toQuery(view)` — a
//    string — rather than on the `view` object, and parses it back with `fromQuery` *inside* the
//    effect. That is what makes the dependency list complete and stable: an object literal rebuilt
//    every render would re-request on every keystroke, which is the storm decision 2 exists to
//    prevent. Consequently a loader must be a module-level function (`series`, `stats`,
//    `loadEpisodesBoth`), never a closure built during render — an inline arrow is a new identity
//    every render and has the same effect as passing the object.
//
// 3. **The tab id is a parameter, not a literal.** The mirror writes `href(marketId, tab, query)`,
//    so this one hook serves all five tabs; a tab that wrote `/overview` from the peaks screen would
//    fight `TabStrip` and loop. `useView.test.ts` renders with a non-overview tab to pin it.
//
// 4. **A slot keeps its previous payload while a request is pending, and drops it on any failure.**
//    A curve that is one window behind is better than a flash of nothing, while a curve drawn for a
//    window the server refused is worse than no curve. "Any failure" is deliberate and is today's
//    behaviour in `OverviewTab` (`OverviewTab.test.tsx` pins it with a 500): the finer distinction —
//    a *refusal* clears while a *rejected* request leaves the stale curve up — would be a behaviour
//    change, and it belongs with a tab that shows stale-while-error rather than with a
//    behaviour-preserving extraction.
//
// What deliberately stayed behind in `OverviewTab`: `readoutLines` and its labels, `caveatFor`, the
// two honest-absence sentences, `hasNothing` itself (every tab decides what it has to ask for) and
// the whole render. What moved to `episodeSelection.ts` is the D5 pair, `episodesFor` /
// `episodesQueryView`, because picking the right episode table is not about owning a view.

import { useCallback, useEffect, useRef, useState } from 'react'

import { episodes, settings } from '../api/client'
import type {
  ApiFailure,
  ApiResult,
  EpisodesResponse,
  IsoDate,
  MarketRow,
  ViewState,
} from '../api/types'
import { VIEW_FIELDS } from '../api/types'
import { crashDefaultFor } from '../controls/ControlBar'
import { fromQuery, toQuery } from '../controls/view'
import { href, navigate, type TabId } from '../shell/router'

/** How long a drag is allowed to settle before it becomes a request (plan R4). */
export const DRAG_DEBOUNCE_MS = 120

/**
 * What one request's result looks like: a payload, a refusal, or neither yet.
 *
 * There is no separate `loading` flag on purpose. "Nothing yet" is `data === null && error ===
 * null`, which cannot disagree with the payload, and which lets `useSlot` call `setState` only from
 * a resolved promise — never synchronously, which is the shape a lint rule (rightly) refuses.
 *
 * `data` survives a pending request and is dropped by a failure, for the reason in decision 4.
 */
export interface Slot<T> {
  readonly data: T | null
  readonly error: ApiFailure | null
}

/** The one empty slot; `never` is assignable to every payload, so no cast is needed per slot. */
export const EMPTY: Slot<never> = { data: null, error: null }

/** Whether a slot has neither answered nor failed yet. */
export function isPending(slot: Slot<unknown>): boolean {
  return slot.data === null && slot.error === null
}

/**
 * A lookup from a view field to the sentence a 422 named for it, or a function that always
 * returns `null` when there was no refusal.
 *
 * `ApiProblem.field` is the query parameter (`basis`), which is also the `ViewState` key — the
 * backend's names are the view's names on purpose (D7). A field a tab has no control for is
 * ignored here rather than trusted: `smooth`, for instance, is a view field §4.2 ships no control
 * for, so a refusal naming it belongs in the page-level sentence, not on a picker that is absent.
 */
export function problemLookup(
  failure: ApiFailure | null,
): (field: keyof ViewState) => string | null {
  if (failure === null || failure.kind !== 'refusal' || failure.problems.length === 0) {
    return () => null
  }
  const byField = new Map<keyof ViewState, string>()
  const known = new Set<string>(VIEW_FIELDS)
  for (const problem of failure.problems) {
    const field = problem.field
    if (field === null || !known.has(field)) continue
    if (!byField.has(field as keyof ViewState)) {
      byField.set(field as keyof ViewState, problem.msg)
    }
  }
  return (field) => byField.get(field) ?? null
}

/**
 * The sentence to render beside the pickers for one screen's failures.
 *
 * The order is the order of consequence: a refused series explains the blank chart, so it wins; a
 * refused stats read explains the missing readout; a refused episode read explains the missing
 * shading. `null` when everything succeeded (or is still loading), so the component has one place
 * to decide whether a refusal is on screen.
 *
 * Variadic rather than a fixed triple: the Peaks & crashes tab reads a different set of slots
 * (episodes and peaks, no stats), and a three-argument helper would force a second copy of this
 * expression — the drift the extraction exists to prevent. Callers pass their slots in that order.
 */
export function refusalOf(...slots: readonly Slot<unknown>[]): ApiFailure | null {
  for (const slot of slots) {
    if (slot.error !== null) return slot.error
  }
  return null
}

export interface UseViewOptions {
  /** The routed market, which is half of every URL the mirror writes. */
  readonly marketId: string
  /** The tab this screen *is*, so its writes land on its own URL rather than on `/overview`. */
  readonly tab: TabId
  /** The route's query string (`''` or `?…`), which is where the view lives. */
  readonly search: string
}

export interface ViewControls {
  readonly view: ViewState
  /** `toQuery(view)` — the identity of the request, passed to each `useSlot`. */
  readonly query: string
  /** Merge the fields one control changed. Never a whole-view replacement. */
  patch(next: Partial<ViewState>): void
}

/**
 * Own one tab's `ViewState` and mirror it into the URL.
 *
 * Seeded **once** from `search`: the mount is the read, and every later change comes from a
 * control, so a reader never sees their own edit round-tripped back through `fromQuery` and
 * normalised. There is deliberately no re-sync when `search` changes — a tab switch unmounts this
 * hook and a remount re-seeds it, so a re-sync effect would only add a pass that can disagree with
 * the one in flight.
 */
export function useView({ marketId, tab, search }: UseViewOptions): ViewControls {
  const [view, setView] = useState<ViewState>(() => fromQuery(search))
  const query = toQuery(view)

  const patch = useCallback((next: Partial<ViewState>) => {
    setView((previous) => ({ ...previous, ...next }))
  }, [])

  useEffect(() => {
    const target = href(marketId, tab, query === '' ? '' : `?${query}`)
    const current = `${window.location.pathname}${window.location.search}`
    // The location is the guard: after the replace, `current` equals `target` and every later pass
    // is a no-op — including `StrictMode`'s second mount and the re-render the popstate causes.
    if (current === target) return
    navigate(target, { replace: true })
  }, [marketId, tab, query])

  return { view, query, patch }
}

/**
 * A loader in the shape `useSlot` takes: a client function, called with the market and the view
 * parsed back out of the query string.
 *
 * Module-level on purpose — see decision 2. `series`, `stats` and `loadEpisodesBoth` all satisfy
 * this by construction, which is why a caller passes them rather than wrapping them.
 */
export type SlotLoader<T> = (marketId: string, view: ViewState) => Promise<ApiResult<T>>

/**
 * Fetch one result slot whenever the query string changes, and keep it independent of its
 * neighbours: a failed `stats` must not blank the chart, and a refused `series` must not hide the
 * bar. Each slot keeps its own data and its own failure, and a renderer shows whatever is available.
 *
 * `enabled: false` issues **no request at all** — not an ignored one. That is the `hasNothing`
 * short-circuit (plan D12/R6): a `yield` market is refused by every analysis route and a
 * never-ingested one has no rows, so asking would turn an honest absence into three refusals.
 * `useView.test.ts` asserts zero `fetch` calls rather than asserting the panel, which is what makes
 * it a check on the request and not on the rendering.
 */
export function useSlot<T>(
  enabled: boolean,
  marketId: string,
  query: string,
  load: SlotLoader<T>,
): Slot<T> {
  const [state, setState] = useState<Slot<T>>(EMPTY as Slot<T>)

  useEffect(() => {
    if (!enabled) return
    let ignore = false
    void load(marketId, fromQuery(query)).then((result) => {
      // The `ignore` flag, not an `AbortController`: a superseded request is allowed to finish and
      // its answer is dropped, so a slow response cannot overwrite a newer one.
      if (ignore) return
      setState(
        result.ok ? { data: result.data, error: null } : { data: null, error: result.error },
      )
    })
    return () => {
      ignore = true
    }
  }, [enabled, marketId, query, load])

  return state
}

/**
 * The asset class' crash default from `GET /api/settings`, or `null` while it is unknown.
 *
 * A failure here is not a failure of the screen: `ControlBar`'s slider disables itself when there is
 * no default (its decision 3), which is why this stores only the number and no error — a fabricated
 * 20 % for a currency would be worse than a disabled slider.
 *
 * Keyed on the market's **id and asset class** rather than on the market object: a row is a fresh
 * object on every `/api/markets` read, so an object dependency would re-request on every refresh.
 */
export function useCrashDefault(enabled: boolean, market: MarketRow): number | null {
  const [crashDefault, setCrashDefault] = useState<number | null>(null)
  const { id, asset_class: assetClass } = market

  useEffect(() => {
    if (!enabled) return
    let ignore = false
    void settings({ market: id }).then((result) => {
      if (ignore || !result.ok) return
      setCrashDefault(crashDefaultFor(result.data.crash_defaults.thresholds, assetClass))
    })
    return () => {
      ignore = true
    }
  }, [enabled, id, assetClass])

  return crashDefault
}

/**
 * Drag-to-zoom, debounced: the callback a chart's `onWindowChange` receives, which writes one
 * `start`/`end` pair after the gesture settles rather than one per emitted frame (plan R4).
 *
 * The timer is a ref, so emitting does not re-render; the cleanup clears a pending timer on unmount
 * so a drag that ends after the tab is gone writes nothing.
 */
export function useWindowChange(
  patch: (next: Partial<ViewState>) => void,
): (start: IsoDate, end: IsoDate) => void {
  const dragTimer = useRef<number | null>(null)

  const onWindowChange = useCallback(
    (start: IsoDate, end: IsoDate) => {
      if (dragTimer.current !== null) window.clearTimeout(dragTimer.current)
      dragTimer.current = window.setTimeout(() => {
        dragTimer.current = null
        patch({ start, end })
      }, DRAG_DEBOUNCE_MS)
    },
    [patch],
  )

  useEffect(
    () => () => {
      if (dragTimer.current !== null) window.clearTimeout(dragTimer.current)
    },
    [],
  )

  return onWindowChange
}

/**
 * `GET /api/markets/{id}/episodes?both=true`, as a `SlotLoader`.
 *
 * The one spelling of the request D5 turns on: both crash definitions in one response is what lets
 * the switch be served from `alternate` instead of a round trip, and a tab that forgot the flag
 * would still *render* — with an empty table and no error — so the flag is worth naming once.
 */
export function loadEpisodesBoth(
  marketId: string,
  view: ViewState,
): Promise<ApiResult<EpisodesResponse>> {
  return episodes(marketId, view, { both: true })
}
