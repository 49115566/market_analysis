"""The markets routes: the rail's list, one market's detail, and the add-market write.

The two reads are built on ``ingest.cli.collect_health``'s left join rather than on a
``series_health`` walk, so a registry entry that never landed is a row with ``health: null`` —
visible, not absent — and the rows arrive in registry order, which is the order the curated file
fixes and the rail reads.

**The pace badge is the one expensive thing here** (plan §2.5 measures 1 831 ms for twenty markets,
R17), and the arithmetic is the analysis layer's own: :func:`~app.analysis.series.build_series`,
:func:`~app.analysis.rules.resolve_thresholds` and :func:`~app.analysis.pace.read_pace` are the same
three functions ``run_analyze`` calls, in the same order, with no statistic re-derived here (plan
D1). Only the "why" breakdown is dropped, because a rail cell has room for a band and a score and
twenty copies of four rule inputs on every load is not a payload a left rail can use; the full
breakdown is ``GET /api/markets/{id}/pace``'s (M4).

A badge that cannot be read degrades to ``None`` and never fails the list — but only for a verdict
about the *data* (:class:`~app.analysis.series.NotAnalysable`, which is what ``tnx``'s
``measure: yield`` earns). A refused *view* is still a 422, because that is a verdict about the
request and answering it with a row of silent nulls would hide the refusal (plan R16, §7.1).

**The write (phase 8 M3) validates, persists, seeds and hands the fetch to the refresh runner**
(plan D4). Five facts about that route are worth stating here rather than discovering:

1. **The validators are the registry's, not a copy.** :func:`~app.ingest.registry.entry_problems` is
   the public form of the function a hand-edited ``registry.yaml`` faces, so a submitted entry is
   refused by the same rules — slug pattern, known source, ``min_years``, the note rule, the
   duplicate id — and every problem is reported at once, as ``except``-style fail-fast would not.
2. **Nothing is written until every check has passed.** The duplicate slug, the live-run claim and
   the entry's own problems are all decided before the first ``INSERT``, so a refused add leaves no
   row behind. That is the same validate-then-persist order the threshold writes take.
3. **Two writes, two transactions, and the order is the mitigation.** ``upsert_user_series`` and
   ``upsert_series`` each open their own ``BEGIN IMMEDIATE`` (``store.transaction``), so they cannot
   nest. Persisting the ``user_series`` row first makes the only possible half-failure the benign
   one: a stored market whose ``series`` parent is missing reads as "never landed" — the state the
   app already renders as a row with ``health: null`` — whereas the reverse order would leave an
   invisible orphan in ``series`` that no registry entry claims.
4. **The fetch is the refresh runner's, not a second walk.** ``start_refresh`` is called as a plain
   function with ``only=<slug>``, so this route inherits the one-run lock and its 409 wording, the
   ``refresh_runs`` schema check and the 503 for an unallocated id. A copied fetch would be a second
   implementation of ``walk_priority`` and of ``_report_failure`` — and ``_report_failure`` is what
   makes an unlandable ticker land *flagged* (``unverified`` + ``all_sources_failed``) rather than
   disappear.
5. **The 201 does not wait for the run.** The row is answered with ``health: null`` because nothing
   has been fetched yet; the caller polls ``GET /api/refresh/{run_id}``. An add while a refresh is
   already running is the 409 ``POST /api/refresh`` gives, in its own words (plan R9).
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.analysis.pace import read_pace
from app.analysis.rules import ResolvedThresholds, resolve_thresholds
from app.analysis.series import NotAnalysable, build_series
from app.analysis.settings import SeriesMeta, SeriesView
from app.api.cache import AnalysisCache, get_cache
from app.api.deps import get_connection, get_offline, get_registry, require_entry
from app.api.refresh import RefreshIn, RefreshRunner, get_runner, start_refresh
from app.api.schemas import (
    MarketAddedOut,
    MarketDetailResponse,
    MarketIn,
    MarketRow,
    MarketsResponse,
    PaceBadge,
    SeriesViewQuery,
)
from app.db import connect
from app.ingest import store
from app.ingest.cli import HealthRow, collect_health
from app.ingest.refresh import utc_now
from app.ingest.registry import (
    Registry,
    RegistryEntry,
    RegistryError,
    entry_problems,
    load_registry,
)

router = APIRouter(prefix="/api")

# The name a submitted entry is described by in a refusal, and the prefix the registry's own
# problem sentences start with. ``"series"`` is what a hand-edited file's entries are called, so a
# submission is refused in the file's own words — and the prefix is what :func:`_field_of` reads.
SUBMITTED_WHERE = "series"

# The ``type`` a refusal carries in the ``detail`` array. Shaped like a pydantic error code
# deliberately: a client that already parses a 422's ``detail`` list for ``type``/``loc``/``msg``
# needs no second parser for this route's answer.
ENTRY_PROBLEM_TYPE = "value_error.entry"


def write_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Yield a connection to a database an added market can actually be persisted into.

    Deliberately *not* :func:`~app.api.deps.get_connection`, whose in-memory fallback is right for a
    read and a lie for a write: a ``POST`` on a bare checkout would answer 201 for a market row that
    vanished with the connection. :func:`~app.api.settings.write_connection` is the same idea for
    the threshold writes; this one is not imported from there because it names thresholds in both of
    its sentences and probes a different table.

    Two states are refused with a 409 that names the fix:

    * the file does not exist — nothing has been ingested, so there is nowhere to write;
    * the file exists but lacks ``user_series`` or ``series`` — a database from before schema
      version 4, which ``make ingest`` migrates.

    A file that exists and cannot be *opened* is not caught: a corrupt database is a fault and
    should read as one — the distinction :func:`~app.api.deps._open` draws. Nothing here calls
    ``init_db`` either, so "an API request never creates or migrates a schema" stays true and the
    CLI's write path owns migration.
    """
    db_path: Path = request.app.state.db_path
    if not db_path.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                f"there is no database at {db_path}, so there is nowhere to store a market; "
                "run `make ingest` first"
            ),
        )
    connection = connect(db_path)
    try:
        if not store.has_user_series_table(connection) or not _has_series_table(connection):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"the database at {db_path} has no user_series table (it predates stored "
                    "markets); run `make ingest` first"
                ),
            )
        yield connection
    finally:
        connection.close()


def _has_series_table(conn: sqlite3.Connection) -> bool:
    """Return whether this database has the ``series`` parent row an observation hangs from."""
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name = ?",
        ("series",),
    ).fetchone()
    return row is not None and int(row["n"]) == 1


@router.get("/markets", response_model=MarketsResponse)
def list_markets(
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    view: Annotated[SeriesViewQuery, Query()],
) -> MarketsResponse:
    """Every registry entry in registry order, with its stored health and its pace badge.

    The view only reaches the badges: how a series is *displayed* does not change what has landed or
    which flags ingest stored, so the two facts that make this route a health report stay
    view-independent. It is a query parameter anyway so a client showing the rail under non-default
    settings gets badges measured under those settings, and so a refused view is refused here by the
    same rules as everywhere else.
    """
    resolved = view.to_view()
    rows = collect_health(registry, conn)
    return MarketsResponse(
        markets=[
            MarketRow.from_entry(entry, row=row, badge=_badge(entry, conn, row=row, view=resolved))
            for entry, row in zip(registry.entries, rows, strict=True)
        ]
    )


@router.get("/markets/{market_id}", response_model=MarketDetailResponse)
def get_market(
    market_id: str,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    view: Annotated[SeriesViewQuery, Query()],
) -> MarketDetailResponse:
    """One market: the rail row plus ``source_span``.

    The unknown slug is refused by :func:`~app.api.deps.require_entry` *before* the join runs, which
    is what turns it into a 404 naming the registry's ids instead of the pipeline's plain
    ``ValueError`` (plan R16).
    """
    entry = require_entry(registry, market_id)
    resolved = view.to_view()
    row = _only_row(registry, conn, market_id)
    built = MarketRow.from_entry(entry, row=row, badge=_badge(entry, conn, row=row, view=resolved))
    return MarketDetailResponse(
        **built.model_dump(),
        source_span=None if row.health is None else _span(row),
    )


@router.post("/markets", status_code=201, response_model=MarketAddedOut)
def add_market(
    body: MarketIn,
    request: Request,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(write_connection)],
    runner: Annotated[RefreshRunner, Depends(get_runner)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    offline: Annotated[bool, Depends(get_offline)],
) -> MarketAddedOut:
    """Add one market: validate it, store it, seed its ``series`` row, then start its fetch.

    The order is the milestone's claim and each step's position is load-bearing:

    1. **The duplicate slug** is refused with a 409 naming it. The check reads the *merged* registry
       the app holds, so it covers a curated id and a previously added one with one comparison —
       and it is decided before anything is written.
    2. **A live run** is refused with the same 409 ``POST /api/refresh`` answers, in its own words,
       also before anything is written. The runner's claim inside
       :func:`~app.api.refresh.start_refresh` is the real lock; this pre-check exists so the common
       case does not persist a market and then discover it cannot fetch it. A refresh that starts in
       between the check and the claim still persists the market and answers 409 — a documented,
       acceptable outcome (plan R9), because the market is real and the next add or manual refresh
       fetches it.
    3. **The entry is validated** by :func:`~app.ingest.registry.entry_problems`, the registry's own
       rules, and *every* problem is answered at once as a 422 whose ``detail`` is a list. A person
       fixing a slug should not have to resubmit to discover the second fault.
    4. **The two writes** happen in the order the module docstring's point 3 explains, then the
       registry is reloaded so ``app.state.registry`` is the merged one — which is what makes the
       new market appear in the rail, the compare picker and every ``{id}`` route at once (plan D3,
       R2). A ``RegistryError`` from some *unrelated* bad stored row leaves the previous registry in
       place rather than emptying the app's market list; the row answered here is built from the
       entry just validated, so it is correct either way.
    5. **The fetch is handed to the runner** as ``only=<slug>``, and its ``run_id``/``status`` ride
       back with the row so the caller can poll. The 201 does not wait for the run: nothing has been
       fetched yet, so ``health`` is ``null``, and a ticker no source can answer for is *flagged*
       (``unverified``, ``all_sources_failed``) once the run closes rather than refused here.
    """
    slug = body.id
    if registry.get(slug) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"the registry already holds a market with id {slug!r}",
        )
    _refuse_live_run(runner)

    entry, problems = entry_problems(
        body.model_dump(),
        where=SUBMITTED_WHERE,
        known=_known_entries(registry),
    )
    if entry is None:
        raise HTTPException(
            status_code=422,
            detail=[_problem(problem) for problem in problems],
        )

    _persist(conn, entry, now=_creation_stamp(request))
    merged = _reload(request, conn, fallback=registry)

    # The row is read back out of the merged registry when the reload succeeded, and synthesised
    # from the entry just validated when it did not: either way this is the market that was written.
    row = (
        _only_row(merged, conn, slug)
        if merged.get(slug) is not None
        else HealthRow(slug=slug, name=entry.name, measure=entry.measure, currency=entry.currency)
    )
    built = MarketRow.from_entry(entry, row=row, badge=None)

    started = start_refresh(
        body=RefreshIn(only=slug),
        request=request,
        registry=merged,
        runner=runner,
        cache=cache,
        offline=offline,
    )
    return MarketAddedOut(market=built, run_id=started.run_id, status=started.status)


def _refuse_live_run(runner: RefreshRunner) -> None:
    """Refuse an add while a refresh holds the lock, in ``start_refresh``'s words.

    The same sentence, because it is the same refusal: the add claims that run for its own
    fetch, and a caller who sees "a refresh is already running as run 7" here and from
    ``POST /api/refresh`` learns one rule rather than two. The wording is reproduced rather than
    shared because ``start_refresh`` raises it inline after failing its own claim; the assertion in
    ``tests/test_api_markets.py`` compares the two answers rather than trusting this copy.
    """
    running = runner.active()
    if running is None:
        return
    detail = (
        "a refresh is already running"
        if running.run_id is None
        else f"a refresh is already running as run {running.run_id}"
    )
    raise HTTPException(status_code=409, detail=detail)


def _known_entries(registry: Registry) -> dict[str, str]:
    """Return every id the app already holds, mapped to where it came from.

    The duplicate rule is the merged registry's: a curated id and a stored one are both taken, and
    naming which of the two collided is what makes the sentence actionable. It is ``registry``
    rather than a second read of both sources, so this cannot disagree with what the rail lists.
    """
    return {entry.id: "the registry" for entry in registry.entries}


def _problem(problem: str) -> dict[str, object]:
    """Render one validator sentence as a ``detail`` entry a client can put beside its field.

    The shape is FastAPI's own — ``type``/``loc``/``msg`` — so the add panel needs no second parser
    for the 422 it already reads: ``loc`` names ``body`` and then the field, exactly as a pydantic
    failure for a body field does. ``type`` is :data:`ENTRY_PROBLEM_TYPE`, which is what tells a
    client this answer came from the registry's rules rather than from pydantic's.

    ``msg`` is the validator's sentence verbatim, which is the whole value of routing the submission
    through the registry: the person reads the same words a hand-edited file would fail with.
    """
    return {
        "type": ENTRY_PROBLEM_TYPE,
        "loc": ["body", _field_of(problem)],
        "msg": problem,
    }


def _field_of(problem: str) -> str:
    """Return the entry field a validator sentence is about, from its own prefix.

    Every sentence ``entry_problems`` emits is shaped ``<where> (<id>).<field>: <reason>`` or
    ``<where> (<id>): <reason>`` — that shape is pinned by ``test_registry.py``'s message cases and
    is therefore a contract rather than an accident. Parsing it is the one fragile step in this
    route, so it has its own function and its own test, including the case where there is no field
    at all:

    * a sentence whose text begins ``<where> (`` and carries ``).<field>:`` names that field;
    * the loop-level sentences (``missing required key(s) […]``, ``unknown key(s) […]``) have no
      single field, so they name the entry — ``"body"`` — and the message itself carries the detail.

    ``"body"`` rather than a second path segment because ``["body"]`` is what a model-level error
    already answers in this app, so a client's ``loc``-to-field mapping has one shape to handle.
    """
    prefix = f"{SUBMITTED_WHERE} ("
    if problem.startswith(prefix):
        closing = problem.find(").", len(prefix))
        if closing != -1:
            start = closing + len(").")
            colon = problem.find(":", start)
            if colon > start:
                return problem[start:colon]
    return "body"


def _persist(conn: sqlite3.Connection, entry: RegistryEntry, *, now: dt.datetime) -> None:
    """Write the stored market and then its ``series`` parent, in that order, and say why.

    ``upsert_user_series`` is the only copy of what the person submitted, and ``upsert_series`` is
    the parent row ``observations`` and ``series_health`` reference — without it the fetch that is
    about to run has nowhere to hang its bars, and its foreign key would refuse the first insert.

    Each call opens its own ``BEGIN IMMEDIATE`` (``store.transaction``), so they cannot be folded
    into one transaction without a store change this milestone does not own. The order is therefore
    the mitigation: the only reachable half-failure is a stored market with no ``series`` row, which
    reads as "never landed" — a row with ``health: null``, which the app already renders — rather
    than an invisible orphan series row that no registry entry claims.
    """
    store.upsert_user_series(
        conn,
        series_id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
        symbols=dict(entry.spec.symbols),
        priority=entry.priority,
        note=entry.note,
        basis_hint=entry.basis_hint,
        min_years=entry.min_years,
        created_at=now,
    )
    store.upsert_series(
        conn,
        series_id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
        basis_hint=entry.basis_hint,
        created_at=now,
    )


def _reload(request: Request, conn: sqlite3.Connection, *, fallback: Registry) -> Registry:
    """Replace ``app.state.registry`` with the merged registry, keeping ``fallback`` if it cannot.

    Plan D3: every listing route iterates ``registry.entries`` and
    :func:`~app.api.deps.get_registry` reads the attribute per request, so replacing it is enough
    for the new market to appear everywhere with no route change — and the frozen :class:`Registry`
    stays frozen.

    Plan R2 is the reason for the ``except``: ``load_registry(conn=...)`` reports a *stored* row it
    cannot validate by raising, and a single bad row (a hand-edited ``user_series`` entry, say) must
    not empty the app's market list. The previous registry stays in place, and the caller answers
    from the entry it just validated, so the add itself still reports correctly.
    """
    try:
        merged = load_registry(conn=conn)
    except (RegistryError, sqlite3.Error):
        return fallback
    request.app.state.registry = merged
    return merged


def _creation_stamp(request: Request) -> dt.datetime:
    """Return the app's clock reading, so a stored ``created_at`` is as deterministic as a run's.

    The same seam ``POST /api/refresh`` uses: ``create_app(now=…)`` pins it, and a plain app falls
    back to the wall clock. It decides the order stored markets are listed in, so a test that cares
    about that order needs to control it.
    """
    clock: Callable[[], dt.datetime] = (
        utc_now if request.app.state.now is None else request.app.state.now
    )
    return clock()


def _only_row(registry: Registry, conn: sqlite3.Connection, series_id: str) -> HealthRow:
    """Return the joined health row for one series.

    The join is ``collect_health``'s, unchanged, and the row is selected out of it by slug rather
    than re-queried: one left join means a landed series and a never-landed one are answered by the
    same code, and a detail route that read ``series_health`` directly would have to spell out what
    a missing row means a second time.
    """
    for entry, row in zip(registry.entries, collect_health(registry, conn), strict=True):
        if entry.id == series_id:
            return row
    # ``require_entry`` already refused an unknown slug, so the loop always finds its row; reaching
    # here would mean the registry changed between the two calls, which nothing can do.
    raise AssertionError(f"collect_health produced no row for {series_id!r}")


def _span(row: HealthRow) -> tuple[dt.date, dt.date] | None:
    """Return the stored span as ``(first, last)``, or ``None`` when either end is missing.

    Both ends come from the health record rather than from a second read of ``observations``:
    ``validate_series`` measured them from the very rows the record stores, so re-scanning the table
    would be the same answer at 24 833 rows' cost per request.
    """
    stored = row.health
    if stored is None or stored.first_date is None or stored.last_date is None:
        return None
    return (stored.first_date, stored.last_date)


def _badge(
    entry: RegistryEntry,
    conn: sqlite3.Connection,
    *,
    row: HealthRow,
    view: SeriesView,
) -> PaceBadge | None:
    """Read one market's buy pace under ``view``, or ``None`` when the series cannot be analysed.

    ``None`` is reserved for :class:`~app.analysis.series.NotAnalysable` — a yield context series,
    or one with too few bars to measure anything — because that is a verdict about the series rather
    than about the request. A :class:`ValueError` from a refused view is deliberately *not* caught:
    it propagates to the app-wide handler and becomes a 422, so a caller who asked for an impossible
    threshold is told so instead of being handed twenty nulls.

    The thresholds are resolved per market because a market may hold its own overrides; the stored
    set is read through the store's v1-safe reader, so a database that predates ``rule_threshold``
    resolves every value to its default rather than raising (plan D9).
    """
    meta = SeriesMeta(
        id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
    )
    try:
        series = build_series(
            meta,
            store.read_observations(conn, entry.id),
            basis=view.basis,
            start=view.start,
            end=view.end,
        )
    except NotAnalysable:
        return None
    stored = store.read_rule_thresholds(conn, entry.id)
    thresholds: ResolvedThresholds = resolve_thresholds(
        stored["global"], stored["market"], series_id=entry.id
    )
    pace = read_pace(series.values, thresholds=thresholds)
    return PaceBadge(band=pace.band, score=pace.score, as_of=pace.as_of)
