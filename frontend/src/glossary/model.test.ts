// The glossary's proof: totality, coverage, framing, and that no cross-reference dangles.
//
// `model.ts`'s central claim is that a missing explanation is a *compile* error, because every
// record it declares is a total `Readonly<Record<Vocabulary, Explanation>>`. That claim cannot be
// asserted at runtime — a record that fails to compile never reaches a test — so this file proves
// the other half: that the compiled records cover the wire's vocabularies exactly, that every entry
// says something three times over, and that the two framing sentences land where they belong.
//
// Four kinds of assertion, in increasing order of strength:
//
// 1. **Counts and structure** — 18/13/5/4/6/11/13 and 70 ids in the flat map, with no id written
//    twice.
// 2. **Set equality against the wire** — each record's key set equals its vocabulary tuple from
//    `api/types.ts`, and the statistics' equal the committed `stats_sp500.json`'s keys, so the
//    frontend cannot fall behind a `Key` added server-side.
// 3. **Content** — every entry has three non-trivial sections, no two entries are the same text, and
//    the 18 titles are the 18 `STATISTICS` labels.
// 4. **Framing** — the not-advice and in-sample sentences are in the entries that read as verdicts
//    (the nine bands, the six rule inputs, the thirteen backtest fields) and in nothing else, so they
//    stay a claim and not boilerplate.

import { describe, expect, it } from 'vitest'

import {
  FLAGS,
  KEYS,
  PACE_BANDS,
  PACE_INPUT_NAMES,
  URGENCY_BANDS,
  URGENCY_INPUT_NAMES,
  type RuleInputName,
} from '../api/types'
import { BACKTEST_SUMMARY, BACKTEST_SUMMARY_KEYS } from '../format/backtest'
import { STATISTICS } from '../format/statistics'
import {
  BACKTEST_EXPLANATIONS,
  CONTROL_EXPLANATIONS,
  FLAG_EXPLANATIONS,
  GLOSSARY,
  GLOSSARY_IDS,
  PACE_BAND_EXPLANATIONS,
  RULE_INPUT_EXPLANATIONS,
  STATISTIC_EXPLANATIONS,
  URGENCY_BAND_EXPLANATIONS,
  explanationFor,
} from './entries'
import { CONTROL_IDS, FRAMING, RULE_INPUT_NAMES, type Explanation } from './model'
import paceFixture from '../api/__fixtures__/pace_sp500.json'
import statsFixture from '../api/__fixtures__/stats_sp500.json'

/**
 * Assert two name lists hold the same members, ignoring order.
 *
 * A `Set` comparison rather than sorted copies, for the reason `client.test.ts` gives: `toSorted` is
 * ES2023 and `tsconfig.app.json` targets ES2022, while `Array#sort` is what `.oxlintrc.json`
 * refuses. The intent — same members, any order — is stated without a config change.
 */
function expectSameMembers(actual: readonly string[], expected: readonly string[]): void {
  expect(new Set(actual)).toEqual(new Set(expected))
}

/** Every id in the flat map that belongs to one namespace. */
function idsIn(namespace: string): string[] {
  return GLOSSARY_IDS.filter((id) => id.startsWith(`${namespace}:`))
}

/**
 * The length floor a prose section must clear.
 *
 * `not.toBe('')` is satisfied by `"—"`, which is exactly the degenerate entry plan D11 exists to
 * prevent. 40 characters is a sentence: short enough that no honest entry trips it, long enough that
 * a placeholder cannot pass.
 */
const MIN_SECTION_LENGTH = 40

/** All three required prose sections of an entry, as a list, for the shared content checks. */
function prose(entry: Explanation): [string, string, string] {
  return [entry.what, entry.highLow, entry.caveat]
}

/** Every entry in the flat map, as `[id, entry]` pairs, so a failure names the offending id. */
const GLOSSARY_ENTRIES = GLOSSARY_IDS.map((id) => [id, GLOSSARY[id]] as const)

/** The nine bands, which carry both framing sentences: their cuts were tuned on the same history. */
const BAND_IDS: readonly string[] = [
  ...PACE_BANDS.map((band) => `pace:${band}`),
  ...URGENCY_BANDS.map((band) => `urgency:${band}`),
]

/** The thirteen backtest summary fields, in the unit table's reading order. */
const BACKTEST_IDS: readonly string[] = BACKTEST_SUMMARY_KEYS.map((key) => `backtest:${key}`)

/**
 * The nine bands, the six inputs and the three backtest rows that read as an answer about money:
 * the entries that carry the not-advice sentence.
 *
 * The backtest's other ten explain a *measurement* (a drawdown, a share of time, a split of the
 * balance) and a disclaimer under those would be the boilerplate this split exists to prevent. The
 * three that do — the two money answers and the trade count — are the sentences a reader is most
 * likely to hear as "this is what you should do", which is exactly where plan §9's rule applies.
 */
const ADVISORY_IDS: readonly string[] = [
  ...PACE_BANDS.map((band) => `pace:${band}`),
  ...URGENCY_BANDS.map((band) => `urgency:${band}`),
  ...RULE_INPUT_NAMES.map((name) => `input:${name}`),
  'backtest:final_value',
  'backtest:money_weighted_return',
  'backtest:rule_moves',
]

/**
 * The nine bands and all thirteen backtest fields: the entries that carry the in-sample sentence.
 *
 * The two groups are in-sample for the same reason stated in two ways — the bands' cuts were tuned
 * on the history they then score, and the backtest's thirteen numbers are that rule run over that
 * same history. A seventh family added without joining this list would land the framing sentence on
 * thirteen entries while this assertion still called them absent, which is why the edit belongs with
 * the entries rather than after them.
 */
const IN_SAMPLE_IDS: readonly string[] = [...BAND_IDS, ...BACKTEST_IDS]

describe('the seven records', () => {
  it('covers all 18 statistics in KEYS order', () => {
    expect(Object.keys(STATISTIC_EXPLANATIONS)).toStrictEqual([...KEYS])
    expect(Object.keys(STATISTIC_EXPLANATIONS)).toHaveLength(18)
  })

  it('covers all 13 flags, all 5 pace bands and all 4 urgency bands', () => {
    expectSameMembers(Object.keys(FLAG_EXPLANATIONS), FLAGS)
    expect(Object.keys(FLAG_EXPLANATIONS)).toHaveLength(13)
    expectSameMembers(Object.keys(PACE_BAND_EXPLANATIONS), PACE_BANDS)
    expect(Object.keys(PACE_BAND_EXPLANATIONS)).toHaveLength(5)
    expectSameMembers(Object.keys(URGENCY_BAND_EXPLANATIONS), URGENCY_BANDS)
    expect(Object.keys(URGENCY_BAND_EXPLANATIONS)).toHaveLength(4)
  })

  it('covers all 6 rule inputs, which is the union of both engines and not 4 plus 3', () => {
    expectSameMembers(Object.keys(RULE_INPUT_EXPLANATIONS), RULE_INPUT_NAMES)
    expect(Object.keys(RULE_INPUT_EXPLANATIONS)).toHaveLength(6)
    // The reason it is six: `slope` is one name in both engines' tuples, not two entries.
    expect(PACE_INPUT_NAMES).toContain('slope')
    expect(URGENCY_INPUT_NAMES).toContain('slope')
    expect(new Set<string>([...PACE_INPUT_NAMES, ...URGENCY_INPUT_NAMES]).size).toBe(6)
  })

  it('covers all 11 controls of §4.2, in the table row order', () => {
    expect(Object.keys(CONTROL_EXPLANATIONS)).toStrictEqual([...CONTROL_IDS])
    expect(CONTROL_IDS).toHaveLength(11)
    // The eleven, named: a control dropped from the union and the table together is still a bug,
    // and this is the only place the list is restated.
    expectSameMembers([...CONTROL_IDS], [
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
    ])
  })

  it('covers all 13 backtest summary fields, in the unit table’s reading order', () => {
    // Total over `BACKTEST_SUMMARY_KEYS` and in its order, so the comparison table's rows and their
    // popovers read the same way down the screen. A field added to the wire and to the unit table but
    // forgotten here fails this line rather than printing a blank "?".
    expect(Object.keys(BACKTEST_EXPLANATIONS)).toStrictEqual([...BACKTEST_SUMMARY_KEYS])
    expect(BACKTEST_IDS).toHaveLength(13)
  })

  it('takes each backtest title from the unit table, so a row and its popover cannot disagree', () => {
    // Derived rather than written twice — the opposite of the statistics' block, whose titles are
    // the accessible names of controls. Here the label is the table's row name, and one source for
    // it is the only way the table and the popover can be guaranteed to say the same thing.
    for (const key of BACKTEST_SUMMARY_KEYS) {
      expect(BACKTEST_EXPLANATIONS[key].title).toBe(BACKTEST_SUMMARY[key].label)
    }
  })

  it('leaves `smooth` out, because §4.2 ships no smoothing control', () => {
    // A `ViewState` field with no control is not an explanation's job. If a smoothing control ever
    // ships, this assertion is the one that should be edited along with `ControlId`.
    expect(CONTROL_IDS as readonly string[]).not.toContain('smooth')
  })
})

describe('the flat glossary', () => {
  it('holds 70 entries: 18 + 13 + 5 + 4 + 6 + 11 + 13', () => {
    expect(GLOSSARY_IDS).toHaveLength(70)
    expect(GLOSSARY_IDS).toHaveLength(18 + 13 + 5 + 4 + 6 + 11 + 13)
    // One assertion per namespace's count, so a dropped entry fails by name rather than only as a
    // count that moved by one.
    expect(idsIn('stat')).toHaveLength(18)
    expect(idsIn('flag')).toHaveLength(13)
    expect(idsIn('pace')).toHaveLength(5)
    expect(idsIn('urgency')).toHaveLength(4)
    expect(idsIn('input')).toHaveLength(6)
    expect(idsIn('control')).toHaveLength(11)
    expect(idsIn('backtest')).toHaveLength(13)
  })

  it('namespaces every id, and each namespace holds exactly its vocabulary', () => {
    expectSameMembers(idsIn('stat'), KEYS.map((key) => `stat:${key}`))
    expectSameMembers(idsIn('flag'), FLAGS.map((flag) => `flag:${flag}`))
    expectSameMembers(idsIn('pace'), PACE_BANDS.map((band) => `pace:${band}`))
    expectSameMembers(idsIn('urgency'), URGENCY_BANDS.map((band) => `urgency:${band}`))
    expectSameMembers(
      idsIn('input'),
      (RULE_INPUT_NAMES as readonly RuleInputName[]).map((name) => `input:${name}`),
    )
    expectSameMembers(idsIn('control'), CONTROL_IDS.map((control) => `control:${control}`))
    expectSameMembers(idsIn('backtest'), BACKTEST_SUMMARY_KEYS.map((key) => `backtest:${key}`))
    // The seven namespaces partition the map: no id belongs to none and none to two.
    expect(
      ['stat', 'flag', 'pace', 'urgency', 'input', 'control', 'backtest'].flatMap(idsIn),
    ).toHaveLength(70)
  })

  it('keeps the two `crash` entries apart, which is why ids are namespaced', () => {
    // `crash` is a rule input *and* a control. A flat map keyed by the bare name would have let one
    // silently overwrite the other; the namespaces are the fix, and this is the case that proves it.
    expect(explanationFor('input:crash').title).not.toBe(explanationFor('control:crash').title)
    expect(explanationFor('input:crash')).not.toBe(explanationFor('control:crash'))
  })

  it('resolves every id to the same object the family record holds', () => {
    for (const key of KEYS) expect(explanationFor(`stat:${key}`)).toBe(STATISTIC_EXPLANATIONS[key])
    for (const flag of FLAGS) expect(explanationFor(`flag:${flag}`)).toBe(FLAG_EXPLANATIONS[flag])
    for (const control of CONTROL_IDS) {
      expect(explanationFor(`control:${control}`)).toBe(CONTROL_EXPLANATIONS[control])
    }
  })
})

describe('agreement with the wire', () => {
  it('has the same key set as the committed stats fixture', () => {
    // A recording of `GET /api/markets/sp500/stats`, so its `statistics` object is the wire's own
    // key list. A key added server-side and forgotten here fails this line — plan §6.1's own
    // required assertion.
    expectSameMembers(Object.keys(STATISTIC_EXPLANATIONS), Object.keys(statsFixture.statistics))
  })

  it('explains every rule input the committed pace fixture actually reports', () => {
    // A fixture cross-check rather than a restatement of the tuple: the fixture is what the pace
    // endpoint sent, so an input that appears there without an entry here is a blank popover.
    const reported = [...paceFixture.pace.inputs, ...paceFixture.urgency.inputs].map(
      (input) => input.name,
    )
    expect(reported.length).toBeGreaterThan(0)
    for (const name of reported) {
      expect(RULE_INPUT_NAMES as readonly string[]).toContain(name)
      expect(RULE_INPUT_EXPLANATIONS[name as RuleInputName].title.trim()).not.toBe('')
    }
  })
})

describe('every entry', () => {
  it('has a non-empty title', () => {
    for (const [id, entry] of GLOSSARY_ENTRIES) expect(entry.title.trim(), id).not.toBe('')
  })

  it('has all three prose sections, each long enough to be a sentence', () => {
    for (const [id, entry] of GLOSSARY_ENTRIES) {
      for (const section of prose(entry)) {
        expect(section.trim(), id).not.toBe('')
        expect(section.length, id).toBeGreaterThanOrEqual(MIN_SECTION_LENGTH)
      }
    }
  })

  it('never repeats another entry, so no two things read as the same fact', () => {
    // The label-uniqueness idea from `statistics.test.ts`, applied where it is meaningful: the five
    // CAGR horizons legitimately share structure, so this compares the whole prose triple rather
    // than any one field, and a copy-pasted entry is what it catches.
    const seen = new Map<string, string>()
    for (const [id, entry] of GLOSSARY_ENTRIES) {
      const signature = prose(entry).join('\u0000')
      const previous = seen.get(signature)
      expect(previous, `${id} duplicates ${previous ?? ''}`).toBeUndefined()
      seen.set(signature, id)
    }
  })

  it('has a distinct title per id, except where two namespaces share a subject', () => {
    const titles = GLOSSARY_IDS.map((id) => GLOSSARY[id].title)
    const duplicates = titles.filter((title, index) => titles.indexOf(title) !== index)
    // `input:crash` and `control:crash` are the one legitimate pair; the namespace prefix and the
    // entry's own title keep them distinguishable. Nothing else may collide.
    expect(duplicates).toStrictEqual([])
  })
})

describe('the statistics titles', () => {
  it('are the 18 STATISTICS labels, pinned key by key', () => {
    // Written twice on purpose (see `entries.ts`'s comment): the label is the accessible name of the
    // "?" trigger and of the panel's heading, so a silent rename would rename a control for a screen
    // reader. A failure here shows both strings.
    for (const key of KEYS) {
      expect(STATISTIC_EXPLANATIONS[key].title).toBe(STATISTICS[key].label)
    }
  })
})

describe('the framing sentences', () => {
  it('are in the caveat of all nine bands, all six rule inputs and three backtest rows', () => {
    // The eighteen entries that read as a verdict or as an answer about money. `caveat` rather than
    // `what`, because a disclaimer at the top of an entry is read as a heading and skipped.
    expect(ADVISORY_IDS).toHaveLength(18)
    for (const id of ADVISORY_IDS) {
      const entry = explanationFor(id as keyof typeof GLOSSARY)
      expect(entry.caveat, id).toContain(FRAMING.NOT_ADVICE)
    }
  })

  it('includes the in-sample sentence on the nine bands and all thirteen backtest fields', () => {
    // Plan D9: the backtest's numbers are the rule run over the history its thresholds were read
    // from, so every one of the thirteen carries the same sentence the bands do.
    expect(IN_SAMPLE_IDS).toHaveLength(22)
    for (const id of IN_SAMPLE_IDS) {
      const entry = explanationFor(id as keyof typeof GLOSSARY)
      expect(entry.caveat, id).toContain(FRAMING.IN_SAMPLE)
    }
  })

  it('is absent from every statistic, every flag and every control', () => {
    // Deliberately not applied uniformly: a drawdown's explanation is not a recommendation by
    // implication, and a sentence appended to 70 entries would stop being read at all. The two
    // groups overlap (the nine bands carry both sentences, the six rule inputs only the not-advice
    // one), so the remainder is what is in neither.
    const framed = new Set<string>([...ADVISORY_IDS, ...IN_SAMPLE_IDS])
    const nonAdvisory = GLOSSARY_IDS.filter((id) => !framed.has(id))
    expect(framed.size).toBe(28)
    expect(nonAdvisory).toHaveLength(70 - 28)
    for (const id of nonAdvisory) {
      expect(GLOSSARY[id].caveat, id).not.toContain(FRAMING.NOT_ADVICE)
      expect(GLOSSARY[id].caveat, id).not.toContain(FRAMING.IN_SAMPLE)
    }
  })

  it('leaves no statistic caveat as boilerplate alone', () => {
    for (const key of KEYS) {
      const { caveat } = STATISTIC_EXPLANATIONS[key]
      expect(caveat.trim(), key).not.toBe('')
      expect(caveat, key).not.toBe(FRAMING.NOT_ADVICE)
      expect(caveat, key).not.toBe(FRAMING.IN_SAMPLE)
    }
  })
})

describe('cross-references', () => {
  it('resolves every seeAlso id in the flat map', () => {
    for (const [id, entry] of GLOSSARY_ENTRIES) {
      for (const related of entry.seeAlso ?? []) {
        expect(GLOSSARY_IDS, `${id} → ${related}`).toContain(related)
      }
    }
  })

  it('never points an entry at itself', () => {
    for (const [id, entry] of GLOSSARY_ENTRIES) {
      expect(entry.seeAlso ?? [], id).not.toContain(id)
    }
  })

  it('cross-references the pairs the content is organised around', () => {
    // Not every possible link — just the four the entries promise the reader, so a rewrite that
    // drops them fails rather than quietly leaving the pairs unconnected.
    expect(STATISTIC_EXPLANATIONS.longest_underwater.seeAlso).toContain('stat:share_underwater')
    expect(STATISTIC_EXPLANATIONS.current_drawdown.seeAlso).toContain('stat:deepest_drawdown')
    expect(RULE_INPUT_EXPLANATIONS.slope.seeAlso).toContain('pace:steady')
    expect(RULE_INPUT_EXPLANATIONS.crash.seeAlso).toContain('control:crash_threshold')
    expect(CONTROL_EXPLANATIONS.volatility_k.seeAlso).toContain('control:crash')
  })
})

describe('the conventions that invite a plausible mistake', () => {
  it('says the axis is display-only and changes no number', () => {
    // The one control §4.2 says changes nothing on the server. Asserted by phrase rather than by
    // whole-sentence equality, so a rewrite can improve the prose without failing here — but not
    // drop the claim.
    const { what, caveat } = CONTROL_EXPLANATIONS.axis
    expect(`${what} ${caveat}`.toLowerCase()).toContain('display-only')
    expect(caveat).toContain('identical')
  })

  it('says a percentile is a rank of the last observation, not a level', () => {
    const { what, caveat } = STATISTIC_EXPLANATIONS.percentile
    expect(what).toContain('rank')
    expect(`${what} ${caveat}`.toLowerCase()).toContain('not the value at a given percentile')
  })

  it('says `current` drawdown means the last observation rather than today', () => {
    expect(STATISTIC_EXPLANATIONS.current_drawdown.caveat).toContain('last observation, not today')
  })

  it('says the all-time-high age runs to the last observation', () => {
    expect(STATISTIC_EXPLANATIONS.all_time_high_age.caveat).toContain('last observation, not to today')
  })

  it('says underwater time is in calendar days, and names the null asymmetry', () => {
    expect(STATISTIC_EXPLANATIONS.share_underwater.what).toContain('calendar days')
    // The asymmetry is the one thing that reads as a bug to a fresh reader, so it is asserted:
    // a never-underwater history has a share of zero and no longest stretch at all.
    expect(STATISTIC_EXPLANATIONS.longest_underwater.caveat).toContain('not measurable')
  })

  it('says the crash input depends on an episode scan, not its own scalar value', () => {
    expect(RULE_INPUT_EXPLANATIONS.crash.caveat).toContain('episode')
  })

  it('says one slope name covers two directions', () => {
    const { what, caveat } = RULE_INPUT_EXPLANATIONS.slope
    expect(what).toContain('at or above')
    expect(what).toContain('at or below')
    expect(caveat).toContain('different thresholds')
  })

  it('says the moving-average overlay leaves every statistic alone', () => {
    expect(CONTROL_EXPLANATIONS.moving_average.caveat).toContain('changes no statistic')
  })

  it('says an empty crash threshold falls back to the asset-class default', () => {
    expect(CONTROL_EXPLANATIONS.crash_threshold.what).toContain('asset class default')
  })
})
