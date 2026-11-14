// The Backtest tab: both modes, both curves, the comparison table and the in-sample label.
//
// The plan's milestone 8 assembles this screen from parts that landed before it, and the point of
// the file is that almost nothing here is new machinery:
//
//   * `useView` (`screens/useView.ts`) owns the view and the URL mirror. **There is no control bar**
//     and that is a decision rather than an omission: the eleven view controls are Overview's and
//     Peaks' (they change how a *price series is looked at*), while this tab's inputs are the
//     backtest's own terms — amounts, rates, dates — which are questions about money and not ways of
//     looking at a series (plan §2.7). The view still reaches the request, through `toQuery(view)`,
//     because the route takes it as a query model; it is simply not editable here.
//   * `client.ts`'s `backtest(marketId, view, body)` is the one `POST` in the phase; the body is
//     built by `bodyFrom` below and by nothing else.
//   * `charts/backtestOption.ts` is the pure builder and `MarketChart` draws it, unchanged — two
//     lines is still `LineChart`.
//   * `format/backtest.ts` decides every unit; `Explain` supplies every "?"; `glossary/entries.ts`
//     now carries the `backtest:` family those popovers look up.
//
// Six decisions belong to this screen:
//
// 1. **The terms are seeded from `/api/settings`, and never invented.** `useSlot` owns the fetch
//    (so it is one request, with the same `ignore`-flag semantics as every other slot), and the six
//    inputs are rendered only once the block has arrived. A default typed here would be a second
//    copy of `BacktestAssumptions` defaults that could drift from the server's — the argument
//    `ControlBar`'s decision 3 makes about a fabricated crash threshold. While it is in flight the
//    tab says so and offers nothing to run; a failed read says so too. The seed is **derived** from
//    the payload and the reader's edits are an overlay on top of it, which is what makes "an edit
//    that lands before the settings arrive is never clobbered" true by construction rather than by
//    a guard: the edit is recorded whatever the seed is doing, and the first render after the
//    payload arrives shows the server's terms with that edit still on top.
//
// 2. **The four rates are edited in percent and stored as fractions.** The plan's own acceptance
//    walk says "set `tax_rate` to 1 %", and an input asking for `0.01` would be a number nobody
//    means. The conversion happens at the boundary in both directions — `fractionToPercentText`
//    going in, `bodyFrom` dividing by 100 coming out — so exactly one place knows about the factor.
//    The seed rounds to six decimals because `0.0125 * 100` is `1.2500000000000002` in binary
//    floating point, and an input reading that back is a diff nobody notices until they copy it.
//
// 3. **`bodyFrom` omits an empty field rather than sending a zero.** An empty input means "the
//    server's own default", which is what `BacktestRequestIn`'s optional fields are for; sending
//    `0` would be the client answering a question the reader left blank. The two dates are the same
//    rule, and they are mode-exclusive: `contributions` sends `start` and never `lump_sum_date`,
//    `lump_sum` the reverse. A lump sum with no date is therefore the *server's* 422, rendered
//    verbatim — `types.ts` says validation is the server's, and a client refusal here would be a
//    second copy of the rule.
//
// 4. **One `POST` per click, never on a keystroke** (plan R4). The result is a local `Slot<BacktestResponse>`
//    plus a `running` flag rather than a `useSlot`, because there is no query string that identifies
//    the request — every run of the same body is the same request, and every edit is a body change
//    with no URL to key on. Editing a term after a run leaves the result on screen: the echoed
//    assumptions block is the honest record of *what ran*, so clearing it would turn "I changed a
//    fee" into "the last run failed".
//
// 5. **The assumptions printed with the result are the response's echo, never local state.** That
//    is what makes the block a record rather than a mirror: after an edit it still describes the run
//    on screen, which is the only thing it can honestly describe.
//
// 6. **The in-sample warning is its own element and not a `role="note"`.** It is the plan's D9
//    requirement — the analysis layer calls the label non-negotiable — so it gets its own block with
//    its own styling, always rendered when a result exists, rather than being folded into the
//    warnings list where it would be one paragraph among five. It is not `role="note"` because
//    `Shell.test.tsx` counts notes on `tnx`, and this tab's single note is `caveatFor`'s.
//
// The `yield` and never-ingested short-circuits are inherited from Overview exactly as Peaks does
// them: `NOT_STORED` and `YIELD_NOT_CHARTED` are imported, and `hasNothing` gates **every** request
// — the settings read included — so a market with nothing to analyse issues no fetch at all. That
// matters more here than elsewhere: this tab *posts*, and posting at `tnx` would manufacture a 409
// out of an honest absence.

import { useMemo, useRef, useState, type CSSProperties } from 'react'

import { backtest as postBacktest, settings } from '../api/client'
import {
  BACKTEST_MODES,
  type ApiResult,
  type BacktestAssumptionsOut,
  type BacktestMode,
  type BacktestRequestIn,
  type BacktestResponse,
  type MarketRow,
  type SettingsResponse,
  type ViewState,
} from '../api/types'
import { buildBacktestOption } from '../charts/backtestOption'
import { MarketChart } from '../charts/MarketChart'
import { BACKTEST_SUMMARY, BACKTEST_SUMMARY_KEYS, formatBacktest } from '../format/backtest'
import { money } from '../format/money'
import { percent } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'
import { FRAMING } from '../glossary/model'
import { Explain } from '../components/Explain'
import { caveatFor, NOT_STORED, YIELD_NOT_CHARTED } from './OverviewTab'
import { refusalOf, useSlot, useView, type Slot } from './useView'

/** The six editable terms; `fill` is a single-valued literal and is printed read-only. */
export const TERM_FIELDS = [
  'monthly_amount',
  'lump_sum_amount',
  'fee_rate',
  'slippage_rate',
  'tax_rate',
  'cash_return',
] as const

/** One editable term's name. `fill` is deliberately not a member. */
export type TermField = (typeof TERM_FIELDS)[number]

/** The terms as the inputs hold them: **strings**, so a half-typed number is representable. */
export type Terms = Readonly<Record<TermField, string>>

/** The four terms edited in percent, converted once at each boundary (decision 2). */
export const PERCENT_TERMS: readonly TermField[] = [
  'fee_rate',
  'slippage_rate',
  'tax_rate',
  'cash_return',
]

/** What each input is called, and whether its unit is a percentage. */
export const TERM_LABELS: Readonly<Record<TermField, string>> = {
  monthly_amount: 'Monthly amount',
  lump_sum_amount: 'Lump sum amount',
  fee_rate: 'Fee rate (%)',
  slippage_rate: 'Slippage rate (%)',
  tax_rate: 'Tax rate (%)',
  cash_return: 'Cash return (% a year)',
}

/**
 * A fraction as the text a percent input shows, rounded to six decimals.
 *
 * `0.0125 * 100` is `1.2500000000000002`; the round is what stops an input reading that back, and
 * six decimals is well inside the precision of every rate the backend accepts (`FiniteQueryFloat`)
 * while being invisible in an input a person types into. `String` of the rounded number drops the
 * trailing zeros, so a seeded `0.0` shows `0` and not `0.000000`.
 */
export function fractionToPercentText(fraction: number | null): string {
  if (fraction === null) return ''
  return String(Math.round(fraction * 100 * 1e6) / 1e6)
}

/**
 * The six terms as the inputs' text, from one settings block.
 *
 * A `null` amount becomes `''` — "not stated" — rather than `'0'`, which is decision 3's rule
 * applied to the seed: the payload's null is the absence of a value, and inventing a zero for it
 * would be inventing a term.
 */
export function termsFrom(source: BacktestAssumptionsOut): Terms {
  return {
    monthly_amount: source.monthly_amount === null ? '' : String(source.monthly_amount),
    lump_sum_amount: source.lump_sum_amount === null ? '' : String(source.lump_sum_amount),
    fee_rate: fractionToPercentText(source.fee_rate),
    slippage_rate: fractionToPercentText(source.slippage_rate),
    tax_rate: fractionToPercentText(source.tax_rate),
    cash_return: fractionToPercentText(source.cash_return),
  }
}

/** Whether a term is edited in percent. Exported so the test can state the boundary rather than assume it. */
export function isPercentTerm(field: TermField): boolean {
  return PERCENT_TERMS.includes(field)
}

/** One input's text as the number to send, or `undefined` for "omit this field" (decision 3). */
function termValue(field: TermField, text: string): number | undefined {
  const trimmed = text.trim()
  if (trimmed === '') return undefined
  const value = Number(trimmed)
  if (Number.isNaN(value)) return undefined
  // The one place the percent-to-fraction conversion exists, and it is keyed on the field rather
  // than on a flag the caller passes, so a call site cannot get it wrong.
  return isPercentTerm(field) ? value / 100 : value
}

/** A date input's text as the field to send, or `undefined` when it is empty. */
function dateValue(text: string): string | undefined {
  const trimmed = text.trim()
  return trimmed === '' ? undefined : trimmed
}

/**
 * The body for one run — **the** place a `POST` body is built.
 *
 * `mode` decides exactly one field: `contributions` sends `start` and never `lump_sum_date`;
 * `lump_sum` sends `lump_sum_date` and never `start`. The other date is not merely unused by the
 * server, it is *refused* by `extra_forbidden`'s sibling rule in the analysis layer for a mode that
 * would read it, so sending both would be a body whose meaning depends on the mode — one fact
 * stated twice, and two chances to disagree. `fill` is never sent: it is a single-valued literal,
 * and sending it would be restating a constant the server cannot vary.
 *
 * Empty strings become absent fields, which is the server's own default.
 */
export function bodyFrom(terms: Terms, mode: BacktestMode, start: string, lumpSumDate: string): BacktestRequestIn {
  const body: {
    mode: BacktestMode
    start?: string
    lump_sum_date?: string
    monthly_amount?: number
    lump_sum_amount?: number
    fee_rate?: number
    slippage_rate?: number
    tax_rate?: number
    cash_return?: number
  } = { mode }

  for (const field of TERM_FIELDS) {
    const value = termValue(field, terms[field])
    if (value !== undefined) body[field] = value
  }

  if (mode === 'contributions') {
    const date = dateValue(start)
    if (date !== undefined) body.start = date
  } else {
    const date = dateValue(lumpSumDate)
    if (date !== undefined) body.lump_sum_date = date
  }

  return body
}

/**
 * The currency the thirteen numbers are in — `format/money.ts`'s header item 4 names this as the
 * tab's job.
 *
 * `view.currency === 'usd'` converted the values, so the unit is `USD` whatever series they came
 * from; otherwise it is the series' own, because an unconverted EUR series is in euros. `meta`
 * carries the series' currency, which is the only thing that can answer the second case.
 */
export function currencyOf(response: BacktestResponse): string {
  return response.view.currency === 'usd' ? 'USD' : response.meta.currency
}

/** How a mode reads in a sentence, from the mode itself rather than from a borrowed label. */
export function modePhrase(mode: BacktestMode): string {
  return mode === 'contributions'
    ? 'A monthly contribution calendar, with the rule deciding how much of each month’s budget goes in.'
    : 'A single purchase on one date, with the rule deciding how much of the holding to sell each month.'
}

export interface BacktestTabProps {
  readonly market: MarketRow
  /** The route's query string (`''` or `?…`), which is where the view lives. */
  readonly search?: string
  /** Where an explanation's glossary link goes. Required — see `Explain`'s decision 4. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * `/api/settings` scoped to one market, as a `SlotLoader`.
 *
 * Module-level, not a closure built in render: `useSlot` depends on this function's *identity*, and
 * an inline arrow would be a new one every render — the same effect as depending on the view object
 * rather than its query string, which `useView`'s decision 2 exists to prevent.
 */
function loadBacktestSettings(
  marketId: string,
  _view: ViewState,
): Promise<ApiResult<SettingsResponse>> {
  return settings({ market: marketId })
}

/**
 * The Backtest tab.
 *
 * The run is the only thing that leaves this screen with a body, and it is one explicit gesture:
 * `Run backtest`. Nothing here posts on mount, on a keystroke or on a mode switch — a `POST` that
 * cost 24 833 points a keystroke would be the phase's most expensive mistake, and the response is
 * not cacheable by URL because there is no URL.
 */
export function BacktestTab({ market, search = '', onGlossary }: BacktestTabProps) {
  const { view, query } = useView({ marketId: market.id, tab: 'backtest', search })
  const isYield = market.measure === 'yield'
  // The same two absences Overview and Peaks short-circuit on (D12/R6). Every hook takes it as its
  // `enabled`, so "requests nothing" is true of the network and not only of the rendering.
  const hasNothing = isYield || market.health === null

  const settingsState = useSlot(!hasNothing, market.id, query, loadBacktestSettings)

  const [mode, setMode] = useState<BacktestMode>('contributions')
  const [start, setStart] = useState('')
  const [lumpSumDate, setLumpSumDate] = useState('')
  const [result, setResult] = useState<Slot<BacktestResponse>>({ data: null, error: null })
  const [running, setRunning] = useState(false)
  /** The last run's ticket, so a superseded response can be dropped instead of applied. */
  const runRef = useRef(0)

  // The terms are **derived**, not copied into state: the seed comes from the settings payload and
  // the reader's edits are an overlay on top of it. That is what makes "a keystroke that lands
  // before the settings arrive is never clobbered" true by construction rather than by a guard — an
  // edit is recorded whatever the seed is doing, and the first render after the payload arrives
  // shows the server's terms with the reader's edits still on top. It also means a failed read
  // leaves `terms` `null`, so "nothing to run" is visible rather than a set of zeroes pretending to
  // be defaults.
  const seed = useMemo(
    () => (settingsState.data === null ? null : termsFrom(settingsState.data.backtest)),
    [settingsState.data],
  )
  const [edits, setEdits] = useState<Partial<Terms>>({})
  const terms: Terms | null = seed === null ? null : { ...seed, ...edits }

  function editTerm(field: TermField, text: string): void {
    setEdits((previous) => ({ ...previous, [field]: text }))
  }

  function run(): void {
    if (terms === null) return
    const body = bodyFrom(terms, mode, start, lumpSumDate)
    const ticket = runRef.current + 1
    runRef.current = ticket
    setRunning(true)

    void postBacktest(market.id, view, body).then((answer) => {
      // The `ignore`-flag pattern, by hand: a superseded run is allowed to finish and its answer is
      // dropped, so a slow earlier click cannot overwrite a newer one.
      if (runRef.current !== ticket) return
      setRunning(false)
      setResult(
        answer.ok ? { data: answer.data, error: null } : { data: null, error: answer.error },
      )
    })
  }

  const response = result.data
  const option = useMemo(
    () => (response === null ? null : buildBacktestOption(response)),
    [response],
  )
  const currency = useMemo(() => (response === null ? null : currencyOf(response)), [response])

  const settingsFailure = refusalOf(settingsState)
  const caveat = caveatFor(market)

  if (hasNothing) {
    return (
      <section aria-labelledby="backtest-heading">
        <h2 id="backtest-heading" style={headingStyle}>
          {market.name}
        </h2>
        <p style={noteStyle}>{market.note}</p>
        {caveat !== null && (
          <p role="note" style={caveatStyle}>
            {caveat}
          </p>
        )}
        <p role="status" style={pendingStyle}>
          {isYield ? YIELD_NOT_CHARTED : NOT_STORED}
        </p>
      </section>
    )
  }

  return (
    <section aria-labelledby="backtest-heading">
      <h2 id="backtest-heading" style={headingStyle}>
        {market.name}
      </h2>
      <p style={noteStyle}>{market.note}</p>
      {caveat !== null && (
        <p role="note" style={caveatStyle}>
          {caveat}
        </p>
      )}

      {/* Terms first: a run without them would be a run of nothing, so nothing runs until they land. */}
      {terms === null && settingsFailure !== null && (
        <p role="status" style={refusalStyle}>
          The default terms could not be read, so there is nothing to run: {settingsFailure.message}
        </p>
      )}
      {terms === null && settingsFailure === null && settingsState.data === null && (
        <p role="status" style={pendingStyle}>
          Loading the default terms…
        </p>
      )}

      {terms !== null && (
        <>
          <fieldset style={fieldsetStyle}>
            <legend style={legendStyle}>Plan</legend>
            <label style={labelStyle}>
              <span style={labelTextStyle}>Mode</span>
              <select
                value={mode}
                onChange={(event) => setMode(event.target.value as BacktestMode)}
                style={inputStyle}
              >
                {BACKTEST_MODES.map((value) => (
                  <option key={value} value={value}>
                    {value === 'contributions' ? 'Monthly contributions' : 'Lump sum'}
                  </option>
                ))}
              </select>
            </label>
            <p style={noteStyle}>{modePhrase(mode)}</p>

            {/* The window input the server actually reads for this mode, and only that one. */}
            {mode === 'contributions' ? (
              <label style={labelStyle}>
                <span style={labelTextStyle}>Start date</span>
                <input
                  type="date"
                  value={start}
                  onChange={(event) => setStart(event.target.value)}
                  style={inputStyle}
                />
              </label>
            ) : (
              <label style={labelStyle}>
                <span style={labelTextStyle}>Lump sum date</span>
                <input
                  type="date"
                  value={lumpSumDate}
                  onChange={(event) => setLumpSumDate(event.target.value)}
                  style={inputStyle}
                />
              </label>
            )}

            {TERM_FIELDS.map((field) => (
              <label key={field} style={labelStyle}>
                <span style={labelTextStyle}>{TERM_LABELS[field]}</span>
                <input
                  type="number"
                  step="any"
                  value={terms[field]}
                  onChange={(event) => editTerm(field, event.target.value)}
                  style={inputStyle}
                />
              </label>
            ))}
          </fieldset>

          <button type="button" onClick={run} disabled={running} style={buttonStyle}>
            {running ? 'Running…' : 'Run backtest'}
          </button>
        </>
      )}

      {/* A refusal is the server's own sentence, never a paraphrase (decision 3). */}
      {result.error !== null && (
        <p role="status" style={refusalStyle}>
          {result.error.message}
        </p>
      )}

      {response !== null && currency !== null && (
        <>
          {/* Decision 6: its own prominent element, not a note and not one line of a warnings list. */}
          <section aria-labelledby="backtest-in-sample-heading" style={inSampleStyle}>
            <h3 id="backtest-in-sample-heading" style={inSampleHeadingStyle}>
              {response.in_sample ? 'This result is in-sample' : 'This result is out of sample'}
            </h3>
            <p style={inSampleBodyStyle}>{FRAMING.IN_SAMPLE}</p>
          </section>

          {option !== null && (
            <MarketChart
              option={option}
              label={`${market.name} backtest`}
              onWindowChange={ignoreWindowChange}
            />
          )}

          <p style={captionStyle}>
            {modePhrase(response.mode)} The curves run from{' '}
            {response.dates.at(0) ?? 'the first observation'} to{' '}
            {response.dates.at(-1) ?? 'the last observation'}, which is the whole stored history: the
            request’s own dates choose the contribution calendar or the purchase date, not the window
            the curves are drawn over.
          </p>

          <div style={resultGridStyle}>
            <BacktestTable response={response} currency={currency} onGlossary={onGlossary} />
            <Assumptions response={response} currency={currency} />
          </div>

          {response.warnings.length > 0 && (
            <section aria-labelledby="backtest-warnings-heading" style={warningsStyle}>
              <h3 id="backtest-warnings-heading" style={subheadingStyle}>
                What this run says about itself
              </h3>
              <ul style={warningsListStyle}>
                {response.warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </section>
  )
}

/**
 * The chart's `onWindowChange`, as a documented no-op.
 *
 * `MarketChartOption` requires a `dataZoom` pair and `MarketChart` emits the gesture, so this
 * callback is reachable — but there is nothing honest to do with it. The backend does not window
 * these curves by the view (`run_contributions`/`run_lump_sum` take their own dates from the body),
 * so writing `view.start` would narrow nothing while appearing to work. A module-level constant
 * rather than an inline arrow, so the chart's option effect does not see a new identity each render.
 */
const ignoreWindowChange = (): void => {}

/** The thirteen-field comparison table, through the unit table and with a "?" on every row. */
function BacktestTable({
  response,
  currency,
  onGlossary,
}: {
  readonly response: BacktestResponse
  readonly currency: string
  readonly onGlossary: (id: ExplanationId) => void
}) {
  return (
    <section aria-labelledby="backtest-table-heading">
      <h3 id="backtest-table-heading" style={subheadingStyle}>
        The rule beside the baseline
      </h3>
      <table style={tableStyle}>
        <caption style={captionStyle}>
          One {response.mode === 'contributions' ? 'contribution plan' : 'lump sum'} beside its
          baseline, in {currency}, at the last observation.
        </caption>
        <tbody>
          {BACKTEST_SUMMARY_KEYS.map((key) => (
            <tr key={key}>
              <th scope="row" style={rowHeaderStyle}>
                {BACKTEST_SUMMARY[key].label}
                <Explain id={`backtest:${key}`} onGlossary={onGlossary} />
              </th>
              <td style={cellStyle}>{formatBacktest(key, response.summary[key], currency)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  )
}

/**
 * The terms the run actually used — the **echoed** block, never the inputs (decision 5).
 *
 * Amounts go through `money`, the four rates through `percent`, and `fill` is printed as the text it
 * is. `money`'s header item 1 requires the currency code to be printed beside an amount, which is
 * what the caption does.
 */
function Assumptions({
  response,
  currency,
}: {
  readonly response: BacktestResponse
  readonly currency: string
}) {
  const assumptions = response.assumptions
  return (
    <section aria-labelledby="backtest-assumptions-heading" style={assumptionsStyle}>
      <h3 id="backtest-assumptions-heading" style={subheadingStyle}>
        The terms this run used
      </h3>
      <p style={noteStyle}>
        As the server echoed them back, so this block describes the run on screen even if a term has
        been edited since. Amounts are in {currency}.
      </p>
      <dl style={definitionListStyle}>
        <dt style={termStyle}>Monthly amount</dt>
        <dd style={definitionStyle}>{money(assumptions.monthly_amount, currency)}</dd>
        <dt style={termStyle}>Lump sum amount</dt>
        <dd style={definitionStyle}>{money(assumptions.lump_sum_amount, currency)}</dd>
        <dt style={termStyle}>Fee rate</dt>
        <dd style={definitionStyle}>{percent(assumptions.fee_rate, 2)}</dd>
        <dt style={termStyle}>Slippage rate</dt>
        <dd style={definitionStyle}>{percent(assumptions.slippage_rate, 2)}</dd>
        <dt style={termStyle}>Tax rate</dt>
        <dd style={definitionStyle}>{percent(assumptions.tax_rate, 2)}</dd>
        <dt style={termStyle}>Cash return</dt>
        <dd style={definitionStyle}>{percent(assumptions.cash_return, 2)} a year</dd>
        <dt style={termStyle}>Fill</dt>
        <dd style={definitionStyle}>{assumptions.fill}</dd>
      </dl>
    </section>
  )
}

const headingStyle: CSSProperties = {
  fontSize: 'var(--font-size-xl)',
  marginBlockEnd: 'var(--space-1)',
}

const subheadingStyle: CSSProperties = {
  fontSize: 'var(--font-size-md)',
  marginBlock: 'var(--space-4) var(--space-2)',
}

const noteStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-2)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const caveatStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-3)',
  padding: 'var(--space-2) var(--space-3)',
  borderInlineStart: 'var(--border-width-thick) solid var(--color-state-warning)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const refusalStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-3) 0',
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-state-negative)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
}

const pendingStyle: CSSProperties = {
  maxWidth: '48rem',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
}

const fieldsetStyle: CSSProperties = {
  maxWidth: '48rem',
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-3)',
  marginBlockEnd: 'var(--space-3)',
  padding: 'var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-default)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
}

const legendStyle: CSSProperties = {
  paddingInline: 'var(--space-2)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const labelStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  fontSize: 'var(--font-size-sm)',
}

const labelTextStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
}

const inputStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-sunken)',
  color: 'var(--color-text-primary)',
  font: 'inherit',
}

const buttonStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-raised)',
  color: 'var(--color-text-primary)',
  font: 'inherit',
  cursor: 'pointer',
}

const inSampleStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-4) 0',
  padding: 'var(--space-3)',
  border: 'var(--border-width-thick) solid var(--color-state-warning)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
}

const inSampleHeadingStyle: CSSProperties = {
  fontSize: 'var(--font-size-md)',
  color: 'var(--color-state-warning)',
  marginBlockEnd: 'var(--space-1)',
}

const inSampleBodyStyle: CSSProperties = {
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const captionStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-3) 0',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const resultGridStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-4)',
  alignItems: 'flex-start',
}

const tableStyle: CSSProperties = {
  borderCollapse: 'collapse',
  fontSize: 'var(--font-size-sm)',
  fontVariantNumeric: 'tabular-nums',
}

const rowHeaderStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  textAlign: 'left',
  whiteSpace: 'nowrap',
  color: 'var(--color-text-secondary)',
  fontWeight: 'var(--font-weight-medium)',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-2) var(--space-3)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  textAlign: 'right',
  whiteSpace: 'nowrap',
  color: 'var(--color-text-primary)',
}

const assumptionsStyle: CSSProperties = {
  maxWidth: '24rem',
}

const definitionListStyle: CSSProperties = {
  display: 'grid',
  gridTemplateColumns: 'auto 1fr',
  gap: 'var(--space-1) var(--space-3)',
  margin: 0,
  fontSize: 'var(--font-size-sm)',
}

const termStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
}

const definitionStyle: CSSProperties = {
  margin: 0,
  textAlign: 'right',
  fontVariantNumeric: 'tabular-nums',
  color: 'var(--color-text-primary)',
}

const warningsStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockStart: 'var(--space-4)',
}

const warningsListStyle: CSSProperties = {
  margin: 0,
  paddingInlineStart: 'var(--space-4)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}
