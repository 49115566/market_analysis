"""Schema, pragmas, the version guard and the v1 -> v2 -> v3 -> v4 migrations in app.db."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.db import (
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_V3,
    SCHEMA_V4,
    SCHEMA_VERSION,
    SchemaVersionError,
    connect,
    init_db,
    transaction,
)

EXPECTED_TABLES = {
    "app_setting",
    "observations",
    "provider_key",
    "refresh_runs",
    "rule_threshold",
    "series",
    "series_flag",
    "series_health",
    "user_series",
}

# The versions the previous builds wrote. Spelled out rather than derived, so this file keeps
# describing the real v1, v2 and v3 files after a future bump instead of quietly testing nothing.
V1 = 1
V2 = 2
V3 = 3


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


def _v2_database(db_path: Path) -> sqlite3.Connection:
    """Return a connection to a database exactly as the phase-4 build left it (version 2)."""
    connection = connect(db_path)
    _apply_schema(connection, SCHEMA_V1 + SCHEMA_V2, version=V2)
    return connection


def _v3_database(db_path: Path) -> sqlite3.Connection:
    """Return a connection to a database exactly as the phase-7 build left it (version 3)."""
    connection = connect(db_path)
    _apply_schema(connection, SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3, version=V3)
    return connection


def test_a_v1_database_migrates_to_the_current_version(db_path: Path) -> None:
    """Every later step runs on an existing file and keeps the data already in it."""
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
        assert "provider_key" not in _tables(connection)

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


def test_a_v2_database_migrates_to_v3_with_every_earlier_row_intact(db_path: Path) -> None:
    """The v3 step is additive: one new table, and the thresholds and bars survive it.

    This is plan R14's mitigation as an assertion. The v3 block creates a table and runs no ALTER,
    so the interesting question is not whether ``provider_key`` appears — it is whether the rows a
    phase-4 database already holds are still there with their values unchanged.
    """
    connection = _v2_database(db_path)
    try:
        connection.execute(
            "INSERT INTO series (id, name, asset_class, measure, currency, created_at)"
            " VALUES ('sp500', 'S&P 500', 'equity', 'price', 'USD', '2024-01-02T00:00:00')"
        )
        connection.execute(
            "INSERT INTO observations (series_id, date, close, adj_close)"
            " VALUES ('sp500', '2024-01-02', 100.0, 101.5)"
        )
        connection.execute(
            "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
            " VALUES (NULL, 'pace_drawdown', 0.2, '2024-01-02T00:00:00')"
        )
        assert "provider_key" not in _tables(connection)
        assert _user_version(connection) == V2

        init_db(connection)

        assert _user_version(connection) == SCHEMA_VERSION
        assert "provider_key" in _tables(connection)
        threshold = connection.execute(
            "SELECT name, value FROM rule_threshold WHERE series_id IS NULL"
        ).fetchone()
        assert threshold is not None
        assert (str(threshold["name"]), float(threshold["value"])) == ("pace_drawdown", 0.2)
        bar = connection.execute("SELECT close, adj_close FROM observations").fetchone()
        assert bar is not None
        assert (float(bar["close"]), float(bar["adj_close"])) == (100.0, 101.5)
        # Nothing was stored in the new table by the migration itself.
        stored = connection.execute("SELECT count(*) AS n FROM provider_key").fetchone()
        assert stored is not None
        assert int(stored["n"]) == 0
    finally:
        connection.close()


def test_migrating_a_v2_database_twice_changes_nothing(db_path: Path) -> None:
    """``init_db`` is idempotent: a second call touches nothing at all."""
    connection = _v2_database(db_path)
    try:
        init_db(connection)
        before = _tables(connection)

        init_db(connection)

        assert _tables(connection) == before
        assert _user_version(connection) == SCHEMA_VERSION
    finally:
        connection.close()


def test_the_v3_block_holds_exactly_the_provider_key_table() -> None:
    """Plan D12: the bump adds one table and nothing else, and its shape is the contract."""
    block = " ".join(SCHEMA_V3[0].split())
    assert len(SCHEMA_V3) == 1
    assert "CREATE TABLE provider_key" in block
    assert "STRICT" in block
    assert "provider TEXT PRIMARY KEY" in block
    assert "key TEXT NOT NULL" in block
    assert "added_at TEXT NOT NULL" in block


# --- version 4: the user-added market and the app setting ----------------------------------


def test_a_v3_database_migrates_to_v4_with_every_earlier_row_intact(db_path: Path) -> None:
    """The v4 step is additive: two new tables, and nothing already stored moves.

    The interesting question is not whether the tables appear — it is whether a phase-7 database's
    rows survive it, so a ``series`` row, a bar, a threshold and a provider key are all written
    first and all read back unchanged.
    """
    connection = _v3_database(db_path)
    try:
        connection.execute(
            "INSERT INTO series (id, name, asset_class, measure, currency, created_at)"
            " VALUES ('sp500', 'S&P 500', 'equity', 'price', 'USD', '2024-01-02T00:00:00')"
        )
        connection.execute(
            "INSERT INTO observations (series_id, date, close, adj_close)"
            " VALUES ('sp500', '2024-01-02', 100.0, 101.5)"
        )
        connection.execute(
            "INSERT INTO rule_threshold (series_id, name, value, updated_at)"
            " VALUES (NULL, 'pace_drawdown', 0.2, '2024-01-02T00:00:00')"
        )
        connection.execute(
            "INSERT INTO provider_key (provider, key, added_at)"
            " VALUES ('fred', 'first-key-value', '2024-01-02T00:00:00+00:00')"
        )
        assert "user_series" not in _tables(connection)
        assert "app_setting" not in _tables(connection)
        assert _user_version(connection) == V3

        init_db(connection)

        assert _user_version(connection) == SCHEMA_VERSION
        assert _tables(connection) >= EXPECTED_TABLES
        bar = connection.execute("SELECT close, adj_close FROM observations").fetchone()
        assert bar is not None
        assert (float(bar["close"]), float(bar["adj_close"])) == (100.0, 101.5)
        threshold = connection.execute(
            "SELECT name, value FROM rule_threshold WHERE series_id IS NULL"
        ).fetchone()
        assert threshold is not None
        assert (str(threshold["name"]), float(threshold["value"])) == ("pace_drawdown", 0.2)
        key = connection.execute("SELECT provider, key FROM provider_key").fetchone()
        assert key is not None
        assert (str(key["provider"]), str(key["key"])) == ("fred", "first-key-value")
        # Nothing was stored in either new table by the migration itself.
        stored = connection.execute(
            "SELECT (SELECT count(*) FROM user_series) AS series,"
            "       (SELECT count(*) FROM app_setting) AS settings"
        ).fetchone()
        assert stored is not None
        assert (int(stored["series"]), int(stored["settings"])) == (0, 0)
    finally:
        connection.close()


def test_the_v4_block_holds_exactly_the_user_series_and_app_setting_tables() -> None:
    """Plan D2: the bump adds two tables and nothing else, and their shape is the contract.

    The statement order is load-bearing too: ``user_series`` comes first, which is what lets the
    failed-step test below occupy ``app_setting`` and make the *second* statement fail after the
    first has succeeded.
    """
    assert len(SCHEMA_V4) == 2
    series_block = " ".join(SCHEMA_V4[0].split())
    setting_block = " ".join(SCHEMA_V4[1].split())
    assert "CREATE TABLE user_series" in series_block
    assert "STRICT" in series_block
    assert "id TEXT PRIMARY KEY" in series_block
    assert "symbols TEXT NOT NULL" in series_block
    assert "priority TEXT NOT NULL" in series_block
    assert "note TEXT NOT NULL" in series_block
    # The measure is the one closed set the schema enforces, matching the ``series`` table's.
    assert "CHECK (measure IN ('price', 'yield'))" in series_block
    # ``asset_class`` is the registry's vocabulary, so the schema deliberately has no opinion.
    assert "asset_class TEXT NOT NULL," in series_block
    assert "CREATE TABLE app_setting" in setting_block
    assert "STRICT" in setting_block
    assert "key TEXT PRIMARY KEY" in setting_block
    assert "value TEXT NOT NULL" in setting_block
    assert "updated_at TEXT NOT NULL" in setting_block


def test_migrating_a_v3_database_twice_changes_nothing(db_path: Path) -> None:
    """``init_db`` is idempotent: a second call at version 4 touches nothing at all."""
    connection = _v3_database(db_path)
    try:
        init_db(connection)
        before = _tables(connection)

        init_db(connection)

        assert _tables(connection) == before
        assert _user_version(connection) == SCHEMA_VERSION
    finally:
        connection.close()


def test_a_failed_v4_step_leaves_the_v3_database_intact(db_path: Path) -> None:
    """A v4 statement that raises rolls back the new table *and* the version bump.

    The failure is forced by occupying the ``app_setting`` name first, so the *second* v4 statement
    fails after the first has succeeded — the case a half-applied schema would otherwise leave
    behind. The pre-existing table must survive, and ``user_series`` must not.
    """
    connection = _v3_database(db_path)
    try:
        connection.execute("CREATE TABLE app_setting (squatter TEXT)")

        with pytest.raises(sqlite3.OperationalError, match="already exists"):
            init_db(connection)

        assert _user_version(connection) == V3
        assert "user_series" not in _tables(connection)
        # The table that forced the failure is untouched, so nothing was half-applied over it.
        squatter = connection.execute("SELECT count(*) AS n FROM app_setting").fetchone()
        assert squatter is not None
        assert int(squatter["n"]) == 0
    finally:
        connection.close()


def test_a_user_series_row_needs_no_series_row_to_point_at(conn: sqlite3.Connection) -> None:
    """No foreign key to ``series``: a market whose bars never landed is still a stored market.

    The "flagged, never silently dropped" outcome a never-landed market has. A ``rule_threshold``
    override is a *dependent* and cascades; a user market is the parent fact, so the schema must
    let the row exist before anything references it.
    """
    conn.execute(
        "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
        " note, created_at)"
        " VALUES ('new_market', 'New Market', 'equity', 'price', 'USD', '{\"yahoo\": \"^NEW\"}',"
        " '[\"yahoo\"]', 'a market whose first fetch has not landed yet',"
        " '2024-01-02T00:00:00+00:00')"
    )

    stored = conn.execute("SELECT count(*) AS n FROM user_series").fetchone()
    assert stored is not None
    assert int(stored["n"]) == 1


def test_a_second_user_series_row_for_one_slug_is_refused(conn: sqlite3.Connection) -> None:
    """``id`` is the primary key, which is what makes a re-add a single upsert."""
    conn.execute(
        "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
        " note, created_at)"
        " VALUES ('new_market', 'New Market', 'equity', 'price', 'USD', '{}', '[]', 'a note',"
        " '2024-01-02T00:00:00+00:00')"
    )

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        conn.execute(
            "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
            " note, created_at)"
            " VALUES ('new_market', 'Other', 'equity', 'price', 'USD', '{}', '[]', 'other',"
            " '2024-01-03T00:00:00+00:00')"
        )


def test_user_series_refuses_an_unknown_measure(conn: sqlite3.Connection) -> None:
    """The ``measure`` CHECK is the schema keeping the analysis layer's closed set closed."""
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute(
            "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
            " note, created_at)"
            " VALUES ('new_market', 'New Market', 'equity', 'total_return', 'USD', '{}', '[]',"
            " 'a note', '2024-01-02T00:00:00+00:00')"
        )


def test_app_setting_holds_one_row_per_key(conn: sqlite3.Connection) -> None:
    """``key`` is the primary key, which is what makes a setting write a single upsert."""
    conn.execute(
        "INSERT INTO app_setting (key, value, updated_at)"
        " VALUES ('backtest', 'first', '2024-01-02T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO app_setting (key, value, updated_at)"
        " VALUES ('backtest', 'second', '2024-01-03T00:00:00+00:00')"
        " ON CONFLICT (key) DO UPDATE SET"
        " value = excluded.value, updated_at = excluded.updated_at"
    )

    rows = conn.execute("SELECT key, value FROM app_setting").fetchall()
    assert [(str(row["key"]), str(row["value"])) for row in rows] == [("backtest", "second")]


def test_provider_key_holds_one_row_per_provider(conn: sqlite3.Connection) -> None:
    """``provider`` is the primary key, which is what makes add-or-replace a single upsert."""
    conn.execute(
        "INSERT INTO provider_key (provider, key, added_at)"
        " VALUES ('fred', 'first-key-value', '2024-01-02T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO provider_key (provider, key, added_at)"
        " VALUES ('fred', 'second-key-value', '2024-01-03T00:00:00+00:00')"
        " ON CONFLICT (provider) DO UPDATE SET"
        " key = excluded.key, added_at = excluded.added_at"
    )

    rows = conn.execute("SELECT provider, key FROM provider_key").fetchall()
    assert [(str(row["provider"]), str(row["key"])) for row in rows] == [
        ("fred", "second-key-value")
    ]


def test_strict_rejects_a_null_provider_key(conn: sqlite3.Connection) -> None:
    """STRICT plus NOT NULL: a key row cannot be a provider with no key."""
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        conn.execute(
            "INSERT INTO provider_key (provider, key, added_at)"
            " VALUES ('fred', NULL, '2024-01-02T00:00:00+00:00')"
        )


def test_migrating_a_v1_database_twice_changes_nothing(db_path: Path) -> None:
    """The steps are guarded by the version, so a second call is a no-op."""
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


def test_a_connection_may_be_touched_by_a_second_thread(db_path: Path) -> None:
    """A connection opened here can be read and closed on another thread.

    ``check_same_thread=False`` in :func:`connect` exists for a measured failure, not for
    convenience: FastAPI runs a sync generator dependency's ``next()``, the endpoint body and its
    ``finally`` on whichever anyio worker threads are free, so under load one request's connection
    is created, read and closed on three different threads. With ``sqlite3``'s default guard that
    produced 54 ``500``s out of 60 concurrent reads against the e2e database (phase 9's browser
    suite was the first thing in the repository to ask for that many at once), each with
    ``ProgrammingError: SQLite objects created in a thread can only be used in that same thread``.

    The handoff is sequential rather than concurrent — that is the property this asserts, and it is
    why lifting the guard takes nothing away.
    """
    connection = connect(db_path)
    init_db(connection)

    def read_and_close() -> tuple[str, ...]:
        try:
            rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            return tuple(str(row["name"]) for row in rows)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        names = pool.submit(read_and_close).result()

    assert "observations" in names
