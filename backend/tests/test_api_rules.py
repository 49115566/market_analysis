"""The episodes, pace and backtest routes, and the cache's new fifth key dimension.

Three routes, one claim each, and one shared rule: **the route is the pipeline**. Every equality in
this module is against a real :func:`~app.analysis.cli.run_analyze` call over the same database —
never a hand-written expectation — because a payload that agrees decoratively today is what plan D1
forbids and no other test would notice it drifting.

What each half pins:

* **``/episodes``** returns the pipeline's own table, matched **by peak date rather than by index**,
  so an ordering difference cannot pass as agreement. ``both=true`` returns the other crash
  definition's table in one response — and, having run it as an ordinary request under a replaced
  view, the same numbers a standalone request for that definition returns. Phase 3's decisive datum
  (``bitcoin`` has no episodes at ``k=2.0`` and some at ``k=1.0``) is reproduced through the API.
* **``/pace``** carries both reads with every :class:`~app.analysis.pace.RuleInput`'s seven fields
  and the ``ResolvedThresholds`` they were computed from, once, on the envelope. A threshold edit
  moves a *band* here — the assertion M3's own docstring deferred to this milestone — and it is
  proved to be a genuinely different cache key rather than only a different payload.
* **``/backtest``** answers in both modes with ``in_sample`` and the assumptions block always
  present, refuses what the analysis layer refuses with the analysis layer's own wording, and is
  cheap on a repeat: the second identical POST is served from one cache entry, which is asserted by
  counting entries *and* hits rather than by timing anything.
* **The wall-clock ceiling** is the one number in this module, and it is deliberately about the
  *contributions* mode on ``sp500``. Plan §2.5 measures that at 4.8 s and the lump-sum path at
  35.4 s, so a ceiling far above the first and far below the second catches a regression toward the
  second without putting 35 s into a suite whose baseline is 113.7 s. The lump-sum mode is covered
  on ``bitcoin`` (0.84 s), where it is the same code path at a fraction of the cost.

The fast cases run on a **synthetic** monthly series seeded straight into the store, the shape
``test_api_series.py`` uses; the ones that need real history — episodes worth counting, a pace score
that moves a band, a backtest with 24 833 points — use one module-scoped ingest of the committed
bundle (3.5 s), the same fixture M3 and M2 build.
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

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.backtest import WARNING_IN_SAMPLE
from app.analysis.cli import BacktestRequest, run_analyze
from app.analysis.pace import PACE_INPUT_NAMES, URGENCY_INPUT_NAMES
from app.analysis.settings import AnalysisResult
from app.api.cache import AnalysisCache
from app.api.rules import BacktestIn
from app.api.schemas import (
    BacktestResponse,
    EpisodesResponse,
    PaceResponse,
    SeriesViewQuery,
)
from app.db import connect, init_db
from app.ingest import store
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.main import create_app
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

MANIFEST_PATH = DEFAULT_REFERENCE_ROOT / "manifest.json"

# A fixed clock, so nothing in this module depends on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The one context series in the registry: ``measure: yield``, so every rule route must refuse it.
YIELD_SERIES = "tnx"

# The synthetic series: 36 month-ends, the shape ``test_api_series.py`` and ``test_api_schemas.py``
# seed. ``sp500`` is the conftest fixture's series, so the seeded row is the one the routes find.
FIRST_MONTH = dt.date(2016, 1, 1)
MONTH_COUNT = 36

# The wall-clock ceiling for one **contributions** backtest on ``sp500``, cold cache. Plan §2.5
# measures the mode at 4.8 s and the lump-sum path at 35.4 s on the build machine, so 30 s is about
# six times the observed value — room for a loaded box, none for the lump-sum path, which is what
# this ceiling exists to keep out of a request. Follows the house precedent set by
# ``test_analysis_end_to_end``: a measured value in the comment, and a ceiling an order of magnitude
# above it rather than a tight bound that fails on a busy machine.
CONTRIBUTIONS_CEILING_SECONDS = 30.0

# The contributions backtest the equality test drives. Deliberately not the defaults, so a body
# that quietly ignored a term would still be *a* valid run and only the equality tests would notice.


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
    """Return a rising, then falling, then flat path — shape for an episode and both reads."""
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
    path = tmp_path_factory.mktemp("rules") / "market.db"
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
    """Build an app over ``db_path``, which is where the per-app cache and connection come from."""
    return create_app(registry=registry, db_path=db_path)


def _copy_database(source: Path, target: Path) -> Path:
    """Copy ``source`` to ``target`` through SQLite's backup API and return ``target``.

    A test that edits a threshold must not edit the module-scoped bundle every other test reads, and
    a plain ``shutil.copy`` of a WAL-mode database can miss a not-yet-checkpointed page. ``backup``
    is the API that copies a consistent database, and 9.6 MB costs milliseconds against a second
    ingest's 3.5 s.
    """
    origin = connect(source)
    try:
        copy = sqlite3.connect(target)
        try:
            origin.backup(copy)
        finally:
            copy.close()
    finally:
        origin.close()
    return target


def _client(app: FastAPI) -> TestClient:
    """Return a client for ``app``; the app is kept so a test can reach its cache."""
    return TestClient(app)


def _cache(app: FastAPI) -> AnalysisCache:
    """Return the app's own analysis cache, typed once."""
    cache: AnalysisCache = app.state.analysis_cache
    return cache


@pytest.fixture(scope="module")
def bundle_app(bundle_db: Path, registry: Registry) -> FastAPI:
    """Build one app over the ingested bundle, shared by this module's history-backed tests."""
    return _wired(registry, bundle_db)


@pytest.fixture(scope="module")
def bundle_client(bundle_app: FastAPI) -> Iterator[TestClient]:
    """Yield a client over the bundle app, closed afterwards."""
    with TestClient(bundle_app) as client:
        yield client


# --- route equals pipeline -------------------------------------------------------------------


def _pipeline(
    registry: Registry,
    db_path: Path,
    series_id: str,
    params: dict[str, str],
    *,
    backtest: BacktestRequest | None = None,
) -> AnalysisResult[Any]:
    """Run the pipeline directly under the view ``params`` describes, as the route should.

    The query string is parsed by the same model the route uses — ``SeriesViewQuery`` — rather than
    hand-built, so the comparison cannot be won by a second spelling of the view.
    """
    query = SeriesViewQuery.model_validate(params)
    connection = connect(db_path)
    try:
        return run_analyze(
            registry, connection, series_id=series_id, view=query.to_view(), backtest=backtest
        )
    finally:
        connection.close()


EPISODE_VIEWS: dict[str, dict[str, str]] = {
    "default": {},
    "volatility": {"crash": "volatility", "volatility_k": "1.5"},
    "flat-threshold": {"crash": "percentage", "crash_threshold": "0.15"},
    "window": {"start": "1990-01-01", "end": "2015-12-31"},
}


@pytest.mark.parametrize("params", EPISODE_VIEWS.values(), ids=EPISODE_VIEWS.keys())
def test_the_episodes_route_returns_the_pipelines_own_table(
    bundle_client: TestClient, bundle_db: Path, registry: Registry, params: dict[str, str]
) -> None:
    """The payload equals ``EpisodesResponse.from_result(run_analyze(...))``, field for field.

    Plan D1's named assertion for this route. ``bitcoin`` is the series because it is the cheapest
    analysable one in the bundle (plan §2.5 measures 63 ms) and because it has episodes under both
    definitions, so every view here is a real table rather than two empty lists agreeing.
    """
    response = bundle_client.get("/api/markets/bitcoin/episodes", params=params)

    assert response.status_code == 200
    expected = EpisodesResponse.from_result(
        _pipeline(registry, bundle_db, "bitcoin", params)
    ).model_dump(mode="json")
    assert response.json() == expected


def test_the_pace_route_returns_the_pipelines_own_reads(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """The payload equals ``PaceResponse.from_result(run_analyze(...))``, field for field."""
    response = bundle_client.get("/api/markets/bitcoin/pace")

    assert response.status_code == 200
    expected = PaceResponse.from_result(_pipeline(registry, bundle_db, "bitcoin", {})).model_dump(
        mode="json"
    )
    assert response.json() == expected


def test_the_synthetic_series_answers_all_three_routes(
    seeded: str, registry: Registry, db_path: Path
) -> None:
    """The cheap half: one seeded series answers every route, and each equals the pipeline.

    Run on the synthetic month-end path so a route's plumbing is proved without paying for the
    bundle's history — the shape M3's fast half uses. The contributions mode on 36 observations is
    milliseconds, which is why the module can afford all three routes here and spend its budget on
    ``sp500`` only for the ceiling.
    """
    app = _wired(registry, db_path)
    client = _client(app)

    episodes = client.get(f"/api/markets/{seeded}/episodes")
    pace = client.get(f"/api/markets/{seeded}/pace")
    body = {"mode": "contributions"}
    backtest = client.post(f"/api/markets/{seeded}/backtest", json=body)

    assert episodes.status_code == pace.status_code == backtest.status_code == 200
    assert episodes.json() == EpisodesResponse.from_result(
        _pipeline(registry, db_path, seeded, {})
    ).model_dump(mode="json")
    assert pace.json() == PaceResponse.from_result(
        _pipeline(registry, db_path, seeded, {})
    ).model_dump(mode="json")
    request = BacktestIn.model_validate(body).to_request()
    assert backtest.json() == BacktestResponse.from_result(
        _pipeline(registry, db_path, seeded, {}, backtest=request), request=request
    ).model_dump(mode="json")
    assert episodes.json()["episodes"], "the synthetic path falls 40 %, so it has one episode"


@pytest.mark.parametrize("mode", ["contributions", "lump_sum"])
def test_the_backtest_route_returns_the_pipelines_own_run(
    bundle_client: TestClient, bundle_db: Path, registry: Registry, mode: str
) -> None:
    """The payload equals ``BacktestResponse.from_result(run_analyze(...))`` for each mode.

    ``bitcoin`` again: plan §2.5 measures its lump-sum run at 0.84 s against ``sp500``'s 35.4 s, and
    the claim being tested — that the route is the pipeline — is mode- and market-independent.
    """
    body = {
        "mode": mode,
        "start": "2015-01-02",
        "lump_sum_date": "2015-01-02",
    }
    response = bundle_client.post("/api/markets/bitcoin/backtest", json=body)

    assert response.status_code == 200
    request = BacktestIn.model_validate(body).to_request()
    expected = BacktestResponse.from_result(
        _pipeline(registry, bundle_db, "bitcoin", {}, backtest=request), request=request
    ).model_dump(mode="json")
    assert response.json() == expected


# --- episodes --------------------------------------------------------------------------------


def test_the_episode_table_is_the_pipelines_matched_by_peak_date(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """Every episode pairs with the pipeline's by ``peak_date``, not by position.

    The stronger comparison: two tables in a different order are the same episodes, and an
    index-wise assertion would call that a failure while missing a genuinely wrong pairing at a
    shared index. The other seven fields are compared too, so a route that carried a peak date and
    dropped a trough would not pass.
    """
    response = bundle_client.get("/api/markets/sp500/episodes")

    assert response.status_code == 200
    payload = response.json()
    expected = _pipeline(registry, bundle_db, "sp500", {}).payload.episodes
    by_peak = {episode["peak_date"]: episode for episode in payload["episodes"]}
    assert len(by_peak) == len(payload["episodes"]) == len(expected) > 0
    for episode in expected:
        observed = by_peak[episode.peak_date.isoformat()]
        assert observed["trough_date"] == episode.trough_date.isoformat()
        assert observed["recovery_date"] == (
            None if episode.recovery_date is None else episode.recovery_date.isoformat()
        )
        assert observed["depth"] == pytest.approx(episode.depth)
        assert observed["peak_to_trough_days"] == episode.peak_to_trough_days
        assert observed["underwater_days"] == episode.underwater_days
        assert observed["recovered"] is episode.recovered


def test_exactly_one_crash_definition_is_echoed(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """``threshold`` and ``volatility_k`` are never both set and never both null.

    The pair is what makes an episode table reproducible, so a response carrying neither — or both —
    would leave a reader unable to say which definition produced the rows.
    """
    for params in ({}, {"crash": "volatility", "volatility_k": "1.5"}):
        payload = bundle_client.get("/api/markets/sp500/episodes", params=params).json()
        set_fields = [payload["threshold"] is not None, payload["volatility_k"] is not None]
        assert set_fields.count(True) == 1, params


@pytest.mark.parametrize(("k", "expected_count"), [("1.0", True), ("2.0", False)])
def test_the_volatility_definition_reproduces_phase_threes_datum(
    bundle_client: TestClient, bundle_db: Path, registry: Registry, k: str, expected_count: bool
) -> None:
    """``bitcoin`` has episodes at ``k=1.0`` and none at ``k=2.0``, through the API.

    Phase 3's decisive datum, restated as a route assertion: at 55 % annualised volatility a
    two-sigma threshold is 1.10, and a fall can be at most 100 % of the peak — so the definition is
    correctly unreachable rather than the data being empty. The pipeline is asked the same question
    beside it, so this cannot pass by both sides being broken in the same way.
    """
    response = bundle_client.get(
        "/api/markets/bitcoin/episodes", params={"crash": "volatility", "volatility_k": k}
    )

    assert response.status_code == 200
    assert bool(response.json()["episodes"]) is expected_count
    assert (
        bool(
            _pipeline(
                registry, bundle_db, "bitcoin", {"crash": "volatility", "volatility_k": k}
            ).payload.episodes
        )
        is expected_count
    )


def test_both_definitions_in_one_response_match_what_each_would_return_alone(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """``?both=true`` carries the other definition's table, equal to a standalone request's.

    That equality is the whole argument for computing the alternate as a second ``run_analyze``
    rather than rebuilding the series locally: whatever the standalone route returns is what the
    alternate *is*, by construction rather than by a duplicated order agreeing with itself.
    """
    both = bundle_client.get("/api/markets/sp500/episodes", params={"both": "true"})
    volatility = bundle_client.get("/api/markets/sp500/episodes", params={"crash": "volatility"})

    assert both.status_code == 200
    assert volatility.status_code == 200
    payload = both.json()
    assert payload["alternate"] is not None
    assert payload["threshold"] is not None
    assert payload["alternate"]["volatility_k"] is not None
    assert payload["alternate"]["threshold"] is None
    assert payload["alternate"]["episodes"] == volatility.json()["episodes"]
    assert payload["alternate"]["volatility_k"] == volatility.json()["volatility_k"]
    # The primary table is unchanged by having asked for both.
    alone = bundle_client.get("/api/markets/sp500/episodes").json()
    assert payload["episodes"] == alone["episodes"]
    assert payload["alternate"]["episodes"] != payload["episodes"]


def test_both_omitted_means_no_alternate(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """The default is one definition, so a caller that does not switch pays for one run."""
    payload = bundle_client.get("/api/markets/sp500/episodes").json()

    assert payload["alternate"] is None


def test_both_false_is_the_same_as_omitting_it(bundle_client: TestClient) -> None:
    """``?both=false`` is the default spelled out, not a third behaviour."""
    omitted = bundle_client.get("/api/markets/sp500/episodes").json()
    explicit = bundle_client.get("/api/markets/sp500/episodes", params={"both": "false"}).json()

    assert explicit == omitted


def test_the_alternate_is_a_separate_cache_entry_under_the_replaced_view(
    bundle_db: Path, registry: Registry
) -> None:
    """Asking for both costs two entries; asking again costs two hits and no new entry.

    The assertion that ``both`` is a payload selector rather than a computation: it must not appear
    in a key of its own, so what the alternate occupies is exactly the replaced view's entry — the
    same one a standalone ``?crash=volatility`` request would occupy.

    A fresh app, so the counts are this test's own: the shared ``bundle_app``'s cache is warm from
    the tests above, and one entry per (series, view, thresholds, fingerprint, backtest) is exactly
    what makes a shared counter unreadable.
    """
    app = _wired(registry, bundle_db)
    client = _client(app)
    cache = _cache(app)
    assert len(cache) == 0

    first = client.get("/api/markets/sp500/episodes", params={"both": "true"})
    second = client.get("/api/markets/sp500/episodes", params={"both": "true"})

    assert first.status_code == second.status_code == 200
    assert len(cache) == 2
    assert cache.stats() == (2, 2)
    assert first.json() == second.json()
    # And the standalone request for that definition is a hit on the alternate's own entry.
    alone = client.get("/api/markets/sp500/episodes", params={"crash": "volatility"})
    assert alone.status_code == 200
    assert len(cache) == 2
    assert alone.json()["episodes"] == first.json()["alternate"]["episodes"]


# --- pace ------------------------------------------------------------------------------------


def test_the_pace_route_carries_both_reads_with_every_rule_input_field(
    bundle_client: TestClient, bundle_db: Path, registry: Registry
) -> None:
    """Both reads, every input, all seven fields each, and the thresholds echoed once.

    Phase 7's requirement made mechanical: a band without its breakdown is a number a reader has to
    trust, and every one of the seven fields is part of the arithmetic that produced it. The
    thresholds are asserted to sit on the envelope and *not* inside either read, which is what keeps
    the two reads and the echoed set from disagreeing (plan R7).
    """
    response = bundle_client.get("/api/markets/sp500/pace")

    assert response.status_code == 200
    payload = response.json()
    expected = _pipeline(registry, bundle_db, "sp500", {}).payload
    for name, read in (("pace", expected.pace), ("urgency", expected.urgency)):
        assert read is not None
        assert [entry["name"] for entry in payload[name]["inputs"]] == [
            rule_input.name for rule_input in read.inputs
        ]
        for entry in payload[name]["inputs"]:
            assert set(entry) == {
                "name",
                "value",
                "threshold",
                "comparison",
                "fired",
                "weight",
                "known",
            }
        assert "thresholds" not in payload[name]
    assert [entry["name"] for entry in payload["pace"]["inputs"]] == list(PACE_INPUT_NAMES)
    assert [entry["name"] for entry in payload["urgency"]["inputs"]] == list(URGENCY_INPUT_NAMES)
    assert set(payload["thresholds"]["values"]) >= {"pace_cut_1", "urgency_cut_1", "pace_drawdown"}
    assert len(payload["thresholds"]["values"]) == 21


def test_an_urgency_cut_edit_moves_a_band_and_grows_the_cache(
    bundle_db: Path, registry: Registry, tmp_path: Path
) -> None:
    """A threshold edit changes the band the pace route reports, and is a different key.

    The assertion M3's ``test_a_threshold_edit_changes_the_envelope_and_the_key`` explicitly
    deferred here: on ``/stats`` a rule threshold only shows in the envelope, because the eighteen
    statistics do not read one. ``/pace`` is where it lands — ``sp500``'s urgency score is 0.5,
    which is ``trim_faster`` under the defaults and ``trim_slowly`` once ``urgency_cut_2`` moves
    above it.

    ``len(cache) == 2`` is the half that separates "the key changed" from "the cache happened to
    miss": the old entry is still resident under the old thresholds, which is exactly the state plan
    R7 says an explicit ``invalidate`` bounds and an LRU eventually drops.

    Run against a **copy** of the bundle: this test writes a threshold row, and the module-scoped
    ``bundle_db`` is read by every other test here.
    """
    database = _copy_database(bundle_db, tmp_path / "threshold.db")
    app = _wired(registry, database)
    client = _client(app)
    cache = _cache(app)

    before = client.get("/api/markets/sp500/pace")
    assert before.status_code == 200
    assert before.json()["urgency"]["band_cut"] == 0.5
    assert before.json()["thresholds"]["sources"]["urgency_cut_2"] == "default"
    assert len(cache) == 1

    connection = connect(database)
    try:
        store.upsert_rule_threshold(connection, series_id=None, name="urgency_cut_2", value=0.6)
    finally:
        connection.close()

    after = client.get("/api/markets/sp500/pace")
    assert after.status_code == 200
    assert after.json()["urgency"]["band_cut"] == 0.25
    assert after.json()["urgency"]["band"] != before.json()["urgency"]["band"]
    assert after.json()["urgency"]["score"] == before.json()["urgency"]["score"]
    assert after.json()["thresholds"]["sources"]["urgency_cut_2"] == "global"
    assert len(cache) == 2


def test_the_yield_series_is_a_409_naming_the_reason(bundle_client: TestClient) -> None:
    """``tnx`` is refused as *data* on both rule reads, with the sentence that says why.

    Asserted on the word "yield" as well as the status, because a 409 that carried a generic message
    would pass a status-only assertion while telling a caller nothing. This is also the assertion
    that the routes reach ``NotAnalysable`` before ``PaceResponse.from_result``'s own
    ``ValueError``.
    """
    for route in ("pace", "episodes"):
        response = bundle_client.get(f"/api/markets/{YIELD_SERIES}/{route}")
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert "yield" in detail
        assert response.status_code != 422


# --- backtest --------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["contributions", "lump_sum"])
def test_every_mode_always_carries_the_in_sample_label_and_the_assumptions(
    bundle_client: TestClient, bundle_db: Path, registry: Registry, mode: str
) -> None:
    """``in_sample`` is ``true``, the caveat is present and first among the backtest's own lines.

    The three things plan D13 makes non-negotiable, in both modes and in one test, because a label
    present in one mode and absent in the other is the failure a per-mode test would let through.
    ``sp500`` for contributions (4.8 s) and ``bitcoin`` for lump sum (0.84 s); the costly lump sum
    on ``sp500`` is deliberately not in the tier.

    **Where the caveat sits, stated honestly.** The envelope's ``warnings`` are the *pipeline's*
    whole list, so the series' stored flags and any truncation line come before the backtest's
    block; within that block the analysis layer puts the in-sample line first and the assumptions
    second, always (``backtest._warnings``). Asserting ``warnings[0]`` would therefore be asserting
    something the pipeline never promised — it passes on a series with no flags and fails on
    ``sp500``, which has a stored ``long_gap``. What D13 actually guarantees is that the line is
    *there*, immediately before the terms, in either mode. The expected order is read off the
    pipeline rather than restated here.
    """
    series_id = "sp500" if mode == "contributions" else "bitcoin"
    body = {"mode": mode, "start": "2010-01-04", "lump_sum_date": "2010-01-04"}

    response = bundle_client.post(f"/api/markets/{series_id}/backtest", json=body)

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == mode
    assert payload["in_sample"] is True
    assert payload["assumptions"] == {
        "monthly_amount": 200.0,
        "lump_sum_amount": 10_000.0,
        "fee_rate": 0.0,
        "slippage_rate": 0.0,
        "tax_rate": 0.0,
        "cash_return": 0.0,
        "fill": "daily_close",
    }
    assert payload["summary"]["final_value"] is not None

    request = BacktestIn.model_validate(body).to_request()
    expected = _pipeline(registry, bundle_db, series_id, {}, backtest=request).warnings
    assert payload["warnings"] == list(expected)
    assert WARNING_IN_SAMPLE in payload["warnings"]
    position = payload["warnings"].index(WARNING_IN_SAMPLE)
    assert payload["warnings"][position + 1].startswith("assumptions:")
    # No assumptions line anywhere before the label, so the two can never be printed out of order.
    assert not any(line.startswith("assumptions:") for line in payload["warnings"][:position])


def test_the_three_curve_axes_are_aligned(bundle_client: TestClient) -> None:
    """``dates``, ``rule_values`` and ``baseline_values`` are one length and ascending.

    ``BacktestResponse`` refuses both mistakes at construction, so this asserts the route hands it a
    real triple rather than that the model can be trusted — and that neither curve was decimated,
    which is the one thing the model cannot say.
    """
    response = bundle_client.post("/api/markets/bitcoin/backtest", json={"mode": "contributions"})

    assert response.status_code == 200
    payload = response.json()
    lengths = {
        len(payload["dates"]),
        len(payload["rule_values"]),
        len(payload["baseline_values"]),
    }
    assert len(lengths) == 1
    assert lengths.pop() > 2
    dates = [dt.date.fromisoformat(day) for day in payload["dates"]]
    assert dates == sorted(set(dates))


def test_a_lump_sum_without_a_date_is_a_422_in_the_analysis_layers_words(
    bundle_client: TestClient,
) -> None:
    """The refusal is the pipeline's sentence, not pydantic's echo of the body.

    This is the assertion that the terms are built in the route: a ``ValueError`` raised inside a
    validator would answer in pydantic's error format, and the message explaining *why* a lump sum
    needs a date would be replaced by ``{"type": "missing", "loc": ["body", ...]}``.
    """
    response = bundle_client.post("/api/markets/bitcoin/backtest", json={"mode": "lump_sum"})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, str)
    assert "lump-sum" in detail
    assert "date" in detail


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"mode": "contributions", "tax_rate": 0.25}, "tax_rate"),
        ({"mode": "contributions", "fee_rate": -0.01}, "fee_rate"),
        ({"mode": "contributions", "slippage_rate": -0.01}, "slippage_rate"),
        ({"mode": "contributions", "cash_return": -0.01}, "cash_return"),
        ({"mode": "contributions", "monthly_amount": 0.0}, "monthly_amount"),
        (
            {"mode": "lump_sum", "lump_sum_date": "2015-01-02", "lump_sum_amount": 0.0},
            "lump_sum_amount",
        ),
    ],
    ids=["tax", "fee", "slippage", "cash", "amount", "lump-amount"],
)
def test_a_refused_term_is_a_422_naming_the_term(
    bundle_client: TestClient, body: dict[str, Any], expected: str
) -> None:
    """Each refusal is a 422 whose ``detail`` is the analysis layer's sentence naming the field."""
    response = bundle_client.post("/api/markets/bitcoin/backtest", json=body)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, str)
    assert expected in detail


def test_a_date_past_the_last_observation_is_refused(bundle_client: TestClient) -> None:
    """A lump sum after the last bar has no bar to invest at, so it is a 422, not a truncation.

    The analysis layer's ``_entry_position`` names the last observation; carrying that message
    through unchanged is the point, because a caller who asked for a date the data cannot honour
    needs to see *when* the data ends.
    """
    response = bundle_client.post(
        "/api/markets/bitcoin/backtest",
        json={"mode": "lump_sum", "lump_sum_date": "2099-01-02"},
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, str)
    assert "2099-01-02" in detail


def test_an_outsider_mode_is_a_422_naming_the_body_field(bundle_client: TestClient) -> None:
    """The mode is a closed vocabulary, refused at the type level with a locator on ``body``."""
    response = bundle_client.post("/api/markets/bitcoin/backtest", json={"mode": "day_trading"})

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["body", "mode"]


def test_a_non_finite_amount_is_a_422_rather_than_a_500(bundle_client: TestClient) -> None:
    """``NaN`` in a body is a caller error: refused with a locator, never reaching a curve.

    JSON has no literal for ``NaN``, so the value arrives as a string — which is exactly the shape a
    hand-written client produces and the one ``FiniteQueryFloat`` exists to refuse.
    """
    response = bundle_client.post(
        "/api/markets/bitcoin/backtest",
        content=json.dumps({"mode": "contributions", "monthly_amount": "NaN"}),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["body", "monthly_amount"]


def test_an_unknown_slug_is_a_404_naming_the_registrys_ids(bundle_client: TestClient) -> None:
    """Refused by ``require_entry`` before the body is read, so never a 422 about terms."""
    response = bundle_client.post(
        "/api/markets/not_a_market/backtest", json={"mode": "contributions"}
    )

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "not_a_market" in detail
    assert "sp500" in detail


def test_the_yield_series_is_a_409_for_a_backtest(bundle_client: TestClient) -> None:
    """No curve is fabricated for a yield: the same 409 both rule reads earn."""
    response = bundle_client.post(
        f"/api/markets/{YIELD_SERIES}/backtest", json={"mode": "contributions"}
    )

    assert response.status_code == 409
    assert "yield" in response.json()["detail"]


# --- the cache, through the backtest route ----------------------------------------------------


def test_the_same_post_twice_is_one_entry_and_one_hit(bundle_db: Path, registry: Registry) -> None:
    """A repeated POST runs the pipeline once, proved by the counters rather than by a clock.

    ``len(cache) == 1`` alone is consistent with a route that computes anyway and overwrites, while
    ``stats() == (1, 1)`` says the second request *read* the first one's answer. Better than timing
    it: a timing assertion on a 4.8 s operation either flakes on a loaded box or is set so wide that
    a real regression slips through, and this one has no threshold at all.

    ``bitcoin`` rather than ``sp500``: the claim is about the *route*'s cache behaviour, not about
    the one costly mode, and plan §2.5 measures bitcoin's contributions run at 0.37 s. The ceiling
    test below is where ``sp500`` is paid for, once.
    """
    app = _wired(registry, bundle_db)
    client = _client(app)
    cache = _cache(app)

    body = {"mode": "contributions", "start": "2015-01-02"}
    first = client.post("/api/markets/bitcoin/backtest", json=body)
    second = client.post("/api/markets/bitcoin/backtest", json=body)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert cache.stats() == (1, 1)
    assert len(cache) == 1


def test_two_bodies_differing_in_one_term_are_two_entries(
    bundle_db: Path, registry: Registry
) -> None:
    """The backtest request is in the key: a different ``monthly_amount`` is a different question.

    Without the fifth key field these two would collide on
    ``(series, view, thresholds, fingerprint)`` and the second request would be served the first
    one's curve — a wrong answer, not a slow one, which is why the field is required rather than
    defaulted.
    """
    app = _wired(registry, bundle_db)
    client = _client(app)
    cache = _cache(app)
    body = {"mode": "contributions", "start": "2015-01-02"}

    first = client.post("/api/markets/bitcoin/backtest", json={**body, "monthly_amount": 100.0})
    second = client.post("/api/markets/bitcoin/backtest", json={**body, "monthly_amount": 400.0})

    assert first.status_code == second.status_code == 200
    assert first.json() != second.json()
    assert first.json()["assumptions"]["monthly_amount"] == 100.0
    assert second.json()["assumptions"]["monthly_amount"] == 400.0
    assert len(cache) == 2


def test_a_backtest_and_a_plain_analysis_do_not_share_an_entry(
    bundle_db: Path, registry: Registry
) -> None:
    """One series and view, with and without a backtest, are two keys; the plain one is cheap.

    The collision the fifth field exists to prevent, stated the other way round: a ``/stats``
    request and a ``/backtest`` request must not answer each other, in either direction. The second
    ``/stats`` is the half that proves the plain entry survived beside the backtest one rather than
    being overwritten by it.
    """
    app = _wired(registry, bundle_db)
    client = _client(app)
    cache = _cache(app)

    stats = client.get("/api/markets/bitcoin/stats")
    backtest = client.post("/api/markets/bitcoin/backtest", json={"mode": "contributions"})
    stats_again = client.get("/api/markets/bitcoin/stats")

    assert stats.status_code == backtest.status_code == stats_again.status_code == 200
    assert stats.json() == stats_again.json()
    # The two payloads are distinguishable, so an entry shared between them could not go unnoticed.
    assert "statistics" in stats.json()
    assert "rule_values" in backtest.json()
    assert "statistics" not in backtest.json()
    assert len(cache) == 2
    assert cache.stats() == (1, 2)


# --- the wall-clock ceiling ------------------------------------------------------------------


def test_one_contributions_backtest_stays_under_the_ceiling(
    bundle_db: Path, registry: Registry
) -> None:
    """One cold contributions backtest for ``sp500`` finishes well under 30 s.

    Plan §2.5 measures the mode at 4.8 s and the lump-sum path at 35.4 s, so this ceiling is about
    six times the observed value: a loaded box cannot fail a correct implementation, while a
    regression toward the lump-sum cost — one that decided to recompute the rule per observation, or
    that quietly ran the wrong mode — fails the suite rather than the user's browser. The lump-sum
    path itself is deliberately *not* timed here: putting 35 s into a suite whose baseline is
    113.7 s
    would be a tax on every future milestone, and the guard's job is to keep that cost out of the
    request, not to pay it in the test.

    **A fresh app on purpose.** The cache is per-app, so no earlier test in the module can have
    warmed this key — and the fresh app is what makes a *pass* mean something, the way the hit
    counter above is what stops the same trick from faking one.
    """
    app = _wired(registry, bundle_db)
    client = _client(app)

    started = time.monotonic()
    response = client.post("/api/markets/sp500/backtest", json={"mode": "contributions"})
    elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert response.json()["mode"] == "contributions"
    assert len(response.json()["dates"]) > 1_000
    assert _cache(app).stats() == (0, 1)
    assert elapsed < CONTRIBUTIONS_CEILING_SECONDS, (
        f"one contributions backtest took {elapsed:.1f}s, over the "
        f"{CONTRIBUTIONS_CEILING_SECONDS:.0f}s ceiling — the lump-sum path measures 35.4 s, so "
        "this is the regression the ceiling exists to catch"
    )
