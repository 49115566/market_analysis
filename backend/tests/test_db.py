"""Schema, pragmas, the version guard and the v1 -> v2 migration in app.db."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import (
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_VERSION,
    SchemaVersionError,
    connect,
    init_db,
    transaction,
)

EXPECTED_TABLES = {
    "observations",
    "refresh_runs",
    "rule_threshold",
    "series",
    "series_flag",
    "series_health",
}

# The version the previous build wrote. Spelled out rather than derived, so this file keeps
# describing the real v1 file after a future bump instead of quietly testing nothing.
V1 = 1


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row["name"])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _user_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    assert row is not None
    return int(row[0])


def _indexes(conn: sqlite3.Connection) -> dict[str, str]:
    """Return ``rule_threshold``'s indexes as name -> defining SQL."""
    return {
        str(row["name"]): str(row["sql"] or "")
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master"
            " WHERE type = 'index' AND tbl_name = 'rule_threshold'"
        )
    }


def test_init_db_creates_the_schema(conn: sqlite3.Connection) -> None:
    """A fresh database gets every table of the schema and the current version."""
    assert _tables(conn) >= EXPECTED_TABLES
    assert _user_version(conn) == SCHEMA_VERSION


def test_init_db_is_idempotent(conn: sqlite3.Connection) -> None:
    """Re-running init_db leaves the version and the table set unchanged."""
    before = _tables(conn)

    init_db(conn)

    assert _user_version(conn) == SCHEMA_VERSION
    assert _tables(conn) == before


def test_init_db_refuses_a_newer_schema(conn: sqlite3.Connection) -> None:
    """A database written by a newer build is refused, not silently downgraded."""
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1:d}")

    with pytest.raises(SchemaVersionError, match="newer than supported"):
        init_db(conn)


def test_the_two_partial_unique_indexes_are_what_defines_the_scopes(
    conn: sqlite3.Connection,
) -> None:
    """Both indexes exist and each names its WHERE clause.

    The predicate is the load-bearing part: ``UNIQUE (name)`` alone would admit one global
    row *per NULL*, and ``UNIQUE (series_id, name)`` alone admits any number of NULLs, so a
    test that only counted indexes would pass on a schema that does not constrain anything.
    """
    indexes = _indexes(conn)

    assert set(indexes) >= {"rule_threshold_global", "rule_threshold_series"}
    assert "(name) WHERE series_id IS NULL" in indexes["rule_threshold_global"]
    assert "(series_id, name) WHERE series_id IS NOT NULL" in indexes["rule_threshold_series"]


def test_a_global_and_a_market_row_for_one_name_coexist(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """The whole point of the split: an override does not replace the global default."""
    conn.execute(
        "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
        " VALUES (NULL, 'pace_drawdown', 0.1, '2024-01-02T00:00:00')"
    )
    conn.execute(
        "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
        " VALUES (?, 'pace_drawdown', 0.2, '2024-01-02T00:00:00')",
        (price_series,),
    )

    count = conn.execute("SELECT count(*) AS n FROM rule_threshold").fetchone()
    assert count is not None
    assert int(count["n"]) == 2


def test_a_second_global_row_for_one_name_is_refused(conn: sqlite3.Connection) -> None:
    """``rule_threshold_global`` makes "one global default per name" a constraint."""
    conn.execute(
        "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
        " VALUES (NULL, 'pace_drawdown', 0.1, '2024-01-02T00:00:00')"
    )

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        conn.execute(
            "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
            " VALUES (NULL, 'pace_drawdown', 0.2, '2024-01-02T00:00:00')"
        )


def test_a_second_market_row_for_one_name_is_refused(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """``rule_threshold_series`` makes "one override per market and name" a constraint."""
    conn.execute(
        "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
        " VALUES (?, 'pace_drawdown', 0.1, '2024-01-02T00:00:00')",
        (price_series,),
    )

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        conn.execute(
            "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
            " VALUES (?, 'pace_drawdown', 0.2, '2024-01-02T00:00:00')",
            (price_series,),
        )


def test_a_threshold_naming_an_unknown_series_is_refused(conn: sqlite3.Connection) -> None:
    """The foreign key stops an override becoming an orphan."""
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute(
            "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
            " VALUES ('no-such-series', 'pace_drawdown', 0.1, '2024-01-02T00:00:00')"
        )


def test_deleting_a_series_cascades_its_overrides_and_keeps_the_global_row(
    conn: sqlite3.Connection, price_series: str
) -> None:
    """A removed market takes its override with it; the global default is not a dependent."""
    conn.execute(
        "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
        " VALUES (NULL, 'pace_drawdown', 0.1, '2024-01-02T00:00:00')"
    )
    conn.execute(
        "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
        " VALUES (?, 'pace_drawdown', 0.2, '2024-01-02T00:00:00')",
        (price_series,),
    )

    conn.execute("DELETE FROM series WHERE id = ?", (price_series,))

    rows = conn.execute("SELECT series_id, name FROM rule_threshold").fetchall()
    assert [(row["series_id"], row["name"]) for row in rows] == [(None, "pace_drawdown")]


def test_strict_rejects_a_text_threshold_value(conn: sqlite3.Connection) -> None:
    """STRICT typing means a threshold cannot be smuggled in as text."""
    with pytest.raises(sqlite3.IntegrityError, match="cannot store TEXT value in REAL column"):
        conn.execute(
            "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
            " VALUES (NULL, 'pace_drawdown', 'not-a-number', '2024-01-02T00:00:00')"
        )


def _apply_schema(
    connection: sqlite3.Connection, statements: tuple[str, ...], *, version: int
) -> None:
    """Apply statements and bump the version in one transaction, as init_db does."""
    with transaction(connection):
        for statement in statements:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {version:d}")


def _v1_database(db_path: Path) -> sqlite3.Connection:
    """Return a connection to a database exactly as the previous build left it."""
    connection = connect(db_path)
    _apply_schema(connection, SCHEMA_V1, version=V1)
    return connection


def test_a_v1_database_migrates_to_v2(db_path: Path) -> None:
    """The v2 step runs on an existing file and keeps the data already in it."""
    connection = _v1_database(db_path)
    try:
        connection.execute(
            "INSERT INTO series (id, name, asset_class, measure, currency, created_at)"
            " VALUES ('sp500', 'S&P 500', 'equity', 'price', 'USD', '2024-01-02T00:00:00')"
        )
        connection.execute(
            "INSERT INTO observations (series_id, date, close, adj_close)"
            " VALUES ('sp500', '2024-01-02', 100.0, 100.0)"
        )
        assert "rule_threshold" not in _tables(connection)

        init_db(connection)

        assert _user_version(connection) == SCHEMA_VERSION
        assert _tables(connection) >= EXPECTED_TABLES
        assert set(_indexes(connection)) >= {"rule_threshold_global", "rule_threshold_series"}
        # The migration is additive: nothing stored before it is lost.
        kept = connection.execute("SELECT count(*) AS n FROM observations").fetchone()
        assert kept is not None
        assert int(kept["n"]) == 1
    finally:
        connection.close()


def test_migrating_a_v1_database_twice_changes_nothing(db_path: Path) -> None:
    """The v2 step is guarded by the version, so a second call is a no-op."""
    connection = _v1_database(db_path)
    try:
        init_db(connection)
        before = _tables(connection)

        init_db(connection)

        assert _tables(connection) == before
        assert _user_version(connection) == SCHEMA_VERSION
    finally:
        connection.close()


def test_a_failed_v2_step_leaves_the_v1_database_intact(db_path: Path) -> None:
    """A v2 statement that raises rolls back the new table *and* the version bump.

    The failure is forced by occupying one of the index names the v2 block creates; that
    makes the *second* v2 statement fail after the first has succeeded, which is the case a
    half-applied schema would otherwise leave behind.
    """
    connection = _v1_database(db_path)
    try:
        connection.execute("CREATE INDEX rule_threshold_global ON series (name)")

        with pytest.raises(sqlite3.OperationalError, match="already exists"):
            init_db(connection)

        assert _user_version(connection) == V1
        assert "rule_threshold" not in _tables(connection)
        assert set(_indexes(connection)) == set()
    finally:
        connection.close()


def test_the_v2_block_holds_the_table_and_both_indexes() -> None:
    """The block's shape is part of the contract: one table, two partial indexes."""
    assert len(SCHEMA_V2) == 3
    assert "CREATE TABLE rule_threshold" in SCHEMA_V2[0]
    assert "ON DELETE CASCADE" in SCHEMA_V2[0]
    assert "STRICT" in SCHEMA_V2[0]
    assert "WHERE series_id IS NULL" in SCHEMA_V2[1]
    assert "WHERE series_id IS NOT NULL" in SCHEMA_V2[2]


def test_failed_init_leaves_no_schema_and_version_zero(db_path: Path) -> None:
    """A schema step that raises rolls back the tables *and* the version bump."""
    bad_schema = (SCHEMA_V1[0], "CREATE TABLE broken (nope NOT A TYPE) STRICT")
    connection = connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            _apply_schema(connection, bad_schema, version=SCHEMA_VERSION)

        assert _user_version(connection) == 0
        assert _tables(connection) == set()
    finally:
        connection.close()


def test_strict_rejects_a_text_price(conn: sqlite3.Connection, price_series: str) -> None:
    """STRICT typing means a price cannot be smuggled in as text."""
    conn.execute("DELETE FROM observations")

    with pytest.raises(sqlite3.IntegrityError, match="cannot store TEXT value in REAL column"):
        conn.execute(
            "INSERT INTO observations (series_id, date, close, adj_close)"
            " VALUES (?, '2024-01-02', 'not-a-number', 'not-a-number')",
            (price_series,),
        )


def test_foreign_keys_cascade_on_a_reopened_connection(
    db_path: Path, conn: sqlite3.Connection, price_series: str
) -> None:
    """Deleting a series removes its dependent rows on a *new* connection.

    ``PRAGMA foreign_keys`` is per connection and never stored in the file, so this only
    holds if connect() sets it every time.
    """
    conn.execute(
        "INSERT INTO observations (series_id, date, close, adj_close)"
        " VALUES (?, '2024-01-02', 1.0, 1.0)",
        (price_series,),
    )
    conn.execute(
        "INSERT INTO series_flag (series_id, flag) VALUES (?, 'price_only')", (price_series,)
    )
    conn.execute(
        "INSERT INTO series_health (series_id, source) VALUES (?, 'yahoo')", (price_series,)
    )
    conn.execute(
        "INSERT INTO refresh_runs (started_at, status, mode)"
        " VALUES ('2024-01-02T00:00:00', 'ok', 'full')"
    )
    conn.close()

    reopened = connect(db_path)
    try:
        assert reopened.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        reopened.execute("DELETE FROM series WHERE id = ?", (price_series,))

        counts = reopened.execute(
            "SELECT (SELECT count(*) FROM observations) AS obs,"
            "       (SELECT count(*) FROM series_flag) AS flags,"
            "       (SELECT count(*) FROM series_health) AS health,"
            "       (SELECT count(*) FROM refresh_runs) AS runs"
        ).fetchone()
        assert counts is not None
        assert (counts["obs"], counts["flags"], counts["health"]) == (0, 0, 0)
        # The run log is history, not a dependent of the series, so it survives.
        assert counts["runs"] == 1
    finally:
        reopened.close()


def test_wal_mode_is_on_for_a_file_database(conn: sqlite3.Connection) -> None:
    """The database is file-backed, so the WAL pragma actually took effect."""
    row = conn.execute("PRAGMA journal_mode").fetchone()

    assert row is not None
    assert str(row[0]).lower() == "wal"
