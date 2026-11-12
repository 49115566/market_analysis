// The one place the browser talks to the API.
//
// Eight functions, one per route the shell reads, and one internal `request` that every one of them
// goes through. The rules this module exists to enforce:
//
// 1. **Nothing outside this file calls `fetch`.** A screen that reached for the network itself
//    would build its own URL and its own error handling, and the two would drift from these.
// 2. **Nothing here throws into React.** Every function resolves to an `ApiResult`: the caller
//    branches on `ok` instead of wrapping a component in a `try`/`catch`.
// 3. **The query string is built from a `ViewState` by one function.** `toQuery` omits any field
//    equal to `DEFAULT_VIEW` and any `null`, so the default view is the bare path and a request
//    that differs from the default says so in exactly the parameters that differ. The predicate is
//    equality-with-default, never truthiness: `crash_threshold: 0` and `moving_average: 0` are
//    values a person can pick, and `volatility_k: 1.5` is the default that must not be sent.
// 4. **One fetch path, with or without a body.** The backtest is the only `POST`, and it goes
//    through the same `request` as the seven `GET`s so its refusals reach the same parser: a 422
//    about a body field must render as the server's own sentence exactly as a 422 about a query
//    parameter does. A second `fetch` call for one route is the drift clause 1 exists to prevent.
//
// URLs are relative (`/api/...`) because `vite.config.ts` proxies `/api` to the backend in dev and
// the built shell is served by the same process in production. There is no base URL to configure.

import {
  DEFAULT_VIEW,
  VIEW_FIELDS,
  type ApiFailure,
  type ApiProblem,
  type ApiResult,
  type BacktestRequestIn,
  type BacktestResponse,
  type EpisodesResponse,
  type MarketsResponse,
  type PaceResponse,
  type PeaksResponse,
  type SeriesResponse,
  type SettingsResponse,
  type StatsResponse,
  type ViewState,
} from './types'

/** The prefix every route shares; `vite.config.ts` proxies it to the backend. */
const API_PREFIX = '/api'

/**
 * The optional selectors that are deliberately **not** view fields.
 *
 * `both` chooses which episodes payload to build rather than which computation to run, so the
 * backend keeps it out of the cache key (`EpisodesViewQuery`'s docstring) — it is a separate
 * argument here for the same reason. `market` scopes the settings read and is likewise a selector
 * rather than a setting.
 */
export interface EpisodesOptions {
  readonly both?: boolean
}

export interface SettingsOptions {
  readonly market?: string
}

/**
 * Serialise a view as a query string, omitting everything equal to the default.
 *
 * Returns `''` for `DEFAULT_VIEW`, which is what makes the default request the bare path. Field
 * order is `VIEW_FIELDS`' order, so two equal views always produce byte-identical strings — a
 * property the tests and the fixtures' round-trip check both rely on.
 */
export function toQuery(view: ViewState): string {
  const params = new URLSearchParams()
  for (const name of VIEW_FIELDS) {
    const value = view[name]
    if (value === null || value === DEFAULT_VIEW[name]) continue
    params.set(name, String(value))
  }
  return params.toString()
}

/** `GET /api/markets` — every registry entry in registry order, the rail's whole payload. */
export function markets(view: ViewState): Promise<ApiResult<MarketsResponse>> {
  return request<MarketsResponse>('/markets', toQuery(view))
}

/** `GET /api/markets/{id}/series` — the curve under the view. */
export function series(
  marketId: string,
  view: ViewState,
): Promise<ApiResult<SeriesResponse>> {
  return request<SeriesResponse>(`/markets/${encodeURIComponent(marketId)}/series`, toQuery(view))
}

/** `GET /api/markets/{id}/stats` — the 18 statistics and the window they were computed over. */
export function stats(marketId: string, view: ViewState): Promise<ApiResult<StatsResponse>> {
  return request<StatsResponse>(`/markets/${encodeURIComponent(marketId)}/stats`, toQuery(view))
}

/**
 * `GET /api/markets/{id}/episodes` — the crash episodes, oldest first.
 *
 * `both: true` adds the other crash definition's table to the response at the cost of a second
 * pipeline run, which is why it defaults to omitted: a caller that offers no switch should not pay
 * for it.
 */
export function episodes(
  marketId: string,
  view: ViewState,
  options: EpisodesOptions = {},
): Promise<ApiResult<EpisodesResponse>> {
  const query = toQuery(view)
  const both = options.both === true ? 'both=true' : ''
  return request<EpisodesResponse>(
    `/markets/${encodeURIComponent(marketId)}/episodes`,
    joinQuery(query, both),
  )
}

/** `GET /api/markets/{id}/pace` — buy pace and sell urgency, each with its "why" breakdown. */
export function pace(marketId: string, view: ViewState): Promise<ApiResult<PaceResponse>> {
  return request<PaceResponse>(`/markets/${encodeURIComponent(marketId)}/pace`, toQuery(view))
}

/**
 * `GET /api/markets/{id}/peaks` — the all-time high and one peak/trough row per calendar window.
 *
 * The width of the window is the server's constant and travels back in `window_years`; there is no
 * parameter for it here because it changes the numbers and the analysis cache does not key on it.
 */
export function peaks(marketId: string, view: ViewState): Promise<ApiResult<PeaksResponse>> {
  return request<PeaksResponse>(`/markets/${encodeURIComponent(marketId)}/peaks`, toQuery(view))
}

/**
 * `POST /api/markets/{id}/backtest` — one backtest's terms, its curves and the comparison.
 *
 * The only write in this module, and it goes through the same `request` as everything else. The
 * view still rides the **query string** (`post_backtest` takes it as a `Query()` model) while the
 * plan rides the body, so a backtest is `?basis=…` plus `{"mode": …}` rather than one or the other.
 *
 * The parameter is named `body` rather than `request`: `request` is this module's fetch function,
 * and a parameter of that name would shadow it inside the one place that has to call it.
 *
 * Validation is the server's. A `lump_sum` body with no `lump_sum_date`, a non-zero `tax_rate` or a
 * `start` past the last observation answers a 422 whose sentence is meant to be rendered verbatim,
 * so nothing here refuses a body before it is sent.
 */
export function backtest(
  marketId: string,
  view: ViewState,
  body: BacktestRequestIn,
): Promise<ApiResult<BacktestResponse>> {
  return request<BacktestResponse>(
    `/markets/${encodeURIComponent(marketId)}/backtest`,
    toQuery(view),
    { method: 'POST', body },
  )
}

/**
 * `GET /api/settings` — policy, crash defaults, backtest terms, resolved thresholds, masked keys.
 *
 * `market` scopes the threshold block to one market's resolved overrides; its absence is the
 * global scope, which is the backend's own spelling of the same choice.
 */
export function settings(options: SettingsOptions = {}): Promise<ApiResult<SettingsResponse>> {
  const market = options.market === undefined ? '' : `market=${encodeURIComponent(options.market)}`
  return request<SettingsResponse>('/settings', market)
}

/** Join the non-empty pieces of a query string, so no caller has to think about the `&`. */
function joinQuery(first: string, second: string): string {
  if (first === '') return second
  if (second === '') return first
  return `${first}&${second}`
}

/**
 * A write: the only non-GET shape this module will send.
 *
 * Modelled as a discriminated shape rather than a loose `{method?, body?}` bag so that "GET with a
 * body" is unrepresentable — `fetch` rejects that combination outright, and a bag would let a caller
 * write it and fail at runtime instead. `undefined` in `request`'s third position means GET.
 */
interface JsonPost {
  readonly method: 'POST'
  readonly body: unknown
}

/**
 * Perform one request and map its outcome onto an `ApiResult`.
 *
 * The three failure kinds are decided here and nowhere else: a rejected promise is `network`, a
 * 404/409/422 is a `refusal` (the server's sentence is the payload worth rendering), and every
 * other non-2xx — or a 2xx whose body is not JSON — is `unexpected`.
 *
 * `post` absent is a GET, and a GET carries no `Content-Type`: only a request with a body has one,
 * and the body is serialised in this one place so there is no second JSON encoder to drift.
 */
async function request<T>(
  path: string,
  query: string,
  post?: JsonPost,
): Promise<ApiResult<T>> {
  const url = query === '' ? `${API_PREFIX}${path}` : `${API_PREFIX}${path}?${query}`
  let response: Response
  try {
    response = await fetch(url, initFor(post))
  } catch (error) {
    // `fetch` rejects only when the request never completed: DNS, offline, a refused connection.
    return {
      ok: false,
      error: {
        kind: 'network',
        message: error instanceof Error ? error.message : 'The request could not be sent.',
      },
    }
  }

  if (response.status === 404 || response.status === 409 || response.status === 422) {
    return { ok: false, error: await refusal(response) }
  }
  if (!response.ok) {
    return { ok: false, error: await unexpected(response) }
  }

  try {
    return { ok: true, data: (await response.json()) as T }
  } catch {
    // A 200 whose body is not JSON is a contract break, not a refusal: report it as such rather
    // than letting a parse error escape into a component.
    return {
      ok: false,
      error: {
        kind: 'unexpected',
        status: response.status,
        message: `${path}: the response body was not JSON.`,
      },
    }
  }
}

/**
 * The `fetch` init for one call: a bare `Accept` read, or a JSON post.
 *
 * `Content-Type` is added **only** with a body — a GET carrying one is meaningless — and the body
 * is serialised here, the single place this module encodes JSON for the wire.
 */
function initFor(post: JsonPost | undefined): RequestInit {
  if (post === undefined) return { headers: { Accept: 'application/json' } }
  return {
    method: post.method,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(post.body),
  }
}

/**
 * Turn a 404/409/422 into one refusal, accepting **both** spellings of `detail`.
 *
 * The app's four exception handlers answer `{"detail": "<sentence>"}` — that is every 404, the
 * `NotAnalysable` 409 and the `ValueError` 422 — while a pydantic `RequestValidationError` answers
 * `{"detail": [{type, loc, msg}, ...]}`. Both reach a client through the same three statuses, so a
 * parser that handled only one shape would turn half of a person's own edits into "unexpected".
 *
 * The array form is pruned to `type`/`loc`/`msg` and gains a `field`: the query parameter the
 * locator names, so the control bar can point at the picker that was just moved.
 */
async function refusal(response: Response): Promise<ApiFailure> {
  const status = response.status as 404 | 409 | 422
  const body = await jsonOrNull(response)
  const detail = isRecord(body) ? body['detail'] : undefined

  if (typeof detail === 'string') {
    return { kind: 'refusal', status, message: detail, problems: [] }
  }
  if (Array.isArray(detail)) {
    const problems: ApiProblem[] = []
    for (const entry of detail) {
      const problem = toProblem(entry)
      if (problem !== null) problems.push(problem)
    }
    return {
      kind: 'refusal',
      status,
      message: problems.length === 0 ? refusalFallback(response) : describe(problems),
      problems,
    }
  }
  // A refusal with no `detail` this parser understands: keep the status, and say what was answered
  // rather than inventing a sentence.
  return { kind: 'refusal', status, message: refusalFallback(response), problems: [] }
}

/** A 404/409/422 body's fallback sentence, for the impossible case of no usable `detail`. */
function refusalFallback(response: Response): string {
  return response.statusText === ''
    ? `The API refused the request (status ${response.status}).`
    : response.statusText
}

/** Compose one sentence from a problem list, naming the field when the locator named one. */
function describe(problems: readonly ApiProblem[]): string {
  return problems
    .map((problem) => (problem.field === null ? problem.msg : `${problem.field}: ${problem.msg}`))
    .join('; ')
}

/** Narrow one pydantic error entry to the fields this client renders, dropping the rest. */
function toProblem(entry: unknown): ApiProblem | null {
  if (!isRecord(entry)) return null
  const loc: (string | number)[] = []
  const rawLoc = entry['loc']
  if (Array.isArray(rawLoc)) {
    for (const part of rawLoc) {
      if (typeof part === 'string' || typeof part === 'number') loc.push(part)
    }
  }
  const first = loc.at(0)
  const second = loc.at(1)
  return {
    type: typeof entry['type'] === 'string' ? entry['type'] : 'unknown',
    loc,
    msg: typeof entry['msg'] === 'string' ? entry['msg'] : '',
    field: first === 'query' && typeof second === 'string' ? second : null,
  }
}

/** Turn any other failure into one `unexpected`, still preferring the server's own sentence. */
async function unexpected(response: Response): Promise<ApiFailure> {
  const body = await jsonOrNull(response)
  const detail = isRecord(body) ? body['detail'] : undefined
  const message =
    typeof detail === 'string'
      ? detail
      : response.statusText === ''
        ? `The API answered ${response.status}.`
        : response.statusText
  return { kind: 'unexpected', status: response.status, message }
}

/** Parse a body, or `null` when it is not JSON. Never throws — a body is evidence, not a promise. */
async function jsonOrNull(response: Response): Promise<unknown> {
  try {
    return await response.json()
  } catch {
    return null
  }
}

/** A plain-object check, because `typeof null === 'object'` and arrays are not records. */
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
