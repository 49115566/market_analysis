// The Playwright harness: one browser, one spec, one server it starts itself.
//
// The suite's job is narrow and its configuration says so. It runs the built bundle over the real
// FastAPI process, against a scratch database ingested from the committed offline bundle, with
// `OFFLINE=1` so nothing in the run can reach the network. Four decisions shape the file.
//
// 1. **`webServer` is conditional, and that is the skip guard's other half.** Playwright starts a
//    `webServer` *before* it runs any test, so a non-optional one would fail at startup on a machine
//    with no `frontend/dist` — before the spec's own `test.skip` could decline to run. Gating the
//    server on `e2eReady()` is what makes "skips rather than fails" true of the tier, exactly as
//    `backend/tests/test_static.py`'s `needs_build` makes it true of the two built-shell tests.
//    `E2E_REQUIRE` then flips the whole thing: `make e2e` sets it, and a missing precondition throws
//    here with the actionable sentence instead of reporting a skip as a pass.
//
// 2. **`reuseExistingServer: false`.** Reusing whatever already holds the port would silently point
//    the smoke test at a server with a *different* database — a dev server on `data/market.db`, or a
//    leftover process — and the milestone's claim is specifically "against an ingested scratch
//    database". A port clash should fail loudly once, not produce a green test about the wrong data.
//
// 3. **The server command is a Makefile target, not a compound shell string.** `make e2e-serve`
//    ingests the scratch database on demand and then runs uvicorn; the split between what this file
//    owns (the port) and what the Makefile owns (`DB_PATH`, `OFFLINE`) is deliberate, so each fact
//    about the run is spelled once. It is deliberately **not** `make run`: that target is
//    `run: build`, which would rebuild `tsc -b && vite build` on every browser run and make the
//    "dist already exists" precondition circular.
//
// 4. **One worker, no parallelism, generous timeouts.** This is one spec against one server. A cold
//    `GET /api/markets` is 1 376 ms and `sp500/series` 1 097 ms on a full history (plan §1.1), and
//    the Overview tab issues four slots plus a sparkline per rail row, so the 5 s default per
//    assertion would be a flake generator on a loaded box — the same class of load flake milestone 2
//    exists to repair. 15 s per assertion and 90 s per test are 5–10× the measured cost, which is
//    the house rule the backend's ceiling constants state in their own comments.
//
// The Chromium pin is load-bearing: `@playwright/test` is pinned to `1.56.1` in `package.json`
// because that line's `playwright-core` maps Chromium to revision **1194**, which is one of the
// builds already in `~/.cache/ms-playwright` on the development box — so `make e2e` runs with no
// download at all, and the run stays offline. Bumping the pin without running
// `npx playwright install chromium` first turns a green target into a launch failure.

import { resolve } from 'node:path'

import { defineConfig, devices } from '@playwright/test'

import { assertE2EReady, e2eReady, E2E_SKIP_REASON, FRONTEND_DIR } from './e2e/preconditions'

/**
 * The port the suite's own server listens on: fixed and uncommon, so it does not collide with
 * `make run`'s default 8000 or with a second checkout's `PORT=8001`.
 */
export const E2E_PORT = 4399

/** The one origin every request goes to, and where `webServer` waits for readiness. */
export const E2E_BASE_URL = `http://127.0.0.1:${E2E_PORT}`

/** The repository root, which is where `make` has to run from: `frontend/`'s parent. */
const REPO_ROOT = resolve(FRONTEND_DIR, '..')

// `make e2e` is the unconditional spelling: it sets this, and a missing `dist` or browser throws the
// actionable sentence rather than skipping. `make test` never sets it, so the tier keeps its skip.
if (process.env.E2E_REQUIRE === '1') {
  assertE2EReady()
} else if (!e2eReady()) {
  // Said once, on the console, so a skipped run is legible without opening the report.
  console.log(`e2e: skipping the browser suite — ${E2E_SKIP_REASON}`)
}

const ready = e2eReady()

export default defineConfig({
  testDir: './e2e',
  // Where a failed run's trace and screenshot land. Gitignored, like `dist` and `node_modules`.
  outputDir: './test-results',
  fullyParallel: false,
  workers: 1,
  // A stray `test.only` must not turn the suite into a one-case green.
  forbidOnly: true,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  use: {
    baseURL: E2E_BASE_URL,
    // A real viewport, not a device preset: the rail, the tab strip and the chart are laid out in
    // CSS grid, and the chart's `ResizeObserver` refuses a zero-sized measurement.
    ...devices['Desktop Chrome'],
    viewport: { width: 1280, height: 900 },
    // Kept on failure only, so a red run is diagnosable and a green one writes nothing.
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: ready
    ? {
        command: 'make e2e-serve',
        cwd: REPO_ROOT,
        // `process.env` is passed through, so only the port has to be named here: it is this
        // file's fact, because `baseURL` above depends on it. The database path and `OFFLINE=1`
        // live in the `e2e-serve` recipe, where they are visible to anyone running it by hand.
        env: { PORT: String(E2E_PORT) },
        url: `${E2E_BASE_URL}/api/health`,
        // Generous, because the first run of a fresh checkout ingests 21 series (~3.6 s) before
        // uvicorn starts.
        timeout: 120_000,
        reuseExistingServer: false,
        stdout: 'pipe',
        stderr: 'pipe',
      }
    : undefined,
})
