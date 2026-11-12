// `episodeSelection`'s own contract: which of the two crash definitions' tables a view is looking at.
//
// This file overlaps four cases in `OverviewTab.test.tsx`, and the duplication is deliberate on both
// sides: those four are the extraction's proof (the tab still answers the same way now that the
// functions live elsewhere), while this file is the module's own contract — what remains when the
// tab's copies go. The four are not restatements: the fixture is read as a payload rather than
// derived from whatever the tab happened to render, and the alternate's *own* threshold and K are
// asserted apart from the primary's, which is the failure mode a borrowed table would hide.
//
// The claims, each one a way this could be wrong: a payload without `alternate` must yield an empty
// list rather than the other definition's rows under a borrowed label; `episodesFor(null, view)` must
// be the same empty answer rather than an exception; and `episodesQueryView` must pin the crash
// *kind* and nothing else, or a windowed request would be served the whole history's table.

import { describe, expect, it } from 'vitest'

import type { EpisodesResponse, ViewState } from '../api/types'
import { DEFAULT_VIEW } from '../api/types'
import episodesFixture from '../api/__fixtures__/episodes_sp500.json'
import { episodesFor, episodesQueryView } from './episodeSelection'

/** The recorded `/episodes?both=true` payload: 12 percentage episodes and 15 volatility ones. */
const EPISODES = episodesFixture as unknown as EpisodesResponse

const PERCENTAGE: ViewState = { ...DEFAULT_VIEW, crash: 'percentage' }
const VOLATILITY: ViewState = { ...DEFAULT_VIEW, crash: 'volatility' }

describe('episodesFor picks the definition the view names', () => {
  it('reads the primary table when the payload was built for the same kind', () => {
    const selection = episodesFor(EPISODES, PERCENTAGE)

    expect(EPISODES.view.crash).toBe('percentage')
    expect(selection.episodes).toEqual(EPISODES.episodes)
    expect(selection.threshold).toBe(EPISODES.threshold)
    expect(selection.volatilityK).toBe(EPISODES.volatility_k)
  })

  it('reads the alternate table when the switch has moved, with its own threshold and K', () => {
    const selection = episodesFor(EPISODES, VOLATILITY)
    const alternate = EPISODES.alternate

    expect(alternate).not.toBeNull()
    expect(selection.episodes).toEqual(alternate?.episodes)
    // Kept apart from the primary's: a table and its label travel together, and the alternate
    // records *how it was found* — `null` threshold, K of 1.5 — not the primary's 0.2.
    expect(selection.threshold).toBe(alternate?.threshold)
    expect(selection.volatilityK).toBe(alternate?.volatility_k)
    expect(selection.threshold).not.toBe(EPISODES.threshold)
    // The two tables really do differ, so "the alternate was used" is not vacuous.
    expect(selection.episodes.length).not.toBe(EPISODES.episodes.length)
    expect(selection.episodes).not.toEqual(EPISODES.episodes)
  })

  it('answers nothing rather than borrowing a table it does not have', () => {
    const withoutAlternate: EpisodesResponse = { ...EPISODES, alternate: null }

    // A payload recorded without `both=true`: the definition it did not compute has no honest rows,
    // and the other definition's episodes under a borrowed label would be a fabricated reading.
    expect(episodesFor(withoutAlternate, VOLATILITY)).toEqual({
      episodes: [],
      threshold: null,
      volatilityK: null,
    })
    // The primary table it *did* compute is still there, so the guard above is about the alternate.
    expect(episodesFor(withoutAlternate, PERCENTAGE).episodes).toEqual(EPISODES.episodes)
  })

  it('is empty, not an error, when no payload has arrived yet', () => {
    expect(episodesFor(null, VOLATILITY)).toEqual({
      episodes: [],
      threshold: null,
      volatilityK: null,
    })
    expect(episodesFor(null, PERCENTAGE).episodes).toEqual([])
  })
})

describe('episodesQueryView pins the crash kind and nothing else', () => {
  it('rewrites only `crash`, leaving the window and the threshold as the view has them', () => {
    const windowed: ViewState = {
      ...DEFAULT_VIEW,
      crash: 'volatility',
      start: '2015-01-02',
      end: '2020-12-31',
      crash_threshold: 0.27,
    }

    expect(episodesQueryView(windowed)).toEqual({ ...windowed, crash: 'percentage' })
    // Named individually as well, because a wholesale replacement would satisfy the line above if it
    // happened to reset them to the same values.
    expect(episodesQueryView(windowed).start).toBe('2015-01-02')
    expect(episodesQueryView(windowed).crash_threshold).toBe(0.27)
  })

  it('is the identity when the view already names the default kind', () => {
    // Identity, not merely equality: no second view object is built for the common case.
    expect(episodesQueryView(PERCENTAGE)).toBe(PERCENTAGE)
    expect(episodesQueryView(DEFAULT_VIEW)).toEqual(DEFAULT_VIEW)
  })

  it('pins the default rather than a literal, so `DEFAULT_VIEW` stays the one source', () => {
    // The pin is `DEFAULT_VIEW.crash`; with the default this build ships, a volatility view becomes
    // a percentage one. Written through `DEFAULT_VIEW` so a changed default moves both together.
    expect(DEFAULT_VIEW.crash).toBe('percentage')
    expect(episodesQueryView(VOLATILITY).crash).toBe(DEFAULT_VIEW.crash)
  })
})
