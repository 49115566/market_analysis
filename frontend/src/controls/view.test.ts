// The view model's proof: one `toQuery`/`fromQuery` pair, and neither direction loses a field.
//
// `client.test.ts` already pins `toQuery` hard — the empty default, the zero trap, the byte string
// of a full view, the `view_contract.json` round trip. This module does not repeat those; it adds
// the half that did not exist before, `fromQuery`, and the property that makes the pair safe to
// store a view in a URL: `fromQuery(toQuery(view))` is `view`, for every representable view.
//
// The read direction is the one that takes untrusted text, so most of what follows is about what
// must *not* survive it: `NaN`, an outsider literal cast into a closed union, a date the calendar
// does not have. Each refusal is a value, never an exception.

import { describe, expect, it } from 'vitest'

import { DEFAULT_VIEW, VIEW_FIELDS, fromQuery, toQuery } from './view'
import type { ViewState } from './view'
import viewContractJson from '../api/__fixtures__/view_contract.json'

/**
 * The fixture as a `ViewState`.
 *
 * A static JSON import widens every literal to `string`, so the cast is the only way to read the
 * recorded default through the same type the module exports. It is safe by construction — the
 * fixture *is* `SeriesViewQuery()`'s dump, which `backend/tests/test_frontend_view_contract.py` pins
 * — and the assertions below would fail anyway if the cast were hiding a mismatch.
 */
const viewContract = viewContractJson as ViewState

/** A view differing from the default in all twelve fields, each with a distinguishable value. */
const FULL_VIEW: ViewState = {
  basis: 'total_return',
  deflation: 'real',
  currency: 'usd',
  start: '2020-01-02',
  end: '2021-03-04',
  rebase_at: '2020-06-05',
  moving_average: 200,
  smooth: 21,
  axis: 'log',
  crash: 'volatility',
  crash_threshold: 0.35,
  volatility_k: 3,
}

/**
 * The members each closed vocabulary must round-trip, hand-copied from the Python literals.
 *
 * Deliberately not imported from `controls/view.ts`'s own tuples: reading a module's private lists
 * back to itself proves only that it is self-consistent. These are the backend's vocabulary,
 * spelled as `settings.py` spells it, so a member dropped from the parser fails here.
 */
const VOCABULARY_MEMBERS: Readonly<Record<string, readonly string[]>> = {
  basis: ['price', 'total_return'],
  deflation: ['nominal', 'real'],
  currency: ['native', 'usd'],
  axis: ['linear', 'log'],
  crash: ['percentage', 'volatility'],
}

describe('the re-export is the one view model', () => {
  it('DEFAULT_VIEW is view_contract.json, so this module adds no second default', () => {
    expect(Object.keys(DEFAULT_VIEW)).toEqual([...VIEW_FIELDS])
    expect(DEFAULT_VIEW).toEqual(viewContract)
  })

  it('re-exports exactly the twelve fields, in the contract order', () => {
    expect(VIEW_FIELDS).toHaveLength(12)
    expect(new Set(VIEW_FIELDS).size).toBe(12)
    expect(Object.keys(viewContract)).toEqual([...VIEW_FIELDS])
  })
})

describe('fromQuery reads the default out of nothing', () => {
  it('returns DEFAULT_VIEW for an empty string', () => {
    expect(fromQuery('')).toEqual(DEFAULT_VIEW)
  })

  it('returns DEFAULT_VIEW for a bare "?" and for a URLSearchParams with no entries', () => {
    expect(fromQuery('?')).toEqual(DEFAULT_VIEW)
    expect(fromQuery(new URLSearchParams())).toEqual(DEFAULT_VIEW)
  })

  it('gives every null field null, never undefined and never an empty string', () => {
    const view = fromQuery('')

    for (const name of VIEW_FIELDS) {
      expect(view[name]).not.toBeUndefined()
    }
    expect(view.start).toBeNull()
    expect(view.end).toBeNull()
    expect(view.rebase_at).toBeNull()
    expect(view.moving_average).toBeNull()
    expect(view.smooth).toBeNull()
    expect(view.crash_threshold).toBeNull()
  })

  it('accepts a string with or without its leading "?"', () => {
    expect(fromQuery('basis=total_return')).toEqual(fromQuery('?basis=total_return'))
    // The spelling a caller gets from `location.search`, which is why the pair is handed one.
    expect(fromQuery('?basis=total_return').basis).toBe('total_return')
  })

  it('accepts a URLSearchParams directly, so a router need not re-serialise', () => {
    const params = new URLSearchParams('axis=log&moving_average=50')

    expect(fromQuery(params)).toEqual({ ...DEFAULT_VIEW, axis: 'log', moving_average: 50 })
  })

  it('ignores parameters that are not view fields', () => {
    // `both=true` is a real selector on `/episodes`, and a router may carry keys of its own.
    expect(fromQuery('both=true&tab=overview&basis=total_return')).toEqual({
      ...DEFAULT_VIEW,
      basis: 'total_return',
    })
  })
})

describe('the pair is a round trip', () => {
  it('fromQuery(toQuery(DEFAULT_VIEW)) is DEFAULT_VIEW', () => {
    expect(fromQuery(toQuery(DEFAULT_VIEW))).toEqual(DEFAULT_VIEW)
  })

  it('fromQuery(toQuery(view)) is view for a view differing in all twelve fields', () => {
    expect(fromQuery(toQuery(FULL_VIEW))).toEqual(FULL_VIEW)
  })

  it.each(VIEW_FIELDS.map((name) => [name] as const))(
    '%s survives the pair as its own field, and only its own field',
    (name) => {
      // The test's own value, taken from the full view: one field set, the other eleven default.
      const view: ViewState = { ...DEFAULT_VIEW, [name]: FULL_VIEW[name] }
      const read = fromQuery(toQuery(view))

      expect(read).toEqual(view)
      expect(read[name]).toBe(FULL_VIEW[name])
    },
  )

  it('each vocabulary member round-trips, so no member is unreadable', () => {
    for (const [name, members] of Object.entries(VOCABULARY_MEMBERS)) {
      for (const member of members) {
        const view = { ...DEFAULT_VIEW, [name]: member } as ViewState
        expect(fromQuery(toQuery(view))[name as keyof ViewState]).toBe(member)
      }
    }
  })

  it('serialises the twelve fields under twelve distinct names, none aliased to another', () => {
    const params = new URLSearchParams(toQuery(FULL_VIEW))
    const keys = [...params.keys()]

    // Twelve parameters, twelve distinct names: an alias would make the set smaller than the list.
    expect(keys).toHaveLength(12)
    expect(new Set(keys).size).toBe(12)
    expect(new Set(keys)).toEqual(new Set(VIEW_FIELDS))
  })

  it('keeps every field at its own value when all twelve are set at once', () => {
    const read = fromQuery(toQuery(FULL_VIEW))

    expect(read.basis).toBe('total_return')
    expect(read.deflation).toBe('real')
    expect(read.currency).toBe('usd')
    expect(read.start).toBe('2020-01-02')
    expect(read.end).toBe('2021-03-04')
    expect(read.rebase_at).toBe('2020-06-05')
    expect(read.moving_average).toBe(200)
    expect(read.smooth).toBe(21)
    expect(read.axis).toBe('log')
    expect(read.crash).toBe('volatility')
    expect(read.crash_threshold).toBe(0.35)
    expect(read.volatility_k).toBe(3)
  })
})

describe('null travels one way and is restored on the way back', () => {
  it('omits a null field from the query', () => {
    expect(toQuery({ ...DEFAULT_VIEW, start: '2020-01-02' })).not.toContain('end')
    expect(toQuery(DEFAULT_VIEW)).toBe('')
  })

  it.each([['start'], ['end'], ['rebase_at'], ['moving_average'], ['smooth'], ['crash_threshold']] as const)(
    'a null %s is restored as null rather than as "null" or 0',
    (name) => {
      const read = fromQuery(toQuery({ ...DEFAULT_VIEW, [name]: FULL_VIEW[name] }))

      expect(read[name]).not.toBeNull()
      // ...and dropping it entirely takes it back to null, which is the "not set" state.
      expect(fromQuery('')[name]).toBeNull()
    },
  )
})

describe('zero is a value in both directions', () => {
  // `client.test.ts` pins the write direction. This is the read direction: an emptied-looking
  // parameter is still a choice, and `Number('')` being 0 is why the parser checks for empty first.
  it.each([
    ['crash_threshold', 'crash_threshold=0'],
    ['moving_average', 'moving_average=0'],
    ['volatility_k', 'volatility_k=0'],
  ] as const)('%s=0 reads as 0, not as the default', (name, query) => {
    const read = fromQuery(query)

    expect(read[name]).toBe(0)
    expect(read[name]).not.toBe(DEFAULT_VIEW[name])
  })

  it('a zero survives the round trip in all three numeric fields at once', () => {
    const view: ViewState = {
      ...DEFAULT_VIEW,
      crash_threshold: 0,
      moving_average: 0,
      volatility_k: 0,
    }

    expect(fromQuery(toQuery(view))).toEqual(view)
  })

  it('an empty parameter is the default, not a zero', () => {
    // The trap in the other direction: `Number('')` is 0, so an emptied control would read as a
    // zero-observation window if the parser did not check for the empty string first.
    const read = fromQuery('moving_average=&smooth=&crash_threshold=&volatility_k=')

    expect(read.moving_average).toBeNull()
    expect(read.smooth).toBeNull()
    expect(read.crash_threshold).toBeNull()
    expect(read.volatility_k).toBe(DEFAULT_VIEW.volatility_k)
  })
})

describe('unparseable text degrades to the default and never throws', () => {
  it.each([
    ['basis', 'basis=nonsense'],
    ['deflation', 'deflation=inflated'],
    ['currency', 'currency=eur'],
    ['axis', 'axis=nope'],
    ['crash', 'crash=drawdown'],
  ] as const)('an outsider %s literal is the default, not a cast', (name, query) => {
    const read = fromQuery(query)

    expect(read[name]).toBe(DEFAULT_VIEW[name])
  })

  it.each([
    ['moving_average', 'moving_average=abc'],
    ['moving_average', 'moving_average=NaN'],
    ['moving_average', 'moving_average=Infinity'],
    ['moving_average', 'moving_average=-Infinity'],
    ['crash_threshold', 'crash_threshold=abc'],
    ['crash_threshold', 'crash_threshold=NaN'],
    ['volatility_k', 'volatility_k=Infinity'],
  ] as const)('%s is the default when it is not a finite number (%s)', (name, query) => {
    const read = fromQuery(query)

    expect(read[name]).toBe(DEFAULT_VIEW[name])
    // The failure this prevents: a NaN reaching `toQuery` and being republished as `=NaN`.
    expect(toQuery(read)).not.toContain('NaN')
  })

  it('refuses a non-integer window, because the API type is int | None', () => {
    expect(fromQuery('moving_average=21.5').moving_average).toBeNull()
    expect(fromQuery('smooth=2.5').smooth).toBeNull()
    expect(fromQuery('moving_average=1e3').moving_average).toBe(1000)
  })

  it.each([
    ['start', 'start=not-a-date'],
    ['start', 'start=2021-13-01'],
    ['start', 'start=2021-02-30'],
    ['start', 'start=01/02/2021'],
    ['end', 'end=2021-02-30'],
    ['rebase_at', 'rebase_at=yesterday'],
  ] as const)('%s is null when the date is not a calendar date (%s)', (name, query) => {
    expect(fromQuery(query)[name]).toBeNull()
  })

  it('accepts a real leap day and refuses the one that does not exist', () => {
    expect(fromQuery('start=2020-02-29').start).toBe('2020-02-29')
    expect(fromQuery('start=2021-02-29').start).toBeNull()
  })

  it('resolves a repeated parameter to its first value, and still never invents a member', () => {
    // `URLSearchParams.get` answers the first value. A repeated parameter is malformed text, so
    // the only rule worth stating is the one that already holds for a single value: the result is
    // a member of the closed union or the default, never an outsider.
    expect(fromQuery('basis=total_return&basis=price').basis).toBe('total_return')
    expect(fromQuery('basis=nonsense&basis=total_return').basis).toBe(DEFAULT_VIEW.basis)
  })

  it.each([
    '',
    '?',
    '&&&',
    '===',
    'basis',
    'basis=',
    '%',
    '%%%',
    'a=%zz',
    'moving_average=%20',
    '\u0000=\u0000',
  ])('a junk query string does not throw: %j', (query) => {
    expect(() => fromQuery(query)).not.toThrow()
    expect(fromQuery(query)).toEqual(DEFAULT_VIEW)
  })

  it('trims a value rather than reading padding as part of it', () => {
    // `Number(' ')` is 0: without the value trim, `moving_average=%20` would be a zero-observation
    // window instead of the default, and `axis=%20log` an outsider instead of `log`.
    expect(fromQuery('moving_average= 40 ').moving_average).toBe(40)
    expect(fromQuery('axis= log ').axis).toBe('log')
    expect(fromQuery('basis= ').basis).toBe(DEFAULT_VIEW.basis)
    expect(fromQuery('moving_average=%20').moving_average).toBeNull()
  })

  it('treats a padded parameter name as an unknown parameter, which is what it is', () => {
    // `URLSearchParams` does not trim keys, and neither does this: ` moving_average` is not a view
    // field name, so it is ignored rather than guessed at. A silently "helpful" key trim would make
    // two spellings of one control both work, which is the aliasing this module refuses.
    expect(fromQuery(' moving_average=40').moving_average).toBeNull()
    expect(fromQuery(' moving_average=40')).toEqual(DEFAULT_VIEW)
  })
})

describe('the fixtures read back as the views that were recorded', () => {
  it('the recorded default view is a query of nothing and reads back as the default', () => {
    expect(toQuery(viewContract)).toBe('')
    expect(fromQuery(toQuery(viewContract))).toEqual(DEFAULT_VIEW)
  })

  it('a view asked for an overlay reads its window back exactly', () => {
    const overlay: ViewState = { ...DEFAULT_VIEW, moving_average: 200 }

    expect(toQuery(overlay)).toBe('moving_average=200')
    expect(fromQuery('moving_average=200')).toEqual(overlay)
  })
})
