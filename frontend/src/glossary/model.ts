// The explanation model: what an explanation *is*, how one is addressed, and why none can be
// missing.
//
// The project description asks for an explanation beside every number and every control, and asks
// each one for three things: what it is, what a high or low value suggests, and what it does *not*
// tell you. This module is the shape of that requirement and nothing else; the words live in
// `entries.ts`, one entry per member of every closed vocabulary `api/types.ts` mirrors.
//
// Three decisions hold this together, and each is enforced by the type rather than by a test:
//
// 1. **`Explanation` has three prose sections and the third is not optional** (plan D11). A model
//    with an optional caveat is the failure mode the requirement exists to prevent: a two-field
//    entry reads as complete and quietly drops the sentence about what the number cannot say. Here
//    a missing `caveat` is a compile error, and so is a `caveat` of `''` only if the author lies —
//    which is why `model.test.ts` also holds a length floor.
//
// 2. **The record types are total over the wire's vocabularies** (plan D10). `settings.Key`'s own
//    docstring says a free-text key downstream is a bug; `Readonly<Record<Key, Explanation>>` is how
//    that becomes a compiler error instead of a blank popover. Adding a statistic server-side
//    therefore fails `api/types.ts`'s tuple comparison first and this record second.
//
// 3. **Ids are namespaced, not flat.** `slope` is a rule input, `steady` is a band and `volatility`
//    is a statistic, but `crash` is *both* a rule input and a control, and a flat `Record<string, …>`
//    would let the second silently overwrite the first. A template-literal union derived from the
//    vocabularies (`input:crash` vs `control:crash`) makes that impossible and costs one line per
//    family.
//
// What this module deliberately does not do: it holds no prose, imports no component, and knows
// nothing about the page the "?" popover links to. The glossary *page* is phase 8's, so the link
// target is a callback the caller supplies (`components/Explain.tsx`) rather than a route invented
// here.

import {
  FLAGS,
  KEYS,
  PACE_BANDS,
  PACE_INPUT_NAMES,
  URGENCY_BANDS,
  URGENCY_INPUT_NAMES,
  type Flag,
  type Key,
  type PaceBand,
  type RuleInputName,
  type UrgencyBand,
  type ViewState,
} from '../api/types'
import { BACKTEST_SUMMARY_KEYS, type BacktestSummaryKey } from '../format/backtest'

/**
 * One explanation: a title and three required prose sections.
 *
 * The field names follow the requirement's own wording — what it is, what a high or low value
 * suggests, what it does not tell you — because a name that paraphrases it invites an author to
 * write a different section. `seeAlso` is the only optional field, and it carries ids rather than
 * titles so a cross-reference cannot go stale when a title is edited.
 */
export interface Explanation {
  /** The short human name of the thing being explained — a statistic's label, a control's caption. */
  readonly title: string
  /** What the number or setting *is*: its unit, its window, and its surprising convention. */
  readonly what: string
  /** What a high or low value suggests. Asymmetric where the quantity is: a drawdown has no "good". */
  readonly highLow: string
  /** What it does not tell you — the sample, the window, the missing fact. Required (D11). */
  readonly caveat: string
  /** Related entries, addressed the same way this one is. */
  readonly seeAlso?: readonly ExplanationId[]
}

/**
 * Every control in §4.2, named after the query parameter wherever one exists.
 *
 * The nine literal members are `ViewState`'s field names, so a renamed query parameter is a compile
 * error here rather than a glossary entry nobody can reach. The two that are not view fields are
 * named for what a person touches: `window` is the pair of date pickers (one setting, two inputs —
 * `start` and `end` — so neither name is the whole control), and `zoom` is the chart's native
 * drag-to-zoom, which writes the same two fields back.
 *
 * `smooth` is deliberately absent: it is a `ViewState` field, but §4.2 ships no smoothing control,
 * so an entry for it would explain something no call site can show. If a smoothing control ever
 * ships, it belongs in this union — and, being a `ViewState` field, it would join via the `Exclude`
 * below only after the exclusion list here is edited, which is the review moment this comment asks
 * for.
 */
export type ControlId = 'window' | 'zoom' | Exclude<keyof ViewState, 'start' | 'end' | 'smooth'>

/**
 * §4.2's eleven controls, in the table's own order.
 *
 * Order is the reading order of the control bar's three groups, and `model.test.ts` compares this
 * list against the eleven names spelled out, so the table and the code cannot drift apart quietly.
 */
export const CONTROL_IDS = [
  'window',
  'zoom',
  'crash',
  'crash_threshold',
  'volatility_k',
  'axis',
  'rebase_at',
  'moving_average',
  'deflation',
  'basis',
  'currency',
] as const satisfies readonly ControlId[]

/**
 * Every explanation's address: `stat:cagr`, `flag:long_gap`, `pace:steady`, `urgency:hold`,
 * `input:slope`, `control:axis`.
 *
 * Derived from the vocabularies rather than written out, so this union cannot list a statistic that
 * `Key` does not have and cannot miss one that it gains. The namespace is what keeps the two
 * `crash` members apart (`input:crash`, `control:crash`) and is the reason a call site can say which
 * family it means without a second map.
 */
export type ExplanationId =
  | `stat:${Key}`
  | `flag:${Flag}`
  | `pace:${PaceBand}`
  | `urgency:${UrgencyBand}`
  | `input:${RuleInputName}`
  | `control:${ControlId}`
  | `backtest:${BacktestSummaryKey}`

/** The 18 statistics, one explanation each. Total by construction — dropping one fails the build. */
export type StatisticExplanations = Readonly<Record<Key, Explanation>>

/** The 13 data-quality flags. */
export type FlagExplanations = Readonly<Record<Flag, Explanation>>

/** The 5 buy-pace bands. */
export type PaceBandExplanations = Readonly<Record<PaceBand, Explanation>>

/** The 4 sell-urgency bands. */
export type UrgencyBandExplanations = Readonly<Record<UrgencyBand, Explanation>>

/**
 * The 6 rule inputs.
 *
 * Six, not nine: `slope` is evaluated by both engines and gets one entry whose text describes both
 * directions, because it is one name on the wire and a reader who is shown it twice would think the
 * two readings were different quantities.
 */
export type RuleInputExplanations = Readonly<Record<RuleInputName, Explanation>>

/** §4.2's 11 controls. */
export type ControlExplanations = Readonly<Record<ControlId, Explanation>>

/**
 * The backtest summary's 13 fields — `format/backtest.ts`'s unit table, in its reading order.
 *
 * A seventh family rather than thirteen ids under `stat:`, because these are not statistics of a
 * price series: they are the numbers of one *plan* (a contribution calendar, a fee rate, a rule)
 * measured beside a baseline's. Five carry a `baseline_` twin and two are the split of the final
 * value, so most of the family's job is saying which of two portfolios a row is about.
 */
export type BacktestExplanations = Readonly<Record<BacktestSummaryKey, Explanation>>

/**
 * The seven total records, as one object, so the flat map can be built from a single argument.
 *
 * `entries.ts` supplies this; keeping the shape here means the builder below is the only code that
 * knows how an id is spelled, and `entries.ts` is only content.
 */
export interface GlossaryParts {
  readonly statistics: StatisticExplanations
  readonly flags: FlagExplanations
  readonly paceBands: PaceBandExplanations
  readonly urgencyBands: UrgencyBandExplanations
  readonly ruleInputs: RuleInputExplanations
  readonly controls: ControlExplanations
  readonly backtest: BacktestExplanations
}

/**
 * The two sentences that must not be paraphrased 70 times.
 *
 * They exist because "not advice" and "in-sample" are the *same claim* on every entry that carries
 * one, and a claim retyped per entry drifts: the first reworded copy is unfalsifiable and the tenth
 * is wrong. `model.test.ts` therefore checks membership by exact substring, which is a weaker check
 * than reading the prose and a much stronger one than trusting the author.
 */
export const FRAMING = {
  /**
   * Plan §9's framing rule and the description's: the pace read is a mechanical summary, never a
   * recommendation. Applied to the nine bands and the six rule inputs — the entries that read as
   * verdicts — and deliberately to nothing else, so it cannot become boilerplate.
   */
  NOT_ADVICE:
    'This is a mechanical summary of recorded prices, not a forecast and not investment advice.',
  /**
   * The backtest module's own warning (`in-sample: the rule was read from the same history it is
   * backtested on`), applied to the bands, whose cuts and weights were tuned on the same history
   * they are then applied to.
   */
  IN_SAMPLE:
    'Its thresholds were tuned on the same history they are applied to, so the reading is in-sample: it describes how these rules score this past, not how they would have scored an unseen one.',
} as const

/**
 * The rule inputs, deduplicated: `slope` is evaluated by both engines and appears once.
 *
 * Derived from the two engines' own tuples rather than re-listed, so a fifth buy input added in
 * `pace.py` arrives here on the next build instead of being explained by nobody.
 */
export const RULE_INPUT_NAMES: readonly RuleInputName[] = [
  ...new Set<RuleInputName>([...PACE_INPUT_NAMES, ...URGENCY_INPUT_NAMES]),
]

/**
 * Assemble the flat map from the seven total records.
 *
 * The loops walk the *vocabularies* (`KEYS`, `FLAGS`, …) and read the records by the same names, so
 * a record missing a member cannot produce a partial map — that is a compile error at the record,
 * before this function is called. The `as` at the end is the one place the compiler needs telling
 * that covering every member of every tuple covers the union; the alternative is a hand-written
 * union of 70 keys, which is the second copy this module exists to avoid. `model.test.ts` proves the
 * claim at runtime instead: 70 ids, no duplicates, and each family's ids equal its vocabulary.
 */
export function buildGlossary(
  parts: GlossaryParts,
): Readonly<Record<ExplanationId, Explanation>> {
  const entries: Record<string, Explanation> = {}
  for (const key of KEYS) entries[`stat:${key}`] = parts.statistics[key]
  for (const flag of FLAGS) entries[`flag:${flag}`] = parts.flags[flag]
  for (const band of PACE_BANDS) entries[`pace:${band}`] = parts.paceBands[band]
  for (const band of URGENCY_BANDS) entries[`urgency:${band}`] = parts.urgencyBands[band]
  // Both engines' inputs, in each engine's own order; `slope` is written twice with the same entry,
  // which is harmless and is what keeps the union's order identical to the vocabularies'.
  for (const name of RULE_INPUT_NAMES) entries[`input:${name}`] = parts.ruleInputs[name]
  for (const control of CONTROL_IDS) entries[`control:${control}`] = parts.controls[control]
  // The summary's thirteen, in the unit table's reading order, so the table and the popovers read
  // the same way down the screen. `BACKTEST_SUMMARY_KEYS` is the tuple, because the wire type is an
  // interface and its declaration order is not available at runtime (`format/backtest.ts` explains).
  for (const key of BACKTEST_SUMMARY_KEYS) entries[`backtest:${key}`] = parts.backtest[key]
  return entries as Readonly<Record<ExplanationId, Explanation>>
}
