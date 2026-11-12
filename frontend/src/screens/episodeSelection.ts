// Which of the two crash definitions' episode tables a view is looking at, and which one it asked
// for. Two pure functions with no React and no `fetch`, so four tabs can share one reading of D5:
//
// **`/episodes?both=true` is fetched under the default crash *kind*.** D5 buys an instant flip
// between the two definitions, and it only pays if flipping the switch does not re-request:
// `episodesFor` therefore reads the payload's own table when its `view.crash` agrees with the
// current one and the `alternate` table when it does not. A changed threshold still re-requests,
// because a threshold changes which episodes exist.
//
// `episodesQueryView` is the other half of that pair and must be read beside it: it is the view the
// *request* is made under, so the key the request is sent with and the view `episodesFor` is asked
// about can disagree about exactly one field and nothing else.
//
// Why this is a module rather than four copies: the Peaks & crashes tab (milestone 6) renders the
// same table from the same payload, and a second reading of "primary or alternate, with whose
// threshold" is a second place for a label to end up on the wrong definition's rows.

import type { EpisodeOut, EpisodesResponse, ViewState } from '../api/types'
import { DEFAULT_VIEW } from '../api/types'

/** The episode table the current crash definition actually produced. */
export interface EpisodeSelection {
  readonly episodes: readonly EpisodeOut[]
  /** The threshold the selected definition used: a fraction, or `null` under `volatility`. */
  readonly threshold: number | null
  /** The multiple the selected definition used, or `null` under `percentage`. */
  readonly volatilityK: number | null
}

/**
 * Pick the episode table that belongs to the current crash definition.
 *
 * The request is made with `both=true`, so the payload holds both definitions' tables and the two
 * fields that record how each was found. The primary table is the one the *request's* view named;
 * `alternate` is the other. When the current view names a different definition from the request's,
 * the alternate is the right answer — and using it is what makes the switch instant instead of a
 * round trip (plan D5).
 *
 * A payload recorded without `both=true` has `alternate: null`; then the only honest answer for a
 * definition it did not compute is an empty list, never the other definition's episodes under a
 * borrowed label.
 */
export function episodesFor(
  payload: EpisodesResponse | null,
  view: ViewState,
): EpisodeSelection {
  if (payload === null) return { episodes: [], threshold: null, volatilityK: null }
  if (payload.view.crash === view.crash) {
    return {
      episodes: payload.episodes,
      threshold: payload.threshold,
      volatilityK: payload.volatility_k,
    }
  }
  const alternate = payload.alternate
  if (alternate === null) return { episodes: [], threshold: null, volatilityK: null }
  return {
    episodes: alternate.episodes,
    threshold: alternate.threshold,
    volatilityK: alternate.volatility_k,
  }
}

/**
 * The view an episodes request is made under: the crash *kind* pinned to the default.
 *
 * Everything else — the window, the threshold, the multiple — is left exactly as the view has it,
 * because those change which episodes exist. Only the kind is pinned, and only so that switching it
 * is served from `alternate` rather than from a new request. `DEFAULT_VIEW.crash` is the pin rather
 * than a literal `'percentage'` so a changed default moves both together.
 */
export function episodesQueryView(view: ViewState): ViewState {
  return view.crash === DEFAULT_VIEW.crash ? view : { ...view, crash: DEFAULT_VIEW.crash }
}
