"""The idempotent store: upserts, range reads, health, flags and run bookkeeping."""

from __future__ import annotations

import datetime as dt
import sqlite3
from decimal import Decimal

import pytest

from app.ingest.store import (
    Observation,
    SeriesHealth,
    count_observations,
    finish_run,
    last_observation_date,
    open_runs,
    read_flags,
    read_health,
    read_observations,
    read_run,
    replace_flags,
    start_run,
    upsert_health,
    upsert_observations,
    upsert_series,
)

D1 = dt.date(2024, 1, 2)
D2 = dt.date(2024, 1, 3)
D3 = dt.date(2024, 1, 4)
D4 = dt.date(2024, 1, 5)


def test_upserting_the_same_rows_twice_is_idempotent(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """The milestone's proof: the same batch submitted twice leaves the same table."""
    rows = [(D1, 100.0, 100.0), (D2, 101.5, 101.5), (D3, 99.0, 99.0)]

    first = upsert_observations(conn, price_series, rows)
    second = upsert_observations(conn, price_series, rows)

    assert (first, second) == (3, 3)
    assert count_observations(conn, price_series) == 3
    assert read_observations(conn, price_series) == [
        Observation(D1, 100.0, 100.0),
        Observation(D2, 101.5, 101.5),
        Observation(D3, 99.0, 99.0),
    ]


def test_a_repeated_date_takes_the_newer_value(conn: sqlite3.Connection, price_series: str) -> None:
    """DO UPDATE, not DO NOTHING: a corrected bar replaces the stored one."""
    upsert_observations(conn, price_series, [(D1, 100.0, 100.0), (D2, 101.0, 101.0)])

    upsert_observations(conn, price_series, [(D2, 105.0, 104.5)])

    assert count_observations(conn, price_series) == 2
    assert read_observations(conn, price_series, start=D2) == [Observation(D2, 105.0, 104.5)]


def test_out_of_order_inserts_read_back_sorted(conn: sqlite3.Connection, price_series: str) -> None:
    """Rows arrive in fetch order but are returned in date order."""
    upsert_observations(conn, price_series, [(D3, 3.0, 3.0), (D1, 1.0, 1.0), (D2, 2.0, 2.0)])

    assert [obs.date for obs in read_observations(conn, price_series)] == [D1, D2, D3]


def test_decimal_values_collapse_to_one_canonical_row(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """Decimal("1.10") and Decimal("1.1") share a key and a stored value."""
    upsert_observations(conn, price_series, [(D1, Decimal("1.10"), Decimal("1.10"))])

    upsert_observations(conn, price_series, [(D1, Decimal("1.1"), Decimal("1.1"))])

    stored = read_observations(conn, price_series)
    assert len(stored) == 1
    assert stored[0].close == 1.1
    assert stored[0].adj_close == 1.1


def test_range_reads_are_inclusive_at_both_ends(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """Start and end both include their own date; an unbounded read returns everything."""
    upsert_observations(
        conn,
        price_series,
        [(D1, 1.0, 1.0), (D2, 2.0, 2.0), (D3, 3.0, 3.0), (D4, 4.0, 4.0)],
    )

    bounded = read_observations(conn, price_series, start=D2, end=D3)

    assert [obs.date for obs in bounded] == [D2, D3]
    assert len(read_observations(conn, price_series)) == 4


def test_dates_round_trip_as_dates(conn: sqlite3.Connection, price_series: str) -> None:
    """Stored dates come back as dt.date, not as the raw strings on disk."""
    upsert_observations(conn, price_series, [(D1, 1.0, 1.0)])

    (stored,) = read_observations(conn, price_series)

    assert isinstance(stored.date, dt.date)
    assert stored.date == D1
    assert last_observation_date(conn, price_series) == D1


def test_last_observation_date_is_none_for_an_empty_series(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """A series with no bars has no last date, which is how a first refresh is detected."""
    assert last_observation_date(conn, price_series) is None


def test_non_finite_values_are_rejected_by_the_store(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """NaN and infinity raise a clear ValueError instead of being stored.

    STRICT does not help here: SQLite stores inf silently and reports NaN as a NOT NULL
    violation, so the store has to do this check itself.
    """
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            upsert_observations(conn, price_series, [(D1, bad, bad)])

    assert count_observations(conn, price_series) == 0


def test_observations_need_a_known_series(conn: sqlite3.Connection) -> None:
    """The foreign key is enforced, so a typo cannot create an orphan series."""
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        upsert_observations(conn, "no-such-series", [(D1, 1.0, 1.0)])


def test_upsert_series_updates_metadata_without_duplicating(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """Re-registering a series rewrites its metadata in place."""
    upsert_series(
        conn,
        series_id=price_series,
        name="S&P 500 Index",
        asset_class="equity",
        measure="price",
        currency="USD",
        basis_hint="price_only",
    )

    rows = conn.execute("SELECT name, basis_hint FROM series WHERE id = ?", (price_series,))
    stored = rows.fetchall()
    assert len(stored) == 1
    assert stored[0]["name"] == "S&P 500 Index"
    assert stored[0]["basis_hint"] == "price_only"


def test_run_bookkeeping_records_a_finished_run(conn: sqlite3.Connection) -> None:
    """start_run leaves the row running; finish_run stamps it and carries the counts."""
    started = dt.datetime(2024, 1, 2, 9, 0, tzinfo=dt.UTC)
    run_id = start_run(conn, mode="full", started_at=started)

    running = read_run(conn, run_id)
    assert running is not None
    assert running.status == "running"
    assert running.finished_at is None
    assert [run.id for run in open_runs(conn)] == [run_id]

    finished = dt.datetime(2024, 1, 2, 9, 5, tzinfo=dt.UTC)
    finish_run(
        conn,
        run_id,
        status="ok",
        series_total=21,
        series_ok=21,
        series_failed=0,
        finished_at=finished,
    )

    closed = read_run(conn, run_id)
    assert closed is not None
    assert closed.finished_at == finished
    assert closed.status == "ok"
    assert (closed.series_total, closed.series_ok, closed.series_failed) == (21, 21, 0)
    assert open_runs(conn) == []


def test_health_references_a_run_and_round_trips(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """A health record stores typed values and joins back to its refresh run."""
    run_id = start_run(conn, mode="incremental", started_at=dt.datetime(2024, 1, 2, 9, 0))
    refreshed = dt.datetime(2024, 1, 2, 9, 5, tzinfo=dt.UTC)
    health = SeriesHealth(
        series_id=price_series,
        source="yahoo",
        rows=2,
        first_date=D1,
        last_date=D2,
        gap_count=1,
        worst_gap_days=4,
        basis="price",
        currency="USD",
        last_run_id=run_id,
        last_refresh_at=refreshed,
        last_refresh_status="ok",
    )

    upsert_health(conn, health)

    stored = read_health(conn, price_series)
    assert stored == health
    joined = conn.execute(
        "SELECT r.mode FROM series_health AS h JOIN refresh_runs AS r ON r.id = h.last_run_id"
        " WHERE h.series_id = ?",
        (price_series,),
    ).fetchone()
    assert joined is not None
    assert joined["mode"] == "incremental"


def test_replace_flags_keeps_exactly_the_new_set(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """A flag that stopped firing disappears on the next refresh."""
    replace_flags(conn, price_series, ["long_gap", "price_only"])

    replace_flags(conn, price_series, ["price_only", "stale"])

    assert read_flags(conn, price_series) == ["price_only", "stale"]


def test_empty_upsert_is_a_no_op(conn: sqlite3.Connection, price_series: str) -> None:
    """An empty batch writes nothing and does not open a transaction."""
    assert upsert_observations(conn, price_series, []) == 0
    assert count_observations(conn, price_series) == 0
