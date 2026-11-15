# Data: sources, provenance, licensing, limitations, and adding a market

This is a reference document, not a log. It says where the numbers on screen come from, what each
source is actually allowed to provide here, how the app records the origin of what it stores, what
free data cannot do, and the two ways to add a market. Every claim below is checkable against a
file in this repository; the last section is a map to those files.

It is deliberately **not** a second `README.md`. Commands, setup, the API table and what each screen
does live in [`README.md`](README.md); where this document needs a command it names it and stops.

## What this document is

Three rules kept the content honest, and they are worth stating because they constrain what you
should expect to find here:

- **A number without a source is a rumour.** Every count, threshold and date in this file names the
  file it came from, so a reader can re-check it instead of trusting it.
- **Nothing here describes something that does not exist yet.** Where a capability is absent, that
  is written down as a known gap rather than described as if it worked.
- **The bundle's own numbers move.** Row counts and per-series date ranges change whenever the
  reference data is rebuilt, so they live in one table attributed to the manifest rather than being
  scattered through prose.

## The sources

Five adapters exist — `app/sources/` — and one constructor, `build_sources`, builds all of them
(`backend/app/sources/__init__.py`). `SOURCE_NAMES` there is the closed vocabulary the registry
validator checks every `symbols` key and every `priority` entry against, so a new adapter becomes
usable in the registry by existing rather than by someone editing a second list.

| Source | Endpoint | Key |
| --- | --- | --- |
| `yahoo` | `GET query1.finance.yahoo.com/v8/finance/chart/<symbol>`, with `period1`/`period2`/`interval=1d` | No |
| `stooq` | `GET stooq.com/q/d/l/?s=<symbol>&i=d` | No |
| `coingecko` | `GET api.coingecko.com/api/v3/coins/<id>/market_chart` (`/range` with `interval=daily`) | No |
| `fred` | Keyless `GET fred.stlouisfed.org/graph/fredgraph.csv?id=<series>`; keyed `GET api.stlouisfed.org/fred/series/observations` | Optional |
| `bundled` | The committed files under `backend/app/data/reference/`, hash-checked on every read | No |

| Source | What it can provide **here** | What it cannot | In a registry `priority`? |
| --- | --- | --- | --- |
| `yahoo` | Daily `close` and `adjclose` for any symbol it carries, back to the instrument's first print; incremental ranges | Cannot be relied on to stay unthrottled — a missing browser `User-Agent` earns `429`, so requests are paced at 2 s per host | **Yes — all 21 entries, first** |
| `stooq` | Nothing today. The adapter parses `Date,Open,High,Low,Close,Volume` and is fixture-tested | Every path tried answered `200` with a 796-byte HTML page running a SHA-256 proof-of-work. The adapter reports `SourceUnavailable` and the loop falls through; solving the wall is not implemented | **No — no entry lists it** |
| `coingecko` | At most 365 days of daily prices on the keyless tier, marked `truncated=True` when clamped | Longer history: `days=366` or an older `from` answers `401` with `error_code 10012`. It cannot provide a decade of a coin | **No — no entry lists it** |
| `fred` | Monthly CPI and three daily FX pairs — it is the source of `cpi_us_monthly.csv` and the three files under `reference/fx/`. The keyless CSV path is the default; a key adds the JSON API and its revisions | Nothing on its own: **no registry entry lists `fred` in a priority**, so storing a key changes no refresh for a curated market. `/api/settings` reports that honestly as `used_by: []` | **No — no entry lists it** |
| `bundled` | The 21 curated series plus `cpi_us`, with no network at all — what offline mode resolves through | Anything it has never been given: it resolves a series by `spec.id` against the manifest, so a ticker the bundle has not seen cannot load offline | **Yes — all 21 entries, second** |

Five things follow from that table, each worth saying out loud because each is a place this document
could lie:

1. **`KEYED_SOURCE_NAMES` is `{"fred"}`** (`app/sources/__init__.py`) — FRED is the only adapter that
   accepts a key. It is *not* "keyed only": `FredSource` takes `api_key=None` and uses the keyless
   `fredgraph.csv` path by default, which is how the committed CPI and FX files were built.
2. **Only `yahoo` and `bundled` are reachable from the curated registry.** All 21 entries carry
   `priority: [yahoo, bundled]`. The other three adapters are reachable by a registry edit or a form
   submission, not by anything the committed file says today.
3. **Stooq is walled, deliberately.** `registry.yaml`'s own header records it as trap 1: no Stooq
   symbols are listed, because a guessed symbol cannot fail safe. The adapter gains entries only once
   someone can confirm a symbol against a real CSV.
4. **CoinGecko's 365-day cap is why `truncated_source` exists**, and no curated entry can currently
   reach it. Bitcoin and Ethereum resolve through Yahoo, which carries both back to their first
   print. `truncated_source` is the adapter's behaviour, not a fact about the curated set.
5. **A stored FRED key unlocks nothing today** for the 21 curated markets. That is a recorded
   property of the registry, not a bug being hidden — `GET /api/settings` answers `used_by: []`.

### The committed bundle

Two manifests, both read by the same `BundledSource` reader with the same SHA-256 verification, and
deliberately kept separate. `reference/manifest.json` covers the registry series, and its key set is
pinned by `backend/tests/test_offline_mode.py` — which is why the FX files are not in it.
`reference/fx/manifest.json` names the three FX files, read by `app/analysis/reference.py` through
`BundledSource(root=…/reference/fx)`.

| Manifest | Generated | Keys | Source |
| --- | --- | --- | --- |
| `backend/app/data/reference/manifest.json` | `2026-11-11T08:48:21Z` | 22 — the 21 registry ids plus `cpi_us` | `yahoo` for the 21, `fred` for `cpi_us` |
| `backend/app/data/reference/fx/manifest.json` | `2026-11-11T23:12:03Z` | 3 — `eurusd`, `gbpusd`, `jpyusd` | `fred` for all three |

Each entry records `file`, `sha256`, `rows`, `first_date`, `last_date`, `source` and `fetched_at`.

## Provenance

Provenance is recorded in four places, and each answers a different question.

### `registry.yaml` — what the app tracks

`backend/app/data/registry.yaml` is the source of truth for *what* is tracked, and
`app/ingest/registry.py` is its only reader. **A market is an edit to that file, not a change to
code.** The file carries `version: 1` and `updated: 2026-11-11`, and 21 entries:

| Asset class | Entries |
| --- | --- |
| `equity` (9) | `sp500`, `nasdaq_composite`, `russell_2000`, `ftse_100`, `dax`, `nikkei_225`, `euro_stoxx_50`, `msci_world`, `emerging_markets` |
| `bond` (3) | `treasuries_long`, `bonds_aggregate`, `tips` |
| `commodity` (4) | `gold`, `silver`, `crude_wti`, `commodities_broad` |
| `real_asset` (1) | `reits` |
| `currency` (1) | `dollar_index` |
| `crypto` (2) | `bitcoin`, `ethereum` |
| `rate` (1) | `tnx` — context, not a market |

### The bundle manifest — where each stored file came from

Per file: `sha256`, `rows`, `first_date`, `last_date`, `source` and `fetched_at`. The hash is checked
on every read, and a mismatch is a corruption error rather than an "unavailable" one, because there
is nothing to fall through to when the network is off.

**`fetched_at` is the manifest's capture time, not the moment of reading.** A series ingested offline
therefore reports when the data was really collected — the whole reason the field is copied out of
the manifest instead of being stamped with the current clock.

### `series_health` and `series_flag` — the per-series record

For every series that has ever landed there is one `series_health` row: `source`, `rows`,
`first_date`, `last_date`, `gap_count`, `worst_gap_days`, `basis`, `currency`, `last_run_id`,
`last_refresh_at`, `last_refresh_status` — plus its flag set in `series_flag`. The vocabulary is
closed in `app/ingest/health.py` (`FLAGS`, 13 strings) and a flag outside it raises rather than being
written, so a typo cannot invent a flag no renderer knows.

`last_refresh_at` means **last *successful* refresh**. A failed attempt deliberately leaves it alone
— see `unverified` under limitations for why that is load-bearing.

### `user_series` — a market a person added

A curated entry stores only six fields: `series` has columns for id, name, asset_class, measure,
currency and basis_hint. Its `symbols`, `priority`, `min_years` and `note` stay in the YAML.

A user-added market is the exception. `user_series` (schema version 4) keeps all of it — id, name,
asset_class, measure, currency, `basis_hint`, `symbols` and `priority` as JSON text, `min_years`,
note and `created_at` — because that row is the only copy of what the person submitted. The
`user_series` row is written first and the `series` parent second, so the only possible half-failure
is a market that reads as "never landed", which the app already renders honestly.

## Licensing, plainly

- **These are free third-party endpoints used by a local, single-user tool.** Yahoo Finance, Stooq,
  CoinGecko and FRED are queried directly from your machine. There is no proxy, no service, and no
  redistribution to a third party.
- **The repository does commit third-party data.** The bundle under `backend/app/data/reference/` is
  Yahoo and FRED data redistributed inside this repository so that offline mode works on a clean
  checkout. Each file's originating source is recorded in the manifest, and the two CSV families
  carry it in the file itself: `cpi_us_monthly.csv` and each FX file open with a three-line `#`
  header naming the FRED series id, the source URL and the retrieval timestamp, which
  `BundledSource` skips as a leading comment block.
- **No licence is declared for this repository.** There is no `LICENSE` file at the root,
  `backend/pyproject.toml` carries no `license` field, and `frontend/package.json` carries no
  `license` field either — only `"private": true`, which is a packaging flag and not a grant of any
  right. That is a statement of fact, not a claim of permissiveness.
- **No provider's terms of service were reviewed to write this document.** Nothing here should be
  read as saying a provider permits a particular use. If you intend to run this at any scale, behind
  a shared service, or to redistribute the stored data, read each provider's terms first. This
  document cannot do that for you.
- **The client is polite by construction**, and that is all it claims. Requests to the same host are
  paced (`HOST_MIN_INTERVAL_S` puts Yahoo at 2 s; others use `SOURCE_MIN_INTERVAL_S`, default 1 s),
  at most `MAX_ATTEMPTS` (3) attempts are made, backoff starts at 1 s and doubles to a 30 s cap,
  `Retry-After` is honoured up to a 60 s cap (`RETRY_AFTER_CAP_S`), the timeout is 20 s, and every
  request carries a browser `User-Agent` with a project token appended so the traffic stays
  identifiable. All of those constants are in `backend/app/sources/http.py`.

## Limitations of free data

Each subsection names the mechanism and **the flag that carries it**, because a limitation with no
flag named is a rumour. The full closed vocabulary is `FLAGS` in `backend/app/ingest/health.py`.

### Publication delays → `stale`

Sources publish after the fact: an exchange closes and the bar appears later, and CPI is released
weeks after the month it describes. `app/ingest/validate.py` therefore measures staleness against an
injected `today` with a tolerance rather than against an exact last date.

| Cadence | Threshold | Constant |
| --- | --- | --- |
| Daily | 2 business days | `DEFAULT_STALE_BUSINESS_DAYS` (= `config.DEFAULT_GAP_TOLERANCE_DAYS`) |
| Monthly | 2 months | `DEFAULT_STALE_MONTHS` |

Two business days is enough slack that a foreign-exchange holiday or a source lagging one session is
not a false alarm. A monthly series is only stale after it has missed two months, because CPI is
routinely two months behind the calendar.

### Holiday and session gaps → `long_gap`

A long weekend is not a gap, and an absent month of CPI is publication lag rather than a hole, so the
gap rule has its own numbers: more than 5 consecutive skipped sessions for a daily series
(`DEFAULT_GAP_ALERT_BUSINESS_DAYS`), or more than 1 absent month for a monthly one
(`DEFAULT_GAP_ALERT_MONTHS`). Reusing the two-day staleness tolerance here would fire on every long
weekend.

`worst_gap_days` is measured in **calendar** days while the flag is decided in **skipped sessions**,
which is why a monthly series can report `worst_gap_days = 21` with `gap_count = 2` and no flag.

### Single-day jumps → `extreme_move`

A close-to-close change strictly beyond 25% (`DEFAULT_EXTREME_MOVE_PCT`, `config.EXTREME_MOVE_PCT`)
earns the flag. **It fires for real market events as well as for corruption** — 1987, a crypto crash
— and a flag is an honest label, not an error. Override with `EXTREME_MOVE_PCT`.

### Indices, where `adjclose == close` → `price_only`

For an index, Yahoo returns an `adjclose` array identical to `close`. The key's *presence* therefore
says nothing about the basis, so `resolve_basis` compares the two columns and only an actual
difference means dividends were applied. A price series with a computed `price` basis earns
`price_only` — the honest label for an index, which carries no dividends to adjust for.

`basis_hint` in the registry is a statement of intent, not this flag: 13 of the 21 entries carry
`basis_hint: price`, 7 carry `total_return` and 1 (`tnx`) carries null. `verify` prints any
disagreement between the hint and the computed basis rather than believing either side.

### Short histories → `short_history`

`min_years` is per entry and is **required for every asset class except `crypto`**
(`CLASSES_WITHOUT_MIN_YEARS`). `short_history` fires when the stored span is under it, measured at
365.25 days per year.

The entries with the least headroom on the committed bundle, with each inception date from
`reference/manifest.json`:

| Series | First bar | Span | `min_years` |
| --- | --- | --- | --- |
| `ethereum` | 2017-11-09 | ~9.0 y | 8 |
| `bitcoin` | 2014-09-17 | ~12.2 y | 10 |
| `msci_world` | 2012-01-12 | ~14.8 y | 12 |
| `euro_stoxx_50` | 2007-03-30 | ~19.6 y | 15 |
| `commodities_broad` | 2006-02-06 | ~20.8 y | 15 |

**None of the 21 curated series is under its own threshold at the bundle's dates**, so
`short_history` fires on no curated market today. `min_years` is a flag, not a refusal: a short
series lands, and this is what says so. The two crypto entries carry deliberately lower thresholds
because a coin's full history is short, and a blanket 15 would flag a series that is complete for
what it is.

### CoinGecko's cap → `truncated_source`

The keyless window is 365 days (`KEYLESS_WINDOW_DAYS`). The request is clamped *before* it is sent
and the result is marked `truncated=True`, so a short series is never passed off as a long one.
`build_health` turns that into the flag. **No curated entry can reach it today** — see the sources
table — so this is the adapter's behaviour and the flag that would carry it.

### Revisions → `adjustment_changed`

A new dividend rewrites every historical `adj_close`. Appending since the last stored date would
leave a discontinuity at the seam, so an incremental fetch re-fetches a **10-day** overlap
(`OVERLAP_DAYS`, calendar days) and compares it date by date against what is stored. A relative
difference beyond **1e-6** (`ADJUSTMENT_TOLERANCE` — far below any real dividend's effect, far above
float noise on a `REAL` column) sets `adjustment_changed` and re-fetches the full history in the same
run.

When the backfill itself fails, the incremental answer is still stored, with `adjustment_changed` set
and the failure named in that series' message for the run. The newest bars are real, and the flag is
precisely the warning that the older history's basis is in doubt.

### `^TNX` is a yield ×10, and FRED's `DGS10` is never mixed with it

Yahoo quotes `^TNX` in tenths of a percent — `48.8` where the yield is `4.88%`. Keyless FRED's
`DGS10` quotes the same yield in percent — `4.88`. Mixing them would make the stored number depend on
which source answered, so `tnx` has exactly one symbol and no FRED fallback (`registry.yaml` trap 2).

`tnx` is `measure: yield`, carries `basis_hint: null`, and earns `yield_series` — never `price_only`,
because "the adjusted column carries no dividends" is vacuous on something that is not a price. The
analysis layer refuses it by design: storing `48.8` as a price would report a 4,880% gain.

### Nothing answered → `unverified` and `all_sources_failed`

When every source in a series' priority refuses, `_report_failure` in `app/ingest/refresh.py` records
it without fabricating a health row (`series_health.source` is `NOT NULL`, and there is no source to
name):

- **A series that has never landed** gets the two flags `unverified` and `all_sources_failed`, and no
  `series_health` row. It stays visible in the rail as a row with `health: null`.
- **A series that has landed** keeps its measured rows and its `last_refresh_at`, gains
  `all_sources_failed` and is marked `failed`. Keeping the old `last_refresh_at` is what lets the TTL
  retry it: the TTL only skips a series whose last attempt *succeeded*, so advancing the timestamp on
  a failure would suppress exactly the retry the status exists to allow.

The message names each attempt that did not answer, e.g.
`yahoo: unavailable (GET …: HTTP 429 after 3 attempts)`.

### Two smaller honesty notes

- `non_positive_price` is reachable only from data that did not pass through an adapter: `Point`
  rejects a non-positive value and every adapter builds `Point`s, so this rule describes stored
  history rather than re-policing the sources.
- A fetched bar whose `close` is null is skipped, never zero-filled. A zero would fabricate a −100%
  move in every downstream percentage change.

## Known gaps

Each of these is a real limitation of the app as it stands, listed so nobody has to discover them.

- **No delete for a user-added market.** The only `DELETE` route is
  `DELETE /api/settings/keys/{provider}`. A market added through the form cannot be removed short of
  a database edit.
- **No symbol search.** A ticker is pasted into the form. There is no search endpoint among the 23
  declared routes, so you need to know the symbol already.
- **`min_years` is a flag, not a refusal.** A short series lands and is labelled; it is not blocked.
- **`tnx` refuses analysis, and that is correct.** It is context — the risk-free rate the rest of the
  book is priced against — not a market. The analysis routes answer `409` for it (`NotAnalysable`'s
  app-wide handler in `backend/app/main.py`), and `/api/markets` catches the same exception to leave
  that row's pace badge `null` rather than failing the whole list.
- **The bundle is a snapshot.** A ticker it has never seen cannot load offline: `BundledSource`
  resolves by id against the manifest, and the manifest covers the 21 curated series plus `cpi_us`.
- **The CLI does not see markets added through the form.** All three CLI commands (`refresh`,
  `health`, `verify`) call `load_registry(registry_path)` with no database connection, while the app
  calls `load_registry(conn=…)`. So `make ingest` and `make health` cover the **21 curated entries
  only**. A form-added market is fetched by the app's own refresh runner, and `make health` will not
  list it.
- **A curated edit has no bundle entry.** Adding a slug to `registry.yaml` leaves
  `reference/manifest.json` without it, so an offline run reports that series flagged (`unverified` +
  `all_sources_failed`) rather than crashing. Rebuilding the bundle is a separate step.
- **The startup refresh is inert in `make run`.** `create_app` takes `refresh_on_startup`, which
  defaults to `False`, and `make run` starts `uvicorn app.main:app`, so the keyword is never passed.
  There is no environment variable for it. Today the automatic background refresh runs only if you
  build the app yourself with `create_app(refresh_on_startup=True)`; what `make run` gives you is the
  freshness surface in the header (`GET /api/health`'s `as_of`, `stale` and `refresh_in_progress`)
  plus the explicit refresh route and `make ingest`.

## How to add a market

Two routes. They are not equivalent: one edits the committed registry and needs a bundle rebuild for
offline use, the other stores a row in the local database and is fetched by the running app.

### Route A — a registry edit (curated, committed, offline-capable)

Add an entry to `backend/app/data/registry.yaml` under `series:`, then fetch just it:

```sh
make ingest INGEST_FLAGS="--only <slug>"
```

`--full` re-fetches the whole history instead of appending since the stored last date; `make
ingest-full` does that for every series.

**The fields.** `REQUIRED_KEYS` and `OPTIONAL_KEYS` in `app/ingest/registry.py` are the authority:

| Key | Required | Rule |
| --- | --- | --- |
| `id` | yes | Lowercase snake_case matching `ID_PATTERN` (`^[a-z][a-z0-9_]*$`). It is the `series` primary key and later a URL path, so a space or a capital would leak into all of them. |
| `name` | yes | Human-readable name. |
| `asset_class` | yes | One of `equity`, `bond`, `commodity`, `real_asset`, `currency`, `crypto`, `rate`. |
| `measure` | yes | `price` or `yield`. A yield is not a price. |
| `currency` | yes | ISO code the prices are denominated in. |
| `symbols` | yes | Source name → that source's symbol. Keys are checked against `SOURCE_NAMES`. |
| `priority` | yes | Source names in the order a fetch should try them. |
| `note` | yes | One line on why this is a reliable long-term market. **It must be longer than the name** — a note that only repeats the name is refused. |
| `basis_hint` | no | `price`, `total_return`, or null for "no claim". A hint, not a fact. |
| `min_years` | all but `crypto` | Integer ≥ 1. Required for every class except `crypto`, which may omit it. |

**The rules `registry.py` enforces**, all collected into one `RegistryError` listing every problem
rather than one per fix-and-rerun cycle:

- Every `symbols` key and every `priority` entry must be a known adapter name.
- **Every source in `priority` except `bundled` needs a symbol in `symbols`.** `bundled` is the one
  entry allowed to name no symbol (`SYMBOL_FREE_SOURCES`), because it resolves a series by `id` and
  the manifest.
- `min_years` is required unless the class is `crypto` (`CLASSES_WITHOUT_MIN_YEARS`), must be an
  integer, and must be at least 1. A quoted `"15"` is a string and is refused.
- **A `measure: yield` entry must leave `basis_hint` empty.** Claiming a price basis for a yield makes
  "yields are untouched by dividends" a lie the rest of the pipeline would act on.
- Ids must be unique across the file **and** against every stored `user_series` row.
- The file's `version` must equal what the build understands (`1`), and unknown top-level keys are
  refused rather than silently ignored.

**The honest consequence:** a new curated slug has no entry in `reference/manifest.json`, so an
offline run (`make offline-ingest`, `OFFLINE=1`) reports it flagged rather than crashing. Online it
fetches normally from Yahoo. If the market must work offline, the bundle needs rebuilding, which is a
separate step and moves the manifest's `generated_at` and its pinned key set.

### Route B — the UI form (local, immediate, no commit)

The "Add a market" panel (`frontend/src/screens/AddMarketPanel.tsx`) posts to `POST /api/markets`. Its
seven fields are:

| Field | Wire key | Notes |
| --- | --- | --- |
| Ticker | `symbols.yahoo` | The one source that needs a symbol. `DEFAULT_SYMBOL_SOURCE` is `yahoo`. |
| Id (slug) | `id` | Derived from the ticker until you type in it; the caption states the pattern. |
| Name | `name` | |
| Asset class | `asset_class` | The seven classes above. |
| Currency | `currency` | Blank rather than guessed — a fabricated `USD` on a Tokyo listing is the kind of default a person accepts without reading. |
| Basis (optional) | `basis_hint` | `price`, `total_return`, or "No basis claimed". |
| Why this market | `note` | Required; the same "longer than the name" rule applies. |

`measure` and `min_years` are deliberately **omitted** from the body so the server's defaults apply:
`measure: price` and `min_years: 15`. Sending an explicit `null` for `min_years` is a different
submission and is the one way to reach the "non-crypto entry without `min_years`" refusal. `priority`
defaults to `["yahoo", "bundled"]`, the same as every curated entry.

**The pipeline, in order** (`backend/app/api/markets.py`):

1. **The duplicate slug is refused first**, with `409` naming it. The check reads the merged registry,
   so it covers a curated id and a previously added one in one comparison.
2. **A live refresh is refused** with `409` in `POST /api/refresh`'s own words, before anything is
   written.
3. **The entry is validated by `entry_problems`** — the registry's own validator, not a copy — and
   every problem is answered at once as a `422` whose `detail` is a list. A person fixing one field
   does not lose the other six.
4. **Nothing is written until every check has passed.** Then `user_series` is written, then the
   `series` parent, and the app's registry is reloaded so the new market appears in the rail, the
   compare picker and every `{id}` route at once.
5. **The fetch is handed to the refresh runner** as `only=<slug>`, and the `run_id` comes back with
   the row. The `201` does not wait: `health` is `null` because nothing has been fetched yet, and the
   panel polls `GET /api/refresh/{run_id}` until the run closes.

**The four refusals it can answer with**, all decided before anything is written:

| Status | When |
| --- | --- |
| `409` | The slug is already taken — by a curated entry or a previously added one. The message names it. |
| `409` | A refresh is already running. The same sentence `POST /api/refresh` gives, naming the running run's id. |
| `409` | There is no database, or one that predates schema version 4 (no `user_series` table). The message says to run `make ingest` first. |
| `422` | The registry's validators refused the entry — one sentence per problem, each with a `loc` so the panel can put it beside its field. |

And one thing that is deliberately **not** a refusal: a ticker no source can answer for is still
stored. The add succeeds, the fetch fails, and the row lands flagged `unverified` +
`all_sources_failed` once the run closes — visible on the rail's dot, where the person can see it. A
failed fetch is not a failed add.

## Where the facts live

Every sentence above can be re-checked here. If one of them drifts, this is the list of files that
moved.

| Question | File |
| --- | --- |
| What markets are tracked, with what priority and thresholds? | `backend/app/data/registry.yaml` (its header lists the five traps) |
| What does the registry validator refuse? | `backend/app/ingest/registry.py` — `ID_PATTERN`, `ASSET_CLASSES`, `MEASURES`, `BASES`, `REQUIRED_KEYS`, `SYMBOL_FREE_SOURCES`, `CLASSES_WITHOUT_MIN_YEARS`, `entry_problems` |
| Where did each committed file come from? | `backend/app/data/reference/manifest.json`, `backend/app/data/reference/fx/manifest.json` |
| Which flags exist, and what decides each? | `backend/app/ingest/health.py` (`FLAGS`, `basis_flags`), `backend/app/ingest/validate.py` (the six that need bars) |
| How does a fetch pick a source, and what happens when one fails? | `backend/app/ingest/refresh.py` — `walk_priority`, `_report_failure`, `OVERLAP_DAYS`, `ADJUSTMENT_TOLERANCE` |
| What can each source actually do? | `backend/app/sources/` — each adapter's own docstring states its verified behaviours |
| How is the client paced and retried? | `backend/app/sources/http.py` |
| What does the add-market write do? | `backend/app/api/markets.py`, `backend/app/api/schemas.py` (`MarketIn`) |
| What is stored for a user-added market? | The schema version 4 block in `backend/app/db.py`, and `read_user_series` in `backend/app/ingest/store.py` |
| How are CPI and FX used in the analysis? | `backend/app/analysis/reference.py` — `FX_PAIRS` names the three pairs and their directions |
