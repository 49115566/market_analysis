"""The startup staleness check, and the two ways it must not surprise anyone.

The module is split the way plan §2.6 demands, because a plain ``TestClient`` runs no ``lifespan``
at all: a test of the hook written against one would pass while proving nothing.

* **The pure function is tested directly**, on a hand-built fixture database. Three series with
  dates a reader can check by eye (one current, one behind, one stamped in the future) make "which
  slugs are stale" and "how many sessions behind" facts rather than arithmetic to be trusted, and
  a boundary case pins ``behind == tolerance`` as *not* stale because that is the off-by-one the
  ingest's own rule already fixes.
* **The hook is tested through the context-manager client**, which is the only form that enters a
  ``lifespan``; the plain form gets its own test asserting that it starts nothing and leaves
  ``app.state.staleness`` at ``None``, so nobody can restore ``@app.on_event`` and leak a network
  call into the existing suite.
* **The offline case needs a patched module global.** ``offline`` comes from ``app.config.settings``
  and ``create_app`` has no ``offline`` keyword, so the suppression test replaces
  ``app.main.settings`` with ``dataclasses.replace(settings, offline=True)``. That is the real
  mechanic, and it is the seam plan §2.6 warned about; the test says so where it does it.

The auto-refresh is exercised with injected fake sources through ``create_app(sources=…)``, the seam
M6 borrowed and M7 proved socket-free, so no test here can reach the network (``conftest.py`` blocks
sockets anyway).

Plan §7.1's row for this file also asks for "the ``yield`` cadence uses the monthly tolerance".
The approved signature takes ``stale_business_days`` only, and ``validate._is_stale``'s monthly
branch is private and unreachable from here; :mod:`app.staleness`'s docstring records that the
report is daily-only and that no registry entry is monthly. The row is answered in the module
rather than silently dropped: the tolerance applied is exactly the one the report was given.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.refresh import RefreshRunner
from app.config import settings
from app.db import connect, init_db
from app.ingest import store
from app.ingest.health import FLAG_PRICE_ONLY, FLAG_STALE
from app.ingest.registry import Registry, load_registry
from app.ingest.store import SeriesHealth
from app.ingest.validate import FLAG_STALE as VALIDATE_FLAG_STALE
from app.ingest.validate import business_days_between, validate_series
from app.main import create_app
from app.sources.base import Point, SeriesSpec, SourceSeries
from app.staleness import StalenessReport, staleness_report, staleness_report_at

# The clock the fixture is measured against: a Friday, so "two sessions behind" and "zero" are
# the two numbers a reader can verify on a calendar.
TODAY = dt.date(2026, 11, 13)

# The default tolerance, taken from the same place the hook takes it: two business days.
TOLERANCE = settings.gap_tolerance_days

# The three series the fixture lands, each chosen for one fact:
#   ``sp500``  — landed on ``TODAY``, so not stale, and the newest bar in the database;
#   ``gold``   — landed a week earlier, so stale, and carrying the stored flag the ingest decided;
#   ``silver`` — never written, so unlanded rather than stale.
FRESH = "sp500"
BEHIND = "gold"
UNLANDED = "silver"

FRESH_LAST = TODAY
BEHIND_LAST = dt.date(2026, 11, 4)
OLDEST = dt.date(2026, 10, 1)

# The bar dated after ``TODAY``, for the "a future bar is never stale" case: the guard comes free
# from ``business_days_between`` returning zero when the end is not after the start.
FUTURE_LAST = dt.date(2026, 11, 20)

REFRESHED_AT = dt.datetime(2026, 11, 13, 8, 0, tzinfo=dt.UTC)

NOW = dt.datetime(2026, 11, 13, 9, 0, tzinfo=dt.UTC)

# The id a fake source reports as, so a stored ``series_health.source`` is predictable.
FAKE_SOURCE = "bundled"

# How long a poll waits before failing the test rather than hanging the suite.
POLL_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 0.01


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry once: the report's row set is the registry's entry list."""
    return load_registry()


def _seed(
    conn: sqlite3.Connection,
    *,
    series_id: str,
    name: str,
    measure: str = "price",
    currency: str = "USD",
    last_date: dt.date,
    flags: tuple[str, ...] = (),
) -> None:
    """Seed one landed series: its ``series`` row, two bars, its health record and its flags."""
    store.upsert_series(
        conn,
        series_id=series_id,
        name=name,
        asset_class="equity",
        measure=measure,
        currency=currency,
    )
    store.upsert_observations(
        conn,
        series_id,
        [(OLDEST, 1.0, 1.0), (last_date, 2.0, 2.0)],
    )
    store.upsert_health(
        conn,
        SeriesHealth(
            series_id=series_id,
            source=FAKE_SOURCE,
            rows=2,
            first_date=OLDEST,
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
def stale_db(db_path: Path, registry: Registry) -> Path:
    """Return a database holding one current landed series and one a week behind.

    The stored ``stale`` flag is written on ``gold`` exactly as an ingest would have written it, so
    the report's recomputation and the stored verdict can be compared on the same row. Every other
    registry entry stays unlanded — that is the fixture's third fact, and it arrives for free.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
        _seed(
            connection,
            series_id=FRESH,
            name="S&P 500",
            last_date=FRESH_LAST,
            flags=(FLAG_PRICE_ONLY,),
        )
        _seed(
            connection,
            series_id=BEHIND,
            name="Gold",
            last_date=BEHIND_LAST,
            flags=(FLAG_PRICE_ONLY, FLAG_STALE),
        )
    finally:
        connection.close()
    return db_path


@pytest.fixture
def current_db(db_path: Path) -> Path:
    """Return a database whose one landed series is current: a report that is *not* stale.

    The negative case for the hook's first condition: ``refresh_on_startup=True`` alone must not be
    enough to start a run, and this is the fixture that proves the third conjunction.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
        _seed(
            connection,
            series_id=FRESH,
            name="S&P 500",
            last_date=FRESH_LAST,
            flags=(FLAG_PRICE_ONLY,),
        )
    finally:
        connection.close()
    return db_path


@pytest.fixture
def report(registry: Registry, stale_db: Path) -> StalenessReport:
    """Return the report for :func:`stale_db` measured at :data:`TODAY`."""
    connection = connect(stale_db)
    try:
        return staleness_report(
            registry,
            connection,
            today=TODAY,
            stale_business_days=TOLERANCE,
        )
    finally:
        connection.close()


# --- helpers --------------------------------------------------------------------------------


def _row(report: StalenessReport, slug: str) -> Any:
    """Return one series' verdict, failing loudly if the registry holds no such row."""
    return next(item for item in report.series if item.slug == slug)


def _client(application: FastAPI) -> TestClient:
    """Return the context-manager client, which is the only form that runs the ``lifespan``."""
    return TestClient(application)


def _wait_for(
    predicate: Callable[[], bool],
    *,
    description: str,
    timeout: float = POLL_TIMEOUT_S,
) -> None:
    """Poll ``predicate`` until it holds, or fail the test naming what never happened.

    A bounded poll rather than a ``join`` on the worker thread: the test must fail loudly instead of
    hanging the suite, and a daemon thread that outlives its test only writes to a ``tmp_path`` that
    is already gone after the assertion has failed.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(POLL_INTERVAL_S)
    raise AssertionError(f"timed out after {timeout:g}s waiting for {description}")


def _run_rows(db_path: Path) -> int:
    """Return how many ``refresh_runs`` rows the database holds, read on a connection of its own."""
    connection = connect(db_path)
    try:
        return int(connection.execute("SELECT count(*) AS n FROM refresh_runs").fetchone()["n"])
    finally:
        connection.close()


class _MarkerSource:
    """A fake that answers one recent bar for any series, and records what it was asked for.

    ``calls`` is per-instance: the startup run is handed the very instance the app was built with
    (``_build_sources`` returns an injected map untouched), so a non-empty ``calls`` is proof the
    hook really started a run rather than merely claiming one.
    """

    name = FAKE_SOURCE

    def __init__(self) -> None:
        """Build a fake that has been asked for nothing yet."""
        self.calls: list[str] = []

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series: the walk only reaches here for a listed priority entry."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Record the request and answer one bar dated a session before :data:`TODAY`."""
        self.calls.append(spec.id)
        return SourceSeries(
            points=[
                Point(
                    date=TODAY - dt.timedelta(days=1),
                    close=Decimal("100.0"),
                    adj_close=Decimal("100.0"),
                )
            ],
            source=self.name,
            currency=spec.currency,
            basis="price",
            measure=spec.measure,
            truncated=False,
            fetched_at=NOW,
        )


class _BlockingSource:
    """A fake that blocks in ``fetch`` until the test releases it — the lock test's instrument."""

    name = FAKE_SOURCE

    def __init__(self) -> None:
        """Build a fake that will block on its first fetch until :meth:`release` is called."""
        self.started = threading.Event()
        self._gate = threading.Event()

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Announce the fetch, block until released, then answer one point."""
        self.started.set()
        if not self._gate.wait(POLL_TIMEOUT_S):
            raise AssertionError("the blocking fake was never released")
        return SourceSeries(
            points=[
                Point(
                    date=TODAY - dt.timedelta(days=1),
                    close=Decimal("100.0"),
                    adj_close=Decimal("100.0"),
                )
            ],
            source=self.name,
            currency=spec.currency,
            basis="price",
            measure=spec.measure,
            truncated=False,
            fetched_at=NOW,
        )

    def release(self) -> None:
        """Let the blocked fetch return, so the run can finish."""
        self._gate.set()


def _settings_with_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace ``app.main``'s settings with an offline copy, and say why that is the only seam.

    ``create_app`` has no ``offline`` keyword — the flag comes from ``app.config.settings`` — and
    ``Settings`` is frozen, so ``dataclasses.replace`` on a patched module global is the way to
    prove that an offline process never starts a startup run. The module global is what
    ``create_app`` and the hook both read, so patching it is the real mechanic, not a shortcut.
    """
    monkeypatch.setattr("app.main.settings", dataclasses.replace(settings, offline=True))


# --- the pure function ----------------------------------------------------------------------


def test_a_current_fixture_is_not_stale_and_as_of_is_its_newest_bar(
    report: StalenessReport,
) -> None:
    """One landed today, one a week earlier: the report is stale and names only the second.

    ``as_of`` is the newest bar any landed series holds — ``TODAY``, because ``sp500`` is current
    — and the unlanded entries do not contribute a date at all.
    """
    assert report.today == TODAY
    assert report.stale_business_days == TOLERANCE
    assert report.as_of == FRESH_LAST
    assert report.stale is True
    assert report.stale_series == 1
    assert [item.slug for item in report.series if item.stale] == [BEHIND]
    assert _row(report, FRESH).business_days_behind == 0
    assert _row(report, FRESH).stale is False


def test_moving_today_forward_names_exactly_the_affected_series(
    registry: Registry, stale_db: Path
) -> None:
    """A later ``today`` makes the current series stale too, with the ingest's own count beside it.

    ``business_days_between`` is the assertion's other half on purpose: the report must not merely
    agree with itself, it must carry the number the ingest's rule produces for the same two dates.
    """
    later = dt.date(2026, 11, 24)
    connection = connect(stale_db)
    try:
        moved = staleness_report(registry, connection, today=later, stale_business_days=TOLERANCE)
    finally:
        connection.close()

    assert moved.today == later
    assert moved.stale_series == 2
    assert [item.slug for item in moved.series if item.stale] == [FRESH, BEHIND]
    assert _row(moved, FRESH).business_days_behind == business_days_between(FRESH_LAST, later)
    assert _row(moved, BEHIND).business_days_behind == business_days_between(BEHIND_LAST, later)
    assert moved.as_of == FRESH_LAST


def test_the_boundary_is_not_stale_and_one_more_session_is(
    db_path: Path, registry: Registry
) -> None:
    """``behind == tolerance`` is current; ``behind == tolerance + 1`` is stale.

    The off-by-one is the ingest's, not this module's: ``validate._is_stale`` compares with ``>``,
    and the report reuses ``business_days_between`` so the two cannot disagree at the boundary.
    Tuesday's close gives exactly two sessions by Thursday and three by Friday.
    """
    last = dt.date(2026, 11, 10)
    connection = connect(db_path)
    try:
        init_db(connection)
        _seed(connection, series_id=FRESH, name="S&P 500", last_date=last)
        at_tolerance = staleness_report(
            registry, connection, today=dt.date(2026, 11, 12), stale_business_days=2
        )
        past_tolerance = staleness_report(
            registry, connection, today=dt.date(2026, 11, 13), stale_business_days=2
        )
    finally:
        connection.close()

    assert business_days_between(last, dt.date(2026, 11, 12)) == 2
    assert _row(at_tolerance, FRESH).business_days_behind == 2
    assert _row(at_tolerance, FRESH).stale is False
    assert at_tolerance.stale is False
    assert _row(past_tolerance, FRESH).business_days_behind == 3
    assert _row(past_tolerance, FRESH).stale is True
    assert past_tolerance.stale is True


def test_a_series_that_never_landed_is_unlanded_and_not_stale(report: StalenessReport) -> None:
    """``silver`` has no health row: a different fact, with no age to measure.

    ``business_days_behind`` is ``None`` rather than ``0`` because zero would read as "current",
    which is a claim about data that is not there. The count says how many entries are in it.
    """
    unlanded = _row(report, UNLANDED)

    assert unlanded.unlanded is True
    assert unlanded.stale is False
    assert unlanded.last is None
    assert unlanded.business_days_behind is None
    assert unlanded.flagged_stale is False
    assert report.unlanded_series == len(report.series) - 2
    assert report.any_unlanded is True


def test_a_bar_dated_after_today_is_never_stale(db_path: Path, registry: Registry) -> None:
    """A source that stamps tomorrow's date is a different problem, not missing data.

    The guard is free — ``business_days_between`` returns ``0`` when the end is not after the
    start — which is the point of reusing it instead of re-deriving the count here.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
        _seed(connection, series_id=FRESH, name="S&P 500", last_date=FUTURE_LAST)
        future = staleness_report(registry, connection, today=TODAY, stale_business_days=TOLERANCE)
    finally:
        connection.close()

    row = _row(future, FRESH)
    assert row.last == FUTURE_LAST
    assert row.business_days_behind == 0
    assert row.stale is False
    assert future.stale is False
    assert future.as_of == FUTURE_LAST


def test_the_recomputation_agrees_with_the_ingest_flag(
    registry: Registry, stale_db: Path, report: StalenessReport
) -> None:
    """The report's verdict and ``validate_series``' ``FLAG_STALE`` agree, both ways.

    This is the claim the whole module exists for: the startup check must not become a second
    implementation of the ingest's rule. It runs on the fixture rather than on the committed bundle
    because the bundle's stored flag was decided at the ingest's own ``today``, which a test cannot
    reproduce; here both calls are given the same ``today`` and the same tolerance.
    """
    connection = connect(stale_db)
    try:
        for slug, expected in ((FRESH, False), (BEHIND, True)):
            validation = validate_series(
                store.read_observations(connection, slug),
                measure="price",
                cadence="daily",
                today=TODAY,
                stale_business_days=TOLERANCE,
            )
            ingest_says_stale = VALIDATE_FLAG_STALE in validation.flags
            assert ingest_says_stale is expected
            assert _row(report, slug).stale is ingest_says_stale, (
                f"the report and the ingest disagree about {slug}"
            )
    finally:
        connection.close()

    # The stored flag the ingest wrote at its own ``today`` is visible beside the recomputation.
    assert _row(report, BEHIND).flagged_stale is True
    assert _row(report, FRESH).flagged_stale is False


def test_an_absent_database_is_all_unlanded_and_creates_nothing(tmp_path: Path) -> None:
    """``staleness_report_at`` on a missing path reports every entry unlanded, with no side effect.

    ``db.connect`` creates the file's parent directory, so opening the default path at startup on a
    bare checkout would write to the worktree. The report is built without a connection at all.
    """
    absent = tmp_path / "nested" / "market.db"

    report = staleness_report_at(
        load_registry(), absent, today=TODAY, stale_business_days=TOLERANCE
    )

    assert report.as_of is None
    assert report.stale is False
    assert report.stale_series == 0
    assert report.unlanded_series == len(report.series)
    assert all(item.unlanded and item.last is None for item in report.series)
    assert not absent.exists()
    assert not absent.parent.exists()


# --- the hook, through the context-manager client -------------------------------------------


def test_refresh_on_startup_false_stores_the_report_and_starts_nothing(
    registry: Registry, stale_db: Path
) -> None:
    """The default: the check runs, the report lands on ``app.state``, and no run is started.

    This is the case the existing suite depends on — a stale database must not turn a test run into
    a refresh — and the report being present is what stops the two states ("not stale" and "never
    checked") from being confused.
    """
    application = create_app(registry=registry, db_path=stale_db, now=lambda: NOW)

    with _client(application) as client:
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        stored: StalenessReport | None = client.app.state.staleness  # type: ignore[attr-defined]
        assert isinstance(stored, StalenessReport)
        assert stored.stale is True
        assert stored.as_of == FRESH_LAST
        assert runner.latest() is None
        assert _run_rows(stale_db) == 0


def test_refresh_on_startup_true_on_a_stale_database_starts_exactly_one_run(
    registry: Registry, stale_db: Path
) -> None:
    """All three conditions hold, so one run starts, off the request path, and it really fetches.

    ``exactly one`` is asserted twice: the fake's call list is non-empty (a run happened) and the
    database holds one ``refresh_runs`` row (no second run followed it).
    """
    fake = _MarkerSource()
    application = create_app(
        registry=registry,
        db_path=stale_db,
        sources={FAKE_SOURCE: fake},
        refresh_on_startup=True,
        now=lambda: NOW,
    )

    with _client(application) as client:
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        _wait_for(
            lambda: _run_rows(stale_db) == 1,
            description="the startup refresh to record its run",
        )
        _wait_for(
            lambda: runner.latest() is not None and runner.latest().is_finished(),  # type: ignore[union-attr]
            description="the startup refresh to finish",
        )
        stored: StalenessReport | None = client.app.state.staleness  # type: ignore[attr-defined]
        assert isinstance(stored, StalenessReport)
        assert stored.stale is True

    assert fake.calls, "the startup run never asked a source for anything"
    assert _run_rows(stale_db) == 1


def test_refresh_on_startup_true_on_a_current_database_starts_nothing(
    registry: Registry, current_db: Path
) -> None:
    """``refresh_on_startup=True`` alone is not enough: a current report starts no run.

    The first of plan D9's three conditions, tested in isolation. Without this case, dropping
    ``report.stale`` from the guard would go unnoticed on the stale fixture — which is exactly the
    mutation the milestone's gate check performs.
    """
    fake = _MarkerSource()
    application = create_app(
        registry=registry,
        db_path=current_db,
        sources={FAKE_SOURCE: fake},
        refresh_on_startup=True,
        now=lambda: NOW,
    )

    with _client(application) as client:
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        stored: StalenessReport | None = client.app.state.staleness  # type: ignore[attr-defined]
        assert isinstance(stored, StalenessReport)
        assert stored.stale is False
        assert runner.latest() is None

    assert fake.calls == []
    assert _run_rows(current_db) == 0


def test_refresh_on_startup_true_but_offline_starts_nothing(
    registry: Registry,
    stale_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An offline process suppresses the startup run with ``refresh_on_startup`` still true.

    Plan R7 wants both settings tested explicitly: the knob alone is not the guard, and this is the
    case that proves the ``offline`` half. ``app.main.settings`` is patched because ``create_app``
    takes no ``offline`` keyword (see :func:`_settings_with_offline`).
    """
    _settings_with_offline(monkeypatch)
    fake = _MarkerSource()
    application = create_app(
        registry=registry,
        db_path=stale_db,
        sources={FAKE_SOURCE: fake},
        refresh_on_startup=True,
        now=lambda: NOW,
    )

    with _client(application) as client:
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        stored: StalenessReport | None = client.app.state.staleness  # type: ignore[attr-defined]
        assert client.app.state.offline is True  # type: ignore[attr-defined]
        assert isinstance(stored, StalenessReport)
        assert stored.stale is True
        assert runner.latest() is None

    assert fake.calls == []
    assert _run_rows(stale_db) == 0


def test_a_plain_client_never_runs_the_hook(registry: Registry, stale_db: Path) -> None:
    """The inertness pin: a plain ``TestClient`` leaves the report ``None`` and starts nothing.

    Plan §2.6: only the context-manager form enters a ``lifespan``. That is what makes the default
    safe inside the existing suite, and this test is what stops someone restoring
    ``@app.on_event("startup")`` — or moving the check onto a route — and leaking a network call
    into a test that never asked for one.
    """
    fake = _MarkerSource()
    application = create_app(
        registry=registry,
        db_path=stale_db,
        sources={FAKE_SOURCE: fake},
        refresh_on_startup=True,
        now=lambda: NOW,
    )

    response = _client(application).get("/api/health")

    assert response.status_code == 200
    assert application.state.staleness is None
    assert fake.calls == []
    assert _run_rows(stale_db) == 0


def test_a_corrupt_database_does_not_stop_the_app_booting(
    registry: Registry, tmp_path: Path
) -> None:
    """A file SQLite cannot read is caught in the hook: the report stays ``None`` and the app runs.

    ``/api/health`` is deliberately still the surface that reports a database it cannot read, so
    this test asserts the boot half only — entering the lifespan must not raise.
    """
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a sqlite database")
    application = create_app(registry=registry, db_path=corrupt, now=lambda: NOW)

    with _client(application):
        assert application.state.staleness is None


# --- the health route tells the truth about the lock ----------------------------------------


def test_refresh_in_progress_follows_the_runner(registry: Registry, stale_db: Path) -> None:
    """``refresh_in_progress`` is ``False`` before a run and ``True`` while one holds the lock.

    M7 deliberately pinned this field as a constant and left wiring it to this milestone; the lock
    is the same one a startup refresh claims, so this is the only field on ``/api/health`` a live
    run can move.
    """
    fake = _BlockingSource()
    application = create_app(
        registry=registry,
        db_path=stale_db,
        sources={FAKE_SOURCE: fake},
        now=lambda: NOW,
    )

    with _client(application) as client:
        idle: Mapping[str, Any] = client.get("/api/health").json()
        assert idle["refresh_in_progress"] is False

        run_id = client.post("/api/refresh", json={"only": FRESH, "full": True}).json()["run_id"]
        assert fake.started.wait(POLL_TIMEOUT_S)
        busy: Mapping[str, Any] = client.get("/api/health").json()
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        assert runner.active() is not None
        assert busy["refresh_in_progress"] is True

        fake.release()
        _wait_for(
            lambda: runner.active() is None,
            description=f"run {run_id} to release the runner",
        )
        after: Mapping[str, Any] = client.get("/api/health").json()

    assert after["refresh_in_progress"] is False
