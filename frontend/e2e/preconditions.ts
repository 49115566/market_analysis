// The one predicate that decides whether the browser suite can run, and the one sentence that says
// why not. Both the config and the spec read it, so they cannot disagree.
//
// Two facts have to hold before this suite is meaningful, and both are offline file checks — no
// request, no probe, nothing that could hang on a machine with no network:
//
// 1. **`frontend/dist/index.html` exists.** The `webServer` below serves the *built* bundle, not the
//    Vite dev server, so the smoke test exercises what ships. Without a build there is nothing to
//    serve, and the app would answer `/` with a 404 (`main.py` mounts the static files only when the
//    dist is present).
// 2. **A Chromium build resolves.** `chromium.executablePath()` is the path Playwright would launch;
//    it is computed from `playwright-core`'s `browsers.json` and `PLAYWRIGHT_BROWSERS_PATH` with no
//    lookup, and `existsSync` on it is exactly "has `npx playwright install chromium` been run".
//
// This is `backend/tests/test_static.py`'s `needs_build` pattern, one layer out: a test that skips
// with a reason instead of failing when the artifact it needs is absent, so `make test` stays green
// and offline on a clean checkout. `make e2e` is the unconditional spelling — it sets `E2E_REQUIRE`
// and gets `assertE2EReady()` instead, which throws the same sentence rather than skipping.

import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { chromium } from '@playwright/test'

/** `frontend/`, from this file's own location: `e2e/` sits directly under it. */
export const FRONTEND_DIR = fileURLToPath(new URL('..', import.meta.url))

/** The build the server will serve — `FRONTEND_DIST` in `backend/app/config.py`. */
export const DIST_INDEX = fileURLToPath(new URL('../dist/index.html', import.meta.url))

/** Where the browser build Playwright will launch lives, or `''` when none resolves. */
export function chromiumPath(): string {
  return chromium.executablePath()
}

/** What is missing, in the operator's own terms — the actionable half of the skip. */
export const E2E_SKIP_REASON =
  'frontend/dist or a Chromium build is missing; run `make build` and `npx playwright install chromium`'

/**
 * Whether the browser suite can run here: a built `dist` and a resolvable Chromium, both present.
 *
 * Deliberately existence-only, with no mtime comparison: `test_static.py`'s `needs_build` has the
 * same blind spot, and a stale `dist` is the documented "run `make build` first" in `make e2e`'s
 * comment rather than a silent second rule about what counts as fresh.
 */
export function e2eReady(): boolean {
  if (!existsSync(DIST_INDEX)) return false
  const path = chromiumPath()
  return path !== '' && existsSync(path)
}

/**
 * Throw unless the suite can run, naming both missing pieces' fix.
 *
 * `make e2e` sets `E2E_REQUIRE` and calls this, because "the operator target fails rather than
 * skipping" is the difference between it and the tier: a skip reported as success would let a
 * misconfigured machine look green. `make test` never sets the variable, so the tier keeps its skip.
 */
export function assertE2EReady(): void {
  if (e2eReady()) return
  throw new Error(`the browser suite cannot run: ${E2E_SKIP_REASON}`)
}
