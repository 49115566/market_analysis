"""The per-series health record: the closed flag vocabulary, and build-and-persist.

Plan §6.2 gives this module two jobs, and it is the only owner of both:

* **The closed set of flag strings.** Phase 7 renders them and phase 9 writes them up, so a typo
  must not be able to invent a flag no renderer knows. :data:`FLAGS` is that set, and the two
  modules that decide flags — :mod:`app.ingest.validate` for what the bars show, this module for
  what the caller knows about the fetch — are pinned against it by test.
* **The record that goes into ``series_health``:** source, rows, first and last date, gap count,
  worst gap, basis, currency, last successful refresh, and the flag set.

What this module deliberately does *not* own:

* **The clock.** ``today`` is an argument, so a build is a pure function of what it is handed and
  a test cannot become a time bomb.
* **Series metadata.** ``store.py`` exposes no series reader and adding one is a store change
  this milestone does not make, so :func:`build_health_from_store` takes ``source``,
  ``currency``, ``basis`` and ``measure`` from its caller. M6 already holds them: they come from
  the ``SourceSeries`` it just fetched.
* **Whether a failed attempt overwrites ``last_refresh_at``.** The column is "last *successful*
  refresh", so a failed attempt must leave it alone. That decision belongs to the caller that
  knows an attempt failed (M6); this module only records what it is given.

The duplication to be aware of: ``app/ingest/cli.py`` holds its own copy of six of these
constants, and ``verify`` decides the basis, truncation and short-history flags in its own
:func:`~app.ingest.cli.verify_flags`. Relocating that is a ``cli.py`` edit belonging to M6, so
instead the six strings and the four flag combinations are pinned against this module by
``tests/test_health_from_data.py``.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from app.ingest import store
from app.ingest.store import Observation, SeriesHealth
from app.ingest.validate import (
    DEFAULT_EXTREME_MOVE_PCT,
    DEFAULT_GAP_ALERT_BUSINESS_DAYS,
    DEFAULT_GAP_ALERT_MONTHS,
    DEFAULT_STALE_BUSINESS_DAYS,
    DEFAULT_STALE_MONTHS,
    Cadence,
    ValidationReport,
    validate_series,
)
from app.sources.base import Basis, Measure

# Plan §6.2, in the order it lists them. Every flag the pipeline can set is one of these.
FLAG_NON_POSITIVE_PRICE = "non_positive_price"
FLAG_EXTREME_MOVE = "extreme_move"
FLAG_DUPLICATE_DATES = "duplicate_dates"
FLAG_OUT_OF_ORDER_DATES = "out_of_order_dates"
FLAG_LONG_GAP = "long_gap"
FLAG_STALE = "stale"
FLAG_SHORT_HISTORY = "short_history"
FLAG_TRUNCATED_SOURCE = "truncated_source"
FLAG_PRICE_ONLY = "price_only"
FLAG_ADJUSTMENT_CHANGED = "adjustment_changed"
FLAG_YIELD_SERIES = "yield_series"
FLAG_ALL_SOURCES_FAILED = "all_sources_failed"
FLAG_UNVERIFIED = "unverified"

FLAGS: frozenset[str] = frozenset(
    {
        FLAG_NON_POSITIVE_PRICE,
        FLAG_EXTREME_MOVE,
        FLAG_DUPLICATE_DATES,
        FLAG_OUT_OF_ORDER_DATES,
        FLAG_LONG_GAP,
        FLAG_STALE,
        FLAG_SHORT_HISTORY,
        FLAG_TRUNCATED_SOURCE,
        FLAG_PRICE_ONLY,
        FLAG_ADJUSTMENT_CHANGED,
        FLAG_YIELD_SERIES,
        FLAG_ALL_SOURCES_FAILED,
        FLAG_UNVERIFIED,
    }
)

# Same idiom and same value as ``cli.py``: 4 439 daily rows of BTC is 11.9 years, not 12.2, and a
# threshold in whole years does not need a leap-second-exact year.
DAYS_PER_YEAR = 365.25


@dataclass(frozen=True)
class HealthRecord:
    """One series' health: the row for ``series_health`` plus the flags that go beside it.

    The flags live in their own table, so they are carried here rather than inside
    :class:`~app.ingest.store.SeriesHealth` — a record is what a caller persists as one unit,
    which is why it is not the store's dataclass.
    """

    health: SeriesHealth
    flags: tuple[str, ...]


def basis_flags(*, measure: Measure, basis: Basis | None) -> tuple[str, ...]:
    """Return the flags that follow from *what kind of series this is*, sorted.

    A yield earns ``yield_series`` and never ``price_only``: the latter means "the adjusted
    column carries no dividends", which is vacuous on something that is not a price. A price
    series with a ``price`` basis earns ``price_only`` — the honest label for an index, whose
    ``adjclose`` equals its ``close`` exactly (Trap B). A ``None`` basis says nothing, so it
    earns neither.
    """
    if measure == "yield":
        return (FLAG_YIELD_SERIES,)
    if basis == "price":
        return (FLAG_PRICE_ONLY,)
    return ()


def build_health(
    *,
    series_id: str,
    observations: Sequence[Observation],
    source: str,
    currency: str,
    basis: Basis | None,
    measure: Measure,
    today: dt.date | None,
    last_refresh_at: dt.datetime | None,
    last_refresh_status: str | None = None,
    last_run_id: int | None = None,
    cadence: Cadence | None = None,
    min_years: int | None = None,
    truncated: bool = False,
    stale_business_days: int = DEFAULT_STALE_BUSINESS_DAYS,
    gap_alert_business_days: int = DEFAULT_GAP_ALERT_BUSINESS_DAYS,
    gap_alert_months: int = DEFAULT_GAP_ALERT_MONTHS,
    stale_months: int = DEFAULT_STALE_MONTHS,
    extreme_move_pct: float = DEFAULT_EXTREME_MOVE_PCT,
) -> HealthRecord:
    """Validate ``observations`` and assemble the series' health record.

    Raises :class:`ValueError` on an empty sequence: ``series_health.source`` is ``NOT NULL``
    and this module has no source to name, so an empty record would be a fabrication. The
    "every source refused" case has its own flags (``unverified``, ``all_sources_failed``) and
    belongs to the refresh loop, which knows about attempts.

    ``min_years`` adds ``short_history`` when the stored span is below it and ``truncated`` adds
    ``truncated_source`` when the caller knows the source capped its history; both mirror what
    ``verify`` already prints for a fetched series. The threshold arguments are forwarded to
    :func:`app.ingest.validate.validate_series`, so tuning one only ever means changing one
    default in :mod:`app.ingest.validate`.
    """
    if not observations:
        raise ValueError(f"{series_id}: cannot build health for a series with no observations")

    report = validate_series(
        observations,
        measure=measure,
        cadence=cadence,
        today=today,
        stale_business_days=stale_business_days,
        gap_alert_business_days=gap_alert_business_days,
        gap_alert_months=gap_alert_months,
        stale_months=stale_months,
        extreme_move_pct=extreme_move_pct,
    )

    flags: set[str] = set(report.flags)
    flags.update(basis_flags(measure=measure, basis=basis))
    if truncated:
        flags.add(FLAG_TRUNCATED_SOURCE)
    if min_years is not None and _years_span(report) < min_years:
        flags.add(FLAG_SHORT_HISTORY)

    health = SeriesHealth(
        series_id=series_id,
        source=source,
        rows=report.rows,
        first_date=report.first_date,
        last_date=report.last_date,
        gap_count=report.gap_count,
        worst_gap_days=report.worst_gap_days,
        basis=basis,
        currency=currency,
        last_run_id=last_run_id,
        last_refresh_at=last_refresh_at,
        last_refresh_status=last_refresh_status,
    )
    return HealthRecord(health=health, flags=tuple(sorted(flags)))


def build_health_from_store(
    conn: sqlite3.Connection,
    series_id: str,
    *,
    source: str,
    currency: str,
    basis: Basis | None,
    measure: Measure,
    today: dt.date | None,
    last_refresh_at: dt.datetime | None,
    last_refresh_status: str | None = None,
    last_run_id: int | None = None,
    cadence: Cadence | None = None,
    min_years: int | None = None,
    truncated: bool = False,
    stale_business_days: int = DEFAULT_STALE_BUSINESS_DAYS,
    gap_alert_business_days: int = DEFAULT_GAP_ALERT_BUSINESS_DAYS,
    gap_alert_months: int = DEFAULT_GAP_ALERT_MONTHS,
    stale_months: int = DEFAULT_STALE_MONTHS,
    extreme_move_pct: float = DEFAULT_EXTREME_MOVE_PCT,
) -> HealthRecord:
    """Read a series' stored bars and build its health record.

    The metadata is taken as arguments rather than read from the ``series`` table: the store
    exposes no series reader, and adding one is a change to ``store.py`` that no milestone in
    this phase owns. The caller has all four values anyway — they come from the fetched
    :class:`~app.sources.base.SourceSeries`.

    The bars arrive in date order from :func:`app.ingest.store.read_observations`, so the
    duplicate and out-of-order rules are structurally quiet on this path. They are not dead:
    they fire on a sequence validated before it is written. ``tests/test_health_from_data.py``
    asserts both halves of that so nobody later "fixes" the ordering rule by sorting the input.
    """
    observations = store.read_observations(conn, series_id)
    return build_health(
        series_id=series_id,
        observations=observations,
        source=source,
        currency=currency,
        basis=basis,
        measure=measure,
        today=today,
        last_refresh_at=last_refresh_at,
        last_refresh_status=last_refresh_status,
        last_run_id=last_run_id,
        cadence=cadence,
        min_years=min_years,
        truncated=truncated,
        stale_business_days=stale_business_days,
        gap_alert_business_days=gap_alert_business_days,
        gap_alert_months=gap_alert_months,
        stale_months=stale_months,
        extreme_move_pct=extreme_move_pct,
    )


def save_health(conn: sqlite3.Connection, record: HealthRecord) -> None:
    """Persist a record: the ``series_health`` row, then its flag set.

    Two store transactions rather than one. Making it atomic means a new store helper and a
    ``store.py`` edit outside this milestone; the ordering is chosen so the failure mode is
    benign — flags are replaced wholesale by :func:`app.ingest.store.replace_flags`, so a crash
    between the two leaves stale flags that the next refresh overwrites, never a record whose
    flags describe a different set of bars than its row does.

    A flag outside plan §6.2 raises rather than being written: the closed vocabulary is the
    contract phase 7 renders against, and a typo must fail here rather than at render time.
    """
    unknown = sorted(set(record.flags) - FLAGS)
    if unknown:
        raise ValueError(f"{record.health.series_id}: flags outside plan §6.2: {unknown}")
    store.upsert_health(conn, record.health)
    store.replace_flags(conn, record.health.series_id, record.flags)


def _years_span(report: ValidationReport) -> float:
    """Return the report's history length in years, or ``0.0`` when it has fewer than two dates."""
    if report.first_date is None or report.last_date is None:
        return 0.0
    return (report.last_date - report.first_date).days / DAYS_PER_YEAR
