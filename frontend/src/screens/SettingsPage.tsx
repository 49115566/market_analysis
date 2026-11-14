// The settings page: one top-level route, outside the market-tab frame (plan D9), and the six
// sections the description names — the keys, the 21 rule thresholds, the backtest defaults, and the
// three sections that are read-only because nothing on this server writes them.
//
// This is the page the plan's §2.3 table is *about*: two sections are genuinely writable (the
// thresholds and the backtest terms), one is a client gap this phase closes (the keys), and three
// are display-only with the file or the environment variable that owns each named on the row. A
// screen that rendered an editable box with no route behind it would be worse than one that says
// where the value actually lives.
//
// Seven decisions hold this file together, and each is a way it could look right and be wrong:
//
// 1. **Two reads, and the reason for the second one.** `GET /api/settings` carries the refresh
//    policy, the crash defaults, the backtest terms, every resolved threshold **and** the masked key
//    list, so one read is nearly the whole page. Two things it does not carry are needed here: the
//    market list (without it the `market` threshold source is unreachable, because the scope picker
//    has nothing to pick) and `MarketRow.priority` (source priority rides `/api/markets`, not
//    `/api/settings`). So `/api/markets` is read too — which means `/settings` issues that request
//    twice, once in `Shell`'s rail and once here. That duplication is accepted rather than
//    discovered: the alternative is threading the rows through `PagePane`, which is `Shell.tsx`'s
//    edit and not this milestone's.
//
// 2. **A refusal never mutates the screen, structurally.** Both writes answer a re-read of the
//    stored state, so the rule is "adopt `data`, ignore on failure" — and it is expressed as one
//    state object replaced only by a success (`adopt`), never as a pair of `setState` calls a later
//    edit could reorder. That is what makes "the values on screen did not change" a property
//    rather than a coincidence, which is the claim the refused-weight-total test is graded on.
//
// 3. **`{}` is a 422 on both writes, so the page cannot send one.** `changedThresholds` and
//    `changedTerms` return `null` for "nothing to send" — the empty write is unrepresentable rather
//    than guarded against — and the test asserts a request count of zero, which is what proves the
//    rule instead of trusting it.
//
// 4. **A threshold input is seeded from the raw value, never from a formatter.** `String(value)`,
//    the rule `termsFrom` states in `BacktestTab`: seeding `0.1` through `percent(…, 1)` would show
//    `10.0%` in a number field, and seeding through a rounded display would make a write send a
//    number the reader never typed. The weight totals *are* formatted, because they are derived
//    arithmetic and not an input.
//
// 5. **The backtest percent boundary is imported, not re-derived.** `TERM_FIELDS`, `TERM_LABELS`,
//    `PERCENT_TERMS`, `termsFrom`, `fractionToPercentText` and `isPercentTerm` all come from
//    `./BacktestTab`, which is where `0.0125 → '1.25'` was solved once. A second copy here would be
//    a second answer to the same question.
//
// 6. **The three read-only sections name their owner on the row.** "Refresh policy" with no file
//    named is a screen implying it could change the policy; `backend/app/config.py` with
//    `REFRESH_TTL_HOURS` beside it is a screen telling a person where to go. Same for
//    `backend/app/analysis/episodes.py` and `backend/app/data/registry.yaml`.
//
// 7. **`onGlossary` navigates, locally.** `Explain` requires the callback and the glossary page is
//    milestone 7's, so this page passes a real `navigate('/glossary#<id>')` rather than the
//    documented no-op the five tabs still carry — a link that lands on the page the entry lives on.
//    It is deliberately *not* a second reader of `window.location`: `router.ts`'s `readRoute` is the
//    app's one read of the location, so navigation goes out through the one writer (`navigate`).
//
// Three contracts this file must not break, all pinned by tests it does not own:
//
//   * **one `h2`, text `Settings`** — `Shell.test.tsx` asserts `getByRole('heading', {level: 2})`,
//     which throws on a second match. So the six sections are `h3` and the intro paragraph is one
//     text node carrying `SETTINGS_INTRO` verbatim;
//   * **no `role="alert"` on a successful load** — same file, same case. The failure node is
//     therefore conditional on `status === 'failed'` and nothing else renders an alert;
//   * **a zero-prop signature** — `PagePane` renders `<SettingsPage />`, and `noUnusedParameters`
//     plus `verbatimModuleSyntax` make an unused prop a compile error, so the scope is local state
//     rather than a `?market=` prop. That is a deviation from `settings.py`'s decision 5 — the
//     backend's spelling round-trips, this page's scope does not — and it is named here rather than
//     left to be found.
//
// The strings a reader has to trust are exported constants (`SETTINGS_HEADING`, `SETTINGS_INTRO`,
// the section headings, the owner strings and the environment-variable map), and the two rules worth
// arguing about are exported as pure functions (`changedThresholds`, `weightTotals`), so the test
// asserts the component's own words and arithmetic instead of a copy of them.

import { useCallback, useEffect, useState, type CSSProperties } from 'react'

import {
  addKey,
  // Aliased: two components below take a `markets` **prop**, and a bare `markets` import would be
  // shadowed by it — legal, but it reads as if the prop were the client function.
  markets as fetchMarkets,
  putBacktestDefaults,
  putThresholds,
  removeKey,
  resetThresholds,
  settings,
  testKey,
} from '../api/client'
import {
  DEFAULT_VIEW,
  RULE_THRESHOLD_NAMES,
  type ApiFailure,
  type BacktestAssumptionsOut,
  type BacktestDefaultsIn,
  type CrashDefaultsOut,
  type MarketRow,
  type MaskedKeyOut,
  type RefreshPolicyOut,
  type RuleThresholdName,
  type SettingsResponse,
  type ThresholdsIn,
  type ThresholdsOut,
  type ThresholdSource,
} from '../api/types'
import { Explain } from '../components/Explain'
import { EM_DASH, instant, percent, ratio } from '../format/numbers'
import type { ExplanationId } from '../glossary/model'
import { humanise, humaniseAssetClass } from '../shell/LeftRail'
import { navigate } from '../shell/router'
import {
  TERM_FIELDS,
  TERM_LABELS,
  isPercentTerm,
  termsFrom,
  type TermField,
  type Terms,
} from './BacktestTab'

/** The page's heading, spelled once: the header link and the `h2` share this label. */
export const SETTINGS_HEADING = 'Settings'

/** What the page is for, in one sentence — the `Shell.test.tsx` contract, asserted verbatim. */
export const SETTINGS_INTRO =
  'API keys, the rule thresholds and the backtest defaults you can change, and the refresh policy, crash defaults and source priority shown with the file or variable that owns each.'

/**
 * The six section headings, spelled once.
 *
 * `h3` throughout, under the page's single `h2`: `Shell.test.tsx` counts the level-2 headings on
 * `/settings` and expects exactly one, so a section headed `h2` fails a test three milestones old.
 */
export const SECTION_HEADINGS = {
  keys: 'API keys',
  thresholds: 'Rule thresholds',
  backtest: 'Backtest defaults',
  refresh: 'Refresh policy',
  crash: 'Crash defaults',
  priority: 'Source priority',
} as const

/** The three sub-headings the thresholds are grouped under, in `RULE_THRESHOLD_NAMES`' order. */
export const THRESHOLD_GROUPS = {
  inputs: 'Rule inputs',
  cuts: 'Band cuts',
  weights: 'Weights',
} as const

/**
 * The three owners of the read-only sections, as paths a person can open.
 *
 * Exported so the test asserts the component's own spelling: a section that named the wrong file
 * would be worse than one that named none, and a test comparing against a retyped copy could not
 * tell the two apart.
 */
export const REFRESH_OWNER = 'backend/app/config.py'
export const CRASH_OWNER = 'backend/app/analysis/episodes.py'
export const PRIORITY_OWNER = 'backend/app/data/registry.yaml'

/**
 * The environment variable behind each refresh knob — `app/config.py`'s own names.
 *
 * A total `Record<keyof RefreshPolicyOut, string>` rather than a partial map: a sixth knob added to
 * the wire is a compile error here until someone says which variable owns it, which is the opposite
 * of the drift a partial map would invite.
 */
export const REFRESH_ENV: Readonly<Record<keyof RefreshPolicyOut, string>> = {
  offline: 'OFFLINE',
  refresh_ttl_hours: 'REFRESH_TTL_HOURS',
  gap_tolerance_days: 'GAP_TOLERANCE_DAYS',
  extreme_move_pct: 'EXTREME_MOVE_PCT',
  source_min_interval_s: 'SOURCE_MIN_INTERVAL_S',
}

/** What each refresh knob is, in the terms its variable's docstring uses. */
export const REFRESH_LABELS: Readonly<Record<keyof RefreshPolicyOut, string>> = {
  offline: 'Offline',
  refresh_ttl_hours: 'Refresh time to live',
  gap_tolerance_days: 'Staleness tolerance',
  extreme_move_pct: 'Extreme-move threshold',
  source_min_interval_s: 'Minimum interval between requests',
}

/** Said once, in each read-only section that can print a dash. */
export const UNREPORTED_NOTE =
  'A dash means the payload did not report that value. It is unknown, not zero, and this screen will not guess it.'

/** What the weights are, in one sentence, since no glossary entry covers them (see the header). */
export const WEIGHTS_NOTE =
  'A band score is a weighted sum of the rule inputs it fired on, so a family’s weights must add up to a fixed total. The totals below are computed from the resolved values on screen rather than from a constant, so a re-weighting that breaks the sum is visible before it is refused.'

/** What the source-priority section is for, and why nothing here is a control (phase 5 D13). */
export const PRIORITY_NOTE =
  'The order each market’s sources are tried in, as the registry records it. Re-prioritising a market is an edit to the registry file with its own validation, not an action on this screen.'

/** What the crash-defaults section adds beyond the numbers: the fallback, and its reach. */
export const CRASH_NOTE =
  'The percentage definition’s default threshold per asset class, and the multiple of recent volatility the volatility definition needs. A market whose class is not listed falls back to the equity default rather than to no episode ever.'

/** What the keys section says about `used_by`, which is empty for the one keyed provider today. */
export const KEYS_NOTE =
  'A stored key is shown as a mask and is never sent back. The provider field takes the server’s own provider name: an unknown one is refused with the list of keyed sources, because this screen does not keep a second copy of that vocabulary.'

/** Said when a key test answered — including a negative answer, which is a successful test. */
export const KEY_TEST_REFUSED_HEADING = 'The provider did not accept the key'

/** Said when a key test answered `ok: true`. */
export const KEY_TEST_OK_HEADING = 'The provider accepted the key'

/** Said when a remove or a reset removed nothing, which is an answer and not an error. */
export function nothingStoredNote(scope: string): string {
  return `There was nothing stored for ${scope}, so there was nothing to remove — the request was already satisfied.`
}

/** A fraction as a percentage, and the em-dash for an absent one — never `0%`. */
function shownPercent(value: number | null, digits = 2): string {
  return percent(value, digits)
}

// --- The two change-detection rules, exported so the test states them ----------------------------

/**
 * The threshold names a person actually changed, as the body of a `PUT`.
 *
 * `null` means "nothing to send", and it is `null` rather than `{}` on purpose: an empty body is a
 * `min_length=1` 422 on the server, so "no write" must be unrepresentable as a request rather than
 * guarded at the call site.
 *
 * Three rules, each of which is a bug this function exists to prevent:
 *
 *   * a name whose edited text parses to the **resolved** value is not a change — a form that
 *     resubmitted every input would otherwise write 21 identical rows;
 *   * an empty or unparseable input is omitted, never sent as `0`, and never sent as `NaN` (which
 *     is not JSON at all);
 *   * a resolved value of `null` cannot equal any number, so typing a number into a null row *is* a
 *     change — the comparison is on values, not on strings.
 */
export function changedThresholds(
  values: Readonly<Record<RuleThresholdName, number | null>>,
  edited: Readonly<Partial<Record<RuleThresholdName, string>>>,
): ThresholdsIn['values'] | null {
  const changed: { -readonly [K in RuleThresholdName]?: number } = {}
  let count = 0
  for (const name of RULE_THRESHOLD_NAMES) {
    const text = edited[name]
    if (text === undefined) continue
    const trimmed = text.trim()
    if (trimmed === '') continue
    const value = Number(trimmed)
    if (Number.isNaN(value) || !Number.isFinite(value)) continue
    if (values[name] === value) continue
    changed[name] = value
    count += 1
  }
  return count === 0 ? null : changed
}

/**
 * The backtest terms a person changed, as the partial overlay `PUT /api/settings/backtest` takes.
 *
 * The same three rules as `changedThresholds`, with the percent boundary applied at the write: the
 * input holds `1.25` for a stored `0.0125`, so the comparison is made on the **converted** number and
 * the body carries `0.0125`. An empty field is omitted (the server's default, not the reader's zero),
 * matching `BacktestTab`'s decision 3.
 *
 * `stored` is the record the server last answered with, so the comparison is against what is held
 * rather than against what the form first showed — the same reason a threshold compares against the
 * resolved value.
 */
export function changedTerms(
  stored: BacktestAssumptionsOut,
  edited: Terms,
): BacktestDefaultsIn | null {
  const changed: { -readonly [K in TermField]?: number } = {}
  let count = 0
  for (const field of TERM_FIELDS) {
    const text = edited[field]
    const trimmed = text.trim()
    if (trimmed === '') continue
    const parsed = Number(trimmed)
    if (Number.isNaN(parsed) || !Number.isFinite(parsed)) continue
    // The one conversion, keyed on the field rather than on a flag a caller passes — the same
    // `isPercentTerm` decision `BacktestTab`'s `termValue` makes, so the two cannot disagree.
    const value = isPercentTerm(field) ? parsed / 100 : parsed
    if (stored[field] === value) continue
    changed[field] = value
    count += 1
  }
  return count === 0 ? null : changed
}

/** One threshold family's weight total, computed from the resolved values on screen. */
export interface WeightTotal {
  readonly label: string
  readonly total: number | null
  /** How many of the family's weights the payload did not report. */
  readonly missing: number
}

/** The two weight families, in `RULE_THRESHOLD_NAMES`' order: the buy engine's, then the sell's. */
export const PACE_WEIGHTS: readonly RuleThresholdName[] = [
  'pace_weight_drawdown',
  'pace_weight_slope',
  'pace_weight_volatility_ratio',
  'pace_weight_recovery',
]

export const URGENCY_WEIGHTS: readonly RuleThresholdName[] = [
  'urgency_weight_stretch',
  'urgency_weight_slope',
  'urgency_weight_crash',
]

/**
 * Each family's weight total, summed from the **resolved** values rather than from a constant.
 *
 * `WEIGHT_TOTAL = 8` is a server-side module constant and is not on the wire, so a page that printed
 * a hard-coded eight beside a stored total of seven would be showing a rule it cannot check. The
 * arithmetic here is honest and it is what makes the refusal legible: "these four total 8.00" is the
 * reader's own evidence that the *next* total of 7 is the problem.
 *
 * A family with an unreported weight has a `total` of `null` and a `missing` count, because summing
 * six of seven numbers is not a total — the dash and the sentence beside it say so.
 */
export function weightTotals(values: Readonly<Record<RuleThresholdName, number | null>>): readonly WeightTotal[] {
  return [
    { label: 'Buy-pace weights', names: PACE_WEIGHTS },
    { label: 'Sell-urgency weights', names: URGENCY_WEIGHTS },
  ].map(({ label, names }) => {
    let total = 0
    let missing = 0
    for (const name of names) {
      const value = values[name]
      if (value === null) missing += 1
      else total += value
    }
    return { label, total: missing === 0 ? total : null, missing }
  })
}

/**
 * One threshold row: the name, its resolved value and the scope that produced it.
 *
 * Exported and pure so "all 21, in this order, with these sources" is assertable without scraping 21
 * rows — the habit `recordFacts` and `statisticRows` already set.
 */
export interface ThresholdRow {
  readonly name: RuleThresholdName
  readonly label: string
  readonly text: string
  readonly source: ThresholdSource
}

/**
 * The 21 rows, in `RULE_THRESHOLD_NAMES`' order, each with a readable label.
 *
 * The label is derived from the wire name rather than kept in a second 21-entry map: the seven
 * weights and the seven cuts have no glossary entry (see the header), and a hand-written label table
 * is exactly the kind of second vocabulary that drifts when a name is renamed.
 */
export function thresholdRows(thresholds: ThresholdsOut): readonly ThresholdRow[] {
  return RULE_THRESHOLD_NAMES.map((name) => ({
    name,
    label: thresholdLabel(name),
    text: thresholds.values[name] === null ? EM_DASH : String(thresholds.values[name]),
    source: thresholds.sources[name],
  }))
}

/** `pace_cut_1` → `Buy band cut 1`; the one place a threshold name becomes words. */
export function thresholdLabel(name: RuleThresholdName): string {
  if (name.startsWith('pace_weight_')) {
    return `Buy weight: ${humanise(name.slice('pace_weight_'.length))}`
  }
  if (name.startsWith('urgency_weight_')) {
    return `Sell weight: ${humanise(name.slice('urgency_weight_'.length))}`
  }
  if (name.startsWith('pace_cut_')) return `Buy band cut ${name.slice('pace_cut_'.length)}`
  if (name.startsWith('urgency_cut_')) return `Sell band cut ${name.slice('urgency_cut_'.length)}`
  if (name.startsWith('pace_')) return `Buy input: ${humanise(name.slice('pace_'.length))}`
  if (name.startsWith('urgency_')) return `Sell input: ${humanise(name.slice('urgency_'.length))}`
  return humanise(name)
}

/**
 * The glossary entry a threshold row carries, or `null` when this build has none.
 *
 * The seven inputs map 1:1 onto `input:` ids — the six rule inputs, with `slope` shared by both
 * engines — and nothing else does: the cuts and the weights have no entry, so their rows carry a
 * prose note instead of a popover pointed at an id that does not exist.
 */
export function explainIdFor(name: RuleThresholdName): ExplanationId | null {
  if (name === 'pace_drawdown') return 'input:drawdown'
  if (name === 'pace_slope' || name === 'urgency_slope') return 'input:slope'
  if (name === 'pace_volatility_ratio') return 'input:volatility_ratio'
  if (name === 'pace_recovery') return 'input:recovery'
  if (name === 'urgency_trend_stretch') return 'input:trend_stretch'
  if (name === 'urgency_crash') return 'input:crash'
  return null
}

// --- The load state, copied from `Shell`'s rather than borrowed -----------------------------------

/**
 * The page's load state: loading, failed with the server's sentence, or ready.
 *
 * A local union and not `useView`/`useSlot`: those are keyed on a `ViewState` and a query string this
 * page has none of, so borrowing them would mean inventing a view to key on. `Shell.tsx`'s
 * `MarketsState` is the same three states for the same reason.
 */
type PageState =
  | { readonly status: 'loading' }
  | { readonly status: 'failed'; readonly message: string }
  | {
      readonly status: 'ready'
      readonly settings: SettingsResponse
      readonly markets: readonly MarketRow[]
    }

/** The scope picker's global option — the backend's own spelling of "no market" is the absence. */
export const GLOBAL_SCOPE = ''

/**
 * `GET /api/settings` scoped to one market, and the market list, as one settled pair.
 *
 * Both requests are issued together and the page waits for both: the scope picker is part of the
 * thresholds section, so rendering that section before the rows arrive would offer a picker with
 * nothing in it. Either failure fails the page with the server's own sentence, because half a
 * settings screen is worse than an honest refusal — the difference from the tabs, which keep their
 * independent slots, is that this page has no useful half.
 */
async function loadPage(market: string): Promise<PageState> {
  const [settingsResult, marketsResult] = await Promise.all([
    settings(market === GLOBAL_SCOPE ? {} : { market }),
    fetchMarkets(DEFAULT_VIEW),
  ])
  const failure: ApiFailure | null = settingsResult.ok
    ? marketsResult.ok
      ? null
      : marketsResult.error
    : settingsResult.error
  if (failure !== null || !settingsResult.ok || !marketsResult.ok) {
    return {
      status: 'failed',
      message: failure?.message ?? 'The settings could not be read.',
    }
  }
  return { status: 'ready', settings: settingsResult.data, markets: marketsResult.data.markets }
}

/**
 * One write's outcome, kept beside the page rather than inside it.
 *
 * `data` is the server's own answer where there is one; `message` is a refusal or an unexpected
 * failure, rendered verbatim; `note` is the page's own sentence for an answer that carries none
 * (a 204 remove, a `removed: 0` reset) — three different things, three different fields.
 */
interface WriteState {
  readonly data: unknown
  readonly message: string | null
  readonly note: string | null
}

const NO_WRITE: WriteState = { data: null, message: null, note: null }

/** One key test's answer, which is a success even when the provider said no. */
interface KeyTestState {
  readonly provider: string
  readonly ok: boolean
  readonly message: string
}

export function SettingsPage() {
  const [scope, setScope] = useState<string>(GLOBAL_SCOPE)
  /**
   * The last settled read, **with the scope it was made for**.
   *
   * Keeping the scope beside the payload is what makes "loading" a fact about the render rather than
   * a `setState` inside the effect: a read for the scope now selected is the state, and a read for a
   * scope that is no longer selected is simply not this render's answer. That is the same
   * derived-state rule `useView` follows for its query string, and it keeps a synchronous
   * `setState({status: 'loading'})` out of an effect — which is both a lint error and a wasted pass.
   */
  const [loaded, setLoaded] = useState<{
    readonly scope: string
    readonly state: PageState
  } | null>(null)
  const state: PageState =
    loaded !== null && loaded.scope === scope ? loaded.state : { status: 'loading' }
  /** The threshold block this screen renders: the read's, replaced only by a successful write. */
  const [thresholds, setThresholds] = useState<ThresholdsOut | null>(null)
  /** The backtest record this screen renders: the same rule, one state object replaced on success. */
  const [backtest, setBacktest] = useState<BacktestAssumptionsOut | null>(null)
  /** The masked key list: the read's, replaced by an add and by a remove. */
  const [keys, setKeys] = useState<readonly MaskedKeyOut[]>([])

  const [thresholdEdits, setThresholdEdits] = useState<Partial<Record<RuleThresholdName, string>>>({})
  const [termEdits, setTermEdits] = useState<Partial<Terms>>({})
  const [thresholdWrite, setThresholdWrite] = useState<WriteState>(NO_WRITE)
  const [termWrite, setTermWrite] = useState<WriteState>(NO_WRITE)
  const [keyWrite, setKeyWrite] = useState<WriteState>(NO_WRITE)
  const [keyTest, setKeyTest] = useState<KeyTestState | null>(null)
  const [provider, setProvider] = useState('')
  const [apiKey, setApiKey] = useState('')

  // The two reads, re-issued whenever the scope changes. Nothing else re-triggers them: every write
  // answers a re-read of its own scope, so a save does not need a second round trip behind it.
  //
  // No `setState({status: 'loading'})` here: the loading state is *derived* from `loaded.scope`
  // above, so a scope change is already a loading render before this effect runs.
  useEffect(() => {
    let ignore = false
    const requested = scope
    void loadPage(requested).then((next) => {
      // The `ignore` flag, not an `AbortController`: a superseded request may finish and its answer
      // is dropped, so a slow scope change cannot overwrite a newer one.
      if (ignore) return
      setLoaded({ scope: requested, state: next })
      if (next.status === 'ready') {
        setThresholds(next.settings.thresholds)
        setBacktest(next.settings.backtest)
        setKeys(next.settings.keys)
        // The edits are keyed to the payload they were made against: a new read means a new seed,
        // so the old edits would be diffs against numbers that are no longer on screen.
        setThresholdEdits({})
        setTermEdits({})
        setThresholdWrite(NO_WRITE)
        setTermWrite(NO_WRITE)
      }
    })
    return () => {
      ignore = true
    }
  }, [scope])

  /**
   * The one glossary callback, real rather than a no-op: it navigates to the page milestone 7 fills.
   *
   * Not a `window.location` read: `router.ts`'s `readRoute` is the app's single reader of the
   * location, and `navigate` its single writer, so the link goes out through the same path a header
   * link takes.
   */
  const onGlossary = useCallback((id: ExplanationId) => {
    navigate(`/glossary#${id}`)
  }, [])

  // Deliberately not `useMemo`: `state` is derived above and is a fresh object on a render that is
  // still loading, so a memo keyed on it would re-evaluate every time and buy nothing. Two string
  // lookups are cheaper than the dependency check.
  const scopeLabel =
    scope === GLOBAL_SCOPE
      ? 'the global scope'
      : state.status === 'ready'
        ? (state.markets.find((row) => row.id === scope)?.name ?? scope)
        : scope

  const marketNames = state.status === 'ready' ? state.markets : []

  // --- The threshold writes ---------------------------------------------------------------------

  function saveThresholds(): void {
    if (thresholds === null) return
    const body = changedThresholds(thresholds.values, thresholdEdits)
    if (body === null) {
      // Nothing changed, so nothing is sent — an empty body would be a 422, and a write of 21
      // unchanged values would be a lie about what the reader did.
      setThresholdWrite({ data: null, message: null, note: 'Nothing has changed, so nothing was sent.' })
      return
    }
    setThresholdWrite(NO_WRITE)
    void putThresholds(body, scope === GLOBAL_SCOPE ? undefined : scope).then((answer) => {
      if (!answer.ok) {
        // The refusal is the server's sentence, and the displayed thresholds are left alone: the
        // screen only ever shows what the database answered with.
        setThresholdWrite({ data: null, message: answer.error.message, note: null })
        return
      }
      setThresholds(answer.data.thresholds)
      setThresholdEdits({})
      setThresholdWrite({
        data: answer.data,
        message: null,
        note: `${String(answer.data.written)} threshold${answer.data.written === 1 ? '' : 's'} written for ${scopeLabel}.`,
      })
    })
  }

  function resetToDefaults(): void {
    setThresholdWrite(NO_WRITE)
    void resetThresholds(scope === GLOBAL_SCOPE ? undefined : scope).then((answer) => {
      if (!answer.ok) {
        setThresholdWrite({ data: null, message: answer.error.message, note: null })
        return
      }
      setThresholds(answer.data.thresholds)
      setThresholdEdits({})
      setThresholdWrite({
        data: answer.data,
        message: null,
        note:
          answer.data.removed === 0
            ? nothingStoredNote(scopeLabel)
            : `${String(answer.data.removed)} stored threshold${answer.data.removed === 1 ? '' : 's'} removed for ${scopeLabel}.`,
      })
    })
  }

  // --- The backtest write -----------------------------------------------------------------------

  function saveTerms(): void {
    if (backtest === null) return
    const seed = termsFrom(backtest)
    const body = changedTerms(backtest, { ...seed, ...termEdits })
    if (body === null) {
      setTermWrite({ data: null, message: null, note: 'Nothing has changed, so nothing was sent.' })
      return
    }
    setTermWrite(NO_WRITE)
    void putBacktestDefaults(body).then((answer) => {
      if (!answer.ok) {
        // The analysis layer's own sentence — a non-zero `tax_rate` is its refusal, not this page's.
        setTermWrite({ data: null, message: answer.error.message, note: null })
        return
      }
      setBacktest(answer.data.backtest)
      setTermEdits({})
      setTermWrite({
        data: answer.data,
        message: null,
        note: `${String(answer.data.written)} term${answer.data.written === 1 ? '' : 's'} written.`,
      })
    })
  }

  // --- The three key writes ---------------------------------------------------------------------

  function submitKey(): void {
    setKeyWrite(NO_WRITE)
    setKeyTest(null)
    void addKey({ provider: provider.trim(), api_key: apiKey }).then((answer) => {
      if (!answer.ok) {
        // An unknown provider's 404 names the keyed sources, and a short key's 422 names the
        // length — both are the server's sentences and both are rendered as they arrive. The field
        // keeps its contents so a typo can be corrected rather than retyped.
        setKeyWrite({ data: null, message: answer.error.message, note: null })
        return
      }
      // Replace-or-append **by provider**, because the provider is the primary key: a second add
      // replaces the row, and a list that appended would show two masks for one stored key.
      setKeys((previous) => {
        const next = previous.filter((entry) => entry.provider !== answer.data.provider)
        return [...next, answer.data]
      })
      // The secret is cleared on success and never kept: it is not needed again (the server has it
      // and answers a mask), and a value in state is a value that can be rendered by accident.
      setApiKey('')
      setKeyWrite({
        data: answer.data,
        message: null,
        note: `The key for ${answer.data.provider} was stored as ${answer.data.mask}.`,
      })
    })
  }

  function probeKey(providerName: string): void {
    setKeyWrite(NO_WRITE)
    setKeyTest(null)
    void testKey(providerName).then((answer) => {
      if (!answer.ok) {
        setKeyWrite({ data: null, message: answer.error.message, note: null })
        return
      }
      // `ok: false` is a **successful test with a negative answer**, so it is not a failure to
      // fetch and it must not be treated as one: the adapter's sentence is the answer.
      setKeyTest({ provider: answer.data.provider, ok: answer.data.ok, message: answer.data.message })
    })
  }

  function removeStoredKey(providerName: string): void {
    setKeyWrite(NO_WRITE)
    setKeyTest(null)
    void removeKey(providerName).then((answer) => {
      if (!answer.ok) {
        // A second remove is a 404 with the server's own sentence, deliberately not an idempotent
        // 204 — and the list is left exactly as it was, because nothing was removed.
        setKeyWrite({ data: null, message: answer.error.message, note: null })
        return
      }
      setKeys((previous) => previous.filter((entry) => entry.provider !== providerName))
      setKeyWrite({
        data: answer.data,
        message: null,
        note: `The key for ${providerName} was removed.`,
      })
    })
  }

  // --- Render -----------------------------------------------------------------------------------

  const failure = state.status === 'failed' ? state.message : null

  return (
    <section style={pageStyle}>
      <h2 style={headingStyle}>{SETTINGS_HEADING}</h2>
      <p style={introStyle}>{SETTINGS_INTRO}</p>

      {state.status === 'loading' && (
        <p role="status" style={pendingStyle}>
          Loading settings…
        </p>
      )}

      {/* The only alert this page can render, and it is conditional on a failed read: a page that
          requested nothing successfully must not raise one (`Shell.test.tsx` asserts its absence). */}
      {failure !== null && (
        <p role="alert" style={alertStyle}>
          {failure}
        </p>
      )}

      {state.status === 'ready' && (
        <>
          <KeysSection
            keys={keys}
            provider={provider}
            apiKey={apiKey}
            onProvider={setProvider}
            onApiKey={setApiKey}
            onAdd={submitKey}
            onTest={probeKey}
            onRemove={removeStoredKey}
            write={keyWrite}
            keyTest={keyTest}
            onGlossary={onGlossary}
          />

          <ThresholdsSection
            thresholds={thresholds ?? state.settings.thresholds}
            scope={scope}
            markets={marketNames}
            scopeLabel={scopeLabel}
            edits={thresholdEdits}
            onEdit={(name, text) =>
              setThresholdEdits((previous) => ({ ...previous, [name]: text }))
            }
            onScope={setScope}
            onSave={saveThresholds}
            onReset={resetToDefaults}
            write={thresholdWrite}
            onGlossary={onGlossary}
          />

          <BacktestSection
            stored={backtest ?? state.settings.backtest}
            edits={termEdits}
            onEdit={(field, text) => setTermEdits((previous) => ({ ...previous, [field]: text }))}
            onSave={saveTerms}
            write={termWrite}
            onGlossary={onGlossary}
          />

          <RefreshSection policy={state.settings.refresh} onGlossary={onGlossary} />

          <CrashSection crash={state.settings.crash_defaults} onGlossary={onGlossary} />

          <PrioritySection markets={state.markets} onGlossary={onGlossary} />
        </>
      )}
    </section>
  )
}

// --- Section 1: the keys ------------------------------------------------------------------------

interface KeysSectionProps {
  readonly keys: readonly MaskedKeyOut[]
  readonly provider: string
  readonly apiKey: string
  readonly onProvider: (value: string) => void
  readonly onApiKey: (value: string) => void
  readonly onAdd: () => void
  readonly onTest: (provider: string) => void
  readonly onRemove: (provider: string) => void
  readonly write: WriteState
  readonly keyTest: KeyTestState | null
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The keys: a masked form above a masked list, and three writes that never see a key come back.
 *
 * The provider is a **text input** rather than a select. The frontend has no mirror of
 * `KEYED_SOURCE_NAMES`, and inventing one would be a second spelling of the server's vocabulary —
 * one that goes stale the day a second keyed adapter ships. An unknown provider is a 404 that names
 * the keyed sources, which is a better answer than a picker that cannot explain itself.
 */
function KeysSection({
  keys,
  provider,
  apiKey,
  onProvider,
  onApiKey,
  onAdd,
  onTest,
  onRemove,
  write,
  keyTest,
  onGlossary,
}: KeysSectionProps) {
  return (
    <section aria-labelledby="settings-keys-heading" data-section="keys" style={blockStyle}>
      <h3 id="settings-keys-heading" style={blockHeadingStyle}>
        {SECTION_HEADINGS.keys}{' '}
        <Explain id="flag:all_sources_failed" onGlossary={onGlossary} />
      </h3>
      <p style={captionStyle}>{KEYS_NOTE}</p>

      <div style={formRowStyle}>
        <label style={labelStyle}>
          <span style={labelTextStyle}>Provider</span>
          <input
            type="text"
            value={provider}
            onChange={(event) => onProvider(event.target.value)}
            style={inputStyle}
          />
        </label>
        <label style={labelStyle}>
          <span style={labelTextStyle}>API key</span>
          <input
            // `password` so the value is not readable over a shoulder while it is being pasted.
            type="password"
            autoComplete="off"
            value={apiKey}
            onChange={(event) => onApiKey(event.target.value)}
            style={inputStyle}
          />
        </label>
        <button type="button" onClick={onAdd} style={buttonStyle}>
          Store key
        </button>
      </div>

      {write.message !== null && (
        <p role="status" style={refusalStyle}>
          {write.message}
        </p>
      )}
      {write.note !== null && (
        <p role="status" style={pendingStyle}>
          {write.note}
        </p>
      )}

      {keyTest !== null && (
        <section aria-labelledby="settings-key-test-heading" style={innerBlockStyle}>
          <h4 id="settings-key-test-heading" style={subHeadingStyle}>
            {keyTest.ok ? KEY_TEST_OK_HEADING : KEY_TEST_REFUSED_HEADING} ({keyTest.provider})
          </h4>
          {/* The adapter's own sentence, on both answers: a rejected key is a successful test. */}
          <p role="status" style={keyTest.ok ? pendingStyle : refusalStyle}>
            {keyTest.message}
          </p>
        </section>
      )}

      {keys.length === 0 ? (
        <p role="status" style={pendingStyle}>
          No provider key is stored, so every source that needs one is trying without it.
        </p>
      ) : (
        <table aria-label="Stored keys" style={tableStyle}>
          <thead>
            <tr>
              <th scope="col" style={headerCellStyle}>
                Provider
              </th>
              <th scope="col" style={headerCellStyle}>
                Key
              </th>
              <th scope="col" style={headerCellStyle}>
                Stored
              </th>
              <th scope="col" style={headerCellStyle}>
                Used by
              </th>
              <th scope="col" style={headerCellStyle}>
                Actions
              </th>
            </tr>
          </thead>
          <tbody>
            {keys.map((entry) => (
              <tr key={entry.provider} data-provider={entry.provider}>
                <th scope="row" style={rowHeaderStyle}>
                  {entry.provider}
                </th>
                {/* The mask, and nothing else: there is no field for the key and there will not
                    be one (`MaskedKeyOut`'s docstring). */}
                <td style={cellStyle}>{entry.mask}</td>
                <td style={cellStyle}>{instant(entry.added_at)}</td>
                <td style={cellStyle}>
                  {entry.used_by.length === 0
                    ? 'No registry entry names this provider yet'
                    : entry.used_by.join(', ')}
                </td>
                <td style={cellStyle}>
                  <button
                    type="button"
                    onClick={() => onTest(entry.provider)}
                    style={smallButtonStyle}
                  >
                    {`Test ${entry.provider}`}
                  </button>{' '}
                  <button
                    type="button"
                    onClick={() => onRemove(entry.provider)}
                    style={smallButtonStyle}
                  >
                    {`Remove ${entry.provider}`}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}

// --- Section 2: the 21 thresholds ---------------------------------------------------------------

interface ThresholdsSectionProps {
  readonly thresholds: ThresholdsOut
  readonly scope: string
  readonly markets: readonly MarketRow[]
  readonly scopeLabel: string
  readonly edits: Readonly<Partial<Record<RuleThresholdName, string>>>
  readonly onEdit: (name: RuleThresholdName, text: string) => void
  readonly onScope: (scope: string) => void
  readonly onSave: () => void
  readonly onReset: () => void
  readonly write: WriteState
  readonly onGlossary: (id: ExplanationId) => void
}

/** The three groups of seven, in `RULE_THRESHOLD_NAMES`' own order — derived, never re-listed. */
const THRESHOLD_GROUPS_OF: readonly {
  readonly heading: string
  readonly names: readonly RuleThresholdName[]
}[] = [
  { heading: THRESHOLD_GROUPS.inputs, names: RULE_THRESHOLD_NAMES.slice(0, 7) },
  { heading: THRESHOLD_GROUPS.cuts, names: RULE_THRESHOLD_NAMES.slice(7, 14) },
  { heading: THRESHOLD_GROUPS.weights, names: RULE_THRESHOLD_NAMES.slice(14) },
]

/**
 * The 21 rule thresholds: their resolved values, the scope each came from, and a way to change them.
 *
 * Every row shows the **resolved** value and the scope that produced it (`default`/`global`/
 * `market`), which is what makes the scope picker legible: switch to a market and the rows whose
 * badge changes are the ones that market overrides.
 *
 * The input is seeded from `String(resolvedValue)` and the edit is an overlay, exactly as
 * `BacktestTab` seeds its terms — so a write sends only what a person typed, and a row nobody
 * touched is not restated to the server.
 */
function ThresholdsSection({
  thresholds,
  scope,
  markets,
  scopeLabel,
  edits,
  onEdit,
  onScope,
  onSave,
  onReset,
  write,
  onGlossary,
}: ThresholdsSectionProps) {
  const rows = thresholdRows(thresholds)
  const totals = weightTotals(thresholds.values)

  return (
    <section aria-labelledby="settings-thresholds-heading" data-section="thresholds" style={blockStyle}>
      <h3 id="settings-thresholds-heading" style={blockHeadingStyle}>
        {SECTION_HEADINGS.thresholds}
      </h3>
      <p style={captionStyle}>
        The 21 numbers the two rules read, resolved for {scopeLabel}. A row’s badge says where its
        value came from: <strong>default</strong> is the analysis layer’s own constant,{' '}
        <strong>global</strong> is a stored installation-wide override, and <strong>market</strong>{' '}
        is an override stored for the market you have selected.
      </p>

      <div style={formRowStyle}>
        <label style={labelStyle}>
          <span style={labelTextStyle}>Scope</span>
          <select value={scope} onChange={(event) => onScope(event.target.value)} style={inputStyle}>
            <option value={GLOBAL_SCOPE}>Global — every market</option>
            {markets.map((row) => (
              <option key={row.id} value={row.id}>
                {row.name}
              </option>
            ))}
          </select>
        </label>
        <button type="button" onClick={onSave} style={buttonStyle}>
          Save thresholds
        </button>
        <button type="button" onClick={onReset} style={buttonStyle}>
          Reset to defaults
        </button>
      </div>

      {/* A refusal is the analysis layer's own sentence, rendered verbatim, and the table below is
          untouched: a refused weight total changed nothing on the server and nothing on screen. */}
      {write.message !== null && (
        <p role="status" style={refusalStyle}>
          {write.message}
        </p>
      )}
      {write.note !== null && (
        <p role="status" style={pendingStyle}>
          {write.note}
        </p>
      )}

      {THRESHOLD_GROUPS_OF.map((group) => (
        <section key={group.heading} aria-labelledby={`settings-${group.heading}-heading`} style={innerBlockStyle}>
          <h4 id={`settings-${group.heading}-heading`} style={subHeadingStyle}>
            {group.heading}
          </h4>
          {group.heading === THRESHOLD_GROUPS.weights && <p style={captionStyle}>{WEIGHTS_NOTE}</p>}
          <table aria-label={`${group.heading} thresholds`} style={tableStyle}>
            <thead>
              <tr>
                <th scope="col" style={headerCellStyle}>
                  Threshold
                </th>
                <th scope="col" style={headerCellStyle}>
                  Resolved
                </th>
                <th scope="col" style={headerCellStyle}>
                  Source
                </th>
                <th scope="col" style={headerCellStyle}>
                  New value
                </th>
                <th scope="col" style={headerCellStyle}>
                  Explanation
                </th>
              </tr>
            </thead>
            <tbody>
              {group.names.map((name) => {
                const row = rows.find((candidate) => candidate.name === name)
                if (row === undefined) return null
                const explainId = explainIdFor(name)
                return (
                  <tr key={row.name} data-threshold={row.name} data-source={row.source}>
                    <th scope="row" style={rowHeaderStyle}>
                      {row.label}
                    </th>
                    <td style={cellStyle}>{row.text}</td>
                    <td style={cellStyle}>{row.source}</td>
                    <td style={cellStyle}>
                      <label>
                        <span style={visuallyHiddenStyle}>{`New value for ${row.label}`}</span>
                        <input
                          type="number"
                          step="any"
                          // Seeded from the raw value, never from a formatter: a write must not
                          // round a number a person did not touch.
                          value={edits[name] ?? row.text}
                          onChange={(event) => onEdit(name, event.target.value)}
                          style={inputStyle}
                        />
                      </label>
                    </td>
                    <td style={cellStyle}>
                      {explainId === null ? (
                        <span style={measureNoteStyle}>This build has no entry for it.</span>
                      ) : (
                        <Explain id={explainId} onGlossary={onGlossary} />
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </section>
      ))}

      <ul style={listStyle}>
        {totals.map((total) => (
          <li key={total.label} data-weight-family={total.label}>
            {total.label} total{' '}
            {total.total === null
              ? `${EM_DASH} (${String(total.missing)} of its weights was not reported)`
              : ratio(total.total, 2)}
          </li>
        ))}
      </ul>
    </section>
  )
}

// --- Section 3: the backtest defaults -----------------------------------------------------------

interface BacktestSectionProps {
  readonly stored: BacktestAssumptionsOut
  readonly edits: Readonly<Partial<Terms>>
  readonly onEdit: (field: TermField, text: string) => void
  readonly onSave: () => void
  readonly write: WriteState
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The backtest defaults: the six terms a run starts from, and one write.
 *
 * The percent boundary is `BacktestTab`'s, imported rather than re-derived: the input holds `1.25`
 * for a stored `0.0125`, the seed comes from `termsFrom` and the body from `changedTerms`, so the
 * two screens cannot disagree about what a rate looks like.
 */
function BacktestSection({
  stored,
  edits,
  onEdit,
  onSave,
  write,
  onGlossary,
}: BacktestSectionProps) {
  const seed = termsFrom(stored)
  const terms: Terms = { ...seed, ...edits }

  return (
    <section aria-labelledby="settings-backtest-heading" data-section="backtest" style={blockStyle}>
      <h3 id="settings-backtest-heading" style={blockHeadingStyle}>
        {SECTION_HEADINGS.backtest}{' '}
        <Explain id="backtest:money_weighted_return" onGlossary={onGlossary} />
      </h3>
      <p style={captionStyle}>
        The terms the next backtest starts from — the same six the Backtest tab seeds its form with,
        stored once for the whole installation. The four rates are edited in percent and stored as
        fractions.
      </p>

      <div style={formRowStyle}>
        {TERM_FIELDS.map((field) => (
          <label key={field} style={labelStyle}>
            <span style={labelTextStyle}>{TERM_LABELS[field]}</span>
            <input
              type="number"
              step="any"
              value={terms[field]}
              onChange={(event) => onEdit(field, event.target.value)}
              style={inputStyle}
            />
          </label>
        ))}
      </div>

      <button type="button" onClick={onSave} style={buttonStyle}>
        Save backtest defaults
      </button>

      {/* The analysis layer's own sentence for a refused term, verbatim — and the six inputs above
          are untouched, because the record on screen is only ever replaced by a successful re-read. */}
      {write.message !== null && (
        <p role="status" style={refusalStyle}>
          {write.message}
        </p>
      )}
      {write.note !== null && (
        <p role="status" style={pendingStyle}>
          {write.note}
        </p>
      )}

      <p style={captionStyle}>
        {`Stored: ${TERM_FIELDS.map((field) => `${TERM_LABELS[field]} ${stored[field] === null ? EM_DASH : seed[field]}`).join(' · ')} · Fill ${stored.fill}`}
      </p>
    </section>
  )
}

// --- Section 4: refresh policy, read-only -------------------------------------------------------

interface RefreshSectionProps {
  readonly policy: RefreshPolicyOut
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The refresh policy, with the file and the variable that own each knob.
 *
 * Read-only because there is no route: `app.config.Settings` reads these from the environment at
 * import time, so the control a person actually has is the environment. Naming `config.py` and the
 * variable on every row is what turns "you cannot change this here" into "here is where it lives".
 *
 * The three rows that govern a flag carry that flag's entry: `stale` is the tolerance,
 * `extreme_move` is the threshold, and `long_gap` is the gap tolerance — each entry's own `what`
 * already names its setting, which is why the `Explain` sits on the row rather than in a footnote.
 */
function RefreshSection({ policy, onGlossary }: RefreshSectionProps) {
  const rows: readonly {
    readonly key: keyof RefreshPolicyOut
    readonly value: string
    readonly explainId: ExplanationId | null
    readonly measured: boolean
  }[] = [
    { key: 'offline', value: policy.offline ? 'on' : 'off', explainId: null, measured: true },
    {
      key: 'refresh_ttl_hours',
      value: `${ratio(policy.refresh_ttl_hours, 0)} h`,
      explainId: null,
      measured: true,
    },
    {
      key: 'gap_tolerance_days',
      value: `${ratio(policy.gap_tolerance_days, 0)} business days`,
      explainId: 'flag:stale',
      measured: true,
    },
    {
      key: 'extreme_move_pct',
      value: shownPercent(policy.extreme_move_pct === null ? null : policy.extreme_move_pct / 100, 2),
      explainId: 'flag:extreme_move',
      measured: policy.extreme_move_pct !== null,
    },
    {
      key: 'source_min_interval_s',
      value: policy.source_min_interval_s === null ? EM_DASH : `${ratio(policy.source_min_interval_s, 1)} s`,
      explainId: 'flag:long_gap',
      measured: policy.source_min_interval_s !== null,
    },
  ]

  return (
    <section aria-labelledby="settings-refresh-heading" data-section="refresh" style={blockStyle}>
      <h3 id="settings-refresh-heading" style={blockHeadingStyle}>
        {SECTION_HEADINGS.refresh}{' '}
        <Explain id="flag:stale" onGlossary={onGlossary} />
      </h3>
      <p style={captionStyle}>
        Read from the environment when the server starts, so these are shown rather than edited
        here. Each row names the file that reads it and the variable it reads.
      </p>
      <table aria-label="Refresh policy" style={tableStyle}>
        <thead>
          <tr>
            <th scope="col" style={headerCellStyle}>
              Setting
            </th>
            <th scope="col" style={headerCellStyle}>
              Value
            </th>
            <th scope="col" style={headerCellStyle}>
              Owner
            </th>
            <th scope="col" style={headerCellStyle}>
              Explanation
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key} data-setting={row.key} data-measured={row.measured ? 'yes' : 'no'}>
              <th scope="row" style={rowHeaderStyle}>
                {REFRESH_LABELS[row.key]}
              </th>
              <td style={cellStyle}>{row.measured ? row.value : EM_DASH}</td>
              <td style={cellStyle}>
                {REFRESH_OWNER} · <code>{REFRESH_ENV[row.key]}</code>
              </td>
              <td style={cellStyle}>
                {row.explainId === null ? null : (
                  <Explain id={row.explainId} onGlossary={onGlossary} />
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p style={captionStyle}>{UNREPORTED_NOTE}</p>
    </section>
  )
}

// --- Section 5: per-asset-class crash defaults, read-only ---------------------------------------

interface CrashSectionProps {
  readonly crash: CrashDefaultsOut
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * The crash defaults, per asset class, owned by `app/analysis/episodes.py`.
 *
 * The class labels go through `humaniseAssetClass` rather than a second spelling of the seven names
 * — the rail already owns that map, and two spellings of one class would let two screens disagree.
 * The dictionary is `Record<string, number | null>` on the wire, so the order is the payload's and
 * an eighth class from a later registry is printed rather than dropped.
 */
function CrashSection({ crash, onGlossary }: CrashSectionProps) {
  const entries = Object.entries(crash.thresholds)

  return (
    <section aria-labelledby="settings-crash-heading" data-section="crash" style={blockStyle}>
      <h3 id="settings-crash-heading" style={blockHeadingStyle}>
        {SECTION_HEADINGS.crash}{' '}
        <Explain id="control:crash_threshold" onGlossary={onGlossary} />
      </h3>
      <p style={captionStyle}>{CRASH_NOTE}</p>
      <table aria-label="Crash defaults" style={tableStyle}>
        <thead>
          <tr>
            <th scope="col" style={headerCellStyle}>
              Asset class
            </th>
            <th scope="col" style={headerCellStyle}>
              Percentage fall that opens an episode
            </th>
            <th scope="col" style={headerCellStyle}>
              Owner
            </th>
          </tr>
        </thead>
        <tbody>
          {entries.map(([assetClass, threshold]) => (
            <tr key={assetClass} data-asset-class={assetClass}>
              <th scope="row" style={rowHeaderStyle}>
                {humaniseAssetClass(assetClass)}
              </th>
              <td style={cellStyle}>
                {threshold === null ? EM_DASH : shownPercent(threshold, 1)}
              </td>
              <td style={cellStyle}>{CRASH_OWNER}</td>
            </tr>
          ))}
          <tr data-asset-class="volatility_k">
            <th scope="row" style={rowHeaderStyle}>
              Volatility multiple (K){' '}
              <Explain id="control:volatility_k" onGlossary={onGlossary} />
            </th>
            <td style={cellStyle}>
              {crash.volatility_k === null ? EM_DASH : `× ${ratio(crash.volatility_k, 2)}`}
            </td>
            <td style={cellStyle}>{CRASH_OWNER}</td>
          </tr>
        </tbody>
      </table>
      <p style={captionStyle}>{UNREPORTED_NOTE}</p>
    </section>
  )
}

// --- Section 6: source priority, read-only ------------------------------------------------------

interface PrioritySectionProps {
  readonly markets: readonly MarketRow[]
  readonly onGlossary: (id: ExplanationId) => void
}

/**
 * Source priority: the order each market's sources are tried in, from the registry.
 *
 * Read-only, and the note says why rather than leaving a reader to wonder: phase 5's D13 records
 * that re-prioritising is a registry edit with its own validation. The chain is printed per market
 * because it *is* per market — every committed entry happens to be `yahoo, bundled` today, and a
 * table that collapsed to a sentence would have to be rewritten the day one entry differs.
 *
 * The section's two popovers sit on the heading, **not** on the rows: the outcome a priority order
 * produces (`truncated_source`, `unverified`) is a property of the order itself rather than of one
 * market, so a "?" per row would be 21 copies of one explanation — and 21 mounted popovers for a
 * reader to tab through before reaching the next section.
 */
function PrioritySection({ markets, onGlossary }: PrioritySectionProps) {
  return (
    <section aria-labelledby="settings-priority-heading" data-section="priority" style={blockStyle}>
      <h3 id="settings-priority-heading" style={blockHeadingStyle}>
        {SECTION_HEADINGS.priority}{' '}
        <Explain id="flag:truncated_source" onGlossary={onGlossary} />
        <Explain id="flag:unverified" onGlossary={onGlossary} />
      </h3>
      <p style={captionStyle}>{PRIORITY_NOTE}</p>
      <table aria-label="Source priority" style={tableStyle}>
        <thead>
          <tr>
            <th scope="col" style={headerCellStyle}>
              Market
            </th>
            <th scope="col" style={headerCellStyle}>
              Source order
            </th>
            <th scope="col" style={headerCellStyle}>
              Owner
            </th>
          </tr>
        </thead>
        <tbody>
          {markets.map((market) => (
            <tr key={market.id} data-market={market.id}>
              <th scope="row" style={rowHeaderStyle}>
                {market.name}
              </th>
              <td style={cellStyle}>
                {market.priority.length === 0 ? EM_DASH : market.priority.join(' → ')}
              </td>
              <td style={cellStyle}>{PRIORITY_OWNER}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  )
}

// --- Styles, inline and reading the custom properties `index.css` defines -------------------------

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

const blockStyle: CSSProperties = {
  marginBlockStart: 'var(--space-5)',
  paddingBlockStart: 'var(--space-4)',
  borderBlockStart: 'var(--border-width-hairline) solid var(--color-border-hairline)',
}

const innerBlockStyle: CSSProperties = {
  marginBlockStart: 'var(--space-4)',
}

const blockHeadingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-md)',
  display: 'flex',
  alignItems: 'center',
  gap: 'var(--space-2)',
}

const subHeadingStyle: CSSProperties = {
  marginBlock: 0,
  fontSize: 'var(--font-size-sm)',
  color: 'var(--color-text-secondary)',
}

const captionStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  color: 'var(--color-text-secondary)',
  fontSize: 'var(--font-size-sm)',
}

const formRowStyle: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'flex-end',
  gap: 'var(--space-3)',
  marginBlockStart: 'var(--space-3)',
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
  background: 'var(--color-surface-raised)',
  color: 'var(--color-text-primary)',
  font: 'inherit',
  minWidth: '8rem',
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

const smallButtonStyle: CSSProperties = {
  ...buttonStyle,
  fontSize: 'var(--font-size-xs)',
}

const tableStyle: CSSProperties = {
  marginBlockStart: 'var(--space-3)',
  borderCollapse: 'collapse',
  width: '100%',
  fontSize: 'var(--font-size-sm)',
}

const headerCellStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-default)',
  textAlign: 'left',
  color: 'var(--color-text-secondary)',
  fontWeight: 'var(--font-weight-semibold)',
}

const rowHeaderStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
  textAlign: 'left',
  fontWeight: 'var(--font-weight-normal)',
}

const cellStyle: CSSProperties = {
  padding: 'var(--space-1) var(--space-2)',
  borderBlockEnd: 'var(--border-width-hairline) solid var(--color-border-hairline)',
}

const listStyle: CSSProperties = {
  margin: 'var(--space-2) 0 0',
  paddingInlineStart: 'var(--space-4)',
  fontSize: 'var(--font-size-sm)',
}

const pendingStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  color: 'var(--color-text-secondary)',
}

const refusalStyle: CSSProperties = {
  marginBlock: 'var(--space-2) 0',
  color: 'var(--color-state-warning)',
}

const alertStyle: CSSProperties = {
  marginBlock: 'var(--space-3) 0',
  color: 'var(--color-state-error)',
}

const measureNoteStyle: CSSProperties = {
  color: 'var(--color-text-muted)',
  fontSize: 'var(--font-size-xs)',
}

// A label a screen reader reads and a sighted reader does not need to: the table's column heading
// already says "New value", so repeating it per row would be five words of noise per threshold.
const visuallyHiddenStyle: CSSProperties = {
  position: 'absolute',
  width: '1px',
  height: '1px',
  overflow: 'hidden',
  clipPath: 'inset(50%)',
  whiteSpace: 'nowrap',
}
