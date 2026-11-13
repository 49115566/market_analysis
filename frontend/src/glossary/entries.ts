// The words: one plain-language explanation for every statistic, flag, band, rule input and
// control the frontend can show.
//
// `model.ts` owns the shape — three required prose sections, a total `Record` per family, the
// namespaced ids. This module owns only the content, one family per commented block, in each
// vocabulary's own declaration order, so an entry is where a reader looks for it.
//
// Two rules, applied to every entry and checked in `model.test.ts`:
//
// * **`what` names the surprising convention.** Anything whose unit or window is not what its name
//   suggests says so: CAGR over *calendar* days, "current" meaning the last observation and not
//   today, `percentile` being a rank rather than a level, underwater time counted in calendar days.
//   These are the facts a plausible-sounding sentence gets wrong, and the facts were read out of the
//   backend (`metrics.py`, `episodes.py`, `peaks.py`, `pace.py`, `adjust.py`, `health.py`, `cli.py`)
//   rather than inferred from the names.
// * **`caveat` says what the number cannot tell you, and the framing sentences are imported, never
//   retyped.** `FRAMING.NOT_ADVICE` closes every band and every rule input — the fifteen entries
//   that read as verdicts — and `FRAMING.IN_SAMPLE` accompanies the nine bands, whose cuts and
//   weights were tuned on the same history they are then applied to. Nothing else carries either
//   sentence, so they stay a claim rather than boilerplate.
//
// Why `GLOSSARY` is assembled here and not in `model.ts`: `entries.ts` already imports from
// `model.ts` (the types and the framing constants), so building the map there would make the two
// modules import each other. The direction of that dependency is worth keeping one-way — the model
// knows nothing about the words — so the assembly lives in the content module and calls the model's
// builder.

import { STATISTICS } from '../format/statistics'
import { BACKTEST_SUMMARY } from '../format/backtest'
import {
  FRAMING,
  buildGlossary,
  type BacktestExplanations,
  type ControlExplanations,
  type Explanation,
  type ExplanationId,
  type FlagExplanations,
  type PaceBandExplanations,
  type RuleInputExplanations,
  type StatisticExplanations,
  type UrgencyBandExplanations,
} from './model'

// --- The 18 statistics ---------------------------------------------------------------------------
//
// Titles are `STATISTICS[key].label`, written out and pinned by a test rather than derived: the
// label is the accessible name of the "?" button and of the popover's heading, so a silent rename
// here would rename a control for a screen reader. A test that fails with both strings visible is a
// better signal than a derivation that keeps the two in step without anyone deciding it was right.

export const STATISTIC_EXPLANATIONS: StatisticExplanations = {
  cagr: {
    title: STATISTICS.cagr.label,
    what: 'The one constant yearly growth rate that would take the first observation of the series to the last one. It is geometric — compounded, not averaged — measured over calendar days (365.25 to the year), and printed as a percentage.',
    highLow:
      'A high rate says the series compounded quickly across the whole span, and a negative one says it ended below where it began. It says nothing about the path: a series that halved and then tripled can show the same rate as one that rose steadily.',
    caveat:
      'It is two observations — the first and the last — with everything between them discarded. A span shorter than a year is annualised by definition, so a good three months can read as an enormous yearly rate. It describes the window it was computed over, never the future.',
    seeAlso: ['stat:cagr_10y', 'stat:rolling_return_10y'],
  },
  cagr_20y: {
    title: STATISTICS.cagr_20y.label,
    what: 'The same geometric, calendar-day compound annual growth rate, measured over the trailing 20 years ending at the last observation rather than over the whole series.',
    highLow:
      'A high rate says the last twenty years compounded quickly; a negative or modest one says they did not. Comparing it with the full-history CAGR is the point: the two disagree exactly when the distant past was different from the recent past.',
    caveat:
      'The window is twenty calendar years back from the last observation, not from today, and it is empty when the history holds fewer than twenty years — in which case the statistic is not measurable and prints as a dash rather than zero. As with any CAGR it is two points.',
    seeAlso: ['stat:cagr'],
  },
  cagr_15y: {
    title: STATISTICS.cagr_15y.label,
    what: 'The geometric, calendar-day compound annual growth rate over the trailing 15-year window ending at the last observation.',
    highLow:
      'A higher rate means faster compounding across those fifteen years; a lower one means slower, and a negative one means the window closed below where it opened. Comparing the horizons shows when the pace of growth changed.',
    caveat:
      'It is not measurable on a history shorter than fifteen years, and it moves with the last observation rather than with today. Like every CAGR it reads only the two endpoints of its window, so a crash inside the window leaves no trace in the number itself.',
    seeAlso: ['stat:cagr'],
  },
  cagr_10y: {
    title: STATISTICS.cagr_10y.label,
    what: 'The geometric, calendar-day compound annual growth rate over the trailing ten-year window ending at the last observation.',
    highLow:
      'A high rate says the decade compounded quickly and a negative one says it ended lower than it started. It is the horizon most often compared against a long-run average, which is exactly where the in-sample reading of that comparison belongs.',
    caveat:
      'Ten years is a chosen horizon, not a natural unit, and the number moves whenever the last observation moves. A history shorter than ten years makes it unmeasurable, and the two endpoints still carry all of the information.',
    seeAlso: ['stat:cagr', 'stat:rolling_return_10y'],
  },
  cagr_5y: {
    title: STATISTICS.cagr_5y.label,
    what: 'The geometric, calendar-day compound annual growth rate over the trailing five-year window ending at the last observation.',
    highLow:
      'A high rate says the last five years compounded quickly; a negative one says the window closed below where it opened. Over five years a single crash or recovery dominates the two endpoints, which is what makes the shorter horizons so much noisier than the long ones.',
    caveat:
      'Short horizons exaggerate: a recovery off a trough produces a spectacular five-year CAGR that says more about the trough than about the years since. It is also a statement about two observations and about the past, and the window ends at the last observation rather than today.',
    seeAlso: ['stat:cagr'],
  },
  cagr_3y: {
    title: STATISTICS.cagr_3y.label,
    what: 'The geometric, calendar-day compound annual growth rate over the trailing three-year window ending at the last observation.',
    highLow:
      'A high rate says the last three years compounded quickly and a negative one says they lost ground. At this length the number is mostly a description of where the endpoints fell in the cycle.',
    caveat:
      'Three years is short enough that the annualisation magnifies the endpoints: a sharp fall and a sharp recovery can each produce a rate that no longer describes the intervening period at all. It is a past measurement over a chosen window, not a forecast.',
    seeAlso: ['stat:cagr'],
  },
  volatility: {
    title: STATISTICS.volatility.label,
    what: 'The standard deviation of daily logarithmic returns over the trailing 252 sessions, multiplied by the square root of 252 to express it as an annual rate. It is a percentage, and it is a measure of dispersion, not of direction.',
    highLow:
      'A high value means the series moved a lot day to day across the past year; a low one means it moved little. Neither says which way it moved, and a rising market and a falling one can carry the same volatility.',
    caveat:
      'It is measured over the trailing 252 sessions of this series own sampling, so it is unmeasurable during the first year of a history and it lags a change in regime. It is not a risk score, not a probability of loss, and not the yardstick any crash episode used unless the volatility definition is selected.',
    seeAlso: ['control:volatility_k', 'input:volatility_ratio'],
  },
  rolling_return_1y: {
    title: STATISTICS.rolling_return_1y.label,
    what: 'The simple return over the trailing one-year calendar window ending at the last observation: the last value divided by the value one year earlier, minus one, printed as a percentage. Unlike CAGR it is not annualised, because its window already is a year.',
    highLow:
      'A high value says the series is up a lot over twelve months and a negative one says it is down. Read beside the longer horizons it shows whether a recent move is a blip or part of a trend.',
    caveat:
      'It is a statement about two observations a year apart, so it is silent about the path between them and about everything before the window. The window ends at the last observation, not today, and it is unmeasurable on a history shorter than a year.',
    seeAlso: ['stat:cagr_5y'],
  },
  rolling_return_3y: {
    title: STATISTICS.rolling_return_3y.label,
    what: 'The simple, unannualised return over the trailing three-year calendar window ending at the last observation — the last value against the value three years earlier.',
    highLow:
      'A high value says three years have been strongly positive; a negative one says they have not. Because it is a total rather than an annual rate, it is comparable to the cash return over the same period only after dividing by three.',
    caveat:
      'Only its endpoints are read: a round trip that fell and fully recovered over the window still shows a small number. The window is calendar-based and ends at the last observation, and a history shorter than three years makes it a dash rather than a zero.',
    seeAlso: ['stat:rolling_return_1y', 'stat:cagr_3y'],
  },
  rolling_return_5y: {
    title: STATISTICS.rolling_return_5y.label,
    what: 'The simple, unannualised return over the trailing five-year calendar window ending at the last observation.',
    highLow:
      'A high value means five years of gains in total; a negative one means five years of losses. It is the horizon a patient holder tends to quote, which is precisely why its endpoints deserve scepticism.',
    caveat:
      'It describes the two endpoints five years apart rather than the experience of holding through them, and an unlucky or lucky endpoint can dominate the whole number. It is a past total return, not an expected one, and the window may include years that the displayed curve has been zoomed away from.',
    seeAlso: ['stat:cagr_5y'],
  },
  rolling_return_10y: {
    title: STATISTICS.rolling_return_10y.label,
    what: 'The simple, unannualised return over the trailing ten-year calendar window ending at the last observation.',
    highLow:
      'A high value says a decade has been strong in total; a low or negative one says it has not. Because the window is long, it is less sensitive to a single endpoint than the shorter rolling returns, but it is not immune.',
    caveat:
      'It is unmeasurable on a history shorter than ten years, and it says nothing about the sequence of returns inside the window — which is what an investor actually lives through. It describes this past decade, not the next one.',
    seeAlso: ['stat:cagr_10y'],
  },
  current_drawdown: {
    title: STATISTICS.current_drawdown.label,
    what: 'How far the last observation sits below the highest value reached earlier in the series, as a fraction of that high. It is zero or negative and is printed as a percentage, so minus five percent means five percent below the peak.',
    highLow:
      'A value near zero says the series is at or close to its earlier high; a deeply negative one says it is far below. There is no high-is-good reading to invert: the best this number can be is zero.',
    caveat:
      'Current means at the last observation, not today, so a series that ends five years ago reports the drawdown it ended at rather than a stale one dressed up as now. It is measured against the running peak of the window it was computed over, and it says nothing about how long the fall took or whether it has ended.',
    seeAlso: ['stat:deepest_drawdown', 'input:drawdown'],
  },
  deepest_drawdown: {
    title: STATISTICS.deepest_drawdown.label,
    what: 'The lowest point of the drawdown curve over the whole history — the worst peak-to-trough fall the series ever suffered, as a percentage of its peak. It is exactly zero for a series that never fell below an earlier high.',
    highLow:
      'A deeply negative value says the series once lost a large share of its value; zero says it never did. Whatever the number, it is a floor rather than a description: nothing here reports how often the series fell or how long it took to recover.',
    caveat:
      'It is one episode out of many, selected for being the worst, so it flatters nothing and summarises nothing. It does not say whether that fall has been recovered, and it says nothing about the depth of the falls that were not the deepest.',
    seeAlso: ['stat:current_drawdown'],
  },
  share_underwater: {
    title: STATISTICS.share_underwater.label,
    what: 'The fraction of the series calendar span spent below an earlier high, printed as a percentage. Both the numerator and the denominator are calendar days, so a long weekend between two observations counts as three days underwater rather than one.',
    highLow:
      'A high share says the series spent most of its life below a previous peak, and zero says it only ever made new highs. A middling share is the ordinary case for a volatile series: frequent dips, quick recoveries.',
    caveat:
      'Any dip counts, however shallow: no crash threshold is applied here, so a one percent fall costs as many days as a fifty percent one. It is a share of this window only, and it deliberately differs from the longest stretch beside it — zero here is a measurement, while a history that never fell has no longest stretch to report at all.',
    seeAlso: ['stat:longest_underwater'],
  },
  longest_underwater: {
    title: STATISTICS.longest_underwater.label,
    what: 'The length, in calendar days, of the longest single stretch the series spent below an earlier high, from the observation that made that high to the first observation back at it — or to the last observation if the stretch is still open.',
    highLow:
      'A long stretch says the series once took years to regain a previous peak; zero days would mean it never fell. The number is a duration, so it says nothing about how deep the stretch went, and a shallow decade can outlast a brief crash.',
    caveat:
      'A stretch that never happened has no length, so this is not measurable — a dash — where the share of time underwater beside it is a genuine zero. That asymmetry is deliberate: zero time underwater is a fact, while an absent event is not a measurement of zero. An open stretch is measured to the last observation, not to today.',
    seeAlso: ['stat:share_underwater'],
  },
  all_time_high_age: {
    title: STATISTICS.all_time_high_age.label,
    what: 'How many calendar days have passed since the first observation that touched the series highest value, counted to the last observation. Zero means the series is at its high at its own end.',
    highLow:
      'A small number says the peak is recent — a series still climbing sets it again and again; a large one says the series has been below an old high for a long time. It is a clock, not a valuation, and a long age says nothing about whether the fall will be recovered.',
    caveat:
      'The age runs to the last observation, not to today, so a series that ends in 2019 reports its age at that date. All-time means over this window and this history only: a windowed view makes the high a high of the window, and the underlying source may hold more history than was sent.',
    seeAlso: ['stat:current_drawdown'],
  },
  trend_deviation: {
    title: STATISTICS.trend_deviation.label,
    what: 'How far the last observation sits from a straight line fitted to the logarithm of the whole series against calendar days, as a fraction of the fitted value. Positive means above the fitted line, negative below, and it is printed as a percentage.',
    highLow:
      'A large positive value says the series has run well ahead of its own long-run exponential path; a large negative one says it has fallen well behind. On an exact exponential the number is zero to floating-point noise.',
    caveat:
      'The line is fitted to the same observations the deviation is then read from, so the trend moves whenever the data does and the last point always pulls it. It is a measure of distance from this history own line, not from a fair value, and it says nothing about whether a stretched series will return to the line.',
    seeAlso: ['input:trend_stretch'],
  },
  percentile: {
    title: STATISTICS.percentile.label,
    what: 'The rank of the last observation inside its own history: the share of observations at or below it, rescaled so the highest possible reading is 100 percent and the lowest is zero. It is a rank, not a level.',
    highLow:
      'A high percentile says the current level is near the top of everything the window has seen; a low one says it is near the bottom. It is a statement about this series against itself, so it is not comparable between markets.',
    caveat:
      'It is not the value at a given percentile of the distribution — the inverse operation — and on a flat series it reads 100 percent throughout, because every observation including the last is at the top of its own range. It depends entirely on the window, and it is unmeasurable on a single observation, which is trivially both the highest and the lowest.',
  },
}

// --- The 13 data-quality flags -------------------------------------------------------------------
//
// A flag is a boolean, so "what a high or low value suggests" becomes what its presence and its
// absence mean. Each one is a fact about the *stored data*, not about the market, and the caveats
// say which downstream numbers inherit the doubt.

export const FLAG_EXPLANATIONS: FlagExplanations = {
  non_positive_price: {
    title: 'Zero or negative price',
    what: 'At least one stored price is zero or negative. The validation pass counts them rather than repairing them.',
    highLow:
      'When present, ratios and logarithms in that history are not trustworthy: the analysis layer refuses non-positive observations rather than returning an infinite volatility or a not-a-number statistic. When absent, every stored price is strictly positive.',
    caveat:
      'It does not say how many rows are affected or where they are, and it does not say the market did anything unusual — a zero is usually a parsing fault or a placeholder in the source.',
  },
  extreme_move: {
    title: 'Extreme one-day move',
    what: 'At least one observation moved more than 25 percent against the previous one, in either direction. The threshold is the refresh policy setting `extreme_move_pct`.',
    highLow:
      'When present, the series contains a jump large enough to be worth checking against the source — a split, a bad print, or a genuine crash. When absent, no single day exceeded the threshold.',
    caveat:
      'It does not tell a real crash from a data fault, and it counts the move without naming the date. A series can carry many large but plausible moves and never trip it, because the threshold is fixed rather than relative to the series own volatility.',
  },
  duplicate_dates: {
    title: 'Duplicate dates',
    what: 'The fetched rows contained the same date more than once, so at least one observation had to be discarded when the series was stored.',
    highLow:
      'When present, the stored row count is smaller than the count the source reported, and the value kept for a date is whichever the store wrote last. When absent, every date in the series appeared exactly once.',
    caveat:
      'It cannot say whether the duplicate rows agreed — a repeated identical row and a repeated row with a corrected value look the same here. It is a statement about the fetch, not about the market.',
  },
  out_of_order_dates: {
    title: 'Rows out of date order',
    what: 'The source returned observations whose dates were not ascending, and they were sorted before being stored.',
    highLow:
      'When present, the fetch was not in the order the rest of the pipeline assumes; the stored series is nevertheless in ascending date order, because sorting happens on write. When absent, the source returned rows in order.',
    caveat:
      'It says nothing about the values, which are taken as given. It is a warning about a source behaving unusually, and repeated occurrences are worth investigating even though each individual series may still be correct.',
  },
  long_gap: {
    title: 'Gap in the history',
    what: 'A gap between consecutive observations longer than five business days for a daily series, or more than one month for a monthly one.',
    highLow:
      'When present, the series is missing sessions it probably should have; treat the span it covers as unknown rather than as a flat line. When absent, the spacing between observations was within tolerance throughout.',
    caveat:
      'It reports that at least one gap exists and how wide the worst one is, not where every gap is, and a holiday-heavy market can be flagged for a closure that is not missing data. Nothing downstream interpolates across the gap, so statistics never see invented prices.',
  },
  stale: {
    title: 'Stale series',
    what: 'The last stored observation is further behind today than the tolerance allows: more than two business days for a daily series, more than two months for a monthly one.',
    highLow:
      'When present, the newest observation in the series is not recent, so a pace or drawdown read describes an older date than a reader might assume. When absent, the series ends within its expected publication lag.',
    caveat:
      'Staleness is measured against the refresh policy and the calendar, not against the market: a source that publishes late is flagged even when nothing is wrong. Each read carries its own as-of date, which is the only date any number here claims.',
  },
  short_history: {
    title: 'Short history',
    what: 'The stored span is shorter than the minimum number of years the market registry expects for this series.',
    highLow:
      'When present, the long-horizon statistics — the ten and twenty year CAGRs, the long rolling returns — will be dashes, and the readings that do exist are over a shorter past. When absent, the series covers at least its expected span.',
    caveat:
      'It compares against a configured minimum rather than against what the source holds, so it says nothing about whether more history exists upstream. A short but complete history is a limitation of the data, not a fault in it.',
  },
  truncated_source: {
    title: 'History truncated by the source',
    what: 'The source capped the history it was willing to return — a free feed serving a fixed rolling window, for instance.',
    highLow:
      'When present, the earliest date in the series is the source limit rather than the market beginning, so a long-horizon statistic describes less than the whole past. When absent, no truncation was reported.',
    caveat:
      'It does not say where the cap was or whether it will move, so two refreshes months apart may hold different starts. Statistics computed before and after such a shift are not directly comparable at the long horizons.',
  },
  price_only: {
    title: 'Price only, no distributions',
    what: 'This is a price index whose adjusted column equals its close exactly, so the series carries no reinvested distributions.',
    highLow:
      'When present, a total-return request returns the same numbers as a price request and the label is the only thing that differs; any return computed here excludes dividends. When absent, the two bases may genuinely differ.',
    caveat:
      'It is not a fault and it is not a recommendation of one basis over the other; it simply records that the distinction is unavailable for this series. The returns are still correct as price returns.',
  },
  adjustment_changed: {
    title: 'Adjusted history rewritten',
    what: 'On the last incremental refresh, the source returned different adjusted values for dates the store already held — dividends and splits had been restated.',
    highLow:
      'When present, the refresh re-fetched the whole history rather than appending, so the series should be continuous, but numbers computed from an older stored copy may not match. When absent, the stored history and the source agreed on the overlap.',
    caveat:
      'It records that the rewrite happened, not which values changed or by how much. Anything computed before the refresh — a saved statistic, a quoted level — may now differ from the same calculation on today stored data.',
  },
  yield_series: {
    title: 'A rate, not a price',
    what: 'This series is a yield — a rate in percent — rather than a price. The registry marks it as a context series.',
    highLow:
      'When present, the analysis layer refuses to treat the series as a price and returns a refusal instead of statistics, because volatility, drawdown and CAGR of a rate in percent are not meaningful. When absent, the series is a price and can be analysed.',
    caveat:
      'It says nothing against the data itself, which is fine as a rate. The absence of an analysis is a deliberate refusal rather than a failure, and the rate can still be charted beside a price.',
  },
  all_sources_failed: {
    title: 'No source answered',
    what: 'On the last refresh attempt no configured source returned data for this series, so the attempt is recorded as a failure.',
    highLow:
      'When present on a series that has landed before, the stored observations and their statistics are still the last good ones and are unchanged. On a series that has never landed it accompanies an unverified row with no measurements at all.',
    caveat:
      'It says the fetch failed, not why and not whether the market moved — only the attempt log knows the reason. The last successful refresh date is deliberately left alone, so a failure never looks like fresh data.',
  },
  unverified: {
    title: 'Never verified',
    what: 'No observations have ever been stored for this series, so its health row is a record of an attempt rather than of data.',
    highLow:
      'When present, every measurement field is empty and any statistic or chart for this market has nothing to describe. When absent, at least one successful fetch has been validated and stored.',
    caveat:
      'It does not mean the market is empty or the source wrong; it means nothing has been confirmed here yet. A row like this exists so that a never-landed series is visible as a state rather than quietly missing from the list.',
  },
}

// --- The five buy-pace bands ---------------------------------------------------------------------
//
// The score is the weighted share of the buy inputs that fired, so the cuts sit at
// 0.125/0.375/0.625/0.875 and `very_slow` has an implicit minus-infinity cut. A band of null is a
// different reading from `very_slow`, and the entries say so where it matters.

export const PACE_BAND_EXPLANATIONS: PaceBandExplanations = {
  very_slow: {
    title: 'Buy pace: very slow',
    what: 'The lowest of the five buy-pace bands: a weighted score below 0.125, meaning none or almost none of the four buy inputs fired at the last observation.',
    highLow:
      'Every reading in this band is at the bottom of the scale, so there is no further gradation inside it. It says the mechanical conditions a buyer would look for were not present — not that buying would be wrong.',
    caveat: `Only the inputs in the rule are counted, and they are four summaries of one price history. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['pace:slow', 'input:drawdown'],
  },
  slow: {
    title: 'Buy pace: slow',
    what: 'The second of five buy-pace bands: a weighted score of at least 0.125 and below 0.375, meaning roughly one of the four buy inputs fired.',
    highLow:
      'Readings in this band sit just above the bottom: one condition is met and the rest are not. Moving up into steady needs another input to fire, which usually means a deeper fall or a turn upward.',
    caveat: `The score counts inputs, not reasons: a single deep drawdown and a single upward slope produce the same band from opposite situations. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['pace:very_slow', 'pace:steady'],
  },
  steady: {
    title: 'Buy pace: steady',
    what: 'The middle of the five buy-pace bands: a weighted score of at least 0.375 and below 0.625, meaning about half of the weighted buy conditions fired.',
    highLow:
      'A steady reading is deliberately ambiguous: it is the band where a deep fall and a recovery can score identically, because the inputs that fire in each case carry the same weight. It is not a recommendation to do nothing.',
    caveat: `A band in the middle of a scale is not evidence of balance; it is what a weighted sum looks like when half the conditions are met. The inputs are measured over different windows, so they can describe different dates. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['pace:slow', 'pace:fast'],
  },
  fast: {
    title: 'Buy pace: fast',
    what: 'The second-highest of the five buy-pace bands: a weighted score of at least 0.625 and below 0.875, meaning most of the weighted buy conditions fired.',
    highLow:
      'Readings in this band are near the top of the scale: three of four inputs at equal weights. It says several mechanical conditions coincide, not that the market is cheap or that a fall has ended.',
    caveat: `Several inputs firing together is not independent confirmation — they are computed from the same observations, and two of them are complements of each other at the shipped thresholds. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['pace:steady', 'pace:very_fast'],
  },
  very_fast: {
    title: 'Buy pace: very fast',
    what: 'The highest of the five buy-pace bands: a weighted score of at least 0.875 — at the shipped equal weights, every buy input fired.',
    highLow:
      'The top of the scale leaves no room for a stronger reading, so it is the rarest state. It usually means a deep fall that has just turned up, which is also when measured volatility is highest.',
    caveat: `The top band is a boundary, not a confirmation: reaching it means every condition in one rule was met at one observation. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['pace:fast', 'input:slope'],
  },
}

// --- The four sell-urgency bands -----------------------------------------------------------------
//
// Cuts at 0.25/0.5/0.75 with weights 2, 2, 4 — a crash weighs as much as the other two inputs
// together. `hold` is a real state and is not the same as "nothing measurable", which is `null`.

export const URGENCY_BAND_EXPLANATIONS: UrgencyBandExplanations = {
  hold: {
    title: 'Sell urgency: hold',
    what: 'The least urgent of the four sell-urgency bands: a weighted score below 0.25, meaning none of the three sell inputs fired. It is a measured state, distinct from a reading that could not be measured at all.',
    highLow:
      'Everything in this band reads the same way — no sell condition is met — so there is no gradation inside it. It says a mechanical test found nothing, not that the asset is safe or that holding is right.',
    caveat: `One band out of four, computed from three summaries of the same price history. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['urgency:trim_slowly', 'input:crash'],
  },
  trim_slowly: {
    title: 'Sell urgency: trim slowly',
    what: 'The second of four sell-urgency bands: a weighted score of at least 0.25 and below 0.5, meaning one of the three sell inputs fired — either the trend stretch or a non-rising slope.',
    highLow:
      'Readings here say the stretched-but-still-rising case or the stopped-rising case was found, and not both. It is a weaker signal than a crash, which is why the crash input carries double weight.',
    caveat: `The two ways into this band are different situations that score the same: a price well above its trend line, or a slope that has stopped rising. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['urgency:hold', 'urgency:trim_faster'],
  },
  trim_faster: {
    title: 'Sell urgency: trim faster',
    what: 'The third of four sell-urgency bands: a weighted score of at least 0.5 and below 0.75, reached by a crash alone or by the stretch and the slope together.',
    highLow:
      'At the shipped weights a crash on its own reaches this band, as does two lesser conditions together. It is deliberately above trim slowly and below sell all, and the difference between those two entries is one further input.',
    caveat: `A crash alone reaching this band is the whole point of the crash input weight, and it also means this band is reached without any warning of a stretch or a flattening slope. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['urgency:trim_slowly', 'urgency:sell_all'],
  },
  sell_all: {
    title: 'Sell urgency: sell all',
    what: 'The most urgent of the four sell-urgency bands: a weighted score of at least 0.75, reached by all three inputs together or by a crash plus any one other.',
    highLow:
      'The top of the scale, so it is the strongest reading the rule can produce — and still only a count of conditions. It typically coincides with the deepest drawdowns in the history.',
    caveat: `The name is the band the rule ships with, not an instruction: it means the mechanical conditions all lined up at one observation. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['urgency:trim_faster', 'input:crash'],
  },
}

// --- The six rule inputs -------------------------------------------------------------------------
//
// `slope` appears once because it is one name on the wire: the buy engine fires it at or above its
// threshold and the sell engine at or below, which is the one thing its entry has to say out loud.

export const RULE_INPUT_EXPLANATIONS: RuleInputExplanations = {
  drawdown: {
    title: 'Buy input: drawdown',
    what: 'How far the last observation sits below the highest value earlier in the series, written as a positive depth — one minus the value over the running peak. The buy rule fires when that depth is at least the threshold, ten percent by default.',
    highLow:
      'A larger depth means a deeper fall below the peak, and a small one means the series is near its high. The input fires on the deep side, so a higher number is the condition a buyer rule looks for.',
    caveat: `The depth is positive here, unlike the current-drawdown statistic, which is signed and negative — the same fact written the other way round. Depth is not duration: nothing here reads how long the fall has lasted. ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['stat:current_drawdown', 'input:recovery'],
  },
  slope: {
    title: 'Rule input: recent slope',
    what: 'The annualised slope of a straight line fitted to the logarithm of the last 21 observations against calendar days, reported as a yearly rate. One name, two directions: the buy rule fires when the slope is at or above its threshold (zero by default, meaning that has turned up), and the sell rule fires when it is at or below its own threshold (also zero, meaning that has stopped rising).',
    highLow:
      'A positive slope says the last month rose, and a steeper one says it rose faster; a negative slope says it fell. Which side of zero counts as a signal depends on which engine is reading it, so the same number can fire one rule and not the other.',
    caveat: `A single name does not mean a single comparison: the two engines use different thresholds and different weights for the same measurement. Twenty-one sessions is a short window, so an unfilled window or a flat month changes the reading sharply. ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['pace:steady', 'urgency:trim_slowly'],
  },
  volatility_ratio: {
    title: 'Buy input: volatility ratio',
    what: 'The volatility of the last 21 sessions divided by the volatility of the last 252 sessions. The buy rule fires when the ratio is at or below the threshold, one by default — that is, when the recent month is no choppier than the recent year.',
    highLow:
      'A ratio above one means the last month moved more than the year did, and below one means it was calmer. The buy input fires on the calm side, so a lower number is the one that counts here.',
    caveat: `It is a ratio of two trailing windows, so it is unmeasurable until a year of history exists and it lags a change in regime by up to those windows. It compares this series to itself and cannot rank two markets. ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['stat:volatility', 'control:volatility_k'],
  },
  recovery: {
    title: 'Buy input: recovery',
    what: 'The last observation as a fraction of the highest value in the series. The buy rule fires when that fraction is at or below the threshold, 0.90 by default — that is, when the series is still at least ten percent below its high.',
    highLow:
      'A value near one means the series has recovered almost all of its fall, and a small value means it is still far below the peak. The input fires on the low side, so being far below the high is what counts.',
    caveat: `At the shipped thresholds this input and the drawdown input are complements — one is one minus the other's peak ratio — so they usually fire together rather than confirming each other independently. ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['input:drawdown', 'stat:current_drawdown'],
  },
  trend_stretch: {
    title: 'Sell input: trend stretch',
    what: 'How far the last observation sits above the straight line fitted to the logarithm of the whole series, as a fraction. The sell rule fires when the price is at least 25 percent above that line by default.',
    highLow:
      'A larger positive stretch means the price has run further ahead of its own long-run exponential path; a negative one means it is below the line and does not fire. The input fires on the stretched side.',
    caveat: `The line is fitted to the same observations it is then measured against, so the stretch is relative to this history own path and moves as the data does. Being above a fitted line is not evidence of being overvalued. ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['stat:trend_deviation', 'urgency:trim_slowly'],
  },
  crash: {
    title: 'Sell input: crash',
    what: 'Whether a crash is under way. The reported value is the current depth below the running peak, in the same positive units as the buy drawdown, and the threshold echoes the configured crash threshold — but when that threshold is zero the input is a sentinel meaning use the selected crash definition, and the flag then comes from the episode scan rather than from comparing the depth.',
    highLow:
      'A larger depth means a deeper fall from the peak, and zero means the series is at its high. The input fires on the episode state, so a series that fell deeply and has partly recovered can still read as fired while its depth is small.',
    caveat: `This is the one input whose fired flag its own two numbers do not explain: a crash is an episode and not a scalar crossing, so the value and threshold can look calm while the flag is set. ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['control:crash', 'control:crash_threshold'],
  },
}

// --- The eleven controls of §4.2 -----------------------------------------------------------------
//
// Nine are `ViewState` fields and are named after their query parameter; `window` and `zoom` are
// the two synthetic names, because the date pickers and the drag gesture are one setting each and
// no single parameter name describes either.

export const CONTROL_EXPLANATIONS: ControlExplanations = {
  window: {
    title: 'From and to dates',
    what: 'The comparison window, inclusive at both ends, that the curve and the statistics are computed over. Leaving both empty uses the series whole stored history.',
    highLow:
      'A shorter window makes every statistic a statement about that span only — a five-year window has a five-year CAGR, whatever the history behind it. A window that excludes a crash changes the deepest drawdown and the time underwater completely.',
    caveat:
      'Some things are deliberately not bounded by it: crash episodes are found from the full history, so an episode can begin before the window and still appear. The statistics are about the window, which makes two windows two different questions.',
  },
  zoom: {
    title: 'Drag to zoom the chart',
    what: 'Dragging across the chart, or using its zoom control, narrows the displayed time range. The range is written back into the from and to dates, so the pickers and the chart always describe the same window.',
    highLow:
      'A narrow zoom shows detail — a single crash, a recovery — at the cost of the context that says whether it was unusual. Zooming out restores the longer view and the longer-window statistics.',
    caveat:
      'It is a display gesture over the same setting the pickers write: it adds no new numbers and cannot show a finer interval than the stored data has. A window narrowed to a handful of observations makes most statistics unmeasurable rather than precise.',
  },
  crash: {
    title: 'Crash definition',
    what: 'Which of the two rules decides that a crash episode has begun: a percentage fall from the previous peak, or a fall of at least a multiple of recent volatility.',
    highLow:
      'The percentage definition finds falls of a fixed size and ignores how choppy the market was; the volatility definition finds falls that are large relative to the market own recent behaviour, so it flags gentler falls in calm markets and ignores bigger ones in wild ones.',
    caveat:
      'The two definitions disagree by design, and neither is the true one: an episode found by one may be invisible to the other. Switching between them changes the episode list and the crash rule input, not the price history or the statistics.',
  },
  crash_threshold: {
    title: 'Crash threshold',
    what: 'The percentage fall from a previous peak that opens a crash episode under the percentage definition. Left empty, the asset class default applies — twenty percent for equities, ten for bonds and rates, thirty for crypto, and so on.',
    highLow:
      'A lower threshold finds more and shallower episodes, so the table fills with small dips; a higher one finds fewer, deeper crashes. Moving it changes which spans are marked and nothing else.',
    caveat:
      'It is a chosen convention rather than a natural boundary, so a fall one percent short of it leaves no episode at all — the rule is a step, not a gradient. The default is per asset class because the same percentage means different things across them.',
  },
  volatility_k: {
    title: 'Volatility multiple (K)',
    what: 'How many multiples of recent rolling volatility a fall must exceed to open a crash episode under the volatility definition. It only applies while that definition is selected.',
    highLow:
      'A larger K demands a bigger fall relative to the market own volatility, so fewer episodes qualify; a smaller one flags more of them. The default of 1.5 is the same multiple the backend uses elsewhere.',
    caveat:
      'The rolling volatility it multiplies is itself measured over a trailing window, so the threshold moves with the market and the same K gives different depths at different dates. It has no effect while the percentage definition is selected.',
    seeAlso: ['stat:volatility', 'control:crash'],
  },
  axis: {
    title: 'Logarithmic or linear axis',
    what: 'How the chart draws levels: on a linear axis a fixed rise looks bigger at high prices than at low ones, while on a logarithmic axis equal proportional moves look equal. This setting is display-only — it changes no number anywhere.',
    highLow:
      'Switching the axis can make a long history readable by keeping early decades visible, and it can make a recent flat stretch look flatter than it is. Neither reading is more true: they are two drawings of the same values.',
    caveat:
      'Nothing computed depends on this: the statistics are identical under both settings, because a log axis changes how a level is drawn, not what it is. Read it as a choice of view and never as a change to the data.',
  },
  rebase_at: {
    title: 'Rebase to 100',
    what: 'Rescales the curve so the observation on or after a chosen date equals 100, with every other value scaled by the same factor. It changes the levels and leaves every ratio between them intact.',
    highLow:
      'Rebasing makes growth comparable across markets and windows, because two curves that both start at 100 show relative performance directly. Without it, the chart reads absolute levels in the series own currency.',
    caveat:
      'It is a change of units, not of history: returns, drawdowns and volatility are the same before and after. A date on a weekend or holiday anchors on the next trading observation, and a date after the last observation is refused rather than quietly ignored.',
  },
  moving_average: {
    title: 'Moving average overlay',
    what: 'Draws a trailing average of the last N observations as a second line over the curve. The line is computed in the browser from the returned values, and the statistics payload reports its latest level and the gap to it.',
    highLow:
      'A price above its average says recent observations are higher than the average of the window; below it says the opposite. A long window smooths more and lags more, so a cross of the two lines happens later than the turn that caused it.',
    caveat:
      'The overlay changes no statistic: the average is an annotation on the drawn line. Its first window minus one points have no value at all rather than zero, and a window longer than the series draws nothing.',
  },
  deflation: {
    title: 'Nominal or real',
    what: 'Whether values are shown in the money of the day or adjusted for inflation using the monthly consumer price index, which is carried forward to each price date.',
    highLow:
      'In real terms a long series grows more slowly — sometimes not at all — because inflation is removed, while in nominal terms the same series looks stronger. The gap between the two is the inflation of the whole window.',
    caveat:
      'The index is monthly and published with a lag, so a real series is not a daily measurement of purchasing power and it starts where the price index starts. Choosing real truncates the history rather than inventing a deflator for the years before it, and the truncation is reported as a warning.',
  },
  basis: {
    title: 'Price or total return',
    what: 'Which stored column the series is built from: the close, or the close with distributions reinvested. Price returns exclude dividends; total returns include them.',
    highLow:
      'Total return is higher over long windows for anything that pays distributions, and identical for a series that pays none. The difference compounds, so it is small over a year and substantial over decades.',
    caveat:
      'There is no fallback: asking for total return on an index whose adjusted column equals its close returns those same numbers under a different label, and a price-only flag records why. Neither basis is corrected for fees or taxes.',
  },
  currency: {
    title: 'Native currency or US dollars',
    what: 'Whether levels are shown in the series own currency or converted to US dollars at the historical exchange rate.',
    highLow:
      'Converting to dollars adds the currency move to the market move, so a dollar investor sees a different return from a local one over the same prices. In native currency the series is unaffected by exchange rates entirely.',
    caveat:
      'Exchange-rate history is shorter than price history, so a dollar view truncates the series to where the rate begins and says so in a warning. The conversion changes the levels and the returns; it says nothing about which currency a reader actually spends.',
  },
}

// --- The backtest summary's thirteen fields ------------------------------------------------------
//
// Titles are `BACKTEST_SUMMARY[key].label`, derived rather than restated, which is the opposite of
// the statistics block above and for one reason: those fifteen titles are the accessible names of
// controls pinned by a test, while these are the comparison table's row names, and a row whose label
// and popover disagreed would be a worse failure than a test losing its second copy of a string.
//
// The family's hard part is not the rule plan — it is saying, thirteen times, **which of two
// portfolios a row is about**. Five rows carry a `baseline_` twin and two are the split of the final
// value at the last observation, and the five twins are the trap: "Baseline final value" is not
// "Final value" with a word swapped. Each twin below says what the *other plan* is (always invested,
// or one purchase with no rule) and why it can differ, and `model.test.ts` fails a duplicate prose
// triple precisely so a paraphrase passes and a copy-paste does not.
//
// Every caveat carries `FRAMING.IN_SAMPLE` (plan D9): these numbers are the result of running a rule
// over the same history the rule's thresholds were tuned on. Three of them — the two money answers
// and the trade count — additionally carry `FRAMING.NOT_ADVICE`, because "your rule would have ended
// at $57,935" is the sentence on this screen most likely to be read as a forecast.

export const BACKTEST_EXPLANATIONS: BacktestExplanations = {
  final_value: {
    title: BACKTEST_SUMMARY.final_value.label,
    what: 'What the plan is worth at the last observation of the series: the cash it holds plus the market value of the units it holds, in the series own currency. It is a balance, not a gain — the money put in is `total_contributed`, and the difference between the two is the part that was earned.',
    highLow:
      'A high balance for a given amount contributed means the plan compounded well; a balance below `total_contributed` means it is holding a loss at the last observation. Both readings are about one date, so a plan that peaked and fell reads exactly the same as one that never rose.',
    caveat: `The last observation is the end of the recording, not today, and every assumption in force — fees, slippage, cash return, no tax — is baked into this one number. It is also the balance the rule produced on this history, which is the history its thresholds were read from. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['backtest:cash_value', 'backtest:total_contributed'],
  },
  baseline_final_value: {
    title: BACKTEST_SUMMARY.baseline_final_value.label,
    what: 'The comparison plan’s balance at the same last observation. The baseline never reads the rule: the contributions plan invests every month’s whole budget immediately, and the lump-sum plan buys once and holds, so its value is what the same deposits would have become with no timing at all.',
    highLow:
      'Read against `final_value`, it says whether the rule beat doing nothing clever. The rule plan above it means the timing added something over the comparison; below it means the trades cost more than they earned, which is a common and honest answer rather than a broken run.',
    caveat: `The baseline pays the same fees and slippage but makes almost no trades, so it is not a fee-free ideal — it is the same ledger with a fixed pace. Bought-and-held is one strategy among many and not a neutral truth, and this comparison is made once on one history rather than across many. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:final_value', 'backtest:rule_moves'],
  },
  total_contributed: {
    title: BACKTEST_SUMMARY.total_contributed.label,
    what: 'Every deposit the plan made, summed: the monthly budgets the contribution calendar called for, or the single lump sum, in the series own currency. It is a property of the calendar and the amount rather than of any price, so it is the one summary number that cannot be improved by timing.',
    highLow:
      'It has no good or bad direction on its own; it is the yardstick the final value is read against. A plan whose `final_value` is far above it did well, and one below it is holding less than was put in.',
    caveat: `It counts deposits and not the value of anything, so it says nothing about returns — comparing it directly across two plans with different schedules is comparing two questions. A month whose budget could not be fully deployed still counts here, because it was contributed and is sitting in \`cash_value\`. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:baseline_total_contributed', 'backtest:cash_value'],
  },
  baseline_total_contributed: {
    title: BACKTEST_SUMMARY.baseline_total_contributed.label,
    what: 'The comparison plan’s deposits, summed the same way. Both plans are funded by the same calendar at the same amounts by construction, so this normally equals `total_contributed` — it is printed anyway so the two plans can be compared without the reader having to assume that.',
    highLow:
      'When the two totals agree, the comparison between the final values is a comparison of the investing and nothing else. A disagreement would mean the two plans were funded differently, which is the fact a reader would need before reading any other row.',
    caveat: `Equality here is a statement about funding, never about outcome: two plans that put in the same money can end anywhere. It says nothing about when each deposit went in, which is exactly what the money-weighted return is for. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:total_contributed', 'backtest:baseline_money_weighted_return'],
  },
  money_weighted_return: {
    title: BACKTEST_SUMMARY.money_weighted_return.label,
    what: 'The one constant annual rate at which every dated deposit would have to compound to reach the plan’s final value — the internal rate of return of the plan’s own flows, printed as a percentage. Unlike a CAGR it knows when the money arrived, so a deposit made in a good year counts differently from one made in a bad one.',
    highLow:
      'A higher rate means the money that was actually present earned more per year; a negative one means the plan ended below what it put in. It is the right comparison when deposits are uneven, and it will disagree with a simple return exactly when they are.',
    caveat: `It is a single rate fitted to a set of flows and a final balance, so it discards the path between them. It is not measurable when the flows have no sign change — a plan that only ever received money has no such root — and it prints as a dash then rather than as zero. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['backtest:baseline_money_weighted_return', 'stat:cagr'],
  },
  baseline_money_weighted_return: {
    title: BACKTEST_SUMMARY.baseline_money_weighted_return.label,
    what: 'The same internal rate of return, solved on the comparison plan’s flows. Both plans receive the same deposits on the same dates, so the difference between the two rates is what the rule’s timing did to the return on the same calendar of money.',
    highLow:
      'Above the rule’s rate means the fixed pace earned more on identical deposits; below it means the rule’s timing earned more. Two rates that agree says the timing changed nothing that mattered, which is a real and unremarkable result.',
    caveat: `It is a rate on the baseline’s flows and not a benchmark anyone published, so it inherits the baseline’s own assumptions — same fees, same slippage, almost no trades. Like the rule’s, it is undefined when the flows never change sign, and the two rates are fitted to the same single history. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:money_weighted_return', 'backtest:baseline_final_value'],
  },
  max_drawdown: {
    title: BACKTEST_SUMMARY.max_drawdown.label,
    what: 'The deepest fall of the plan’s total value, as a negative percentage from a running peak, measured over the observations from the plan’s first decision to the last. Cash in the ledger cushions it: a plan holding half its money in cash falls about half as far as one fully invested.',
    highLow:
      'A number close to zero says the plan’s value rarely fell far from its high; a large negative one says it lost a lot at some point. Both are about the depth and say nothing about how long the fall lasted, which no summary row here reports.',
    caveat: `The leading observations before the first deposit are excluded on purpose — a run of zeros divided by a cumulative maximum of zero is not a drawdown. It measures the plan’s value and not the index, so a rule that sold early can report a shallower fall simply because it held less. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['stat:deepest_drawdown', 'backtest:baseline_max_drawdown'],
  },
  baseline_max_drawdown: {
    title: BACKTEST_SUMMARY.baseline_max_drawdown.label,
    what: 'The deepest fall of the comparison plan’s value, measured from the same first decision on the same window. The fully-invested baseline holds no cash, so this is close to the series own drawdown over the portfolio’s life and is the reference the rule’s drawdown is read against.',
    highLow:
      'A rule drawdown shallower than this one says the rule avoided part of the fall, usually by holding cash; deeper says the timing made the worst point worse. The comparison is only meaningful when both numbers cover the same window, which is why both start at the first decision.',
    caveat: `The baseline is fully invested throughout, so its drawdown describes the market more than it describes a choice — a plan can always beat it by holding cash and missing a recovery. Neither number says how long underwater time lasted. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:max_drawdown', 'stat:share_underwater'],
  },
  time_in_market: {
    title: BACKTEST_SUMMARY.time_in_market.label,
    what: 'The mean share of the plan’s value that was invested rather than held as cash, over the observations from the first decision to the last — a value-weighted exposure, printed as a percentage. A plan that sells and stays in cash drifts toward zero until the next deposit.',
    highLow:
      'Near 100% says the plan was almost always fully exposed; a low figure says it sat in cash a lot, which usually explains both a shallower drawdown and a lower return in the same run. It is the row that makes the other rows legible.',
    caveat: `It is an average over the portfolio’s life, so a plan that was fully invested for half the span and empty for the other half reports the same value as one that wobbled every month. It measures value and not days, and it says nothing about which stretches were which. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:rule_moves', 'backtest:baseline_time_in_market'],
  },
  baseline_time_in_market: {
    title: BACKTEST_SUMMARY.baseline_time_in_market.label,
    what: 'The comparison plan’s exposure, on the same measure. The contributions baseline invests its budget the month it arrives and never sells, and the lump-sum baseline buys once and holds, so this reads 100% from the first decision onward by construction.',
    highLow:
      'Being 100% by construction, it is not a result to compare against the rule’s figure — it is the ceiling the rule’s exposure is read against, and a rule figure well below it is the stated reason its other rows differ.',
    caveat: `It is an identity rather than a measurement, so a change here would be a bug in the baseline rather than a finding. A rule that also reported 100% was invested throughout, which does not mean it made the same trades or earned the same return. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:time_in_market', 'backtest:baseline_final_value'],
  },
  rule_moves: {
    title: BACKTEST_SUMMARY.rule_moves.label,
    what: 'How many decisions moved money differently from the fixed-pace baseline — a multiplier other than one, or any sale at all. It counts trades and not decision points, so a plan whose every month read the neutral band reports zero even though the rule was consulted every month.',
    highLow:
      'Zero says the rule never disagreed with dollar-cost averaging on this history, which is a legitimate outcome; a high number says it traded often, which is where fees and slippage bite. It is the row that explains a gap between the two final values that the returns alone do not.',
    caveat: `It counts moves, not their size: twelve tiny trades and twelve large ones both read twelve. A count above zero also does not mean the moves helped — and because the rule is one-way, a sale it made is never undone. ${FRAMING.IN_SAMPLE} ${FRAMING.NOT_ADVICE}`,
    seeAlso: ['backtest:time_in_market', 'backtest:final_value'],
  },
  cash_value: {
    title: BACKTEST_SUMMARY.cash_value.label,
    what: 'The cash the plan held at the last observation, in the series own currency. In a contributions run this is usually a month’s budget not yet deployed, or money the rule raised by selling and has not re-invested — which makes a non-zero balance the budget-matching rule working rather than a leak.',
    highLow:
      'A large balance says the plan was holding back at the end, which lowers its exposure and cushions its drawdown. Near zero says everything was invested at the last observation, which is the same state the baseline is in throughout.',
    caveat: `It is one date’s balance, so a plan that had just sold reads as cautious and one that had just bought reads as fully invested — the two can be the same plan a month apart. It earns only the configured cash return, and it is not the same thing as the contributions not yet made. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:invested_value', 'backtest:final_value'],
  },
  invested_value: {
    title: BACKTEST_SUMMARY.invested_value.label,
    what: 'The market value at the last observation of the units the plan holds — units times the last price, in the series own currency. It is the other half of `final_value`, so the two add up to the plan’s balance exactly.',
    highLow:
      'High against `cash_value` means the plan is mostly exposed at the end and will follow the market from here; low means it is mostly out. Together the pair is the state of the ledger, not a verdict on it.',
    caveat: `It is a value at a price rather than a quantity, so it moves every day the market does although the holding has not changed. It excludes the cash, and it says nothing about the price the units were bought at — that history lives in \`rule_moves\` and the final value. ${FRAMING.IN_SAMPLE}`,
    seeAlso: ['backtest:cash_value', 'backtest:final_value'],
  },
}

/**
 * Every explanation, addressed by its namespaced id — the one map a call site reads.
 *
 * Built by `buildGlossary` over the seven total records above, so a member missing from a record is
 * a compile error before this line is reached and a member missing from the flat map is impossible.
 */
export const GLOSSARY: Readonly<Record<ExplanationId, Explanation>> = buildGlossary({
  statistics: STATISTIC_EXPLANATIONS,
  flags: FLAG_EXPLANATIONS,
  paceBands: PACE_BAND_EXPLANATIONS,
  urgencyBands: URGENCY_BAND_EXPLANATIONS,
  ruleInputs: RULE_INPUT_EXPLANATIONS,
  controls: CONTROL_EXPLANATIONS,
  backtest: BACKTEST_EXPLANATIONS,
})

/** Every id the glossary knows, for a completeness check or a glossary index. */
export const GLOSSARY_IDS: readonly ExplanationId[] = Object.keys(GLOSSARY) as ExplanationId[]

/** The one lookup a component uses: an id in, its explanation out. Totality makes this safe. */
export function explanationFor(id: ExplanationId): Explanation {
  return GLOSSARY[id]
}
