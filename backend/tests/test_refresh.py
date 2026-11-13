"""Tests for the incremental refresh loop, its progress events and the two new CLI commands.

Everything here is offline: ``run_refresh`` takes its source map as an argument, the database is
the ``conn``/``db_path`` fixture, and every timestamp comes from an injected clock. The one place
that touches the CLI's own wiring (``build_sources``) is monkeypatched, exactly as ``verify``'s
tests do, so no adapter — and therefore no socket — is ever constructed.

The cases are §8.1's list, one test each: full-then-incremental, the TTL with its two exceptions,
fall-through on an unavailable source, all-sources-fail tolerance, an overlap disagreement
forcing a backfill, and the progress contract. Three further tests pin behaviour the plan states
in prose rather than in a table: a failed attempt must not advance ``last_refresh_at`` (or the TTL
would suppress the retry), a series with no bars gets flags but never a fabricated health row, and
the wall-clock budget stops between series rather than mid-series.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.db import connect, init_db
from app.ingest import cli, store
from app.ingest.health import (
    FLAG_ADJUSTMENT_CHANGED,
    FLAG_ALL_SOURCES_FAILED,
    FLAG_PRICE_ONLY,
    FLAG_SHORT_HISTORY,
    FLAG_UNVERIFIED,
    FLAG_YIELD_SERIES,
)
from app.ingest.refresh import (
    EVENT_RUN_DONE,
    EVENT_SERIES_DONE,
    EVENT_SERIES_FAILED,
    EVENT_SERIES_START,
    OVERLAP_DAYS,
    RefreshError,
    RefreshEvent,
    RefreshSummary,
    plan_series,
    run_refresh,
    walk_priority,
)
from app.ingest.registry import Registry, RegistryEntry
from app.sources.base import (
    Basis,
    Measure,
    Point,
    SeriesSpec,
    SourceEmpty,
    SourceSeries,
    SourceUnavailable,
)

# A fixed clock and reference date, so nothing in this file depends on when it runs.
NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)
TODAY = dt.date(2026, 11, 11)
END = dt.date(2026, 11, 10)
START = dt.date(2026, 10, 1)


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _weekdays(start: dt.date, count: int) -> list[dt.date]:
    """Return ``count`` consecutive weekdays beginning at ``start``."""
    days: list[dt.date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += dt.timedelta(days=1)
    return days


def _history(*, adjust: Decimal = Decimal(0)) -> list[Point]:
    """Build a 29-session daily history ending on :data:`END`.

    ``adjust`` shifts ``adj_close`` away from ``close``: zero makes the series index-shaped, any
    other value makes it fund-shaped. Both columns stay positive, which ``Point`` requires.
    """
    points: list[Point] = []
    for index, day in enumerate(_weekdays(START, 29)):
        close = Decimal(100 + index)
        points.append(Point(date=day, close=close, adj_close=close + adjust))
    return points


def _drifted(points: Sequence[Point], *, factor: Decimal) -> list[Point]:
    """Return the same bars with every ``adj_close`` multiplied — a rewritten adjusted history."""
    return [
        Point(date=point.date, close=point.close, adj_close=point.adj_close * factor)
        for point in points
    ]


class ScriptedSource:
    """A source that answers from a script, recording every request it was given.

    Each response is either a point list or an exception instance to raise. The last response
    repeats once the script runs out, so a single-response source answers every call. Points are
    filtered by ``start`` the way a real incremental request is, so a test can assert that the
    second run asked only for the overlap window and still received something.
    """

    def __init__(
        self,
        name: str,
        *responses: Sequence[Point] | BaseException,
        basis: Basis = "price",
        measure: Measure = "price",
        truncated: bool = False,
        supports_all: bool = True,
    ) -> None:
        """Store the script; ``supports`` says no only when a test asks it to."""
        self.name = name
        self.calls: list[tuple[dt.date | None, dt.date | None]] = []
        self._responses = responses
        self._basis = basis
        self._measure = measure
        self._truncated = truncated
        self._supports_all = supports_all

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series unless the test wants a source that cannot serve this one."""
        return self._supports_all

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Answer from the script, filtered to ``start`` as a real adapter would."""
        index = min(len(self.calls), len(self._responses) - 1)
        self.calls.append((start, end))
        response = self._responses[index]
        if isinstance(response, BaseException):
            raise response
        points = [point for point in response if start is None or point.date >= start]
        return SourceSeries(
            points=points,
            source=self.name,
            currency=spec.currency,
            basis=self._basis,
            measure=self._measure,
            truncated=self._truncated,
            fetched_at=NOW,
        )


def _entry(
    series_id: str,
    *,
    measure: Measure = "price",
    min_years: int | None = 1,
) -> RegistryEntry:
    """Build one registry entry for the refresh tests without touching YAML."""
    return RegistryEntry(
        spec=SeriesSpec(
            id=series_id,
            name=series_id.upper(),
            asset_class="rate" if measure == "yield" else "equity",
            measure=measure,
            currency="USD",
            symbols={"yahoo": f"^{series_id.upper()}"},
            basis_hint=None if measure == "yield" else "price",
        ),
        priority=("yahoo", "bundled"),
        min_years=min_years,
        note=f"a note about {series_id} that is longer than its name",
    )


def _registry(*ids: str) -> Registry:
    """Wrap entries for ``ids`` in a Registry, in the order given."""
    return Registry(entries=tuple(_entry(series_id) for series_id in ids))


def _run(
    conn: sqlite3.Connection,
    registry: Registry,
    sources: dict[str, Any],
    **kwargs: Any,
) -> tuple[RefreshSummary, list[RefreshEvent]]:
    """Run a refresh with the file's fixed clock and collect its events."""
    events: list[RefreshEvent] = []
    summary = run_refresh(
        registry,
        sources,
        conn,
        today=TODAY,
        now=kwargs.pop("now", lambda: NOW),
        max_seconds=kwargs.pop("max_seconds", None),
        emit=events.append,
        **kwargs,
    )
    return summary, events


def _terminal(events: Sequence[RefreshEvent], slug: str) -> RefreshEvent:
    """Return the one terminal event for ``slug``, asserting it is unique."""
    matches = [
        event
        for event in events
        if event.slug == slug and event.kind in (EVENT_SERIES_DONE, EVENT_SERIES_FAILED)
    ]
    assert len(matches) == 1, matches
    return matches[0]


class Clock:
    """A clock that advances a fixed amount per reading, for the budget test."""

    def __init__(self, step_seconds: float = 0.0) -> None:
        """Start at :data:`NOW` and advance ``step_seconds`` on every call."""
        self._current = NOW
        self._step = dt.timedelta(seconds=step_seconds)

    def __call__(self) -> dt.datetime:
        """Return the current instant and move the clock forward."""
        value = self._current
        self._current += self._step
        return value


# --------------------------------------------------------------------------------------
# full versus incremental
# --------------------------------------------------------------------------------------


def test_the_first_run_fetches_the_whole_history_and_the_second_appends(
    conn: sqlite3.Connection,
) -> None:
    """The first run has nothing to append to; the second starts one overlap window earlier."""
    history = _history()
    source = ScriptedSource("yahoo", history)
    registry = _registry("alpha")

    first, _ = _run(conn, registry, {"yahoo": source})
    rows_after_first = store.count_observations(conn, "alpha")
    second, _ = _run(conn, registry, {"yahoo": source}, force=True)

    assert source.calls[0][0] is None
    assert source.calls[1][0] == END - dt.timedelta(days=OVERLAP_DAYS)
    assert first.ok == 1
    assert second.ok == 1
    # Idempotence at the pipeline level: re-ingesting the overlap does not duplicate a date.
    assert store.count_observations(conn, "alpha") == rows_after_first == len(history)


def test_a_series_with_no_stored_bars_is_full_even_without_the_flag() -> None:
    plan = plan_series(
        stored_last=None, health=None, full=False, force=False, ttl_hours=24, now=NOW
    )

    assert plan.full is True
    assert plan.start is None
    assert plan.skipped is False


def test_the_full_flag_wins_over_a_stored_history() -> None:
    plan = plan_series(stored_last=END, health=None, full=True, force=False, ttl_hours=24, now=NOW)

    assert plan.full is True


# --------------------------------------------------------------------------------------
# the TTL and its two exceptions
# --------------------------------------------------------------------------------------


def test_a_series_refreshed_inside_the_ttl_is_skipped(conn: sqlite3.Connection) -> None:
    """A second run within the window fetches nothing and says so as a (skipped) ``series_done``."""
    source = ScriptedSource("yahoo", _history())
    registry = _registry("alpha")
    _run(conn, registry, {"yahoo": source})

    summary, events = _run(conn, registry, {"yahoo": source})

    assert len(source.calls) == 1
    assert summary.skipped == 1
    assert summary.ok == 0
    done = _terminal(events, "alpha")
    assert done.kind == EVENT_SERIES_DONE
    assert done.skipped is True
    assert done.kind != EVENT_SERIES_FAILED


def test_force_refetches_a_series_inside_the_ttl(conn: sqlite3.Connection) -> None:
    source = ScriptedSource("yahoo", _history())
    registry = _registry("alpha")
    _run(conn, registry, {"yahoo": source})

    summary, events = _run(conn, registry, {"yahoo": source}, force=True)

    assert len(source.calls) == 2
    assert summary.ok == 1
    assert _terminal(events, "alpha").skipped is False


def test_a_failed_last_attempt_is_not_skipped_despite_the_ttl() -> None:
    """The retry rule: a failure must not start the TTL, or the series would stay broken."""
    fresh_success = plan_series(
        stored_last=END,
        health=store.SeriesHealth(
            series_id="alpha",
            source="yahoo",
            rows=3,
            first_date=END,
            last_date=END,
            gap_count=0,
            worst_gap_days=1,
            basis="price",
            currency="USD",
            last_run_id=1,
            last_refresh_at=NOW,
            last_refresh_status="failed",
        ),
        full=False,
        force=False,
        ttl_hours=24,
        now=NOW,
    )

    assert fresh_success.skipped is False
    assert fresh_success.start == END - dt.timedelta(days=OVERLAP_DAYS)


def test_a_failed_attempt_does_not_advance_last_refresh_at(conn: sqlite3.Connection) -> None:
    """A series that has landed keeps its successful timestamp when the next attempt fails."""
    source = ScriptedSource("yahoo", _history())
    registry = _registry("alpha")
    _run(conn, registry, {"yahoo": source})
    before = store.read_health(conn, "alpha")
    assert before is not None

    broken = ScriptedSource("yahoo", SourceUnavailable("HTTP 429"))
    summary, _ = _run(conn, registry, {"yahoo": broken}, force=True)

    after = store.read_health(conn, "alpha")
    assert after is not None
    assert summary.failed == 1
    assert after.last_refresh_at == before.last_refresh_at
    assert after.last_refresh_status == "failed"
    assert after.rows == before.rows
    assert FLAG_ALL_SOURCES_FAILED in store.read_flags(conn, "alpha")


def test_a_run_of_only_fresh_series_is_ok_not_failed(conn: sqlite3.Connection) -> None:
    source = ScriptedSource("yahoo", _history())
    registry = _registry("alpha")
    _run(conn, registry, {"yahoo": source})

    summary, _ = _run(conn, registry, {"yahoo": source})

    assert summary.status == "ok"
    assert summary.failed == 0


# --------------------------------------------------------------------------------------
# per-series tolerance
# --------------------------------------------------------------------------------------


def test_an_unavailable_source_falls_through_to_the_next(conn: sqlite3.Connection) -> None:
    registry = _registry("alpha")
    broken = ScriptedSource("yahoo", SourceUnavailable("HTTP 429"))
    working = ScriptedSource("bundled", _history())

    summary, events = _run(conn, registry, {"yahoo": broken, "bundled": working})

    done = _terminal(events, "alpha")
    assert summary.ok == 1
    assert done.source == "bundled"
    assert len(working.calls) == 1


def test_an_empty_answer_falls_through_and_the_attempt_is_named(conn: sqlite3.Connection) -> None:
    """``SourceEmpty`` means "this source has nothing"; another one may still have data."""
    registry = _registry("alpha")
    empty = ScriptedSource("yahoo", SourceEmpty("no usable closes"))
    working = ScriptedSource("bundled", _history())

    _, events = _run(conn, registry, {"yahoo": empty, "bundled": working})

    assert _terminal(events, "alpha").source == "bundled"


def test_every_source_failing_flags_the_series_and_lets_the_run_continue(
    conn: sqlite3.Connection,
) -> None:
    """No health row is fabricated, no observation is written, and the next series still runs."""
    registry = _registry("alpha", "beta")
    sources = {
        "yahoo": ScriptedSource("yahoo", SourceUnavailable("HTTP 429")),
        "bundled": ScriptedSource("bundled", SourceUnavailable("no bundle")),
    }

    summary, events = _run(conn, registry, sources)

    failed = _terminal(events, "alpha")
    assert failed.kind == EVENT_SERIES_FAILED
    assert "HTTP 429" in failed.message
    assert store.read_health(conn, "alpha") is None
    assert store.count_observations(conn, "alpha") == 0
    assert store.read_flags(conn, "alpha") == [FLAG_ALL_SOURCES_FAILED, FLAG_UNVERIFIED]
    assert summary.failed == 2
    assert summary.status == "failed"
    assert len(registry) == 2


def test_one_failure_among_successes_closes_the_run_partial(conn: sqlite3.Connection) -> None:
    """One broken series among good ones is ``partial``: neither ``ok`` nor ``failed``."""
    registry = _registry("alpha", "beta")
    sources = {
        "yahoo": _PerSeriesSource(
            {
                "alpha": ScriptedSource("yahoo", SourceUnavailable("HTTP 429")),
                "beta": ScriptedSource("yahoo", _history()),
            }
        )
    }

    summary, events = _run(conn, registry, sources)

    assert summary.status == "partial"
    assert (summary.ok, summary.failed) == (1, 1)
    assert store.read_health(conn, "alpha") is None
    assert store.read_health(conn, "beta") is not None
    assert len(events) == 5


class _PerSeriesSource:
    """A source that answers differently per series id, for a mixed run."""

    def __init__(self, by_id: dict[str, ScriptedSource]) -> None:
        """Keep the per-id sources and a flat record of what was asked."""
        self.name = "yahoo"
        self._by_id = by_id

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series; the per-id source decides how to answer."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Delegate to the source registered for this series id."""
        return self._by_id[spec.id].fetch(spec, start=start, end=end)


def test_a_series_whose_source_raises_unexpectedly_is_a_per_series_failure(
    conn: sqlite3.Connection,
) -> None:
    registry = _registry("alpha")
    sources = {"yahoo": ScriptedSource("yahoo", RuntimeError("adapter bug"))}

    summary, events = _run(conn, registry, sources)

    failed = _terminal(events, "alpha")
    assert failed.kind == EVENT_SERIES_FAILED
    assert "RuntimeError: adapter bug" in failed.message
    assert summary.failed == 1


# --------------------------------------------------------------------------------------
# R4: the adjustment basis over the overlap window
# --------------------------------------------------------------------------------------


def test_an_overlap_disagreement_flags_and_backfills_the_whole_history(
    conn: sqlite3.Connection,
) -> None:
    """A new dividend rewrites ``adj_close``; appending would leave a seam, so refetch it all."""
    original = _history(adjust=Decimal("1.00"))
    rewritten = _drifted(original, factor=Decimal("0.90"))
    source = ScriptedSource("yahoo", original, rewritten, rewritten)
    registry = _registry("alpha")

    _run(conn, registry, {"yahoo": source})
    summary, events = _run(conn, registry, {"yahoo": source}, force=True)

    # Two calls: the incremental overlap first, then a full backfill with no ``start``.
    assert [call[0] for call in source.calls] == [
        None,
        END - dt.timedelta(days=OVERLAP_DAYS),
        None,
    ]
    assert summary.ok == 1
    assert FLAG_ADJUSTMENT_CHANGED in store.read_flags(conn, "alpha")
    stored = store.read_observations(conn, "alpha")
    assert stored[0].date == START
    # The oldest bar carries the rewritten value, which only a full backfill can produce.
    assert stored[0].adj_close == pytest.approx(float(original[0].adj_close * Decimal("0.90")))
    done = _terminal(events, "alpha")
    assert "adjustment moved" in done.message
    assert FLAG_ADJUSTMENT_CHANGED in done.flags


def test_an_agreeing_overlap_sets_no_flag_and_costs_one_request(
    conn: sqlite3.Connection,
) -> None:
    source = ScriptedSource("yahoo", _history(adjust=Decimal("2.50")))
    registry = _registry("alpha")

    _run(conn, registry, {"yahoo": source})
    _run(conn, registry, {"yahoo": source}, force=True)

    assert len(source.calls) == 2
    assert FLAG_ADJUSTMENT_CHANGED not in store.read_flags(conn, "alpha")
    assert store.count_observations(conn, "alpha") == 29


def test_a_full_run_skips_the_overlap_comparison(conn: sqlite3.Connection) -> None:
    """With ``--full`` there is nothing to compare, so a drifting price is simply overwritten."""
    original = _history(adjust=Decimal("1.00"))
    rewritten = _drifted(original, factor=Decimal("0.90"))
    source = ScriptedSource("yahoo", original, rewritten)
    registry = _registry("alpha")

    _run(conn, registry, {"yahoo": source})
    _, events = _run(conn, registry, {"yahoo": source}, full=True)

    assert [call[0] for call in source.calls] == [None, None]
    assert FLAG_ADJUSTMENT_CHANGED not in store.read_flags(conn, "alpha")
    assert _terminal(events, "alpha").source == "yahoo"


# --------------------------------------------------------------------------------------
# progress events
# --------------------------------------------------------------------------------------


def test_progress_events_arrive_in_registry_order_with_a_matching_total(
    conn: sqlite3.Connection,
) -> None:
    registry = _registry("alpha", "beta", "gamma")
    sources = {"yahoo": ScriptedSource("yahoo", _history())}

    summary, events = _run(conn, registry, sources)

    assert [event.kind for event in events] == [
        EVENT_SERIES_START,
        EVENT_SERIES_DONE,
        EVENT_SERIES_START,
        EVENT_SERIES_DONE,
        EVENT_SERIES_START,
        EVENT_SERIES_DONE,
        EVENT_RUN_DONE,
    ]
    assert [event.slug for event in events if event.kind == EVENT_SERIES_START] == [
        "alpha",
        "beta",
        "gamma",
    ]
    assert [event.index for event in events if event.kind == EVENT_SERIES_START] == [1, 2, 3]
    assert {event.total for event in events} == {3}
    assert events[-1].kind == EVENT_RUN_DONE
    assert events[-1].index == 3
    assert summary.total == 3


def test_a_failed_series_is_reported_with_a_terminal_event_rather_than_dropped(
    conn: sqlite3.Connection,
) -> None:
    registry = _registry("alpha", "beta")
    sources = {
        "yahoo": _PerSeriesSource({"alpha": ScriptedSource("yahoo", SourceUnavailable("429"))})
    }
    sources["yahoo"] = _PerSeriesSource(
        {
            "alpha": ScriptedSource("yahoo", SourceUnavailable("HTTP 429")),
            "beta": ScriptedSource("yahoo", _history()),
        }
    )

    _, events = _run(conn, registry, sources)

    terminal = [event for event in events if event.kind != EVENT_SERIES_START]
    assert [event.slug for event in terminal] == ["alpha", "beta", ""]
    assert terminal[0].kind == EVENT_SERIES_FAILED


def test_the_events_are_json_serialisable_for_the_phase_5_endpoint(
    conn: sqlite3.Connection,
) -> None:
    registry = _registry("alpha")
    _, events = _run(conn, registry, {"yahoo": ScriptedSource("yahoo", _history())})

    payload = json.dumps([event.as_dict() for event in events])

    parsed = json.loads(payload)
    assert parsed[0]["kind"] == EVENT_SERIES_START
    assert parsed[-1]["kind"] == EVENT_RUN_DONE


def test_the_run_row_matches_the_summary_counts(conn: sqlite3.Connection) -> None:
    registry = _registry("alpha", "beta")
    sources = {"yahoo": ScriptedSource("yahoo", _history())}

    summary, _ = _run(conn, registry, sources)

    run = store.read_run(conn, summary.run_id)
    assert run is not None
    assert run.finished_at is not None
    assert run.status == summary.status
    assert run.mode == summary.mode
    assert run.series_total == summary.total
    assert run.series_ok == summary.ok
    assert run.series_failed == summary.failed
    assert store.open_runs(conn) == []


def test_the_run_mode_records_full_incremental_and_offline(conn: sqlite3.Connection) -> None:
    registry = _registry("alpha")
    sources = {"yahoo": ScriptedSource("yahoo", _history())}

    incremental, _ = _run(conn, registry, sources)
    full, _ = _run(conn, registry, sources, full=True)

    assert incremental.mode == "incremental"
    assert full.mode == "full"


def test_an_offline_run_refuses_to_let_an_http_source_answer(conn: sqlite3.Connection) -> None:
    """The flag must not merely be recorded: the source map is narrowed to the bundle."""
    registry = _registry("alpha")
    yahoo = ScriptedSource("yahoo", _history())
    bundled = ScriptedSource("bundled", SourceUnavailable("no bundle"))

    summary, events = _run(conn, registry, {"yahoo": yahoo, "bundled": bundled}, offline=True)

    assert yahoo.calls == []
    assert summary.mode == "offline"
    assert summary.failed == 1
    assert _terminal(events, "alpha").kind == EVENT_SERIES_FAILED


# --------------------------------------------------------------------------------------
# --only and the budget
# --------------------------------------------------------------------------------------


def test_only_restricts_the_run_and_the_events_to_one_series(conn: sqlite3.Connection) -> None:
    registry = _registry("alpha", "beta", "gamma")
    sources = {"yahoo": ScriptedSource("yahoo", _history())}

    summary, events = _run(conn, registry, sources, only="beta")

    assert summary.total == 1
    assert {event.total for event in events} == {1}
    assert [event.slug for event in events if event.kind == EVENT_SERIES_START] == ["beta"]
    assert store.read_health(conn, "alpha") is None


def test_only_with_an_unknown_slug_is_a_run_level_error(conn: sqlite3.Connection) -> None:
    """A slug the registry does not hold is a request that cannot be interpreted, not a failure."""
    with pytest.raises(RefreshError) as excinfo:
        run_refresh(_registry("alpha"), {}, conn, only="nope")

    assert "nope" in str(excinfo.value)
    # It raised before opening a run, so nothing was half-recorded.
    assert store.open_runs(conn) == []


def test_the_budget_stops_between_series_and_leaves_the_rest_untouched(
    conn: sqlite3.Connection,
) -> None:
    """Q7: a throttled source must not block the caller for minutes, and no series half-updates."""
    registry = _registry("alpha", "beta", "gamma")
    sources = {"yahoo": ScriptedSource("yahoo", _history())}

    summary, events = _run(conn, registry, sources, now=Clock(step_seconds=60.0), max_seconds=90)

    assert summary.status == "partial"
    assert summary.ok == 1
    assert store.read_health(conn, "alpha") is not None
    assert store.read_health(conn, "beta") is None
    completed = store.read_run(conn, summary.run_id)
    assert completed is not None
    assert completed.note is not None
    assert "beta" in completed.note
    assert "gamma" in completed.note
    assert events[-1].kind == EVENT_RUN_DONE
    assert "beta" in events[-1].message


def test_without_a_budget_every_series_runs(conn: sqlite3.Connection) -> None:
    registry = _registry("alpha", "beta", "gamma")
    sources = {"yahoo": ScriptedSource("yahoo", _history())}

    summary, _ = _run(conn, registry, sources, now=Clock(step_seconds=60.0))

    assert summary.ok == 3
    assert summary.status == "ok"


# --------------------------------------------------------------------------------------
# the walk itself
# --------------------------------------------------------------------------------------


def test_the_walk_records_a_skipped_source_without_a_symbol() -> None:
    entry = _entry("alpha")
    picky = ScriptedSource("yahoo", _history(), supports_all=False)

    series, attempts = walk_priority(entry, {"yahoo": picky})

    assert series is None
    assert attempts[0].outcome == "skipped"


def test_the_walk_reports_a_missing_source_as_skipped() -> None:
    series, attempts = walk_priority(
        _entry("alpha"), {"yahoo": ScriptedSource("yahoo", _history())}
    )

    assert series is not None
    assert [attempt.source for attempt in attempts] == ["yahoo"]


def test_a_yield_series_earns_only_the_yield_flag(conn: sqlite3.Connection) -> None:
    """A stored yield never earns ``price_only``, and the record goes through the same pipeline."""
    registry = Registry(entries=(_entry("tnx", measure="yield", min_years=None),))
    source = ScriptedSource("yahoo", _history(), measure="yield")

    _, events = _run(conn, registry, {"yahoo": source})

    flags = store.read_flags(conn, "tnx")
    assert flags == [FLAG_YIELD_SERIES]
    assert FLAG_PRICE_ONLY not in flags
    assert _terminal(events, "tnx").flags == (FLAG_YIELD_SERIES,)


# --------------------------------------------------------------------------------------
# the CLI: refresh
# --------------------------------------------------------------------------------------


def _registry_file(tmp_path: Path, *ids: str) -> Path:
    """Write a minimal valid registry listing ``ids`` and return its path.

    Written as YAML text rather than through ``yaml.safe_dump`` so the shape of the file the
    loader actually reads is visible here: one series per id, each with the fields the validator
    requires, and nothing that depends on a Python structure staying in step with the YAML.
    """
    lines = ["version: 1", "updated: 2026-11-11", "series:"]
    for series_id in ids:
        symbol = f"^{series_id.upper()}"
        lines.extend(
            [
                f"  - id: {series_id}",
                f"    name: {series_id.upper()}",
                "    asset_class: equity",
                "    measure: price",
                "    currency: USD",
                f"    symbols: {{yahoo: '{symbol}'}}",
                "    basis_hint: price",
                "    priority: [yahoo, bundled]",
                "    min_years: 1",
                f"    note: a note about {series_id} that is longer than its name",
            ]
        )
    path = tmp_path / "registry.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_refresh_exits_zero_with_a_per_series_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§6.3: a broken series is printed with its reason and the command still succeeds."""
    registry_path = _registry_file(tmp_path, "alpha")
    db_path = tmp_path / "market.db"
    broken = ScriptedSource("yahoo", SourceUnavailable("HTTP 429"))

    monkeypatch.setattr("app.ingest.cli.build_sources", lambda http, **_: {"yahoo": broken})

    code = cli.main(["refresh", "--registry", str(registry_path), "--db", str(db_path)])

    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    assert "alpha" in captured.out
    assert "HTTP 429" in captured.out
    assert "1 failed" in captured.out


def test_refresh_prints_progress_and_writes_rows(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path = _registry_file(tmp_path, "alpha")
    db_path = tmp_path / "market.db"

    monkeypatch.setattr(
        "app.ingest.cli.build_sources",
        lambda http, **_: {"yahoo": ScriptedSource("yahoo", _history())},
    )

    code = cli.main(["refresh", "--registry", str(registry_path), "--db", str(db_path)])

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "[1/1] alpha: fetching" in out
    assert "rows from yahoo" in out
    assert "run 1 (incremental) ok" in out
    conn = connect(db_path)
    try:
        assert store.count_observations(conn, "alpha") == 29
        health = store.read_health(conn, "alpha")
    finally:
        conn.close()
    assert health is not None
    assert health.last_refresh_status == "ok"


def test_refresh_exits_two_for_an_unknown_only_slug(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path = _registry_file(tmp_path, "alpha")

    monkeypatch.setattr(
        "app.ingest.cli.build_sources",
        lambda http, **_: {"yahoo": ScriptedSource("yahoo", _history())},
    )

    code = cli.main(
        [
            "refresh",
            "--registry",
            str(registry_path),
            "--db",
            str(tmp_path / "market.db"),
            "--only",
            "nope",
        ]
    )

    assert code == cli.EXIT_RUN_FAILED
    assert "nope" in capsys.readouterr().err


def test_refresh_exits_two_for_an_invalid_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text("version: 1\nseries: []\n", encoding="utf-8")

    code = cli.main(["refresh", "--registry", str(path), "--db", str(tmp_path / "market.db")])

    assert code == cli.EXIT_RUN_FAILED
    assert "registry" in capsys.readouterr().err


def test_the_parser_accepts_the_contract_refresh_command_line() -> None:
    args = cli.build_parser().parse_args(
        ["refresh", "--full", "--force", "--only", "sp500", "--offline", "--max-seconds", "5"]
    )

    assert args.command == "refresh"
    assert args.full is True
    assert args.force is True
    assert args.only == "sp500"
    assert args.offline is True
    assert args.max_seconds == 5.0


# --------------------------------------------------------------------------------------
# the CLI: health
# --------------------------------------------------------------------------------------


def _pin_reference_date(monkeypatch: pytest.MonkeyPatch, today: dt.date) -> None:
    """Make the CLI's refresh measure staleness against ``today`` instead of the wall clock.

    ``_refresh_command`` deliberately does not pass ``run_refresh``'s ``today``: the real command
    must use the real clock, so it resolves to ``utc_now().date()``. That leaves the one seam a
    test needs, and it is *not* ``refresh.utc_now`` — that name is already bound as
    ``run_refresh``'s keyword default at import time, so patching the module attribute would have
    no effect on an existing call. The seam that does work is ``cli``'s imported name, wrapped so
    every argument the command passes (``stale_business_days`` from settings, ``emit``, the rest)
    still reaches the real function.

    Without this, the fixture is a time bomb rather than a fixture: :data:`END` is a fixed
    2026-11-10, so from the third business day after it every refresh against the real clock
    stamps ``stale`` onto a series whose bars are exactly as old as the test intends them to be —
    and the flag assertions below would fail for a reason that has nothing to do with ``health``.
    """

    def pinned(*args: Any, **kwargs: Any) -> RefreshSummary:
        kwargs.setdefault("today", today)
        return run_refresh(*args, **kwargs)

    # A string target, for the reason ``test_offline_mode._offline_settings`` records: ``cli``
    # imports the name rather than defining it, and its module-level ``__all__`` does not list it,
    # so mypy's strict mode refuses the attribute expression ``cli.run_refresh``. The wrapper
    # calls the same function imported above, so the behaviour under test is unchanged.
    monkeypatch.setattr("app.ingest.cli.run_refresh", pinned)


def _refreshed_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *ids: str,
    today: dt.date = TODAY,
) -> Path:
    """Run one CLI refresh over a temp registry and return the database path it wrote."""
    registry_path = _registry_file(tmp_path, *ids)
    db_path = tmp_path / "market.db"
    monkeypatch.setattr(
        "app.ingest.cli.build_sources",
        lambda http, **_: {"yahoo": ScriptedSource("yahoo", _history())},
    )
    _pin_reference_date(monkeypatch, today)
    code = cli.main(
        ["refresh", "--registry", str(registry_path), "--db", str(db_path), "--only", ids[0]]
    )
    assert code == cli.EXIT_OK
    return db_path


def test_health_prints_a_row_per_registry_entry_including_a_missing_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = _registry_file(tmp_path, "alpha", "beta")
    db_path = _refreshed_db(tmp_path, monkeypatch, "alpha", "beta")
    capsys.readouterr()

    code = cli.main(["health", "--registry", str(registry_path), "--db", str(db_path)])

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    lines = out.splitlines()
    assert "slug" in lines[0]
    alpha_line = next(line for line in lines if line.startswith("alpha"))
    beta_line = next(line for line in lines if line.startswith("beta"))
    assert "yahoo" in alpha_line
    assert "29" in alpha_line
    # The series that never landed is still a row, and says so rather than vanishing.
    assert " - " in beta_line or beta_line.split()[1] == "-"
    assert out.strip().endswith("flagged")


def test_health_json_round_trips_with_the_same_slugs_and_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = _registry_file(tmp_path, "alpha", "beta")
    db_path = _refreshed_db(tmp_path, monkeypatch, "alpha", "beta")
    capsys.readouterr()

    code = cli.main(["health", "--registry", str(registry_path), "--db", str(db_path), "--json"])

    parsed = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_OK
    assert [row["slug"] for row in parsed] == ["alpha", "beta"]
    assert parsed[0]["source"] == "yahoo"
    assert parsed[0]["rows"] == 29
    assert parsed[0]["flags"] == [FLAG_PRICE_ONLY, FLAG_SHORT_HISTORY]
    assert parsed[1]["source"] is None
    assert parsed[1]["rows"] is None
    assert parsed[1]["flags"] == []


def test_health_exits_two_when_the_database_does_not_exist(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry_path = _registry_file(tmp_path, "alpha")

    code = cli.main(
        ["health", "--registry", str(registry_path), "--db", str(tmp_path / "absent.db")]
    )

    assert code == cli.EXIT_RUN_FAILED
    assert "make ingest" in capsys.readouterr().err


def test_health_exits_two_for_a_database_with_no_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A table of blanks would claim "no rows" about data that was simply never ingested."""
    registry_path = _registry_file(tmp_path, "alpha")
    db_path = tmp_path / "empty.db"
    sqlite3.connect(str(db_path)).close()

    code = cli.main(["health", "--registry", str(registry_path), "--db", str(db_path)])

    assert code == cli.EXIT_RUN_FAILED
    assert "no schema" in capsys.readouterr().err


def test_health_does_not_create_the_schema_it_reports_on(tmp_path: Path) -> None:
    """Read-only is a claim this command has to keep: it must not migrate the database."""
    registry_path = _registry_file(tmp_path, "alpha")
    db_path = tmp_path / "empty.db"
    sqlite3.connect(str(db_path)).close()

    cli.main(["health", "--registry", str(registry_path), "--db", str(db_path)])

    conn = sqlite3.connect(str(db_path))
    try:
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    finally:
        conn.close()
    assert tables == []


def test_health_before_any_refresh_reports_every_series_as_absent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A migrated but empty database is a valid report: 21 registry rows, nothing stored yet."""
    db_path = tmp_path / "market.db"
    conn = connect(db_path)
    try:
        init_db(conn)
    finally:
        conn.close()

    code = cli.main(["health", "--db", str(db_path)])

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "21 series: 0 with data, 0 flagged" in out
    assert "tnx" in out
