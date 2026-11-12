"""The startup staleness check: the ingest's own rule, recomputed once per app start.

One question, asked of every registry series: *how many sessions is this series behind today, and
is that beyond the tolerance?* :func:`staleness_report` answers it as a pure function of a registry,
a connection and two injected facts (``today`` and ``stale_business_days``), and
:func:`staleness_report_at` is the only thing here that opens a file.

Three decisions this module makes, each recorded rather than left implicit:

* **The rule is :func:`app.ingest.validate.business_days_between`, the one the ingest uses.** A
  second implementation would let the startup check and the stored ``stale`` flag disagree about the
  same bars, which is the one thing a staleness report must never do. The join is
  :func:`app.ingest.cli.collect_health`'s — registry entry left-joined to its stored health — so an
  entry that never landed is a row with ``health is None`` rather than an absence, and reading the
  report costs one indexed query per series instead of a scan of every observation.
* **"Never landed" is not stale.** It is a different fact, and the report carries it as its own
  per-series bit and its own count. The consequence is deliberate: an empty database is not stale,
  so a startup refresh does not fire on a bare checkout and the first seed stays an explicit
  ``POST /api/refresh`` or ``make ingest``.
* **The cadence is daily.** ``business_days_between`` is the daily rule; ``validate._is_stale``
  switches to ``months_between`` for a monthly series, and that branch is not reachable through the
  approved signature. No registry entry is monthly — ``cpi_us``, the only monthly series in the
  repository, is a reference bundle rather than a registry entry — so a daily-only report is honest
  today. A monthly entry would need a cadence argument here, and this docstring is where that
  shows up rather than in a wrong number.

``flagged_stale`` is read off the stored flags and sits beside the recomputed ``stale`` on purpose:
the two are computed against different ``today`` values (the ingest's own, and this process'), so a
series that disagrees is a series whose stored verdict is out of date — visible rather than silently
overwritten, because nothing in this module writes.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connect
from app.ingest.cli import HealthRow, collect_health
from app.ingest.health import FLAG_STALE
from app.ingest.registry import Registry
from app.ingest.validate import business_days_between

__all__ = [
    "SeriesStaleness",
    "StalenessReport",
    "staleness_report",
    "staleness_report_at",
]


@dataclass(frozen=True)
class SeriesStaleness:
    """One series' verdict: how old its newest bar is, and whether that is too old.

    ``business_days_behind`` is ``None`` for a series with nothing to measure — unlanded, or
    landed with no dated bar — because ``0`` would read as "current", which is a claim no reader may
    make about data that is not there. ``stale`` is therefore also ``False`` in those two cases.
    """

    slug: str
    name: str
    last: dt.date | None
    business_days_behind: int | None
    stale: bool
    unlanded: bool
    flagged_stale: bool


@dataclass(frozen=True)
class StalenessReport:
    """The whole registry's verdict at one ``today``, with the counts already tallied.

    ``as_of`` is the newest bar any landed series holds — the same definition ``/api/health``
    reports — and ``None`` when nothing has landed. The counts are stored rather than derived per
    access so a caller rendering the report and a caller gating on it cannot disagree.
    """

    today: dt.date
    stale_business_days: int
    series: tuple[SeriesStaleness, ...]
    as_of: dt.date | None
    stale_series: int
    unlanded_series: int

    @property
    def stale(self) -> bool:
        """Return whether any series landed and is behind by more than the tolerance."""
        return self.stale_series > 0

    @property
    def any_unlanded(self) -> bool:
        """Return whether any registry series has never landed."""
        return self.unlanded_series > 0


def staleness_report(
    registry: Registry,
    conn: sqlite3.Connection,
    *,
    today: dt.date,
    stale_business_days: int,
) -> StalenessReport:
    """Measure every registry series' staleness as of ``today``.

    Both the clock and the tolerance are arguments, so the result is a pure function of what is
    stored and what the caller believes about time. A bar dated after ``today`` counts as zero
    sessions behind — ``business_days_between`` returns ``0`` when the end is not after the start —
    so a mismatched clock or a source stamping tomorrow's date is not reported as missing data,
    exactly as ``validate._is_stale`` decides it for the ingest.
    """
    series = tuple(
        _series_staleness(row, today=today, stale_business_days=stale_business_days)
        for row in collect_health(registry, conn)
    )
    return StalenessReport(
        today=today,
        stale_business_days=stale_business_days,
        series=series,
        as_of=max((item.last for item in series if item.last is not None), default=None),
        stale_series=sum(1 for item in series if item.stale),
        unlanded_series=sum(1 for item in series if item.unlanded),
    )


def staleness_report_at(
    registry: Registry,
    db_path: Path,
    *,
    today: dt.date,
    stale_business_days: int,
) -> StalenessReport:
    """Measure the series stored at ``db_path``, never creating the database or its directory.

    The same two-case rule ``/api/health`` follows, and for the same reason: ``db.connect`` creates
    the file's parent directory, so a startup check that opened the default path on a bare checkout
    would write to the worktree. A missing file — or one without the two tables the health join
    reads — is therefore "every registry series is unlanded", which is the honest report and is
    *not* stale.

    A ``sqlite3.Error`` from a genuinely broken file is not swallowed here: the caller decides, and
    ``app.main``'s hook lets the app boot while ``/api/health`` remains the surface that reports it.
    """
    if db_path.exists():
        connection = connect(db_path)
        try:
            if _has_schema(connection):
                return staleness_report(
                    registry,
                    connection,
                    today=today,
                    stale_business_days=stale_business_days,
                )
        finally:
            connection.close()
    return _nothing_landed(registry, today=today, stale_business_days=stale_business_days)


def _series_staleness(
    row: HealthRow,
    *,
    today: dt.date,
    stale_business_days: int,
) -> SeriesStaleness:
    """Apply the one per-series rule: a landed series' newest bar against ``today``.

    A landed series whose health record holds no ``last_date`` is neither stale nor unlanded: it
    landed nothing dated, so there is no age to measure and ``business_days_behind`` says so with
    ``None`` rather than inventing a zero.
    """
    last = None if row.health is None else row.health.last_date
    behind = None if last is None else business_days_between(last, today)
    return SeriesStaleness(
        slug=row.slug,
        name=row.name,
        last=last,
        business_days_behind=behind,
        stale=behind is not None and behind > stale_business_days,
        unlanded=row.health is None,
        flagged_stale=FLAG_STALE in row.flags,
    )


def _nothing_landed(
    registry: Registry,
    *,
    today: dt.date,
    stale_business_days: int,
) -> StalenessReport:
    r"""Report every registry entry as unlanded, without touching a database.

    The rows are built as :class:`~app.ingest.cli.HealthRow`\\ s with ``health=None`` and then run
    through :func:`_series_staleness`, so "unlanded" is decided in exactly one place: this function
    and a landed database cannot disagree about what the word means.
    """
    series = tuple(
        _series_staleness(
            HealthRow(
                slug=entry.id,
                name=entry.name,
                measure=entry.measure,
                currency=entry.currency,
            ),
            today=today,
            stale_business_days=stale_business_days,
        )
        for entry in registry.entries
    )
    return StalenessReport(
        today=today,
        stale_business_days=stale_business_days,
        series=series,
        as_of=None,
        stale_series=0,
        unlanded_series=len(series),
    )


def _has_schema(conn: sqlite3.Connection) -> bool:
    """Return whether the database has the two tables ``collect_health`` selects from.

    A mirror of ``app.ingest.cli._has_schema``, ``app.api.deps._has_schema`` and
    ``app.api.health._has_schema``: each is private to its module and relocating one is an edit no
    milestone in this phase owns. The four-line catalog probe is repeated rather than imported, and
    every spelling is pinned by test.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
        ("series_health", "series_flag"),
    ).fetchone()
    return row is not None and int(row["n"]) == 2
