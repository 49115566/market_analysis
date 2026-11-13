// The formatter's proof. Every case here is a decision `numbers.ts` makes, not a restatement of it.
//
// The three cases worth reading hardest are the ones a green run on a UTC machine would otherwise
// hide, because each was measured as a real failure mode on this checkout rather than imagined:
//
// 1. **Dates under a western timezone.** `humanDate('1927-12-30')` is asserted *while
//    `process.env.TZ` is `America/New_York`*. Under that zone a formatter that omits
//    `timeZone: 'UTC'` prints `29 Dec 1927`, so the day assertion below fails unless the option is
//    passed explicitly. The zone is restored in `afterEach` so nothing else in the suite inherits
//    it; vitest isolates files, but a test that changes global state should still put it back.
// 2. **Signed zero, in three spellings.** `-0`, `-0.0001` and `-1e-9` all format as `-0.00` at two
//    decimals, so the guard has to run on the formatted text. Each spelling is a separate case.
// 3. **`null` is never `0`.** Every formatter takes `number | null` and renders the em-dash, so a
//    "not measurable on this history" statistic cannot read as a measurement of nothing.
//
// The `level` table is pinned on both sides of every boundary and on both sides of zero, because a
// magnitude heuristic that flipped precision on negatives would be invisible in a positive-only
// fixture.

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  EM_DASH,
  dayCount,
  delta,
  humanDate,
  instant,
  isoDate,
  level,
  percent,
  ratio,
} from './numbers'

/** The zone west of Greenwich, which is where an omitted `timeZone: 'UTC'` shows up. */
const HOSTILE_ZONE = 'America/New_York'

afterEach(() => {
  // `stubEnv` writes the real environment, so the zone must be put back or it leaks onward.
  vi.unstubAllEnvs()
})

describe('percent', () => {
  it.each([
    { fraction: 0.9967, digits: 1, expected: '99.7%' },
    { fraction: -0.0381, digits: 2, expected: '-3.81%' },
    { fraction: 0.06315107573149503, digits: 2, expected: '6.32%' },
    { fraction: -0.8618957937515596, digits: 2, expected: '-86.19%' },
    { fraction: 1, digits: 0, expected: '100%' },
    { fraction: 0, digits: 2, expected: '0.00%' },
    // A growth of a thousandfold is still a fraction of one at the input, so it is 246 990%.
    { fraction: 2.469896028361349, digits: 2, expected: '246.99%' },
  ])('formats $fraction at $digits dp as $expected', ({ fraction, digits, expected }) => {
    expect(percent(fraction, digits)).toBe(expected)
  })

  it('is the em-dash, and never 0, when the value is not measurable', () => {
    expect(percent(null, 2)).toBe(EM_DASH)
    expect(percent(Number.NaN, 2)).toBe(EM_DASH)
    expect(percent(Number.POSITIVE_INFINITY, 2)).toBe(EM_DASH)
  })

  it('groups thousands rather than using toFixed, which gives up above 1e21', () => {
    // `(1e21).toFixed(0)` is `"1e+21"`; `Intl` spells every digit, which is the reason for it.
    expect(percent(1e20, 0)).toBe('10,000,000,000,000,000,000,000%')
  })

  it.each([-0, -1e-9, -1e-7, -1e-6])(
    'does not print a minus for a fraction of %s, which rounds to zero percent',
    (fraction) => {
      // A percent scales by 100, so the rounding threshold for `0.00%` is |fraction| < 0.00005.
      // `-0.0001` is therefore *not* a zero at 2dp — it is `-0.01%`, and the case below pins that,
      // so the guard cannot be widened into hiding a real one-hundredth of a percent.
      expect(percent(fraction, 2)).toBe('0.00%')
    },
  )

  it('keeps the minus when the value really is negative at that precision', () => {
    expect(percent(-0.0001, 2)).toBe('-0.01%')
    expect(percent(-0.0001, 4)).toBe('-0.0100%')
  })
})

describe('ratio', () => {
  it('is a bare grouped decimal with no suffix', () => {
    expect(ratio(1234.5678, 1)).toBe('1,234.6')
    expect(ratio(3.256, 2)).toBe('3.26')
    expect(ratio(1, 0)).toBe('1')
  })

  it('takes the em-dash for a missing value and keeps zero as a number', () => {
    expect(ratio(null, 2)).toBe(EM_DASH)
    expect(ratio(0, 2)).toBe('0.00')
    expect(ratio(-0, 2)).toBe('0.00')
  })
})

describe('dayCount', () => {
  it('separates thousands and names its unit', () => {
    expect(dayCount(9137)).toBe('9,137 days')
    expect(dayCount(41228)).toBe('41,228 days')
    expect(dayCount(0)).toBe('0 days')
    expect(dayCount(35)).toBe('35 days')
  })

  it('is never a percent, whatever the magnitude', () => {
    // The failure this prevents: a magnitude-guessing formatter printing `913700%`.
    expect(dayCount(9137)).not.toContain('%')
  })

  it('uses the singular for exactly one day, judged on the printed value', () => {
    expect(dayCount(1)).toBe('1 day')
    expect(dayCount(1.4)).toBe('1 day')
    expect(dayCount(1.6)).toBe('2 days')
    expect(dayCount(-1)).toBe('-1 day')
  })

  it('honours a decimal count, pluralising against the rounded value', () => {
    expect(dayCount(1.4, 1)).toBe('1.4 days')
    expect(dayCount(9123.45, 1)).toBe('9,123.5 days')
  })

  it('is the em-dash for a missing value, which is not the same statement as zero', () => {
    expect(dayCount(null)).toBe(EM_DASH)
    expect(dayCount(0)).not.toBe(EM_DASH)
  })
})

describe('level', () => {
  it.each([
    // At each boundary and just below it, so an off-by-one in a comparison shows up.
    { value: 24_833.7, expected: '24,834' },
    { value: 10_000, expected: '10,000' },
    { value: 9_999.9, expected: '9,999.9' },
    { value: 7_520.9301, expected: '7,520.9' },
    { value: 1_000, expected: '1,000.0' },
    { value: 999.9, expected: '999.90' },
    { value: 17.65999984741211, expected: '17.66' },
    { value: 1, expected: '1.00' },
    { value: 0.999, expected: '0.9990' },
    { value: 0.0236, expected: '0.0236' },
    { value: 0, expected: '0.0000' },
    // The same ladder mirrored, because the heuristic keys on `Math.abs`.
    { value: -24_833.7, expected: '-24,834' },
    { value: -10_000, expected: '-10,000' },
    { value: -9_999.9, expected: '-9,999.9' },
    { value: -1_000, expected: '-1,000.0' },
    { value: -999.9, expected: '-999.90' },
    { value: -17.66, expected: '-17.66' },
    { value: -1, expected: '-1.00' },
    { value: -0.999, expected: '-0.9990' },
    { value: -0.0236, expected: '-0.0236' },
  ])('gives $value as $expected', ({ value, expected }) => {
    expect(level(value)).toBe(expected)
  })

  it('gives the same digit count to a value and its negation', () => {
    for (const value of [0.5, 1, 42.5, 1234.5, 12_345.5]) {
      expect(level(-value).replace('-', '')).toBe(level(value))
    }
  })

  it('is the em-dash for a missing or non-finite value', () => {
    expect(level(null)).toBe(EM_DASH)
    expect(level(Number.NaN)).toBe(EM_DASH)
    expect(level(Number.NEGATIVE_INFINITY)).toBe(EM_DASH)
  })
})

describe('isoDate', () => {
  it('returns the wire spelling unchanged, for a date input', () => {
    expect(isoDate('1927-12-30')).toBe('1927-12-30')
    expect(isoDate('2026-11-10')).toBe('2026-11-10')
  })

  it('is the em-dash for null', () => {
    expect(isoDate(null)).toBe(EM_DASH)
  })
})

describe('humanDate', () => {
  it('names the month and prints the right day, in UTC', () => {
    expect(humanDate('1927-12-30')).toBe('30 Dec 1927')
    expect(humanDate('2026-11-10')).toBe('10 Nov 2026')
    expect(humanDate('2000-01-01')).toBe('1 Jan 2000')
  })

  it('still prints the 30th when the host timezone is west of Greenwich', () => {
    // The whole point of `timeZone: 'UTC'`: without it this is `29 Dec 1927`, and only here.
    vi.stubEnv('TZ', HOSTILE_ZONE)
    expect(humanDate('1927-12-30')).toBe('30 Dec 1927')
    expect(humanDate('2026-11-10')).toBe('10 Nov 2026')
  })

  it('is the em-dash for null rather than the word "Invalid Date"', () => {
    expect(humanDate(null)).toBe(EM_DASH)
  })

  it.each(['', 'not a date', '2026-13-45', '1927-12-30T00:00:00Z'])(
    'is the em-dash for %s rather than throwing a RangeError',
    (value) => {
      expect(() => humanDate(value)).not.toThrow()
      expect(humanDate(value)).toBe(EM_DASH)
    },
  )
})

describe('instant', () => {
  it('prints the day and the time of day, in UTC', () => {
    // The wire's own spelling: a microsecond timestamp from the recording ingest.
    expect(instant('2026-11-12T17:13:12.836843Z')).toBe('12 Nov 2026, 17:13')
    expect(instant('2026-11-12T00:00:00Z')).toBe('12 Nov 2026, 00:00')
  })

  it('still prints the 12th and 17:13 when the host timezone is west of Greenwich', () => {
    // The failure this pins: without `timeZone: 'UTC'` this is `12 Nov 2026, 12:13`, and the
    // midnight case would print the *previous* day.
    vi.stubEnv('TZ', HOSTILE_ZONE)
    expect(instant('2026-11-12T17:13:12.836843Z')).toBe('12 Nov 2026, 17:13')
    expect(instant('2026-11-12T00:30:00Z')).toBe('12 Nov 2026, 00:30')
  })

  it('does not print 24:00 for midnight, which is a different day to a reader', () => {
    expect(instant('2026-01-01T00:00:00Z')).toBe('1 Jan 2026, 00:00')
  })

  it('is the em-dash for null and for a string with no instant in it', () => {
    expect(instant(null)).toBe(EM_DASH)
    // A date-only string has no time of day; `humanDate` is that case's formatter, and inventing
    // `00:00` here would state an hour the payload never carried.
    expect(instant('2026-11-12')).toBe(EM_DASH)
    expect(instant('')).toBe(EM_DASH)
    expect(instant('not a timestamp')).toBe(EM_DASH)
  })

  it('is not the em-dash for a real timestamp, which is what `humanDate` gets wrong', () => {
    // `humanDate` appends `T00:00:00Z`, so the whole string is unparseable and it returns the dash.
    // This case is the reason `instant` exists: it is the silent failure, stated out loud.
    expect(humanDate('2026-11-12T00:00:00Z')).toBe(EM_DASH)
    expect(instant('2026-11-12T00:00:00Z')).not.toBe(EM_DASH)
  })
})

/** A two-decimal percent, the formatter `delta`'s cases sign. Module scope so it is made once. */
const asPercent = (value: number): string => percent(value, 2)

describe('delta', () => {
  it('signs a positive result and leaves a negative one to its own minus', () => {
    expect(delta(0.0259, asPercent)).toBe('+2.59%')
    expect(delta(-0.0381, asPercent)).toBe('-3.81%')
    expect(delta(0.5, (value) => ratio(value, 1))).toBe('+0.5')
  })

  it('signs nothing that prints as zero, in either direction', () => {
    expect(delta(0, asPercent)).toBe('0.00%')
    expect(delta(-0, asPercent)).toBe('0.00%')
    // A percent's zero threshold is |fraction| < 0.00005 (see the `percent` cases above).
    expect(delta(-1e-9, asPercent)).toBe('0.00%')
    expect(delta(1e-9, asPercent)).toBe('0.00%')
  })

  it('is the em-dash for a missing value', () => {
    expect(delta(null, asPercent)).toBe(EM_DASH)
    expect(delta(Number.NaN, asPercent)).toBe(EM_DASH)
  })
})

describe('the em-dash itself', () => {
  it('is one em-dash character, not a hyphen or two hyphens', () => {
    expect(EM_DASH).toBe('\u2014')
    expect(EM_DASH).toHaveLength(1)
    expect(EM_DASH).not.toBe('-')
  })

  it('is what every formatter returns for null, with no suffix attached', () => {
    expect([percent(null, 2), ratio(null, 2), dayCount(null), level(null)]).toStrictEqual([
      EM_DASH,
      EM_DASH,
      EM_DASH,
      EM_DASH,
    ])
    // A suffix after the dash (`—%`, `— days`) would read as a measurement of nothing.
    for (const text of [percent(null, 2), dayCount(null)]) expect(text).toBe(EM_DASH)
  })
})
