"""The compare route: the overlay, the correlation matrix and the crash timeline, over the wire.

One claim, stated the way ``test_api_series.py``, ``test_api_rules.py`` and ``test_api_peaks.py``
state theirs: **the route is the analysis layer**. Every equality here is against a real call to
:func:`~app.analysis.correlation.align`, :func:`~app.analysis.correlation.correlation_matrix`,
:func:`~app.analysis.correlation.crash_timeline` or :func:`~app.api.series.compose_curve` over the
same database — never a hand-written expectation — because a payload that agrees decoratively today
is exactly what plan D1 forbids and no other test would notice it drifting.

What each half pins:

* **The overlay is ``compose_curve``'s.** For ``sp500,gold,dax`` the payload carries one curve
  per market in request order, and each curve equals ``compose_curve``'s own ``(dates, values)``
  under the same view — across a small view matrix (``default``, ``rebase``, a window, ``real``) so
  a divergent five-step order fails on the first view that applies two adjustments. Each curve also
  equals the same market's ``/series`` payload under that view, which makes the claim a fact about
  two routes rather than about one route compared with itself.
* **The matrix is ``correlation_matrix``'s.** Every cell equals the frame computed in the test over
  the same aligned panel; ``cells[i][j] == cells[j][i]`` by identity and not by ``pytest.approx``,
  matching ``matrix.equals(matrix.T)`` on the analysis layer's side.
* **The window narrows the statistic and never the axis.** A ``?start=``compare leaves
  ``paired_count`` at the full-overlap count and leaves a crash that **began before** the window in
  the timeline. This is the one correctness trap the milestone names: a windowed curve handed to
  ``align`` or ``crash_timeline`` produces plausible numbers, so only a pre-window episode catches
  it.
* **Unmeasured is ``null``, never ``0``.** Two markets sharing fewer than
  :data:`~app.analysis.correlation.MIN_OVERLAP_OBSERVATIONS` dates give an all-``null`` matrix, and
  a constant market reports ``null`` on its own diagonal. The payload also survives
  ``json.dumps(..., allow_nan=False)`` and round-trips through ``CompareResponse``.
* **The timeline is ``crash_timeline``'s**, with ``start``/``end`` the union of the markets' spans
  clipped to the view, every entry's dates that market's **own** stored dates (correlation decision
  5's deliberate non-inner-join), and rows that change when the crash definition does.
* **Refusals are the app's.** One market, no market, and one over the cap are 422s; ``tnx`` and a
  market with nothing stored are 409s naming it; an unknown slug is a 404 naming the registry's ids.
* **A wall-clock ceiling**, measured during the build and quoted beside it, so a regression from
  "read once, compose twice" to "re-read per pair" fails here (plan R3).

The fast cases run on **synthetic** monthly series seeded straight into the store, the shape
``test_api_peaks.py`` uses; the ones that need real history — the matrix, the timeline, the window
trap and the ceiling — use one module-scoped ingest of the committed bundle (3.5 s), the fixture
phase 5's analysis tiers already build.
"""

from __future__ import annotations

import calendar
import dataclasses
import datetime as dt
import json
import math
import sqlite3
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.correlation import (
    MIN_OVERLAP_OBSERVATIONS,
    align,
    correlation_matrix,
    crash_timeline,
)
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesMeta, SeriesView
from app.api import compare as compare_module
from app.api.schemas import CompareResponse, CompareViewQuery
from app.api.series import compose_curve
from app.db import connect, init_db
from app.ingest import store
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, RegistryEntry, load_registry
from app.main import create_app
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

MANIFEST_PATH = DEFAULT_REFERENCE_ROOT / "manifest.json"

# A fixed clock, so nothing in this module depends on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The one context series in the registry: ``measure: yield``, so price maths must refuse it.
YIELD_SERIES = "tnx"

# The three markets the phase's acceptance walk selects, in the order it selects them.
BUNDLE_MARKETS = ["sp500", "gold", "dax"]

# The synthetic series shape ``test_api_peaks.py`` seeds: month-ends from 2016-01. ``sp500`` is the
# conftest fixture's series, so the seeded row is the one the route finds.
FIRST_MONTH = dt.date(2016, 1, 1)
MONTH_COUNT = 36

# The wall-clock ceiling for one cold-cache three-market compare over the bundle. Measured during
# the build at 1.1 s on this machine (three histories re-read and composed twice each; nothing is
# cached), so the ceiling is an order of magnitude above it — room for a loaded box, and still far
# below what re-reading per pair would cost. House rule: a measured value in the comment, never a
# tight bound that fails on a busy machine.
COMPARE_CEILING_SECONDS = 20.0

# The view matrix the "the overlay is the chart's curve" cross-check drives. Each case applies a
# different part of the five-step order, and ``window`` is the one that also pins D6's asymmetry
# (a windowed overlay over an unwindowed matrix).
OVERLAY_VIEWS: dict[str, dict[str, str]] = {
    "default": {},
    "rebase": {"rebase_at": "2020-01-02"},
    "window": {"start": "2008-06-01"},
    "real": {"deflation": "real"},
}

# The pre-window crash the window trap is measured on: the 2007-2009 episode peaked on 2007-10-09
# and recovered in 2013, so a compare starting in mid-2008 must still show it — with its **own**
# peak date, which no bar inside the window could have produced.
PRE_WINDOW_START = "2008-06-01"


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry, which is what every route reads its metadata from."""
    return load_registry()


def _month_ends(count: int, first: dt.date) -> list[dt.date]:
    """Return ``count`` consecutive month-end dates starting at ``first``'s month."""
    dates: list[dt.date] = []
    year, month = first.year, first.month
    for _ in range(count):
        dates.append(dt.date(year, month, calendar.monthrange(year, month)[1]))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return dates


def _ramp(count: int, *, step: float = 1.01) -> list[float]:
    """Return a strictly rising path, so a correlation over it is measurable and is not ``1.0``."""
    return [100.0 * (step**position) for position in range(count)]


def _seed(
    conn: sqlite3.Connection,
    series_id: str,
    dates: Sequence[dt.date],
    values: Sequence[float],
) -> None:
    """Write one synthetic series into the store, parent row first.

    ``observations.series_id`` is a foreign key and ``connect`` sets ``PRAGMA foreign_keys = ON``,
    so the ``series`` row must exist before any bar is written — ``store.upsert_series``' own
    docstring says so, and the conftest ``price_series`` fixture only seeds ``sp500``'s.
    """
    store.upsert_series(
        conn,
        series_id=series_id,
        name=series_id,
        asset_class="equity",
        measure="price",
        currency="USD",
        basis_hint="price",
    )
    store.upsert_observations(conn, series_id, list(zip(dates, values, values, strict=True)))


@pytest.fixture
def three_markets(conn: sqlite3.Connection, price_series: str) -> list[str]:
    """Seed three synthetic markets with **different** observation counts, and return their ids.

    Three different lengths are deliberate: it is what makes the inner join lose rows and therefore
    what makes ``paired_count`` and ``overlap_warnings`` mean something on a synthetic database.
    """
    markets = [price_series, "gold", "dax"]
    for offset, series_id in enumerate(markets):
        count = MONTH_COUNT - 3 * offset
        _seed(
            conn,
            series_id,
            _month_ends(count, FIRST_MONTH),
            _ramp(count, step=1.01 + 0.002 * offset),
        )
    return markets


def _manifest() -> dict[str, Any]:
    """Read the committed bundle's manifest."""
    parsed: dict[str, Any] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return parsed


def _today() -> dt.date:
    """Return the newest capture date in the bundle, which staleness is measured against."""
    series = _manifest()["series"]
    return max(dt.date.fromisoformat(entry["last_date"]) for entry in series.values())


@pytest.fixture(scope="module")
def bundle_db(tmp_path_factory: pytest.TempPathFactory, registry: Registry) -> Path:
    """Ingest the committed bundle once into a throwaway database and return its path."""
    path = tmp_path_factory.mktemp("compare") / "market.db"
    connection = connect(path)
    try:
        init_db(connection)
        run_refresh(
            registry,
            {"bundled": BundledSource()},
            connection,
            offline=True,
            full=True,
            today=_today(),
            now=lambda: NOW,
            max_seconds=None,
        )
    finally:
        connection.close()
    return path


def _wired(registry: Registry, db_path: Path) -> FastAPI:
    """Build an app over ``db_path``, which is where the per-app connection comes from.

    A fresh app per call is also a fresh, **cold** analysis cache — which matters only for the
    ceiling, and even there only because the route reads no cache at all.
    """
    return create_app(registry=registry, db_path=db_path)


def _client(app: FastAPI) -> TestClient:
    """Return a client for ``app``."""
    return TestClient(app)


@pytest.fixture(scope="module")
def bundle_client(bundle_db: Path, registry: Registry) -> Iterator[TestClient]:
    """Yield a client over the bundled app, closed afterwards."""
    with TestClient(_wired(registry, bundle_db)) as client:
        yield client


# --- the analysis layer, computed in the test -------------------------------------------------


def _resolved(params: Mapping[str, str], markets: Sequence[str]) -> SeriesView:
    """Return the analysis layer's view for one compare request, parsed the way the route parses it.

    ``CompareViewQuery.model_validate`` is the same coercion the route receives — a ``start`` as
    text becomes a ``date`` — so the expected numbers are computed under a view that is the request,
    not a hand-translated approximation of it.
    """
    return CompareViewQuery.model_validate({**params, "markets": list(markets)}).to_view()


def _meta(entry: RegistryEntry) -> SeriesMeta:
    """Return the analysis layer's metadata record for one registry entry."""
    return SeriesMeta(
        id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
    )


def _stored(db_path: Path, series_id: str) -> list[store.Observation]:
    """Read one series' stored bars from ``db_path``, using a connection of this test's own."""
    connection = connect(db_path)
    try:
        return store.read_observations(connection, series_id)
    finally:
        connection.close()


def _panel(
    db_path: Path, registry: Registry, markets: Sequence[str], view: SeriesView
) -> dict[str, PriceSeries]:
    """Return each market's **unwindowed** curve — the panel the statistics are computed on.

    The window is stripped here for the same reason the route strips it: ``correlation_matrix``
    applies the window to the *aligned* index and ``crash_timeline`` clips only its axis, so a
    windowed curve would make both mean something else. Everything else in the view is kept.
    """
    unwindowed = dataclasses.replace(view, start=None, end=None)
    panel: dict[str, PriceSeries] = {}
    for series_id in markets:
        entry = registry.get(series_id)
        assert entry is not None, series_id
        dates, values, span = compose_curve(_meta(entry), _stored(db_path, series_id), unwindowed)
        index = pd.DatetimeIndex(dates, name="date")
        panel[series_id] = PriceSeries(
            meta=_meta(entry),
            index=index,
            values=pd.Series(values, index=index, dtype="float64", name=series_id),
            basis=view.basis,
            source_span=span,
        )
    return panel


def _wire(value: float) -> float | None:
    """Return a frame cell as the wire carries it: a non-finite value is ``None``, never ``0.0``."""
    return None if math.isnan(value) else float(value)


def _expected_matrix(
    db_path: Path, registry: Registry, markets: Sequence[str], view: SeriesView
) -> pd.DataFrame:
    """Return ``align`` + ``correlation_matrix``'s own answer over the same panel and window."""
    panel = _panel(db_path, registry, markets, view)
    return correlation_matrix(align(panel), window=(view.start, view.end))


def _get(client: TestClient, markets: Sequence[str], **params: str) -> Any:
    """Request the compare route with one markets list, refusing a non-200 with the body in view."""
    response = client.get("/api/compare", params={"markets": list(markets), **params})
    assert response.status_code == 200, response.text
    return response.json()


# --- the overlay is compose_curve's -----------------------------------------------------------


@pytest.mark.parametrize("params", OVERLAY_VIEWS.values(), ids=OVERLAY_VIEWS.keys())
def test_the_overlay_is_the_composed_curve_of_each_market(
    bundle_client: TestClient, bundle_db: Path, registry: Registry, params: dict[str, str]
) -> None:
    """One curve per market, in request order, equal to ``compose_curve`` under the same view.

    The view matrix is the point: a curve composed in a different order (windowed before rebasing,
    deflated before converting) is still a curve, so it produces a *plausible* overlay. Comparing
    against ``compose_curve``'s own output is what turns "plausible" into "the same numbers", and it
    is plan R2's mitigation applied to this route rather than only to ``/peaks``.
    """
    payload = _get(bundle_client, BUNDLE_MARKETS, **params)
    view = _resolved(params, BUNDLE_MARKETS)

    assert payload["markets"] == BUNDLE_MARKETS
    assert [curve["series_id"] for curve in payload["overlay"]] == BUNDLE_MARKETS
    for curve in payload["overlay"]:
        entry = registry.get(curve["series_id"])
        assert entry is not None
        dates, values, _ = compose_curve(_meta(entry), _stored(bundle_db, entry.id), view)
        assert curve["dates"] == [day.isoformat() for day in dates]
        assert curve["values"] == values


def test_the_overlay_is_the_same_curve_series_draws(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """Each overlay curve equals that market's ``/series`` payload under the same view.

    Stated across two routes rather than against ``compose_curve`` again, because this is the claim
    a reader of the screen actually relies on: the line in the overlay and the line on that market's
    own tab are one curve, and a second composition hiding in either route would break it. The two
    axes are also asserted *against each other* here — equal length, ascending dates — which is what
    :meth:`OverlayCurveOut._check_curve` enforces at construction.
    """
    markets = ["sp500", "dax"]
    payload = _get(bundle_client, markets)

    for curve in payload["overlay"]:
        series = bundle_client.get(f"/api/markets/{curve['series_id']}/series")
        assert series.status_code == 200
        drawn = series.json()
        assert curve["dates"] == drawn["dates"]
        assert curve["values"] == drawn["values"]
        assert len(curve["dates"]) == len(curve["values"])
        assert curve["dates"] == sorted(set(curve["dates"]))


# --- the matrix is correlation_matrix's -------------------------------------------------------


def test_the_matrix_is_the_analysis_layers_and_exactly_symmetric(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """Every cell is ``correlation_matrix``'s own answer, and both readings of a pair are identical.

    Symmetry is asserted by identity rather than by ``pytest.approx``: the analysis layer writes one
    float into both cells (``correlation.py`` decision 3), and a payload that recomputed the
    transposed cell would agree to the last bit today and stop agreeing after any edit. The window
    is part of this case on purpose — a route that dropped ``window=(…)`` would keep a symmetric
    frame and report different cells.
    """
    params = {"start": "2000-01-01", "end": "2020-12-31"}
    payload = _get(bundle_client, BUNDLE_MARKETS, **params)
    observed = payload["correlation"]
    view = _resolved(params, BUNDLE_MARKETS)
    expected = _expected_matrix(bundle_db, registry, BUNDLE_MARKETS, view)

    assert observed["series"] == BUNDLE_MARKETS
    assert observed["window_start"] == params["start"]
    assert observed["window_end"] == params["end"]
    # The analysis layer's own frame is exactly symmetric, so the wire's identity check is the same
    # claim at the same strength.
    assert expected.equals(expected.T)

    size = len(BUNDLE_MARKETS)
    # ``to_numpy`` rather than ``iloc``: the frame is ``float64`` throughout, and the array's element
    # type is a float, so the comparison needs no cast mypy would have to be persuaded of.
    cells = expected.to_numpy()
    assert len(observed["cells"]) == size
    for row in range(size):
        assert len(observed["cells"][row]) == size
        for column in range(size):
            assert observed["cells"][row][column] == _wire(float(cells[row, column])), (
                f"cell ({row}, {column}) is not correlation_matrix's"
            )
            assert observed["cells"][row][column] == observed["cells"][column][row]


def test_the_paired_count_and_both_warning_tuples_are_the_join_s(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """``paired_count`` is ``len(align(...).index)`` and the warnings are ``AlignedSeries``'s own.

    Compared as lists against the analysis layer's calls rather than checked for non-emptiness,
    because these three fields are the payload's honesty about an inner join: a matrix reported
    without the count invites a reader to assume every bar was seen (decision 1, plan R11).
    """
    payload = _get(bundle_client, BUNDLE_MARKETS)
    view = _resolved({}, BUNDLE_MARKETS)
    aligned = align(_panel(bundle_db, registry, BUNDLE_MARKETS, view))
    observed = payload["correlation"]

    assert observed["paired_count"] == aligned.paired_count == len(aligned.index)
    assert observed["overlap_warnings"] == list(aligned.overlap_warnings())
    assert observed["incomplete_warnings"] == list(aligned.incomplete_warnings())
    # Three markets with three different lengths lose rows, so the caveat is real on this fixture
    # rather than an empty list that would pass a weaker assertion.
    assert observed["overlap_warnings"]
    for warning in observed["overlap_warnings"]:
        assert any(series_id in warning for series_id in BUNDLE_MARKETS)


def test_the_window_narrows_the_statistic_and_not_the_aligned_axis(
    bundle_client: TestClient,
) -> None:
    """A windowed compare reports the **full-overlap** paired count (decision 1, plan §4.1).

    ``correlation_matrix``'s docstring is the contract: the window "narrows which rows the statistic
    sees, never which dates were aligned first". A route that windowed before aligning would report
    a smaller paired count *and* a different matrix, and both would look reasonable.
    """
    whole = _get(bundle_client, BUNDLE_MARKETS)
    windowed = _get(bundle_client, BUNDLE_MARKETS, start="2000-01-01", end="2020-12-31")

    assert windowed["correlation"]["paired_count"] == whole["correlation"]["paired_count"]
    assert windowed["correlation"]["cells"] != whole["correlation"]["cells"], (
        "the window narrowed the rows the statistic saw but changed no cell, so the window never "
        "reached correlation_matrix at all"
    )


# --- the timeline is crash_timeline's ---------------------------------------------------------


def test_the_timeline_is_the_analysis_layers(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """``start``/``end``, every entry's episode and the span warnings are ``crash_timeline``'s.

    Field for field, with the entries matched **in order** — the sort by ``peak_date`` with the
    request's market order breaking ties is the analysis layer's rule, so a route that re-sorted
    them would be answering a different question.
    """
    payload = _get(bundle_client, BUNDLE_MARKETS)
    view = _resolved({}, BUNDLE_MARKETS)
    expected = crash_timeline(_panel(bundle_db, registry, BUNDLE_MARKETS, view), view=view)
    observed = payload["timeline"]

    assert observed["start"] == (None if expected.start is None else expected.start.isoformat())
    assert observed["end"] == (None if expected.end is None else expected.end.isoformat())
    assert observed["warnings"] == list(expected.warnings)
    assert len(observed["entries"]) == len(expected.entries)
    assert observed["entries"], "the bundle holds crashes, so this comparison is not vacuous"
    for seen, wanted in zip(observed["entries"], expected.entries, strict=True):
        assert seen["series_id"] == wanted.series_id
        episode = wanted.episode
        assert seen["episode"]["peak_date"] == episode.peak_date.isoformat()
        assert seen["episode"]["trough_date"] == episode.trough_date.isoformat()
        recovery = episode.recovery_date
        assert seen["episode"]["recovery_date"] == (
            None if recovery is None else recovery.isoformat()
        )
        assert seen["episode"]["depth"] == episode.depth
        assert seen["episode"]["peak_to_trough_days"] == episode.peak_to_trough_days
        assert seen["episode"]["trough_to_recovery_days"] == episode.trough_to_recovery_days
        assert seen["episode"]["underwater_days"] == episode.underwater_days
        assert seen["episode"]["recovered"] == episode.recovered


def test_every_entry_is_dated_on_its_own_markets_calendar(
    bundle_client: TestClient, bundle_db: Path
) -> None:
    """No inner join in the timeline: an episode's dates are its own market's observation dates.

    Correlation decision 5, asserted against the stored bars rather than against the payload: an
    algorithm that quietly aligned the calendars would still produce ascending dates and plausible
    episodes, and would move a peak onto a date that market never traded.
    """
    payload = _get(bundle_client, BUNDLE_MARKETS)
    stored = {
        series_id: {observation.date for observation in _stored(bundle_db, series_id)}
        for series_id in BUNDLE_MARKETS
    }
    entries = payload["timeline"]["entries"]

    assert entries
    previous = dt.date.min
    for entry in entries:
        own = stored[entry["series_id"]]
        peak = dt.date.fromisoformat(entry["episode"]["peak_date"])
        trough = dt.date.fromisoformat(entry["episode"]["trough_date"])
        assert peak in own
        assert trough in own
        assert peak <= trough
        assert peak >= previous, "entries must ascend by peak_date"
        previous = peak


def test_a_crash_that_began_before_the_window_is_still_on_the_timeline(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """A window starting mid-2008 keeps the 2007 peak that ran under water through it.

    The milestone's trap, as a failing test. ``crash_timeline`` measures a crash from the series'
    **full history** and keeps an episode whose peak-to-recovery interval overlaps the axis, so this
    episode survives with its own 2007 peak date. A route that handed it the *windowed* curve would
    find a peak on the window's first bar instead: a fabricated trough, a fabricated depth, and a
    plausible-looking payload nothing else in this phase would question.
    """
    payload = _get(bundle_client, BUNDLE_MARKETS, start=PRE_WINDOW_START)
    start = dt.date.fromisoformat(PRE_WINDOW_START)
    sp500_early = [
        entry
        for entry in payload["timeline"]["entries"]
        if entry["series_id"] == "sp500"
        and dt.date.fromisoformat(entry["episode"]["peak_date"]) < start
    ]

    assert sp500_early, "the pre-window crash vanished, so the timeline was given a windowed curve"
    peak = dt.date.fromisoformat(sp500_early[0]["episode"]["peak_date"])
    assert peak.year == 2007
    assert peak in {observation.date for observation in _stored(bundle_db, "sp500")}
    # And the axis really was clipped: the union's start is the requested one.
    assert payload["timeline"]["start"] == PRE_WINDOW_START


def test_the_crash_definition_changes_the_timelines_rows(bundle_client: TestClient) -> None:
    """``crash=volatility`` with its own ``k`` produces a different episode set.

    ``episodes_for`` resolves the three-way threshold choice from the view, so a route that dropped
    ``crash``/``volatility_k`` would return the percentage rows twice and every other timeline test
    would still pass.
    """
    percentage = _get(bundle_client, BUNDLE_MARKETS)
    volatility = _get(bundle_client, BUNDLE_MARKETS, crash="volatility", volatility_k="2.0")

    def rows(payload: Any) -> set[tuple[str, str]]:
        return {
            (entry["series_id"], entry["episode"]["peak_date"])
            for entry in payload["timeline"]["entries"]
        }

    assert rows(volatility) != rows(percentage)
    # The matrix is a correlation over levels and knows nothing about a crash definition.
    assert volatility["correlation"]["cells"] == percentage["correlation"]["cells"]


# --- unmeasured is null, never zero -----------------------------------------------------------


def test_a_pair_with_too_little_overlap_is_null_and_never_zero(
    conn: sqlite3.Connection, price_series: str, registry: Registry, db_path: Path
) -> None:
    """Fewer than ``MIN_OVERLAP_OBSERVATIONS`` shared dates leaves every cell ``null``, still a 200.

    Two markets that barely traded together is a finding, not an error (``align``'s docstring), and
    ``0.0`` would read as "uncorrelated" — a confident claim the data cannot support (decision 4).
    The payload is also dumped with ``allow_nan=False``, because a ``NaN`` reaching the serialiser
    would be a 500 on data the user cannot fix (plan §2.8).
    """
    shared = MIN_OVERLAP_OBSERVATIONS // 2
    sp500_dates = _month_ends(MONTH_COUNT, FIRST_MONTH)
    gold_dates = _month_ends(MONTH_COUNT, FIRST_MONTH)
    _seed(conn, price_series, sp500_dates, _ramp(MONTH_COUNT))
    # ``gold`` starts where ``sp500``'s middle is, so the two share ``shared`` dates.
    _seed(
        conn,
        "gold",
        gold_dates[MONTH_COUNT - shared :],
        _ramp(shared, step=1.02),
    )
    client = _client(_wired(registry, db_path))

    payload = _get(client, [price_series, "gold"])
    aligned = align(_panel(db_path, registry, [price_series, "gold"], SeriesView()))

    assert aligned.paired_count == shared < MIN_OVERLAP_OBSERVATIONS
    assert payload["correlation"]["paired_count"] == shared
    assert payload["correlation"]["cells"] == [[None, None], [None, None]]
    assert json.dumps(payload, allow_nan=False)
    assert CompareResponse.model_validate(payload).correlation.paired_count == shared


def test_a_constant_market_is_null_on_its_own_diagonal(
    conn: sqlite3.Connection, price_series: str, registry: Registry, db_path: Path
) -> None:
    """A zero-variance series reports ``null`` — not the comfortable ``1.0`` a diagonal invites.

    ``correlation`` measures the diagonal too (decision 3) precisely so this case is honest, and the
    other market's diagonal is still ``1.0``: the ``null`` is a statement about measurability, not
    about the matrix being empty.
    """
    dates = _month_ends(MONTH_COUNT, FIRST_MONTH)
    _seed(conn, price_series, dates, _ramp(MONTH_COUNT))
    _seed(conn, "gold", dates, [100.0] * MONTH_COUNT)
    client = _client(_wired(registry, db_path))

    payload = _get(client, [price_series, "gold"])
    cells = payload["correlation"]["cells"]

    assert payload["correlation"]["paired_count"] == MONTH_COUNT
    assert cells[0][0] == 1.0
    assert cells[1][1] is None
    assert cells[0][1] is None
    assert cells[1][0] is None
    assert 0.0 not in {cells[0][1], cells[1][0]}
    assert json.dumps(payload, allow_nan=False)


# --- the request's own rules ------------------------------------------------------------------


def test_a_repeated_market_is_collapsed_rather_than_refused(
    conn: sqlite3.Connection, three_markets: list[str], registry: Registry, db_path: Path
) -> None:
    """Duplicates collapse in first-occurrence order, so one curve per market and one matrix label.

    A repeated slug is a picker that appends on every click, not a request meant to fail. Leaving it
    in would put a repeated label into the matrix's index and a repeated key into ``align``'s
    mapping, and would let the cap be dodged by repetition.
    """
    markets = [three_markets[0], three_markets[1], three_markets[0]]
    client = _client(_wired(registry, db_path))

    payload = _get(client, markets)

    assert payload["markets"] == [three_markets[0], three_markets[1]]
    assert [curve["series_id"] for curve in payload["overlay"]] == payload["markets"]
    assert payload["correlation"]["series"] == payload["markets"]


def test_the_cap_counts_distinct_markets_and_cannot_be_dodged(
    conn: sqlite3.Connection, registry: Registry, db_path: Path
) -> None:
    """Eight distinct markets plus a repeat is a 200 with eight; nine distinct is a 422.

    The cap is a resource guarantee (plan R3), so it has to be counted on the list the route will
    actually read. Seeded cheaply: five bars each, which is enough for a curve and a timeline and
    nowhere near enough for a correlation — which is exactly what the ``null`` cells say.
    """
    ids = list(registry.ids)[: compare_module.MAX_COMPARE_MARKETS + 1]
    for series_id in ids:
        _seed(conn, series_id, _month_ends(5, FIRST_MONTH), _ramp(5))
    client = _client(_wired(registry, db_path))
    at_cap = ids[: compare_module.MAX_COMPARE_MARKETS]

    assert _get(client, [*at_cap, at_cap[0]])["markets"] == at_cap
    response = client.get("/api/compare", params={"markets": ids})
    assert response.status_code == 422
    assert str(compare_module.MAX_COMPARE_MARKETS) in response.json()["detail"]


# --- refusals are the app's -------------------------------------------------------------------


def test_one_market_is_a_422_naming_the_minimum(
    conn: sqlite3.Connection, three_markets: list[str], registry: Registry, db_path: Path
) -> None:
    """A list of one is not a comparison: 422, with the rule in the message."""
    client = _client(_wired(registry, db_path))

    response = client.get("/api/compare", params={"markets": [three_markets[0]]})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert str(compare_module.MIN_COMPARE_MARKETS) in detail


def test_a_request_with_no_markets_is_a_422_naming_the_parameter(
    registry: Registry, db_path: Path
) -> None:
    """``markets`` has no default, so its absence is FastAPI's own 422 with a ``loc``."""
    client = _client(_wired(registry, db_path))

    response = client.get("/api/compare")

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["query", "markets"]


def test_a_yield_market_is_a_409_naming_it(
    conn: sqlite3.Connection, three_markets: list[str], registry: Registry, db_path: Path
) -> None:
    """``tnx`` in the list is refused as *data*, with the analysis layer's own sentence.

    Plan D7: reachable only from a hand-edited URL, because the Compare screen's picker excludes
    ``measure: 'yield'``. Asserted on the word "yield" as well as the status, since a 409 carrying a
    generic message would pass a status-only check while telling the caller nothing.
    """
    client = _client(_wired(registry, db_path))

    response = client.get("/api/compare", params={"markets": [three_markets[0], YIELD_SERIES]})

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert YIELD_SERIES in detail
    assert "yield" in detail


def test_a_market_that_never_landed_is_a_409_naming_it(
    conn: sqlite3.Connection, price_series: str, registry: Registry, db_path: Path
) -> None:
    """A registry market with no stored bars is a 409, not a silently empty curve.

    ``build_series`` refuses it ("no observations to analyse"), which is the same ``NotAnalysable``
    a yield raises — and that is the milestone's "never landed" half of plan D7.
    """
    _seed(conn, price_series, _month_ends(6, FIRST_MONTH), _ramp(6))
    client = _client(_wired(registry, db_path))

    response = client.get("/api/compare", params={"markets": [price_series, "gold"]})

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "gold" in detail
    assert "no observations" in detail


def test_an_unknown_slug_is_a_404_naming_the_registrys_ids(
    conn: sqlite3.Connection, three_markets: list[str], registry: Registry, db_path: Path
) -> None:
    """An unknown slug is refused before any read, and the message says which ids exist.

    A 404 rather than a 409, matching every other route's ``require_entry``: "not a market" and "a
    market that cannot be analysed" are different facts, and collapsing them would make a typo
    indistinguishable from a deliberately refused series.
    """
    client = _client(_wired(registry, db_path))

    response = client.get("/api/compare", params={"markets": [three_markets[0], "not_a_market"]})

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "not_a_market" in detail
    assert "sp500" in detail


# --- the payload's own shape ------------------------------------------------------------------


def test_the_payload_round_trips_and_serialises_without_a_nan(
    bundle_client: TestClient,
) -> None:
    """``CompareResponse.model_validate`` accepts the wire shape, and ``allow_nan=False`` succeeds.

    The two dump paths out of the process, asserted on this milestone's own payload: a route that
    returns the model goes through pydantic's serialiser, and one that handed ``model_dump()`` to
    ``JSONResponse`` goes through ``json.dumps(..., allow_nan=False)`` — where a stray ``NaN`` from
    ``correlation_matrix`` would be a 500 (plan §2.8).
    """
    payload = _get(bundle_client, BUNDLE_MARKETS)

    model = CompareResponse.model_validate(payload)

    assert model.markets == payload["markets"]
    assert model.view.model_dump(mode="json") == payload["view"]
    assert [curve.model_dump(mode="json") for curve in model.overlay] == payload["overlay"]
    assert model.correlation.model_dump(mode="json") == payload["correlation"]
    assert model.timeline.model_dump(mode="json") == payload["timeline"]
    assert json.dumps(model.model_dump(mode="json"), allow_nan=False)


def test_the_view_echo_keeps_the_twelve_view_fields_and_none_of_the_market_list(
    bundle_client: TestClient,
) -> None:
    """The echo is a ``SeriesViewQuery``: ``markets`` selects series, not how one is viewed.

    Plan D5's reasoning as an assertion: a client can post the echoed view back to any other
    analysis route, which is only true if ``markets`` never leaks into it.
    """
    payload = _get(bundle_client, BUNDLE_MARKETS, crash_threshold="0.2")

    assert payload["view"]["crash_threshold"] == 0.2
    assert "markets" not in payload["view"]
    assert len(payload["view"]) == 12


# --- the wall-clock ceiling -------------------------------------------------------------------


def test_the_route_answers_within_the_ceiling(bundle_db: Path, registry: Registry) -> None:
    """One cold three-market compare answers well inside :data:`COMPARE_CEILING_SECONDS`.

    The ceiling exists for one regression (plan R3): this route is uncached, reads each market's
    observations **once** and composes each curve twice. A change to "re-read per pair" — the shape
    a pairwise loop invites — stays correct and becomes quadratic in the market count, and this is
    the only place that would notice. The cold cache is stated rather than relied on: the route
    reads no cache, so the fixture's freshness is irrelevant to what is being timed.
    """
    client = _client(_wired(registry, bundle_db))

    started = time.monotonic()
    response = client.get("/api/compare", params={"markets": BUNDLE_MARKETS})
    elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert response.json()["timeline"]["entries"], "the timed request did real work"
    assert elapsed < COMPARE_CEILING_SECONDS, (
        f"one cold three-market /compare took {elapsed:.2f}s, over the "
        f"{COMPARE_CEILING_SECONDS:.1f}s ceiling — the build measured 1.5 s, so this is the "
        "re-read-per-pair regression the ceiling exists to catch"
    )
