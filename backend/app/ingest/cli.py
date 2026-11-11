"""The ingest command line: ``refresh``, ``health`` and ``verify`` (plan §6.3).

Three commands, one per question an operator asks:

* ``verify`` — "was each symbol fetched and verified?" It loads the registry, seeds the
  ``series`` table, fetches every entry through its own source priority and prints one row per
  series, including the ones that failed, which is the whole point of the table. It writes no
  observations: writing bars with no health record is the half-state ``refresh_runs`` exists to
  prevent, and seeding ``series`` is metadata, not data.
* ``refresh`` — "bring the database up to date." The decisions live in
  :mod:`app.ingest.refresh`; this module owns the flags, the wiring (registry, database, HTTP
  client, sources) and the progress printer that turns a :class:`~app.ingest.refresh.RefreshEvent`
  into one line on stdout.
* ``health`` — "what do we actually hold?" A read-only left join of the registry against
  ``series_health`` and ``series_flag``, so a series that never landed still prints a row. It
  opens the database but never initialises it: a table of nothing is not a health report, so a
  database without a schema is a run-level failure naming ``make ingest``.

Two boundaries this module holds:

* **A per-series failure is not a run failure.** Exit is non-zero only when the run itself
  could not proceed: an invalid registry, an unknown ``--only`` slug, or an unusable database.
  §6.3 makes that explicit, and it is what "tolerates per-series failure" means.
* **The source walk is not defined here.** :func:`app.ingest.refresh.walk_priority` owns it and
  is imported back, so ``verify`` and ``refresh`` can never disagree about why a series failed.
  M5's local copy of the flag vocabulary is gone for the same reason: the names are now aliases
  of :mod:`app.ingest.health`'s, which owns the closed set.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from app.config import settings
from app.db import connect, init_db
from app.ingest import store

# Six flag names are re-exported rather than used: ``verify`` no longer decides them itself (it
# delegates to ``health.basis_flags``, now the single definition of each rule), but its report and
# the tests that pin the vocabulary still read them from here. ``__all__`` below is what marks
# them as re-exports, so the relocation cannot silently leave dead imports behind.
from app.ingest.health import (
    FLAG_ALL_SOURCES_FAILED,
    FLAG_PRICE_ONLY,
    FLAG_SHORT_HISTORY,
    FLAG_TRUNCATED_SOURCE,
    FLAG_UNVERIFIED,
    FLAG_YIELD_SERIES,
    basis_flags,
)
from app.ingest.refresh import (
    DEFAULT_MAX_SECONDS,
    EVENT_SERIES_DONE,
    EVENT_SERIES_FAILED,
    EVENT_SERIES_START,
    OUTCOME_OK,
    Attempt,
    RefreshError,
    RefreshEvent,
    RefreshSummary,
    run_refresh,
    walk_priority,
)
from app.ingest.registry import (
    DEFAULT_REGISTRY_PATH,
    Registry,
    RegistryEntry,
    RegistryError,
    load_registry,
    seed_series,
)
from app.ingest.store import SeriesHealth
from app.sources import build_sources
from app.sources.base import Basis, Measure, Source, SourceSeries
from app.sources.bundled import BundledSource
from app.sources.fred import API_KEY_ENV as FRED_API_KEY_ENV
from app.sources.http import HttpClient, build_client

__all__ = [
    "EXIT_OK",
    "EXIT_RUN_FAILED",
    "FLAG_ALL_SOURCES_FAILED",
    "FLAG_PRICE_ONLY",
    "FLAG_SHORT_HISTORY",
    "FLAG_TRUNCATED_SOURCE",
    "FLAG_UNVERIFIED",
    "FLAG_YIELD_SERIES",
    "Attempt",
    "HealthRow",
    "VerifyRow",
    "build_parser",
    "collect_health",
    "format_health_table",
    "format_notes",
    "format_summary",
    "format_table",
    "main",
    "print_progress",
    "render_health_report",
    "render_report",
    "render_summary",
    "run_verify",
    "verify_flags",
]

EXIT_OK = 0
EXIT_RUN_FAILED = 2

# Ground truth for "how many years is this series", close enough for a threshold of whole
# years: 4 439 daily rows of BTC is 11.9 years, not 12.2.
DAYS_PER_YEAR = 365.25

# Missing values in the table. ASCII only, because a box-drawing dash turns into mojibake in
# exactly the terminal someone is using to diagnose a data problem.
MISSING = "-"


@dataclass(frozen=True)
class VerifyRow:
    """One line of the verification table, plus what the table cannot show."""

    slug: str
    measure: str
    currency: str
    threshold: int | None
    source: str | None = None
    rows: int = 0
    first: dt.date | None = None
    last: dt.date | None = None
    years: float | None = None
    basis: str | None = None
    basis_hint: str | None = None
    flags: tuple[str, ...] = ()
    note: str = ""
    attempts: tuple[Attempt, ...] = field(default_factory=tuple)

    @property
    def verified(self) -> bool:
        """Return whether any source produced an answer for this series."""
        return self.source is not None

    def as_dict(self) -> dict[str, object]:
        """Render the row as JSON-serialisable data."""
        return {
            "slug": self.slug,
            "source": self.source,
            "rows": self.rows,
            "first": None if self.first is None else self.first.isoformat(),
            "last": None if self.last is None else self.last.isoformat(),
            "years": self.years,
            "basis": self.basis,
            "basis_hint": self.basis_hint,
            "measure": self.measure,
            "currency": self.currency,
            "threshold_years": self.threshold,
            "flags": list(self.flags),
            "note": self.note,
            "attempts": [attempt.as_dict() for attempt in self.attempts],
        }


def run_verify(
    registry: Registry,
    sources: Mapping[str, Source],
    *,
    min_years: int | None = None,
) -> list[VerifyRow]:
    """Fetch every registry entry through its source priority and return one row each.

    ``sources`` is injected so the structure of ``verify`` can be tested offline against fake
    adapters. ``min_years`` overrides every entry's own threshold when it is given.

    The walk is :func:`app.ingest.refresh.walk_priority` — the same function ``refresh`` uses,
    so the two commands cannot disagree about why a series failed. Nothing is written to the
    database beyond the series table the command already seeded.
    """
    rows: list[VerifyRow] = []
    for entry in registry.entries:
        threshold = entry.min_years if min_years is None else min_years
        series, attempts = walk_priority(entry, sources)
        row = _build_row(entry, series=series, attempts=attempts, threshold=threshold)
        rows.append(row)
    return rows


def render_report(rows: Sequence[VerifyRow], *, as_json: bool, out: TextIO) -> None:
    """Write the table, its notes block and the summary line, or the JSON array."""
    if as_json:
        json.dump([row.as_dict() for row in rows], out, indent=2)
        out.write("\n")
        return
    out.write(format_table(rows))
    notes = format_notes(rows)
    if notes:
        out.write(notes)
    out.write(format_summary(rows))


def format_table(rows: Sequence[VerifyRow]) -> str:
    """Render the fixed-width table, one line per series, columns sized to the data.

    Widths are computed from the rows so a long slug or a ``basis (hint: ...)`` cell does not
    spill; nothing here wraps, because a wrapped table stops being greppable.
    """
    headers = (
        "slug",
        "source",
        "rows",
        "first",
        "last",
        "years",
        "basis",
        "measure",
        "currency",
        "flags",
    )
    cells = [_table_cells(row) for row in rows]
    widths = [
        max(len(header), *(len(cell[index]) for cell in cells)) if cells else len(header)
        for index, header in enumerate(headers)
    ]
    lines = [_render_line(headers, widths)]
    lines.extend(_render_line(cell, widths) for cell in cells)
    return "\n".join(lines) + "\n"


def format_notes(rows: Sequence[VerifyRow]) -> str:
    """Render the per-series reasons after the table, one line each, or nothing.

    Failure messages and adapter riders are free text, so they cannot go in a column: a single
    long message would push the table off the screen and hide the other twenty rows.
    """
    lines: list[str] = []
    for row in rows:
        reasons = [row.note] if row.note else []
        reasons.extend(
            f"{attempt.source}: {attempt.error}"
            for attempt in row.attempts
            if attempt.error and attempt.outcome != OUTCOME_OK
        )
        if not reasons:
            continue
        lines.append(f"  {row.slug}: {'; '.join(reasons)}")
    if not lines:
        return ""
    return "notes:\n" + "\n".join(lines) + "\n"


def format_summary(rows: Sequence[VerifyRow]) -> str:
    """Render the closing count line: how many series answered and how many carry flags."""
    total = len(rows)
    verified = sum(1 for row in rows if row.verified)
    flagged = sum(1 for row in rows if row.flags)
    return f"{total} series: {verified} verified, {flagged} flagged\n"


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser, with one subparser per command this milestone implements."""
    parser = argparse.ArgumentParser(
        prog="python -m app.ingest.cli",
        description="Market data ingestion: fetch and inspect the registry's series.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify = subparsers.add_parser(
        "verify",
        help="fetch every registry series and print a row per series",
        description=(
            "Fetch each registry series through its own source priority and print a "
            "verification row. Writes no observations; seeds the series table only."
        ),
    )
    verify.add_argument(
        "--min-years",
        type=int,
        default=None,
        metavar="N",
        help="apply this history threshold to every series instead of each entry's own",
    )
    verify.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="print the rows as JSON instead of a table",
    )
    verify.add_argument(
        "--registry",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"registry file to read (default: {DEFAULT_REGISTRY_PATH})",
    )
    verify.add_argument(
        "--db",
        type=Path,
        default=None,
        metavar="PATH",
        help="database to seed the series table in (default: the configured DB_PATH)",
    )

    refresh = subparsers.add_parser(
        "refresh",
        help="bring the stored series up to date and print progress per series",
        description=(
            "Refresh every registry series, incrementally where possible, and record the run. "
            "A per-series failure is printed and recorded but does not fail the run."
        ),
    )
    refresh.add_argument(
        "--full",
        action="store_true",
        help="re-fetch every series' whole history instead of appending since the last date",
    )
    refresh.add_argument(
        "--force",
        action="store_true",
        help="refresh even a series whose last successful refresh is inside the TTL",
    )
    refresh.add_argument(
        "--only",
        default=None,
        metavar="SLUG",
        help="refresh one registry series by slug instead of all of them",
    )
    refresh.add_argument(
        "--offline",
        action="store_true",
        help=(
            "resolve every series from the bundled dataset with no HTTP source at all; "
            "OFFLINE=1 in the environment does the same thing"
        ),
    )
    refresh.add_argument(
        "--max-seconds",
        type=float,
        default=DEFAULT_MAX_SECONDS,
        metavar="N",
        help=(
            "stop cleanly between series after this many seconds, leaving the rest for the next "
            f"run (default: {DEFAULT_MAX_SECONDS:g}; 0 means no limit)"
        ),
    )
    refresh.add_argument(
        "--registry",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"registry file to read (default: {DEFAULT_REGISTRY_PATH})",
    )
    refresh.add_argument(
        "--db",
        type=Path,
        default=None,
        metavar="PATH",
        help="database to refresh (default: the configured DB_PATH)",
    )

    health = subparsers.add_parser(
        "health",
        help="print one row per registry series with what is actually stored",
        description=(
            "Read the stored health record and flags for every registry series, in registry "
            "order, including series that never landed. Read-only."
        ),
    )
    health.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="print the rows as JSON instead of a table",
    )
    health.add_argument(
        "--registry",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"registry file to read (default: {DEFAULT_REGISTRY_PATH})",
    )
    health.add_argument(
        "--db",
        type=Path,
        default=None,
        metavar="PATH",
        help="database to read (default: the configured DB_PATH)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the requested command and return its process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "verify":
        return _verify_command(args, parser=parser, out=sys.stdout, err=sys.stderr)
    if args.command == "refresh":
        return _refresh_command(args, parser=parser, out=sys.stdout, err=sys.stderr)
    if args.command == "health":
        return _health_command(args, out=sys.stdout, err=sys.stderr)
    # Unreachable while the subparsers above are exhaustive; kept explicit so a future command
    # cannot be silently accepted and ignored.
    parser.error(f"unknown command {args.command!r}")  # pragma: no cover
    return EXIT_RUN_FAILED  # pragma: no cover


def _verify_command(
    args: argparse.Namespace, *, parser: argparse.ArgumentParser, out: TextIO, err: TextIO
) -> int:
    """Run ``verify``: load, seed, fetch, print. Returns 2 only on a run-level failure."""
    registry_path: Path | None = args.registry
    db_path: Path = settings.db_path if args.db is None else args.db
    min_years: int | None = args.min_years
    as_json: bool = bool(args.as_json)

    if min_years is not None and min_years < 1:
        parser.error("--min-years must be at least 1")

    try:
        registry = load_registry(registry_path)
    except RegistryError as exc:
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED

    connection: sqlite3.Connection
    try:
        connection = connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot open the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    try:
        init_db(connection)
        seeded = seed_series(connection, registry)
    except (OSError, sqlite3.Error, ValueError) as exc:
        err.write(f"cannot seed the series table in {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    finally:
        connection.close()

    client = build_client()
    http = HttpClient(client, min_interval_s=settings.source_min_interval_s)
    try:
        sources = build_sources(http, fred_api_key=os.environ.get(FRED_API_KEY_ENV))
        rows = run_verify(registry, sources, min_years=min_years)
    finally:
        http.close()

    if not as_json:
        out.write(f"seeded {seeded} series in {db_path}\n")
    render_report(rows, as_json=as_json, out=out)
    return EXIT_OK


def _refresh_command(
    args: argparse.Namespace, *, parser: argparse.ArgumentParser, out: TextIO, err: TextIO
) -> int:
    """Run ``refresh``: load, connect, fetch through the sources, print progress per series.

    Returns 2 only on a run-level failure — an invalid registry, an unusable database, or an
    ``--only`` slug the registry does not hold. A series that no source answered for is printed
    with its reason and counted, and the command still exits 0 (§6.3).

    **Offline wins over the flag's spelling, and the HTTP client is never built.** ``OFFLINE=1``
    and ``--offline`` mean the same thing, and when either is set this function constructs only
    :class:`~app.sources.bundled.BundledSource`: no ``build_client``, no ``HttpClient``, no
    adapter that could reach the network. Doing it here rather than in ``run_refresh`` is what
    makes "offline mode constructs no HTTP client" a structural fact about the command instead of
    a promise about a source map someone could get wrong.
    """
    registry_path: Path | None = args.registry
    db_path: Path = settings.db_path if args.db is None else args.db
    max_seconds: float = args.max_seconds
    offline = bool(args.offline) or bool(settings.offline)

    if max_seconds < 0:
        parser.error("--max-seconds must not be negative")

    try:
        registry = load_registry(registry_path)
    except RegistryError as exc:
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED

    connection: sqlite3.Connection
    try:
        connection = connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot open the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    try:
        init_db(connection)
    except (OSError, sqlite3.Error, ValueError) as exc:
        connection.close()
        err.write(f"cannot prepare the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED

    http: HttpClient | None = None
    try:
        if offline:
            sources: Mapping[str, Source] = {BundledSource.name: BundledSource()}
            out.write(f"offline: resolving every series from {BundledSource.name}\n")
        else:
            http = HttpClient(build_client(), min_interval_s=settings.source_min_interval_s)
            sources = build_sources(http, fred_api_key=os.environ.get(FRED_API_KEY_ENV))
        summary = run_refresh(
            registry,
            sources,
            connection,
            full=bool(args.full),
            force=bool(args.force),
            only=args.only,
            offline=offline,
            ttl_hours=settings.refresh_ttl_hours,
            extreme_move_pct=settings.extreme_move_pct,
            stale_business_days=settings.gap_tolerance_days,
            max_seconds=None if max_seconds == 0 else max_seconds,
            emit=lambda event: print_progress(event, out=out),
        )
    except RefreshError as exc:
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED
    finally:
        if http is not None:
            http.close()
        connection.close()

    render_summary(summary, out=out)
    return EXIT_OK


def print_progress(event: RefreshEvent, *, out: TextIO) -> None:
    """Write one progress line for an event — the CLI half of the phase-5 contract.

    Every terminal event is printed, including a series that failed: §8.2 step 3 requires a
    broken series to appear with its reason rather than be omitted, and a progress printer that
    swallowed failures would make the run look cleaner than it was.
    """
    prefix = f"[{event.index}/{event.total}] {event.slug}"
    if event.kind == EVENT_SERIES_START:
        out.write(f"{prefix}: fetching\n")
    elif event.kind == EVENT_SERIES_FAILED:
        out.write(f"{prefix}: FAILED {event.message}\n")
    elif event.kind == EVENT_SERIES_DONE:
        if event.skipped:
            out.write(f"{prefix}: {event.message}\n")
        else:
            flags = f" flags={','.join(event.flags)}" if event.flags else ""
            detail = f" ({event.message})" if event.message else ""
            out.write(f"{prefix}: {event.rows} rows from {event.source}{flags}{detail}\n")
    else:
        # ``run_done``: the counts are already in the summary line that follows it, so the event
        # line carries the note (or the same counts) and nothing else.
        out.write(f"run {event.index}/{event.total}: {event.message}\n")


def render_summary(summary: RefreshSummary, *, out: TextIO) -> None:
    """Write the closing line: the run's id, mode, status and per-series counts."""
    out.write(
        f"run {summary.run_id} ({summary.mode}) {summary.status}: "
        f"{summary.ok} ok, {summary.failed} failed, {summary.skipped} skipped "
        f"of {summary.total} series; {summary.seeded} seeded\n"
    )


@dataclass(frozen=True)
class HealthRow:
    """One line of the ``health`` table: the registry entry joined with what is stored.

    ``health`` is ``None`` for a series that never landed — the registry entry is still a row,
    which is the point: a missing series must be visible rather than absent. ``source`` and
    ``rows`` therefore fall back to ``None``/``0``, and the table renders ``-``.
    """

    slug: str
    name: str
    measure: str
    currency: str
    health: SeriesHealth | None = None
    flags: tuple[str, ...] = ()

    @property
    def source(self) -> str | None:
        """Return the source that last answered for this series, if any."""
        return None if self.health is None else self.health.source

    def as_dict(self) -> dict[str, object]:
        """Render the row as JSON-serialisable data, with the same keys as the table."""
        stored = self.health
        return {
            "slug": self.slug,
            "name": self.name,
            "source": self.source,
            "rows": None if stored is None else stored.rows,
            "first": None
            if stored is None or stored.first_date is None
            else (stored.first_date.isoformat()),
            "last": None
            if stored is None or stored.last_date is None
            else (stored.last_date.isoformat()),
            "gap_count": None if stored is None else stored.gap_count,
            "worst_gap_days": None if stored is None else stored.worst_gap_days,
            "basis": None if stored is None else stored.basis,
            "measure": self.measure,
            "currency": self.currency,
            "last_refresh_at": None
            if stored is None or stored.last_refresh_at is None
            else stored.last_refresh_at.isoformat(),
            "last_refresh_status": None if stored is None else stored.last_refresh_status,
            "flags": list(self.flags),
        }


def collect_health(registry: Registry, conn: sqlite3.Connection) -> list[HealthRow]:
    """Join the registry against the stored health and flags, in registry order.

    A left join rather than a walk of ``series_health``: ``series_health.source`` is ``NOT NULL``
    and a series no source answered for has no row at all, so reading the table alone would hide
    exactly the series an operator most needs to see.
    """
    rows: list[HealthRow] = []
    for entry in registry.entries:
        rows.append(
            HealthRow(
                slug=entry.id,
                name=entry.name,
                measure=entry.measure,
                currency=entry.currency,
                health=store.read_health(conn, entry.id),
                flags=tuple(store.read_flags(conn, entry.id)),
            )
        )
    return rows


def render_health_report(rows: Sequence[HealthRow], *, as_json: bool, out: TextIO) -> None:
    """Write the health table and its count line, or the JSON array."""
    if as_json:
        json.dump([row.as_dict() for row in rows], out, indent=2)
        out.write("\n")
        return
    out.write(format_health_table(rows))
    stored = sum(1 for row in rows if row.health is not None)
    flagged = sum(1 for row in rows if row.flags)
    out.write(f"{len(rows)} series: {stored} with data, {flagged} flagged\n")


def format_health_table(rows: Sequence[HealthRow]) -> str:
    """Render the fixed-width health table, one line per registry entry, sized to the data."""
    headers = (
        "slug",
        "source",
        "rows",
        "first",
        "last",
        "gaps",
        "worst",
        "basis",
        "measure",
        "currency",
        "last_refresh",
        "flags",
    )
    cells = [_health_cells(row) for row in rows]
    widths = [
        max(len(header), *(len(cell[index]) for cell in cells)) if cells else len(header)
        for index, header in enumerate(headers)
    ]
    lines = [_render_line(headers, widths)]
    lines.extend(_render_line(cell, widths) for cell in cells)
    return "\n".join(lines) + "\n"


def _health_cells(row: HealthRow) -> list[str]:
    """Render one health row's cells, in the column order of :func:`format_health_table`."""
    stored = row.health
    return [
        row.slug,
        row.source or MISSING,
        str(stored.rows) if stored is not None else MISSING,
        _date_cell(None if stored is None else stored.first_date),
        _date_cell(None if stored is None else stored.last_date),
        str(stored.gap_count) if stored is not None else MISSING,
        str(stored.worst_gap_days)
        if stored is not None and stored.worst_gap_days is not None
        else MISSING,
        MISSING if stored is None or stored.basis is None else stored.basis,
        row.measure,
        row.currency,
        _refresh_cell(None if stored is None else stored),
        ",".join(row.flags) if row.flags else MISSING,
    ]


def _date_cell(day: dt.date | None) -> str:
    """Render a date cell, or the missing marker."""
    return MISSING if day is None else day.isoformat()


def _refresh_cell(stored: SeriesHealth | None) -> str:
    """Render the last-attempt cell: its timestamp and its status, or the missing marker.

    The status is shown beside the timestamp because the two together are what the TTL reads: a
    ``failed`` row keeps the older timestamp on purpose, so showing only the timestamp would
    suggest a freshness the run has not achieved.
    """
    if stored is None or stored.last_refresh_at is None:
        return MISSING
    status = stored.last_refresh_status or MISSING
    return f"{stored.last_refresh_at.isoformat()} {status}"


def _health_command(args: argparse.Namespace, *, out: TextIO, err: TextIO) -> int:
    """Run ``health``: load the registry, read the store, render. Never writes, never migrates.

    A database with no schema is a run-level failure with a pointed message rather than a table
    of blanks: ``init_db`` is deliberately not called, because a report that creates its own
    empty tables would say "0 rows" about data that was simply never ingested.
    """
    registry_path: Path | None = args.registry
    db_path: Path = settings.db_path if args.db is None else args.db
    as_json: bool = bool(args.as_json)

    try:
        registry = load_registry(registry_path)
    except RegistryError as exc:
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED

    if not db_path.exists():
        err.write(f"no database at {db_path}; run `make ingest` first\n")
        return EXIT_RUN_FAILED

    connection: sqlite3.Connection
    try:
        connection = connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot open the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    try:
        if not _has_schema(connection):
            err.write(f"the database at {db_path} has no schema yet; run `make ingest` first\n")
            return EXIT_RUN_FAILED
        rows = collect_health(registry, connection)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot read the health records in {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    finally:
        connection.close()

    render_health_report(rows, as_json=as_json, out=out)
    return EXIT_OK


def _has_schema(conn: sqlite3.Connection) -> bool:
    """Return whether the database has the tables a health report needs."""
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
        ("series_health", "series_flag"),
    ).fetchone()
    return row is not None and int(row["n"]) == 2


def _build_row(
    entry: RegistryEntry,
    *,
    series: SourceSeries | None,
    attempts: tuple[Attempt, ...],
    threshold: int | None,
) -> VerifyRow:
    """Assemble one row from what the walk produced, including the flags it earns."""
    if series is None:
        # Nothing answered. ``unverified`` alone would understate a run where every source
        # was tried and refused, so the two travel together; a source that raised something
        # unexpected ends the walk, and its reason is what the notes block carries.
        return VerifyRow(
            slug=entry.id,
            measure=entry.measure,
            currency=entry.currency,
            threshold=threshold,
            basis_hint=entry.basis_hint,
            flags=(FLAG_UNVERIFIED, FLAG_ALL_SOURCES_FAILED),
            attempts=attempts,
        )

    first = min(point.date for point in series.points)
    last = max(point.date for point in series.points)
    years = round((last - first).days / DAYS_PER_YEAR, 1)
    flags = verify_flags(
        measure=series.measure,
        basis=series.basis,
        truncated=series.truncated,
        years=years,
        threshold=threshold,
    )
    return VerifyRow(
        slug=entry.id,
        measure=series.measure,
        currency=series.currency,
        threshold=threshold,
        source=series.source,
        rows=len(series.points),
        first=first,
        last=last,
        years=years,
        basis=series.basis,
        basis_hint=entry.basis_hint,
        flags=flags,
        note=series.note,
        attempts=attempts,
    )


def verify_flags(
    *,
    measure: str,
    basis: str,
    truncated: bool,
    years: float,
    threshold: int | None,
) -> tuple[str, ...]:
    """Return the §6.2 flags that one fetched series earns on its own evidence.

    ``price_only`` is suppressed for a yield: the flag means "the adjusted column carries no
    dividends", which is vacuous on a series that is not a price at all. That rule now lives in
    :func:`app.ingest.health.basis_flags`, which owns the flag vocabulary, and this function
    delegates to it rather than keeping a second opinion: M5's docstring cued exactly this
    relocation, and two implementations of one rule is a drift waiting to happen.

    The two flags below are added here rather than there because they are statements about *this
    fetch* — a truncated source, a span under the threshold — which a stored record decides from
    its own bars (``health.build_health`` takes ``truncated`` and ``min_years`` for that).
    """
    flags = list(basis_flags(measure=_as_measure(measure), basis=_as_basis(basis)))
    if truncated:
        flags.append(FLAG_TRUNCATED_SOURCE)
    if threshold is not None and years < threshold:
        flags.append(FLAG_SHORT_HISTORY)
    return tuple(flags)


def _as_measure(value: str) -> Measure:
    """Narrow an adapter-reported measure string to the ``Measure`` literal.

    The adapters already produce only ``price`` or ``yield`` (``SourceSeries`` types it that
    way); this keeps that fact explicit at the one boundary where a plain ``str`` reaches
    ``health``, rather than widening the owner's signature to accept anything.
    """
    return "yield" if value == "yield" else "price"


def _as_basis(value: str) -> Basis | None:
    """Narrow an adapter-reported basis string to the ``Basis`` literal, or ``None``."""
    if value == "total_return":
        return "total_return"
    if value == "price":
        return "price"
    return None


def _table_cells(row: VerifyRow) -> list[str]:
    """Render one row's cells, in the column order of :func:`format_table`."""
    return [
        row.slug,
        row.source or MISSING,
        str(row.rows) if row.verified else MISSING,
        row.first.isoformat() if row.first else MISSING,
        row.last.isoformat() if row.last else MISSING,
        f"{row.years:.1f}" if row.years is not None else MISSING,
        _basis_cell(row),
        row.measure,
        row.currency,
        ",".join(row.flags) if row.flags else MISSING,
    ]


def _basis_cell(row: VerifyRow) -> str:
    """Render the basis, naming the hint inline when the computed value disagrees with it.

    A disagreement is shown rather than resolved: the hint is a statement about the
    instrument, the computed basis is a statement about the payload, and which one is right is
    the operator's call. Rendering it as a new flag would put a string outside §6.2's closed
    set in front of phase 7.
    """
    if row.basis is None:
        return MISSING
    if row.basis_hint is not None and row.basis_hint != row.basis:
        return f"{row.basis} (hint: {row.basis_hint})"
    return row.basis


def _render_line(cells: Sequence[str], widths: Sequence[int]) -> str:
    """Join cells into one padded line, with no trailing whitespace."""
    padded = [cell.ljust(width) for cell, width in zip(cells, widths, strict=True)]
    return "  ".join(padded).rstrip()


if __name__ == "__main__":
    raise SystemExit(main())
