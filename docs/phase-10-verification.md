# Phase 10 verification: the re-measurement

**What this document is.** The record of one measurement session, taken for phase 10's milestone 3,
whose product is numbers rather than code. Everything phase 10's milestone 4 quotes from this phase
should trace to a row in the table below. It is a *log*, not an argument: the summary lines are
reproduced exactly as the tools printed them, including where they disagree with earlier documents.

**The run:** 2026-11-15, at `9a7d23b` (*Build milestone 1 of phase 10: The browser suite's port
becomes overridable, so two checkouts can share a machine*), which already contains milestone 2's
`README.md` work. The worktree was clean (`git status --porcelain` empty). Node 24.18.0, npm 12.0.2,
uv 0.9.7, Python 3.12.3, 20 CPUs. Load average 1.6–10.3 across the runs, recorded per row where it
matters, because §"What this does not prove" says why it matters.

**Why the order is the method.** `DEFINITION-OF-DONE.md`'s appendix puts it best: the clean-checkout
run is "the only state in which the three skips are observable, and building first would have
destroyed the observation." So the clean tiers were taken first, with `frontend/dist` absent, and
`make build` came afterwards. That order cannot be reconstructed once broken — the only way back is
deleting `dist` and paying for a second clean run — so it was spent deliberately.

## The starting state, before anything ran

| Fact | Value |
| --- | --- |
| `git rev-parse HEAD` | `9a7d23b497c66596d0b28c04ce414eb34a16b65a` |
| `git status --porcelain` | empty |
| `frontend/dist` | absent |
| `backend/.venv` | absent |
| `frontend/node_modules` | absent |

The last three are what make this a genuine clean-checkout run: no build had ever happened in this
worktree, so neither the browser suite nor `test_static.py`'s `needs_build` guard could have been
satisfied by a leftover artifact.

## Step 1 — the clean tree, no `frontend/dist`

| Command | Exit | Summary line, verbatim | Wall |
| --- | --- | --- | --- |
| `make setup` | 0 | `environments are installed from backend/uv.lock and frontend/package-lock.json` — `uv sync` installed 37 packages, `npm ci` printed `added 105 packages, and audited 106 packages in 1s` / `found 0 vulnerabilities` | 1.39 s |
| `make typecheck` | 0 | `Success: no issues found in 91 source files` | 6.80 s |
| `make lint` | 0 | `Found 0 warnings and 0 errors.` (83 files) / `All checks passed!` / `93 files already formatted` | 0.28 s |
| `make test` | 0 | Vitest `Test Files  33 passed (33)` and `Tests  899 passed (899)`; Playwright `10 skipped`; pytest `1656 passed, 2 skipped, 1 warning in 197.63s (0:03:17)` | 239.97 s |

The install is worth one sentence because it would otherwise hide inside the clean-run duration: the
package caches were warm, so `make setup` cost **1.39 s**, and the 239.97 s tier time is therefore
essentially all suite time rather than partly dependency download. On a cold machine the same tier
would be slower by the install, which is the caveat `DEFINITION-OF-DONE.md`'s 956.48 s figure carries
in the other direction.

The skip guard announced itself once, on the console, exactly as `playwright.config.ts` intends:

```
e2e: skipping the browser suite — frontend/dist or a Chromium build is missing; run `make build` and `npx playwright install chromium`
```

### Finding A — a clean run carries **twelve** skips, not three

This is the number milestone 4 needs, and it is not the one in the Definition of Done. The clean run
reported:

- Playwright: **`10 skipped`** — one line per *test*, not per spec file.
- pytest: **`2 skipped`** — `test_static.py`'s two `needs_build` cases.
- Total: **12**.

The Definition of Done says "three skips" in three places (its one-line caveat summary, item 11, and
Known gap 8), and describes them as "the two `test_static.py` `needs_build` cases and the browser
spec." That arithmetic was right for the commit it was written at and is chronology, not error:
`71215cb`'s `frontend/e2e/` held only `smoke.spec.ts`, and that file had **one** test. The guard is
still one `test.skip(!e2eReady(), E2E_SKIP_REASON)` per file, but `offline.spec.ts` landed afterwards
in `46b74e1` with **nine** more tests, and Playwright reports a file-level skip as every test in the
file being skipped. So the same guard, unchanged, now prints eleven test-level skip lines where it
used to print three.

Two consequences worth stating plainly:

- "Two pytest skips plus the browser suite" is still the correct *shape*; only the browser suite's
  count changed, from 1 to 10. A reader who fixes the total to 12 without saying why would make the
  old document look careless rather than dated.
- `phase-10-implementation-plan.md` §3's own expectation — "Playwright **10 skipped**" — matched this
  run exactly. The plan was right about the browser half and the DoD is the document that needs
  amending.

### Finding B — the plan's clean pytest figure does not hold; the DoD appendix's does

`phase-10-implementation-plan.md` §3 step 1 expects a clean `pytest` of `1658 passed, 2 skipped`. This
run printed **`1656 passed, 2 skipped`**, which is the number in `DEFINITION-OF-DONE.md`'s appendix
for its clean-checkout run. `1658` is the **built**-tree count — confirmed in step 2 below, where the
same tier printed `1658 passed` with zero skips.

The plan text and the DoD therefore disagreed by two before this milestone ran, and the plan's figure
was the built one. Per the plan's own instruction ("if it differs from the DoD's numbers, the
difference is the finding"), the printed number is recorded and the discrepancy is noted rather than
reconciled. Milestone 4 should quote **1656** for a clean tree and **1658** for a built one, and must
not treat the plan's `1658 passed, 2 skipped` as a single achievable pair — it is a built count
paired with a clean skip count.

## Step 2 — the built tree

| Command | Exit | Summary line, verbatim | Wall |
| --- | --- | --- | --- |
| `make build` | 0 | `✓ built in 260ms` | 0.88 s |
| `pytest tests/test_static.py` | 0 | `9 passed, 1 warning in 0.73s` | 1.09 s |
| `make test` | 0 | Vitest `899 passed (899)`; Playwright `10 passed (2.0m)`; pytest `1658 passed, 1 warning in 218.98s (0:03:38)` | 390.06 s |
| `make e2e` | 0 | `10 passed (2.1m)` | 123.86 s |

**Why `test_static.py` is 9 and not 8.** The file has eight `def test` functions and one of them,
`test_spa_fallback_serves_shell`, is parametrized over two paths, so nine cases are collected. Both
`@needs_build` cases are among them and both ran: this is the direct proof that the build flipped the
guard, independently of the full tier.

**The built tier carries zero skips**, in both halves — Playwright `10 passed` with no skip lines, and
pytest `1658 passed` with no `s` markers. That contrast with step 1's `10 skipped` / `2 skipped` is the
whole point of measuring the two states in this order.

The built `make test` ran the browser suite once (its own `test:e2e` step, 2.0 m) and `make e2e` ran it
again (2.1 m). Two separate browser runs, both green, which is two observations of the same claim
rather than one reused twice.

**One more, taken at this document's own commit.** This file's commit (`a93ec69`) was re-verified with
the declared `test` tier on the built tree: exit **0**, Vitest `899 passed (899)`, Playwright
`10 passed (2.6m)`, pytest `1658 passed, 1 warning in 278.90s (0:04:38)`, on port 4399. So the numbers
above are not the only green run at the commit that publishes them.

## Step 3 — the port override, milestone 1's evidence

| Command | Exit | Summary line, verbatim | Wall |
| --- | --- | --- | --- |
| `make e2e E2E_PORT=4501` | 0 | `Uvicorn running on http://127.0.0.1:4501`, then `10 passed (1.9m)` | 114.06 s |

The uvicorn line is the part that matters: the server genuinely bound 4501, and the browser reached it
there, so the config's `baseURL`, the `webServer`'s `PORT` and `e2e-serve`'s `--port` all moved
together. That is milestone 1's `E2E_PORT` plumbing proven by a run rather than by an assertion, which
is the only way it can be proven — `playwright.config.ts` imports `@playwright/test`, so no Vitest case
can own it.

### Finding C — a malformed override does not fall back, it fails

The plan does not ask for this run. It was taken because `make e2e E2E_PORT=4501` alone cannot
distinguish "the config reads the variable" from "the config ignores it and 4399 happens to work" —
the R1 half-landing. `make e2e E2E_PORT=45o1` exits **2** in 2.30 s:

```
e2e: ignoring E2E_PORT="45o1" — not a port number in 1–65535; using 4399
...
[WebServer] DB_PATH=…/data/e2e.db OFFLINE=1 PORT=45o1 uv run … uvicorn app.main:app --host 127.0.0.1 --port 45o1
[WebServer] Error: Invalid value for '--port': '45o1' is not a valid integer.
[WebServer] make[1]: *** [Makefile:200: e2e-serve] Error 2
Error: Process from config.webServer was not able to start. Exit code: 2
```

So the validation is real but **one-sided**: `playwright.config.ts` rejects the bad value and falls
back to 4399 exactly as its comment promises, while the `e2e` recipe passes the raw value straight
through to `e2e-serve`, where uvicorn refuses it. The two halves of one run disagree about the port
for an unparseable override.

Three observations about this, in order of usefulness:

1. **It is loud, not silent.** It fails in 2.30 s naming the offending value, rather than the 120 s
   `webServer` timeout that `playwright.config.ts`'s comment predicts for a wrong override. A wrong
   port that *parses* hangs; a wrong port that does not *parse* fails immediately.
2. **`docs/offline-verification.md` currently states the opposite.** Its "How a half-landed override
   looks" paragraph says an override "that is not a port number at all (`E2E_PORT=45o1`) is the
   different, better case: the config prints one `e2e: ignoring E2E_PORT=…` line and **the run proceeds
   on 4399**." The run does not proceed. That sentence was milestone 1's and this measurement
   falsifies it; it is recorded here rather than edited, because milestone 3 is a measurement and that
   file is not its write set.
3. **The override is proven for valid ports only.** Which is what a reader needs: `E2E_PORT=4501`
   works, `E2E_PORT=45o1` fails fast with a clear error. What it does *not* have is a single agreed
   fallback rule across both halves, and milestone 4 must not describe it as validating its input.

## What this does not prove

- **That a shared machine works.** R4 stands. One run on 4501 proves the plumbing moves all three
  halves; it does not prove two checkouts running concurrently, which is a two-process condition
  nothing here can test.
- **That the browser suite is not load-sensitive.** The Definition of Done's failure was load ~24 on
  20 CPUs. These runs were green at load 1.6–10.3 on a quiet box. That is a property of the machine,
  not a fix, and R2's honest handling — record both outcomes, do not raise a timeout — is what was
  followed. No timeout was touched.
- **That the clean-run duration is comparable to the DoD's 956.48 s.** Different box, different test
  count, different load. 239.97 s here is not a speedup and should not be quoted as a regression
  either way.
- **That the plan's numbers are all reproducible.** Finding B shows one of them was not.
- **That `frontend/dist` is currently absent.** It is not — this document's own procedure built it.
  Anyone re-running the clean half must delete it first (`git clean -xdf frontend/dist`), and anyone
  quoting step 1's skips must say that the observation is only available before a build.

## Where each number belongs in the amendment

Milestone 4 turns items 3, 11 and 12 of `DEFINITION-OF-DONE.md` from *Met with caveat* to their true
status and updates Known gaps 4, 8, 9 and 10. The rows it needs from here:

| Milestone 4 says | Quote from | Number |
| --- | --- | --- |
| all three tiers green on a clean checkout | step 1 | typecheck 0, lint 0, `make test` 0 |
| the clean-run skip count is by design | step 1 | `10 skipped` + `2 skipped` = **12** |
| the post-build browser half finishes green | step 2 | `make test` → `10 passed (2.0m)`; `make e2e` → `10 passed (2.1m)` |
| the build flips the pytest guard | step 2 | `pytest tests/test_static.py` → `9 passed` |
| the port is no longer a constant | step 3 | `E2E_PORT=4501` → `10 passed (1.9m)` |

The one number this document cannot supply is a green browser run taken on a loaded box; that gap is
the Definition of Done's, to restate rather than to close.
