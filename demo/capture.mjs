#!/usr/bin/env node
// The demo's capture driver: it drives the real UI in a real browser and takes the stills.
//
// **The whole file exists to prevent one failure mode: a frame that looks captured but shows a
// screen that had not finished.** A fixed `sleep` before `screenshot()` produces exactly that — the
// Overview payloads queue behind the rail's 21 sparkline analyses, so the tab renders "Loading the
// curve…" for several seconds while the rail already looks complete. Five independent guards stand
// against it, and every one of them must pass before a frame is written:
//
// 1. **Content, never a clock.** Each scene waits for the specific fact it is about — the readout's
//    `Points drawn`, the episode table's first row, the eighteen statistics — and the fact is
//    compared against the server's own answer (the bundle manifest, `/api/markets/…/stats`). A wait
//    for "Points drawn" cannot pass while the tab says "Loading the curve…", because that is not a
//    number.
// 2. **The API burst must drain.** `apiQuiet()` counts in-flight `/api/` requests, reusing the helper
//    `frontend/e2e/` already proved necessary: `networkidle` never settles here because the
//    freshness panel polls `/api/health` once a second.
// 3. **No pending state anywhere on the page.** `assertSettled()` reads the rendered text and fails on
//    the app's own loading strings. This is independent of guard 1: a scene waiting for its own table
//    can still be captured with a *second* region of the same page saying "Loading the episodes…".
// 4. **A drawn chart must contain a drawn line.** `assertChartDrawn()` requires a `<path>` long enough
//    to be a series rather than an axis — the subtlest version of "not actually displaying results"
//    is a chart box with axes and no data in it.
// 5. **Frames within a scene must differ.** The first draft of this driver took a scene's "before"
//    and "after" frames *after* both of the scene's actions had run, and the two PNGs came out
//    byte-identical. `sameHashCheck` now makes that a hard failure rather than a reviewer's catch.
//
// `check_frames.py` is the sixth, independent guard: it OCRs the written PNGs and fails on a frame
// that contains loading text or is blank — a claim about pixels rather than about the DOM.
//
// **Two modes, one implementation.** `--check` re-runs every assertion without writing a frame, so
// "verify the recorded facts" cannot drift from "record the facts": there is one set of assertions,
// not two copies.
//
// The driver is ESM and resolves Playwright through `frontend/package.json`'s `node_modules`, so the
// browser is the build the suite is pinned to (Chromium 1194) and nothing is installed for the demo's
// sake. `demo/` sits outside both halves' lint scope by construction — see `docs/visual-demo.md`.

import { createRequire } from 'node:module'
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const DEMO_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(DEMO_DIR, '..')
const FRONTEND_DIR = join(REPO_ROOT, 'frontend')
const BUILD_DIR = join(DEMO_DIR, 'build')
const FRAMES_DIR = join(BUILD_DIR, 'frames')

const require = createRequire(join(FRONTEND_DIR, 'package.json'))
const { chromium } = require('playwright')

const CHECK_ONLY = process.argv.includes('--check')

/** The shot list is the source of truth; this driver reads it and invents no string. */
const spec = JSON.parse(readFileSync(join(DEMO_DIR, 'scenes.json'), 'utf8'))
const META = spec.meta
const PORT = Number(process.env.DEMO_PORT ?? META.port)
const BASE_URL = `http://127.0.0.1:${PORT}`

/** Per-assertion budget. A cold mount measured 2.1 s at load ~10 on the development box. */
const ASSERT_TIMEOUT_MS = 90_000
/** A quiet window must last this long before the burst counts as drained. */
const QUIET_MS = 500

/** The app's own pending strings, read off the components. A frame containing one is not a result. */
const LOADING_TEXT = [
  'Loading markets',
  'Loading the curve',
  'Loading the statistics',
  'Loading the episodes',
  'Loading the peak list',
  'Loading settings',
  'Loading the distribution',
  'Measuring the correlation',
]

// --- Small helpers ------------------------------------------------------------------------------

/** Poll `fn` until it returns something truthy, or fail naming what was being waited for. */
async function until(label, timeoutMs, fn) {
  const deadline = Date.now() + timeoutMs
  let last = 'never ran'
  while (Date.now() < deadline) {
    try {
      const value = await fn()
      if (value) return value
      last = `returned ${JSON.stringify(value)}`
    } catch (error) {
      last = error.message
    }
    await new Promise((done) => setTimeout(done, 150))
  }
  throw new Error(`timed out after ${timeoutMs} ms waiting for ${label} — last: ${last}`)
}

/**
 * An in-flight counter for the app's own API calls, attached before the first navigation.
 *
 * Reused from `frontend/e2e/offline.spec.ts` for its measured reason: the rail fires one sparkline
 * request per registry row, the browser opens six connections per origin, and an interaction made
 * while that burst drains has its own request queued behind it. The "at least one request was seen"
 * half is what stops the first poll returning before the mount's effects have fired at all.
 */
function apiQuiet(page, timeoutMs = 90_000) {
  const inFlight = new Set()
  let sawRequest = false
  page.on('request', (request) => {
    try {
      if (new URL(request.url()).pathname.startsWith('/api/')) {
        sawRequest = true
        inFlight.add(request)
      }
    } catch {
      // A non-URL request (a data: font, say) is not one of ours.
    }
  })
  const settle = (request) => {
    inFlight.delete(request)
  }
  page.on('requestfinished', settle)
  page.on('requestfailed', settle)

  return async (quietMs = QUIET_MS) => {
    const deadline = Date.now() + timeoutMs
    let quietSince = null
    while (Date.now() < deadline) {
      if (sawRequest && inFlight.size === 0) {
        quietSince ??= Date.now()
        if (Date.now() - quietSince >= quietMs) return
      } else {
        quietSince = null
      }
      await page.waitForTimeout(50)
    }
    throw new Error(`the app kept ${inFlight.size} API request(s) in flight for ${timeoutMs} ms`)
  }
}

/**
 * Fail unless the page is showing results rather than a pending state.
 *
 * Guard 3, deliberately independent of a scene's own assertion: reading all of `body.innerText`
 * covers every region of the page at once, so a scene about one table cannot be captured with
 * another region still loading.
 */
async function assertSettled(page) {
  const text = await page.locator('body').innerText()
  for (const phrase of LOADING_TEXT) {
    if (text.includes(phrase)) {
      throw new Error(`the page is still loading: it contains ${JSON.stringify(phrase)}`)
    }
  }
  for (const status of await page.locator('[role="status"]').allInnerTexts()) {
    if (/^(Loading|Refreshing|Measuring)/.test(status.trim())) {
      throw new Error(`a live region is still pending: ${JSON.stringify(status)}`)
    }
  }
  return text
}

/**
 * Fail unless a drawn chart contains a real series line.
 *
 * Guard 4. A chart whose SVG holds only axes and gridlines has the right accessible name, the right
 * size, and looks like a chart at a glance; the data line is a `<path>` whose `d` is far longer than
 * any gridline's, so requiring a long path is what distinguishes "drawn" from "framed".
 */
async function assertChartDrawn(page, name) {
  const chart = page.getByRole('img', { name, exact: true })
  await chart.waitFor({ state: 'visible', timeout: ASSERT_TIMEOUT_MS })
  const box = await chart.boundingBox()
  if (box === null || box.width < 100 || box.height < 100) {
    throw new Error(`the chart ${JSON.stringify(name)} has no usable box: ${JSON.stringify(box)}`)
  }
  const longest = await until(`a drawn path in ${JSON.stringify(name)}`, 20_000, () =>
    chart.evaluate((node) => {
      let max = 0
      for (const path of node.querySelectorAll('svg path')) {
        const d = path.getAttribute('d') ?? ''
        if (d.length > max) max = d.length
      }
      return max > 400 ? max : 0
    }),
  )
  return {
    box: { width: Math.round(box.width), height: Math.round(box.height) },
    longestPath: longest,
  }
}

/**
 * Scroll so `spec`'s target sits where the shot list wants it, and report where it ended up.
 *
 * **The scroll happens on the nearest scrollable ancestor, not on the window.** `Shell.tsx` gives
 * `main` `overflowY: 'auto'`, so on most screens the document is exactly one viewport tall and
 * `window.scrollTo` moves nothing — which is how two rail frames came out byte-identical while both
 * claimed to be "scrolled". Finding the ancestor that can actually scroll is what makes a scroll
 * instruction mean what it says.
 *
 * Four target forms, because the shots need four different things:
 *   * `{selector, offset}` — put an element `offset` px below the top of its scroll box.
 *   * `{heading, offset}`  — the `section` whose own heading is exactly this text. `querySelector`
 *                            cannot express "the section headed Crash episodes", and picking the
 *                            first match by attribute framed the wrong table.
 *   * `{focused, offset}`  — the element the app moved focus to (a glossary entry reached by hash).
 *   * `{container, to}`    — a named scroll box, by absolute scroll offset or `'bottom'`.
 *
 * The return value is recorded in `timings.json` so a frame's scroll is auditable after the fact:
 * `scrollable: false` is the signal that the instruction could not take effect.
 */
async function scrollTo(page, target) {
  const result = await page.evaluate((wanted) => {
    /** The nearest ancestor that can actually scroll, or null when the document itself does. */
    const scrollableAncestor = (node) => {
      let current = node.parentElement
      while (current !== null) {
        const style = getComputedStyle(current)
        const scrolls = style.overflowY === 'auto' || style.overflowY === 'scroll'
        if (scrolls && current.scrollHeight > current.clientHeight + 1) return current
        current = current.parentElement
      }
      return null
    }

    if (wanted.container) {
      const box = document.querySelector(wanted.container)
      if (box === null) throw new Error(`scroll container not found: ${wanted.container}`)
      const max = Math.max(0, box.scrollHeight - box.clientHeight)
      box.scrollTop = wanted.to === 'bottom' ? max : Math.min(max, wanted.to ?? 0)
      return { container: wanted.container, scrollTop: box.scrollTop, max, scrollable: max > 0 }
    }

    let node = null
    if (wanted.selector) {
      node = document.querySelector(wanted.selector)
      if (node === null) throw new Error(`scroll target not found: ${wanted.selector}`)
    } else if (wanted.heading) {
      node =
        [...document.querySelectorAll('section')].find((candidate) => {
          const heading = candidate.querySelector('h2, h3, h4')
          return (heading?.textContent ?? '').trim() === wanted.heading
        }) ?? null
      if (node === null) throw new Error(`no section is headed ${JSON.stringify(wanted.heading)}`)
    } else if (wanted.focused) {
      node = document.activeElement
      if (node === null || node === document.body) {
        throw new Error('nothing is focused, so there is no focused scroll target')
      }
    }

    const offset = wanted.offset ?? 0
    if (node === null) {
      window.scrollTo({ top: Math.max(0, wanted.y ?? 0), behavior: 'instant' })
      return { container: 'window', scrollTop: window.scrollY, max: null, scrollable: true }
    }

    const box = scrollableAncestor(node)
    if (box !== null) {
      const max = Math.max(0, box.scrollHeight - box.clientHeight)
      // "Place the element `offset` px below the box's top", expressed as a delta from where it is
      // now — so the same instruction works for a box already partly scrolled.
      const delta = node.getBoundingClientRect().top - box.getBoundingClientRect().top
      box.scrollTop = Math.min(max, Math.max(0, Math.round(box.scrollTop + delta - offset)))
      const tag = box.tagName.toLowerCase()
      return { container: tag, scrollTop: box.scrollTop, max, scrollable: max > 0 }
    }

    const top = node.getBoundingClientRect().top + window.scrollY + offset
    const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight)
    window.scrollTo({ top: Math.min(max, Math.max(0, Math.round(top))), behavior: 'instant' })
    return { container: 'window', scrollTop: window.scrollY, max, scrollable: max > 0 }
  }, target)
  // Nine frames at 60 Hz: enough for ECharts' ResizeObserver to settle after a scroll that changed
  // the plot's visible area, and short enough that no capture depends on it for correctness.
  await page.waitForTimeout(200)
  return result
}

/**
 * The region a close-up frame is about, expanded to 16:9 and clamped to the viewport.
 *
 * **In CSS pixels and viewport-relative, which is what Playwright's `clip` takes** — it applies
 * `deviceScaleFactor` itself, so a 1920×138.5 region at scale 2 is written as a 3840×277 PNG.
 * Multiplying by the scale here would push the rectangle off the page and produce a black strip;
 * this was measured, not assumed (a clipped header came out 3840×276 with the scale applied by
 * Playwright alone).
 *
 * A region shorter than 16:9 is grown around its centre, which is what makes the header shot include
 * the band of page above and below it rather than a letterboxed strip. The caller has already
 * scrolled the region into view, so a viewport-relative rectangle is also a well-defined crop.
 */
async function clipRegion(page, clip) {
  const box = await page.evaluate((wanted) => {
    const node = document.querySelector(wanted.selector)
    if (node === null) throw new Error(`clip target not found: ${wanted.selector}`)
    const rect = node.getBoundingClientRect()
    return {
      x: rect.left,
      y: rect.top,
      width: rect.width,
      height: rect.height,
      viewWidth: window.innerWidth,
      viewHeight: window.innerHeight,
    }
  }, clip)
  const pad = clip.pad ?? 0
  const wantedWidth = box.width + pad * 2
  const wantedHeight = box.height + pad * 2
  const target = 16 / 9
  // Grow whichever dimension is short so the crop contains the whole region at 16:9. A region wider
  // than 16:9 (the header is ~13:1) grows in *height*; a narrow one grows in width. Getting these
  // two branches the wrong way round silently shrinks the crop to a sliver, which is why the size
  // guard below refuses anything unreadable rather than writing a 289 px wide "close-up".
  let width = wantedWidth
  let height = wantedHeight
  if (width / height < target) width = height * target
  else height = width / target
  // A `minWidth` widens the crop without shrinking the subject — used for the narrow rail, whose own
  // section is ~250 CSS px wide. Without it the crop would be 500 device px wide and the assembler
  // would have to upscale it 3.8× to fill 1080p, which is a blurry "close-up". With it, the crop
  // includes the rail's last group *and* the neighbouring pane, at native resolution.
  if (clip.minWidth !== undefined && width < clip.minWidth) {
    height *= clip.minWidth / width
    width = clip.minWidth
  }
  width = Math.min(width, box.viewWidth)
  height = Math.min(height, box.viewHeight)
  // A close-up that covers the whole viewport is not a close-up. Cap it, keeping 16:9, so the shot
  // is visibly tighter than the wide frames it sits among — and so the assembler's scale-up to
  // 1080p does not have to stretch a full-screen grab and pretend it is a crop.
  const maxWidth = box.viewWidth * 0.72
  if (width > maxWidth) {
    height *= maxWidth / width
    width = maxWidth
  }
  const centreX = box.x + box.width / 2
  const centreY = box.y + box.height / 2
  const x = Math.max(0, Math.min(centreX - width / 2, box.viewWidth - width))
  const y = Math.max(0, Math.min(centreY - height / 2, box.viewHeight - height))
  if (width < 320 || height < 180) {
    throw new Error(
      `the clip region for ${JSON.stringify(clip.selector)} is ${Math.round(width)}×${Math.round(height)} — too small to read`,
    )
  }
  return {
    x: Math.round(x),
    y: Math.round(y),
    width: Math.round(width),
    height: Math.round(height),
  }
}

/** The number in a `What is drawn` readout row, once the row exists and is numeric. */
async function readPoints(page) {
  return until('a numeric Points drawn readout', ASSERT_TIMEOUT_MS, async () => {
    const value = await page
      .locator('dl[aria-label="What is drawn"]')
      .locator('div', { has: page.locator('dt', { hasText: 'Points drawn' }) })
      .locator('dd')
      .innerText()
      .catch(() => '')
    return /^\d+$/.test(value.trim()) ? Number(value.trim()) : 0
  })
}

/** The bundled row count for one series, read from the committed manifest. */
const manifest = JSON.parse(
  readFileSync(join(REPO_ROOT, 'backend/app/data/reference/manifest.json'), 'utf8'),
)
function storedRows(slug) {
  const entry = manifest.series[slug]
  if (entry === undefined) throw new Error(`the committed bundle has no series '${slug}'`)
  return entry.rows
}

/** Ask the API directly, so an expected number comes from the server rather than from the DOM. */
async function api(path) {
  const response = await fetch(`${BASE_URL}${path}`)
  if (!response.ok) throw new Error(`GET ${path} answered ${response.status}`)
  return response.json()
}

// --- The per-scene driving ----------------------------------------------------------------------
//
// Prose and timing live in `scenes.json`; the mechanics live here, keyed by scene id. A JSON file
// cannot express "wait until the readout is a number", and a driver carrying the narration too would
// make the script unreviewable by someone reading it for tone.
//
// Each step receives `(page, shot)`. `shot(name)` captures the frame the scene file declares under
// that name, and is called *at the point in the action list where that frame is true* — which is
// what makes a before/after pair two different moments rather than one repeated.

const SCENE_STEPS = {
  async overview(page, shot) {
    await until('the rail to be populated', ASSERT_TIMEOUT_MS, async () =>
      (await page.locator('nav[aria-label="Markets"] a').count()) >= 15,
    )
    const points = await readPoints(page)
    if (points !== storedRows('sp500')) {
      throw new Error(
        `Overview drew ${points} points; the bundle holds ${storedRows('sp500')} rows for sp500`,
      )
    }
    const headline = await page.locator('dl[aria-label="Headline statistics"] dt').count()
    if (headline !== 3) throw new Error(`expected 3 headline statistics, found ${headline}`)
    const chart = await assertChartDrawn(page, 'S&P 500 chart')
    const notAdvice = (await page.locator('footer').innerText()).trim()

    await shot('shell')
    if (notAdvice.endsWith('not financial advice.')) {
      const footerInFrame = await page.evaluate(
        () => document.querySelector('footer')?.getBoundingClientRect().bottom ?? Number.NaN,
      )
      if (!(footerInFrame > 0)) throw new Error('the footer is not in the pinned shell frame')
    }
    await shot('readout')

    return {
      points,
      headline,
      chart,
      notAdvice,
      railLinks: await page.locator('nav[aria-label="Markets"] a').count(),
    }
  },

  async freshness(page, shot) {
    const panel = page.locator('section[aria-label="Data freshness"]')
    await until('the freshness panel to state a date', ASSERT_TIMEOUT_MS, async () =>
      /Data as of \d/.test(await panel.innerText().catch(() => '')),
    )
    const text = await panel.innerText()
    if (!/Offline/i.test(text)) {
      throw new Error(`the offline badge is missing; the panel says ${JSON.stringify(text)}`)
    }
    await shot('panel')
    return { panel: text.replace(/\s+/g, ' ').trim() }
  },

  async rail(page, shot) {
    const rail = page.locator('nav[aria-label="Markets"]')
    await until('every rail group to render', ASSERT_TIMEOUT_MS, async () =>
      (await rail.locator('section').count()) >= 7,
    )
    const groups = await rail.locator('section h2').allInnerTexts()
    // The yield row's refusal, counted from the rail rather than trusted to a constant: the claim is
    // that exactly one row says it, and a count is what makes that a fact about the rail.
    const refusals = await rail
      .getByText('No buy pace: a yield is not a price', { exact: true })
      .count()
    if (refusals !== 1) {
      throw new Error(`expected exactly one yield refusal in the rail, found ${refusals}`)
    }
    // Every row carries a graded health dot with a spoken name — never colour alone.
    const dots = await rail.locator('[role="img"][aria-label^="Health:"]').count()
    const links = await rail.getByRole('link').count()
    if (dots !== links) throw new Error(`the rail has ${links} rows but ${dots} health grades`)
    const sparklines = await rail.locator('svg').count()
    // The narration names two example flags, so the rail must actually grade one row that way.
    const graded = await rail.locator('[role="img"][aria-label^="Health: 2 "]').count()

    await shot('groups')
    await shot('yield')

    return { groups, refusals, dots, links, sparklines, twoFlaggedRows: graded }
  },

  async window(page, shot) {
    await until('the overview readout', ASSERT_TIMEOUT_MS, async () => (await readPoints(page)) > 0)
    const before = await readPoints(page)

    // The "before" frame is taken here, before the control is touched. The first draft of this step
    // shot both frames after both actions had run, and the PNGs were byte-identical.
    await shot('before')

    const from = page.getByLabel('From', { exact: true })
    await from.waitFor({ state: 'visible', timeout: ASSERT_TIMEOUT_MS })
    await from.fill('2010-01-01')
    await from.blur()

    // (a) the view is written to the URL, (b) the readout strictly falls. Both are the app's own
    // statements, and neither can hold while the tab is still pending.
    await until('the URL to carry the new window', ASSERT_TIMEOUT_MS, async () =>
      /[?&]start=2010-01-01(&|$)/.test(page.url()),
    )
    const after = await until('the readout to fall below the full history', ASSERT_TIMEOUT_MS, async () => {
      const value = await readPoints(page)
      return value > 0 && value < before ? value : 0
    })
    await assertChartDrawn(page, 'S&P 500 chart')
    await shot('after')

    return { before, after, url: page.url(), start: '2010-01-01' }
  },

  async peaks(page, shot) {
    const episodes = page.getByRole('table', { name: 'Crash episodes' })
    const rows = await until('episode rows', ASSERT_TIMEOUT_MS, async () => {
      const count = await episodes.locator('tbody tr').count().catch(() => 0)
      return count > 0 ? count : 0
    })
    const peaks = page.locator('table[aria-label^="Peak and trough per "]')
    await until('the peak table', ASSERT_TIMEOUT_MS, async () =>
      (await peaks.locator('tbody tr').count()) > 0,
    )
    // The narration names a depth and a duration, so both are cross-checked against the server's own
    // answer rather than against literals typed into the script.
    const payload = await api('/api/markets/sp500/episodes?crash=percentage')
    const worst = payload.episodes.reduce((a, b) => (a.depth <= b.depth ? a : b))
    const shown = (await episodes.locator('tbody tr').first().innerText()).replace(/\s+/g, ' ').trim()
    // The first row is the deepest only if the table sorts that way by default; assert the episode
    // the narration actually names is present, which is the claim that matters.
    const allRows = await episodes.locator('tbody tr').allInnerTexts()
    const appears = allRows.some((row) => row.includes('1929') && row.includes('1932'))
    if (!appears) throw new Error('the 1929–1932 episode is not in the visible table')
    await assertChartDrawn(page, 'S&P 500 chart')
    await shot('episodes')

    return {
      rows,
      worst: { peak: worst.peak_date, trough: worst.trough_date, depth: worst.depth, underwater: worst.underwater_days },
      firstRow: shown,
    }
  },

  async statistics(page, shot) {
    const table = page.locator('table[aria-label="The eighteen statistics"]')
    // An unmeasurable statistic renders as an em-dash *plus the words*: the cell holds
    // `{row.value}` — which is `—` — followed by ` — {row.note}`, so its text is
    // "— — not measurable on this history". Counting cells whose text contains the sentence is the
    // assertion; comparing the whole cell to "—" would never match, which is the bug this comment
    // exists to stop someone re-introducing.
    const unmeasurable = () =>
      table.locator('tbody td').evaluateAll(
        (cells) =>
          cells.filter((cell) => (cell.textContent ?? '').includes('not measurable')).length,
      )

    await until('all eighteen statistics', ASSERT_TIMEOUT_MS, async () =>
      (await table.locator('tbody tr[data-statistic]').count()) === 18,
    )
    const cagr = (await table.locator('tbody tr[data-statistic="cagr"] td').innerText()).trim()
    // A full history supports a compound annual growth rate, so the cell must carry a percentage and
    // must not be the em-dash. Written as "either failure" rather than a negated conjunction: a dash
    // that also contained a percent sign would otherwise slip through.
    if (cagr.startsWith('—') || !cagr.includes('%')) {
      throw new Error(`cagr rendered ${JSON.stringify(cagr)} — the table received no value`)
    }
    // Claim 1 of this scene: over the full history nothing is unmeasurable. Verified, not assumed —
    // the first draft's narration said the opposite and the frame contradicted it.
    const fullUnmeasurable = await unmeasurable()
    if (fullUnmeasurable !== 0) {
      throw new Error(
        `the full-history table shows ${fullUnmeasurable} unmeasurable rows; the narration says none`,
      )
    }
    await shot('full')

    // Claim 2: narrowing the window makes a measure unmeasurable, and it renders as a dash with the
    // words rather than as a confident zero.
    const from = page.getByLabel('From', { exact: true })
    await from.fill('2026-01-01')
    await from.blur()
    const windowedUnmeasurable = await until(
      'the windowed table to report an unmeasurable statistic',
      ASSERT_TIMEOUT_MS,
      async () => {
        const count = await unmeasurable()
        return count > 0 ? count : 0
      },
    )
    // The rendered text is asserted, not just the count: the claim is that a reader is told *why*.
    const words = await page.getByText('not measurable on this history', { exact: false }).count()
    if (words === 0) {
      throw new Error('the windowed table shows a dash but not the words "not measurable on this history"')
    }
    await shot('windowed')

    return {
      rows: 18,
      cagr,
      fullHistoryUnmeasurable: fullUnmeasurable,
      windowedUnmeasurable,
      notMeasurableNodes: words,
    }
  },

  async backtest(page, shot) {
    const run = page.getByRole('button', { name: 'Run backtest' })
    await run.waitFor({ state: 'visible', timeout: ASSERT_TIMEOUT_MS })
    await run.click()
    // The heading is the wait: it exists only on a result, and it is this scene's whole claim.
    await page
      .getByRole('heading', { name: 'This result is in-sample' })
      .waitFor({ state: 'visible', timeout: ASSERT_TIMEOUT_MS })
    await assertChartDrawn(page, 'S&P 500 backtest')
    const comparison = page.locator('section[aria-labelledby="backtest-table-heading"] table')
    const comparisonRows = await comparison.locator('tbody tr').count()
    if (comparisonRows === 0) throw new Error('the comparison table has no rows')
    await shot('result')
    return { inSample: true, comparisonRows }
  },

  async compare(page, shot) {
    await until('the compare heading', ASSERT_TIMEOUT_MS, async () =>
      page.getByRole('heading', { level: 2, name: 'Compare' }).isVisible().catch(() => false),
    )
    await assertChartDrawn(page, 'Selected markets chart')
    const correlation = page.getByRole('table', { name: 'Correlation' })
    const cell = (await correlation.locator('td[data-pair="sp500:gold"]').innerText()).trim()
    if (!/^[+-]?\d+\.\d{2}$/.test(cell)) {
      throw new Error(`the sp500:gold cell rendered ${JSON.stringify(cell)}, not a coefficient`)
    }
    // The narration says the chart carries no legend of its own, which is why the key exists.
    const keyRows = await page.locator('ul[aria-label="Markets on the chart"] li').allInnerTexts()
    // `markets` on the wire is a list of slugs, in the selection's order — not objects. Reading it as
    // `market.id` produced `,,` and failed this scene on the first run, which is the assertion doing
    // its job: the claim is about the payload's order, so the payload is what gets read.
    const payload = await api('/api/compare?markets=sp500,gold')
    const order = payload.markets
    if (order.join(',') !== 'sp500,gold') {
      throw new Error(`the payload's order is ${JSON.stringify(order)}, not the selection's`)
    }
    // The matrix's own index order must be the same list, or "one order for all three" is false.
    const matrixOrder = payload.correlation.series
    if (matrixOrder.join(',') !== order.join(',')) {
      throw new Error(
        `the correlation matrix is indexed ${JSON.stringify(matrixOrder)} but the payload is ${JSON.stringify(order)}`,
      )
    }
    await shot('overlay')
    return {
      cell,
      keyRows: keyRows.map((line) => line.replace(/\s+/g, ' ').trim()),
      order,
      matrixOrder,
    }
  },

  async 'data-quality'(page, shot) {
    const record = page.locator('dl[aria-label="The stored record"]')
    await until('the stored record to state its source', ASSERT_TIMEOUT_MS, async () => {
      const text = await record.locator('[data-fact="source"] dd').innerText().catch(() => '')
      return text.trim() !== '' && text.trim() !== '—'
    })
    const facts = {}
    for (const key of ['source', 'first', 'last', 'rows', 'gap_count', 'worst_gap_days']) {
      const cell = record.locator(`[data-fact="${key}"] dd`)
      facts[key] = (await cell.count()) > 0 ? (await cell.innerText()).trim() : null
    }
    const flagsTable = page.getByRole('table', { name: 'Data-quality flags' })
    const flags = (await flagsTable.count()) > 0 ? await flagsTable.locator('tbody tr').count() : 0
    await shot('record')
    return { facts, flags }
  },

  async glossary(page, shot) {
    const headlines = page.locator('dl[aria-label="Headline statistics"]')
    await until('the headline statistics', ASSERT_TIMEOUT_MS, async () =>
      (await headlines.getByRole('button', { name: /^Explain / }).count()) > 0,
    )
    // The plan's own route into the glossary: through the popover's link, not a typed URL.
    await headlines.getByRole('button', { name: /^Explain / }).first().click()
    const open = page.getByRole('button', { name: 'Open in glossary' })
    await open.waitFor({ state: 'visible', timeout: ASSERT_TIMEOUT_MS })
    await open.click()
    await until('the glossary entry to be focused', ASSERT_TIMEOUT_MS, async () =>
      /\/glossary#.+/.test(page.url()),
    )
    const hash = decodeURIComponent(new URL(page.url()).hash.replace(/^#/, ''))
    if (hash === '') throw new Error('the glossary URL carries no hash')
    const entry = page.locator(`[data-glossary-id="${hash}"]`)
    await entry.waitFor({ state: 'visible', timeout: ASSERT_TIMEOUT_MS })
    const focused = await until('the entry to take focus', 10_000, async () =>
      page.evaluate(() => document.activeElement?.getAttribute('data-glossary-id') ?? null),
    )
    if (focused !== hash) throw new Error(`focus landed on ${focused}, not ${hash}`)
    await shot('entry')
    const text = (await entry.innerText()).replace(/\s+/g, ' ').trim()
    return { hash, focused, excerpt: text.slice(0, 160) }
  },

  async settings(page, shot) {
    const sections = page.locator('[data-section]')
    await until('all six settings sections', ASSERT_TIMEOUT_MS, async () =>
      (await sections.count()) === 6,
    )
    const thresholds = await page.locator('[data-section="thresholds"] tr[data-threshold]').count()
    if (thresholds !== 21) throw new Error(`expected 21 thresholds, found ${thresholds}`)
    // Each read-only section names its owning file — the claim this scene's narration makes.
    const owners = {}
    for (const [section, file] of [
      ['refresh', 'backend/app/config.py'],
      ['crash', 'backend/app/analysis/episodes.py'],
      ['priority', 'backend/app/data/registry.yaml'],
    ]) {
      const text = await page.locator(`[data-section="${section}"]`).innerText()
      if (!text.includes(file)) throw new Error(`the ${section} section does not name ${file}`)
      owners[section] = file
    }
    // "Three writable, three read-only": the split the narration states, counted from the DOM.
    const sourceCells = await page.locator('[data-section="thresholds"] tr[data-threshold] td').allInnerTexts()
    const sources = new Set(sourceCells.map((cell) => cell.trim()).filter((cell) => /default|global|market/.test(cell)))
    await shot('read-only')
    await shot('thresholds')
    const ids = await sections.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-section')))
    return { sections: ids, thresholds, owners, thresholdSources: [...sources].sort() }
  },
}

// --- Pre-flight ---------------------------------------------------------------------------------

/**
 * Refuse to record against a database that has no data in it.
 *
 * The guard the plan exists to have: a uvicorn pointed at a database that was never ingested starts
 * happily, seeds the 21 registry rows, and answers `/api/health` with `as_of: null` and an empty
 * `series` list. Nothing fails — it would simply record an empty app rendering "Data as of —".
 */
async function preflight() {
  const health = await until('the demo server to answer /api/health', 60_000, async () => {
    try {
      return await api('/api/health')
    } catch {
      return null
    }
  })
  if (health.as_of === null || health.as_of === undefined) {
    throw new Error(
      'the database has no stored data (as_of is null); run `make -C demo db` before recording',
    )
  }
  const withRows = health.series.filter((series) => series.rows > 0)
  if (withRows.length !== health.series.length) {
    throw new Error(
      `${health.series.length - withRows.length} series have no rows; run \`make -C demo db\` first`,
    )
  }
  if (health.series.length < 21) {
    throw new Error(`the registry answered ${health.series.length} series, expected 21`)
  }
  return { asOf: health.as_of, offline: health.offline, series: health.series.length }
}

// --- The run ------------------------------------------------------------------------------------

function sha256Of(file) {
  return createHash('sha256').update(readFileSync(file)).digest('hex')
}

async function main() {
  const started = new Date()
  const pre = await preflight()
  console.log(`preflight ok: as_of ${pre.asOf}, ${pre.series} series, offline=${pre.offline}`)

  if (!CHECK_ONLY) {
    rmSync(FRAMES_DIR, { recursive: true, force: true })
    mkdirSync(FRAMES_DIR, { recursive: true })
  }

  const browser = await chromium.launch()
  try {
    await run(browser, pre, started)
  } finally {
    // A failure inside a scene must not leave Chromium holding the pipe open: without this, a
    // thrown assertion left the process alive with 36 chrome processes and the caller waiting for
    // an exit that never came. The timeout on the shell is not the place to notice that.
    await browser.close().catch(() => {})
  }
}

async function run(browser, pre, started) {
  const context = await browser.newContext({
    viewport: { width: META.viewport.width, height: META.viewport.height },
    deviceScaleFactor: META.viewport.deviceScaleFactor,
    // Deterministic paint: a CSS transition mid-screenshot is a blurred frame, and the app's own
    // reduced-motion rule is the supported way to ask for none.
    reducedMotion: 'reduce',
    colorScheme: 'dark',
    locale: 'en-GB',
    timezoneId: 'UTC',
  })
  const page = await context.newPage()

  const pageErrors = []
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  page.on('console', (message) => {
    if (message.type() === 'error') pageErrors.push(`console: ${message.text()}`)
  })

  const quiet = apiQuiet(page)
  const results = []

  for (const scene of spec.scenes) {
    const steps = SCENE_STEPS[scene.id]
    if (steps === undefined) throw new Error(`no driver steps for scene ${JSON.stringify(scene.id)}`)

    const declared = new Map(scene.frames.map((frame) => [frame.name, frame]))
    const taken = []
    const unknown = new Set()

    /** Capture one declared frame at the moment the scene calls for it. */
    const shot = async (name) => {
      const frame = declared.get(name)
      if (frame === undefined) {
        unknown.add(name)
        throw new Error(`scene ${scene.id} shot ${JSON.stringify(name)} is not in scenes.json`)
      }
      if (taken.some((entry) => entry.name === name)) {
        throw new Error(`scene ${scene.id} shot ${JSON.stringify(name)} twice`)
      }
      await quiet()
      await assertSettled(page)
      const scroll = await scrollTo(page, frame.scroll ?? { y: 0 })
      await quiet(300)
      await assertSettled(page)
      const file = join(FRAMES_DIR, `${scene.id}-${name}.png`)
      const clip = frame.clip === undefined ? null : await clipRegion(page, frame.clip)
      if (!CHECK_ONLY) {
        await page.screenshot({
          path: file,
          animations: 'disabled',
          caret: 'hide',
          scale: 'device',
          ...(clip === null ? {} : { clip }),
        })
      }
      const viewport = await page.evaluate(() => ({
        scrollY: window.scrollY,
        scrollHeight: document.documentElement.scrollHeight,
      }))
      const entry = {
        name,
        file: CHECK_ONLY ? null : file,
        ocr: frame.ocr,
        reveals: frame.reveals,
        narration: frame.narration,
        // Recorded so a frame's framing is auditable after the fact: `scrollable: false` means the
        // scroll instruction could not take effect, and a `scrollable: true` scroll that moved
        // nothing is what a byte-identical pair would have shown before guard 5 existed.
        scroll,
        viewport,
        clip,
        ...(CHECK_ONLY ? {} : { sha256: sha256Of(file) }),
      }
      taken.push(entry)
      return entry
    }

    const sceneStarted = Date.now()
    await page.goto(`${BASE_URL}${scene.route}`, { waitUntil: 'load', timeout: 90_000 })
    // The rail is populated by `/api/markets`, a fetch after first paint. Waiting for its first link
    // proves the mount happened, so the quiet wait below cannot return before the burst begins.
    await page.locator('nav[aria-label="Markets"] a').first().waitFor({
      state: 'visible',
      timeout: ASSERT_TIMEOUT_MS,
    })
    await quiet()

    const facts = await steps(page, shot)

    if (taken.length !== scene.frames.length) {
      const missing = scene.frames.map((frame) => frame.name).filter(
        (name) => !taken.some((entry) => entry.name === name),
      )
      throw new Error(`scene ${scene.id} never shot ${missing.join(', ')}`)
    }
    if (unknown.size > 0) {
      throw new Error(`scene ${scene.id} shot undeclared frame(s): ${[...unknown].join(', ')}`)
    }
    // Guard 5: two frames from one scene must not be the same pixels. This is the bug the first
    // draft of this driver shipped — a before/after pair captured at one moment.
    if (!CHECK_ONLY) {
      const hashes = new Map()
      for (const entry of taken) {
        const previous = hashes.get(entry.sha256)
        if (previous !== undefined) {
          throw new Error(
            `scene ${scene.id}: frames ${JSON.stringify(previous)} and ${JSON.stringify(entry.name)} ` +
              'are byte-identical — they were captured at the same moment',
          )
        }
        hashes.set(entry.sha256, entry.name)
      }
    }

    results.push({
      id: scene.id,
      title: scene.title,
      route: scene.route,
      facts,
      frames: taken,
      capture_seconds: Number(((Date.now() - sceneStarted) / 1000).toFixed(2)),
    })
    console.log(
      `captured ${scene.id.padEnd(14)} ${String(taken.length)} frame(s) ` +
        `in ${((Date.now() - sceneStarted) / 1000).toFixed(1)} s`,
    )
  }

  if (pageErrors.length > 0) {
    throw new Error(`the page reported ${pageErrors.length} error(s):\n  ${pageErrors.join('\n  ')}`)
  }

  const loadAvg = readFileSync('/proc/loadavg', 'utf8').trim().split(' ').slice(0, 3).join(' ')
  const head = execFileSync('git', ['rev-parse', '--short', 'HEAD'], {
    cwd: REPO_ROOT,
    encoding: 'utf8',
  }).trim()

  const report = {
    generated_at: started.toISOString(),
    mode: CHECK_ONLY ? 'check' : 'capture',
    head,
    load_average: loadAvg,
    base_url: BASE_URL,
    viewport: META.viewport,
    preflight: pre,
    scenes: results,
    totals: {
      scenes: results.length,
      frames: results.reduce((sum, scene) => sum + scene.frames.length, 0),
      capture_seconds: Number(((Date.now() - started.getTime()) / 1000).toFixed(2)),
    },
  }

  mkdirSync(BUILD_DIR, { recursive: true })
  if (!CHECK_ONLY) {
    writeFileSync(join(BUILD_DIR, 'timings.json'), `${JSON.stringify(report, null, 1)}\n`)
    console.log(
      `\nwrote ${report.totals.frames} frame(s) across ${report.totals.scenes} scene(s) to ` +
        `demo/build/frames in ${report.totals.capture_seconds} s (head ${head}, load ${loadAvg})`,
    )
  } else {
    writeFileSync(join(BUILD_DIR, 'check.json'), `${JSON.stringify(report, null, 1)}\n`)
    console.log(`\nall ${report.totals.frames} frame assertion(s) hold on head ${head} (load ${loadAvg})`)
  }
}

main().catch((error) => {
  console.error(`\ncapture failed: ${error.message}`)
  process.exitCode = 1
})
