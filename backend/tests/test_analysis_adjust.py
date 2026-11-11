"""Tests for the view adjustments: the deflation anchor, the rebase, the window and USD conversion.

Everything here is a hand-built ``pd.Series`` over dates chosen by hand, so every expected value is
arithmetic rather than a recorded output; the seam section at the end drives the same functions
through a real :class:`~app.analysis.series.PriceSeries` built by ``build_series``. Four
properties are *pins* rather than features, and each is written down because it would be easy to
"fix" later in a way that breaks the phase's promise:

* **The deflation anchor is a CPI month.** A price date inside a month uses that month's CPI
  carried forward; a month missing from the CPI file reuses the previous month's value, never an
  interpolated or backfilled one, and rows before the first CPI month are dropped rather than
  filled. Carrying forward is what CPI means (plan Q2).
* **The rebase anchor is a price bar.** The first observation *on or after* ``at`` becomes 100, so
  a Saturday anchors on Monday; an ``at`` after the last observation is a refusal, not a silent
  fallback to the last bar.
* **The moving average is trailing and counted in observations.** The leading ``NaN`` is the
  warm-up and is preserved, and a window longer than the series is all ``NaN``.
* **The FX rate is USD per one foreign unit, carried forward and never inverted here.** ``to_usd``
  multiplies by the rate it is given and does nothing else: the JPY inversion is M10's
  ``load_fx``, because plan §7 keeps ``reference`` and ``adjust`` apart. A USD series is the
  identity, and a price date before the first rate is dropped rather than filled — the same
  truncation rule deflation has, and a bigger one for a USD DAX (R14).
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest
from pandas.testing import assert_series_equal

from app.analysis.adjust import (
    MIN_WINDOW,
    REBASE_BASE,
    deflate,
    moving_average,
    rebase,
    smooth,
    to_usd,
)
from app.analysis.series import build_series
from app.analysis.settings import SeriesMeta
from app.ingest.store import Observation

# January 2020: the 2nd is a Thursday, the 3rd a Friday, the 4th a Saturday, the 6th a Monday.
D1 = dt.date(2020, 1, 2)
D2 = dt.date(2020, 1, 3)
SATURDAY = dt.date(2020, 1, 4)
D3 = dt.date(2020, 1, 6)
D4 = dt.date(2020, 1, 7)
D5 = dt.date(2020, 1, 8)


# --- helpers --------------------------------------------------------------------------


def _series(values: list[float], days: list[dt.date], name: str = "sp500") -> pd.Series[float]:
    """Return a float64 series over ``days``, indexed and named the way a ``PriceSeries`` is."""
    index = pd.DatetimeIndex(days, name="date")
    return pd.Series(values, index=index, dtype="float64", name=name)


def _cpi(points: dict[dt.date, float]) -> pd.Series[float]:
    """Return a CPI series keyed by month start, as M4's loader will produce it."""
    days = sorted(points)
    return pd.Series(
        [points[day] for day in days],
        index=pd.DatetimeIndex(days, name="date"),
        dtype="float64",
        name="cpi_us_monthly",
    )


def _month(year: int, month: int) -> dt.date:
    """Return the first day of ``month``: the key a monthly CPI row carries."""
    return dt.date(year, month, 1)


def _weekdays_series(values: list[float]) -> pd.Series[float]:
    """Return a series over ``values`` on the January 2020 days D1..D5, as many as are given."""
    return _series(values, [D1, D2, D3, D4, D5][: len(values)])


# --- moving average: trailing, in observations, warm-up preserved ----------------------


def test_moving_average_is_the_plans_hand_computed_answer() -> None:
    """``[1,2,3,4,5]`` window 3 is ``[NaN, NaN, 2, 3, 4]`` — the plan's own assertion (§8.1)."""
    result = moving_average(_weekdays_series([1.0, 2.0, 3.0, 4.0, 5.0]), 3)

    assert result.isna().tolist() == [True, True, False, False, False]
    assert list(result.iloc[2:]) == [2.0, 3.0, 4.0]


def test_moving_average_is_trailing_not_centred() -> None:
    """The last row is the last mean: a centred window would leave a trailing ``NaN`` instead."""
    result = moving_average(_weekdays_series([1.0, 2.0, 3.0, 4.0, 5.0]), 3)

    assert result.iloc[-1] == 4.0
    assert not result.iloc[-1:].isna().any()
    assert result.isna().sum() == 2


def test_moving_average_window_of_one_is_the_identity() -> None:
    """``min_periods=1`` on a one-row window means every row is already its own mean."""
    values = _weekdays_series([1.0, 2.0, 3.0])

    assert_series_equal(moving_average(values, MIN_WINDOW), values)


def test_moving_average_window_longer_than_the_series_is_all_nan() -> None:
    """No partial mean: too little history is a warm-up, not a shorter window."""
    values = _weekdays_series([1.0, 2.0])

    result = moving_average(values, 5)

    assert result.isna().all()
    assert len(result) == len(values)
    assert list(result.index) == list(values.index)


def test_moving_average_window_below_one_is_refused() -> None:
    """A window of zero observations has no mean, so it is a caller error rather than data."""
    with pytest.raises(ValueError, match="window=0"):
        moving_average(_weekdays_series([1.0, 2.0]), 0)


def test_moving_average_counts_observations_not_calendar_days() -> None:
    """Three rows a quarter apart are still a three-observation window (the ``SeriesView`` note)."""
    gappy = _series(
        [1.0, 2.0, 3.0], [dt.date(2020, 1, 2), dt.date(2020, 4, 1), dt.date(2020, 7, 1)]
    )

    result = moving_average(gappy, 3)

    assert result.iloc[-1] == 2.0
    assert result.isna().sum() == 2


def test_moving_average_preserves_index_length_name_and_dtype() -> None:
    """Downstream code aligns on the index, so shape and name are part of the contract."""
    values = _weekdays_series([1.0, 2.0, 3.0, 4.0])

    result = moving_average(values, 2)

    assert result.dtype == "float64"
    assert result.name == "sp500"
    assert list(result.index) == list(values.index)
    assert result.index.name == "date"
    assert len(result) == len(values)


# --- smooth: the same trailing mean, one implementation -------------------------------


def test_smooth_is_the_same_computation_as_moving_average() -> None:
    """One implementation, two call sites: the sameness is a decision, and this pins it."""
    values = _weekdays_series([1.0, 2.0, 3.0, 4.0, 5.0])

    assert_series_equal(smooth(values, 3), moving_average(values, 3))


def test_smooth_keeps_the_leading_nan_and_the_window_guard() -> None:
    """Smoothing shares the warm-up behaviour and the refusal, because it shares the code."""
    values = _weekdays_series([1.0, 2.0, 3.0])

    assert smooth(values, 2).isna().tolist() == [True, False, False]
    with pytest.raises(ValueError, match="window=0"):
        smooth(values, 0)


# --- rebase: the bar on or after the date becomes 100 ---------------------------------


def test_rebase_rescales_around_the_plans_hand_computed_anchor() -> None:
    """``[100, 150, 50]`` anchored at the second point is ``[66.67, 100, 33.33]`` (§8.1)."""
    values = _series([100.0, 150.0, 50.0], [D1, D2, D3])

    result = rebase(values, D2)

    assert list(result) == pytest.approx([66.666666666667, 100.0, 33.333333333333], rel=1e-12)


def test_rebase_leaves_the_anchor_bar_exactly_at_the_base() -> None:
    """The anchor is exactly ``REBASE_BASE``, not merely near it."""
    values = _series([100.0, 150.0, 50.0], [D1, D2, D3])

    assert float(rebase(values, D2).iloc[1]) == REBASE_BASE


def test_rebase_changes_the_level_and_not_the_shape() -> None:
    """Every pairwise ratio — and so every return, drawdown and volatility — is unchanged."""
    values = _series([100.0, 150.0, 50.0], [D1, D2, D3])

    result = rebase(values, D1)

    assert list(result) == [100.0, 150.0, 50.0]
    assert result.iloc[2] / result.iloc[1] == pytest.approx(50.0 / 150.0, rel=1e-12)


def test_rebase_on_a_non_trading_day_anchors_on_the_next_bar() -> None:
    """Saturday anchors on Monday: the stated policy, and a ``side="right"`` bug would break it."""
    values = _series([100.0, 150.0], [D2, D3])

    result = rebase(values, SATURDAY)

    assert float(result.loc[pd.Timestamp(D3)]) == REBASE_BASE
    assert float(result.loc[pd.Timestamp(D2)]) == pytest.approx(66.666666666667, rel=1e-12)


def test_rebase_before_the_first_bar_anchors_on_the_first_bar() -> None:
    """An open-ended early date is not an error: the series' own start is the anchor."""
    values = _series([100.0, 150.0], [D1, D2])

    result = rebase(values, dt.date(2019, 1, 1))

    assert list(result) == [100.0, 150.0]


def test_rebase_on_the_last_bar_anchors_on_it() -> None:
    """Exactly the last date is still inside the series, so the final bar becomes 100."""
    values = _series([100.0, 150.0, 50.0], [D1, D2, D3])

    assert float(rebase(values, D3).iloc[-1]) == REBASE_BASE


def test_rebase_after_the_last_bar_is_refused_by_name() -> None:
    """No silent last-bar anchor: the message names the date the caller asked for."""
    values = _series([100.0, 150.0], [D1, D2])

    with pytest.raises(ValueError, match=r"2021-01-01.*2020-01-03"):
        rebase(values, dt.date(2021, 1, 1))


def test_rebase_refuses_a_non_positive_anchor() -> None:
    """Dividing by zero would poison every later metric with ``inf`` and no diagnostic."""
    values = _series([100.0, 0.0, 50.0], [D1, D2, D3])

    with pytest.raises(ValueError, match="2020-01-03"):
        rebase(values, D2)


def test_rebase_preserves_index_length_name_and_dtype() -> None:
    """A rescaled series is the same series, so its identity survives the rescale."""
    values = _weekdays_series([100.0, 150.0, 50.0, 75.0])

    result = rebase(values, D2)

    assert result.dtype == "float64"
    assert result.name == "sp500"
    assert result.index.name == "date"
    assert list(result.index) == list(values.index)
    assert len(result) == len(values)


# --- deflate: a CPI-month anchor, carried forward -------------------------------------


def test_deflate_flat_when_price_and_cpi_rise_together() -> None:
    """A price up 10 % with the CPI up 10 % is flat in real terms (§8.1 assertions)."""
    values = _series([100.0, 110.0], [_month(2020, 1), _month(2020, 2)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 110.0})

    result = deflate(values, cpi)

    assert list(result) == pytest.approx([100.0, 100.0], rel=1e-12)


def test_deflate_applies_the_explicit_base_arithmetically() -> None:
    """``real = nominal x CPI(base) / CPI(t)`` with a non-proportional, hand-computed series."""
    values = _series([100.0, 150.0, 90.0], [_month(2020, 1), _month(2020, 2), _month(2020, 3)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 120.0, _month(2020, 3): 150.0})

    result = deflate(values, cpi, base=_month(2020, 2))

    assert list(result) == pytest.approx([120.0, 150.0, 72.0], rel=1e-12)


def test_deflate_base_inside_a_month_uses_that_months_cpi() -> None:
    """The base is a CPI month, not a row: the 31st resolves to the same anchor as the 1st."""
    values = _series([100.0, 150.0, 90.0], [_month(2020, 1), _month(2020, 2), _month(2020, 3)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 120.0, _month(2020, 3): 150.0})

    from_month_start = deflate(values, cpi, base=_month(2020, 2))
    from_month_end = deflate(values, cpi, base=dt.date(2020, 2, 29))

    assert_series_equal(from_month_end, from_month_start)
    assert list(from_month_end) == pytest.approx([120.0, 150.0, 72.0], rel=1e-12)


def test_deflate_carries_the_cpi_forward_to_a_mid_month_price_date() -> None:
    """A January price uses January's CPI, never February's: no backfill, no interpolation."""
    values = _series([100.0, 120.0], [dt.date(2020, 1, 31), dt.date(2020, 2, 1)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 120.0})

    result = deflate(values, cpi, base=_month(2020, 1))

    assert list(result) == pytest.approx([100.0, 100.0], rel=1e-12)
    # 83.33 would mean February's CPI leaked backwards; 96.0 would mean interpolation.
    assert float(result.iloc[0]) == pytest.approx(100.0, rel=1e-12)


def test_deflate_takes_the_previous_months_value_across_a_missing_month() -> None:
    """The 2025-10 hole's mechanism: a gap in the CPI reuses the previous month, never ``NaN``."""
    values = _series([120.0], [dt.date(2020, 2, 15)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 3): 150.0})  # February deliberately absent

    result = deflate(values, cpi, base=_month(2020, 1))

    assert not result.isna().any()
    # January's 100 carried forward gives 120.0; interpolation would give 96.0.
    assert float(result.iloc[0]) == pytest.approx(120.0, rel=1e-12)


def test_deflate_drops_rows_before_the_first_cpi_month() -> None:
    """The real series is genuinely shorter (R14): no ``NaN`` is fabricated for uncovered rows."""
    values = _series(
        [50.0, 100.0, 110.0],
        [dt.date(2020, 1, 2), dt.date(2020, 2, 3), dt.date(2020, 3, 2)],
    )
    cpi = _cpi({_month(2020, 2): 100.0, _month(2020, 3): 110.0})

    result = deflate(values, cpi)

    assert len(result) == len(values) - 1
    assert result.index[0] == pd.Timestamp(dt.date(2020, 2, 3))
    assert not result.isna().any()
    assert list(result) == pytest.approx([100.0, 100.0], rel=1e-12)


def test_deflate_default_base_makes_the_first_real_value_the_first_nominal_one() -> None:
    """``base=None`` anchors on the first covered observation, so the identities line up."""
    values = _series([137.5, 200.0], [_month(2020, 2), _month(2020, 3)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 125.0, _month(2020, 3): 200.0})

    result = deflate(values, cpi)

    assert float(result.iloc[0]) == float(values.iloc[0])
    assert float(result.iloc[1]) == pytest.approx(125.0, rel=1e-12)


def test_deflate_base_before_the_first_cpi_month_is_refused() -> None:
    """There is no CPI month to anchor on, so the message names the gap rather than guessing."""
    values = _series([100.0], [_month(2020, 2)])
    cpi = _cpi({_month(2020, 2): 100.0})

    with pytest.raises(ValueError, match=r"2019-01-01.*2020-02-01"):
        deflate(values, cpi, base=dt.date(2019, 1, 1))


def test_deflate_with_no_cpi_coverage_is_refused() -> None:
    """An empty result would let downstream statistics compute on nothing; refuse instead."""
    values = _series([100.0, 110.0], [dt.date(1927, 12, 30), dt.date(1928, 1, 3)])
    cpi = _cpi({_month(1947, 1): 21.48})

    with pytest.raises(ValueError, match="no CPI coverage"):
        deflate(values, cpi)


def test_deflate_preserves_index_length_name_and_dtype() -> None:
    """Covered rows keep their dates, their order and the series' name."""
    values = _series([100.0, 110.0, 120.0], [_month(2020, 1), _month(2020, 2), _month(2020, 3)])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 100.0, _month(2020, 3): 100.0})

    result = deflate(values, cpi)

    assert result.dtype == "float64"
    assert result.name == "sp500"
    assert result.index.name == "date"
    assert list(result.index) == list(values.index)


# --- to_usd: USD per one foreign unit, carried forward --------------------------------


def _fx(days: list[dt.date], rates: list[float]) -> pd.Series[float]:
    """Return a daily rate series as ``load_fx`` hands it over: USD per foreign unit."""
    index = pd.DatetimeIndex(days, name="date")
    return pd.Series(rates, index=index, dtype="float64", name="eurusd")


def test_to_usd_multiplies_by_the_usd_per_foreign_rate() -> None:
    """A 1.10 USD-per-EUR rate turns ``[100, 110]`` into ``[110, 121]`` (§8.1's own assertion)."""
    values = _series([100.0, 110.0], [D1, D2])
    fx = _fx([D1, D2], [1.10, 1.10])

    result = to_usd(values, fx, quote_currency="EUR")

    assert list(result) == pytest.approx([110.0, 121.0], rel=1e-12)


def test_to_usd_inverts_nothing_and_so_a_yen_rate_must_arrive_as_usd_per_yen() -> None:
    """The 0.00625 rate ``load_fx("JPY")`` produces turns a 20 000 Nikkei into 125.0.

    ``0.00625`` is ``1/160``, which is not binary-exact, so this is a tolerance comparison rather
    than ``==``: an equality here would be an R13 trap. Dividing instead of multiplying — the shape
    a "rate" mistake would take — gives 3 200 000 rather than 125.
    """
    values = _series([20000.0], [D1])
    fx = _fx([D1], [0.00625])

    result = to_usd(values, fx, quote_currency="JPY")

    assert float(result.iloc[0]) == pytest.approx(125.0, rel=1e-9)


def test_to_usd_on_a_usd_series_is_the_identity_and_ignores_the_rate() -> None:
    """Converting dollars to dollars changes nothing: index, values and name come back intact."""
    values = _weekdays_series([100.0, 110.0, 120.0])

    result = to_usd(values, _fx([D1], [99.0]), quote_currency="USD")

    assert_series_equal(result, values)
    assert result.index.name == "date"
    assert result.name == "sp500"
    assert result.dtype == "float64"


def test_to_usd_on_a_usd_series_needs_no_rate_at_all() -> None:
    """The identity branch must not demand what it does not use: a USD series with no FX is fine.

    The pipeline applies this to every series and passes whatever reference data it loaded, so
    "USD and no rate" is the ordinary case rather than a contradiction to refuse.
    """
    values = _weekdays_series([100.0, 110.0])

    assert_series_equal(to_usd(values, None, quote_currency="usd"), values)


def test_to_usd_carries_the_rate_forward_and_never_backfills() -> None:
    """A Tuesday price uses Monday's fixing, not the newer Wednesday one.

    ``reindex(..., method="ffill")`` takes the last rate on or before the price date, so the answer
    is 1.10. A ``bfill`` would take Wednesday's 1.30 and an interpolation would give something in
    between; both are rates the price date did not have.
    """
    values = _series([100.0], [D2])  # Tuesday
    fx = _fx([D1, D5], [1.10, 1.30])  # Monday, then Wednesday

    result = to_usd(values, fx, quote_currency="EUR")

    assert float(result.iloc[0]) == pytest.approx(110.0, rel=1e-12)


def test_to_usd_uses_the_last_fixing_before_a_weekend_price() -> None:
    """Saturday's price uses Friday's rate: markets close, the rate does not interpolate."""
    values = _series([100.0], [SATURDAY])
    fx = _fx([D1, D2], [1.10, 1.25])

    result = to_usd(values, fx, quote_currency="EUR")

    assert float(result.iloc[0]) == pytest.approx(125.0, rel=1e-12)


def test_to_usd_drops_rows_before_the_first_rate() -> None:
    """A pre-FX price has no rate to apply, so it is dropped rather than multiplied by ``NaN``.

    This is the same truncation :func:`deflate` documents, and the reason a USD DAX is about
    eleven years shorter than its EUR one: the committed euro rate starts 1999-01-04 while ``dax``
    starts 1987-12-30. Nothing here warns — that is M12's — so the drop is pinned instead.
    """
    values = _series([100.0, 200.0, 300.0], [D1, D2, D3])
    fx = _fx([D2, D3], [1.10, 1.10])

    result = to_usd(values, fx, quote_currency="EUR")

    assert len(result) == len(values) - 1
    assert result.index[0] == pd.Timestamp(D2)
    assert not result.isna().any()
    assert list(result) == pytest.approx([220.0, 330.0], rel=1e-12)


def test_to_usd_with_no_overlap_at_all_is_refused() -> None:
    """A rate starting after every price date converts nothing, and an empty answer is useless."""
    values = _series([100.0, 110.0], [D1, D2])
    fx = _fx([_month(2021, 1)], [1.10])

    with pytest.raises(ValueError, match="no FX coverage"):
        to_usd(values, fx, quote_currency="EUR")


def test_to_usd_without_a_rate_names_the_currency() -> None:
    """A missing euro rate and a missing yen rate are different operator problems."""
    values = _series([100.0], [D1])

    with pytest.raises(ValueError, match="JPY"):
        to_usd(values, None, quote_currency="JPY")
    with pytest.raises(ValueError, match="JPY"):
        to_usd(values, _fx([], []), quote_currency="JPY")


def test_to_usd_refuses_an_empty_series() -> None:
    """There is nothing to convert, and an empty series would quietly become an empty result."""
    empty = _series([], [])

    with pytest.raises(ValueError, match="empty series"):
        to_usd(empty, _fx([D1], [1.10]), quote_currency="EUR")


def test_to_usd_preserves_index_name_and_dtype() -> None:
    """A converted series is the same series in another currency, so its identity survives."""
    values = _weekdays_series([100.0, 110.0, 120.0])
    fx = _fx([D1, D2, D3, D4, D5], [1.10] * 5)

    result = to_usd(values, fx, quote_currency="EUR")

    assert result.dtype == "float64"
    assert result.name == "sp500"
    assert result.index.name == "date"
    assert list(result.index) == list(values.index)


# --- the seam: the same functions over a real ``PriceSeries`` -------------------------


def _observations(values: list[float]) -> list[Observation]:
    """Return one observation per day of ``values``, with ``adj_close`` equal to ``close``."""
    return [
        Observation(date=day, close=value, adj_close=value)
        for day, value in zip([D1, D2, D3, D4, D5][: len(values)], values, strict=True)
    ]


def _price_series(values: list[float]) -> pd.Series[float]:
    """Return ``build_series``' own values, so the seam is the object the pipeline will pass."""
    meta = SeriesMeta(
        id="msci_world",
        name="MSCI World",
        asset_class="equity",
        measure="price",
        currency="USD",
    )
    series = build_series(meta, _observations(values), basis="price")
    return series.values


def test_moving_average_over_a_price_series_keeps_its_index() -> None:
    """A ``PriceSeries``' values go in and a same-index series comes out (the milestone's seam)."""
    values = _price_series([10.0, 20.0, 30.0, 40.0])

    result = moving_average(values, 2)

    assert list(result.index) == list(values.index)
    assert list(result.iloc[1:]) == [15.0, 25.0, 35.0]


def test_smooth_over_a_price_series_keeps_its_index() -> None:
    """Smoothing through the seam is the same series, with the same warm-up."""
    values = _price_series([10.0, 20.0, 30.0])

    result = smooth(values, 2)

    assert list(result.index) == list(values.index)
    assert result.isna().tolist() == [True, False, False]


def test_rebase_over_a_price_series_keeps_its_index() -> None:
    """Rebasing a built series anchors on the bar the view names, index intact."""
    values = _price_series([10.0, 15.0, 30.0])

    result = rebase(values, D2)

    assert list(result.index) == list(values.index)
    assert float(result.loc[pd.Timestamp(D2)]) == REBASE_BASE


def test_deflate_over_a_price_series_keeps_its_index() -> None:
    """Deflating a built series returns the covered rows of the same index.

    Every day in ``_price_series`` falls inside January, so one CPI month's value applies to the
    whole series and the anchor makes the result the nominal values scaled by 100/100.
    """
    values = _price_series([100.0, 110.0, 120.0])
    cpi = _cpi({_month(2020, 1): 100.0, _month(2020, 2): 110.0, _month(2020, 3): 120.0})

    result = deflate(values, cpi)

    assert list(result.index) == list(values.index)
    assert list(result) == pytest.approx([100.0, 110.0, 120.0], rel=1e-12)


def test_to_usd_over_a_price_series_keeps_its_index() -> None:
    """A built series converts row for row, so the seam the pipeline uses is the one tested here."""
    values = _price_series([100.0, 110.0, 120.0])

    result = to_usd(values, _fx([D1, D2, D3, D4, D5], [1.10] * 5), quote_currency="EUR")

    assert list(result.index) == list(values.index)
    assert list(result) == pytest.approx([110.0, 121.0, 132.0], rel=1e-12)
