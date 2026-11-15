"""Per-request wiring: the app's registry, one connection per request, and the unknown-slug refusal.

Three things live here, and each exists to keep a fact in one place:

* **One connection per request** (plan D3). §2.5 measures ``connect() + read + close()`` at 0.51 ms,
  so no pool and no module-level connection is warranted, and §2.7 proves a sync generator
  dependency and a sync endpoint run on the same thread — which is what makes
  ``connect → yield → close`` correct rather than a cross-thread bug waiting for a worker. Nothing
  here ever passes a connection to a second thread; M7's refresh opens its own, because §2.7 also
  proves SQLite refuses a connection used off its creating thread.
* **The registry the app was built with**, read off ``app.state`` rather than from the environment
  or from a module-level ``load_registry()`` call, so a test can build an app around a different
  registry without patching anything.
* **The 404 for an unknown slug**, raised *before* the pipeline runs. ``run_analyze`` refuses an
  unknown slug with a plain ``ValueError`` (its own comment explains why it is not a
  ``RegistryError``), and a plain ``ValueError`` is this phase's 422 — so detecting the unknown slug
  here, with its own exception type, is what lets those two answers stay distinct (plan R16).

**A missing or schema-less database is not an error here.** :func:`get_connection` yields a
schema-initialised in-memory connection instead, so ``collect_health``'s left join still returns one
row per registry entry with ``health=None`` and nothing is written to disk. That is the honest
answer before the first ``make ingest``: every series is visible and none has landed. It also
matters mechanically — ``db.connect`` creates the database's parent directory, so a route that
opened the default path on a bare checkout would write to the worktree (plan §1 measures that path
as absent in this checkout).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from pathlib import Path

from fastapi import Request

from app.db import connect, init_db
from app.ingest.registry import Registry, RegistryEntry

__all__ = [
    "UnknownSeries",
    "get_connection",
    "get_offline",
    "get_registry",
    "require_entry",
]


class UnknownSeries(Exception):  # noqa: N818 — the name states the refusal, like the plan's others.
    """The registry does not hold this slug; the message names the ids it does hold.

    Deliberately not a ``ValueError``: this phase maps ``ValueError`` to 422 (a refused view) and
    this refusal is a 404, so sharing the base class would make one of the two wrong. The mapping
    lives in :func:`app.main.create_app`, where every refusal handler is registered.
    """

    def __init__(self, series_id: str, known: Sequence[str]) -> None:
        """Record the request and the registry's ids so the 404 can name both."""
        self.series_id = series_id
        self.known: tuple[str, ...] = tuple(known)
        super().__init__(
            f"unknown series {series_id!r}; the registry holds: {', '.join(self.known)}"
        )


def require_entry(registry: Registry, series_id: str) -> RegistryEntry:
    """Return ``series_id``'s registry entry, or raise :class:`UnknownSeries`.

    Called by every route that takes a ``{id}`` path segment, before any read or pipeline call: an
    unknown slug is a fact about the request, and answering it costs no work.
    """
    entry = registry.get(series_id)
    if entry is None:
        raise UnknownSeries(series_id, registry.ids)
    return entry


def get_registry(request: Request) -> Registry:
    """Return the registry the app was built with, which ``create_app`` always set."""
    registry: Registry = request.app.state.registry
    return registry


def get_offline(request: Request) -> bool:
    """Return whether this process may fetch at all, as ``create_app`` recorded it from settings."""
    offline: bool = request.app.state.offline
    return offline


def get_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Yield one connection to the app's database, closed when the request ends.

    A sync generator dependency, so the connection is created, used and closed without ever being
    held by two threads at once — but **not**, as this docstring claimed until phase 9, necessarily
    on one *single* thread: under load anyio hands the dependency's ``next()``, the endpoint body
    and the ``finally`` to different worker threads, in strict sequence. ``app.db.connect``
    therefore opens with ``check_same_thread=False``; see its docstring for the measurement (54 of
    60 concurrent reads failed with the guard on) and for why lifting it takes nothing away.

    The database is opened read-only in spirit — this dependency never calls ``init_db`` on the
    file, so an API request can never create or migrate a schema. The two cases it cannot serve from
    disk (the file is absent, or it exists without the tables a health join needs) are answered from
    an in-memory database that *is* schema'd, so a left join over it reports every registry entry as
    unlanded rather than raising ``OperationalError: no such table``.
    """
    db_path: Path = request.app.state.db_path
    connection = _open(db_path)
    try:
        yield connection
    finally:
        connection.close()


def _open(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path`` when it is usable, and fall back to an empty schema'd database otherwise.

    A corrupt or unreadable file is *not* one of the two fallback cases: ``connect`` and the schema
    probe are allowed to raise, because reporting "nothing has landed" about a database that cannot
    be read would hide a real fault behind a plausible answer.
    """
    if not db_path.exists():
        return _empty_database()
    connection = connect(db_path)
    if _has_schema(connection):
        return connection
    connection.close()
    return _empty_database()


def _empty_database() -> sqlite3.Connection:
    """Return a fresh in-memory database with this build's schema and no rows.

    The pragmas are ``connect``'s minus the two that only mean something for a file (WAL and
    ``synchronous``), and ``row_factory`` is set because every read in ``store`` addresses columns
    by name. ``check_same_thread=False`` is set for the reason ``connect``'s docstring states at
    length: an in-memory connection still travels from the dependency's ``next()`` to the endpoint
    through the anyio threadpool, and the fallback must not be the one path that 500s under load.
    """
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    init_db(connection)
    return connection


def _has_schema(conn: sqlite3.Connection) -> bool:
    """Return whether the database has the tables a health join needs.

    A deliberate mirror of ``app.ingest.cli._has_schema`` rather than an import: that function is
    private to the CLI module and relocating it is an ingest change no milestone in this phase owns,
    so the four-line catalog probe is repeated here and both spellings are pinned by test.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
        ("series_health", "series_flag"),
    ).fetchone()
    return row is not None and int(row["n"]) == 2
