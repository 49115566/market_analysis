import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// The dev server proxies /api to the FastAPI process so a single origin serves both
// during development. 8000 matches DEFAULT_PORT in backend/app/config.py.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test-setup.ts'],
    // The browser suite is `e2e/`, driven by Playwright, and Vitest must not collect it. Its default
    // `include` is `**/*.{test,spec}.?(c|m)[jt]s?(x)`, which matches `e2e/smoke.spec.ts` — and
    // importing `@playwright/test` inside jsdom throws when `test()` is called outside the Playwright
    // runner, so the failure would land at collection, on every machine, before the skip guard in
    // that file could decline to run. Narrowing to `src/` is the whole fix and costs nothing: every
    // one of the 30 Vitest files lives under `src/`.
    include: ['src/**/*.{test,spec}.{ts,tsx}'],
    // Vitest's default is one isolated worker **per test file**. The reporter spells what that costs
    // in phase 9: `30 workers spawned · ~2.5–6.5s startup each (spawn + environment, per file)` for
    // the 30 test files there are now (15 `.tsx`, 15 `.ts`). Note that this is 30 *spawns*, not 30
    // concurrent workers: the cap below holds concurrency to 10 on this box. The earlier reading of
    // this line — "26 workers on a 20-CPU machine" — confused the spawn count with the concurrency,
    // and the difference is what made `maxWorkers` look like the cause when it was not.
    //
    // The symptom was real; the attribution was not. `PeaksTab.test.tsx`'s chart-mounting cases draw
    // a real ECharts option over a 24 833-date fixture and take ~0.9–1.3 s alone, but on a loaded
    // box they were starved past the 5 s default and timed out while passing in isolation every
    // time. Phase 9 milestone 2 measured all three candidate levers instead of assuming one:
    //
    //   box: Node v24.18.0, 20 CPUs (`nproc`). "Loaded" below means 20 busy loops saturating all 20
    //   cores, taking `/proc/loadavg` from ~9 at spawn to ~20–30 during the run.
    //
    //   | config                         | loaded runs                                  |
    //   | ------------------------------ | -------------------------------------------- |
    //   | `maxWorkers: '50%'` (this file)| 6 of 832 failed in **4** files, 136 s         |
    //   | `+ isolate: false`             | 2 of 832 failed, 130 s — **rejected**         |
    //   | `maxWorkers: '25%'`            | 2 of 832 failed, 142 s — **rejected**         |
    //
    // Idle, the same suite is 832 passing in ~36 s. Both rejected levers traded the isolation
    // contract (one shared module registry and one shared jsdom `document` for all 30 files, so
    // `test-setup.ts`'s `liveObservers` array and ECharts' `getInstanceByDom` could see a previous
    // file's state) or half the parallelism for a run that *still* failed. Neither was a fix.
    //
    // The levers failed together for one reason worth recording: the starvation is **not a property
    // of any one file**. Across the loaded baseline and the two rejected configs the timeouts landed
    // in four different files — `PeaksTab`, `OverviewTab`, `GlossaryPage`, `Shell` — and *which*
    // cases starved changed from run to run. The case phase 9's plan named as the failure,
    // `PeaksTab`'s crash-definition switch, did not appear in the baseline reproduction at all; it
    // showed up only under `isolate: false`. This line was already doing its job; the
    // real defect was that individual cases sat on vitest's 5 s default, so whatever the scheduler
    // starved next became a red tier. The fix is therefore per-case budgets in those four files —
    // `20_000`, the number `ComparePage.test.tsx` already used for its chart mounts, ~3× the worst
    // starved measurement — and `maxWorkers: '50%'` stays as it was, unchanged, because it is right.
    // After the budgets: three consecutive loaded runs passed 832/832 at load averages 13.6, 27.3
    // and 29.1 (141 s, 138 s, 135 s — no worse than the loaded baseline's 136 s).
    //
    // This is deliberately **not** `retry`. A retry would convert a genuine future regression into a
    // second attempt and report it green; a longer deadline only lets a starved machine finish, and
    // every assertion behind it is untouched, so a real hang still fails at 20 s.
    //
    // Half the cores keeps the suite genuinely parallel (a full run is *faster* than the
    // oversubscribed one: ~38 s against ~45 s) while leaving headroom for the ECharts-heavy files.
    // A percentage rather than a fixed count so the same config is right on a 4-core laptop.
    maxWorkers: '50%',
  },
})
