// What each of the 18 statistics *is*, and the only place that decides it.
//
// The milestone this file exists for: a number with no unit is not a fact. `9137` is 25 years
// underwater, `0.9658` is 97% of the calendar span, and `0.9967` is the 99.7th percentile — three
// magnitudes that a heuristic cannot tell apart. So the unit is declared once, per key, in a total
// `Record<Key, StatisticSpec>`, and `formatStatistic` is the only function that reads it. No call
// site chooses a unit for itself, which is why a screen cannot print an underwater stretch as
// `913700%`.
//
// **Two unit tables exist, one per language, and no test links them.** The backend's is
// `analysis/cli.py`'s `PERCENT_STAT_KEYS` (16 names) and `DAY_STAT_KEYS` (`longest_underwater`,
// `all_time_high_age`), which renders a fraction as `f"{v*100:.2f}%"` and a day count as
// `f"{v:.0f} d"`. This table mirrors that split — 16 fractions, 2 day counts — and the digit counts
// are this phase's own judgement, because the CLI's 2dp everywhere is a terminal's tolerance and
// not a screen's. What is *not* linked: if a key were ever reclassified server-side, nothing here
// would notice. Closing that gap needs a response-level pin (the plan's §9 Q4), which belongs to a
// later milestone; until then this is a known, accepted gap rather than an oversight.
//
// What `Key` itself guarantees: the union is closed (`settings.Key`, mirrored in `api/types.ts`), so
// a missing entry in this record is a **compile error**. Dropping `percentile` from the table fails
// `make typecheck` — that is D9/D10's totality, enforced by the type rather than by a test.

import { KEYS, type Key } from '../api/types'
import { dayCount, percent } from './numbers'

// `KEYS` is re-exported below; the import above is what makes that a re-export rather than a
// second copy of the list.

/**
 * The 18 statistics' reading order.
 *
 * Re-exported rather than re-listed: `KEYS` is the backend's declaration order and the order
 * `statistics` arrives in, and a second `STATISTIC_ORDER` array would be a second thing to keep in
 * step. `statistics.test.ts` asserts this table's key order equals `KEYS`' exactly.
 */
export { KEYS }

/**
 * How a statistic's number becomes text.
 *
 * Only two units exist, deliberately: a fraction of one (rendered as a percent) and a length in
 * calendar days. A third would be a claim that some statistic is neither, and none of the 18 is.
 */
export type StatisticUnit = 'fraction' | 'day_count'

/** One statistic's presentation: what to call it, what unit it is in, and to how many digits. */
export interface StatisticSpec {
  /** The short name a label or table row shows. Phase 7's glossary carries the long explanation. */
  readonly label: string
  readonly unit: StatisticUnit
  /** Decimal places. For a fraction these are percent decimals, not fraction decimals. */
  readonly digits: number
}

/**
 * Every `Key`, with its label, unit and digit count. Total by construction.
 *
 * The digit counts are judgement calls except where the approved plan pins them: `percentile` at
 * 1dp (`0.9967` → `99.7%`, because a rank does not deserve to look like a measurement to four
 * places) and the two day counts at 0dp (`9137` → `9,137 days`, because a fractional day is noise
 * when the underlying series steps in whole days). The rest are 2dp, which is the precision the
 * backend CLI prints and enough to see a drawdown move.
 */
export const STATISTICS: Readonly<Record<Key, StatisticSpec>> = {
  cagr: { label: 'CAGR, full history', unit: 'fraction', digits: 2 },
  cagr_20y: { label: 'CAGR, 20 years', unit: 'fraction', digits: 2 },
  cagr_15y: { label: 'CAGR, 15 years', unit: 'fraction', digits: 2 },
  cagr_10y: { label: 'CAGR, 10 years', unit: 'fraction', digits: 2 },
  cagr_5y: { label: 'CAGR, 5 years', unit: 'fraction', digits: 2 },
  cagr_3y: { label: 'CAGR, 3 years', unit: 'fraction', digits: 2 },
  volatility: { label: 'Volatility (annualised)', unit: 'fraction', digits: 2 },
  rolling_return_1y: { label: '1-year return', unit: 'fraction', digits: 2 },
  rolling_return_3y: { label: '3-year return', unit: 'fraction', digits: 2 },
  rolling_return_5y: { label: '5-year return', unit: 'fraction', digits: 2 },
  rolling_return_10y: { label: '10-year return', unit: 'fraction', digits: 2 },
  current_drawdown: { label: 'Current drawdown', unit: 'fraction', digits: 2 },
  deepest_drawdown: { label: 'Deepest drawdown', unit: 'fraction', digits: 2 },
  // A share of the calendar span, so 1dp: 96.6% is the whole of what the number says.
  share_underwater: { label: 'Time under water', unit: 'fraction', digits: 1 },
  longest_underwater: { label: 'Longest stretch under water', unit: 'day_count', digits: 0 },
  all_time_high_age: { label: 'Age of the all-time high', unit: 'day_count', digits: 0 },
  trend_deviation: { label: 'Distance from trend', unit: 'fraction', digits: 2 },
  // Pinned by the approved plan: `0.9967380798969072` is `99.7%`, not `99.67%`.
  percentile: { label: 'Percentile of the current level', unit: 'fraction', digits: 1 },
}

/**
 * Format one statistic in its own unit: `formatStatistic('percentile', 0.9967)` → `99.7%`,
 * `formatStatistic('longest_underwater', 9137)` → `9,137 days`.
 *
 * `null` is the em-dash for both units — "not measurable on this history" is not zero days and not
 * a zero-percent change — and the em-dash comes from `numbers.ts` rather than from here, so there
 * is one spelling of it in the codebase.
 */
export function formatStatistic(key: Key, value: number | null): string {
  const spec = STATISTICS[key]
  return spec.unit === 'day_count'
    ? dayCount(value, spec.digits)
    : percent(value, spec.digits)
}
