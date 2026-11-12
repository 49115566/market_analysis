"""SQLite mechanism: connections, pragmas, the schema and its version guard.

Only mechanism lives here. Typed reads and writes of observations and health records are
``app.ingest.store``'s job, so this module never grows an opinion about markets.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Bump this and add a matching block in _migrate() when the schema changes. Phase 2 needed
# one version; later phases key their changes off this integer instead of rewriting db.py.
# Version 2 adds the rule_threshold table, so a v1 database still opens and migrates. Version 3
# adds the provider_key table, so a v2 database still opens and migrates.
SCHEMA_VERSION = 3

# Five seconds is long enough for a concurrent reader to finish and short enough that a
# genuinely stuck writer fails with "database is locked" rather than hanging a refresh.
BUSY_TIMEOUT_MS = 5000

# One statement per entry, applied inside a single BEGIN IMMEDIATE by init_db(). This is
# deliberately not executescript(): that implicitly commits, which would let a half-applied
# schema carry a bumped user_version.
SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE series (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        asset_class TEXT NOT NULL,
        measure     TEXT NOT NULL CHECK (measure IN ('price', 'yield')),
        currency    TEXT NOT NULL,
        basis_hint  TEXT,
        created_at  TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE observations (
        series_id TEXT NOT NULL REFERENCES series (id) ON DELETE CASCADE,
        date      TEXT NOT NULL,
        close     REAL NOT NULL,
        adj_close REAL NOT NULL,
        PRIMARY KEY (series_id, date)
    ) STRICT, WITHOUT ROWID
    """,
    """
    CREATE TABLE refresh_runs (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at    TEXT NOT NULL,
        finished_at   TEXT,
        status        TEXT NOT NULL
                      CHECK (status IN ('running', 'ok', 'partial', 'failed')),
        mode          TEXT NOT NULL CHECK (mode IN ('full', 'incremental', 'offline')),
        series_total  INTEGER NOT NULL DEFAULT 0,
        series_ok     INTEGER NOT NULL DEFAULT 0,
        series_failed INTEGER NOT NULL DEFAULT 0,
        note          TEXT
    ) STRICT
    """,
    """
    CREATE TABLE series_health (
        series_id           TEXT PRIMARY KEY REFERENCES series (id) ON DELETE CASCADE,
        source              TEXT NOT NULL,
        rows                INTEGER NOT NULL DEFAULT 0,
        first_date          TEXT,
        last_date           TEXT,
        gap_count           INTEGER NOT NULL DEFAULT 0,
        worst_gap_days      INTEGER,
        basis               TEXT,
        currency            TEXT,
        last_run_id         INTEGER REFERENCES refresh_runs (id) ON DELETE SET NULL,
        last_refresh_at     TEXT,
        last_refresh_status TEXT
    ) STRICT
    """,
    """
    CREATE TABLE series_flag (
        series_id TEXT NOT NULL REFERENCES series (id) ON DELETE CASCADE,
        flag      TEXT NOT NULL,
        PRIMARY KEY (series_id, flag)
    ) STRICT, WITHOUT ROWID
    """,
)

# Version 2: the tunable rule thresholds. One table covers both scopes — a NULL series_id is
# the global default, a non-NULL one is that market's override — because the two partial
# unique indexes below make each scope a real constraint rather than a convention. A plain
# UNIQUE (name) would admit one global row *per NULL*, and a plain UNIQUE (series_id, name)
# admits many NULLs; only the WHERE clause says what the key actually is. The FK cascade is
# deliberate: an override naming a series that is later removed disappears with it, while the
# global row (series_id NULL) is never a dependent of anything and survives.
SCHEMA_V2: tuple[str, ...] = (
    """
    CREATE TABLE rule_threshold (
        series_id  TEXT REFERENCES series (id) ON DELETE CASCADE,
        name       TEXT NOT NULL,
        value      REAL NOT NULL,
        updated_at TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE UNIQUE INDEX rule_threshold_global
        ON rule_threshold (name) WHERE series_id IS NULL
    """,
    """
    CREATE UNIQUE INDEX rule_threshold_series
        ON rule_threshold (series_id, name) WHERE series_id IS NOT NULL
    """,
)

# Version 3: one row per provider, holding that provider's API key in plaintext. This is the one
# table in the schema whose contents are a credential, and it is deliberately the only one D12's
# backward-compatible bump adds. Three things about it:
#
# * ``provider`` is the primary key, so "one key per provider" is a constraint rather than a
#   convention, and storing a replacement is a single ``ON CONFLICT (provider) DO UPDATE`` — no
#   read-then-write in the caller, and no window in which the provider has no key.
# * ``added_at`` is the stamp of the *current* key, so a replace refreshes it: it answers "when did
#   this key start being the one in force", which is the question a settings screen asks.
# * ``STRICT`` for the same reason as every other table here, and no foreign key because a provider
#   is a source name (:data:`app.sources.SOURCE_NAMES`), not a registry series.
#
# The file's permissions are the real boundary for this table, and ``app.keystore`` is what sets
# them. Nothing in the schema can make an unencrypted local file safe for a hostile local user; see
# the README section D5 asks for, and plan §6 V8, which states this as a reduction rather than an
# elimination.
SCHEMA_V3: tuple[str, ...] = (
    """
    CREATE TABLE provider_key (
        provider TEXT PRIMARY KEY,
        key      TEXT NOT NULL,
        added_at TEXT NOT NULL
    ) STRICT
    """,
)

# A pragma cannot take a bound parameter, so the version is interpolated from a module
# constant that is an int and is never user input.
SET_USER_VERSION = f"PRAGMA user_version = {SCHEMA_VERSION:d}"


class SchemaVersionError(RuntimeError):
    """The database was written by a newer build than this one understands."""


def connect(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path``, creating its directory, and set the per-connection pragmas.

    ``isolation_level=None`` puts the connection in autocommit mode so transactions are
    explicit (see :func:`transaction`). Every pragma here is per connection and none of
    them are stored in the file, so a connection opened any other way — for example by a
    future CLI — must come through this function or lose them.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    # WAL survives in the file, unlike the pragmas below it; the rest are per connection.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS:d}")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create or migrate the schema, or do nothing if it is already current.

    Idempotent by design: a second call on a current database changes nothing at all.
    A database newer than :data:`SCHEMA_VERSION` is refused rather than downgraded.
    """
    version = _user_version(conn)
    if version == SCHEMA_VERSION:
        return
    if version > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"database schema version {version} is newer than supported version "
            f"{SCHEMA_VERSION}; upgrade the application instead of downgrading the data"
        )
    with transaction(conn):
        _migrate(conn, version)
        conn.execute(SET_USER_VERSION)


def _migrate(conn: sqlite3.Connection, from_version: int) -> None:
    """Apply every schema step after ``from_version``; called inside the transaction.

    The steps are independent and each is guarded by its own integer, so a brand new
    database (``from_version == 0``) runs all of them in order and a v1 database runs only
    the v2 and v3 steps. A failing step rolls back the tables *and* the version bump, because
    the caller holds the whole thing in one transaction.
    """
    if from_version < 1:
        for statement in SCHEMA_V1:
            conn.execute(statement)
    if from_version < 2:
        for statement in SCHEMA_V2:
            conn.execute(statement)
    if from_version < 3:
        for statement in SCHEMA_V3:
            conn.execute(statement)


def _user_version(conn: sqlite3.Connection) -> int:
    """Return the file's ``user_version``, which SQLite keeps transactional."""
    row = conn.execute("PRAGMA user_version").fetchone()
    if row is None:  # pragma: no cover - PRAGMA user_version always returns one row
        return 0
    return int(row[0])


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run the block as one write transaction, rolling back if it raises.

    BEGIN IMMEDIATE takes the write lock up front, so two writers queue on busy_timeout
    instead of one failing halfway with a lock upgrade.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
