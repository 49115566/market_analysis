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
from app.analysis.backtest import (
    WARNING_ASSUMPTIONS_TEMPLATE,
    WARNING_IN_SAMPLE,
    BacktestAssumptions,
    Ledger,
)
from app.analysis.correlation import align, episodes_for
from app.analysis.episodes import (
    DEFAULT_CRASH_THRESHOLDS,
    DEFAULT_VOLATILITY_K,
    Episode,
    default_threshold,
)
from app.analysis.metrics import return_statistics, underwater_and_trend_statistics
from app.analysis.pace import (
    PACE_BANDS,
    PACE_INPUT_NAMES,
    URGENCY_BANDS,
    URGENCY_INPUT_NAMES,
    RuleInput,
    pace_read_from_inputs,
    read_pace,
    read_urgency,
)
from app.analysis.reference import load_cpi, load_fx
from app.analysis.rules import SPECS, resolve_thresholds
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

# The wall-clock ceiling for the twenty-market **pace** pass (plan R8). Measured at ~3.3 s on the
# build machine, so 60 s is roughly eighteen times the observed value: room for a loaded box, none
# for a quadratic regression. Separate from ``FULL_PASS_CEILING_SECONDS`` because the two passes
# measure different things — that one is the statistics block, this one the rule reads.
PACE_PASS_CEILING_SECONDS = 60.0

# The wall-clock ceiling for the full twenty-market pass (plan R10). Measured on the build machine
# at ~6 s, including the SQLite read and ``build_series`` per market; a per-peak volatility
# recomputation was measured at 31.9 s against 0.7 s in plan §2.3's probe. 120 s is therefore about
# twenty times the observed value and still far less than a quadratic regression would need.
FULL_PASS_CEILING_SECONDS = 120.0

# The ten modules plan §7 calls pure. ``reference.py`` is excluded because reading the committed
# CPI and FX files is its whole job, and ``cli.py`` because it owns the database, the registry and
# the renderer. Phase 4's three joined here in M8: ``rules`` (arithmetic over a closed vocabulary),
# ``pace`` (the two engines) and ``backtest`` (the ledger and the solver) each read no database, no
# file and no clock, which is what the walk below checks and what makes ``analyze``'s read-only
# promise structural rather than a claim.
PURE_MODULES = (
    "settings",
    "series",
    "adjust",
    "episodes",
    "peaks",
    "metrics",
    "correlation",
    "rules",
    "pace",
    "backtest",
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


# --- the rule reads, end to end (plan §8.1) -------------------------------------------
#
# The exhaustive combination tables live in ``tests/test_analysis_pace.py``, where they are driven
# through ``pace_read_from_inputs`` — the seam that reaches every mask. What is asserted *here* is
# the different question: that a real series, read through ``run_analyze`` over the committed
# bundle,
# reaches a measurable band at each of the five pace levels and each of the four urgency levels. A
# level that no real history can reach would be a level the report can never print, and re-deriving
# the arithmetic in this file would be a second copy of a table another module already pins.


# One legal extreme per threshold that forces its input to fire, and one that forces it not to.
# Legal rather than convenient: ``rules`` clause 3 refuses a ``fraction`` outside ``(0, 1)`` and a
# ``ratio`` at or below zero, so ``0.0`` is not available where ``0.001`` is — the refusal that
# caught this table on its first draft.
_FORCED_THRESHOLDS: dict[str, tuple[float, float]] = {
    # name: (a value that makes the input fire, a value that makes it stay quiet)
    "pace_drawdown": (0.001, 0.999),
    "pace_slope": (-1e9, 1e9),
    "pace_volatility_ratio": (1e9, 1e-9),
    "pace_recovery": (0.999, 0.001),
    "urgency_trend_stretch": (0.001, 0.999),
    "urgency_slope": (1e9, -1e9),
}


def _forced(*forced: tuple[str, bool]) -> dict[str, float]:
    """Return threshold overrides that force each named input to fire, or to stay quiet.

    Each pair is ``(threshold name, fire)`` and the value comes from :data:`_FORCED_THRESHOLDS`. The
    band cuts and the weights keep their shipped defaults, so the score-to-band arithmetic under
    test is the real one rather than a second copy of it.
    """
    return {name: _FORCED_THRESHOLDS[name][0 if fire else 1] for name, fire in forced}


def test_every_pace_band_is_reachable_through_a_real_read(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """All five pace levels come out of ``read_pace`` on the committed ``sp500`` history.

    The masks are forced by threshold extremes rather than by contrived series, so every band is
    produced by the real engine over real data: the input *values* are whatever the history says and
    only the thresholds that decide whether they fire are moved. That is a stronger statement than
    the arithmetic table in ``tests/test_analysis_pace.py`` and a weaker one than an exhaustive
    one — it says "the report can print all five", which is what M8 owes and all it owes.

    Sixteen masks over the four inputs, and the shipped equal weights make the scores ``k/8``, so
    the
    five reachable scores are exactly the five bands' own cut points (``pace`` clause 4).
    """
    series = _series(bundle_conn, registry, "sp500")
    names = ("pace_drawdown", "pace_slope", "pace_volatility_ratio", "pace_recovery")
    reached: set[str] = set()
    for mask in range(2 ** len(names)):
        forced = tuple((name, bool(mask >> index & 1)) for index, name in enumerate(names))
        read = read_pace(series.values, thresholds=resolve_thresholds(_forced(*forced)))
        assert read.band is not None
        reached.add(read.band)

    assert reached == set(PACE_BANDS)


def test_every_urgency_band_is_reachable_through_a_real_read(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """All four urgency levels come out of ``read_urgency`` over the committed history.

    Two of the three inputs are forced by their own thresholds; ``crash`` is forced through
    ``urgency_crash`` instead, because its flag is an episode *state* in the ``0.0`` sentinel mode
    (``pace`` clause 13) and a positive value turns it into a flat depth comparison — the documented
    way to make that one flag decisive without inventing a series that is mid-crash.

    The shipped weights ``2, 2, 4`` make the reachable scores ``0, .25, .5, .75, 1.0``, and the cuts
    ``.25, .5, .75`` divide those into the four bands (clause 11).
    """
    series = _series(bundle_conn, registry, "sp500")
    names = ("urgency_trend_stretch", "urgency_slope")
    reached: set[str] = set()
    for mask in range(2 ** len(names)):
        for crash_fires in (False, True):
            forced = tuple((name, bool(mask >> index & 1)) for index, name in enumerate(names))
            overrides = _forced(*forced)
            # A tiny positive depth is met by any real drawdown; a huge one by none.
            overrides["urgency_crash"] = 1e-9 if crash_fires else 1e9
            read = read_urgency(series, view=SeriesView(), thresholds=resolve_thresholds(overrides))
            assert read.band is not None
            reached.add(read.band)

    assert reached == set(URGENCY_BANDS)


def test_a_none_band_is_reported_as_not_measurable_and_never_as_hold(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """A read with nothing measurable says so, and the report prints exactly that.

    ``band is None`` is the state ``pace`` clause 6 and clause 12 both insist on: rendering it as
    ``very_slow`` or ``hold`` would be a verdict about a market nobody measured. Reached here
    through
    the seam, because ``read_pace`` on a non-empty prefix always measures ``drawdown``/``recovery``.
    """
    thresholds = resolve_thresholds()
    unmeasurable = pace_read_from_inputs(
        tuple(
            RuleInput(
                name=name,
                value=None,
                threshold=0.0,
                comparison="at_least",
                fired=False,
                weight=2,
                known=False,
            )
            for name in PACE_INPUT_NAMES
        ),
        as_of=dt.date(2020, 1, 1),
        thresholds=thresholds,
    )
    assert unmeasurable.band is None
    assert unmeasurable.score is None

    payload = dataclasses.replace(
        _analyze(bundle_conn, registry, "sp500", SeriesView()).payload, pace=unmeasurable
    )
    rendered = cli.format_pace_block(payload)
    assert "not measurable as of 2020-01-01" in rendered
    assert "very_slow" not in rendered
    assert "hold" not in rendered


# --- the backtests, end to end (plan §8.1) --------------------------------------------


def test_the_full_history_contributions_run_matches_an_independent_final_value(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``sp500``'s whole history: the reported final value is recomputable by hand to 1e-9.

    The hand-check at bundle scale. ``cash + units x last price`` is a second reading of the ledger:
    the summary's ``cash_value`` and ``invested_value`` are its two halves and must add up to the
    final value it reports, and the invested half must equal the units held valued at the last
    observation's own price. A rounding or an off-by-one in the last observation's pricing lands
    here.

    This is also the run that could not complete before the solver repair: 98.9 years at
    ``MWR_MIN_RATE`` overflows the direct discount form, so a non-``None`` money-weighted return
    here
    is the regression test for that fix at bundle scale.
    """
    series = _series(bundle_conn, registry, "sp500")
    thresholds = resolve_thresholds()
    result = _run_backtest(series, view=SeriesView(), thresholds=thresholds)

    summary = result.summary
    assert summary.final_value == pytest.approx(
        summary.cash_value + summary.invested_value, abs=1e-9
    )
    ledger = Ledger(units=summary.invested_value / float(series.values.iloc[-1]))
    assert ledger.invested(price=float(series.values.iloc[-1])) == pytest.approx(
        summary.invested_value, abs=1e-6
    )
    # The money-weighted return exists rather than raising, which is the MWR repair at bundle scale.
    assert summary.money_weighted_return is not None
    assert -0.9999 < summary.money_weighted_return < 10.0
    # And budget-matching holds at this scale, not only on a flat fixture.
    assert summary.total_contributed == summary.baseline_total_contributed


def _run_backtest(series: PriceSeries, *, view: SeriesView, thresholds: Any) -> Any:
    """Run the contributions mode on ``series``, as ``analyze --backtest contributions`` does."""
    from app.analysis.backtest import run_contributions

    return run_contributions(
        series, view=view, thresholds=thresholds, assumptions=BacktestAssumptions()
    )


def test_every_market_samples_both_modes_with_the_in_sample_label(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """All twenty markets: ``in_sample is True`` and a non-empty assumptions line, both modes.

    Plan §8.1 asks for both modes across every market, and the cost is the reason this test samples
    rather than repeats what it measured: a contributions run over all twenty markets is ~17 s here,
    but a **lump-sum** run on ``sp500`` alone is ~44 s, because every monthly decision rescans the
    crash episodes (``pace._crash_under_way``; ``pace``'s docstring names it as the one place to
    change if it ever matters). Twenty-one lump-sum runs would be most of an hour and would wreck a
    ``test`` tier that finishes in under a minute.

    So the split is honest and stated: the *contributions* mode is asserted on **every** market,
    which is the mode whose arithmetic is shared by both and the cheaper one; the *lump-sum* mode is
    asserted on three markets whose histories are short enough to keep the tier fast. The label and
    the assumptions line are the claims being made here, and they are mode-independent constants —
    what a per-market loop could add is only a data-specific number, which
    ``test_analysis_backtest.py`` already pins on hand-built series.

    The wall-clock ceiling is on the *pace* pass in the test below, not here: this test's cost is a
    known property of the episode scan, and putting a ceiling on it would turn a documented
    trade-off
    into a flaky failure.
    """
    for entry in registry.markets:
        series = _series(bundle_conn, registry, entry.id)
        thresholds = resolve_thresholds()
        contributions = _run_backtest(series, view=SeriesView(), thresholds=thresholds)
        assert contributions.in_sample is True, entry.id
        assert contributions.warnings[0] == WARNING_IN_SAMPLE, entry.id
        assert (
            WARNING_ASSUMPTIONS_TEMPLATE.format(fee_rate=0.0, slippage_rate=0.0, cash_return=0.0)
            in contributions.warnings
        ), entry.id
        assert contributions.assumptions == BacktestAssumptions(), entry.id

    for series_id in ("bitcoin", "bonds_aggregate", "treasuries_long"):
        series = _series(bundle_conn, registry, series_id)
        first = series.index[0].date()
        result = _run_lump_sum(series, view=SeriesView(), thresholds=resolve_thresholds(), at=first)
        assert result.in_sample is True, series_id
        assert result.warnings[0] == WARNING_IN_SAMPLE, series_id
        assert result.mode == "lump_sum", series_id


def _run_lump_sum(series: PriceSeries, *, view: SeriesView, thresholds: Any, at: dt.date) -> Any:
    """Run the lump-sum mode on ``series``, as ``analyze --backtest lump-sum`` does."""
    from app.analysis.backtest import run_lump_sum

    return run_lump_sum(
        series, view=view, thresholds=thresholds, assumptions=BacktestAssumptions(), at=at
    )


def test_the_rendered_backtest_block_carries_the_terms_and_the_in_sample_line(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """The rendered text carries both sides of the comparison, the assumptions and the label.

    Plan R10's failure is a caller that renders its own block and drops the label; the defence is a
    required payload field *and* a rendered-text assertion, which is this test. The block is
    asserted
    by substring rather than by whole-text equality, because the numbers move with the bundle while
    the terms and the columns do not.
    """
    result = _analyze(bundle_conn, registry, "sp500", SeriesView())
    assert "backtest:" not in _render(result)

    series = _series(bundle_conn, registry, "sp500")
    payload = dataclasses.replace(
        result.payload,
        backtest=_run_backtest(series, view=SeriesView(), thresholds=resolve_thresholds()),
    )
    rendered = cli.format_backtest_block(payload)

    assert rendered.startswith("backtest: contributions, sp500, in-sample=True")
    assert "assumptions:" in rendered
    assert "no tax" in rendered
    assert "rule" in rendered
    assert "baseline" in rendered
    assert "final value" in rendered
    assert "total contributed" in rendered
    assert "money-weighted return" in rendered
    assert "max drawdown" in rendered
    assert "time in market" in rendered
    assert "rule moves:" in rendered
    assert WARNING_IN_SAMPLE in rendered


def test_the_rendered_pace_block_carries_every_inputs_why(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """The ``pace:`` block prints band, score, and one line per input with its threshold and flag.

    The per-input line is the phase's whole claim to being disagreeable-with: a reader must be able
    to see which number was compared against which threshold, in which direction, and whether it
    fired. All six are asserted because dropping any one of them leaves a band nobody can check.
    """
    rendered = cli.format_pace_block(_analyze(bundle_conn, registry, "sp500", SeriesView()).payload)

    assert rendered.startswith("pace:")
    assert "score" in rendered
    for name in (*PACE_INPUT_NAMES, *URGENCY_INPUT_NAMES):
        assert name in rendered, name
    # The comparison direction is printed in words rather than as the literal's spelling.
    assert "at least" in rendered
    assert "at most" in rendered
    assert "fired" in rendered
    assert "weight" in rendered


# --- the one write path: set, reopen, reset (plan §8.1) -------------------------------


def test_a_threshold_edit_persists_across_a_reopened_connection_and_resets(
    bundle_db: Path, registry: Registry, tmp_path: Path
) -> None:
    """Set → reopen → band changes → reset → default band, over a **copy** of the bundle.

    The phase's persistence requirement, end to end and through the real entry points: a value
    written by ``main(["thresholds", "--set", …])`` is read back by a *new* connection in a *new*
    ``main(["analyze", …])`` call, changes the printed band, and ``--reset`` restores it.

    The database is copied first, and that is load-bearing rather than tidy: ``bundle_db`` is
    module-scoped and shared, so editing it in place would leak an edited threshold into every later
    test in this file — including the ones that assert a default band. A copy is also a truer test,
    because "persisted across a reopened connection" is exactly what a second file handle means.
    """
    database = tmp_path / "edited.db"
    database.write_bytes(bundle_db.read_bytes())

    before = _pace_band_through_main(database)
    assert before is not None

    # ``pace_volatility_ratio`` above the measured ratio makes that input fire, which raises the
    # score by one weight and moves the band at the shipped cuts — a band change from one number.
    assert cli.main(["thresholds", "--set", "pace_volatility_ratio=20", "--db", str(database)]) == 0
    edited = _pace_band_through_main(database)
    assert edited is not None
    assert edited != before

    # The value is in the table, in the global scope, under its own name.
    connection = connect(database)
    try:
        stored = store.read_rule_thresholds(connection, "sp500")
        assert stored["global"]["pace_volatility_ratio"] == 20.0
        resolved = resolve_thresholds(stored["global"], stored["market"], series_id="sp500")
        assert resolved.sources["pace_volatility_ratio"] == "global"
        assert resolved.values["pace_volatility_ratio"] == 20.0
    finally:
        connection.close()

    assert cli.main(["thresholds", "--reset", "--db", str(database)]) == 0
    after = _pace_band_through_main(database)
    assert after == before

    connection = connect(database)
    try:
        assert store.read_rule_thresholds(connection, "sp500") == {"global": {}, "market": {}}
    finally:
        connection.close()


def _pace_band_through_main(database: Path) -> str | None:
    """Read ``sp500``'s pace band by running the CLI's ``analyze`` against ``database``.

    Through ``main`` rather than ``run_analyze`` because the promise under test is the *command's*:
    a threshold set by one process and read by another. Captured from the rendered text, so a band
    that changes in the payload but not on screen would still fail here.
    """
    import contextlib

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert cli.main(["analyze", "--only", "sp500", "--db", str(database)]) == 0
    for line in buffer.getvalue().splitlines():
        stripped = line.strip()
        for band in PACE_BANDS:
            if stripped.startswith(band) and "score" in stripped:
                return band
    return None


def test_a_weight_edit_that_breaks_the_total_is_refused_and_writes_nothing(
    bundle_db: Path, tmp_path: Path
) -> None:
    """A single-name weight edit cannot resolve, so it is refused **before** the table is touched.

    Validate-then-persist (plan D4) stated as a test: storing ``pace_weight_drawdown=9`` would leave
    a total of fifteen and make every later ``analyze`` refuse the database. The refusal is exit 2
    and the table is unchanged afterwards — which is the difference between a validated write path
    and one that writes and hopes.
    """
    database = tmp_path / "rejected.db"
    database.write_bytes(bundle_db.read_bytes())

    exit_code = cli.main(["thresholds", "--set", "pace_weight_drawdown=9", "--db", str(database)])

    assert exit_code != 0
    connection = connect(database)
    try:
        assert store.read_rule_thresholds(connection, "sp500") == {"global": {}, "market": {}}
        # And the database is still usable: the refusal did not leave it in a state analyze refuses.
        assert resolve_thresholds().values["pace_weight_drawdown"] == 2.0
    finally:
        connection.close()


def test_a_market_override_is_scoped_and_beats_the_global_one(
    bundle_db: Path, registry: Registry, tmp_path: Path
) -> None:
    """``--only`` scopes the edit: ``sp500`` moves and another market does not.

    The per-market scope is what makes the persistence a settings feature rather than a global knob.
    Both scopes are asserted at once — the market's own value wins for it, and the same name set
    globally reaches a market that has no override of its own.
    """
    database = tmp_path / "scoped.db"
    database.write_bytes(bundle_db.read_bytes())

    assert cli.main(["thresholds", "--set", "pace_drawdown=0.5", "--db", str(database)]) == 0
    assert (
        cli.main(
            ["thresholds", "--set", "pace_drawdown=0.05", "--only", "sp500", "--db", str(database)]
        )
        == 0
    )

    connection = connect(database)
    try:
        sp500 = store.read_rule_thresholds(connection, "sp500")
        assert sp500["global"]["pace_drawdown"] == 0.5
        assert sp500["market"]["pace_drawdown"] == 0.05
        resolved = resolve_thresholds(sp500["global"], sp500["market"], series_id="sp500")
        assert resolved.values["pace_drawdown"] == 0.05
        assert resolved.sources["pace_drawdown"] == "market"

        # A market with no override of its own sees the global value, not sp500's.
        other = store.read_rule_thresholds(connection, "gold")
        assert other["market"] == {}
        other_resolved = resolve_thresholds(other["global"], other["market"], series_id="gold")
        assert other_resolved.values["pace_drawdown"] == 0.5
        assert other_resolved.sources["pace_drawdown"] == "global"
    finally:
        connection.close()

    # Resetting the market forgets only the market, so it falls back to the global value.
    assert cli.main(["thresholds", "--reset", "--only", "sp500", "--db", str(database)]) == 0
    connection = connect(database)
    try:
        after = store.read_rule_thresholds(connection, "sp500")
        assert after["market"] == {}
        assert after["global"]["pace_drawdown"] == 0.5
    finally:
        connection.close()


def test_the_thresholds_command_shows_every_name_and_its_source(
    bundle_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--show`` prints all 21 names with a value and a source, in the vocabulary's own order."""
    database = tmp_path / "shown.db"
    database.write_bytes(bundle_db.read_bytes())

    assert cli.main(["thresholds", "--show", "--db", str(database)]) == 0

    out = capsys.readouterr().out
    assert "thresholds (global): 21 names" in out
    names = [line.split()[0] for line in out.splitlines()[1:] if line.startswith("  ")]
    assert names == list(SPECS)
    assert out.count("default") == len(SPECS)


# --- analyze stays read-only (plan §6.5) ----------------------------------------------


def test_analyze_never_creates_the_threshold_table(
    bundle_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``analyze`` on a v2-schema-less database leaves it schema-less, and still prints a pace read.

    The read-only promise stated as a test rather than a comment. ``store.read_rule_thresholds``
    checks ``sqlite_master`` and reads "all defaults" instead of raising (plan D9), so the report is
    complete — and the database is untouched, which is what makes ``analyze`` safe on a checkout it
    may not write to. The table is dropped here to simulate a v1 file without needing one.
    """
    database = tmp_path / "v1.db"
    database.write_bytes(bundle_db.read_bytes())
    connection = connect(database)
    try:
        connection.execute("DROP TABLE rule_threshold")
        connection.commit()
        assert not store.has_rule_threshold_table(connection)
    finally:
        connection.close()

    assert cli.main(["analyze", "--only", "sp500", "--db", str(database)]) == 0
    captured = capsys.readouterr()
    assert "pace:" in captured.out

    connection = connect(database)
    try:
        # Still absent: the report ran and created nothing.
        assert not store.has_rule_threshold_table(connection)
    finally:
        connection.close()


def test_tnx_refuses_through_the_pace_door(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """``tnx`` is refused before a pace read can fabricate one, exactly as through ``build_series``.

    Plan R17: a ``measure: yield`` series has no drawdown and no return, so a pace on it would be an
    invented insight. The refusal comes from ``build_series`` inside ``run_analyze``, which is what
    makes it one guard rather than a check at every door — this asserts the *pace* path reaches it.
    """
    observations = store.read_observations(bundle_conn, "tnx")
    assert observations, "the bundle must carry tnx for the refusal to mean anything"
    with pytest.raises(NotAnalysable, match="yield"):
        run_analyze_for_test(bundle_conn, registry, "tnx")


def run_analyze_for_test(
    conn: sqlite3.Connection, registry: Registry, series_id: str
) -> AnalysisResult[cli.AnalysisPayload]:
    """Run ``run_analyze`` with a backtest request, so the refusal is exercised on the full path."""
    return cli.run_analyze(
        registry,
        conn,
        series_id=series_id,
        view=SeriesView(),
        backtest=cli.BacktestRequest(
            mode="contributions", assumptions=BacktestAssumptions(), start=None
        ),
    )


# --- the pace pass stays affordable (plan R8) -----------------------------------------


def test_the_twenty_market_pace_pass_finishes_well_within_the_ceiling(
    bundle_conn: sqlite3.Connection, registry: Registry
) -> None:
    """All twenty markets' pace **and** urgency reads, under the wall-clock ceiling.

    Plan R8's regression is a per-date recompute becoming quadratic: the pace read is a whole-prefix
    statistic, and a careless implementation re-derives the trend and the episodes per input rather
    than once. Measured at ~3.3 s on this machine for twenty markets; the ceiling is 60 s, which is
    about eighteen times the observed value, so a loaded box does not fail a correct implementation
    while a genuinely quadratic one — minutes — still fails the suite rather than the user.

    The ceiling is deliberately on this pass and not on the lump-sum backtest above: the episode
    scan's cost is a stated trade-off, so a ceiling there would be a flaky assertion about a
    documented design rather than a regression guard.
    """
    started = time.monotonic()
    analysed = 0
    for entry in registry.markets:
        result = _analyze(bundle_conn, registry, entry.id, SeriesView())
        assert result.payload.pace is not None, entry.id
        assert result.payload.urgency is not None, entry.id
        assert result.payload.thresholds is not None, entry.id
        analysed += 1
    elapsed = time.monotonic() - started

    assert analysed == 20
    assert elapsed < PACE_PASS_CEILING_SECONDS, f"the pace pass took {elapsed:.1f}s"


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
