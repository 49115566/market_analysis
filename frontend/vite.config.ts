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
    // Vitest's default is one isolated worker **per test file**, which by the end of phase 8 meant 26
    // workers on a 20-CPU machine: deliberate oversubscription, and the reason this line exists.
    //
    // The symptom was measured, not guessed: `PeaksTab.test.tsx`'s "asks for the three routes" case
    // draws a real ECharts option and takes ~1.3 s alone, but under the 26-worker run it was starved
    // past the 5 s default and timed out — while passing in isolation every time. Adding phase 8's
    // twenty-sixth file is what tipped it over, so the fix belongs here rather than in that file:
    // the test is fine, the machine was simply asked to run more JS than it has cores.
    //
    // Half the cores keeps the suite genuinely parallel (a full run is *faster* than the
    // oversubscribed one: ~38 s against ~45 s) while leaving headroom for the ECharts-heavy files.
    // A percentage rather than a fixed count so the same config is right on a 4-core laptop.
    maxWorkers: '50%',
  },
})
