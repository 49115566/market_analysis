"""Typed, idempotent persistence: observations, health, flags, runs, thresholds, markets, settings.

Every raw ``sqlite3`` statement about market data lives here so ``app.db`` stays mechanism
and callers get dataclasses with real types instead of ``sqlite3.Row``.

The threshold functions store a name and a float and know nothing about what either means:
which names exist, what range a value may take and what a threshold decides are the analysis
layer's questions, and this module must not import them. In particular a value is *not*
validated here beyond being a finite real, so a caller has to validate before persisting.

The same division governs the two version-4 tables. A :class:`UserSeriesRow` is the entry a person
submitted as primitives — ``symbols`` as a mapping, ``priority`` as a tuple — and never a
:class:`app.ingest.registry.RegistryEntry`, because that dependency runs the other way: the registry
imports this module, so the slug pattern, the asset-class vocabulary and the note rule are checked
there, on read-back, and a row that fails them is reported as the registry's problem rather than
hidden here. :func:`upsert_setting` is string in, string out for the same reason: what a stored
value means is the caller's business.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from app.db import transaction

# The two scopes a stored threshold can live in, as the store spells them. This is the
# persistence vocabulary, not the rule vocabulary: ``global`` is a row with no series id and
# ``market`` is a row naming one, which is exactly what the two partial indexes in
# ``db.SCHEMA_V2`` make a constraint rather than a convention.
ThresholdScope = Literal["global", "market"]

# SQLite stores infinities happily and rejects NaN with a misleading NOT NULL error, so
# finiteness is enforced here, in Python, where the error can say what actually happened.
Real = Decimal | float | int


@dataclass(frozen=True)
class Observation:
    """One daily bar for one series."""

    date: dt.date
    close: float
    adj_close: float


@dataclass(frozen=True)
class SeriesHealth:
    """What a completed refresh knows about a series, as stored in ``series_health``."""

    series_id: str
    source: str
    rows: int
    first_date: dt.date | None
    last_date: dt.date | None
    gap_count: int
    worst_gap_days: int | None
    basis: str | None
    currency: str | None
    last_run_id: int | None
    last_refresh_at: dt.datetime | None
    last_refresh_status: str | None


@dataclass(frozen=True)
class RefreshRun:
    """A row of ``refresh_runs``; ``finished_at is None`` marks a run that never ended."""

    id: int
    started_at: dt.datetime
    finished_at: dt.datetime | None
    status: str
    mode: str
    series_total: int
    series_ok: int
    series_failed: int
    note: str | None


@dataclass(frozen=True)
class RuleThreshold:
    """One stored threshold value; ``series_id is None`` is the global default.

    ``name`` is a plain string rather than the analysis layer's closed literal, because this
    module deliberately knows no rule names: a value read out of the table is resolved
    against the vocabulary by the caller, and an unknown name stored by an older or newer
    build is reported there instead of being hidden here.
    """

    series_id: str | None
    name: str
    value: float
    updated_at: dt.datetime


_UPSERT_OBSERVATION = """
INSERT INTO observations (series_id, date, close, adj_close)
VALUES (?, ?, ?, ?)
ON CONFLICT (series_id, date) DO UPDATE SET
    close = excluded.close,
    adj_close = excluded.adj_close
"""


def upsert_series(
    conn: sqlite3.Connection,
    *,
    series_id: str,
    name: str,
    asset_class: str,
    measure: str,
    currency: str,
    basis_hint: str | None = None,
    created_at: dt.datetime | None = None,
) -> None:
    """Insert or update a series' registry metadata.

    Observations reference ``series.id``, so the parent row must exist before any bar is
    written; the registry loader calls this once per entry.
    """
    if measure not in ("price", "yield"):
        raise ValueError(f"measure must be 'price' or 'yield', got {measure!r}")
    stamp = dt.datetime.now(dt.UTC) if created_at is None else created_at
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO series (id, name, asset_class, measure, currency, basis_hint, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                name = excluded.name,
                asset_class = excluded.asset_class,
                measure = excluded.measure,
                currency = excluded.currency,
                basis_hint = excluded.basis_hint
            """,
            (series_id, name, asset_class, measure, currency, basis_hint, _to_iso_dt(stamp)),
        )


def upsert_observations(
    conn: sqlite3.Connection,
    series_id: str,
    rows: Iterable[tuple[dt.date, Real, Real]],
) -> int:
    """Write bars for one series idempotently and return how many were submitted.

    ``(series_id, date)`` is the key: re-submitting a date updates the stored ``close`` and
    ``adj_close`` in place (the newest value wins), so repeating an ingest leaves the table
    unchanged. Values are normalised to ``REAL`` here — a ``Decimal`` cannot be bound
    directly, and ``NaN``/``±inf`` are rejected rather than stored.
    """
    payload = [
        (series_id, _to_iso(day), _to_real(close, field="close"), _to_real(adj, field="adj_close"))
        for day, close, adj in rows
    ]
    if not payload:
        return 0
    with transaction(conn):
        conn.executemany(_UPSERT_OBSERVATION, payload)
    return len(payload)


def read_observations(
    conn: sqlite3.Connection,
    series_id: str,
    start: dt.date | None = None,
    end: dt.date | None = None,
) -> list[Observation]:
    """Return a series' bars in date order, inclusive at both range ends."""
    start_iso = None if start is None else _to_iso(start)
    end_iso = None if end is None else _to_iso(end)
    # One static statement with nullable bounds rather than assembled SQL: a missing bound
    # makes its clause true, so the same plan serves bounded and unbounded reads.
    cursor = conn.execute(
        """
        SELECT date, close, adj_close
          FROM observations
         WHERE series_id = ?
           AND (? IS NULL OR date >= ?)
           AND (? IS NULL OR date <= ?)
         ORDER BY date
        """,
        (series_id, start_iso, start_iso, end_iso, end_iso),
    )
    return [
        Observation(
            date=_from_iso(str(row["date"])),
            close=float(row["close"]),
            adj_close=float(row["adj_close"]),
        )
        for row in cursor
    ]


def last_observation_date(conn: sqlite3.Connection, series_id: str) -> dt.date | None:
    """Return the newest stored date for a series, or ``None`` when it holds no bars."""
    row = conn.execute(
        "SELECT max(date) AS last FROM observations WHERE series_id = ?", (series_id,)
    ).fetchone()
    if row is None or row["last"] is None:
        return None
    return _from_iso(str(row["last"]))


def count_observations(conn: sqlite3.Connection, series_id: str) -> int:
    """Return how many bars are stored for a series."""
    row = conn.execute(
        "SELECT count(*) AS n FROM observations WHERE series_id = ?", (series_id,)
    ).fetchone()
    return 0 if row is None else int(row["n"])


def upsert_health(conn: sqlite3.Connection, health: SeriesHealth) -> None:
    """Insert or replace one series' health record."""
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO series_health (
                series_id, source, rows, first_date, last_date, gap_count, worst_gap_days,
                basis, currency, last_run_id, last_refresh_at, last_refresh_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (series_id) DO UPDATE SET
                source = excluded.source,
                rows = excluded.rows,
                first_date = excluded.first_date,
                last_date = excluded.last_date,
                gap_count = excluded.gap_count,
                worst_gap_days = excluded.worst_gap_days,
                basis = excluded.basis,
                currency = excluded.currency,
                last_run_id = excluded.last_run_id,
                last_refresh_at = excluded.last_refresh_at,
                last_refresh_status = excluded.last_refresh_status
            """,
            (
                health.series_id,
                health.source,
                health.rows,
                _to_iso_optional(health.first_date),
                _to_iso_optional(health.last_date),
                health.gap_count,
                health.worst_gap_days,
                health.basis,
                health.currency,
                health.last_run_id,
                _to_iso_dt_optional(health.last_refresh_at),
                health.last_refresh_status,
            ),
        )


def read_health(conn: sqlite3.Connection, series_id: str) -> SeriesHealth | None:
    """Return a series' health record, or ``None`` if it has never been refreshed."""
    row = conn.execute("SELECT * FROM series_health WHERE series_id = ?", (series_id,)).fetchone()
    if row is None:
        return None
    return SeriesHealth(
        series_id=str(row["series_id"]),
        source=str(row["source"]),
        rows=int(row["rows"]),
        first_date=_from_iso_optional(row["first_date"]),
        last_date=_from_iso_optional(row["last_date"]),
        gap_count=int(row["gap_count"]),
        worst_gap_days=_to_int_optional(row["worst_gap_days"]),
        basis=_to_str_optional(row["basis"]),
        currency=_to_str_optional(row["currency"]),
        last_run_id=_to_int_optional(row["last_run_id"]),
        last_refresh_at=_from_iso_dt_optional(row["last_refresh_at"]),
        last_refresh_status=_to_str_optional(row["last_refresh_status"]),
    )


def replace_flags(conn: sqlite3.Connection, series_id: str, flags: Iterable[str]) -> None:
    """Set a series' flag set to exactly ``flags``, dropping any that stopped firing."""
    unique = sorted(set(flags))
    with transaction(conn):
        conn.execute("DELETE FROM series_flag WHERE series_id = ?", (series_id,))
        conn.executemany(
            "INSERT INTO series_flag (series_id, flag) VALUES (?, ?)",
            [(series_id, flag) for flag in unique],
        )


def read_flags(conn: sqlite3.Connection, series_id: str) -> list[str]:
    """Return a series' flags in sorted order."""
    return [
        str(row["flag"])
        for row in conn.execute(
            "SELECT flag FROM series_flag WHERE series_id = ? ORDER BY flag", (series_id,)
        )
    ]


def start_run(conn: sqlite3.Connection, *, mode: str, started_at: dt.datetime) -> int:
    """Open a refresh run and return its id; it stays ``running`` until ``finish_run``."""
    if mode not in ("full", "incremental", "offline"):
        raise ValueError(f"mode must be 'full', 'incremental' or 'offline', got {mode!r}")
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO refresh_runs (started_at, status, mode) VALUES (?, 'running', ?)",
            (_to_iso_dt(started_at), mode),
        )
        return int(cursor.lastrowid or 0)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    status: str,
    series_total: int = 0,
    series_ok: int = 0,
    series_failed: int = 0,
    note: str | None = None,
    finished_at: dt.datetime | None = None,
) -> None:
    """Close a refresh run with its outcome and per-series counts."""
    if status not in ("ok", "partial", "failed"):
        raise ValueError(f"status must be 'ok', 'partial' or 'failed', got {status!r}")
    stamp = dt.datetime.now(dt.UTC) if finished_at is None else finished_at
    with transaction(conn):
        conn.execute(
            """
            UPDATE refresh_runs
               SET finished_at = ?, status = ?, series_total = ?, series_ok = ?,
                   series_failed = ?, note = ?
             WHERE id = ?
            """,
            (
                _to_iso_dt(stamp),
                status,
                series_total,
                series_ok,
                series_failed,
                note,
                run_id,
            ),
        )


def read_run(conn: sqlite3.Connection, run_id: int) -> RefreshRun | None:
    """Return one refresh run, or ``None`` when the id is unknown."""
    row = conn.execute("SELECT * FROM refresh_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    return RefreshRun(
        id=int(row["id"]),
        started_at=_from_iso_dt(str(row["started_at"])),
        finished_at=_from_iso_dt_optional(row["finished_at"]),
        status=str(row["status"]),
        mode=str(row["mode"]),
        series_total=int(row["series_total"]),
        series_ok=int(row["series_ok"]),
        series_failed=int(row["series_failed"]),
        note=_to_str_optional(row["note"]),
    )


def open_runs(conn: sqlite3.Connection) -> Sequence[RefreshRun]:
    """Return runs that were never closed — the visible trace of a crashed ingest."""
    rows = conn.execute(
        "SELECT id FROM refresh_runs WHERE finished_at IS NULL ORDER BY id"
    ).fetchall()
    return [run for run in (read_run(conn, int(row["id"])) for row in rows) if run is not None]


# Keyed on the partial index each scope owns, so an upsert can never fall through to the
# other scope: the conflict target names the WHERE clause that defines the key, which is what
# makes "one global row per name" and "one row per (market, name)" separate constraints.
_UPSERT_GLOBAL_THRESHOLD = """
INSERT INTO rule_threshold (series_id, name, value, updated_at)
VALUES (NULL, ?, ?, ?)
ON CONFLICT (name) WHERE series_id IS NULL DO UPDATE SET
    value = excluded.value,
    updated_at = excluded.updated_at
"""

_UPSERT_MARKET_THRESHOLD = """
INSERT INTO rule_threshold (series_id, name, value, updated_at)
VALUES (?, ?, ?, ?)
ON CONFLICT (series_id, name) WHERE series_id IS NOT NULL DO UPDATE SET
    value = excluded.value,
    updated_at = excluded.updated_at
"""


def has_rule_threshold_table(conn: sqlite3.Connection) -> bool:
    """Return whether this database has the ``rule_threshold`` table at all.

    An explicit ``sqlite_master`` lookup rather than a ``try``/``except OperationalError``:
    a v1 database predates the table and must read as "everything at its default", while a
    genuinely corrupt one must still raise. The two are different facts and only a catalog
    query can tell them apart.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name = ?",
        ("rule_threshold",),
    ).fetchone()
    return row is not None and int(row["n"]) == 1


def read_rule_thresholds(
    conn: sqlite3.Connection, series_id: str | None
) -> dict[ThresholdScope, dict[str, float]]:
    """Return the stored overrides for one market, split into the two scopes.

    ``series_id`` is the market being read; its own rows go under ``market`` and the rows
    with no series id go under ``global``, which is the precedence order ``resolve`` applies.
    ``series_id=None`` reads the global scope alone, so a caller that has no market in hand
    still gets an answer.

    A database without the table — a v1 file that ``analyze`` opened read-only — returns two
    empty mappings instead of raising, which makes every threshold fall back to its module
    default. Neither mapping is ever ``None``, so callers need no nullable check.
    """
    empty: dict[ThresholdScope, dict[str, float]] = {"global": {}, "market": {}}
    if not has_rule_threshold_table(conn):
        return empty
    rows = conn.execute(
        """
        SELECT series_id, name, value
          FROM rule_threshold
         WHERE series_id IS NULL OR series_id = ?
         ORDER BY name
        """,
        (series_id,),
    )
    result: dict[ThresholdScope, dict[str, float]] = {"global": {}, "market": {}}
    for row in rows:
        # ``series_id`` NULL is the global scope; anything else the query returned is this
        # market's own row, because the WHERE clause admits no third possibility.
        scope: ThresholdScope = "global" if row["series_id"] is None else "market"
        result[scope][str(row["name"])] = float(row["value"])
    return result


def read_rule_threshold_rows(
    conn: sqlite3.Connection, series_id: str | None
) -> list[RuleThreshold]:
    """Return the stored rows as :class:`RuleThreshold` values, global scope first.

    ``read_rule_thresholds`` answers "what are the values, by scope", which is what resolving
    a threshold needs; this answers "which rows exist, set when, in which scope", which is
    what a settings screen shows and what ``RuleThreshold`` exists to type. A v1 database
    likewise reads as an empty list.
    """
    if not has_rule_threshold_table(conn):
        return []
    rows = conn.execute(
        """
        SELECT series_id, name, value, updated_at
          FROM rule_threshold
         WHERE series_id IS NULL OR series_id = ?
         ORDER BY series_id IS NULL DESC, name
        """,
        (series_id,),
    )
    return [
        RuleThreshold(
            series_id=None if row["series_id"] is None else str(row["series_id"]),
            name=str(row["name"]),
            value=float(row["value"]),
            updated_at=_from_iso_dt(str(row["updated_at"])),
        )
        for row in rows
    ]


def upsert_rule_threshold(
    conn: sqlite3.Connection,
    *,
    series_id: str | None,
    name: str,
    value: Real,
    updated_at: dt.datetime | None = None,
) -> None:
    """Insert or replace one threshold value in one scope.

    ``series_id=None`` writes the global default and any other id writes that market's
    override; the two coexist for the same name by construction. Setting a value twice
    updates the stored row rather than adding a second one, which is what makes the table's
    two partial unique indexes safe to rely on.

    A market id the ``series`` table does not know is refused by the foreign key, so an
    override can never be an orphan. ``updated_at`` defaults to now and is always rewritten,
    so the timestamp always says when the stored value was last set.
    """
    number = _to_real(value, field="value")
    stamp = dt.datetime.now(dt.UTC) if updated_at is None else updated_at
    with transaction(conn):
        if series_id is None:
            conn.execute(_UPSERT_GLOBAL_THRESHOLD, (name, number, _to_iso_dt(stamp)))
        else:
            conn.execute(_UPSERT_MARKET_THRESHOLD, (series_id, name, number, _to_iso_dt(stamp)))


def delete_rule_threshold(conn: sqlite3.Connection, *, series_id: str | None, name: str) -> bool:
    """Delete one stored threshold and report whether a row actually went away.

    ``True`` means an override was removed and the name now falls back to the next scope or
    to its module default; ``False`` means there was nothing to remove, which lets a reset
    command say "unchanged" instead of claiming an edit it did not make.
    """
    with transaction(conn):
        cursor = conn.execute(
            "DELETE FROM rule_threshold WHERE series_id IS ? AND name = ?", (series_id, name)
        )
        return cursor.rowcount > 0


def reset_rule_thresholds(conn: sqlite3.Connection, *, series_id: str | None = None) -> int:
    """Delete stored overrides and return how many rows were removed.

    With no ``series_id`` every row goes, global and per-market alike: that is "reset to
    defaults in one click", after which every threshold is the module's own default. With a
    ``series_id`` only that market's rows go, so the market falls back to the *global* value
    rather than skipping it — "forget this market's overrides" is not "forget the global
    default", and the return value distinguishes the two cases for the caller.

    A database without the table has no overrides to forget, so it returns 0 rather than
    raising, matching ``read_rule_thresholds``'s v1 behaviour.
    """
    if not has_rule_threshold_table(conn):
        return 0
    with transaction(conn):
        if series_id is None:
            cursor = conn.execute("DELETE FROM rule_threshold")
        else:
            cursor = conn.execute("DELETE FROM rule_threshold WHERE series_id = ?", (series_id,))
        return cursor.rowcount


# --- the version-4 tables: user-added markets and app settings ------------------------------


@dataclass(frozen=True)
class UserSeriesRow:
    """One market a person added, as stored in ``user_series``.

    ``series_id`` rather than ``id`` so it cannot be mistaken for a
    :class:`~app.ingest.registry.RegistryEntry` field, and no such entry here at all: this module
    may not import the registry (module docstring), so a stored market is typed as primitives and
    the registry rebuilds its own type when it validates the row.

    ``symbols`` is already a mapping and ``priority`` already a tuple, because the two JSON columns
    are parsed at this boundary and nowhere else — no caller can see the raw TEXT.
    """

    series_id: str
    name: str
    asset_class: str
    measure: str
    currency: str
    basis_hint: str | None
    symbols: dict[str, str]
    priority: tuple[str, ...]
    min_years: int | None
    note: str
    created_at: dt.datetime


# ``created_at`` is deliberately absent from the DO UPDATE list: it answers "when was this market
# added", so a later metadata edit must not rewrite it. That is also what keeps
# ``read_user_series``'s ordering stable across an edit.
_UPSERT_USER_SERIES = """
INSERT INTO user_series (
    id, name, asset_class, measure, currency, basis_hint, symbols, priority, min_years, note,
    created_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (id) DO UPDATE SET
    name = excluded.name,
    asset_class = excluded.asset_class,
    measure = excluded.measure,
    currency = excluded.currency,
    basis_hint = excluded.basis_hint,
    symbols = excluded.symbols,
    priority = excluded.priority,
    min_years = excluded.min_years,
    note = excluded.note
"""


def upsert_user_series(
    conn: sqlite3.Connection,
    *,
    series_id: str,
    name: str,
    asset_class: str,
    measure: str,
    currency: str,
    symbols: Mapping[str, str],
    priority: Sequence[str],
    note: str,
    basis_hint: str | None = None,
    min_years: int | None = None,
    created_at: dt.datetime | None = None,
) -> None:
    """Insert or update one user-added market, keyed by ``series_id``.

    ``upsert_series``'s counterpart for a market the curated file does not list. Nothing about the
    slug, the asset class or the note is checked here: those are the registry's rules and it
    re-validates every stored row on read-back, which is what makes a hand-edited row a reported
    problem rather than a market that quietly differs from a curated one.

    ``measure`` is the exception, and only because the schema carries a ``CHECK`` for it: refusing
    it here gives the same sentence ``upsert_series`` gives instead of a constraint error. The value
    is not otherwise validated — a caller has to validate before persisting, as with a threshold.
    """
    if measure not in ("price", "yield"):
        raise ValueError(f"measure must be 'price' or 'yield', got {measure!r}")
    stamp = dt.datetime.now(dt.UTC) if created_at is None else created_at
    _require_aware(stamp, field="created_at")
    with transaction(conn):
        conn.execute(
            _UPSERT_USER_SERIES,
            (
                series_id,
                name,
                asset_class,
                measure,
                currency,
                basis_hint,
                _dump_json(symbols),
                _dump_json(list(priority)),
                min_years,
                note,
                _to_iso_dt(stamp),
            ),
        )


def read_user_series(conn: sqlite3.Connection) -> list[UserSeriesRow]:
    """Return every stored user-added market, oldest first, with ``id`` breaking a tie.

    That order is the order the registry appends them in, so a restart lists a person's markets in
    the order they added them. Two rows sharing a stamp — possible when a caller passes an explicit
    ``created_at`` — are ordered by slug, so the answer never depends on rowid.

    A database without the table answers an empty list rather than raising, which is what makes the
    merge harmless on a pre-v4 file. A malformed stored ``symbols``/``priority`` raises
    ``ValueError`` instead of guessing: the registry turns that into a collected problem naming the
    row, so a corrupt entry is surfaced rather than skipped.
    """
    if not has_user_series_table(conn):
        return []
    rows = conn.execute(
        """
        SELECT id, name, asset_class, measure, currency, basis_hint, symbols, priority,
               min_years, note, created_at
          FROM user_series
         ORDER BY created_at, id
        """
    ).fetchall()
    stored: list[UserSeriesRow] = []
    for row in rows:
        series_id = str(row["id"])
        stored.append(
            UserSeriesRow(
                series_id=series_id,
                name=str(row["name"]),
                asset_class=str(row["asset_class"]),
                measure=str(row["measure"]),
                currency=str(row["currency"]),
                basis_hint=_to_str_optional(row["basis_hint"]),
                symbols=_load_symbols(series_id, str(row["symbols"])),
                priority=_load_priority(series_id, str(row["priority"])),
                min_years=_to_int_optional(row["min_years"]),
                note=str(row["note"]),
                created_at=_from_iso_dt(str(row["created_at"])),
            )
        )
    return stored


def upsert_setting(
    conn: sqlite3.Connection,
    *,
    key: str,
    value: str,
    updated_at: dt.datetime | None = None,
) -> None:
    """Store one application setting, replacing any existing value, and return nothing.

    Deliberately string in, string out and format-agnostic: what a value *means* — one JSON object
    holding the backtest terms, or one term per key — is the caller's decision, and pre-empting it
    here would put a schema-visible shape on something this module has no opinion about. A caller
    therefore validates before persisting, exactly as it does for a threshold.

    ``updated_at`` is always rewritten, so the stamp says when the value in force was set.
    """
    stamp = dt.datetime.now(dt.UTC) if updated_at is None else updated_at
    _require_aware(stamp, field="updated_at")
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO app_setting (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT (key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, _to_iso_dt(stamp)),
        )


def read_setting(conn: sqlite3.Connection, key: str) -> str | None:
    """Return one stored setting's value, or ``None`` when it is not stored.

    ``None`` is "nothing stored", which is the answer a caller turns into its own default; it is
    never an error. A database without the table answers ``None`` too, so a pre-v4 file reads as
    "every setting is at its default" rather than raising.
    """
    if not has_app_setting_table(conn):
        return None
    row = conn.execute("SELECT value FROM app_setting WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def read_settings(conn: sqlite3.Connection) -> dict[str, str]:
    """Return every stored setting as a key-to-value mapping.

    Exists so a caller wanting the whole set — the backtest defaults are read together — needs one
    query rather than one per key, and so a later milestone does not have to add a reader. An empty
    mapping means nothing is stored, never an error, and neither mapping is ever ``None``.
    """
    if not has_app_setting_table(conn):
        return {}
    return {
        str(row["key"]): str(row["value"])
        for row in conn.execute("SELECT key, value FROM app_setting ORDER BY key")
    }


def has_user_series_table(conn: sqlite3.Connection) -> bool:
    """Return whether this database has the ``user_series`` table, which a pre-v4 file does not."""
    return _has_table(conn, "user_series")


def has_app_setting_table(conn: sqlite3.Connection) -> bool:
    """Return whether this database has the ``app_setting`` table, which a pre-v4 file does not."""
    return _has_table(conn, "app_setting")


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    """Return whether this database has a table called ``name``.

    One catalog probe shared by every "is this table here yet" question, so each answers the
    pre-migration case the same way: a missing table is not a failed statement, it is a database
    that predates the table.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None and int(row["n"]) == 1


def _dump_json(value: object) -> str:
    """Render a JSON column's content with sorted keys, so equal content stores equal text."""
    return json.dumps(value, sort_keys=True)


def _load_symbols(series_id: str, raw: str) -> dict[str, str]:
    """Parse a stored ``symbols`` object, refusing anything that is not source-to-symbol text."""
    parsed: object = _load_json(series_id, raw, column="symbols")
    pairs = parsed.items() if isinstance(parsed, dict) else ()
    if not isinstance(parsed, dict) or not all(
        isinstance(source, str) and isinstance(symbol, str) for source, symbol in pairs
    ):
        raise ValueError(
            f"stored symbols for {series_id!r} is not a source-to-symbol object: {raw!r}"
        )
    return {str(source): str(symbol) for source, symbol in pairs}


def _load_priority(series_id: str, raw: str) -> tuple[str, ...]:
    """Parse a stored ``priority`` array, refusing anything that is not a list of source names."""
    parsed: object = _load_json(series_id, raw, column="priority")
    if not isinstance(parsed, list) or not all(isinstance(source, str) for source in parsed):
        raise ValueError(
            f"stored priority for {series_id!r} is not a list of source names: {raw!r}"
        )
    return tuple(str(source) for source in parsed)


def _load_json(series_id: str, raw: str, *, column: str) -> object:
    """Decode one stored JSON column, turning a malformed value into a ``ValueError``.

    A row this module cannot parse means something wrote the table without going through it, and a
    guessed reading would put a wrong market on the rail. The error names the row and the column so
    the registry can report it as that row's problem.
    """
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"stored {column} for {series_id!r} is not valid JSON: {exc.msg}"
        ) from None


def _require_aware(stamp: dt.datetime, *, field: str) -> None:
    """Refuse a naive datetime, which would sort against UTC stamps by local wall clock.

    The same refusal :func:`app.keystore.add_or_replace` makes for ``added_at``, and for the same
    reason: every stored ordering (here, the user-series order) assumes an explicit offset.
    """
    if stamp.tzinfo is None:
        raise ValueError(f"{field} must be timezone-aware, got {stamp.isoformat()}")


def _to_real(value: Real, *, field: str) -> float:
    """Convert to a finite float, rejecting NaN and infinities with a clear message."""
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError(f"{field} must be a finite number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number, got {number!r}")
    return number


def _to_iso(day: dt.date) -> str:
    """Render a date as ``YYYY-MM-DD``, which sorts chronologically as TEXT.

    Dates are bound as strings rather than through sqlite3's default date adapter, which is
    deprecated and slated for removal.
    """
    return day.isoformat()


def _to_iso_optional(day: dt.date | None) -> str | None:
    """Render an optional date, passing ``None`` through."""
    return None if day is None else _to_iso(day)


def _from_iso(raw: str) -> dt.date:
    """Parse a stored ``YYYY-MM-DD`` string back into a date."""
    return dt.date.fromisoformat(raw)


def _from_iso_optional(raw: object) -> dt.date | None:
    """Parse a stored date that may be NULL."""
    return None if raw is None else _from_iso(str(raw))


def _to_iso_dt(stamp: dt.datetime) -> str:
    """Render a datetime as ISO 8601 so stored timestamps sort chronologically."""
    return stamp.isoformat()


def _to_iso_dt_optional(stamp: dt.datetime | None) -> str | None:
    """Render an optional datetime, passing ``None`` through."""
    return None if stamp is None else _to_iso_dt(stamp)


def _from_iso_dt(raw: str) -> dt.datetime:
    """Parse a stored ISO 8601 timestamp back into a datetime."""
    return dt.datetime.fromisoformat(raw)


def _from_iso_dt_optional(raw: object) -> dt.datetime | None:
    """Parse a stored timestamp that may be NULL."""
    return None if raw is None else _from_iso_dt(str(raw))


def _to_int_optional(raw: object) -> int | None:
    """Coerce a nullable integer column to ``int | None``."""
    return None if raw is None else int(str(raw))


def _to_str_optional(raw: object) -> str | None:
    """Coerce a nullable text column to ``str | None``."""
    return None if raw is None else str(raw)
