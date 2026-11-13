// The one place a number becomes text.
//
// Nobody outside this module calls `Intl`, `toFixed`, `toLocaleString` or `new Date` — with **one
// named exception**: `format/money.ts` constructs its own `Intl.NumberFormat` with
// `style: 'currency'`. A currency symbol, its placement relative to the digits and its position
// relative to a minus are the formatter's own job, and nothing here can express them: `ratio`
// prints `-1,234.50`, so `${symbol}${ratio(…)}` would spell `$-1,234.50`. That exception formats
// through this module — `EM_DASH`, `isMeasurable`, `withoutSignedZero`, `ratio` and this file's
// `en-GB` locale literal — so it is one extra call site, not a second policy.
//
// That is the rule the file exists for: locale, grouping, the em-dash, the signed-zero guard and
// the UTC timezone are decided once, here, and every call site gets the same answer. Phase 6's
// screens, the chart tooltip, phase 7's statistic block and the backtest's money amounts all read
// from these functions.
//
// Three hazards, each measured on this checkout (Node 24.18.0) rather than assumed:
//
// 1. **Negative zero is real, and there are three spellings of it.** `Intl.NumberFormat` prints
//    `-0.00` for `-0`, and also for `-0.0001` and `-1e-9` — values that are *not* `-0` but round
//    to it at two decimals. So the guard cannot be `value === 0` before formatting: it has to run
//    on the formatted text. `withoutSignedZero` below is therefore applied after every format,
//    including inside `delta`, and it is why no formatter can print `-0.00%` or `+0.00`.
//
// 2. **A date is a day, and only a timezone makes it one.** With `TZ=America/New_York`,
//    `Intl.DateTimeFormat('en-GB', {day, month, year}).format(new Date('1927-12-30T00:00:00Z'))`
//    prints **`29 Dec 1927`** — a whole day off, silently, on some machines only. Every date
//    formatter here passes `timeZone: 'UTC'` explicitly, and `numbers.test.ts` asserts the result
//    *under* `America/New_York` so the omission fails there instead of on a user's laptop.
//
// 3. **`Intl` throws on an unparseable date** (`RangeError: Invalid time value`) and prints `NaN`
//    / `∞` for non-finite numbers. The wire already normalises those to `null` (`FiniteFloat`), so
//    a value arriving non-finite is a bug upstream; the honest rendering is still the em-dash
//    rather than a thrown exception inside React. `isMeasurable` is the single predicate behind
//    that decision, so `null`, `undefined`, `NaN` and `±Infinity` all take the same branch.
//
// The em-dash deliberately differs from the backend CLI's ASCII `-` (`analysis/cli.py`'s `MISSING`):
// a terminal that lacks the glyph turns a real dash into mojibake, while a browser has the font.
// That divergence is a rendering choice, not a disagreement about what "not measurable" means.

import type { IsoDate } from '../api/types'

/**
 * What "not measurable" looks like on screen: an em-dash, never `0`, never an empty string.
 *
 * Exported because callers that lay out their own markup (a table cell, a chart tooltip) need the
 * same glyph as this module, and a second spelling of it is exactly the drift this file prevents.
 */
export const EM_DASH = '\u2014'

/**
 * The one locale. `en-GB` groups thousands with `,`, writes decimals with `.` and spells a date
 * `30 Dec 1927` — day first, month named, so it cannot be misread as `12/30`.
 */
const LOCALE = 'en-GB'

/** Any digit that is not zero, used to decide whether a formatted number means anything. */
const NONZERO_DIGIT = /[1-9]/

/** The single `Intl.NumberFormat` call site: fixed decimals, locale grouping, nothing else. */
function formatFixed(value: number, digits: number): string {
  return new Intl.NumberFormat(LOCALE, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value)
}

/**
 * Drop a leading minus when nothing but zeros follows it.
 *
 * Applied *after* formatting, because `-0.0001` is not `-0` yet still formats as `-0.00`. Without
 * this, a drawdown that has recovered to nothing reads as a loss.
 *
 * Exported for `format/money.ts`, which formats with `Intl`'s currency style rather than through
 * `formatFixed` and so must apply this guard to its own text: `-0.0001` USD is `-$0.00` unguarded.
 * The alternative — pushing currency symbols into this module — would put a per-currency parameter
 * on `ratio`, which prints a bare number on purpose.
 */
export function withoutSignedZero(text: string): string {
  if (!text.startsWith('-') || NONZERO_DIGIT.test(text)) return text
  return text.slice(1)
}

/**
 * Whether a value is a number this module can measure: finite, and not `null`/`undefined`.
 *
 * Exported for the same reason: every formatter here and `format/money.ts` take `number | null`
 * and must agree on what "not measurable" means, so the em-dash has one branch rather than two.
 */
export function isMeasurable(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

/**
 * Parse an `YYYY-MM-DD` string as midnight UTC, or `null` if it does not parse.
 *
 * The `T00:00:00Z` suffix is what makes the string a UTC instant rather than a local one; the
 * validity check is what keeps `Intl`'s `RangeError` out of the render path.
 */
function isoDateToUtc(value: IsoDate): Date | null {
  const date = new Date(`${value}T00:00:00Z`)
  return Number.isNaN(date.getTime()) ? null : date
}

/**
 * A fraction as a percentage: `percent(0.9967, 1)` → `99.7%`, `percent(-0.0381, 2)` → `-3.81%`.
 *
 * `null` (or a non-finite value) is the em-dash. The digit count is the caller's because it is a
 * per-statistic decision — phase 6's `statistics.ts` owns it, and no call site chooses it here.
 */
export function percent(fraction: number | null, digits: number): string {
  if (!isMeasurable(fraction)) return EM_DASH
  return `${withoutSignedZero(formatFixed(fraction * 100, digits))}%`
}

/**
 * A bare fixed-decimal number, grouped and unsigned: `ratio(1234.5678, 1)` → `1,234.6`.
 *
 * No `×` and no suffix on purpose: a multiple is a label's business ("price / earnings" reads
 * better than "3.26×"), and appending a glyph here would force it on every caller.
 */
export function ratio(value: number | null, digits: number): string {
  if (!isMeasurable(value)) return EM_DASH
  return withoutSignedZero(formatFixed(value, digits))
}

/**
 * A day count with its unit: `dayCount(9137)` → `9,137 days`, `dayCount(1)` → `1 day`.
 *
 * The singular is chosen from the *rounded* value, so the word always agrees with the number
 * printed beside it (`dayCount(1.4)` prints `1 day`, never `1 days`). `0` is a measurement and
 * prints as `0 days`; only `null` is the em-dash.
 */
export function dayCount(days: number | null, digits = 0): string {
  if (!isMeasurable(days)) return EM_DASH
  const scale = 10 ** digits
  const roundsToOne = Math.round(Math.abs(days) * scale) / scale === 1
  return `${withoutSignedZero(formatFixed(days, digits))} ${roundsToOne ? 'day' : 'days'}`
}

/**
 * A price-like level, with decimals chosen from its own magnitude.
 *
 * | magnitude | decimals | example |
 * | --- | --- | --- |
 * | ≥ 10 000 | 0 | `24,833` |
 * | ≥ 1 000 | 1 | `7,520.9` |
 * | ≥ 1 | 2 | `17.66` |
 * | < 1 | 4 | `0.0236` |
 *
 * Keyed on `Math.abs`, so `-17.66` and `17.66` carry the same precision. This is the module's only
 * magnitude heuristic, and the boundaries are pinned by `numbers.test.ts` on both sides of zero.
 */
export function level(value: number | null): string {
  if (!isMeasurable(value)) return EM_DASH
  const magnitude = Math.abs(value)
  let digits = 4
  if (magnitude >= 10_000) digits = 0
  else if (magnitude >= 1_000) digits = 1
  else if (magnitude >= 1) digits = 2
  return withoutSignedZero(formatFixed(value, digits))
}

/**
 * The wire's own `YYYY-MM-DD` spelling, unchanged — the form `<input type="date">` expects.
 *
 * It exists so no call site spells a date itself, and returns the string rather than a `Date` for
 * the reason `api/types.ts` gives: a `Date` would reintroduce the timezone hazard at every
 * boundary for nothing.
 */
export function isoDate(value: IsoDate | null): string {
  return value === null ? EM_DASH : value
}

/**
 * A date as a person reads it, in UTC: `humanDate('1927-12-30')` → `30 Dec 1927`.
 *
 * `timeZone: 'UTC'` is load-bearing. Without it the same input prints `29 Dec 1927` on a machine
 * west of Greenwich, because midnight UTC is the previous evening locally — measured, and the
 * reason `numbers.test.ts` asserts this under `TZ=America/New_York`.
 *
 * An unparseable string is the em-dash: `Intl` throws a `RangeError` otherwise, and a bad date
 * from the wire must not take the component down with it.
 */
export function humanDate(value: IsoDate | null): string {
  if (value === null) return EM_DASH
  const parsed = isoDateToUtc(value)
  if (parsed === null) return EM_DASH
  return new Intl.DateTimeFormat(LOCALE, {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(parsed)
}

/**
 * A recording timestamp as a person reads it, in UTC, with its time of day:
 * `instant('2026-11-12T17:13:12.836843Z')` → `12 Nov 2026, 17:13`.
 *
 * **Not `humanDate`.** That function appends `T00:00:00Z` to its argument, so a full timestamp is
 * unparseable and it returns the em-dash — silently, and a test asserting the dash would pass. A
 * day and an instant are different facts, so they are different formatters.
 *
 * The time of day is load-bearing when it exists: `last_refresh_at` is when the ingest last wrote
 * the row, and truncating to the day would make two refreshes on one day look like one. `hourCycle:
 * 'h23'` is what makes midnight `00:00` rather than `24:00`, and `timeZone: 'UTC'` is the same
 * load-bearing option `humanDate` carries (measured: without it `17:13Z` prints as `12:13` in New
 * York, and a `00:30Z` recording as the *previous* day).
 *
 * A date-only string is the em-dash on purpose: it has no instant in it, and printing `00:00` would
 * invent an hour the wire never carried. `humanDate` is that case's formatter.
 */
export function instant(value: string | null): string {
  if (value === null || !value.includes('T')) return EM_DASH
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return EM_DASH
  return new Intl.DateTimeFormat(LOCALE, {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'UTC',
  }).format(parsed)
}

/**
 * A change, signed: `delta(0.0259, (v) => percent(v, 2))` → `+2.59%`, `delta(-0.0381, …)` → `-3.81%`.
 *
 * The formatter is a parameter so a caller signs whatever unit it is displaying without this module
 * growing a variant per unit. A value that formats to zero gets **no** sign at all — `+0.00%` and
 * `-0.00%` both claim a direction the number does not have, and the negative spelling is the
 * `-0.0001` trap above.
 */
export function delta(value: number | null, format: (value: number) => string): string {
  if (!isMeasurable(value)) return EM_DASH
  const text = withoutSignedZero(format(value))
  return NONZERO_DIGIT.test(text) && !text.startsWith('-') ? `+${text}` : text
}
