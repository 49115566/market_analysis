"""The peaks route: the analysis layer's all-time high and peak/trough table, over the wire.

One claim, stated the way ``test_api_series.py`` and ``test_api_rules.py`` state theirs: **the route
is the pipeline**, and the peak numbers are :mod:`app.analysis.peaks`' own. Every equality here is
against a real call to ``all_time_high`` or ``peak_trough_table`` over the same database — never a
hand-written expectation — because a payload that agrees decoratively today is what plan D1 forbids
and no other test would notice it drifting.

What each half pins:

* **The high is the analysis layer's.** For ``sp500`` under the default view the payload's
  ``all_time_high`` is compared field for field against ``all_time_high(...)`` computed in the test
  from ``store.read_observations`` — value, date, ``age_days`` and ``age_sessions``. Asserted by
  value rather than by position, so a route that reordered the fields would still be caught.
* **The table is ``peak_trough_table``'s.** Rows are matched **by ``window_end`` rather than by
  index**, the idiom ``test_api_rules.py`` uses for episodes, and the structural claims are folded
  in: ``high >= low`` per row, both dates inside their own window, and ``window_end`` strictly
  ascending.
* **The route goes through ``compose_curve``, and that is what makes the peak the chart's peak.**
  For a view matrix — rebase, smooth, a window, ``real``, ``usd`` on ``dax`` — the payload's high is
  the maximum of *that same view's* ``/series`` values, dated at that maximum. Plan R2's hazard is a
  divergent five-step order: it would produce a plausible peak, and only this cross-check makes it
  fail loudly. One case asserts a windowed view reports the **window's** high rather than the full
  history's, which pins ``peaks.py``'s clause 5 rather than leaving it implied.
* **Exact, hand-derived numbers on a synthetic series.** 36 month-ends from 2016-01 under the house
  ``_ramp``: the 2016 year-end row is dropped because its window reaches before the first
  observation, exactly two rows survive (2017 and 2018), and the high sits at position 18. This is
  the test that fails if someone later "helpfully" reports a partial first window.
* **A two-point series returns ``[]`` and still returns a high** — ``peaks.py``'s clause 3 seen
  through the wire: no partial maximum, ever, and no fabricated absence of a high either.
* **Refusals are the app's, not this route's.** ``tnx`` is a 409 carrying the analysis layer's
  sentence, an unknown slug a 404 naming the registry's ids.
* **The payload survives both dump paths.** ``PeaksResponse.model_validate`` round-trips and
  ``json.dumps(..., allow_nan=False)`` succeeds — the guarantee ``test_api_schemas.py`` asserts for
  the other payloads, local to the one this milestone adds.
* **A wall-clock ceiling**, measured during the build and quoted in the comment beside it. Its
  purpose is to catch a regression from ``peaks.py``'s monotonic-deque scan towards a per-row
  rescan, which would still be correct and would no longer be cheap.

The fast cases run on a **synthetic** monthly series seeded straight into the store, the shape
``test_api_series.py`` uses; the ones that need real history or real reference data — the
all-time-high comparison, ``real`` on ``sp500``, ``usd`` on ``dax``, the ceiling — use one
module-scoped ingest of the committed bundle (3.5 s), the same fixture M3 and M4 build.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.cli import run_analyze
from app.analysis.peaks import all_time_high, peak_trough_table
from app.api import peaks as peaks_module
from app.api.schemas import PeaksResponse, SeriesViewQuery
from app.db import connect, init_db
from app.ingest import store
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.main import create_app
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

MANIFEST_PATH = DEFAULT_REFERENCE_ROOT / "manifest.json"

# A fixed clock, so nothing in this module depends on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The one context series in the registry: ``measure: yield``, so price maths must refuse it.
YIELD_SERIES = "tnx"

# The synthetic series: 36 month-ends from 2016-01, the shape ``test_api_series.py`` and
# ``test_api_schemas.py`` seed. ``sp500`` is the conftest fixture's series, so the seeded row is the
# one the routes find.
FIRST_MONTH = dt.date(2016, 1, 1)
MONTH_COUNT = 36
# Where the house ramp turns: position 18 is the maximum, and positions 24 onwards are flat.
PEAK_POSITION = 18

# The wall-clock ceiling for one cold-cache ``/peaks`` on ``sp500``. Measured during the build at
# 0.42 s on this machine (the pipeline run dominates; the scan over 24 833 points is milliseconds),
# so 5 s is an order of magnitude above it — room for a loaded box, and still far below what a
# per-row rescan of the 24 833-point history would cost. Follows the house precedent
# ``test_api_rules.py`` sets: a measured value in the comment, a ceiling an order of magnitude
# above it rather than a tight bound that fails on a busy machine.
PEAKS_CEILING_SECONDS = 5.0

# The view matrix the "the peak is the chart's peak" cross-check drives. Each case applies a
# different part of the five-step order, and ``window`` is the one that also pins clause 5.
PEAK_VIEWS: dict[str, tuple[dict[str, str], str]] = {
    "default": ({}, "sp500"),
    "rebase": ({"rebase_at": "2020-01-02"}, "sp500"),
    "smooth": ({"smooth": "200"}, "sp500"),
    "real": ({"deflation": "real"}, "sp500"),
    "window": ({"start": "2010-01-01", "end": "2015-12-31"}, "sp500"),
    "usd": ({"currency": "usd"}, "dax"),
}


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


def _ramp(count: int) -> list[float]:
    """Return a rising, then falling, then flat path — the house shape, with one clear maximum."""
    values: list[float] = []
    for position in range(count):
        if position <= 18:
            values.append(100.0 * (1.01**position))
        elif position <= 24:
            values.append(100.0 * (1.01**18) * (1.0 - 0.4 * (position - 18) / 6))
        else:
            values.append(100.0 * (1.01**18) * 0.6)
    return values


@pytest.fixture
def seeded(conn: sqlite3.Connection, price_series: str) -> str:
    """Seed the synthetic month-end path onto the ``sp500`` fixture series and return its id."""
    rows = list(
        zip(
            _month_ends(MONTH_COUNT, FIRST_MONTH),
            _ramp(MONTH_COUNT),
            _ramp(MONTH_COUNT),
            strict=True,
        )
    )
    store.upsert_observations(conn, price_series, rows)
    return price_series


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
    path = tmp_path_factory.mktemp("peaks") / "market.db"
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
    """Build an app over ``db_path``, which is where the per-app cache and connection come from.

    A fresh app per call is also a fresh, **cold** analysis cache — which is what the wall-clock
    ceiling needs and what ``create_app``'s per-app cache guarantees.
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


# --- helpers --------------------------------------------------------------------------------


def _stored_curve(db_path: Path, series_id: str) -> pd.Series[float]:
    """Return the series' stored **price** closes, as the curve the default view composes.

    The default view applies no adjustment at all, so ``compose_curve``'s output *is* this series:
    ``build_series`` with ``basis="price"`` over the same observations. Building it here rather than
    over the wire is what makes the comparison an assertion about the analysis layer rather than
    about the route's own output.
    """
    connection = connect(db_path)
    try:
        observations = store.read_observations(connection, series_id)
    finally:
        connection.close()
    return pd.Series(
        [observation.close for observation in observations],
        index=pd.DatetimeIndex([observation.date for observation in observations], name="date"),
        dtype="float64",
    )


def _dates_and_values(payload: dict[str, Any]) -> tuple[list[str], list[float]]:
    """Return the two axes of a ``/series`` payload, refusing a null the peak scan cannot hold."""
    dates: list[str] = payload["dates"]
    values: list[float | None] = payload["values"]
    assert all(value is not None for value in values), "a series value was null"
    return dates, [value for value in values if value is not None]


# --- the high and the table are the analysis layer's ----------------------------------------


def test_the_all_time_high_is_the_analysis_layers(
    bundle_client: TestClient, bundle_db: Path
) -> None:
    """The payload's high equals ``all_time_high`` over the stored series, field for field.

    Plan §4.1's named assertion for this route: value, date and **both** ages, compared against a
    direct call rather than against four literals, so a change to the earliest-touch rule or to the
    "age to the last observation" rule fails here rather than in a screenshot.
    """
    response = bundle_client.get("/api/markets/sp500/peaks")

    assert response.status_code == 200
    payload = response.json()
    expected = all_time_high(_stored_curve(bundle_db, "sp500"))
    observed = payload["all_time_high"]

    assert observed["value"] == expected.value
    assert observed["date"] == expected.date.isoformat()
    assert observed["age_days"] == expected.age_days
    assert observed["age_sessions"] == expected.age_sessions
    # The two ages are measured to the last observation, not to today: the newest stored bar is the
    # baseline, so a series still at its high would report zeros.
    assert observed["age_days"] >= 0
    assert observed["age_sessions"] >= 0


def test_the_peak_trough_table_is_the_analysis_layers(
    bundle_client: TestClient, bundle_db: Path
) -> None:
    """Every row pairs with ``peak_trough_table``'s by ``window_end``, and the structure holds.

    Matched by date rather than by index so an ordering difference cannot pass as agreement — the
    idiom ``test_api_rules.py`` uses for episodes. The structural claims are folded in because they
    are what make a row usable: a zoom writes ``window_start``/``window_end`` into the URL, and a
    date outside them would zoom to a window the row does not describe.
    """
    response = bundle_client.get("/api/markets/sp500/peaks")

    assert response.status_code == 200
    payload = response.json()
    assert payload["window_years"] == peaks_module.PEAK_WINDOW_YEARS
    expected = peak_trough_table(
        _stored_curve(bundle_db, "sp500"), years=peaks_module.PEAK_WINDOW_YEARS
    )
    observed = {row["window_end"]: row for row in payload["peak_trough"]}

    assert observed, "the bundle's sp500 history has full one-year windows"
    assert set(observed) == {row.window_end.isoformat() for row in expected}
    for row in expected:
        matched = observed[row.window_end.isoformat()]
        assert matched["window_start"] == row.window_start.isoformat()
        assert matched["high"] == row.high
        assert matched["high_date"] == row.high_date.isoformat()
        assert matched["low"] == row.low
        assert matched["low_date"] == row.low_date.isoformat()


def test_every_row_is_internally_consistent_and_the_rows_ascend(
    bundle_client: TestClient,
) -> None:
    """``high >= low``, both dates inside their window, and ``window_end`` strictly ascending.

    ``PeaksResponse`` validates the date containment and the ordering at construction — over
    non-nullable dates, which is why those two are model validators. ``high >= low`` is deliberately
    *not* checked there (both values are the nullable alias, so the comparison would be conditional
    and would read as assurance it does not give), which is why it is asserted here, on a real
    payload where both values are present.
    """
    response = bundle_client.get("/api/markets/sp500/peaks")

    assert response.status_code == 200
    rows = response.json()["peak_trough"]
    assert rows

    previous = ""
    for row in rows:
        assert row["high"] is not None, "sp500 is fully covered, so no window is a NaN"
        assert row["low"] is not None
        assert row["high"] >= row["low"]
        assert row["window_start"] <= row["high_date"] <= row["window_end"]
        assert row["window_start"] <= row["low_date"] <= row["window_end"]
        assert row["window_start"] <= row["window_end"]
        assert row["window_end"] > previous
        previous = row["window_end"]


# --- the route is the composed curve --------------------------------------------------------


@pytest.mark.parametrize(("params", "series_id"), PEAK_VIEWS.values(), ids=PEAK_VIEWS.keys())
def test_the_high_is_the_maximum_of_the_views_own_curve(
    bundle_client: TestClient, params: dict[str, str], series_id: str
) -> None:
    """``all_time_high.value`` is the max of that view's ``/series`` values, dated at that max.

    Plan R2's mitigation, and the only assertion that makes a divergent five-step order fail
    loudly: a curve composed in a different order (windowed before rebasing, deflated before
    converting) is still a curve, so it produces a *plausible* peak. Comparing the two routes over
    the same view is what turns "plausible" into "the same numbers".

    ``first_occurrence`` rather than ``index(max(...))`` on a reversed list, because
    ``all_time_high`` reports the **earliest** observation that touched the maximum and a payload
    that dated a repeated high to its second touch would otherwise still pass.
    """
    series = bundle_client.get(f"/api/markets/{series_id}/series", params=params)
    peaks = bundle_client.get(f"/api/markets/{series_id}/peaks", params=params)

    assert series.status_code == 200
    assert peaks.status_code == 200
    dates, values = _dates_and_values(series.json())
    highest = max(values)
    assert peaks.json()["all_time_high"]["value"] == highest
    assert peaks.json()["all_time_high"]["date"] == dates[values.index(highest)]


def test_a_windowed_view_reports_the_windows_high_not_the_full_historys(
    bundle_client: TestClient,
) -> None:
    """A ``start``/``end`` view reports the high **of that window** — ``peaks.py`` clause 5.

    Stated as a difference rather than as an equality against an absolute number: the point is that
    the two payloads genuinely disagree, so a route that quietly scanned the stored series instead
    of the composed curve would report the full-history high for both and fail here. The window is
    chosen around a peak that is not the all-time one.
    """
    params = {"start": "2010-01-01", "end": "2015-12-31"}
    windowed = bundle_client.get("/api/markets/sp500/peaks", params=params)
    whole = bundle_client.get("/api/markets/sp500/peaks")

    assert windowed.status_code == 200
    assert whole.status_code == 200
    windowed_high = windowed.json()["all_time_high"]
    whole_high = whole.json()["all_time_high"]

    assert windowed_high["date"] >= params["start"]
    assert windowed_high["date"] <= params["end"]
    assert windowed_high["value"] != whole_high["value"], (
        "the window's high and the all-time high are different observations, so a route scanning "
        "the stored series instead of the composed curve would report the same one twice"
    )
    assert windowed_high["date"] != whole_high["date"]
    # And the window's ages are measured to the **window's** last observation, not the series':
    # ``peaks.py``'s clause 2 taken on the composed curve.
    window_span = (
        dt.date.fromisoformat(params["end"]) - dt.date.fromisoformat(windowed_high["date"])
    ).days
    assert windowed_high["age_days"] == window_span


def test_a_window_too_short_for_a_full_year_reports_no_rows(
    bundle_client: TestClient,
) -> None:
    """A view narrower than the window yields an **empty** table and still an honest high.

    The honest empty: ``peak_trough_table`` omits a window it cannot fully cover rather than
    reporting a partial maximum, so a six-month view has nothing to say about one-year highs. The
    high is still the window's, because that is a question a shorter series can answer.
    """
    params = {"start": "2015-01-01", "end": "2015-06-30"}
    response = bundle_client.get("/api/markets/sp500/peaks", params=params)

    assert response.status_code == 200
    payload = response.json()
    assert payload["peak_trough"] == []
    assert payload["all_time_high"]["value"] is not None
    assert params["start"] <= payload["all_time_high"]["date"] <= params["end"]


# --- exact numbers on the synthetic series --------------------------------------------------


def test_the_synthetic_table_drops_the_first_year_and_keeps_two_rows(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """36 month-ends yield exactly the 2017 and 2018 rows, with hand-derived bounds and dates.

    2016's year-end row is **omitted**, and that is the assertion this test exists for: its
    one-year window would open at 2015-12-31, before the first observation at 2016-01-31, so
    ``peak_trough_table`` refuses to report a partial maximum. A convenience change that reported
    the row anyway would still look reasonable and would be a fabricated one-year high.
    """
    client = _client(_wired(registry, db_path))
    response = client.get(f"/api/markets/{seeded}/peaks")

    assert response.status_code == 200
    rows = response.json()["peak_trough"]
    months = _month_ends(MONTH_COUNT, FIRST_MONTH)
    values = _ramp(MONTH_COUNT)

    assert [row["window_end"] for row in rows] == [
        months[23].isoformat(),
        months[35].isoformat(),
    ]
    # 2017: the window opens on 2016's last bar, its high is position 18 and its low is its own end.
    assert rows[0]["window_start"] == months[11].isoformat()
    assert rows[0]["high"] == values[PEAK_POSITION]
    assert rows[0]["high_date"] == months[PEAK_POSITION].isoformat()
    assert rows[0]["low"] == values[23]
    assert rows[0]["low_date"] == months[23].isoformat()
    # 2018: the window opens on 2017's last bar, and the flat tail holds the low from January on.
    assert rows[1]["window_start"] == months[23].isoformat()
    assert rows[1]["high"] == values[23]
    assert rows[1]["high_date"] == months[23].isoformat()
    assert rows[1]["low"] == values[24]
    assert rows[1]["low_date"] == months[24].isoformat()


def test_the_synthetic_high_is_the_peak_position_with_its_own_ages(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """The high is position 18's value, dated at 2017-07-31, aged in days and in observations.

    ``age_sessions`` is ``len(values) - 1 - position`` — 17 rows after the high — and ``age_days``
    is the calendar distance from the high to the last observation, which is 518 days for these
    fixed month-ends. Both are literals rather than computed from the payload, because computing
    them from the payload would only prove the payload agrees with itself.
    """
    client = _client(_wired(registry, db_path))
    response = client.get(f"/api/markets/{seeded}/peaks")

    assert response.status_code == 200
    high = response.json()["all_time_high"]
    months = _month_ends(MONTH_COUNT, FIRST_MONTH)

    assert high["value"] == 100.0 * (1.01**PEAK_POSITION)
    assert high["date"] == months[PEAK_POSITION].isoformat() == "2017-07-31"
    assert high["age_sessions"] == MONTH_COUNT - 1 - PEAK_POSITION
    assert high["age_days"] == (months[-1] - months[PEAK_POSITION]).days == 518


def test_a_two_point_series_has_a_high_and_no_rows(
    conn: sqlite3.Connection, price_series: str, registry: Registry, db_path: Path
) -> None:
    """Two observations: a real high, and ``[]`` rather than a partial one-year window.

    ``peaks.py``'s clause 3 through the wire. The high is a question two points can answer; a
    one-year table is not, and the answer is an empty list — never ``null``, never a row that
    silently reports the whole series as if it were a window.
    """
    rows = [(dt.date(2016, 1, 31), 100.0, 100.0), (dt.date(2016, 2, 29), 120.0, 120.0)]
    store.upsert_observations(conn, price_series, rows)
    client = _client(_wired(registry, db_path))

    response = client.get(f"/api/markets/{price_series}/peaks")

    assert response.status_code == 200
    payload = response.json()
    assert payload["peak_trough"] == []
    assert payload["all_time_high"] == {
        "value": 120.0,
        "date": "2016-02-29",
        "age_days": 0,
        "age_sessions": 0,
    }


# --- refusals, and what the payload survives ------------------------------------------------


def test_the_yield_series_is_a_409_naming_the_reason(bundle_client: TestClient) -> None:
    """``tnx`` is refused as *data*, with the analysis layer's own sentence.

    Asserted on the word "yield" as well as on the status, because a 409 carrying a generic message
    would pass a status-only check while telling a caller nothing.
    """
    response = bundle_client.get(f"/api/markets/{YIELD_SERIES}/peaks")

    assert response.status_code == 409
    assert "yield" in response.json()["detail"]
    assert response.status_code != 422


def test_an_unknown_slug_is_a_404_naming_the_registrys_ids(
    bundle_client: TestClient,
) -> None:
    """An unknown slug is refused before the pipeline runs, and the message says which ids exist."""
    response = bundle_client.get("/api/markets/not_a_market/peaks")

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "not_a_market" in detail
    assert "sp500" in detail


def test_the_payload_round_trips_and_serialises_without_a_nan(
    bundle_client: TestClient,
) -> None:
    """``PeaksResponse.model_validate`` accepts the wire shape, and ``allow_nan=False`` succeeds.

    The two dump paths out of the process, asserted on this milestone's own payload: a route that
    returned the model goes through pydantic's serialiser, and one that handed ``model_dump()`` to
    ``JSONResponse`` goes through ``json.dumps(..., allow_nan=False)`` — where a stray ``NaN`` would
    be a 500 (plan §2.8).
    """
    payload = bundle_client.get("/api/markets/sp500/peaks").json()

    model = PeaksResponse.model_validate(payload)

    assert model.window_years == peaks_module.PEAK_WINDOW_YEARS == payload["window_years"]
    assert model.all_time_high.model_dump(mode="json") == payload["all_time_high"]
    assert [row.model_dump(mode="json") for row in model.peak_trough] == payload["peak_trough"]
    assert json.dumps(model.model_dump(mode="json"), allow_nan=False)


# --- the wall-clock ceiling -----------------------------------------------------------------


def test_the_route_answers_within_the_ceiling(bundle_db: Path, registry: Registry) -> None:
    """One cold-cache ``/peaks`` on ``sp500`` answers well inside :data:`PEAKS_CEILING_SECONDS`.

    The ceiling exists for one regression: ``peaks.py`` computes both extremes with a monotonic
    deque over non-decreasing window starts, which is O(n) for the whole series. A per-row rescan
    would be just as *correct* and would cost O(n · window width) — the kind of change a "simpler"
    rewrite makes, and the kind this module is the only place to catch.

    A fresh app is a fresh cache (``create_app`` builds one per app), so "cold" is a property of the
    fixture rather than of test ordering.
    """
    client = _client(_wired(registry, bundle_db))

    started = time.monotonic()
    response = client.get("/api/markets/sp500/peaks")
    elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert response.json()["peak_trough"], "the timed request scanned a real table"
    assert elapsed < PEAKS_CEILING_SECONDS, (
        f"one cold-cache /peaks took {elapsed:.2f}s, over the {PEAKS_CEILING_SECONDS:.1f}s "
        "ceiling — the build measured 0.42 s, so this is the per-row-rescan regression the "
        "ceiling exists to catch"
    )


def test_the_default_view_agrees_with_the_pipeline_it_serialises(
    bundle_db: Path, registry: Registry
) -> None:
    """The default view's high is ``run_analyze``'s own series handed to ``all_time_high``.

    A direct statement of plan D1 for this route, independent of the wire: the pipeline's adjusted
    values under ``SeriesViewQuery()``'s defaults are the series the analysis layer's functions see,
    so the payload cannot have been computed from a differently-adjusted one. The default view
    applies no adjustment at all, which is what makes ``_stored_curve`` that same series — and it is
    why the comparison is a fact rather than a coincidence.
    """
    query = SeriesViewQuery.model_validate({})
    connection = connect(bundle_db)
    try:
        result = run_analyze(registry, connection, series_id="sp500", view=query.to_view())
    finally:
        connection.close()
    curve = _stored_curve(bundle_db, "sp500")

    assert result.payload.first_date == curve.index[0].date()
    assert result.payload.first_level == curve.iloc[0]
    # ``all_time_high_age`` is the same ``age_days`` this route reports, computed by the pipeline's
    # own statistic from the very series composed above — no second reading of the rule.
    assert result.payload.statistics["all_time_high_age"] == all_time_high(curve).age_days
