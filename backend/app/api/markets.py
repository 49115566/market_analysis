"""The markets routes: the rail's list and one market's detail.

Both are built on ``ingest.cli.collect_health``'s left join rather than on a ``series_health`` walk,
so a registry entry that never landed is a row with ``health: null`` — visible, not absent — and the
rows arrive in registry order, which is the order the curated file fixes and the rail reads.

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
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.analysis.pace import read_pace
from app.analysis.rules import ResolvedThresholds, resolve_thresholds
from app.analysis.series import NotAnalysable, build_series
from app.analysis.settings import SeriesMeta, SeriesView
from app.api.deps import get_connection, get_registry, require_entry
from app.api.schemas import (
    MarketDetailResponse,
    MarketRow,
    MarketsResponse,
    PaceBadge,
    SeriesViewQuery,
)
from app.ingest import store
from app.ingest.cli import HealthRow, collect_health
from app.ingest.registry import Registry, RegistryEntry

router = APIRouter(prefix="/api")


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
