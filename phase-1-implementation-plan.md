# Phase 1 Implementation Plan — Skeleton, checks and run pipeline

## 1. Where the repository actually is

Verified at `72d3a62` (`Land project-description.md`), working tree clean:

| Path | State |
| --- | --- |
| `project-description.md` | present, 189 lines, the contract |
| `README.md` | present, one line: `# market_analysis` |
| `.agent/` | **does not exist** |
| `backend/`, `frontend/`, `data/` | do not exist |
| `.gitignore` | does not exist |

There is no Python package, no `package.json`, and no declaration file. Every path this
plan names is new, except `README.md` (stubbed) and `project-description.md` (untouched).

Toolchain confirmed present on this machine:

| Tool | Version | Note |
| --- | --- | --- |
| Python | 3.12.3 (`/usr/bin/python3`), 3.12.12 via uv | matches the description's 3.12 |
| uv | 0.9.7 | `uv run --frozen --directory backend …` works from the repo root |
| Node | 24.18.0 | satisfies Vite 8 (`^20.19 \|\| >=22.12`) and Vitest 5 |
| npm | 12.0.2 | `npm --prefix frontend …` works from the repo root |
| make, git, curl, jq | present | `make` gives the "one documented command" |

Network is reachable from the shell for installs (pypi 200, npm registry 200). The
sandbox has **no git credentials**, so `git clone`/`push` are not part of verification —
"clean checkout" below means a fresh worktree of the same commit with no untracked
build output and no installed dependencies.

### What the checks runner expects (read from the app's own contract)

`packages/contracts/src/checks.ts` in the agent has the authoritative shape, and this
plan follows it rather than guessing:

- exact path `.agent/checks.json`, UTF-8, ≤ 16 KiB, read from the **project checkout**
  (so it only takes effect once this file is committed on the branch);
- `{"version": 1, "tiers": [{"name": …, "argv": [...]}]}`; tier names match
  `^[a-z][a-z0-9_-]{0,30}$`; at most 8 tiers; `argv` is an array of 1–32 strings, each
  ≤ 512 bytes, never a shell string;
- `argv` is spawned with **`cwd` = the worktree root**, with **no shell**. So every tier
  command must work from the repo root, and shell syntax (`&&`, `$(…)`, globs) is not
  available inside `argv`.

Because there is no shell, the Makefile is doing real work here: it is the only place
that can express "run the frontend half, then the backend half".

## 2. Decisions taken in this phase

These are the choices a reviewer should reject or bless before the build starts.

| # | Decision | Why |
| --- | --- | --- |
| D1 | **`make` is the single entry point**, with a root `Makefile`; every tier is `make <target>` | Tiers must run from the worktree root with no shell. A `Makefile` is the smallest thing that gives one documented command, four targets, and a dependency graph. |
| D2 | **Package manager: `uv`** with `backend/pyproject.toml` + committed `backend/uv.lock`, and `uv run --frozen --directory backend …` | Verified working from the repo root. `--frozen` makes a stale lock a loud failure instead of a silent re-resolve. README must document a stdlib `pip install -e backend` fallback, because `uv` is not guaranteed on the owner's machine. |
| D3 | **No virtualenv or `node_modules` is committed**; the Makefile bootstraps them from lockfiles | Standard practice; keeps the diff reviewable. Consequence: the *first* run of any tier needs network. See Risk R1. |
| D4 | **Frontend lint is `oxlint`, not ESLint** | Evidence: npm's current `typescript` is 7.0.2, while `typescript-eslint@8.72.2` declares `peerDependencies.typescript: ">=4.8.4 <6.1.0"` — the pair does not install cleanly today. `oxlint` has no such cap, the `create-vite` `react-ts` template ships it (`_oxlintrc.json`), and it needs no plugin-resolution dance. Trade-off recorded in Q2. |
| D5 | **Dark-first, no UI kit, no chart library yet** | Phase 6 owns the design system and the chart component. Phase 1 ships an *empty* shell; adding ECharts now would be planning work the description gives to Phase 6. |
| D6 | **Backend serves the built frontend from one process** | Straight from the description: "Serves the built frontend, so one process runs the app." Implemented as a guarded static mount; verified (see §5). |
| D7 | **Port 8000 on `127.0.0.1`, env-overridable** | Local single-user app. `HOST`/`PORT` read once in `backend/app/config.py`. |
| D8 | **Tests touch no network; installs may** | Per the description: "Tests must run without network access, against committed fixtures." Phase 1 has one test per side, both offline. |

## 3. Scope

### In this phase

- `backend/` scaffold: pyproject, `app` package, FastAPI app, one `/api/health` route,
  config module, one API test.
- `frontend/` scaffold: package.json + lockfile, TS project references, Vite config with
  a `/api` dev proxy and Vitest config, one `App` shell component and one component test.
- Static hosting of `frontend/dist` by the FastAPI process, with SPA fallback, and a
  backend test that proves the shell is served.
- Root `Makefile`: `setup`, `build`, `run`, `typecheck`, `lint`, `test` — plus the
  install stamp prerequisites that make a clean checkout work.
- `.agent/checks.json` declaring exactly `typecheck`, `lint`, `test`.
- `.gitignore`, `.nvmrc`, README stub documenting setup, run, and the three tiers.

### Explicitly out of this phase

| Deferred | Phase |
| --- | --- |
| SQLite schema, `data/` database, `app/db.py` | 2 |
| Source adapters, registry, CPI, offline demo dataset | 2 |
| Any analysis code (`adjust`, `episodes`, `metrics`, `pace`, `backtest`) | 3–4 |
| Routes beyond `/api/health`, settings, key masking | 5 |
| Left rail, tabs, chart component, popovers, glossary, design tokens | 6 |
| Playwright, offline verification pass, `DATA.md` | 9 |

Phase 1 deliberately leaves `backend/app/api/` with one route and no `app/db.py`; the
layout in the description is a recommendation, and creating empty modules for later
phases makes the skeleton *look* done without being checkable.

## 4. Target layout after Phase 1

```
project-description.md
README.md                      # stubbed: setup, run, tiers, layout
.agent/checks.json             # typecheck / lint / test -> make targets
.gitignore
.nvmrc
Makefile
backend/
  pyproject.toml               # deps, dependency-groups.dev, ruff/mypy/pytest config
  uv.lock                      # committed
  app/
    __init__.py
    py.typed
    config.py                  # host, port, frontend dist path
    main.py                    # FastAPI app, health include, static mount, SPA fallback
    api/
      __init__.py
      health.py                # GET /api/health
  tests/
    test_health.py
    test_static.py             # served shell + SPA fallback
frontend/
  package.json                 # scripts: dev, build, typecheck, lint, test
  package-lock.json            # committed
  tsconfig.json                # project references
  tsconfig.app.json
  tsconfig.node.json
  vite.config.ts               # react plugin, /api proxy, test block
  index.html
  .oxlintrc.json
  src/
    main.tsx
    App.tsx                    # the empty shell
    index.css                  # minimal, dark-first
    test-setup.ts
    App.test.tsx
```

`data/` is created at runtime by later phases and is gitignored from Phase 1.

## 5. Evidence from spikes run against this plan

Everything below was executed in a throwaway copy of this layout on this machine, not
assumed. It is here so the build does not rediscover it.

**Working single-process serve.** `uvicorn app.main:app` serving a pre-built `dist`:
`GET /api/health` → `200 {"status":"ok"}`, `GET /` → the shell HTML, `GET /markets/btc`
→ the shell HTML (SPA fallback), `GET /assets/index-abc123.js` → `200
text/javascript`. The mount must be guarded by `(FRONTEND_DIST / "index.html").is_file()`
so the backend tiers still pass before the first frontend build.

**Trap 1 — pytest cannot import `app`.** `tests/test_health.py` doing
`from app.main import app` fails with `ModuleNotFoundError: No module named 'app'`
unless `pyproject.toml` sets `[tool.pytest.ini_options] pythonpath = ["."]`. Confirmed:
with the setting, `1 passed`; without it, `Interrupted: 1 error during collection`.

**Trap 2 — `test` in `vite.config.ts` breaks typecheck.** Adding a `test: {…}` block to a
config importing `defineConfig` from `vite` fails `tsc -b --noEmit` with
`TS2769: Object literal may only specify known properties, and 'test' does not exist in type
'UserConfigExport'`. Importing `defineConfig` from **`vitest/config`** fixes it (exit 0,
no output).

**Trap 3 — Makefile needs real tabs.** A recipe line written with spaces fails
`*** missing separator. Stop.` at the first target. `cat -A` confirms `^I`.

**Tiers fail when they should** (a gate that cannot fail is not a gate), verified by
injection and reverted:

| Injection | Gate | Result |
| --- | --- | --- |
| `const x: number = "nope"` in `src/bad.ts` | frontend typecheck | exit 1, `TS2322` |
| `var unused = 1` in `src/lintbad.ts` | `oxlint --deny-warnings` | non-zero, `Found 1 error.` |
| `import os` unused in `app/bad.py` | `ruff check .` | make exit 2, `Found 1 error.` |
| `def broken(:` in `tests/test_broken.py` | pytest | make exit 2, collection error |
| `uv run --frozen` with `.venv` deleted | bootstrap | exit 0 — uv re-creates the env from the lock |
| `npm run typecheck` with `node_modules` deleted | bootstrap | exit 1, `TS2688: Cannot find type definition file for 'vite/client'` |

The last row is the asymmetry that shapes Milestone 4: **uv bootstraps itself, npm does
not.** Every npm-backed tier therefore needs an explicit install step.

**Versions observed today** (pin these, do not float): react / react-dom 19.3.1, vite
8.3.8, `@vitejs/plugin-react` 6.3.0, vitest 5.1.0, jsdom 31.0.0, oxlint 1.90.0,
`@testing-library/react` 16.3.3, `@testing-library/jest-dom` 7.0.1, typescript 7.0.2;
fastapi 0.162.4, uvicorn 0.54.0, pytest 9.2.0, ruff 0.17.4, mypy 2.4.1, httpx 0.28.1.

## 6. The declared tiers

`.agent/checks.json`, exactly as it should land:

```json
{
  "version": 1,
  "tiers": [
    { "name": "typecheck", "argv": ["make", "typecheck"] },
    { "name": "lint", "argv": ["make", "lint"] },
    { "name": "test", "argv": ["make", "test"] }
  ]
}
```

Three tiers, three names, all inside the grammar and the eight-tier cap. `make` is the
only argv entry, so there is nothing in the declaration that could be a path the runner
did not grant.

What each target runs (frontend half first, so a broken JS config fails fast):

| Target | Frontend | Backend |
| --- | --- | --- |
| `typecheck` | `npm --prefix frontend run typecheck` → `tsc -b --noEmit` | `uv run --directory backend --frozen mypy app tests` |
| `lint` | `npm --prefix frontend run lint` → `oxlint --deny-warnings` | `uv run --directory backend --frozen ruff check .` |
| `test` | `npm --prefix frontend run test` → `vitest run` | `uv run --directory backend --frozen pytest -q` |

Plus `ruff format --check .` inside the backend lint half, so formatting is a decision
rather than a review comment.

## Milestones

### 1. Backend scaffold, local gates and the declaration file

Creates the Python package, a FastAPI app with `GET /api/health`, strict mypy/ruff/pytest
config, the root `Makefile` with `setup`/`typecheck`/`lint`/`test`, `.gitignore`, and
`.agent/checks.json` declaring the three tiers — each currently covering the backend
half only, so the tier names are fixed from the start and later milestones only widen
what they run.

**Files:** backend/pyproject.toml, backend/uv.lock, backend/app/__init__.py, backend/app/py.typed, backend/app/config.py, backend/app/main.py, backend/app/api/__init__.py, backend/app/api/health.py, backend/tests/test_health.py, Makefile, .gitignore, .agent/checks.json

**Tier:** test

### 2. Frontend scaffold, shell component and Vitest

Adds the Vite/React/TypeScript project with project-reference tsconfigs, a `vite.config.ts`
that imports `defineConfig` from `vitest/config`, the `/api` dev proxy, `.oxlintrc.json`,
a deliberately plain dark `App` shell, and one component test — then extends the existing
`typecheck`, `lint` and `test` targets to run the frontend half as well.

**Files:** frontend/package.json, frontend/package-lock.json, frontend/tsconfig.json, frontend/tsconfig.app.json, frontend/tsconfig.node.json, frontend/vite.config.ts, frontend/index.html, frontend/.oxlintrc.json, frontend/src/main.tsx, frontend/src/App.tsx, frontend/src/index.css, frontend/src/test-setup.ts, frontend/src/App.test.tsx, Makefile

**Tier:** typecheck

### 3. One process builds and serves both

Wires static hosting into the FastAPI app: a guarded `/assets` mount, a catch-all
`GET /{full_path:path}` returning `index.html` after the API routes, and `build`/`run`
targets so `make run` builds the frontend and starts uvicorn from a single command. A
backend test asserts the shell is served at `/` and at a nested path, and skips with a
clear message when `frontend/dist` is absent.

**Files:** backend/app/main.py, backend/app/config.py, backend/tests/test_static.py, Makefile

**Tier:** test

### 4. Clean-checkout bootstrap

Makes the three tiers pass on a checkout with no `.venv` and no `node_modules`, by giving
each target an order-only prerequisite stamp that runs `uv sync --directory backend
--frozen` and `npm --prefix frontend ci` only when the environment is missing. Adds
`engines` to `frontend/package.json`, `requires-python` to the backend metadata, and
`.nvmrc`, so the Node/Python floors the lockfiles assume are stated rather than implied.

**Files:** Makefile, .gitignore, .nvmrc, frontend/package.json, backend/pyproject.toml

**Tier:** test

### 5. README stub and phase acceptance

Replaces the one-line README with the stub the phase promises: prerequisites, `make
setup`, the single build-and-serve command, the three tier commands and what each
covers, the port and how to change it, and the directory layout. Ends by running the
phase's acceptance sequence from a clean checkout and recording the result.

**Files:** README.md

**Tier:** none

## 8. Tests and verification

### Tests written in this phase

| Test | File | Asserts |
| --- | --- | --- |
| `test_health` | `backend/tests/test_health.py` | `GET /api/health` is 200 and `{"status": "ok"}`, via `TestClient` |
| `test_shell_served` | `backend/tests/test_static.py` | `GET /` returns HTML containing the app shell root; skipped if `frontend/dist` is missing |
| `test_spa_fallback` | `backend/tests/test_static.py` | `GET /markets/anything` returns the shell HTML, not a 404 |
| `App shell` | `frontend/src/App.test.tsx` | `render(<App />)` exposes an `h1`; proves jsdom + jest-dom + Testing Library are wired |

Four tests is the right size for a skeleton. Their real job is to prove the *harness* is
wired on both sides, which is what every later phase depends on.

### Phase acceptance — the definition of "done" for Phase 1

Run in this order from a clean checkout (no `.venv`, no `node_modules`, no
`frontend/dist`):

1. `make setup` — installs both halves from lockfiles; exits 0.
2. `make typecheck` — exits 0 (tsc project refs + mypy strict).
3. `make lint` — exits 0 (`oxlint --deny-warnings` + `ruff check` + `ruff format --check`).
4. `make test` — exits 0 (vitest + pytest).
5. `make run` — builds `frontend/dist`, serves on `127.0.0.1:8000`.
6. `curl -sS localhost:8000/api/health` → `{"status":"ok"}`.
7. `curl -sS localhost:8000/ | grep -qi '<div id="root">'` → shell markup present.
8. Open `http://127.0.0.1:8000` in a browser → the shell renders with no console errors.
9. `run_checks typecheck`, `run_checks lint`, `run_checks test` each pass once
   `.agent/checks.json` is committed on the branch.

Steps 6–7 are the scriptable form of "the shell runs", since the sandbox has no browser.
Step 8 is the human check the Build turn should state it performed or could not.

### Gate integrity check (do not skip)

For at least the frontend halves, inject and revert one failure per tier, per the table
in §5, and record the exit code. A tier that passes on a broken tree is worse than no
tier, because the description's whole acceptance rests on these three names.

## 9. Risks and edge cases

| # | Risk | Mitigation |
| --- | --- | --- |
| R1 | First `make <tier>` on a clean machine needs network to install; if the machine is offline, all three tiers fail for the wrong reason | README states it plainly ("first run needs network; after that, tests are offline"). M4 makes the install a stamp, so it happens once. Do not paper over it with a committed `node_modules`. |
| R2 | `npm ci` fails without a committed `package-lock.json` | M2 commits the lockfile in the same milestone; M4's stamp uses `ci`, not `install`, so a drifted lock fails loudly. |
| R3 | Tier commands must survive `cwd` = repo root with no shell | Every command is `make`, which is cwd-independent; the Makefile uses `--directory backend` and `--prefix frontend` rather than `cd`. Verified from the repo root in §5. |
| R4 | Static mount breaks the API routes, or the catch-all swallows `/docs` | Mount `/assets` and register `/{full_path:path}` **after** the API router; the catch-all is `include_in_schema=False`; `test_health` guards it. |
| R5 | Backend tiers fail before the first frontend build because `frontend/dist` is missing | The mount is guarded by `index.html` existing; `test_static` skips with a reason. `make test` from a clean checkout therefore passes before `make build`. |
| R6 | `typescript@7.0.2` is very new; some tooling assumes 5.x/6.x | Pin the exact verified version in `package.json` (not `^`), note the risk, revisit if the build hits an internal TS API. This is why D4 avoids `typescript-eslint`. |
| R7 | `jsdom@31` requires Node `^22.22.2 \|\| ^24.15.0 \|\| >=26` — a narrower window than Vite's | `.nvmrc` + `engines` in M4 state the floor; the machine's Node 24.18.0 is inside it. |
| R8 | Starlette's `TestClient` emits `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2` | Do not add `-W error` to pytest in Phase 1. Pin `httpx` and leave the warning visible; revisit when the API tier grows (Phase 5). |
| R9 | `mypy --strict` over `tests/` becomes noisy as tests grow | Phase 1 keeps `app tests` in the typecheck target and both are clean today; splitting the test tree out is a Phase 5 decision, noted in Q4. |
| R10 | A wrong `frozen` lock fails every tier at once | Intended. The fix is `uv lock --directory backend`, and the error message says so; README repeats it. |
| R11 | Port 8000 already in use on the owner's machine | `HOST`/`PORT` env override documented; uvicorn's bind error is legible enough not to wrap. |
| R12 | `.agent/checks.json` is read from the project checkout, so `run_checks` keeps refusing until M1 is committed | Expected. Until then, verification is the terminal commands above — stated in the acceptance list rather than treated as a failure. |
| R13 | An empty shell invites scope creep into Phase 6's design system | M2's `App.tsx` is one heading, one sentence, one footer line; no layout, no rail, no tabs. Reviewable in a minute. |

## 10. Open questions

**Q1 — Is `uv` acceptable as a hard prerequisite?** D2 recommends yes: it is installed
here (0.9.7), it makes `--frozen` and lockfile discipline free, and it gives the fastest
cold start. The alternative is stdlib-only `python -m venv` + `pip`, which removes a
binary dependency but loses the lock and makes every tier command longer. If the owner
wants "no extra tools", say so now — it changes the Makefile and every tier command, not
the milestone boundaries.

**Q2 — `oxlint` or ESLint with `typescript-eslint`?** D4 recommends `oxlint` on the
evidence that `typescript-eslint@8.72.2` caps `typescript` at `<6.1.0` while TS is at
7.0.2. The cost is no type-aware linting rules. If the owner prefers the ESLint ecosystem,
the coherent version is to pin `typescript@~5.9` for the whole frontend — a bigger
decision than it looks, because the tsconfigs in M2 are written against TS 7's defaults.

**Q3 — Should the three tiers each cover both halves (as planned), or split into
`typecheck-backend` / `typecheck-frontend` style pairs?** Combined halves means one
command per tier and six tiers is over the useful cap; split tiers give more precise
failure names but triple the declaration. Recommend combined: the phase's acceptance is
"all three tiers pass", which reads best as three names.

**Q4 — Should `mypy` cover `tests/`?** Keeping tests strict catches fixture mistakes
early and is clean today, but it is stricter than most projects and will produce friction
in Phase 2's fixture-heavy work. Recommend strict on `app`, `--check-untyped-defs` on
`tests`, reconsidered at Phase 5.

**Q5 — Is the SPA fallback in scope for Phase 1?** The description gives Phase 1 "an
empty app shell in the browser" and Phase 6 the layout, so a single route and no client
router would satisfy it. The fallback is planned anyway because it costs three lines,
because Phase 6 will need it, and because the alternative — adding it to a working server
in Phase 6 — is the kind of change that breaks `test_health` for an unrelated reason.
Flagged rather than assumed.

**Q6 — Does the shell carry a standing disclaimer line?** The description requires the
pace read be framed as "not a forecast and not financial advice" *everywhere in the UI*,
but the pace read does not exist until Phase 4. A single footer line now is cheap and
sets the expectation; omitting it is also defensible. Recommend the footer line, marked
optional in M2 so it can be dropped without touching a tier.
