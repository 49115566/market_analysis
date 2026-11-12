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
// The series/stats pair is recorded with **no** `start`/`end` window on purpose. `/series` returns
// the windowed values while the pipeline computes `moving_average_level` over the pre-window series,
// so a trailing mean over the returned values equals `/stats`'s figure only when there is no window.
// Milestone 7's overlay-equality assertion depends on that, and nothing would notice a windowed
// recording until it tried. This comment is here because a JSON file cannot carry one.

import { afterEach, describe, expect, it, vi } from 'vitest'

import { episodes, markets, pace, series, settings, stats, toQuery } from './client'
import {
  DEFAULT_VIEW,
  FLAGS,
  KEYS,
  PACE_BANDS,
  RULE_THRESHOLD_NAMES,
  URGENCY_BANDS,
  VIEW_FIELDS,
  type ViewState,
} from './types'
import episodesFixture from './__fixtures__/episodes_sp500.json'
import marketsFixture from './__fixtures__/markets.json'
import paceFixture from './__fixtures__/pace_sp500.json'
import seriesFixture from './__fixtures__/series_sp500.json'
import settingsFixture from './__fixtures__/settings.json'
import statsFixture from './__fixtures__/stats_sp500.json'
import viewContract from './__fixtures__/view_contract.json'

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
  })

  it('records the 21 thresholds under the names the client knows', () => {
    expectSameMembers(Object.keys(settingsFixture.thresholds.values), RULE_THRESHOLD_NAMES)
  })
})
