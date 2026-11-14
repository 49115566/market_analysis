// The add-a-market panel: one form, the validators' own refusals, one poll, one honest ending.
//
// The rail's entry point opens this panel, and the flow it drives is the description's "add their
// own series by ticker" kept in one place:
//
//   1. **The form posts a `MarketIn`, and nothing here invents a value.** `toMarketIn` is the one
//      translation from the seven fields to the wire body, and it is pure so the body can be
//      asserted without a render. `measure` and `min_years` are deliberately **omitted**: the
//      server's defaults are `price` and `15` (plan D12), and sending `null` — which `MarketIn`
//      allows and which means "none" — would be the one way to reach the registry's "a non-crypto
//      entry without `min_years`" refusal. Omitting is not the same submission as `null`.
//
//   2. **Validation is the server's, and its sentences are rendered verbatim, beside their fields.**
//      `entry_problems` answers one 422 listing *every* defect, each with `loc: ['body', <field>]`,
//      so `groupProblems` routes each sentence to the field it names — and a loop-level sentence
//      whose field is `body` (or absent) goes to the form-level list rather than being dropped.
//      Nothing is cleared on a refusal: a person fixing one field should not lose the other six.
//
//   3. **The 201 is the add; the fetch is a separate event. A 409 has a different shape and needs
//      its own render.** The busy/duplicate refusals answer `{"detail": "<sentence>"}` with
//      `problems: []`, so a panel that rendered only `problems` would show a duplicate slug as a
//      blank refusal. The string form is rendered as one sentence.
//
//   4. **The panel polls the `run_id` it was handed, and it stops on the run's own evidence, not on
//      a word.** `status: 'running'` also spells a crashed-but-open row (`refresh.py`'s
//      `STATUS_RUNNING`), so `finished_at === null` **and** `status === 'running'` are both required
//      to keep waiting; a closed run, a refusal, or the poll budget ends the wait. The budget's
//      exhaustion is reported as "still running", never as failure — the panel does not know that
//      the fetch failed, only that it stopped asking.
//
//   5. **A failed fetch is not a failed add, and the panel says so.** The market exists from the
//      201 onwards; what a failed fetch leaves is flags — `unverified` + `all_sources_failed` — and
//      the ending names them and explains them rather than collapsing the two events into one
//      error. That is the milestone's claim: a broken series is flagged where the person can see
//      it, including on the rail's dot, which reads those same flags.
//
// The `Explain` popovers carry the glossary ids `flag:<name>`, which is what `ExplanationId` is
// spelled as, so "Open in glossary" lands on the entry for the flag that was just reported.

import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'

import { addMarket, refreshSnapshot } from '../api/client'
import {
  FLAGS,
  type ApiFailure,
  type ApiProblem,
  type Flag,
  type MarketIn,
  type RefreshSeriesRowOut,
  type RefreshSnapshotOut,
} from '../api/types'
import { Explain } from '../components/Explain'
import type { ExplanationId } from '../glossary/model'
import { ASSET_CLASS_LABELS, humanise } from '../shell/LeftRail'

/** The panel's heading, spelled once so the shell and the tests cannot disagree about it. */
export const FORM_HEADING = 'Add a market'

/** The sentence under the heading: what the panel does, and what it does not. */
export const FORM_INTRO =
  'An added market is stored, and its first fetch is handed to the refresh runner. Nothing is dropped if that fetch fails: the row is kept and flagged.'

/**
 * How often the panel asks for the run's snapshot, and how many times it will ask.
 *
 * Exported beside `DRAG_DEBOUNCE_MS`'s precedent so a test can advance the clock by the constant
 * rather than by a copied literal. One second and 120 polls is two minutes: a single-series fetch
 * against a throttled source finishes well inside that, and a run that has not closed by then is
 * better reported as "still running" than waited on indefinitely.
 */
export const REFRESH_POLL_INTERVAL_MS = 1000
export const REFRESH_POLL_LIMIT = 120

/**
 * The source name the ticker is sent as.
 *
 * `symbols` is required by `MarketIn` and maps a source name to that source's ticker. `priority`
 * defaults to `["yahoo", "bundled"]`, and `bundled` is in `SYMBOL_FREE_SOURCES` (it keys off the
 * slug), so `yahoo` is the one source that needs a symbol — and the one the person is typing for.
 * A source picker is not in this milestone; this constant is.
 */
export const DEFAULT_SYMBOL_SOURCE = 'yahoo'

/** The seven asset classes the curated registry holds, in the rail's label order. */
export const ASSET_CLASS_CHOICES = Object.keys(ASSET_CLASS_LABELS)

/** The optional basis hint's values, or `''` for "make no claim" — which is a real answer. */
export const BASIS_CHOICES: Readonly<Record<string, string>> = {
  '': 'No basis claimed',
  price: 'Price',
  total_return: 'Total return',
}

/** The element id of one field's control, so its label is its own text and nothing else. */
export function fieldId(field: FormField): string {
  return `add-market-${field}`
}
/** The seven submitted values, without the form's own bookkeeping. */
export interface MarketDraft {
  readonly ticker: string
  readonly slug: string
  readonly name: string
  readonly assetClass: string
  readonly currency: string
  readonly basisHint: string
  readonly note: string
}

/** The form as the panel holds it: the seven values, plus whether the slug was typed. */
export interface AddMarketForm extends MarketDraft {
  /**
   * Whether the person has typed in the slug field.
   *
   * Kept as state rather than re-derived from `slug` on every ticker change: a slug that happens to
   * equal a later ticker's derivation would otherwise silently stop being the person's choice and
   * start following the ticker again. It is not sent — `toMarketIn` ignores it — and it is the only
   * member here that is about the form rather than about the market.
   */
  readonly slugEdited: boolean
}

/**
 * The field keys, and their labels.
 *
 * The keys are the panel's own spelling — `slug` and `ticker` rather than the wire's `id` and
 * `symbols` — because the labels are the person's words. `FIELD_FOR_SERVER_KEY` is the one bridge
 * between the two vocabularies, so a 422's `loc` can find its field.
 */
export type FormField = 'ticker' | 'slug' | 'name' | 'assetClass' | 'currency' | 'basisHint' | 'note'

export const FIELD_LABELS: Readonly<Record<FormField, string>> = {
  ticker: 'Ticker',
  slug: 'Id (slug)',
  name: 'Name',
  assetClass: 'Asset class',
  currency: 'Currency',
  basisHint: 'Basis (optional)',
  note: 'Why this market',
}

/**
 * A registry entry field, as the validators name it, to the field the panel holds it in.
 *
 * Every member is a key of `schemas.MarketIn` that a `value_error.entry` sentence can point at:
 * `_field_of` reads the `<where> (<id>).<field>:` prefix, so `symbols` arrives for a ticker problem
 * and `id` for a slug one. `priority` and `min_years` are absent on purpose — the form sets neither,
 * so a refusal naming one is a fact about the request as a whole and belongs in the form-level list.
 */
export const FIELD_FOR_SERVER_KEY: Readonly<Record<string, FormField>> = {
  id: 'slug',
  name: 'name',
  asset_class: 'assetClass',
  currency: 'currency',
  symbols: 'ticker',
  basis_hint: 'basisHint',
  note: 'note',
}

/**
 * The empty form, with the two choices a person would otherwise have to make blind.
 *
 * `currency` and `name` start blank rather than guessed: a fabricated `USD` on a Tokyo listing is
 * the kind of default a person accepts without reading, and the validators refuse a blank one in
 * their own words. `assetClass` starts at the first class because a `<select>` has to show
 * something, and `equity` is the largest group in the curated file.
 */
export const EMPTY_FORM: AddMarketForm = {
  ticker: '',
  slug: '',
  name: '',
  assetClass: ASSET_CLASS_CHOICES[0],
  currency: '',
  basisHint: '',
  note: '',
  slugEdited: false,
}

/**
 * A ticker as a candidate slug: lowercase snake_case, or `''` when it cannot be one.
 *
 * The registry's `ID_PATTERN` is `^[a-z][a-z0-9_]*$` and the id is a table key, a column name and
 * later a URL path, so `^GSPC` is a symbol and `sp500` is the slug. A ticker that yields nothing
 * usable — one made only of digits, say — gives `''` rather than a value the server would refuse:
 * the field is editable and its caption states the pattern.
 */
export function slugify(ticker: string): string {
  const cleaned = ticker
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
  return /^[a-z]/.test(cleaned) ? cleaned : ''
}

/**
 * Change the ticker, carrying a slug the person typed and re-deriving one that is still derived.
 *
 * "Edited" is recorded when the slug field is typed in, not inferred by comparing the slug with the
 * ticker's derivation: that inference has a hole — a person who types `sp500` for `^GSPC` and then
 * corrects the ticker to `SP500` would have their chosen slug silently replaced by `sp500`, which
 * is the same string only by accident, and the next ticker edit would take it away. Recorded state
 * has no such hole and costs one boolean that is never sent.
 */
export function withTicker(ticker: string, form: AddMarketForm): AddMarketForm {
  return { ...form, ticker, slug: form.slugEdited ? form.slug : slugify(ticker) }
}

/** Change the slug, and record that the person chose it rather than following the ticker. */
export function withSlug(slug: string, form: AddMarketForm): AddMarketForm {
  return { ...form, slug, slugEdited: true }
}

/**
 * The form as `POST /api/markets` takes it.
 *
 * Two omissions are load-bearing and each is documented where it happens: `measure` (the server's
 * `price`) and `min_years` (the server's `15`). `basis_hint` is omitted when the person claims no
 * basis rather than sent as `null`, because the two mean the same thing to the registry and the
 * shorter body is the one a reader can check against `MarketIn`.
 */
export function toMarketIn(form: AddMarketForm): MarketIn {
  return {
    id: form.slug.trim(),
    name: form.name.trim(),
    asset_class: form.assetClass,
    currency: form.currency.trim(),
    symbols: { [DEFAULT_SYMBOL_SOURCE]: form.ticker.trim() },
    note: form.note.trim(),
    ...(form.basisHint === '' ? {} : { basis_hint: form.basisHint }),
  }
}

/** One refusal, split into the sentences that belong beside a field and the ones that do not. */
export interface Refusals {
  readonly fields: Partial<Record<FormField, readonly string[]>>
  readonly form: readonly string[]
}

/** No refusal at all — the state of a form nobody has submitted yet. */
export const NO_REFUSALS: Refusals = { fields: {}, form: [] }

/**
 * Route a 422's problems to their fields.
 *
 * The field is `loc.at(1)`, never `loc.at(0)`: a body problem's locator is `["body", <field>]`, and
 * a loop-level sentence's is `["body", "body"]` — `_field_of` returns the string `"body"` when the
 * sentence carries no `).<field>:` marker — so a panel that treated a one-element locator as
 * form-level would drop every loop-level sentence, and one that read the second segment without
 * checking it would print "body: missing required key(s) […]" on a field that does not exist.
 * `ApiProblem.field` is **always `null`** on this route (`toProblem` sets it only for
 * `loc[0] === 'query'`), which is why this function reads the locator itself.
 */
export function groupProblems(problems: readonly ApiProblem[]): Refusals {
  const fields: Partial<Record<FormField, string[]>> = {}
  const form: string[] = []
  for (const problem of problems) {
    const key = problem.loc.at(1)
    const field = typeof key === 'string' ? FIELD_FOR_SERVER_KEY[key] : undefined
    if (field === undefined) {
      form.push(problem.msg)
      continue
    }
    const existing = fields[field]
    if (existing === undefined) fields[field] = [problem.msg]
    else existing.push(problem.msg)
  }
  return { fields, form }
}

/** What the panel is doing: editing, sending, refused, polling a run, or finished with one. */
type Phase =
  | { readonly status: 'editing' }
  | { readonly status: 'submitting' }
  | { readonly status: 'refused'; readonly message: string; readonly refusals: Refusals }
  | { readonly status: 'polling'; readonly run: Run }
  | { readonly status: 'ended'; readonly outcome: Outcome }

/** One refresh run the panel is watching, and the market it was started for. */
interface Run {
  readonly runId: number
  readonly slug: string
  readonly name: string
}

/** How the panel's story ends. Four endings, because they are four different facts. */
type Outcome =
  | {
      readonly kind: 'landed'
      readonly name: string
      readonly flags: readonly string[]
      readonly source: string | null
      readonly rows: number
    }
  | { readonly kind: 'failed'; readonly name: string; readonly flags: readonly string[] }
  | { readonly kind: 'running'; readonly name: string }
  | { readonly kind: 'interrupted'; readonly message: string }

export const LANDED_HEADING = 'Added, and the fetch landed'
export const FAILED_FETCH_HEADING = 'Added, but the fetch failed'
export const STILL_RUNNING_HEADING = 'Added, the fetch is still running'
export const INTERRUPTED_HEADING = 'Added, but the run could not be followed'

/** What the failed ending names when the snapshot's own row carries no flags. */
export const NO_SOURCE_FLAGS: readonly Flag[] = ['unverified', 'all_sources_failed']

/** The still-running sentence's budget, in minutes, for the prose rather than the code. */
export const POLL_BUDGET_MINUTES = (REFRESH_POLL_LIMIT * REFRESH_POLL_INTERVAL_MS) / 60_000

/**
 * The explanation ids for a set of flags.
 *
 * Unknown flags are dropped rather than guessed at: `ExplanationId` is total, so `flag:<name>` for a
 * flag this build has never heard of would be a lookup with no entry. The flag is still *named* in
 * the sentence, through `humanise`, which is what the rail does with the same drift.
 */
export function flagExplanations(flags: readonly string[]): readonly ExplanationId[] {
  return flags
    .filter((flag): flag is Flag => (FLAGS as readonly string[]).includes(flag))
    .map((flag): ExplanationId => `flag:${flag}`)
}

/** The snapshot's row for one series, or `null` for a run that has not reached it yet. */
export function seriesRow(
  snapshot: RefreshSnapshotOut,
  slug: string,
): RefreshSeriesRowOut | null {
  return snapshot.series.find((row) => row.slug === slug) ?? null
}

/**
 * Which ending a closed run is, from its own terminal event.
 *
 * `kind` is `series_done`/`series_failed` and `skipped` is the TTL's answer on a `done` row. A row
 * the run never reached leaves `row === null`, which is reported as running: the panel has no
 * evidence the fetch happened, and claiming a failure would be a guess.
 */
function endingFor(
  snapshot: RefreshSnapshotOut,
  run: Run,
): Outcome {
  const row = seriesRow(snapshot, run.slug)
  if (row === null) return { kind: 'running', name: run.name }
  if (row.kind === 'series_failed') {
    return {
      kind: 'failed',
      name: run.name,
      flags: row.flags.length > 0 ? row.flags : NO_SOURCE_FLAGS,
    }
  }
  return { kind: 'landed', name: run.name, flags: row.flags, source: row.source, rows: row.rows }
}

/** The sentence a refusal renders: the server's own when it wrote one, else the parser's. */
function refusalMessage(error: ApiFailure): string {
  return error.message
}

export interface AddMarketPanelProps {
  /** Re-read the rail, so the new market appears with the health the run recorded. */
  readonly onAdded: () => void
  /** Dismiss the panel. */
  readonly onClose: () => void
  /** The app's one glossary callback, so every flag's "?" reaches the page. */
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The add-market panel: a form, its refusals, and the run it started.
 *
 * `onAdded` is called when the polling stops, whatever the ending: the market exists from the 201
 * onwards, so the rail should list it — with a muted dot while the run is open, and with the flags
 * the run recorded once it closed.
 */
export function AddMarketPanel({ onAdded, onClose, onGlossary }: AddMarketPanelProps) {
  const [form, setForm] = useState<AddMarketForm>(EMPTY_FORM)
  const [phase, setPhase] = useState<Phase>({ status: 'editing' })
  // A ref as well as the phase, because two clicks in one tick both see the same state: the gate
  // has to be something the second click can observe, not a value waiting on a re-render.
  const inFlight = useRef(false)

  const setField = useCallback((field: FormField, value: string) => {
    setForm((previous) => ({ ...previous, [field]: value }))
  }, [])

  const submit = useCallback(() => {
    if (inFlight.current) return
    inFlight.current = true
    setPhase({ status: 'submitting' })
    void addMarket(toMarketIn(form)).then((result) => {
      inFlight.current = false
      if (!result.ok) {
        const error = result.error
        const refusals =
          error.kind === 'refusal' && error.status === 422
            ? groupProblems(error.problems)
            : NO_REFUSALS
        setPhase({
          status: 'refused',
          message: refusalMessage(error),
          refusals,
        })
        return
      }
      const added = result.data
      setPhase({
        status: 'polling',
        run: { runId: added.run_id, slug: added.market.id, name: added.market.name },
      })
    })
  }, [form])

  // The poll. One request now, then one per interval while the run is open; every exit path either
  // stamps an ending or reports why it could not, and the cleanup clears a timer that is still set
  // so unmounting mid-run leaves nothing behind to fire.
  const run = phase.status === 'polling' ? phase.run : null
  const runId = run?.runId ?? null
  const slug = run?.slug ?? null
  const name = run?.name ?? null

  useEffect(() => {
    if (runId === null || slug === null || name === null) return
    let ignore = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let polls = 0

    const finish = (outcome: Outcome): void => {
      if (ignore) return
      setPhase({ status: 'ended', outcome })
      // The reload is the milestone's last step: the rail's dot is where a broken series is visible.
      onAdded()
    }

    const tick = (): void => {
      void refreshSnapshot(runId).then((result) => {
        if (ignore) return
        if (!result.ok) {
          finish({ kind: 'interrupted', message: refusalMessage(result.error) })
          return
        }
        const snapshot = result.data
        // Both halves of "still running": a closed run keeps a stale `running` status for a
        // crashed-but-open row, and `finished_at` is the evidence that it closed (plan R5).
        if (snapshot.status === 'running' && snapshot.finished_at === null) {
          polls += 1
          if (polls >= REFRESH_POLL_LIMIT) {
            finish({ kind: 'running', name })
            return
          }
          timer = setTimeout(tick, REFRESH_POLL_INTERVAL_MS)
          return
        }
        finish(endingFor(snapshot, { runId, slug, name }))
      })
    }

    tick()
    return () => {
      ignore = true
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [runId, slug, name, onAdded])

  const submitting = phase.status === 'submitting' || phase.status === 'polling'
  const refusals = phase.status === 'refused' ? phase.refusals : NO_REFUSALS

  return (
    <section aria-labelledby="add-market-heading" style={panelStyle}>
      <h2 id="add-market-heading" style={headingStyle}>
        {FORM_HEADING}
      </h2>
      <p style={introStyle}>{FORM_INTRO}</p>

      <div style={formRowStyle}>
        <Field
          field="ticker"
          value={form.ticker}
          onChange={(value) => setForm((previous) => withTicker(value, previous))}
          disabled={submitting}
          problems={refusals.fields.ticker}
          caption={`The source's own symbol, e.g. ^GSPC. Sent as the ${DEFAULT_SYMBOL_SOURCE} symbol.`}
        />
        <Field
          field="slug"
          value={form.slug}
          onChange={(value) => setForm((previous) => withSlug(value, previous))}
          disabled={submitting}
          problems={refusals.fields.slug}
          caption="Lowercase snake_case and starting with a letter: it is the market's URL and its table key, and it is not the ticker."
        />
        <Field
          field="name"
          value={form.name}
          onChange={(value) => setField('name', value)}
          disabled={submitting}
          problems={refusals.fields.name}
        />
        <label htmlFor={fieldId('assetClass')} style={labelStyle}>
          <span style={labelTextStyle}>{FIELD_LABELS.assetClass}</span>
          <select
            id={fieldId('assetClass')}
            value={form.assetClass}
            disabled={submitting}
            onChange={(event) => setField('assetClass', event.target.value)}
            style={inputStyle}
          >
            {ASSET_CLASS_CHOICES.map((choice) => (
              <option key={choice} value={choice}>
                {ASSET_CLASS_LABELS[choice]}
              </option>
            ))}
          </select>
          <FieldProblems field="assetClass" problems={refusals.fields.assetClass} />
        </label>
        <Field
          field="currency"
          value={form.currency}
          onChange={(value) => setField('currency', value)}
          disabled={submitting}
          problems={refusals.fields.currency}
          caption="The currency the series is quoted in, e.g. USD, EUR, JPY."
        />
        <label htmlFor={fieldId('basisHint')} style={labelStyle}>
          <span style={labelTextStyle}>{FIELD_LABELS.basisHint}</span>
          <select
            id={fieldId('basisHint')}
            value={form.basisHint}
            disabled={submitting}
            onChange={(event) => setField('basisHint', event.target.value)}
            style={inputStyle}
          >
            {Object.entries(BASIS_CHOICES).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <FieldProblems field="basisHint" problems={refusals.fields.basisHint} />
        </label>
      </div>

      <span style={noteLabelStyle}>
        <label htmlFor={fieldId('note')} style={labelTextStyle}>
          {FIELD_LABELS.note}
        </label>
        <textarea
          id={fieldId('note')}
          value={form.note}
          rows={3}
          disabled={submitting}
          onChange={(event) => setField('note', event.target.value)}
          style={textareaStyle}
        />
        <span style={captionStyle}>
          Why this market is a reliable long-term one. The server refuses a note no longer than the
          name, so a restatement of the name will be refused rather than stored.
        </span>
        <FieldProblems field="note" problems={refusals.fields.note} />
      </span>

      <div style={actionsStyle}>
        <button type="button" onClick={submit} disabled={submitting} style={buttonStyle}>
          {submitting ? 'Adding…' : 'Add market'}
        </button>
        <button type="button" onClick={onClose} style={buttonStyle}>
          Close
        </button>
      </div>

      {phase.status === 'refused' && (
        <>
          <p role="alert" style={alertStyle}>
            {phase.message}
          </p>
          {refusals.form.length > 0 && (
            <ul role="alert" aria-label="What the server refused" style={listStyle}>
              {refusals.form.map((problem) => (
                <li key={problem}>{problem}</li>
              ))}
            </ul>
          )}
        </>
      )}

      {phase.status === 'polling' && (
        <p role="status" style={pendingStyle}>
          Added. Waiting for the fetch to finish…
        </p>
      )}

      {phase.status === 'ended' && (
        <OutcomeReport outcome={phase.outcome} onGlossary={onGlossary} />
      )}
    </section>
  )
}

/** One text field: its label, its caption, and the sentences the server refused it with. */
function Field({
  field,
  value,
  onChange,
  disabled,
  problems,
  caption,
}: {
  readonly field: FormField
  readonly value: string
  readonly onChange: (value: string) => void
  readonly disabled: boolean
  readonly problems: readonly string[] | undefined
  readonly caption?: string
}) {
  return (
    <span style={labelStyle}>
      <label htmlFor={fieldId(field)} style={labelTextStyle}>
        {FIELD_LABELS[field]}
      </label>
      <input
        id={fieldId(field)}
        type="text"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        style={inputStyle}
      />
      {caption !== undefined && <span style={captionStyle}>{caption}</span>}
      <FieldProblems field={field} problems={problems} />
    </span>
  )
}

/**
 * The validator's own sentences beside one field.
 *
 * `role="alert"` per field rather than one summary: the sentence is only useful where the field is,
 * and a reader tabbing back to fix it is told why as they arrive.
 */
function FieldProblems({
  field,
  problems,
}: {
  readonly field: FormField
  readonly problems: readonly string[] | undefined
}) {
  if (problems === undefined || problems.length === 0) return null
  return (
    <ul role="alert" aria-label={`${FIELD_LABELS[field]}: what the server refused`} style={listStyle}>
      {problems.map((problem) => (
        <li key={problem}>{problem}</li>
      ))}
    </ul>
  )
}

/**
 * The ending, in the words the fact deserves.
 *
 * Four sentences, never one: "landed with these flags", "added and the fetch failed", "added and
 * still running", and "added but the run could not be followed". Each names the market, because the
 * panel may outlive the moment a reader remembers what they typed.
 */
function OutcomeReport({
  outcome,
  onGlossary,
}: {
  readonly outcome: Outcome
  readonly onGlossary: (id: ExplanationId) => void
}) {
  switch (outcome.kind) {
    case 'landed':
      return (
        <section aria-labelledby="add-market-outcome" style={outcomeStyle} data-outcome="landed">
          <h3 id="add-market-outcome" style={outcomeHeadingStyle}>
            {LANDED_HEADING}
          </h3>
          <p style={outcomeBodyStyle}>
            {outcome.name} is in the rail. The fetch stored {outcome.rows} rows from{' '}
            {outcome.source ?? 'an unnamed source'}.
          </p>
          <FlagReport flags={outcome.flags} onGlossary={onGlossary} />
        </section>
      )
    case 'failed':
      return (
        <section aria-labelledby="add-market-outcome" style={outcomeStyle} data-outcome="failed">
          <h3 id="add-market-outcome" style={outcomeHeadingStyle}>
            {FAILED_FETCH_HEADING}
          </h3>
          <p style={outcomeBodyStyle}>
            {outcome.name} is in the rail, and its first fetch stored nothing. The market was added;
            the fetch failed. A broken series is flagged here rather than dropped, so the row is kept
            with a problem dot.
          </p>
          <FlagReport flags={outcome.flags} onGlossary={onGlossary} />
        </section>
      )
    case 'running':
      return (
        <section aria-labelledby="add-market-outcome" style={outcomeStyle} data-outcome="running">
          <h3 id="add-market-outcome" style={outcomeHeadingStyle}>
            {STILL_RUNNING_HEADING}
          </h3>
          <p style={outcomeBodyStyle}>
            {outcome.name} is in the rail. Its first fetch had not finished after{' '}
            {POLL_BUDGET_MINUTES} minutes, so this panel stopped asking. That is not a failure: the
            rail records what the run answers when it closes.
          </p>
        </section>
      )
    case 'interrupted':
      return (
        <section aria-labelledby="add-market-outcome" style={outcomeStyle} data-outcome="interrupted">
          <h3 id="add-market-outcome" style={outcomeHeadingStyle}>
            {INTERRUPTED_HEADING}
          </h3>
          <p style={outcomeBodyStyle}>
            The market was added, but the run's snapshot could not be read: {outcome.message}
          </p>
        </section>
      )
  }
}

/** What a run left on the row: each flag, named, with its explanation. */
function FlagReport({
  flags,
  onGlossary,
}: {
  readonly flags: readonly string[]
  readonly onGlossary: (id: ExplanationId) => void
}) {
  if (flags.length === 0) {
    return <p style={outcomeBodyStyle}>Its health carries no flags.</p>
  }
  // A `div`, not a `p`: `Explain` renders a `<button>`, which is not phrasing content, and a
  // browser repairing `<p><button>` would move the buttons out of the sentence they explain.
  return (
    <div style={flagRowStyle}>
      <span style={outcomeBodyStyle}>Flags:</span>
      {flags.map((flag) => (
        <span key={flag} style={flagStyle}>
          {humanise(flag)}
          {flagExplanations([flag]).map((id) => (
            <Explain key={id} id={id} onGlossary={onGlossary} />
          ))}
        </span>
      ))}
    </div>
  )
}

// Inline styles reading the custom properties `index.css` defines, the house pattern every screen
// in this app follows; jsdom ignores the values, so no test here asserts geometry.
const panelStyle: CSSProperties = {
  marginBlockEnd: 'var(--space-4)',
  padding: 'var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-default)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  maxWidth: '64rem',
}

const headingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-md)',
}

const introStyle: CSSProperties = {
  marginBlock: 'var(--space-1) 0',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const formRowStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'flex-start',
  gap: 'var(--space-3)',
  marginBlockStart: 'var(--space-3)',
}

const labelStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-1)',
  fontSize: 'var(--font-size-sm)',
}

const noteLabelStyle: CSSProperties = {
  ...labelStyle,
  marginBlockStart: 'var(--space-3)',
}

const labelTextStyle: CSSProperties = {
  color: 'var(--color-text-secondary)',
}

const captionStyle: CSSProperties = {
  maxWidth: '24rem',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
}

const inputStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-raised)',
  color: 'var(--color-text-primary)',
  font: 'inherit',
  minWidth: '10rem',
}

const textareaStyle: CSSProperties = {
  ...inputStyle,
  minWidth: '32rem',
  maxWidth: '48rem',
  font: 'inherit',
}

const actionsStyle: CSSProperties = {
  display: 'flex',
  gap: 'var(--space-2)',
  marginBlockStart: 'var(--space-3)',
}

const buttonStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'var(--color-surface-raised)',
  color: 'var(--color-text-primary)',
  font: 'inherit',
  cursor: 'pointer',
}

const listStyle: CSSProperties = {
  margin: 'var(--space-1) 0 0',
  paddingInlineStart: 'var(--space-4)',
  color: 'var(--color-state-warning)',
  fontSize: 'var(--font-size-xs)',
  maxWidth: '32rem',
}

const alertStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  color: 'var(--color-state-warning)',
}

const pendingStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  color: 'var(--color-text-secondary)',
}

const outcomeStyle: CSSProperties = {
  marginBlockStart: 'var(--space-3)',
  paddingBlockStart: 'var(--space-2)',
  borderBlockStart: 'var(--border-width-hairline) solid var(--color-border-hairline)',
}

const outcomeHeadingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-sm)',
}

const outcomeBodyStyle: CSSProperties = {
  marginBlock: 'var(--space-1) 0',
  fontSize: 'var(--font-size-sm)',
}

const flagRowStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'center',
  gap: 'var(--space-2)',
  marginBlock: 'var(--space-1) 0',
  fontSize: 'var(--font-size-sm)',
}

const flagStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
}
