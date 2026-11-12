"""The analysis cache: one bounded, thread-safe store of pipeline results, keyed by the question.

A route's answer depends on four things, and all four are in :class:`AnalysisKey`'s key, because
each of them can change the answer without changing the request:

* the **series** the path named;
* the **view** — every one of :class:`~app.analysis.settings.SeriesView`'s scalar fields, frozen and
  therefore hashable (plan §2.4 probed it);
* the **thresholds in force**, resolved, so a threshold edit that moves a band is a different key
  rather than a stale hit. Phase 4's R7 flagged exactly this and phase 4's own
  :class:`~app.analysis.rules.ResolvedThresholds` was made hashable-by-content for it;
* the **data fingerprint**, so a refresh that lands new bars invalidates every entry for that series
  without anyone having to remember to call anything (plan §2.4, R10).

The fingerprint is ``(count_observations, last_observation_date, last_refresh_at,
last_refresh_status)`` and costs three indexed reads, against §2.5's measured 0.51 ms for
connect + read + close. Plan §1 records that no new store function is needed for it: every part is
read through a function ``app.ingest.store`` already exposes.

**Nothing here imports a route module**, and no route imports anything but :class:`AnalysisCache`,
:class:`AnalysisKey` and :func:`get_cache` — so the cache is testable on its own, and the pipeline
call that fills it stays where plan D1 puts it, in the route.

**An exception is never cached.** A ``NotAnalysable`` or a refused-view ``ValueError`` escapes
``run_analyze`` before any ``put`` is reached, because the put follows the call rather than wrapping
it: a 409 or a 422 is computed again on the next request, which is what makes a fixed database or a
corrected query answered correctly the second time.

**What is *not* cached, and why that is a decision rather than an omission.** The stored value is
the ``AnalysisResult`` — the statistics, the episode table, the two rule reads, the thresholds — and
not the composed curve ``/series`` draws. The curve is 24 833 points and 792 KiB (§2.5), it is not
part of the analysis layer's result, and whether caching it pays is a question the wall-clock
ceiling test in M4 can answer with a number; plan §2.5 records the size and defers the decision.
The consequence to state plainly is that a ``/series`` hit still re-reads the observations and
re-applies the adjustments — the cache removes the statistics, episode and pace work, not the read.

**Single-flight is deliberately absent.** Two concurrent requests for the same missing key both run
the pipeline and one result overwrites the other. For a single-user local app that is wasted work on
one request, not a wrong answer; a lock held across ``run_analyze`` would instead serialise every
request behind a 332 ms ``sp500`` run.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import threading
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import Request

from app.analysis.cli import AnalysisPayload
from app.analysis.rules import ResolvedThresholds
from app.analysis.settings import AnalysisResult, SeriesView
from app.ingest import store

__all__ = [
    "DEFAULT_MAXSIZE",
    "AnalysisCache",
    "AnalysisKey",
    "DataFingerprint",
    "fingerprint",
    "get_cache",
]

# How many pipeline results one app holds. Twenty markets under one view is the whole registry, and
# a browser that toggles a couple of settings uses two views at most, so 128 is four whole
# registries' worth: large enough that a normal session never evicts, small enough that the memory
# is bounded by something a reader can state. An entry is small on purpose — see the module
# docstring on why the curve is not in it.
DEFAULT_MAXSIZE = 128


@dataclass(frozen=True)
class DataFingerprint:
    """What the stored data for one series looked like when an answer was computed.

    Four parts, because each changes a number without changing a request:

    * ``count`` — a landed bar is a longer history, which moves every windowed statistic;
    * ``last_date`` — the newest observation, which is the ``as_of`` of both rule reads and the end
      of the window every statistic describes;
    * ``refreshed_at``/``status`` — the health row's own record of the last run, so an ingest that
      rewrote existing bars in place (``upsert_observations`` updates rather than appends) is still
      a change, even when the count and the last date are identical.

    Every field is a scalar, so the record hashes structurally and needs no ``__hash__`` of its own.
    ``count`` is ``0`` and the other three are ``None`` for a series that never landed — a real
    state, and one whose answer is a 409 rather than a cached result.
    """

    count: int
    last_date: dt.date | None
    refreshed_at: dt.datetime | None
    status: str | None


@dataclass(frozen=True)
class AnalysisKey:
    """The complete question a cached result answers (plan D4, §2.4).

    Frozen so it hashes by content, which is what lets it be a dictionary key with no hand-written
    ``__hash__``. ``thresholds`` is the *resolved* set rather than the stored rows: two databases
    whose overrides differ but resolve to the same 21 values ask the same question and should share
    an answer, and one whose override resolves differently is a different question.

    M4's backtest component is a fifth field here when that lands — an added field with one visible
    edit at each construction site, rather than a silent collision between a no-backtest and a
    backtest result for the same series and view.
    """

    series_id: str
    view: SeriesView
    thresholds: ResolvedThresholds
    fingerprint: DataFingerprint


def fingerprint(conn: sqlite3.Connection, series_id: str) -> DataFingerprint:
    """Return what is stored for ``series_id`` right now, as the cache key's data half.

    Three reads, each of them an indexed lookup on a table the pipeline is about to read in full:
    ``store.count_observations`` and ``store.last_observation_date`` against
    ``observations(series_id, date)``, and ``store.read_health`` against
    ``series_health``'s primary key.

    ``read_health`` returns ``None`` for a series that has never been refreshed — which includes a
    series whose bars were seeded directly into the store, as the test fixtures do. That is a
    fingerprint of "no refresh has been recorded", which is an honest value and still distinguishes
    the states that matter, because the two observation reads carry the data half on their own.
    """
    health = store.read_health(conn, series_id)
    return DataFingerprint(
        count=store.count_observations(conn, series_id),
        last_date=store.last_observation_date(conn, series_id),
        refreshed_at=None if health is None else health.last_refresh_at,
        status=None if health is None else health.last_refresh_status,
    )


class AnalysisCache:
    """A bounded LRU cache of pipeline results, safe to use from several request threads.

    One ``threading.Lock`` guards every access to the ``OrderedDict``. The lock is *not* held across
    the pipeline call — :meth:`get` and :meth:`put` are the only critical sections — so a slow
    analysis of one series never blocks a fast lookup of another. That is the whole reason
    single-flight is absent (see the module docstring): the alternative is a lock that a 35 s
    lump-sum backtest holds.

    Eviction is LRU by ``move_to_end`` on every read as well as every write, so a series a client
    keeps asking for stays resident while a one-off request ages out. ``maxsize`` is a count of
    entries, not bytes, and it is refused below 1 because a cache that can hold nothing is a
    misconfiguration rather than a small cache.

    ``hits``/``misses`` are plain counters, read under the lock by :meth:`stats` and never reset by
    the cache itself — a test resets them on a fresh instance, which is the only reset that is
    meaningful.
    """

    def __init__(self, maxsize: int = DEFAULT_MAXSIZE) -> None:
        """Build an empty cache holding at most ``maxsize`` results.

        Raises
        ------
        ValueError
            ``maxsize`` is less than 1: there is no bound to enforce on a cache that must be empty.

        """
        if maxsize < 1:
            raise ValueError(f"maxsize must be at least 1, got {maxsize}")
        self._maxsize = maxsize
        self._entries: OrderedDict[AnalysisKey, AnalysisResult[AnalysisPayload]] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    @property
    def maxsize(self) -> int:
        """Return how many results this cache will hold before evicting the least recently used."""
        return self._maxsize

    def __len__(self) -> int:
        """Return how many results are resident, taken under the lock."""
        with self._lock:
            return len(self._entries)

    def __contains__(self, key: AnalysisKey) -> bool:
        """Return whether ``key`` is resident, without counting a hit or refreshing its age."""
        with self._lock:
            return key in self._entries

    def stats(self) -> tuple[int, int]:
        """Return ``(hits, misses)`` as a snapshot, taken under the lock."""
        with self._lock:
            return (self._hits, self._misses)

    def get(self, key: AnalysisKey) -> AnalysisResult[AnalysisPayload] | None:
        """Return the cached result for ``key``, or ``None`` when it is not resident.

        A hit promotes the entry to most-recently-used; a miss is counted and changes nothing else.
        The stored ``AnalysisResult`` is returned as it was computed — it is a frozen dataclass over
        immutable payload pieces, so two requests sharing one is safe, and copying it per request
        would cost more than the lookup saves.
        """
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._misses += 1
                return None
            self._entries.move_to_end(key)
            self._hits += 1
            return entry

    def put(self, key: AnalysisKey, result: AnalysisResult[AnalysisPayload]) -> None:
        """Store ``result`` under ``key``, evicting the least recently used entry if needed."""
        with self._lock:
            self._entries[key] = result
            self._entries.move_to_end(key)
            while len(self._entries) > self._maxsize:
                self._entries.popitem(last=False)

    def invalidate(self, series_id: str | None = None) -> int:
        """Drop every entry for ``series_id`` — or every entry at all when it is ``None``.

        The explicit half of the contract, and the reason it exists beside the key's own
        fingerprint and thresholds: a threshold write and a background refresh each change the
        answer, and both are *events* the routes that cause them know about. Making them call this
        bounds the orphaned entries an LRU would otherwise carry and gives M5 and M7 one obvious
        call site each. It is belt-and-braces by construction — an entry whose thresholds or
        fingerprint moved is already a different key and already a miss — and that is stated rather
        than hidden.

        Returns the number of entries dropped, so a caller can log or assert on the effect without
        reaching into the cache's internals.
        """
        with self._lock:
            if series_id is None:
                dropped = len(self._entries)
                self._entries.clear()
                return dropped
            doomed = [key for key in self._entries if key.series_id == series_id]
            for key in doomed:
                del self._entries[key]
            return len(doomed)

    def clear(self) -> None:
        """Drop every entry, keeping the hit and miss counters as they are."""
        with self._lock:
            self._entries.clear()


def get_cache(request: Request) -> AnalysisCache:
    """Return the cache ``create_app`` built for this app.

    On ``app.state`` rather than in a module-level singleton, and the difference is correctness
    rather than tidiness: every test builds an app around its own ``tmp_path`` database, and two
    such databases whose series happen to share ``(count, last_date)`` would collide on a key and
    serve each other's numbers.
    """
    cache: AnalysisCache = request.app.state.analysis_cache
    return cache
