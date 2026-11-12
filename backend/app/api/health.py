"""Health endpoint: what the process knows about itself and about the data it holds.

One route, and three deliberate choices behind it:

* **``status`` stays first and stays ``"ok"``.** ``tests/test_health.py`` and ``test_static.py``
  both pin that as this endpoint's oldest contract, and everything this route gained — ``as_of``,
  ``stale``, the two counts, ``offline`` and the per-series rows — is additive beside it.
* **It never creates the database it reports on.** ``ingest.cli``'s ``health`` command already made
  this decision for the CLI, for the reason that applies here too: ``db.connect`` creates the file's
  parent directory, so a GET on a bare checkout would write to the worktree, and a report that
  initialised its own empty tables would answer "0 rows" about data that was simply never ingested.
  A missing database — or one without the two tables a health join needs — is therefore an empty
  payload with zero counts, not an error and not a side effect.
* **The series rows are ``ingest.cli.collect_health``'s left join**, unchanged. A registry entry
  that never landed is a row with ``health: null`` rather than an absence, which is the whole point
  of that join and the reason this route does not read ``series_health`` directly.

``stale`` is read from the **stored** ``stale`` flag on each joined row rather than recomputed here.
Ingest already decided it with ``validate.validate_series`` and the configured tolerance, so reading
its verdict costs one indexed query per series and cannot disagree with what ``make health`` prints.
Recomputing would need every observation of every series (180 000 rows, seconds) and would be a
second implementation of a rule the ingest layer owns. The startup check of that rule lives in
:mod:`app.staleness` and is computed once per app start, not per request.

``refresh_in_progress`` is the one field this route reads from a live object rather than from the
database: it is answered by M7's one-run lock, because "a run is happening right now" is a fact
about this process and nothing in SQLite records it truthfully while it is happening.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.deps import get_offline, get_registry
from app.api.refresh import RefreshRunner, get_runner
from app.api.schemas import HealthResponse, SeriesHealthRow
from app.db import connect
from app.ingest.cli import HealthRow, collect_health
from app.ingest.health import FLAG_STALE
from app.ingest.registry import Registry

router = APIRouter(prefix="/api")


@router.get("/health", response_model=HealthResponse)
def health(
    request: Request,
    registry: Annotated[Registry, Depends(get_registry)],
    offline: Annotated[bool, Depends(get_offline)],
    runner: Annotated[RefreshRunner, Depends(get_runner)],
) -> HealthResponse:
    """Report the process' verdict: is it up, how old is the data, and is any of it stale.

    ``refresh_in_progress`` asks the runner rather than a constant: ``runner.active() is not None``
    is exactly "a run this process started is still going", and a startup refresh (M8) and a
    ``POST /api/refresh`` are equally visible to it because both claim the same lock.

    The database is read through :func:`_collect` rather than the ``get_connection`` dependency on
    purpose: that dependency hands out a schema-initialised *in-memory* database when there is no
    file, which is what lets the markets routes answer before the first ingest. Answering this route
    from that same stand-in would be wrong, because it exists to report whether anything is
    ingested — "every series unlanded, as of nothing" is only honest if it is measured against the
    real path, and says so with ``series: []`` when there is nothing there.
    """
    db_path: Path = request.app.state.db_path
    rows = _collect(registry, db_path)
    return _response(rows, offline=offline, refresh_in_progress=runner.active() is not None)


def _response(
    rows: list[HealthRow] | None,
    *,
    offline: bool,
    refresh_in_progress: bool,
) -> HealthResponse:
    """Build the payload, deriving every count from the joined rows.

    The counts are taken off ``HealthRow`` rather than off the response rows because the joined row
    is what carries ``health is None``: that is the definition of "never landed" (the same one
    ``collect_health``'s docstring gives), and it is not the same as ``rows == 0``, which a series
    that landed an empty fetch does not have either — ``series_health.source`` is ``NOT NULL``, so
    "landed with nothing" cannot exist and the two definitions do not collide.

    ``as_of`` is the newest ``last`` across the joined rows, i.e. the newest bar any stored series
    holds, and ``None`` when nothing has landed.
    """
    joined = rows or []
    series = [SeriesHealthRow.from_health_row(row) for row in joined]
    stale_series = sum(1 for row in joined if FLAG_STALE in row.flags)
    return HealthResponse(
        as_of=max((row.last for row in series if row.last is not None), default=None),
        stale=stale_series > 0,
        offline=offline,
        stale_series=stale_series,
        unlanded_series=sum(1 for row in joined if row.health is None),
        refresh_in_progress=refresh_in_progress,
        series=series,
    )


def _collect(registry: Registry, db_path: Path) -> list[HealthRow] | None:
    """Return the joined health rows, or ``None`` when there is no database to read.

    ``None`` is the reportable state — "nothing is ingested yet" — and it is what keeps this route
    free of side effects: the file is only opened when it already exists, is closed in a
    ``finally``, and is probed for its tables before anything is selected from them. A
    ``sqlite3.Error`` from a genuinely broken file is *not* swallowed: a database that cannot be
    read is a fault, while one that was never written is not.
    """
    if not db_path.exists():
        return None
    connection = connect(db_path)
    try:
        if not _has_schema(connection):
            return None
        return collect_health(registry, connection)
    finally:
        connection.close()


def _has_schema(conn: sqlite3.Connection) -> bool:
    """Return whether the database has the two tables ``collect_health`` selects from.

    A mirror of ``app.ingest.cli._has_schema`` (and of ``app.api.deps._has_schema``): the CLI's copy
    is private to that module and relocating it is an ingest edit no milestone in this phase owns,
    so the four-line catalog probe is repeated and all three spellings are pinned by test.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
        ("series_health", "series_flag"),
    ).fetchone()
    return row is not None and int(row["n"]) == 2
