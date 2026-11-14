// The compare page: one top-level route, outside the market-tab frame (plan D9), and the phase's
// "cheapest genuinely useful insight" — several markets on one chart, their pairwise correlation, and
// their crash episodes on a shared axis.
//
// Milestone 6 gave the page its place and its heading. This milestone gives it its data: a picker, its
// own view, one `GET /api/compare`, and the three renderings that payload supports.
//
// Eight decisions hold this file together, and each is a way it could look right and be wrong:
//
// 1. **The selection is an ordered list, not a set.** Selection order *is* the payload's `markets`
//    order *is* the matrix's index order *is* the overlay's series order. A `Set` would be tidier and
//    would silently pair the wrong names with the wrong cells the first time it reordered, so the
//    state is a `string[]` and every append, removal and URL read keeps first-occurrence order —
//    which is the backend's own de-duplication rule (`CompareViewQuery._split_each_element`).
//
// 2. **The view is this page's own, seeded once from the URL.** `useView` is market-shaped (it writes
//    `href(marketId, tab, …)`), so the seeding and the mirror are spelled here with the same two rules
//    `useView` documents: seed on the mount and never re-sync, and guard the write by comparing the
//    location with the target so the effect cannot storm. The query string is `toQuery(view)` first
//    and `markets=…` second, matching `client.compare`'s own order — so the URL and the request say
//    the same thing in the same order, which is what makes a deep link the same request as a control
//    change.
//
// 3. **Two markets is the floor, and it is the backend's.** `compare.py`'s `MIN_COMPARE_MARKETS = 2`,
//    and one market's matrix is a 1×1 diagonal another route already answers. So a one-market
//    selection issues **no** `/api/compare` request at all and says "one more to go" — which is also
//    why `Shell.test.tsx` needs no compare stub for the `/compare` it renders on an empty selection.
//
// 4. **`MAX_COMPARE_MARKETS` is mirrored here, and that is a known drift risk.** The cap is a server
//    resource guarantee (`backend/app/api/compare.py`) with no wire field, so the picker states it as
//    an exported constant with the file named in a comment. The honest fix is a payload field, which
//    belongs to milestone 1's schema rather than to this screen.
//
// 5. **The excluded rows are named, not silently missing.** A yield (`tnx`) and a market that never
//    landed are excluded from selection because `/compare` refuses both with a 409 (plan D7); hiding
//    them without a word would make the picker look like it had lost a market. They are named in one
//    sentence beneath it with their reason.
//
// 6. **The chart gets a key beside it, because the option has no `legend`.** `MarketChartOption`
//    carries no legend (§2.8), so three normalised lines would be distinguishable only through the
//    tooltip. The key is rendered from `seriesColour` and `marketName` — the same two functions
//    `buildCompareOption` uses — so the key and the plot cannot disagree.
//
// 7. **`moving_average` is inert here, and the page says so.** `/compare` composes each curve through
//    `compose_curve` and sends no average array; drawing a second, same-coloured line per market would
//    be invented *and* would break "one line per market", the property the key is built on. So the
//    control stays inert (it is `ControlBar`, reused unchanged) and one sentence explains it.
//
// 8. **One settings read decides whether the threshold slider may be enabled.** The crash default is
//    per **asset class**, so `sharedCrashDefault` yields a number only when the whole selection shares
//    one class: three equity indices get the equity default, and `sp500 + gold` gets a disabled slider
//    rather than a fabricated 20 %. `ControlBar`'s own decision 3 already renders that state.
//
// Contracts this file must not break, all pinned by tests it does not own: **one `h2`** in the main
// pane (`Shell.test.tsx` asks for it singularly, so every section below is `h3` and every market row
// `h4`), the intro paragraph carrying `COMPARE_INTRO` verbatim, and **no `role="alert"`** on a page
// that requested nothing.

import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'

import { compare, markets as fetchMarkets, settings } from '../api/client'
import {
  DEFAULT_VIEW,
  type ApiResult,
  type CompareResponse,
  type MarketRow,
  type MarketsResponse,
  type SettingsResponse,
  type ViewState,
} from '../api/types'
import { buildCompareOption, marketName, seriesColour } from '../charts/compareOption'
import { MarketChart } from '../charts/MarketChart'
import { ControlBar, crashDefaultFor } from '../controls/ControlBar'
import { fromQuery, toQuery } from '../controls/view'
import type { ExplanationId } from '../glossary/model'
import { groupByAssetClass, type AssetGroup } from '../shell/LeftRail'
import { navigate, pageHref } from '../shell/router'
import { CorrelationTable } from './CorrelationTable'
import { CrashTimeline } from './CrashTimeline'
import {
  EMPTY,
  isPending,
  problemLookup,
  refusalOf,
  useWindowChange,
  type Slot,
} from './useView'

/** The page's heading, spelled once: the header link and the `h2` share this label. */
export const COMPARE_HEADING = 'Compare'

/** What the page is for, in one sentence. Rendered as its own paragraph, verbatim. */
export const COMPARE_INTRO =
  'Two or more markets on one chart, the correlation between every pair over the chosen window, and their crash episodes on a shared timeline.'

/**
 * The backend's floor for a compare request, mirrored — `backend/app/api/compare.py`'s
 * `MIN_COMPARE_MARKETS`. One market is not a comparison, so the page asks the server nothing until a
 * second is picked.
 */
export const MIN_COMPARE_MARKETS = 2

/**
 * The backend's cap, mirrored — `backend/app/api/compare.py`'s `MAX_COMPARE_MARKETS = 8`.
 *
 * **A known drift risk**: the cap is a server resource guarantee with no field on the wire, so this
 * constant and the Python one are two spellings of one rule. It is mirrored rather than guessed
 * because the picker must disable the ninth checkbox *before* a request would be refused; the honest
 * fix is a payload field, and that belongs to the compare route's schema rather than to this screen.
 * It happens to equal the length of `styles/tokens.ts`'s categorical palette, which is what makes
 * every selected market's colour distinct by construction.
 */
export const MAX_COMPARE_MARKETS = 8

/** What the page says when nothing is selected yet. */
export const PICK_PROMPT =
  'Pick two or more markets from the list above. Each additional market adds a line, a row and a column to the table, and its own row to the timeline.'

/** What the page says at exactly one market: the floor is the server's, so this is honest, not coy. */
export const ONE_MORE_PROMPT =
  'One more market to go: a comparison needs at least two, because one market’s correlation with itself is only ever a diagonal.'

/** The note beside the chart when the view asks for a moving average the compare route ignores. */
export const MOVING_AVERAGE_INERT =
  'The moving-average window is set, but this view does not draw one: the compare route composes each market’s price curve and returns no average, and a second line per market in the same colour would make the key above untrue. Clear the window to stop this note.'

/** Why a market is not pickable, or `null` when it is. */
export function exclusionReason(row: MarketRow): string | null {
  if (row.measure === 'yield') return 'a yield, not a price, so every analysis route refuses it'
  if (row.health === null) return 'no data has landed for it yet'
  return null
}

/** The pickable rows and the excluded ones, split by `exclusionReason`. */
export interface ComparableRows {
  readonly selectable: readonly MarketRow[]
  readonly excluded: readonly MarketRow[]
}

/**
 * Split a `/api/markets` payload into what the picker offers and what it explains.
 *
 * Plan D7's two exclusions, in one place: a `measure: 'yield'` series and one whose `health` is
 * `null` are both refused by `/api/compare` with a 409, so the picker excludes them here rather than
 * letting a person select something that can only fail.
 */
export function comparableRows(rows: readonly MarketRow[]): ComparableRows {
  const selectable: MarketRow[] = []
  const excluded: MarketRow[] = []
  for (const row of rows) {
    if (exclusionReason(row) === null) selectable.push(row)
    else excluded.push(row)
  }
  return { selectable, excluded }
}

/**
 * The one sentence naming the excluded rows and their reasons, or `null` when nothing is excluded.
 *
 * One sentence rather than a disabled row per market: the picker is a list of what a person can
 * choose, and a checkbox that can never be ticked is a control that lies about being a control.
 */
export function excludedSentence(excluded: readonly MarketRow[]): string | null {
  if (excluded.length === 0) return null
  const named = excluded.map((row) => `${row.name} (${exclusionReason(row)})`)
  return `Not offered for comparison: ${named.join('; ')}.`
}

/**
 * The `markets=` list out of a query string, parsed the way the backend parses it.
 *
 * `CompareViewQuery._split_each_element` splits each element on commas, trims it and drops the
 * empties; `get_compare` then de-duplicates in first-occurrence order before the cap is counted. This
 * reproduces those three rules so `?markets=sp500,gold,sp500` names two markets on both sides — a
 * header that dropped the duplicate on the server but kept it on the client would draw four lines for
 * three curves.
 */
export function parseSelection(search: string): readonly string[] {
  const params = new URLSearchParams(search)
  const ids: string[] = []
  for (const value of params.getAll('markets')) {
    for (const part of value.split(',')) {
      const id = part.trim()
      if (id === '' || ids.includes(id)) continue
      ids.push(id)
    }
  }
  return ids
}

/**
 * The one spelling of this page's URL: `/compare?<view fields>&markets=a,b,c`.
 *
 * The view's fields come first and `markets` last, matching `client.compare`'s own composition, so a
 * URL and the request it produces agree byte for byte. Each id is percent-encoded individually and
 * the separator is a literal comma — the rule `client.compare` documents, for the same reason: a list
 * encoded as one value would be `markets=a%2Cb`, which the server would still split but which no
 * assertion on `markets=a,b` would match.
 */
export function compareHref(query: string, ids: readonly string[]): string {
  if (ids.length === 0) return pageHref('compare', query === '' ? '' : `?${query}`)
  const selection = `markets=${ids.map((id) => encodeURIComponent(id)).join(',')}`
  const combined = query === '' ? selection : `${query}&${selection}`
  return pageHref('compare', `?${combined}`)
}

/**
 * The crash default the whole selection shares, or `null` when it shares none.
 *
 * The default is per **asset class** (`settings.py`'s `crash_defaults.thresholds`), so a selection
 * spanning two classes has no single number. `null` disables `ControlBar`'s slider, which is its own
 * documented answer to "no default is available" — far better than picking one market's class and
 * presenting it as the selection's.
 */
export function sharedCrashDefault(
  thresholds: Readonly<Record<string, number | null>>,
  selected: readonly MarketRow[],
): number | null {
  const first = selected.at(0)
  if (first === undefined) return null
  const assetClass = first.asset_class
  if (!selected.every((row) => row.asset_class === assetClass)) return null
  return crashDefaultFor(thresholds, assetClass)
}

/** `GET /api/markets` under the default view: the picker's own read, separate from the rail's. */
function loadMarkets(): Promise<ApiResult<MarketsResponse>> {
  return fetchMarkets(DEFAULT_VIEW)
}

/**
 * The rows a page with no `/api/markets` payload yet has: a module-level empty list.
 *
 * Module-level rather than `?? []`, because a literal written in the render is a **new array every
 * render** — which an `exhaustive-deps` rule rightly refuses as a `useMemo` dependency, since the memo
 * would then never hit. One frozen list has one identity for the component's lifetime.
 */
const EMPTY_ROWS: readonly MarketRow[] = []

/** One request on mount, with the `useSlot` contract: previous data survives, a failure drops it. */
function useMarketsOnce(): Slot<MarketsResponse> {
  const [state, setState] = useState<Slot<MarketsResponse>>(EMPTY as Slot<MarketsResponse>)

  useEffect(() => {
    let ignore = false
    void loadMarkets().then((result) => {
      if (ignore) return
      setState(
        result.ok ? { data: result.data, error: null } : { data: null, error: result.error },
      )
    })
    return () => {
      ignore = true
    }
  }, [])

  return state
}

/** `GET /api/settings` once the selection is non-empty — the threshold slider's only input. */
function useSettingsOnce(enabled: boolean): Slot<SettingsResponse> {
  const [state, setState] = useState<Slot<SettingsResponse>>(EMPTY as Slot<SettingsResponse>)

  useEffect(() => {
    // `enabled: false` makes the effect a no-op rather than a synchronous `setState`: a disabled slot
    // is *derived* empty below, which is the same answer without a second render pass.
    if (!enabled) return
    let ignore = false
    void settings().then((result) => {
      if (ignore) return
      setState(
        result.ok ? { data: result.data, error: null } : { data: null, error: result.error },
      )
    })
    return () => {
      ignore = true
    }
  }, [enabled])

  return enabled ? state : (EMPTY as Slot<SettingsResponse>)
}

/**
 * `GET /api/compare`, keyed on a string.
 *
 * `useSlot` is market-shaped — it takes one id and parses a view out of the query — so this is the
 * same four decisions spelled for a list (plan D4's own argument for extracting `useSlot` in the
 * first place, one payload later): the query string is the identity of a request, the ids are parsed
 * back *inside* the effect from the joined string rather than taken as an array prop (an array
 * literal rebuilt every render would re-request on every keystroke), the previous payload survives a
 * pending request, and a failure drops it. `enabled: false` issues **no request at all**.
 *
 * `joined` is the raw ids joined by `,` — the same spelling `compare()` encodes for itself — so the
 * URL's percent-encoding and the request's cannot drift apart here.
 */
function useCompareSlot(
  enabled: boolean,
  query: string,
  joined: string,
): Slot<CompareResponse> {
  const [state, setState] = useState<Slot<CompareResponse>>(EMPTY as Slot<CompareResponse>)

  useEffect(() => {
    if (!enabled) return
    let ignore = false
    const ids = joined === '' ? [] : joined.split(',')
    void compare(ids, fromQuery(query)).then((result) => {
      if (ignore) return
      setState(
        result.ok ? { data: result.data, error: null } : { data: null, error: result.error },
      )
    })
    return () => {
      ignore = true
    }
  }, [enabled, query, joined])

  // A selection below the floor is not a stale answer: the table it described is gone, so the slot is
  // derived empty rather than cleared by an effect (the same shape as `useSettingsOnce`).
  return enabled ? state : (EMPTY as Slot<CompareResponse>)
}

export interface ComparePageProps {
  /** The route's query string (`''` or `?…`), which is where this page's view and selection live. */
  readonly search?: string
  /** Where an explanation's glossary link goes. Required — see `Explain`'s decision 4. */
  readonly onGlossary: (id: ExplanationId) => void
}

export function ComparePage({ search = '', onGlossary }: ComparePageProps) {
  // Seeded once: the mount is the read, exactly as `useView` documents. A re-sync effect would only
  // add a pass that can disagree with the request already in flight.
  const [view, setView] = useState<ViewState>(() => fromQuery(search))
  const [selection, setSelection] = useState<readonly string[]>(() => parseSelection(search))

  const query = toQuery(view)
  const joined = selection.join(',')
  const enough = selection.length >= MIN_COMPARE_MARKETS

  const marketsState = useMarketsOnce()
  const settingsState = useSettingsOnce(selection.length > 0)
  const compareState = useCompareSlot(enough, query, joined)

  const rows = marketsState.data?.markets ?? EMPTY_ROWS
  const pickable = useMemo(() => comparableRows(rows), [rows])

  const selectedRows = useMemo(
    () => selection.map((id) => rows.find((row) => row.id === id)).filter((row) => row !== undefined),
    [selection, rows],
  )

  const thresholds = settingsState.data?.crash_defaults.thresholds ?? null
  const crashDefault =
    thresholds === null ? null : sharedCrashDefault(thresholds, selectedRows)

  const patch = useCallback((next: Partial<ViewState>) => {
    setView((previous) => ({ ...previous, ...next }))
  }, [])

  const onWindowChange = useWindowChange(patch)

  // The URL mirror: view fields first, `markets` last, `replace` so a drag does not flood the back
  // stack. The location is the guard — after the write, `current` equals `target` and every later pass
  // is a no-op, including `StrictMode`'s second mount.
  useEffect(() => {
    const target = compareHref(query, selection)
    const current = `${window.location.pathname}${window.location.search}`
    if (current === target) return
    navigate(target, { replace: true })
  }, [query, selection])

  /** Append or remove one market, keeping first-occurrence order (decision 1). */
  const toggle = useCallback((id: string, picked: boolean) => {
    setSelection((current) => {
      if (!picked) return current.filter((existing) => existing !== id)
      if (current.includes(id) || current.length >= MAX_COMPARE_MARKETS) return current
      return [...current, id]
    })
  }, [])

  const clear = useCallback(() => {
    setSelection([])
  }, [])

  // The compare and settings failures, in the order of consequence. The markets read is deliberately
  // *not* in this list: it has its own paragraph above the picker, because it explains a missing
  // picker rather than a missing answer, and listing it here would print the same sentence twice.
  const failure = refusalOf(compareState, settingsState)
  const problemFor = useMemo(() => problemLookup(compareState.error), [compareState.error])

  const payload = compareState.data
  const option = useMemo(
    () => (payload === null ? null : buildCompareOption(payload, rows, view)),
    [payload, rows, view],
  )

  const nameFor = useCallback((id: string) => marketName(rows, id), [rows])

  // The rebase anchor: the window start when the view names one, otherwise the first observation the
  // overlay carries. `null` before any payload, which disables the checkbox rather than inventing a
  // date (ControlBar's decision 5).
  const anchorDate = view.start ?? payload?.overlay.at(0)?.dates.at(0) ?? null

  // What a compare refused, as opposed to a market-list or settings read that failed: the page shows
  // the market list's own failure instead of an empty picker, because that read is what the picker is.
  const marketsFailure = marketsState.error

  return (
    <section style={pageStyle}>
      <h2 style={headingStyle}>{COMPARE_HEADING}</h2>
      {/* One paragraph holding exactly `COMPARE_INTRO`: the shell's test matches it whole. */}
      <p style={introStyle}>{COMPARE_INTRO}</p>

      {marketsFailure !== null && (
        <p role="status" style={refusalStyle}>
          {marketsFailure.message}
        </p>
      )}

      {marketsState.data !== null && (
        <MarketPicker
          groups={groupByAssetClass(pickable.selectable)}
          selected={selection}
          onToggle={toggle}
          onClear={clear}
          excludedNote={excludedSentence(pickable.excluded)}
        />
      )}

      {marketsState.data !== null && selection.length === 0 && (
        <p role="status" style={pendingStyle}>
          {PICK_PROMPT}
        </p>
      )}

      {marketsState.data !== null && selection.length === 1 && (
        <p role="status" style={pendingStyle}>
          {ONE_MORE_PROMPT}
        </p>
      )}

      <ControlBar
        view={view}
        onChange={patch}
        crashDefault={crashDefault}
        anchorDate={anchorDate}
        onGlossary={onGlossary}
        problemFor={problemFor}
      />

      {view.moving_average !== null && (
        <p role="note" style={noteStyle}>
          {MOVING_AVERAGE_INERT}
        </p>
      )}

      {failure !== null && (
        <p role="status" style={refusalStyle}>
          {failure.message}
        </p>
      )}

      {option !== null && payload !== null && (
        <section aria-labelledby="compare-overlay-heading">
          <h3 id="compare-overlay-heading" style={sectionHeadingStyle}>
            Overlay
          </h3>
          <MarketChart
            option={option}
            label="Selected markets chart"
            onWindowChange={onWindowChange}
          />
          {/* The key the option cannot carry (§2.8): same colour rule, same name rule. */}
          <ul aria-label="Markets on the chart" style={keyListStyle}>
            {payload.markets.map((id, index) => (
              <li key={id} style={keyItemStyle}>
                <span
                  aria-hidden="true"
                  data-colour={seriesColour(index)}
                  style={{ ...swatchStyle, backgroundColor: seriesColour(index) }}
                />
                {nameFor(id)}
              </li>
            ))}
          </ul>
          <p style={captionStyle}>
            One line per market, drawn over its own dates — not over the dates all of them share, which
            is what the correlation matrix below is computed on. With{' '}
            <strong style={strongStyle}>Rebase to 100</strong> off, each market is plotted at its own
            level, so a $50 asset and a 24 000-point index share an axis but not a scale; tick it and
            set a date to compare their shapes instead.
          </p>
        </section>
      )}

      {option === null && isPending(compareState) && enough && (
        <p role="status" style={pendingStyle}>
          Comparing the selected markets…
        </p>
      )}

      {payload !== null && (
        <CorrelationTable correlation={payload.correlation} nameFor={nameFor} />
      )}
      {payload === null && isPending(compareState) && enough && (
        <p role="status" style={pendingStyle}>
          Measuring the correlation between every pair…
        </p>
      )}

      {payload !== null && (
        <CrashTimeline
          timeline={payload.timeline}
          markets={payload.markets}
          nameFor={nameFor}
          view={payload.view}
        />
      )}
      {payload === null && isPending(compareState) && enough && (
        <p role="status" style={pendingStyle}>
          Placing every market’s crash episodes on a shared axis…
        </p>
      )}
    </section>
  )
}

/**
 * The picker: one `fieldset` per asset class, with the class as its `legend`.
 *
 * Legends rather than headings, so the page keeps one `h2` and its sections' `h3`s are not competing
 * with the picker's groups. Each checkbox's label is its market's name, which is what makes
 * `getByRole('checkbox', { name: 'S&P 500' })` a query about the picker rather than about a test's own
 * markup.
 */
function MarketPicker({
  groups,
  selected,
  onToggle,
  onClear,
  excludedNote,
}: {
  readonly groups: readonly AssetGroup[]
  readonly selected: readonly string[]
  readonly onToggle: (id: string, picked: boolean) => void
  readonly onClear: () => void
  readonly excludedNote: string | null
}) {
  const atCap = selected.length >= MAX_COMPARE_MARKETS

  return (
    <section aria-labelledby="compare-picker-heading" style={pickerStyle}>
      <h3 id="compare-picker-heading" style={sectionHeadingStyle}>
        Markets
      </h3>
      <form style={pickerFormStyle} onSubmit={(event) => event.preventDefault()}>
        {groups.map((group) => (
          <fieldset key={group.assetClass} style={groupStyle}>
            <legend style={legendStyle}>{group.label}</legend>
            {group.markets.map((row) => {
              const checked = selected.includes(row.id)
              return (
                <label key={row.id} style={checkboxStyle}>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!checked && atCap}
                    onChange={(event) => onToggle(row.id, event.target.checked)}
                  />
                  {row.name}
                </label>
              )
            })}
          </fieldset>
        ))}
      </form>

      <p style={noteStyle}>
        {selected.length} of {MAX_COMPARE_MARKETS} selected. Eight is the most one compare request
        takes — a server-side cap rather than a UI preference — so untick one to pick another.
        {atCap ? ' Every remaining box is disabled until one is unticked.' : ''}
      </p>

      <button type="button" onClick={onClear} style={clearButtonStyle} disabled={selected.length === 0}>
        Clear selection
      </button>

      {excludedNote !== null && <p style={noteStyle}>{excludedNote}</p>}
    </section>
  )
}

const pageStyle: CSSProperties = {
  maxWidth: '64rem',
}

const headingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-lg)',
  letterSpacing: 'var(--font-tracking-tight)',
}

const introStyle: CSSProperties = {
  marginBlockStart: 'var(--space-2)',
  marginBlockEnd: 0,
  color: 'var(--color-text-secondary)',
}

const sectionHeadingStyle: CSSProperties = {
  fontSize: 'var(--font-size-md)',
  marginBlock: 'var(--space-5) var(--space-1)',
}

const pickerStyle: CSSProperties = {
  marginBlockStart: 'var(--space-4)',
}

const pickerFormStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-3)',
  alignItems: 'flex-start',
}

const groupStyle: CSSProperties = {
  margin: 0,
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-raised)',
}

const legendStyle: CSSProperties = {
  paddingInline: 'var(--space-1)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-xs)',
}

const checkboxStyle: CSSProperties = {
  display: 'block',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
  whiteSpace: 'nowrap',
}

const noteStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-2)',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const pendingStyle: CSSProperties = {
  maxWidth: '48rem',
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-sm)',
}

const refusalStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlockEnd: 'var(--space-3)',
  padding: 'var(--space-2) var(--space-3)',
  border: 'var(--border-width-hairline) solid var(--color-state-negative)',
  borderRadius: 'var(--radius-md)',
  background: 'var(--color-surface-panel)',
  color: 'var(--color-text-primary)',
  fontSize: 'var(--font-size-sm)',
}

const keyListStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 'var(--space-3)',
  margin: 'var(--space-2) 0 0',
  padding: 0,
  listStyle: 'none',
}

const keyItemStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 'var(--space-1)',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const swatchStyle: CSSProperties = {
  display: 'inline-block',
  width: '0.75rem',
  height: '0.75rem',
  borderRadius: 'var(--radius-sm)',
}

const strongStyle: CSSProperties = {
  color: 'var(--color-text-primary)',
  fontWeight: 'var(--font-weight-medium)',
}

const captionStyle: CSSProperties = {
  maxWidth: '48rem',
  marginBlock: 'var(--space-2) 0',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  lineHeight: 'var(--font-line-height-snug)',
}

const clearButtonStyle: CSSProperties = {
  marginBlockStart: 'var(--space-2)',
  padding: 'var(--space-1) var(--space-2)',
  border: 'var(--border-width-hairline) solid var(--color-border-control)',
  borderRadius: 'var(--radius-sm)',
  background: 'transparent',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
  cursor: 'pointer',
}
