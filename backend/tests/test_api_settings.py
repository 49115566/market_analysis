"""The settings routes: one read payload and the two threshold writes that change it.

Three routes, and one claim each — but the milestone's central claim is the *order* of the write,
and
that is what most of this module is about:

* **``GET /api/settings``** reports all 21 threshold names with their value **and** their source,
  the
  refresh policy a person may tune, the crash defaults, the backtest terms and an empty key list.
  Every number is compared against the object that owns it — :func:`resolve_thresholds` over the
  same
  rows, :data:`~app.analysis.episodes.DEFAULT_CRASH_THRESHOLDS`, ``BacktestAssumptions()`` — never
  against a literal copied into the test, because a payload that agrees decoratively today is what
  plan D1 forbids and nothing else would notice it drifting.
* **``PUT /api/settings/thresholds``** is validate-then-persist. The decisive assertions are the
  ones
  that check **nothing was written**: a refused edit is proved to have persisted nothing *twice*,
  through a second ``GET`` **and** through a direct ``store.read_rule_thresholds`` on the test's own
  connection. A test that asserted only the 422 would pass an implementation that wrote first and
  validated afterwards, which is precisely the bug the milestone exists to rule out (plan §7.1).
* **``POST /api/settings/thresholds/reset``** answers the two different questions a reset can be
  asked: no market clears everything, a market clears only its own overrides so it falls back to the
  global values. Both return every threshold's resolved value and source, so a screen shows the
  state
  the request left behind.

Two more facts are pinned because they are easy to lose in a refactor:

* **The write routes refuse a database they cannot write to** (a missing file, or one that predates
  the ``rule_threshold`` table) with a 409 naming the fix, and write nothing anywhere — including to
  the worktree, which is the trap :func:`~app.api.deps.get_connection`'s in-memory fallback sets.
* **The analysis cache is invalidated by a write.** A warmer ``/pace`` request is followed by a PUT,
  and the cache is asserted empty afterwards — the one call site
  ``AnalysisCache.invalidate``'s docstring reserved for this milestone.

Synthetic-only for the cheap half: ``db_path``, ``conn`` and ``price_series`` are one ``tmp_path``
file, so ``create_app(registry=…, db_path=db_path)`` reads exactly what the fixture wrote and no
bundle ingest is needed — ``/api/settings`` runs no pipeline. The two cases that need a *second*
series (a market override that wins over a global twin) seed it directly. Only the cache assertion
needs a warm entry, and the 36-month synthetic path from ``test_api_rules.py`` is enough for one
``/pace`` call.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.backtest import BacktestAssumptions
from app.analysis.episodes import DEFAULT_CRASH_THRESHOLDS, DEFAULT_VOLATILITY_K
from app.analysis.rules import SPECS, ThresholdScope, resolve_thresholds
from app.api.cache import AnalysisCache
from app.api.schemas import (
    EXCLUDED_SETTINGS_FIELDS,
    RefreshPolicyOut,
    SettingsResponse,
    ThresholdsResetOut,
    ThresholdsWrittenOut,
)
from app.config import Settings, settings
from app.db import connect, init_db
from app.ingest import store
from app.ingest.registry import Registry, load_registry
from app.main import create_app

# The synthetic series: 36 month-ends, the shape ``test_api_rules.py`` and ``test_api_series.py``
# seed. ``sp500`` is the conftest fixture's series, so the seeded row is the one the routes find.
FIRST_MONTH = dt.date(2016, 1, 1)
MONTH_COUNT = 36

# A second registry market, so "a market override beats its global twin" is testable without editing
# the registry: any id ``registry`` holds will do, and this is the one whose name is unmistakable.
SECOND_MARKET = "bitcoin"

# A consistent two-name re-weighting. The pace weights must total 8, so a single-name edit is
# refused by construction — which is the refusal the module's central test drives, and this is its
# legal twin.
REWEIGHTING = {"pace_weight_drawdown": 3.0, "pace_weight_slope": 1.0}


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
    """Return a rising, then falling, then flat path — shape for both rule reads."""
    values: list[float] = []
    for position in range(count):
        if position <= 18:
            values.append(100.0 * (1.01**position))
        elif position <= 24:
            values.append(100.0 * (1.01**18) * (1.0 - 0.4 * (position - 18) / 6))
        else:
            values.append(100.0 * (1.01**18) * 0.6)
    return values


def _seed(conn: sqlite3.Connection, series_id: str) -> None:
    """Seed the synthetic path onto ``series_id``, which the fixture must have inserted first."""
    rows = list(
        zip(
            _month_ends(MONTH_COUNT, FIRST_MONTH),
            _ramp(MONTH_COUNT),
            _ramp(MONTH_COUNT),
            strict=True,
        )
    )
    store.upsert_observations(conn, series_id, rows)


@pytest.fixture
def seeded(conn: sqlite3.Connection, price_series: str) -> str:
    """Seed the synthetic month-end path onto the ``sp500`` fixture series and return its id."""
    _seed(conn, price_series)
    return price_series


@pytest.fixture
def second_series(conn: sqlite3.Connection) -> str:
    """Insert a second ``series`` row, so a market override has its foreign-key parent."""
    store.upsert_series(
        conn,
        series_id=SECOND_MARKET,
        name="Bitcoin",
        asset_class="crypto",
        measure="price",
        currency="USD",
        basis_hint="price",
    )
    return SECOND_MARKET


def _app(registry: Registry, db_path: Path) -> FastAPI:
    """Build an app over ``db_path``, which is where its connection and cache come from."""
    return create_app(registry=registry, db_path=db_path)


def _client(registry: Registry, db_path: Path) -> TestClient:
    """Return a plain client over an app wired to ``db_path``."""
    return TestClient(_app(registry, db_path))


def _cache(app: FastAPI) -> AnalysisCache:
    """Return the app's own analysis cache, typed once."""
    cache: AnalysisCache = app.state.analysis_cache
    return cache


def _read(client: TestClient, market: str | None = None) -> SettingsResponse:
    """``GET /api/settings`` through ``client`` and validate the body as its model.

    One helper so each read case is a single line: the interesting assertion in those tests is about
    the payload's *contents*, and a four-call chain in every body would bury it.
    """
    params = {} if market is None else {"market": market}
    response = client.get("/api/settings", params=params)
    assert response.status_code == 200
    return SettingsResponse.model_validate(response.json())


def _stored(db_path: Path, market: str | None = None) -> dict[ThresholdScope, dict[str, float]]:
    """Read the stored rows **directly**, on a connection of this test's own.

    Deliberately not the route's answer: an implementation that wrote before validating would show a
    stored row here even if its response were a 422, and this is the read that catches it.
    """
    connection = connect(db_path)
    try:
        return store.read_rule_thresholds(connection, market)
    finally:
        connection.close()


# --- the read route ---------------------------------------------------------------------------


def test_the_read_route_reports_every_threshold_with_its_value_and_source(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """21 names in vocabulary order, each with a value and a source, equal to a real resolution."""
    response = _client(registry, db_path).get("/api/settings")

    assert response.status_code == 200
    payload = SettingsResponse.model_validate(response.json())
    resolved = resolve_thresholds({}, {})

    assert list(payload.thresholds.values) == list(SPECS)
    assert list(payload.thresholds.sources) == list(SPECS)
    assert payload.thresholds.values == dict(resolved.values)
    assert payload.thresholds.sources == dict(resolved.sources)
    assert set(payload.thresholds.sources.values()) == {"default"}


def test_a_stored_global_override_is_reported_with_source_global(
    registry: Registry, db_path: Path
) -> None:
    """A global row wins over the default and says so, which is the whole point of ``sources``."""
    connection = connect(db_path)
    try:
        init_db(connection)
        store.upsert_rule_threshold(connection, series_id=None, name="pace_drawdown", value=0.2)
    finally:
        connection.close()

    payload = _read(_client(registry, db_path))

    assert payload.thresholds.values["pace_drawdown"] == 0.2
    assert payload.thresholds.sources["pace_drawdown"] == "global"
    assert payload.thresholds.sources["pace_slope"] == "default"


def test_a_market_override_wins_over_its_global_twin(
    registry: Registry, db_path: Path, second_series: str
) -> None:
    """``?market=`` resolves that market's rows over the global ones; unscoped stays global."""
    connection = connect(db_path)
    try:
        init_db(connection)
        store.upsert_rule_threshold(connection, series_id=None, name="pace_recovery", value=0.8)
        store.upsert_rule_threshold(
            connection, series_id=second_series, name="pace_recovery", value=0.7
        )
    finally:
        connection.close()

    client = _client(registry, db_path)
    global_payload = SettingsResponse.model_validate(client.get("/api/settings").json())
    market_payload = SettingsResponse.model_validate(
        client.get("/api/settings", params={"market": second_series}).json()
    )

    assert global_payload.thresholds.values["pace_recovery"] == 0.8
    assert global_payload.thresholds.sources["pace_recovery"] == "global"
    assert market_payload.thresholds.values["pace_recovery"] == 0.7
    assert market_payload.thresholds.sources["pace_recovery"] == "market"


def test_an_unknown_market_is_the_existing_404_naming_the_registrys_ids(
    registry: Registry, db_path: Path
) -> None:
    """The settings read refuses a slug the registry does not hold, before any read."""
    response = _client(registry, db_path).get("/api/settings", params={"market": "not_a_market"})

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "not_a_market" in detail
    assert "sp500" in detail


def test_the_refresh_block_is_every_tunable_setting_and_none_of_the_wiring(
    registry: Registry, db_path: Path
) -> None:
    """The four knobs plus ``offline``, and :class:`Settings`' fields minus the exclusions."""
    payload = _read(_client(registry, db_path))

    tunable = set(Settings.__dataclass_fields__) - EXCLUDED_SETTINGS_FIELDS
    assert set(RefreshPolicyOut.model_fields) == tunable
    assert payload.refresh.refresh_ttl_hours == settings.refresh_ttl_hours
    assert payload.refresh.gap_tolerance_days == settings.gap_tolerance_days
    assert payload.refresh.extreme_move_pct == settings.extreme_move_pct
    assert payload.refresh.source_min_interval_s == settings.source_min_interval_s
    assert payload.refresh.offline == settings.offline


def test_the_default_blocks_are_the_analysis_layers_own_numbers(
    registry: Registry, db_path: Path
) -> None:
    """The crash defaults and the backtest terms are echoed from the layer that uses them."""
    payload = _read(_client(registry, db_path))

    assert payload.crash_defaults.thresholds == DEFAULT_CRASH_THRESHOLDS
    assert payload.crash_defaults.volatility_k == DEFAULT_VOLATILITY_K
    honest = BacktestAssumptions()
    assert payload.backtest.monthly_amount == honest.monthly_amount
    assert payload.backtest.lump_sum_amount == honest.lump_sum_amount
    assert payload.backtest.fill == honest.fill
    assert (payload.backtest.fee_rate, payload.backtest.tax_rate) == (0.0, 0.0)


def test_the_key_list_is_empty_until_m6_can_store_a_key(registry: Registry, db_path: Path) -> None:
    """Declared now, always empty — the field a client can rely on before it can be filled."""
    payload = _read(_client(registry, db_path))

    assert payload.keys == []


# --- the write route: validate, then persist --------------------------------------------------


def test_a_weight_that_breaks_the_total_is_refused_and_persists_nothing(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """The milestone's central claim, proved twice: a 422, and no row in the table.

    The second assertion is the one that matters. A 422 alone would pass an implementation that
    wrote
    the row and then resolved the written set, so the table is read back on a connection this test
    owns — not through the route, and not through the route's answer.
    """
    client = _client(registry, db_path)

    response = client.put(
        "/api/settings/thresholds", json={"values": {"pace_weight_drawdown": 3.0}}
    )

    assert response.status_code == 422
    assert "must total 8" in response.json()["detail"]
    assert "two-name edit" in response.json()["detail"]
    assert _stored(db_path)["global"] == {}
    assert _stored(db_path)["market"] == {}
    payload = SettingsResponse.model_validate(client.get("/api/settings").json())
    assert payload.thresholds.sources["pace_weight_drawdown"] == "default"


def test_a_non_increasing_pair_of_band_cuts_is_refused_naming_both(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """Both cuts are legal on their own; only the resolved ordering refuses, so nothing lands."""
    client = _client(registry, db_path)

    response = client.put(
        "/api/settings/thresholds",
        json={"values": {"pace_cut_3": 0.4, "pace_cut_4": 0.3}},
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "pace_cut_3" in detail
    assert "pace_cut_4" in detail
    assert "strictly increasing" in detail
    assert _stored(db_path)["global"] == {}


def test_an_unknown_name_is_refused_with_the_vocabulary(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """A typo is answered with the correct spelling, not a pydantic literal error."""
    client = _client(registry, db_path)

    response = client.put("/api/settings/thresholds", json={"values": {"pace_drawcall": 0.2}})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "the vocabulary holds" in detail
    assert "pace_drawdown" in detail
    assert _stored(db_path)["global"] == {}


def test_a_value_outside_its_kind_is_refused(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """A fraction of 1.5 makes a rule unreachable, and it never reaches the table."""
    client = _client(registry, db_path)

    response = client.put("/api/settings/thresholds", json={"values": {"pace_drawdown": 1.5}})

    assert response.status_code == 422
    assert "strictly between 0 and 1" in response.json()["detail"]
    assert _stored(db_path)["global"] == {}


def test_a_json_true_is_refused_rather_than_read_as_one(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """``true`` must not become a slope of 1.0 — the bool refusal is reachable through the API.

    Pydantic's lax mode coerces ``True`` to ``1.0``, which would make
    :func:`~app.analysis.rules.validate_threshold`'s explicit bool refusal unreachable for exactly
    the
    transport a browser uses. The body model is strict for that reason, and this is the test that
    keeps it strict.
    """
    client = _client(registry, db_path)

    response = client.put("/api/settings/thresholds", json={"values": {"pace_slope": True}})

    assert response.status_code == 422
    assert _stored(db_path)["global"] == {}


def test_an_empty_body_is_refused_and_names_the_field(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """A write with no names is a form that lost its values, not a no-op to answer 200 to."""
    client = _client(registry, db_path)

    response = client.put("/api/settings/thresholds", json={"values": {}})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "values"]
    assert _stored(db_path)["global"] == {}


def test_a_consistent_reweighting_is_written_and_answered_with_the_state_it_left(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """A legal two-name edit lands, is visible from a reopened connection, and is echoed back."""
    client = _client(registry, db_path)

    response = client.put("/api/settings/thresholds", json={"values": REWEIGHTING})

    assert response.status_code == 200
    written = ThresholdsWrittenOut.model_validate(response.json())
    assert written.market is None
    assert written.written == len(REWEIGHTING)
    assert written.thresholds.values["pace_weight_drawdown"] == 3.0
    assert written.thresholds.sources["pace_weight_drawdown"] == "global"
    assert written.thresholds.sources["pace_weight_slope"] == "global"
    assert written.thresholds.sources["pace_recovery"] == "default"

    stored = _stored(db_path)["global"]
    assert stored == {"pace_weight_drawdown": 3.0, "pace_weight_slope": 1.0}
    # And the response is the *re-read* set, so a fresh GET agrees with it field for field.
    read_back = SettingsResponse.model_validate(client.get("/api/settings").json())
    assert read_back.thresholds == written.thresholds


def test_a_market_edit_writes_only_the_market_row_and_the_global_scope_is_unchanged(
    registry: Registry, db_path: Path, second_series: str
) -> None:
    """The scope selector decides where the row goes: a market edit must not promote it globally."""
    client = _client(registry, db_path)

    response = client.put(
        "/api/settings/thresholds",
        params={"market": second_series},
        json={"values": {"pace_drawdown": 0.2}},
    )

    assert response.status_code == 200
    written = ThresholdsWrittenOut.model_validate(response.json())
    assert written.market == second_series
    assert written.written == 1
    assert written.thresholds.sources["pace_drawdown"] == "market"

    stored = _stored(db_path, second_series)
    assert stored["market"] == {"pace_drawdown": 0.2}
    assert stored["global"] == {}

    unscoped = SettingsResponse.model_validate(client.get("/api/settings").json())
    scoped = SettingsResponse.model_validate(
        client.get("/api/settings", params={"market": second_series}).json()
    )
    assert unscoped.thresholds.sources["pace_drawdown"] == "default"
    assert unscoped.thresholds.values["pace_drawdown"] == SPECS["pace_drawdown"].default
    assert scoped.thresholds.values["pace_drawdown"] == 0.2


def test_a_global_edit_that_would_strand_a_market_override_is_refused(
    registry: Registry, db_path: Path, second_series: str
) -> None:
    """A stored market cut can be pushed out of order by a global edit, and that edit is refused.

    Without this refusal the write succeeds, and the market's own settings read becomes a 422 that
    only a reset can clear — a table nobody is warned about. The message names the market and the
    fix,
    and nothing is written, including the market's row.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
        store.upsert_rule_threshold(
            connection, series_id=second_series, name="pace_cut_3", value=0.5
        )
    finally:
        connection.close()
    client = _client(registry, db_path)

    response = client.put(
        "/api/settings/thresholds", json={"values": {"pace_cut_2": 0.6, "pace_cut_3": 0.7}}
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert second_series in detail
    assert "reset" in detail
    assert _stored(db_path)["global"] == {}


def test_a_write_invalidates_the_analysis_cache(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """The call site ``AnalysisCache.invalidate``'s docstring reserved for this milestone."""
    app = _app(registry, db_path)
    client = TestClient(app)
    cache = _cache(app)
    warmed = client.get(f"/api/markets/{seeded}/pace")
    assert warmed.status_code == 200
    assert len(cache) == 1

    response = client.put("/api/settings/thresholds", json={"values": REWEIGHTING})

    assert response.status_code == 200
    assert len(cache) == 0


def test_a_market_write_drops_that_markets_entries_only(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """A market write keeps the cache bounded to the market it changed."""
    connection = connect(db_path)
    try:
        init_db(connection)
        store.upsert_series(
            connection,
            series_id=SECOND_MARKET,
            name="Bitcoin",
            asset_class="crypto",
            measure="price",
            currency="USD",
            basis_hint="price",
        )
        _seed(connection, SECOND_MARKET)
    finally:
        connection.close()
    app = _app(registry, db_path)
    client = TestClient(app)
    cache = _cache(app)
    assert client.get(f"/api/markets/{seeded}/pace").status_code == 200
    assert client.get(f"/api/markets/{SECOND_MARKET}/pace").status_code == 200
    assert len(cache) == 2

    response = client.put(
        "/api/settings/thresholds",
        params={"market": SECOND_MARKET},
        json={"values": {"pace_drawdown": 0.2}},
    )

    assert response.status_code == 200
    assert len(cache) == 1


# --- the reset route --------------------------------------------------------------------------


def test_a_reset_with_no_market_clears_every_scope(registry: Registry, db_path: Path) -> None:
    """Every row goes, global and per-market, and every threshold reads ``default`` afterwards."""
    connection = connect(db_path)
    try:
        init_db(connection)
        store.upsert_series(
            connection,
            series_id=SECOND_MARKET,
            name="Bitcoin",
            asset_class="crypto",
            measure="price",
            currency="USD",
            basis_hint="price",
        )
        store.upsert_rule_threshold(connection, series_id=None, name="pace_drawdown", value=0.2)
        store.upsert_rule_threshold(
            connection, series_id=SECOND_MARKET, name="pace_recovery", value=0.8
        )
    finally:
        connection.close()
    client = _client(registry, db_path)

    response = client.post("/api/settings/thresholds/reset")

    assert response.status_code == 200
    reset = ThresholdsResetOut.model_validate(response.json())
    assert reset.market is None
    assert reset.removed == 2
    assert set(reset.thresholds.sources.values()) == {"default"}
    assert reset.thresholds.values["pace_drawdown"] == SPECS["pace_drawdown"].default
    assert _stored(db_path, SECOND_MARKET) == {"global": {}, "market": {}}


def test_a_reset_for_one_market_falls_back_to_the_global_values(
    registry: Registry, db_path: Path, second_series: str
) -> None:
    """A market reset is not a global reset: the global row survives and the market reads it."""
    connection = connect(db_path)
    try:
        init_db(connection)
        store.upsert_rule_threshold(connection, series_id=None, name="pace_drawdown", value=0.2)
        store.upsert_rule_threshold(
            connection, series_id=second_series, name="pace_recovery", value=0.8
        )
    finally:
        connection.close()
    client = _client(registry, db_path)

    response = client.post("/api/settings/thresholds/reset", params={"market": second_series})

    assert response.status_code == 200
    reset = ThresholdsResetOut.model_validate(response.json())
    assert reset.market == second_series
    assert reset.removed == 1
    assert reset.thresholds.sources["pace_recovery"] == "default"
    assert reset.thresholds.sources["pace_drawdown"] == "global"
    assert reset.thresholds.values["pace_drawdown"] == 0.2
    assert _stored(db_path)["global"] == {"pace_drawdown": 0.2}


def test_a_reset_with_nothing_stored_removes_nothing(
    registry: Registry, db_path: Path, conn: sqlite3.Connection
) -> None:
    """Asking for defaults when there are no overrides is satisfied, not an error.

    ``conn`` is requested for its side effect — it creates and initialises the file, so this test
    exercises "a writable database with no rows", which is a different state from the absent file
    another test refuses.
    """
    response = _client(registry, db_path).post("/api/settings/thresholds/reset")

    assert response.status_code == 200
    assert ThresholdsResetOut.model_validate(response.json()).removed == 0


def test_a_reset_invalidates_the_analysis_cache(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """A reset changes every resolved set, so it clears the cache like a write does."""
    app = _app(registry, db_path)
    client = TestClient(app)
    cache = _cache(app)
    assert client.get(f"/api/markets/{seeded}/pace").status_code == 200
    assert len(cache) == 1

    assert client.post("/api/settings/thresholds/reset").status_code == 200

    assert len(cache) == 0


def test_an_unknown_market_reset_is_a_404(registry: Registry, db_path: Path) -> None:
    """The scope selector is validated by the same refusal a read uses."""
    response = _client(registry, db_path).post(
        "/api/settings/thresholds/reset", params={"market": "not_a_market"}
    )

    assert response.status_code == 404
    assert "not_a_market" in response.json()["detail"]


# --- wiring, and the write-connection honesty latch -------------------------------------------


def test_the_three_settings_routes_exist_on_the_app(registry: Registry, db_path: Path) -> None:
    """The router is registered, so the paths are reachable rather than merely importable.

    Read off the app's OpenAPI document rather than by walking ``app.routes``: this FastAPI version
    keeps an included router as one ``_IncludedRouter`` entry, so a route walk sees the *inclusion*
    and
    not the paths inside it. The schema it serves is the contract a client reads, which is the right
    thing for this assertion to be about anyway.
    """
    paths = _app(registry, db_path).openapi()["paths"]

    assert set(paths["/api/settings"]) == {"get"}
    assert set(paths["/api/settings/thresholds"]) == {"put"}
    assert set(paths["/api/settings/thresholds/reset"]) == {"post"}


def test_a_put_against_a_missing_database_is_a_409_and_creates_nothing(
    registry: Registry, tmp_path: Path
) -> None:
    """The write routes never answer from ``get_connection``'s in-memory stand-in.

    A 200 from a schema'd in-memory database would be a lie with a short life: the row would vanish
    with the connection, and the response would have said ``global``. The fix is named instead, and
    the file is asserted absent — the route wrote nothing, anywhere.
    """
    absent = tmp_path / "never-ingested" / "market.db"
    client = TestClient(_app(registry, absent))

    response = client.put("/api/settings/thresholds", json={"values": REWEIGHTING})

    assert response.status_code == 409
    assert "make ingest" in response.json()["detail"]
    assert not absent.exists()


def test_a_put_against_a_database_without_the_table_is_a_409_naming_the_fix(
    registry: Registry, tmp_path: Path
) -> None:
    """A file from before phase 4 is refused rather than migrated by a request."""
    path = tmp_path / "market.db"
    connection = connect(path)
    try:
        init_db(connection)
        connection.execute("DROP TABLE rule_threshold")
    finally:
        connection.close()
    client = TestClient(_app(registry, path))

    response = client.put("/api/settings/thresholds", json={"values": REWEIGHTING})

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "rule_threshold" in detail
    assert "make" in detail


def test_a_market_write_for_a_market_with_no_series_row_is_a_409_not_a_500(
    registry: Registry, db_path: Path
) -> None:
    """``rule_threshold.series_id`` is a foreign key, so a failure is a refusal, not a 500.

    The registry knows the slug, so this is not the 404 case: the market exists conceptually and has
    never been ingested, which is exactly the shape a database has before its first refresh of that
    series. The message says the market and the command that fixes it.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
    finally:
        connection.close()
    client = _client(registry, db_path)

    response = client.put(
        "/api/settings/thresholds",
        params={"market": SECOND_MARKET},
        json={"values": {"pace_drawdown": 0.2}},
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert SECOND_MARKET in detail
    assert "make ingest" in detail


def test_every_settings_payload_dumps_without_a_non_finite_float(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """``allow_nan=False`` is what Starlette does, so this is the 500 the finite guard prevents."""
    client = _client(registry, db_path)
    bodies: list[Any] = [
        client.get("/api/settings").json(),
        client.put("/api/settings/thresholds", json={"values": REWEIGHTING}).json(),
        client.post("/api/settings/thresholds/reset").json(),
    ]

    for body in bodies:
        assert json.dumps(body, allow_nan=False)


def _typed_payloads(registry: Registry, db_path: Path) -> Iterator[object]:
    """Yield each write response as its own model, so a shape change fails here."""
    client = _client(registry, db_path)
    yield ThresholdsWrittenOut.model_validate(
        client.put("/api/settings/thresholds", json={"values": REWEIGHTING}).json()
    )
    yield ThresholdsResetOut.model_validate(client.post("/api/settings/thresholds/reset").json())


def test_the_write_answers_are_their_own_models(
    registry: Registry, db_path: Path, seeded: str
) -> None:
    """Both write responses validate against the models ``schemas.py`` declares for them."""
    payloads = list(_typed_payloads(registry, db_path))

    assert [type(payload).__name__ for payload in payloads] == [
        "ThresholdsWrittenOut",
        "ThresholdsResetOut",
    ]
    for payload in payloads:
        assert isinstance(payload, (ThresholdsWrittenOut, ThresholdsResetOut))
        assert len(payload.thresholds.values) == len(SPECS)
