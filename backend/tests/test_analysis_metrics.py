"""Tests for CAGR, annualised volatility and rolling N-year returns.

Every series here is hand-built, and each section names the docstring clause of
:mod:`app.analysis.metrics` it pins, so a regression says which decision it broke. Every expected
number is written out in this file as an independent formula or a plan figure — never read back off
the implementation — so a wrong ``ddof``, window or annualisation cannot make a test agree with
itself.

Five fixtures carry the weight of this milestone, and each exists because a plausible wrong
implementation passes without it:

* **The 730-day doubling** (``2018-01-01`` → ``2020-01-01`` with ``100 → 200``) pins the
  calendar-day exponent. ``2 ** (365.25 / 730) - 1`` is ``0.4145493``; a 365-day year, or a
  "two years" reading of the span, gives ``0.4142136``, and the test separates them at
  ``rel=1e-9``. Those two years are chosen deliberately: 2020-01-01 → 2022-01-01 would be 731
  days, because 2020 is a leap year.
* **The designed ±1 % log-return window** pins the volatility convention twice over. With
  ``ddof=1`` and ``sqrt(252)`` the answer is ``0.01 * sqrt(252/251) * sqrt(252) = 0.15906099``;
  ``ddof=0`` would report ``0.15874508`` and an annualisation by ``sqrt(365)`` would report
  ``0.19142993``. Three candidate numbers, two of which a wrong implementation produces.
* **Plan §2.2's four-point fixture** (``2018-01-01``, ``2018-06-01``, ``2020-01-01``, ``2022-01-01``
  with ``100, 150, 90, 120``) is where the calendar window and a row count disagree: the 2-year
  rolling return is ``[-0.10, +0.3333…]`` on the last two rows and ``NaN`` on the first two, while
  any ``rolling(252)`` implementation over four rows is all-``NaN``.
* **The annual-bars fixture** (one bar per 1 January, 2018…2023, each +10 %) is the only one where a
  horizon's opening date is an *observation*, so it is what pins "the first bar on or after the
  anniversary" as the start of a 3-year window — and it is also where the calendar-year convention
  shows: 2018-01-01 → 2023-01-01 is 1826 days, i.e. 4.9993 years, so five bars of +10 % is a CAGR of
  10.0014 %, not exactly 10 %.
* **The leap-day fixture** (``2020-02-29``, ``2021-02-28``, ``2021-03-01``) is where the two
  spellings of "is the window full?" disagree; it is inherited from ``peaks`` and re-pinned here
  because M8 is the second caller of the shared mask.

The last sections pin the **restatement**: :mod:`app.analysis.episodes` addresses M8 by name and
fixes the volatility convention, plan §7 forbids importing that module here, so M8 repeats the three
choices and this file proves the repetition did not drift.
"""

from __future__ import annotations

import ast
import datetime as dt
import inspect
import math
from typing import get_args

import numpy as np
import pandas as pd
import pytest

from app.analysis import metrics, peaks
from app.analysis.episodes import volatility_thresholds
from app.analysis.metrics import (
    CAGR_KEYS,
    DAYS_PER_YEAR,
    ROLLING_RETURN_KEYS,
    SESSIONS_PER_YEAR,
    STDEV_DDOF,
    VOLATILITY_WINDOW,
    annualised_volatility,
    cagr,
    return_statistics,
    rolling_return,
)
from app.analysis.settings import Key

# The seven keys M9 owns. M8 must produce the *other* eleven and must not produce these: asserting
# all eighteen would be M9's test, and asserting them here would let a half-built M9 look finished.
M9_KEYS = {
    "current_drawdown",
    "deepest_drawdown",
    "share_underwater",
    "longest_underwater",
    "all_time_high_age",
    "trend_deviation",
    "percentile",
}

# Plan §2.2's fixture, reused unchanged: the dates are chosen so a calendar window and a row count
# disagree about what the last two rows can see.
PLAN_DATES = ["2018-01-01", "2018-06-01", "2020-01-01", "2022-01-01"]
PLAN_VALUES = [100.0, 150.0, 90.0, 120.0]

# One bar per 1 January, each +10 %: the only fixture whose horizon starts are themselves bars.
ANNUAL_DATES = ["2018-01-01", "2019-01-01", "2020-01-01", "2021-01-01", "2022-01-01", "2023-01-01"]
ANNUAL_VALUES = [100.0, 110.0, 121.0, 133.1, 146.41, 161.051]

# A designed calm window: 252 alternating ±1 % log returns, plus the leading price that makes the
# first return measurable. Every deviation from the zero mean is ±0.01, so the ddof=1 sample
# variance over 252 returns is 252 * 0.01**2 / 251 and annualising multiplies it by sqrt(252).
CALM_STEP = 0.01
CALM_WINDOW_FACTOR = math.sqrt(VOLATILITY_WINDOW / (VOLATILITY_WINDOW - 1))
CALM_ANNUALISED_VOL = CALM_STEP * CALM_WINDOW_FACTOR * math.sqrt(SESSIONS_PER_YEAR)
# The two wrong answers the same window produces, named so the test can refuse them explicitly.
CALM_VOL_AT_DDOF_ZERO = CALM_STEP * math.sqrt(SESSIONS_PER_YEAR)
CALM_VOL_AT_SQRT_365 = CALM_STEP * CALM_WINDOW_FACTOR * math.sqrt(365)

# The first fixture day, a Thursday, so consecutive days walk through a weekend.
FIRST_DAY = dt.date(2020, 1, 2)


# --- helpers --------------------------------------------------------------------------


def _series(values: list[float], dates: list[str] | None = None) -> pd.Series[float]:
    """Return a float64 series named ``sp500`` over ``dates``, or over consecutive days."""
    resolved = (
        [pd.Timestamp(day).date() for day in dates]
        if dates is not None
        else [FIRST_DAY + dt.timedelta(days=offset) for offset in range(len(values))]
    )
    index = pd.DatetimeIndex(resolved, name="date")
    return pd.Series(values, index=index, dtype="float64", name="sp500")


def _rising_series(start: str, end: str) -> pd.Series[float]:
    """Return one point per business day from ``start`` to ``end``, rising by 1 a day from 100."""
    index = pd.bdate_range(start, end, name="date")
    return pd.Series(
        [100.0 + offset for offset in range(len(index))],
        index=index,
        dtype="float64",
        name="sp500",
    )


def _calm_returns() -> list[float]:
    """Return 252 designed alternating ±1 % log returns: one full volatility window."""
    return [value for _ in range(VOLATILITY_WINDOW // 2) for value in (CALM_STEP, -CALM_STEP)]


def _returns_series(returns: list[float], start: str = "2020-01-02") -> pd.Series[float]:
    """Return prices whose successive log returns are exactly ``returns``.

    Built as ``100 * exp(cumsum(returns))`` behind a leading ``100.0``, so ``log(prices).diff()``
    recovers the designed returns to ~1e-16 and a fixture's volatility is a number this file can
    compute in closed form rather than read back off the implementation.
    """
    path = np.concatenate(([0.0], np.cumsum(np.asarray(returns, dtype="float64"))))
    index = pd.bdate_range(start, periods=len(path), name="date")
    return pd.Series(100.0 * np.exp(path), index=index, dtype="float64", name="sp500")


def _calm_prices() -> pd.Series[float]:
    """Return 253 prices whose trailing 252 log returns are exactly :func:`_calm_returns`."""
    return _returns_series(_calm_returns())


def _walk(length: int, seed: int) -> pd.Series[float]:
    """Return a reproducible strictly-positive random walk over business days."""
    generator = np.random.default_rng(seed)
    steps = generator.normal(0.0, 0.01, size=length)
    index = pd.bdate_range("2020-01-01", periods=length, name="date")
    return pd.Series(100.0 * np.exp(np.cumsum(steps)), index=index, dtype="float64", name="sp500")


# --- clause 1: CAGR is geometric over calendar days -----------------------------------
#
# Plan §8.1's figure is "100 -> 200 over a 730-day span ~= 41.4 %", so the fixture is a pair of
# dates exactly 730 calendar days apart. 2018 and 2019 are both ordinary years; the 2020->2022 pair
# (also "two years" by the calendar) would be 731 days, so the tolerance is not decoration.


def test_cagr_of_a_730_day_doubling_is_the_plan_figure() -> None:
    """``2 ** (365.25 / 730) - 1``: the calendar-year convention, not ``0.5``'s answer."""
    doubling = _series([100.0, 200.0], ["2018-01-01", "2020-01-01"])
    assert (pd.Timestamp("2020-01-01") - pd.Timestamp("2018-01-01")).days == 730

    rate = cagr(doubling)

    assert rate == pytest.approx(2.0 ** (DAYS_PER_YEAR / 730.0) - 1.0, rel=1e-12)
    assert rate == pytest.approx(0.4145493070645705, rel=1e-12)
    assert rate == pytest.approx(0.4145, rel=1e-3)  # the plan's "~= 41.4 %"
    # The two wrong spellings, each refused at a tolerance far wider than float noise:
    assert rate != pytest.approx(2.0**0.5 - 1.0, rel=1e-6)  # "two years" -> exponent 0.5
    assert rate != pytest.approx(2.0 ** (365.0 / 730.0) - 1.0, rel=1e-6)  # a 365-day year


def test_cagr_of_a_flat_series_is_exactly_zero() -> None:
    """A constant series grows at 0 %, and it is a real zero rather than a missing answer."""
    flat = _series([100.0] * (VOLATILITY_WINDOW + 48))

    assert cagr(flat) == 0.0
    assert annualised_volatility(flat) == 0.0


def test_cagr_over_a_single_point_is_none() -> None:
    """Plan §8.1's wording: no span, no annualised rate — not 0 % and not an exception."""
    assert cagr(_series([100.0])) is None


def test_cagr_of_a_halving_is_not_the_negation_of_a_doubling() -> None:
    """A geometric rate is asymmetric: losing half is -29.3 %, doubling is +41.45 %."""
    halving = _series([200.0, 100.0], ["2018-01-01", "2020-01-01"])

    rate = cagr(halving)

    assert rate == pytest.approx(0.5 ** (DAYS_PER_YEAR / 730.0) - 1.0, rel=1e-12)
    assert rate == pytest.approx(-0.2930611, rel=1e-6)
    assert rate != pytest.approx(-0.4145493, rel=1e-6)


def test_a_sub_year_span_is_annualised_as_an_extrapolation() -> None:
    """90 days of +10 % annualises to a wild number: the definition, stated (clause 1)."""
    quarter = _series([100.0, 110.0], ["2020-01-01", "2020-03-31"])
    assert (dt.date(2020, 3, 31) - dt.date(2020, 1, 1)).days == 90

    rate = cagr(quarter)

    assert rate == pytest.approx(1.10 ** (DAYS_PER_YEAR / 90.0) - 1.0, rel=1e-12)
    # ~47 % a year out of a 90-day move: the caveat phase 7's explanation must inherit.
    assert rate is not None
    assert rate > 0.45


# --- the CAGR horizons (plan Q5) ------------------------------------------------------


def test_a_horizon_is_skipped_when_the_history_is_shorter() -> None:
    """``None`` for every horizon the series cannot cover, a number for the whole history (Q5)."""
    two_and_a_half_years = _rising_series("2018-01-01", "2020-07-01")

    statistics = return_statistics(two_and_a_half_years)

    assert statistics["cagr"] is not None
    # ~2.5 years: every horizon from 3 years up is skipped rather than reported as a NaN.
    for key in ("cagr_3y", "cagr_5y", "cagr_10y", "cagr_15y", "cagr_20y"):
        assert statistics[key] is None, key


def test_a_horizon_spanning_exactly_n_years_is_measured() -> None:
    """Spanning *exactly* N years is a full window; the boundary rule is ``full_window_mask``'s."""
    annual = _series(ANNUAL_VALUES, ANNUAL_DATES)

    assert cagr(annual, years=5) is not None
    assert cagr(annual, years=10) is None


def test_five_bars_a_year_apart_is_not_exactly_five_years() -> None:
    """1826 days is 4.9993 years, so five +10 % bars is a CAGR of 10.0014 %, not 10 %.

    This is the same float trap as the 730-day fixture seen from the other side: a test demanding
    exactly ``0.10`` would be demanding the row count rather than the calendar.
    """
    annual = _series(ANNUAL_VALUES, ANNUAL_DATES)
    assert (dt.date(2023, 1, 1) - dt.date(2018, 1, 1)).days == 1826

    rate = cagr(annual, years=5)

    assert rate == pytest.approx((161.051 / 100.0) ** (DAYS_PER_YEAR / 1826.0) - 1.0, rel=1e-12)
    assert rate == pytest.approx(0.1000144, rel=1e-6)
    assert rate != 0.10


def test_a_horizon_starts_at_the_first_bar_on_or_after_the_anniversary() -> None:
    """The 3-year window at 2023-01-01 opens on the 2020-01-01 bar, which holds 121."""
    annual = _series(ANNUAL_VALUES, ANNUAL_DATES)

    rate = cagr(annual, years=3)

    assert rate == pytest.approx((161.051 / 121.0) ** (DAYS_PER_YEAR / 1096.0) - 1.0, rel=1e-12)
    assert rate == pytest.approx(0.0999761, rel=1e-6)
    # Starting one bar later would read 133.1 and report 6.56 %: the anniversary bar is the start,
    # not the bar before it and not a row count of three.
    assert rate != pytest.approx((161.051 / 133.1) ** (DAYS_PER_YEAR / 1096.0) - 1.0, rel=1e-4)


def test_a_horizon_takes_the_following_business_day_when_the_anniversary_is_a_weekend() -> None:
    """``2021-01-04 - 1y`` is a Saturday, so the window opens on Monday 2020-01-06's bar."""
    index = pd.bdate_range("2020-01-01", "2021-01-04", name="date")
    values = pd.Series(
        np.linspace(100.0, 200.0, len(index)), index=index, dtype="float64", name="sp500"
    )
    anniversary = pd.Timestamp("2021-01-04") - pd.DateOffset(years=1)
    assert anniversary.weekday() == 5  # Saturday
    expected_start = int(pd.DatetimeIndex(index).searchsorted(anniversary, side="left"))
    assert pd.Timestamp(index[expected_start]) == pd.Timestamp("2020-01-06")
    span_days = (dt.date(2021, 1, 4) - dt.date(2020, 1, 6)).days
    assert span_days == 364

    rate = cagr(values, years=1)

    assert rate == pytest.approx(
        (200.0 / float(values.iloc[expected_start])) ** (DAYS_PER_YEAR / 364.0) - 1.0, rel=1e-12
    )


def test_a_cagr_horizon_and_the_matching_rolling_return_share_one_window() -> None:
    """Plan Q2: one calendar rule across the stat block, so the two families agree."""
    walk = _walk(400, seed=7)
    index = pd.DatetimeIndex(walk.index)
    start_position = int(peaks.window_start_positions(index, 1)[-1])
    span_days = (pd.Timestamp(index[-1]) - pd.Timestamp(index[start_position])).days
    simple_return = float(walk.iloc[-1] / walk.iloc[start_position] - 1.0)

    assert float(rolling_return(walk, years=1).iloc[-1]) == pytest.approx(simple_return, rel=1e-12)
    assert cagr(walk, years=1) == pytest.approx(
        (1.0 + simple_return) ** (DAYS_PER_YEAR / span_days) - 1.0, rel=1e-12
    )


# --- clause 2: the volatility convention ----------------------------------------------


def test_volatility_has_the_hand_computed_ddof_and_annualisation() -> None:
    """``0.01 * sqrt(252 / 251) * sqrt(252)``, and both of its near neighbours are refused.

    One assertion per wrong choice: ``ddof=0`` reports ``0.15874508`` and a ``sqrt(365)``
    annualisation reports ``0.19142993``. The expected value is written as a formula over the
    designed returns, following ``test_analysis_episodes.py``, not read off the implementation.
    """
    values = _calm_prices()
    assert len(values) == VOLATILITY_WINDOW + 1

    vol = annualised_volatility(values)

    assert vol == pytest.approx(CALM_ANNUALISED_VOL, rel=1e-9)
    assert vol == pytest.approx(0.1590610, rel=1e-6)
    assert vol != pytest.approx(CALM_VOL_AT_DDOF_ZERO, rel=1e-9)
    assert vol != pytest.approx(CALM_VOL_AT_SQRT_365, rel=1e-9)
    assert STDEV_DDOF == 1
    assert SESSIONS_PER_YEAR == 252


def test_volatility_is_none_until_the_window_is_full() -> None:
    """252 returns need 253 prices: a shorter series is "not measurable", not a wild estimate."""
    assert annualised_volatility(_walk(VOLATILITY_WINDOW, seed=11)) is None
    assert annualised_volatility(_walk(VOLATILITY_WINDOW + 1, seed=11)) is not None


def test_volatility_reads_only_the_trailing_window() -> None:
    """A wild prefix and a calm tail: trailing ignores the prefix, the sample does not."""
    wild_prefix = np.random.default_rng(3).normal(0.0, 0.08, size=300).tolist()
    values = _returns_series([*wild_prefix, *_calm_returns()])

    trailing = annualised_volatility(values)
    whole_sample = annualised_volatility(values, window=None)

    assert trailing == pytest.approx(CALM_ANNUALISED_VOL, rel=1e-9)
    assert whole_sample is not None
    assert trailing is not None
    assert whole_sample > 4.0 * trailing


def test_volatility_window_argument_is_the_alternative_convention() -> None:
    """``window=None`` is "the whole sample"; a short window is measurable sooner than 252."""
    walk = _walk(60, seed=13)

    assert annualised_volatility(walk) is None
    assert annualised_volatility(walk, window=None) is not None
    assert annualised_volatility(walk, window=30) is not None


def test_volatility_of_a_single_return_window_is_refused() -> None:
    """A stdev over one observation is a divide by zero, so the window has a stated floor."""
    with pytest.raises(ValueError, match="window"):
        annualised_volatility(_series([100.0, 101.0]), window=1)


def test_volatility_is_invariant_to_the_price_scale() -> None:
    """Log returns make the statistic scale-free: a series 1000x larger has the same volatility."""
    values = _calm_prices()
    scaled = _series([float(value) * 1000.0 for value in values.tolist()])

    baseline = annualised_volatility(values)
    rescaled = annualised_volatility(scaled)

    assert baseline is not None
    assert rescaled == pytest.approx(baseline, rel=1e-12)


# --- clause 3: rolling returns are calendar windows, not row counts --------------------


def test_rolling_returns_match_plan_section_2_2_where_a_row_count_cannot() -> None:
    """``[-0.10, +0.3333…]`` on the last two rows; a ``rolling(252)`` spelling is all ``NaN``.

    This is plan §8.1's explicit requirement: "the rolling-window test uses dates where calendar and
    252-row windows disagree, otherwise a ``rolling(252)`` implementation would pass a test named
    rolling 1 year while being wrong about a decade of history".
    """
    four = _series(PLAN_VALUES, PLAN_DATES)
    assert len(four) < 252  # so any 252-row window over this fixture can only report NaN

    series = rolling_return(four, years=2)

    assert [math.isnan(value) for value in series.tolist()] == [True, True, False, False]
    assert float(series.iloc[2]) == pytest.approx(90.0 / 100.0 - 1.0, rel=1e-12)
    assert float(series.iloc[3]) == pytest.approx(120.0 / 90.0 - 1.0, rel=1e-12)


def test_rolling_returns_are_nan_until_the_window_fills() -> None:
    """The first non-NaN row is where the window's opening date reaches the first observation."""
    values = _rising_series("2020-01-01", "2022-12-30")

    series = rolling_return(values, years=1)

    first_full = int(series.notna().to_numpy().argmax())
    assert pd.Timestamp(values.index[first_full]) == pd.Timestamp("2021-01-01")
    assert int(series.isna().sum()) == first_full
    assert int(series.notna().sum()) == len(series) - first_full


def test_a_one_year_rolling_return_at_the_second_annual_bar_is_the_one_step_return() -> None:
    """With bars a year apart, row 1's window opens on row 0, so it is a plain one-step return."""
    annual = _series(ANNUAL_VALUES, ANNUAL_DATES)

    series = rolling_return(annual, years=1)

    assert math.isnan(float(series.iloc[0]))
    assert float(series.iloc[1]) == pytest.approx(110.0 / 100.0 - 1.0, rel=1e-12)
    # Every annual bar after the first is a full one-year window, and all are the same +10 %.
    assert series.iloc[1:].tolist() == pytest.approx([0.10] * 5, rel=1e-12)


def test_a_series_shorter_than_the_window_is_all_nan() -> None:
    """No full window, no return — never a partial-window return dressed up as a 10-year one."""
    short = _series([100.0, 150.0, 90.0], ["2018-01-01", "2018-06-01", "2019-07-01"])

    series = rolling_return(short, years=10)

    assert len(series) == 3
    assert series.isna().all()


def test_rolling_return_preserves_the_index_length_and_name() -> None:
    """Index, length and ``name`` are preserved so the series can be plotted beside its prices."""
    walk = _walk(700, seed=17)

    series = rolling_return(walk, years=1)

    assert list(series.index) == list(walk.index)
    assert series.index.name == "date"
    assert series.name == "sp500"
    assert series.dtype == "float64"
    assert len(series) == len(walk)


def test_rolling_return_does_not_modify_its_input() -> None:
    """Pure by construction: the caller's series is untouched and the same call repeats."""
    walk = _walk(500, seed=19)
    before = walk.copy(deep=True)

    first = rolling_return(walk, years=1)
    second = rolling_return(walk, years=1)

    pd.testing.assert_series_equal(walk, before)
    pd.testing.assert_series_equal(first, second)


def test_the_leap_day_boundary_is_inherited_from_the_shared_mask() -> None:
    """``2020-02-29 + 1y`` is ``2021-02-28`` but ``2021-02-28 - 1y`` is ``2020-02-28``.

    The window at 2021-02-28 therefore opens at 2020-02-28, *before* the first observation, so that
    row is warm-up and its return is ``NaN``. A mask derived from the anchors
    (``index >= index[0] + DateOffset(years=1)``) would call it full, open its window on the
    2020-02-29 bar and report ``+10 %`` — which is the value this test refuses.
    """
    leap = _series([100.0, 110.0, 121.0], ["2020-02-29", "2021-02-28", "2021-03-01"])
    index = pd.DatetimeIndex(leap.index)
    anchor_mask = index >= index[0] + pd.DateOffset(years=1)
    # The two spellings genuinely disagree on the middle row, and that disagreement is the point.
    assert anchor_mask.tolist() == [False, True, True]
    assert peaks.full_window_mask(index, 1).tolist() == [False, False, True]

    series = rolling_return(leap, years=1)

    assert math.isnan(float(series.iloc[0]))
    assert math.isnan(float(series.iloc[1]))
    # The one full window opens on the 2021-02-28 bar (position 1), so the return is +10 % — and
    # specifically not the +21 % an anchor-derived start of position 0 would produce.
    assert float(series.iloc[2]) == pytest.approx(121.0 / 110.0 - 1.0, rel=1e-12)
    assert float(series.iloc[2]) != pytest.approx(121.0 / 100.0 - 1.0)


# --- the statistics mapping and its keys ----------------------------------------------


def test_return_statistics_produces_exactly_the_eleven_members_this_milestone_owns() -> None:
    """M8's half of §8.1's "every Key appears exactly once": eleven, and none of M9's seven."""
    statistics = return_statistics(_walk(400, seed=23))

    expected = set(get_args(Key)) - M9_KEYS
    assert set(statistics) == expected
    assert len(statistics) == len(expected) == 11
    assert set(statistics) <= set(get_args(Key))
    assert not (set(statistics) & M9_KEYS)


def test_every_rolling_horizon_and_cagr_horizon_has_a_key() -> None:
    """The two dicts are the one place a horizon becomes a name, so they must cover the block."""
    statistics = return_statistics(_walk(400, seed=29))

    for key in CAGR_KEYS.values():
        assert key in statistics
    for key in ROLLING_RETURN_KEYS.values():
        assert key in statistics
    assert set(statistics) == {
        "cagr",
        *CAGR_KEYS.values(),
        "volatility",
        *ROLLING_RETURN_KEYS.values(),
    }


def test_return_statistics_has_a_deterministic_horizon_order() -> None:
    """Longest CAGR first, shortest rolling return first: a fixed printing order for M12."""
    statistics = return_statistics(_walk(400, seed=31))

    assert list(statistics) == [
        "cagr",
        "cagr_20y",
        "cagr_15y",
        "cagr_10y",
        "cagr_5y",
        "cagr_3y",
        "volatility",
        "rolling_return_1y",
        "rolling_return_3y",
        "rolling_return_5y",
        "rolling_return_10y",
    ]


def test_a_rolling_return_key_is_the_latest_value_of_its_series() -> None:
    """The dashboard reading: "up 12 % over the last three years", not the mean of the series."""
    walk = _walk(900, seed=37)

    statistics = return_statistics(walk)

    assert statistics["rolling_return_1y"] == pytest.approx(
        float(rolling_return(walk, years=1).iloc[-1]), rel=1e-12
    )
    assert statistics["rolling_return_3y"] == pytest.approx(
        float(rolling_return(walk, years=3).iloc[-1]), rel=1e-12
    )
    assert statistics["volatility"] == pytest.approx(annualised_volatility(walk), rel=1e-12)


def test_return_statistics_on_a_short_history_is_none_rather_than_nan() -> None:
    """A 2.5-year series reports its own numbers and ``None`` for every horizon it cannot cover."""
    statistics = return_statistics(_rising_series("2018-01-01", "2020-07-01"))

    assert statistics["cagr"] is not None
    assert statistics["rolling_return_1y"] is not None
    assert statistics["rolling_return_3y"] is None
    assert statistics["cagr_3y"] is None
    # Never a NaN escaping into the mapping: ``None`` is the skip, and it is what phase 7 explains.
    assert all(value is None or math.isfinite(value) for value in statistics.values())


def test_return_statistics_of_a_flat_series_is_measured_and_zero_where_it_should_be() -> None:
    """A flat series is a fact, not a missing answer: 0 % CAGR and exactly 0.0 volatility.

    The fixture spans more than a calendar year, so the 1-year rolling window genuinely fills: a
    ``None`` here would be indistinguishable from a warm-up, and the zero would prove nothing.
    """
    flat = _series([100.0] * 400)
    assert (flat.index[-1] - flat.index[0]).days > 365

    statistics = return_statistics(flat)

    assert statistics["cagr"] == 0.0
    assert statistics["volatility"] == 0.0
    assert statistics["rolling_return_1y"] == 0.0
    # A year of flat history is a full 1-year window but nowhere near a 3-year one.
    assert statistics["rolling_return_3y"] is None


# --- refusals -------------------------------------------------------------------------


def test_an_empty_series_is_refused_by_every_public_function() -> None:
    """Nothing to measure is a caller error, and one guard gives the one message."""
    empty = _series([])

    with pytest.raises(ValueError, match="empty"):
        cagr(empty)
    with pytest.raises(ValueError, match="empty"):
        annualised_volatility(empty)
    with pytest.raises(ValueError, match="empty"):
        rolling_return(empty, years=1)
    with pytest.raises(ValueError, match="empty"):
        return_statistics(empty)


@pytest.mark.parametrize("bad", [0.0, -1.0])
def test_a_non_positive_observation_is_refused_naming_its_date(bad: float) -> None:
    """``np.log(0)`` is ``-inf``: a NaN statistic phase 7 could not explain (clause 4)."""
    spoiled = _series(
        [100.0, 105.0, bad, 110.0],
        ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"],
    )

    for call in (cagr, annualised_volatility, return_statistics):
        with pytest.raises(ValueError, match="2020-01-06"):
            call(spoiled)
    with pytest.raises(ValueError, match="strictly positive"):
        rolling_return(spoiled, years=1)


def test_a_zero_window_year_is_refused_through_the_shared_helper() -> None:
    """``years=0`` is "the bar itself", not a window: refused once, in ``peaks``."""
    two_points = _series([100.0, 110.0])

    with pytest.raises(ValueError, match="year"):
        rolling_return(two_points, years=0)
    with pytest.raises(ValueError, match="year"):
        cagr(two_points, years=0)


# --- the inheritance test: M8 restates episodes' convention, and must not drift --------


def test_the_volatility_restates_the_episodes_convention_exactly() -> None:
    """Plan §7 forbids importing ``episodes`` here, so the restatement is pinned by comparison.

    :mod:`app.analysis.episodes` addresses M8 by name: one trailing ``ddof=1`` sample stdev of log
    returns over ``VOLATILITY_WINDOW`` sessions annualised by ``sqrt(SESSIONS_PER_YEAR)``. If this
    module ever drifts — a simple-return variant, ``ddof=0``, a calendar window — the volatility
    number would disagree with the threshold that fired the crash beside it.
    """
    walk = _walk(300, seed=41)

    inherited = float(volatility_thresholds(walk, k=1.0).iloc[-1])

    assert annualised_volatility(walk) == pytest.approx(inherited, rel=1e-12)


def test_the_shared_window_constants_come_from_the_module_that_owns_them() -> None:
    """The window arithmetic is imported, not reimplemented (plan R3, ``peaks``' own docstring).

    Read out of the module namespace rather than as ``metrics.window_start_positions``: mypy strict
    forbids implicit re-exports, and adding these two names to this module's public surface would
    promise a re-export nobody wants. What is being pinned is the *identity* of the object.
    """
    namespace = vars(metrics)

    assert namespace["window_start_positions"] is peaks.window_start_positions
    assert namespace["full_window_mask"] is peaks.full_window_mask
    # And the calendar subtraction itself appears nowhere here: one implementation, in ``peaks``.
    assert "DateOffset" not in _module_code_without_docstrings()


# --- purity, the cheap version --------------------------------------------------------
#
# M12 owns the real ``ast`` walk over the pure modules (plan §7). This module has the most reason to
# want a clock — "volatility as of today" is the obvious temptation — so a local guard lives here
# too, where the mistake would be made.


def _module_code_without_docstrings() -> str:
    """Return ``metrics``' source as code only, with every docstring stripped.

    Docstrings and comments are dropped because they *name* the forbidden things on purpose —
    ``rolling_return``'s docstring spells out ``DateOffset(years=n)`` while explaining which
    helper owns that subtraction, and the module docstring names ``datetime.now`` and ``sqlite3``
    among the things this module must not do. What the guard is about is what the code *references*,
    so only the code is inspected.
    """
    tree = ast.parse(inspect.getsource(metrics))
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def test_the_module_takes_no_clock_and_opens_no_file() -> None:
    """No ``datetime.now``, no ``sqlite3``, no ``pathlib`` in the code: plan D1, locally."""
    code = _module_code_without_docstrings()

    assert "datetime.now" not in code
    assert "sqlite3" not in code
    assert "pathlib" not in code
