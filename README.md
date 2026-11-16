# market_analysis

A local, single-user dashboard for tracking market behaviour over time. Built to give a
mechanical summary of past behaviour — not a forecast, and not financial advice.

**Phase 9 status:** the whole app, in one process. A single-page interface over a JSON API: a left
rail of 21 curated series — twenty markets plus the 10-year Treasury yield as a yield-measure context
series — five tabs per market, three standalone pages, and a freshness panel in the header. Behind it
a SQLite database at `data/market.db` filled by an ingest CLI, and `backend/app/analysis/`: pure
functions for inflation and USD adjustment, crash episodes under two definitions, trend and
underwater statistics, and cross-market correlation — reachable from a browser screen and from a
terminal through `make analysis`, which prints the statistics block and the episode table for one
stored series. Every series carries a health record and a closed set of quality flags. The API is
twenty-three routes. **Data freshness is reported, never recomputed from a clock:** the panel says
how old the stored data is, the header's refresh control can ask for newer, and
[Data ingestion](#data-ingestion) is what makes it newer from a shell. See
[The interface](#the-interface), [The API](#the-api), [DATA.md](DATA.md) and
[DEFINITION-OF-DONE.md](DEFINITION-OF-DONE.md).

## Prerequisites

- **Python 3.12 or newer** (`backend/pyproject.toml` requires `>=3.12`).
- **Node 24.15 or newer.** `frontend/package.json` declares `>=24.15.0`; this repository
  was tested on 24.18.0, which is what `.nvmrc` pins (`nvm use`).
- **GNU `make`**.
- **`uv`** for the Python side. See [Without `uv`](#without-uv) if it is not installed.
- **Chromium, for the browser suite only.** `npx playwright install chromium` once per machine. It
  is not needed for `make test` on a clean checkout, which skips that spec rather than failing — see
  [The browser suite, on purpose](#the-browser-suite-on-purpose).

The first run of anything installs from the committed lockfiles
(`backend/uv.lock`, `frontend/package-lock.json`), so **it needs network access**. After
that the environments are reused and the test tier is entirely offline.

## Setup

```sh
make setup
```

Installs both halves from their lockfiles: `uv sync --directory backend --locked` and
`npm --prefix frontend ci`. It is idempotent — the work happens through install stamps,
so a second `make setup` does nothing. The targets fail loudly (rather than re-resolving)
if a lockfile has drifted from its manifest; the fix is `uv lock --directory backend` or
`npm --prefix frontend install`.

## Build and serve

```sh
make run
```

One command: builds `frontend/dist` with Vite, then starts a single uvicorn process that
serves both the API and the built shell. Open **http://127.0.0.1:8000**. The API answers under
`/api` — twenty-three routes, listed in [The API](#the-api) — and a path outside `/api` returns the
shell, so client-side routes work on a reload. An unknown `/api/*` path is a **404 JSON**, not the
shell, so an API typo cannot masquerade as a page. `/docs` is FastAPI's interactive API page.

`make build` produces `frontend/dist` without starting a server.

## The interface

Open **http://127.0.0.1:8000** and the app is one frame: a header with the title, the freshness
panel, the refresh control and three page links; a left rail of markets; a main pane; and a footer
that states what the app is not. The five per-market tabs live at `/markets/<id>/<tab>` —
`overview`, `peaks`, `statistics`, `backtest`, `data-quality` — and the three standalone pages at
`/settings`, `/glossary` and `/compare`. `/` is a redirect to the first market in registry order,
written with `replace` so the back button does not bounce. **The view lives in the query string**,
so a link reproduces a screen:
change the window, the crash definition or the axis on Overview and the address bar gains those
parameters, and pasting that URL into a fresh tab shows the same chart. Switching tabs keeps them,
which is why `/compare?...` is a documentable link rather than a transient state.

Everything below describes what is on screen, from a reader's side: one paragraph per surface, in the
order a reader meets them. Where a screen deliberately does less than you might expect, the paragraph
says so and says why, because a silent absence reads as an oversight.

**There is a recorded walkthrough:** [`docs/media/demo/visual-demo.mp4`](docs/media/demo/visual-demo.mp4)
is a 4-minute narrated tour of the screens below, driven in a real browser against the committed
offline bundle, with a still of every screen in `docs/media/demo/stills/`. It is scripted and
self-verifying rather than hand-recorded — `docs/visual-demo.md` says how, and what it does not prove.

### The left rail

Markets in **registry order, grouped by asset class** — seven groups, each a heading and a list. A
row is four things: the market's **name** as a link (a real `href`, so a middle click or a copy-link
works without JavaScript), a **health dot** graded by `FLAG_SEVERITY` from the flags the ingest layer
recorded, a **pace badge**, and a **one-year sparkline**. The grade is never colour alone: the dot's
accessible name spells the flags out (`Health: 2 warnings: long gap, stale`), and a series nothing
has ever been stored for says `Health: not ingested` and requests no sparkline at all. The pace badge
is a band and a score as of the series' last observation; a **yield** series gets no badge and says
`No buy pace: a yield is not a price` in its place, because a drawdown on a rate would be an invented
insight. Above the first group sits **Add a market**, a button rather than a row — it is not a market,
so it has no health dot and no position in the ordering.

### The freshness panel

In the header, present on every route including `/settings` — the page a reader goes to when the
markets read itself has failed. It renders `GET /api/health` as five possible lines: `Data as of …`;
`<n> of <m> series are behind` when the server says `stale`; `<n> series have never loaded` when
something never landed; an **Offline** badge with the sentence explaining that this process fetches
nothing; and a note while a refresh is running. Before the first ingest it does not print a date it
does not have: `Data as of —` and the sentence "No observation has ever been stored, so there is no
data date to report." A failure here is a passive paragraph carrying the API's own message, not an
alarm — the markets read failing is the alarm.

The panel reports the server's verdict and never invents one: it never recomputes staleness from a
clock, rendering `GET /api/health`'s `stale` and its counts as they arrive. What it reports changes
when something fetches, and the [refresh control](#the-refresh-control) beside it is the header's
way to ask for that.

### The refresh control

Beside the freshness panel, and like it on every route rather than inside a tab: one region in the
shell header, because a run started while reading Peaks has to be visible after a click on another
tab, and a control that existed on one screen would be a second, divergent progress view. It has two
triggers. `Refresh` respects the one-day TTL, so a series fetched inside it is skipped rather than
asked for again; `Force refresh` says what it overrides, in the panel's own caption: "Force
re-fetches every series, including the ones the one-day threshold would leave alone."

While a run is open the panel shows one row per series as it arrives, each ending `ok`, `skipped` or
`failed`, with the rows it landed and any flags it earned — graded in words rather than by colour
alone, and each flag with a `?` into the glossary. **A failed series is not a failed run:** the run
finished, one series did not, and the row names it and carries its message. The panel polls the
snapshot once a second for up to two minutes; a run still open when that budget runs out is reported
as the panel having stopped asking, which is not the same thing as the run failing.

When a run closes, the shell re-reads the market list and the freshness report, so the rail's dots
and the `Data as of` date move with **no page reload**. A refusal is the server's own sentence,
rendered verbatim, because which refusal it was is what decides what to do next; and a header that
loads while a run is already in flight can adopt it through `GET /api/refresh/latest`, which is why
reloading mid-run does not lose the progress view.

The framing rule holds here too: the control **asks** for fresh data, it does not promise the data
is current. What landed is what the panel then reports, and staleness stays the ingest layer's
verdict against its own clock.

### Overview

The screen a reader lands on. The market's name, asset class, currency and how far its stored data
reaches; the registry's one-line note; then the **eleven controls in three labelled groups** — *Time
window* (from, to, drag-to-zoom), *Crashes* (the definition, its threshold, the volatility multiple)
and *Display* (axis, rebase, moving average, nominal or real, price or total return, currency). Every
control **re-requests and changes the numbers**: they are one view object written to the URL, not
client-side filters. Beside the chart is a pace panel — the band, its score, and the four (or three)
inputs with the value measured, the threshold compared, whether it fired and its weight, so you can
disagree with a threshold rather than with a verdict. Under the chart, `What is drawn` reports what
actually arrived: points drawn, the window, the values at each end. A **yield** market short-circuits
all of it in one honest panel and issues no request.

### Peaks & crashes

The episode table — peak, trough, recovery, depth, and the three durations — beside the same chart,
shaded with the episodes in the table. Under it, one peak/trough row per calendar year over a
one-year window, with the all-time high, its date and both ages. Two things are worth knowing: the
**crash definition flips without a second request** (the route is asked once with `both=true`, so
switching between percentage and volatility is served from the payload already in hand; a changed
*threshold* does re-request, because it changes which episodes exist), and **clicking a row zooms the
chart** to that episode by writing `start`/`end` into the view.

### Statistics

All **eighteen statistics**, in the backend's declaration order rather than alphabetical, each with
its own unit (`%`, days, or a bare ratio). A statistic the history cannot support renders an
em-dash with the words `not measurable on this history` beside it rather than a `0.00%` — the
distinction matters most on a short window, where `share_underwater` is honestly unmeasurable rather
than zero. The four rolling returns get their own block as well as their rows, captioned with what
they are: the **latest trailing value** as of the last observation, not a rolling series, since no
route returns one. Under them, a histogram of simple daily returns computed in the browser from the
`/series` payload, with its bin count and its observation-to-return count stated — an unbroken series
of M values yields M − 1 returns, and a hole yields none across it.

### Backtest

Both modes: **contributions** invests a monthly budget modulated by the buy pace and leaves the rest
in cash; **lump sum** invests one amount at an entry date and lets the sell urgency move fractions of
the holding to cash. Each mode draws the rule's curve against a baseline given the same total by
construction, and prints the comparison table — final value, total contributed, money-weighted
return, max drawdown, time in market — plus the assumptions the run actually used. The
**in-sample** label is not a footnote: it gets its own heading over every result, because the rule's
thresholds were calibrated on the same history they are being measured against. The six terms are
seeded from `GET /api/settings` and never invented in the browser; one `POST` happens per click, not
per keystroke; and after a run the echoed assumptions still describe that run even if you edit a
term. There is **no control bar on this tab**, deliberately: the eleven view controls change how a
price series is looked at, while these inputs are questions about money. The view still reaches the
request — it is simply not editable here.

### Data & quality

The stored record itself: where the data came from, its range and row count, the gap count, the worst
gap, and every flag the series earned — each with its explanation and its severity. The two gap
columns are captioned as **two different populations**, because confusing them is this screen's one
real lie available: the count is breaks in the expected publication cadence, the worst gap is the
widest calendar span between two consecutive observations, so a weekend can be the widest span on a
series with no gaps at all. A never-ingested market gets the honest "nothing has ever been stored"
paragraph plus what the registry holds for it, rather than a table of dashes. This tab **issues no
request**: every fact on it travels on the payload the rail already fetched.

### Compare

A picker and three answers about one selection. Choose **two to eight markets** — the floor and the
cap are the route's own (`MIN_COMPARE_MARKETS`/`MAX_COMPARE_MARKETS`), so a one-market selection
issues **no request** and says "one more to go" instead of drawing a comparison with itself. The
selection is an **ordered list**, and that order is the payload's order, the matrix's index order and
the overlay's series order: reordering the picker would reorder all three together. Then one
overlay with a key beside it (the chart option carries no `legend`, so three lines would
otherwise be distinguishable only through the tooltip), the **pairwise correlation matrix** over the
chosen window with each pair's `paired_count`, and the **shared crash timeline** on one axis. Markets
the route refuses — a yield, or one nothing was stored for — are excluded from the picker *and named*
with their reason, rather than silently missing. A moving-average window is inert here and the page
says so.

### Settings

Six sections, split by whether you can change them. **Three are writable**: API keys (added,
tested, removed — always returned as a mask), the **21 rule thresholds** (grouped into inputs, band
cuts and weights, each showing whether its value in force is a default, a global override or one
market's), and the six backtest terms. **Three are read-only**, and each names the file or environment
variable that owns its values: refresh policy (`backend/app/config.py`, and an environment variable
per knob), crash defaults (`backend/app/analysis/episodes.py`) and source priority
(`backend/app/data/registry.yaml`). Re-prioritising a market is an edit to that file with its own
validation, not a control on this screen. A dash in a read-only section means the payload did not
report the value — unknown, not zero.

### Glossary

**70 entries in seven families** — statistics, data-quality flags, buy-pace bands, sell-urgency
bands, rule inputs, controls, backtest summary fields. Every entry is addressable at `#<id>`
(`/glossary#flag:stale`), and every entry has the same three parts: what it is, what a high and a low
mean, and the caveat that belongs with it. A "?" beside any number, flag, band or control opens a
popover with the same prose and an "Open in glossary" link, so the page and the popovers cannot
disagree. A "How to read this page" block at the top holds the two sentences that apply to *every*
entry — the not-advice framing and the in-sample warning.

### Add a market

Reached from the rail, and it opens in the main pane without leaving the page you were reading. Paste
a ticker and the rest of the entry is derived, or fill in the id, name, asset class, currency, basis
hint and note. Nothing is guessed about validity: **the server's own refusals are rendered beside the
fields they name**, and an add with several faults reports all of them at once — a person fixing a
slug should not have to resubmit to discover a second problem. Once accepted, the market is stored
and its **first fetch becomes a refresh run**, polled once a second for up to two minutes and shown
as per-series progress with one of four honest endings: added and landed, added but the fetch failed
(with the flags that earned — a broken series is flagged where you can see it, including on the
rail's dot), still running, or interrupted. A failed fetch is not a failed add.

### The footer

`A mechanical summary of past behaviour — not a forecast, and not financial advice.` It sits on every
screen, and it is a **framing rule rather than a caption**: the glossary repeats it as the first of
the two sentences that apply to every entry, and the in-sample warning is the second. Both are
product constraints. A change to that sentence is a change to what the app claims, not to its
styling.

## The API

Twenty-three routes under `/api`, one per job. `/docs` serves the same table interactively, and
`backend/tests/test_api_contracts.py` asserts this list against the app's own route table in **both**
directions — a route added without a contract case fails the suite, and so does a declared route the
app does not serve.

**Markets.** The registry joined with what is stored.

| Method | Path | Answers |
| --- | --- | --- |
| `GET` | `/api/markets` | Every registry entry: id, name, asset class, measure, currency, note, health summary, flags, pace badge. |
| `POST` | `/api/markets` | Add one market: `201` with the new row and the refresh run its first fetch was handed to; validates through the registry's own rules and refuses every problem at once. |
| `GET` | `/api/markets/{id}` | One market: the same metadata, its health record, flags, `source_span` and `min_years`. |
| `GET` | `/api/markets/{id}/series` | The adjusted series under a view, as `{dates, values, meta, view, warnings}`. |
| `GET` | `/api/markets/{id}/stats` | The eighteen statistics under a view, with the window that produced them. |
| `GET` | `/api/markets/{id}/episodes` | The episode table; `both=true` adds the other crash definition in the same response. |
| `GET` | `/api/markets/{id}/pace` | Buy pace and sell urgency, each with its full why-breakdown, plus the thresholds in force. |
| `POST` | `/api/markets/{id}/backtest` | One of the two modes: paired curves, summary, assumptions, `in_sample`. |
| `GET` | `/api/markets/{id}/peaks` | The all-time high with its date and both ages, and one peak/trough row per calendar year over a one-year window. |
| `GET` | `/api/compare` | Two to eight markets in request order: their overlay curves, the pairwise correlation matrix with each pair's `paired_count`, and their crash episodes on a shared timeline. |

`{id}` is the registry slug (`sp500`, `tnx`, …). Every route above accepts the same **view query
parameters**, which are the analysis layer's own vocabulary and its own defaults: `basis`
(`price`/`total_return`), `deflation` (`nominal`/`real`), `currency` (`native`/`usd`), `start`,
`end`, `rebase_at`, `moving_average`, `smooth`, `axis` (`linear`/`log`), `crash`
(`percentage`/`volatility`), `crash_threshold`, `volatility_k`. Omitting all of them is the default
view, field for field. `POST .../backtest` takes its own JSON body for the money side
(`{"mode": "contributions"}` or `{"mode": "lump_sum", "lump_sum_date": "…"}`) and keeps the view in
the query string, so one spelling of a view serves every route.

**Settings and keys.**

| Method | Path | Answers |
| --- | --- | --- |
| `GET` | `/api/settings` | Refresh policy, crash defaults, backtest assumptions, rule thresholds with their sources, and the masked key list. |
| `PUT` | `/api/settings/thresholds` | Set one or more thresholds; validates the whole candidate set, then persists. |
| `POST` | `/api/settings/thresholds/reset` | Reset every override, or one market's. |
| `PUT` | `/api/settings/backtest` | Store one or more of the seven backtest terms, validating the whole merged record first; answers how many the body named and the re-read block. |
| `GET` | `/api/settings/keys` | The masked key list (also inside `/api/settings`). |
| `POST` | `/api/settings/keys` | Add or replace one provider key; returns the masked record only. |
| `POST` | `/api/settings/keys/{provider}/test` | Test a stored key against its provider; `ok`/failure and a message. |
| `DELETE` | `/api/settings/keys/{provider}` | Remove one key; `404` when there was none. |

**Health and refresh.**

| Method | Path | Answers |
| --- | --- | --- |
| `GET` | `/api/health` | Process up, `as_of`, `stale`, per-series staleness counts, `offline`, refresh-in-progress. |
| `POST` | `/api/refresh` | Start a run (`full`, `force`, `only`, `offline`); `202` with the run id. |
| `GET` | `/api/refresh/latest` | The most recent run, so a page reload can resume a progress view. |
| `GET` | `/api/refresh/{run_id}` | One run's snapshot: status, counts, per-series rows so far. |
| `GET` | `/api/refresh/{run_id}/events` | SSE stream of progress frames, ending with `run_done`. |

**Refusals are statuses, not prose.** A request the app declines is a small JSON body of the shape
`{"detail": "…"}` and one of:

| Status | Means |
| --- | --- |
| `404` | An unknown market slug, an unknown keyed provider, or no run/key with that id. The message names the ids that do exist. |
| `409` | The series exists but must not go through price maths (a `measure: yield` series such as `tnx`, or one nothing was ever stored for), a refresh is already running, a market is added under an id the registry already holds, or a write needs a database that has not been ingested yet. |
| `422` | A refused view setting, a refused backtest term, or a malformed request body. `loc` names the offending parameter so a UI can point at the right control. `POST /api/markets` is the one route whose `detail` is a **list**: every problem with the submitted entry is reported at once, so a person fixing a slug need not resubmit to discover the second fault. |
| `400` | An unknown `only` slug on a refresh trigger, naming the registry's ids. |

Two refusals a reader can reach by hand rather than by typo. `GET /api/compare` takes **two to
eight** markets (`MIN_COMPARE_MARKETS`/`MAX_COMPARE_MARKETS`) — fewer or more is a `422` naming the
count and the bound — and a slug repeated in the list is de-duplicated in first-occurrence order
before the cap is counted, so appending every click can neither duplicate a curve nor dodge the cap.
`POST /api/markets` refuses a duplicate slug and a live refresh with the same `409` the refresh route
answers, both before anything is written, so a refused add leaves no row behind.

The handlers live in one place (`backend/app/main.py`), so they answer the same way on every route,
and none of them echoes a request body or a traceback — see [Keys](#keys-stored-locally-and-masked).

### Keys: stored locally, and masked

A provider key is the one secret this app holds. Four rules, and the first two are load-bearing:

- **A key travels in a JSON body only.** Never a query parameter and never a path segment.
  `uvicorn`'s access log records the request line, query string included, so a `?api_key=…` route
  would write the key to the console on every request with no logging configuration involved. The
  add route is a `POST` with a body; the test and remove routes name the *provider* in the path and
  read the stored key themselves. This is enforced by a test, not only by this paragraph.
- **A key is returned only masked** — a fixed bullet string and the last four characters, enough to
  tell two stored keys apart and nothing more. No response model has a field for an unmasked key.
  `GET /api/settings/keys` on a fresh install answers `{"keys": []}`; after adding a key it answers
  `{"provider": "fred", "mask": "••••Y123", "added_at": "…", "used_by": []}` and never the value.
- **It is stored in plaintext in the local SQLite file** (`provider_key`, schema version 3). That is
  a deliberate trade for a single-user local app with no accounts, but it is a trade, not a
  reassurance: anyone who can read `data/market.db` can read the key.
- **The database file and its WAL sidecars are `chmod 0600`** after a key is written. This is a
  *reduction* rather than an elimination: it keeps other users on the machine out, and it says
  nothing about a backup, a copied file, or a filesystem that ignores modes. SQLite writes to
  `market.db-wal` while a connection is open, which is why the mode is applied to the sidecars too.

`used_by` is `[]` for `fred` today, and that is an honest answer: no registry entry lists `fred` in
its source priority, so a stored FRED key currently changes no fetch. The key is accepted, stored,
masked and testable; it is unused. Making it *used* is a registry edit with its own validation and
its own phase.

The belt that keeps a key out of log lines this codebase does not write (`httpx`'s access line, a
uvicorn traceback) is `backend/app/redaction.py`: a record factory that rewrites any registered key
out of every record before a handler formats it. `backend/tests/test_no_key_leak.py` proves it by
storing a sentinel and asserting it appears in no response body, no response header and no captured
log record across every one of the twenty-three routes.

## The three tiers

Every tier is a `make` target run from the repository root, which is exactly how
`.agent/checks.json` invokes them.

| Command | Covers |
| --- | --- |
| `make typecheck` | TypeScript project references (`tsc -b --noEmit`) over `frontend/src`, then `mypy` in strict mode over `backend/app` and `backend/tests`. |
| `make lint` | `oxlint --deny-warnings` on the frontend, then `ruff check .` and `ruff format --check .` in the backend. |
| `make test` | Three commands, in this order: Vitest (jsdom + Testing Library), then the Playwright browser spec, then `pytest -q`. All three are offline and use no network. |

No totals are quoted here on purpose: this table is about what each command *covers*, and a pass
count written down is stale the next time a test is added. The skip conditions are the part worth
knowing, because they are what makes a green run mean less than it looks like it does:

- **Two backend tests skip on a clean checkout.** `backend/tests/test_static.py`'s two `needs_build`
  cases assert that the *real* built shell is served, so they skip while `frontend/dist` does not
  exist. Run `make build` — or `make run` once — and they run.
- **The browser spec skips until *both* a `dist` and a Chromium build are present.**
  `frontend/e2e/preconditions.ts` is the one predicate both the config and the spec read, and it only
  checks that `frontend/dist/index.html` exists and that Playwright can resolve a Chromium path.
- **So a green first run does not prove the shell is served.** Both of those gates are open by
  absence on a fresh checkout, and the run is green with them skipped. Building first is what turns
  the skips into assertions.

### The browser suite, on purpose

`make test` runs the browser spec only when its prerequisites are present, which is what keeps a
clean checkout's tier green and offline. `make e2e` is the **unconditional** spelling: it sets
`E2E_REQUIRE=1`, so a missing build or browser fails with the sentence naming what to do rather than
reporting a skip as a pass. Run it in this order:

```sh
make build
npx playwright install chromium
make e2e
```

Then, offline and with no flags, it: ingests the committed bundle into a scratch database at
`data/e2e.db` (gitignored, beside the real one, and deleted before each run so a run never inherits
an older bundle's rows); starts the real `uvicorn` process over that database with `OFFLINE=1` on
port 4399; and runs **two specs, which own different claims**:

- `frontend/e2e/smoke.spec.ts` is the **session**: load the shell, pick a market that is not the
  first rail row, change the **From** window, and watch the chart follow — the URL gains the new
  `start`, and the readout reports fewer points drawn. One flow, shared by one page, because that is
  what it describes.
- `frontend/e2e/offline.spec.ts` is the **per-screen sweep**: one test per screen, with the page's
  own network blocked by a hostname predicate that aborts anything which is not the server this
  suite started. The block is proved *installed* before any content is asserted — the app's own page
  fetches an external probe, and the test requires both that the fetch rejected and that this spec's
  handler saw it — so a green run cannot come from a browser that was never blocked. Every assertion
  is content, never a status code.

`docs/offline-verification.md` records that pass, screen by screen, and — in its own section — what
it does not prove.

It serves the **built** bundle rather than the Vite dev server, so both specs exercise what ships.
`make e2e-db` and `make e2e-serve` are the two halves, exposed separately so either can be driven by
hand; `frontend/playwright.config.ts`'s `webServer` runs `make e2e-serve`, which depends on `e2e-db`.

## Data ingestion

The app tracks a curated registry of **21 series** — twenty markets and the 10-year Treasury
yield — from `backend/app/data/registry.yaml`. Each entry carries its id, name, asset class,
per-source symbols, currency, basis hint, measure, minimum history and a one-line note, and a
per-series source priority. The registry is the source of truth: adding a market is an edit
there, not a code change.

Four `make` targets drive it. They are thin wrappers around one CLI
(`backend/app/ingest/cli.py`), which is the only place the behaviour lives.

| Target | Runs | Use it when |
| --- | --- | --- |
| `make ingest` | `refresh` | Bringing the database up to date. Respects the TTL: a series refreshed inside `REFRESH_TTL_HOURS` (default 24) is skipped, not refetched. 90-second budget, so a throttled run covers fewer than 21 series and says which. |
| `make ingest-full` | `refresh --full --max-seconds 600` | You want every series' whole history re-fetched, ignoring both the TTL and the stored last date. This is the idempotence check — two of these must leave identical `make health` counts. |
| `make health` | `health` | You want to see what is actually stored. Read-only, and creates nothing. |
| `make offline-ingest` | `refresh --offline` | You want data without the network. Resolves everything from the committed bundle. |

`INGEST_FLAGS` appends to either refresh target, which is how you reach the flags the targets
do not spell out:

```sh
make ingest INGEST_FLAGS="--only gold"
make ingest INGEST_FLAGS="--force"
make ingest INGEST_FLAGS="--db /tmp/scratch.db"
make ingest-full INGEST_FLAGS="--max-seconds 0"   # no budget at all
```

### The three commands

```text
python -m app.ingest.cli refresh [--full] [--force] [--only SLUG] [--offline]
                                 [--max-seconds N] [--registry PATH] [--db PATH]
python -m app.ingest.cli health  [--json] [--registry PATH] [--db PATH]
python -m app.ingest.cli verify  [--min-years N] [--json] [--registry PATH] [--db PATH]
```

| Flag | Commands | Meaning |
| --- | --- | --- |
| `--full` | `refresh` | Re-fetch each series' whole history instead of appending since its last stored date. |
| `--force` | `refresh` | Refresh even a series whose last *successful* refresh is inside the TTL. A failed attempt never starts the TTL, so a broken series is retried without this. |
| `--only SLUG` | `refresh` | One registry series by id, e.g. `--only tnx`. An unknown slug is a run-level failure (exit 2). |
| `--offline` | `refresh` | Resolve every series from the bundled dataset with no HTTP source at all. `OFFLINE=1` in the environment does the same thing. |
| `--max-seconds N` | `refresh` | Wall-clock budget for the whole run, checked *between* series. Default `90`; `0` means no limit. See the note below. |
| `--min-years N` | `verify` | Apply this history threshold to every series instead of each entry's own `min_years`. Must be at least 1. |
| `--json` | `health`, `verify` | Print the rows as JSON instead of a table. The table's columns plus the fields it flattens away: `health` adds `name` and splits `last_refresh_at` from `last_refresh_status`; `verify` adds `basis_hint`, `threshold_years`, `note` and the per-source `attempts`. |
| `--registry PATH` | all three | Read a different registry file (default: the committed `registry.yaml`). |
| `--db PATH` | all three | Use a different SQLite file (default: `DB_PATH`, i.e. `data/market.db`). |

All three exit non-zero **only** on a run-level failure: an invalid registry, an unreachable
database, an unknown `--only` slug, or `health` against a database with no schema. A series
that no source could answer for is printed with its reason, recorded in the database, and the
command still exits 0. That distinction is the point — one throttled symbol out of twenty-one
is a data problem, not a broken command.

### What `verify` prints

`verify` fetches every registry series through its own source priority and prints one row per
series, **including the ones that failed**, which is the whole point of the table. It writes no
observations — a bar with no health record beside it is the half-state `refresh_runs` exists to
prevent — and it seeds only the `series` metadata table.

Ten columns:

| Column | Shows |
| --- | --- |
| `slug` | The registry id. |
| `source` | The adapter that answered, or `-`. |
| `rows` | Observations in the fetched history. |
| `first`, `last` | First and last date in it. |
| `years` | Span in years, to one decimal. |
| `basis` | `price` or `total_return`, decided by comparing `adjclose` to `close` in the payload. If the computed value disagrees with the registry's `basis_hint`, the cell reads `price (hint: total_return)` — the disagreement is shown, not resolved, because the hint is a statement about the instrument and the computed value is a statement about the payload. |
| `measure` | `price` or `yield`. |
| `currency` | ISO code from the payload, falling back to the registry. |
| `flags` | Comma-separated health flags, or `-`. |

Below the table comes a `notes:` block with one line per series that has something to explain:
the registry's own note, and one line per source that refused (`yahoo: GET ^GSPC: HTTP 429
after 3 attempts`). Failure text lives there rather than in a column because one long message
would push the table off the screen and hide the other twenty rows.

The last line is the count:

```text
21 series: 21 verified, 14 flagged
```

`verified` counts series that any source answered for; `flagged` counts series carrying at
least one flag. A flagged series is not a failed one — `price_only` on the S&P 500 is correct
and expected. Do not read `14 flagged` as fourteen problems.

### What `health` prints

`health` joins the registry against the stored health records and flags, in registry order. It
is a *left* join, so a series that never landed still gets a row — a missing series must be
visible rather than absent. It is strictly read-only: it opens the database but never creates
or migrates a schema, so a report cannot claim "0 rows" about data that was simply never
ingested. Before the first ingest it exits **2** with:

```text
no database at …/data/market.db; run `make ingest` first
```

That is correct behaviour, not breakage. Twelve columns: `slug`, `source`, `rows`, `first`,
`last`, `gaps`, `worst` (the longest gap, in days), `basis`, `measure`, `currency`,
`last_refresh` (timestamp plus that attempt's `ok`/`failed` status), and `flags`. It closes
with `21 series: 21 with data, 14 flagged`.

### The flags

The set is closed — `FLAGS` in `backend/app/ingest/health.py` — so a typo cannot invent a flag
no renderer knows. Thirteen strings:

| Flag | Means |
| --- | --- |
| `non_positive_price` | A price at or below zero. Not applied to yields, where `0.00%` is a real print. |
| `extreme_move` | A single-day move beyond `EXTREME_MOVE_PCT` (default 25%). |
| `duplicate_dates` | The same date appears more than once. |
| `out_of_order_dates` | Dates are not in ascending order. |
| `long_gap` | A stretch with more skipped sessions than the tolerance (5 business days for a daily series, 1 month for a monthly one). |
| `stale` | The last bar is more than 2 business days behind the expected last session (2 months for a monthly series). A series whose last bar is in the future is never stale. |
| `short_history` | The stored span is under the series' `min_years`. |
| `truncated_source` | The adapter capped its history — CoinGecko's keyless window, typically. |
| `price_only` | `adj_close` equals `close` throughout, so the series carries no dividends. The honest label for an index. Never set on a yield. |
| `adjustment_changed` | A 10-day overlap disagreed with what was stored, so the source rewrote its adjusted history and a full backfill was triggered. |
| `yield_series` | `measure: yield` — this is a rate, not a price, and it skips price validation and drawdown maths. |
| `all_sources_failed` | Every source in the series' priority refused. Always travels with `unverified`. |
| `unverified` | No source produced an answer. |

### Offline mode

`make offline-ingest`, `refresh --offline` and `OFFLINE=1` are the same run. It is structural,
not a filter: the command constructs only `BundledSource` and never builds an HTTP client, so
no code path that could reach the network exists during an offline run. A test blocks sockets
outright and proves it.

**What it does.** Reads the committed bundle in `backend/app/data/reference/` — per-series
`.csv.gz` plus a `manifest.json` that carries each file's SHA-256, row count, date range,
originating source and fetch timestamp. Every file's hash is checked against the manifest
before it is parsed, so a corrupt or hand-edited file raises rather than silently ingesting
wrong numbers. It resolves all 21 registry series.

**What it does not do.** It fetches nothing, and it cannot serve anything newer than the
manifest's capture time — offline data is as fresh as the bundle, and says so: each series'
`last_refresh` reports when the data was really collected, not when you ran the command. A
series missing from the manifest is flagged and counted, not crashed on. And it is not a
substitute for a real refresh: the bundle is a snapshot, so a long-running offline-only setup
will drift stale while `stale` tells you it has.

Rebuilding the bundle needs network and is a deliberate, separate act — the generator is
`backend/scripts/build_reference_data.py`, which fetches politely, resumes series already
present and fresh, writes deterministic gzip so a pure resume leaves the tree byte-identical,
and exits non-zero on a partial bundle. Its output is committed. Note that pytest does not
collect it, and that it is the one networked code path in the repository.

### Environment knobs

Settings are read once from the environment at import time (`backend/app/config.py`). Relative
paths resolve against the repository root, not the working directory.

| Variable | Default | Effect |
| --- | --- | --- |
| `DB_PATH` | `data/market.db` | The SQLite file every command reads and writes. |
| `OFFLINE` | off | Same as `--offline`. Truthy values are `1`, `true`, `yes`, `on`. |
| `REFRESH_TTL_HOURS` | `24` | How long a *successful* refresh keeps a series out of the next run. |
| `GAP_TOLERANCE_DAYS` | `2` | Business days of staleness before `stale` fires. Two is enough that an exchange holiday is not a false alarm. |
| `EXTREME_MOVE_PCT` | `25.0` | Single-day move, in percent, that earns `extreme_move`. |
| `SOURCE_MIN_INTERVAL_S` | `1.0` | Minimum spacing between requests to one host. Yahoo is always paced at 2 s regardless. |
| `FRED_API_KEY` | unset | Optional. Enables the keyed FRED requests; the keyless CSV path works without it. |

`FRED_API_KEY` is read from the environment only. **The environment variable** is never written to
the database, never committed and never logged: the HTTP layer strips query strings from every error
message precisely because a keyed request carries the key there.

That is a statement about the environment variable, not about keys in general — since phase 5 a key
**can** be stored, in plaintext, in the local SQLite file through `POST /api/settings/keys`, and a
stored key is used in preference to nothing at all. See
[Keys: stored locally, and masked](#keys-stored-locally-and-masked) for what that does and does not
protect. `FRED_API_KEY` remains the CLI's path; the API and `make ingest` do not share storage.

### A note on the clock and the budget

`--max-seconds` (default 90) stops a run cleanly *between* series, leaving untouched series'
health rows exactly as they were, so a half-updated series is not a possible outcome. This is
why phase 5 can call a refresh on app open without blocking the UI behind a throttled source.
The consequence to know about: a run cut short by the budget emits **no progress line at all**
for the series it never reached, so a short run can look shorter than the registry. The
closing summary names them:

```text
run 21/21: stopped on the 90s budget after 16 of 21 series; not attempted: reits, dollar_index, bitcoin, ethereum, tnx
run 1 (incremental) partial: 16 ok, 0 failed, 0 skipped of 21 series; 21 seeded
```

and the run row records `partial`. It is resumable, not lost: run `make ingest` again and the
series that already landed are skipped by the TTL while the ones never reached are fetched.
Raise the budget with `INGEST_FLAGS="--max-seconds 600"`, or `--max-seconds 0` for no limit at
all; on a throttled source, no limit can mean a long wait.

## Analysis

`backend/app/analysis/` answers "what has this market actually done?" over the data `make ingest`
stored. Everything in it is pure: the maths modules take a series and return numbers, read no
clock, open no file and touch no database, and the CLI at `backend/app/analysis/cli.py` is the one
place the registry, the database and the committed reference data are wired together.

```sh
make analysis ANALYSIS_FLAGS="--only sp500"
```

Read the next paragraph before typing that: `--only` **must** travel through `ANALYSIS_FLAGS`.
`make analysis --only sp500` does not work — `make` consumes `--only` as its own option and dies
with `unrecognized option '--only'` before the CLI ever runs. This is the same house pattern as
`INGEST_FLAGS` on the ingest targets.

The target reads `data/market.db`, so run `make ingest` (or `make offline-ingest`) first. It is
strictly read-only: it opens the database and never creates a schema, so before the first ingest it
exits **2** with:

```text
no database at …/data/market.db; run `make ingest` first
```

exactly as `make health` does.

### What `analyze` prints

Up to four blocks and a trailer, narrowing from the measured history to what the rules say about it:
the statistics, the crash episodes, a **pace** read and a **sell-urgency** read, then — only when
`--backtest` is given — a backtest block. Then the header, which comes first and names the series,
its asset class and currency, the view it was analysed under, and the span the statistics cover:

```text
sp500: S&P 500 (equity, USD)
  basis=price, deflation=nominal, currency=native, axis=linear
  span 1927-12-30..2026-11-10: 17.66 -> 7520.93
```

Then the statistics block — all eighteen keys of the closed vocabulary, in reading order rather
than alphabetical, each in its own unit (`%` for returns, drawdowns and shares, `d` for day counts,
`-` for a statistic the history cannot support):

```text
statistics:
  cagr                6.32%
  cagr_20y            8.84%
  ...
  current_drawdown    -3.81%
  deepest_drawdown    -86.19%
  share_underwater    96.58%
  longest_underwater  9137 d
  all_time_high_age   35 d
  trend_deviation     71.91%
  percentile          99.67%
```

Then the episode table, whose heading states which definition produced it:

```text
episodes at 20.00%: 12 found, 12 recovered
  peak        trough      recovery    depth    peak>trough  trough>recovery  underwater
  1929-09-16  1932-06-01  1954-09-22  -86.19%  989 d        8148 d           9137 d
  1956-08-02  1957-10-22  1958-09-24  -21.47%  446 d        337 d            783 d
  ...
  2007-10-09  2009-03-09  2013-03-28  -56.78%  517 d        1480 d           1997 d
```

Peak 1929-09-16 → trough 1932-06-01 → recovery 1954-09-22 at −86.19 %, and 2007-10-09 →
2009-03-09 at −56.78 %: those two rows are the phase's proof that the definitions match history.
They are asserted by `tests/test_analysis_end_to_end.py` against the committed bundle, to ±2 pp.
A series with no episode at the chosen definition prints `episodes at …: none`, which is a finding
rather than an empty report. Finally a `warnings:` block appears when the pipeline had to shorten
the data, or when the stored flags say something about it.

### The flags

| Flag | Meaning |
| --- | --- |
| `--only SLUG` | **Required.** The registry series to analyse, e.g. `sp500`. Required rather than defaulted, because a report that does not say which series it described is worse than no report. An unknown slug lists every id the registry holds and exits 2. |
| `--real` | Deflate with the committed CPI index. The series is then truncated to the CPI's 1947-01-01 start. |
| `--total-return` | Read `adj_close` (dividends reinvested) instead of `close`. Only visible on a series whose two columns actually differ — the indices are flagged `price_only` for that reason. |
| `--usd` | Convert a non-USD series at the committed rate. Truncated to the rate's start: a USD DAX begins 1999-01-04 against its euro one's 1987-12-30. |
| `--start DATE`, `--end DATE` | The comparison window, inclusive at both ends (`YYYY-MM-DD`). Narrows the statistics block only. |
| `--rebase DATE` | Rescale so the first bar on or after `DATE` is 100. Levels change; every return, drawdown and volatility is unchanged. |
| `--moving-average N` | Add a trailing N-observation average as an **overlay**. It prints a level and a price-versus-average gap beside the series and leaves the statistics alone. |
| `--smooth N` | Analyse a trailing N-observation mean **instead of** the series. This one does change the statistics. |
| `--log` | Mark the axis as logarithmic. Display only: no statistic reads it. |
| `--crash {percentage,volatility}` | How an episode's threshold is set: a flat percentage, or a multiple of the series' own trailing volatility. |
| `--threshold F` | The flat crash threshold as a fraction (`0.2`). Defaults to the asset class' own — 20 % equities, 10 % bonds, 30 % crypto. |
| `--volatility-k F` | The multiple of trailing volatility a volatility-scaled crash needs (default `1.5`). Only read when `--crash volatility`. |
| `--backtest {contributions,lump-sum}` | Add a `backtest:` block. Without this flag no backtest runs, and no backtest block is printed. |
| `--monthly-amount F` | The contributions backtest's monthly budget (default `200`). |
| `--backtest-start DATE` | The contributions backtest's first month. A start earlier than the data changes nothing; a start after the last month is refused. |
| `--lump-sum F` | The lump-sum backtest's one-off amount (default `10000`). |
| `--lump-sum-date DATE` | **Required** by `--backtest lump-sum`, refused without it. Honoured at the first observation on or after that date, which is reported back. |
| `--registry PATH`, `--db PATH` | Read a different registry file or SQLite file. |

The `--backtest` family's four flags are refused when given without `--backtest`: a
`--monthly-amount` that silently changed nothing would leave a reader believing it had.

### Examples

The 1929 crash under the default view, and the same series in 1947 money:

```sh
make analysis ANALYSIS_FLAGS="--only sp500"
make analysis ANALYSIS_FLAGS="--only sp500 --real"
```

`--real` cannot show 1929 — the CPI starts in 1947 — so it says so instead of quietly shortening:

```text
sp500: S&P 500 (equity, USD)
  basis=price, deflation=real, currency=native, axis=linear
  span 1947-01-02..2026-11-10: 15.20 -> 478.70
...
warnings:
  real series starts 1947-01-01 (CPI)
```

Only the big ones, then the volatility-scaled definition instead:

```sh
make analysis ANALYSIS_FLAGS="--only sp500 --threshold 0.5"
make analysis ANALYSIS_FLAGS="--only sp500 --crash volatility --volatility-k 2"
```

The second is the one worth trying: `k` is a real yardstick, not a cosmetic knob. Bitcoin's own
volatility is high enough that a two-sigma fall is unreachable, so it reports **no episodes** at
`--volatility-k 2` — while sleepy bonds are judged on the same yardstick rather than against a
percentage chosen for equities.

```sh
make analysis ANALYSIS_FLAGS="--only bitcoin --crash volatility --volatility-k 2"
make analysis ANALYSIS_FLAGS="--only nikkei_225 --usd"    # warns: usd series starts 1971-01-05
```

### The pace and urgency reads

Every report now carries two rule reads, computed as of the series' **last observation** (never
today — no analysis function reads a clock):

```text
pace:
  very_slow    score 0.0000  (cut >= -inf)
  input             value      fires when    fired  weight
  drawdown          +0.0381    at least 0.1  no     2
  slope             -0.3799    at least 0    no     2
  volatility_ratio  +1.5694    at most 1     no     2
  recovery          +0.9619    at most 0.9   no     2
urgency:
  trim_faster  score 0.5000  (cut >= 0.5)
  input          value      fires when     fired  weight
  trend_stretch  +0.7191    at least 0.25  yes    2
  slope          -0.3799    at most 0      yes    2
  crash          +0.0381    at least 0     no     4
```

The buy pace has four inputs over five levels (`very_slow`, `slow`, `steady`, `fast`, `very_fast`)
and the sell urgency has three inputs over four (`hold`, `trim_slowly`, `trim_faster`, `sell_all`).
Each input line prints the number that was measured, the threshold it was compared against, the
direction of the comparison, whether it fired and the weight it carries — so a reader can disagree
with a *threshold* rather than with a verdict. The score is the weighted sum over the known inputs
against a total of 8, which makes every reachable score exact (`k/8`) and every band cut a value
rather than a float boundary.

Two states are printed explicitly rather than papered over:

- **Not measurable** — `not measurable as of <date>`. Never `very_slow` or `hold`: a band there
  would be a verdict about a market nobody measured. Short histories produce this and the warnings
  name the input (`bitcoin`'s first year has no 252-session volatility, so its
  `volatility_ratio` is unmeasurable rather than "normal").
- **Partially measurable** — an unknown input prints `-` with `unknown` beside it, fires nothing, and
  is left out of the score's denominator. The score is then over the *known* weights.

### The two backtests

```sh
make analysis ANALYSIS_FLAGS="--only sp500 --backtest contributions"
make analysis ANALYSIS_FLAGS="--only sp500 --backtest lump-sum --lump-sum-date 2000-01-03"
```

**Contributions** invests a monthly budget modulated by the buy pace: `very_slow` invests a quarter
of it, `fast` one and a half times, `very_fast` twice — and whatever is not invested stays in cash.
The un-deployed part staying in cash is what makes the comparison honest: both plans are given the
same total by construction, so "final value" compares two portfolios of the same size rather than
two different savings rates. The baseline invests the whole budget every month, with no cash.

**Lump sum** invests one amount at the entry date, then the sell urgency moves a stated fraction of
the holding to cash: `hold` nothing, `trim_slowly` a quarter, `trim_faster` half, `sell_all`
everything. The baseline buys and holds from the same date.

```text
backtest: contributions, sp500, in-sample=True
  assumptions: 200.00 a month, 10,000.00 lump sum, fees 0.00%, slippage 0.00%, cash 0.00% a year, no tax, fill daily_close
                         rule           baseline
  final value            43,972,759.25  44,200,284.27
  total contributed      237,600.00     237,600.00
  money-weighted return  7.54%          7.55%
  max drawdown           -56.74%        -56.75%
  time in market         98.31%         100.00%
  rule moves: 795  cash 6,100.00  invested 43,966,659.25
  in-sample: the rule was read from the same history it is backtested on
```

Four things in that block are worth reading carefully:

- **`total contributed` is printed twice, and is equal.** That is the budget-matching invariant
  rather than a coincidence, and printing both lets you check it instead of inferring it.
- **`time in market`** is a value-weighted exposure (the mean of invested ÷ total value), not a count
  of days. It is `100.00%` for any fully-invested baseline and moves exactly when the rule moves
  money.
- **`money-weighted return`** is the annualised IRR of the plan's own cash flows — contributions out,
  the final value back in. It is that plan's rate, not the market's, so a plan that sat in cash has a
  rate that says so. A `-` means there was no rate to report (no sign change in the flows), which is
  not the same as zero.
- **The drawdowns are on each plan's total value**, so a contribution plan's is muted by money
  flowing in. A modest plan drawdown beside a −57 % market is arithmetically true and substantively
  misleading; the number is computed this way because that is the plan's own path, and the caveat
  travels with it.

**The in-sample line is unconditional.** Both the block and the `warnings:` trailer always carry it:
the rule's thresholds were calibrated on the same history these numbers are measured against, so the
backtest describes what following the rule *would have* done to this particular past, not what it
will do. A block without that line is not a result.

**The lump-sum sell rule is one-way.** Cash raised by a sale is never re-invested, so a plan that
sells everything stays in cash for the rest of the history — which is why `--lump-sum-date` is
required rather than defaulted, and why the entry date is printed back. Re-entry on a buy signal is
a product decision nobody has made yet, and inventing it would be a rule that was never approved.

Two practical notes. A lump-sum run on a long history is slow — roughly 44 s on `sp500`'s 98.9
years, because each monthly decision rescans the crash episodes — so it is the one command in this
phase worth pointing at a shorter series or a `--start` window. And the assumptions are echoed
rather than assumed: no fee, no slippage, no tax and cash at 0 % are the defaults, printed on every
block, and a non-zero `--tax-rate` is refused outright because the project's non-goals forbid
tax-lot accounting.

### The `thresholds` command: the one thing that writes

```sh
make rules                                  # --show is the default: every value and its source
make rules RULE_FLAGS="--set pace_drawdown=0.2"
make rules RULE_FLAGS="--set pace_drawdown=0.2 --only sp500"
make rules RULE_FLAGS="--reset"
make rules RULE_FLAGS="--reset --only sp500"
```

Every threshold the two engines read is tunable — the seven input thresholds, the seven band cuts
and the seven weights, twenty-one names in all — and this is the only command that persists one.
Like `ANALYSIS_FLAGS`, `--only` has to travel through `RULE_FLAGS` or `make` eats it first.

```text
thresholds (global): 21 names
  pace_drawdown                 0.2          global
  pace_slope                    0            default
  ...
```

The **source** column is the point: `default`, `global` or `market` says who set the value in force,
so an edit is visible rather than inferred. Precedence is default → global → market.

Unlike `make analysis`, this target **does** create the schema it needs, and that separation is
deliberate: `analyze`'s read-only promise is what makes it safe on a checkout you may not write to,
so the one write path is a different subcommand rather than a flag. `--set` is validate-then-persist:
the whole resulting set is resolved *before* anything is stored, so a refused weight total or a
non-monotone pair of band cuts is reported and the table is left untouched. Because the weights must
total 8, a re-weighting is at least a two-name edit in one command:

```sh
make rules RULE_FLAGS="--set pace_weight_drawdown=3 --set pace_weight_slope=1"
```

`--reset` with no `--only` deletes every override; with `--only` it forgets just that market, so the
market falls back to the **global** values rather than to the module defaults. Those are two
different questions and the output says which was answered.

### Two caveats the analysis layer carries on purpose

- **A level correlation is not evidence of a common driver.** `correlation_matrix` is Pearson over
  the aligned *levels*, because that is what makes two rising paths correlate strongly whether or
  not they move together. Treat it as a description of two paths. (The matrix is reachable through
  the package's API and, drawn for a selection of markets, through
  [Compare](#compare).)
- **A converted or deflated series truncates.** Deflating drops pre-1947 rows and a USD conversion
  drops pre-rate rows, so a "real" or "USD" run describes a shorter history than the nominal one and
  cannot show the same episodes. Both truncations arrive as warnings rather than as silently missing
  rows.

### `tnx` refuses, and that is correct

`tnx` is a *yield*, not a price, so a drawdown on it would be an invented insight. Every price entry
point refuses it, including the CLI:

```text
$ make analysis ANALYSIS_FLAGS="--only tnx"
tnx: a yield series cannot be analysed as a price series (no drawdown, return or volatility is defined on it)
$ echo $?
2
```

Exit is non-zero **only** for a run-level failure — a refused series, an unknown `--only` slug, an
invalid registry, or a database with no schema. A series with no episodes is not a failure.

### Verification

`tests/test_analysis_end_to_end.py` is the phase's acceptance run: it ingests the committed bundle
once into a throwaway database and asserts the anchors above, the DAX/S&P overlap arithmetic,
that every `SeriesView` setting changes an output, that `tnx` reaches a non-zero exit code, that
the ten pure modules import no database, file or clock, and that the full twenty-market pass stays
linear.

Phase 4 added the acceptance work for the rules: all five pace levels and all four urgency levels are
reachable through a real read over the committed history, the full-history contributions run matches
an independently recomputed final value, and a threshold edit is set through one process, read back
by a reopened connection, shown to change the printed band, and reset to the default band. The
threshold tests copy the bundle database first, because "persisted across a reopened connection" is
only a real claim if the write went somewhere a second file handle can see.

It is offline by construction.

## Port and host

The server listens on `127.0.0.1:8000` by default, matching `DEFAULT_HOST`/`DEFAULT_PORT`
in `backend/app/config.py`. Both are env-overridable:

```sh
make run PORT=9000          # or: PORT=9000 make run
make run HOST=0.0.0.0 PORT=9000
```

The frontend dev server (`npm --prefix frontend run dev`, with a `/api` proxy) is pinned
to `http://127.0.0.1:8000` in `frontend/vite.config.ts`; if you move the backend port,
edit that proxy to match. `make run` does not use the dev server — it serves the build.

## Directory layout

The tree at phase 9. Everything the app serves, and the documents that describe it.

```text
Makefile                     # setup, build, run, typecheck, lint, test, e2e + the ingest, analysis and rules targets
.agent/checks.json           # declares the three tiers as `make <target>`
README.md                    # this file: setup, the interface, the API, ingestion, analysis
DATA.md                      # sources, provenance, licensing, limitations, adding a market
DEFINITION-OF-DONE.md        # the written pass over the project description's twelve items
docs/
  offline-verification.md    # the record of the offline pass, screen by screen, and its limits
  visual-demo.md             # the recorded walkthrough: how it is made, how it is checked, its limits
  media/demo/                # the video and its stills (committed, so a reader can watch it)
demo/
  Makefile                   # db, load, capture, check-frames, narrate, video, verify, publish
  scenes.json                # the shot list: one route, frame and sentence per shot
  capture.mjs                # Playwright driver: the five settlement guards and their assertions
  check_frames.py            # OCR every written frame: no pending text, nothing blank
  narrate.py                 # piper, one WAV per frame + the timing manifest
  music.py                   # the synthesized bed (numpy) — no licensed asset
  assemble.py                # ffmpeg: clips, mix, mux, and the container assertions
  verify_video.py            # the finished file: picture, offset and loudness per segment
.nvmrc                       # Node 24.18.0
backend/
  pyproject.toml             # runtime deps, dev group, ruff/mypy/pytest config
  uv.lock                    # committed
  app/
    config.py                # host, port, db path, offline flag, refresh and validation knobs
    db.py                    # STRICT SQLite schema, user_version, WAL pragmas
    main.py                  # FastAPI app, the five refusal handlers, lifespan, static mount
    keystore.py              # provider keys: masked records, the one unmasked read, 0600 modes
    redaction.py             # the log-record belt that rewrites a stored key out of any record
    staleness.py             # the startup staleness report, reused by /api/health
    api/
      deps.py                # per-request connection, the app's registry, the unknown-slug 404
      schemas.py             # SeriesViewQuery and every response model
      cache.py               # the analysis cache, keyed by view + thresholds + data fingerprint
      health.py              # GET /api/health
      markets.py             # GET/POST /api/markets, GET /api/markets/{id}
      series.py              # GET …/series, …/stats; the one curve-composition order
      rules.py               # GET …/episodes, …/pace; POST …/backtest
      peaks.py               # GET …/peaks
      compare.py             # GET /api/compare: overlay, matrix and timeline in one payload
      settings.py            # GET /api/settings; PUT/RESET the thresholds, PUT the backtest terms
      keys.py                # the four masked key routes
      refresh.py             # POST /api/refresh, its snapshot and its SSE stream
    ingest/
      cli.py                 # `refresh`, `health`, `verify` subcommands and their printers
      registry.py            # loads and validates registry.yaml, seeds the series table
      refresh.py             # TTL, per-series source walk, overlap check, progress events
      validate.py            # the five data-quality rules
      health.py              # the closed flag set and the health record
      store.py               # upserts, range reads, health and run bookkeeping
    sources/
      base.py                # Point/SourceSeries/Source contract and the two error classes
      http.py                # the one httpx client: UA, timeout, pacing, backoff
      yahoo.py               # primary source, full-history via negative period1
      stooq.py               # fixture-tested; behind a JS proof-of-work wall
      coingecko.py           # one-year crypto cross-check
      fred.py                # FRED, keyless CSV or keyed JSON
      bundled.py             # the committed offline dataset, checksum-verified
    analysis/
      __init__.py            # the package's public surface (no CLI import)
      settings.py            # SeriesMeta, SeriesView, AnalysisResult, the closed Key literal
      series.py              # PriceSeries, build_series, the yield guard, warning vocabulary
      adjust.py              # deflate, rebase, moving_average, smooth, to_usd
      reference.py           # load_cpi, load_fx over the committed reference data
      episodes.py            # drawdown, underwater curve, both crash definitions
      peaks.py               # all-time high and age, rolling N-year highs and lows
      metrics.py             # the eighteen statistics of the block
      correlation.py         # align, correlation matrix, combined crash timeline
      rules.py               # the 21 tunable thresholds, their defaults and resolution
      pace.py                # the buy-pace and sell-urgency engines over their bands
      backtest.py            # the cash/units ledger, both modes and the MWR solver
      cli.py                 # `analyze` and `thresholds`, and their renderers
    data/
      registry.yaml          # the 21 tracked series
      reference/             # committed offline bundle: manifest.json, demo/*.csv.gz, CPI CSV
      reference/fx/          # committed EUR/GBP/JPY rates, USD per one foreign unit
  scripts/
    build_reference_data.py  # rebuilds the bundle; the one networked code path
  tests/                     # unit and integration tests; all offline
    test_analysis_end_to_end.py  # the analysis acceptance run over the committed bundle
    test_api_contracts.py        # the route table, asserted against the app's own, both ways
    test_no_key_leak.py          # a stored key in no response, header or log record, every route
    test_performance.py          # every route's wall clock against its ceiling, on a full history
    test_static.py               # the built shell is served; the two cases skip until dist exists
    test_api_{markets,series,rules,peaks,compare,settings,keys,refresh,staleness,schemas}.py
frontend/
  package.json               # scripts: dev, build, typecheck, lint, test, test:e2e
  package-lock.json          # committed
  vite.config.ts             # react plugin, /api proxy, Vitest config
  playwright.config.ts       # the browser suite: its own server, one worker, the skip guard
  e2e/
    preconditions.ts         # the one predicate behind both the skip and `make e2e`'s refusal
    smoke.spec.ts            # load → pick a market → change the window → the chart follows
    offline.spec.ts          # the per-screen offline sweep, with the page's network blocked
  index.html
  src/
    main.tsx                 # the one mount
    App.tsx                  # the router-to-shell seam
    index.css                # custom properties and the body padding
    test-setup.ts            # jsdom + Testing Library wiring for every test
    api/
      client.ts              # one `request`, every route as a thin function, never throws
      types.ts               # the wire types, mirrored field for field
      __fixtures__/          # recorded payloads — one TestClient call each, not hand-written
    shell/
      Shell.tsx              # header, rail, pane, footer; the markets and health reads
      HealthPanel.tsx        # the freshness panel
      LeftRail.tsx           # the grouped market list, FLAG_SEVERITY, the pace badge
      Sparkline.tsx          # the rail's one-year curve, pure geometry
      TabStrip.tsx           # the five tabs
      router.ts              # the one spelling of every URL, on pushState/popstate
    screens/
      OverviewTab.tsx        # chart, the eleven controls, the readout
      PeaksTab.tsx           # episodes, the peak table, rows that zoom the chart
      StatisticsTab.tsx      # the eighteen statistics and the return distribution
      BacktestTab.tsx        # both modes, both curves, the comparison table
      DataQualityTab.tsx     # the stored record and every flag; issues no request
      ComparePage.tsx        # the picker, the overlay, the matrix, the timeline
      SettingsPage.tsx       # three writable sections, three read-only ones
      GlossaryPage.tsx       # 70 entries in seven families, each at #<id>
      AddMarketPanel.tsx     # the form, the server's refusals, the first fetch's progress
      useView.ts             # the view, the URL mirror, one fetch per slot
      episodeSelection.ts    # the instant crash-definition flip
      PacePanel.tsx          # the pace and urgency reads, broken down
      EpisodeTable.tsx, PeakTable.tsx, CorrelationTable.tsx, CrashTimeline.tsx
    charts/
      option.ts              # the line-chart option, pure
      compareOption.ts       # the overlay, one colour per market
      backtestOption.ts      # rule against baseline
      histogram.ts           # the return distribution's bins, pure
      MarketChart.tsx        # the one mount; registers LineChart and nothing else
      Histogram.tsx          # the bar mount, so four screens never pull a bar in
    controls/
      ControlBar.tsx         # the eleven controls in three labelled groups
      view.ts                # the ViewState <-> query-string pair
    format/
      numbers.ts             # percent, ratio, humanDate, the shared em-dash
      statistics.ts          # the eighteen keys, their units and their formatting
      backtest.ts, money.ts
    glossary/
      model.ts               # ExplanationId, the seven namespaces, the framing sentences
      entries.ts             # the 70 entries
    components/
      Explain.tsx            # the "?" popover and its "Open in glossary" link
    styles/
      tokens.ts              # the categorical palette and its guarantees
  tsconfig*.json             # project references
backend/.venv/               # generated by `make setup`, gitignored
frontend/node_modules/       # generated by `make setup`, gitignored
frontend/dist/               # generated by `make build` / `make run`, gitignored
frontend/test-results/       # a failed browser run's trace, gitignored
data/                        # runtime database from the ingest targets, gitignored
data/e2e.db                  # the browser suite's scratch database, gitignored
```

## Without `uv`

The `make` targets invoke `uv` directly, so this path means running the underlying
commands yourself. `--group` needs a current pip: the one bundled with Python 3.12's
`venv` (24.0) rejects it, hence the upgrade step:

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e . --group dev
```

Then run the pieces individually: `.venv/bin/mypy app tests`, `.venv/bin/ruff check .`,
`.venv/bin/ruff format --check .`, `.venv/bin/pytest -q`, and
`.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000`. The frontend half needs
only Node: `npm --prefix frontend ci`, then `run build`, `run typecheck`, `run lint`,
`run test`, `run test:e2e`.

## Troubleshooting

- **Install fails offline.** The first run needs network; see Prerequisites.
- **`--locked` error from `uv`, or `npm ci` says the lockfile is out of sync.** The
  lockfile drifted from its manifest. Regenerate it with `uv lock --directory backend`
  or `npm --prefix frontend install`, and commit the result.
- **`address already in use` on port 8000.** Something else holds the port; stop it or
  run with `PORT=9000`.
- **A `StarletteDeprecationWarning` about `httpx` in the test output.** Expected and
  harmless in this phase.
