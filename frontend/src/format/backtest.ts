// What each of the backtest summary's 13 fields *is*, and the only place that decides it.
//
// The same argument as `format/statistics.ts`, one payload later: a number with no unit is not a
// fact. `rule_moves: 65` is sixty-five trades, `time_in_market: 0.62` is 62% of the calendar span,
// and `final_value: 57935.53` is a portfolio worth fifty-seven thousand dollars — three readings of
// numbers that a formatter cannot tell apart, and the difference between the first and the third is
// two characters that change what a reader thinks the table says. So the unit is declared once, per
// key, in a total `Record<BacktestSummaryKey, BacktestSpec>`, and `formatBacktest` is the only
// function that reads it. No call site chooses a unit for itself.
//
// The split is **6 money / 6 fractions / 1 count**:
//
// | unit | keys |
// | --- | --- |
// | money | `final_value`, `baseline_final_value`, `total_contributed`, `baseline_total_contributed`, `cash_value`, `invested_value` |
// | fraction | `money_weighted_return`, `baseline_money_weighted_return`, `max_drawdown`, `baseline_max_drawdown`, `time_in_market`, `baseline_time_in_market` |
// | count | `rule_moves` |
//
// What the type guarantees, and what it does not: `BacktestSummaryKey` is `keyof BacktestSummaryOut`,
// derived from `api/types.ts` rather than re-listed, so a field added to the wire type and forgotten
// here is a **compile error** — that is the totality the `statistics.ts` precedent established, and
// it is enforced by `make typecheck` rather than by a test. What the type cannot guarantee is the
// **order**, because `BacktestSummaryOut` is an interface and its declaration order cannot be
// imported at runtime. `BACKTEST_SUMMARY_KEYS` below therefore declares the reading order, and
// `backtest.test.ts` pins it against the committed fixture's own key order — the one assertion that
// fails when this table falls behind the wire.
//
// **The backend's own money formatting is the cross-language pin, with one deliberate difference.**
// `analysis/cli.py`'s `_format_money` prints `f"${v:,.2f}"` — two decimals and a hard-coded `$` —
// and the digit count here matches it, because 2dp is a portfolio value's precision and not a
// terminal's tolerance. The symbol does not: this module takes the series' currency, so a EUR
// series does not print a dollar sign. That divergence is the point of `format/money.ts`.

import type { BacktestSummaryOut } from '../api/types'
import { money } from './money'
import { percent, ratio } from './numbers'

/**
 * Every summary field's name, taken from the wire type rather than written out again.
 *
 * Derived so that `api/types.ts` stays the one list: a field added there and left out of
 * `BACKTEST_SUMMARY` is a compile error in this file, which is cheaper than a runtime surprise on
 * the backtest tab.
 */
export type BacktestSummaryKey = keyof BacktestSummaryOut

/**
 * How one summary field's number becomes text.
 *
 * Three units, because the payload has exactly three kinds of number in it: an amount of money, a
 * fraction of one (a return, a drawdown, a share of time) and a count of trades. A fourth would be a
 * claim that some field is none of them, and none of the thirteen is.
 */
export type BacktestUnit = 'money' | 'fraction' | 'count'

/** One field's presentation: what to call it, what unit it is in, and to how many digits. */
export interface BacktestSpec {
  /** The short name the comparison table's row shows. Phase 7's glossary carries the explanation. */
  readonly label: string
  readonly unit: BacktestUnit
  /** Decimal places. For a fraction these are percent decimals, not fraction decimals. */
  readonly digits: number
}

/**
 * Every summary field, in the wire's own order, with its label, unit and digit count. Total by
 * construction.
 *
 * The digit counts: money at 2dp, matching `_format_money`'s `:,.2f` — the committed fixture's
 * `57935.53046174664` reads `$57,935.53`. The two returns and two drawdowns at 2dp, the precision a
 * reader needs to see a drawdown move and the one `statistics.ts` gives `current_drawdown`. The two
 * `time_in_market` fields at **0dp**, which is what makes the approved plan's `0.62 → 62%` true and
 * the baseline's `1.0` read as a clean `100%`; the cost is that `0.8051` reads `81%` and a real
 * `0.999` also reads `100%`, which is accepted because "always invested" is the statement the
 * baseline is there to make. `rule_moves` is a count of trades, so 0dp and no separator beyond the
 * thousands grouping `ratio` already does.
 *
 * `cash_value` and `invested_value` are money but are not a second plan's numbers: they are the split
 * of `final_value` at the last observation, which is why a contributions run with a non-zero cash
 * balance is budget-matching working rather than a bug.
 */
export const BACKTEST_SUMMARY: Readonly<Record<BacktestSummaryKey, BacktestSpec>> = {
  final_value: { label: 'Final value', unit: 'money', digits: 2 },
  baseline_final_value: { label: 'Baseline final value', unit: 'money', digits: 2 },
  total_contributed: { label: 'Total contributed', unit: 'money', digits: 2 },
  baseline_total_contributed: { label: 'Baseline total contributed', unit: 'money', digits: 2 },
  money_weighted_return: { label: 'Money-weighted return', unit: 'fraction', digits: 2 },
  baseline_money_weighted_return: {
    label: 'Baseline money-weighted return',
    unit: 'fraction',
    digits: 2,
  },
  max_drawdown: { label: 'Maximum drawdown', unit: 'fraction', digits: 2 },
  baseline_max_drawdown: { label: 'Baseline maximum drawdown', unit: 'fraction', digits: 2 },
  // 0dp, pinned by the approved plan: `0.62` is `62%`.
  time_in_market: { label: 'Time in market', unit: 'fraction', digits: 0 },
  baseline_time_in_market: { label: 'Baseline time in market', unit: 'fraction', digits: 0 },
  // A count of rule-driven trades. The field the plan's §4.3 reclassifies to prove this file works.
  rule_moves: { label: 'Rule moves', unit: 'count', digits: 0 },
  cash_value: { label: 'Cash held', unit: 'money', digits: 2 },
  invested_value: { label: 'Invested', unit: 'money', digits: 2 },
}

/**
 * The summary's reading order, as a tuple.
 *
 * Declared rather than re-exported, and this is the one place the `statistics.ts` precedent cannot
 * be repeated: `KEYS` there is an `as const` tuple the backend's own order produced, but
 * `BacktestSummaryOut` is an interface, whose declaration order is not available at runtime and
 * whose file belongs to an earlier milestone. A second list is then unavoidable, so the mitigation
 * is the fixture-order assertion in `backtest.test.ts`: this tuple must equal
 * `Object.keys(backtest_contributions_sp500.json.summary)` exactly, in order.
 */
export const BACKTEST_SUMMARY_KEYS = [
  'final_value',
  'baseline_final_value',
  'total_contributed',
  'baseline_total_contributed',
  'money_weighted_return',
  'baseline_money_weighted_return',
  'max_drawdown',
  'baseline_max_drawdown',
  'time_in_market',
  'baseline_time_in_market',
  'rule_moves',
  'cash_value',
  'invested_value',
] as const satisfies readonly BacktestSummaryKey[]

/**
 * Format one summary field in its own unit: `formatBacktest('rule_moves', 65, 'USD')` → `65`,
 * `formatBacktest('time_in_market', 0.62, 'USD')` → `62%`,
 * `formatBacktest('final_value', 57935.53046174664, 'USD')` → `$57,935.53`.
 *
 * `currency` is required even for the nine rows that do not use it. That is deliberate: it makes a
 * money row unformattable without a stated unit, which is D7's argument, and the tab has one series
 * and therefore one currency for all thirteen rows. The code to pass is the series' own **unless**
 * `view.currency === 'usd'` converted the values, in which case it is `'USD'` — `format/money.ts`'s
 * header explains why `meta.currency` cannot answer that question on its own.
 *
 * `null` is the em-dash for all three units — "not measurable on this history" is not zero dollars,
 * zero percent or zero trades. The em-dash comes from `numbers.ts` via `money`/`percent`/`ratio`, so
 * there is one spelling of it in the codebase. `rule_moves` is the one non-nullable field on the
 * wire, and `number` widens into this signature without a special case.
 */
export function formatBacktest(
  key: BacktestSummaryKey,
  value: number | null,
  currency: string,
): string {
  const spec = BACKTEST_SUMMARY[key]
  switch (spec.unit) {
    case 'money':
      return money(value, currency, spec.digits)
    case 'fraction':
      return percent(value, spec.digits)
    case 'count':
      return ratio(value, spec.digits)
  }
}
