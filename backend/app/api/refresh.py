"""The refresh trigger and its progress: start a run, poll it, stream it, resume it.

pipeline:

  id.
  far.
  ``run_done``.
  view.

answer:

   readers.
   id.
   id.
   again.
   memory.
   gives.
   messages.

too.

it.

over.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from app.api.cache import AnalysisCache, get_cache
from app.api.deps import get_offline, get_registry
from app.api.schemas import FiniteQueryFloat
from app.config import settings
from app.db import connect
from app.ingest import store
from app.ingest.refresh import (
    DEFAULT_MAX_SECONDS,
    EVENT_RUN_DONE,
    EVENT_SERIES_DONE,
    EVENT_SERIES_FAILED,
    MODE_FULL,
    MODE_INCREMENTAL,
    MODE_OFFLINE,
    RefreshEvent,
    RefreshSummary,
    run_refresh,
    utc_now,
)
from app.ingest.registry import Registry
from app.keystore import read as read_key
from app.redaction import redact
from app.sources import BundledSource, build_sources
from app.sources.base import Source
from app.sources.http import HttpClient, build_client

router = APIRouter(prefix="/api")

# How long a POST waits for the worker to publish the run id ``run_refresh`` allocated. Tied to the
# connection's busy timeout (``db.BUSY_TIMEOUT_MS``): the id arrives after one INSERT and one
# indexed read, so anything longer than the time a blocked writer may take would mean the worker is
# stuck rather than slow.
RUN_ID_WAIT_S = 5.0

# How long an SSE follower sleeps between checks of the event list when there is nothing new. The
# heartbeat, not the latency: a frame published while a subscriber waits is delivered on the next
# wake-up, and 50 ms is far below what a progress panel can notice.
SSE_POLL_S = 0.05

# The SSE frame prefix, and the blank line that ends one frame.
SSE_PREFIX = "data: "
SSE_SEPARATOR = "\n\n"

# The provider a refresh hands its stored key to. ``KEYED_SOURCE_NAMES`` is ``{"fred"}`` today, so
# this is the one keyed adapter a run can carry a credential for.
KEYED_PROVIDER = "fred"

# What a run reads as while it is live: ``refresh_runs.status`` spells a row that has not been
# closed ``running``, so a live run and a crashed-but-open row share the word — which is honest,
# because from a snapshot's point of view they are the same state.
STATUS_RUNNING = "running"

# The status a run that never produced a summary reads as. ``refresh_runs`` accepts ``failed`` and
# nothing else for this, so the two surfaces cannot disagree about the word.
STATUS_FAILED = "failed"


class RefreshIn(BaseModel):
    """The body of a refresh request.

    numbers.

    forever.
    """

    model_config = ConfigDict(extra="forbid")

    full: bool = False
    force: bool = False
    only: str | None = None
    offline: bool = False
    max_seconds: FiniteQueryFloat | None = DEFAULT_MAX_SECONDS


class RefreshStartedOut(BaseModel):
    """What a started run answers: its id and the status it is in.

    finished.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: int
    status: str


class RefreshSeriesRowOut(BaseModel):
    """One series as this process watched it: slug, source, and how its turn ended.

    fetch.
    """

    model_config = ConfigDict(extra="forbid")

    slug: str
    kind: str
    source: str | None = None
    rows: int = 0
    flags: list[str] = field(default_factory=list)
    skipped: bool = False
    message: str = ""


class RefreshSnapshotOut(BaseModel):
    """A run's state: the counts, the per-series rows, and the summary when one exists.

    otherwise.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: int
    status: str
    mode: str
    started_at: dt.datetime
    finished_at: dt.datetime | None = None
    note: str | None = None
    total: int
    ok: int
    failed: int
    skipped: int | None = None
    seeded: int | None = None
    series: list[RefreshSeriesRowOut] = field(default_factory=list)
    summary: dict[str, object] | None = None


@dataclass(frozen=True)
class RefreshSettings:
    """Everything the worker needs that came from the request and the process' settings.

    drift.
    """

    full: bool
    force: bool
    only: str | None
    offline: bool
    max_seconds: float | None


class LiveRun:
    """One run as this process saw it: its events, its outcome, and the condition others wait on.

    observe.

    list.

    list.
    """

    def __init__(self, params: RefreshSettings, *, now: Callable[[], dt.datetime]) -> None:
        """Build an empty run, alive and unnamed until the worker publishes its id.

        deterministic.
        """
        self.params = params
        self.run_id: int | None = None
        self.status = STATUS_RUNNING
        self.started_at = now()
        self.finished_at: dt.datetime | None = None
        self.note: str | None = None
        self.error: str | None = None
        self.summary: RefreshSummary | None = None
        self.events: list[RefreshEvent] = []
        self._now = now
        self._condition = threading.Condition()
        self._id_ready = threading.Event()

    def publish_id(self, run_id: int) -> None:
        """Record the id ``run_refresh`` allocated, and wake any request waiting for it."""
        with self._condition:
            self.run_id = run_id
            self._condition.notify_all()
        self._id_ready.set()

    def wait_for_id(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the id, and return whether it arrived."""
        return self._id_ready.wait(timeout)

    def append(self, event: RefreshEvent) -> None:
        """Record one event and wake every follower.

        takes.
        """
        with self._condition:
            self.events.append(event)
            self._condition.notify_all()

    def finish(
        self,
        *,
        summary: RefreshSummary | None = None,
        error: str | None = None,
        note: str | None = None,
    ) -> None:
        """Close the run, synthesising a ``run_done`` when the stream does not already end in one.

        it.

        verbatim.
        """
        with self._condition:
            if self.finished_at is not None:
                return
            self.finished_at = self._now()
            self.summary = summary
            self.note = note
            if summary is not None:
                self.status = summary.status
                self.run_id = summary.run_id
                self._id_ready.set()
            elif error is not None:
                self.status = STATUS_FAILED
                self.error = error
            if not self.events or self.events[-1].kind != EVENT_RUN_DONE:
                total = 0 if summary is None else summary.total
                self.events.append(
                    RefreshEvent(
                        kind=EVENT_RUN_DONE,
                        index=total,
                        total=total,
                        message=self._closing_message(summary=summary, error=error),
                    )
                )
            self._condition.notify_all()

    def wait_for_events(self, seen: int, timeout: float) -> list[RefreshEvent]:
        """Wait up to ``timeout`` for events beyond the first ``seen``, and return what is there.

        timeout.
        """
        with self._condition:
            if len(self.events) <= seen and self.finished_at is None:
                self._condition.wait(timeout)
            return list(self.events[seen:])

    def snapshot_events(self) -> list[RefreshEvent]:
        """Return a copy of the events recorded so far, taken under the lock."""
        with self._condition:
            return list(self.events)

    def is_finished(self) -> bool:
        """Return whether the run has closed, taken under the lock."""
        with self._condition:
            return self.finished_at is not None

    def rows(self) -> list[RefreshSeriesRowOut]:
        """Derive one row per series from the terminal events this run recorded.

        database.
        """
        return [
            RefreshSeriesRowOut(
                slug=event.slug,
                kind=event.kind,
                source=event.source,
                rows=event.rows,
                flags=list(event.flags),
                skipped=event.skipped,
                message=event.message,
            )
            for event in self.snapshot_events()
            if event.slug and event.kind in (EVENT_SERIES_DONE, EVENT_SERIES_FAILED)
        ]

    def counts(self) -> tuple[int, int, int, int]:
        """Return ``(total, ok, failed, skipped)`` as the events so far report them.

        distinction.
        """
        events = self.snapshot_events()
        total = max((event.total for event in events), default=0)
        skipped = sum(1 for event in events if event.kind == EVENT_SERIES_DONE and event.skipped)
        ok = sum(1 for event in events if event.kind == EVENT_SERIES_DONE and not event.skipped)
        failed = sum(1 for event in events if event.kind == EVENT_SERIES_FAILED)
        return total, ok, failed, skipped

    @staticmethod
    def _closing_message(*, summary: RefreshSummary | None, error: str | None) -> str:
        """Return the text of a synthesised ``run_done`` — the error, or the counts, or neither."""
        if error is not None:
            return error
        if summary is not None:
            return f"{summary.ok} ok, {summary.failed} failed, {summary.skipped} skipped"
        return "the run ended without a summary"


class RefreshRunner:
    """The one-run-at-a-time lock, plus the live run it guards and the last run it remembers.

    other.

    all.
    """

    def __init__(self) -> None:
        """Build a runner with no run in flight and no run remembered."""
        self._lock = threading.Lock()
        self._active: LiveRun | None = None
        self._latest: LiveRun | None = None

    def try_claim(
        self, params: RefreshSettings, *, now: Callable[[], dt.datetime]
    ) -> LiveRun | None:
        """Claim the lock for a new run, or return ``None`` when a live run already holds it."""
        with self._lock:
            if self._active is not None and not self._active.is_finished():
                return None
            run = LiveRun(params, now=now)
            self._active = run
            self._latest = run
            return run

    def active(self) -> LiveRun | None:
        """Return the run currently in flight, or ``None`` when there is none."""
        with self._lock:
            active = self._active
        if active is None or active.is_finished():
            return None
        return active

    def latest(self) -> LiveRun | None:
        """Return the most recent run this process started, finished or not."""
        with self._lock:
            return self._latest

    def release(self) -> None:
        """Drop the claim so the next ``POST`` can start a run; a no-op while one is unfinished."""
        with self._lock:
            if self._active is not None and self._active.is_finished():
                self._active = None


def get_runner(request: Request) -> RefreshRunner:
    """Return the runner ``create_app`` built for this app."""
    runner: RefreshRunner = request.app.state.refresh_runner
    return runner


@router.post("/refresh", status_code=202, response_model=RefreshStartedOut)
def start_refresh(
    body: RefreshIn,
    request: Request,
    registry: Annotated[Registry, Depends(get_registry)],
    runner: Annotated[RefreshRunner, Depends(get_runner)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    offline: Annotated[bool, Depends(get_offline)],
) -> RefreshStartedOut:
    """Claim the lock, start the run on a thread and answer its id.

    apart:

       absent.
       ingest.
       id.
       row.

    (§2.7).

    it.
    """
    params = _settings_for(body, offline=offline)
    _refuse_unknown_only(registry, only=body.only)
    _require_run_schema(request)

    clock: Callable[[], dt.datetime] = (
        utc_now if request.app.state.now is None else request.app.state.now
    )
    run = runner.try_claim(params, now=clock)
    if run is None:
        running = runner.active()
        detail = (
            "a refresh is already running"
            if running is None or running.run_id is None
            else f"a refresh is already running as run {running.run_id}"
        )
        raise HTTPException(status_code=409, detail=detail)

    thread = threading.Thread(
        target=_run_target,
        args=(run, registry, request.app.state.db_path, cache, runner),
        kwargs={"injected": request.app.state.sources, "clock": clock},
        name=f"refresh-{id(run):x}",
        daemon=True,
    )
    thread.start()

    if not run.wait_for_id(RUN_ID_WAIT_S):
        _await_id(run, request.app.state.db_path)
    return RefreshStartedOut(run_id=_required_id(run), status=run.status)


@router.get("/refresh/latest", response_model=RefreshSnapshotOut)
def latest_refresh(
    request: Request,
    runner: Annotated[RefreshRunner, Depends(get_runner)],
) -> RefreshSnapshotOut:
    """Return the most recent run, so a reload can resume a progress view.

    that.

    alone.
    """
    run = runner.latest()
    if run is not None and run.run_id is not None:
        return _snapshot_from_run(run)
    stored = _newest_run(request.app.state.db_path)
    if stored is not None:
        return _snapshot_from_row(stored)
    if run is not None:
        raise HTTPException(
            status_code=503,
            detail=(
                "a refresh has started but has not recorded its run yet; "
                "poll `/api/refresh/latest` again"
            ),
        )
    raise HTTPException(status_code=404, detail="no refresh run has been recorded yet")


@router.get("/refresh/{run_id}", response_model=RefreshSnapshotOut)
def get_refresh(
    run_id: int,
    request: Request,
    runner: Annotated[RefreshRunner, Depends(get_runner)],
) -> RefreshSnapshotOut:
    """One run's snapshot: the live rows when this process watched it, the stored counts otherwise.

    in:

      far;
      them;
      404.

    run.
    """
    run = runner.latest()
    if run is not None and run.run_id == run_id:
        return _snapshot_from_run(run)
    stored = _read_run(request.app.state.db_path, run_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"there is no refresh run {run_id}")
    return _snapshot_from_row(stored)


@router.get("/refresh/{run_id}/events")
def stream_refresh_events(
    run_id: int,
    request: Request,
    runner: Annotated[RefreshRunner, Depends(get_runner)],
) -> StreamingResponse:
    r"""Stream the run's events as SSE frames, ending in exactly one ``run_done``.

    all.

    it.
    """
    run = runner.latest()
    if run is not None and run.run_id == run_id:
        frames = _follow(run)
    else:
        stored = _read_run(request.app.state.db_path, run_id)
        if stored is None:
            raise HTTPException(status_code=404, detail=f"there is no refresh run {run_id}")
        frames = _replay_stored(stored)
    return StreamingResponse(frames, media_type="text/event-stream")


def _follow(run: LiveRun) -> Iterator[bytes]:
    """Yield every frame of a live run, following it until its ``run_done`` has been sent.

    stop.
    """
    seen = 0
    while True:
        events = run.wait_for_events(seen, SSE_POLL_S)
        if not events:
            if run.is_finished():
                return
            continue
        for event in events:
            seen += 1
            yield _frame(event)
            if event.kind == EVENT_RUN_DONE:
                return


def _replay_stored(run: store.RefreshRun) -> Iterator[bytes]:
    """Yield one synthesised ``run_done`` for a run this process only knows from its stored row."""
    yield _frame(
        RefreshEvent(
            kind=EVENT_RUN_DONE,
            index=run.series_total,
            total=run.series_total,
            message=(
                run.note
                or f"{run.series_ok} ok, {run.series_failed} failed in a run this process "
                "did not watch, so no progress frames were recorded"
            ),
        )
    )


def _frame(event: RefreshEvent) -> bytes:
    """Render one event as an SSE frame: the nine-key dict, JSON-encoded."""
    return f"{SSE_PREFIX}{json.dumps(event.as_dict())}{SSE_SEPARATOR}".encode()


def _run_target(
    run: LiveRun,
    registry: Registry,
    db_path: Path,
    cache: AnalysisCache,
    runner: RefreshRunner,
    *,
    injected: Mapping[str, Source] | None,
    clock: Callable[[], dt.datetime],
) -> None:
    """Body of the refresh thread: its own connection, the app's clock, and a guaranteed close.

    time-dependent.

    response.
    """
    connection: sqlite3.Connection | None = None
    http: HttpClient | None = None
    try:
        connection = connect(db_path)
        sources, http = _build_sources(connection, offline=run.params.offline, injected=injected)
        summary = run_refresh(
            registry,
            sources,
            connection,
            full=run.params.full,
            force=run.params.force,
            only=run.params.only,
            offline=run.params.offline,
            ttl_hours=settings.refresh_ttl_hours,
            extreme_move_pct=settings.extreme_move_pct,
            stale_business_days=settings.gap_tolerance_days,
            now=clock,
            max_seconds=run.params.max_seconds,
            emit=lambda event: _emit(run, connection, event),
        )
        run.finish(summary=summary, note=_stored_note(connection, summary.run_id))
    except Exception as exc:  # a dying worker must still finish; see the docstring
        message = redact(f"{type(exc).__name__}: {exc}")
        run.finish(error=message)
        _close_stored_runs(connection, message)
    finally:
        cache.invalidate()
        if http is not None:
            http.close()
        if connection is not None:
            connection.close()
        if not run.is_finished():
            run.finish(error="the refresh thread ended without a summary")
        runner.release()


def _emit(run: LiveRun, connection: sqlite3.Connection, event: RefreshEvent) -> None:
    """Publish one event, and on the first one publish the id ``run_refresh`` has just allocated.

    run.
    """
    if run.run_id is None and event.kind != EVENT_RUN_DONE:
        _publish_open_id(run, connection)
    run.append(event)


def _publish_open_id(run: LiveRun, connection: sqlite3.Connection) -> None:
    """Publish the newest open run's id, or leave the run unnamed if the read fails.

    timeout.
    """
    try:
        open_runs = store.open_runs(connection)
    except sqlite3.Error:
        return
    if open_runs:
        run.publish_id(open_runs[-1].id)


def _stored_note(connection: sqlite3.Connection, run_id: int) -> str | None:
    """Return the note ``run_refresh`` wrote on the run row, or ``None`` when it wrote none."""
    try:
        stored = store.read_run(connection, run_id)
    except sqlite3.Error:
        return None
    return None if stored is None else stored.note


def _close_stored_runs(connection: sqlite3.Connection | None, message: str) -> None:
    """Best-effort: mark open run rows failed, so no permanently running row is left behind.

    run.
    """
    if connection is None:
        return
    try:
        for open_run in store.open_runs(connection):
            store.finish_run(connection, open_run.id, status=STATUS_FAILED, note=message)
    except sqlite3.Error:
        return


def _build_sources(
    connection: sqlite3.Connection,
    *,
    offline: bool,
    injected: Mapping[str, Source] | None,
) -> tuple[Mapping[str, Source], HttpClient | None]:
    """Return the source map a run should use, and the HTTP client it owns.

    order:

      accident.
      socket.
      belt.
    """
    if offline:
        return {BundledSource.name: BundledSource()}, None
    if injected is not None:
        return injected, None
    http = HttpClient(build_client(), min_interval_s=settings.source_min_interval_s)
    return build_sources(http, fred_api_key=read_key(connection, KEYED_PROVIDER)), http


def _settings_for(body: RefreshIn, *, offline: bool) -> RefreshSettings:
    """Resolve the request and the process' settings into the worker's params.

    R15).
    """
    return RefreshSettings(
        full=body.full,
        force=body.force,
        only=body.only,
        offline=offline or body.offline,
        max_seconds=body.max_seconds,
    )


def _refuse_unknown_only(registry: Registry, *, only: str | None) -> None:
    """Refuse an ``only`` slug the registry does not hold, naming the ids it does — a 400.

    configured".
    """
    if only is None or registry.get(only) is not None:
        return
    raise HTTPException(
        status_code=400,
        detail=f"unknown series {only!r}; the registry holds: {', '.join(registry.ids)}",
    )


def _require_run_schema(request: Request) -> None:
    """Refuse a database no refresh run can be recorded in, naming ``make ingest`` — a 409.

    it.
    """
    db_path: Path = request.app.state.db_path
    if not db_path.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                f"there is no database at {db_path}, so a refresh has nowhere to record its run; "
                "run `make ingest` first"
            ),
        )
    connection = connect(db_path)
    try:
        if not _has_run_schema(connection):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"the database at {db_path} has no refresh_runs table (it predates recorded "
                    "runs); run `make ingest` first"
                ),
            )
    finally:
        connection.close()


def _has_run_schema(conn: sqlite3.Connection) -> bool:
    """Return whether this database has the two tables a refresh writes to.

    it.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
        ("refresh_runs", "series"),
    ).fetchone()
    return row is not None and int(row["n"]) == 2


def _await_id(run: LiveRun, db_path: Path) -> None:
    """Give an unpublished id one last chance, then refuse rather than invent one.

    id.
    """
    if run.run_id is None:
        probed = _open_run_id(db_path)
        if probed is not None:
            run.publish_id(probed)
    if run.run_id is not None:
        return
    detail = (
        f"the refresh could not start: {run.error}"
        if run.is_finished() and run.error is not None
        else "the refresh started but has not allocated a run id yet; poll `/api/refresh/latest` "
        "for its progress"
    )
    raise HTTPException(status_code=503, detail=detail)


def _newest_run(db_path: Path) -> store.RefreshRun | None:
    """Return the newest recorded run, or ``None`` when there is none to read.

    docstring).
    """
    if not db_path.exists():
        return None
    connection = connect(db_path)
    try:
        if not _has_run_schema(connection):
            return None
        row = connection.execute("SELECT id FROM refresh_runs ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        return store.read_run(connection, int(row["id"]))
    finally:
        connection.close()


def _read_run(db_path: Path, run_id: int) -> store.RefreshRun | None:
    """Return one recorded run, or ``None`` when the database or the row is not there."""
    if not db_path.exists():
        return None
    connection = connect(db_path)
    try:
        if not _has_run_schema(connection):
            return None
        return store.read_run(connection, run_id)
    finally:
        connection.close()


def _open_run_id(db_path: Path) -> int | None:
    """Return the newest open run's id, or ``None`` — the POST's last-resort id probe."""
    if not db_path.exists():
        return None
    connection = connect(db_path)
    try:
        if not _has_run_schema(connection):
            return None
        open_runs = store.open_runs(connection)
        return None if not open_runs else open_runs[-1].id
    finally:
        connection.close()


def _required_id(run: LiveRun) -> int:
    """Return the run's id, or raise rather than invent one: the POST must name a real run."""
    if run.run_id is None:  # pragma: no cover - guarded by _await_id and by finish's summary
        raise HTTPException(
            status_code=503,
            detail="the refresh started but has not allocated a run id yet; poll "
            "`/api/refresh/latest` for its progress",
        )
    return run.run_id


def _snapshot_from_run(run: LiveRun) -> RefreshSnapshotOut:
    """Build the snapshot for a run this process started, with its per-series rows.

    verbatim.

    one.
    """
    total, ok, failed, skipped = run.counts()
    summary = run.summary
    return RefreshSnapshotOut(
        run_id=_required_id(run),
        status=run.status,
        mode=_mode_for(run),
        started_at=run.started_at,
        finished_at=run.finished_at,
        note=run.note,
        total=total,
        ok=ok,
        failed=failed,
        skipped=skipped if run.is_finished() else None,
        seeded=None if summary is None else summary.seeded,
        series=run.rows(),
        summary=None if summary is None else summary.as_dict(),
    )


def _snapshot_from_row(run: store.RefreshRun) -> RefreshSnapshotOut:
    """Build the snapshot for a run this process never watched: stored counts, no rows.

    fabrication.
    """
    return RefreshSnapshotOut(
        run_id=run.id,
        status=run.status,
        mode=run.mode,
        started_at=run.started_at,
        finished_at=run.finished_at,
        note=run.note,
        total=run.series_total,
        ok=run.series_ok,
        failed=run.series_failed,
        skipped=None,
        seeded=None,
        series=[],
        summary=None,
    )


def _mode_for(run: LiveRun) -> str:
    """Return the ``refresh_runs.mode`` value this run is recording.

    open.
    """
    if run.params.offline:
        return MODE_OFFLINE
    return MODE_FULL if run.params.full else MODE_INCREMENTAL
