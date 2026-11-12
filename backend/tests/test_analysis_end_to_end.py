"""The phase acceptance run: the whole analysis over the committed bundle (plan §8.2).

This is the one test module that runs the composed pipeline rather than a hand-built series, so it
is the only place where a definition can drift without a unit test noticing. It works against the
**committed bundle**, ingested once per module into a throwaway database exactly as
``test_offline_mode.py`` does it, with ``today`` pinned to the manifest's newest ``last_date`` so
the fixture cannot become a time bomb.

What is asserted, and what deliberately is not:

* **The S&P 500 anchors hold.** At 20 %, the episode peaking 1929-09-16 bottoms 1932-06-01 and
  recovers 1954-09-22 at ≈ -86.2 %; 2007-10-09 bottoms 2009-03-09 at ≈ -56.8 %. Episodes are found
  by **lookup on the peak date**, never by list position, so a bundle that discovers one more crash
  cannot silently move an assertion onto a different episode.
* **The volatility definition is not cosmetic.** The episode count is non-increasing in ``k``, and
  ``bitcoin`` yields exactly zero at ``k = 2.0`` — plan §2.4's decisive datum, which reproduces
  against this bundle.
* **``bonds_aggregate`` at its class default has exactly one unrecovered episode.** That is the one
  bond claim in §8.2 that survives this checkout. Its *row count* and its *total episode count* are
  deliberately not asserted: both were measured on a differently built bundle (§2.3 says 5 817 rows
  and one episode; this bundle holds 10 055 rows and five), and pinning them would fail a test
  about history the day the bundle is rebuilt.
* **Every market is analysable and ``tnx`` is not.** Twenty markets return finite ``cagr``,
  ``trend_deviation`` and ``percentile``; ``tnx`` refuses through ``build_series``, through
  ``run_analyze``, and through the process exit code, because plan R7 wants the refusal to reach the
  operator rather than stop at a function.
* **Every ``SeriesView`` setting changes an output — split honestly.** Eleven settings change
  numbers or the report; ``axis`` changes only the rendering, because no analysis function reads it,
  and the test says so by name instead of making a vacuous "it was echoed back" assertion.
* **The pure modules stay pure.** An ``ast`` walk over the seven pure modules refuses an import of
  ``sqlite3``/``pathlib``/``os``/``subprocess`` and a call to ``now``/``today``/``utcnow``/``open``.
  A deny-list rather than §7's allow-list, because that list is already not literal:
  ``settings.py`` imports ``app.sources.base``, ``series.py`` imports ``app.ingest.store`` and
  ``metrics.py`` imports ``peaks`` and ``episodes``, each with its reason written down in its own
  docstring. The walk reads the AST rather than the text, so docstrings that name those things on
  purpose do not trip it.
* **The full pass stays linear.** Plan R10 measured 0.7 s for one precomputed volatility series
  against 31.9 s for a per-peak recomputation. The ceiling below carries well over an order of
  magnitude of headroom over the value this machine measures, so it catches a quadratic regression
  without becoming flaky on a loaded machine.
"""

from __future__ import annotations

import ast
import dataclasses
import datetime as dt
import inspect
import io
import json
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, get_args

import pandas as pd
import pytest

import app.analysis
from app.analysis import cli
from app.analysis.adjust import deflate, to_usd
from app.analysis.correlation import align, episodes_for
from app.analysis.episodes import (
    DEFAULT_CRASH_THRESHOLDS,
    DEFAULT_VOLATILITY_K,
    Episode,
    default_threshold,
)
from app.analysis.metrics import return_statistics, underwater_and_trend_statistics
from app.analysis.reference import load_cpi, load_fx
from app.analysis.series import NotAnalysable, PriceSeries, build_series
from app.analysis.settings import AnalysisResult, Basis, Key, SeriesMeta, SeriesView
from app.db import connect, init_db
from app.ingest import store
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

# The committed dataset and its manifest, read the way production reads them.
BUNDLE_ROOT = DEFAULT_REFERENCE_ROOT
MANIFEST_PATH = BUNDLE_ROOT / "manifest.json"

# A fixed clock, so ``last_refresh_at`` and the TTL never depend on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The S&P 500's two most-cited crashes, which the committed bundle reproduces to the day.
CRASH_1929_PEAK = dt.date(1929, 9, 16)
CRASH_1929_TROUGH = dt.date(1932, 6, 1)
CRASH_1929_RECOVERY = dt.date(1954, 9, 22)
CRASH_2008_PEAK = dt.date(2007, 10, 9)
CRASH_2008_TROUGH = dt.date(2009, 3, 9)

# A ±2 pp band on a depth: plan R12's tolerance, because the stored values are floats and history
# itself is revised. Wide enough for a data revision, far too narrow for a different definition.
DEPTH_TOLERANCE = 0.02

# The wall-clock ceiling for the full twenty-market pass (plan R10). Measured on the build machine
# at ~6 s, including the SQLite read and ``build_series`` per market; a per-peak volatility
# recomputation was measured at 31.9 s against 0.7 s in plan §2.3's probe. 120 s is therefore about
# twenty times the observed value and still far less than a quadratic regression would need.
FULL_PASS_CEILING_SECONDS = 120.0

# The seven modules plan §7 calls pure. ``reference.py`` is excluded because reading the committed
# CPI and FX files is its whole job, and ``cli.py`` because it owns the database, the registry and
# the renderer.
PURE_MODULES = (
    "settings",
    "series",
    "adjust",
    "episodes",
    "peaks",
    "metrics",
    "correlation",
)

# What a pure module may never reference. A deny-list, not §7's allow-list — see the docstring.
FORBIDDEN_IMPORTS = frozenset({"sqlite3", "pathlib", "os", "subprocess"})
FORBIDDEN_CALLS = frozenset({"now", "today", "utcnow", "open"})

# ``Key`` is a closed ``Literal`` and mypy will not accept a bare ``"cagr"`` where one is wanted, so
# the three keys this module looks up by name are named once, typed.
KEY_CAGR: Key = "cagr"
KEY_VOLATILITY: Key = "volatility"
CORE_STATISTIC_KEYS: tuple[Key, ...] = ("cagr", "trend_deviation", "percentile")


# --- the fixture ----------------------------------------------------------------------
#
# Module-scoped and read-only afterwards. One ingest of 21 series (~180 000 rows) costs a few
# seconds, so it runs once rather than per test; the function-scoped ``conn`` fixture in conftest.py
# is deliberately not reused, because every test using it would pay for its own ingest.


def _manifest() -> dict[str, Any]:
    """Read the committed manifest."""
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
def registry() -> Registry:
    """Load the real registry, which defines "every series" for the acceptance run."""
    return load_registry()


@pytest.fixture(scope="module")
def bundle_db(tmp_path_factory: pytest.TempPathFactory, registry: Registry) -> Path:
    """Ingest the committed bundle once into a throwaway database and return its path.

    A path rather than a connection: ``run_analyze`` takes a connection it does not own and the CLI
    opens its own, so handing out a path lets both be driven against one database without either
    closing a connection the other still needs.
    """
    path = tmp_path_factory.mktemp("acceptance") / "market.db"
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
def bundle_conn(bundle_db: Path) -> Iterator[sqlite3.Connection]:
    """Yield a connection to the ingested bundle for reading, closed afterwards."""
    connection = connect(bundle_db)
    try:
        yield connection
    finally:
        connection.close()


def _meta(registry: Registry, series_id: str) -> SeriesMeta:
    """Return ``series_id``'s :class:`SeriesMeta` from the registry, as the CLI does (plan D3)."""
    entry = registry.get(series_id)
    assert entry is not None, series_id
    return SeriesMeta(
        id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
    )


def _series(
    conn: sqlite3.Connection,
    registry: Registry,
    series_id: str,
    *,
    basis: Basis = "price",
    start: dt.date | None = None,
    end: dt.date | None = None,
) -> PriceSeries:
    """Build one series from the ingested bundle, with the caller's basis and inclusive window."""
    observations = store.read_observations(conn, series_id)
    return build_series(_meta(registry, series_id), observations, basis=basis, start=start, end=end)


def _analyze(
    conn: sqlite3.Connection, registry: Registry, series_id: str, view: SeriesView
) -> AnalysisResult[cli.AnalysisPayload]:
    """Run the full analysis for one series and view, as ``make analysis`` does."""
    return cli.run_analyze(registry, conn, series_id=series_id, view=view)


def _render(result: AnalysisResult[cli.AnalysisPayload]) -> str:
    """Render one report into a string, through the seam ``render_report`` offers."""
    buffer = io.StringIO()
    cli.render_report(result, out=buffer)
    return buffer.getvalue()


def _episode_at(episodes: Sequence[Episode], peak: dt.date) -> Episode:
    """Return the episode whose peak is ``peak``, or fail naming what was found instead.

    Lookup by date rather than by position: a bundle rebuild that discovers one more crash must not
    silently move an assertion onto a different episode.
    """
    for episode in episodes:
        if episode.peak_date == peak:
            return episode
    peaks = ", ".join(episode.peak_date.isoformat() for episode in episodes) or "none"
    raise AssertionError(f"no episode peaking {peak.isoformat()}; found peaks: {peaks}")


# --- the S&P 500 anchors (plan §8.2 step 6) -------------------------------------------


def test_the_1929_crash_is_reproduced_to_the_day(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """Peak 1929-09-16 → trough 1932-06-01 → recovery 1954-09-22 at ≈ -86.2 %.

    The single most load-bearing number in the project description, and the one a definition change
    would move first: a simple-return drawdown, a windowed series or a "recovery strictly above the
    peak" rule each shifts at least one of the three dates.
    """
    series = _series(bundle_conn, registry, "sp500")
    episodes = episodes_for(series, view=SeriesView())

    crash = _episode_at(episodes, CRASH_1929_PEAK)
    assert crash.trough_date == CRASH_1929_TROUGH
    assert crash.recovery_date == CRASH_1929_RECOVERY
    assert crash.depth == pytest.approx(-0.862, abs=DEPTH_TOLERANCE)
    assert crash.recovered is True
    # The underwater clock is interval-style (episodes.py clause 7), so the two halves add up.
    assert crash.trough_to_recovery_days is not None
    assert crash.underwater_days == crash.peak_to_trough_days + crash.trough_to_recovery_days


def test_the_2008_crash_is_reproduced_to_the_day(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """Peak 2007-10-09 → trough 2009-03-09 at ≈ -56.8 %, and it is not the deepest episode."""
    series = _series(bundle_conn, registry, "sp500")
    episodes = episodes_for(series, view=SeriesView())

    crash = _episode_at(episodes, CRASH_2008_PEAK)
    assert crash.trough_date == CRASH_2008_TROUGH
    assert crash.depth == pytest.approx(-0.568, abs=DEPTH_TOLERANCE)

    deepest = min(episodes, key=lambda episode: episode.depth)
    assert deepest.peak_date == CRASH_1929_PEAK


def test_the_sp500_has_at_least_ten_twenty_percent_episodes(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """A floor, not a count: §2.3 says 12 and this bundle agrees, but the number is history.

    A bundle rebuilt with another month of data can legitimately open or close an episode. What must
    not happen is the table collapsing to two or three, which is what a threshold or window
    regression would do.
    """
    series = _series(bundle_conn, registry, "sp500")
    assert len(episodes_for(series, view=SeriesView())) >= 10


# --- bonds at the class default (the one §8.2 bond claim that survives) ---------------


def test_bonds_aggregate_has_exactly_one_unrecovered_episode(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """At its class default (10 %), ``bonds_aggregate`` is still under water once.

    Deliberately no total count and no deepest value: plan §8.2's "one episode, -18.8 %" was
    measured on a bundle whose ``VBMFX`` history starts in 2003. This checkout's starts in 1986 and
    holds five episodes, and pinning either number would freeze a measurement of a different
    checkout into a test about history.
    """
    series = _series(bundle_conn, registry, "bonds_aggregate")
    threshold = default_threshold(series.meta.asset_class)
    assert threshold == DEFAULT_CRASH_THRESHOLDS["bond"] == 0.10

    episodes = episodes_for(series, view=SeriesView())
    assert len([episode for episode in episodes if not episode.recovered]) == 1
    # And every reported episode really did clear the threshold it claims to have cleared.
    for episode in episodes:
        assert episode.depth <= -threshold


def test_the_per_asset_class_default_is_actually_applied(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """A flat 20 % on a bond fund finds strictly fewer episodes than its own 10 % default.

    The assertion that would catch ``default_threshold`` being short-circuited to the equity number,
    which would leave every other test in this file passing.
    """
    series = _series(bundle_conn, registry, "bonds_aggregate")
    at_default = episodes_for(series, view=SeriesView())
    at_twenty = episodes_for(series, view=SeriesView(crash_threshold=0.20))

    assert len(at_twenty) < len(at_default)


# --- the volatility definition (plan §2.4) --------------------------------------------


def test_the_volatility_episode_count_is_non_increasing_in_k(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``k = 1.0, 1.5, 2.0`` finds no more episodes each time, for equities, bonds and crypto.

    A regression in the comparison direction — ``>=`` where ``>`` belongs, or ``k`` dividing where
    it should multiply — turns this into an increasing sequence or a constant one.
    """
    for series_id in ("sp500", "bitcoin", "treasuries_long"):
        series = _series(bundle_conn, registry, series_id)
        counts = [
            len(episodes_for(series, view=SeriesView(crash="volatility", volatility_k=k)))
            for k in (1.0, 1.5, 2.0)
        ]
        assert counts == sorted(counts, reverse=True), (series_id, counts)


def test_bitcoin_has_no_episode_at_two_times_its_volatility(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """Plan §2.4's decisive datum: bitcoin at ``k = 2.0`` fires **nothing**.

    Its own volatility is so high that a two-sigma fall is unreachable, which is exactly what proves
    ``k`` is a real yardstick rather than a dressed-up percentage. The assertion is ``== []`` and
    not "fewer", because zero is the point.
    """
    series = _series(bundle_conn, registry, "bitcoin")

    assert episodes_for(series, view=SeriesView(crash="volatility", volatility_k=1.0)) != []
    assert episodes_for(series, view=SeriesView(crash="volatility", volatility_k=2.0)) == []


# --- all twenty markets, and the one that refuses -------------------------------------


def test_every_market_returns_finite_core_statistics(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``cagr``, ``trend_deviation`` and ``percentile`` are numbers for all twenty markets.

    ``tnx`` is excluded by ``registry.markets`` — it is the context rate, not a market — and the
    next test proves its refusal is deliberate rather than this loop's blind spot.
    """
    assert len(registry.markets) == 20
    for entry in registry.markets:
        series = _series(bundle_conn, registry, entry.id)
        statistics = {
            **return_statistics(series.values),
            **underwater_and_trend_statistics(series.values),
        }
        for key in CORE_STATISTIC_KEYS:
            assert statistics[key] is not None, (entry.id, key)


def test_the_statistics_mapping_is_the_closed_key_set(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """The merged mapping is exactly ``Key``, so phase 7 cannot be missing an explanation slot."""
    series = _series(bundle_conn, registry, "sp500")
    statistics = {
        **return_statistics(series.values),
        **underwater_and_trend_statistics(series.values),
    }
    assert set(statistics) == set(get_args(Key))


def test_the_yield_series_refuses_through_every_price_entry_point(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``tnx`` raises from ``build_series`` and from ``run_analyze``; the CLI adds the exit code.

    Separate refusals because they guard different things: the builder is the guard the maths
    modules trust, ``run_analyze`` is the pipeline around it, and the exit code (next test) is what
    an operator actually sees. A CLI that caught the exception and printed an empty table would pass
    the first two.
    """
    observations = store.read_observations(bundle_conn, "tnx")
    assert observations, "the bundle must carry tnx for the refusal to mean anything"

    with pytest.raises(NotAnalysable, match="tnx"):
        build_series(_meta(registry, "tnx"), observations)

    with pytest.raises(NotAnalysable, match="yield"):
        _analyze(bundle_conn, registry, "tnx", SeriesView())


def test_the_cli_exits_non_zero_for_a_yield_series(
    bundle_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``main(["analyze", "--only", "tnx"])`` is non-zero and says why, never a fabricated table."""
    exit_code = cli.main(["analyze", "--only", "tnx", "--db", str(bundle_db)])

    captured = capsys.readouterr()
    assert exit_code != 0
    assert "tnx" in captured.err
    assert "yield" in captured.err
    # No statistics block and no episode table: a refusal, not a report with holes in it.
    assert "statistics:" not in captured.out
    assert "episodes at" not in captured.out


def test_the_cli_exits_non_zero_for_an_unknown_series(
    bundle_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unknown ``--only`` slug is a run-level failure that names what the registry holds."""
    exit_code = cli.main(["analyze", "--only", "not_a_market", "--db", str(bundle_db)])

    captured = capsys.readouterr()
    assert exit_code != 0
    assert "not_a_market" in captured.err
    assert "sp500" in captured.err


def test_the_cli_reports_a_missing_database_rather_than_a_table_of_blanks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A database that was never ingested is a pointed failure naming ``make ingest``.

    ``connect`` creates the file, so the existence check has to come first; without it this would be
    a report of dashes about a database that never held anything.
    """
    exit_code = cli.main(["analyze", "--only", "sp500", "--db", str(tmp_path / "absent.db")])

    captured = capsys.readouterr()
    assert exit_code != 0
    assert "make ingest" in captured.err
    assert not (tmp_path / "absent.db").exists()


def test_the_cli_prints_the_anchor_episode(
    bundle_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The rendered transcript carries the 1929 dates, which is the phase's own proof.

    The renderer is a second surface that can drift from the maths: a format change or a reordered
    column would leave every payload assertion above passing while the operator saw nothing.
    """
    assert cli.main(["analyze", "--only", "sp500", "--db", str(bundle_db)]) == 0

    out = capsys.readouterr().out
    assert "statistics:" in out
    assert "episodes at 20.00%" in out
    assert "1929-09-16" in out
    assert "1932-06-01" in out
    assert "1954-09-22" in out
    assert "-86.19%" in out


def test_the_real_view_truncates_and_says_so(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``--real`` cannot show 1929, and the envelope says why instead of quietly shortening.

    Plan R14: a deflated series is genuinely shorter, so the truncation is a warning rather than a
    missing episode a reader has to infer from the dates.
    """
    result = _analyze(bundle_conn, registry, "sp500", SeriesView(deflation="real"))

    assert any("real series starts 1947-01-01" in warning for warning in result.warnings)
    assert all(episode.peak_date.year >= 1947 for episode in result.payload.episodes)


def test_the_usd_view_truncates_a_foreign_series_and_says_so(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """A USD DAX starts 1999-01-04 (the euro rate), eleven years after its EUR one, with a warning.

    ``to_usd`` drops pre-rate rows and has no warning channel — :mod:`app.analysis.adjust` says so
    explicitly — so this module owns the template. Asserting the text rather than only the missing
    history is what pins that ownership.
    """
    native = _analyze(bundle_conn, registry, "dax", SeriesView())
    usd = _analyze(bundle_conn, registry, "dax", SeriesView(currency="usd"))

    assert native.payload.first_date.year < 1990
    assert usd.payload.first_date == dt.date(1999, 1, 4)
    assert any("usd series starts 1999-01-04" in warning for warning in usd.warnings)
    assert any("EUR" in warning for warning in usd.warnings)


# --- every SeriesView setting changes an output ---------------------------------------
#
# Split in two on purpose. Eleven settings change a number or the report; ``axis`` changes only the
# rendering, because no analysis function reads it. Writing "every field changes an output" naively
# would pass by echoing the field back into the payload, which proves nothing.


def test_basis_changes_the_statistics(bundle_conn: sqlite3.Connection, registry: Registry) -> None:
    """``basis="total_return"`` reads ``adj_close``, so a dividend payer's numbers move.

    ``bonds_aggregate`` is chosen because its two columns genuinely differ. ``sp500`` is an index
    whose ``adj_close`` equals ``close`` throughout, so the same assertion there would pass for the
    wrong reason — that is the trap this fixture choice exists to avoid.
    """
    price = _analyze(bundle_conn, registry, "bonds_aggregate", SeriesView())
    total = _analyze(bundle_conn, registry, "bonds_aggregate", SeriesView(basis="total_return"))

    assert total.payload.statistics != price.payload.statistics
    assert total.view.basis == "total_return"


def test_deflation_changes_the_statistics(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """A real series is a different series, not a relabelled one."""
    nominal = _analyze(bundle_conn, registry, "sp500", SeriesView())
    real = _analyze(bundle_conn, registry, "sp500", SeriesView(deflation="real"))

    assert real.payload.statistics != nominal.payload.statistics
    assert real.payload.statistics[KEY_CAGR] != nominal.payload.statistics[KEY_CAGR]


def test_currency_changes_the_statistics_for_a_foreign_series(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``currency="usd"`` multiplies by a rate that moves, so the numbers cannot be identical."""
    native = _analyze(bundle_conn, registry, "dax", SeriesView())
    usd = _analyze(bundle_conn, registry, "dax", SeriesView(currency="usd"))

    assert usd.payload.statistics != native.payload.statistics
    assert usd.payload.last_level != native.payload.last_level


def test_a_window_changes_the_statistics(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``start``/``end`` narrow the block but never the episode table (metrics' asymmetry)."""
    full = _analyze(bundle_conn, registry, "sp500", SeriesView())
    windowed = _analyze(
        bundle_conn,
        registry,
        "sp500",
        SeriesView(start=dt.date(2000, 1, 1), end=dt.date(2020, 12, 31)),
    )

    assert windowed.payload.first_date == dt.date(2000, 1, 3)
    assert windowed.payload.statistics != full.payload.statistics
    # Episodes are still measured from the full history, so the 1929 episode is still listed.
    assert any(episode.peak_date == CRASH_1929_PEAK for episode in windowed.payload.episodes)


def test_rebasing_changes_the_level_but_not_the_growth_rate(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """The positive statement: levels move, ``cagr`` does not.

    Rebasing multiplies every value by one constant, and a ratio is invariant under that, so this
    is an arithmetic identity rather than a tolerance. If a regression made rebasing a *transform*
    (say, subtracting a mean), ``cagr`` would move and this fails.
    """
    anchor_date = dt.date(2000, 1, 3)
    absolute = _analyze(bundle_conn, registry, "sp500", SeriesView())
    rebased = _analyze(bundle_conn, registry, "sp500", SeriesView(rebase_at=anchor_date))

    # The level really moved, and it moved by exactly the documented factor: every value divided by
    # the anchor bar's value and multiplied by 100.
    anchor = _first_value_at(bundle_conn, registry, "sp500", anchor_date)
    assert rebased.payload.last_level != absolute.payload.last_level
    assert rebased.payload.last_level == pytest.approx(
        absolute.payload.last_level / anchor * 100.0, rel=1e-9
    )
    # ... and the growth rate is untouched, because a ratio is invariant under the rescaling.
    assert rebased.payload.statistics[KEY_CAGR] == pytest.approx(
        absolute.payload.statistics[KEY_CAGR] or 0.0, rel=1e-9
    )


def _first_value_at(
    conn: sqlite3.Connection, registry: Registry, series_id: str, day: dt.date
) -> float:
    """Return the series' value at the first observation on or after ``day``.

    The rebase anchor, read independently of ``adjust.rebase`` so the rebasing test compares the
    pipeline against the documented policy rather than against the function it is exercising.
    ``pd.Timestamp(day)`` rather than the bare date: ``searchsorted`` on a ``DatetimeIndex``
    refuses a ``datetime.date`` under pandas 2.3.
    """
    series = _series(conn, registry, series_id)
    position = int(series.values.index.searchsorted(pd.Timestamp(day), side="left"))
    return float(series.values.iloc[position])


def test_the_moving_average_is_an_overlay_and_leaves_the_statistics_alone(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``moving_average`` adds a second number beside the series; ``smooth`` replaces the series.

    The distinction is this milestone's own decision (see :mod:`app.analysis.cli`'s docstring), and
    it is what lets phase 6 draw a price with an average over it without changing what the
    statistics block says.
    """
    plain = _analyze(bundle_conn, registry, "sp500", SeriesView())
    overlaid = _analyze(bundle_conn, registry, "sp500", SeriesView(moving_average=200))

    assert plain.payload.moving_average_level is None
    assert overlaid.payload.moving_average_level is not None
    assert overlaid.payload.moving_average_gap is not None
    assert overlaid.payload.statistics == plain.payload.statistics
    # The overlay is a different number from the last level, or the assertion above proves nothing.
    assert overlaid.payload.moving_average_level != overlaid.payload.last_level
    assert "moving average" in _render(overlaid)


def test_smoothing_changes_the_statistics(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``smooth`` is a transform: the statistics are computed on the smoothed series."""
    plain = _analyze(bundle_conn, registry, "sp500", SeriesView())
    smoothed = _analyze(bundle_conn, registry, "sp500", SeriesView(smooth=200))

    assert smoothed.payload.statistics != plain.payload.statistics
    assert smoothed.payload.statistics[KEY_VOLATILITY] != plain.payload.statistics[KEY_VOLATILITY]


def test_the_crash_definition_changes_the_episode_table(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """Switching to the volatility yardstick changes which crashes are reported, and says which."""
    percentage = _analyze(bundle_conn, registry, "sp500", SeriesView())
    volatility = _analyze(bundle_conn, registry, "sp500", SeriesView(crash="volatility"))

    assert percentage.payload.threshold == 0.20
    assert percentage.payload.volatility_k is None
    assert volatility.payload.threshold is None
    assert volatility.payload.volatility_k == DEFAULT_VOLATILITY_K
    assert volatility.payload.episodes != percentage.payload.episodes


def test_the_crash_threshold_changes_the_episode_table(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """A higher flat threshold reports fewer episodes, and the payload records the number used."""
    default = _analyze(bundle_conn, registry, "sp500", SeriesView())
    wide = _analyze(bundle_conn, registry, "sp500", SeriesView(crash_threshold=0.50))

    assert default.payload.threshold == 0.20
    assert wide.payload.threshold == 0.50
    assert len(wide.payload.episodes) < len(default.payload.episodes)


def test_volatility_k_only_matters_when_the_definition_asks_for_it(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``volatility_k`` is inert under the percentage definition and decisive under the other.

    Both halves are asserted, because "``k`` changes something" is only true on one branch, and a
    test that varied ``k`` alone would be exercising a field the pipeline never reads.
    """
    plain_a = _analyze(bundle_conn, registry, "sp500", SeriesView(volatility_k=1.0))
    plain_b = _analyze(bundle_conn, registry, "sp500", SeriesView(volatility_k=2.0))
    assert plain_a.payload.episodes == plain_b.payload.episodes

    scaled_a = _analyze(
        bundle_conn, registry, "sp500", SeriesView(crash="volatility", volatility_k=1.0)
    )
    scaled_b = _analyze(
        bundle_conn, registry, "sp500", SeriesView(crash="volatility", volatility_k=2.0)
    )
    assert len(scaled_a.payload.episodes) > len(scaled_b.payload.episodes)


def test_the_axis_changes_the_rendering_only(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``axis`` is display-only, and this test says so rather than pretending otherwise.

    No analysis function reads ``view.axis``: a log axis changes how a level is *drawn*, not what it
    is. The assertion is two-sided — the field reaches the report, so a reader can see which axis it
    describes, and it changes no number. Giving the axis a numeric consequence is a phase-6
    decision, at which point this is the test to update.
    """
    linear = _analyze(bundle_conn, registry, "sp500", SeriesView())
    logarithmic = _analyze(bundle_conn, registry, "sp500", SeriesView(axis="log"))

    assert linear.payload.statistics == logarithmic.payload.statistics
    assert linear.payload.episodes == logarithmic.payload.episodes
    assert "axis=log" in _render(logarithmic)
    assert "axis=linear" in _render(linear)


def test_every_view_field_is_exercised_by_this_module() -> None:
    """The sensitivity tests above cover every field of :class:`SeriesView`.

    A setting added to :class:`SeriesView` without a test here would be an untested knob, which is
    exactly the drift this module exists to prevent. The mapping names the test that varies each
    field, so a failure says which one is new.
    """
    covered = {
        "basis": test_basis_changes_the_statistics,
        "deflation": test_deflation_changes_the_statistics,
        "currency": test_currency_changes_the_statistics_for_a_foreign_series,
        "start": test_a_window_changes_the_statistics,
        "end": test_a_window_changes_the_statistics,
        "rebase_at": test_rebasing_changes_the_level_but_not_the_growth_rate,
        "moving_average": test_the_moving_average_is_an_overlay_and_leaves_the_statistics_alone,
        "smooth": test_smoothing_changes_the_statistics,
        "axis": test_the_axis_changes_the_rendering_only,
        "crash": test_the_crash_definition_changes_the_episode_table,
        "crash_threshold": test_the_crash_threshold_changes_the_episode_table,
        "volatility_k": test_volatility_k_only_matters_when_the_definition_asks_for_it,
    }
    assert {field.name for field in dataclasses.fields(SeriesView)} == set(covered)


# --- the plan §2.7 overlap arithmetic -------------------------------------------------


def test_the_dax_sp500_overlap_matches_the_plan(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """9 588 shared dates over the full history, and 2 715 in 2010-2020 (plan §2.7).

    A paired-observation statistic over a silently different set of dates would move both numbers,
    so this pins the alignment arithmetic on the real calendars rather than on hand-built ones.
    """
    dax = _series(bundle_conn, registry, "dax")
    sp500 = _series(bundle_conn, registry, "sp500")
    assert align({"dax": dax, "sp500": sp500}).paired_count == 9588

    window_start, window_end = dt.date(2010, 1, 1), dt.date(2020, 12, 31)
    dax_window = _series(bundle_conn, registry, "dax", start=window_start, end=window_end)
    sp500_window = _series(bundle_conn, registry, "sp500", start=window_start, end=window_end)
    windowed = align({"dax": dax_window, "sp500": sp500_window})

    assert len(dax_window.values) == 2785
    assert len(sp500_window.values) == 2769
    assert windowed.paired_count == 2715


# --- the pure-function boundary (plan §7) ---------------------------------------------


def _module_tree_without_docstrings(module_name: str) -> ast.Module:
    """Return one module's source as an AST with every docstring stripped.

    Docstrings are dropped because they *name* the forbidden things on purpose: ``series.py``
    explains that importing ``Observation`` pulls ``sqlite3`` in transitively, and ``metrics.py``'s
    docstring lists ``datetime.now`` among the things it must not do. The walk is about what the
    code *references*, so only the code is inspected. This is the same workaround
    ``test_analysis_metrics._module_code_without_docstrings`` already needed.

    Raises
    ------
    ValueError
        ``module_name`` is not one of the modules this package owns.

    """
    if module_name not in PURE_MODULES:
        raise ValueError(f"{module_name} is not one of the pure modules: {PURE_MODULES}")
    module = sys.modules[f"app.analysis.{module_name}"]
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                node.body = body[1:] or [ast.Pass()]
    return tree


def _forbidden_references(tree: ast.AST) -> set[str]:
    """Return every forbidden import name and every forbidden call the tree makes."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    found.add(f"import {root}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                found.add(f"from {root} import ...")
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_CALLS:
            # ``datetime.now()``, ``date.today()``, ``stamp.utcnow()`` — the clock, by any name.
            found.add(f".{node.attr}()")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FORBIDDEN_CALLS
        ):
            found.add(f"{node.func.id}()")
    return found


@pytest.mark.parametrize("module_name", PURE_MODULES)
def test_the_pure_modules_touch_no_database_file_or_clock(module_name: str) -> None:
    """Plan §7's claim, checked rather than asserted: no store, no file, no clock per module.

    A deny-list rather than the plan's allow-list, because that list is already not literal and each
    deviation is documented where it happens: ``settings.py`` imports ``app.sources.base`` for the
    shared vocabulary, ``series.py`` imports ``app.ingest.store.Observation`` for the value type,
    and ``metrics.py`` imports ``peaks``/``episodes`` so a definition exists once. What none of them
    may do is open a connection, read a file, spawn a process or ask the time.
    """
    assert _forbidden_references(_module_tree_without_docstrings(module_name)) == set()


def test_the_package_surface_imports_no_submodule_of_itself() -> None:
    """``__init__`` re-exports names from the sibling modules and imports nothing else.

    The rule the CLI depends on: importing ``app.analysis.cli`` from here would drag ``sqlite3`` and
    the source adapters onto the pure package's import path and close a cycle, because ``cli``
    imports this package. The purity walk above could never catch it — it reads the seven modules'
    own sources — so this reads ``__init__``'s imports instead, from the AST, so the docstring that
    *mentions* ``app.analysis.cli`` does not count as importing it.
    """
    tree = ast.parse(inspect.getsource(app.analysis))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    assert "app.analysis.cli" not in imported
    # ``reference`` is on the surface because ``load_cpi``/``load_fx`` are what the ``--real`` and
    # ``--usd`` views need; it is outside ``PURE_MODULES`` precisely because it reads files.
    allowed = {f"app.analysis.{name}" for name in (*PURE_MODULES, "reference")} | {"__future__"}
    assert imported <= allowed


def test_the_package_surface_is_sorted_and_complete() -> None:
    """``__all__`` is sorted (ruff's ``RUF022``) and every name in it resolves."""
    exported = app.analysis.__all__

    assert exported == sorted(exported)
    for name in exported:
        assert hasattr(app.analysis, name), name


def test_importing_the_package_never_imports_the_cli_module() -> None:
    """A fresh interpreter that imports ``app.analysis`` leaves ``app.analysis.cli`` unloaded.

    Run in a subprocess because this test module imports the CLI itself, so the in-process answer
    would be ``True`` regardless.
    """
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, app.analysis; print('app.analysis.cli' in sys.modules)",
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert completed.stdout.strip() == "False"


# --- the public surface, and the reference data it needs ------------------------------


def test_the_two_adjustments_phase_5_calls_are_on_the_front_door() -> None:
    """``deflate`` and ``to_usd`` are the package's own objects, not second implementations."""
    assert app.analysis.deflate is deflate
    assert app.analysis.to_usd is to_usd
    assert app.analysis.episodes_for is episodes_for


def test_a_series_is_described_by_the_registry_and_counted_by_the_store(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """The metadata comes from the registry and the numbers from the store (plan D3).

    An assertion about metadata rather than about maths, because plan D3 is a structural decision:
    ``store.py`` has no reader for the ``series`` table, so a CLI's metadata must come from the
    registry. A CLI that read the table instead would produce the same report.
    """
    result = _analyze(bundle_conn, registry, "sp500", SeriesView())
    entry = registry.get("sp500")
    assert entry is not None

    assert result.meta.name == entry.name
    assert result.meta.asset_class == entry.asset_class
    assert result.meta.measure == entry.measure
    assert result.meta.currency == entry.currency


def test_the_cpi_and_fx_reference_data_load_from_the_committed_bundle() -> None:
    """The two sources the ``--real`` and ``--usd`` views need are present and in convention.

    A missing FX file would otherwise surface only when someone ran ``--usd`` against a checkout
    that had lost the directory, which is the failure mode plan R15 names.
    """
    cpi = load_cpi()
    assert cpi.start == dt.date(1947, 1, 1)
    assert len(cpi.values) == 957

    eur = load_fx("EUR")
    assert eur.inverted is False
    assert 1.0 < float(eur.values.iloc[-1]) < 1.3

    jpy = load_fx("JPY")
    assert jpy.inverted is True
    assert 0.004 < float(jpy.values.iloc[-1]) < 0.01


def test_the_view_defaults_agree_with_the_modules_own() -> None:
    """``SeriesView``'s defaults are the maths modules' defaults, so a caller gets one run.

    ``volatility_k`` must equal :data:`app.analysis.episodes.DEFAULT_VOLATILITY_K`; a difference
    would mean the CLI's "default" and the maths' "default" were two different analyses.
    """
    view = SeriesView()
    assert view.volatility_k == DEFAULT_VOLATILITY_K
    assert view.crash_threshold is None
    assert default_threshold("equity") == 0.20
    assert default_threshold("bond") == 0.10


def test_the_view_is_hashable_and_frozen() -> None:
    """``SeriesView`` can be a cache key and cannot be mutated under a stored result (D5, D8).

    The check on ``hash`` is a behaviour rather than a type annotation: a collection-holding field
    added later would keep mypy happy and break phase 5's cache.
    """
    view = SeriesView()
    assert isinstance(hash(view), int)
    with pytest.raises(dataclasses.FrozenInstanceError):
        view.basis = "total_return"  # type: ignore[misc]


# --- plan R10: the full pass stays linear ---------------------------------------------


def test_the_full_pass_over_every_market_finishes_well_within_the_ceiling(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """All twenty markets, end to end, under :data:`FULL_PASS_CEILING_SECONDS`.

    Plan R10's regression is a per-peak volatility recomputation, measured at 31.9 s against 0.7 s
    for one precomputed series. The ceiling is set well over an order of magnitude above the value
    this machine measures, so a loaded CI box does not fail a correct implementation while a
    quadratic one — minutes over 180 000 rows — still fails the suite rather than the user.
    """
    started = time.monotonic()
    analysed = 0
    for entry in registry.markets:
        result = _analyze(bundle_conn, registry, entry.id, SeriesView())
        assert result.payload.statistics[KEY_CAGR] is not None, entry.id
        analysed += 1
    elapsed = time.monotonic() - started

    assert analysed == 20
    assert elapsed < FULL_PASS_CEILING_SECONDS, f"the full pass took {elapsed:.1f}s"
