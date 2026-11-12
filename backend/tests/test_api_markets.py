"""The markets routes, and the app-wide refusal handlers behind every ``{id}`` route.

Four things are proved here, and they are different claims:

* **The list is the registry joined with what is stored.** ``/api/markets`` returns one row per
  registry entry in registry order, including the entries that never landed — with ``health: null``
  and their flags still visible, which is the whole point of ``collect_health``'s left join. The
  fast cases run on an empty but schema'd database, so they cost milliseconds and no ingest.
* **The badge degrades one way only.** A series the analysis layer refuses as *data* — ``tnx``,
  whose ``measure: yield`` means no drawdown or return is defined — appears in the list with
  ``badge: null`` and its health row intact, while a refused *view* stays a 422 and never becomes a
  row of silent nulls (plan R16, §7.1).
* **An unknown slug is a 404 naming the registry's ids**, refused before the pipeline runs, so it
  cannot be confused with the 422 a refused view gets (both would be a ``ValueError`` otherwise).
* **The four handlers do what the plan's table says.** They are proved on a throwaway app built by
  the same ``_register_handlers`` ``create_app`` calls — the pattern ``test_api_schemas.py`` already
  uses for the query probe — because this milestone's own two routes raise only one of the four.

The landed-series cases use one module-scoped ingest of the committed bundle (3.5 s), the same
fixture shape as ``test_analysis_end_to_end.py``. The badge path is the expensive one (plan §2.5
measures 1 831 ms for twenty markets, R17), so ``/api/markets`` is requested exactly once and its
payload is shared as a module fixture.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.testclient import TestClient

from app.analysis.reference import ReferenceDataError
from app.analysis.series import NotAnalysable
from app.api.deps import UnknownSeries
from app.api.schemas import MarketDetailResponse, MarketRow, MarketsResponse
from app.db import connect, init_db
from app.ingest.health import FLAGS
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.main import _register_handlers, create_app
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

MANIFEST_PATH = DEFAULT_REFERENCE_ROOT / "manifest.json"

# A fixed clock, so nothing in this module depends on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The one context series in the registry: ``measure: yield``, so price maths must refuse it.
YIELD_SERIES = "tnx"

# The registry's own count, stated once so a registry edit is a visible test change rather than a
# silently moving expectation. Plan §1 measures it as 21 (20 markets plus the rate).
REGISTRY_ENTRY_COUNT = 21


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry, which is what every route reads its metadata from."""
    return load_registry()


@pytest.fixture
def empty_db(tmp_path: Path) -> Path:
    """Return a schema'd but empty database path, i.e. the state before the first ingest."""
    path = tmp_path / "market.db"
    connection = connect(path)
    try:
        init_db(connection)
    finally:
        connection.close()
    return path


def _client(registry: Registry, db_path: Path) -> TestClient:
    """Build a client over an app wired to ``db_path`` and named explicitly."""
    return TestClient(create_app(registry=registry, db_path=db_path))


def _manifest() -> dict[str, Any]:
    """Read the committed bundle's manifest."""
    parsed: dict[str, Any] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return parsed


def _today() -> dt.date:
    """Return the newest capture date in the bundle, which staleness is measured against.

    Read from the manifest rather than hardcoded, exactly as ``test_offline_mode.py`` does it: a
    regenerated bundle moves this date with it, so the fixture cannot pass or fail based on how long
    ago the data was built.
    """
    series = _manifest()["series"]
    return max(dt.date.fromisoformat(entry["last_date"]) for entry in series.values())


@pytest.fixture(scope="module")
def bundle_db(tmp_path_factory: pytest.TempPathFactory, registry: Registry) -> Path:
    """Ingest the committed bundle once into a throwaway database and return its path."""
    path = tmp_path_factory.mktemp("markets") / "market.db"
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
def bundle_client(bundle_db: Path, registry: Registry) -> Iterator[TestClient]:
    """Yield a client wired to the ingested bundle, closed afterwards."""
    with TestClient(create_app(registry=registry, db_path=bundle_db)) as client:
        yield client


@pytest.fixture(scope="module")
def markets(bundle_client: TestClient) -> dict[str, Any]:
    """Return ``/api/markets`` once, so the 1.8 s badge path is paid exactly once in this module."""
    response = bundle_client.get("/api/markets")
    assert response.status_code == 200
    payload: dict[str, Any] = response.json()
    return payload


def _rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the ``markets`` list, with the element type stated once."""
    rows: list[dict[str, Any]] = payload["markets"]
    return rows


def _row(payload: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Return one market row by slug."""
    for row in _rows(payload):
        if row["id"] == series_id:
            return row
    raise AssertionError(f"{series_id} is missing from /api/markets")


# --- the list over an empty database --------------------------------------------------------


def test_the_list_holds_every_registry_entry_in_registry_order(
    empty_db: Path, registry: Registry
) -> None:
    """21 rows, in the curated file's order — which is the order the rail reads them in."""
    response = _client(registry, empty_db).get("/api/markets")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["markets"]) == REGISTRY_ENTRY_COUNT == len(registry.entries)
    assert [row["id"] for row in _rows(payload)] == list(registry.ids)


def test_a_series_that_never_landed_is_a_row_and_not_an_absence(
    empty_db: Path, registry: Registry
) -> None:
    """``health`` is ``null`` before the first ingest, and every row carries the registry metadata.

    This is the left join's whole purpose: the row that most needs seeing is the one with no stored
    record, so it must be a row with a null rather than a hole in the list.
    """
    payload = _client(registry, empty_db).get("/api/markets").json()

    assert all(row["health"] is None for row in _rows(payload))
    assert all(row["badge"] is None for row in _rows(payload))
    first = _row(payload, "sp500")
    assert first["name"] == "S&P 500"
    assert first["asset_class"] == "equity"
    assert first["measure"] == "price"
    assert first["currency"] == "USD"
    assert first["min_years"] == 15
    assert first["is_context"] is False
    assert first["priority"] == ["yahoo", "bundled"]
    assert first["note"]


def test_the_list_answers_before_any_database_exists(tmp_path: Path, registry: Registry) -> None:
    """A nonexistent database is 200 with every row unlanded — and the GET creates nothing.

    ``db.connect`` creates the file's parent directory, so an API request must not open a path that
    is not there: the dependency answers from a schema'd in-memory database instead, and the
    assertion on the directory is what proves no side effect was left in the worktree.
    """
    absent = tmp_path / "nested" / "market.db"
    response = _client(registry, absent).get("/api/markets")

    assert response.status_code == 200
    assert len(response.json()["markets"]) == REGISTRY_ENTRY_COUNT
    assert not absent.exists()
    assert not absent.parent.exists()


def test_the_response_models_accept_the_lists_own_payload(
    empty_db: Path, registry: Registry
) -> None:
    """The route's payload validates against its own models, with no extra field sneaking in."""
    payload = _client(registry, empty_db).get("/api/markets").json()

    parsed = MarketsResponse.model_validate(payload)
    assert len(parsed.markets) == REGISTRY_ENTRY_COUNT
    assert isinstance(parsed.markets[0], MarketRow)


# --- the list over the ingested bundle ------------------------------------------------------


def test_a_landed_series_carries_its_stored_health(
    markets: dict[str, Any], registry: Registry
) -> None:
    """The bundle's ``sp500`` row reports the health ingest stored, not a re-derived guess."""
    row = _row(markets, "sp500")

    health = row["health"]
    assert health is not None
    assert health["slug"] == "sp500"
    assert health["source"] == "bundled"
    assert health["rows"] > 1_000
    assert health["first"] < health["last"]
    assert health["measure"] == "price"
    assert health["currency"] == "USD"
    assert health["last_refresh_status"] == "ok"
    assert row["flags"] == health["flags"]


def test_every_reported_flag_is_in_the_closed_vocabulary(markets: dict[str, Any]) -> None:
    """No route invents a flag: every string it reports is one ``health.FLAGS`` holds."""
    for row in _rows(markets):
        assert set(row["flags"]) <= FLAGS, row["id"]
        assert set(row["flags"]) == set(row["health"]["flags"] if row["health"] else ()), row["id"]


def test_the_yield_context_series_is_listed_and_has_no_badge(markets: dict[str, Any]) -> None:
    """``tnx`` is a row with its health intact and ``badge: null`` — refused as data, not dropped.

    §7.1's case: the list route must not reject a ``measure: yield`` market, and the refusal must
    not take the health row with it. ``badge is None`` here is a verdict about the *series*; an
    unmeasurable read on an analysable series would instead be a badge with ``band: null``.
    """
    row = _row(markets, YIELD_SERIES)

    assert row["measure"] == "yield"
    assert row["is_context"] is True
    assert row["badge"] is None
    assert row["health"] is not None
    assert row["health"]["last"] is not None


def test_a_market_gets_a_badge_with_a_band_and_a_score(markets: dict[str, Any]) -> None:
    """The analysable series carry a badge read at their own last observation."""
    row = _row(markets, "sp500")

    badge = row["badge"]
    assert badge is not None
    assert badge["band"] in {
        "very_slow",
        "slow",
        "steady",
        "fast",
        "very_fast",
    }
    assert 0.0 <= badge["score"] <= 1.0
    assert badge["as_of"] == row["health"]["last"]


# --- one market's detail --------------------------------------------------------------------


def test_the_detail_row_is_the_list_row_plus_the_span(
    bundle_client: TestClient, markets: dict[str, Any]
) -> None:
    """Every list field survives, and ``source_span`` is the stored span the health row reports."""
    response = bundle_client.get("/api/markets/sp500")

    assert response.status_code == 200
    detail = response.json()
    listed = dict(_row(markets, "sp500"))
    assert {key: detail[key] for key in listed} == listed
    assert detail["source_span"] == [detail["health"]["first"], detail["health"]["last"]]


def test_the_detail_of_a_never_landed_series_has_no_span(
    empty_db: Path, registry: Registry
) -> None:
    """A series with no stored bar has ``source_span: null`` rather than a fabricated one."""
    response = _client(registry, empty_db).get("/api/markets/bitcoin")

    assert response.status_code == 200
    detail = response.json()
    assert detail["health"] is None
    assert detail["source_span"] is None
    assert isinstance(MarketDetailResponse.model_validate(detail), MarketDetailResponse)


def test_an_unknown_slug_is_a_404_naming_the_registrys_ids(
    empty_db: Path, registry: Registry
) -> None:
    """The refusal is a 404 whose message says which slugs the registry does hold."""
    response = _client(registry, empty_db).get("/api/markets/not_a_market")

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "not_a_market" in detail
    assert "sp500" in detail
    assert YIELD_SERIES in detail


# --- refused views never become a 500 -------------------------------------------------------


def test_a_refused_view_on_the_list_is_a_422(
    bundle_client: TestClient, markets: dict[str, Any]
) -> None:
    """``start`` after ``end`` is the analysis layer's refusal, surfaced as 422 and never as 500.

    Run against the ingested bundle rather than an empty database on purpose, and the reason is a
    fact about ``build_series``' order rather than about this route: it refuses a series' *kind* and
    its *emptiness* before it looks at the window ("kind before data"), so on a database with no
    bars there is no window to refuse — every badge is ``None`` and the answer is 200. That is the
    honest report; a database with bars reaches the window check on its first analysable series,
    which is what this asserts. ``markets`` is requested first so the badge cost is not paid twice.
    """
    response = bundle_client.get(
        "/api/markets", params={"start": "2020-01-01", "end": "2019-01-01"}
    )

    assert markets["markets"]  # the fixture's payload is real, so the refusal below is data-backed
    assert response.status_code == 422
    assert "is after" in response.json()["detail"]


def test_an_outsider_query_value_is_a_422_naming_the_parameter(
    empty_db: Path, registry: Registry
) -> None:
    """A value outside a closed literal is refused at the type level, with a locator."""
    response = _client(registry, empty_db).get("/api/markets", params={"crash": "nonsense"})

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["query", "crash"]


# --- the four refusal handlers --------------------------------------------------------------


def _refusal_client() -> TestClient:
    """Build a throwaway app with the real handler registration and one route per refusal.

    The handlers are a property of the app rather than of a route, so proving them needs an app that
    can raise all four — which this milestone's two routes deliberately cannot.
    ``_register_handlers`` is the exact function ``create_app`` calls, so this proves what ships.
    """
    probe = FastAPI()
    _register_handlers(probe)

    def _unknown() -> Response:
        raise UnknownSeries("nope", ["sp500", YIELD_SERIES])

    def _not_analysable() -> Response:
        raise NotAnalysable("tnx: a yield series cannot be analysed as a price series")

    def _reference() -> Response:
        raise ReferenceDataError("the CPI file is not monthly")

    def _refused() -> Response:
        raise ValueError("start 2020-01-01 is after end 2019-01-01")

    probe.add_api_route("/probe/unknown", _unknown)
    probe.add_api_route("/probe/not-analysable", _not_analysable)
    probe.add_api_route("/probe/reference", _reference)
    probe.add_api_route("/probe/refused", _refused)
    return TestClient(probe)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/probe/unknown", 404),
        ("/probe/not-analysable", 409),
        ("/probe/reference", 422),
        ("/probe/refused", 422),
    ],
)
def test_each_refusal_maps_to_its_status_and_a_detail_only(path: str, status: int) -> None:
    """Every handler answers ``{"detail": ...}`` and nothing else — no traceback, no echo."""
    response = _refusal_client().get(path)

    assert response.status_code == status
    body = response.json()
    assert list(body) == ["detail"]
    assert isinstance(body["detail"], str)
    assert "Traceback" not in body["detail"]


def test_the_narrow_classes_win_over_the_value_error_handler() -> None:
    """Precedence by MRO, pinned: ``NotAnalysable`` is a 409, not the 422 a ``ValueError`` gets.

    Starlette resolves a handler by walking ``type(exc).__mro__``, and all three narrow classes are
    ``ValueError`` subclasses. Reading that off Starlette's source is not a proof; raising both
    kinds through one app is.
    """
    client = _refusal_client()

    assert client.get("/probe/not-analysable").status_code == 409
    assert client.get("/probe/refused").status_code == 422


def test_the_handlers_are_registered_on_the_real_app() -> None:
    """``create_app`` registers all four, keyed by the exact classes the routes can raise."""
    application = create_app(frontend_dist=Path("/nonexistent/dist"))

    for raised in (UnknownSeries, NotAnalysable, ReferenceDataError, ValueError):
        assert raised in application.exception_handlers


def test_a_handler_called_directly_answers_its_own_detail() -> None:
    """The handler's body is the exception's message, which is all any of them may return."""
    application = create_app(frontend_dist=Path("/nonexistent/dist"))
    # Starlette's own typing admits an awaitable handler, which none of these are; the cast states
    # what ``_register_handlers`` registers rather than weakening the assertion below.
    handler = cast(
        "Callable[[Request, Exception], Response]",
        application.exception_handlers[UnknownSeries],
    )
    raised = UnknownSeries("nope", ["sp500"])

    response = handler(Request({"type": "http"}), raised)

    assert response.status_code == 404
    assert json.loads(bytes(response.body)) == {"detail": str(raised)}


# --- the connection dependency --------------------------------------------------------------


def test_the_in_memory_fallback_reads_as_an_empty_but_schema_d_database() -> None:
    """The fallback connection answers the join ``collect_health`` runs, with no rows stored."""
    from app.api.deps import _empty_database

    connection: sqlite3.Connection = _empty_database()
    try:
        row = connection.execute("SELECT count(*) AS n FROM series_health").fetchone()
    finally:
        connection.close()

    assert row is not None
    assert int(row["n"]) == 0
