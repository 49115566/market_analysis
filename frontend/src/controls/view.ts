// The control bar's view model: one `ViewState`, one `toQuery`/`fromQuery` pair, no second copy.
//
// Milestone 2 already built the view model itself. `api/types.ts` owns the 12-field `ViewState`,
// `DEFAULT_VIEW` and `VIEW_FIELDS`, and `api/client.ts` owns `toQuery`. This module **re-exports**
// all four rather than declaring a second `ViewState` or a second serialiser, because a second
// spelling is a second place for the two to disagree — `api/client.ts`'s own header says the query
// string is built "by one function", and `api/types.ts` says the names are the query parameter
// names with no camelCase mapping for the same reason. A copy here would let the committed
// `client.test.ts` and `backend/tests/test_frontend_view_contract.py` keep passing while the bar
// used a different model, which is exactly the failure D7 exists to prevent.
//
// The genuinely new work is `fromQuery`: the other direction, which reads user-editable URL text.
// It is total by construction — every branch ends in a member of a closed vocabulary or in the
// field's default — so no malformed URL can produce a `ViewState` that `toQuery` then turns into
// `moving_average=NaN`, and nothing here throws.

import {
  DEFAULT_VIEW,
  type Axis,
  type Basis,
  type CrashKind,
  type Currency,
  type Deflation,
  type IsoDate,
  type ViewState,
} from '../api/types'

export { DEFAULT_VIEW, VIEW_FIELDS } from '../api/types'
export type { ViewState } from '../api/types'
export { toQuery } from '../api/client'

// --- The five closed vocabularies, as member lists `fromQuery` can check against ----------------
//
// `api/types.ts` declares these five as unions without a runtime tuple (it keeps tuples for the
// vocabularies that have an order worth keeping: `KEYS`, `PACE_BANDS`, the flags). `fromQuery`
// needs the members at runtime, so the tuples live here — and each is declared `satisfies readonly
// <Union>[]`, which is the house pattern from `types.ts`: a member added to the Python literal and
// forgotten here, or a misspelling here, is a compile error rather than a silently ignored
// parameter. `view.test.ts` asserts every member of each list survives the round trip.

/** `settings.Basis`' members — `types.Basis`. */
const BASIS_VALUES = ['price', 'total_return'] as const satisfies readonly Basis[]

/** `settings.Deflation`' members — `types.Deflation`. */
const DEFLATION_VALUES = ['nominal', 'real'] as const satisfies readonly Deflation[]

/** `settings.Currency`' members — `types.Currency`. */
const CURRENCY_VALUES = ['native', 'usd'] as const satisfies readonly Currency[]

/** `settings.Axis`' members — `types.Axis`. */
const AXIS_VALUES = ['linear', 'log'] as const satisfies readonly Axis[]

/** `settings.CrashKind`' members — `types.CrashKind`. */
const CRASH_VALUES = ['percentage', 'volatility'] as const satisfies readonly CrashKind[]

// --- Parsing helpers, one per field shape ------------------------------------------------------

/** The one date spelling the wire, a `<input type="date">` and the URL all agree on. */
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/

/**
 * Read one query parameter, trimmed; `null` when it is absent.
 *
 * Trimming is uniform rather than per field, because `Number(' ')` is `0`: without it a stray
 * space would quietly mean "a zero-observation window" instead of falling back to the default.
 * An empty value (`?basis=`) is `''` here and every parser treats that as "not set" — which is
 * what an emptied date picker or an unset select produces.
 */
type Parameter = (name: keyof ViewState) => string | null

/**
 * Accept a value only if it is one of `allowed`, otherwise take the fallback.
 *
 * Returns the member found in the list rather than the raw text, so nothing is ever *cast* into a
 * closed union: an outsider (`basis=nonsense`) becomes the default, and the compiler agrees.
 */
function parseChoice<Value extends string>(
  raw: string | null,
  allowed: readonly Value[],
  fallback: Value,
): Value {
  if (raw === null) return fallback
  for (const member of allowed) {
    if (member === raw) return member
  }
  return fallback
}

/**
 * Accept a value only if it parses as a finite number; `null` for absent or unparseable text.
 *
 * `Number('')` is `0` and `Number('0')` is `0`, so the empty check has to come first or an absent
 * parameter would read as a zero. `Number.isFinite` is the guard that keeps `NaN`, `Infinity` and
 * `-Infinity` — all of which `Number` will happily return — out of a `ViewState`, where `toQuery`
 * would republish them as `moving_average=NaN` and the API would 422 on what looks like our bug.
 */
function parseNumber(raw: string | null): number | null {
  if (raw === null || raw === '') return null
  const value = Number(raw)
  return Number.isFinite(value) ? value : null
}

/**
 * Accept an observation window: a finite **integer**, or `null`.
 *
 * `SeriesViewQuery` declares `moving_average: int | None` and `smooth: int | None`, so
 * `moving_average=21.5` is a guaranteed 422. Refusing the shape here means a hand-edited URL reads
 * as "no overlay" instead of as a request the bar would then have to explain. Zero and negative
 * values are **not** refused: `0` is a value a person can pick and the zero-trap tests depend on it
 * surviving, and a non-positive window is the analysis layer's refusal, rendered from the 422.
 */
function parseWindow(raw: string | null): number | null {
  const value = parseNumber(raw)
  return value !== null && Number.isInteger(value) ? value : null
}

/**
 * Accept a calendar date in `YYYY-MM-DD`, or `null`.
 *
 * The shape check is not enough on its own: `Date.parse('2021-02-30T00:00:00Z')` silently rolls
 * forward to 2 March, so a well-shaped impossible date would reach the API as a different day than
 * the URL spells. The round trip through the ISO string is what makes "the date the URL says" and
 * "the date the request means" the same date. `null` for anything else, never an exception.
 */
function parseDate(raw: string | null): IsoDate | null {
  if (raw === null || raw === '' || !ISO_DATE.test(raw)) return null
  const epoch = Date.parse(`${raw}T00:00:00Z`)
  if (Number.isNaN(epoch)) return null
  return new Date(epoch).toISOString().slice(0, 10) === raw ? raw : null
}

// --- The read direction -----------------------------------------------------------------------

/**
 * Read a view out of a query string, inverting `toQuery`.
 *
 * Total: every field is assigned, every branch ends in a default or in a member of a closed
 * vocabulary, and no input throws — this reads text a person can type into the address bar. The
 * rules, each one a test in `view.test.ts`:
 *
 * - an absent, empty or unparseable parameter is that field's value in `DEFAULT_VIEW`;
 * - numbers accept `0` (the trap `toQuery` keeps) and refuse anything non-finite;
 * - observation windows must be integers, because the API's type is `int | None`;
 * - the five vocabularies are checked against their member lists, never cast into the union;
 * - dates are `YYYY-MM-DD` or `null`, including the calendar check above;
 * - unknown parameters are ignored, so `both=true` and a router's own keys are harmless.
 *
 * `fromQuery(toQuery(view))` deep-equals `view` for every representable view, and `fromQuery('')`
 * deep-equals `DEFAULT_VIEW` — which is what lets the URL be the view's only storage.
 *
 * The argument is a query string or a `URLSearchParams`, not a full URL: whether the view lives in
 * the query or the hash is milestone 6's routing decision, and a caller holding a URL passes
 * `url.search`. A leading `?` is accepted because `URLSearchParams` strips it, which is what makes
 * `location.search` work without a caller-side `slice(1)`.
 */
export function fromQuery(query: string | URLSearchParams): ViewState {
  const params = typeof query === 'string' ? new URLSearchParams(query) : query
  const read: Parameter = (name) => {
    const value = params.get(name)
    return value === null ? null : value.trim()
  }

  return {
    basis: parseChoice(read('basis'), BASIS_VALUES, DEFAULT_VIEW.basis),
    deflation: parseChoice(read('deflation'), DEFLATION_VALUES, DEFAULT_VIEW.deflation),
    currency: parseChoice(read('currency'), CURRENCY_VALUES, DEFAULT_VIEW.currency),
    start: parseDate(read('start')),
    end: parseDate(read('end')),
    rebase_at: parseDate(read('rebase_at')),
    moving_average: parseWindow(read('moving_average')),
    smooth: parseWindow(read('smooth')),
    axis: parseChoice(read('axis'), AXIS_VALUES, DEFAULT_VIEW.axis),
    crash: parseChoice(read('crash'), CRASH_VALUES, DEFAULT_VIEW.crash),
    crash_threshold: parseNumber(read('crash_threshold')),
    volatility_k: parseNumber(read('volatility_k')) ?? DEFAULT_VIEW.volatility_k,
  }
}
