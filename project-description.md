# Market Analysis — local historical market dashboard with a buy/sell pace read

## What this is

A local web app, started when the owner wants it, that:

1. **Gathers** long price histories for ~20 well-known markets across asset classes from free sources, and keeps them in a local database.
2. **Cleans and checks** that data, and says honestly what it has: source, date range, gaps, last update.
3. **Analyzes** the history the way the owner asked: peaks, crashes (drawdown episodes) with trough and recovery points, inflation-adjusted views, normalization, and tunable adjustment factors.
4. **Reads a pace off that history** — how quickly to be adding money ("buy pace") and how urgently to be reducing ("sell urgency") — using visible, editable rules, with a backtest of what following those rules would have done.
5. Shows all of it in a nifty, well-organized dashboard written for someone who does not want to learn the jargon.

The owner is the only user. There is no trading, no brokerage connection, no prediction model, no accounts or logins.

**Framing that must be honoured everywhere in the UI:** the pace read is a mechanical summary of past behaviour, not a forecast and not financial advice. Every number that looks like advice must be labelled as such, and the backtests must be labelled *in-sample*.

## Repository state

The repo is empty except for an initial commit. Everything below is new. This document is the contract; the file layout is a recommendation and may be adapted, but the behaviours in "Definition of done" are not negotiable.

## Owner decisions already made (do not re-litigate)

| Question | Decision |
| --- | --- |
| Where it runs | Local web app, started on demand. Data cached locally; an explicit **Refresh** pulls newer data. |
| Data sources | **Keyless out of the box.** Optional free API keys can be added **through the settings UI** to unlock better/longer sources. |
| Coverage | ~20 broad, well-known series across asset classes, plus the owner can add their own series by ticker/search. |
| Advice style | Plain-language pace recommendation per market, with the rules visible and every threshold tunable, **plus a backtest of the rule**. |
| Inflation | Inflation-adjusted is a **first-class toggle** across charts and stats. |
| Backtest shape | **Both**: steady monthly contributions vs a fixed-pace baseline, *and* a single lump sum at a chosen date. |
| Returns | **Total return where the source provides it**, clearly labelled; price-only where it does not. |
| Crash definition | **Both**, switchable: tunable percentage drawdown threshold, and volatility-scaled drawdowns. |
| Market list | Curated set ships configured, plus an "add a market" form. Broken series are flagged, never silently dropped. |
| Explanation | **Plain-language explanation on every statistic, plus a glossary page.** |

## Technology

- **Backend:** Python 3.12, FastAPI + Uvicorn, SQLite (stdlib `sqlite3`), pandas/numpy for the math. Serves the built frontend, so one process runs the app.
- **Frontend:** React + TypeScript + Vite, Apache ECharts for charts (its `dataZoom` gives time-window selection nearly for free), a small CSS layer of its own. No heavy UI kit; the look is deliberate, not default.
- **One-command setup and run**, documented in the README. No cloud services, no Docker requirement.

## Data layer

### Sources, in priority order

Adapters behind one interface, each recording provenance:

1. **Yahoo Finance chart endpoint** — keyless; primary for indices, ETFs, futures-proxy commodities, FX and crypto. Provides adjusted closes (dividend-adjusted where applicable) and, with `period1`/`period2`, incremental fetches.
2. **Stooq** — keyless CSV; fallback for index and commodity series when Yahoo fails or is short.
3. **CoinGecko** — keyless; fallback for crypto, and preferred where it offers longer history for a pair than Yahoo does.
4. **FRED / Alpha Vantage / Tiingo** — used **only if the owner adds a free key** in settings; preferred where a key exists (e.g. FRED for clean US CPI and rate series).
5. **Bundled reference data** — US CPI-U monthly (for the inflation toggle), and a small offline demo dataset of the curated markets, both committed with source attribution and a note on how to refresh them.

Selection is per series: the first source in priority that returns a usable series wins, and the choice is recorded and displayed. A failure falls through to the next source rather than leaving a hole.

### The curated set (~20, final list confirmed at build time)

Equities — S&P 500, Nasdaq Composite, Russell 2000, FTSE 100, DAX, Nikkei 225, Euro Stoxx 50, a world index/ETF, an emerging-markets index/ETF.
Bonds — long US Treasuries, US aggregate bonds (plus a rate series for context).
Commodities — gold, silver, WTI crude, a broad commodity index.
Real assets and currency — US REITs, US Dollar Index.
Crypto — BTC, ETH.

Rules for the list: each entry maps to a real symbol, is fetched and verified during the build, and is only kept if it has **≥15 years** of history (crypto and a few ETFs excepted, with the real start date shown prominently). Each entry carries a one-line plain-language note on *why it is considered a reliable long-term market*, so the curation is visible rather than implied. Where total return and long history conflict (e.g. a dividend-inclusive ETF only starts in 2003), prefer the longest clean series and label the effective start date and the return basis on the card — do not hide the trade-off.

### Ingestion, cleaning, quality

- Idempotent upsert keyed on (series, date); sorted, de-duplicated, decimal-safe.
- Validation: non-positive prices, single-day moves beyond a large threshold, duplicated or out-of-order dates, gaps longer than a configurable number of trading days, and staleness against the expected last trading day.
- Every series carries a **data health record**: source used, rows, first/last date, gap count and worst gap, adjustment basis (price / total return), currency, last successful refresh, flags. Displayed in a *Data & quality* tab and in a global health panel.
- **Refresh** is incremental from the last stored date, runs per series with visible progress, tolerates per-series failure (flags it, retries next time), skips series fresher than a TTL unless forced, and shows a prominent **"data as of"** date. On startup, if anything is more than one day stale, the app offers/does a background refresh — this is how the "within 1 day" goal is met without a daemon.
- **Offline mode** runs the whole UI from the bundled demo dataset with no network, for verification and for when a source breaks.

## Analysis layer

All computed server-side and cached; every result carries the settings that produced it.

- **Series views:** raw close, total return where available, and **inflation-adjusted (real)** via bundled/refreshed US CPI. Optional **USD conversion** for non-USD series using keyless FX, so DAX and S&P can be compared.
- **Normalization and adjustment factors:** rebase to 100 at a chosen date, log/linear axis, moving-average overlay (window configurable), optional smoothing, and a chosen comparison window. Any setting that exists in the UI must actually change the numbers.
- **Drawdown and crash episodes:** underwater curve, current drawdown, deepest drawdown, and an episode table with peak date, trough date, recovery date (or "not yet recovered"), depth %, peak→trough time, trough→recovery time, and total underwater time. Multiple bear/bull cycles per market, always computed from the full history.
- **Two crash definitions, switchable:**
  - *Percentage threshold* — an episode begins when the fall from a prior peak exceeds N%, with per-asset-class defaults (roughly 20% equities, 10% bonds) and a slider.
  - *Volatility-scaled* — an episode begins when the fall exceeds K × the series' own rolling volatility, so sleepy bond markets and BTC are judged on the same yardstick. Method and K appear in the UI.
- **Peaks and troughs:** all-time high with date and age, rolling N-year highs/lows, and a peak/trough table that sorts and jumps the chart to that window.
- **Statistics block per market:** CAGR since several start points, rolling 1/3/5/10-year returns, annualized volatility, deepest and current drawdown, share of time underwater, longest underwater stretch, distance from long-run trend (log-linear deviation), and the current level as a **percentile of its own history** over the selected window. Each has an inline plain-language explanation.
- **Cross-market view:** normalized overlay of selected markets on one chart, a correlation table over the chosen window, and a combined crash timeline showing every market's episodes on shared axes — the cheapest genuinely useful insight here.
- **Pace rules (the "buy/sell rate"):**
  - *Buy pace* outputs a discrete scale — very slow, slow, steady, fast, very fast — from named inputs: how far below its recent peak, whether it is still falling or has flattened/turned up, volatility versus its own normal, and how far through a recovery it is. Intended behaviour: slow while it looks like it is only just stabilising, fast once it looks stabilised.
  - *Sell urgency* outputs hold, trim slowly, trim faster, sell all: driven by how stretched the price is against its long-run trend (a defensible stand-in for "overvalued"), whether it is still rising, and whether a crash condition is currently met. Intended behaviour: slow while stretched but still rising, everything when a crash is underway.
  - Every output ships with a **"why" breakdown**: each input, its current value, the threshold, whether it fired, and its weight. Thresholds are editable per market and globally, persist in the database, and reset to defaults in one click.
- **Backtest of the rules, both modes:**
  - *Contributions:* a fixed monthly amount (default $200) since a chosen start, with the amount modulated by the buy pace, versus the same amount at a fixed pace.
  - *Lump sum:* a one-off amount at a chosen date, with the sell rule able to move money to cash, versus buy-and-hold.
  - Outputs: paired equity curves, final values, total contributed, money-weighted return, max drawdown of the plan, time in market vs cash, and the number of rule-driven moves. Assumptions (zero fees, no tax, no slippage, daily-close fills) are configurable and always printed with the results, along with an **in-sample** warning: the thresholds were tuned on the same history they are judged on.

## Interface

Single-page app. Dark-first, restrained palette, real typographic hierarchy, no chartjunk, numbers formatted for reading; readable on a laptop and not broken on a phone.

- **Left rail:** markets grouped by asset class, each with a sparkline and a small pace badge; an "add market" entry point; a health dot per market.
- **Main pane tabs per market:**
  - *Overview* — headline stats, the pace read with its "why", and the main chart.
  - *Peaks & crashes* — episode table, peak list, click any row to zoom the chart to that window.
  - *Statistics* — the full stat block, distributions, rolling windows.
  - *Backtest* — both modes, results, assumptions.
  - *Data & quality* — source, range, gaps, freshness, flags.
- **Chart controls, always visible and always effective:** explicit from/to date pickers *and* drag-to-zoom, the crash-definition switch, the threshold slider, log/linear, rebase-to-100, moving average, nominal/real toggle, price/total-return toggle, currency toggle.
- **Compare** view for the overlay, correlation table and crash timeline.
- **Settings** — free API keys (add, test, remove, stored locally, shown masked, never returned unmasked by any endpoint and never written to logs), source priority, refresh policy, per-asset-class crash defaults, rule threshold defaults, backtest assumptions.
- **Glossary** page, linked from every inline explanation.
- **Explanation requirement:** every statistic, badge and toggle has a "?" popover with (a) what it is in plain words, (b) what a high or low value suggests, (c) what it does not tell you. No stat is exempt, including the pace badges.

## Non-goals

No automated or assisted trading, no broker integration, no price prediction or ML forecasting, no intraday data, no news or sentiment feeds, no tax lot accounting, no multi-user or auth (single local user), no hosting or deployment target, no mobile app.

## Suggested layout

```
project-description.md
README.md                 # setup, one-command run, what each screen does
DATA.md                   # sources, provenance, licensing, limitations, adding a market
.agent/checks.json        # test / lint / typecheck tiers (none exist yet; see Verification)
backend/
  pyproject.toml
  app/main.py             # FastAPI app, static host, startup staleness check
  app/api/                # markets, series, stats, episodes, pace, backtest, settings, health
  app/sources/            # yahoo, stooq, coingecko, fred, bundled, base adapter
  app/ingest/             # registry, refresh, validate, store
  app/analysis/           # adjust, episodes, metrics, pace, backtest, correlation
  app/db.py  app/config.py  app/schemas.py
  app/data/registry.yaml
  app/data/reference/     # cpi_us_monthly.csv, offline demo dataset
  tests/                  # unit + API tests, fixture-based, no network
frontend/
  package.json
  src/                    # pages, components, charts, api client, glossary content
  tests/                  # vitest component tests
  e2e/                    # Playwright smoke test
data/                     # gitignored sqlite database
```

## Phases

### 1. Skeleton, checks and run pipeline
Backend and frontend scaffolds, one documented command that builds and serves both, `.agent/checks.json` with `typecheck` / `lint` / `test` tiers wired to real commands, an empty app shell in the browser, and a README stub. Ends when a clean checkout runs the shell and all three tiers pass.

### 2. Data ingestion, registry and quality
Source adapters (Yahoo, Stooq, CoinGecko, FRED-if-keyed, bundled) behind one interface; the ≥20-market registry with each symbol fetched and verified; SQLite store with idempotent upsert; validation and per-series health records; incremental refresh with progress and per-series failure tolerance; bundled CPI and offline demo dataset with fixtures. Ends when the registry loads end to end keyless, offline mode works with the network disabled, and adapter tests run against fixtures.

### 3. Analysis core
Inflation adjustment, USD conversion, rebasing, moving averages; the statistics block; drawdown/crash episodes under both definitions; peaks/troughs; rolling returns and volatility; correlations. Pure functions, unit-tested against hand-built series with known answers. Ends when every analysis behaviour in this document has a passing test.

### 4. Pace rules and backtests
Buy pace and sell urgency engines with their named inputs, threshold persistence and reset-to-default, the "why" breakdown payload, and both backtest modes with assumptions and the in-sample label. Ends when boundary cases for each pace level are tested and both backtests reproduce hand-checked results.

### 5. API layer and settings
FastAPI routes exposing markets, series, stats, episodes, pace, backtests, health and settings; masked key management with add/test/remove; refresh trigger with progress; startup staleness check. Ends when contract tests cover every route and no endpoint or log line can return a key.

### 6. Frontend shell, design system and chart component
Layout, left rail, tab structure, the shared chart component with the full control bar, the explanation popover system and glossary content model, number/date formatting, and the visual identity. Ends when the chart control bar drives a real series with every control working.

### 7. Per-market screens
Overview, Peaks & crashes, Statistics, Backtest and Data & quality tabs wired to the API, including episode rows that zoom the chart and settings that visibly change the numbers. Ends when all five tabs are complete for every curated market.

### 8. Compare, settings, add-market and glossary
Compare view with overlay, correlation table and crash timeline; the settings screen; the add-a-market flow with validation and flagging; the glossary page linked from every explanation. Ends when a market can be added through the UI and appears with correct health reporting.

### 9. Hardening, end-to-end verification and docs
Playwright smoke test (load → pick market → change window → chart updates), offline verification pass, refresh-failure handling, performance check on full histories, and completion of `README.md` and `DATA.md`. Ends with a written pass over every item in "Definition of done" below.

### 10. Caveat Resolution

The caveats marked in the Definition of Done

## Verification and definition of done

This repo declares **no check tiers**, so `.agent/checks.json` is created in Phase 1 with at least `typecheck`, `lint` and `test` tiers, each a single documented command. Tests must run **without network access**, against committed fixtures.

Done means all of the following are true and demonstrable:

1. From a clean checkout, the documented setup and run commands bring the app up on `localhost` with **keyless sources only**.
2. The registry contains **≥20 curated markets**; each either loads with substantial history or is explicitly flagged with the reason in the health panel. No silent gaps.
3. **Offline mode** runs every screen from bundled fixtures with the network disabled.
4. Per market, the chart honours every control listed above, and changing any control visibly changes the accompanying statistics.
5. The Peaks & crashes table lists episodes with depth, peak/trough/recovery dates, both durations and recovery status, under **both** crash definitions, and rows zoom the chart.
6. Each market shows a buy-pace and sell-urgency reading with a complete "why" breakdown; thresholds are editable, persist across restart, and reset to defaults.
7. Both backtest modes produce paired equity curves and the comparison table, with assumptions and the in-sample label printed alongside.
8. Settings manages keys end to end with masked display; no endpoint or log line ever returns a key.
9. Every statistic has an inline explanation and the glossary covers them all; a first-time reader can understand an *Overview* screen unaided.
10. Refresh is incremental with visible per-series progress, a freshness indicator, staleness beyond one day surfaced, and failures flagged rather than swallowed.
11. All test tiers pass: analysis math against hand-built series with known answers (drawdown/peak/recovery, real vs nominal, rebasing, both backtests, pace-rule boundary cases), source adapters against fixtures, API contract tests, frontend component tests, one Playwright smoke test.
12. `README.md` and `DATA.md` exist and are accurate, including how to add a market and the known limitations of free data (delays, revisions, adjustment changes, short ETF histories).
