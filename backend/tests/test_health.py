"""Contract tests for the health endpoint.

Three claims, in order of age:

* **``status`` is ``"ok"`` and it is first.** This endpoint's oldest contract, pinned by
  ``test_static.py`` as well, and the richer payload had to keep it.
* **A bare checkout answers without a database and without creating one.** ``db.connect`` creates
  the file's parent directory, so the one thing this route must never do is open a path that is not
  there; the counts are honest zeros and ``series`` is empty rather than a list of invented rows.
* **With a database, the payload is measured.** ``as_of`` is the newest bar any stored series holds,
  ``unlanded_series`` counts the registry entries with no ``series_health`` row, and ``stale`` is
  read off the flag ingest stored — not recomputed here (the reasoning is in ``api/health.py``).

The fixture database is built by hand rather than by an ingest: these assertions are about the
report's arithmetic, and three series with known dates make "the newest bar" and "one series never
landed" facts a reader can check by eye. The committed bundle's own health is covered by
``test_api_markets.py``, which pays for the ingest once.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.ingest import store
from app.ingest.health import FLAG_PRICE_ONLY, FLAG_STALE
from app.ingest.registry import Registry, load_registry
from app.ingest.store import SeriesHealth
from app.main import app, create_app

# The two series the fixture lands, and the one it does not: ``bitcoin`` is left unlanded on
# purpose: "a registry entry with no health row is still counted" is what needs it.
LANDED = ("sp500", "gold")
UNLANDED = "bitcoin"

# The newest bar in the fixture, and an older one, so ``as_of`` is not simply "some date".
NEWEST = dt.date(2026, 11, 10)
OLDER = dt.date(1927, 12, 30)

REFRESHED_AT = dt.datetime(2026, 11, 11, 8, 47, tzinfo=dt.UTC)


def _client(registry: Registry, db_path: Path) -> TestClient:
    """Build a client over an app wired to ``db_path``."""
    return TestClient(create_app(registry=registry, db_path=db_path))


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry once: the report's row set is the registry's entry list."""
    return load_registry()


def _store_series(
    conn: sqlite3.Connection,
    *,
    series_id: str,
    name: str,
    measure: str,
    currency: str,
    flags: tuple[str, ...],
    last_date: dt.date | None,
) -> None:
    """Seed one landed series: its ``series`` row, one bar, its health record and its flags."""
    store.upsert_series(
        conn,
        series_id=series_id,
        name=name,
        asset_class="equity",
        measure=measure,
        currency=currency,
    )
    if last_date is not None:
        store.upsert_observations(
            conn,
            series_id,
            [(OLDER, 1.0, 1.0), (last_date, 2.0, 2.0)],
        )
    store.upsert_health(
        conn,
        SeriesHealth(
            series_id=series_id,
            source="bundled",
            rows=2 if last_date is not None else 0,
            first_date=OLDER if last_date is not None else None,
            last_date=last_date,
            gap_count=0,
            worst_gap_days=0,
            basis="price",
            currency=currency,
            last_run_id=None,
            last_refresh_at=REFRESHED_AT,
            last_refresh_status="ok",
        ),
    )
    store.replace_flags(conn, series_id, flags)


@pytest.fixture
def fixture_db(db_path: Path, registry: Registry) -> Path:
    """Return a database holding two landed series, one of them flagged stale."""
    connection = connect(db_path)
    try:
        init_db(connection)
        _store_series(
            connection,
            series_id="sp500",
            name="S&P 500",
            measure="price",
            currency="USD",
            flags=(FLAG_PRICE_ONLY,),
            last_date=NEWEST,
        )
        _store_series(
            connection,
            series_id="gold",
            name="Gold",
            measure="price",
            currency="USD",
            flags=(FLAG_PRICE_ONLY, FLAG_STALE),
            last_date=NEWEST - dt.timedelta(days=30),
        )
    finally:
        connection.close()
    return db_path


# --- the oldest contract --------------------------------------------------------------------


def test_health_is_ok_and_the_field_is_first() -> None:
    """A bare import-time app answers ``status: ok``, with ``status`` first in the payload.

    ``test_static.py`` asserts the same field through a mounted frontend; this is the plain case,
    and the field order is what marks the payload's additions as additive.
    """
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert next(iter(body)) == "status"


def test_a_missing_database_is_an_empty_report_and_no_side_effect(tmp_path: Path) -> None:
    """No file, no directory: zero counts, ``as_of: null`` and an empty series list."""
    absent = tmp_path / "nested" / "market.db"

    response = _client(load_registry(), absent).get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["as_of"] is None
    assert body["series"] == []
    assert body["stale"] is False
    assert body["stale_series"] == 0
    assert body["unlanded_series"] == 0
    assert not absent.exists()
    assert not absent.parent.exists()


def test_a_database_without_the_health_tables_is_also_an_empty_report(tmp_path: Path) -> None:
    """A file with no schema is "nothing ingested yet", not an ``OperationalError``.

    ``connect`` creates the file, so the probe has to run after opening it; the point of the case is
    that a zero-byte or pre-schema database is answered rather than raising through the route.
    """
    uninitialised = tmp_path / "market.db"
    uninitialised.touch()

    response = _client(load_registry(), uninitialised).get("/api/health")

    assert response.status_code == 200
    assert response.json()["series"] == []
    assert response.json()["as_of"] is None


# --- the measured report --------------------------------------------------------------------


def test_as_of_is_the_newest_bar_any_series_holds(fixture_db: Path) -> None:
    """``as_of`` is the maximum ``last`` across the joined rows, not the clock and not the mean."""
    body = _client(load_registry(), fixture_db).get("/api/health").json()

    assert body["as_of"] == NEWEST.isoformat()


def test_unlanded_series_counts_the_registry_entries_with_no_health_row(fixture_db: Path) -> None:
    """Two entries landed, so every other registry entry counts as unlanded — including bitcoin."""
    registry = load_registry()
    body = _client(registry, fixture_db).get("/api/health").json()

    slugs = [row["slug"] for row in body["series"]]
    assert slugs == list(registry.ids)
    assert body["unlanded_series"] == len(registry.entries) - len(LANDED)
    row = next(row for row in body["series"] if row["slug"] == UNLANDED)
    assert row["source"] is None
    assert row["last"] is None


def test_stale_is_read_from_the_stored_flag(fixture_db: Path) -> None:
    """One series carries the stored ``stale`` flag, so the report is stale and says how many.

    The flag is what ingest decided with the configured tolerance; deriving it here from a date
    comparison would be a second implementation of that rule, which is M8's ``staleness.py``'s job.
    """
    body = _client(load_registry(), fixture_db).get("/api/health").json()

    assert body["stale"] is True
    assert body["stale_series"] == 1
    stale_row = next(row for row in body["series"] if FLAG_STALE in row["flags"])
    assert stale_row["slug"] == "gold"


def test_a_database_with_no_stored_flag_reports_not_stale(fixture_db: Path) -> None:
    """With the flag removed the verdict follows back to ``False``: the flag is the only input."""
    connection = connect(fixture_db)
    try:
        store.replace_flags(connection, "gold", (FLAG_PRICE_ONLY,))
    finally:
        connection.close()

    body = _client(load_registry(), fixture_db).get("/api/health").json()

    assert body["stale"] is False
    assert body["stale_series"] == 0


def test_the_report_carries_offline_and_refresh_state(fixture_db: Path) -> None:
    """``offline`` reflects the process' settings and ``refresh_in_progress`` is a constant for now.

    M7's one-run lock is what will make the second field move; until then it is ``False`` rather
    than absent, so a client written against this payload needs no branch when it does start moving.
    """
    body = _client(load_registry(), fixture_db).get("/api/health").json()

    assert body["offline"] is False
    assert body["refresh_in_progress"] is False


def test_the_series_rows_carry_the_stored_health(fixture_db: Path) -> None:
    """A landed series reports what was stored, in ``HealthRow.as_dict``'s shape."""
    body = _client(load_registry(), fixture_db).get("/api/health").json()

    row = next(row for row in body["series"] if row["slug"] == "sp500")
    assert row["source"] == "bundled"
    assert row["rows"] == 2
    assert row["first"] == OLDER.isoformat()
    assert row["last"] == NEWEST.isoformat()
    assert row["measure"] == "price"
    assert row["currency"] == "USD"
    assert row["flags"] == [FLAG_PRICE_ONLY]
