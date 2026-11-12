// The unit table's proof: totality, the 16/2 split, and that it has not drifted from the wire.
//
// Three kinds of assertion, in increasing order of strength:
//
// 1. **Structure** — every `Key` has a non-empty label and a digit count, and the table's key order
//    is `KEYS`' order. `Object.keys` on a `Record<Key, …>` is typed `string[]`, so these compare
//    sequences of strings rather than relying on the compiler.
// 2. **The split itself** — exactly 16 fractions and 2 day counts, and the two day counts are
//    *named*. Asserting only the count would let `current_drawdown` and `percentile` be
//    reclassified while the totals still read 16 and 2.
// 3. **The fixture cross-check** — the key set equals the committed `stats_sp500.json`'s
//    `statistics` keys. That file is a recording of what the backend actually sends, so this is the
//    one assertion that fails when the frontend table falls behind `Key` rather than ahead of it.

import { describe, expect, it } from 'vitest'

import { KEYS, STATISTICS, formatStatistic, type StatisticUnit } from './statistics'
import { EM_DASH } from './numbers'
import statsFixture from '../api/__fixtures__/stats_sp500.json'

/** The keys of `STATISTICS`, in declaration order, as plain strings. */
const tableKeys: string[] = Object.keys(STATISTICS)

/**
 * Assert two name lists hold the same members, ignoring order.
 *
 * Compared as `Set`s rather than sorted copies, for the reason `client.test.ts` gives: `toSorted`
 * is ES2023 and `tsconfig.app.json` targets ES2022, while `Array#sort` is what `.oxlintrc.json`
 * refuses. A set comparison states the intent without a config change or a lint suppression.
 */
function expectSameMembers(actual: readonly string[], expected: readonly string[]): void {
  expect(new Set(actual)).toEqual(new Set(expected))
}

/** Every key whose declared unit is `unit`, in `KEYS` order. */
function keysWithUnit(unit: StatisticUnit): string[] {
  return tableKeys.filter((key) => STATISTICS[key as keyof typeof STATISTICS].unit === unit)
}

describe('STATISTICS', () => {
  it('covers all 18 keys in KEYS order', () => {
    expect(tableKeys).toStrictEqual([...KEYS])
    expect(tableKeys).toHaveLength(18)
  })

  it('gives every key a non-empty label', () => {
    for (const key of KEYS) {
      expect(STATISTICS[key].label.trim()).not.toBe('')
    }
  })

  it('gives every key a whole, non-negative digit count', () => {
    for (const key of KEYS) {
      const { digits } = STATISTICS[key]
      expect(Number.isInteger(digits)).toBe(true)
      expect(digits).toBeGreaterThanOrEqual(0)
    }
  })

  it('has no two keys sharing a label, so a table row is unambiguous', () => {
    const labels = KEYS.map((key) => STATISTICS[key].label)
    expect(new Set(labels).size).toBe(labels.length)
  })

  it('partitions into exactly 16 fractions and 2 day counts', () => {
    expect(keysWithUnit('fraction')).toHaveLength(16)
    expect(keysWithUnit('day_count')).toHaveLength(2)
    // The two lists are the whole table, with nothing in neither.
    expect([...keysWithUnit('fraction'), ...keysWithUnit('day_count')]).toHaveLength(18)
  })

  it('names the two day counts, so a reclassification fails here', () => {
    expectSameMembers(keysWithUnit('day_count'), ['all_time_high_age', 'longest_underwater'])
  })

  it('agrees with the backend CLI, which classifies the same two keys as day counts', () => {
    // `analysis/cli.py`: DAY_STAT_KEYS = {"all_time_high_age", "longest_underwater"}, and its
    // PERCENT_STAT_KEYS holds the remaining 16. Spelled out rather than imported, because this is
    // the cross-language pin: the constant is the thing being compared against.
    expectSameMembers(keysWithUnit('day_count'), ['all_time_high_age', 'longest_underwater'])
    expect(keysWithUnit('day_count')).not.toContain('current_drawdown')
    expect(keysWithUnit('fraction')).toContain('percentile')
  })

  it('has the same key set as the committed stats fixture', () => {
    // The fixture is a recording of `GET /api/markets/sp500/stats`, so its `statistics` object is
    // the wire's own key list. A key added server-side and forgotten here fails this line.
    expectSameMembers(tableKeys, Object.keys(statsFixture.statistics))
  })
})

describe('formatStatistic', () => {
  it('renders a fraction as a percent, at the key\'s own digit count', () => {
    // `0.9967380798969072` is the committed fixture's percentile; the plan pins it at 1dp.
    expect(formatStatistic('percentile', statsFixture.statistics.percentile)).toBe('99.7%')
    expect(formatStatistic('current_drawdown', statsFixture.statistics.current_drawdown)).toBe(
      '-3.81%',
    )
    expect(formatStatistic('deepest_drawdown', statsFixture.statistics.deepest_drawdown)).toBe(
      '-86.19%',
    )
    expect(formatStatistic('trend_deviation', 0.7190811704385214)).toBe('71.91%')
    expect(formatStatistic('share_underwater', 0.9658266408197175)).toBe('96.6%')
    expect(formatStatistic('cagr', 0.06315107573149503)).toBe('6.32%')
  })

  it('renders a day count as days, and never as a percent', () => {
    expect(formatStatistic('longest_underwater', statsFixture.statistics.longest_underwater)).toBe(
      '9,137 days',
    )
    expect(formatStatistic('all_time_high_age', statsFixture.statistics.all_time_high_age)).toBe(
      '35 days',
    )
    for (const key of ['longest_underwater', 'all_time_high_age'] as const) {
      expect(formatStatistic(key, 9137)).not.toContain('%')
    }
  })

  it('is the em-dash for a missing value in either unit', () => {
    expect(formatStatistic('percentile', null)).toBe(EM_DASH)
    expect(formatStatistic('longest_underwater', null)).toBe(EM_DASH)
    // Every key, because "not measurable on this history" is a real state for all 18.
    for (const key of KEYS) expect(formatStatistic(key, null)).toBe(EM_DASH)
  })

  it('renders zero as a measurement, not as a missing value', () => {
    expect(formatStatistic('current_drawdown', 0)).toBe('0.00%')
    expect(formatStatistic('longest_underwater', 0)).toBe('0 days')
    expect(formatStatistic('longest_underwater', 0)).not.toBe(EM_DASH)
  })

  it('produces a non-empty, unit-bearing string for every key from the fixture', () => {
    for (const key of KEYS) {
      const text = formatStatistic(key, statsFixture.statistics[key])
      expect(text).not.toBe('')
      expect(text).not.toBe(EM_DASH)
      const suffix = STATISTICS[key].unit === 'day_count' ? ' day' : '%'
      expect(text).toContain(suffix)
    }
  })
})
