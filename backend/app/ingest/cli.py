"""The ingest command line: ``verify`` today, ``refresh`` and ``health`` in later milestones.

Phase 2's contract (§6.3) is ``python -m app.ingest.cli <command>``. Only ``verify`` exists at
this milestone; the subparser structure is in place so the later commands register themselves
without restructuring anything.

``verify`` exists because "each symbol was fetched and verified" should be a command rather
than a claim. It loads the registry, seeds the ``series`` table, fetches every entry through
its own source priority and prints one row per series — including the ones that failed, which
is the whole point of the table.

Two boundaries this module holds:

* **It writes no observations.** ``refresh`` owns persistence (M6); writing bars here would
  create a table of prices with no health record, which is the half-state ``refresh_runs``
  exists to prevent. Seeding ``series`` is metadata, not data.
* **A per-series failure is not a run failure.** Exit is non-zero only when the run itself
  could not proceed: an invalid registry or an unusable database.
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
from app.ingest.registry import (
    DEFAULT_REGISTRY_PATH,
    Registry,
    RegistryEntry,
    RegistryError,
    load_registry,
    seed_series,
)
from app.sources import build_sources
from app.sources.base import Source, SourceEmpty, SourceSeries, SourceUnavailable
from app.sources.fred import API_KEY_ENV as FRED_API_KEY_ENV
from app.sources.http import HttpClient, build_client

EXIT_OK = 0
EXIT_RUN_FAILED = 2

# The flag vocabulary of plan §6.2, as far as it is decidable from one SourceSeries. M5's
# app/ingest/health.py becomes the owner of this set; until then it is a local copy, pinned by
# a test, so that a typo cannot quietly invent a flag the UI will never know how to render.
FLAG_ALL_SOURCES_FAILED = "all_sources_failed"
FLAG_PRICE_ONLY = "price_only"
FLAG_SHORT_HISTORY = "short_history"
FLAG_TRUNCATED_SOURCE = "truncated_source"
FLAG_UNVERIFIED = "unverified"
FLAG_YIELD_SERIES = "yield_series"

# Ground truth for "how many years is this series", close enough for a threshold of whole
# years: 4 439 daily rows of BTC is 11.9 years, not 12.2.
DAYS_PER_YEAR = 365.25

# Attempt outcomes, as printed in ``--json``. ``skipped`` means the source had no symbol for
# the series, so it was never asked; that is not a failure of the source.
OUTCOME_OK = "ok"
OUTCOME_UNAVAILABLE = "unavailable"
OUTCOME_EMPTY = "empty"
OUTCOME_ERROR = "error"
OUTCOME_SKIPPED = "skipped"

# Missing values in the table. ASCII only, because a box-drawing dash turns into mojibake in
# exactly the terminal someone is using to diagnose a data problem.
MISSING = "-"


@dataclass(frozen=True)
class Attempt:
    """One source's turn at one series, whether it answered or not."""

    source: str
    outcome: str
    error: str = ""

    def as_dict(self) -> dict[str, str]:
        """Render the attempt for the JSON form of the report."""
        return {"source": self.source, "outcome": self.outcome, "error": self.error}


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

    The walk mirrors what ``refresh`` will do (M6), deliberately: ``SourceUnavailable`` falls
    through to the next source, ``SourceEmpty`` is recorded and the walk continues, and any
    other exception ends this series' walk as a failure. Nothing is written to the database.
    """
    rows: list[VerifyRow] = []
    for entry in registry.entries:
        threshold = entry.min_years if min_years is None else min_years
        series, attempts = _walk_priority(entry, sources)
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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the requested command and return its process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "verify":
        return _verify_command(args, parser=parser, out=sys.stdout, err=sys.stderr)
    # Unreachable while ``verify`` is the only subparser; kept explicit so a future command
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


def _walk_priority(
    entry: RegistryEntry, sources: Mapping[str, Source]
) -> tuple[SourceSeries | None, tuple[Attempt, ...]]:
    """Try each source in the entry's priority order until one answers.

    Returns the first usable series and every attempt made, in order. A source missing from
    ``sources`` or without a symbol for this series is recorded as ``skipped`` rather than as
    a failure: the registry validator should make that impossible, so a skip here is a
    reachable-only-by-bug state that the table still has to show honestly.
    """
    attempts: list[Attempt] = []
    for name in entry.priority:
        source = sources.get(name)
        if source is None:
            attempts.append(Attempt(name, OUTCOME_SKIPPED, "no such source is configured"))
            continue
        if not source.supports(entry.spec):
            # Not "no symbol": ``bundled`` resolves by id and manifest, so the honest wording
            # covers both routes rather than describing one adapter's mechanism.
            attempts.append(Attempt(name, OUTCOME_SKIPPED, "nothing configured for this series"))
            continue
        try:
            series = source.fetch(entry.spec)
        except SourceUnavailable as exc:
            attempts.append(Attempt(name, OUTCOME_UNAVAILABLE, str(exc)))
            continue
        except SourceEmpty as exc:
            attempts.append(Attempt(name, OUTCOME_EMPTY, str(exc)))
            continue
        except Exception as exc:
            # Deliberately broad: an adapter bug or a corrupt bundled file is a fact about one
            # series, and §6.3 says the run continues and reports it.
            attempts.append(Attempt(name, OUTCOME_ERROR, f"{type(exc).__name__}: {exc}"))
            break
        attempts.append(Attempt(name, OUTCOME_OK, series.note))
        return series, tuple(attempts)
    return None, tuple(attempts)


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
    dividends", which is vacuous on a series that is not a price at all. Gap, staleness and
    adjustment-drift flags need stored history and belong to M5/M6, so they are absent here
    rather than absent-minded.
    """
    flags: list[str] = []
    if measure == "yield":
        flags.append(FLAG_YIELD_SERIES)
    elif basis == "price":
        flags.append(FLAG_PRICE_ONLY)
    if truncated:
        flags.append(FLAG_TRUNCATED_SOURCE)
    if threshold is not None and years < threshold:
        flags.append(FLAG_SHORT_HISTORY)
    return tuple(flags)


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
