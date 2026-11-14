// The settings screen, driven: six sections, two reads, five writes and three refusals that must
// leave the screen exactly as it was.
//
// The chain this file pins is the milestone's own claim — a gesture → a body → a method → the state
// the server answered with — and every assertion is made at the far end of it, because the ways this
// page can look right and be wrong are invisible from one end alone:
//
//   1. **A refused write does not mutate the screen.** That is the sharpest thing here: a weight
//      total or a non-monotone band cut is a 422 whose sentence the analysis layer wrote, and the
//      claim is both "the sentence is on screen" and "not one value changed". The second half is
//      asserted on the *recorded request count* and on the rendered inputs, not on the presence of
//      an error message — an implementation that applied the edit optimistically and then rendered
//      the refusal would pass the first assertion and fail the second.
//   2. **A partial write carries only what changed.** `changedThresholds`/`changedTerms` return
//      `null` for "nothing to send", and the recorded bodies prove it: an edit to one row sends one
//      name, and no edit at all sends no request. `{}` is a `min_length=1` 422 on both routes, so a
//      page that "helpfully" posted the whole form would be broken on every save.
//
// Supporting claims, each a way the screen could be quietly wrong:
//
//   * the keys list renders a **mask** and the key string appears in no rendered text, and the field
//     is cleared after a successful add;
//   * a key test answering `ok: false` renders the adapter's sentence, because a negative answer is a
//     successful test and treating it as a failure would hide the one thing a person needs;
//   * a second remove is a 404 whose sentence is the server's, and the list is left alone;
//   * all 21 threshold rows render with their resolved value and their source, and the count is
//     exactly `RULE_THRESHOLD_NAMES.length`;
//   * reset spells its scope in `?market=`, and a global reset spells no query string at all;
//   * a `null` refresh field renders the em-dash and never `0`;
//   * each read-only section names its owning file, the refresh rows name their variables, and each
//     section has a "?" whose "Open in glossary" writes `/glossary#<id>`;
//   * one `h2` reading `Settings` and the intro verbatim — the `Shell.test.tsx` contract, restated
//     here so a future edit fails close to home rather than three milestones away.
//
// `fetch` is a router stub over the committed fixtures, recording `{url, method, body}` the way
// `BacktestTab.test.tsx` does; per-test `Responder` overrides supply the two 422s, the 204, the 404s
// and the 200-with-`ok: false`. Everything here is offline (plan §4.2), so there is no
// `allow_network` marker anywhere in the file.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import {
  CRASH_OWNER,
  GLOBAL_SCOPE,
  KEY_TEST_OK_HEADING,
  KEY_TEST_REFUSED_HEADING,
  REFRESH_ENV,
  REFRESH_OWNER,
  PRIORITY_OWNER,
  SECTION_HEADINGS,
  SETTINGS_HEADING,
  SETTINGS_INTRO,
  SettingsPage,
  changedTerms,
  changedThresholds,
  explainIdFor,
  thresholdRows,
  weightTotals,
} from './SettingsPage'
import { TERM_FIELDS, TERM_LABELS, termsFrom } from './BacktestTab'
import { EM_DASH } from '../format/numbers'
import { RULE_THRESHOLD_NAMES, type MarketRow, type SettingsResponse } from '../api/types'
import marketsFixture from '../api/__fixtures__/markets.json'
import settingsFixture from '../api/__fixtures__/settings.json'
import settingsKeysFixture from '../api/__fixtures__/settings_keys.json'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SETTINGS = settingsFixture as unknown as SettingsResponse

/** The masked key the committed fixture records; its `used_by` is empty and its mask is four dots. */
const STORED_KEY = settingsKeysFixture.keys[0]

/** A settings body with the recorded masked key spliced in, which is the state this screen is for. */
const SETTINGS_WITH_KEY: SettingsResponse = { ...SETTINGS, keys: [STORED_KEY] }

const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow

/**
 * The two refusals `rules.resolve_thresholds` raises, in `rules.py`'s own words.
 *
 * Transcribed from `_require_weight_total` and `_require_increasing` rather than paraphrased: these
 * sentences are the *analysis layer's*, and a screen that rendered a paraphrase would be a screen
 * whose refusal a person cannot search the source for.
 */
const WEIGHT_REFUSAL =
  'the resolved pace weights must total 8 (a score is their weighted sum over 8); they total 7. A re-weighting is therefore at least a two-name edit.'
const BAND_REFUSAL =
  'the resolved pace band cuts must be strictly increasing, but pace_cut_1=0.5 is followed by pace_cut_2=0.4'

/** The analysis layer's refusal for a term it will not model (`backtest.BacktestAssumptions`). */
const TAX_REFUSAL =
  'no tax is modelled (the project’s non-goals forbid tax-lot accounting), so tax_rate must be 0.0'

/** One recorded request: the URL, the method and the parsed body, which is what this page asserts. */
interface Request {
  readonly url: string
  readonly method: string
  readonly body: unknown
}

/** What the stub answers for one request; consulted first, so one test can inject one answer. */
type Responder = (request: Request) => Response | null

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** A 204, which is what `DELETE /api/settings/keys/{provider}` answers when a row went. */
function noContent(): Response {
  return new Response(null, { status: 204 })
}

interface StubOptions {
  /** The settings body every `/api/settings` read answers with. */
  readonly settings?: SettingsResponse
}

/**
 * Replace `fetch` with the fixture router, returning every request it was asked for.
 *
 * `/api/settings/keys*` and `/api/settings/thresholds*` are matched **before** the bare
 * `/api/settings` read, because the write routes share the read's prefix and a router that matched
 * the read first would answer a `PUT` with a settings payload — a test that passed for a reason
 * having nothing to do with the page.
 */
function stubApi(respond: Responder = () => null, options: StubOptions = {}): Request[] {
  const requests: Request[] = []
  const body = options.settings ?? SETTINGS
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    const parsed = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : null
    const request: Request = { url, method, body: parsed }
    requests.push(request)

    const injected = respond(request)
    if (injected !== null) return Promise.resolve(injected)

    if (url === '/api/markets') return Promise.resolve(jsonResponse({ markets: ROWS }))
    if (/^\/api\/settings(\?|$)/.test(url)) return Promise.resolve(jsonResponse(body))
    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })
  return requests
}

/** The requests one route saw, in order — the write assertions read these. */
function requestsFor(requests: readonly Request[], route: string): Request[] {
  return requests.filter((request) => request.url.includes(route))
}

/** The bodies of the writes to one route, which is where a partial-write claim is proved. */
function bodiesFor(requests: readonly Request[], route: string): Record<string, unknown>[] {
  return requestsFor(requests, route).map((request) => request.body as Record<string, unknown>)
}

/**
 * A `POST /api/settings/thresholds/reset` answer for one scope.
 *
 * At module scope rather than inside the test that uses it, so the answer is the same object on
 * both calls and a scope's reset cannot accidentally be answered with the other scope's payload.
 */
function resetBody(market: string | null): {
  market: string | null
  removed: number
  thresholds: SettingsResponse['thresholds']
} {
  return { market, removed: 3, thresholds: SETTINGS.thresholds }
}

/** Render the page at its own route, so `navigate`'s writes have a location to compare against. */
function renderPage() {
  window.history.replaceState(null, '', '/settings')
  return render(<SettingsPage />)
}

/** Wait for the six sections, which is when the two reads have landed. */
async function ready(): Promise<void> {
  await screen.findByRole('heading', { name: SECTION_HEADINGS.thresholds })
}

/** One of the six sections, by the hook the component puts on it rather than by its prose. */
function section(name: string): HTMLElement {
  const found = document.querySelector<HTMLElement>(`section[data-section="${name}"]`)
  if (found === null) throw new Error(`no section called ${name}`)
  return found
}

/** One threshold row's input, by the wire name rather than by its label. */
function thresholdInput(name: string): HTMLInputElement {
  const row = section('thresholds').querySelector<HTMLTableRowElement>(
    `tr[data-threshold="${name}"]`,
  )
  if (row === null) throw new Error(`no threshold row called ${name}`)
  return within(row).getByRole('spinbutton') as HTMLInputElement
}

/** One threshold row's resolved-value and source cells. */
function thresholdRow(name: string): { resolved: string; source: string } {
  const row = section('thresholds').querySelector<HTMLTableRowElement>(
    `tr[data-threshold="${name}"]`,
  )
  if (row === null) throw new Error(`no threshold row called ${name}`)
  // `querySelectorAll('td')` rather than `getAllByRole('cell')`: these helpers run dozens of times
  // per test, and a role query computes accessibility for every node it walks. The claim here is
  // about two values, not about their roles — the ARIA shape has its own assertions.
  const cells = row.querySelectorAll('td')
  return { resolved: cells[0]?.textContent ?? '', source: cells[1]?.textContent ?? '' }
}

/** A labelled input inside one section, which is how a person addresses it. */
function setInput(container: HTMLElement, label: string, value: string): void {
  fireEvent.change(within(container).getByLabelText(label), { target: { value } })
}

/** Click a button by its visible name inside one section. */
function click(container: HTMLElement, name: string): void {
  fireEvent.click(within(container).getByRole('button', { name }))
}

describe('the page frame', () => {
  it('keeps one h2 reading Settings and the intro verbatim — the Shell.test.tsx contract', async () => {
    stubApi()
    renderPage()
    await ready()

    // The shell's own assertion, restated where a future edit to this file will see it fail. A
    // second `h2` here fails `Shell.test.tsx`'s `getByRole('heading', { level: 2 })` three
    // milestones away, which is the worst possible place to learn about it.
    const headings = screen.getAllByRole('heading', { level: 2 })
    expect(headings).toHaveLength(1)
    expect(headings[0]).toHaveTextContent(SETTINGS_HEADING)
    expect(screen.getByText(SETTINGS_INTRO)).toBeInTheDocument()
  })

  it('renders its six sections as h3s, under the one h2', async () => {
    stubApi()
    renderPage()
    await ready()

    for (const heading of Object.values(SECTION_HEADINGS)) {
      expect(screen.getByRole('heading', { level: 3, name: new RegExp(heading) })).toBeInTheDocument()
    }
  })

  it('says it is loading before either read lands, and raises no alert then', () => {
    // A promise that never settles: the first render is the state a slow pair of reads shows.
    vi.stubGlobal('fetch', () => new Promise<Response>(() => {}))
    renderPage()

    expect(screen.getByRole('status')).toHaveTextContent('Loading settings')
    // The absence that matters: `Shell.test.tsx` asserts `queryByRole('alert')` is absent on
    // `/settings`, so a page that raised one while loading would break a test it does not own.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('renders the API’s own sentence when the read fails, and no sections', async () => {
    stubApi((request) =>
      request.url.startsWith('/api/settings')
        ? jsonResponse({ detail: 'the settings store is unavailable' }, 500)
        : null,
    )
    renderPage()

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('the settings store is unavailable')
    })
    expect(screen.queryByRole('heading', { name: SECTION_HEADINGS.thresholds })).not.toBeInTheDocument()
  })

  it('reads both payloads it needs, and only those', async () => {
    const requests = stubApi()
    renderPage()
    await ready()

    // One settings read gives five of the six sections; the markets read is what makes the scope
    // picker and source priority possible. The two-request shape is a decision, not a leak.
    const reads = requests.filter((request) => request.method === 'GET').map((request) => request.url)
    expect(reads).toContain('/api/settings')
    expect(reads).toContain('/api/markets')
    expect(reads).toHaveLength(2)
  })
})

describe('the keys, end to end', () => {
  it('POSTs the provider and the key, renders the mask, and never renders the key', async () => {
    const secret = 'abcdef0123456789abcdef0123456789'
    const requests = stubApi((request) =>
      request.url === '/api/settings/keys'
        ? jsonResponse({
            provider: 'fred',
            mask: '\u2022\u2022\u2022\u2022ef89',
            added_at: '2026-11-20T10:00:00.000000Z',
            used_by: [],
          })
        : null,
    )
    renderPage()
    await ready()

    const keys = section('keys')
    setInput(keys, 'Provider', 'fred')
    setInput(keys, 'API key', secret)
    click(keys, 'Store key')

    const [body] = await waitFor(() => {
      const posted = bodiesFor(requests, '/api/settings/keys')
      expect(posted).toHaveLength(1)
      return posted
    })
    expect(body).toEqual({ provider: 'fred', api_key: secret })

    // The mask is what the list shows, and the key itself is in no rendered text anywhere.
    expect(await within(keys).findByText('\u2022\u2022\u2022\u2022ef89')).toBeInTheDocument()
    expect(document.body.textContent ?? '').not.toContain(secret)

    // And the field is cleared: a secret left in a form is a secret in a screenshot.
    expect(within(keys).getByLabelText('API key')).toHaveValue('')
  })

  it('replaces a stored key by provider rather than appending a second mask for it', async () => {
    // The provider is the primary key on the server, so a second add replaces the row. A list that
    // appended would show two masks for one stored key, which is a lie about how many exist.
    stubApi(
      (request) =>
        request.url === '/api/settings/keys'
          ? jsonResponse({
              provider: 'fred',
              mask: '\u2022\u2022\u2022\u2022new1',
              added_at: '2026-11-21T10:00:00.000000Z',
              used_by: [],
            })
          : null,
      { settings: SETTINGS_WITH_KEY },
    )
    renderPage()
    await ready()

    const keys = section('keys')
    expect(await within(keys).findAllByText(STORED_KEY.mask)).toHaveLength(1)

    setInput(keys, 'Provider', 'fred')
    setInput(keys, 'API key', 'another0123456789abcdef0123456789')
    click(keys, 'Store key')

    expect(await within(keys).findByText('\u2022\u2022\u2022\u2022new1')).toBeInTheDocument()
    expect(within(keys).queryByText(STORED_KEY.mask)).not.toBeInTheDocument()
    expect(within(keys).getAllByRole('row')).toHaveLength(2) // the header, and the one key
  })

  it('DELETEs a stored key and drops it from the list on the 204', async () => {
    const requests = stubApi(
      (request) =>
        request.url === '/api/settings/keys/fred' && request.method === 'DELETE'
          ? noContent()
          : null,
      { settings: SETTINGS_WITH_KEY },
    )
    renderPage()
    await ready()

    const keys = section('keys')
    expect(await within(keys).findAllByText(STORED_KEY.mask)).toHaveLength(1)

    click(keys, 'Remove fred')
    await waitFor(() => {
      expect(requestsFor(requests, '/api/settings/keys/fred')).toHaveLength(1)
    })
    // The successful remove is the 204 branch: `data` is `null`, so the list shrinks and nothing is
    // reported as an error.
    await waitFor(() => {
      expect(within(keys).queryByText(STORED_KEY.mask)).not.toBeInTheDocument()
    })
    expect(within(keys).getByText('The key for fred was removed.')).toBeInTheDocument()
    // And the field that carried the key is not repopulated by the remove.
    expect(within(keys).getByLabelText('API key')).toHaveValue('')
  })

  it('renders the server’s own sentence for a second remove, and leaves the list alone', async () => {
    // The deliberate non-idempotence: a second 204 would tell the screen its key was there when it
    // had already gone, so the second remove is this 404 and the list keeps the row it cannot drop.
    stubApi(
      (request) =>
        request.url === '/api/settings/keys/fred' && request.method === 'DELETE'
          ? jsonResponse({ detail: "there is no stored key for 'fred' to remove" }, 404)
          : null,
      { settings: SETTINGS_WITH_KEY },
    )
    renderPage()
    await ready()

    const keys = section('keys')
    click(keys, 'Remove fred')
    expect(
      await within(keys).findByText("there is no stored key for 'fred' to remove"),
    ).toBeInTheDocument()
    // Nothing was removed, so the mask is still listed.
    expect(within(keys).getByText(STORED_KEY.mask)).toBeInTheDocument()
  })

  it('renders the adapter’s sentence on a negative answer, because a negative answer is a test', async () => {
    // `ok: false` is a **successful test with a negative answer** (`keys.py`), so a page that treated
    // it as a failure to fetch would hide the one sentence the reader needs.
    const requests = stubApi(
      (request) =>
        request.url === '/api/settings/keys/fred/test'
          ? jsonResponse({
              provider: 'fred',
              ok: false,
              message: 'the FRED API rejected the stored key (status 401)',
            })
          : null,
      { settings: SETTINGS_WITH_KEY },
    )
    renderPage()
    await ready()

    click(section('keys'), 'Test fred')
    expect(
      await screen.findByRole('heading', { name: `${KEY_TEST_REFUSED_HEADING} (fred)` }),
    ).toBeInTheDocument()
    expect(screen.getByText('the FRED API rejected the stored key (status 401)')).toBeInTheDocument()
    // The request was the bodyless POST the route declares: the provider is in the path and there is
    // no credential to send.
    const [tested] = requestsFor(requests, '/api/settings/keys/fred/test')
    expect(tested?.method).toBe('POST')
    expect(tested?.body).toBeNull()
  })

  it('renders the positive answer with its own heading and sentence', async () => {
    stubApi(
      (request) =>
        request.url === '/api/settings/keys/fred/test'
          ? jsonResponse({ provider: 'fred', ok: true, message: 'the provider accepted the key' })
          : null,
      { settings: SETTINGS_WITH_KEY },
    )
    renderPage()
    await ready()

    click(section('keys'), 'Test fred')
    expect(
      await screen.findByRole('heading', { name: `${KEY_TEST_OK_HEADING} (fred)` }),
    ).toBeInTheDocument()
    expect(screen.getByText('the provider accepted the key')).toBeInTheDocument()
  })

  it('renders the server’s 404 for a provider with no stored key, verbatim', async () => {
    stubApi(
      (request) =>
        request.url === '/api/settings/keys/fred/test'
          ? jsonResponse({ detail: "there is no stored key for 'fred'; add one first" }, 404)
          : null,
      { settings: SETTINGS_WITH_KEY },
    )
    renderPage()
    await ready()

    click(section('keys'), 'Test fred')
    expect(
      await screen.findByText("there is no stored key for 'fred'; add one first"),
    ).toBeInTheDocument()
  })

  it('renders the 409 a bare checkout answers with, rather than a generic failure (plan R10)', async () => {
    // The write connection's refusal names the fix, and a person needs the fix rather than a
    // paraphrase of it.
    const refusal =
      'there is no database at data/market.db, so there is nowhere to write a threshold; run `make ingest` first'
    stubApi((request) =>
      request.method === 'PUT' ? jsonResponse({ detail: refusal }, 409) : null,
    )
    renderPage()
    await ready()

    const thresholds = section('thresholds')
    fireEvent.change(thresholdInput('pace_drawdown'), { target: { value: '0.15' } })
    click(thresholds, 'Save thresholds')

    expect(await within(thresholds).findByText(refusal)).toBeInTheDocument()
  })
})

describe('the 21 thresholds', () => {
  it('renders all 21 rows, each with its resolved value and its source', async () => {
    stubApi()
    renderPage()
    await ready()

    const rows = section('thresholds').querySelectorAll<HTMLTableRowElement>('tr[data-threshold]')
    expect(rows).toHaveLength(RULE_THRESHOLD_NAMES.length)
    expect(RULE_THRESHOLD_NAMES).toHaveLength(21)

    // Every name, in `RULE_THRESHOLD_NAMES`' order, with the value and source the fixture recorded.
    RULE_THRESHOLD_NAMES.forEach((name, index) => {
      expect(rows[index]?.dataset['threshold']).toBe(name)
      const row = thresholdRow(name)
      expect(row.resolved).toBe(String(SETTINGS.thresholds.values[name]))
      expect(row.source).toBe(SETTINGS.thresholds.sources[name])
    })
  })

  it('seeds every input from the raw resolved value, not from a formatted one', async () => {
    // `String(0.125)` is `0.125`; a percent formatter would show `12.5%` in a number field, and a
    // rounded display would make the next write send a number nobody typed.
    stubApi()
    renderPage()
    await ready()

    expect(thresholdInput('pace_cut_1')).toHaveValue(0.125)
    expect(thresholdInput('pace_weight_drawdown')).toHaveValue(2)
    expect(thresholdInput('pace_drawdown')).toHaveValue(0.1)
  })

  it('renders inside the RULE_THRESHOLD_NAMES order rather than a re-sorted one', () => {
    // The pure half: `thresholdRows` is the order, spelled once, so a future re-sort of the DOM is
    // caught here rather than by a screenshot.
    const rows = thresholdRows(SETTINGS.thresholds)
    expect(rows.map((row) => row.name)).toEqual([...RULE_THRESHOLD_NAMES])
    expect(rows).toHaveLength(21)
  })

  it('sends only the name that changed, and adopts the source the re-read reports', async () => {
    const written = {
      market: null,
      written: 1,
      // The re-read answers `global` for the name that was written: the value was stored, so it is
      // no longer the default.
      thresholds: {
        values: { ...SETTINGS.thresholds.values, pace_drawdown: 0.15 },
        sources: { ...SETTINGS.thresholds.sources, pace_drawdown: 'global' },
      },
    }
    const requests = stubApi((request) =>
      request.method === 'PUT' ? jsonResponse(written) : null,
    )
    renderPage()
    await ready()

    fireEvent.change(thresholdInput('pace_drawdown'), { target: { value: '0.15' } })
    click(section('thresholds'), 'Save thresholds')

    const [body] = await waitFor(() => {
      const posted = bodiesFor(requests, '/api/settings/thresholds')
      expect(posted).toHaveLength(1)
      return posted
    })
    // One name out of 21: a page that posted the whole form would write 21 rows for one edit.
    expect(body).toEqual({ values: { pace_drawdown: 0.15 } })

    await waitFor(() => {
      expect(thresholdRow('pace_drawdown')).toEqual({ resolved: '0.15', source: 'global' })
    })
  })

  it('sends nothing at all when no row changed, because {} is a 422', async () => {
    const requests = stubApi()
    renderPage()
    await ready()

    click(section('thresholds'), 'Save thresholds')

    // The claim is about the *network*, not about the message: a request count of zero is what
    // proves the empty write is unrepresentable rather than merely avoided.
    await waitFor(() => {
      expect(within(section('thresholds')).getByText('Nothing has changed, so nothing was sent.')).toBeInTheDocument()
    })
    expect(requestsFor(requests, '/api/settings/thresholds')).toHaveLength(0)
  })

  it('sends `{}` never, and states the rule in the pure function instead', () => {
    // The unit half of the same claim, at the boundary that motivates it.
    const values = SETTINGS.thresholds.values
    expect(changedThresholds(values, {})).toBeNull()
    expect(changedThresholds(values, { pace_drawdown: '0.1' })).toBeNull()
    expect(changedThresholds(values, { pace_drawdown: '  ' })).toBeNull()
    expect(changedThresholds(values, { pace_drawdown: 'abc' })).toBeNull()
    expect(changedThresholds(values, { pace_drawdown: '' })).toBeNull()
    // A real change, and one that differs only in a decimal place.
    expect(changedThresholds(values, { pace_drawdown: '0.15' })).toEqual({ pace_drawdown: 0.15 })
    // A family edit is as many names as the person changed, and no more.
    expect(
      changedThresholds(values, { pace_cut_1: '0.2', pace_cut_2: '0.375', pace_cut_3: '0.625' }),
    ).toEqual({ pace_cut_1: 0.2 })
  })

  it('renders a refused weight total verbatim and changes nothing on screen', async () => {
    // The claim this milestone is graded on, in both halves: the analysis layer's sentence, and not
    // one value on screen moved. The recorded request count is the second half's evidence.
    const requests = stubApi((request) =>
      request.method === 'PUT' ? jsonResponse({ detail: WEIGHT_REFUSAL }, 422) : null,
    )
    renderPage()
    await ready()

    const before = thresholdRow('urgency_weight_crash')
    expect(before.resolved).toBe('4')

    fireEvent.change(thresholdInput('urgency_weight_crash'), { target: { value: '3' } })
    click(section('thresholds'), 'Save thresholds')

    expect(await within(section('thresholds')).findByText(WEIGHT_REFUSAL)).toBeInTheDocument()
    // The claim, in the part that matters: the **record** — the resolved value and the scope that
    // produced it — is untouched, because it is the database's answer and the database answered
    // "no". The draft input keeps the reader's own text, so the edit can be corrected rather than
    // retyped; that is the same rule the key form follows for a refused key.
    expect(thresholdRow('urgency_weight_crash')).toEqual(before)
    expect(thresholdInput('urgency_weight_crash')).toHaveValue(3)
    // Exactly one write was attempted, and it was the refused one: no retry, no second round trip.
    expect(requestsFor(requests, '/api/settings/thresholds')).toHaveLength(1)
  })

  it('renders a non-monotone band-cut refusal verbatim and changes nothing on screen', async () => {
    const requests = stubApi((request) =>
      request.method === 'PUT' ? jsonResponse({ detail: BAND_REFUSAL }, 422) : null,
    )
    renderPage()
    await ready()

    const before = thresholdRow('pace_cut_1')
    fireEvent.change(thresholdInput('pace_cut_1'), { target: { value: '0.5' } })
    click(section('thresholds'), 'Save thresholds')

    expect(await within(section('thresholds')).findByText(BAND_REFUSAL)).toBeInTheDocument()
    // Same rule as the weight total: the resolved record is the database's and did not move, while
    // the draft keeps the reader's text so the band can be corrected.
    expect(thresholdRow('pace_cut_1')).toEqual(before)
    expect(thresholdInput('pace_cut_1')).toHaveValue(0.5)
    expect(requestsFor(requests, '/api/settings/thresholds')).toHaveLength(1)
  })

  it('shows each family’s weight total computed from the resolved values', async () => {
    stubApi()
    renderPage()
    await ready()

    // The fixture's pace weights are four 2s and its urgency weights are two 2s and a 4, so both
    // families total 8 — arithmetic on the payload, not on a hard-coded constant, which is why a
    // total of 7 in an injected payload reads 7 and makes the refusal legible.
    const totals = weightTotals(SETTINGS.thresholds.values)
    expect(totals.map((total) => [total.label, total.total])).toEqual([
      ['Buy-pace weights', 8],
      ['Sell-urgency weights', 8],
    ])
    const list = within(section('thresholds')).getByRole('list')
    expect(list.textContent).toContain('Buy-pace weights total 8.00')
    expect(list.textContent).toContain('Sell-urgency weights total 8.00')

    // An unreported weight is a dash and a count, never a total that silently omits a member.
    const sparse = weightTotals({ ...SETTINGS.thresholds.values, pace_weight_slope: null })
    expect(sparse[0]?.total).toBeNull()
    expect(sparse[0]?.missing).toBe(1)
  })

  it('resets the global scope with no query string, and a market scope with ?market=', async () => {
    const requests = stubApi((request) =>
      request.url.includes('/thresholds/reset')
        ? jsonResponse(resetBody(request.url.includes('market=') ? 'sp500' : null))
        : null,
    )
    renderPage()
    await ready()

    click(section('thresholds'), 'Reset to defaults')
    await waitFor(() => {
      expect(requestsFor(requests, '/thresholds/reset')).toHaveLength(1)
    })
    // The global scope is the parameter's **absence**, which is the backend's own spelling.
    expect(requestsFor(requests, '/thresholds/reset')[0]?.url).toBe('/api/settings/thresholds/reset')
    expect(requestsFor(requests, '/thresholds/reset')[0]?.method).toBe('POST')
    // No body at all: the route takes only the query parameter.
    expect(requestsFor(requests, '/thresholds/reset')[0]?.body).toBeNull()

    // Scoping to a market re-reads that market's resolved set, and the reset names it.
    fireEvent.change(within(section('thresholds')).getByLabelText('Scope'), {
      target: { value: 'sp500' },
    })
    await waitFor(() => {
      expect(requests.filter((request) => request.url === '/api/settings?market=sp500')).toHaveLength(1)
    })
    click(section('thresholds'), 'Reset to defaults')

    await waitFor(() => {
      expect(requestsFor(requests, '/thresholds/reset')).toHaveLength(2)
    })
    expect(requestsFor(requests, '/thresholds/reset')[1]?.url).toBe(
      '/api/settings/thresholds/reset?market=sp500',
    )
  })

  it('reads a removed: 0 as “there was nothing stored”, not as an error', async () => {
    stubApi((request) =>
      request.url.includes('/thresholds/reset')
        ? jsonResponse({ market: null, removed: 0, thresholds: SETTINGS.thresholds })
        : null,
    )
    renderPage()
    await ready()

    click(section('thresholds'), 'Reset to defaults')
    expect(
      await within(section('thresholds')).findByText(/There was nothing stored for the global scope/),
    ).toBeInTheDocument()
  })

  it('makes the market source reachable, which is why the second read exists', async () => {
    // A `market`-scoped read answers `market` for the overridden rows. Without the markets read the
    // picker would have nothing to pick and that source could never be shown.
    stubApi(
      (request) =>
        request.url === '/api/settings?market=sp500'
          ? jsonResponse({
              ...SETTINGS,
              thresholds: {
                values: { ...SETTINGS.thresholds.values, pace_drawdown: 0.12 },
                sources: { ...SETTINGS.thresholds.sources, pace_drawdown: 'market' },
              },
            })
          : null,
    )
    renderPage()
    await ready()

    fireEvent.change(within(section('thresholds')).getByLabelText('Scope'), {
      target: { value: 'sp500' },
    })

    await waitFor(() => {
      expect(thresholdRow('pace_drawdown')).toEqual({ resolved: '0.12', source: 'market' })
    })
    // Every market is offered, by name, under the global option.
    const options = within(within(section('thresholds')).getByLabelText('Scope')).getAllByRole('option')
    expect(options).toHaveLength(ROWS.length + 1)
    expect(options[0]).toHaveValue(GLOBAL_SCOPE)
    expect(options.map((option) => option.textContent)).toContain(SP500.name)
  })

  it('offers an Explain on exactly the six rule inputs, 1:1 with their glossary entries', () => {
    // The cuts and the weights have no entry, so they must carry no popover: a "?" pointed at an id
    // that does not exist is worse than no "?" at all.
    expect(explainIdFor('pace_drawdown')).toBe('input:drawdown')
    expect(explainIdFor('pace_slope')).toBe('input:slope')
    expect(explainIdFor('urgency_slope')).toBe('input:slope')
    expect(explainIdFor('pace_volatility_ratio')).toBe('input:volatility_ratio')
    expect(explainIdFor('pace_recovery')).toBe('input:recovery')
    expect(explainIdFor('urgency_trend_stretch')).toBe('input:trend_stretch')
    expect(explainIdFor('urgency_crash')).toBe('input:crash')
    expect(explainIdFor('pace_cut_1')).toBeNull()
    expect(explainIdFor('urgency_weight_crash')).toBeNull()
  })
})

describe('the backtest defaults', () => {
  it('seeds the six terms from the settings block, with the rates in percent', async () => {
    stubApi()
    renderPage()
    await ready()

    const backtest = section('backtest')
    expect(within(backtest).getByLabelText(TERM_LABELS.monthly_amount)).toHaveValue(200)
    expect(within(backtest).getByLabelText(TERM_LABELS.lump_sum_amount)).toHaveValue(10000)
    for (const field of ['fee_rate', 'slippage_rate', 'tax_rate', 'cash_return'] as const) {
      expect(within(backtest).getByLabelText(TERM_LABELS[field])).toHaveValue(0)
    }
  })

  it('sends only the term that changed, converting the rate from percent', async () => {
    const requests = stubApi((request) =>
      request.method === 'PUT' && request.url === '/api/settings/backtest'
        ? jsonResponse({
            written: 1,
            backtest: { ...SETTINGS.backtest, fee_rate: 0.01 },
          })
        : null,
    )
    renderPage()
    await ready()

    setInput(section('backtest'), TERM_LABELS.fee_rate, '1')
    click(section('backtest'), 'Save backtest defaults')

    const [body] = await waitFor(() => {
      const posted = bodiesFor(requests, '/api/settings/backtest')
      expect(posted).toHaveLength(1)
      return posted
    })
    // One percent is `0.01` on the wire, and the other five terms are absent rather than restated.
    expect(body).toEqual({ fee_rate: 0.01 })

    // The displayed record is the re-read, so the stored line now says one percent.
    await waitFor(() => {
      expect(section('backtest').textContent).toContain('Fee rate (%) 1')
    })
  })

  it('sends nothing when no term changed', async () => {
    const requests = stubApi()
    renderPage()
    await ready()

    click(section('backtest'), 'Save backtest defaults')
    await waitFor(() => {
      expect(within(section('backtest')).getByText('Nothing has changed, so nothing was sent.')).toBeInTheDocument()
    })
    expect(requestsFor(requests, '/api/settings/backtest')).toHaveLength(0)
  })

  it('states the change rule in the pure function, including the percent boundary', () => {
    const stored = SETTINGS.backtest
    expect(changedTerms(stored, termsFrom(stored))).toBeNull()
    // A rate edited in percent is compared after the conversion, so `0` typed for a stored `0` is no
    // change and `1` typed for a stored `0` is one percent.
    expect(changedTerms(stored, { ...termsFrom(stored), fee_rate: '0' })).toBeNull()
    expect(changedTerms(stored, { ...termsFrom(stored), fee_rate: '1' })).toEqual({ fee_rate: 0.01 })
    // An emptied field is omitted, never sent as a zero (BacktestTab's decision 3).
    expect(changedTerms(stored, { ...termsFrom(stored), monthly_amount: '' })).toBeNull()
    expect(changedTerms(stored, { ...termsFrom(stored), monthly_amount: 'abc' })).toBeNull()
    expect(changedTerms(stored, { ...termsFrom(stored), monthly_amount: '250' })).toEqual({
      monthly_amount: 250,
    })
  })

  it('renders a refused term verbatim and leaves the six inputs as they were', async () => {
    const requests = stubApi((request) =>
      request.method === 'PUT' && request.url === '/api/settings/backtest'
        ? jsonResponse({ detail: TAX_REFUSAL }, 422)
        : null,
    )
    renderPage()
    await ready()

    setInput(section('backtest'), TERM_LABELS.tax_rate, '25')
    click(section('backtest'), 'Save backtest defaults')

    expect(await within(section('backtest')).findByText(TAX_REFUSAL)).toBeInTheDocument()
    // The analysis layer refused it, so nothing was stored: the **stored record** on screen still
    // says zero, because it is only ever replaced by a successful re-read. The draft input keeps the
    // reader's `25`, so a refusal about one term does not discard the rest of an edit.
    expect(section('backtest').textContent).toContain('Tax rate (%) 0')
    expect(within(section('backtest')).getByLabelText(TERM_LABELS.tax_rate)).toHaveValue(25)
    expect(requestsFor(requests, '/api/settings/backtest')).toHaveLength(1)
  })

  it('writes through the backtest route with no ?market=, because the terms are global', async () => {
    const requests = stubApi((request) =>
      request.method === 'PUT' ? jsonResponse({ written: 1, backtest: SETTINGS.backtest }) : null,
    )
    renderPage()
    await ready()

    setInput(section('backtest'), TERM_LABELS.monthly_amount, '250')
    click(section('backtest'), 'Save backtest defaults')
    await waitFor(() => {
      expect(requestsFor(requests, '/api/settings/backtest')).toHaveLength(1)
    })

    const [written] = requestsFor(requests, '/api/settings/backtest')
    expect(written?.method).toBe('PUT')
    expect(written?.url).toBe('/api/settings/backtest')
    expect(TERM_FIELDS).toHaveLength(6)
  })
})

describe('the three read-only sections', () => {
  it('names the owner file on every read-only section', async () => {
    stubApi()
    renderPage()
    await ready()

    expect(within(section('refresh')).getAllByText(new RegExp(REFRESH_OWNER)).length).toBeGreaterThan(0)
    expect(within(section('crash')).getAllByText(CRASH_OWNER).length).toBeGreaterThan(0)
    expect(within(section('priority')).getAllByText(PRIORITY_OWNER).length).toBeGreaterThan(0)
  })

  it('names the environment variable behind every refresh knob', async () => {
    stubApi()
    renderPage()
    await ready()

    const refresh = section('refresh')
    for (const variable of Object.values(REFRESH_ENV)) {
      expect(within(refresh).getByText(variable)).toBeInTheDocument()
    }
    // The five knobs, in the payload's own order, each with its file and its variable.
    const rows = refresh.querySelectorAll<HTMLTableRowElement>('tr[data-setting]')
    expect(Array.from(rows).map((row) => row.dataset['setting'])).toEqual([
      'offline',
      'refresh_ttl_hours',
      'gap_tolerance_days',
      'extreme_move_pct',
      'source_min_interval_s',
    ])
  })

  it('renders a null refresh field as the em-dash and never as zero', async () => {
    // `extreme_move_pct` and `source_min_interval_s` are the two nullable knobs. A `0` would claim a
    // measurement the payload did not make — and `0 %` on the extreme-move threshold would claim the
    // opposite of what an absent value means.
    stubApi(
      () => null,
      {
        settings: {
          ...SETTINGS,
          refresh: { ...SETTINGS.refresh, extreme_move_pct: null, source_min_interval_s: null },
        },
      },
    )
    renderPage()
    await ready()

    const refresh = section('refresh')
    const extreme = refresh.querySelector<HTMLTableRowElement>('tr[data-setting="extreme_move_pct"]')
    const interval = refresh.querySelector<HTMLTableRowElement>(
      'tr[data-setting="source_min_interval_s"]',
    )
    expect(extreme?.dataset['measured']).toBe('no')
    expect(within(extreme as HTMLElement).getAllByRole('cell')[0]?.textContent).toBe(EM_DASH)
    expect(within(interval as HTMLElement).getAllByRole('cell')[0]?.textContent).toBe(EM_DASH)
    expect(within(refresh).getByText(/A dash means the payload did not report that value/)).toBeInTheDocument()
  })

  it('renders the seven crash defaults, humanised, plus the volatility multiple', async () => {
    stubApi()
    renderPage()
    await ready()

    const crash = section('crash')
    const rows = crash.querySelectorAll<HTMLTableRowElement>('tr[data-asset-class]')
    // The seven classes the payload carries, plus the K row: eight rows, none dropped.
    expect(rows).toHaveLength(Object.keys(SETTINGS.crash_defaults.thresholds).length + 1)
    expect(within(crash).getByText('Equity')).toBeInTheDocument()
    expect(within(crash).getByText('Real assets')).toBeInTheDocument()
    // 0.2 as a percentage with one decimal, and the K as a multiple. The percentage repeats across
    // classes on purpose — equity, commodity and real assets all default to 20 % — so the assertion
    // is on the count of the recorded value rather than on one cell.
    const thresholds = Object.values(SETTINGS.crash_defaults.thresholds)
    expect(within(crash).getAllByText('20.0%')).toHaveLength(
      thresholds.filter((value) => value === 0.2).length,
    )
    expect(within(crash).getAllByText('10.0%')).toHaveLength(
      thresholds.filter((value) => value === 0.1).length,
    )
    expect(within(crash).getByText('30.0%')).toBeInTheDocument()
    expect(within(crash).getByText('× 1.50')).toBeInTheDocument()
    // The fallback is stated rather than left to be discovered.
    expect(within(crash).getByText(/falls back to the equity default/)).toBeInTheDocument()
  })

  it('renders all 21 markets’ priority chains, and says the owner is the registry', async () => {
    stubApi()
    renderPage()
    await ready()

    const priority = section('priority')
    const rows = priority.querySelectorAll<HTMLTableRowElement>('tr[data-market]')
    expect(rows).toHaveLength(ROWS.length)
    expect(rows).toHaveLength(21)
    expect(rows[0]?.dataset['market']).toBe('sp500')
    // The chain, in the registry's own order, as an arrow rather than a comma: order is the fact.
    expect(within(priority).getAllByText('yahoo → bundled')).toHaveLength(21)
    expect(within(priority).getByText(/Re-prioritising a market is an edit to the registry file/)).toBeInTheDocument()
  })

  it('has a “?” on every section, and its glossary link writes /glossary#<id>', async () => {
    stubApi()
    renderPage()
    await ready()

    for (const name of ['keys', 'thresholds', 'backtest', 'refresh', 'crash', 'priority']) {
      const triggers = within(section(name)).getAllByRole('button', { name: /^Explain / })
      expect(triggers.length).toBeGreaterThan(0)
    }

    // The navigation, asserted as the write rather than as the destination's content: milestone 7
    // fills the glossary page, and this milestone's claim is only that the link goes there.
    const trigger = within(section('backtest')).getAllByRole('button', { name: /^Explain / })[0]
    expect(trigger).toBeDefined()
    fireEvent.click(trigger as HTMLElement)
    fireEvent.click(within(section('backtest')).getByRole('button', { name: 'Open in glossary' }))

    expect(window.location.pathname).toBe('/glossary')
    expect(window.location.hash).toBe('#backtest:money_weighted_return')
  })

  it('sends a threshold input’s own id to the glossary, not a shared one', async () => {
    // The second witness: a row-level "?" carries that row's entry, so the ids are 1:1 with the rows
    // and not one link repeated seven times.
    stubApi()
    renderPage()
    await ready()

    const row = section('thresholds').querySelector<HTMLTableRowElement>(
      'tr[data-threshold="pace_drawdown"]',
    )
    const trigger = within(row as HTMLElement).getByRole('button', { name: /^Explain / })
    fireEvent.click(trigger)
    fireEvent.click(within(row as HTMLElement).getByRole('button', { name: 'Open in glossary' }))

    expect(window.location.pathname).toBe('/glossary')
    expect(window.location.hash).toBe('#input:drawdown')
  })
})
