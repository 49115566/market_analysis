// The unit table's proof: totality, the 6/6/1 split, and that it has not drifted from the wire.
//
// Three kinds of assertion, in increasing order of strength, following `statistics.test.ts`:
//
// 1. **Structure** — every key has a non-empty label and a whole, non-negative digit count, and the
//    table's key order is `BACKTEST_SUMMARY_KEYS`' order. `Object.keys` on a `Record<Key, …>` is
//    typed `string[]`, so these compare sequences of strings rather than relying on the compiler.
// 2. **The split itself** — exactly 6 money, 6 fractions and 1 count, with the members of each group
//    *named* rather than only counted. Counting alone would let `time_in_market` and `rule_moves`
//    swap while the totals still read 6 and 1, and `rule_moves` rendered as a fraction is exactly the
//    plan's §4.3 injected failure.
// 3. **The fixture cross-check** — the key set *and* the key order equal the committed
//    `backtest_contributions_sp500.json`'s `summary` keys. This is the assertion that fails when the
//    table falls behind the wire, and it is load-bearing here in a way `statistics.test.ts`'s is not:
//    `BacktestSummaryOut` is an interface whose declaration order cannot be imported at runtime, so
//    `BACKTEST_SUMMARY_KEYS` is a second list and this is what holds it to the first.

import { describe, expect, it } from 'vitest'

import {
  BACKTEST_SUMMARY,
  BACKTEST_SUMMARY_KEYS,
  formatBacktest,
  type BacktestSummaryKey,
  type BacktestUnit,
} from './backtest'
import { EM_DASH } from './numbers'
import contributions from '../api/__fixtures__/backtest_contributions_sp500.json'

/** The keys of `BACKTEST_SUMMARY`, in declaration order, as plain strings. */
const tableKeys: string[] = Object.keys(BACKTEST_SUMMARY)

/**
 * Assert two name lists hold the same members, ignoring order.
 *
 * Compared as `Set`s rather than sorted copies, for the reason `client.test.ts` gives: `toSorted` is
 * ES2023 and `tsconfig.app.json` targets ES2022, while `Array#sort` is what `.oxlintrc.json`
 * refuses. A set comparison states the intent without a config change or a lint suppression.
 */
function expectSameMembers(actual: readonly string[], expected: readonly string[]): void {
  expect(new Set(actual)).toEqual(new Set(expected))
}

/** Every key whose declared unit is `unit`, in declaration order. */
function keysWithUnit(unit: BacktestUnit): string[] {
  return tableKeys.filter((key) => BACKTEST_SUMMARY[key as BacktestSummaryKey].unit === unit)
}

/** The six money fields, the six fractions and the one count, named. */
const MONEY_KEYS = [
  'final_value',
  'baseline_final_value',
  'total_contributed',
  'baseline_total_contributed',
  'cash_value',
  'invested_value',
]
const FRACTION_KEYS = [
  'money_weighted_return',
  'baseline_money_weighted_return',
  'max_drawdown',
  'baseline_max_drawdown',
  'time_in_market',
  'baseline_time_in_market',
]
const COUNT_KEYS = ['rule_moves']

describe('BACKTEST_SUMMARY', () => {
  it('covers all 13 fields in the declared order', () => {
    expect(tableKeys).toStrictEqual([...BACKTEST_SUMMARY_KEYS])
    expect(tableKeys).toHaveLength(13)
  })

  it('gives every key a non-empty label', () => {
    for (const key of BACKTEST_SUMMARY_KEYS) {
      expect(BACKTEST_SUMMARY[key].label.trim()).not.toBe('')
    }
  })

  it('gives every key a whole, non-negative digit count', () => {
    for (const key of BACKTEST_SUMMARY_KEYS) {
      const { digits } = BACKTEST_SUMMARY[key]
      expect(Number.isInteger(digits)).toBe(true)
      expect(digits).toBeGreaterThanOrEqual(0)
    }
  })

  it('has no two keys sharing a label, so a table row is unambiguous', () => {
    const labels = BACKTEST_SUMMARY_KEYS.map((key) => BACKTEST_SUMMARY[key].label)
    expect(new Set(labels).size).toBe(labels.length)
  })

  it('partitions into exactly 6 money, 6 fractions and 1 count', () => {
    expect(keysWithUnit('money')).toHaveLength(6)
    expect(keysWithUnit('fraction')).toHaveLength(6)
    expect(keysWithUnit('count')).toHaveLength(1)
    // The three lists are the whole table, with nothing in neither.
    expect([
      ...keysWithUnit('money'),
      ...keysWithUnit('fraction'),
      ...keysWithUnit('count'),
    ]).toHaveLength(13)
  })

  it('names each group, so a reclassification fails here', () => {
    // `rule_moves` as a fraction is the plan's own injected failure (§4.3); `time_in_market` as a
    // money row is the subtler one this catches by name.
    expectSameMembers(keysWithUnit('money'), MONEY_KEYS)
    expectSameMembers(keysWithUnit('fraction'), FRACTION_KEYS)
    expectSameMembers(keysWithUnit('count'), COUNT_KEYS)
    expect(keysWithUnit('fraction')).not.toContain('rule_moves')
    expect(keysWithUnit('money')).not.toContain('time_in_market')
    expect(keysWithUnit('count')).not.toContain('final_value')
  })

  it('has the same key set and order as the committed backtest fixture', () => {
    // The fixture is a recording of `POST /api/markets/sp500/backtest`, so its `summary` object is
    // the wire's own key list in the wire's own order. A field added server-side and forgotten here
    // fails this line rather than surfacing as a blank row on the tab.
    expect(tableKeys).toStrictEqual(Object.keys(contributions.summary))
    expect([...BACKTEST_SUMMARY_KEYS]).toStrictEqual(Object.keys(contributions.summary))
  })
})

describe('formatBacktest', () => {
  it('renders a count as a count, and never as a percent or an amount', () => {
    // The plan's pinned case: `rule_moves: 65` is 65 trades, not 65%, not $65.00.
    expect(formatBacktest('rule_moves', 65, 'USD')).toBe('65')
    expect(formatBacktest('rule_moves', 1234, 'USD')).toBe('1,234')
    expect(formatBacktest('rule_moves', 65, 'USD')).not.toContain('%')
    expect(formatBacktest('rule_moves', 65, 'USD')).not.toContain('$')
  })

  it('renders a fraction as a percent at the key\'s own digit count', () => {
    // `time_in_market` at 0dp is what makes the plan's `0.62 → 62%` true; the fixture's 0.8051
    // reads 81% and the baseline's 1 reads a clean 100%.
    expect(formatBacktest('time_in_market', 0.62, 'USD')).toBe('62%')
    expect(formatBacktest('time_in_market', contributions.summary.time_in_market, 'USD')).toBe('81%')
    expect(formatBacktest('baseline_time_in_market', 1, 'USD')).toBe('100%')
    expect(
      formatBacktest('money_weighted_return', contributions.summary.money_weighted_return, 'USD'),
    ).toBe('11.35%')
    expect(formatBacktest('max_drawdown', contributions.summary.max_drawdown, 'USD')).toBe('-26.05%')
  })

  it('renders money with the currency it was given', () => {
    expect(formatBacktest('final_value', contributions.summary.final_value, 'USD')).toBe(
      '$57,935.53',
    )
    expect(formatBacktest('invested_value', contributions.summary.invested_value, 'USD')).toBe(
      '$53,435.53',
    )
    expect(formatBacktest('total_contributed', contributions.summary.total_contributed, 'USD')).toBe(
      '$28,600.00',
    )
    // The DAX case: the same amount in another currency carries no dollar sign.
    expect(formatBacktest('final_value', 57935.53046174664, 'EUR')).toBe('€57,935.53')
    expect(formatBacktest('final_value', 57935.53046174664, 'EUR')).not.toContain('$')
  })

  it('is the em-dash for a missing value in any unit', () => {
    // Every key, because "not measurable on this history" is a real state for all 13 — `rule_moves`
    // is non-nullable on the wire, and an em-dash here is still the honest answer if it ever is null.
    for (const key of BACKTEST_SUMMARY_KEYS) expect(formatBacktest(key, null, 'USD')).toBe(EM_DASH)
    expect(formatBacktest('final_value', null, 'USD')).not.toContain('$')
  })

  it('renders a zero in each unit as a measurement, not as a missing value', () => {
    expect(formatBacktest('final_value', 0, 'USD')).toBe('$0.00')
    expect(formatBacktest('money_weighted_return', 0, 'USD')).toBe('0.00%')
    expect(formatBacktest('rule_moves', 0, 'USD')).toBe('0')
    for (const key of ['final_value', 'money_weighted_return', 'rule_moves'] as const) {
      expect(formatBacktest(key, 0, 'USD')).not.toBe(EM_DASH)
    }
  })

  it('produces a unit-bearing string for every key from the fixture', () => {
    for (const key of BACKTEST_SUMMARY_KEYS) {
      const text = formatBacktest(key, contributions.summary[key], 'USD')
      expect(text).not.toBe('')
      expect(text).not.toBe(EM_DASH)
      const unit = BACKTEST_SUMMARY[key].unit
      if (unit === 'money') expect(text).toContain('$')
      if (unit === 'fraction') expect(text).toContain('%')
      if (unit === 'count') expect(text).not.toContain('%')
    }
  })
})
