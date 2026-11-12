// The API client's proof, offline: query building, the refusal shapes, and the fixture contract.
//
// Nothing here reaches the network. `fetch` is replaced for each test by a function returning a real
// `Response` built from a committed fixture (or from a hand-written refusal body), which is what
// §2.6 measured as working under jsdom. `vi.unstubAllGlobals()` in `afterEach` puts the real `fetch`
// back, because this vitest config sets no `restoreMocks`.
//
// The fixtures are recordings from `make offline-ingest`, not hand-written payloads, so the
// assertions over them are genuine cross-checks rather than restatements of the test's own input:
//
//   markets.json         GET /api/markets                                   (21 rows)
//   series_sp500.json    GET /api/markets/sp500/series?moving_average=200   (whole history, 24 833 points)
//   stats_sp500.json     GET /api/markets/sp500/stats?moving_average=200    (same view as the series)
//   episodes_sp500.json  GET /api/markets/sp500/episodes?both=true          (non-null `alternate`)
//   pace_sp500.json      GET /api/markets/sp500/pace                        (default view)
//   settings.json        GET /api/settings                                  (recorded with OFFLINE=1)
//   view_contract.json   SeriesViewQuery()'s own dump — see backend/tests/test_frontend_view_contract.py
//
//   backtest_contributions_sp500.json
//                        POST /api/markets/sp500/backtest, default view, body
//                        {"mode":"contributions","start":"2015-01-01"}        (24 833 points)
//   backtest_lump_sum_sp500.json
//                        POST /api/markets/sp500/backtest, default view, body
//                        {"mode":"lump_sum","lump_sum_date":"2015-01-02"}      (24 833 points)
//   peaks_sp500.json     GET /api/markets/sp500/peaks                       (default view, 99 rows)
//
// The three backtest/peaks recordings are read by every later milestone's tests, so their provenance
// is stated with more than a route:
//
// * **The two `start`s are different things.** The contributions fixture's `2015-01-01` is in its
//   request **body** and selects the first month of the contribution calendar; its `view` echo says
//   `start: null` because the query string carried nothing. The lump-sum body names only a purchase
//   date. A reader who conflates the two will think the payload is windowed — it is not.
// * **Neither one windows the three parallel arrays.** The backtest runs on the *unwindowed* curve
//   (`cli.py` hands `_run_plan` the full index), so `dates` runs 1927-12-30 → 2026-11-10 and each
//   fixture is ~610 KB. The body's `start` changes the numbering, not the length.
// * **Re-recording** is one `TestClient` call per file against `make offline-ingest`'s database:
//   those three requests above, written with `json.dumps(..., separators=(',', ':'))` for the two
//   backtests (as `series_sp500.json` is) and `indent=2` for the peaks payload (as `stats_sp500.json`
//   is). The tests below then assert the payload's own internal invariants, so a re-recording that
//   breaks one fails here rather than in a screen.
//
// The series/stats pair is recorded with **no** `start`/`end` window on purpose. `/series` returns
// the windowed values while the pipeline computes `moving_average_level` over the pre-window series,
// so a trailing mean over the returned values equals `/stats`'s figure only when there is no window.
// Milestone 7's overlay-equality assertion depends on that, and nothing would notice a windowed
// recording until it tried. This comment is here because a JSON file cannot carry one.

/// <reference types="node" />
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { backtest, episodes, markets, pace, peaks, series, settings, stats, toQuery } from './client'
import {
  BACKTEST_MODES,
  DEFAULT_VIEW,
  FLAGS,
  KEYS,
  PACE_BANDS,
  RULE_THRESHOLD_NAMES,
  URGENCY_BANDS,
  VIEW_FIELDS,
  type BacktestRequestIn,
  type BacktestResponse,
  type PeaksResponse,
  type ViewState,
} from './types'
import backtestContributionsFixture from './__fixtures__/backtest_contributions_sp500.json'
import backtestLumpSumFixture from './__fixtures__/backtest_lump_sum_sp500.json'
import episodesFixture from './__fixtures__/episodes_sp500.json'
import marketsFixture from './__fixtures__/markets.json'
import paceFixture from './__fixtures__/pace_sp500.json'
import peaksFixture from './__fixtures__/peaks_sp500.json'
import seriesFixture from './__fixtures__/series_sp500.json'
import settingsFixture from './__fixtures__/settings.json'
import statsFixture from './__fixtures__/stats_sp500.json'
import viewContract from './__fixtures__/view_contract.json'

/**
 * The two backtest recordings and the peaks recording, asserted against the wire types.
 *
 * Cast rather than compared literally: a static JSON import infers a 24 833-element literal array,
 * and a test that asserted against that would make `tsc` walk the whole thing (plan R3). The casts
 * are honest by construction — the files are recordings of `BacktestResponse` and `PeaksResponse` —
 * and every invariant below is checked on the data rather than on the type.
 */
const CONTRIBUTIONS = backtestContributionsFixture as unknown as BacktestResponse
const LUMP_SUM = backtestLumpSumFixture as unknown as BacktestResponse
const PEAKS = peaksFixture as unknown as PeaksResponse
/** The series recording, which the peaks payload must agree with (see the cross-fixture pin). */
const SERIES = seriesFixture as unknown as { dates: readonly string[]; values: readonly (number | null)[] }

afterEach(() => {
  vi.unstubAllGlobals()
})

/**
 * Replace `fetch` with a stub answering `body`, and return the URLs it was asked for.
 *
 * A real `Response` rather than a hand-rolled object, so the client's `status`, `ok`, `json()` and
 * `statusText` reads are the platform's behaviour and not this test's imitation of it.
 */
function stubFetch(body: unknown, status = 200): string[] {
  const urls: string[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL) => {
    urls.push(String(input))
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  })
  return urls
}

/** Replace `fetch` with a stub whose body is not JSON, so a 2xx cannot be parsed. */
function stubNonJsonFetch(status = 200): void {
  vi.stubGlobal('fetch', () =>
    Promise.resolve(new Response('<html>not json</html>', { status })),
  )
}

/** Replace `fetch` with a stub that rejects, as a failed connection does. */
function stubRejectedFetch(message: string): void {
  vi.stubGlobal('fetch', () => Promise.reject(new Error(message)))
}

/** One call a stub saw: the URL, and the `RequestInit` it was given. */
interface Call {
  readonly url: string
  readonly init: RequestInit | undefined
}

/**
 * Replace `fetch` with a stub answering `body`, and return every call it saw.
 *
 * A second helper rather than a widening of `stubFetch`: fifteen existing cases compare `urls` with
 * `toEqual`, and a helper that started returning objects would edit all fifteen to prove a `POST`
 * that none of them makes.
 */
function stubRecordingFetch(body: unknown, status = 200): Call[] {
  const calls: Call[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init })
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  })
  return calls
}

/**
 * Read a fixture's `view` echo as a `ViewState`.
 *
 * The assertion is safe by construction — the fixtures are recordings of `SeriesViewQuery`, which
 * this type mirrors field for field — and necessary because a static JSON import widens every
 * string literal to `string`.
 */
function viewOf(fixture: { readonly view: unknown }): ViewState {
  return fixture.view as ViewState
}

/**
 * Assert two name lists hold the same members, ignoring order.
 *
 * Compared as `Set`s rather than sorted copies: `toSorted` is an ES2023 method and
 * `tsconfig.app.json` targets ES2022, while `Array#sort` is what `.oxlintrc.json` refuses. A set
 * comparison states the intent — same members, order not asserted — without a config change or a
 * lint suppression.
 */
function expectSameMembers(actual: readonly string[], expected: readonly string[]): void {
  expect(new Set(actual)).toEqual(new Set(expected))
}

/**
 * The highest value in a recorded series, with the date it was first made.
 *
 * Walks the two parallel arrays together, skipping `null` points — a point with no measurable value
 * is not a candidate. Ties keep the **earliest** date, which is the rule `peaks.py` states for the
 * all-time high, so comparing against `PEAKS.all_time_high.date` is a comparison of rules and not
 * just of numbers.
 */
function maxValue(
  dates: readonly string[],
  values: readonly (number | null)[],
): { readonly value: number; readonly date: string } {
  let best = -Infinity
  let bestDate = ''
  for (let position = 0; position < values.length; position += 1) {
    const value = values[position]
    if (value === null || value === undefined) continue
    if (value > best) {
      best = value
      bestDate = dates[position] ?? ''
    }
  }
  if (bestDate === '') throw new Error('the series carries no measurable value at all')
  return { value: best, date: bestDate }
}

/** A view that differs from the default in all twelve fields, each with a distinguishable value. */
const FULL_VIEW: ViewState = {
  basis: 'total_return',
  deflation: 'real',
  currency: 'usd',
  start: '2020-01-02',
  end: '2021-03-04',
  rebase_at: '2020-06-05',
  moving_average: 200,
  smooth: 21,
  axis: 'log',
  crash: 'volatility',
  crash_threshold: 0.35,
  volatility_k: 3,
}

describe('toQuery', () => {
  it('serialises the default view to nothing at all', () => {
    expect(toQuery(DEFAULT_VIEW)).toBe('')
  })

  it('sends each changed field under its own name, and nothing else', () => {
    const params = new URLSearchParams(toQuery(FULL_VIEW))

    expectSameMembers([...params.keys()], VIEW_FIELDS)
    expect(params.get('basis')).toBe('total_return')
    expect(params.get('deflation')).toBe('real')
    expect(params.get('currency')).toBe('usd')
    expect(params.get('start')).toBe('2020-01-02')
    expect(params.get('end')).toBe('2021-03-04')
    expect(params.get('rebase_at')).toBe('2020-06-05')
    expect(params.get('moving_average')).toBe('200')
    expect(params.get('smooth')).toBe('21')
    expect(params.get('axis')).toBe('log')
    expect(params.get('crash')).toBe('volatility')
    expect(params.get('crash_threshold')).toBe('0.35')
    expect(params.get('volatility_k')).toBe('3')
  })

  it('omits nulls rather than sending the text "null"', () => {
    const query = toQuery(DEFAULT_VIEW)

    expect(query).not.toContain('null')
    expect(query).toBe('')
  })

  it('keeps a zero-valued field, because zero is a value and not an absence', () => {
    // The trap the equality test exists for: a truthiness check would drop both of these, and the
    // request would silently mean "use the asset-class default" / "no overlay".
    expect(toQuery({ ...DEFAULT_VIEW, crash_threshold: 0 })).toBe('crash_threshold=0')
    expect(toQuery({ ...DEFAULT_VIEW, moving_average: 0 })).toBe('moving_average=0')
  })

  it('does not send volatility_k at its default 1.5', () => {
    expect(toQuery(DEFAULT_VIEW)).not.toContain('volatility_k')
  })

  it('produces the same string for two equal views, in declaration order', () => {
    expect(toQuery({ ...FULL_VIEW })).toBe(toQuery(FULL_VIEW))
    expect(toQuery(FULL_VIEW)).toBe(
      'basis=total_return&deflation=real&currency=usd&start=2020-01-02&end=2021-03-04' +
        '&rebase_at=2020-06-05&moving_average=200&smooth=21&axis=log&crash=volatility' +
        '&crash_threshold=0.35&volatility_k=3',
    )
  })
})

describe('each function requests its own route', () => {
  it('markets', async () => {
    const urls = stubFetch(marketsFixture)
    const result = await markets(DEFAULT_VIEW)

    expect(urls).toEqual(['/api/markets'])
    expect(result.ok).toBe(true)
  })

  it('series', async () => {
    const urls = stubFetch(seriesFixture)
    await series('sp500', DEFAULT_VIEW)

    expect(urls).toEqual(['/api/markets/sp500/series'])
  })

  it('stats', async () => {
    const urls = stubFetch(statsFixture)
    await stats('sp500', DEFAULT_VIEW)

    expect(urls).toEqual(['/api/markets/sp500/stats'])
  })

  it('episodes, with no query at all by default', async () => {
    const urls = stubFetch(episodesFixture)
    await episodes('sp500', DEFAULT_VIEW)

    expect(urls).toEqual(['/api/markets/sp500/episodes'])
  })

  it('pace', async () => {
    const urls = stubFetch(paceFixture)
    await pace('sp500', DEFAULT_VIEW)

    expect(urls).toEqual(['/api/markets/sp500/pace'])
  })

  it('peaks', async () => {
    const calls = stubRecordingFetch(peaksFixture)
    await peaks('sp500', DEFAULT_VIEW)

    expect(calls.map((call) => call.url)).toEqual(['/api/markets/sp500/peaks'])
    // A read, so the init is the bare `Accept` one it has always been — no method, no body.
    expect(calls[0]?.init).toEqual({ headers: { Accept: 'application/json' } })
  })

  it('backtest posts to the same path shape, with the default view as no query', async () => {
    const calls = stubRecordingFetch(backtestContributionsFixture)
    await backtest('sp500', DEFAULT_VIEW, { mode: 'contributions', start: '2015-01-01' })

    expect(calls.map((call) => call.url)).toEqual(['/api/markets/sp500/backtest'])
    expect(calls[0]?.init?.method).toBe('POST')
  })

  it('settings', async () => {
    const urls = stubFetch(settingsFixture)
    await settings()

    expect(urls).toEqual(['/api/settings'])
  })
})

describe('the selectors that are not view fields', () => {
  it('adds both=true only for episodes, and only when asked', async () => {
    const urls = stubFetch(episodesFixture)
    await episodes('sp500', DEFAULT_VIEW, { both: true })
    await episodes('sp500', DEFAULT_VIEW, { both: false })
    await episodes('sp500', DEFAULT_VIEW)

    expect(urls).toEqual([
      '/api/markets/sp500/episodes?both=true',
      '/api/markets/sp500/episodes',
      '/api/markets/sp500/episodes',
    ])
  })

  it('joins both=true to a non-empty view query with one ampersand', async () => {
    const urls = stubFetch(episodesFixture)
    await episodes('sp500', { ...DEFAULT_VIEW, basis: 'total_return' }, { both: true })

    expect(urls).toEqual([
      '/api/markets/sp500/episodes?basis=total_return&both=true',
    ])
  })

  it('scopes settings to a market only when one is named', async () => {
    const urls = stubFetch(settingsFixture)
    await settings({ market: 'sp500' })
    await settings({})

    expect(urls).toEqual(['/api/settings?market=sp500', '/api/settings'])
  })
})

describe('the market id is encoded, not concatenated raw', () => {
  it('percent-encodes a slug with a space and a slash', async () => {
    const urls = stubFetch(statsFixture)
    await stats('a b/c', DEFAULT_VIEW)
    await series('a b/c', DEFAULT_VIEW)

    expect(urls).toEqual([
      '/api/markets/a%20b%2Fc/stats',
      '/api/markets/a%20b%2Fc/series',
    ])
  })
})

describe('the payload arrives typed', () => {
  it('returns the markets fixture as 21 registry-ordered rows', async () => {
    stubFetch(marketsFixture)
    const result = await markets(DEFAULT_VIEW)

    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.data.markets).toHaveLength(21)
    expect(result.data.markets[0]?.id).toBe('sp500')
  })

  it('returns both crash definitions in the episodes fixture', async () => {
    stubFetch(episodesFixture)
    const result = await episodes('sp500', DEFAULT_VIEW, { both: true })

    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.data.alternate).not.toBeNull()
    expect(result.data.episodes.length).toBeGreaterThan(0)
  })
})

describe('a refusal becomes one typed error, in both of its spellings', () => {
  it('carries a 409 string detail verbatim', async () => {
    const sentence = 'tnx is a yield series, so no buy pace can be read for it'
    stubFetch({ detail: sentence }, 409)
    const result = await pace('tnx', DEFAULT_VIEW)

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'refusal',
      status: 409,
      message: sentence,
      problems: [],
    })
  })

  it('keeps loc and names the offending query parameter from a 422 array detail', async () => {
    stubFetch(
      {
        detail: [
          {
            type: 'literal_error',
            loc: ['query', 'basis'],
            msg: "Input should be 'price' or 'total_return'",
            ctx: { expected: "'price' or 'total_return'" },
          },
        ],
      },
      422,
    )
    const result = await series('sp500', DEFAULT_VIEW)

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error.kind).toBe('refusal')
    if (result.error.kind !== 'refusal') return
    expect(result.error.status).toBe(422)
    expect(result.error.problems).toHaveLength(1)
    expect(result.error.problems[0]?.loc).toEqual(['query', 'basis'])
    expect(result.error.problems[0]?.field).toBe('basis')
    expect(result.error.message).toContain('basis')
  })

  it('reads a 422 with a string detail as a refusal too, not as unexpected', async () => {
    // The spelling a refused threshold write and a settings reset use: the analysis layer's own
    // `ValueError`, answered by the app's string-shaped handler.
    const sentence = 'pace weights must total 8, got 7'
    stubFetch({ detail: sentence }, 422)
    const result = await stats('sp500', DEFAULT_VIEW)

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'refusal',
      status: 422,
      message: sentence,
      problems: [],
    })
  })

  it('reads a 404 as a refusal naming the unknown slug', async () => {
    const sentence = "unknown series 'nope'; the registry ids are ..."
    stubFetch({ detail: sentence }, 404)
    const result = await series('nope', DEFAULT_VIEW)

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error.kind).toBe('refusal')
    if (result.error.kind !== 'refusal') return
    expect(result.error.status).toBe(404)
    expect(result.error.message).toBe(sentence)
  })
})

describe('the two failures that are not refusals', () => {
  it('maps a rejected fetch to a network error rather than throwing', async () => {
    stubRejectedFetch('Failed to fetch')
    const result = await markets(DEFAULT_VIEW)

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({ kind: 'network', message: 'Failed to fetch' })
  })

  it('maps a non-JSON 200 to unexpected, carrying the status', async () => {
    stubNonJsonFetch()
    const result = await settings()

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error.kind).toBe('unexpected')
    if (result.error.kind !== 'unexpected') return
    expect(result.error.status).toBe(200)
  })

  it('maps a 500 to unexpected and keeps the server sentence when there is one', async () => {
    stubFetch({ detail: 'the process is on fire' }, 500)
    const result = await settings()

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'unexpected',
      status: 500,
      message: 'the process is on fire',
    })
  })
})

describe('the one write path', () => {
  it('adds Content-Type only when there is a body, and keeps Accept on both', async () => {
    const calls = stubRecordingFetch(backtestContributionsFixture)
    await backtest('sp500', DEFAULT_VIEW, { mode: 'contributions' })
    await peaks('sp500', DEFAULT_VIEW)

    const [post, read] = calls
    expect(post?.init?.headers).toEqual({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    })
    // The GET half: no method, no body, and *no* Content-Type — a read carrying one is meaningless.
    expect(read?.init).toEqual({ headers: { Accept: 'application/json' } })
  })

  it('serialises exactly the object the caller passed, and nothing else', async () => {
    const calls = stubRecordingFetch(backtestContributionsFixture)
    const body: BacktestRequestIn = { mode: 'contributions', start: '2015-01-01' }
    await backtest('sp500', DEFAULT_VIEW, body)

    expect(calls[0]?.init?.body).toBe(JSON.stringify(body))
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      mode: 'contributions',
      start: '2015-01-01',
    })
  })

  it('sends the view as a query string on the POST, because the route reads it from Query()', async () => {
    // No fixture here on purpose: the fixture's own view echo is the *default* view, and using it
    // with a full view would conflate the body's `start` with the query's.
    const calls = stubRecordingFetch(backtestContributionsFixture)
    await backtest('sp500', FULL_VIEW, { mode: 'lump_sum', lump_sum_date: '2020-06-05' })

    expect(calls[0]?.url).toBe(`/api/markets/sp500/backtest?${toQuery(FULL_VIEW)}`)
    expect(calls[0]?.url).toContain('start=2020-01-02')
    expect(calls[0]?.init?.method).toBe('POST')
  })

  it('percent-encodes the market id on both new routes', async () => {
    const calls = stubRecordingFetch(peaksFixture)
    await peaks('a b/c', DEFAULT_VIEW)
    await backtest('a b/c', DEFAULT_VIEW, { mode: 'contributions' })

    expect(calls.map((call) => call.url)).toEqual([
      '/api/markets/a%20b%2Fc/peaks',
      '/api/markets/a%20b%2Fc/backtest',
    ])
  })
})

describe('a body refusal arrives through the same parser a query refusal does', () => {
  it('carries a 422 string detail verbatim — the analysis layer’s own sentence', async () => {
    // The sentence `BacktestAssumptions` really answers, recorded from the offline ingest:
    // a non-zero `tax_rate` is refused inside the route so it can arrive in this shape.
    const sentence =
      "no tax is modelled (the project's non-goals forbid tax-lot accounting), so tax_rate must " +
      "be 0.0, got 0.2; a non-zero rate could only produce a number that is not the owner's tax"
    const calls = stubRecordingFetch({ detail: sentence }, 422)
    const result = await backtest('sp500', DEFAULT_VIEW, { mode: 'contributions', tax_rate: 0.2 })

    expect(calls).toHaveLength(1)
    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'refusal',
      status: 422,
      message: sentence,
      problems: [],
    })
  })

  it('keeps a body locator in `loc` and leaves `field` null', async () => {
    // `extra="forbid"` answers this shape. `toProblem` sets `field` only when `loc[0]` is "query",
    // so a body error keeps its full locator and reports no field. That is a consequence worth
    // pinning: milestone 8's backtest tab must render `loc` for a body refusal, and widening the
    // parser to expose body field names would change what `field` means for every existing caller.
    stubRecordingFetch(
      {
        detail: [
          {
            type: 'extra_forbidden',
            loc: ['body', 'nope'],
            msg: 'Extra inputs are not permitted',
          },
        ],
      },
      422,
    )
    const result = await backtest('sp500', DEFAULT_VIEW, { mode: 'contributions' })

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error.kind).toBe('refusal')
    if (result.error.kind !== 'refusal') return
    expect(result.error.status).toBe(422)
    expect(result.error.problems[0]).toMatchObject({
      type: 'extra_forbidden',
      loc: ['body', 'nope'],
      msg: 'Extra inputs are not permitted',
      field: null,
    })
    // No field name to prefix with, so the sentence is the message alone.
    expect(result.error.message).toBe('Extra inputs are not permitted')
  })

  it('reports peaks on a yield series as a 409 refusal, not an unexpected', async () => {
    const sentence =
      'tnx: a yield series cannot be analysed as a price series (no drawdown, return or ' +
      'volatility is defined on it)'
    stubRecordingFetch({ detail: sentence }, 409)
    const result = await peaks('tnx', DEFAULT_VIEW)

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'refusal',
      status: 409,
      message: sentence,
      problems: [],
    })
  })
})

describe('the backtest recording is internally consistent', () => {
  it.each([
    ['contributions', CONTRIBUTIONS, backtestContributionsFixture],
    ['lump_sum', LUMP_SUM, backtestLumpSumFixture],
  ])('the %s fixture is that mode, in sample, with three parallel axes', (mode, fixture, raw) => {
    expect(fixture.mode).toBe(mode)
    // Non-nullable on the wire, and always true: this is the label that must not be droppable.
    expect(fixture.in_sample).toBe(true)

    // The whole payload, not just the typed view of it — `raw` is what the file says.
    const wire = raw as unknown as BacktestResponse
    expect(wire.dates).toHaveLength(wire.rule_values.length)
    expect(wire.dates).toHaveLength(wire.baseline_values.length)
    expect(wire.dates.length).toBeGreaterThan(0)

    for (let position = 1; position < wire.dates.length; position += 1) {
      const earlier = wire.dates[position - 1] ?? ''
      const later = wire.dates[position] ?? ''
      if (!(earlier < later)) throw new Error(`dates not strictly ascending at ${position}`)
    }
  })

  it('the two fixtures name exactly the two members of the mode vocabulary', () => {
    expectSameMembers([CONTRIBUTIONS.mode, LUMP_SUM.mode], BACKTEST_MODES)
    expect(BACKTEST_MODES).toHaveLength(2)
  })

  it('states the honest no-cost terms rather than an inferred default', () => {
    // A body naming only its mode and date must run the analysis layer's own defaults; the echo is
    // what proves the recorded run did.
    for (const fixture of [CONTRIBUTIONS, LUMP_SUM]) {
      expect(fixture.assumptions).toEqual({
        monthly_amount: 200,
        lump_sum_amount: 10_000,
        fee_rate: 0,
        slippage_rate: 0,
        tax_rate: 0,
        cash_return: 0,
        fill: 'daily_close',
      })
    }
  })

  it('carries thirteen summary fields: twelve nullable, one count', () => {
    // Derived rather than copied: a hand-written list of thirteen names would agree with itself
    // after a rename and would not notice the wire growing a fourteenth field.
    const keys = Object.keys(CONTRIBUTIONS.summary)
    expect(keys).toHaveLength(13)

    // Five fields keep a `baseline_` twin — the five the rule and the baseline can genuinely
    // differ on. `cash_value`/`invested_value` are the *split* of `final_value` rather than a
    // second plan's number, so they have no twin; that asymmetry is the payload's, not a typo here.
    const baselines = keys.filter((name) => name.startsWith('baseline_'))
    expect(baselines).toHaveLength(5)
    for (const name of baselines) {
      expect(keys).toContain(name.slice('baseline_'.length))
    }

    // Twelve are money or fractions and nullable; `rule_moves` is a count and is not. This is the
    // asymmetry that makes milestone 3's "6 money / 6 fraction / 1 count" unit table correct —
    // the 6/6 split itself is a *unit* classification, not derivable from a JSON number, so it is
    // milestone 3's table that states it and this recording that fills every one of its cells.
    const nullable = keys.filter((name) => name !== 'rule_moves')
    expect(nullable).toHaveLength(12)
    for (const name of nullable) {
      const value = CONTRIBUTIONS.summary[name as keyof typeof CONTRIBUTIONS.summary]
      expect(value).not.toBeNull()
      expect(typeof value).toBe('number')
    }
    expect(typeof CONTRIBUTIONS.summary.rule_moves).toBe('number')
    expect(Number.isInteger(CONTRIBUTIONS.summary.rule_moves)).toBe(true)
  })
})

describe('the peaks recording is internally consistent', () => {
  it('scans one-year windows and says so in the payload', () => {
    expect(PEAKS.window_years).toBe(1)
    expect(PEAKS.peak_trough.length).toBeGreaterThan(0)
  })

  it('keeps every high and low inside its own window, and the windows ascending', () => {
    // The two invariants `PeaksResponse._check_rows` enforces on the wire. Re-asserted here because
    // a row click writes `window_start`/`window_end` into the chart's `start`/`end`: a row whose
    // dates fall outside its window would zoom somewhere the row does not describe.
    const rows = PEAKS.peak_trough
    for (const row of rows) {
      expect(row.window_start <= row.high_date).toBe(true)
      expect(row.high_date <= row.window_end).toBe(true)
      expect(row.window_start <= row.low_date).toBe(true)
      expect(row.low_date <= row.window_end).toBe(true)
    }
    // Strictly ascending, pairwise: `window_end` is the row's identity in this table.
    for (let position = 1; position < rows.length; position += 1) {
      const earlier = rows[position - 1]?.window_end ?? ''
      const later = rows[position]?.window_end ?? ''
      expect(earlier < later).toBe(true)
    }
  })

  it('agrees with the series recording about the highest observation, exactly', () => {
    // The strongest cross-fixture pin available, and the frontend half of plan R2 for `/peaks`:
    // both are default-view recordings of the same stored rows through the same composition order,
    // so a route that drifted off the pipeline would report a *plausible* high and fail here.
    const highest = maxValue(SERIES.dates, SERIES.values)

    expect(PEAKS.all_time_high.value).toBe(highest.value)
    expect(PEAKS.all_time_high.date).toBe(highest.date)
    // And that high is at least every row's high, and above every row's low.
    for (const row of PEAKS.peak_trough) {
      if (row.high !== null) expect(highest.value >= row.high).toBe(true)
      if (row.low !== null) expect(highest.value >= row.low).toBe(true)
    }
  })

  it('reports non-negative ages, measured to the last observation rather than to today', () => {
    expect(PEAKS.all_time_high.age_days).toBeGreaterThanOrEqual(0)
    expect(PEAKS.all_time_high.age_sessions).toBeGreaterThanOrEqual(0)
    const last = SERIES.dates.at(-1) ?? ''
    expect(PEAKS.all_time_high.date <= last).toBe(true)
  })
})

describe('the fixtures are the contract', () => {
  it('DEFAULT_VIEW is view_contract.json, name for name and value for value', () => {
    // The frontend half of the cross-language pin. `test_frontend_view_contract.py` holds the other
    // half: this file against `SeriesViewQuery`, and `SeriesViewQuery` against `SeriesView`.
    expect(Object.keys(viewContract)).toEqual([...VIEW_FIELDS])
    expect(DEFAULT_VIEW).toEqual(viewContract)
  })

  it('serialises the stats fixture statistics as exactly the 18 Key members', () => {
    expect(Object.keys(statsFixture.statistics)).toHaveLength(18)
    expectSameMembers(Object.keys(statsFixture.statistics), KEYS)
  })

  // `markets.json` is absent on purpose: `GET /api/markets` answers a bare `{"markets": [...]}` with
  // no `view` echo, because the view only reaches the badges. Every analysis response carries one.
  it.each([
    ['series_sp500.json', seriesFixture, 'moving_average=200'],
    ['stats_sp500.json', statsFixture, 'moving_average=200'],
    // `both=true` fetched this one and is deliberately not a view field, so it is not reproduced.
    ['episodes_sp500.json', episodesFixture, ''],
    ['pace_sp500.json', paceFixture, ''],
    // Both backtests were recorded under the default view: the contribution window is in the
    // request *body* (`start`), not the query, which is why this echo is empty while the fixture's
    // body says 2015-01-01. The peaks payload is a plain default-view read.
    ['backtest_contributions_sp500.json', backtestContributionsFixture, ''],
    ['backtest_lump_sum_sp500.json', backtestLumpSumFixture, ''],
    ['peaks_sp500.json', peaksFixture, ''],
  ])('%s echoes a view that round-trips to the query that fetched it', (_name, fixture, query) => {
    const view = viewOf(fixture)

    expectSameMembers(Object.keys(view), VIEW_FIELDS)
    expect(toQuery(view)).toBe(query)
  })

  it('records the vocabularies at the sizes the backend declares', () => {
    expect(KEYS).toHaveLength(18)
    expect(FLAGS).toHaveLength(13)
    expect(PACE_BANDS).toHaveLength(5)
    expect(URGENCY_BANDS).toHaveLength(4)
    expect(RULE_THRESHOLD_NAMES).toHaveLength(21)
    expect(BACKTEST_MODES).toHaveLength(2)
  })

  it('records the 21 thresholds under the names the client knows', () => {
    expectSameMembers(Object.keys(settingsFixture.thresholds.values), RULE_THRESHOLD_NAMES)
  })
})

describe('the fetch seam', () => {
  // A *source* assertion, like `styles/tokens.test.ts`'s, because the claim this module makes in its
  // header — "nothing outside this file calls `fetch`" — is otherwise unverifiable: a screen that
  // reached for the network itself would build its own URL and its own error handling, and no unit
  // test of that screen would notice the second path existing. `node:fs` is the only avenue, since
  // this vitest config cannot import source files as text.
  it('is called by client.ts and by no other source file', () => {
    // `fileURLToPath` + `dirname`, not `new URL('.', import.meta.url)`: under jsdom the global `URL`
    // resolves a relative reference against the document's base (`http://localhost:3000`) and
    // ignores the `file:` base, so the latter silently walks the wrong tree. `tokens.test.ts` takes
    // the same route to `index.css` for the same reason.
    const apiDirectory = dirname(fileURLToPath(import.meta.url))
    const sourceRoot = resolve(apiDirectory, '..')
    // Matches the call shape, not the bare word: four test files legitimately mention `fetch` in
    // `vi.stubGlobal`, and `client.ts`'s own header contains it in prose.
    const callShape = /\bfetch\(/

    const offenders = walk(sourceRoot)
      .filter((path) => !/\.test\.tsx?$/.test(path))
      .filter((path) => callShape.test(readFileSync(path, 'utf8')))
      .map((path) => relative(sourceRoot, path).replaceAll('\\', '/'))

    expect(offenders).toEqual(['api/client.ts'])
  })
})

/** Every `.ts`/`.tsx` file under `directory`, recursively. */
function walk(directory: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) found.push(...walk(path))
    else if (/\.tsx?$/.test(entry.name)) found.push(path)
  }
  return found
}
