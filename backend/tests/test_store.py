"""The idempotent store: upserts, range reads, health, flags, runs and rule thresholds."""

from __future__ import annotations

import datetime as dt
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from app.db import SCHEMA_V1, connect, init_db, transaction
from app.ingest.store import (
    Observation,
    RuleThreshold,
    SeriesHealth,
    UserSeriesRow,
    count_observations,
    delete_rule_threshold,
    finish_run,
    has_app_setting_table,
    has_rule_threshold_table,
    has_user_series_table,
    last_observation_date,
    open_runs,
    read_flags,
    read_health,
    read_observations,
    read_rule_threshold_rows,
    read_rule_thresholds,
    read_run,
    read_setting,
    read_settings,
    read_user_series,
    replace_flags,
    reset_rule_thresholds,
    start_run,
    upsert_health,
    upsert_observations,
    upsert_rule_threshold,
    upsert_series,
    upsert_setting,
    upsert_user_series,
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


# --- rule thresholds -----------------------------------------------------------------------

SET_AT = dt.datetime(2024, 1, 2, 9, 0, tzinfo=dt.UTC)
SET_LATER = dt.datetime(2024, 1, 3, 9, 0, tzinfo=dt.UTC)


def test_a_threshold_round_trips_through_the_store(conn: sqlite3.Connection) -> None:
    """A written value reads back as a float, in the scope it was written to."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1, updated_at=SET_AT)

    assert read_rule_thresholds(conn, None) == {"global": {"pace_drawdown": 0.1}, "market": {}}
    assert read_rule_threshold_rows(conn, None) == [
        RuleThreshold(series_id=None, name="pace_drawdown", value=0.1, updated_at=SET_AT)
    ]


def test_the_two_scopes_coexist_and_are_read_separately(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """A market override does not replace the global default; both are returned."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_cut_1", value=0.125)

    stored = read_rule_thresholds(conn, price_series)

    assert stored["global"] == {"pace_drawdown": 0.1}
    assert stored["market"] == {"pace_drawdown": 0.25, "pace_cut_1": 0.125}


def test_another_market_override_is_invisible(conn: sqlite3.Connection, price_series: str) -> None:
    """Reading one market never returns a different market's override."""
    upsert_series(
        conn,
        series_id="gold",
        name="Gold",
        asset_class="commodity",
        measure="price",
        currency="USD",
    )
    upsert_rule_threshold(conn, series_id="gold", name="pace_drawdown", value=0.3)

    assert read_rule_thresholds(conn, price_series)["market"] == {}
    assert read_rule_thresholds(conn, None)["market"] == {}
    assert read_rule_thresholds(conn, "gold")["market"] == {"pace_drawdown": 0.3}


def test_the_global_only_read_ignores_market_rows(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """``series_id=None`` is a read of the global scope, not of every row."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)

    assert read_rule_thresholds(conn, None) == {"global": {"pace_drawdown": 0.1}, "market": {}}


def test_upserting_the_same_name_twice_updates_in_place(conn: sqlite3.Connection) -> None:
    """The second write replaces the value and its timestamp, and adds no row."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1, updated_at=SET_AT)

    upsert_rule_threshold(
        conn, series_id=None, name="pace_drawdown", value=0.2, updated_at=SET_LATER
    )

    (row,) = read_rule_threshold_rows(conn, None)
    assert (row.value, row.updated_at) == (0.2, SET_LATER)
    count = conn.execute("SELECT count(*) AS n FROM rule_threshold").fetchone()
    assert count is not None
    assert int(count["n"]) == 1


def test_upserting_a_market_row_twice_updates_in_place(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """The market scope is idempotent on ``(series_id, name)``, not on ``name``."""
    upsert_rule_threshold(conn, series_id=price_series, name="pace_cut_1", value=0.125)

    upsert_rule_threshold(conn, series_id=price_series, name="pace_cut_1", value=0.25)

    assert read_rule_thresholds(conn, price_series)["market"] == {"pace_cut_1": 0.25}


def test_upserting_a_market_threshold_does_not_disturb_the_global_row(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """Writing an override leaves the global default exactly as it was."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1, updated_at=SET_AT)

    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)

    (row,) = read_rule_threshold_rows(conn, None)
    assert (row.series_id, row.value, row.updated_at) == (None, 0.1, SET_AT)


def test_an_unknown_series_is_refused_by_the_store(
    conn: sqlite3.Connection,
) -> None:
    """A typo in a market id cannot create an orphan override."""
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        upsert_rule_threshold(conn, series_id="no-such-series", name="pace_drawdown", value=0.1)

    assert read_rule_thresholds(conn, "no-such-series")["market"] == {}


def test_a_non_finite_threshold_is_rejected(conn: sqlite3.Connection) -> None:
    """NaN and infinity raise the store's own clear error instead of being stored.

    STRICT would store ``inf`` silently and report NaN as NOT NULL, so this check has to
    live in Python where the message can say what actually happened.
    """
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=bad)

    assert read_rule_thresholds(conn, None) == {"global": {}, "market": {}}


def test_a_decimal_threshold_is_normalised_to_a_float(conn: sqlite3.Connection) -> None:
    """A Decimal binds as the same REAL a float would, like the observation writes."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=Decimal("0.10"))

    assert read_rule_thresholds(conn, None)["global"] == {"pace_drawdown": 0.1}


def test_delete_removes_one_scope_and_reports_whether_it_did(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """A delete that removed a row says so; a repeat delete says it did not."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)

    assert delete_rule_threshold(conn, series_id=price_series, name="pace_drawdown") is True
    # The market row went; the global default for the same name did not.
    assert read_rule_thresholds(conn, price_series) == {
        "global": {"pace_drawdown": 0.1},
        "market": {},
    }
    assert delete_rule_threshold(conn, series_id=price_series, name="pace_drawdown") is False
    assert delete_rule_threshold(conn, series_id=None, name="pace_unknown") is False


def test_reset_without_a_series_removes_every_row(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """The one-click reset forgets both scopes and returns how many rows went."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)
    upsert_rule_threshold(conn, series_id=None, name="pace_cut_1", value=0.125)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)

    removed = reset_rule_thresholds(conn)

    assert removed == 3
    assert read_rule_thresholds(conn, price_series) == {"global": {}, "market": {}}
    assert read_rule_threshold_rows(conn, price_series) == []
    # Idempotent: a second reset has nothing left to forget.
    assert reset_rule_thresholds(conn) == 0


def test_reset_for_one_market_keeps_the_global_default(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """Resetting a market falls it back to the *global* value, not to the module default."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_cut_1", value=0.125)

    removed = reset_rule_thresholds(conn, series_id=price_series)

    assert removed == 2
    assert read_rule_thresholds(conn, price_series) == {
        "global": {"pace_drawdown": 0.1},
        "market": {},
    }


def test_resetting_an_unknown_market_is_a_no_op(conn: sqlite3.Connection) -> None:
    """Nothing to forget is 0, not an error and not a global reset."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)

    assert reset_rule_thresholds(conn, series_id="no-such-series") == 0
    assert read_rule_thresholds(conn, None)["global"] == {"pace_drawdown": 0.1}


def test_a_removed_series_takes_its_override_with_it(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """The FK cascade reaches the threshold table through the store's own API."""
    upsert_rule_threshold(conn, series_id=None, name="pace_drawdown", value=0.1)
    upsert_rule_threshold(conn, series_id=price_series, name="pace_drawdown", value=0.25)

    conn.execute("DELETE FROM series WHERE id = ?", (price_series,))

    assert read_rule_thresholds(conn, price_series) == {
        "global": {"pace_drawdown": 0.1},
        "market": {},
    }


def _v1_connection(db_path: Path) -> sqlite3.Connection:
    """Open a database that has only the v1 schema, as ``analyze`` may find one."""
    connection = connect(db_path)
    with transaction(connection):
        for statement in SCHEMA_V1:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")
    return connection


def test_a_v1_database_reads_as_all_defaults(db_path: Path) -> None:
    """A database predating the table reads as "no overrides" instead of raising.

    This is what keeps ``analyze`` read-only: it never calls ``init_db``, so on a v1 file it
    must still produce a pace read in which every threshold is the module's default.
    """
    connection = _v1_connection(db_path)
    try:
        assert has_rule_threshold_table(connection) is False

        assert read_rule_thresholds(connection, "sp500") == {"global": {}, "market": {}}
        assert read_rule_thresholds(connection, None) == {"global": {}, "market": {}}
        assert read_rule_threshold_rows(connection, "sp500") == []
    finally:
        connection.close()


def test_a_v1_database_can_reset_without_raising(db_path: Path) -> None:
    """There is nothing to forget on a v1 file, so a reset returns 0."""
    connection = _v1_connection(db_path)
    try:
        assert reset_rule_thresholds(connection) == 0
        assert reset_rule_thresholds(connection, series_id="sp500") == 0
    finally:
        connection.close()


def test_after_a_v2_migration_the_same_database_holds_thresholds(
    db_path: Path,
) -> None:
    """The v1 fallback is about the table, not about the file: migrate it and it writes."""
    connection = _v1_connection(db_path)
    try:
        assert has_rule_threshold_table(connection) is False

        init_db(connection)

        assert has_rule_threshold_table(connection) is True
        upsert_rule_threshold(connection, series_id=None, name="pace_drawdown", value=0.1)
        assert read_rule_thresholds(connection, None)["global"] == {"pace_drawdown": 0.1}
    finally:
        connection.close()


# --- user-added markets, version 4 ----------------------------------------------------------

ADDED = dt.datetime(2024, 1, 2, 9, 0, tzinfo=dt.UTC)
ADDED_LATER = dt.datetime(2024, 1, 3, 9, 0, tzinfo=dt.UTC)

SYMBOLS = {"yahoo": "^NEW", "stooq": "new.us"}
PRIORITY = ("yahoo", "bundled")


def _add_market(
    connection: sqlite3.Connection,
    *,
    series_id: str = "new_market",
    name: str = "New Market",
    created_at: dt.datetime = ADDED,
    min_years: int | None = 15,
) -> None:
    """Store one valid user market, the shape the add flow writes."""
    upsert_user_series(
        connection,
        series_id=series_id,
        name=name,
        asset_class="equity",
        measure="price",
        currency="USD",
        basis_hint="price",
        symbols=SYMBOLS,
        priority=PRIORITY,
        min_years=min_years,
        note="a market added from the form rather than written into the curated file",
        created_at=created_at,
    )


def test_a_user_series_round_trips_through_the_store(conn: sqlite3.Connection) -> None:
    """Every field comes back with its real type: a mapping, a tuple and a datetime."""
    _add_market(conn)

    (stored,) = read_user_series(conn)
    assert stored == UserSeriesRow(
        series_id="new_market",
        name="New Market",
        asset_class="equity",
        measure="price",
        currency="USD",
        basis_hint="price",
        symbols=SYMBOLS,
        priority=PRIORITY,
        min_years=15,
        note="a market added from the form rather than written into the curated file",
        created_at=ADDED,
    )
    assert isinstance(stored.symbols, dict)
    assert isinstance(stored.priority, tuple)


def test_a_crypto_user_series_keeps_its_absent_min_years(conn: sqlite3.Connection) -> None:
    """``None`` survives the round trip, which is the crypto shape the registry accepts."""
    upsert_user_series(
        conn,
        series_id="new_coin",
        name="New Coin",
        asset_class="crypto",
        measure="price",
        currency="USD",
        symbols={"yahoo": "NEW-USD"},
        priority=("yahoo",),
        note="a coin added from the form, which needs no years-of-history floor",
        min_years=None,
        created_at=ADDED,
    )

    (stored,) = read_user_series(conn)
    assert stored.min_years is None
    assert stored.basis_hint is None


def test_re_adding_a_market_updates_it_without_adding_a_row(conn: sqlite3.Connection) -> None:
    """The slug is the key: a second write updates in place and keeps ``created_at``.

    ``created_at`` is what answers "when was this market added", so a metadata edit must not
    rewrite it — and that is also what keeps the stored order stable across an edit.
    """
    _add_market(conn)

    _add_market(conn, name="Renamed Market", created_at=ADDED_LATER)

    (stored,) = read_user_series(conn)
    assert stored.name == "Renamed Market"
    assert stored.created_at == ADDED
    count = conn.execute("SELECT count(*) AS n FROM user_series").fetchone()
    assert count is not None
    assert int(count["n"]) == 1


def test_stored_markets_come_back_in_the_order_they_were_added(conn: sqlite3.Connection) -> None:
    """Oldest first, with the slug breaking a tie so the order never depends on rowid."""
    _add_market(conn, series_id="third", created_at=ADDED_LATER)
    _add_market(conn, series_id="second", created_at=ADDED)
    _add_market(conn, series_id="first", created_at=ADDED)

    assert [row.series_id for row in read_user_series(conn)] == ["first", "second", "third"]


def test_a_raw_duplicate_insert_is_refused_by_the_constraint(conn: sqlite3.Connection) -> None:
    """The refusal is the primary key's, not a read-then-write in the caller."""
    _add_market(conn)

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        conn.execute(
            "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
            " note, created_at)"
            " VALUES ('new_market', 'Other', 'equity', 'price', 'USD', '{}', '[]', 'other',"
            " '2024-01-04T00:00:00+00:00')"
        )


def test_an_unknown_measure_is_refused_before_it_reaches_the_schema(
    conn: sqlite3.Connection,
) -> None:
    """The store's sentence matches ``upsert_series``'s rather than a constraint error."""
    with pytest.raises(ValueError, match="measure must be 'price' or 'yield'"):
        upsert_user_series(
            conn,
            series_id="new_market",
            name="New Market",
            asset_class="equity",
            measure="total_return",
            currency="USD",
            symbols=SYMBOLS,
            priority=PRIORITY,
            note="a note that would otherwise be acceptable to the validator",
        )


def test_a_naive_created_at_is_refused(conn: sqlite3.Connection) -> None:
    """A naive stamp would sort against UTC stamps by local wall clock."""
    with pytest.raises(ValueError, match="created_at must be timezone-aware"):
        _add_market(conn, created_at=dt.datetime(2024, 1, 2, 9, 0))


def test_a_malformed_stored_symbols_value_raises_rather_than_guessing(
    conn: sqlite3.Connection,
) -> None:
    """A hand-written row that is not JSON surfaces as a ``ValueError`` naming the row."""
    conn.execute(
        "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
        " note, created_at)"
        " VALUES ('broken', 'Broken', 'equity', 'price', 'USD', 'not json', '[]', 'a note',"
        " '2024-01-02T00:00:00+00:00')"
    )

    with pytest.raises(ValueError, match="stored symbols for 'broken' is not valid JSON"):
        read_user_series(conn)


def test_a_stored_symbols_array_rather_than_an_object_raises(conn: sqlite3.Connection) -> None:
    """Valid JSON of the wrong shape is refused too, not quietly turned into a mapping."""
    conn.execute(
        "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
        " note, created_at)"
        " VALUES ('broken', 'Broken', 'equity', 'price', 'USD', '[\"yahoo\"]', '[]', 'a note',"
        " '2024-01-02T00:00:00+00:00')"
    )

    with pytest.raises(ValueError, match="is not a source-to-symbol object"):
        read_user_series(conn)


# --- app settings, version 4 ----------------------------------------------------------------


def test_a_setting_round_trips_and_an_absent_one_is_none(conn: sqlite3.Connection) -> None:
    """Reading an unset key is ``None``, never a raise, and the whole set omits it."""
    upsert_setting(conn, key="backtest", value='{"years": 10}', updated_at=ADDED)

    assert read_setting(conn, "backtest") == '{"years": 10}'
    assert read_setting(conn, "no_such_setting") is None
    assert read_settings(conn) == {"backtest": '{"years": 10}'}


def test_rewriting_a_setting_replaces_the_value_and_its_stamp(conn: sqlite3.Connection) -> None:
    """The key is the primary key: a second write updates in place and refreshes ``updated_at``."""
    upsert_setting(conn, key="backtest", value="first", updated_at=ADDED)

    upsert_setting(conn, key="backtest", value="second", updated_at=ADDED_LATER)

    assert read_settings(conn) == {"backtest": "second"}
    row = conn.execute("SELECT updated_at FROM app_setting WHERE key = 'backtest'").fetchone()
    assert row is not None
    assert str(row["updated_at"]) == ADDED_LATER.isoformat()


def test_settings_are_stored_as_opaque_strings(conn: sqlite3.Connection) -> None:
    """The store has no opinion about a value's format; the caller owns what it means."""
    upsert_setting(conn, key="a", value="10")
    upsert_setting(conn, key="b", value='{"years": 10}')

    assert read_settings(conn) == {"a": "10", "b": '{"years": 10}'}


def test_a_naive_updated_at_is_refused(conn: sqlite3.Connection) -> None:
    """Same refusal as ``upsert_user_series``, for the same ordering reason."""
    with pytest.raises(ValueError, match="updated_at must be timezone-aware"):
        upsert_setting(
            conn, key="backtest", value="x", updated_at=dt.datetime(2024, 1, 2, 9, 0)
        )


# --- the version-4 tables on a pre-v4 file --------------------------------------------------


def test_a_v1_database_reads_as_nothing_stored(db_path: Path) -> None:
    """A file that predates both tables answers "nothing stored" instead of raising.

    ``analyze`` opens a database read-only and never calls ``init_db``, so this is what keeps that
    path answering defaults rather than failing on a missing table.
    """
    connection = _v1_connection(db_path)
    try:
        assert has_user_series_table(connection) is False
        assert has_app_setting_table(connection) is False

        assert read_user_series(connection) == []
        assert read_settings(connection) == {}
        assert read_setting(connection, "backtest") is None
    finally:
        connection.close()


def test_after_a_v4_migration_the_same_database_holds_markets_and_settings(
    db_path: Path,
) -> None:
    """The fallback is about the table, not the file: migrate it and both write."""
    connection = _v1_connection(db_path)
    try:
        assert has_user_series_table(connection) is False

        init_db(connection)

        assert has_user_series_table(connection) is True
        assert has_app_setting_table(connection) is True
        _add_market(connection)
        upsert_setting(connection, key="backtest", value="stored", updated_at=ADDED)
        assert [row.series_id for row in read_user_series(connection)] == ["new_market"]
        assert read_settings(connection) == {"backtest": "stored"}
    finally:
        connection.close()

