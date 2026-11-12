// The money formatter's proof: a small, fixed set of exact strings rather than a sweep.
//
// Per the plan's R9: `Intl` currency output depends on the ICU a runtime ships, so each case here
// pins an output the approved plan names. A runtime with a thinner ICU then fails one readable
// assertion instead of dozens, and a change to the symbol, the placement or the digit count is
// visible in the diff rather than hidden inside a total.
//
// Four cases carry a decision rather than restating the implementation:
//
// 1. **`$1,234.50`, not `US$1,234.50`.** `en-GB`'s default currency display for USD is the
//    disambiguated `US$`; only `currencyDisplay: 'narrowSymbol'` gives the pinned string. This is
//    the assertion that holds that option in place.
// 2. **`-$1,234.50`.** The minus sits outside the symbol. This is the case that rules out building
//    money as `${symbol}${ratio(…)}`, which would spell `$-1,234.50`.
// 3. **`-0.0001` is `$0.00`.** The signed-zero guard, in money's own spelling: `Intl` prints
//    `-$0.00` for it, and a loss rounded away is not a loss.
// 4. **`'US'` neither throws nor prints a symbol.** "Falling back to a plain number rather than
//    throwing when the currency is unfamiliar" is asserted as both halves — `not.toThrow()` and the
//    bare amount — because a passing string alone would not prove the absence of the throw.
//
// The em-dash is imported from `numbers.ts` rather than spelled here, so the suite says there is one
// glyph even if the glyph changes.

import { describe, expect, it } from 'vitest'

import { EM_DASH } from './numbers'
import { money } from './money'

describe('money', () => {
  it('renders an amount with its symbol, grouped, at two decimals', () => {
    // The plan's pinned string: `US$1,234.50` if `currencyDisplay` were dropped.
    expect(money(1234.5, 'USD')).toBe('$1,234.50')
    expect(money(57935.53046174664, 'USD')).toBe('$57,935.53')
  })

  it('names the currency it was given, and never stamps a dollar on another one', () => {
    expect(money(1234.5, 'EUR')).toBe('€1,234.50')
    expect(money(1234.5, 'GBP')).toBe('£1,234.50')
    // The DAX case: a `$` on a EUR series is a fabricated unit, which is D7's whole argument.
    expect(money(1234.5, 'EUR')).not.toContain('$')
    expect(money(1234.5, 'GBP')).not.toContain('$')
  })

  it('puts the minus outside the symbol', () => {
    // The case that rules out `${symbol}${ratio(…)}`, which would print `$-1,234.50`.
    expect(money(-1234.5, 'USD')).toBe('-$1,234.50')
    expect(money(-1234.5, 'EUR')).toBe('-€1,234.50')
  })

  it('does not print a minus for an amount that rounds to zero', () => {
    // `Intl` gives `-$0.00` here; the guard runs on the formatted text, not on the input.
    expect(money(-0.0001, 'USD')).toBe('$0.00')
    expect(money(-0.0001, 'USD')).not.toBe('-$0.00')
    expect(money(-0, 'USD')).toBe('$0.00')
  })

  it('is the shared em-dash when the amount is not measurable, and never a zero', () => {
    expect(money(null, 'USD')).toBe(EM_DASH)
    expect(money(Number.NaN, 'USD')).toBe(EM_DASH)
    expect(money(Number.POSITIVE_INFINITY, 'USD')).toBe(EM_DASH)
    expect(money(Number.NEGATIVE_INFINITY, 'USD')).toBe(EM_DASH)
    expect(money(null, 'USD')).not.toContain('$')
  })

  it('renders zero as a measurement, not as a missing value', () => {
    expect(money(0, 'USD')).toBe('$0.00')
    expect(money(0, 'USD')).not.toBe(EM_DASH)
  })

  it('honours the digit count it is given', () => {
    expect(money(1234.5, 'USD', 0)).toBe('$1,235')
    expect(money(1234.5, 'USD', 4)).toBe('$1,234.5000')
  })

  it('falls back to a plain number, without throwing, for a malformed currency code', () => {
    // Measured: `'US'`, `'USDD'` and `''` all raise `RangeError: Invalid currency code`, which must
    // not escape into a React render. The amount is still a fact, so it prints bare.
    expect(() => money(1234.5, 'US')).not.toThrow()
    expect(money(1234.5, 'US')).toBe('1,234.50')
    expect(money(1234.5, 'US')).not.toContain('$')
    expect(money(-1234.5, 'US')).toBe('-1,234.50')
    expect(money(null, 'US')).toBe(EM_DASH)
  })

  it('prints a well-formed unknown code as itself rather than as a bare number', () => {
    // `Intl` accepts any three letters, so the catch above is never reached: `XYZ` has no symbol and
    // the formatter says so, which is the honest answer. The space is `Intl`'s own unit separator
    // (U+00A0), so the assertion is on content rather than on that character.
    const text = money(1234.5, 'XYZ')
    expect(text).toContain('XYZ')
    expect(text).toContain('1,234.50')
  })
})
