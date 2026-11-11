"""Incremental refresh: decide what to fetch, walk the sources, persist bars, health and a run.

This module is the orchestration plan §6.3 describes for ``refresh``. It owns five decisions and
delegates everything else:

* **What to fetch.** A series with no stored bars is fetched whole; one that has bars is fetched
  incrementally from :data:`OVERLAP_DAYS` before its last stored date, so the overlap window
  exists to be compared; one whose last *successful* attempt is fresher than the TTL is skipped
  entirely — unless the run is forced or that last attempt failed.
* **Which source answers.** :func:`walk_priority` tries the entry's own priority list, falling
  through on :class:`~app.sources.base.SourceUnavailable` and
  :class:`~app.sources.base.SourceEmpty` and stopping on anything else. It moved here from
  ``cli.py`` in this milestone so ``verify`` and ``refresh`` cannot disagree about why a series
  failed; ``cli.py`` imports it back.
* **Whether the adjustment basis moved (R4).** A new dividend rewrites every historical
  ``adj_close``, so appending since the last stored date would leave a discontinuity at the seam.
  After an incremental fetch the overlap window is compared date by date, and a relative
  difference beyond :data:`ADJUSTMENT_TOLERANCE` sets ``adjustment_changed`` and re-fetches the
  full history in the same run.
* **What to persist.** :mod:`app.ingest.store` for every write and
  :func:`app.ingest.health.build_health_from_store` for every record — including the rule that a
  failed attempt never advances ``last_refresh_at``, which is what makes the TTL retry a series
  whose last attempt failed.
* **What progress to report.** :class:`RefreshEvent` records of exactly the four kinds the plan
  names, with a 1-based ``index`` and the run's ``total``, consumed by the CLI printer here and
  by phase 5's endpoint later.

Three boundaries worth stating out loud, because a reader will look for them:

* **No transaction spans the writes for one series.** ``store`` opens one transaction per
  helper and ``store.py`` is not this milestone's file, so a crash between
  ``upsert_observations`` and ``save_health`` leaves bars without a fresh health record. The
  failure is benign — every write is idempotent, so the next run repairs it — and
  ``store.open_runs()`` makes the interrupted run visible. This is a deviation from R13's
  "one transaction per series" wording, recorded rather than papered over.
* **A series that never answered gets no ``series_health`` row.** ``series_health.source`` is
  ``NOT NULL`` and there is no source to name, so a fabrication would be a lie with a source
  column. It gets flags only (``all_sources_failed``, plus ``unverified`` when it has no bars).
* **A failed backfill after drift keeps the incremental answer.** If the overlap disagrees and
  the full re-fetch also fails, the incremental points are still stored with
  ``adjustment_changed`` set and the failure named in the event message: the newest bars are
  real, and the flag is precisely the warning that the older history's basis is in doubt.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from app.ingest import store
from app.ingest.health import (
    FLAG_ADJUSTMENT_CHANGED,
    FLAG_ALL_SOURCES_FAILED,
    FLAG_UNVERIFIED,
    HealthRecord,
    build_health_from_store,
    save_health,
)
from app.ingest.registry import Registry, RegistryEntry, seed_series
from app.ingest.store import Observation, SeriesHealth
from app.ingest.validate import DEFAULT_EXTREME_MOVE_PCT, DEFAULT_STALE_BUSINESS_DAYS
from app.sources.base import Point, Source, SourceEmpty, SourceSeries, SourceUnavailable

# Attempt outcomes, as printed in ``verify --json`` and carried by a refresh event. ``skipped``
# means the source had no symbol for the series, so it was never asked; that is not a failure of
# the source.
OUTCOME_OK = "ok"
OUTCOME_UNAVAILABLE = "unavailable"
OUTCOME_EMPTY = "empty"
OUTCOME_ERROR = "error"
OUTCOME_SKIPPED = "skipped"

# The four progress kinds the plan names. There is deliberately no fifth kind for a TTL skip: it
# is a ``series_done`` with ``skipped=True``, so phase 5's contract cannot shift under it.
EventKind = Literal["series_start", "series_done", "series_failed", "run_done"]

# The two of the four that end one series' progress; typed narrowly so the per-series result
# cannot accidentally report a run-level kind.
TerminalKind = Literal["series_done", "series_failed"]

EVENT_SERIES_START: EventKind = "series_start"
EVENT_SERIES_DONE: TerminalKind = "series_done"
EVENT_SERIES_FAILED: TerminalKind = "series_failed"
EVENT_RUN_DONE: EventKind = "run_done"

# What one series' turn ended as. ``skipped`` is the TTL outcome and is not a failure.
SeriesStatus = Literal["ok", "failed", "skipped"]

# What a series' last attempt is recorded as in ``series_health.last_refresh_status``.
REFRESH_STATUS_OK: SeriesStatus = "ok"
REFRESH_STATUS_FAILED: SeriesStatus = "failed"

# Calendar days of overlap re-fetched on an incremental run. Ten is comfortably more than a
# fortnight's worth of sessions is not: it must contain enough trading days to compare, and it
# must be short enough that the extra request stays cheap.
OVERLAP_DAYS = 10

# A relative difference in ``adj_close`` beyond this means the source rewrote its history. One
# part in a million is far below any real dividend's effect and far above float noise on a
# ``REAL`` column.
ADJUSTMENT_TOLERANCE = 1e-6

# The wall-clock budget Q7 recommends, applied to the whole run and checked between series so a
# throttled source cannot block a CLI (or, in phase 5, an app open) for minutes.
DEFAULT_MAX_SECONDS = 90.0

# The run statuses ``refresh_runs.status`` accepts, spelled once so no caller invents one.
STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"

# What a series' last attempt is recorded as in ``series_health.last_refresh_status``.
REFRESH_STATUS_OK = "ok"
REFRESH_STATUS_FAILED = "failed"

# The three values ``refresh_runs.mode`` allows. A mixed run — some series full, some
# incremental — is recorded as ``incremental``: the per-series decision lives in the events and
# the health rows, and adding a ``mixed`` value needs a schema bump no milestone in this phase
# owns.
MODE_FULL = "full"
MODE_INCREMENTAL = "incremental"
MODE_OFFLINE = "offline"

# The one adapter name an offline run may consult. Spelled here rather than imported from
# ``app.sources.bundled`` so this module keeps its "no adapter imports" property and stays a pure
# orchestration layer over the injected ``Source`` protocol.
BUNDLED_SOURCE_NAME = "bundled"


class RefreshError(ValueError):
    """The run cannot start at all — an unknown ``--only`` slug, or none of the registry.

    Per-series trouble never raises this: §6.3 says one bad series is exit 0 with the failure
    recorded. This is for a request that cannot be interpreted.
    """


@dataclass(frozen=True)
class Attempt:
    """One source's turn at one series, whether it answered or not."""

    source: str
    outcome: str
    error: str = ""

    def as_dict(self) -> dict[str, str]:
        """Render the attempt for the JSON form of a report."""
        return {"source": self.source, "outcome": self.outcome, "error": self.error}


@dataclass(frozen=True)
class RefreshEvent:
    """One progress record: enough for a CLI line now and a phase-5 SSE frame later.

    ``index`` is 1-based and ``total`` is the size of the series set this run will cover, so a
    consumer can render "3/21" without knowing the registry. ``flags`` is the series' stored flag
    set after the write, which is what a progress panel needs to colour a row.
    """

    kind: EventKind
    index: int
    total: int
    slug: str = ""
    source: str | None = None
    rows: int = 0
    flags: tuple[str, ...] = field(default_factory=tuple)
    skipped: bool = False
    message: str = ""

    def as_dict(self) -> dict[str, object]:
        """Render the event as JSON-serialisable data for phase 5's endpoint."""
        return {
            "kind": self.kind,
            "index": self.index,
            "total": self.total,
            "slug": self.slug,
            "source": self.source,
            "rows": self.rows,
            "flags": list(self.flags),
            "skipped": self.skipped,
            "message": self.message,
        }


@dataclass(frozen=True)
class RefreshSummary:
    """What a completed run did, as the CLI summary line and phase 5 both need it.

    ``skipped`` counts TTL skips and is deliberately not part of ``failed``: a series that was
    already fresh did not fail, and a run of nothing but fresh series is ``ok``.
    """

    run_id: int
    mode: str
    status: str
    total: int
    ok: int
    failed: int
    skipped: int
    seeded: int

    def as_dict(self) -> dict[str, object]:
        """Render the summary as JSON-serialisable data."""
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "status": self.status,
            "total": self.total,
            "ok": self.ok,
            "failed": self.failed,
            "skipped": self.skipped,
            "seeded": self.seeded,
        }


@dataclass(frozen=True)
class Plan:
    """What this run will do with one series: fetch it whole, fetch since a date, or skip it.

    ``start`` is ``None`` for a full fetch, which is also how an adapter spells "all history".
    ``reason`` is free text for the operator and never decides anything.
    """

    full: bool
    start: dt.date | None = None
    skipped: bool = False
    reason: str = ""


def utc_now() -> dt.datetime:
    """Return the current time in UTC, aware, as every stored timestamp must be."""
    return dt.datetime.now(dt.UTC)


def _ignore(event: RefreshEvent) -> None:
    """Discard an event, for a caller that wants the run but not its progress."""


def plan_series(
    *,
    stored_last: dt.date | None,
    health: SeriesHealth | None,
    full: bool,
    force: bool,
    ttl_hours: float,
    now: dt.datetime,
) -> Plan:
    """Decide whether to skip, fetch incrementally or re-fetch this series whole.

    The order of the questions is the contract:

    1. ``full`` — an operator asking for everything gets everything.
    2. No stored bars — a series with nothing to append to is fetched whole. This is why the
       first run is all-full even though ``refresh_runs.mode`` records ``incremental``.
    3. Fresh and last *succeeded* and not forced — skipped. ``last_refresh_status == "ok"`` is
       load-bearing: a failed attempt must not start the TTL, or a series that failed would not
       be retried until the window closed.
    4. Otherwise incremental, starting :data:`OVERLAP_DAYS` before the last stored date so the
       overlap window exists to be compared.
    """
    if full:
        return Plan(full=True, reason="--full")
    if stored_last is None:
        return Plan(full=True, reason="no stored bars yet")

    fresh = _within_ttl(health, now=now, ttl_hours=ttl_hours)
    if fresh and not force:
        refreshed_at = "never" if health is None else str(health.last_refresh_at)
        return Plan(
            full=False,
            skipped=True,
            reason=f"refreshed at {refreshed_at}, inside the {ttl_hours:g}h TTL",
        )
    return Plan(full=False, start=stored_last - dt.timedelta(days=OVERLAP_DAYS))


def run_refresh(
    registry: Registry,
    sources: Mapping[str, Source],
    conn: sqlite3.Connection,
    *,
    full: bool = False,
    force: bool = False,
    only: str | None = None,
    offline: bool = False,
    ttl_hours: float = 24,
    stale_business_days: int = DEFAULT_STALE_BUSINESS_DAYS,
    extreme_move_pct: float = DEFAULT_EXTREME_MOVE_PCT,
    today: dt.date | None = None,
    now: Callable[[], dt.datetime] = utc_now,
    max_seconds: float | None = DEFAULT_MAX_SECONDS,
    emit: Callable[[RefreshEvent], None] = _ignore,
) -> RefreshSummary:
    """Refresh every selected registry series, persisting bars, health and the run row.

    ``sources`` is injected so the whole loop is testable offline against fake adapters;
    ``registry`` supplies the per-series priority and history threshold; ``now`` is the only
    clock, so a test cannot become a time bomb. ``today`` is what staleness is measured against
    and defaults to ``now().date()``. ``max_seconds`` stops the loop cleanly *between* series,
    leaving the untouched series' health rows exactly as they were (Q7's reasoning: a
    half-updated series is worse than an un-refreshed one).

    Raises :class:`RefreshError` only when the request cannot be interpreted — an ``only`` slug
    the registry does not hold, or ``offline=True`` with no ``bundled`` source in ``sources``.
    The second is a wiring error rather than a data problem: narrowing the map would leave every
    series failing with "no such source is configured", which reads like twenty-one broken series
    instead of one broken caller. A per-series failure is recorded and counted, never raised. A
    database error propagates and leaves the run open, which is R13's visible trace.
    """
    entries = _select_entries(registry, only=only)
    total = len(entries)
    mode = _run_mode(full=full, offline=offline)
    available = _available_sources(sources, offline=offline)
    resolved_today = now().date() if today is None else today

    seeded = seed_series(conn, registry)
    started_at = now()
    run_id = store.start_run(conn, mode=mode, started_at=started_at)
    deadline = (
        None
        if max_seconds is None or max_seconds <= 0
        else started_at + dt.timedelta(seconds=max_seconds)
    )

    ok = failed = skipped = 0
    not_attempted: list[str] = []
    for index, entry in enumerate(entries, start=1):
        if deadline is not None and now() >= deadline:
            not_attempted = [pending.id for pending in entries[index - 1 :]]
            break
        emit(RefreshEvent(EVENT_SERIES_START, index=index, total=total, slug=entry.id))
        outcome = _refresh_series(
            conn,
            entry,
            available,
            run_id=run_id,
            full=full,
            force=force,
            ttl_hours=ttl_hours,
            stale_business_days=stale_business_days,
            extreme_move_pct=extreme_move_pct,
            today=resolved_today,
            now=now,
        )
        if outcome.status == REFRESH_STATUS_OK:
            ok += 1
        elif outcome.status == REFRESH_STATUS_FAILED:
            failed += 1
        else:
            skipped += 1
        emit(
            RefreshEvent(
                kind=outcome.kind,
                index=index,
                total=total,
                slug=entry.id,
                source=outcome.source,
                rows=outcome.rows,
                flags=outcome.flags,
                skipped=outcome.status == "skipped",
                message=outcome.message,
            )
        )

    status = _run_status(ok=ok, failed=failed, stopped=bool(not_attempted))
    note = None
    if not_attempted:
        note = (
            f"stopped on the {max_seconds:g}s budget after {ok + failed + skipped} of {total} "
            f"series; not attempted: {', '.join(not_attempted)}"
        )
    store.finish_run(
        conn,
        run_id,
        status=status,
        series_total=total,
        series_ok=ok,
        series_failed=failed,
        note=note,
        finished_at=now(),
    )
    emit(
        RefreshEvent(
            kind=EVENT_RUN_DONE,
            index=total,
            total=total,
            message=note or f"{ok} ok, {failed} failed, {skipped} skipped",
        )
    )
    return RefreshSummary(
        run_id=run_id,
        mode=mode,
        status=status,
        total=total,
        ok=ok,
        failed=failed,
        skipped=skipped,
        seeded=seeded,
    )


def walk_priority(
    entry: RegistryEntry,
    sources: Mapping[str, Source],
    *,
    start: dt.date | None = None,
    end: dt.date | None = None,
) -> tuple[SourceSeries | None, tuple[Attempt, ...]]:
    """Try each source in the entry's priority order until one answers.

    Returns the first usable series and every attempt made, in order. A source missing from
    ``sources`` or without a symbol for this series is recorded as ``skipped`` rather than as a
    failure: the registry validator should make that impossible, so a skip here is a
    reachable-only-by-bug state that the report still has to show honestly.

    ``SourceUnavailable`` and ``SourceEmpty`` both fall through to the next source — the first
    says "ask someone else", the second says "this source has nothing for this series", and
    neither is a reason to abandon a series that another source can serve. Any other exception
    ends the walk for this series and is reported as that source's error.
    """
    attempts: list[Attempt] = []
    for name in entry.priority:
        source = sources.get(name)
        if source is None:
            attempts.append(Attempt(name, OUTCOME_SKIPPED, "no such source is configured"))
            continue
        if not source.supports(entry.spec):
            # Not "no symbol": ``bundled`` resolves by id and manifest, so the honest wording
            # covers both routes rather than describing one adapter's mechanism.
            attempts.append(Attempt(name, OUTCOME_SKIPPED, "nothing configured for this series"))
            continue
        try:
            series = source.fetch(entry.spec, start=start, end=end)
        except SourceUnavailable as exc:
            attempts.append(Attempt(name, OUTCOME_UNAVAILABLE, str(exc)))
            continue
        except SourceEmpty as exc:
            attempts.append(Attempt(name, OUTCOME_EMPTY, str(exc)))
            continue
        except Exception as exc:
            # Deliberately broad: an adapter bug or a corrupt bundled file is a fact about one
            # series, and §6.3 says the run continues and reports it.
            attempts.append(Attempt(name, OUTCOME_ERROR, f"{type(exc).__name__}: {exc}"))
            break
        attempts.append(Attempt(name, OUTCOME_OK, series.note))
        return series, tuple(attempts)
    return None, tuple(attempts)


def describe_attempts(attempts: Sequence[Attempt]) -> str:
    """Render the attempts that did not answer as one line, for an event message."""
    reasons = [
        f"{attempt.source}: {attempt.outcome}" + (f" ({attempt.error})" if attempt.error else "")
        for attempt in attempts
        if attempt.outcome != OUTCOME_OK
    ]
    return "; ".join(reasons)


@dataclass(frozen=True)
class _SeriesResult:
    """One series' turn in the run: what happened, and what the event needs to say."""

    kind: Literal["series_done", "series_failed"]
    status: SeriesStatus
    source: str | None
    rows: int
    flags: tuple[str, ...]
    message: str


def _refresh_series(
    conn: sqlite3.Connection,
    entry: RegistryEntry,
    sources: Mapping[str, Source],
    *,
    run_id: int,
    full: bool,
    force: bool,
    ttl_hours: float,
    stale_business_days: int,
    extreme_move_pct: float,
    today: dt.date,
    now: Callable[[], dt.datetime],
) -> _SeriesResult:
    """Plan, fetch, compare and persist one series, returning what the event should report."""
    stored_last = store.last_observation_date(conn, entry.id)
    existing = store.read_health(conn, entry.id)
    plan = plan_series(
        stored_last=stored_last,
        health=existing,
        full=full,
        force=force,
        ttl_hours=ttl_hours,
        now=now(),
    )
    if plan.skipped:
        return _SeriesResult(
            kind=EVENT_SERIES_DONE,
            status="skipped",
            source=None if existing is None else existing.source,
            rows=0 if existing is None else existing.rows,
            flags=tuple(store.read_flags(conn, entry.id)),
            message=f"skipped: {plan.reason}",
        )

    # The previous rows in the window are read *before* the write, so the comparison is against
    # what was stored and not against what this run just fetched.
    previous = [] if plan.full else store.read_observations(conn, entry.id, start=plan.start)

    series, attempts = walk_priority(entry, sources, start=plan.start)
    if series is None:
        return _report_failure(conn, entry, run_id=run_id, attempts=attempts)

    notes: list[str] = []
    flags_extra: tuple[str, ...] = ()
    stored = series
    if not plan.full and _adjustment_moved(previous, series):
        # R4: the source rewrote its adjusted history, so an incremental append would leave a
        # discontinuity at the seam. Re-fetch everything and say so.
        backfill, backfill_attempts = walk_priority(entry, sources)
        if backfill is None:
            notes.append(
                "adjustment moved and the full backfill failed: "
                + describe_attempts(backfill_attempts)
            )
        else:
            stored = backfill
        flags_extra = (FLAG_ADJUSTMENT_CHANGED,)
        notes.insert(0, f"adjustment moved over the {OVERLAP_DAYS}-day overlap")

    rows_written = store.upsert_observations(conn, entry.id, _observation_rows(stored.points))
    record = build_health_from_store(
        conn,
        entry.id,
        source=stored.source,
        currency=stored.currency,
        basis=stored.basis,
        measure=stored.measure,
        today=today,
        last_refresh_at=now(),
        last_refresh_status=REFRESH_STATUS_OK,
        last_run_id=run_id,
        min_years=entry.min_years,
        truncated=stored.truncated,
        stale_business_days=stale_business_days,
        extreme_move_pct=extreme_move_pct,
    )
    if flags_extra:
        record = replace(record, flags=tuple(sorted({*record.flags, *flags_extra})))
    save_health(conn, record)
    return _SeriesResult(
        kind=EVENT_SERIES_DONE,
        status=REFRESH_STATUS_OK,
        source=stored.source,
        rows=rows_written,
        flags=record.flags,
        message="; ".join(notes),
    )


def _report_failure(
    conn: sqlite3.Connection,
    entry: RegistryEntry,
    *,
    run_id: int,
    attempts: tuple[Attempt, ...],
) -> _SeriesResult:
    """Record a series no source answered for, without fabricating a health row.

    ``series_health.source`` is ``NOT NULL``, so a series that has never landed cannot have a row
    — the flags are the honest record. A series that *has* landed keeps its measured fields,
    gains ``all_sources_failed`` and is marked ``failed``, and deliberately keeps its
    ``last_refresh_at``: the column is "last *successful* refresh", and advancing it on a failure
    would let the TTL suppress the retry that this status exists to allow.
    """
    existing = store.read_health(conn, entry.id)
    flags: tuple[str, ...]
    if existing is None:
        flags = (FLAG_UNVERIFIED, FLAG_ALL_SOURCES_FAILED)
        store.replace_flags(conn, entry.id, flags)
    else:
        flags = tuple(sorted({*store.read_flags(conn, entry.id), FLAG_ALL_SOURCES_FAILED}))
        save_health(
            conn,
            HealthRecord(
                health=replace(
                    existing,
                    last_refresh_status=REFRESH_STATUS_FAILED,
                    last_run_id=run_id,
                ),
                flags=flags,
            ),
        )
    return _SeriesResult(
        kind=EVENT_SERIES_FAILED,
        status=REFRESH_STATUS_FAILED,
        source=None if existing is None else existing.source,
        rows=0 if existing is None else existing.rows,
        flags=flags,
        message=describe_attempts(attempts) or "no source was configured for this series",
    )


def _adjustment_moved(previous: Sequence[Observation], fetched: SourceSeries) -> bool:
    """Return whether the fetched overlap disagrees with what is stored.

    Only dates present on both sides are compared: a hole in the stored history is not a drift,
    and a fetched series that does not reach back into the window has nothing to say about it.
    A stored value of zero cannot be compared relatively and is skipped rather than treated as
    drift — ``Point`` rejects non-positive prices, so a zero can only come from a hand-written
    row.
    """
    by_date = {observation.date: observation.adj_close for observation in previous}
    for point in fetched.points:
        stored_value = by_date.get(point.date)
        if stored_value is None or stored_value == 0.0:
            continue
        if abs(float(point.adj_close) - stored_value) / abs(stored_value) > ADJUSTMENT_TOLERANCE:
            return True
    return False


def _observation_rows(points: Sequence[Point]) -> list[tuple[dt.date, Decimal, Decimal]]:
    """Convert a fetched series' points into the tuple shape ``store`` accepts.

    ``store.upsert_observations`` binds ``Decimal`` directly (it converts to a finite ``REAL``
    itself), so nothing is rounded here: the parse fidelity the adapters bought is carried all
    the way to the write.
    """
    return [(point.date, point.close, point.adj_close) for point in points]


def _within_ttl(health: SeriesHealth | None, *, now: dt.datetime, ttl_hours: float) -> bool:
    """Return whether ``health`` records a successful refresh inside the TTL."""
    if health is None or health.last_refresh_at is None:
        return False
    if health.last_refresh_status != REFRESH_STATUS_OK:
        return False
    return now - health.last_refresh_at < dt.timedelta(hours=ttl_hours)


def _select_entries(registry: Registry, *, only: str | None) -> tuple[RegistryEntry, ...]:
    """Return the entries this run covers, raising when ``only`` names an unknown series."""
    if only is None:
        return registry.entries
    entry = registry.get(only)
    if entry is None:
        raise RefreshError(f"the registry has no series {only!r}")
    return (entry,)


def _available_sources(sources: Mapping[str, Source], *, offline: bool) -> Mapping[str, Source]:
    """Narrow the source map for an offline run, where only the bundled dataset may answer.

    An offline run that silently used an HTTP source would not be offline, so the narrowing
    lives here rather than in the adapters: the walk then reports the removed sources as
    skipped and every series resolves through ``bundled`` or fails.

    An offline run with no ``bundled`` source at all is refused instead of narrowed to an empty
    map. Narrowing would make every series fail with "no such source is configured", which reads
    like twenty-one broken series rather than one caller that forgot the bundle, and the run row
    would record a completed offline run that could never have worked.
    """
    if not offline:
        return sources
    if BUNDLED_SOURCE_NAME not in sources:
        raise RefreshError(
            "offline mode needs a 'bundled' source and none was supplied; "
            "build the reference dataset and pass BundledSource, or drop offline mode"
        )
    return {name: source for name, source in sources.items() if name == BUNDLED_SOURCE_NAME}


def _run_mode(*, full: bool, offline: bool) -> str:
    """Pick the ``refresh_runs.mode`` value; offline wins because it describes the whole run."""
    if offline:
        return MODE_OFFLINE
    return MODE_FULL if full else MODE_INCREMENTAL


def _run_status(*, ok: int, failed: int, stopped: bool) -> str:
    """Decide the run's closing status from its counts and whether the budget cut it short."""
    if stopped:
        return STATUS_PARTIAL
    if failed == 0:
        return STATUS_OK
    if ok == 0:
        return STATUS_FAILED
    return STATUS_PARTIAL
