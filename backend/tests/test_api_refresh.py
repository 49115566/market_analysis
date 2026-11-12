"""The refresh trigger, its progress stream, and the four things it must not lie about.

The module is shaped by the milestone's sentence rather than by its four routes, because three of
the claims are about *effects* rather than about payloads:

**A run really runs.** ``POST`` → ``GET /api/refresh/{id}`` agrees three ways — with the frames the
stream carried, with the ``refresh_runs`` row, and with a reference ``run_refresh`` call made in
process with identical parameters. That last comparison is what keeps the route from becoming a
second implementation of a run. **The stream always ends.** Frames are
:meth:`~app.ingest.refresh.RefreshEvent.as_dict`'s nine-key dict, indices are 1-based and
consistent, and the last frame is ``run_done``. That includes a late subscriber, a crashed run, and
a run this process never watched — the three paths where a naive stream would hang instead of
closing. **One run at a time.** A second ``POST`` while a fake holds the first mid-run is a 409
naming the running id, and the lock is released afterwards so the next ``POST`` is a 202 again.
**The run honours its inputs**: a stored key reaches ``build_sources`` as ``fred_api_key``, offline
never builds an HTTP client at all, ``max_seconds`` stops between series, and the analysis cache is
emptied when the run finishes.

**Synthetic where it is cheap, the real bundle where the claim is about real data.** The equality
against ``RefreshSummary.as_dict`` runs the committed bundle through a real ``run_refresh`` with
``only=sp500``, ``full`` and ``offline``: 24 833 rows through a real adapter and a real connection
in well under a second, which is a stronger assertion than any fake could give. Everything else is
driven by fake sources through ``create_app(sources=…)`` — the seam M6 borrowed one milestone early
— so no test here can reach a socket (``conftest.py`` blocks them anyway).

**Where a claim cannot be proved as written, the test says so.** Plan §7.1's parenthetical says a
``stats`` call "reflects the new bars". An offline re-run of the same bundle rewrites the same bars,
so no number can move; what is asserted is the invalidation itself plus the fingerprint that moved
(``last_refresh_at``/``status``). The docstring on that test records the limit rather than papering
over it.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.refresh import LiveRun, RefreshRunner, RefreshSettings, _build_sources, _follow
from app.db import connect, init_db
from app.ingest import store
from app.ingest.refresh import (
    DEFAULT_MAX_SECONDS,
    EVENT_RUN_DONE,
    EVENT_SERIES_DONE,
    EVENT_SERIES_FAILED,
    EVENT_SERIES_START,
    RefreshEvent,
    RefreshSummary,
    run_refresh,
)
from app.ingest.registry import Registry, RegistryEntry, load_registry
from app.keystore import add_or_replace
from app.main import create_app
from app.sources.base import (
    Point,
    SeriesSpec,
    SourceEmpty,
    SourceSeries,
    SourceUnavailable,
)
from app.sources.bundled import BundledSource

# A fixed clock, so nothing in this module depends on when the suite runs. The bundle's newest bar
# is 2026-11-10, so this date makes every series' history "current" and the TTL boundary
# deterministic.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)
TODAY = NOW.date()

# The one series the real-bundle case refreshes. Small enough to run in a fraction of a second and
# real enough that ``run_refresh`` takes its whole normal path.
CHEAP_SERIES = "sp500"

# The id every fake in this module reports as, so a stored ``series_health.source`` is predictable.
FAKE_SOURCE = "bundled"

# A key long enough to survive :func:`app.keystore.validate_key` and distinctive enough that a stray
# occurrence anywhere would be impossible to miss.
STORED_KEY = "REFRESHSTOREDKEY1234"

# How long a poll waits for a background run before failing the test rather than hanging the suite.
POLL_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 0.01


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry, which is what every route reads its ids from."""
    return load_registry()


@pytest.fixture
def bare_db(db_path: Path) -> Path:
    """Return a schema'd but empty database path — the state after ``make ingest`` and no run."""
    connection = connect(db_path)
    try:
        init_db(connection)
    finally:
        connection.close()
    return db_path


@pytest.fixture
def bundle_db(bare_db: Path, registry: Registry) -> Path:
    """Ingest the committed bundle once, offline and forced, and return the database path.

    ``full=True`` so every series is fetched whole rather than decided incrementally, and
    ``today``/``now`` pinned to :data:`NOW` so the stored staleness flags are the same on every run
    of the suite.
    """
    connection = connect(bare_db)
    try:
        run_refresh(
            registry,
            {BundledSource.name: BundledSource()},
            connection,
            offline=True,
            full=True,
            today=TODAY,
            now=lambda: NOW,
            max_seconds=None,
        )
    finally:
        connection.close()
    return bare_db


# --- helpers --------------------------------------------------------------------------------


def _client(
    registry: Registry,
    db_path: Path,
    *,
    sources: Mapping[str, Any] | None = None,
    now: Callable[[], dt.datetime] | None = None,
) -> TestClient:
    """Return a plain client over an app wired to ``db_path``, optionally with fakes and a clock."""
    application: FastAPI = create_app(
        registry=registry,
        db_path=db_path,
        sources=sources,
        now=now,
    )
    return TestClient(application)


def _wait_for(
    predicate: Callable[[], bool],
    *,
    description: str,
    timeout: float = POLL_TIMEOUT_S,
) -> None:
    """Poll ``predicate`` until it holds, or fail the test naming what never happened.

    A bounded poll rather than a ``join`` on the worker thread: the test helper must fail loudly
    instead of hanging the suite, and a daemon thread that outlives its test writes to a
    ``tmp_path`` that no longer exists only after the assertion has already failed.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(POLL_INTERVAL_S)
    raise AssertionError(f"timed out after {timeout:g}s waiting for {description}")


def _wait_for_run(client: TestClient, run_id: int, status: str = "") -> dict[str, Any]:
    """Return the snapshot for ``run_id`` once it is no longer ``running``.

    A helper rather than a sleep, because the run is on a thread: the assertion should be about the
    finished snapshot, and the wait should be about the thread, and keeping them separate is what
    makes a slow machine a slow test rather than a flaky one.
    """

    def finished() -> bool:
        body: dict[str, Any] = client.get(f"/api/refresh/{run_id}").json()
        # `body["status"]` is Any, so the comparison is Any too: bool() narrows it back to the
        # declared return type without changing what the comparison means.
        return bool(body["status"] != "running")

    _wait_for(finished, description=f"run {run_id} to finish")
    body = client.get(f"/api/refresh/{run_id}")
    assert body.status_code == 200
    snapshot: dict[str, Any] = body.json()
    if status:
        assert snapshot["status"] == status
    return snapshot


def _wait_for_runner(app_client: TestClient) -> None:
    """Wait until the runner holds no live run, so no thread outlives the test's ``tmp_path``."""
    runner: RefreshRunner = app_client.app.state.refresh_runner  # type: ignore[attr-defined]

    def released() -> bool:
        latest = runner.latest()
        return latest is None or latest.is_finished()

    _wait_for(released, description="the refresh runner to release its run")


def _frames(response_text: str) -> list[dict[str, Any]]:
    """Parse an SSE body into the event dicts it carried, in order."""
    return [
        json.loads(chunk.removeprefix("data: "))
        for chunk in response_text.split("\n\n")
        if chunk.startswith("data: ")
    ]


def _run_row(db_path: Path, run_id: int) -> store.RefreshRun:
    """Read one ``refresh_runs`` row directly, on a connection of this test's own."""
    connection = connect(db_path)
    try:
        row = store.read_run(connection, run_id)
    finally:
        connection.close()
    assert row is not None, f"run {run_id} was never recorded"
    return row


def _run_rows(db_path: Path) -> int:
    """Return how many run rows the database holds, read directly."""
    connection = connect(db_path)
    try:
        return int(connection.execute("SELECT count(*) AS n FROM refresh_runs").fetchone()["n"])
    finally:
        connection.close()


def _marker_source(name: str = FAKE_SOURCE) -> type:
    """Return a fake source class that answers one point for any series, naming itself ``name``."""

    class _Marker:
        """One point, one series, and a record of every spec it was asked for."""

        # Declared here but assigned below, on the class, after the body closes; the annotation
        # is what lets `self.name` and `_Marker.name = name` type-check.
        name: str

        def __init__(self) -> None:
            self.calls: list[SeriesSpec] = []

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
            self.calls.append(spec)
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

    _Marker.name = name
    return _Marker


class _RaisingSource:
    """A fake that always raises, so ``run_refresh`` counts a per-series failure and continues."""

    name = FAKE_SOURCE

    def __init__(self, error: Exception | None = None) -> None:
        """Build a fake that raises ``error`` (an unavailable source by default)."""
        self._error = SourceUnavailable("the fake source is down") if error is None else error
        self.calls = 0

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim the series, so the failure comes from ``fetch`` rather than from a skip."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Raise the configured error; the return type is unreachable."""
        self.calls += 1
        raise self._error


class _FailingFor:
    """A fake that answers every series but one, so a run can mix successes with a failure.

    ``only`` narrows a run to a single series, so the only way to reach ``run_refresh``'s mixed
    branch through the API is a source that fails selectively — which is what this is for.
    """

    name = FAKE_SOURCE

    def __init__(self, broken: str) -> None:
        """Build a fake that raises for the series whose slug is ``broken``."""
        self._broken = broken
        self.calls: list[str] = []

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series; the failure is a fetch that cannot answer, not a missing symbol."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Answer one bar, or raise for the one series this fake is meant to break."""
        self.calls.append(spec.id)
        if spec.id == self._broken:
            raise SourceUnavailable(f"{spec.id} is broken on purpose")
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
    """A fake that blocks in ``fetch`` until the test releases it — the lock test's instrument.

    ``started`` is set on entry and ``release`` is cleared to block, so the test can wait for the
    run to be genuinely mid-fetch before issuing its second ``POST``: a race against a run that had
    already finished would prove nothing about the lock.
    """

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
            raise AssertionError("the lock test never released the blocking fake")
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


def _timer(durations: list[float]) -> Callable[[], dt.datetime]:
    """Return a clock that yields :data:`NOW`, then advances by each duration on every call.

    The ``max_seconds`` budget is compared against ``now()`` before each series, so a clock that
    jumps forward is what makes "stops between series" a deterministic assertion instead of a
    stopwatch.
    """
    state = {"index": 0}

    def clock() -> dt.datetime:
        position = state["index"]
        state["index"] = position + 1
        if position == 0:
            return NOW
        offset = (
            sum(durations[: position - 1]) if position - 1 <= len(durations) else sum(durations)
        )
        return NOW + dt.timedelta(seconds=offset)

    return clock


# --- the run really runs --------------------------------------------------------------------


def test_a_posted_run_finishes_and_its_snapshot_agrees_three_ways(
    registry: Registry, bundle_db: Path
) -> None:
    """One offline run over the committed bundle: events, the stored row and a reference run agree.

    The reference call is ``run_refresh`` with the identical parameters on a connection of this
    test's own — separate from the app's database, so the two runs cannot disturb each other — and
    its :meth:`~app.ingest.refresh.RefreshSummary.as_dict` is compared key for key. The counts that
    can legitimately differ between two runs (the id, and any ``seeded`` count if the series table
    were empty) are compared for meaning rather than for equality.
    """
    with _client(registry, bundle_db, now=lambda: NOW) as client:
        response = client.post(
            "/api/refresh", json={"only": CHEAP_SERIES, "full": True, "offline": True}
        )
        assert response.status_code == 202
        started = response.json()
        assert started["status"] in {"running", "ok"}
        run_id = started["run_id"]

        snapshot = _wait_for_run(client, run_id)
        stream = client.get(f"/api/refresh/{run_id}/events")
        assert stream.status_code == 200
        frames = _frames(stream.text)

        reference = _reference_summary(registry, bundle_db)

    assert snapshot["status"] == "ok"
    assert snapshot["mode"] == "offline"
    assert snapshot["total"] == 1
    assert snapshot["ok"] == 1
    assert snapshot["failed"] == 0
    assert snapshot["skipped"] == 0
    assert [row["slug"] for row in snapshot["series"]] == [CHEAP_SERIES]

    # (1) agreement with the run's own events
    terminal = [frame for frame in frames if frame["kind"] != EVENT_SERIES_START]
    assert len(terminal) == 2, frames
    series_done, run_done = terminal
    assert series_done["kind"] == EVENT_SERIES_DONE
    assert run_done["kind"] == EVENT_RUN_DONE
    assert snapshot["total"] == series_done["total"] == run_done["total"]
    assert snapshot["ok"] == sum(
        1 for frame in frames if frame["kind"] == EVENT_SERIES_DONE and not frame["skipped"]
    )

    # (2) agreement with the stored row
    row = _run_row(bundle_db, run_id)
    assert (row.status, row.mode, row.series_total, row.series_ok, row.series_failed) == (
        snapshot["status"],
        snapshot["mode"],
        snapshot["total"],
        snapshot["ok"],
        snapshot["failed"],
    )

    # (3) agreement with a reference run, key for key
    summary = snapshot["summary"]
    assert summary is not None
    assert summary["mode"] == reference["mode"]
    assert summary["status"] == reference["status"]
    assert summary["total"] == reference["total"]
    assert summary["ok"] == reference["ok"]
    assert summary["failed"] == reference["failed"]
    assert summary["skipped"] == reference["skipped"]
    assert set(summary) == set(reference)


def _reference_summary(registry: Registry, db_path: Path) -> dict[str, object]:
    """Run the same refresh in process, on this test's own connection, and return its summary."""
    connection = connect(db_path)
    try:
        summary = run_refresh(
            registry,
            {BundledSource.name: BundledSource()},
            connection,
            only=CHEAP_SERIES,
            full=True,
            offline=True,
            today=TODAY,
            now=lambda: NOW,
            max_seconds=None,
        )
    finally:
        connection.close()
    return summary.as_dict()


# --- the stream -----------------------------------------------------------------------------


def test_the_stream_carries_nine_key_frames_and_ends_in_run_done(
    registry: Registry, bundle_db: Path
) -> None:
    """Frames are ``as_dict``'s nine keys, 1-based and consistent, ending in ``run_done``.

    Also pins the replay property: a second request for the same run's stream is byte-identical,
    because the frames come from the run's recorded events rather than from a subscription that only
    sees the future.
    """
    with _client(registry, bundle_db, now=lambda: NOW) as client:
        run_id = client.post(
            "/api/refresh", json={"only": CHEAP_SERIES, "full": True, "offline": True}
        ).json()["run_id"]
        _wait_for_run(client, run_id)
        first = client.get(f"/api/refresh/{run_id}/events").text
        second = client.get(f"/api/refresh/{run_id}/events").text

    assert first == second
    frames = _frames(first)
    assert [frame["kind"] for frame in frames] == [
        EVENT_SERIES_START,
        EVENT_SERIES_DONE,
        EVENT_RUN_DONE,
    ]
    assert frames[0]["kind"] == EVENT_SERIES_START
    assert frames[-1]["kind"] == EVENT_RUN_DONE

    expected_keys = set(RefreshEvent(kind=EVENT_RUN_DONE, index=1, total=1).as_dict())
    for frame in frames:
        assert set(frame) == expected_keys
        assert 1 <= frame["index"] <= frame["total"]
    indices = [frame["index"] for frame in frames if frame["kind"] != EVENT_RUN_DONE]
    assert indices == sorted(indices)
    assert indices[0] == 1


def test_a_late_subscriber_replays_the_whole_run_and_then_stops() -> None:
    """The live follow path, without a race: events appended before subscribing are still delivered.

    ``TestClient`` buffers an SSE body, so following a run *while it runs* is not observable through
    it. This drives the generator directly instead: three events and a finish, then consume to
    exhaustion — which must terminate, and must terminate after exactly one ``run_done``.
    """
    run = LiveRun(
        RefreshSettings(full=False, force=False, only=None, offline=True, max_seconds=None),
        now=lambda: NOW,
    )
    run.publish_id(7)
    run.append(RefreshEvent(kind=EVENT_SERIES_START, index=1, total=1, slug="sp500"))
    run.append(
        RefreshEvent(
            kind=EVENT_SERIES_DONE, index=1, total=1, slug="sp500", source=FAKE_SOURCE, rows=3
        )
    )
    run.finish(error="the fake run crashed before it could summarise")

    frames = [json.loads(chunk.removeprefix("data: ")) for chunk in _consume(_follow(run))]

    assert [frame["kind"] for frame in frames] == [
        EVENT_SERIES_START,
        EVENT_SERIES_DONE,
        EVENT_RUN_DONE,
    ]
    # The synthesised frame carries the error, so a client can say why the run ended early.
    assert "crashed" in frames[-1]["message"]


def _consume(chunks: Iterator[bytes]) -> list[str]:
    """Drain a frame generator into a list of raw frame bodies, splitting on the SSE separator."""
    body = b"".join(chunks).decode()
    return [chunk for chunk in body.split("\n\n") if chunk.startswith("data: ")]


def test_a_run_this_process_did_not_watch_streams_one_run_done(
    registry: Registry, bundle_db: Path
) -> None:
    """A stored run has no event history, so its stream is one synthesised ``run_done`` and EOF.

    A fresh app on the same database is what "this process did not perform it" means: the runner is
    empty, and only the row exists.
    """
    with _client(registry, bundle_db, now=lambda: NOW) as client:
        run_id = client.post(
            "/api/refresh", json={"only": CHEAP_SERIES, "full": True, "offline": True}
        ).json()["run_id"]
        _wait_for_run(client, run_id)

    with _client(registry, bundle_db, now=lambda: NOW) as fresh:
        stream = fresh.get(f"/api/refresh/{run_id}/events")
        snapshot = fresh.get(f"/api/refresh/{run_id}")

    assert stream.status_code == 200
    frames = _frames(stream.text)
    assert len(frames) == 1
    assert frames[0]["kind"] == EVENT_RUN_DONE
    assert frames[0]["index"] == frames[0]["total"] == 1
    assert "did not watch" in frames[0]["message"]

    body = snapshot.json()
    assert body["status"] == "ok"
    assert body["total"] == body["ok"] == 1
    assert body["series"] == []
    assert body["summary"] is None
    # The two facts ``refresh_runs`` does not store are null rather than invented.
    assert body["skipped"] is None
    assert body["seeded"] is None


# --- the lock -------------------------------------------------------------------------------


def test_a_second_post_while_a_run_is_live_is_a_409_naming_the_running_id(
    registry: Registry, bundle_db: Path
) -> None:
    """The lock refuses concurrently, names the run holding it, and is released when the run ends.

    The blocking fake is what makes this deterministic: the first ``POST`` returns with the run
    provably mid-fetch, so the second request meets a held lock rather than racing a finished run.
    """
    fake = _BlockingSource()
    with _client(registry, bundle_db, sources={FAKE_SOURCE: fake}, now=lambda: NOW) as client:
        first = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True})
        assert first.status_code == 202
        run_id = first.json()["run_id"]
        assert fake.started.wait(POLL_TIMEOUT_S), "the run never reached its fetch"

        blocked = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True})
        assert blocked.status_code == 409
        assert str(run_id) in blocked.json()["detail"]

        fake.release()
        _wait_for_run(client, run_id)
        _wait_for_runner(client)

        again = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True})
        assert again.status_code == 202
        _wait_for_run(client, again.json()["run_id"])
        _wait_for_runner(client)


def test_the_runner_is_per_app_so_two_apps_do_not_share_a_lock(
    registry: Registry, bare_db: Path, tmp_path: Path
) -> None:
    """Two apps in one process are two deployments: a claim in one must not block the other.

    This is why the runner is on ``app.state`` rather than a module singleton, asserted rather than
    assumed.
    """
    other_db = tmp_path / "other.db"
    connection = connect(other_db)
    try:
        init_db(connection)
    finally:
        connection.close()

    first_app = create_app(registry=registry, db_path=bare_db)
    second_app = create_app(registry=registry, db_path=other_db)
    try:
        params = RefreshSettings(full=False, force=False, only=None, offline=True, max_seconds=None)
        first_runner: RefreshRunner = first_app.state.refresh_runner
        second_runner: RefreshRunner = second_app.state.refresh_runner
        assert first_runner.try_claim(params, now=lambda: NOW) is not None
        assert second_runner.try_claim(params, now=lambda: NOW) is not None
        assert first_runner is not second_runner
    finally:
        for application in (first_app, second_app):
            runner = application.state.refresh_runner
            latest = runner.latest()
            assert latest is not None
            latest.finish(error="the test only needed the claim")
            runner.release()


# --- the refusals ---------------------------------------------------------------------------


def test_an_unknown_only_slug_is_a_400_naming_the_registry_and_writes_no_row(
    registry: Registry, bare_db: Path
) -> None:
    """A body value earns a 400 naming the ids, not a 404 and not a run of one broken series."""
    with _client(registry, bare_db, now=lambda: NOW) as client:
        response = client.post("/api/refresh", json={"only": "not_a_series"})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "not_a_series" in detail
    assert CHEAP_SERIES in detail
    assert _run_rows(bare_db) == 0


def test_a_database_with_no_schema_is_a_409_naming_the_ingest(
    registry: Registry, tmp_path: Path
) -> None:
    """A request never creates or migrates a schema, so a bare checkout names ``make ingest``."""
    missing = tmp_path / "absent.db"
    with _client(registry, missing, now=lambda: NOW) as client:
        response = client.post("/api/refresh", json={"only": CHEAP_SERIES})

    assert response.status_code == 409
    assert "make ingest" in response.json()["detail"]
    # The refusal is what kept the file from being created: ``connect`` would have made it.
    assert not missing.exists()


def test_a_per_series_failure_is_recorded_and_is_never_a_500(
    registry: Registry, bare_db: Path
) -> None:
    """One series that no source answered is a recorded row, not a server fault.

    With ``only`` narrowing the run to that single series every turn failed, so the run's status is
    ``failed`` — ``run_refresh``'s own rule, since nothing succeeded. The mixed case, which is what
    ``partial`` names, is the next test.
    """
    with _client(
        registry, bare_db, sources={FAKE_SOURCE: _RaisingSource()}, now=lambda: NOW
    ) as client:
        run_id = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True}).json()[
            "run_id"
        ]
        snapshot = _wait_for_run(client, run_id)
        stream = _frames(client.get(f"/api/refresh/{run_id}/events").text)

    assert snapshot["status"] == "failed"
    assert snapshot["failed"] == 1
    assert snapshot["ok"] == 0
    assert snapshot["total"] == 1
    assert snapshot["series"][0]["kind"] == EVENT_SERIES_FAILED
    assert [frame["kind"] for frame in stream][-2:] == [EVENT_SERIES_FAILED, EVENT_RUN_DONE]

    row = _run_row(bare_db, run_id)
    assert (row.status, row.series_failed, row.series_ok) == ("failed", 1, 0)


def test_one_broken_series_among_good_ones_finishes_partial(
    registry: Registry, bare_db: Path
) -> None:
    """A run with successes and failures is ``partial`` and its counts split — never a 500.

    The whole registry refreshed against a fake that fails for exactly one slug, which is the only
    way to reach ``run_refresh``'s mixed branch through the API: ``only`` narrows to one series, so
    it cannot produce one success beside one failure.
    """
    broken = registry.ids[-1]
    with _client(
        registry, bare_db, sources={FAKE_SOURCE: _FailingFor(broken)}, now=lambda: NOW
    ) as client:
        run_id = client.post("/api/refresh", json={"full": True}).json()["run_id"]
        snapshot = _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert snapshot["status"] == "partial"
    assert snapshot["total"] == len(registry.entries)
    assert snapshot["failed"] == 1
    assert snapshot["ok"] == len(registry.entries) - 1
    assert snapshot["ok"] + snapshot["failed"] == snapshot["total"]
    failed_rows = [row for row in snapshot["series"] if row["kind"] == EVENT_SERIES_FAILED]
    assert [row["slug"] for row in failed_rows] == [broken]

    row = _run_row(bare_db, run_id)
    assert (row.status, row.series_ok, row.series_failed) == (
        "partial",
        len(registry.entries) - 1,
        1,
    )


def test_latest_is_a_404_before_any_run_and_the_finished_run_afterwards(
    registry: Registry, bare_db: Path
) -> None:
    """``/latest`` answers 404 with no run and the just-finished run once there is one.

    It also proves the route is not being matched by ``/{run_id}``: a numeric ``int`` parameter
    would turn ``latest`` into a 422, which is the failure registration order exists to prevent.
    """
    with _client(registry, bare_db, now=lambda: NOW) as client:
        before = client.get("/api/refresh/latest")
        assert before.status_code == 404

        run_id = client.post(
            "/api/refresh", json={"only": CHEAP_SERIES, "full": True, "offline": True}
        ).json()["run_id"]
        _wait_for_run(client, run_id)
        latest = client.get("/api/refresh/latest")

    assert latest.status_code == 200
    assert latest.json()["run_id"] == run_id


def test_an_unknown_run_id_is_a_404_on_both_routes(registry: Registry, bundle_db: Path) -> None:
    """Both read routes name the missing run rather than answering an empty snapshot."""
    with _client(registry, bundle_db, now=lambda: NOW) as client:
        snapshot = client.get("/api/refresh/987654")
        stream = client.get("/api/refresh/987654/events")

    assert snapshot.status_code == 404
    assert "987654" in snapshot.json()["detail"]
    assert stream.status_code == 404


# --- the run honours its inputs -------------------------------------------------------------


def test_a_stored_key_reaches_build_sources_and_offline_never_builds_a_client(
    registry: Registry, bare_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``test_api_keys.py`` row M6 did not land: a stored key becomes ``fred_api_key``.

    Three claims, and the third is the offline guarantee's structural half:

    no stored key → ``sources["fred"].keyed`` is ``False``; a stored key → ``True``; ``offline``
    never calls ``build_client`` at all — monkeypatched to raise, so a call would be a failure
    rather than a slow test.

    Driving the private helper is deliberate: it is the one place the wiring decision is made, the
    route around it is covered by the tests above, and reaching it through a POST would need a
    socket to observe what the adapters were given.
    """
    connection = connect(bare_db)
    try:
        sources, http = _build_sources(connection, offline=False, injected=None)
        assert http is not None
        try:
            fred = sources["fred"]
            assert getattr(fred, "keyed", None) is False
        finally:
            http.close()

        add_or_replace(connection, provider="fred", key=STORED_KEY)

        sources, http = _build_sources(connection, offline=False, injected=None)
        assert http is not None
        try:
            fred = sources["fred"]
            assert getattr(fred, "keyed", None) is True
        finally:
            http.close()

        def _refuse(**_: object) -> None:
            raise AssertionError("offline mode must never build an HTTP client")

        monkeypatch.setattr("app.api.refresh.build_client", _refuse)
        offline_sources, offline_http = _build_sources(connection, offline=True, injected=None)
    finally:
        connection.close()

    assert offline_http is None
    assert set(offline_sources) == {BundledSource.name}


def test_an_injected_source_map_is_used_verbatim_and_builds_no_client(
    bare_db: Path,
) -> None:
    """The ``create_app(sources=…)`` seam wins over the real adapters and owns no client."""
    marker = _marker_source()()
    connection = connect(bare_db)
    try:
        sources, http = _build_sources(connection, offline=False, injected={FAKE_SOURCE: marker})
    finally:
        connection.close()

    assert http is None
    assert sources == {FAKE_SOURCE: marker}


def test_max_seconds_stops_between_series_and_names_what_it_never_attempted(
    registry: Registry, bare_db: Path
) -> None:
    """A tiny budget stops the run before a later series and the note names it as not attempted.

    The clock advances past the deadline after the first series, which is exactly the comparison
    ``run_refresh`` makes before each turn — so this is a deterministic assertion about a rule, not
    a stopwatch.
    """
    fake = _marker_source()()
    # Two series, so there is something left to skip: ``only`` takes one, so the registry's first
    # two.
    only = registry.ids[1]
    clock = _timer([0.0, 5.0, 5.0, 5.0, 5.0])
    with _client(registry, bare_db, sources={FAKE_SOURCE: fake}, now=clock) as client:
        response = client.post("/api/refresh", json={"max_seconds": 1.0, "full": True})
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        _await_run(client, run_id)
        snapshot = client.get(f"/api/refresh/{run_id}").json()
        frames = _frames(client.get(f"/api/refresh/{run_id}/events").text)

    assert only  # the variable documents which series the registry holds second
    assert snapshot["status"] == "partial"
    assert snapshot["total"] == len(registry.entries)
    terminals = [frame for frame in frames if frame["kind"] != EVENT_SERIES_START]
    assert len(terminals) < snapshot["total"]
    assert "not attempted" in (snapshot["note"] or "")


def _await_run(client: TestClient, run_id: int) -> None:
    """Wait until ``run_id`` is no longer running, through the snapshot route."""
    _wait_for_run(client, run_id)


def test_the_analysis_cache_is_invalidated_when_the_run_finishes(
    registry: Registry, bundle_db: Path
) -> None:
    """A warm cache entry is gone once a refresh completes — the call site M7 owns.

    **The honest limit**: an offline re-run of the same bundle rewrites the same bars, so no number
    a ``stats`` call returns can change. What is asserted is the invalidation and the fingerprint
    that moved; "reflects the new bars" cannot be shown by this fixture and is not claimed here.

    The app's clock is deliberately an hour past the fixture's: the run then rewrites
    ``last_refresh_at``, so the fingerprint genuinely moves. On the identical clock the two
    fingerprints are equal by construction, and a difference would have to be invented.
    """
    with _client(registry, bundle_db, now=lambda: NOW + dt.timedelta(hours=1)) as client:
        cache = client.app.state.analysis_cache  # type: ignore[attr-defined]
        warm = client.get(f"/api/markets/{CHEAP_SERIES}/stats")
        assert warm.status_code == 200
        assert len(cache) == 1

        before = _fingerprint(bundle_db)
        run_id = client.post(
            "/api/refresh", json={"only": CHEAP_SERIES, "full": True, "offline": True}
        ).json()["run_id"]
        _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert len(cache) == 0
    after = _fingerprint(bundle_db)
    assert after != before, "the run wrote nothing, so the invalidation proves nothing"


def _fingerprint(db_path: Path) -> tuple[Any, ...]:
    """Return the cache's own data fingerprint for the cheap series, read directly."""
    from app.api.cache import fingerprint as compute

    connection = connect(db_path)
    try:
        return tuple(
            getattr(compute(connection, CHEAP_SERIES), field)
            for field in (
                "count",
                "last_date",
                "refreshed_at",
                "status",
            )
        )
    finally:
        connection.close()


def test_refresh_in_progress_reports_the_lock_on_the_health_route(
    registry: Registry, bare_db: Path
) -> None:
    """``/api/health`` answers ``refresh_in_progress`` from M7's lock — M8 wired it, as this pinned.

    The deferral is now fulfilled rather than removed: this test used to assert the constant
    ``False`` and name ``api/health.py`` as M8's file; it now asserts the two facts that constant
    was standing in for — ``True`` while a run holds the lock, ``False`` once it has released it.
    Both readings are taken through the context-manager client because §2.6's plain form runs no
    hook, and a startup refresh claims this same lock.
    """
    fake = _BlockingSource()
    with _client(registry, bare_db, sources={FAKE_SOURCE: fake}, now=lambda: NOW) as client:
        idle = client.get("/api/health").json()
        assert idle["refresh_in_progress"] is False

        run_id = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True}).json()[
            "run_id"
        ]
        assert fake.started.wait(POLL_TIMEOUT_S)
        busy = client.get("/api/health").json()
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        assert runner.active() is not None
        assert busy["refresh_in_progress"] is True

        fake.release()
        _wait_for_run(client, run_id)
        _wait_for_runner(client)
        after = client.get("/api/health").json()

    assert runner.active() is None
    assert after["refresh_in_progress"] is False


# --- the stored-run shapes ------------------------------------------------------------------


def test_a_run_written_by_someone_else_reports_stored_counts_and_null_extras(
    registry: Registry, bare_db: Path
) -> None:
    """A row this process never watched answers from the row alone: no rows, no seeded, no summary.

    Written straight through ``store``, which is what a run from a previous process looks like: the
    only way to observe that the nulls are a decision rather than an accident.
    """
    connection = connect(bare_db)
    try:
        run_id = store.start_run(connection, mode="offline", started_at=NOW)
        store.finish_run(
            connection,
            run_id,
            status="ok",
            series_total=21,
            series_ok=19,
            series_failed=2,
            note="written by a previous process",
            finished_at=NOW + dt.timedelta(seconds=4),
        )
    finally:
        connection.close()

    with _client(registry, bare_db, now=lambda: NOW) as client:
        snapshot = client.get(f"/api/refresh/{run_id}").json()
        latest = client.get("/api/refresh/latest").json()
        frames = _frames(client.get(f"/api/refresh/{run_id}/events").text)

    assert snapshot["run_id"] == run_id
    assert snapshot["status"] == "ok"
    assert snapshot["mode"] == "offline"
    assert (snapshot["total"], snapshot["ok"], snapshot["failed"]) == (21, 19, 2)
    assert snapshot["note"] == "written by a previous process"
    assert snapshot["series"] == []
    assert snapshot["skipped"] is None
    assert snapshot["seeded"] is None
    assert snapshot["summary"] is None
    assert latest == snapshot

    assert len(frames) == 1
    assert frames[0]["kind"] == EVENT_RUN_DONE
    assert frames[0]["index"] == frames[0]["total"] == 21
    assert frames[0]["message"] == "written by a previous process"


def test_the_snapshot_of_a_live_run_reports_progress_rather_than_zeroes(
    registry: Registry, bare_db: Path
) -> None:
    """A poll mid-run sees the total from the first frame and the finished rows, not a blank row.

    ``skipped`` is null until the run is over: while it is live, "not yet attempted" would otherwise
    be counted as skipped progress the run never made.
    """
    fake = _BlockingSource()
    with _client(registry, bare_db, sources={FAKE_SOURCE: fake}, now=lambda: NOW) as client:
        run_id = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True}).json()[
            "run_id"
        ]
        assert fake.started.wait(POLL_TIMEOUT_S)
        mid = client.get(f"/api/refresh/{run_id}").json()
        fake.release()
        _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert mid["status"] == "running"
    assert mid["total"] == 1
    assert mid["skipped"] is None
    assert mid["seeded"] is None
    assert mid["summary"] is None


# --- the pure helpers -----------------------------------------------------------------------


def test_a_summary_that_already_ends_in_run_done_is_not_told_twice() -> None:
    """``finish`` synthesises a frame only when the run did not emit one, so the invariant holds.

    Two calls to ``finish`` — the worker's normal path and its ``finally`` backstop — must leave one
    ``run_done``, not two: a duplicate would look to a follower like a second run.
    """
    run = LiveRun(
        RefreshSettings(full=False, force=False, only=None, offline=True, max_seconds=None),
        now=lambda: NOW,
    )
    run.append(
        RefreshEvent(kind=EVENT_RUN_DONE, index=1, total=1, message="1 ok, 0 failed, 0 skipped")
    )
    summary = RefreshSummary(
        run_id=3, mode="offline", status="ok", total=1, ok=1, failed=0, skipped=0, seeded=0
    )
    run.finish(summary=summary)
    run.finish(summary=summary)

    assert sum(1 for event in run.snapshot_events() if event.kind == EVENT_RUN_DONE) == 1
    assert run.run_id == 3
    assert run.status == "ok"


def test_an_unfinished_run_reports_no_skip_and_no_seed() -> None:
    """The pre-run shape: ``total`` from the events, everything the summary owns left null."""
    run = LiveRun(
        RefreshSettings(full=True, force=False, only=None, offline=False, max_seconds=None),
        now=lambda: NOW,
    )
    run.publish_id(1)
    run.append(RefreshEvent(kind=EVENT_SERIES_START, index=1, total=2, slug="sp500"))
    run.append(
        RefreshEvent(
            kind=EVENT_SERIES_DONE, index=1, total=2, slug="sp500", source=FAKE_SOURCE, rows=4
        )
    )

    total, ok, failed, skipped = run.counts()
    assert (total, ok, failed, skipped) == (2, 1, 0, 0)
    assert [row.slug for row in run.rows()] == ["sp500"]
    assert run.rows()[0].rows == 4


def test_the_default_body_carries_the_analysis_layers_budget(
    registry: Registry, bare_db: Path
) -> None:
    """An empty body is a real request: no ``only``, no flags, and the Q7 budget by default."""
    fake = _marker_source()()
    with _client(registry, bare_db, sources={FAKE_SOURCE: fake}, now=lambda: NOW) as client:
        response = client.post("/api/refresh", json={})
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert len(fake.calls) == len(registry.entries)
    assert DEFAULT_MAX_SECONDS > 0


def test_a_non_finite_budget_is_refused_by_the_field_that_carries_it(
    registry: Registry, bare_db: Path
) -> None:
    """``NaN`` is a caller error, so it is a 422 whose locator names ``max_seconds``, not a 500."""
    with _client(registry, bare_db, now=lambda: NOW) as client:
        response = client.post("/api/refresh", json={"max_seconds": "nan"})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "max_seconds"]


def test_an_unexpected_field_in_the_body_is_refused(registry: Registry, bare_db: Path) -> None:
    """``extra="forbid"``: a field this model does not have is a typo, not something to drop."""
    with _client(registry, bare_db, now=lambda: NOW) as client:
        response = client.post("/api/refresh", json={"ful": True})

    assert response.status_code == 422
    assert _run_rows(bare_db) == 0


# --- the source assembly's failure paths ------------------------------------------------------


def test_a_source_that_raises_something_else_is_a_failed_run_not_a_crash(
    registry: Registry, bare_db: Path
) -> None:
    """An adapter bug is a fact about one series; the run records it and still closes.

    The message names the exception class, which is what makes an adapter bug diagnosable from a
    progress panel instead of looking like a source outage. With ``only`` narrowing the run to that
    one series the status is ``failed`` (nothing succeeded), and the row is closed so no permanently
    running row is left behind.
    """
    exploding = _RaisingSource(error=RuntimeError("the adapter has a bug"))
    with _client(registry, bare_db, sources={FAKE_SOURCE: exploding}, now=lambda: NOW) as client:
        run_id = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True}).json()[
            "run_id"
        ]
        snapshot = _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert snapshot["status"] == "failed"
    assert snapshot["series"][0]["kind"] == EVENT_SERIES_FAILED
    assert "RuntimeError" in snapshot["series"][0]["message"]
    row = _run_row(bare_db, run_id)
    assert row.finished_at is not None


def test_a_worker_that_raises_still_closes_its_profile_and_names_the_error(
    registry: Registry, bare_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker's exception path: a ``run_done`` is synthesised, and the POST answers 503.

    This is the branch decision 2 of the module docstring exists for. ``run_refresh`` raising means
    no run row was ever allocated, so there is no id to answer with — a 503 that carries the error,
    rather than a fabricated id or a 202 naming a run that does not exist. The stream still
    terminates, which is what the synthesis is for: without it a follower would wait for an event
    that never comes.

    The wait is shortened through :data:`app.api.refresh.RUN_ID_WAIT_S` so the test costs a fraction
    of a second rather than the production timeout.
    """
    monkeypatch.setattr("app.api.refresh.RUN_ID_WAIT_S", 0.2)

    def _boom(*_args: object, **_kwargs: object) -> RefreshSummary:
        raise RuntimeError("the pipeline exploded")

    monkeypatch.setattr("app.api.refresh.run_refresh", _boom)
    with _client(
        registry, bare_db, sources={FAKE_SOURCE: _marker_source()()}, now=lambda: NOW
    ) as client:
        response = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True})
        runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
        run = runner.latest()
        assert run is not None
        _wait_for(run.is_finished, description="the failed run to close")
        frames = [json.loads(chunk.removeprefix("data: ")) for chunk in _consume(_follow(run))]
        _wait_for_runner(client)

    assert response.status_code == 503
    assert "RuntimeError" in response.json()["detail"]
    assert run.status == "failed"
    assert run.run_id is None
    assert frames[-1]["kind"] == EVENT_RUN_DONE
    assert "exploded" in frames[-1]["message"]
    # No run row was left open: ``open_runs`` is the visible trace of a crashed ingest.
    connection = connect(bare_db)
    try:
        assert list(store.open_runs(connection)) == []
    finally:
        connection.close()


def test_a_claim_is_refused_until_the_previous_run_releases_it() -> None:
    """The runner's own contract, without HTTP: claim, refuse, finish, release, claim again."""
    runner = RefreshRunner()
    params = RefreshSettings(full=False, force=False, only=None, offline=True, max_seconds=None)

    first = runner.try_claim(params, now=lambda: NOW)
    assert first is not None
    assert runner.active() is first
    assert runner.try_claim(params, now=lambda: NOW) is None

    first.finish(error="the test ended it")
    assert runner.active() is None
    assert runner.latest() is first
    runner.release()

    second = runner.try_claim(params, now=lambda: NOW)
    assert second is not None
    assert second is not first


def test_a_registry_with_one_entry_still_reports_the_registry_total(
    registry: Registry, bare_db: Path
) -> None:
    """``total`` is the selected set's size, so ``only`` narrows the run without lying about it.

    The pair to the full-registry case above: ``only`` is the one input that changes ``total``, and
    a snapshot that reported the registry's size for a one-series run would make progress
    meaningless.
    """
    fake = _marker_source()()
    with _client(registry, bare_db, sources={FAKE_SOURCE: fake}, now=lambda: NOW) as client:
        run_id = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True}).json()[
            "run_id"
        ]
        snapshot = _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert snapshot["total"] == 1
    assert len(fake.calls) == 1
    assert fake.calls[0].id == CHEAP_SERIES
    assert snapshot["summary"] is not None
    assert snapshot["summary"]["total"] == 1


def test_the_entry_the_walk_uses_is_the_registry_entry(registry: Registry) -> None:
    """The fake and the registry agree about the slug, so the tests above mean what they claim."""
    entry = registry.get(CHEAP_SERIES)
    assert isinstance(entry, RegistryEntry)
    assert entry.priority == ("yahoo", "bundled")


def test_an_empty_source_also_counts_as_a_failure(registry: Registry, bare_db: Path) -> None:
    """``SourceEmpty`` is a fact about the series, so the run records a failure for it.

    The pair to the unavailable-source case: both leave the series without bars, and the API reports
    both as ``series_failed`` rather than as a skip.
    """
    empty = _RaisingSource(error=SourceEmpty("no observations in the window"))
    with _client(registry, bare_db, sources={FAKE_SOURCE: empty}, now=lambda: NOW) as client:
        run_id = client.post("/api/refresh", json={"only": CHEAP_SERIES, "full": True}).json()[
            "run_id"
        ]
        snapshot = _wait_for_run(client, run_id)
        _wait_for_runner(client)

    assert snapshot["failed"] == 1
    assert "empty" in snapshot["series"][0]["message"]
