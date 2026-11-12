// An amount of money in a named currency — the one place a portfolio value becomes text.
//
// `numbers.ts`'s `level` prints `57,935.5`: adaptive decimals, no symbol. That is right for an
// index level and wrong for a portfolio's final value, where `57,935.53` with no currency is a
// number whose unit the reader has to guess and `$` on a DAX backtest is a unit that was
// fabricated in the browser. So the currency is a **required** parameter, never inferred and never
// defaulted: a call site that cannot name the currency cannot print an amount.
//
// This is the second `Intl` call site in the codebase and the one exception `numbers.ts`'s header
// names. The reason it needs its own formatter rather than composition is measured: `ratio(-1234.5,
// 2)` is `-1,234.50`, so `${symbol}${ratio(…)}` spells `$-1,234.50` — sign on the wrong side of the
// symbol. `style: 'currency'` gets that placement right, and it also gets the grouping. Everything
// else here is delegated back to `numbers.ts`: `EM_DASH`, `isMeasurable`, `withoutSignedZero` and
// `ratio`, so the em-dash and the signed-zero guard have one spelling each.
//
// Four decisions worth reading before using this:
//
// 1. **`currencyDisplay: 'narrowSymbol'` is load-bearing, not a nicety.** Under `en-GB`,
//    `Intl.NumberFormat`'s default currency display prints `US$1,234.50`, and the approved plan pins
//    `$1,234.50`. `narrowSymbol` buys that and loses disambiguation — `$` is USD, CAD and AUD, `¥`
//    is JPY and CNY — so the currency code must be printed in the assumptions block beside any
//    amount this renders. Across the 21 curated markets the spread is USD, EUR, GBP and JPY, so no
//    collision is live today; that is a fact about the catalogue, not about this function.
//
// 2. **The digits are fixed, whatever the currency's minor unit.** 2 by default, which is the
//    backend CLI's `:,.2f` and what makes `57935.53046174664` read `$57,935.53`. A JPY series
//    therefore prints `¥57,935.53` although yen has no minor unit — a per-currency CLDR rule would
//    be a hidden rule no test could state, so it is accepted and written down here instead.
//
// 3. **An unfamiliar currency falls back to a plain number rather than throwing.** `Intl` throws a
//    `RangeError` only for a *malformed* code (`'US'`, `'USDD'`, `''`, `'US D'`); the catch below
//    renders `ratio(amount, digits)` — grouped, correctly signed, digit-for-digit the same, with no
//    symbol and no code, because inventing either would be worse than printing a bare amount. But
//    `Intl` does **not** throw for a well-formed code it has no symbol for: `'XYZ'` prints
//    `XYZ 1,234.50` (honest — it says which currency it could not name) and `'XXX'`, ISO 4217's "no
//    currency", prints `¤1,234.50`. The `¤` case is accepted rather than special-cased: no market in
//    the registry carries `XXX`, and guessing at the placeholder would put a rule here that the
//    wire never exercises.
//
// 4. **`money(value, meta.currency)` is the wrong call under a USD view, and nothing here can stop
//    it.** `view.currency === 'usd'` converts the *values* server-side (`analysis/cli.py`) but
//    `schemas.MetaOut.from_meta` passes `meta.currency` through unchanged, so a EUR series viewed in
//    dollars still reports `meta.currency: 'EUR'` beside dollar amounts. The currency to pass is the
//    series' own unless the view converted it, in which case it is `'USD'`. That resolution belongs
//    to the tab that owns the view (milestone 8); what this layer can do is refuse to guess, which
//    is why the code is a parameter rather than something read off `meta` here.

import { EM_DASH, isMeasurable, ratio, withoutSignedZero } from './numbers'

/**
 * The same locale `numbers.ts` formats with — `en-GB` groups thousands with `,` and writes decimals
 * with `.`. Spelled again rather than imported because `numbers.ts` keeps `LOCALE` private and this
 * milestone widened that module by exactly two exports; the value, not the binding, is what has to
 * agree, and `money.test.ts`'s pinned strings are what would catch a drift.
 */
const LOCALE = 'en-GB'

/**
 * An amount in a named currency: `money(1234.5, 'USD')` → `$1,234.50`,
 * `money(57935.53046174664, 'USD')` → `$57,935.53`, `money(-1234.5, 'USD')` → `-$1,234.50`.
 *
 * `null` — and `NaN`/`±Infinity`, which the wire normalises away and so mean a bug upstream — is
 * the shared em-dash, never `$0.00`: "not measurable on this history" is not a portfolio worth
 * nothing. `0` is a measurement and prints `$0.00`.
 *
 * A malformed currency code does not throw; it prints the amount alone (`1,234.50`). A well-formed
 * code with no symbol prints the code itself (`XYZ 1,234.50`) — see the header.
 *
 * The `digits` default of 2 is the CLI's own precision for money, and the one place that decides it
 * for the backtest summary is `format/backtest.ts`'s table, not this function's call sites.
 */
export function money(amount: number | null, currency: string, digits = 2): string {
  if (!isMeasurable(amount)) return EM_DASH
  try {
    return withoutSignedZero(
      new Intl.NumberFormat(LOCALE, {
        style: 'currency',
        currency,
        currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      }).format(amount),
    )
  } catch {
    // A malformed code is `RangeError: Invalid currency code`. The amount is still a fact, so it is
    // printed bare rather than replaced by the em-dash: the value is measurable, the unit is not.
    return ratio(amount, digits)
  }
}
