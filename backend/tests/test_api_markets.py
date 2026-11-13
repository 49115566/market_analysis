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

import dataclasses
import datetime as dt
import json
import time
from collections.abc import Callable, Iterator, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.testclient import TestClient

from app.analysis.reference import ReferenceDataError
from app.analysis.series import NotAnalysable
from app.api.deps import UnknownSeries
from app.api.refresh import RefreshRunner
from app.api.schemas import (
    MarketAddedOut,
    MarketDetailResponse,
    MarketRow,
    MarketsResponse,
)
from app.config import settings
from app.db import connect, init_db
from app.ingest import store
from app.ingest.health import FLAG_ALL_SOURCES_FAILED, FLAG_UNVERIFIED, FLAGS
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.main import _register_handlers, create_app
from app.sources.base import (
    Point,
    SeriesSpec,
    SourceSeries,
    SourceUnavailable,
)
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


# --- the add-market write (phase 8 M3) ------------------------------------------------------

# How long a poll waits for an add's background run before failing the test rather than hanging.
POLL_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 0.01

# A slug no curated entry uses and no bundle carries, so "added" cannot collide with "ingested".
NEW_SLUG = "new_market"

# The longest a note may be written and still say something the name does not, in one line.
NEW_NOTE = "a market added from the add form, whose note says more than its name"


def _entry(**overrides: object) -> dict[str, Any]:
    """Return a valid submission body, mutated by the refusal cases below."""
    body: dict[str, Any] = {
        "id": NEW_SLUG,
        "name": "New Market",
        "asset_class": "equity",
        "measure": "price",
        "currency": "USD",
        "symbols": {"yahoo": "^NEW"},
        "note": NEW_NOTE,
    }
    body.update(overrides)
    return body


def _add_client(
    registry: Registry,
    db_path: Path,
    *,
    sources: Mapping[str, Any] | None = None,
    now: Callable[[], dt.datetime] | None = lambda: NOW,
) -> TestClient:
    """Build a client over ``db_path`` with the add route's dependencies wired."""
    application: FastAPI = create_app(
        registry=registry,
        db_path=db_path,
        sources=sources,
        now=now,
    )
    return TestClient(application)


class _AnsweringSource:
    """A fake that answers every series with one bar, so an add can land without a socket."""

    name = "bundled"

    def __init__(self) -> None:
        """Record nothing; the assertion is about the stored rows, not the calls."""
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
        """Record the request and answer one bar dated the session before :data:`NOW`."""
        self.calls.append(spec.id)
        return SourceSeries(
            points=[
                Point(
                    date=NOW.date() - dt.timedelta(days=1),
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


class _FailingSource:
    """A fake no source can get an answer out of, so the added market must land flagged."""

    name = "bundled"

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series, so the failure is a fetch that cannot answer."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Refuse, as a throttled or wrong ticker does."""
        raise SourceUnavailable(f"nothing answers for {spec.id}")


def _wait_for(
    predicate: Callable[[], bool],
    *,
    description: str,
    timeout: float = POLL_TIMEOUT_S,
) -> None:
    """Poll ``predicate`` until it holds, or fail the test naming what never happened.

    A bounded poll rather than a ``join``: the run is on a thread, and keeping the wait and the
    assertion separate is what makes a slow machine a slow test rather than a flaky one. The same
    helper shape ``test_api_refresh.py`` uses, and for the same reason.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(POLL_INTERVAL_S)
    raise AssertionError(f"timed out after {timeout:g}s waiting for {description}")


def _wait_for_run(client: TestClient, run_id: int, *, status: str = "") -> dict[str, Any]:
    """Return the snapshot for ``run_id`` once it is no longer ``running``.

    A typed helper rather than three inline closures, for two reasons: the status read out of
    ``response.json()`` is ``Any``, and a closure that compares it answers ``Any`` from a function
    declared ``-> bool`` (which mypy refuses, correctly); and the wait belongs in one place so a
    slow machine is a slow test rather than a flaky one, exactly as ``test_api_refresh.py`` does it.

    ``status``, when given, is asserted rather than waited for: a run that ends ``failed`` and one
    that ends ``ok`` are both *finished*, and conflating the two would turn an assertion failure
    into a timeout.
    """
    given_status = status

    def finished() -> bool:
        snapshot = client.get(f"/api/refresh/{run_id}")
        if snapshot.status_code != 200:
            return False
        current: str = snapshot.json()["status"]
        return current != "running"

    _wait_for(finished, description=f"run {run_id} to stop running")
    body = client.get(f"/api/refresh/{run_id}")
    assert body.status_code == 200
    snapshot: dict[str, Any] = body.json()
    if given_status:
        assert snapshot["status"] == given_status
    return snapshot


def _wait_for_runner(client: TestClient) -> None:
    """Wait until the runner holds no live run, so no thread outlives the test's ``tmp_path``."""
    runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]

    def released() -> bool:
        latest = runner.latest()
        return latest is None or latest.is_finished()

    _wait_for(released, description="the add's refresh run to finish")


def _stored_market_ids(db_path: Path) -> list[str]:
    """Return the ids in ``user_series``, read on a connection of the test's own."""
    connection = connect(db_path)
    try:
        rows = connection.execute("SELECT id FROM user_series ORDER BY id").fetchall()
    finally:
        connection.close()
    return [str(row["id"]) for row in rows]


def test_a_valid_add_answers_201_with_the_row_and_a_run_id(
    empty_db: Path, registry: Registry
) -> None:
    """The 201 carries the new row and the id of the run that will fetch it, and the rail lists it.

    ``health`` is ``null`` and ``badge`` is ``null`` by construction: nothing has been fetched when
    the answer is written, and the row must not claim otherwise. ``flags`` is empty at that instant
    for the same reason — the failure flags are written by the run, not by this request.
    """
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        response = client.post("/api/markets", json=_entry())

        assert response.status_code == 201
        payload = response.json()
        assert isinstance(MarketAddedOut.model_validate(payload), MarketAddedOut)

        added = payload["market"]
        assert added["id"] == NEW_SLUG
        assert added["name"] == "New Market"
        assert added["asset_class"] == "equity"
        assert added["currency"] == "USD"
        assert added["note"] == NEW_NOTE
        assert added["min_years"] == 15
        assert added["priority"] == ["yahoo", "bundled"]
        assert added["is_context"] is False
        assert added["health"] is None
        assert added["badge"] is None
        assert added["flags"] == []

        assert payload["run_id"] > 0
        assert payload["status"] in {"running", "ok"}

        listed = client.get("/api/markets")
        assert listed.status_code == 200
        assert NEW_SLUG in [row["id"] for row in _rows(listed.json())]
        assert len(_rows(listed.json())) == REGISTRY_ENTRY_COUNT + 1
    finally:
        _wait_for_runner(client)
        client.close()


def test_an_added_market_leaves_a_series_row_its_observations_can_hang_from(
    empty_db: Path, registry: Registry
) -> None:
    """The foreign key an observation write must satisfy is satisfied by the add itself.

    This is the milestone's "seed" claim as a constraint rather than as a claim: writing bars for a
    market with no ``series`` parent raises, so a later fetch would fail on its first insert.
    """
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        assert client.post("/api/markets", json=_entry()).status_code == 201
        _wait_for_runner(client)
    finally:
        client.close()

    connection = connect(empty_db)
    try:
        row = connection.execute("SELECT id, name, measure FROM series WHERE id = ?", (NEW_SLUG,))
        stored = row.fetchone()
        assert stored is not None
        assert stored["name"] == "New Market"
        assert stored["measure"] == "price"

        # The real assertion: this does not raise ``FOREIGN KEY constraint failed``.
        written = store.upsert_observations(
            connection, NEW_SLUG, [(dt.date(2024, 1, 2), 100.0, 100.0)]
        )
        assert written == 1
    finally:
        connection.close()


def test_the_added_market_is_stored_with_every_field_the_form_carried(
    empty_db: Path, registry: Registry
) -> None:
    """``user_series`` is the only copy of what the person submitted, so it keeps all of it."""
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        response = client.post(
            "/api/markets",
            json=_entry(basis_hint="total_return", min_years=20, priority=["yahoo", "bundled"]),
        )
        assert response.status_code == 201
        _wait_for_runner(client)
    finally:
        client.close()

    connection = connect(empty_db)
    try:
        stored = store.read_user_series(connection)
    finally:
        connection.close()

    (market,) = stored
    assert market.series_id == NEW_SLUG
    assert market.symbols == {"yahoo": "^NEW"}
    assert market.priority == ("yahoo", "bundled")
    assert market.basis_hint == "total_return"
    assert market.min_years == 20
    assert market.note == NEW_NOTE


def test_a_duplicate_slug_is_a_409_naming_it(empty_db: Path, registry: Registry) -> None:
    """A second add of the same slug is refused before anything is written."""
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        assert client.post("/api/markets", json=_entry()).status_code == 201
        _wait_for_runner(client)

        again = client.post("/api/markets", json=_entry())

        assert again.status_code == 409
        assert NEW_SLUG in again.json()["detail"]
        assert _stored_market_ids(empty_db) == [NEW_SLUG]
    finally:
        _wait_for_runner(client)
        client.close()


def test_a_curated_slug_cannot_be_re_added(empty_db: Path, registry: Registry) -> None:
    """The duplicate rule reads the merged registry, so a curated id is taken too."""
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        response = client.post("/api/markets", json=_entry(id="sp500", name="S&P 500"))

        assert response.status_code == 409
        assert "sp500" in response.json()["detail"]
        assert _stored_market_ids(empty_db) == []
    finally:
        client.close()


def test_a_body_the_validators_refuse_is_a_422_naming_every_problem(
    empty_db: Path, registry: Registry
) -> None:
    """Three faults answer three problems, each beside its own field — not one at a time.

    A person who mistyped a slug should not have to resubmit to discover that the source is unknown
    and the note repeats the name as well. This is the description's "validation" as a behaviour.
    """
    client = _add_client(registry, empty_db)
    try:
        response = client.post(
            "/api/markets",
            json=_entry(
                id="Bad Slug",
                name="Bad Slug",
                note="Bad Slug",
                symbols={"yahoo": "^NEW", "nosuchsource": "XYZ"},
            ),
        )

        assert response.status_code == 422
        problems = response.json()["detail"]
        assert len(problems) == 3, problems
        assert all(problem["type"] == "value_error.entry" for problem in problems)
        # The locators name each fault's own field, in the order the validators emit them: the
        # slug, then the source vocabulary, then the note rule.
        assert [problem["loc"] for problem in problems] == [
            ["body", "id"],
            ["body", "symbols"],
            ["body", "note"],
        ]
        assert any("not lowercase snake_case" in problem["msg"] for problem in problems)
        assert any("is no longer than the name" in problem["msg"] for problem in problems)
        assert any("is not a known source" in problem["msg"] for problem in problems)
        assert _stored_market_ids(empty_db) == []
    finally:
        client.close()


def test_a_non_crypto_entry_with_an_explicit_null_min_years_is_a_422(
    empty_db: Path, registry: Registry
) -> None:
    """``min_years: null`` on an equity is the registry's refusal, not a defaulted 15.

    The key is sent as ``null`` rather than omitted on purpose: ``MarketIn`` defaults it to 15, so
    an omitted key would prove nothing about the rule the file enforces.
    """
    client = _add_client(registry, empty_db)
    try:
        response = client.post("/api/markets", json=_entry(min_years=None))

        assert response.status_code == 422
        (problem,) = response.json()["detail"]
        assert problem["loc"] == ["body", "min_years"]
        assert "required for asset_class 'equity'" in problem["msg"]
    finally:
        client.close()


def test_a_crypto_entry_may_omit_min_years(empty_db: Path, registry: Registry) -> None:
    """The one exception the file makes is the one the route makes, because it is the same rule."""
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        response = client.post("/api/markets", json=_entry(asset_class="crypto", min_years=None))

        assert response.status_code == 201
        assert response.json()["market"]["min_years"] is None
        _wait_for_runner(client)
    finally:
        client.close()


def test_an_add_while_a_refresh_is_running_is_a_409_and_writes_nothing(
    empty_db: Path, registry: Registry
) -> None:
    """The one-run lock is ``POST /api/refresh``'s, so the refusal is its sentence (plan R9).

    The claim is taken directly on the runner — the same lock the refresh route takes — which is
    what makes this deterministic instead of a race against a real run.
    """
    from app.api.refresh import RefreshSettings
    from app.ingest.refresh import DEFAULT_MAX_SECONDS

    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    runner: RefreshRunner = client.app.state.refresh_runner  # type: ignore[attr-defined]
    run = runner.try_claim(
        RefreshSettings(
            full=False,
            force=False,
            only=None,
            offline=False,
            max_seconds=DEFAULT_MAX_SECONDS,
        ),
        now=lambda: NOW,
    )
    assert run is not None
    run.publish_id(7)
    try:
        response = client.post("/api/markets", json=_entry())

        assert response.status_code == 409
        assert response.json()["detail"] == "a refresh is already running as run 7"
        assert _stored_market_ids(empty_db) == []

        # The same sentence `POST /api/refresh` gives while that run holds the lock.
        refresh = client.post("/api/refresh", json={})
        assert refresh.status_code == 409
        assert refresh.json()["detail"] == response.json()["detail"]
    finally:
        run.finish(error="the lock test released it")
        runner.release()
        client.close()


def test_the_adds_run_is_scoped_to_the_new_slug(empty_db: Path, registry: Registry) -> None:
    """``only`` is passed to the runner as the new slug, and the snapshot names it.

    A whole-registry run would fetch twenty-one markets to learn about one, so the scoping is the
    difference between a second-long add and a ninety-second one.
    """
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        response = client.post("/api/markets", json=_entry())
        assert response.status_code == 201
        run_id = response.json()["run_id"]

        snapshot = _wait_for_run(client, run_id, status="ok")

        assert snapshot["total"] == 1
        assert [row["slug"] for row in snapshot["series"]] == [NEW_SLUG]
    finally:
        _wait_for_runner(client)
        client.close()


def test_a_ticker_no_source_can_answer_lands_flagged_not_missing(
    empty_db: Path, registry: Registry
) -> None:
    """The phase's exit condition: a broken add lands flagged, never missing.

    A broken add appears with ``unverified`` and ``all_sources_failed``.
    Nothing about an unlandable ticker may become a 4xx or a 500 — the market is real, the *fetch*
    failed — so the add is a 201 and the run's failure is recorded as flags on a row with
    ``health: null``. That is ``_report_failure``'s path, and this is what proves the add route
    reaches it rather than inventing a second failure handler.
    """
    client = _add_client(registry, empty_db, sources={"bundled": _FailingSource()})
    try:
        response = client.post("/api/markets", json=_entry())
        assert response.status_code == 201
        run_id = response.json()["run_id"]

        _wait_for_run(client, run_id, status="failed")

        row = client.get(f"/api/markets/{NEW_SLUG}").json()
        assert row["health"] is None
        assert set(row["flags"]) == {FLAG_UNVERIFIED, FLAG_ALL_SOURCES_FAILED}
        assert set(row["flags"]) <= FLAGS
    finally:
        _wait_for_runner(client)
        client.close()


def test_an_offline_add_succeeds_and_lands_flagged_not_refused(
    empty_db: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline is a flag, never a refusal — plan R4 and §4.2, over §4.1's slip.

    ``_build_sources(offline=True)`` always supplies ``BundledSource``, so an offline add for a
    ticker the bundle has never seen is a guaranteed fetch failure — and it must land as
    ``unverified``/``all_sources_failed`` rather than as a 4xx. The offline flag comes from
    ``app.config.settings`` and ``create_app`` has no keyword for it, so the module global is
    patched; that is the seam ``tests/test_api_staleness.py`` already uses and names.
    """
    monkeypatch.setattr("app.main.settings", dataclasses.replace(settings, offline=True))
    client = _add_client(registry, empty_db)
    try:
        response = client.post("/api/markets", json=_entry())
        assert response.status_code == 201
        run_id = response.json()["run_id"]

        snapshot = _wait_for_run(client, run_id, status="failed")

        assert snapshot["mode"] == "offline"

        row = client.get(f"/api/markets/{NEW_SLUG}").json()
        assert row["health"] is None
        assert FLAG_UNVERIFIED in row["flags"]
        assert FLAG_ALL_SOURCES_FAILED in row["flags"]
    finally:
        _wait_for_runner(client)
        client.close()


def test_the_add_route_refuses_a_database_it_cannot_persist_into(tmp_path: Path) -> None:
    """A bare checkout answers the 409 that names the fix, rather than a 201 for a vanished row."""
    absent = tmp_path / "nested" / "market.db"
    client = TestClient(create_app(registry=load_registry(), db_path=absent))
    try:
        response = client.post("/api/markets", json=_entry())

        assert response.status_code == 409
        assert "make ingest" in response.json()["detail"]
        assert not absent.exists()
        assert not absent.parent.exists()
    finally:
        client.close()


def test_a_stored_market_survives_a_restart(empty_db: Path, registry: Registry) -> None:
    """The point of storing one: an app that boots fresh lists a market added by an earlier process.

    Two separate apps over one database file stand in for two runs of the process. The second is
    built with **no registry passed**, so ``create_app`` loads the curated file and the lifespan
    hook is what merges the stored market in — which is the only path a real restart takes. The
    context-manager client is required: a plain ``TestClient`` never enters the lifespan (plan
    §2.6), so this assertion would silently pass against a hook that does nothing.
    """
    first = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        assert first.post("/api/markets", json=_entry()).status_code == 201
        _wait_for_runner(first)
    finally:
        first.close()

    with TestClient(create_app(db_path=empty_db)) as restarted:
        payload = restarted.get("/api/markets").json()
        assert NEW_SLUG in [row["id"] for row in _rows(payload)]

        # The merged registry is the curated entries followed by the stored one, so the rail's
        # order is unchanged for everything that was already there.
        ids = [row["id"] for row in _rows(payload)]
        assert ids[:REGISTRY_ENTRY_COUNT] == list(load_registry().ids)
        assert ids[-1] == NEW_SLUG


def test_an_explicit_registry_is_never_merged_with_a_database(
    empty_db: Path, registry: Registry
) -> None:
    """An app built around a registry the caller passed keeps exactly that registry.

    The guard is what keeps every test in this suite honest: a fixture registry over a temp
    database must not silently grow the rows that database stores, or "21 entries" would become a
    moving number.
    """
    assert _stored_market_ids(empty_db) == []
    client = _add_client(registry, empty_db, sources={"bundled": _AnsweringSource()})
    try:
        assert client.post("/api/markets", json=_entry()).status_code == 201
        _wait_for_runner(client)
    finally:
        client.close()

    with TestClient(create_app(registry=registry, db_path=empty_db)) as explicit:
        payload = explicit.get("/api/markets").json()
        assert [row["id"] for row in _rows(payload)] == list(registry.ids)


def test_field_of_reads_the_registry_sentence_and_falls_back_to_the_entry() -> None:
    """The one fragile step in the route: the ``loc`` field is parsed out of the sentence.

    The two shapes ``entry_problems`` emits are both covered, plus the loop-level case where there
    is no field at all — which is the branch a passed-in ``loc`` would get wrong silently.
    """
    from app.api.markets import _field_of

    assert _field_of("series (new_market).id: 'Bad' is not lowercase snake_case") == "id"
    assert _field_of("series (new_market).min_years: required for asset_class 'equity'") == (
        "min_years"
    )
    assert _field_of("series (new_market).symbols: 'x' is not a known source") == "symbols"
    # No ``.field:`` at all — a missing or misspelled key is about the entry, not one field.
    assert _field_of("series (new_market): missing required key(s) ['note']") == "body"
    assert _field_of("series (new_market): unknown key(s) ['min_year']") == "body"
