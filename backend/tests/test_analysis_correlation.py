"""Tests for alignment, the correlation matrix and the combined crash timeline.

Every series here is hand-built — no store, no committed bundle, no ``build_series`` — so the
milestone's proof obligation is stated as arithmetic rather than as a number read off the
implementation. The sections follow :mod:`app.analysis.correlation`'s decisions in order, so a
regression names the decision it broke:

* **Alignment.** Two calendars that are deliberately *not* one calendar: one side takes a weekday
  holiday, one side is month-end-only, and a leap day exists on one side only. The shared index,
  both own counts and the paired count are asserted, and every date present on just one side is
  asserted *absent*. An outer join with ``ffill`` produces a longer index and would pass a test that
  only checked the values, which is why the counts are pinned as numbers.
* **Correlation.** Identical gives ``1.0`` and reversed gives ``-1.0`` (``pytest.approx``: R12 says
  ``sqrt(c*c)`` need not be bit-exact), while plan §8.1's ``[0, 1, 0, 1]`` versus
  ``[0, 0, 1, 1]`` gives **exactly** ``0.0`` — asserted with ``==``, in the same test as the
  differenced pair's ``-1.0``, so the file states which operation it implements. A constant series,
  and 29 pairs against 30, are the two ways a number must refuse to appear.
* **Matrix.** Shape, label order, exact symmetry and the measured diagonal; a window narrower than
  the overlap matches a hand-computed Pearson over exactly those rows **and differs** from the
  unwindowed value, so an implementation that ignores ``window`` fails; one unmeasurable pair is
  ``NaN`` while its neighbour in the same frame is a number.
* **The view.** ``crash_threshold`` beats the asset-class default, and the volatility branch reaches
  ``episodes_by_volatility`` with the view's ``k``.
* **Timeline.** One entry per ``(series, episode)``, field-for-field equal to the episode functions'
  output; a peak on a date absent from the other market's calendar still reports its own date (the
  no-inner-join pin); an episode wholly before the window is excluded while one that began before it
  and is still open is retained with its original dates; ordering, the axis, and the short-coverage
  warning.

The fixtures' dates are chosen so a calendar mistake is visible rather than absorbed: the two series
below share 2020-02-28 and 2020-01-31 but never 2020-02-29 (a leap day only ``sp500`` has), and the
month-end series contributes month ends that the daily one only sometimes holds.
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest

from app.analysis.correlation import (
    MIN_OVERLAP_OBSERVATIONS,
    WARNING_INCOMPLETE_TEMPLATE,
    WARNING_OVERLAP_TEMPLATE,
    WARNING_TIMELINE_SPAN_TEMPLATE,
    AlignedSeries,
    CrashTimeline,
    TimelineEntry,
    align,
    correlation,
    correlation_matrix,
    crash_timeline,
    episodes_for,
)
from app.analysis.episodes import (
    Episode,
    default_threshold,
    episodes,
    episodes_by_volatility,
)
from app.analysis.series import PriceSeries
from app.analysis.settings import Basis, SeriesMeta, SeriesView

# --- helpers --------------------------------------------------------------------------

SP500_META = SeriesMeta(
    id="sp500",
    name="S&P 500",
    asset_class="equity",
    measure="price",
    currency="USD",
)
DAX_META = SeriesMeta(
    id="dax",
    name="DAX",
    asset_class="equity",
    measure="price",
    currency="EUR",
)

# A weekday-only calendar with the first day missing on the month-end side, a month-end-only
# calendar on the other, and 2020-02-29 (a leap day) present on the first side alone. The only
# shared dates are 2020-01-31 and 2020-02-28: strictly fewer than either side's own count,
# which is the arithmetic under test.
# dates are 2020-01-31 and 2020-02-28: strictly fewer than either side's own count, which is the
# arithmetic under test.
DAILY_DAYS = [
    dt.date(2020, 1, 2),
    dt.date(2020, 1, 31),
    dt.date(2020, 2, 28),
    dt.date(2020, 2, 29),
    dt.date(2020, 3, 2),
]
MONTH_END_DAYS = [
    dt.date(2019, 12, 31),
    dt.date(2020, 1, 31),
    dt.date(2020, 2, 28),
    dt.date(2020, 3, 31),
]


def _day(offset: int) -> dt.date:
    """Return the calendar day ``offset`` days after 2020-01-01."""
    return dt.date(2020, 1, 1) + dt.timedelta(days=offset)


def _days(count: int) -> list[dt.date]:
    """Return ``count`` consecutive calendar days starting at 2020-01-01."""
    return [_day(offset) for offset in range(count)]


def _series(
    values: list[float],
    days: list[dt.date] | None = None,
    name: str = "sp500",
) -> pd.Series[float]:
    """Return a float64 series over ``days``, or over consecutive days when none are given."""
    resolved = days if days is not None else _days(len(values))
    index = pd.DatetimeIndex(resolved, name="date")
    return pd.Series(values, index=index, dtype="float64", name=name)


def _price_series(
    values: list[float],
    days: list[dt.date] | None = None,
    *,
    meta: SeriesMeta = SP500_META,
    basis: Basis = "price",
) -> PriceSeries:
    """Build a :class:`PriceSeries` directly, without a store or :func:`build_series`.

    Constructed rather than built so these tests stay offline and independent of M2's windowing and
    duplicate rules: the invariants ``PriceSeries`` documents (sorted, unique index; float64
    values in one order) are the ones written here, by hand, in plain sight.
    one order) are the ones written here, by hand, in plain sight.
    """
    resolved = days if days is not None else _days(len(values))
    index = pd.DatetimeIndex(resolved, name="date")
    series = pd.Series(values, index=index, dtype="float64", name=meta.id)
    return PriceSeries(
        meta=meta,
        index=index,
        values=series,
        basis=basis,
        source_span=(resolved[0], resolved[-1]),
    )


def _panel(by_id: dict[str, list[float]], days: list[dt.date] | None = None) -> AlignedSeries:
    """Align several equal-length series over one calendar, keyed by id."""
    metas = {"sp500": SP500_META, "dax": DAX_META}
    resolved = days if days is not None else _days(len(next(iter(by_id.values()))))
    return align(
        {
            series_id: _price_series(values, resolved, meta=metas[series_id])
            for series_id, values in by_id.items()
        }
    )


def _cell(matrix: pd.DataFrame, row: str, column: str) -> float:
    """Return one matrix cell as a ``float``, the boundary ``pandas-stubs`` needs (plan R16).

    ``matrix.loc[row, column]`` is typed as "any scalar this frame could hold", so the cast is done
    here once instead of inline at every assertion, and a cell that turned out to be non-numeric
    fails loudly rather than comparing unequal.
    """
    return float(matrix.loc[row, column])  # type: ignore[arg-type]


def _pearson(xs: list[float], ys: list[float]) -> float:
    """Return Pearson's r for two equal-length lists, written out so a test can own the number."""
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    spread_x = math.sqrt(sum((x - mean_x) ** 2 for x in xs))
    spread_y = math.sqrt(sum((y - mean_y) ** 2 for y in ys))
    return covariance / (spread_x * spread_y)


def _sine_pair(count: int) -> tuple[list[float], list[float]]:
    """Return a rising line and a slow sine, so their correlation depends on which rows are read.

    Used by the window tests: an exactly linear pair would give ``1.0`` over any window, so an
    off-by-one bound or an ignored window would pass unnoticed.
    """
    lines = [float(100 + position) for position in range(count)]
    waves = [float(100 + 20 * math.sin(position / 6.0)) for position in range(count)]
    return lines, waves


# --- alignment: an inner join, and the count it cost ----------------------------------


def test_alignment_inner_joins_two_different_calendars() -> None:
    """The shared index is the date intersection; neither side's own dates survive the join."""
    sp500 = _price_series([100.0, 110.0, 120.0, 130.0, 140.0], DAILY_DAYS)
    dax = _price_series([10.0, 11.0, 12.0, 13.0], MONTH_END_DAYS, meta=DAX_META)

    aligned = align({"sp500": sp500, "dax": dax})

    assert list(aligned.index) == [
        pd.Timestamp(dt.date(2020, 1, 31)),
        pd.Timestamp(dt.date(2020, 2, 28)),
    ]
    assert aligned.index.name == "date"
    assert aligned.paired_count == 2
    # Each side's *own* count, from before the join: 5 and 4, not 2 and 2.
    assert aligned.observation_counts == {"sp500": 5, "dax": 4}
    # The values are the ones at the shared dates, in the caller's mapping order.
    assert aligned.values_by_id["sp500"].tolist() == [110.0, 120.0]
    assert aligned.values_by_id["dax"].tolist() == [11.0, 12.0]
    assert aligned.dropped_incomplete == 0

    # No date present on only one side survives: the leap day, the exclusive month ends and the
    # weekday the other side does not have are all gone. An outer join plus ``ffill`` keeps them.
    for absent in (
        dt.date(2020, 1, 2),
        dt.date(2020, 2, 29),
        dt.date(2020, 3, 2),
        dt.date(2019, 12, 31),
        dt.date(2020, 3, 31),
    ):
        assert pd.Timestamp(absent) not in aligned.index


def test_alignment_of_identical_calendars_drops_nothing() -> None:
    """Two series over one calendar keep every row, and no warning is raised about either."""
    days = _days(4)
    aligned = align(
        {
            "sp500": _price_series([1.0, 2.0, 3.0, 4.0], days),
            "dax": _price_series([9.0, 8.0, 7.0, 6.0], days, meta=DAX_META),
        }
    )

    assert aligned.paired_count == 4
    assert aligned.observation_counts == {"sp500": 4, "dax": 4}
    assert aligned.overlap_warnings() == ()
    assert aligned.incomplete_warnings() == ()


def test_alignment_with_no_shared_date_is_an_empty_panel_not_a_raise() -> None:
    """Disjoint calendars give an empty index and a measured ``0``, not an exception."""
    aligned = align(
        {
            "sp500": _price_series([1.0, 2.0], [dt.date(2020, 1, 1), dt.date(2020, 1, 2)]),
            "dax": _price_series(
                [3.0, 4.0], [dt.date(2021, 1, 1), dt.date(2021, 1, 2)], meta=DAX_META
            ),
        }
    )

    assert len(aligned.index) == 0
    assert aligned.paired_count == 0
    assert aligned.observation_counts == {"sp500": 2, "dax": 2}
    assert aligned.values_by_id["sp500"].empty
    # Both series lost everything, so both are named — with the 0 as the paired count.
    assert aligned.overlap_warnings() == (
        WARNING_OVERLAP_TEMPLATE.format(series_id="sp500", own_count=2, paired_count=0),
        WARNING_OVERLAP_TEMPLATE.format(series_id="dax", own_count=2, paired_count=0),
    )


def test_alignment_warning_names_the_series_and_both_counts() -> None:
    """The overlap warning carries the series id and both numbers, so the loss can be read."""
    aligned = align(
        {
            "sp500": _price_series([100.0, 110.0, 120.0, 130.0, 140.0], DAILY_DAYS),
            "dax": _price_series([10.0, 11.0, 12.0, 13.0], MONTH_END_DAYS, meta=DAX_META),
        }
    )

    warnings = aligned.overlap_warnings()
    assert warnings == (
        WARNING_OVERLAP_TEMPLATE.format(series_id="sp500", own_count=5, paired_count=2),
        WARNING_OVERLAP_TEMPLATE.format(series_id="dax", own_count=4, paired_count=2),
    )
    for warning in warnings:
        assert "sp500" in warning or "dax" in warning
        assert "2" in warning


def test_alignment_drops_a_non_finite_value_and_counts_it() -> None:
    """A NaN at a shared date is not a pair: dropped and counted apart from the join loss."""
    days = _days(3)
    aligned = align(
        {
            "sp500": _price_series([1.0, 2.0, 3.0], days),
            "dax": _price_series([4.0, math.nan, 6.0], days, meta=DAX_META),
        }
    )

    assert aligned.paired_count == 2
    assert aligned.dropped_incomplete == 1
    # Both series keep all three of their own dates through the join, yet the panel has two
    # rows: the row lost to a non-finite value is reported by the incomplete line.
    # row lost to a non-finite value is reported by the incomplete line.
    assert aligned.observation_counts == {"sp500": 3, "dax": 3}
    assert aligned.incomplete_warnings() == (WARNING_INCOMPLETE_TEMPLATE.format(count=1),)
    assert aligned.values_by_id["sp500"].tolist() == [1.0, 3.0]


def test_alignment_of_no_series_raises() -> None:
    """An empty mapping is a caller error: there is no panel to build."""
    with pytest.raises(ValueError, match="no series"):
        align({})


# --- correlation: Pearson on levels ---------------------------------------------------


def test_correlation_of_identical_series_is_one_and_reversed_is_minus_one() -> None:
    """``sqrt(c * c)`` need not be bit-exact, so both ends use the tolerance phase R12 asks for."""
    days = _days(MIN_OVERLAP_OBSERVATIONS)
    # Strictly increasing, so the reversed order is a *linear* reflection of it and ``r`` is exactly
    # -1. A quadratic fixture reversed gives -0.867 — arithmetic, not a bug, and the reason this
    # fixture is linear.
    values = [float(100 + position) for position in range(len(days))]
    ascending = _series(values, days)
    descending = _series(values[::-1], days)

    assert correlation(ascending, ascending) == pytest.approx(1.0)
    assert correlation(ascending, descending) == pytest.approx(-1.0)


def test_correlation_of_independent_patterns_is_exactly_zero() -> None:
    """Plan §8.1's fixture: ``[0,1,0,1]`` against ``[0,0,1,1]`` is exactly ``0.0`` on levels.

    Asserted with ``==`` and not ``approx`` on purpose. The centred values are plus or minus
    ``0.5``, every product is plus or minus ``0.25`` and they cancel exactly, so the zero is a
    property of Pearson-on-levels. The differenced pair is in the same test to say which
    operation this file implements: differencing first turns the same four points into a
    perfect anti-correlation, so an implementation that worked on returns fails here by name.
    every product is plus or minus ``0.25`` and they cancel exactly, so the zero is a property of
    Pearson-on-levels. The differenced pair is in the same test to say which operation this file
    implements: differencing first turns the same four points into a perfect anti-correlation, so an
    implementation that worked on returns fails here by name.
    """
    days = _days(4)
    a = _series([0.0, 1.0, 0.0, 1.0], days, name="a")
    b = _series([0.0, 0.0, 1.0, 1.0], days, name="b")

    assert correlation(a, b, min_overlap=4) == 0.0

    # The differenced counterpart, for contrast: differences are [+1, -1, +1] and [0, +1, -1].
    assert correlation(a.diff().iloc[1:], b.diff().iloc[1:], min_overlap=3) == -1.0


def test_correlation_of_a_constant_series_is_none() -> None:
    """Zero variance on either side is ``None``: the denominator is exactly zero, not small."""
    days = _days(MIN_OVERLAP_OBSERVATIONS)
    varying = _series([float(position) for position in range(len(days))], days)
    constant = _series([5.0] * len(days), days, name="flat")

    assert correlation(varying, constant) is None
    assert correlation(constant, constant) is None


def test_correlation_below_the_minimum_overlap_is_none() -> None:
    """One observation short of the floor is ``None``; the floor itself is a number.

    The off-by-one is the point: an implementation comparing with ``<=`` reports a confident ``r``
    over 30 rows as well as 31, and one comparing against the wrong constant reports one over 29.
    ``min_overlap`` is a keyword default, so a caller can lower it explicitly — which is how the
    four-point fixtures above ask for their number.
    """
    short_days = _days(MIN_OVERLAP_OBSERVATIONS - 1)
    full_days = _days(MIN_OVERLAP_OBSERVATIONS)
    short = _series([float(position) for position in range(len(short_days))], short_days)
    short_other = _series(
        [float(position * position) for position in range(len(short_days))],
        short_days,
        name="b",
    )
    full = _series([float(position) for position in range(len(full_days))], full_days)
    full_other = _series(
        [float(position * position) for position in range(len(full_days))], full_days, name="b"
    )

    assert MIN_OVERLAP_OBSERVATIONS == 30
    assert len(short) == MIN_OVERLAP_OBSERVATIONS - 1
    assert correlation(short, short_other) is None
    assert isinstance(correlation(full, full_other), float)
    # The floor is a default, not a rule: a caller may ask for the 29-row answer deliberately.
    assert isinstance(correlation(short, short_other, min_overlap=len(short)), float)


def test_correlation_of_mismatched_indexes_raises() -> None:
    """A pair that skipped :func:`align` is a caller bug, and intersecting them would hide it."""
    left = _series([1.0, 2.0, 3.0], [dt.date(2020, 1, 1), dt.date(2020, 1, 2), dt.date(2020, 1, 3)])
    right = _series(
        [1.0, 2.0, 3.0], [dt.date(2020, 1, 1), dt.date(2020, 1, 3), dt.date(2020, 1, 4)], name="b"
    )
    shorter = _series([1.0, 2.0], [dt.date(2020, 1, 1), dt.date(2020, 1, 2)], name="c")

    with pytest.raises(ValueError, match="one aligned index"):
        correlation(left, right)
    with pytest.raises(ValueError, match="one aligned index"):
        correlation(left, shorter)


# --- matrix: pairwise, mirrored, windowed ---------------------------------------------


def test_matrix_has_the_caller_labels_in_order_and_is_exactly_symmetric() -> None:
    """Shape and label order come from the mapping; symmetry is exact, and so is the diagonal."""
    days = _days(MIN_OVERLAP_OBSERVATIONS)
    panel = _panel(
        {
            "sp500": [float(position * 2) for position in range(len(days))],
            "dax": [float(position) for position in range(len(days))],
        },
        days,
    )

    matrix = correlation_matrix(panel)

    assert list(matrix.index) == ["sp500", "dax"]
    assert list(matrix.columns) == ["sp500", "dax"]
    assert matrix.shape == (2, 2)
    assert matrix.equals(matrix.T)
    assert _cell(matrix, "sp500", "sp500") == pytest.approx(1.0)
    assert _cell(matrix, "dax", "dax") == pytest.approx(1.0)
    assert _cell(matrix, "sp500", "dax") == pytest.approx(1.0)


def test_matrix_window_narrows_the_rows_and_changes_the_answer() -> None:
    """A window narrower than the overlap is respected, and differs from the unwindowed value."""
    days = _days(MIN_OVERLAP_OBSERVATIONS * 2)
    sp500, dax = _sine_pair(len(days))
    panel = _panel({"sp500": sp500, "dax": dax}, days)

    window_start = days[0]
    window_end = days[39]
    windowed = correlation_matrix(panel, window=(window_start, window_end))
    unwindowed = correlation_matrix(panel)

    rows = [
        (sp500[position], dax[position])
        for position, day in enumerate(days)
        if window_start <= day <= window_end
    ]
    assert len(rows) == 40  # inclusive at both ends
    expected = _pearson([pair[0] for pair in rows], [pair[1] for pair in rows])
    obtained = _cell(windowed, "sp500", "dax")
    assert obtained == pytest.approx(expected)
    # A number this file computed, not one read off the implementation.
    assert obtained == pytest.approx(-0.695929939839737)
    # The ignored-window failure: an implementation reading the whole overlap cannot match both.
    assert obtained != pytest.approx(_cell(unwindowed, "sp500", "dax"))
    assert windowed.equals(windowed.T)


def test_matrix_window_keeps_both_inclusive_ends() -> None:
    """Both bounds are inside the window: widening it by one row changes the answer.

    The pair is non-linear so the answer *moves* when a row is added — with an exactly linear pair
    every window would give ``1.0`` and an off-by-one bound would pass unnoticed. Both windows stay
    at or above :data:`MIN_OVERLAP_OBSERVATIONS`, so this test is about the mask, not the floor.
    """
    days = _days(MIN_OVERLAP_OBSERVATIONS + 10)
    sp500, dax = _sine_pair(len(days))
    panel = _panel({"sp500": sp500, "dax": dax}, days)

    thirty_rows = correlation_matrix(panel, window=(days[0], days[29]))
    thirty_one_rows = correlation_matrix(panel, window=(days[0], days[30]))

    assert _cell(thirty_rows, "sp500", "dax") == pytest.approx(_pearson(sp500[:30], dax[:30]))
    assert _cell(thirty_one_rows, "sp500", "dax") == pytest.approx(_pearson(sp500[:31], dax[:31]))
    # The upper bound is included: an exclusive one would leave 29 rows for the first window, which
    # the floor turns into ``NaN``.
    assert not math.isnan(_cell(thirty_rows, "sp500", "dax"))
    assert _cell(thirty_rows, "sp500", "dax") != pytest.approx(
        _cell(thirty_one_rows, "sp500", "dax")
    )


def test_matrix_reports_nan_for_an_unmeasurable_pair_beside_a_measurable_one() -> None:
    """A constant series is ``NaN`` in its own row and column, and its neighbour still measures.

    Both diagonal cells are measured (decision 3), so the constant series reports ``NaN`` on its own
    diagonal too — ``1.0`` there would claim a variance it does not have.
    """
    days = _days(MIN_OVERLAP_OBSERVATIONS)
    varying = [float(100 + position) for position in range(len(days))]
    curved = [float(100 + position * position) for position in range(len(days))]
    flat = [7.0] * len(days)

    both_varying = correlation_matrix(_panel({"sp500": varying, "dax": curved}, days))
    with_flat = correlation_matrix(_panel({"sp500": varying, "dax": flat}, days))

    assert math.isnan(_cell(with_flat, "dax", "dax"))
    assert math.isnan(_cell(with_flat, "dax", "sp500"))
    assert math.isnan(_cell(with_flat, "sp500", "dax"))
    assert _cell(with_flat, "sp500", "sp500") == pytest.approx(1.0)
    # The same position in a panel where both series vary is a number, so the ``NaN`` is the
    # constant series' doing and not the cell's.
    # series' doing and not the cell's.
    assert _cell(both_varying, "sp500", "dax") == pytest.approx(_pearson(varying, curved))


def test_matrix_refuses_a_reversed_window() -> None:
    """``start > end`` is a caller bug, the same one :func:`build_series` refuses."""
    days = _days(3)
    panel = _panel({"sp500": [1.0, 2.0, 3.0]}, days)

    with pytest.raises(ValueError, match="ends before it starts"):
        correlation_matrix(panel, window=(days[2], days[0]))


# --- the view: one resolution, used by M12 --------------------------------------------


def test_episodes_for_reads_the_asset_class_default() -> None:
    """``crash_threshold=None`` means the class default, not "no threshold"."""
    series = _price_series([100.0, 120.0, 90.0, 60.0, 130.0])

    resolved = episodes_for(series, view=SeriesView())

    assert resolved == episodes(series.values, threshold=default_threshold("equity"))
    assert default_threshold("equity") == 0.20


def test_episodes_for_prefers_the_threshold_override() -> None:
    """An explicit ``crash_threshold`` beats the class default, so a 12 % fall can be an episode."""
    series = _price_series([100.0, 100.0, 88.0, 105.0])

    default_view = episodes_for(series, view=SeriesView())
    overridden = episodes_for(series, view=SeriesView(crash_threshold=0.10))

    assert default_view == []
    assert len(overridden) == 1
    assert overridden[0].depth == pytest.approx(88.0 / 100.0 - 1.0)


def test_episodes_for_volatility_uses_the_view_k() -> None:
    """``crash="volatility"`` reaches :func:`episodes_by_volatility` with ``volatility_k``."""
    # Designed log returns, so the trailing volatility is arithmetic this file chose: 260
    # alternating +1.2 %/-1.0 % returns take the 252-session warm-up past its end, and the final
    # observation halves the price — a fall no ``k`` times that yardstick can miss.
    # +1.2 %/-1.0 % returns take the 252-session warm-up past its end, and the final observation
    # halves the price — a fall no ``k`` times that yardstick can miss.
    returns = [value for _ in range(130) for value in (0.012, -0.010)]
    path = np.concatenate(([0.0], np.cumsum(np.asarray(returns, dtype="float64"))))
    prices = (100.0 * np.exp(path)).tolist()
    prices.append(prices[-1] * 0.5)
    series = _price_series(prices)

    view = SeriesView(crash="volatility", volatility_k=1.5)
    resolved = episodes_for(series, view=view)

    assert resolved == episodes_by_volatility(series.values, k=1.5)
    assert resolved == episodes_by_volatility(series.values, k=view.volatility_k)
    assert len(resolved) == 1
    assert resolved[0].recovered is False


# --- timeline: episodes on their own calendars, one shared axis ------------------------


def test_timeline_has_one_entry_per_series_episode_and_equal_fields() -> None:
    """One entry per ``(series, episode)``, field-for-field equal to the episode functions."""
    sp500 = _price_series([100.0, 120.0, 90.0, 60.0, 130.0, 140.0, 100.0, 120.0])
    dax_values = [10.0, 12.0, 9.0, 6.0, 7.0, 8.0]
    dax_days = [_day(offset) for offset in range(1, 1 + len(dax_values))]
    dax = _price_series(dax_values, dax_days, meta=DAX_META)

    timeline = crash_timeline({"sp500": sp500, "dax": dax}, view=SeriesView())

    sp500_episodes = episodes(sp500.values, threshold=default_threshold("equity"))
    dax_episodes = episodes(dax.values, threshold=default_threshold("equity"))
    expected = [TimelineEntry(series_id="sp500", episode=episode) for episode in sp500_episodes]
    expected += [TimelineEntry(series_id="dax", episode=episode) for episode in dax_episodes]
    expected.sort(key=lambda entry: entry.episode.peak_date)

    assert isinstance(timeline, CrashTimeline)
    assert timeline.entries == tuple(expected)
    # Two episodes for ``sp500`` (the second still open) and one for ``dax``: one entry per pair,
    # never one per series and never one per shared date.
    assert len(sp500_episodes) == 2
    assert len(dax_episodes) == 1
    assert len(timeline.entries) == 3
    assert [entry.series_id for entry in timeline.entries] == ["sp500", "dax", "sp500"]
    assert [entry.episode for entry in timeline.entries] == [
        sp500_episodes[0],
        dax_episodes[0],
        sp500_episodes[1],
    ]
    for entry in timeline.entries:
        assert isinstance(entry.episode, Episode)


def test_timeline_reports_a_peak_on_a_date_the_other_market_never_traded() -> None:
    """The no-inner-join pin: a peak on its own calendar keeps its own date.

    ``sp500`` peaks on 2020-02-29, a leap day the ``dax`` calendar does not hold. An implementation
    ``sp500`` peaks on 2020-02-29, a leap day the ``dax`` calendar does not hold. An
    implementation that aligned first would either move the peak or lose the episode; this
    asserts the original date appears in the entry and that the date is absent from the
    aligned panel.
    appears in the entry and that the date is absent from the aligned panel.
    """
    sp500_days = [
        dt.date(2020, 1, 30),
        dt.date(2020, 2, 28),
        dt.date(2020, 2, 29),
        dt.date(2020, 3, 2),
    ]
    sp500 = _price_series([100.0, 110.0, 120.0, 90.0], sp500_days)
    dax_days = [dt.date(2020, 1, 30), dt.date(2020, 2, 28), dt.date(2020, 3, 2)]
    dax = _price_series([10.0, 11.0, 12.0], dax_days, meta=DAX_META)

    timeline = crash_timeline({"sp500": sp500, "dax": dax}, view=SeriesView())

    peaks = [(entry.series_id, entry.episode.peak_date) for entry in timeline.entries]
    assert ("sp500", dt.date(2020, 2, 29)) in peaks
    assert pd.Timestamp(dt.date(2020, 2, 29)) not in align({"sp500": sp500, "dax": dax}).index


def test_timeline_excludes_an_episode_wholly_outside_the_window() -> None:
    """An episode that recovered before the window's start is not on the timeline."""
    series = _price_series([100.0, 120.0, 60.0, 130.0, 135.0, 140.0, 145.0, 150.0])

    entire = crash_timeline({"sp500": series}, view=SeriesView())
    later = crash_timeline({"sp500": series}, view=SeriesView(start=_day(5)))

    assert len(entire.entries) == 1
    assert entire.start == _day(0)
    assert entire.end == _day(7)
    assert later.entries == ()
    assert later.start == _day(5)
    assert later.end == _day(7)


def test_timeline_keeps_an_unrecovered_episode_that_began_before_the_window() -> None:
    """Overlap, not "peak inside": a market still under water inside the window stays, undated.

    The peak is on day 1 and the trough on day 3, both *before* the window opens on day 5, and there
    is no recovery before the data ends — so the episode's interval runs into the window and it is
    retained with its original dates.
    """
    series = _price_series([100.0, 120.0, 70.0, 60.0, 65.0, 70.0, 75.0, 80.0])

    timeline = crash_timeline({"sp500": series}, view=SeriesView(start=_day(5)))

    assert len(timeline.entries) == 1
    entry = timeline.entries[0]
    assert entry.episode.peak_date == _day(1)
    assert entry.episode.trough_date == _day(3)
    assert entry.episode.recovery_date is None
    assert entry.episode.recovered is False


def test_timeline_axis_is_the_union_of_spans_and_names_the_short_series() -> None:
    """The axis runs from the earliest first observation to the latest last one, plus a warning."""
    long_series = _price_series([100.0] * 20)
    short_days = [_day(offset) for offset in range(10, 15)]
    short_series = _price_series([50.0] * 5, short_days, meta=DAX_META)

    timeline = crash_timeline({"sp500": long_series, "dax": short_series}, view=SeriesView())

    assert timeline.start == _day(0)
    assert timeline.end == _day(19)
    assert timeline.entries == ()
    assert timeline.warnings == (
        WARNING_TIMELINE_SPAN_TEMPLATE.format(
            series_id="dax",
            start=_day(10).isoformat(),
            end=_day(14).isoformat(),
            axis_start=_day(0).isoformat(),
            axis_end=_day(19).isoformat(),
        ),
    )


def test_timeline_clips_the_axis_to_the_view_window() -> None:
    """The view's window clips the union at both ends, and the axis is reported clipped."""
    series = _price_series([100.0] * 10)

    timeline = crash_timeline({"sp500": series}, view=SeriesView(start=_day(2), end=_day(6)))

    assert timeline.start == _day(2)
    assert timeline.end == _day(6)
    # The series covers the whole history, so it does not trigger a short-coverage warning.
    assert timeline.warnings == ()


def test_timeline_orders_by_peak_date_with_the_mapping_order_breaking_ties() -> None:
    """Sorted by ``peak_date``; two peaks on one date keep the caller's order, which is stable."""
    first = _price_series([100.0, 130.0, 70.0, 140.0])
    second = _price_series([10.0, 13.0, 7.0, 14.0], meta=DAX_META)

    timeline = crash_timeline({"sp500": first, "dax": second}, view=SeriesView())

    assert [(entry.series_id, entry.episode.peak_date) for entry in timeline.entries] == [
        ("sp500", _day(1)),
        ("dax", _day(1)),
    ]


def test_timeline_of_no_series_raises_and_a_reversed_window_raises() -> None:
    """No markets is no axis; a reversed window is a request bug."""
    series = _price_series([100.0, 110.0, 120.0])

    with pytest.raises(ValueError, match="no series"):
        crash_timeline({}, view=SeriesView())
    with pytest.raises(ValueError, match="ends before it starts"):
        crash_timeline({"sp500": series}, view=SeriesView(start=_day(2), end=_day(0)))
