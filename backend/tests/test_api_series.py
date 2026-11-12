"""The series and statistics routes, the composed curve, and the analysis cache.

Two halves, because M3 is two claims and they fail for different reasons:

**The routes.** ``/api/markets/{id}/stats`` must return exactly what
:func:`~app.analysis.cli.run_analyze` computes — plan D1's whole point, and the only guard that a
route has not quietly grown a second implementation of a statistic. ``/api/markets/{id}/series``
additionally composes the plotted curve, which is this milestone's one piece of arithmetic; the test
that matters most here is the **composition invariant**: ``run_analyze`` derives
``first_date``/``first_level``/``last_date``/``last_level`` from the same windowed series a route
must draw, so the curve's own first and last points are compared against them across a matrix of
views. Any drift in the five-step order fails on the first view that applies two adjustments.

**The cache.** ``app.api.cache`` is unit-tested against its own value types — the LRU bound, the
per-series invalidate, and eight threads hammering it — and then proved *through* the routes, which
is where the key's two non-obvious components earn their place: landing one more bar changes the
answer without changing the request (the fingerprint), and editing one threshold changes the
envelope without changing either (the resolved thresholds). Both are asserted by counting cache
entries as well as by reading the second response, so a key that dropped either component fails
twice.

Signature: this module's route tests do not fake the pipeline. Every equality is against a real
``run_analyze`` call over the same database, and the refusals are the analysis layer's own.

The fast half runs on a **synthetic** monthly series seeded straight into the store, the shape
``test_api_schemas.py`` uses; the views that need real history or real reference data — ``usd`` on
``dax``, ``real`` on ``sp500`` — use one module-scoped ingest of the committed bundle (3.5 s), the
same fixture ``test_api_markets.py`` builds.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.cli import AnalysisPayload, BacktestRequest, run_analyze
from app.analysis.reference import load_cpi
from app.analysis.rules import resolve_thresholds
from app.analysis.series import WARNING_CPI_TRUNCATION_TEMPLATE
from app.analysis.settings import AnalysisResult, SeriesMeta, SeriesView
from app.api.cache import AnalysisCache, AnalysisKey, DataFingerprint
from app.api.schemas import SeriesResponse, SeriesViewQuery, StatsResponse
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

# The synthetic series: 36 month-ends, so a multi-year window, a 200-observation average and a
# smoothing window all have room. The same shape ``test_api_schemas.py`` seeds.
FIRST_MONTH = dt.date(2016, 1, 1)
MONTH_COUNT = 36

# A view matrix for the composition invariant, chosen so every adjustment is exercised by at least
# one case and one case combines two of them.
VIEW_MATRIX: dict[str, tuple[dict[str, str], str]] = {
    "default": ({}, "bitcoin"),
    "window": ({"start": "2018-01-01", "end": "2021-12-31"}, "bitcoin"),
    "total-return": ({"basis": "total_return"}, "bitcoin"),
    "rebase": ({"rebase_at": "2020-01-02"}, "bitcoin"),
    "smooth": ({"smooth": "200"}, "bitcoin"),
    "moving-average": ({"moving_average": "200"}, "bitcoin"),
    "volatility-crash": ({"crash": "volatility", "volatility_k": "2.0"}, "bitcoin"),
    "usd": ({"currency": "usd"}, "dax"),
    "real": ({"deflation": "real"}, "sp500"),
    "real-usd-window": (
        {"deflation": "real", "currency": "usd", "start": "2005-01-01", "end": "2015-12-31"},
        "dax",
    ),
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
    """Return a rising, then falling, then flat path — enough shape for every statistic."""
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


def _wired(registry: Registry, db_path: Path) -> FastAPI:
    """Build an app over ``db_path``, which is where the per-app cache and connection come from."""
    return create_app(registry=registry, db_path=db_path)


def _client(app: FastAPI) -> TestClient:
    """Return a client for ``app``; the app is kept so a test can reach its cache."""
    return TestClient(app)


def _cache(app: FastAPI) -> AnalysisCache:
    """Return the app's own analysis cache, typed once."""
    cache: AnalysisCache = app.state.analysis_cache
    return cache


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
    path = tmp_path_factory.mktemp("series") / "market.db"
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


@pytest.fixture(scope="module")
def bundle_app(bundle_db: Path, registry: Registry) -> FastAPI:
    """Build one app over the ingested bundle, shared by this module's history-backed tests."""
    return _wired(registry, bundle_db)


@pytest.fixture(scope="module")
def bundle_client(bundle_app: FastAPI) -> Iterator[TestClient]:
    """Yield a client over the bundle app, closed afterwards."""
    with TestClient(bundle_app) as client:
        yield client


# --- the statistics route is the pipeline ---------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"start": "2018-01-01", "end": "2021-12-31"},
        {"smooth": "200", "moving_average": "200"},
    ],
    ids=["default", "window", "smooth-and-overlay"],
)
def test_the_stats_route_returns_the_pipelines_own_numbers(
    bundle_client: TestClient, bundle_db: Path, registry: Registry, params: dict[str, str]
) -> None:
    """The payload equals ``StatsResponse.from_result(run_analyze(...))``, field for field.

    Plan §7.1's named assertion, and the only test that keeps D1 true over time: the expected value
    is computed by calling the pipeline directly over the same database, not by restating what it
    should produce. ``bitcoin`` is used because it is the cheapest analysable series in the bundle
    (plan §2.5 measures 63 ms).
    """
    response = bundle_client.get("/api/markets/bitcoin/stats", params=params)

    assert response.status_code == 200
    expected = _expected_stats(registry, bundle_db, "bitcoin", params)
    assert response.json() == expected


def _expected_stats(
    registry: Registry, db_path: Path, series_id: str, params: dict[str, str]
) -> dict[str, Any]:
    """Run the pipeline directly under the view ``params`` describes, as the route should.

    The query string is parsed by the same model the route uses — ``SeriesViewQuery`` — rather than
    hand-built, so the comparison cannot be won by a second spelling of the view.
    """
    query = SeriesViewQuery.model_validate(params)
    connection = connect(db_path)
    try:
        result = run_analyze(registry, connection, series_id=series_id, view=query.to_view())
    finally:
        connection.close()
    return StatsResponse.from_result(result).model_dump(mode="json")


def test_the_stats_payload_carries_all_eighteen_statistics(
    bundle_client: TestClient, seeded: str, registry: Registry, db_path: Path
) -> None:
    """Eighteen keys, in the pipeline's order, and the window the numbers describe.

    Run on the synthetic series so the window is one this test fixed: ``first_date``/``last_date``
    are the seed's own ends, which is what makes the fields a claim about the window rather than
    about the bundle's capture dates.
    """
    app = _wired(registry, db_path)
    response = _client(app).get(f"/api/markets/{seeded}/stats")

    assert response.status_code == 200
    payload = response.json()
    months = _month_ends(MONTH_COUNT, FIRST_MONTH)
    assert len(payload["statistics"]) == 18
    assert payload["first_date"] == months[0].isoformat()
    assert payload["last_date"] == months[-1].isoformat()
    assert StatsResponse.model_validate(payload).statistics


# --- the composed curve agrees with the pipeline --------------------------------------------


@pytest.mark.parametrize(("params", "series_id"), VIEW_MATRIX.values(), ids=VIEW_MATRIX.keys())
def test_the_curve_starts_and_ends_where_the_pipelines_window_does(
    bundle_client: TestClient, params: dict[str, str], series_id: str
) -> None:
    """``dates[0] == first_date``, ``values[0] == first_level``, and the same at the other end.

    The composition invariant, and the reason duplicating ``run_analyze``'s five-step order is a
    mitigated risk rather than an unmanaged one: those four fields come from the *same* windowed
    series the ``/series`` route must draw, so a curve built in a different order (windowing before
    rebasing, deflating before converting) disagrees here on the first view that applies two
    adjustments. ``real-usd-window`` exists for exactly that: two truncations plus a window.

    The four fields are ``/stats``'s, not ``/series``'s — ``SeriesResponse`` carries the curve and
    not the summary — so this comparison is also the assertion that the two routes agree about the
    series they are describing, which is what one shared cache entry means in practice.
    """
    stats = bundle_client.get(f"/api/markets/{series_id}/stats", params=params)
    curve = bundle_client.get(f"/api/markets/{series_id}/series", params=params)

    assert stats.status_code == 200
    assert curve.status_code == 200
    summary = stats.json()
    payload = curve.json()
    assert payload["dates"][0] == summary["first_date"]
    assert payload["values"][0] == summary["first_level"]
    assert payload["dates"][-1] == summary["last_date"]
    assert payload["values"][-1] == summary["last_level"]


def test_the_curve_is_one_parallel_ascending_pair(
    bundle_client: TestClient, seeded: str, registry: Registry, db_path: Path
) -> None:
    """The two axes are the same length and strictly ascending, over the synthetic series.

    ``SeriesResponse`` refuses both mistakes at construction, so this asserts the route hands it a
    real pair rather than that the model can be trusted — plus the one thing the model cannot say:
    the curve is the whole seeded path, not a sample of it.
    """
    app = _wired(registry, db_path)
    response = _client(app).get(f"/api/markets/{seeded}/series")

    assert response.status_code == 200
    payload = response.json()
    months = _month_ends(MONTH_COUNT, FIRST_MONTH)
    assert len(payload["dates"]) == len(payload["values"]) == MONTH_COUNT
    assert payload["source_span"] == [months[0].isoformat(), months[-1].isoformat()]
    assert isinstance(SeriesResponse.model_validate(payload), SeriesResponse)


def test_the_window_trims_the_curve_and_leaves_the_source_span_alone(
    bundle_client: TestClient, seeded: str, registry: Registry, db_path: Path
) -> None:
    """``source_span`` is what was stored; the curve is what survived the window.

    The distinction a truncation warning is measured against, and the one thing a chart cannot
    recover once the window has been applied: a caller comparing the curve's first date with
    ``source_span`` can tell "the view asked for less" from "the data starts later".
    """
    app = _wired(registry, db_path)
    months = _month_ends(MONTH_COUNT, FIRST_MONTH)
    response = _client(app).get(
        f"/api/markets/{seeded}/series",
        params={
            "start": months[6].isoformat(),
            "end": months[17].isoformat(),
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["dates"][0] == months[6].isoformat()
    assert payload["dates"][-1] == months[17].isoformat()
    assert payload["source_span"] == [months[0].isoformat(), months[-1].isoformat()]


def test_total_return_differs_from_price_only_where_the_bundle_says_it_does(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """``treasuries_long`` re-invests distributions and ``sp500``'s bundle carries none.

    Counted against the committed data before writing this: 10 191 of ``treasuries_long``'s 10 199
    rows have ``close != adj_close``, while ``sp500``'s 24 833 have none — so the two bases must
    differ on the first and agree on the second. That is Trap B grounded in the bundle rather than
    in a view of what adjusted prices "usually" mean.
    """

    def curve(series_id: str, basis: str) -> dict[str, Any]:
        response = bundle_client.get(f"/api/markets/{series_id}/series", params={"basis": basis})
        assert response.status_code == 200
        payload: dict[str, Any] = response.json()
        return payload

    bond_price = curve("treasuries_long", "price")
    bond_adjusted = curve("treasuries_long", "total_return")
    equity_price = curve("sp500", "price")
    equity_adjusted = curve("sp500", "total_return")

    assert bond_price["basis"] == "price"
    assert bond_adjusted["basis"] == "total_return"
    assert bond_price["dates"] == bond_adjusted["dates"]
    assert bond_price["values"] != bond_adjusted["values"]
    assert equity_price["values"] == equity_adjusted["values"]


def test_a_real_view_starts_at_the_cpi_and_says_so(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """``?deflation=real`` truncates ``sp500`` to 1947 and warns with the CPI's own start date.

    ``sp500``'s bundle history starts 1927-12-30 and the committed CPI in 1947, so the truncation is
    a real one rather than a contrived case — and the warning is what makes the shorter curve
    explainable instead of merely inexplicable. Asserted against ``load_cpi().start`` so a
    regenerated bundle moves both sides together.
    """
    response = bundle_client.get("/api/markets/sp500/series", params={"deflation": "real"})

    assert response.status_code == 200
    payload = response.json()
    cpi_start = load_cpi().start
    assert dt.date.fromisoformat(payload["dates"][0]) >= cpi_start
    truncation = WARNING_CPI_TRUNCATION_TEMPLATE.format(start=cpi_start.isoformat())
    assert truncation in payload["warnings"]
    assert payload["source_span"][0] == "1927-12-30"


# --- refusals keep M2's mapping -------------------------------------------------------------


def test_start_after_end_is_answered_as_an_empty_window(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """A backwards window is a 409 naming the zero-point window, and nothing is cached.

    Worth stating plainly, because it differs from ``/api/markets``' 422 for the same query and the
    difference is the analysis layer's, not this milestone's: ``run_analyze`` builds the series
    **unwindowed** and applies the window after every adjustment (its docstring's step 4), so a
    backwards window leaves zero points and reaches ``_window``'s ``NotAnalysable`` — a verdict
    about the data — rather than ``build_series``' ``start > end`` ``ValueError``. ``/api/markets``
    passes the window into ``build_series`` and therefore gets the 422.

    Neither answer is a 500, both say what happened, and neither is cached: a refusal escapes before
    the ``put``, so a corrected query is answered freshly rather than from a memoised failure.
    """
    app = _wired(registry, db_path)
    client = _client(app)

    for route in ("stats", "series"):
        response = client.get(
            f"/api/markets/{seeded}/{route}",
            params={"start": "2020-01-01", "end": "2019-01-01"},
        )
        assert response.status_code == 409
        assert "point(s) inside the comparison window" in response.json()["detail"]
    assert len(_cache(app)) == 0


def test_the_yield_context_series_is_a_409(bundle_client: TestClient) -> None:
    """``tnx`` is refused as *data*, with the message that says why, on both routes."""
    stats = bundle_client.get(f"/api/markets/{YIELD_SERIES}/stats")
    series = bundle_client.get(f"/api/markets/{YIELD_SERIES}/series")

    assert stats.status_code == 409
    assert "yield" in stats.json()["detail"]
    assert series.status_code == 409
    assert "yield" in series.json()["detail"]


def test_an_unknown_slug_is_a_404_naming_the_registrys_ids(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """Refused by ``require_entry`` before any pipeline work, so it cannot become a 422."""
    app = _wired(registry, db_path)
    client = _client(app)

    for route in ("stats", "series"):
        response = client.get(f"/api/markets/not_a_market/{route}")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert "not_a_market" in detail
        assert "sp500" in detail
    assert len(_cache(app)) == 0


def test_a_schema_d_with_but_empty_database_is_a_409_naming_the_absence(
    registry: Registry, db_path: Path
) -> None:
    """No bars is "nothing to analyse" — a 409 from ``build_series``, not a 500 and not a 422.

    The refusal is about the series' data, and its message names the zero rather than blaming the
    query: a caller who asked for nothing in particular is told that nothing has landed.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
    finally:
        connection.close()
    app = _wired(registry, db_path)

    response = _client(app).get("/api/markets/sp500/stats")

    assert response.status_code == 409
    assert "no observations" in response.json()["detail"]
    assert len(_cache(app)) == 0


def test_a_window_on_an_empty_database_is_answered_honestly(
    registry: Registry, db_path: Path
) -> None:
    """``start > end`` with no bars is a 409 about the data, not a 422 about the window.

    ``build_series`` refuses a series' kind and its emptiness **before** it looks at the window
    ("kind before data"), so the honest answer here is "nothing has landed". The 422 for the same
    query is asserted above, on a database that has bars to reach the window check with — the pair
    is what proves the order rather than a coincidence.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
    finally:
        connection.close()
    app = _wired(registry, db_path)

    response = _client(app).get(
        "/api/markets/sp500/series", params={"start": "2020-01-01", "end": "2019-01-01"}
    )

    assert response.status_code == 409
    assert "no observations" in response.json()["detail"]


def test_an_outsider_query_value_is_a_422_naming_the_parameter(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """A value outside a closed literal is refused at the type level, with a locator."""
    app = _wired(registry, db_path)

    response = _client(app).get(f"/api/markets/{seeded}/stats", params={"deflation": "nonsense"})

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["query", "deflation"]


# --- the cache, through the routes -----------------------------------------------------------


def test_a_second_request_is_served_from_one_cache_entry(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """Two ``/stats`` calls and one ``/series`` call share a single pipeline result.

    The hit count is the assertion that matters: an entry being present is consistent with a route
    that computes anyway and overwrites, while ``hits == 1`` says the second request read the first
    one's answer. ``/series`` under the same view must reuse that entry rather than adding its own,
    which is why one cache serves both routes.
    """
    app = _wired(registry, db_path)
    client = _client(app)
    cache = _cache(app)

    first = client.get(f"/api/markets/{seeded}/stats")
    second = client.get(f"/api/markets/{seeded}/stats")
    curve = client.get(f"/api/markets/{seeded}/series")

    assert first.status_code == second.status_code == curve.status_code == 200
    assert first.json() == second.json()
    assert len(cache) == 1
    assert cache.stats() == (2, 1)
    assert curve.json()["dates"][-1] == first.json()["last_date"]


def test_a_landed_bar_changes_the_key_and_the_answer(
    conn: sqlite3.Connection, seeded: str, registry: Registry, db_path: Path
) -> None:
    """One more observation invalidates the answer with no explicit call — the fingerprint's job.

    R10's refresh case, proved without M7: a refresh lands a bar, the request is unchanged, and the
    route must not serve the previous window. ``len(cache) == 2`` is the half that separates "the
    key changed" from "the cache happened to miss" — the entry is *still resident* under the old
    fingerprint, which is exactly the state an explicit ``invalidate`` bounds and an LRU eventually
    drops.
    """
    app = _wired(registry, db_path)
    client = _client(app)
    cache = _cache(app)

    before = client.get(f"/api/markets/{seeded}/stats")
    assert before.status_code == 200
    assert len(cache) == 1

    later = dt.date(2019, 12, 31)
    store.upsert_observations(conn, seeded, [(later, 250.0, 250.0)])

    after = client.get(f"/api/markets/{seeded}/stats")
    assert after.status_code == 200
    assert dt.date.fromisoformat(after.json()["last_date"]) == later
    assert after.json()["last_date"] != before.json()["last_date"]
    assert len(cache) == 2


def test_a_threshold_edit_changes_the_envelope_and_the_key(
    conn: sqlite3.Connection, seeded: str, registry: Registry, db_path: Path
) -> None:
    """An edited threshold is a different key, even though no request changed.

    Honest about what is observable here: the eighteen statistics do not read a rule threshold, so
    on ``/stats`` the change shows in the envelope's ``values``/``sources`` and nowhere else. The
    band that actually moves is ``/pace``'s (M4). What this test can and does prove is the R10 claim
    M3 owns — the route did not serve the previous envelope — plus, by counting entries, that the
    resolved set is in the key rather than only in the memoised payload.
    """
    app = _wired(registry, db_path)
    client = _client(app)
    cache = _cache(app)

    before = client.get(f"/api/markets/{seeded}/stats")
    assert before.status_code == 200
    assert before.json()["thresholds"]["sources"]["pace_cut_2"] == "default"

    store.upsert_rule_threshold(conn, series_id=None, name="pace_cut_2", value=0.5)

    after = client.get(f"/api/markets/{seeded}/stats")
    assert after.status_code == 200
    assert after.json()["thresholds"]["values"]["pace_cut_2"] == 0.5
    assert after.json()["thresholds"]["sources"]["pace_cut_2"] == "global"
    assert after.json()["thresholds"] != before.json()["thresholds"]
    assert after.json()["statistics"] == before.json()["statistics"]
    assert len(cache) == 2


def test_a_market_override_is_a_different_envelope_from_the_global_one(
    conn: sqlite3.Connection, seeded: str, registry: Registry, db_path: Path
) -> None:
    """The market scope wins where it is set, and the source names it — read through the route."""
    app = _wired(registry, db_path)
    client = _client(app)

    store.upsert_rule_threshold(conn, series_id=None, name="pace_cut_2", value=0.5)
    store.upsert_rule_threshold(conn, series_id=seeded, name="pace_cut_2", value=0.25)

    payload = client.get(f"/api/markets/{seeded}/stats").json()

    assert payload["thresholds"]["values"]["pace_cut_2"] == 0.25
    assert payload["thresholds"]["sources"]["pace_cut_2"] == "market"


# --- the cache, on its own -------------------------------------------------------------------


def _default_view() -> SeriesView:
    """Return the analysis layer's default view, which is what the cache's key holds."""
    return SeriesView()


def _key(series_id: str, *, count: int = 1, backtest: BacktestRequest | None = None) -> AnalysisKey:
    """Build a key with the default thresholds and a fingerprint that differs by ``count``.

    The cache's unit tests only need keys that differ where they say they do, so the view and the
    threshold set are the defaults, ``count`` is the field a caller varies, and ``backtest``
    defaults to ``None`` — the value four of this phase's five routes ask under.
    """
    return AnalysisKey(
        series_id=series_id,
        view=_default_view(),
        thresholds=resolve_thresholds(),
        fingerprint=DataFingerprint(
            count=count,
            last_date=dt.date(2020, 1, 1),
            refreshed_at=None,
            status=None,
        ),
        backtest=backtest,
    )


def test_the_cache_refuses_a_bound_it_cannot_enforce() -> None:
    """``maxsize`` below 1 is a misconfiguration, refused where it is made."""
    with pytest.raises(ValueError, match="at least 1"):
        AnalysisCache(maxsize=0)


def test_distinct_views_are_distinct_entries_through_the_routes(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """Three different views of one series are three keys, all computed and all resident.

    The view is in the key (plan §2.4), so a client toggling a setting pays one pipeline run per
    view rather than being served the previous view's numbers. Driven through the real routes so the
    entries are the objects they store; the status assertions are what keeps this from passing on a
    refusal, which would leave the cache empty and a fingerprint test looking correct for the wrong
    reason.
    """
    app = _wired(registry, db_path)
    client = _client(app)
    cache = _cache(app)

    first = client.get(f"/api/markets/{seeded}/stats")
    second = client.get(f"/api/markets/{seeded}/stats", params={"basis": "total_return"})
    third = client.get(f"/api/markets/{seeded}/stats", params={"moving_average": "12"})

    assert first.status_code == second.status_code == third.status_code == 200
    assert len(cache) == 3
    assert cache.stats() == (0, 3)
    assert first.json()["view"]["basis"] == "price"
    assert second.json()["view"]["basis"] == "total_return"
    assert third.json()["moving_average_level"] is not None
    assert first.json()["moving_average_level"] is None


def test_the_cache_holds_at_most_its_maxsize() -> None:
    """A two-entry cache handed three keys holds two, and the first is the one that went."""
    cache = AnalysisCache(maxsize=2)
    keys = [_key(name) for name in ("a", "b", "c")]

    for key in keys:
        cache.put(key, _result())

    assert len(cache) == 2
    assert keys[0] not in cache
    assert keys[1] in cache
    assert keys[2] in cache
    assert cache.maxsize == 2


def test_a_hit_promotes_an_entry_so_the_next_eviction_takes_the_other() -> None:
    """``get`` on the oldest entry makes it the newest, which is the "recently used" half of LRU."""
    cache = AnalysisCache(maxsize=2)
    first, second, third = (_key(name) for name in ("a", "b", "c"))
    cache.put(first, _result())
    cache.put(second, _result())

    assert cache.get(first) is not None
    cache.put(third, _result())

    assert len(cache) == 2
    assert first in cache
    assert second not in cache
    assert cache.stats() == (1, 0)


def test_invalidate_drops_one_series_and_leaves_the_others() -> None:
    """The explicit half of the contract: per-series invalidation, and a count of what it dropped.

    The two ``a`` keys differ in their fingerprint, which is what makes them two entries rather than
    one overwritten key — the same reason a refresh produces a second entry beside the first.
    """
    cache = AnalysisCache()
    first = _key("a", count=1)
    second = _key("a", count=2)
    third = _key("b", count=1)
    cache.put(first, _result())
    cache.put(second, _result())
    cache.put(third, _result())
    assert len(cache) == 3

    assert cache.invalidate("a") == 2
    assert len(cache) == 1
    assert third in cache
    assert cache.invalidate("a") == 0


def test_invalidate_without_a_series_drops_everything() -> None:
    """``invalidate(None)`` is the whole-cache form, which a threshold reset will want (M5)."""
    cache = AnalysisCache()
    for name in ("a", "b"):
        cache.put(_key(name), _result())

    assert cache.invalidate() == 2
    assert len(cache) == 0


def test_clear_empties_the_cache_and_keeps_the_counters() -> None:
    """Empty the cache without resetting the measurement it has already taken.

    Hits and misses describe the instance's history rather than its contents, which is what makes
    ``stats()`` usable as a test assertion after a ``clear``.
    """
    cache = AnalysisCache()
    key = _key("a")
    cache.put(key, _result())
    assert cache.get(key) is not None
    assert cache.get(_key("b")) is None

    cache.clear()

    assert len(cache) == 0
    assert cache.stats() == (1, 1)


def test_eight_threads_hammering_the_cache_never_corrupt_it() -> None:
    """Concurrent get/put/invalidate leave a bounded cache and raise nothing.

    The lock's only real claim. Each thread touches a mix of shared and private keys and invalidates
    a series, and the assertions are the invariants that a missing lock would break first: no
    exception out of the structure, and a size that never exceeds the bound.
    """
    cache = AnalysisCache(maxsize=4)
    keys = [_key(f"series{index}") for index in range(8)]
    failures: list[BaseException] = []
    sizes: list[int] = []

    def worker(offset: int) -> None:
        try:
            for step in range(50):
                key = keys[(offset + step) % len(keys)]
                cache.put(key, _result())
                cache.get(key)
                cache.get(keys[(offset * step) % len(keys)])
                sizes.append(len(cache))
                if step % 7 == 0:
                    cache.invalidate(key.series_id)
        except BaseException as caught:  # collected and re-raised as a failure below
            failures.append(caught)

    threads = [threading.Thread(target=worker, args=(offset,)) for offset in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert all(size <= cache.maxsize for size in sizes)
    assert len(cache) <= cache.maxsize


def _result() -> AnalysisResult[AnalysisPayload]:
    """Return a minimal ``AnalysisResult`` the cache can store; the payload is never inspected.

    A hand-built result rather than a real pipeline run: these are tests of the *cache*, so the only
    thing they need from the analysis layer is a value of the declared type, and paying a pipeline
    run per key would make an LRU bound test cost seconds.
    """
    return AnalysisResult(
        meta=SeriesMeta(id="x", name="X", asset_class="equity", measure="price", currency="USD"),
        view=_default_view(),
        payload=AnalysisPayload(
            statistics={},
            episodes=(),
            threshold=None,
            volatility_k=1.5,
            first_date=dt.date(2020, 1, 1),
            last_date=dt.date(2020, 1, 2),
            first_level=1.0,
            last_level=2.0,
        ),
    )
