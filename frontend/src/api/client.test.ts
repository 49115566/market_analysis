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
//   compare_sp500_gold_dax.json
//                        GET /api/compare?markets=sp500,gold,dax              (default view)
//   settings_keys.json   GET /api/settings/keys, after one dummy FRED key was added
//   health.json          GET /api/health                                   (recorded with OFFLINE=1)
//
// The two phase-8 recordings are the newest of the set and each has a provenance detail worth
// stating, because neither is reproducible from the file alone:
//
// * **The compare recording is the default view**, so its `view` echo round-trips to `''` like the
//   pace/peaks/backtest recordings and the round-trip assertion in "the fixtures are the contract"
//   stays meaningful. It carries each market's own dates and not an inner join, which is why the
//   three curves are 24 833 / 6 575 / 9 830 points while `paired_count` is 5 593. It is written
//   **compact** (`json.dumps(..., separators=(',', ':'))`, as the two backtests are) because at
//   ~1.2 MB with `indent=2` it would be twice that for no reader's benefit.
// * **`settings_keys.json` is the masked *list* route, not the single row the add route answers.**
//   That is the payload milestone 8's screen renders, and one recorded row proves the "mask, never a
//   key" claim end to end. Recording it needs a **migrated** scratch database: a key write against a
//   database with no `provider_key` table is a 409 naming `make ingest`, so the scratch database
//   came from `make offline-ingest` first. The stored dummy key's last four characters are `abcd`
//   because `mask_key` reveals exactly those, and `used_by: []` because no committed registry entry
//   lists `fred` in its priority.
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
//
// The phase-9 health recording carries three provenance facts a reader would otherwise have to
// guess, and the third is the one that matters most:
//
// * **`offline: true` only because `OFFLINE=1` preceded `create_app`.** `get_offline` reads
//   `app.state.offline`, which `create_app` records from `Settings` at construction — so a recording
//   whose environment variable was set *after* the app was built carries `offline: false` while
//   looking perfectly valid.
// * **This recording is stale, not fresh**, and that is a fact about the bundle rather than about
//   the machine that recorded it: ingest decides staleness against its own clock, and the committed
//   bundle's last bars are 2026-11-10/11. It therefore exercises the `stale: true` + counted branch
//   (`stale_series: 11` of 21) and **not** the fresh one. `HealthPanel.test.tsx` says which
//   conditions the recording covers and constructs the rest.
// * **It is a scratch database's, never `data/market.db`'s.** One
//   `python -m app.ingest.cli refresh --offline --db <scratch>` then one `TestClient(...).get(
//   '/api/health')`, written with `json.dumps(..., indent=2)` like the other multi-KiB payloads.

/// <reference types="node" />
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  addKey,
  addMarket,
  backtest,
  compare,
  episodes,
  health,
  markets,
  pace,
  peaks,
  putBacktestDefaults,
  putThresholds,
  refresh,
  refreshLatest,
  refreshSnapshot,
  removeKey,
  resetThresholds,
  series,
  settings,
  stats,
  testKey,
  toQuery,
} from './client'
import {
  BACKTEST_MODES,
  DEFAULT_VIEW,
  FLAGS,
  KEYS,
  PACE_BANDS,
  RULE_THRESHOLD_NAMES,
  URGENCY_BANDS,
  VIEW_FIELDS,
  type BacktestDefaultsOut,
  type BacktestRequestIn,
  type BacktestResponse,
  type CompareResponse,
  type HealthResponse,
  type KeyTestOut,
  type MarketAddedOut,
  type PeaksResponse,
  type RefreshSnapshotOut,
  type ThresholdsResetOut,
  type ThresholdsWrittenOut,
  type ViewState,
} from './types'
import backtestContributionsFixture from './__fixtures__/backtest_contributions_sp500.json'
import backtestLumpSumFixture from './__fixtures__/backtest_lump_sum_sp500.json'
import compareFixture from './__fixtures__/compare_sp500_gold_dax.json'
import episodesFixture from './__fixtures__/episodes_sp500.json'
import healthFixture from './__fixtures__/health.json'
import marketsFixture from './__fixtures__/markets.json'
import paceFixture from './__fixtures__/pace_sp500.json'
import peaksFixture from './__fixtures__/peaks_sp500.json'
import seriesFixture from './__fixtures__/series_sp500.json'
import settingsKeysFixture from './__fixtures__/settings_keys.json'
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
/** The compare recording: three markets, so `tsc` must not infer 40 000 literal points from it. */
const COMPARE = compareFixture as unknown as CompareResponse
/**
 * The health recording, asserted against `HealthResponse` and against the backend's own rules.
 *
 * Cast for the same reason as the three above: a static import of 21 rows of literal keys is a type
 * `tsc` would walk for nothing, and every invariant checked below is checked on the data.
 */
const HEALTH = healthFixture as unknown as HealthResponse
/** The masked key list, which has one row because one dummy key was added. */
const KEYS_LIST = settingsKeysFixture as unknown as {
  readonly keys: readonly {
    readonly provider: string
    readonly mask: string
    readonly added_at: string
    readonly used_by: readonly string[]
  }[]
}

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
 * Replace `fetch` with a stub answering **204 and no body**, and return every call it saw.
 *
 * `new Response(JSON.stringify({}), { status: 204 })` **throws** on this Node:
 * `TypeError: Response constructor: Invalid response status code 204` — a 204 carries no body by
 * definition and the constructor enforces it. So the stub must pass `null`. That is the first of the
 * two traps the 204 branch exists for: the second is that `response.json()` on the same empty body
 * rejects, which is the failure a parser without an explicit branch reports as `unexpected`.
 */
function stubEmptyFetch(): Call[] {
  const calls: Call[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init })
    return Promise.resolve(new Response(null, { status: 204 }))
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
  it('health is the bare path, as a plain read', async () => {
    const calls = stubRecordingFetch(healthFixture)
    const result = await health()

    expect(calls.map((call) => call.url)).toEqual(['/api/health'])
    // A read, so the init carries no method and no body: the same shape `peaks` and `settings` assert.
    expect(calls[0]?.init).toEqual({ headers: { Accept: 'application/json' } })
    expect(result.ok).toBe(true)
  })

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

  it('returns the health recording, and its own counts hold against its own rows', async () => {
    stubFetch(healthFixture)
    const result = await health()

    expect(result.ok).toBe(true)
    if (!result.ok) return
    const payload = result.data

    // `status` is the route's oldest contract, and it is the one field that must not be re-spelled.
    expect(payload.status).toBe('ok')
    // Every registry series is a row, whether or not it landed — the left join's whole point.
    expect(payload.series).toHaveLength(21)
    // A recording made with `OFFLINE=1` before `create_app`, so the Offline branch has a real instance.
    expect(payload.offline).toBe(true)
  })

  it('the recorded health payload obeys the backend’s own derivation rules', () => {
    // Genuine cross-checks rather than restatements: each of these is a rule `app/api/health.py`
    // states and applies, recomputed here from the rows so a re-recording that broke one fails here
    // instead of in a screen.

    // `stale` is *defined* as "at least one row carries the stored stale flag" — never recomputed
    // from `as_of` against a clock.
    const staleRows = HEALTH.series.filter((row) => row.flags.includes('stale'))
    expect(HEALTH.stale).toBe(HEALTH.stale_series > 0)
    expect(HEALTH.stale_series).toBe(staleRows.length)

    // `as_of` is the newest `last` across the joined rows, and `null` when nothing landed.
    const lasts = HEALTH.series.map((row) => row.last).filter((last): last is string => last !== null)
    expect(HEALTH.as_of).toBe(lasts.reduce((best, last) => (last > best ? last : best), lasts[0] ?? ''))

    // The two counts are of **different populations**: `unlanded_series` is rows whose `source` is
    // `null` (never landed), which is why it is not a count of `rows === 0`.
    const unlanded = HEALTH.series.filter((row) => row.source === null)
    expect(HEALTH.unlanded_series).toBe(unlanded.length)

    // The verdict is real on this recording — the bundle's last bars are behind this build's clock —
    // so the panel's stale branch has a recorded instance and not only a constructed one.
    expect(HEALTH.stale).toBe(true)
    expect(HEALTH.stale_series).toBeGreaterThan(0)
    expect(HEALTH.unlanded_series).toBe(0)
    expect(HEALTH.refresh_in_progress).toBe(false)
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

describe('the write shape widened to PUT and DELETE, and the 204 it must survive', () => {
  it('sends DELETE with no Content-Type, and resolves a 204 as an empty success', async () => {
    // The assertion that only passes because `request` has an explicit 204 branch: the same stub's
    // `json()` rejects on the empty body, so a parser without the branch answers `unexpected`.
    const calls = stubEmptyFetch()
    const result = await removeKey('fred')

    expect(calls.map((call) => call.url)).toEqual(['/api/settings/keys/fred'])
    expect(calls[0]?.init).toEqual({ method: 'DELETE', headers: { Accept: 'application/json' } })
    // No body: a DELETE that advertised `{}` would be a request the server did not ask for.
    expect(calls[0]?.init?.body).toBeUndefined()
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.data).toBeNull()
  })

  it('keeps a DELETE answering 404 as the server’s own refusal', async () => {
    const sentence = "there is no stored key for 'fred' to remove"
    stubFetch({ detail: sentence }, 404)
    const result = await removeKey('fred')

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'refusal',
      status: 404,
      message: sentence,
      problems: [],
    })
  })

  it('serialises exactly the body a PUT was given, and nothing else', async () => {
    const calls = stubRecordingFetch({
      written: 1,
      backtest: settingsFixture.backtest,
    } as unknown as BacktestDefaultsOut)
    await putBacktestDefaults({ fee_rate: 0.0015 })

    expect(calls[0]?.url).toBe('/api/settings/backtest')
    expect(calls[0]?.init?.method).toBe('PUT')
    expect(calls[0]?.init?.body).toBe(JSON.stringify({ fee_rate: 0.0015 }))
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({ fee_rate: 0.0015 })
  })

  it('sends no body and no Content-Type on the bodyless POST', async () => {
    // `testKey` is why the widening is not only about DELETE: `{method: 'POST'}` with `body` absent
    // has to be a legal shape, and the provider is in the path rather than the body.
    const calls = stubRecordingFetch({
      provider: 'fred',
      ok: false,
      message: 'the provider rejected the key',
    } satisfies KeyTestOut)
    const result = await testKey('fred')

    expect(calls[0]?.url).toBe('/api/settings/keys/fred/test')
    expect(calls[0]?.init).toEqual({ method: 'POST', headers: { Accept: 'application/json' } })
    expect(calls[0]?.init?.body).toBeUndefined()
    // A rejected key is a *successful* test with `ok: false`, not a failure of the request.
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.data.ok).toBe(false)
    expect(result.data.message).toBe('the provider rejected the key')
  })
})

describe('the compare and refresh routes', () => {
  it('puts markets=a,b,c on the query beside the view’s own fields', async () => {
    const urls = stubFetch(compareFixture)
    await compare(['sp500', 'gold', 'dax'], DEFAULT_VIEW)
    await compare(['sp500', 'gold'], FULL_VIEW)

    expect(urls).toEqual([
      '/api/compare?markets=sp500,gold,dax',
      `/api/compare?${toQuery(FULL_VIEW)}&markets=sp500,gold`,
    ])
  })

  it('percent-encodes each slug and leaves the separators literal', async () => {
    // A list handed to `URLSearchParams.set` would arrive as `markets=a%2Fb%2Cc`: the server would
    // still split it, so only an assertion on the URL catches the difference.
    const urls = stubFetch(compareFixture)
    await compare(['a/b', 'c d'], DEFAULT_VIEW)

    expect(urls).toEqual(['/api/compare?markets=a%2Fb,c%20d'])
  })

  it('posts to /api/refresh with an empty body, because the route requires one', async () => {
    const calls = stubRecordingFetch({ run_id: 7, status: 'running' })
    await refresh()

    expect(calls[0]?.url).toBe('/api/refresh')
    expect(calls[0]?.init?.method).toBe('POST')
    // `RefreshIn` has no default on the route, so a bodyless POST would be a 422; `{}` is the call.
    expect(calls[0]?.init?.body).toBe('{}')
  })

  it('sends the terms a caller named, and only those', async () => {
    const calls = stubRecordingFetch({ run_id: 8, status: 'running' })
    await refresh({ only: 'sp500', full: true })

    expect(calls[0]?.init?.body).toBe(JSON.stringify({ only: 'sp500', full: true }))
  })

  it('gets one run’s snapshot by its id, as a plain read', async () => {
    const calls = stubRecordingFetch({
      run_id: 7,
      status: 'running',
      mode: 'incremental',
    } satisfies Pick<RefreshSnapshotOut, 'run_id' | 'status' | 'mode'>)
    await refreshSnapshot(7)

    expect(calls[0]?.url).toBe('/api/refresh/7')
    expect(calls[0]?.init).toEqual({ headers: { Accept: 'application/json' } })
  })

  it('gets the latest run from the bare `/latest` path, as a plain read', async () => {
    // The route a reload uses to resume watching a run somebody else started, and the one a 409
    // naming "run 7" turns into a link. `latest` is a literal path segment, not an id, so it is
    // spelled here rather than encoded.
    const calls = stubRecordingFetch({
      run_id: 12,
      status: 'running',
      mode: 'incremental',
      finished_at: null,
    } satisfies Partial<RefreshSnapshotOut>)
    const result = await refreshLatest()

    expect(calls.map((call) => call.url)).toEqual(['/api/refresh/latest'])
    expect(calls[0]?.init).toEqual({ headers: { Accept: 'application/json' } })
    expect(result.ok).toBe(true)
  })

  it('keeps the 404 for a store with no recorded run as the server’s own refusal', async () => {
    // A fresh checkout's answer: nothing to resume is not a failure to report as one, and the
    // sentence is the thing the panel renders.
    const sentence = 'no refresh run has been recorded yet'
    stubFetch({ detail: sentence }, 404)
    const result = await refreshLatest()

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({
      kind: 'refusal',
      status: 404,
      message: sentence,
      problems: [],
    })
  })

  it('reads a 503 `has not recorded its run yet` as unexpected, with the sentence intact', async () => {
    // `request` maps 404/409/422 to `refusal` and every other status to `unexpected`, so a panel
    // that rendered only refusals would swallow this one — the third answer this route gives.
    const sentence =
      'a refresh has started but has not recorded its run yet; poll `/api/refresh/latest` again'
    stubFetch({ detail: sentence }, 503)
    const result = await refreshLatest()

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error).toEqual({ kind: 'unexpected', status: 503, message: sentence })
  })
})

describe('each settings write hits its own method and path', () => {
  it('addMarket posts the entry to /api/markets', async () => {
    const calls = stubRecordingFetch({
      market: marketsFixture.markets[0],
      run_id: 9,
      status: 'running',
    } as unknown as MarketAddedOut)
    const entry = {
      id: 'xyzzy',
      name: 'Xyzzy Corp',
      asset_class: 'equity',
      currency: 'USD',
      symbols: { yahoo: 'XYZ' },
      note: 'a test ticker that no source will answer for',
    }
    await addMarket(entry)

    expect(calls[0]?.url).toBe('/api/markets')
    expect(calls[0]?.init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual(entry)
  })

  it('addKey posts the provider and the key to /api/settings/keys', async () => {
    const calls = stubRecordingFetch(settingsKeysFixture.keys[0])
    await addKey({ provider: 'fred', api_key: 'demo-not-a-real-key-abcd' })

    expect(calls[0]?.url).toBe('/api/settings/keys')
    expect(calls[0]?.init?.method).toBe('POST')
    // The key travels in the **body** only: a query parameter would land in the access log.
    expect(calls[0]?.url).not.toContain('demo-not-a-real-key')
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      provider: 'fred',
      api_key: 'demo-not-a-real-key-abcd',
    })
  })

  it('putThresholds PUTs a {values} body and scopes the query only when named', async () => {
    const written = {
      market: null,
      written: 1,
      thresholds: settingsFixture.thresholds,
    } as unknown as ThresholdsWrittenOut
    const calls = stubRecordingFetch(written)
    await putThresholds({ pace_drawdown: 0.2 })
    await putThresholds({ pace_drawdown: 0.2 }, 'sp500')

    expect(calls.map((call) => call.url)).toEqual([
      '/api/settings/thresholds',
      '/api/settings/thresholds?market=sp500',
    ])
    expect(calls[0]?.init?.method).toBe('PUT')
    // The wire body is `{"values": …}` — the model's field, not the map on its own.
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({ values: { pace_drawdown: 0.2 } })
  })

  it('resetThresholds POSTs with no body at all, and the scope as a query', async () => {
    const reset = {
      market: null,
      removed: 0,
      thresholds: settingsFixture.thresholds,
    } as unknown as ThresholdsResetOut
    const calls = stubRecordingFetch(reset)
    await resetThresholds()
    await resetThresholds('sp500')

    expect(calls.map((call) => call.url)).toEqual([
      '/api/settings/thresholds/reset',
      '/api/settings/thresholds/reset?market=sp500',
    ])
    // The route takes no body parameter, so `{}` for symmetry with `refresh` would be invented.
    expect(calls[0]?.init).toEqual({ method: 'POST', headers: { Accept: 'application/json' } })
  })

  it('settings’ market scope keeps the existing spelling through the shared helper', async () => {
    const urls = stubFetch(settingsFixture)
    await settings({ market: 'sp500' })
    await settings({})

    expect(urls).toEqual(['/api/settings?market=sp500', '/api/settings'])
  })
})

describe('the add flow’s 422 keeps every problem, verbatim', () => {
  it('reports both validator sentences with the field each is about', async () => {
    // Recorded from `POST /api/markets` against the offline database: `_problem` renders one
    // `entry_problems` sentence as `{type: 'value_error.entry', loc: ['body', <field>], msg}` so the
    // add panel needs no second parser — `loc` names `body` and then the field, exactly as a
    // pydantic body failure does.
    stubFetch(
      {
        detail: [
          {
            type: 'value_error.entry',
            loc: ['body', 'id'],
            msg:
              "'Not A Slug' is not lowercase snake_case (it is a table key, a column name and " +
              'later a URL path)',
          },
          {
            type: 'value_error.entry',
            loc: ['body', 'note'],
            msg:
              "series (Not A Slug).note: 'equity' is no longer than the name; it must say why " +
              'this market is a reliable long-term one, not repeat what it is called',
          },
        ],
      },
      422,
    )
    const result = await addMarket({
      id: 'Not A Slug',
      name: 'Same Name',
      asset_class: 'equity',
      currency: 'USD',
      symbols: { yahoo: 'XYZ' },
      note: 'equity',
    })

    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.error.kind).toBe('refusal')
    if (result.error.kind !== 'refusal') return
    // Every problem, not the first: a person fixing a slug should not resubmit to find the second.
    expect(result.error.problems.length).toBeGreaterThan(1)
    // `field` is about a *query* parameter, so a body locator leaves it null — the panel reads `loc`.
    for (const problem of result.error.problems) {
      expect(problem.type).toBe('value_error.entry')
      expect(problem.field).toBeNull()
    }
    expect(result.error.problems[0]?.loc).toEqual(['body', 'id'])
    expect(result.error.problems[1]?.loc).toEqual(['body', 'note'])
    // The sentences are the registry's own, rendered verbatim rather than paraphrased.
    expect(result.error.problems[0]?.msg).toContain('is not lowercase snake_case')
    expect(result.error.problems[1]?.msg).toContain('is no longer than the name')
    expect(result.error.message).toContain('is not lowercase snake_case')
    expect(result.error.message).toContain('is no longer than the name')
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
    // `markets=` is a selector rather than a view field, exactly as `both=true` is, so the echoed
    // view is the default one and the market list is deliberately not reproduced here.
    ['compare_sp500_gold_dax.json', compareFixture, ''],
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

describe('the compare recording is internally consistent', () => {
  it('carries one overlay curve per market, in the resolved request order', () => {
    // `markets` is the resolved request order after de-duplication, and the overlay is built from
    // it, so the two lists agreeing is what lets a screen colour a curve by position.
    expect(COMPARE.overlay).toHaveLength(COMPARE.markets.length)
    expect(COMPARE.overlay.map((curve) => curve.series_id)).toEqual([...COMPARE.markets])
    expect(COMPARE.markets).toEqual(['sp500', 'gold', 'dax'])

    // Each curve keeps **its own** dates (plan D6), so the three are different lengths — the inner
    // join is the matrix's job. A curve is strictly ascending and its two axes agree, the invariant
    // `OverlayCurveOut._check_curve` enforces on the wire.
    for (const curve of COMPARE.overlay) {
      expect(curve.dates).toHaveLength(curve.values.length)
      expect(curve.dates.length).toBeGreaterThan(0)
      for (let position = 1; position < curve.dates.length; position += 1) {
        const earlier = curve.dates[position - 1] ?? ''
        const later = curve.dates[position] ?? ''
        if (!(earlier < later)) throw new Error(`dates not strictly ascending at ${position}`)
      }
    }
  })

  it('carries a square matrix that is symmetric by identity, with a diagonal of exactly 1', () => {
    // Identity, not near-equality: the backend refuses a matrix whose two readings of one pair
    // disagree (`matrix.equals(matrix.T)`), so `toBe` states the route's own rule.
    const { series: labels, cells } = COMPARE.correlation
    expect(cells).toHaveLength(labels.length)
    expect(labels).toEqual([...COMPARE.markets])

    for (const [rowIndex, row] of cells.entries()) {
      expect(row).toHaveLength(labels.length)
      for (const [columnIndex, cell] of row.entries()) {
        expect(cell).toBe(cells[columnIndex]?.[rowIndex])
      }
      // A series correlated with itself is exactly 1 — the payload's own claim about a measurable
      // series, and `null` only for a constant one, which none of these three is.
      expect(cells[rowIndex]?.[rowIndex]).toBe(1)
    }
  })

  it('reports an unmeasurable cell as null, never as 0', () => {
    // `0.0` reads as "uncorrelated", which is a different and confident claim; `FiniteFloat` maps
    // the analysis layer's NaN to `null` for exactly this reason.
    for (const row of COMPARE.correlation.cells) {
      for (const cell of row) {
        if (cell === null) continue
        expect(typeof cell).toBe('number')
      }
    }
    // And the claim is not vacuous for *this* recording: all three pairs are measurable.
    const measured = COMPARE.correlation.cells.flat().filter((cell) => cell !== null)
    expect(measured.length).toBe(9)
  })

  it('reports a paired count that is positive and no larger than the shortest curve', () => {
    // The honesty number of plan D6: the matrix saw the inner join, the overlay did not.
    const shortest = Math.min(...COMPARE.overlay.map((curve) => curve.dates.length))
    expect(COMPARE.correlation.paired_count).toBeGreaterThan(0)
    expect(COMPARE.correlation.paired_count).toBeLessThanOrEqual(shortest)
    // And it is smaller than the longest, which is what stops the matrix being read as if it had
    // seen every bar of the longest series.
    const longest = Math.max(...COMPARE.overlay.map((curve) => curve.dates.length))
    expect(COMPARE.correlation.paired_count).toBeLessThan(longest)
    // Both warning tuples are present and each names a series, because every series paid for the
    // join: the count alone would not say which one was clipped.
    expect(COMPARE.correlation.overlap_warnings.length).toBe(COMPARE.markets.length)
    for (const warning of COMPARE.correlation.overlap_warnings) {
      expect(COMPARE.markets.some((market) => warning.startsWith(`${market}:`))).toBe(true)
    }
  })

  it('places every timeline entry under a market in the request, inside the axis', () => {
    // A timeline deliberately does not inner-join, so an entry's dates are its own market's — which
    // is only meaningful if the entry names a market the request asked for.
    const { start, end, entries } = COMPARE.timeline
    expect(entries.length).toBeGreaterThan(0)
    for (const entry of entries) {
      expect(COMPARE.markets).toContain(entry.series_id)
      if (start !== null) expect(start <= entry.episode.peak_date).toBe(true)
      if (end !== null) expect(entry.episode.peak_date <= end).toBe(true)
      // An episode's own order is `peak → trough → recovery`, the invariant every payload carries.
      expect(entry.episode.peak_date < entry.episode.trough_date).toBe(true)
    }
    // Ascending by peak date, which is the order the payload promises.
    for (let position = 1; position < entries.length; position += 1) {
      const earlier = entries[position - 1]?.episode.peak_date ?? ''
      const later = entries[position]?.episode.peak_date ?? ''
      expect(earlier <= later).toBe(true)
    }
    // The axis is the **union** of the markets' spans, not the intersection: gold starts in 2000 and
    // the S&P's 1929 is still on this axis.
    expect(start).not.toBeNull()
    expect(end).not.toBeNull()
    expect(start !== null && start <= '2000-08-29').toBe(true)
  })
})

describe('the masked key recording never carries a key', () => {
  it('is the list route’s payload, with one row for the one dummy key', () => {
    expect(Object.keys(settingsKeysFixture)).toEqual(['keys'])
    expect(KEYS_LIST.keys).toHaveLength(1)
    expect(KEYS_LIST.keys[0]?.provider).toBe('fred')
  })

  it('gives each row exactly the four fields of the masked model, and no fifth', () => {
    // Derived from the recorded object rather than a hand-written list: a field the wire grew would
    // be a field this test has never heard of, which is the point of asserting on the data.
    const row = KEYS_LIST.keys[0]
    expect(row).toBeDefined()
    if (row === undefined) return
    expect(KEYS_LIST.keys).toHaveLength(1)
    expectSameMembers(Object.keys(row), ['provider', 'mask', 'added_at', 'used_by'])
    // No field name suggests a secret, and no value is long enough to be one: the mask is 8 chars.
    for (const name of Object.keys(row)) {
      expect(name.toLowerCase()).not.toContain('key')
      expect(name.toLowerCase()).not.toContain('api')
      expect(name.toLowerCase()).not.toContain('secret')
    }
  })

  it('masks the key with bullets and a four-character tail, never the value', () => {
    // `mask_key` shows the last four characters of a key of twelve or more, and nothing below that.
    // The recording's tail is `abcd` because the dummy key's was chosen to make that visible.
    const mask = KEYS_LIST.keys[0]?.mask ?? ''
    expect(mask.startsWith('••••')).toBe(true)
    expect(mask).toBe('••••abcd')
    // `used_by` is empty because no committed registry entry lists `fred` in its priority — the
    // honest answer plan R11 asks for rather than an implied benefit.
    expect(KEYS_LIST.keys[0]?.used_by).toEqual([])
    // `added_at` is a timestamp with an explicit offset, so a reader never guesses the zone.
    expect(KEYS_LIST.keys[0]?.added_at).toMatch(/^\d{4}-\d{2}-\d{2}T.*(Z|[+-]\d{2}:\d{2})$/)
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
