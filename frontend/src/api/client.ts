// The one place the browser talks to the API.
//
// Nineteen functions, one per route the shell reads and writes, and one internal `request` that
// every one of them goes through. The rules this module exists to enforce:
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
// 4. **One fetch path, with or without a body.** Ten reads and nine writes go through the same
//    `request`, so a 409 about a market and a 422 about a body field reach the same parser: a
//    refusal must render as the server's own sentence exactly as a refusal about a query parameter
//    does. A second `fetch` call for one route is the drift clause 1 exists to prevent. The split is
//    by **method**, and one member of the nine is worth naming: `backtest` is a *read* expressed as
//    a `POST` (the view rides the query, the plan rides the body), so it is the ninth write by
//    method rather than a second kind of request.
// 5. **A write is one of three methods and its body is optional.** `JsonWrite` carries
//    `POST`/`PUT`/`DELETE` and a body only when the route takes one, so `DELETE /api/settings/keys/
//    {provider}` and the bodyless `POST /api/settings/keys/{provider}/test` are the same shape a
//    `PUT /api/settings/thresholds` is, minus the body — and a 204 is a *successful empty answer*
//    rather than a parse failure, because `response.json()` rejects on an empty body.
//
// URLs are relative (`/api/...`) because `vite.config.ts` proxies `/api` to the backend in dev and
// the built shell is served by the same process in production. There is no base URL to configure.

import {
  DEFAULT_VIEW,
  VIEW_FIELDS,
  type ApiFailure,
  type ApiProblem,
  type ApiResult,
  type BacktestDefaultsIn,
  type BacktestDefaultsOut,
  type BacktestRequestIn,
  type BacktestResponse,
  type CompareResponse,
  type EpisodesResponse,
  type HealthResponse,
  type KeyIn,
  type KeyTestOut,
  type MarketAddedOut,
  type MaskedKeyOut,
  type MarketIn,
  type MarketsResponse,
  type PaceResponse,
  type PeaksResponse,
  type RefreshRequestIn,
  type RefreshSnapshotOut,
  type RefreshStartedOut,
  type SeriesResponse,
  type SettingsResponse,
  type StatsResponse,
  type ThresholdsIn,
  type ThresholdsResetOut,
  type ThresholdsWrittenOut,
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

// --- Process health: `GET /api/health` ---------------------------------------------------------

/**
 * `GET /api/health` — is the process up, how old is the data, and is any of it stale.
 *
 * First in this file because it is first in `backend/tests/test_api_contracts.py`'s
 * `DECLARED_ROUTES`, and a reader comparing the two should not have to hunt.
 *
 * The empty query is what makes this the bare path, exactly as `markets` is: `request` appends a
 * query string only when there is one, so nothing here can produce a trailing `?`.
 */
export function health(): Promise<ApiResult<HealthResponse>> {
  return request<HealthResponse>('/health', '')
}

// --- The rail and the tabs: `GET /api/markets` and the five analysis routes ----------------------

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
 * It goes through the same `request` as everything else. The view still rides the **query string**
 * (`post_backtest` takes it as a `Query()` model) while the plan rides the body, so a backtest is
 * `?basis=…` plus `{"mode": …}` rather than one or the other.
 *
 * The parameter is named `body` rather than `request`: `request` is this module's fetch function,
 * and a parameter of that name would shadow it inside the one place that has to call it. Every
 * write below takes the same name for the same reason — `refresh`'s milestone spelling is
 * `refresh(request)`, which does not compile.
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
  return request<SettingsResponse>('/settings', marketQuery(options.market))
}

// --- The compare view: `GET /api/compare` ------------------------------------------------------

/**
 * `GET /api/compare` — the overlay, the correlation matrix and the crash timeline for one selection.
 *
 * `markets` is joined **by hand** rather than handed to `URLSearchParams.set`: a list passed as one
 * value would be percent-encoded into `markets=a%2Cb%2Cc`. The server would still split it — its
 * validator splits each element on commas — so the code would work while the route assertion
 * (`markets=a,b,c`) failed. Each slug is encoded individually, so a slug with a space or a slash
 * survives; the separator in the middle is a deliberate literal comma.
 *
 * The list is appended **after** the view's fields, matching how `episodes` appends `both=true`: the
 * view's own order is `VIEW_FIELDS`, and anything that string-compares a URL (a test, a link) then
 * has one stable order rather than two.
 *
 * The backend refuses a list of one with a 422, a yield or never-landed market with a 409 naming it,
 * and an unknown slug with a 404 — the picker excludes those cases, so a hand-edited URL is what
 * reaches the refusals.
 */
export function compare(
  marketIds: readonly string[],
  view: ViewState,
): Promise<ApiResult<CompareResponse>> {
  const joined = marketIds.map((marketId) => encodeURIComponent(marketId)).join(',')
  const selection = `markets=${joined}`
  return request<CompareResponse>('/compare', joinQuery(toQuery(view), selection))
}

// --- The add-market flow: `POST /api/markets`, and the health it reports -------------------------

/**
 * `POST /api/markets` — add one market, and hand its fetch to the refresh runner.
 *
 * Validation is the server's, through the registry's own `entry_problems`: a submission with several
 * defects answers one 422 whose `detail` lists **every** problem, each with
 * `type: 'value_error.entry'` and `loc: ['body', <field>]`. Nothing here refuses an entry before it
 * is sent, and nothing here maps the problems — `request`'s parser already does, and the panel
 * renders them beside their fields.
 *
 * The 201 does not wait for the fetch, so `market.health` is `null`; the caller polls
 * `refreshSnapshot(add.run_id)` and only after that run closes does a ticker no source could answer
 * for read `unverified` + `all_sources_failed`.
 */
export function addMarket(entry: MarketIn): Promise<ApiResult<MarketAddedOut>> {
  return request<MarketAddedOut>('/markets', '', { method: 'POST', body: entry })
}

// --- Keys: the masked list's three writes, and nothing that returns a key -----------------------

/**
 * `POST /api/settings/keys` — store a provider key, answering the **masked** record only.
 *
 * A second add for one provider replaces the row, because the provider is the primary key; the
 * response carries a mask and a timestamp and never any part of the key.
 */
export function addKey(body: KeyIn): Promise<ApiResult<MaskedKeyOut>> {
  return request<MaskedKeyOut>('/settings/keys', '', { method: 'POST', body })
}

/**
 * `POST /api/settings/keys/{provider}/test` — did the provider accept the stored key?
 *
 * The first **bodyless POST** in this module, and the reason `JsonWrite.body` is optional: the
 * provider is in the path and there is no credential to send (the server reads the stored one), so
 * the request carries no body and, because `initFor` keys `Content-Type` off the body rather than
 * the method, no `Content-Type` either.
 *
 * A rejected key is a successful test with `ok: false` and the adapter's own sentence — not a 4xx —
 * so the caller must render `message` rather than treat `ok: false` as a failure to fetch. A
 * provider with no stored key is a 404 refusal instead.
 */
export function testKey(provider: string): Promise<ApiResult<KeyTestOut>> {
  return request<KeyTestOut>(`/settings/keys/${encodeURIComponent(provider)}/test`, '', {
    method: 'POST',
  })
}

/**
 * `DELETE /api/settings/keys/{provider}` — remove one stored key.
 *
 * Answers **204 with no body**, which is why `request` has an explicit 204 branch: `json()` on an
 * empty body rejects, so a parser without that branch would turn every successful remove into a
 * permanent "the response body was not JSON". The successful data is `null` — there is nothing to
 * report beyond "it went".
 *
 * A second remove is a 404 with the server's own sentence, deliberately not an idempotent 204: a
 * 204 twice would tell a screen its key was there when it had already been removed.
 */
export function removeKey(provider: string): Promise<ApiResult<null>> {
  return request<null>(`/settings/keys/${encodeURIComponent(provider)}`, '', { method: 'DELETE' })
}

// --- The settings writes: thresholds and backtest defaults --------------------------------------

/**
 * `PUT /api/settings/thresholds` — store one or more rule thresholds, globally or for one market.
 *
 * A **partial** write: only the names a person changed. The values must already be numbers — the
 * server's alias is a finite float under `strict=True`, so a string from a text input is a 422 and
 * the parse belongs to the caller — and the body must not be `{}`, which is `min_length=1` and a 422
 * on the same reasoning (an empty write is a form that lost its values).
 *
 * The answer carries the **re-read** resolved set, so a screen renders what the database holds
 * rather than what it hoped it wrote. A refused weight total or a non-monotone band cut is a 422
 * carrying the analysis layer's own sentence, and writes nothing.
 */
export function putThresholds(
  values: ThresholdsIn['values'],
  market?: string,
): Promise<ApiResult<ThresholdsWrittenOut>> {
  return request<ThresholdsWrittenOut>('/settings/thresholds', marketQuery(market), {
    method: 'PUT',
    body: { values },
  })
}

/**
 * `POST /api/settings/thresholds/reset` — delete stored overrides: every scope, or one market's.
 *
 * **No body at all**: the route takes only the `market` query parameter, so there is nothing to send
 * and nothing to invent for symmetry with the threshold write. With no market every row goes and
 * every threshold reads source `default`; with a market, only that market's rows go and it falls
 * back to the **global** values. `removed: 0` with a 200 is a real answer — nothing was stored, so
 * the request was already satisfied.
 */
export function resetThresholds(market?: string): Promise<ApiResult<ThresholdsResetOut>> {
  return request<ThresholdsResetOut>('/settings/thresholds/reset', marketQuery(market), {
    method: 'POST',
  })
}

/**
 * `PUT /api/settings/backtest` — store one or more backtest terms as a partial overlay.
 *
 * An absent term is left alone and a present one is applied over what is stored, so a stale screen
 * cannot clobber a term it never showed. Every field is a number: the server's alias refuses `null`
 * explicitly ("a backtest term has no null value") and an empty body is a 422, so neither is
 * representable in `BacktestDefaultsIn` (`null`) or reachable without a caller sending `{}`.
 *
 * The answer is the **re-read** record, which is what the next run would start from, plus the count
 * of terms the body named.
 */
export function putBacktestDefaults(
  terms: BacktestDefaultsIn,
): Promise<ApiResult<BacktestDefaultsOut>> {
  return request<BacktestDefaultsOut>('/settings/backtest', '', { method: 'PUT', body: terms })
}

// --- The refresh trigger: start a run, then poll it ---------------------------------------------

/**
 * `POST /api/refresh` — start a refresh run and answer its id and status (202).
 *
 * The body defaults to `{}` because **a body is required** by the route: `start_refresh` declares
 * `body: RefreshIn` with no default, so a bodyless `POST` is FastAPI's own 422. `{}` is the honest
 * "refresh everything, with the process' settings" request.
 *
 * The parameter is named `body` rather than `request`: `request` is this module's fetch function,
 * and the milestone's own `refresh(request)` spelling would not compile. That is the same deviation
 * `backtest` documents.
 *
 * A run already in flight is a 409 in the route's own words ("a refresh is already running as run
 * 7"). **Nothing in phase 8 calls this** — the add flow polls the `run_id` `addMarket` handed it,
 * and no screen starts a manual refresh — so its only proof today is a route assertion.
 */
export function refresh(body: RefreshRequestIn = {}): Promise<ApiResult<RefreshStartedOut>> {
  return request<RefreshStartedOut>('/refresh', '', { method: 'POST', body })
}

/**
 * `GET /api/refresh/{run_id}` — one run's snapshot: counts, per-series rows, and its summary.
 *
 * This is what the add flow polls after `addMarket` answers a `run_id`. A run id the process never
 * saw and the database never recorded is a 404 refusal.
 */
export function refreshSnapshot(runId: number): Promise<ApiResult<RefreshSnapshotOut>> {
  return request<RefreshSnapshotOut>(`/refresh/${encodeURIComponent(String(runId))}`, '')
}

/**
 * `GET /api/refresh/latest` — the most recent run, so a reload can resume a progress view.
 *
 * Three answers, and they are three different sentences to render rather than one success and two
 * failures:
 *
 *   - **200** — the snapshot, from the live run when this process is watching one, otherwise from
 *     the newest stored `refresh_runs` row.
 *   - **503** — a run has started but has not recorded its run id yet; the route's own sentence says
 *     to poll again. It arrives as `unexpected`, not `refusal` (`request` maps 404/409/422 only),
 *     and the message is the server's text verbatim.
 *   - **404** — no refresh run has been recorded at all, which is a fresh checkout's state and not
 *     a failure: there is simply nothing to resume.
 *
 * A bare-path read through the same `request`, so this module keeps its one fetch path.
 */
export function refreshLatest(): Promise<ApiResult<RefreshSnapshotOut>> {
  return request<RefreshSnapshotOut>('/refresh/latest', '')
}

/**
 * A market-scoping selector as a query fragment, so the `market=` spelling is written once.
 *
 * `settings`, `putThresholds` and `resetThresholds` all take the same optional scope, and the
 * backend's own spelling of the global scope is the parameter's *absence* — so an unnamed market
 * must produce no `market=` at all rather than `market=` with an empty value.
 */
function marketQuery(market: string | undefined): string {
  return market === undefined ? '' : `market=${encodeURIComponent(market)}`
}

/** Join the non-empty pieces of a query string, so no caller has to think about the `&`. */
function joinQuery(first: string, second: string): string {
  if (first === '') return second
  if (second === '') return first
  return `${first}&${second}`
}

/**
 * A write: one of three methods, and a body only when the route takes one.
 *
 * Modelled as a discriminated shape rather than a loose `{method?, body?}` bag so that "GET with a
 * body" is unrepresentable — `fetch` rejects that combination outright, and a bag would let a caller
 * write it and fail at runtime instead. `undefined` in `request`'s third position means GET.
 *
 * `body` is optional because two routes are writes with no body at all:
 * `POST /api/settings/keys/{provider}/test` (the provider is in the path) and
 * `DELETE /api/settings/keys/{provider}`. Sending `{}` on their behalf would advertise a JSON body
 * they do not have, and `Content-Type` follows the body rather than the method (`initFor`).
 */
interface JsonWrite {
  readonly method: 'POST' | 'PUT' | 'DELETE'
  readonly body?: unknown
}

/**
 * Perform one request and map its outcome onto an `ApiResult`.
 *
 * The three failure kinds are decided here and nowhere else: a rejected promise is `network`, a
 * 404/409/422 is a `refusal` (the server's sentence is the payload worth rendering), and every
 * other non-2xx — or a 2xx whose body is not JSON — is `unexpected`.
 *
 * `write` absent is a GET, and a GET carries no `Content-Type`: only a request with a body has one,
 * and the body is serialised in this one place so there is no second JSON encoder to drift.
 *
 * **A 204 is a successful empty answer, and the branch is not cosmetic.**
 * `DELETE /api/settings/keys/{provider}` answers 204 with an empty body, and `response.json()` on an
 * empty body *rejects* (`SyntaxError: Unexpected end of JSON input`) — so without the branch every
 * remove would be a permanent `unexpected`. `data` is `null` cast to `T`; `removeKey` is its only
 * caller and it resolves to `ApiResult<null>`, which is what makes the cast honest rather than a
 * hole in the type.
 */
async function request<T>(
  path: string,
  query: string,
  write?: JsonWrite,
): Promise<ApiResult<T>> {
  const url = query === '' ? `${API_PREFIX}${path}` : `${API_PREFIX}${path}?${query}`
  let response: Response
  try {
    response = await fetch(url, initFor(write))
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
  if (response.status === 204) {
    // No body by definition, so nothing to parse and nothing `json()` would accept: see above.
    return { ok: true, data: null as unknown as T }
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
 * The `fetch` init for one call: a bare `Accept` read, or a write with or without a body.
 *
 * `Content-Type` is added **only when there is a body** (`body !== undefined`), not merely when the
 * method is a write: a bodyless `POST` (the key test) and a `DELETE` would otherwise advertise a
 * JSON body they do not send, and the request would be a different request than it says it is.
 * The body is serialised here, the single place this module encodes JSON for the wire.
 */
function initFor(write: JsonWrite | undefined): RequestInit {
  if (write === undefined) return { headers: { Accept: 'application/json' } }
  if (write.body === undefined) {
    return { method: write.method, headers: { Accept: 'application/json' } }
  }
  return {
    method: write.method,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(write.body),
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
