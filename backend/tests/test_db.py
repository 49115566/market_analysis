"""Schema, pragmas and the version guard in app.db."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import (
    SCHEMA_V1,
    SCHEMA_VERSION,
    SchemaVersionError,
    connect,
    init_db,
    transaction,
)

EXPECTED_TABLES = {"observations", "refresh_runs", "series", "series_flag", "series_health"}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row["name"])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _user_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    assert row is not None
    return int(row[0])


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


def _apply_schema(connection: sqlite3.Connection, statements: tuple[str, ...]) -> None:
    """Apply statements and bump the version in one transaction, as init_db does."""
    with transaction(connection):
        for statement in statements:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")


def test_failed_init_leaves_no_schema_and_version_zero(db_path: Path) -> None:
    """A schema step that raises rolls back the tables *and* the version bump."""
    bad_schema = (SCHEMA_V1[0], "CREATE TABLE broken (nope NOT A TYPE) STRICT")
    connection = connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            _apply_schema(connection, bad_schema)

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
