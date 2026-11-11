"""Tests for the all-time high, the rolling N-year extremes and the peak/trough table.

Every series here is hand-built, and each section names the docstring clause of
:mod:`app.analysis.peaks` it pins, so a regression says which decision it broke.

The three fixtures that carry the weight of this milestone, and why each one exists rather than a
more convenient alternative:

* **The four-point fixture of plan §2.2** (``2018-01-01``, ``2018-06-01``, ``2020-01-01``,
  ``2022-01-01`` with ``100, 150, 90, 120``) pins the calendar window against a row count: its
  2-year high ends at ``120`` while a ``252``-row window would report ``150``. It is here because
  the numbers come from the plan, not from this implementation.
* **The 783-row business-day fixture** (2020-01-01…2022-12-30) plants an extreme in the band of
  dates a calendar window sees and a ``252``-row window cannot: at the last bar the 2-year window
  opens at 2020-12-30 (position 260) while 252 rows reach back only to 2022-01-13 (position 531),
  so positions 260…530 — including the planted high on 2021-06-01 and the planted low on
  2021-09-22 — are live in one window and invisible in the other.
* **The leap-day fixture** (2020-02-29, 2021-02-28, 2021-03-01) is the only one that distinguishes
  the two ways of asking "is the window full?". ``2020-02-29 + 1y`` is ``2021-02-28`` but
  ``2021-02-28 - 1y`` is ``2020-02-28``, so the anchor spelling says the window at 2021-02-28 is
  full while the target spelling — the one the window starts are computed from — says it is not.
  A mask derived from the anchors would let one row report an extreme over a window that is a day
  short of a year, and that row is what this fixture catches.

The rolling series is additionally checked against a **naive slice oracle** on a pseudo-random walk
for 1, 2 and 3 years. That is the strongest available check on the deque: it compares the fast path
against the slow definition of the same statistic, on data nobody designed.
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_series_equal

from app.analysis.peaks import (
    MIN_WINDOW_YEARS,
    AllTimeHigh,
    PeakTroughRow,
    all_time_high,
    full_window_mask,
    peak_trough_table,
    rolling_high,
    rolling_low,
    window_start_positions,
)

# Plan §2.2's fixture: four dates, chosen so the 2-year calendar window and any row count disagree.
PLAN_DATES = ["2018-01-01", "2018-06-01", "2020-01-01", "2022-01-01"]
PLAN_VALUES = [100.0, 150.0, 90.0, 120.0]

# The three years of business days the divergence fixture runs over: 783 rows.
LONG_START = "2020-01-01"
LONG_END = "2022-12-30"
# Positions inside the band only the calendar window sees (the 2-year window opens at 260 and a
# 252-row window at 531). The dates matter because the table has to report them.
PLANTED_HIGH_POSITION = 369  # 2021-06-01
PLANTED_LOW_POSITION = 450  # 2021-09-22
PLANTED_HIGH = 500.0
PLANTED_LOW = 5.0


# --- helpers --------------------------------------------------------------------------


def _series(values: list[float], dates: list[str] | None = None) -> pd.Series[float]:
    """Return a float64 series named ``sp500`` over ``dates``, or over consecutive days."""
    resolved = (
        [dt.date(2020, 1, 2) + dt.timedelta(days=offset) for offset in range(len(values))]
        if dates is None
        else [pd.Timestamp(day).date() for day in dates]
    )
    index = pd.DatetimeIndex(resolved, name="date")
    return pd.Series(values, index=index, dtype="float64", name="sp500")


def _business_day_series(values: np.ndarray) -> pd.Series[float]:
    """Return ``values`` over consecutive business days from the divergence fixture's start."""
    index = pd.bdate_range(LONG_START, periods=len(values), name="date")
    return pd.Series(values, index=index, dtype="float64", name="sp500")


def _divergence_fixture() -> pd.Series[float]:
    """Return the rising business-day series with a planted high and low inside the calendar band.

    The base path rises gently from 100 to 200 so both planted extremes are unambiguous (nothing
    else in the series is anywhere near 500 or 5). The planted dates sit in positions 260…530, which
    the 2-year window at the last bar covers and a ``252``-row window does not.
    """
    levels = np.linspace(100.0, 200.0, 783)
    levels[PLANTED_HIGH_POSITION] = PLANTED_HIGH
    levels[PLANTED_LOW_POSITION] = PLANTED_LOW
    series = _business_day_series(levels)
    assert pd.Timestamp(series.index[-1]) == pd.Timestamp(LONG_END)
    return series


def _random_walk(length: int, seed: int) -> pd.Series[float]:
    """Return a reproducible strictly-positive random walk over business days."""
    generator = np.random.default_rng(seed)
    steps = generator.normal(0.0, 0.01, size=length)
    return _business_day_series(100.0 * np.exp(np.cumsum(steps)))


def _oracle(values: pd.Series[float], years: int, kind: str) -> list[float]:
    """Return the naive per-row window extreme, or ``NaN`` where the window is not full.

    The slow definition the deque must match: subtract the offset per row, take the first position
    at or after it, slice, and reduce. Written out here so a test failure means the fast path is
    wrong rather than that both sides share a bug.
    """
    index = pd.DatetimeIndex(values.index)
    answer: list[float] = []
    for position, stamp in enumerate(index):
        target = stamp - pd.DateOffset(years=years)
        if target < index[0]:
            answer.append(float("nan"))
            continue
        start = int(index.searchsorted(target, side="left"))
        window = values.to_numpy()[start : position + 1]
        answer.append(float(window.max() if kind == "max" else window.min()))
    return answer


# --- clause 1 and 2: the all-time high, its earliest date and its age -----------------


def test_all_time_high_on_a_monotone_series_is_the_last_observation() -> None:
    """A series that only rises is at its high at the end, so both ages are zero."""
    whole = _series([10.0, 11.0, 12.0], ["2020-01-02", "2020-01-03", "2020-01-06"])

    assert all_time_high(whole) == AllTimeHigh(
        value=12.0,
        date=dt.date(2020, 1, 6),
        age_days=0,
        age_sessions=0,
    )


def test_all_time_high_below_its_high_reports_days_and_sessions_since() -> None:
    """Days are calendar and sessions are observations, so a weekend makes the two disagree."""
    below = _series([10.0, 12.0, 11.0], ["2020-01-02", "2020-01-03", "2020-01-06"])

    assert all_time_high(below) == AllTimeHigh(
        value=12.0,
        date=dt.date(2020, 1, 3),
        age_days=3,
        age_sessions=1,
    )


def test_all_time_high_keeps_the_earliest_of_two_equal_highs() -> None:
    """Clause 1: the high was made the first time, so the age runs from the earlier date.

    Latest-touch would report one session and one day; earliest-touch reports the older, larger
    age. Pinned because the next milestone could quietly choose the other way.
    """
    twice = _series(
        [100.0, 120.0, 110.0, 120.0], ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"]
    )

    high = all_time_high(twice)

    assert high.value == 120.0
    assert high.date == dt.date(2020, 1, 3)
    assert high.age_days == 4
    assert high.age_sessions == 2


def test_all_time_high_of_a_single_observation_is_that_observation() -> None:
    """The one-point case has a high and a zero age; it is not an error or a NaN."""
    alone = _series([42.0], ["2020-01-02"])

    assert all_time_high(alone) == AllTimeHigh(
        value=42.0, date=dt.date(2020, 1, 2), age_days=0, age_sessions=0
    )


def test_all_time_high_refuses_an_empty_series() -> None:
    """There is no high to date, so the refusal names what was asked for."""
    with pytest.raises(ValueError, match="all-time high"):
        all_time_high(_series([]))


# --- clause 3: the calendar window, and why it is not a row count ---------------------


def test_window_starts_match_the_plans_verified_four_point_fixture() -> None:
    """Plan §2.2: ``starts(2y) == [0, 0, 0, 2]`` for the four-point series."""
    index = pd.DatetimeIndex(PLAN_DATES, name="date")

    assert window_start_positions(index, 2).tolist() == [0, 0, 0, 2]
    assert window_start_positions(index, 1).tolist() == [0, 0, 2, 3]


def test_rolling_extremes_match_the_plans_verified_four_point_fixture() -> None:
    """Plan §2.2's window arithmetic, expressed with the warm-up mask §8.1 requires.

    The plan's own probe reports ``high(2y) == [100, 150, 150, 120]`` and
    ``low(2y) == [100, 100, 90, 90]``, which are the raw window maxima and minima *before* any
    warm-up rule is applied — its first two rows cover six months and eighteen months of data. Plan
    §8.1 requires the other half: "a series shorter than the window returns ``NaN``, not a partial
    maximum", so the two leading rows are ``NaN`` here and the numbers from the plan survive on the
    rows whose window is genuinely two years long.

    The discriminant that matters is unchanged: the last row is ``120``, a correct trailing
    calendar window, where a ``252``-row implementation would say ``150``.
    """
    four = _series(PLAN_VALUES, PLAN_DATES)
    high = rolling_high(four, years=2).tolist()
    low = rolling_low(four, years=2).tolist()

    assert [math.isnan(value) for value in high] == [True, True, False, False]
    assert high[2:] == [150.0, 120.0]
    assert [math.isnan(value) for value in low] == [True, True, False, False]
    assert low[2:] == [90.0, 90.0]


def test_a_two_year_span_ending_on_the_boundary_is_a_full_window() -> None:
    """``index[i] - 2y`` landing exactly on the first observation means two years *are* covered.

    The distinction the mask draws is "reaches back a full N years", not "is longer than N years":
    the 2020-01-01 row of the four-point fixture opens at 2018-01-01, the first observation, so its
    window is complete and its high is the real one.
    """
    four = _series(PLAN_VALUES, PLAN_DATES)

    assert full_window_mask(pd.DatetimeIndex(PLAN_DATES), 2).tolist() == [False, False, True, True]
    assert float(rolling_high(four, years=2).iloc[2]) == 150.0


def test_two_year_high_reaches_a_date_a_252_row_window_cannot_see() -> None:
    """The planted 2021-06-01 high belongs to the 2-year window and not to 252 rows."""
    long_series = _divergence_fixture()

    calendar_high = float(rolling_high(long_series, years=2).iloc[-1])
    row_high = float(long_series.to_numpy()[-252:].max())

    assert calendar_high == PLANTED_HIGH
    assert row_high < PLANTED_HIGH
    assert row_high == pytest.approx(200.0)


def test_two_year_low_reaches_a_date_a_252_row_window_cannot_see() -> None:
    """The mirror image for the trough: the planted 2021-09-22 low is likewise out of reach."""
    long_series = _divergence_fixture()

    calendar_low = float(rolling_low(long_series, years=2).iloc[-1])
    row_low = float(long_series.to_numpy()[-252:].min())

    assert calendar_low == PLANTED_LOW
    assert row_low > PLANTED_LOW


def test_one_year_high_excludes_what_the_two_year_window_includes() -> None:
    """A shorter window is a different answer on the same row, so ``years`` is really read."""
    long_series = _divergence_fixture()

    assert float(rolling_high(long_series, years=1).iloc[-1]) == pytest.approx(200.0)
    assert float(rolling_high(long_series, years=2).iloc[-1]) == PLANTED_HIGH


def test_a_series_shorter_than_the_window_is_all_nan() -> None:
    """Clause 3 and plan §8.1: no full window, no statistic — never a partial maximum.

    The span here is a year and a half, so no row's 2-year window reaches back to the first
    observation. Note the contrast with
    :func:`test_a_two_year_span_ending_on_the_boundary_is_a_full_window`: spanning *exactly* N years
    is a full window, spanning less is not, and the mask is what says which.
    """
    short = _series([100.0, 150.0, 90.0], ["2018-01-01", "2018-06-01", "2019-07-01"])

    high = rolling_high(short, years=2)

    assert high.isna().all()
    assert len(high) == 3
    assert rolling_low(short, years=2).isna().all()


def test_the_warm_up_is_the_rows_before_the_window_opens() -> None:
    """The first non-NaN row is exactly where the target reaches the first observation.

    On the 783-row fixture a 2-year window first fills at 2022-01-03 (position 523), because
    2020-01-01 + 2 years is 2022-01-01 and the first business day after the new year is the 3rd.
    """
    long_series = _divergence_fixture()

    high = rolling_high(long_series, years=2)
    first_full = int(high.notna().to_numpy().argmax())

    assert long_series.index[first_full] == pd.Timestamp("2022-01-03")
    assert int(high.isna().sum()) == first_full
    full_mask = full_window_mask(pd.DatetimeIndex(long_series.index), 2)
    assert int(full_mask.sum()) == len(high) - first_full


def test_the_warm_up_mask_is_derived_from_the_window_targets_not_from_an_anchor() -> None:
    """The leap-day tripwire: the two spellings of "is the window full?" disagree.

    ``2020-02-29 + 1y`` is ``2021-02-28``, but ``2021-02-28 - 1y`` is ``2020-02-28``. So an
    anchor-based mask calls 2021-02-28 full while the target-based mask — the one the window starts
    are computed from — does not: the window is one day short of a year. Deriving ``full`` from the
    anchors would therefore expose an extreme over an incomplete window.
    """
    index = pd.DatetimeIndex(["2020-02-29", "2021-02-28", "2021-03-01"], name="date")

    assert full_window_mask(index, 1).tolist() == [False, False, True]
    # The spelling this module must not use: it says row 1 is full.
    assert (index >= index[0] + pd.DateOffset(years=1)).tolist() == [False, True, True]


def test_rolling_extremes_on_the_leap_day_fixture_have_no_short_window_answer() -> None:
    """The same tripwire through the public functions: row 1 is NaN, not a one-year window."""
    series = _series([100.0, 120.0, 90.0], ["2020-02-29", "2021-02-28", "2021-03-01"])
    high = rolling_high(series, years=1)

    assert math.isnan(float(high.iloc[1]))
    # Only once the window genuinely holds a year — from 2020-03-01, which needs 2021-03-01.
    assert float(high.iloc[2]) == 120.0
    assert float(rolling_low(series, years=1).iloc[2]) == 90.0


@pytest.mark.parametrize("years", [1, 2, 3])
def test_both_extremes_match_a_naive_slice_oracle_on_a_random_walk(years: int) -> None:
    """The strongest check on the deque: the fast path against the slow definition.

    A 900-row pseudo-random walk, so the windows hold local highs and lows the fixture author did
    not choose. Both directions and the warm-up ``NaN`` positions are compared exactly.
    """
    walk = _random_walk(900, seed=20200307)

    for kind, computed in (
        ("max", rolling_high(walk, years=years)),
        ("min", rolling_low(walk, years=years)),
    ):
        expected = pd.Series(_oracle(walk, years, kind), index=walk.index, name=walk.name)
        assert_series_equal(computed, expected)


def test_the_rolling_series_preserves_index_name_dtype_and_length() -> None:
    """A rolling series is plottable: same dates, same name, same length, float64."""
    four = _series(PLAN_VALUES, PLAN_DATES)

    for computed in (rolling_high(four, years=2), rolling_low(four, years=2)):
        assert computed.index.equals(four.index)
        assert computed.name == four.name
        assert len(computed) == len(four)
        assert computed.dtype == "float64"


def test_the_high_is_never_below_the_value_which_is_never_below_the_low() -> None:
    """Wherever both are defined, they bracket the observation by construction."""
    long_series = _divergence_fixture()
    high = rolling_high(long_series, years=2)
    low = rolling_low(long_series, years=2)
    both = high.notna()

    assert both.equals(low.notna())
    assert (high[both] >= long_series[both]).all()
    assert (low[both] <= long_series[both]).all()


@pytest.mark.parametrize("years", [0, -1])
def test_a_window_shorter_than_one_year_is_refused(years: int) -> None:
    """``years < 1`` is the observation itself or a look-ahead, not a window."""
    four = _series(PLAN_VALUES, PLAN_DATES)

    for call in (
        lambda: rolling_high(four, years=years),
        lambda: rolling_low(four, years=years),
        lambda: peak_trough_table(four, years=years),
        lambda: window_start_positions(pd.DatetimeIndex(PLAN_DATES), years),
        lambda: full_window_mask(pd.DatetimeIndex(PLAN_DATES), years),
    ):
        with pytest.raises(ValueError, match=str(MIN_WINDOW_YEARS)):
            call()


def test_an_empty_series_is_refused_by_every_public_function() -> None:
    """Nothing to measure: each refusal names the thing that was asked for."""
    empty = _series([])

    with pytest.raises(ValueError, match="rolling highs"):
        rolling_high(empty, years=1)
    with pytest.raises(ValueError, match="rolling lows"):
        rolling_low(empty, years=1)
    with pytest.raises(ValueError, match="peak/trough table"):
        peak_trough_table(empty, years=1)


# --- clause 4: the peak/trough table --------------------------------------------------


def test_the_table_reads_one_row_per_year_with_a_full_window() -> None:
    """Two years of data and a 2-year window gives exactly one row: the one that is full."""
    long_series = _divergence_fixture()

    rows = peak_trough_table(long_series, years=2)

    assert len(rows) == 1
    assert rows[0].window_end == dt.date(2022, 12, 30)
    assert rows[0].window_start == dt.date(2020, 12, 30)
    assert rows[0].high == PLANTED_HIGH
    assert rows[0].high_date == dt.date(2021, 6, 1)
    assert rows[0].low == PLANTED_LOW
    assert rows[0].low_date == dt.date(2021, 9, 22)


def test_the_table_rows_are_ordered_and_carry_their_window_bounds() -> None:
    """Oldest year first, and each row's bounds are real observation dates, not offsets."""
    long_series = _divergence_fixture()

    rows = peak_trough_table(long_series, years=1)

    assert len(rows) == 2
    assert [row.window_end for row in rows] == [dt.date(2021, 12, 31), dt.date(2022, 12, 30)]
    assert [row.window_start for row in rows] == [dt.date(2020, 12, 31), dt.date(2021, 12, 30)]
    for row in rows:
        # An observation date, so a zoom lands on a bar.
        assert row.window_start in set(pd.DatetimeIndex(long_series.index).date)
        assert row.window_end in set(pd.DatetimeIndex(long_series.index).date)
        assert row.window_start < row.window_end
    # The planted high and low fall in the first row's window only.
    assert (rows[0].high, rows[0].low) == (PLANTED_HIGH, PLANTED_LOW)
    assert rows[1].high == pytest.approx(200.0)
    assert rows[1].low == pytest.approx(166.62, abs=0.01)


def test_each_table_row_agrees_with_a_naive_recomputation_over_its_own_window() -> None:
    """The row's numbers and dates are what a plain slice of the series says they are."""
    walk = _random_walk(1_100, seed=19990101)

    rows = peak_trough_table(walk, years=2)
    assert rows, "the fixture must produce at least one full-window year"

    for row in rows:
        window = walk.loc[pd.Timestamp(row.window_start) : pd.Timestamp(row.window_end)]
        assert row.high == pytest.approx(float(window.max()))
        assert row.low == pytest.approx(float(window.min()))
        # Earliest touch, exactly as ``argmax``/``argmin`` on the slice report it.
        assert row.high_date == pd.Timestamp(window.idxmax()).date()
        assert row.low_date == pd.Timestamp(window.idxmin()).date()
        assert row.high >= walk.loc[pd.Timestamp(row.window_end)] >= row.low


def test_the_tables_last_row_ends_at_the_last_observation_of_an_incomplete_year() -> None:
    """A series that stops mid-year still gets its final row, ending on the last bar."""
    walk = _random_walk(800, seed=20240102)

    rows = peak_trough_table(walk, years=1)

    assert rows[-1].window_end == pd.Timestamp(walk.index[-1]).date()


def test_a_table_whose_window_never_fills_is_empty_rather_than_partial() -> None:
    """Clause 3 and 4 together: a span shorter than the window is no rows at all.

    The span here is two and a half years, so no row's 3-year window reaches back to the first
    observation, and the table is empty rather than full of partial extremes.
    """
    short = _series(PLAN_VALUES, ["2018-01-01", "2018-06-01", "2020-01-01", "2020-06-01"])

    assert peak_trough_table(short, years=3) == []
    # One year less of hindsight and the same fixture does have a row, so the fixture is not simply
    # too short to say anything.
    assert len(peak_trough_table(short, years=2)) == 1


def test_the_row_type_is_frozen_and_hashable() -> None:
    """Rows are values: a later phase can put them in a set or a cache key."""
    row = peak_trough_table(_divergence_fixture(), years=2)[0]

    assert isinstance(row, PeakTroughRow)
    assert hash(row) == hash(row)
    with pytest.raises(AttributeError):
        row.high = 0.0  # type: ignore[misc]
