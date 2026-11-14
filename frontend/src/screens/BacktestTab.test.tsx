// The Backtest tab, driven: both modes, both curves, the comparison table and the in-sample label.
//
// The chain this file pins is the phase's own — a gesture → a body → a `POST` → the two curves and
// thirteen rows — and every assertion is made at the far end of it, because the two ways this tab
// can look right and be wrong are invisible from one end alone:
//
//   1. **One `POST` per click.** A tab that posted on a keystroke, or on a re-render, would still
//      render the right table; only counting the requests catches it. The stub therefore records
//      `{url, method, body}` rather than only the URL — the body is what decides which mode and
//      which terms the server saw, and `PeaksTab.test.tsx`'s URL-only stub could not answer it.
//   2. **The body carries the mode's own date and not the other's.** `contributions` sends `start`,
//      `lump_sum` sends `lump_sum_date`, and neither sends both: one fact stated twice is two
//      chances to disagree (the client's `BacktestRequestIn` docstring says the same).
//
// Supporting claims, each a way the screen could be quietly wrong:
//
//   * the six terms are seeded from `/api/settings`' own block — including the percent boundary,
//     `0.0125 → '1.25'` — and an empty term is **omitted** from the body rather than sent as `0`;
//   * a success draws exactly two line series and renders all thirteen rows through the unit table
//     (`rule_moves` is `65`, not `65%`);
//   * the assumptions block is the response's **echo**, so it still describes the run after a term
//     is edited;
//   * a refused run renders the server's own sentence and **no table** — the result is cleared;
//   * `tnx` and a `health: null` row issue **zero** fetches, settings read included, and say why;
//   * `role="note"` appears at most once, because the in-sample element is deliberately not one
//     (`Shell.test.tsx` counts notes on `tnx`).
//
// `fetch` is a router stub over the committed fixtures. The two response payloads are 610 KB each
// and unwindowed, so the assertions that read the drawn option read series names, lengths and the
// endpoints — never a deep comparison of 24 833 points.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { getInstanceByDom, type EChartsType } from 'echarts/core'

import { BASELINE_SERIES_NAME, RULE_SERIES_NAME } from '../charts/backtestOption'
import { BACKTEST_SUMMARY_KEYS, formatBacktest } from '../format/backtest'
import { BACKTEST_EXPLANATIONS, explanationFor } from '../glossary/entries'
import { FRAMING } from '../glossary/model'
import { NOT_STORED, YIELD_NOT_CHARTED } from './OverviewTab'
import { BacktestTab, bodyFrom, currencyOf, fractionToPercentText, termsFrom } from './BacktestTab'
import type {
  BacktestResponse,
  MarketRow,
  SettingsResponse,
} from '../api/types'
import contributionsFixture from '../api/__fixtures__/backtest_contributions_sp500.json'
import lumpSumFixture from '../api/__fixtures__/backtest_lump_sum_sp500.json'
import marketsFixture from '../api/__fixtures__/markets.json'
import settingsFixture from '../api/__fixtures__/settings.json'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

const ROWS = marketsFixture.markets as unknown as readonly MarketRow[]
const SP500 = ROWS.find((row) => row.id === 'sp500') as MarketRow
const TNX = ROWS.find((row) => row.id === 'tnx') as MarketRow
const CONTRIBUTIONS = contributionsFixture as unknown as BacktestResponse
const LUMP_SUM = lumpSumFixture as unknown as BacktestResponse
const SETTINGS = settingsFixture as unknown as SettingsResponse

/** A `sp500` row that has never been ingested, which is `health: null` and nothing else. */
const NEVER_INGESTED: MarketRow = { ...SP500, id: 'never-ingested', health: null }

/** One recorded request: the URL, the method and the parsed body, which is what this tab asserts. */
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

/** The server's two refusals, in the `{"detail": "<sentence>"}` shape `rules.py` raises them in. */
const NO_DATE = 'a lump-sum backtest needs a date to invest at; pass --lump-sum-date (YYYY-MM-DD)'
const NO_TAX =
  'no tax is modelled (the project’s non-goals forbid tax-lot accounting), so tax_rate must be 0.0'

/** Replace `fetch` with the fixture router, returning every request it was asked for. */
function stubApi(respond: Responder = () => null): Request[] {
  const requests: Request[] = []
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : null
    const request: Request = { url, method, body }
    requests.push(request)

    const injected = respond(request)
    if (injected !== null) return Promise.resolve(injected)

    if (url === '/api/markets') return Promise.resolve(jsonResponse({ markets: ROWS }))
    if (/^\/api\/settings(\?|$)/.test(url)) return Promise.resolve(jsonResponse(SETTINGS))
    if (/\/backtest(\?|$)/.test(url)) {
      // The mode in the body chooses the recording, which is what makes "the mode switch changed
      // the request" observable from the response side too.
      const mode = (body as { mode?: string } | null)?.mode
      return Promise.resolve(jsonResponse(mode === 'lump_sum' ? LUMP_SUM : CONTRIBUTIONS))
    }
    return Promise.resolve(jsonResponse({ detail: `no stub for ${url}` }, 404))
  })
  return requests
}

/** The requests one route saw, in order. */
function requestsFor(requests: readonly Request[], route: string): Request[] {
  return requests.filter((request) => request.url.includes(route))
}

/** The bodies of the `POST`s, which is what the request assertions read. */
function postedBodies(requests: readonly Request[]): Record<string, unknown>[] {
  return requests
    .filter((request) => request.url.includes('/backtest'))
    .map((request) => request.body as Record<string, unknown>)
}

/** Render the tab at its own route, so the URL mirror has a real location to compare against. */
function renderTab(market: MarketRow = SP500, search = '') {
  window.history.replaceState(null, '', `/markets/${market.id}/backtest${search}`)
  const onGlossary = vi.fn()
  const utils = render(<BacktestTab market={market} search={search} onGlossary={onGlossary} />)
  return { ...utils, onGlossary }
}

/** Wait for the terms to arrive, which is when the inputs and the Run button exist. */
async function termsReady(): Promise<void> {
  await screen.findByLabelText('Monthly amount')
}

/** The live chart, once it has mounted — the same helper shape `PeaksTab.test.tsx` uses. */
async function chart(): Promise<EChartsType> {
  const container = await screen.findByRole('img', { name: `${SP500.name} backtest` })
  await waitFor(() => {
    expect(getInstanceByDom(container)).toBeDefined()
  })
  const instance = getInstanceByDom(container)
  if (instance === undefined) throw new Error('the chart was not initialised')
  return instance
}

/** What the chart was actually given, in the loose shape ECharts returns. */
interface DrawnOption {
  readonly series: {
    readonly name: string
    readonly type: string
    readonly data: readonly (readonly [number, number | null])[]
  }[]
}

async function drawn(): Promise<DrawnOption> {
  return (await chart()).getOption() as unknown as DrawnOption
}

/** The comparison table, by the accessible name of its section heading. */
function comparisonSection(): HTMLElement {
  return screen.getByRole('region', { name: 'The rule beside the baseline' })
}

/**
 * One row of the comparison table: the row header's label (with the "?" trigger's glyph stripped)
 * and the value cell beside it.
 *
 * A dedicated helper rather than a generic "all role=cell" reader, because this table is a
 * two-column key/value table: its first column is a `th scope="row"`, which `getAllByRole('cell')`
 * skips. Reading it through the wrong role would return the values only and quietly compare them
 * against the labels.
 */
function summaryRows(table: HTMLElement): { label: string; value: string }[] {
  return within(table)
    .getAllByRole('row')
    .map((row) => {
      const header = within(row).getByRole('rowheader')
      const value = within(row).getByRole('cell')
      return {
        label: (header.textContent ?? '').replace('?', '').trim(),
        value: value.textContent ?? '',
      }
    })
}

/** Click Run and wait for the chart, which only a result can produce. */
async function run(): Promise<void> {
  fireEvent.click(screen.getByRole('button', { name: 'Run backtest' }))
  await chart()
}

/** Set one input by its label, which is how a person (and a screen reader) addresses it. */
function setInput(label: string, value: string): void {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

describe('the terms are seeded from the server, never invented', () => {
  it('fills all six inputs from the settings block, with the rates in percent', async () => {
    stubApi()
    renderTab()
    await termsReady()

    expect(screen.getByLabelText('Monthly amount')).toHaveValue(200)
    expect(screen.getByLabelText('Lump sum amount')).toHaveValue(10000)
    // The four rates are fractions on the wire and percentages in the input (decision 2).
    expect(screen.getByLabelText('Fee rate (%)')).toHaveValue(0)
    expect(screen.getByLabelText('Slippage rate (%)')).toHaveValue(0)
    expect(screen.getByLabelText('Tax rate (%)')).toHaveValue(0)
    expect(screen.getByLabelText('Cash return (% a year)')).toHaveValue(0)
  })

  it('renders the percent boundary without a float artefact, so 0.0125 seeds as 1.25', async () => {
    // An injected settings payload: the committed fixture's four rates are all zero, so a rounding
    // bug would be invisible in it. `0.0125 * 100` is `1.2500000000000002` unrounded.
    stubApi((request) =>
      request.url.startsWith('/api/settings')
        ? jsonResponse({
            ...SETTINGS,
            backtest: { ...SETTINGS.backtest, fee_rate: 0.0125, cash_return: 0.07 },
          })
        : null,
    )
    renderTab()
    await termsReady()

    expect(screen.getByLabelText('Fee rate (%)')).toHaveValue(1.25)
    expect(screen.getByLabelText('Cash return (% a year)')).toHaveValue(7)
    // The helper itself, at the boundary that motivates it: a seeded `1 %` must read `1`, not
    // `1.0000000000000002`.
    expect(fractionToPercentText(0.01)).toBe('1')
    expect(fractionToPercentText(0.0125)).toBe('1.25')
    expect(fractionToPercentText(null)).toBe('')
    // And the seed as a whole, from the payload: a `null` amount is "not stated" (`''`), never a
    // zero the tab would send as a term the reader did not choose.
    expect(termsFrom(SETTINGS.backtest)).toEqual({
      monthly_amount: '200',
      lump_sum_amount: '10000',
      fee_rate: '0',
      slippage_rate: '0',
      tax_rate: '0',
      cash_return: '0',
    })
    expect(termsFrom({ ...SETTINGS.backtest, monthly_amount: null }).monthly_amount).toBe('')
  })

  it('offers nothing to run while the terms are in flight, and no invented default', async () => {
    // A settings read that never resolves: the tab must say what it is waiting for rather than
    // render six zeroed inputs, which would be a second copy of the server's defaults.
    vi.stubGlobal('fetch', () => new Promise<Response>(() => {}))
    renderTab()

    expect(await screen.findByText('Loading the default terms…')).toBeInTheDocument()
    expect(screen.queryByLabelText('Monthly amount')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Run backtest' })).not.toBeInTheDocument()
  })

  it('says so, and offers nothing, when the terms cannot be read', async () => {
    const requests = stubApi((request) =>
      request.url.startsWith('/api/settings')
        ? jsonResponse({ detail: 'the settings store is unavailable' }, 500)
        : null,
    )
    renderTab()

    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('The default terms could not be read')
    })
    expect(screen.getByRole('status')).toHaveTextContent('the settings store is unavailable')
    expect(screen.queryByRole('button', { name: 'Run backtest' })).not.toBeInTheDocument()
    // And nothing was posted at a screen with no terms.
    expect(postedBodies(requests)).toHaveLength(0)
  })
})

describe('one explicit gesture, one request', () => {
  it('posts once per click and not at all on a term edit or a re-render', async () => {
    const requests = stubApi()
    renderTab()
    await termsReady()
    // Nothing has run yet: reaching this screen is not a request.
    expect(postedBodies(requests)).toHaveLength(0)

    // Six edits: still nothing posted, because an edit changes a body and not a request.
    setInput('Monthly amount', '250')
    setInput('Fee rate (%)', '1')
    setInput('Tax rate (%)', '0')
    expect(postedBodies(requests)).toHaveLength(0)

    await run()
    expect(postedBodies(requests)).toHaveLength(1)

    // A second click is a second run, which is the reader's own decision.
    fireEvent.click(screen.getByRole('button', { name: 'Run backtest' }))
    await waitFor(() => {
      expect(postedBodies(requests)).toHaveLength(2)
    })
  })

  it('does not post again on a re-render of the same screen', async () => {
    // The re-render half of the claim, on its own: React's `StrictMode`-shaped double render, a
    // parent re-render and a term edit all leave the request count untouched.
    const requests = stubApi()
    const { rerender, onGlossary } = renderTab()
    await termsReady()
    await run()
    expect(postedBodies(requests)).toHaveLength(1)

    rerender(<BacktestTab market={SP500} onGlossary={onGlossary} />)
    setInput('Slippage rate (%)', '2')
    expect(postedBodies(requests)).toHaveLength(1)
  })

  it('posts to the route with the view on the query string and a JSON body', async () => {
    const requests = stubApi()
    renderTab(SP500, '?basis=total_return')
    await termsReady()
    await run()

    const [posted] = requestsFor(requests, '/backtest')
    expect(posted?.url).toBe('/api/markets/sp500/backtest?basis=total_return')
    expect(posted?.method).toBe('POST')
    expect(posted?.body).toEqual({
      mode: 'contributions',
      monthly_amount: 200,
      lump_sum_amount: 10000,
      fee_rate: 0,
      slippage_rate: 0,
      tax_rate: 0,
      cash_return: 0,
    })
    // `fill` is a single-valued literal, so it is never sent; `start` is empty and so omitted.
    expect(posted?.body).not.toHaveProperty('fill')
    expect(posted?.body).not.toHaveProperty('start')
  })

  it('sends each of the six terms when it changes, converting the rates from percent', async () => {
    const requests = stubApi()
    renderTab()
    await termsReady()

    setInput('Monthly amount', '250')
    setInput('Lump sum amount', '12000')
    setInput('Fee rate (%)', '1')
    setInput('Slippage rate (%)', '0.5')
    setInput('Cash return (% a year)', '2')
    await run()

    const [body] = postedBodies(requests)
    expect(body).toMatchObject({
      monthly_amount: 250,
      lump_sum_amount: 12000,
      // One conversion at the boundary: the input is percent, the wire is a fraction.
      fee_rate: 0.01,
      slippage_rate: 0.005,
      cash_return: 0.02,
    })
  })

  it('omits an emptied term rather than sending a zero', async () => {
    // Decision 3: a blank input is the server's default, not the client's zero. A body that sent
    // `monthly_amount: 0` would be answering a question the reader left blank.
    const requests = stubApi()
    renderTab()
    await termsReady()
    setInput('Monthly amount', '')
    await run()

    const [body] = postedBodies(requests)
    expect(body).not.toHaveProperty('monthly_amount')
    expect(body).toMatchObject({ mode: 'contributions' })
  })

  it('builds the body in one pure place, which the test can state directly', () => {
    // The unit half of the same claim: `bodyFrom` is exported so the mode/date rule is assertable
    // without a DOM, and every field is either a number or absent — never a `''`.
    const terms = {
      monthly_amount: '200',
      lump_sum_amount: '10000',
      fee_rate: '0.5',
      slippage_rate: '',
      tax_rate: '',
      cash_return: '',
    }
    expect(bodyFrom(terms, 'contributions', '2015-01-01', '')).toEqual({
      mode: 'contributions',
      monthly_amount: 200,
      lump_sum_amount: 10000,
      // `0.5 %` is half a percent, so `0.005` — the single conversion, stated once.
      fee_rate: 0.005,
      start: '2015-01-01',
    })
    // A lump sum reads its own date and never `start`, even when both are supplied.
    expect(bodyFrom(terms, 'lump_sum', '2015-01-01', '2016-06-01')).toMatchObject({
      mode: 'lump_sum',
      lump_sum_date: '2016-06-01',
    })
    expect(bodyFrom(terms, 'lump_sum', '2015-01-01', '2016-06-01')).not.toHaveProperty('start')
  })
})

describe('the mode switch', () => {
  it('swaps the date input, and the body carries that mode’s date and not the other', async () => {
    const requests = stubApi()
    renderTab()
    await termsReady()

    // A contribution calendar has a start date and no purchase date.
    expect(screen.getByLabelText('Start date')).toBeInTheDocument()
    expect(screen.queryByLabelText('Lump sum date')).not.toBeInTheDocument()
    setInput('Start date', '2015-01-01')
    await run()
    expect(postedBodies(requests)[0]).toMatchObject({
      mode: 'contributions',
      start: '2015-01-01',
    })
    expect(postedBodies(requests)[0]).not.toHaveProperty('lump_sum_date')

    // Switching swaps the input and, on the next run, the field.
    fireEvent.change(screen.getByLabelText('Mode'), { target: { value: 'lump_sum' } })
    expect(screen.queryByLabelText('Start date')).not.toBeInTheDocument()
    setInput('Lump sum date', '2016-06-01')
    fireEvent.click(screen.getByRole('button', { name: 'Run backtest' }))

    await waitFor(() => {
      expect(postedBodies(requests)).toHaveLength(2)
    })
    expect(postedBodies(requests)[1]).toMatchObject({ mode: 'lump_sum', lump_sum_date: '2016-06-01' })
    expect(postedBodies(requests)[1]).not.toHaveProperty('start')
  })

  it('says which plan is running, in that mode’s own terms', async () => {
    stubApi()
    renderTab()
    await termsReady()

    expect(screen.getByText(/A monthly contribution calendar/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Mode'), { target: { value: 'lump_sum' } })
    expect(screen.getByText(/A single purchase on one date/)).toBeInTheDocument()
  })
})

describe('a successful run', () => {
  it('draws exactly two curves, the rule and the baseline, over the response’s dates', async () => {
    stubApi()
    renderTab()
    await termsReady()
    await run()

    const option = await drawn()
    expect(option.series).toHaveLength(2)
    expect(option.series.map((series) => series.name)).toEqual([
      RULE_SERIES_NAME,
      BASELINE_SERIES_NAME,
    ])
    for (const series of option.series) expect(series.type).toBe('line')
    // The fixture's curves are not windowed by the request's dates (§2.6), so this is the whole
    // history — asserted as a length and two endpoints, never as a deep comparison.
    expect(option.series[0]?.data).toHaveLength(CONTRIBUTIONS.dates.length)
    expect(option.series[0]?.data.at(-1)?.[1]).toBe(CONTRIBUTIONS.rule_values.at(-1))
    expect(option.series[1]?.data.at(-1)?.[1]).toBe(CONTRIBUTIONS.baseline_values.at(-1))
  })

  it('renders all thirteen rows through the unit table, with their own units', async () => {
    stubApi()
    renderTab()
    await termsReady()
    await run()

    const table = within(comparisonSection()).getByRole('table')
    const rows = summaryRows(table)
    expect(rows).toHaveLength(13)
    // Every row, in the unit table's order, formatted by the one function that decides units.
    const currency = currencyOf(CONTRIBUTIONS)
    expect(currency).toBe('USD')
    BACKTEST_SUMMARY_KEYS.forEach((key, index) => {
      expect(rows[index]?.label).toBe(BACKTEST_EXPLANATIONS[key].title)
      expect(rows[index]?.value).toBe(formatBacktest(key, CONTRIBUTIONS.summary[key], 'USD'))
    })
    // The three units, each pinned to the string the plan's acceptance walk reads: a count, a
    // percent and an amount. `rule_moves` reading `65%` is the failure this line exists for.
    const byLabel = new Map(rows.map((row) => [row.label, row.value]))
    expect(byLabel.get('Rule moves')).toBe('65')
    expect(byLabel.get('Time in market')).toBe('81%')
    expect(byLabel.get('Final value')).toBe('$57,935.53')
  })

  it('names the currency it printed, and the mode, in the table’s caption', async () => {
    stubApi()
    renderTab()
    await termsReady()
    await run()

    const table = within(comparisonSection()).getByRole('table')
    const caption = table.querySelector('caption')
    expect(caption?.textContent).toContain('USD')
    expect(caption?.textContent).toContain('contribution plan')
  })

  it('prints the in-sample label as its own prominent element, not a note', async () => {
    stubApi()
    renderTab()
    await termsReady()
    await run()

    const heading = screen.getByRole('heading', { name: 'This result is in-sample' })
    expect(heading).toBeInTheDocument()
    // The sentence is the imported constant, never a retyped paraphrase (D9).
    expect(screen.getByText(FRAMING.IN_SAMPLE)).toBeInTheDocument()
    // And it is not `role="note"`: `Shell.test.tsx` counts notes on `tnx`, and this tab's one note
    // is `caveatFor`'s.
    expect(screen.queryAllByRole('note').length).toBeLessThanOrEqual(1)
  })

  it('prints the assumptions block from the echoed response, unchanged by a later edit', async () => {
    stubApi()
    renderTab()
    await termsReady()
    await run()

    const assumptions = screen.getByRole('region', { name: 'The terms this run used' })
    expect(within(assumptions).getByText('$200.00')).toBeInTheDocument()
    expect(within(assumptions).getByText('$10,000.00')).toBeInTheDocument()
    expect(within(assumptions).getByText('daily_close')).toBeInTheDocument()

    // Edit a fee after the run. The block is the response's echo, so it still describes the run on
    // screen — the table is deliberately *not* cleared (decision 4/5).
    setInput('Monthly amount', '999')
    expect(within(assumptions).getByText('$200.00')).toBeInTheDocument()
    expect(within(assumptions).queryByText('$999.00')).not.toBeInTheDocument()
    expect(within(comparisonSection()).getByRole('table')).toBeInTheDocument()
  })

  it('shows the server’s warnings verbatim, the one-way caveat among them', async () => {
    // The lump sum's `warnings[4]`: a property of the mode rather than of the run, and the sentence
    // a reader must not be able to miss.
    stubApi()
    renderTab()
    await termsReady()
    fireEvent.change(screen.getByLabelText('Mode'), { target: { value: 'lump_sum' } })
    setInput('Lump sum date', '2016-06-01')
    await run()

    for (const warning of LUMP_SUM.warnings) {
      expect(screen.getByText(warning)).toBeInTheDocument()
    }
    expect(
      screen.getByText(/the sell rule is one-way: cash raised from a sale is never re-invested/),
    ).toBeInTheDocument()
  })
})

describe('a refused run', () => {
  it('renders the server’s sentence verbatim, and no table', async () => {
    stubApi((request) =>
      request.url.includes('/backtest') ? jsonResponse({ detail: NO_DATE }, 422) : null,
    )
    renderTab()
    await termsReady()
    fireEvent.change(screen.getByLabelText('Mode'), { target: { value: 'lump_sum' } })
    // Deliberately no date: the refusal is the server's, and the client does not pre-empt it.
    fireEvent.click(screen.getByRole('button', { name: 'Run backtest' }))

    expect(await screen.findByText(NO_DATE)).toBeInTheDocument()
    // The result is cleared, so there is no stale table under a refusal.
    expect(screen.queryByRole('region', { name: 'The rule beside the baseline' })).toBeNull()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('renders a non-zero tax refusal verbatim too', async () => {
    stubApi((request) =>
      request.url.includes('/backtest') ? jsonResponse({ detail: NO_TAX }, 422) : null,
    )
    renderTab()
    await termsReady()
    setInput('Tax rate (%)', '1')
    fireEvent.click(screen.getByRole('button', { name: 'Run backtest' }))

    expect(await screen.findByText(NO_TAX)).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'The rule beside the baseline' })).toBeNull()
  })

  it('surfaces a pydantic 422 as a sentence rather than "something went wrong"', async () => {
    // The array `detail` shape, whose `loc` starts `"body"` so `ApiProblem.field` is `null`. The
    // client composes one sentence from the messages; the tab renders that and nothing invented.
    stubApi((request) =>
      request.url.includes('/backtest')
        ? jsonResponse(
            {
              detail: [
                {
                  type: 'extra_forbidden',
                  loc: ['body', 'not_a_term'],
                  msg: 'Extra inputs are not permitted',
                },
              ],
            },
            422,
          )
        : null,
    )
    renderTab()
    await termsReady()
    fireEvent.click(screen.getByRole('button', { name: 'Run backtest' }))

    expect(await screen.findByText('Extra inputs are not permitted')).toBeInTheDocument()
  })
})

describe('a market with nothing to analyse asks for nothing', () => {
  it('issues zero fetches for a yield, and says why', async () => {
    const requests = stubApi()
    renderTab(TNX)

    expect(screen.getByRole('status')).toHaveTextContent(YIELD_NOT_CHARTED)
    expect(screen.queryByRole('button', { name: 'Run backtest' })).not.toBeInTheDocument()
    // The guard the plan asks for: no settings read and no post, not even an ignored one.
    expect(requests).toHaveLength(0)
  })

  it('issues zero fetches for a never-ingested market, and says why', async () => {
    const requests = stubApi()
    renderTab(NEVER_INGESTED)

    expect(screen.getByRole('status')).toHaveTextContent(NOT_STORED)
    expect(screen.queryByLabelText('Monthly amount')).not.toBeInTheDocument()
    expect(requests).toHaveLength(0)
  })
})

describe('the glossary’s seventh family', () => {
  it('resolves every backtest popover to an entry titled like its table row', async () => {
    stubApi()
    renderTab()
    await termsReady()
    await run()

    const table = within(comparisonSection()).getByRole('table')
    // The rows are in `BACKTEST_SUMMARY_KEYS` order, which the table's own test pins, so position is
    // the honest way to pair a row with its entry here — and the accessible name of a row header is
    // "the label, then the trigger's own name", which is not a string worth matching against.
    const headers = within(table).getAllByRole('rowheader')
    expect(headers).toHaveLength(BACKTEST_SUMMARY_KEYS.length)
    BACKTEST_SUMMARY_KEYS.forEach((key, index) => {
      expect(explanationFor(`backtest:${key}`)).toBe(BACKTEST_EXPLANATIONS[key])
      const header = headers[index]
      if (header === undefined) throw new Error(`no row header at ${index}`)
      expect(header.textContent).toContain(BACKTEST_EXPLANATIONS[key].title)
      // `Explain`'s accessible name is "Explain <title>", so a row whose trigger looked up the wrong
      // id fails on the name as well as on the prose behind it.
      expect(
        within(header).getByRole('button', { name: `Explain ${BACKTEST_EXPLANATIONS[key].title}` }),
      ).toBeInTheDocument()
    })

    // The trigger is reachable and opens the entry, which is what makes "every number explained" true.
    fireEvent.click(screen.getByRole('button', { name: 'Explain Final value' }))
    expect(await screen.findByText(BACKTEST_EXPLANATIONS.final_value.what)).toBeInTheDocument()
  })

  it('hands the backtest id back through the prop it was given', async () => {
    stubApi()
    const { onGlossary } = renderTab()
    await termsReady()
    await run()

    expect(onGlossary).not.toHaveBeenCalled()
    fireEvent.click(
      screen.getByRole('button', { name: `Explain ${explanationFor('backtest:rule_moves').title}` }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Open in glossary' }))
    expect(onGlossary).toHaveBeenCalledTimes(1)
    expect(onGlossary).toHaveBeenCalledWith('backtest:rule_moves')
  })
})
