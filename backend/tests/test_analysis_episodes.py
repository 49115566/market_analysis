"""Tests for drawdown, the underwater curve and both crash-episode definitions.

Every series here is hand-built on **consecutive calendar days**, so the day arithmetic is exact
and ``step`` and ``day`` coincide where the plan's §8.1 numbers say they should; the one fixture
that crosses a weekend exists precisely to prove the fields are calendar days rather than steps.
Each clause of :mod:`app.analysis.episodes`' documented episode rule has its own section, so a
regression names the clause it broke.

Four properties are *pins* rather than features, and each is written down because it would be easy
to "fix" later in a way that breaks the phase's promise:

* **The threshold comparison is strict.** A fall of exactly the threshold starts nothing, which
  matches :mod:`app.ingest.validate`'s wording for the extreme-move rule. The boundary test uses
  25 %, not 20 %: ``80 / 100 - 1`` is ``-0.1999…96`` in float64, so a 20 % boundary test would
  assert the opposite of the intended rule (plan R13).
* **The running peak resets on recovery.** A naive ``cummax``-only implementation passes the
  canonical case and fails the two-cycle case; the peak-reset section is what catches it.
* **Recovery is "at or above" the prior peak** (plan Q3), so a one-day return to the old high
  recovers rather than needing a new high.
* **Durations are calendar days, interval-style**, so ``underwater_days`` equals
  ``peak_to_trough_days + trough_to_recovery_days`` for a recovered episode. The weekend-gap test
  is the tripwire for an implementation that counts steps.

The volatility-scaled sections at the end add the phase's second pin: **the yardstick is the
series' own trailing volatility**, so the same fall that is a crash for bitcoin is nothing for a
bond series. Those fixtures are built from *designed log returns* (:func:`_returns_series`) rather
than listed prices, so the annualised volatility of a prefix is a closed-form number the test
writes down itself (:func:`_alternating_vol`) instead of a number read off the implementation — a
wrong window, ``ddof`` or annualisation in the code cannot make such a test agree with itself.
Every volatile prefix alternates ``+up, -down`` with ``up > down``, so each up-tick is a *strict*
new high: with a symmetric zig-zag the peak would sit on an equal high, clause 2 would keep the
earliest one, and the threshold would be read from a window the fixture did not intend.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_series_equal

from app.analysis.episodes import (
    DEFAULT_CRASH_THRESHOLDS,
    DEFAULT_VOLATILITY_K,
    FALLBACK_CRASH_THRESHOLD,
    SESSIONS_PER_YEAR,
    VOLATILITY_WINDOW,
    Episode,
    current_drawdown,
    deepest_drawdown,
    default_threshold,
    drawdown,
    episodes,
    episodes_by_volatility,
    volatility_thresholds,
)
from app.analysis.settings import SeriesView
from app.ingest.registry import ASSET_CLASSES, load_registry

# A Thursday, so consecutive days walk through a weekend inside a five-point fixture.
FIRST_DAY = dt.date(2020, 1, 2)
THRESHOLD = 0.20


# --- helpers --------------------------------------------------------------------------


def _day(offset: int) -> dt.date:
    """Return the calendar day ``offset`` days after the first fixture day."""
    return FIRST_DAY + dt.timedelta(days=offset)


def _series(
    values: list[float],
    days: list[dt.date] | None = None,
    name: str = "sp500",
) -> pd.Series[float]:
    """Return a float64 series over ``days``, or over consecutive days when none are given."""
    resolved = days if days is not None else [_day(offset) for offset in range(len(values))]
    index = pd.DatetimeIndex(resolved, name="date")
    return pd.Series(values, index=index, dtype="float64", name=name)


def _two_cycles() -> pd.Series[float]:
    """Return a series with one recovered episode followed by one still open at the end.

    ``[100, 120, 90, 60, 130, 140, 100, 120]`` at 20 %: peak 120 falls to 60 (-50 %) and recovers
    at 130, then the peak resets to 130, rises to 140 and falls to 100 (-28.6 %) with no recovery
    before the data ends. Two episodes, one of each kind, which is what the invariant sections
    need.
    """
    return _series([100.0, 120.0, 90.0, 60.0, 130.0, 140.0, 100.0, 120.0])


def _returns_series(returns: list[float], name: str = "sp500") -> pd.Series[float]:
    """Return prices whose successive log returns are exactly ``returns``.

    Built as ``100 * exp(cumsum(returns))`` with a leading ``100.0``, so ``log(prices).diff()``
    recovers the designed returns to ~1e-16 and a fixture's volatility is a number this file can
    compute in closed form rather than read back off the implementation.
    """
    path = np.concatenate(([0.0], np.cumsum(np.asarray(returns, dtype="float64"))))
    return _series((100.0 * np.exp(path)).tolist(), name=name)


def _alternating(count: int, up: float, down: float) -> list[float]:
    """Return ``count`` of each of ``+up`` then ``-down`` as log returns, with ``up > down``.

    ``up > down`` is load-bearing: every up-tick is then a *strict* new high, so the running peak
    is always the most recent up-tick. A symmetric zig-zag would return to the same price, and
    docstring clause 2 keeps the *earliest* equal high — which would put the peak inside the warm-up
    and make a fixture pass for the wrong reason. The threshold-arithmetic tests, which care only
    about the rolling stdev and never about a peak, use :func:`_zigzag` instead.
    """
    assert up > down, "up must exceed down, or the peak stops advancing"
    return [value for _ in range(count) for value in (up, -down)]


def _zigzag(count: int, step: float) -> list[float]:
    """Return ``count`` of each of ``+step`` then ``-step``: a symmetric window with zero mean.

    For the tests that pin the *stdev arithmetic* only. Its deviations from the mean are all
    ``±step``, so the ``ddof=1`` annualised value is a closed-form number. It is deliberately not
    used by any episode fixture: a symmetric zig-zag returns to the same price, so the earliest
    equal high wins and the peak may land inside the warm-up.
    """
    return [value for _ in range(count) for value in (step, -step)]


def _alternating_vol(up: float, down: float) -> float:
    """Return the annualised sample stdev of an ``_alternating`` prefix, written out by hand.

    A window of ``_alternating(126, up, down)`` holds equal numbers of ``+up`` and ``-down``, so
    its mean return is ``(up - down) / 2`` and each observation is that mean plus or minus
    ``(up + down) / 2``. The deviations are therefore all ``±(up + down) / 2``, the sum of squares
    is ``252 * ((up + down) / 2) ** 2``, and the ``ddof=1`` sample variance is that over ``251``.
    Annualising multiplies by ``sqrt(252)``. Nothing here calls pandas, so this is an independent
    formula rather than a mirror of :func:`volatility_thresholds`.
    """
    deviations = (up + down) / 2.0
    return math.sqrt(VOLATILITY_WINDOW * deviations**2 / (VOLATILITY_WINDOW - 1)) * math.sqrt(
        SESSIONS_PER_YEAR
    )


def _calm_returns(up: float, down: float) -> list[float]:
    """Return one full window of designed calm: 252 alternating returns plus a closing up-tick."""
    return [*_alternating(VOLATILITY_WINDOW // 2, up, down), up]


def _volatile_prefix(up: float, down: float) -> pd.Series[float]:
    """Return a 254-row series whose only measurable threshold sits on its final (peak) row.

    ``_calm_returns`` gives 253 returns, and the series carries a leading ``100.0``, so it holds 254
    observations: the first 252 are warm-up, and row 253 is both the first date with a full window
    behind it and — because every up-tick is a strict new high — the running peak. A fall planted
    after this prefix is therefore judged against the designed volatility and nothing else.
    """
    return _returns_series(_calm_returns(up, down))


def _calm_prices(start: float, up: float, down: float) -> list[float]:
    """Return the price path of one designed-calm window beginning at ``start``.

    The prices rather than the returns, so a caller can splice several windows and the designed
    falls between them into one series.
    """
    prices = [start]
    for log_return in _calm_returns(up, down):
        prices.append(prices[-1] * math.exp(log_return))
    return prices[1:]


def _fall_series(prefix: pd.Series[float], fall: float) -> pd.Series[float]:
    """Return ``prefix`` followed by exactly one fall of ``fall`` from its last (peak) price.

    Appended as a price ratio rather than a log return so ``depth`` is the designed fraction
    ``fall``; the single appended row is the trough and the series then ends, leaving the episode
    open — which is all the depth and the start rule need.
    """
    peak = float(prefix.iloc[-1])
    return _series([float(value) for value in prefix.tolist()] + [peak * (1.0 - fall)])


def _fall_ladder(falls: list[float], up: float, down: float) -> pd.Series[float]:
    """Return a calm window, each fall in ``falls``, then a recovery and a calm window.

    The calm window between two falls is what makes the ladder monotone in ``K``: without it the
    recovery jump would land inside the next peak's 252-return window and inflate that peak's
    threshold, so a deeper fall would sit against a looser yardstick and the counts would stop
    decreasing. Each fall is exactly as designed and recovers to its own peak, so every episode is
    recovered and each peak's window is pure calm.
    """
    prices = [100.0, *_calm_prices(100.0, up, down)]
    for fall in falls:
        peak = prices[-1]
        prices.extend([peak * (1.0 - fall), peak])
        prices.extend(_calm_prices(peak, up, down))
    return _series(prices)


# --- the canonical series: the plan's §8.1 answers ------------------------------------


def test_drawdown_is_the_plans_hand_computed_curve() -> None:
    """``[100,120,90,60,130]`` gives ``[0, 0, -0.25, -0.50, 0]``, exactly (§8.1)."""
    curve = drawdown(_series([100.0, 120.0, 90.0, 60.0, 130.0]))

    # 90/120 and 60/120 are binary-exact, so these are equalities rather than tolerances.
    assert list(curve) == [0.0, 0.0, -0.25, -0.5, 0.0]


def test_deepest_and_current_drawdown_on_the_canonical_series() -> None:
    """The deepest point is -50 %, and a series back at its high is not underwater at the end."""
    values = _series([100.0, 120.0, 90.0, 60.0, 130.0])

    assert deepest_drawdown(values) == -0.5
    assert current_drawdown(values) == 0.0


def test_the_canonical_series_has_exactly_one_episode_with_the_plans_figures() -> None:
    """Every column of the description's episode table, on the plan's own series (§8.1)."""
    found = episodes(_series([100.0, 120.0, 90.0, 60.0, 130.0]), threshold=THRESHOLD)

    assert len(found) == 1
    episode = found[0]
    assert episode.peak_date == _day(1)
    assert episode.trough_date == _day(3)
    assert episode.recovery_date == _day(4)
    assert episode.depth == -0.5
    assert episode.peak_to_trough_days == 2
    assert episode.trough_to_recovery_days == 1
    assert episode.underwater_days == 3
    assert episode.recovered is True


# --- an episode still open at the last observation ------------------------------------


def test_unrecovered_episode_has_no_recovery_date_and_no_recovery_leg() -> None:
    """``[100,120,60,80]`` never recovers: three fields say so together (§8.1)."""
    found = episodes(_series([100.0, 120.0, 60.0, 80.0]), threshold=THRESHOLD)

    assert len(found) == 1
    episode = found[0]
    assert episode.recovery_date is None
    assert episode.trough_to_recovery_days is None
    assert episode.recovered is False


def test_unrecovered_episodes_underwater_clock_runs_to_the_last_observation() -> None:
    """The peak (2020-01-03) to the last observation (2020-01-05) is two days, not a clock read."""
    episode = episodes(_series([100.0, 120.0, 60.0, 80.0]), threshold=THRESHOLD)[0]

    assert episode.peak_date == _day(1)
    assert episode.trough_date == _day(2)
    assert episode.depth == -0.5
    assert episode.peak_to_trough_days == 1
    # The clock stops at the last stored bar: a wall-clock reading would grow with time.
    assert episode.underwater_days == 2
    assert episode.underwater_days == episode.peak_to_trough_days + 1


def test_two_point_series_yields_one_open_episode() -> None:
    """The shortest series ``build_series`` allows still has a drawdown and an episode."""
    found = episodes(_series([100.0, 70.0]), threshold=THRESHOLD)

    assert len(found) == 1
    assert found[0].peak_date == _day(0)
    assert found[0].trough_date == _day(1)
    assert found[0].underwater_days == 1
    assert found[0].recovered is False


# --- no episode: a dip that stops short of the threshold ------------------------------


def test_a_dip_below_the_threshold_starts_no_episode() -> None:
    """``[100,120,110,125]`` falls 8.3 % from its peak, so it is a dip and not a crash."""
    values = _series([100.0, 120.0, 110.0, 125.0])

    assert episodes(values, threshold=THRESHOLD) == []
    # The curve still shows the dip: "no episode" is a statement about the threshold, not the data.
    assert float(drawdown(values).iloc[2]) == pytest.approx(-1.0 / 12.0, rel=1e-12)


# --- the threshold boundary is strict -------------------------------------------------


def test_a_fall_exactly_at_the_threshold_starts_no_episode() -> None:
    """25 % is binary-exact, which is why the boundary is tested here and never at 20 % (R13)."""
    assert episodes(_series([100.0, 75.0]), threshold=0.25) == []


def test_a_fall_one_point_past_the_threshold_starts_one() -> None:
    """The other side of the same boundary: ``[100, 74]`` is a 26 % fall, so it is an episode."""
    found = episodes(_series([100.0, 74.0]), threshold=0.25)

    assert len(found) == 1
    assert found[0].depth == pytest.approx(-0.26, rel=1e-12)


# --- recovery is "at or above" the prior peak (Q3) ------------------------------------


def test_recovery_happens_at_the_peak_not_above_it() -> None:
    """``[100,70,100]`` recovers on the third observation: returning to the high is enough."""
    found = episodes(_series([100.0, 70.0, 100.0]), threshold=THRESHOLD)

    assert len(found) == 1
    assert found[0].recovery_date == _day(2)
    assert found[0].trough_to_recovery_days == 1
    assert found[0].recovered is True


# --- the running peak resets on recovery ----------------------------------------------


def test_two_cycles_produce_two_episodes_and_the_second_starts_where_the_first_ended() -> None:
    """``[100,79,100,79,100]``: the reset clause, which a ``cummax``-only pass would get wrong."""
    found = episodes(_series([100.0, 79.0, 100.0, 79.0, 100.0]), threshold=THRESHOLD)

    assert len(found) == 2
    first, second = found
    assert first.peak_date == _day(0)
    assert first.recovery_date == _day(2)
    assert second.peak_date == first.recovery_date == _day(2)
    assert second.recovery_date == _day(4)
    assert first.depth == pytest.approx(-0.21, rel=1e-12)
    assert second.depth == pytest.approx(-0.21, rel=1e-12)


def test_episodes_are_ordered_oldest_first_and_never_overlap() -> None:
    """The order M11's combined timeline reads, and the non-overlap the reset guarantees."""
    found = episodes(_two_cycles(), threshold=THRESHOLD)

    assert [episode.peak_date for episode in found] == [_day(1), _day(5)]
    assert all(
        earlier.recovery_date is not None and earlier.recovery_date <= later.peak_date
        for earlier, later in itertools.pairwise(found)
    )


# --- the running peak keeps the earlier date on an equal high -------------------------


def test_an_equal_high_keeps_the_earlier_peak_date() -> None:
    """``[100,120,120,90]`` topped out on the first 120: a repeat high adds no information."""
    found = episodes(_series([100.0, 120.0, 120.0, 90.0]), threshold=THRESHOLD)

    assert len(found) == 1
    assert found[0].peak_date == _day(1)
    assert found[0].trough_date == _day(3)
    assert found[0].peak_to_trough_days == 2


# --- durations are calendar days, not steps ------------------------------------------


def test_durations_are_calendar_days_across_a_weekend() -> None:
    """A Friday peak and a Monday trough are three days apart and one step apart."""
    friday = dt.date(2020, 1, 3)
    monday = dt.date(2020, 1, 6)
    values = _series([100.0, 70.0], [friday, monday])

    episode = episodes(values, threshold=THRESHOLD)[0]

    assert episode.peak_to_trough_days == 3
    assert len(values) == 2  # one step; a step-counting implementation would report 1


# --- the interval invariant ----------------------------------------------------------


def test_every_recovered_episode_satisfies_the_interval_invariant() -> None:
    """``underwater_days`` is the two legs added, and the three recovery fields agree."""
    found = episodes(_two_cycles(), threshold=THRESHOLD)

    assert len(found) == 2
    for episode in found:
        assert episode.recovered == (episode.recovery_date is not None)
        assert episode.recovered == (episode.trough_to_recovery_days is not None)
    for episode in (entry for entry in found if entry.recovered):
        assert episode.trough_to_recovery_days is not None
        assert (
            episode.underwater_days == episode.peak_to_trough_days + episode.trough_to_recovery_days
        )


# --- the curve functions agree with the episodes -------------------------------------


def test_deepest_drawdown_is_the_curve_minimum_and_the_deepest_depths_depth() -> None:
    """One number, three routes to it: the curve, its minimum, and the episode record."""
    values = _two_cycles()

    curve = drawdown(values)
    found = episodes(values, threshold=THRESHOLD)

    assert deepest_drawdown(values) == pytest.approx(float(curve.min()), rel=1e-12)
    assert deepest_drawdown(values) == pytest.approx(min(e.depth for e in found), rel=1e-12)


def test_current_drawdown_is_the_last_point_of_the_curve() -> None:
    """A series ending below its high is underwater now, and says by how much."""
    values = _two_cycles()

    assert current_drawdown(values) == pytest.approx(float(drawdown(values).iloc[-1]), rel=1e-12)
    assert current_drawdown(values) == pytest.approx(120.0 / 140.0 - 1.0, rel=1e-12)


def test_an_episodes_depth_is_the_curve_at_its_trough() -> None:
    """``depth`` and ``drawdown()`` are one arithmetic, so they cannot report different falls."""
    values = _two_cycles()
    curve = drawdown(values)

    for episode in episodes(values, threshold=THRESHOLD):
        assert episode.depth == pytest.approx(
            float(curve.loc[pd.Timestamp(episode.trough_date)]), rel=1e-12
        )


# --- the curve's own properties ------------------------------------------------------


def test_drawdown_starts_at_zero_is_never_positive_and_keeps_its_identity() -> None:
    """The underwater curve's contract: shape, name, index and sign."""
    values = _series([100.0, 120.0, 90.0, 60.0, 130.0])

    curve = drawdown(values)

    assert float(curve.iloc[0]) == 0.0
    assert (curve <= 0.0).all()
    assert curve.dtype == "float64"
    assert curve.name == "sp500"
    assert curve.index.name == "date"
    assert list(curve.index) == list(values.index)


def test_a_monotone_rising_series_is_never_underwater() -> None:
    """No crash is a fact, not a missing answer: ``0.0`` and no episodes rather than ``NaN``."""
    values = _series([100.0, 110.0, 121.0, 133.1])

    assert episodes(values, threshold=THRESHOLD) == []
    assert list(drawdown(values)) == [0.0, 0.0, 0.0, 0.0]
    assert deepest_drawdown(values) == 0.0
    assert current_drawdown(values) == 0.0


# --- the per-asset-class defaults ----------------------------------------------------


def test_every_asset_class_the_registry_uses_has_a_threshold() -> None:
    """No lookup from a stored ``asset_class`` can fail: the table covers the registry exactly."""
    classes = {entry.asset_class for entry in load_registry().entries}

    assert classes == set(DEFAULT_CRASH_THRESHOLDS)
    assert classes <= ASSET_CLASSES
    for asset_class in sorted(classes):
        assert 0.0 < default_threshold(asset_class) < 1.0


def test_the_documented_defaults_are_the_ones_the_description_names() -> None:
    """Equities ~20 %, bonds ~10 %, crypto 30 %: the three the plan states outright (§6.4)."""
    assert default_threshold("equity") == 0.20
    assert default_threshold("bond") == 0.10
    assert default_threshold("crypto") == 0.30


def test_an_unknown_asset_class_falls_back_instead_of_raising() -> None:
    """``asset_class`` mirrors a free-form registry field, so the lookup has to stay total."""
    assert default_threshold("not_an_asset_class") == FALLBACK_CRASH_THRESHOLD
    assert default_threshold("") == FALLBACK_CRASH_THRESHOLD


# --- refusals ------------------------------------------------------------------------


def test_an_empty_series_is_refused_by_every_curve_function() -> None:
    """No peak to be below: one rule for the three functions rather than an ``IndexError``."""
    empty = _series([])

    with pytest.raises(ValueError, match="empty"):
        drawdown(empty)
    with pytest.raises(ValueError, match="empty"):
        current_drawdown(empty)
    with pytest.raises(ValueError, match="empty"):
        deepest_drawdown(empty)
    with pytest.raises(ValueError, match="empty"):
        episodes(empty, threshold=THRESHOLD)


@pytest.mark.parametrize("threshold", [0.0, 1.0, -0.2, 20.0])
def test_a_threshold_that_is_not_a_fraction_is_refused(threshold: float) -> None:
    """``20`` for "20 %" is a plain caller bug: it would yield an empty table for ever, silently."""
    with pytest.raises(ValueError, match="fraction"):
        episodes(_series([100.0, 70.0]), threshold=threshold)


# --- purity --------------------------------------------------------------------------


def test_episodes_leaves_its_input_unchanged_and_is_deterministic() -> None:
    """No mutation of the caller's series, and the same list twice: pure by construction."""
    values = _two_cycles()
    before = values.copy(deep=True)

    first = episodes(values, threshold=THRESHOLD)
    second = episodes(values, threshold=THRESHOLD)

    assert_series_equal(values, before)
    assert first == second
    assert all(isinstance(episode, Episode) for episode in first)


# --- volatility thresholds: the arithmetic and its warm-up ----------------------------
#
# A calm prefix of alternating ±1 % log returns has a closed-form annualised stdev of
# 0.01 * sqrt(252 / 251) * sqrt(252) ≈ 0.1590610; the top of this section computes it by hand
# rather than asking pandas, so a wrong window, ddof or annualisation cannot agree with itself.
CALM = 0.01
# The annualised stdev of an alternating ±CALM window: every deviation from the zero mean is ±CALM,
# so the ddof=1 sample variance over 252 returns is 252 * CALM**2 / 251, annualised by sqrt(252).
CALM_ANNUALISED_VOL = (
    CALM * math.sqrt(VOLATILITY_WINDOW / (VOLATILITY_WINDOW - 1)) * math.sqrt(SESSIONS_PER_YEAR)
)


def test_volatility_thresholds_has_the_hand_computed_annualised_value() -> None:
    """``iloc[252]`` is ``0.01 * sqrt(252/251) * sqrt(252)``, and the tail is that constant."""
    values = _returns_series(_zigzag(150, CALM))

    thresholds = volatility_thresholds(values, k=1.0)

    assert float(thresholds.iloc[252]) == pytest.approx(CALM_ANNUALISED_VOL, rel=1e-12)
    assert float(thresholds.iloc[-1]) == pytest.approx(CALM_ANNUALISED_VOL, rel=1e-12)
    # Every alternating window is the same window, so a per-date threshold cannot drift.
    assert float(thresholds.iloc[252:].max() - thresholds.iloc[252:].min()) == 0.0


def test_volatility_thresholds_warm_up_shape_is_nan_then_defined() -> None:
    """252 leading ``NaN``s — one per warm-up observation — then one value per remaining date."""
    values = _returns_series(_zigzag(150, CALM))

    thresholds = volatility_thresholds(values)

    assert int(thresholds.isna().sum()) == VOLATILITY_WINDOW
    assert int(thresholds.notna().sum()) == len(values) - VOLATILITY_WINDOW
    assert len(thresholds) == len(values)
    assert list(thresholds.index) == list(values.index)
    assert thresholds.index.name == "date"
    assert thresholds.name == "sp500"
    assert thresholds.dtype == "float64"


def test_volatility_thresholds_scales_linearly_in_k() -> None:
    """``k`` is a plain multiplier: doubling it doubles every defined threshold, exactly."""
    values = _returns_series(_zigzag(150, CALM))

    single = volatility_thresholds(values, k=1.0)
    doubled = volatility_thresholds(values, k=2.0)

    assert_series_equal(doubled.iloc[VOLATILITY_WINDOW:], single.iloc[VOLATILITY_WINDOW:] * 2.0)


def test_an_empty_series_has_no_volatility_thresholds() -> None:
    """Nothing to measure is a caller error: the refusal names "empty", like the curve functions."""
    with pytest.raises(ValueError, match="empty"):
        volatility_thresholds(_series([]))
    with pytest.raises(ValueError, match="empty"):
        episodes_by_volatility(_series([]))


@pytest.mark.parametrize("k", [0.0, -1.5, float("nan"), float("inf")])
def test_a_multiplier_that_is_not_finite_and_positive_is_refused(k: float) -> None:
    """``k=0`` asks for no yardstick and ``k<0`` for a *rise*: both are caller bugs naming ``k``."""
    with pytest.raises(ValueError, match="k="):
        volatility_thresholds(_series([100.0, 70.0]), k=k)


def test_a_series_too_short_to_measure_has_no_thresholds_and_no_episodes() -> None:
    """252 returns need 253 prices: a shorter series is *not measurable*, not an error."""
    values = _returns_series(_zigzag(VOLATILITY_WINDOW // 2, CALM))

    thresholds = volatility_thresholds(values, k=1.0)

    assert len(values) == VOLATILITY_WINDOW + 1  # the last row is the first measurable date
    assert float(thresholds.iloc[-1]) == pytest.approx(CALM_ANNUALISED_VOL, rel=1e-12)
    # One row shorter and there is no full window anywhere in the series.
    stunted = values.iloc[:-1]
    assert bool(volatility_thresholds(stunted).isna().all())
    assert episodes_by_volatility(stunted) == []


# --- the warm-up rule: no peak, no threshold, no episode ------------------------------
#
# The pair of tests below is what makes the rule assertable: the *same* 50 % fall yields nothing
# inside the warm-up and one episode after it, so a passing test cannot be explained by the fall
# being too small.


def test_a_fall_inside_the_warm_up_starts_no_episode() -> None:
    """The peak has no measurable volatility behind it, so nothing can be compared to it."""
    values = _returns_series(_alternating(50, 0.02, 0.01))

    assert int(volatility_thresholds(values).isna().sum()) == len(values)
    assert episodes_by_volatility(_fall_series(values, 0.5)) == []


def test_the_same_fall_after_a_settling_prefix_starts_one_episode() -> None:
    """Only the warm-up differed: this is the other half of the rule, and it must fire."""
    found = episodes_by_volatility(_fall_series(_volatile_prefix(0.02, 0.01), 0.5))

    assert len(found) == 1
    assert found[0].depth == pytest.approx(-0.5, rel=1e-12)


# --- zero volatility never triggers (§8.1) --------------------------------------------


def test_a_flat_series_has_a_zero_threshold_and_starts_no_episode() -> None:
    """No yardstick means no episode — not "the fall of 50 % was nevertheless a crash"."""
    values = _series([100.0] * 300 + [50.0])

    thresholds = volatility_thresholds(values)

    assert float(thresholds.iloc[260]) == 0.0
    assert float(thresholds.iloc[-2]) == 0.0
    assert episodes_by_volatility(values) == []
    # The percentage definition disagrees, which is the point: it needs no yardstick to fire.
    assert len(episodes(values, threshold=THRESHOLD)) == 1


# --- the milestone's headline: one yardstick for every asset class --------------------


def test_the_same_yardstick_judges_a_sleepy_and_a_wild_series() -> None:
    """0.9 sigma is nothing and 1.1 sigma is a crash for *both*: one ``k``, mirrored verdicts."""
    sleepy = _volatile_prefix(0.0013, 0.0012)
    wild = _volatile_prefix(0.032, 0.030)

    sleepy_sigma = _alternating_vol(0.0013, 0.0012)
    wild_sigma = _alternating_vol(0.032, 0.030)
    # The two volatilities differ by a factor of ~25, so "same yardstick" is not a coincidence here.
    assert wild_sigma > 20.0 * sleepy_sigma

    for prefix, sigma in ((sleepy, sleepy_sigma), (wild, wild_sigma)):
        threshold = DEFAULT_VOLATILITY_K * sigma
        just_short = episodes_by_volatility(_fall_series(prefix, 0.9 * threshold))
        just_past = episodes_by_volatility(_fall_series(prefix, 1.1 * threshold))

        assert just_short == [], f"a 0.9 sigma fall is not a crash at k={DEFAULT_VOLATILITY_K}"
        assert len(just_past) == 1
        assert just_past[0].depth == pytest.approx(-1.1 * threshold, rel=1e-12)


def test_the_percentage_definition_ignores_scale_where_the_volatility_one_does_not() -> None:
    """The proof the headline needs: a 15 % fall is a crash for bonds and nothing for bitcoin."""
    sleepy = _fall_series(_volatile_prefix(0.0013, 0.0012), 0.15)
    wild = _fall_series(_volatile_prefix(0.032, 0.030), 0.15)

    # The flat 20 % is blind to scale: neither series falls far enough, whatever its volatility.
    assert episodes(sleepy, threshold=THRESHOLD) == []
    assert episodes(wild, threshold=THRESHOLD) == []
    # Its own volatility separates them: 15 % is 7.5 sigma for bonds and 0.3 sigma for bitcoin.
    assert len(episodes_by_volatility(sleepy)) == 1
    assert episodes_by_volatility(wild) == []


# --- K monotonicity (R9) -------------------------------------------------------------


def test_the_episode_count_decreases_strictly_as_k_rises() -> None:
    """Falls at 1.5, 2.5 and 3.5 sigma drop out one at a time: ``[3, 2, 1, 0]``.

    Strictly decreasing rather than merely non-increasing, so a flipped comparison — which would
    make the counts *increase* — fails here instead of passing a one-sided assertion.
    """
    sigma = _alternating_vol(0.02, 0.01)
    values = _fall_ladder([1.5 * sigma, 2.5 * sigma, 3.5 * sigma], up=0.02, down=0.01)

    counts = [len(episodes_by_volatility(values, k=k)) for k in (1, 2, 3, 4)]

    assert counts == [3, 2, 1, 0]


# --- the threshold is read at the peak, not at each observation ----------------------


def test_a_wild_mid_fall_does_not_un_fire_the_episode() -> None:
    """The at-peak reading: volatility *inside* the fall cannot change the threshold judging it.

    A per-observation implementation would re-read a soaring threshold mid-crash and drop this
    episode, which is why the test exists: it is the distinguishing case between the two readings.
    """
    prefix = _volatile_prefix(0.02, 0.01)
    peak = float(prefix.iloc[-1])
    trough = peak * (1.0 - 2.0 * _alternating_vol(0.02, 0.01))
    # ±40 % daily swings on the way down, all still below the peak, so the episode stays open.
    prices = [*prefix.tolist(), trough * math.exp(0.4), trough, trough * math.exp(0.4), trough]

    found = episodes_by_volatility(_series(prices))

    assert len(found) == 1
    assert found[0].depth == pytest.approx(-2.0 * _alternating_vol(0.02, 0.01), rel=1e-12)


# --- switching definitions never touches the episode fields --------------------------


def test_both_definitions_return_equal_episodes_when_each_fires() -> None:
    """Same ``Episode`` records, so a view can switch ``crash`` without the table changing shape.

    Exact equality rather than field-by-field comparison: ``Episode`` is frozen and
    ``_make_episode`` is its only constructor, so equality is what proves the two paths agree on
    every field at once.
    """
    values = _fall_series(_volatile_prefix(0.0013, 0.0012), 0.20)

    by_percentage = episodes(values, threshold=0.10)
    by_volatility = episodes_by_volatility(values)

    assert by_percentage == by_volatility
    assert len(by_volatility) == 1


# --- the remaining clauses hold on the volatility path too ---------------------------


def test_two_cycles_on_the_volatility_path_reset_and_satisfy_the_invariant() -> None:
    """Peak reset, non-overlap and the interval invariant are the shared scan's, not one path's."""
    sigma = _alternating_vol(0.02, 0.01)
    values = _fall_ladder([3.0 * sigma, 3.0 * sigma], up=0.02, down=0.01)

    found = episodes_by_volatility(values)

    assert len(found) == 2
    assert all(episode.recovered for episode in found)
    assert all(
        episode.recovery_date is not None
        and episode.trough_to_recovery_days is not None
        and episode.underwater_days == episode.peak_to_trough_days + episode.trough_to_recovery_days
        for episode in found
    )
    assert all(
        earlier.recovery_date is not None and earlier.recovery_date <= later.peak_date
        for earlier, later in itertools.pairwise(found)
    )


def test_the_default_k_is_the_one_the_view_carries() -> None:
    """One source of truth: M12 must not be able to resolve a different number from the module's."""
    assert DEFAULT_VOLATILITY_K == 1.5
    assert SeriesView().volatility_k == DEFAULT_VOLATILITY_K


def test_the_volatility_path_leaves_its_input_unchanged_and_is_deterministic() -> None:
    """No mutation of the caller's series, and the same list twice: pure by construction."""
    values = _fall_series(_volatile_prefix(0.02, 0.01), 0.5)
    before = values.copy(deep=True)

    first = episodes_by_volatility(values)
    second = episodes_by_volatility(values)

    assert_series_equal(values, before)
    assert first == second
    assert all(isinstance(episode, Episode) for episode in first)
