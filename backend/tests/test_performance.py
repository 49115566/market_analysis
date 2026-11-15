"""Every read route and both backtest modes, cold, over the committed bundle — measured and bounded.

One claim: **each request the browser can make against a full history answers inside a ceiling
documented beside its measured cost**, so a regression in cost is a red tier rather than a slow
browser, and the one genuinely expensive request is a recorded number rather than a silent outlier.

The numbers below were measured during this milestone's build, against the same committed bundle the
fixture ingests, with a **fresh app per call** (a fresh :class:`~app.api.cache.AnalysisCache`, so
every reading really is cold) on ``sp500``, the heaviest series in the registry at 24 833 bars:

==================================  ============  =========  =========  ==========
route                               cold          plan §1.1  ceiling    payload
==================================  ============  =========  =========  ==========
``GET /api/markets``                1.9 s         1.376 s    20 s       14 KiB
``GET /api/health``                 0.09 s        87 ms      5 s        6 KiB
``GET …/sp500/series``              1.2 s         1.097 s    15 s       745 KiB
``GET …/sp500/stats``               0.8 s         17 ms      10 s       2 KiB
``GET …/sp500/episodes?both=true``  1.9 s         442 ms     25 s       7 KiB
``GET …/sp500/peaks``               1.6 s         392 ms     20 s       16 KiB
``GET …/sp500/pace``                0.9 s         19 ms      10 s       3 KiB
``POST …/sp500/backtest`` (contrib) 4.0 s         4.346 s    30 s       595 KiB
``POST …/sp500/backtest`` (lump)    29 to 35 s    —          90 s       595 KiB
``GET /api/compare`` (2 markets)    1.0 s         —          15 s       1 173 KiB
``GET /api/compare`` (8 markets)    2.8 s         1.056 s    40 s       3 221 KiB
==================================  ============  =========  =========  ==========

**These readings share a machine with other work, and the spread is part of the record rather than a
detail swept up.** The contributions backtest measured 3.5 s in a quiet moment and 17.3 s with the
box's load average at 13 on 20 CPUs; the ingest itself took 9.7 s against the plan's 3.6 s. Every
ceiling is therefore set from the **slow** end of what was observed, not the median, and each one's
own comment quotes the figure it was set from. The plan's §1.1 column is quoted beside each row so a
reader can see which numbers the plan measured and which this box measured.

**Two rows disagree with §1.1 by more than a slower machine explains, and the reason is worth
stating.** §1.1 lists ``/stats`` at 17 ms and ``/pace`` at 19 ms in its "cold" column, which are
warm-*pipeline* numbers: nothing is cached for a series until an analysis has run, so a genuinely
cold ``/stats`` on ``sp500`` runs the 24 833-bar pipeline and costs most of a second. This module
measures with a fresh app per request — which is what "cold" has to mean for the claim to be worth
publishing, and what makes ``/pace`` a miss rather than a hit of the key ``/stats`` left behind — so
both are timed at their real cold cost and bounded at 10 s rather than at 5 s.

**The backtest is the finding, and it is recorded rather than optimised** (plan D7, Q4). A cold
contributions run is seconds against a next-slowest read route under three, and a lump-sum entered
at 2015-01-02 — the shape the browser actually sends, per ``frontend/src/api/client.test.ts``'s
recorded fixture — is **29 to 35 s across samples**, the most expensive request this app answers. It
is bounded at 90 s and left alone: the analysis layer's own backtests are hand-checked to close
within cents, the cache already makes a second identical run free (the backtest request is
:class:`~app.api.cache.AnalysisKey`'s fifth field), and reshaping a working path during a hardening
phase is what plan Q4 declines. The 90 s is the person's decision, taken in full view of its cost to
the tier: the house's ten-times band would have put it near 350 s and bounded nothing.

**A lump sum entered earlier is a cost cliff, not a slope.** The cost tracks the number of urgency
reads after the entry date, so a lump sum at ``1927-12-30`` makes roughly 1 190 of them and the same
request measures tens of seconds more. ``test_api_rules.py``'s module docstring records that shape
deliberately staying out of the tier, and this module does not add it back: what is timed is the
request the app makes.

**"Cold" is asserted, never assumed.** Every case compares the app's own
``analysis_cache.stats()`` against the count its table row declares, so a future refactor to a
shared client — after which ``/pace`` would silently measure a hit of ``/stats``' key and publish
a meaningless number — fails here loudly instead of passing quickly.

**One untimed warm-up runs first**, because otherwise the first timed route bounds the interpreter's
first SQLite open and the first payload validation rather than itself. It is one ``/api/health``
call on its own throwaway app, outside every measurement, and the ordering is stated here so nobody
has to guess whether it was an accident.

**What this file costs the tier.** The module-scoped ingest (one offline run over the committed
bundle) plus the two backtests dominate it, and the lump sum is the single largest item by design:
it is the worst case the milestone exists to bound, paid once per run rather than per request, and
the alternative — leaving the most expensive thing the app does unbounded — is the silent outlier
the milestone is titled after.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.pace import PACE_INPUT_NAMES, URGENCY_INPUT_NAMES
from app.api.cache import AnalysisCache
from app.api.compare import MAX_COMPARE_MARKETS, MIN_COMPARE_MARKETS
from app.db import connect, init_db
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.main import create_app
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

MANIFEST_PATH = DEFAULT_REFERENCE_ROOT / "manifest.json"

# A fixed clock, so nothing in this module depends on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The heaviest series in the registry, and therefore the one every ceiling is measured against.
HEAVIEST = "sp500"

# The eight longest **price** histories, which is what fills ``/compare`` to its cap. ``tnx`` is
# excluded deliberately: it stores ``measure: yield``, so the route answers 409 rather than a
# timing, and the cap case would fail on a refusal instead of on a cost. ``cpi_us`` is excluded
# because it is the cheapest history in the bundle (957 rows) and the reference series the ``real``
# view deflates by, so including it would measure a different question.
COMPARE_CAP = [
    "sp500",
    "nikkei_225",
    "dollar_index",
    "nasdaq_composite",
    "ftse_100",
    "treasuries_long",
    "bonds_aggregate",
    "russell_2000",
]

# The two markets the floor case compares: the heaviest history against the second-heaviest, so the
# smallest legal compare is still measured on real work rather than on two short series.
COMPARE_FLOOR = ["sp500", "nikkei_225"]

# The two bodies the browser sends, both from ``frontend/src/api/client.test.ts``'s recorded
# fixtures: the default view, with ``contributions`` carrying a start and ``lump_sum`` a date. See
# the module docstring on why the lump sum's entry date is a cost cliff rather than a detail.
CONTRIBUTIONS_BODY: dict[str, str] = {"mode": "contributions", "start": "2015-01-01"}
LUMP_SUM_BODY: dict[str, str] = {"mode": "lump_sum", "lump_sum_date": "2015-01-02"}

# How far a payload may move before it fails, as a fraction of the measured size. A band rather than
# an exact equality on purpose: a float re-rendering or a legitimate one-bar revision from a bundle
# rebuild must not be a red tier, while a route that grew a per-observation object — the regression
# these assertions exist for, and one a wall-clock ceiling cannot catch on a fast box — moves the
# byte count by far more than a tenth.
PAYLOAD_BAND = 0.10


# --- fixtures, copied from ``test_api_compare.py`` rather than imported ------------------------
#
# Test modules in this package are not importable as a package (there is no ``tests/__init__.py``),
# and every module that needs the bundle already carries its own copy of this fixture — including
# ``test_api_compare.py``, ``test_api_peaks.py`` and ``test_api_rules.py``. Following that beats
# inventing a shared conftest fixture that every module in the suite would then pay for.


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry, which is what every route reads its metadata from."""
    return load_registry()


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
    path = tmp_path_factory.mktemp("performance") / "market.db"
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


def _cache(app: FastAPI) -> AnalysisCache:
    """Return the app's own analysis cache, typed once."""
    cache: AnalysisCache = app.state.analysis_cache
    return cache


@pytest.fixture(scope="module", autouse=True)
def _warm_up(bundle_db: Path, registry: Registry) -> None:
    """Issue one untimed request first, so no ceiling bounds the interpreter's own warm-up.

    Without it the first timed route would also pay for the first SQLite open, the first payload
    validation and the first import of the analysis layer, and §1.1's ``/api/markets`` row is partly
    that cost. The call is asserted to succeed so a broken fixture fails here with one line rather
    than as an unexplained ``markets`` timing.
    """
    client = TestClient(_wired(registry, bundle_db))
    assert client.get("/api/health").status_code == 200


# --- what each payload must contain, so a fast refusal cannot pass as a fast route ------------


def _markets_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert the rail carries one row per registry entry, each with its stored health."""
    rows = payload["markets"]
    assert len(rows) == len(registry.entries), len(rows)
    assert all(row["health"] is not None for row in rows)


def _health_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert the report covers every series and names the newest bar the bundle holds."""
    assert payload["status"] == "ok"
    assert payload["as_of"] == _today().isoformat()
    assert len(payload["series"]) == len(registry.entries)


def _series_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert one point per stored bar of the heaviest series, on two axes of equal length."""
    dates, values = payload["dates"], payload["values"]
    assert len(dates) == len(values) > 20_000, len(dates)
    assert dates[0] == "1927-12-30", dates[0]


def _stats_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert the eighteen statistics came back, with the window they describe."""
    assert len(payload["statistics"]) == 18, len(payload["statistics"])
    assert payload["first_date"] < payload["last_date"]


def _episodes_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert both crash definitions were run: the primary table and the alternate one."""
    assert len(payload["episodes"]) > 0
    alternate = payload["alternate"]
    assert alternate is not None, "both=true must carry the other definition's table"
    assert len(alternate["episodes"]) > 0


def _peaks_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert a full year-by-year table and a high that is a level rather than ``None``."""
    assert payload["all_time_high"]["value"] is not None
    assert len(payload["peak_trough"]) > 90, len(payload["peak_trough"])


def _pace_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert both reads are present and measurable, each with the engine's own input names.

    The expected names come from :mod:`app.analysis.pace` rather than from a count written here, the
    idiom every route test in this suite follows: a hardcoded ``4`` would keep passing if the engine
    renamed an input, and this is the one place a reader can see the two are the same list.
    """
    assert payload["pace"]["band"] is not None
    assert payload["urgency"]["band"] is not None
    assert [row["name"] for row in payload["pace"]["inputs"]] == list(PACE_INPUT_NAMES)
    assert [row["name"] for row in payload["urgency"]["inputs"]] == list(URGENCY_INPUT_NAMES)


def _backtest_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert both curves were built over the whole history and the run is marked in-sample."""
    assert payload["in_sample"] is True
    dates = payload["dates"]
    assert len(dates) > 20_000, len(dates)
    assert len(payload["rule_values"]) == len(dates)
    assert len(payload["baseline_values"]) == len(dates)


def _compare_floor_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert the smallest legal compare really compared two histories."""
    assert len(payload["markets"]) == MIN_COMPARE_MARKETS
    assert len(payload["overlay"]) == MIN_COMPARE_MARKETS
    cells = payload["correlation"]["cells"]
    assert len(cells) == MIN_COMPARE_MARKETS
    assert all(len(row) == MIN_COMPARE_MARKETS for row in cells)


def _compare_cap_worked(payload: Mapping[str, Any], registry: Registry) -> None:
    """Assert the cap case compared every market it was given, on a full square matrix."""
    assert len(COMPARE_CAP) == MAX_COMPARE_MARKETS
    assert payload["markets"] == COMPARE_CAP
    assert len(payload["overlay"]) == MAX_COMPARE_MARKETS
    cells = payload["correlation"]["cells"]
    assert len(cells) == MAX_COMPARE_MARKETS
    assert all(len(row) == MAX_COMPARE_MARKETS for row in cells)


# --- the table: one row per timed request, each ceiling with its measured value beside it -----


@dataclasses.dataclass(frozen=True)
class Route:
    """One timed request: what to send, what it must answer, and the bound it must fit.

    ``cache`` is the ``(hits, misses)`` an *app built for this one call* must report
    afterwards — the number that makes "cold" a proved fact rather than a claim, and the one
    thing that would let a future shared client silently publish a hit's timing as a cold one.
    ``payload_bytes`` is the measured size the response must stay within :data:`PAYLOAD_BAND` of,
    and it is ``None`` for the routes whose size is already pinned by a shape assertion above.
    """

    method: Literal["GET", "POST"]
    path: str
    ceiling: float
    cache: tuple[int, int]
    check: Callable[[Mapping[str, Any], Registry], None]
    body: dict[str, str] | None = None
    payload_bytes: int | None = None


ROUTES: dict[str, Route] = {
    # Measured at 1.9 s median and 2.9 s worst of three cold calls (§1.1: 1.376 s). 20 s is seven
    # times the worst sample and ten times the median: room for a loaded box, and still far below
    # what asking the pipeline twice per entry on behalf of the rail's 21 badges would cost — which
    # is the regression this ceiling exists to catch.
    "markets": Route("GET", "/api/markets", 20.0, (0, 0), _markets_worked),
    # Measured at 0.09 s: three indexed reads and a join over 21 rows, and no analysis at all. The
    # 5 s here is fifty times that, which is stated rather than tidied: for a route this cheap the
    # real regression detectors are the ``(0, 0)`` above and the payload check (a change that made
    # the header's freshness read run the pipeline would show in both), and a tighter ceiling would
    # bound scheduling noise instead of a cost. It catches the gross case: a route that started
    # reading every series' full history.
    "health": Route("GET", "/api/health", 5.0, (0, 0), _health_worked),
    # Measured at 1.2 s cold (§1.1: 1.097 s), 745 KiB. 15 s is twelve times it. The regression it
    # catches is a second read of the same history: the curve is composed on a hit as well as a miss
    # (``app/api/cache``), so a composition that re-read the observations per point would land here.
    "series": Route(
        "GET",
        f"/api/markets/{HEAVIEST}/series",
        15.0,
        (0, 1),
        _series_worked,
        payload_bytes=762_986,
    ),
    # Measured at 0.8 s cold. §1.1 lists 17 ms for this route, which is a warm-pipeline number — see
    # the module docstring. 10 s bounds the cold run the pipeline actually costs at twelve times it,
    # and would still catch a second pipeline run added to the route.
    "stats": Route("GET", f"/api/markets/{HEAVIEST}/stats", 10.0, (0, 1), _stats_worked),
    # Measured at 1.9 s (§1.1: 442 ms), and it is the one read route that runs the pipeline twice —
    # ``both=true`` asks for the other crash definition as its own cache entry, which the ``(0, 2)``
    # above states. 25 s is thirteen times the measured value, and a third run added to the route
    # would breach it.
    "episodes": Route(
        "GET", f"/api/markets/{HEAVIEST}/episodes?both=true", 25.0, (0, 2), _episodes_worked
    ),
    # Measured at 1.6 s cold (§1.1: 392 ms; ``test_api_peaks.py`` measured 0.42 s and bounds it at
    # 5 s). 20 s here, because this box measures the same pipeline run several times slower than
    # that one did, and the ceiling follows this box's number rather than the other module's.
    "peaks": Route("GET", f"/api/markets/{HEAVIEST}/peaks", 20.0, (0, 1), _peaks_worked),
    # Measured at 0.9 s cold. §1.1 lists 19 ms, a warm-pipeline number; cold, this route runs the
    # same analysis ``/stats`` does. 10 s bounds that at eleven times the measurement.
    "pace": Route("GET", f"/api/markets/{HEAVIEST}/pace", 10.0, (0, 1), _pace_worked),
    # Measured at 3.5 s quiet and 17.3 s with the box at load 13; 4.0 s median of three (§1.1:
    # 4.346 s), 595 KiB. The ceiling **deliberately equals
    # ``test_api_rules.CONTRIBUTIONS_CEILING_SECONDS``**: one request bounded twice must not have
    # two answers, and a divergence would be a decision to take rather than a quiet edit. Note the
    # margin is thinner than the plan expected — 1.7x the worst sample against the plan's 4.3 s —
    # and it is recorded here rather than widened, because widening it is how a test is deleted.
    "backtest-contributions": Route(
        "POST",
        f"/api/markets/{HEAVIEST}/backtest",
        30.0,
        (0, 1),
        _backtest_worked,
        body=CONTRIBUTIONS_BODY,
        payload_bytes=609_761,
    ),
    # Measured at 29.0 s and 35.3 s on two cold calls, 595 KiB: the most expensive request this app
    # answers, and the one the milestone exists to surface. 90 s is about two and a half times the
    # worst sample, set by the person with the tier budget in view rather than by the house's
    # ten-times band, which at this cost would be near 350 s and would bound nothing. The cliff this
    # must not scale with is stated in the module docstring: an entry at 1927 costs tens of seconds
    # more.
    "backtest-lump-sum": Route(
        "POST",
        f"/api/markets/{HEAVIEST}/backtest",
        90.0,
        (0, 1),
        _backtest_worked,
        body=LUMP_SUM_BODY,
        payload_bytes=609_141,
    ),
    # Measured at 1.0 s median and 1.1 s worst of three, 1 173 KiB. ``/compare`` reads no cache at
    # all (``app/api/compare``), so it is always cold — which is why the expected stats are
    # ``(0, 0)``. 15 s is fourteen times the worst sample, and is the same bound
    # ``test_api_compare.py`` puts on a three-market overlay of the same histories.
    "compare-floor": Route(
        "GET",
        "/api/compare?markets=" + ",".join(COMPARE_FLOOR),
        15.0,
        (0, 0),
        _compare_floor_worked,
        payload_bytes=1_200_880,
    ),
    # Measured at 2.0 s best and 3.0 s worst of three, 3 221 KiB at the cap (§1.1's eight-market row
    # is 1 056 ms and 2 530 KiB on a set that is not this one). 40 s is thirteen times the worst
    # sample: the route re-reads and composes every history once, so a change that re-read per
    # *pair* — the regression ``test_api_compare.py``'s ceiling names — multiplies by seven here.
    "compare-cap": Route(
        "GET",
        "/api/compare?markets=" + ",".join(COMPARE_CAP),
        40.0,
        (0, 0),
        _compare_cap_worked,
        payload_bytes=3_298_245,
    ),
}


# --- one cold call, timed ---------------------------------------------------------------------


def _cold(
    route: Route, registry: Registry, db_path: Path
) -> tuple[float, httpx.Response, tuple[int, int]]:
    """Time one request on a **brand-new app**, returning the elapsed, answer and cache counts.

    A fresh :class:`~app.api.cache.AnalysisCache` per call is the whole design of this helper: it is
    what makes ``/pace`` a cold run after ``/stats`` rather than a hit of the key ``/stats`` left
    behind, and it is what makes the backtest a genuinely cold one rather than the free repeat the
    cache already serves. It is also what the plain ``TestClient`` buys: no lifespan, so no startup
    refresh and no network.
    """
    app = _wired(registry, db_path)
    client = TestClient(app)
    started = time.monotonic()
    if route.method == "GET":
        response = client.get(route.path)
    else:
        response = client.post(route.path, json=route.body)
    elapsed = time.monotonic() - started
    return elapsed, response, _cache(app).stats()


def _assert_payload_size(name: str, route: Route, size: int) -> None:
    """Assert the response size is within :data:`PAYLOAD_BAND` of its measured value."""
    if route.payload_bytes is None:
        return
    slack = route.payload_bytes * PAYLOAD_BAND
    assert abs(size - route.payload_bytes) <= slack, (
        f"{name}: {size} bytes against the measured {route.payload_bytes} "
        f"(+/-{slack:.0f}) — a payload that grew a per-observation object still passes a "
        "wall-clock ceiling on a fast box, which is what this band is for"
    )


# --- the one test -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(ROUTES))
def test_every_route_is_cold_and_inside_its_ceiling(
    name: str, bundle_db: Path, registry: Registry
) -> None:
    """One cold call to one route, doing real work, inside the ceiling documented beside it.

    Four assertions in a deliberate order. The **cache counts** come first, because a hit would make
    a route faster and pass the ceiling for the wrong reason; then the payload must show the work
    actually happened, so a 200 carrying an empty table cannot pass as a fast answer; then the size
    band; and only then the wall clock. The message names the elapsed value and the ceiling, so a
    failure is a number a reader can act on rather than a bare comparison.
    """
    route = ROUTES[name]

    elapsed, response, stats = _cold(route, registry, bundle_db)

    assert stats == route.cache, (
        f"{name}: cache stats {stats} after one call on a fresh app, expected {route.cache} — a "
        "hit here means the timing below is not a cold one, and the number it publishes would be "
        "wrong"
    )
    assert response.status_code == 200, response.text
    route.check(response.json(), registry)
    _assert_payload_size(name, route, len(response.content))
    assert elapsed < route.ceiling, (
        f"{name} took {elapsed:.1f}s, over its documented {route.ceiling:.0f}s ceiling. The "
        "ceiling and the value it was measured from are in the ROUTES comment for this route; a "
        "breach is a cost regression to report, not a number to raise"
    )
