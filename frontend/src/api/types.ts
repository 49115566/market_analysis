// The wire contract, mirrored from the backend and nothing else.
//
// Every type here has one owner on the Python side, and the comment above each block names the file
// it mirrors. The rule this module exists for is that the frontend never invents a vocabulary: the
// backend's literals are closed (`Literal[...]` in Python, a union here), every response model is
// `extra="forbid"` and `frozen=True`, and a payload field is never omitted — so a field that is not
// always measurable is `| null` here and never `?`. Reading a field that does not exist should be a
// compile error, not `undefined` at render time.
//
// Provenance of the shapes below: `app/api/schemas.py` is the model layer for every response, and
// the committed fixtures under `__fixtures__/` are recordings of those models as the offline ingest
// produced them. `client.test.ts` asserts the two agree; `backend/tests/test_frontend_view_contract.py`
// pins the one object that travels in both directions (`ViewState`).

// --- Vocabularies: `app/analysis/settings.py`, `app/sources/base.py`, `app/analysis/pace.py`,
//     `app/analysis/rules.py`, `app/analysis/backtest.py`, `app/ingest/health.py` --------------

/** How a series' values are derived: a held price, or a price with distributions reinvested. */
export type Basis = 'price' | 'total_return'

/**
 * What a series' numbers *are*.
 *
 * `yield` is a context series — a rate, not a price — and the backend refuses to analyse one as a
 * price (`NotAnalysable`, a 409). The rail renders such a row with no pace badge rather than a
 * blank one.
 */
export type Measure = 'price' | 'yield'

/** Whether a series is shown in the money of the day or adjusted for inflation. */
export type Deflation = 'nominal' | 'real'

/** Which money the numbers are expressed in: the series' own currency, or US dollars. */
export type Currency = 'native' | 'usd'

/** The y-axis scaling. Display-only: it changes no number the backend computes. */
export type Axis = 'linear' | 'log'

/** Which crash definition finds an episode. */
export type CrashKind = 'percentage' | 'volatility'

/**
 * The closed set of statistic names — 18 of them, mirroring `settings.Key`.
 *
 * A `Mapping[Key, float | None]` carries exactly one CAGR, which is why each horizon has its own
 * key rather than a parameter. Order below is the pipeline's declaration order, which is also the
 * reading order `statistics` arrives in.
 */
export type Key =
  | 'cagr'
  | 'cagr_20y'
  | 'cagr_15y'
  | 'cagr_10y'
  | 'cagr_5y'
  | 'cagr_3y'
  | 'volatility'
  | 'rolling_return_1y'
  | 'rolling_return_3y'
  | 'rolling_return_5y'
  | 'rolling_return_10y'
  | 'current_drawdown'
  | 'deepest_drawdown'
  | 'share_underwater'
  | 'longest_underwater'
  | 'all_time_high_age'
  | 'trend_deviation'
  | 'percentile'

/** The buy-pace bands, worst to best — `pace.PaceBand`. */
export type PaceBand = 'very_slow' | 'slow' | 'steady' | 'fast' | 'very_fast'

/** The sell-urgency bands, least to most urgent — `pace.UrgencyBand`. */
export type UrgencyBand = 'hold' | 'trim_slowly' | 'trim_faster' | 'sell_all'

/**
 * The six rule inputs — `pace.RuleInputName`.
 *
 * All six are declared even though one engine evaluates four and the other three: the vocabulary
 * is the module's, and a `RuleInputOut` names whichever one it carries.
 */
export type RuleInputName =
  | 'drawdown'
  | 'slope'
  | 'volatility_ratio'
  | 'recovery'
  | 'trend_stretch'
  | 'crash'

/** Which side of its threshold an input fires on — `pace.Comparison`. */
export type Comparison = 'at_least' | 'at_most'

/** The 21 tunable rule thresholds, in `rules.RuleThresholdName`'s order: inputs, cuts, weights. */
export type RuleThresholdName =
  | 'pace_drawdown'
  | 'pace_slope'
  | 'pace_volatility_ratio'
  | 'pace_recovery'
  | 'urgency_trend_stretch'
  | 'urgency_slope'
  | 'urgency_crash'
  | 'pace_cut_1'
  | 'pace_cut_2'
  | 'pace_cut_3'
  | 'pace_cut_4'
  | 'urgency_cut_1'
  | 'urgency_cut_2'
  | 'urgency_cut_3'
  | 'pace_weight_drawdown'
  | 'pace_weight_slope'
  | 'pace_weight_volatility_ratio'
  | 'pace_weight_recovery'
  | 'urgency_weight_stretch'
  | 'urgency_weight_slope'
  | 'urgency_weight_crash'

/** Where a resolved threshold's value came from — `rules.ThresholdSource`. */
export type ThresholdSource = 'default' | 'global' | 'market'

/**
 * The two plans a backtest can run — `backtest.BacktestMode`.
 *
 * Closed on purpose: a result cannot claim a third mode, and each member reads one date from the
 * request body (`start` for `contributions`, `lump_sum_date` for `lump_sum`).
 */
export type BacktestMode = 'contributions' | 'lump_sum'

/** The 13 data-quality flags — `health.FLAGS`, in plan §6.2's order. */
export type Flag =
  | 'non_positive_price'
  | 'extreme_move'
  | 'duplicate_dates'
  | 'out_of_order_dates'
  | 'long_gap'
  | 'stale'
  | 'short_history'
  | 'truncated_source'
  | 'price_only'
  | 'adjustment_changed'
  | 'yield_series'
  | 'all_sources_failed'
  | 'unverified'

// The vocabularies that have an order worth keeping, as tuples. `as const` keeps the literal types
// so a misspelt member is a compile error rather than a `string`; consumers that need a total
// `Record<Band, ...>` (milestone 4's glossary) iterate these rather than a second copy.
export const KEYS = [
  'cagr',
  'cagr_20y',
  'cagr_15y',
  'cagr_10y',
  'cagr_5y',
  'cagr_3y',
  'volatility',
  'rolling_return_1y',
  'rolling_return_3y',
  'rolling_return_5y',
  'rolling_return_10y',
  'current_drawdown',
  'deepest_drawdown',
  'share_underwater',
  'longest_underwater',
  'all_time_high_age',
  'trend_deviation',
  'percentile',
] as const satisfies readonly Key[]

export const PACE_BANDS = [
  'very_slow',
  'slow',
  'steady',
  'fast',
  'very_fast',
] as const satisfies readonly PaceBand[]

export const URGENCY_BANDS = [
  'hold',
  'trim_slowly',
  'trim_faster',
  'sell_all',
] as const satisfies readonly UrgencyBand[]

/** The four inputs the buy-pace engine evaluates, in `pace.PACE_INPUT_NAMES`' order. */
export const PACE_INPUT_NAMES = [
  'drawdown',
  'slope',
  'volatility_ratio',
  'recovery',
] as const satisfies readonly RuleInputName[]

/** The three inputs the sell-urgency engine evaluates, in `pace.URGENCY_INPUT_NAMES`' order. */
export const URGENCY_INPUT_NAMES = [
  'trend_stretch',
  'slope',
  'crash',
] as const satisfies readonly RuleInputName[]

export const RULE_THRESHOLD_NAMES = [
  'pace_drawdown',
  'pace_slope',
  'pace_volatility_ratio',
  'pace_recovery',
  'urgency_trend_stretch',
  'urgency_slope',
  'urgency_crash',
  'pace_cut_1',
  'pace_cut_2',
  'pace_cut_3',
  'pace_cut_4',
  'urgency_cut_1',
  'urgency_cut_2',
  'urgency_cut_3',
  'pace_weight_drawdown',
  'pace_weight_slope',
  'pace_weight_volatility_ratio',
  'pace_weight_recovery',
  'urgency_weight_stretch',
  'urgency_weight_slope',
  'urgency_weight_crash',
] as const satisfies readonly RuleThresholdName[]

/** The two backtest modes, in plan §6.4's order: the plan that contributes, then the one that does not. */
export const BACKTEST_MODES = ['contributions', 'lump_sum'] as const satisfies readonly BacktestMode[]

export const FLAGS = [
  'non_positive_price',
  'extreme_move',
  'duplicate_dates',
  'out_of_order_dates',
  'long_gap',
  'stale',
  'short_history',
  'truncated_source',
  'price_only',
  'adjustment_changed',
  'yield_series',
  'all_sources_failed',
  'unverified',
] as const satisfies readonly Flag[]

// --- The view: the one object that travels in both directions ----------------------------------
//
// `SeriesViewQuery` (`app/api/schemas.py`) is the query model *and* the `view` echo on every
// analysis response, so one type describes the request and the answer. The names are the query
// parameter names — no camelCase mapping, because a second spelling is a second place for the two
// to disagree.
//
// Dates are strings, not `Date`s, on purpose: the wire, `<input type="date">` and the URL all agree
// on `YYYY-MM-DD`, and a `Date` would introduce a timezone hazard at every boundary for nothing.
/** An ISO `YYYY-MM-DD` date as the wire, the URL and a date input all spell it. */
export type IsoDate = string

/**
 * The twelve analysis-layer settings, mirrored field for field from `SeriesViewQuery`.
 *
 * Every field is scalar (the Python side is `frozen=True` and hashable because it is the cache key),
 * and every field is present: `null` is "not set", never "absent". `axis` is the twelfth and is
 * display-only — it changes no number, but the chart needs it here so the URL carries it.
 */
export interface ViewState {
  readonly basis: Basis
  readonly deflation: Deflation
  readonly currency: Currency
  /** Comparison window, inclusive. `null` = the series' whole history. */
  readonly start: IsoDate | null
  readonly end: IsoDate | null
  /** The anchor a series is rebased to. `null` = absolute values. */
  readonly rebase_at: IsoDate | null
  /** Overlay window in observations. `null` = no overlay. */
  readonly moving_average: number | null
  /** Smoothing window in observations. `null` = unsmoothed. */
  readonly smooth: number | null
  readonly axis: Axis
  readonly crash: CrashKind
  /** `null` = the asset class' default threshold. */
  readonly crash_threshold: number | null
  readonly volatility_k: number
}

/**
 * `SeriesViewQuery`'s defaults, exactly, in its declaration order.
 *
 * The order is load-bearing twice: `toQuery` walks it, and `client.test.ts` compares it against
 * `__fixtures__/view_contract.json`, which `backend/tests/test_frontend_view_contract.py` pins to
 * the Python model. A changed default on either side fails a test rather than silently changing
 * every request's meaning.
 */
export const DEFAULT_VIEW: ViewState = {
  basis: 'price',
  deflation: 'nominal',
  currency: 'native',
  start: null,
  end: null,
  rebase_at: null,
  moving_average: null,
  smooth: null,
  axis: 'linear',
  crash: 'percentage',
  crash_threshold: null,
  volatility_k: 1.5,
}

/**
 * The twelve field names, derived from `DEFAULT_VIEW` rather than written again.
 *
 * Deriving them is what makes a thirteenth setting impossible to forget here: a field added to
 * `ViewState` and `DEFAULT_VIEW` is in this list on the next build, and its absence from the
 * Python side fails `test_frontend_view_contract.py` in the same breath.
 */
export const VIEW_FIELDS = Object.keys(DEFAULT_VIEW) as readonly (keyof ViewState)[]

// --- The envelope every analysis response carries: `app/api/schemas.py` ------------------------

/** Which series produced the numbers — `schemas.MetaOut` from `settings.SeriesMeta`. */
export interface MetaOut {
  readonly id: string
  readonly name: string
  readonly asset_class: string
  readonly measure: Measure
  readonly currency: string
}

/**
 * The 21 resolved rule thresholds and, per name, the scope that produced them.
 *
 * `sources` is what lets a settings screen say "0.2 (global)" without comparing anything to a
 * default. Both maps are total over `RuleThresholdName`: the backend resolves the whole set.
 */
export interface ThresholdsOut {
  readonly values: Readonly<Record<RuleThresholdName, number | null>>
  readonly sources: Readonly<Record<RuleThresholdName, ThresholdSource>>
}

/** The four things beside the payload: which series, which view, caveats, which thresholds. */
export interface AnalysisEnvelope {
  readonly meta: MetaOut
  readonly view: ViewState
  readonly warnings: readonly string[]
  /** `null` only for a payload the pipeline built without a rule read; analysis routes always have one. */
  readonly thresholds: ThresholdsOut | null
}

// --- Analysis payloads ------------------------------------------------------------------------

/**
 * `GET /api/markets/{id}/series` — the curve, under the view.
 *
 * `dates` and `values` are parallel and `dates` strictly ascending, enforced by the backend's own
 * validator. `values` is nullable because a held price with a zero in it has no log-space answer,
 * so "not measurable at this point" is a point with no value rather than a missing point.
 *
 * `source_span` is what is *stored*, measured before any window — comparing it with `dates[0]`
 * distinguishes a windowed curve from a truncated one.
 */
export interface SeriesResponse extends AnalysisEnvelope {
  readonly dates: readonly IsoDate[]
  readonly values: readonly (number | null)[]
  readonly basis: Basis
  readonly source_span: readonly [IsoDate, IsoDate]
}

/**
 * `GET /api/markets/{id}/stats` — the 18 statistics and the window they were computed over.
 *
 * `statistics` is keyed by the closed `Key` and is **total**: all 18 members are present, `null`
 * where a statistic is not measurable. That totality is the backend's (`return_statistics` builds
 * every key) and is pinned against the recorded fixture in `client.test.ts`.
 *
 * `threshold` and `volatility_k` record which crash definition fired — exactly one is set.
 * `moving_average_*` are `null` unless the view asked for an overlay.
 */
export interface StatsResponse extends AnalysisEnvelope {
  readonly statistics: Readonly<Record<Key, number | null>>
  readonly first_date: IsoDate
  readonly last_date: IsoDate
  readonly first_level: number | null
  readonly last_level: number | null
  readonly moving_average_level: number | null
  readonly moving_average_gap: number | null
  readonly threshold: number | null
  readonly volatility_k: number | null
}

/**
 * One crash episode — `schemas.EpisodeOut` from `episodes.Episode`.
 *
 * `recovery_date`/`trough_to_recovery_days` are `null` for an episode still open at the end of the
 * data, and they are `null` rather than absent so a reader can tell "not yet recovered" from "not
 * part of the payload".
 */
export interface EpisodeOut {
  readonly peak_date: IsoDate
  readonly trough_date: IsoDate
  readonly recovery_date: IsoDate | null
  readonly depth: number | null
  readonly peak_to_trough_days: number
  readonly trough_to_recovery_days: number | null
  readonly underwater_days: number
  readonly recovered: boolean
}

/** One crash definition's episode table, with the definition that produced it. */
export interface EpisodesUnderDefinition {
  readonly episodes: readonly EpisodeOut[]
  readonly threshold: number | null
  readonly volatility_k: number | null
}

/**
 * `GET /api/markets/{id}/episodes` — the episode table, oldest first.
 *
 * `alternate` is the *other* crash definition's table and is present only when the request asked
 * for `both=true`. It is a nested entry rather than a second pair of top-level fields because the
 * two tables answer different questions and mixing their thresholds would make "which definition
 * produced these rows" unanswerable.
 */
export interface EpisodesResponse extends AnalysisEnvelope {
  readonly episodes: readonly EpisodeOut[]
  readonly threshold: number | null
  readonly volatility_k: number | null
  readonly alternate: EpisodesUnderDefinition | null
}

/**
 * The highest observation, the date it was first made, and how long ago that was — `AllTimeHighOut`.
 *
 * All four are facts the Peaks & crashes tab renders: a level with no date says nothing, and an age
 * is what makes the level a statement about *now*. `date` is the **earliest** observation that
 * touched `value`, and both ages run to the last observation rather than to today (`peaks.py`'s
 * clauses 1 and 2) — the analysis layer's rule, not restated here.
 *
 * `value` is `number | null` because the wire's alias is (`FiniteFloat`), even though the analysis
 * layer cannot emit a non-finite one: the alias is what turns a `NaN` into a `null` rather than a
 * 500. **A consumer must not format `value` as a bare `number`.**
 */
export interface AllTimeHighOut {
  readonly value: number | null
  readonly date: IsoDate
  readonly age_days: number
  readonly age_sessions: number
}

/**
 * One row of the peak/trough table — `PeakTroughRowOut`, from `peaks.PeakTroughRow`.
 *
 * `window_start`/`window_end` are **observation dates from the series**, not the nominal window
 * edges, so a row click can write them into a chart's `start`/`end` and land on a bar.
 *
 * `high`/`low` are `number | null` for the same reason as `AllTimeHighOut.value`, and with the same
 * consequence: a renderer that assumes a number would print `null` as `0`.
 */
export interface PeakTroughRowOut {
  readonly window_start: IsoDate
  readonly window_end: IsoDate
  readonly high: number | null
  readonly high_date: IsoDate
  readonly low: number | null
  readonly low_date: IsoDate
}

/**
 * `GET /api/markets/{id}/peaks` — the all-time high and one row per calendar window.
 *
 * `window_years` states the width the table was scanned over, so a caption can name it without a
 * second constant kept in step on the client: the width is a server module constant, and a payload
 * that states it turns a later change into a visible one rather than a silent one.
 *
 * Both halves are computed on the **composed curve**, so a view carrying `start`/`end` reports the
 * high of that window and a view carrying `smooth` reports the table over the smoothed curve. That
 * is what makes this payload agree with the chart drawn beside it. `peak_trough` is empty — never
 * `null`, never a partial row — when the curve holds no full window.
 *
 * The backend refuses a row whose dates fall outside its own window and a row set whose
 * `window_end`s do not strictly ascend; both are pinned again here, on the recording.
 */
export interface PeaksResponse extends AnalysisEnvelope {
  readonly window_years: number
  readonly all_time_high: AllTimeHighOut
  readonly peak_trough: readonly PeakTroughRowOut[]
}

// --- Compare: `app/api/schemas.py`'s three comparison models ------------------------------------

/**
 * One market's curve for the overlay — `schemas.OverlayCurveOut`.
 *
 * Each market keeps **its own dates** (plan D6): the overlay is a picture, and an inner join of three
 * markets' calendars would draw a line through bars no single market holds. The two arrays are
 * parallel and `dates` strictly ascending, enforced by the backend's own `_check_curve` — a chart
 * handed a misaligned pair draws a lie.
 *
 * There is no `paired_count` here on purpose: the paired statistic is the matrix, and it is the one
 * that pays for the inner join.
 */
export interface OverlayCurveOut {
  readonly series_id: string
  readonly dates: readonly IsoDate[]
  readonly values: readonly (number | null)[]
}

/**
 * The pairwise Pearson matrix, its paired count and the two warning tuples — `CorrelationMatrixOut`.
 *
 * `series` is the request's ids in request order and `cells[i][j]` pairs `series[i]` with
 * `series[j]`, so a matrix is square and **exactly** symmetric: the backend refuses anything but
 * identity, not near-equality. **An unmeasurable pair is `null`, never `0`** — `0` reads as
 * "uncorrelated", which is a different and confident claim.
 *
 * `paired_count` is the number of observations **every** series shares, measured on the full overlap
 * *before* the view's window narrows which rows the statistic sees; it is the headline honesty number
 * beside the table. The two tuples name which series paid for the join (`overlap_warnings`) and
 * whether rows were dropped for a non-finite value (`incomplete_warnings`).
 */
export interface CorrelationMatrixOut {
  readonly series: readonly string[]
  readonly cells: readonly (readonly (number | null)[])[]
  readonly paired_count: number
  readonly overlap_warnings: readonly string[]
  readonly incomplete_warnings: readonly string[]
  readonly window_start: IsoDate | null
  readonly window_end: IsoDate | null
}

/**
 * One crash episode on the shared timeline: which market, and the episode itself — `TimelineEntryOut`.
 *
 * `episode` is `EpisodeOut` unchanged rather than a second flattening of the eight fields, so
 * "which alias does `depth` use" has one answer. Its dates are **that market's own** observation
 * dates: a timeline deliberately does not inner-join, so a peak on a date no other market traded is
 * still reported on that date.
 */
export interface TimelineEntryOut {
  readonly series_id: string
  readonly episode: EpisodeOut
}

/**
 * Every market's crash episodes on one axis — `CrashTimelineOut`.
 *
 * `start`/`end` are the **union** of the markets' spans clipped to the view's window, not the
 * intersection, so the S&P's 1929 is visible beside bitcoin's 2014. Both are `null` exactly when no
 * observation of any series falls inside the window, with `entries` empty — so "nothing here" is
 * distinguishable from "a one-day axis".
 *
 * `warnings` names every series whose own span does not cover the axis, which is what stops a
 * timeline mixing 1929 and 2014 from implying the short series was quietly complete. `entries`
 * ascends by `peak_date`.
 */
export interface CrashTimelineOut {
  readonly start: IsoDate | null
  readonly end: IsoDate | null
  readonly entries: readonly TimelineEntryOut[]
  readonly warnings: readonly string[]
}

/**
 * `GET /api/compare` — three markets' worth of answer in one payload (plan D1).
 *
 * **Deliberately not an `AnalysisEnvelope`**, and the next reader will otherwise try to make it one:
 * `meta`, `warnings` and `thresholds` are facts about *one* series and there are N here. `markets` is
 * the resolved request order instead, so the three payloads read against one list, and `view` is the
 * echo every analysis response carries. There is no `thresholds` because the route reads no rule
 * thresholds, and an invented all-default set would report a resolved table nothing used.
 *
 * The payload is **uncached** (§2.1, R3): the cache's key carries one series id and its invalidation
 * is per series, so a multi-series answer has no key in that shape.
 */
export interface CompareResponse {
  readonly view: ViewState
  readonly markets: readonly string[]
  readonly overlay: readonly OverlayCurveOut[]
  readonly correlation: CorrelationMatrixOut
  readonly timeline: CrashTimelineOut
}

/**
 * One rule input's "why": value, threshold, comparison, whether it fired, and its weight.
 *
 * `value` is `null` exactly when the input could not be measured at this date, which `known`
 * restates — and an unmeasured input is `fired: false`, not absent, because "unmeasurable" and
 * "normal" are different facts.
 */
export interface RuleInputOut {
  readonly name: RuleInputName
  readonly value: number | null
  readonly threshold: number | null
  readonly comparison: Comparison
  readonly fired: boolean
  readonly weight: number
  readonly known: boolean
}

/**
 * A pace *or* an urgency read — one model, because the two engines are field-for-field twins.
 *
 * `band` is the union of both band vocabularies and is `null` exactly when nothing was measurable;
 * `band_cut` is `null` both for an unmeasurable read and for the bottom band (whose cut is the
 * implicit `-inf`), and `band` is what tells those apart. Consumers narrow rather than expecting
 * two models: the twinship is load-bearing on the Python side.
 */
export interface RuleReadOut {
  readonly band: PaceBand | UrgencyBand | null
  readonly score: number | null
  readonly inputs: readonly RuleInputOut[]
  readonly band_cut: number | null
  readonly as_of: IsoDate
  readonly warnings: readonly string[]
}

/** `GET /api/markets/{id}/pace` — buy pace and sell urgency, each with its full breakdown. */
export interface PaceResponse extends AnalysisEnvelope {
  readonly pace: RuleReadOut
  readonly urgency: RuleReadOut
}

/**
 * The body of one backtest request — `rules.BacktestIn`, whose model is `extra="forbid"`.
 *
 * `mode` is required and is the only field that is; every term below is optional because pydantic
 * gives it a `BacktestAssumptions` default, so `{ mode: 'contributions', start }` is the honest
 * no-cost plan the analysis layer would run on its own rather than a second set of defaults kept in
 * step here. `?` and `| null` are not in competition: a response field is `| null` because the wire
 * always sends it and it may not be measurable, while a request field is `?` because an unstated
 * field is the server's default and `FiniteQueryFloat` is non-nullable.
 *
 * **An extra key is a 422, not a silent drop** (`extra="forbid"`), and a non-finite number is a 422
 * whose locator names the field. Both arrive through the same `refusal` parser a query parameter
 * does — with `loc` starting `"body"` rather than `"query"`, so `ApiProblem.field` is `null`.
 *
 * There is deliberately no client-side validation beyond the type: a `lump_sum` body with no
 * `lump_sum_date`, or a non-zero `tax_rate`, is the *server's* refusal and the client's job is to
 * render its sentence verbatim.
 */
export interface BacktestRequestIn {
  readonly mode: BacktestMode
  /** The contribution calendar's first month — filters months, not the response's curves. */
  readonly start?: IsoDate
  /** The single purchase date; read only when `mode` is `'lump_sum'`. */
  readonly lump_sum_date?: IsoDate
  readonly monthly_amount?: number
  readonly lump_sum_amount?: number
  readonly fee_rate?: number
  readonly slippage_rate?: number
  readonly tax_rate?: number
  readonly cash_return?: number
  readonly fill?: 'daily_close'
}

/**
 * One plan's numbers beside the baseline's — `BacktestSummaryOut`, thirteen fields.
 *
 * Twelve are nullable money amounts or fractions; `rule_moves` is the odd one out and is a
 * non-nullable **count**, which is what makes milestone 3's "6 money / 6 fraction / 1 count" unit
 * table correct. Five fields carry a `baseline_` twin — the five the rule and the baseline can
 * genuinely differ on — while `cash_value`/`invested_value` are the split of `final_value` at the
 * last observation rather than a second plan's number, so the two are not symmetrical. That split
 * is why a contributions run reporting a non-zero cash balance is budget-matching working rather
 * than a bug.
 */
export interface BacktestSummaryOut {
  readonly final_value: number | null
  readonly baseline_final_value: number | null
  readonly total_contributed: number | null
  readonly baseline_total_contributed: number | null
  readonly money_weighted_return: number | null
  readonly baseline_money_weighted_return: number | null
  readonly max_drawdown: number | null
  readonly baseline_max_drawdown: number | null
  readonly time_in_market: number | null
  readonly baseline_time_in_market: number | null
  /** A count of rule-driven trades, not a fraction: hence `number` and not `number | null`. */
  readonly rule_moves: number
  readonly cash_value: number | null
  readonly invested_value: number | null
}

/**
 * `POST /api/markets/{id}/backtest` — one backtest's terms, its two curves and the comparison.
 *
 * The view rides the query string even though the request is a `POST`, because the route takes the
 * view as a `Query()` model; the body is `BacktestRequestIn` and is never echoed back.
 *
 * `in_sample` is a **non-nullable** `boolean` and always `true`: a backtest reads the rule off the
 * history it then measures, and a field that could be `null` or missing would let a client drop the
 * label the analysis layer calls non-negotiable. The caveat is also first in `warnings`, as text.
 *
 * `dates`, `rule_values` and `baseline_values` are three parallel arrays over one axis and `dates`
 * is strictly ascending — enforced by the backend's `_check_curves` on the wire, unexpressible in
 * the type, and a stated invariant the tests pin on the recording. `null` in a value array is a
 * point with no measurable value, not a missing point.
 */
export interface BacktestResponse extends AnalysisEnvelope {
  readonly mode: BacktestMode
  readonly in_sample: boolean
  readonly assumptions: BacktestAssumptionsOut
  readonly summary: BacktestSummaryOut
  readonly dates: readonly IsoDate[]
  readonly rule_values: readonly (number | null)[]
  readonly baseline_values: readonly (number | null)[]
}

// --- The rail: `schemas.MarketRow`, `SeriesHealthRow`, `MarketsResponse` -----------------------

/**
 * One series' stored health — `schemas.SeriesHealthRow`, whose keys are `HealthRow.as_dict()`'s.
 *
 * The nulls are the point: a series that never landed is a row of `null`s rather than a row that
 * vanished, so "not ingested" is visible as a state.
 */
export interface SeriesHealthRow {
  readonly slug: string
  readonly name: string
  readonly source: string | null
  readonly rows: number | null
  readonly first: IsoDate | null
  readonly last: IsoDate | null
  readonly gap_count: number | null
  readonly worst_gap_days: number | null
  readonly basis: string | null
  readonly measure: string
  readonly currency: string
  /** A recording timestamp inside the database, not a property of the data. */
  readonly last_refresh_at: string | null
  readonly last_refresh_status: string | null
  readonly flags: readonly string[]
}

/**
 * The rail's small buy-pace badge — band, score and the date it was read at.
 *
 * An unmeasurable read is `band: null` with a `score` of `null`; a series the backend refuses to
 * analyse at all (`measure: 'yield'`) has no badge, which `MarketRow.badge`'s `null` expresses.
 */
export interface PaceBadge {
  readonly band: PaceBand | null
  readonly score: number | null
  readonly as_of: IsoDate | null
}

/**
 * One market as the rail lists it: registry metadata first, storage second.
 *
 * The registry half exists whether or not a bar was ever stored, which is what makes the route
 * answerable before the first ingest. `flags` sits at the top level as well as inside `health`
 * because the flags are the only record of a failed attempt for a series with no health row.
 */
export interface MarketRow {
  readonly id: string
  readonly name: string
  readonly asset_class: string
  readonly measure: Measure
  readonly currency: string
  readonly note: string
  readonly min_years: number | null
  readonly is_context: boolean
  readonly priority: readonly string[]
  readonly basis_hint: Basis | null
  readonly health: SeriesHealthRow | null
  readonly flags: readonly string[]
  readonly badge: PaceBadge | null
}

/**
 * `GET /api/markets` — every registry entry, in registry order.
 *
 * A list rather than a map keyed by id: registry order is the reading order the curated file fixes,
 * and a JSON object would lose it.
 */
export interface MarketsResponse {
  readonly markets: readonly MarketRow[]
}

// --- Process health: `schemas.HealthResponse`, whose rows are the rail's `SeriesHealthRow` ------

/**
 * `GET /api/health` — what the process knows about itself and about the data it holds.
 *
 * **`status` stays `string`.** The backend declares `status: str = "ok"`, not a `Literal`, because
 * that field is this route's oldest contract and everything beside it is additive; a union invented
 * here would be a closed vocabulary the wire does not have, which is the one rule this module's
 * header forbids.
 *
 * Three fields carry a verdict the frontend must **render rather than recompute**:
 *
 * - `as_of` is the newest `last` across the joined rows — the newest bar any stored series holds,
 *   and `null` when nothing has landed.
 * - `stale`/`stale_series` are read off each row's stored `stale` flag (`app/api/health.py`'s
 *   docstring says why: ingest already decided it against its own clock). So a caller must not
 *   measure "how many days old is `as_of`" against `Date.now()` — that would be a second
 *   implementation of a rule the ingest layer owns, and against the committed bundle it would
 *   disagree with the server on every render.
 * - `unlanded_series` counts rows whose `source` is `null`, i.e. series that never landed. That is
 *   not the same as `rows === 0`, and `collect_health`'s left join is what keeps such a series a
 *   row of `null`s rather than an absence.
 *
 * `refresh_in_progress` is the one field answered by a live object (`runner.active()`), not by the
 * database: "a run is happening right now" is a fact about this process that nothing in SQLite
 * records truthfully while it is happening.
 */
export interface HealthResponse {
  readonly status: string
  readonly as_of: IsoDate | null
  readonly stale: boolean
  readonly offline: boolean
  readonly stale_series: number
  readonly unlanded_series: number
  readonly refresh_in_progress: boolean
  readonly series: readonly SeriesHealthRow[]
}

/**
 * The body of one add-market request — `schemas.MarketIn`, deliberately unvalidated here.
 *
 * **Every value rule is the registry's.** `app.ingest.registry.entry_problems` decides whether an
 * entry is usable, so a market typed into the add form and one hand-edited into `registry.yaml`
 * cannot disagree about what is legal. The fields are therefore the widest JSON types — `string`
 * rather than a closed literal for `measure`/`asset_class`, `Record<string, string>` for `symbols` —
 * so one submission reports **every** defect at once instead of stopping at the first field a
 * narrower type would reject. A refusal is a 422 whose `detail` lists each problem with
 * `type: 'value_error.entry'` and `loc: ['body', <field>]`.
 *
 * Two asymmetries worth stating rather than discovering:
 *
 * - `symbols` is **required** because `MarketIn` requires it: it is the mapping from source name to
 *   that source's ticker, and an entry with no symbol can never be fetched.
 * - `min_years` accepts an explicit `null`, and that is the *only* way to reach the registry's
 *   "a non-crypto entry without `min_years`" refusal, because the model defaults it to 15. `crypto`
 *   is the asset class that may legitimately leave it null. The `?` and the `| null` are both
 *   needed: omitted means the server's 15, and `null` means "none" — two different submissions.
 *
 * `note` is required: it is a registry `REQUIRED_KEYS` member, and "the note must not repeat the
 * name" needs a note to exist.
 */
export interface MarketIn {
  readonly id: string
  readonly name: string
  readonly asset_class: string
  readonly measure?: string
  readonly currency: string
  readonly symbols: Readonly<Record<string, string>>
  readonly note: string
  readonly basis_hint?: string | null
  /** `undefined` omits it (the server's 15); `null` is the refusal-reachable explicit absence. */
  readonly min_years?: number | null
  readonly priority?: readonly string[]
}

/**
 * `POST /api/markets` — the new rail row, and the refresh run the fetch was handed to.
 *
 * `market` is a whole `MarketRow`, byte-identical to one element of `GET /api/markets`, so a caller
 * can drop it straight into the rail it already has rather than map a second row shape. Its
 * `health` is `null` by construction: nothing has been fetched when the 201 is written. `run_id` and
 * `status` are `POST /api/refresh`'s two fields, so the caller polls `GET /api/refresh/{run_id}`
 * with a value it was handed rather than one it guessed.
 */
export interface MarketAddedOut {
  readonly market: MarketRow
  readonly run_id: number
  readonly status: string
}

/** `GET /api/settings/keys` — the masked key list, and nothing unmasked (`schemas.KeysResponse`). */
export interface KeysResponse {
  readonly keys: readonly MaskedKeyOut[]
}

// --- Settings: `schemas.SettingsResponse` and its four blocks ----------------------------------

/** The refresh knobs a person may tune — never where the process listens or where the file is. */
export interface RefreshPolicyOut {
  readonly offline: boolean
  readonly refresh_ttl_hours: number
  readonly gap_tolerance_days: number
  readonly extreme_move_pct: number | null
  readonly source_min_interval_s: number | null
}

/** The per-asset-class crash defaults and the volatility multiplier, keyed by asset class. */
export interface CrashDefaultsOut {
  readonly thresholds: Readonly<Record<string, number | null>>
  readonly volatility_k: number | null
}

/**
 * The terms a backtest ran on, mirrored from `BacktestAssumptions`.
 *
 * Every default is the honest one — no fee, no slippage, cash at 0 %, no tax — and the echoed block
 * is what lets a reader see that rather than infer it.
 *
 * **One model, two payloads**: the backend uses `schemas.BacktestAssumptionsOut` for both
 * `SettingsResponse.backtest` (the defaults) and `BacktestResponse.assumptions` (the terms this run
 * used), so this type is imported by the backtest payload rather than declared again beside it.
 */
export interface BacktestAssumptionsOut {
  readonly monthly_amount: number | null
  readonly lump_sum_amount: number | null
  readonly fee_rate: number | null
  readonly slippage_rate: number | null
  readonly tax_rate: number | null
  readonly cash_return: number | null
  readonly fill: 'daily_close'
}

/**
 * A stored provider key as it may be *shown*: a provider, a mask and its provenance.
 *
 * There is no field for the key and there will not be one — the mask is what the wire carries.
 */
export interface MaskedKeyOut {
  readonly provider: string
  readonly mask: string
  readonly added_at: string
  readonly used_by: readonly string[]
}

/** `GET /api/settings` — policy, crash defaults, backtest terms, resolved thresholds, masked keys. */
export interface SettingsResponse {
  readonly refresh: RefreshPolicyOut
  readonly crash_defaults: CrashDefaultsOut
  readonly backtest: BacktestAssumptionsOut
  readonly thresholds: ThresholdsOut
  readonly keys: readonly MaskedKeyOut[]
}

// --- The settings writes: `app/api/settings.py` and `app/api/keys.py`'s `KeyIn` ----------------

/**
 * The body of one threshold write — `settings.ThresholdsIn`, whose model is `extra="forbid"`.
 *
 * A **partial** set: a name that is absent is left alone, so a screen sends only what a person
 * changed. The values are `number` and not `number | null`: the server's alias is a finite float, so
 * a `null` here is a 422 rather than "clear this override" — resetting is
 * `resetThresholds`' job, not a write's.
 *
 * **`{}` is a 422, not a no-op.** `min_length=1` on the server refuses an empty body, because an
 * empty write is a form that lost its values rather than a request to change nothing. The client
 * must not "helpfully" send `{}`; it must not coerce a form's text into a number either, because a
 * string is a 422 and the caller (a screen) is where the parse belongs.
 */
export interface ThresholdsIn {
  readonly values: Readonly<Partial<Record<RuleThresholdName, number>>>
}

/**
 * `PUT /api/settings/thresholds` — which scope was written, how many rows, and the state left.
 *
 * `thresholds` is the **re-read** resolved set rather than the candidate that was validated, so a
 * screen rendering it shows what the database holds; that is why a write does not need a second
 * `GET` to find out whether the edit is the one in force. `market` is `null` for a global write.
 */
export interface ThresholdsWrittenOut {
  readonly market: string | null
  readonly written: number
  readonly thresholds: ThresholdsOut
}

/**
 * `POST /api/settings/thresholds/reset` — which scope was cleared, how many rows went, and the state.
 *
 * `removed: 0` with a 200 is a real answer (nothing was stored, so the request was already
 * satisfied). With no market every row goes and every threshold reads source `default`; with a
 * market only that market's rows go, so it falls back to the **global** values.
 */
export interface ThresholdsResetOut {
  readonly market: string | null
  readonly removed: number
  readonly thresholds: ThresholdsOut
}

/**
 * The body of one backtest-defaults write — `settings.BacktestDefaultsIn` (`extra="forbid"`).
 *
 * A partial overlay, the same convention `ThresholdsIn` has: an absent term is left alone, and a
 * present one is applied over what is stored. **Every field is non-nullable, and the server refuses
 * an explicit `null`** — `{"fee_rate": null}` and `{}` are different questions, and a term has no
 * null value to clear it to. So the type makes `null` unrepresentable rather than letting a screen
 * write a body the server will refuse; the `?` is "unstated", never "cleared".
 *
 * `{}` is a 422 as well, on the same reasoning as a thresholds write.
 */
export interface BacktestDefaultsIn {
  readonly monthly_amount?: number
  readonly lump_sum_amount?: number
  readonly fee_rate?: number
  readonly slippage_rate?: number
  readonly tax_rate?: number
  readonly cash_return?: number
  readonly fill?: 'daily_close'
}

/**
 * `PUT /api/settings/backtest` — how many terms the body named, and the record it left stored.
 *
 * `backtest` is the **re-read** record, not the body echoed back: a screen rendering it shows the
 * terms the next run would start from. `written` is the count the body carried, so a one-term
 * overlay answers `written: 1` with the other six terms as they already were — terms rather than
 * rows, because the whole set is one stored row.
 */
export interface BacktestDefaultsOut {
  readonly written: number
  readonly backtest: BacktestAssumptionsOut
}

/**
 * The body of a key write — `app.api.keys.KeyIn`, the one request model with a secret in it.
 *
 * The key travels in a JSON **body only, never a query parameter**: `uvicorn`'s access log carries
 * the request line, so a `?api_key=…` route would write the key into the log with no logging
 * configuration involved. `extra="forbid"` on the server means a misspelt field is a 422 rather than
 * a silently dropped credential.
 *
 * The value is a plain `string`: the length and control-character rules are `keystore.validate_key`'s,
 * so the API refuses exactly what a CLI would, in the app's own 422 shape.
 */
export interface KeyIn {
  readonly provider: string
  readonly api_key: string
}

/**
 * `POST /api/settings/keys/{provider}/test` — whether the provider accepted the stored key.
 *
 * A rejected key is a **successful test with a negative answer** (`ok: false` plus the adapter's own
 * sentence), not a 4xx: a screen has to tell "your key is wrong" from "this route does not exist".
 * A provider with no stored key is a 404 instead, because there is no credential to ask about.
 */
export interface KeyTestOut {
  readonly provider: string
  readonly ok: boolean
  readonly message: string
}

// --- The refresh trigger: `app/api/refresh.py` -------------------------------------------------
//
// These models live in the router module rather than in `schemas.py`, which is why this block
// mirrors `refresh.py` and names that file rather than the schema layer.

/**
 * The body of a refresh request — `refresh.RefreshIn` (`extra="forbid"`).
 *
 * A body is **required by the route**: `start_refresh` declares `body: RefreshIn` with no default, so
 * a bodyless `POST` is FastAPI's own 422. `client.ts`'s `refresh()` therefore defaults the body to
 * `{}`, which is the honest "refresh everything with the process' settings" call.
 *
 * `only` names one series; `full` ignores the TTL and the stored last date; `force` ignores the TTL
 * alone; `offline` collapses the source priority to the bundled dataset; `max_seconds` is the run's
 * budget, checked between series.
 */
export interface RefreshRequestIn {
  readonly full?: boolean
  readonly force?: boolean
  readonly only?: string
  readonly offline?: boolean
  readonly max_seconds?: number
}

/** `POST /api/refresh` — the run's id and the status it is in, answered with a 202. */
export interface RefreshStartedOut {
  readonly run_id: number
  readonly status: string
}

/**
 * One series as the process watched it — `refresh.RefreshSeriesRowOut`.
 *
 * `kind` is the terminal event's kind (`series_done` or `series_failed`) rather than an enum, because
 * the row is derived from the run's event stream and the stream is what names it. `skipped` is the
 * TTL's answer and is only meaningful on a `done` row: a skipped series fetched nothing and its
 * `message` says why.
 */
export interface RefreshSeriesRowOut {
  readonly slug: string
  readonly kind: string
  readonly source: string | null
  readonly rows: number
  readonly flags: readonly string[]
  readonly skipped: boolean
  readonly message: string
}

/**
 * `GET /api/refresh/{run_id}` — a run's counts, its per-series rows, and its summary when one exists.
 *
 * `status` spells `running` for a live run *and* for a row that was never closed, which is honest:
 * from a snapshot's point of view they are the same state. `total`/`ok`/`failed` are the counts as
 * the events so far report them, so a live run's numbers grow.
 *
 * **`summary` is deliberately untyped.** On the wire it is `dict[str, object] | null`:
 * `RefreshSummary.as_dict()` has a known shape today, but the schema does not promise it, and
 * inventing an interface here would be a second vocabulary the backend would not enforce — a dict
 * that gained a key would make this type quietly wrong rather than visibly incomplete. A consumer
 * that needs a field reads it from `unknown` and says so.
 */
export interface RefreshSnapshotOut {
  readonly run_id: number
  readonly status: string
  readonly mode: string
  readonly started_at: string
  readonly finished_at: string | null
  readonly note: string | null
  readonly total: number
  readonly ok: number
  readonly failed: number
  readonly skipped: number | null
  readonly seeded: number | null
  readonly series: readonly RefreshSeriesRowOut[]
  readonly summary: Readonly<Record<string, unknown>> | null
}

// --- Failures: `app/main.py`'s handlers and `app/api/settings.py`'s three 409s -----------------

/**
 * One field-level problem inside a 422.
 *
 * `field` is the offending *view parameter* when the locator names one (`["query", "basis"]`), so
 * the control bar can highlight the picker a person just moved. It is `null` for a problem that is
 * not about a named query parameter.
 */
export interface ApiProblem {
  readonly type: string
  readonly loc: readonly (string | number)[]
  readonly msg: string
  readonly field: string | null
}

/**
 * A refusal the API answered with, in one of three shapes.
 *
 * - `refusal` — a 404/409/422. `message` is the server's own sentence, verbatim, because that
 *   sentence is the thing worth rendering: the 409 for `tnx` and the 409 for an inverted range are
 *   different refusals and their text says which. `problems` is empty for the string form.
 * - `network` — the request never reached the API.
 * - `unexpected` — any other status, or a 2xx whose body was not JSON. A bug on one side or the
 *   other; the shell shows it rather than pretending.
 */
export type ApiFailure =
  | {
      readonly kind: 'refusal'
      readonly status: 404 | 409 | 422
      readonly message: string
      readonly problems: readonly ApiProblem[]
    }
  | { readonly kind: 'network'; readonly message: string }
  | { readonly kind: 'unexpected'; readonly status: number; readonly message: string }

/**
 * What every client function resolves to.
 *
 * Nothing here throws into React: a caller branches on `ok`, so a loading screen and an error
 * screen are two render paths rather than a `try`/`catch` around a component.
 */
export type ApiResult<T> =
  | { readonly ok: true; readonly data: T }
  | { readonly ok: false; readonly error: ApiFailure }
