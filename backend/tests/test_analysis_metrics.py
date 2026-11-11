"""Tests for the statistics block: returns and volatility, then underwater, trend and percentile.

Every series here is hand-built, and each section names the docstring clause of
:mod:`app.analysis.metrics` it pins, so a regression says which decision it broke. Every expected
number is written out in this file as an independent formula or a plan figure — never read back off
the implementation — so a wrong ``ddof``, window or annualisation cannot make a test agree with
itself.

Five fixtures carry the weight of the return-and-volatility half of this milestone, and each exists
because a plausible wrong implementation passes without it:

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

The M9 half rests on three conventions, each of which has a defensible opposite, so each is pinned
by a test that **fails for the other reading**:

* **Underwater time is calendar days over intervals, not bars.** Plan §2.2's fixture
  ``[100, 120, 90, 60, 130]`` over consecutive days is one stretch from ``120``'s date to ``130``'s
  date — three days — so ``share_underwater`` is ``0.75`` and ``longest_underwater`` is ``3.0``.
  The bar-count answers (``0.4`` and ``2.0``) are refused explicitly. A second, gappier fixture
  (``2020-01-01``, ``2020-02-01``, ``2020-03-01``) separates days from bars by 60 against 1.
* **``percentile_rank`` is the rank of the last observation, not a level.** ``np.percentile`` is the
  inverse operation, and a test asserts that feeding the rank back in recovers the level while the
  raw ``np.percentile`` of the same data returns something else entirely.
* **The percentile's tie convention is the weak rank rescaled.** On ``[1, 2, 2]`` the last
  observation *is* the highest, so the answer is ``1.0`` — and the ``count(< last) / (n - 1)``
  alternative's ``0.5`` is written out as an explicit ``!=``.

The trend needs one convention of its own: its abscissa is **calendar days since the first
observation**, so the fixture is built on uneven gaps (``2020-01-01``, ``2020-01-02``,
``2020-01-08``, ``2020-01-20``) where a row-position fit gives a slope five times too steep.

The last sections pin the **restatement and the imports**: :mod:`app.analysis.episodes` addresses
M8 by name and fixes the volatility convention, so M8 repeats the three choices and this file proves
the repetition did not drift; and the underwater statistics *import* the drawdown curve rather than
restating it, which is pinned by object identity the way M8 pins the shared window helpers.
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

from app.analysis import episodes as episodes_module
from app.analysis import metrics, peaks
from app.analysis.episodes import volatility_thresholds
from app.analysis.metrics import (
    CAGR_KEYS,
    DAYS_PER_YEAR,
    MIN_PERCENTILE_POINTS,
    MIN_POINTS_FOR_TREND,
    ROLLING_RETURN_KEYS,
    SESSIONS_PER_YEAR,
    STDEV_DDOF,
    VOLATILITY_WINDOW,
    TrendFit,
    annualised_volatility,
    cagr,
    linear_trend,
    longest_underwater,
    percentile_rank,
    return_statistics,
    rolling_return,
    share_underwater,
    trend_deviation,
    underwater_and_trend_statistics,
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

# M9's fixed insertion order, mirrored from ``underwater_and_trend_statistics``: two drawdowns, two
# underwater statistics, the high's age, the trend deviation, the percentile.
M9_KEY_ORDER = [
    "current_drawdown",
    "deepest_drawdown",
    "share_underwater",
    "longest_underwater",
    "all_time_high_age",
    "trend_deviation",
    "percentile",
]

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

# --- M9 fixtures ----------------------------------------------------------------------
#
# Plan §2.2's five-point series over **consecutive** days: one stretch under water, from the 120's
# date to the 130's date. Three of the four calendar days in the span are in it, so the share is
# ``0.75`` and the longest stretch is ``3.0``. The bar-count answers are ``2/5`` and ``2.0``, and
# both are refused by name in the tests below.
UNDERWATER_VALUES = [100.0, 120.0, 90.0, 60.0, 130.0]

# The gappier fixture: one point a month, floored, then recovered, with one quiet month after. The
# single stretch runs 2020-01-01 -> 2020-04-01 = 91 calendar days against a span of
# 2020-01-01 -> 2020-06-01 = 152 days, so the share is 91/152 and the longest stretch is 91.0. A
# bar-count reading of the same curve says 2 of 4 bars, so the two answers differ by a third and no
# tolerance can hide a mix-up.
GAPPED_DATES = ["2020-01-01", "2020-02-01", "2020-03-01", "2020-04-01", "2020-06-01"]
GAPPED_VALUES = [100.0, 80.0, 90.0, 100.0, 100.0]
GAPPED_UNDERWATER_DAYS = 91
GAPPED_SPAN_DAYS = 152

# An uneven-gap fixture for the trend: the abscissa is calendar days, so rows 1 and 2 are 1 and 7
# days out rather than 1 and 2. A row-position fit reports a slope of 0.0561/day here against the
# calendar answer of 0.00776/day — seven times too steep.
TREND_DATES = ["2020-01-01", "2020-01-02", "2020-01-08", "2020-01-20"]
TREND_VALUES = [100.0, 105.0, 112.0, 118.0]

# The designed growth rate of the exact-exponential fixture: 0.1 % a *calendar* day, so the
# annualised slope must equal ``exp(0.001 * 365.25) - 1`` and the CAGR of the same series must too.
TREND_DAILY_LOG = 0.001
TREND_START_VALUE = 100.0
TREND_ANNUALISED = math.exp(TREND_DAILY_LOG * DAYS_PER_YEAR) - 1.0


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


def _exponential_series(length: int = 300, start: str = "2020-01-01") -> pd.Series[float]:
    """Return an exact exponential over business days: ``100 * exp(0.001 * calendar days)``.

    The exponent uses **calendar days since the first observation**, so on a five-day-a-week index
    the series is not a row-position exponential — which is the point: an implementation fitting
    ``x = arange(n)`` recovers a different slope from this fixture than one fitting days.
    """
    index = pd.bdate_range(start, periods=length, name="date")
    days = np.asarray((index - index[0]).days, dtype="float64")
    return pd.Series(
        TREND_START_VALUE * np.exp(TREND_DAILY_LOG * days),
        index=index,
        dtype="float64",
        name="sp500",
    )


def _hand_ols(values: list[float], days: list[int]) -> tuple[float, float, float]:
    """Return ``(slope, intercept, r_squared)`` of ``log(values)`` on ``days``, computed here.

    An independent closed-form least squares written in the test file, so the trend assertions
    compare the implementation against arithmetic rather than against itself.
    """
    x = np.asarray(days, dtype="float64")
    y = np.log(np.asarray(values, dtype="float64"))
    x_mean, y_mean = float(x.mean()), float(y.mean())
    dx = x - x_mean
    slope = float(np.dot(dx, y - y_mean) / np.dot(dx, dx))
    intercept = y_mean - slope * x_mean
    residual = y - (intercept + slope * x)
    r_squared = 1.0 - float(np.dot(residual, residual)) / float(np.dot(y - y_mean, y - y_mean))
    return slope, intercept, r_squared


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


# --- clause 5/6: underwater statistics are calendar days over intervals ----------------
#
# Plan §8.1's fixture is ``[100, 120, 90, 60, 130]``: the drawdown curve is ``[0, 0, -0.25, -0.50,
# 0]``, so the one stretch runs from the 120's observation to the 130's. Over consecutive days that
# is three calendar days of a four-day span (0.75), and the two bar-count answers on the same curve
# are 2 of 5 bars (0.4) and a length of 2. Everything below refuses those by name.


def test_share_underwater_counts_calendar_days_not_bars() -> None:
    """``3/4 = 0.75`` on plan §8.1's fixture; the bar-count ``0.4`` is refused explicitly."""
    plan = _series(UNDERWATER_VALUES)

    share = share_underwater(plan)

    assert share == pytest.approx(0.75, rel=1e-12)
    # The two readings a bar count would produce, each wrong in a different way: a share of *bars*
    # under water (2/5) and a share of *steps* in a stretch (1/2 of the curve's non-zero entries).
    assert share != pytest.approx(2 / 5, rel=1e-6)
    assert share != pytest.approx(0.50, rel=1e-6)


def test_longest_underwater_is_the_whole_stretch_in_calendar_days() -> None:
    """Peak 120 to recovery 130 is three days, and the peak-and-trough bar count is refused."""
    plan = _series(UNDERWATER_VALUES)
    assert (plan.index[-1] - plan.index[1]).days == 3

    longest = longest_underwater(plan)

    assert longest == pytest.approx(3.0, rel=1e-12)
    # A count of the curve's strictly negative entries (2) is the tempting bar answer, not a length.
    assert longest != pytest.approx(2.0, rel=1e-6)


def test_the_underwater_statistics_still_count_a_dip_below_a_crash_threshold() -> None:
    """A 15 % dip contributes: the statistics take no ``threshold``, so no episode rule gates them.

    ``episodes(values, threshold=0.20)`` reports nothing on this series — the fall never exceeds
    20 % — while the same series is genuinely under water for the middle three days. If a threshold
    ever leaked into these two functions, this is the test that fails. The peak is deliberately the
    *second* bar, so the stretch cannot be confused with "the whole span"; a series whose peak is
    its first observation is under water from the first day to its recovery by definition.
    """
    shallow = _series([90.0, 100.0, 90.0, 85.0, 100.0])
    assert episodes_module.episodes(shallow, threshold=0.20) == []
    assert (shallow.index[-1] - shallow.index[1]).days == 3
    assert (shallow.index[-1] - shallow.index[0]).days == 4

    assert longest_underwater(shallow) == pytest.approx(3.0, rel=1e-12)
    assert share_underwater(shallow) == pytest.approx(3 / 4, rel=1e-12)
    # The bar count of the same stretch is one bar shorter than its length in calendar days.
    assert longest_underwater(shallow) != pytest.approx(2.0, rel=1e-6)


def test_an_unrecovered_stretch_runs_to_the_last_observation() -> None:
    """``[100, 120, 60, 80]`` is still under water: 120's date to the last bar, and no clock."""
    falling = _series([100.0, 120.0, 60.0, 80.0])

    assert longest_underwater(falling) == pytest.approx(2.0, rel=1e-12)
    assert share_underwater(falling) == pytest.approx(2 / 3, rel=1e-12)
    # And it is the *same* stretch the unrecovered Episode reports, so table and block agree.
    episode = episodes_module.episodes(falling, threshold=0.20)[0]
    assert episode.recovered is False
    assert float(episode.underwater_days) == longest_underwater(falling)


def test_a_series_making_new_highs_is_never_underwater() -> None:
    """Zero time under water is a fact (``0.0``); a stretch that never happened has no length."""
    rising = _rising_series("2020-01-01", "2020-03-01")

    assert share_underwater(rising) == 0.0
    assert longest_underwater(rising) is None


def test_an_exact_return_to_the_high_closes_the_stretch_with_no_epsilon() -> None:
    """``[100, 100]`` is not under water: ``value / cummax - 1.0`` is exactly ``0.0`` (clause 6)."""
    flat_pair = _series([100.0, 100.0])
    share = share_underwater(flat_pair)

    assert share == 0.0
    assert longest_underwater(flat_pair) is None
    # A series that falls and returns *exactly* to its old high is one closed stretch, not open.
    round_trip = _series([100.0, 80.0, 100.0])
    assert longest_underwater(round_trip) == pytest.approx(2.0, rel=1e-12)


def test_underwater_time_is_days_where_a_bar_count_would_be_off_by_a_factor_of_thirty() -> None:
    """A monthly fixture: one stretch of 91 calendar days over a 152-day span.

    The bar-count reading of the same curve is 2 of 4 bars, so a unit mix-up is not a rounding
    difference — it is a third of the answer.
    """
    gapped = _series(GAPPED_VALUES, GAPPED_DATES)
    assert (dt.date(2020, 4, 1) - dt.date(2020, 1, 1)).days == GAPPED_UNDERWATER_DAYS
    assert (dt.date(2020, 6, 1) - dt.date(2020, 1, 1)).days == GAPPED_SPAN_DAYS

    assert longest_underwater(gapped) == pytest.approx(float(GAPPED_UNDERWATER_DAYS), rel=1e-12)
    assert share_underwater(gapped) == pytest.approx(
        GAPPED_UNDERWATER_DAYS / GAPPED_SPAN_DAYS, rel=1e-12
    )
    assert share_underwater(gapped) != pytest.approx(2 / 4, rel=1e-6)


def test_share_underwater_over_a_zero_span_is_none() -> None:
    """A share of no time is undefined rather than 0 %, so a single-dated series says ``None``."""
    same_day = pd.Series(
        [100.0, 90.0],
        index=pd.DatetimeIndex([pd.Timestamp("2020-01-02"), pd.Timestamp("2020-01-02")]),
        dtype="float64",
        name="sp500",
    )

    assert share_underwater(same_day) is None
    assert longest_underwater(same_day) == 0.0


# --- clause 7: the log-linear trend ----------------------------------------------------


def test_the_trend_of_an_exact_exponential_recovers_its_rate() -> None:
    """``slope_per_day == 0.001`` and ``annualised_slope == exp(0.001 * 365.25) - 1``."""
    exponential = _exponential_series()

    fit = linear_trend(exponential)

    assert fit is not None
    assert isinstance(fit, TrendFit)
    assert fit.slope_per_day == pytest.approx(TREND_DAILY_LOG, rel=1e-12)
    assert fit.annualised_slope == pytest.approx(TREND_ANNUALISED, rel=1e-12)
    assert fit.r_squared == pytest.approx(1.0, rel=1e-9)
    # The intercept is log(100) at the first observation, which is where the fit's ``x`` is zero.
    assert fit.intercept == pytest.approx(math.log(TREND_START_VALUE), rel=1e-12)


def test_the_annualised_trend_slope_equals_the_cagr_on_an_exact_exponential() -> None:
    """Both recover one growth rate, so the two numbers beside each other cannot disagree."""
    exponential = _exponential_series()

    fit = linear_trend(exponential)

    assert fit is not None
    assert fit.annualised_slope == pytest.approx(cagr(exponential), rel=1e-9)


def test_trend_deviation_is_zero_on_the_fit_line_and_signed_off_it() -> None:
    """Plan §8.1: "trend deviation is 0 at the fit line"; below the line is negative (clause 7)."""
    exponential = _exponential_series()
    below = exponential.copy()
    below.iloc[-1] = float(exponential.iloc[-1]) * 0.90

    assert trend_deviation(exponential) == pytest.approx(0.0, abs=1e-9)
    deviation = trend_deviation(below)
    assert deviation is not None
    assert deviation < 0.0
    # A 10 % shave off the last observation is a deviation of roughly -9.9 %, because the fit
    # itself moves a little toward the shaved point — a fractional distance, never the log residual.
    assert deviation == pytest.approx(-0.0987, abs=1e-3)
    assert deviation != pytest.approx(-math.log(1.0 / 0.90), rel=1e-3)


def test_the_trend_abscissa_is_calendar_days_not_row_positions() -> None:
    """On uneven gaps the two fits disagree by 7x, so a row-position implementation fails here.

    ``2020-01-01, 2020-01-02, 2020-01-08, 2020-01-20`` are 0, 1, 7 and 19 days out, but rows 0, 1,
    2 and 3. The day-based slope is ``0.0077610``/day and the row-based one ``0.0561082``/row.
    """
    gapped = _series(TREND_VALUES, TREND_DATES)
    day_slope, day_intercept, day_r2 = _hand_ols(TREND_VALUES, [0, 1, 7, 19])
    row_slope, _, _ = _hand_ols(TREND_VALUES, [0, 1, 2, 3])
    assert day_slope == pytest.approx(0.0077610, rel=1e-5)
    assert row_slope == pytest.approx(0.0561082, rel=1e-5)

    fit = linear_trend(gapped)

    assert fit is not None
    assert fit.slope_per_day == pytest.approx(day_slope, rel=1e-12)
    assert fit.intercept == pytest.approx(day_intercept, rel=1e-12)
    assert fit.r_squared == pytest.approx(day_r2, rel=1e-12)
    assert fit.slope_per_day != pytest.approx(row_slope, rel=1e-3)
    # The deviation is the fractional distance to that fitted line, computed here independently.
    fitted_last = math.exp(day_intercept + day_slope * 19)
    assert trend_deviation(gapped) == pytest.approx(
        float(TREND_VALUES[-1]) / fitted_last - 1.0, rel=1e-12
    )


def test_a_two_point_trend_is_perfect_and_a_one_point_trend_is_none() -> None:
    """Two points determine a line (``R² == 1.0``); one point is not a trend (clause 7)."""
    pair = _series([100.0, 200.0], ["2020-01-01", "2020-01-03"])

    fit = linear_trend(pair)

    assert fit is not None
    assert fit.slope_per_day == pytest.approx(math.log(2.0) / 2.0, rel=1e-12)
    assert fit.r_squared == 1.0
    assert trend_deviation(pair) == pytest.approx(0.0, abs=1e-12)

    assert linear_trend(_series([100.0])) is None
    assert trend_deviation(_series([100.0])) is None
    assert MIN_POINTS_FOR_TREND == 2


def test_a_flat_series_has_a_zero_slope_and_a_perfect_fit() -> None:
    """A flat series is fitted perfectly by its own horizontal line, so ``R²`` is ``1.0``.

    ``ss_tot`` is a sum of rounding noise there, which is why the module special-cases it: dividing
    by that noise would report an arbitrary ``R²`` for a series with no spread to explain.
    """
    flat = _series([100.0] * 50)

    fit = linear_trend(flat)

    assert fit is not None
    assert fit.slope_per_day == 0.0
    assert fit.annualised_slope == 0.0
    assert fit.r_squared == 1.0
    assert trend_deviation(flat) == 0.0


def test_a_zero_span_has_no_trend() -> None:
    """Every observation on one date: ``Σ(x-x̄)² == 0``, so there is no slope to estimate."""
    same_day = pd.Series(
        [100.0, 110.0],
        index=pd.DatetimeIndex([pd.Timestamp("2020-01-02"), pd.Timestamp("2020-01-02")]),
        dtype="float64",
        name="sp500",
    )

    assert linear_trend(same_day) is None
    assert trend_deviation(same_day) is None


# --- clause 8: the percentile rank of the last observation -----------------------------
#
# The convention is the weak rank rescaled: ``(count(<= last) - 1) / (n - 1)``. It is *not*
# ``np.percentile(history, p)``, which takes a rank and returns a level, and the tie case is what
# separates it from ``count(< last) / (n - 1)``.


def test_percentile_of_the_highest_is_one_and_of_the_lowest_is_zero() -> None:
    """Plan §8.1's two endpoints, each on a history where the last observation *is* that extreme."""
    highest = _series([10.0, 40.0, 20.0, 50.0])
    lowest = _series([50.0, 20.0, 40.0, 10.0])

    assert percentile_rank(highest) == pytest.approx(1.0, rel=1e-12)
    assert percentile_rank(lowest) == pytest.approx(0.0, abs=1e-12)


def test_percentile_of_a_middle_observation_is_its_hand_computed_rank() -> None:
    """Of five observations, three are at or below the last, so ``(3 - 1) / 4 = 0.5``."""
    history = [10.0, 50.0, 40.0, 20.0, 30.0]
    at_or_below = sum(1 for value in history if value <= history[-1])
    assert at_or_below == 3

    assert percentile_rank(_series(history)) == pytest.approx((at_or_below - 1) / 4, rel=1e-12)
    assert percentile_rank(_series(history)) == pytest.approx(0.5, rel=1e-12)


def test_a_tied_high_reads_one_and_not_the_weak_alternative() -> None:
    """``[1, 2, 2]``: the last observation *is* the highest, so ``1.0`` — never ``0.5``.

    ``count(values < last) / (n - 1)`` is ``1/2`` on this fixture. That spelling fails plan §8.1's
    "the percentile of the highest observation is 1.0" the moment the high was made twice, which for
    a market that revisits a level is the ordinary case rather than a curiosity.
    """
    tied = _series([1.0, 2.0, 2.0])
    at_or_below = sum(1 for value in [1.0, 2.0, 2.0] if value <= 2.0)
    strictly_below = sum(1 for value in [1.0, 2.0, 2.0] if value < 2.0)
    assert (at_or_below, strictly_below) == (3, 1)

    rank = percentile_rank(tied)

    assert rank == pytest.approx(1.0, rel=1e-12)
    assert rank != pytest.approx(strictly_below / 2, rel=1e-9)  # 0.5, the refused convention


def test_a_flat_series_is_at_the_top_of_its_own_range() -> None:
    """Every observation is at or below the last, so a flat history reads ``1.0`` throughout."""
    assert percentile_rank(_series([5.0] * 20)) == pytest.approx(1.0, rel=1e-12)


def test_a_single_observation_has_no_rank() -> None:
    """One point is trivially both the highest and the lowest: a tautology, not a rank."""
    assert percentile_rank(_series([100.0])) is None
    assert MIN_PERCENTILE_POINTS == 2


def test_the_percentile_is_a_rank_and_not_the_inverse_level_operation() -> None:
    """``np.percentile`` takes a rank and returns a level; this returns the rank of the last point.

    On ``[10, 50, 40, 20, 30]`` the last observation is ``30``, whose rank is ``0.5``. Feeding that
    rank back into ``np.percentile`` recovers ``30`` — the inverse relationship, which is why a test
    had to make the confusion impossible. The level at the *same* rank is the same number here by
    construction; what separates the two functions is that a rank of ``0.75`` would be a *level* of
    ``40``, and ``percentile_rank`` never returns a price.
    """
    history = [10.0, 50.0, 40.0, 20.0, 30.0]
    rank = percentile_rank(_series(history))

    assert rank is not None
    assert rank == pytest.approx(0.5, rel=1e-12)
    # The inverse: a rank of 0.5 selects the level 30, which is the last observation.
    assert float(np.percentile(history, rank * 100.0)) == pytest.approx(history[-1], rel=1e-12)
    # And the two functions are not interchangeable: 0.75 is a *level* of 40 in np.percentile's
    # units, while percentile_rank of an observation at 40 in this history is not 0.75.
    assert float(np.percentile(history, 75.0)) == pytest.approx(40.0, rel=1e-12)
    assert percentile_rank(_series([10.0, 50.0, 40.0, 20.0, 40.0])) != pytest.approx(0.40, rel=1e-6)


# --- clause 9: the block mapping and the completeness of ``Key`` -----------------------


def test_underwater_and_trend_statistics_produces_exactly_the_seven_members_it_owns() -> None:
    """M9's half of §8.1's "every Key appears exactly once": seven members, no more, no fewer."""
    statistics = underwater_and_trend_statistics(_walk(400, seed=43))

    assert set(statistics) == M9_KEYS
    assert len(statistics) == len(M9_KEYS) == 7
    assert set(statistics) <= set(get_args(Key))


def test_the_two_statistics_mappings_partition_every_key() -> None:
    """§8.1's "every ``Key`` appears exactly once", proved here without waiting for M12.

    The union is the whole closed ``Literal`` and the two mappings are disjoint, so no key can be
    produced by both entry points (phase 7 would have to choose which explanation applies) and none
    can be produced by neither (phase 7 could not explain a number nobody emits).
    """
    walk = _walk(900, seed=47)

    returns = return_statistics(walk)
    underwater = underwater_and_trend_statistics(walk)

    assert set(returns) | set(underwater) == set(get_args(Key))
    assert not (set(returns) & set(underwater))
    assert len(returns) + len(underwater) == len(set(get_args(Key))) == 18
    # The merge the docstring promises is every key, once, in one stated order.
    merged = {**returns, **underwater}
    assert set(merged) == set(get_args(Key))
    assert list(merged) == [*returns, *underwater]


def test_underwater_and_trend_statistics_has_a_deterministic_order() -> None:
    """A fixed order — two drawdowns, two underwater, the high's age, trend, rank — for M12."""
    statistics = underwater_and_trend_statistics(_walk(400, seed=53))

    assert list(statistics) == M9_KEY_ORDER


def test_the_block_carries_the_episode_and_peak_numbers_rather_than_recomputing_them() -> None:
    """``current_drawdown``, ``deepest_drawdown`` and the high's age are neighbours' numbers."""
    walk = _walk(600, seed=59)

    statistics = underwater_and_trend_statistics(walk)

    # ``vars(metrics)`` because mypy strict forbids implicit re-exports, and these three names are
    # the sibling modules' — the block reads them, it does not promise to re-publish them.
    namespace = vars(metrics)
    assert statistics["current_drawdown"] == namespace["current_drawdown"](walk)
    assert statistics["deepest_drawdown"] == namespace["deepest_drawdown"](walk)
    assert statistics["all_time_high_age"] == float(peaks.all_time_high(walk).age_days)
    assert statistics["share_underwater"] == pytest.approx(share_underwater(walk), rel=0)
    assert statistics["longest_underwater"] == pytest.approx(
        float(longest_underwater(walk) or 0.0), rel=0
    )
    assert statistics["trend_deviation"] == pytest.approx(trend_deviation(walk) or 0.0, rel=0)
    assert statistics["percentile"] == pytest.approx(percentile_rank(walk) or 0.0, rel=0)


def test_the_block_never_lets_a_nan_escape() -> None:
    """Every value is a finite float or ``None``: a ``NaN`` is a number phase 7 cannot explain."""
    for series in (_rising_series("2018-01-01", "2020-07-01"), _walk(900, seed=61)):
        statistics = underwater_and_trend_statistics(series)
        assert all(
            value is None or (isinstance(value, float) and math.isfinite(value))
            for value in statistics.values()
        ), statistics


def test_the_block_on_a_short_history_is_none_only_where_it_is_unmeasurable() -> None:
    """A 20-bar history measures every key, and a 2-bar one reports only what it can."""
    short = _walk(20, seed=67)
    measured = underwater_and_trend_statistics(short)
    assert all(value is not None for value in measured.values()), measured

    pair = underwater_and_trend_statistics(_walk(2, seed=71))
    assert pair["current_drawdown"] is not None
    assert pair["deepest_drawdown"] is not None
    assert pair["all_time_high_age"] is not None
    assert pair["trend_deviation"] is not None
    assert pair["percentile"] is not None


def test_a_single_observation_measures_every_derived_key_as_none() -> None:
    """The degenerate case, one assertion per key: 0.0 drawdowns, ``None`` for each derived one."""
    single = underwater_and_trend_statistics(_series([100.0]))

    assert single["current_drawdown"] == 0.0
    assert single["deepest_drawdown"] == 0.0
    assert single["all_time_high_age"] == 0.0
    assert single["share_underwater"] is None  # a zero span
    assert single["longest_underwater"] is None
    assert single["trend_deviation"] is None
    assert single["percentile"] is None


# --- M9 refusals ----------------------------------------------------------------------


def test_every_new_public_function_refuses_an_empty_series() -> None:
    """Nothing to measure is a caller error, and it is the same message as M8's."""
    empty = _series([])

    for call in (
        linear_trend,
        trend_deviation,
        percentile_rank,
        share_underwater,
        longest_underwater,
        underwater_and_trend_statistics,
    ):
        with pytest.raises(ValueError, match="empty"):
            call(empty)


@pytest.mark.parametrize("bad", [0.0, -1.0])
def test_every_new_public_function_refuses_a_non_positive_observation(bad: float) -> None:
    """``log`` of a non-positive value is ``-inf``/``NaN``: refused, naming the observation."""
    spoiled = _series(
        [100.0, 105.0, bad, 110.0],
        ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"],
    )

    for call in (
        linear_trend,
        trend_deviation,
        percentile_rank,
        share_underwater,
        longest_underwater,
        underwater_and_trend_statistics,
    ):
        with pytest.raises(ValueError, match="2020-01-06"):
            call(spoiled)


# --- the M9 identity pin: the drawdown curve is imported, not restated -----------------


def test_the_underwater_statistics_read_the_curve_episodes_owns() -> None:
    """The drawdown curve and its two scalars are **imported** (clause 5, ``episodes``' docstring).

    :mod:`app.analysis.episodes` says there is "deliberately no second ``underwater()`` name for the
    same series", so a local ``values / values.cummax() - 1.0`` here would be exactly the second
    definition it refuses. Read out of the module namespace rather than as
    ``metrics.drawdown``: mypy strict forbids implicit re-exports, and what is being pinned is the
    identity of the object.
    """
    namespace = vars(metrics)

    assert namespace["drawdown"] is episodes_module.drawdown
    assert namespace["current_drawdown"] is episodes_module.current_drawdown
    assert namespace["deepest_drawdown"] is episodes_module.deepest_drawdown
    assert namespace["all_time_high"] is peaks.all_time_high
