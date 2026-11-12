"""Tests for the two pace engines: the slope primitive, the inputs, and the score-to-band tables.

Every expected number here is written out in this file — the module docstring's tables and the
plan's §6.1 thresholds, restated — so a wrong weight, a swapped comparison or a drifted cut cannot
make a test agree with the implementation. Each section names the docstring clause of
:mod:`app.analysis.pace` it pins, so a regression says which decision it broke.

Five fixtures carry the weight of the buy-pace milestone, and each exists because a plausible wrong
implementation passes without it:

* **The exact exponential** (``100·exp(g·t)`` over a business-day index, with
  ``g = log(1.1)/365.25``) is the only fixture whose annualised slope is an *independent* number:
  ``10 %``. A row-position fit, a 365-day year or an un-annualised log slope each produce a
  different value and the test separates them at ``rel=1e-9``. It is the same fixture shape
  ``test_analysis_metrics.py`` uses for the trend.
* **The sixteen-row table** (:data:`EXPECTED_PACE_TABLE`) is the module docstring's table restated
  by hand, in the fixed input order ``drawdown, slope, volatility_ratio, recovery``. It is asserted
  on the score-to-band arithmetic rather than on sixteen price series because the four defaults make
  two of the masks unreachable (§Finding 1 of the planning turn: ``recovery = 1 + current_drawdown``
  at the last observation, so ``drawdown`` and ``recovery`` fire together or not at all at
  ``0.10``/``0.90``). All five levels are shown reachable, and ``slow`` is seen to need exactly one
  fired input.
* **The re-weighted exact cut** (:func:`test_a_weight_of_three_over_eight_lands_exactly_on_a_cut`)
  states plan D6's closed-lower reading where it is representable: a weight of ``3`` over a total of
  ``8`` is ``0.375``, bit-for-bit ``pace_cut_2``'s default, so the boundary is a *value* rather than
  a straddle (plan §2.2, R5). The same mask at the shipped weights is ``0.25``, which is ``slow``.
* **The deep-and-falling / deep-and-turned-up pair**
  (:func:`test_a_deep_and_falling_read_scores_below_a_deep_and_turned_up_one`) is the description's
  own ordering requirement, stated as an assertion, and it also pins the calibration the plan's
  prose gets wrong: at the shipped thresholds deep-and-falling fires ``drawdown`` and ``recovery``
  only and scores ``0.5``, which is **steady**, not the "slow" plan §6.2 claims.
* **The 200-session history** (:func:`test_a_short_history_leaves_the_volatility_ratio_unknown`) is
  plan §2.7's partially-measurable state on real data — bitcoin's first year in the committed
  bundle — where the unknown input fires nothing, the score is normalised over the *known* weights,
  and the warning names the input.

The sell-urgency section reuses that discipline, and its own three fixtures exist for the reasons
clause 11 and 13 give:

* **The eight-row table** (:data:`EXPECTED_URGENCY_TABLE`), in the fixed order
  ``trend_stretch, slope, crash``. Masks ``001`` and ``101`` are unreachable from price data — a
  crash of any depth drags the one-month slope negative — so, exactly as for pace, the table is
  asserted through the public seam rather than through eight contrived series.
* **The stretched-but-rising market** (a long gentle trend plus a final spurt whose last month is
  still climbing) is the description's ``trend_stretch`` case stated as a designed experiment: the
  premise (``trend_deviation >= 0.25`` *and* ``recent_slope > 0``) is asserted before the
  conclusion, because ``trend_deviation`` refits the whole history and a naive "+35 % spurt" does
  not read as 35 % above trend.
* **The partially recovered market** (``100 → 70 → 95``) is the strongest test in the milestone:
  its episode is unrecovered — still "a crash under way" — while its current depth is 5 %, so it
  proves the ``crash`` flag comes from ``episodes_for`` and not from a second, scalar copy of the
  crash rule (clause 13).

What this file deliberately does *not* test: the threshold vocabulary and its defaults (M1), and any
band-to-multiplier or trading arithmetic (M6). Nothing here needs a database, a fixture from
``conftest.py`` or a clock.

The final section pins docstring clause 15 — the resolved read. Its two fixtures exist because the
obvious fixture would make the no-look-ahead assertion **vacuous**:

* **A dip followed by a new high** (:func:`_dip_then_new_high_values`) falls for half its length and
  then climbs past its old high. The depth below the *running* peak at an early date is genuinely
  different once the tail exists, so appending really does change what a whole-series measurement
  would say — which is what gives the causality tests teeth.
* **A crash that recovers** (:func:`_crash_then_recovery_values`), ``100 → 70 → … → 110``:
  unrecovered through the fall, recovered by the end, so the ``crash`` flag at a date inside the
  fall is genuinely flipped by the later recovery.

The causality assertion and its negative control are written as a pair, deliberately: an assertion
that later data changes nothing passes on any fixture the future cannot touch, and a look-ahead bug
would hide behind it.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from typing import get_args

import numpy as np
import pandas as pd
import pytest

from app.analysis.metrics import linear_trend
from app.analysis.pace import (
    MIN_POINTS_FOR_SLOPE,
    PACE_INPUT_NAMES,
    SLOPE_WINDOW,
    URGENCY_INPUT_NAMES,
    Comparison,
    PaceBand,
    PaceRead,
    RuleInput,
    RuleInputName,
    UrgencyBand,
    UrgencyRead,
    buy_pace,
    pace_read_from_inputs,
    read_pace,
    read_urgency,
    recent_slope,
    sell_urgency,
    urgency_read_from_inputs,
)
from app.analysis.rules import ResolvedThresholds, RuleThresholdName, resolve_thresholds
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesMeta, SeriesView

# The module's two exported constants, restated by hand: one trading month of sessions, and the two
# points a line needs. Derived from nothing, so a changed constant fails here first.
EXPECTED_SLOPE_WINDOW = 21
EXPECTED_MIN_POINTS_FOR_SLOPE = 2

# The four buy-pace inputs in the description's order — the order of ``PaceRead.inputs`` and of the
# mask column below (docstring clause 1).
EXPECTED_INPUT_ORDER: tuple[RuleInputName, ...] = (
    "drawdown",
    "slope",
    "volatility_ratio",
    "recovery",
)

# Per input: the threshold name it is compared against, the weight name it carries, and the
# direction of the comparison (docstring clause 2). Restated rather than read from the module: the
# directions are the two that a reader will get backwards if anyone ever "tidies" them.
INPUT_SPECS: tuple[tuple[RuleInputName, RuleThresholdName, RuleThresholdName, Comparison], ...] = (
    ("drawdown", "pace_drawdown", "pace_weight_drawdown", "at_least"),
    ("slope", "pace_slope", "pace_weight_slope", "at_least"),
    (
        "volatility_ratio",
        "pace_volatility_ratio",
        "pace_weight_volatility_ratio",
        "at_most",
    ),
    ("recovery", "pace_recovery", "pace_weight_recovery", "at_most"),
)

# The module docstring's sixteen-row table, the four buy-pace weights restated: the mask in the
# fixed input order, the score over eight, and the band the cut table selects. Written out by hand
# and deliberately not derived: this is the independent copy the docstring is checked against.
EXPECTED_PACE_TABLE: tuple[tuple[str, float, PaceBand], ...] = (
    ("0000", 0.0, "very_slow"),
    ("0001", 0.25, "slow"),
    ("0010", 0.25, "slow"),
    ("0011", 0.5, "steady"),
    ("0100", 0.25, "slow"),
    ("0101", 0.5, "steady"),
    ("0110", 0.5, "steady"),
    ("0111", 0.75, "fast"),
    ("1000", 0.25, "slow"),
    ("1001", 0.5, "steady"),
    ("1010", 0.5, "steady"),
    ("1011", 0.75, "fast"),
    ("1100", 0.5, "steady"),
    ("1101", 0.75, "fast"),
    ("1110", 0.75, "fast"),
    ("1111", 1.0, "very_fast"),
)

# The cut that selects each band at the shipped defaults, and ``None`` for ``very_slow``, whose cut
# is the implicit ``-inf`` (docstring clause 5, plan D6).
EXPECTED_BAND_CUTS: dict[PaceBand, float | None] = {
    "very_slow": None,
    "slow": 0.125,
    "steady": 0.375,
    "fast": 0.625,
    "very_fast": 0.875,
}

# The date every seam-level read is stamped with. Never today: ``as_of`` is the last observation's
# date (docstring clause 7), and these reads are not computed from a series at all.
AS_OF = dt.date(2024, 3, 1)

# --- the sell engine's restated vocabulary (docstring clauses 10-12) ------------------

# The three sell inputs in the description's order — the order of ``UrgencyRead.inputs`` and of the
# urgency mask column below.
EXPECTED_URGENCY_INPUT_ORDER: tuple[RuleInputName, ...] = ("trend_stretch", "slope", "crash")

# Per input: the threshold name it is compared against, the weight name it carries, and the
# direction of the comparison. ``slope`` is the mirror of its buy-pace namesake — ``at_most`` here,
# ``at_least`` there — which is the wiring this table exists to pin (clause 10).
URGENCY_INPUT_SPECS: tuple[
    tuple[RuleInputName, RuleThresholdName, RuleThresholdName, Comparison], ...
] = (
    ("trend_stretch", "urgency_trend_stretch", "urgency_weight_stretch", "at_least"),
    ("slope", "urgency_slope", "urgency_weight_slope", "at_most"),
    ("crash", "urgency_crash", "urgency_weight_crash", "at_least"),
)

# The module docstring's eight-row urgency table, the 2/2/4 weights restated, in the fixed input
# order ``trend_stretch, slope, crash``. Written out by hand and deliberately not derived.
EXPECTED_URGENCY_TABLE: tuple[tuple[str, float, UrgencyBand], ...] = (
    ("000", 0.0, "hold"),
    ("001", 0.5, "trim_faster"),
    ("010", 0.25, "trim_slowly"),
    ("011", 0.75, "sell_all"),
    ("100", 0.25, "trim_slowly"),
    ("101", 0.75, "sell_all"),
    ("110", 0.5, "trim_faster"),
    ("111", 1.0, "sell_all"),
)

# The cut that selects each urgency band at the shipped defaults. ``hold``'s cut is the implicit
# ``-inf``, so its ``band_cut`` is ``None`` — a real state, not "no band" (clause 12).
EXPECTED_URGENCY_BAND_CUTS: dict[UrgencyBand, float | None] = {
    "hold": None,
    "trim_slowly": 0.25,
    "trim_faster": 0.5,
    "sell_all": 0.75,
}

# The meta every hand-built ``PriceSeries`` here carries. ``crash_threshold=None`` on a view means
# this class's default, which is what the view-dependence test leans on.
SP500_META = SeriesMeta(
    id="sp500",
    name="S&P 500",
    asset_class="equity",
    measure="price",
    currency="USD",
)
BOND_META = SeriesMeta(
    id="tlt",
    name="Treasuries",
    asset_class="bond",
    measure="price",
    currency="USD",
)

# One 10 %-a-year exact exponential's per-calendar-day log growth, so its annualised slope is 0.10
# (an independent figure, not read back off the module).
GROWTH_10_PCT_PER_YEAR = math.log(1.10) / 365.25


# --- helpers --------------------------------------------------------------------------


def _business_series(values: Sequence[float]) -> pd.Series[float]:
    """Return ``values`` over consecutive business days starting 2020-01-06, a Monday."""
    index = pd.bdate_range(start=dt.date(2020, 1, 6), periods=len(values))
    return pd.Series([float(value) for value in values], index=index, dtype="float64")


def _exponential_series(rate_per_day: float, periods: int) -> pd.Series[float]:
    """Return ``100·exp(rate·days)`` over ``periods`` business days, from an exact exponential."""
    index = pd.bdate_range(start=dt.date(2020, 1, 6), periods=periods)
    days = index - index[0]
    return pd.Series(
        [100.0 * math.exp(rate_per_day * day.days) for day in days],
        index=index,
        dtype="float64",
    )


def _empty_series() -> pd.Series[float]:
    """Return an empty ``float64`` series over an empty ``DatetimeIndex``.

    Built from a typed ``numpy`` buffer because a bare ``pd.Series([], dtype="float64")`` infers
    ``Series[str]`` under ``pandas-stubs`` (the empty list types as ``list[str]``), which mypy
    strict then refuses where a ``Series[float]`` is wanted.
    """
    empty: pd.Series[float] = pd.Series(
        np.empty(0, dtype="float64"), index=pd.DatetimeIndex([]), dtype="float64"
    )
    return empty


def _inputs_from_mask(mask: str, thresholds: ResolvedThresholds) -> tuple[RuleInput, ...]:
    """Return four known :class:`RuleInput` values whose flags are ``mask``, in input order."""
    return tuple(
        RuleInput(
            name=name,
            value=1.0,
            threshold=thresholds.values[threshold_name],
            comparison=comparison,
            fired=flag == "1",
            weight=int(thresholds.values[weight_name]),
            known=True,
        )
        for (name, threshold_name, weight_name, comparison), flag in zip(
            INPUT_SPECS, mask, strict=True
        )
    )


def _read_for_mask(mask: str, thresholds: ResolvedThresholds | None = None) -> PaceRead:
    """Return the pace read the seam produces for one flag combination."""
    resolved = resolve_thresholds() if thresholds is None else thresholds
    return pace_read_from_inputs(
        _inputs_from_mask(mask, resolved), as_of=AS_OF, thresholds=resolved
    )


def _price_series(values: Sequence[float], *, meta: SeriesMeta = SP500_META) -> PriceSeries:
    """Build a ``PriceSeries`` directly over consecutive calendar days, with no store involved.

    Constructed rather than built so these tests stay offline and independent of ``build_series``'s
    windowing and duplicate rules: the invariants ``PriceSeries`` documents (a sorted, unique index;
    ``float64`` values in one order) are written here by hand, exactly as
    ``test_analysis_correlation.py`` does for the same reason.
    """
    index = pd.DatetimeIndex(
        [dt.date(2020, 1, 1) + dt.timedelta(days=offset) for offset in range(len(values))],
        name="date",
    )
    series = pd.Series([float(value) for value in values], index=index, dtype="float64")
    return PriceSeries(
        meta=meta,
        index=index,
        values=series,
        basis="price",
        source_span=(index[0].date(), index[-1].date()),
    )


def _price_series_from(values: pd.Series[float], *, meta: SeriesMeta = SP500_META) -> PriceSeries:
    """Wrap an already-indexed ``values`` series in a ``PriceSeries``, index and all.

    Needed wherever the *index itself* is part of the experiment: the slope is a log-linear fit
    against calendar days, so a business-day fixture rebuilt over consecutive calendar days would
    measure a different slope. Wrapping preserves the fixture exactly.
    """
    return PriceSeries(
        meta=meta,
        index=pd.DatetimeIndex(values.index, name="date"),
        values=values,
        basis="price",
        source_span=(
            pd.Timestamp(values.index[0]).date(),
            pd.Timestamp(values.index[-1]).date(),
        ),
    )


def _urgency_inputs_from_mask(mask: str, thresholds: ResolvedThresholds) -> tuple[RuleInput, ...]:
    """Return three known :class:`RuleInput` values whose flags are ``mask``, in input order."""
    return tuple(
        RuleInput(
            name=name,
            value=1.0,
            threshold=thresholds.values[threshold_name],
            comparison=comparison,
            fired=flag == "1",
            weight=int(thresholds.values[weight_name]),
            known=True,
        )
        for (name, threshold_name, weight_name, comparison), flag in zip(
            URGENCY_INPUT_SPECS, mask, strict=True
        )
    )


def _urgency_read_for_mask(mask: str, thresholds: ResolvedThresholds | None = None) -> UrgencyRead:
    """Return the urgency read the seam produces for one flag combination."""
    resolved = resolve_thresholds() if thresholds is None else thresholds
    return urgency_read_from_inputs(
        _urgency_inputs_from_mask(mask, resolved), as_of=AS_OF, thresholds=resolved
    )


def _stretched_and_rising_values() -> list[float]:
    """Return a long gentle rise plus a final spurt whose last month is still climbing.

    The description's ``trend_stretch`` case: ``100·exp(0.0003·days)`` for 250 sessions, then a
    cumulative ``exp(0.01·spurt)`` on top of it, so the last :data:`SLOPE_WINDOW` observations rise
    briskly and ``trend_deviation`` reads well above ``urgency_trend_stretch``. The spurt is
    cumulative rather than a single jump, because a step would leave the one-month slope
    meaningless (one big move and twenty flat ones).

    Calibrated, not guessed: ``trend_deviation`` refits the whole history *including* the spurt, so
    the stretch is far smaller than the spurt's own size — a +35 % end-spurt does not read 35 %
    above trend. The tests assert the premise (``>= 0.25`` and ``slope > 0``) separately from the
    conclusion, so a miscalibration says which half broke.
    """
    index = pd.bdate_range(start=dt.date(2015, 1, 6), periods=300)
    values: list[float] = []
    for position, day in enumerate(index):
        value = 100.0 * math.exp(0.0003 * (day - index[0]).days)
        if position >= 250:
            value *= math.exp(0.01 * (position - 250 + 1))
        values.append(value)
    return values


def _rise_then_fall_values() -> list[float]:
    """Return a 30-session rise followed by a 30 % fall: a crash an equity view recognises.

    The fall is multiplicative off the peak so the depth *is* 30 %, which is what makes the premise
    (``depth >= 0.20``, an unrecovered episode) checkable at a glance rather than a number to take
    on trust.
    """
    rising = [100.0 + offset for offset in range(30)]
    peak = rising[-1]
    return rising + [peak * factor for factor in (0.95, 0.90, 0.85, 0.80, 0.75, 0.70)]


def _partially_recovered_values() -> list[float]:
    """Return ``100 → 70 → 95``: unrecovered, but only 5 % below the high (clause 13).

    The series that proves the ``crash`` flag is an episode *state*: the running peak is 100, the
    fall to 70 is a 30 % episode an equity view reports as unrecovered, and the climb back to 95
    takes the **current depth** down to 5 % — well under any flat ``urgency_crash`` and well under
    the view's own 20 %. A scalar re-implementation of the crash rule would report no crash.
    """
    return [100.0] * 10 + [70.0] + [95.0] * 5


def _flat_then_fall_values(count: int, *, fall: float) -> list[float]:
    """Return ``count - 1`` observations at 100 followed by one at ``100·(1 - fall)``.

    The shape the view-dependence test needs: a single fall whose *size* is the only variable, so
    the same values under a bond view (10 % default) and an equity view (20 % default) differ in
    exactly one thing — which crash definition the view supplies.
    """
    return [100.0] * (count - 1) + [100.0 * (1.0 - fall)]


def _ordering_series(*, turned_up: bool) -> pd.Series[float]:
    """Return 300 observations that are deep below their high, with the last 21 differing.

    The first 279 observations are shared by both fixtures: a gently falling path at 100 %-scale
    with a ±1 % alternating kink, so the year-long volatility leg is a real, non-zero number rather
    than the rounding noise of a smooth exponential. The last :data:`SLOPE_WINDOW` observations then
    either fall *noisily* (so the one-month volatility is far above the year's and
    ``volatility_ratio`` cannot fire) or rise *calmly* (so it is far below and fires). The pair is
    therefore a designed experiment on the one input that separates the two reads, and the
    assertions below state which inputs each read expects to fire rather than assuming it.
    """
    index = pd.bdate_range(start=dt.date(2019, 1, 1), periods=300)
    values = [
        100.0 * math.exp(-0.0008 * position) * (1.0 + 0.01 * (-1) ** position)
        for position in range(300 - SLOPE_WINDOW)
    ]
    last = values[-1]
    for step in range(SLOPE_WINDOW):
        if turned_up:
            values.append(last * math.exp(0.002 * (step + 1)))
        else:
            values.append(last * math.exp(-0.01 * (step + 1)) * (1.0 + 0.02 * (-1) ** step))
    return pd.Series(values, index=index, dtype="float64")


# --- clause 8: the one new primitive --------------------------------------------------


def test_the_slope_window_is_one_trading_month() -> None:
    """``SLOPE_WINDOW`` is 21 sessions and a line needs two points (clause 8)."""
    assert SLOPE_WINDOW == EXPECTED_SLOPE_WINDOW
    assert MIN_POINTS_FOR_SLOPE == EXPECTED_MIN_POINTS_FOR_SLOPE


def test_recent_slope_recovers_an_exact_exponentials_growth_rate() -> None:
    """On ``100·exp(g·days)`` the answer is ``exp(g·365.25) - 1``, here 10 % (clause 8).

    An independent figure: a row-position fit, a 365-day year or an un-annualised log slope each
    give a different number, and ``rel=1e-9`` separates them.
    """
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 60)

    assert recent_slope(values) == pytest.approx(0.10, rel=1e-9)
    # A trailing 21-observation slice of the same exact exponential carries the same growth rate.
    assert recent_slope(values, window=EXPECTED_SLOPE_WINDOW) == pytest.approx(0.10, rel=1e-9)


def test_a_full_window_slope_equals_the_linear_trend_it_delegates_to() -> None:
    """With ``window == len(values)`` the answer *is* ``linear_trend``'s own slope (clause 8).

    The delegation, pinned: ``recent_slope`` restates none of the fit, the positivity guard, the
    zero-span answer or the annualisation, so the two must agree exactly — not approximately.
    """
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 40)
    fit = linear_trend(values)
    assert fit is not None

    assert recent_slope(values, window=len(values)) == fit.annualised_slope


def test_an_unfilled_window_has_no_slope() -> None:
    """A series shorter than the window is a warm-up, so the answer is ``None`` (clause 8).

    The stance :func:`app.analysis.peaks.rolling_high` takes: a partial window is not a statistic.
    """
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, EXPECTED_SLOPE_WINDOW - 1)

    assert recent_slope(values) is None
    # The same series with a window it does fill is measurable, so the ``None`` is the window.
    assert recent_slope(values, window=EXPECTED_SLOPE_WINDOW - 1) is not None


def test_a_slope_window_below_two_points_is_refused() -> None:
    """One point has no slope, so a caller's window of one is a refusal (clause 8)."""
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 30)

    with pytest.raises(ValueError, match="at least 2 observations"):
        recent_slope(values, window=1)


def test_a_falling_series_is_negative_and_a_rising_one_positive() -> None:
    """The sign is the whole signal: "still falling" versus "turned up" (clause 8)."""
    rising = _exponential_series(GROWTH_10_PCT_PER_YEAR, 40)
    falling = _exponential_series(-GROWTH_10_PCT_PER_YEAR, 40)

    assert recent_slope(rising) is not None
    assert recent_slope(falling) is not None
    positive = recent_slope(rising)
    negative = recent_slope(falling)
    assert positive is not None
    assert negative is not None
    assert positive > 0.0 > negative
    # The falling fixture is the *reciprocal* of the rising one — ``100·exp(-g·days)`` is
    # ``100/1.1`` after a year — so its annualised slope is ``1/1.1 - 1 = -0.0909...``, not
    # ``-0.10``. Written as the formula rather than as a decimal so the figure stays independent of
    # the fixture's exact exponential.
    assert negative == pytest.approx(1.0 / 1.10 - 1.0, rel=1e-9)


def test_a_flat_series_has_exactly_zero_slope() -> None:
    """Flat is ``0.0``, not ``None``: zero growth is a fact, an unfitted window is not."""
    values = _business_series([100.0] * 30)

    assert recent_slope(values) == 0.0


def test_an_empty_series_has_no_slope() -> None:
    """There is nothing to fit, which is a caller error rather than a data finding (clause 8)."""
    with pytest.raises(ValueError, match="empty series"):
        recent_slope(_empty_series())


# --- clauses 1 and 4: the vocabulary, the order and the sixteen-row table -------------


def test_the_input_vocabulary_is_closed_at_six_members() -> None:
    """All six inputs are declared once, and M3 measures the first four (clause 1, plan §6.2)."""
    assert set(get_args(RuleInputName)) == {
        "drawdown",
        "slope",
        "volatility_ratio",
        "recovery",
        "trend_stretch",
        "crash",
    }
    assert PACE_INPUT_NAMES == EXPECTED_INPUT_ORDER


@pytest.mark.parametrize(("mask", "score", "band"), EXPECTED_PACE_TABLE)
def test_every_flag_combination_lands_on_the_documented_band(
    mask: str, score: float, band: PaceBand
) -> None:
    """All sixteen masks land on the docstring's table, score and level (clause 4).

    The assertion is on the arithmetic rather than on sixteen price series, because at the shipped
    thresholds ``drawdown`` and ``recovery`` cannot fire apart (clause 4's second finding): the
    table's mixed masks are reachable only under an edited split, and an exhaustive arithmetic test
    is what makes every level's reachability a stated fact rather than a sample.
    """
    read = _read_for_mask(mask)

    assert read.score == score
    assert read.band == band
    assert read.band_cut == EXPECTED_BAND_CUTS[band]
    assert read.warnings == ()
    assert read.as_of == AS_OF


def test_all_five_levels_are_reachable_and_slow_needs_exactly_one_input() -> None:
    """A second reading of the table: every level appears, and one flag is ``slow`` (clause 4)."""
    bands = {band: score for _, score, band in EXPECTED_PACE_TABLE}

    assert set(bands) == set(EXPECTED_BAND_CUTS)
    singles = [mask for mask, _, band in EXPECTED_PACE_TABLE if band == "slow"]
    assert all(mask.count("1") == 1 for mask in singles)
    # And no mask with two fired inputs is slow, so "slow" is exactly the single-flag case.
    assert all(band != "slow" for mask, _, band in EXPECTED_PACE_TABLE if mask.count("1") != 1)


def test_a_read_echoes_the_thresholds_it_was_computed_from() -> None:
    """``PaceRead.thresholds`` is the resolved object passed in, not a copy (clause 1)."""
    thresholds = resolve_thresholds()

    read = _read_for_mask("1000", thresholds)

    assert read.thresholds is thresholds
    assert read.inputs[0].threshold == thresholds.values["pace_drawdown"]
    assert read.inputs[0].weight == 2


def test_the_seam_normalises_over_the_total_weight_of_eight() -> None:
    """A fully measured score is ``raised / 8``, so every reachable value is dyadic (clause 3)."""
    for mask, score, _ in EXPECTED_PACE_TABLE:
        read = _read_for_mask(mask)
        raised = sum(rule_input.weight for rule_input in read.inputs if rule_input.fired)
        assert read.score == raised / 8
        assert read.score == score


# --- clause 4, plan D6/R5: the boundary is a value -----------------------------------


def test_a_weight_of_three_over_eight_lands_exactly_on_a_cut() -> None:
    """``3/8 == pace_cut_2`` exactly, so ``drawdown`` alone is ``steady`` when it weighs three.

    A re-weighting of ``drawdown 3, slope 1, volatility_ratio 2, recovery 2`` totals eight (so
    :func:`app.analysis.rules.resolve_thresholds` accepts it) and puts one fired input exactly on
    the second cut. The same mask at equal weights is ``0.25``, below it. Both are asserted as
    *values*: this is the closed-lower rule stated where it is representable rather than straddled.
    """
    reweighted = resolve_thresholds(
        {"pace_weight_drawdown": 3.0, "pace_weight_slope": 1.0},
    )
    assert reweighted.values["pace_cut_2"] == 0.375

    exact = _read_for_mask("1000", reweighted)
    assert exact.score == reweighted.values["pace_cut_2"]
    assert exact.band == "steady"
    assert exact.band_cut == 0.375

    shipped = _read_for_mask("1000", resolve_thresholds())
    assert shipped.score == 0.25
    assert shipped.band == "slow"


def test_an_edited_weight_changes_the_score_through_the_same_mask() -> None:
    """The masks are the score's only input besides the weights (clause 1, plan D5)."""
    shipped = _read_for_mask("1100")
    reweighted = _read_for_mask(
        "1100", resolve_thresholds({"pace_weight_drawdown": 3.0, "pace_weight_slope": 1.0})
    )

    assert [rule_input.fired for rule_input in shipped.inputs] == [
        rule_input.fired for rule_input in reweighted.inputs
    ]
    assert shipped.score == 0.5
    assert reweighted.score == 4 / 8


# --- clauses 6 and 9: measurability, and the seam's four-input arithmetic --------------


def test_a_short_history_leaves_the_volatility_ratio_unknown() -> None:
    """200 sessions cannot hold a 252-session volatility, so that input does not fire (clause 6).

    Plan §2.7's partially-measurable state, and the score is normalised over the *known* weights:
    ``slope`` fires alone here, so the score is ``2/6`` rather than ``2/8``. The warning names the
    input, because "unmeasurable" and "did not fire" are different facts.
    """
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 200)

    read = buy_pace(values, thresholds=resolve_thresholds())

    ratio = read.inputs[2]
    assert ratio.name == "volatility_ratio"
    assert ratio.value is None
    assert ratio.known is False
    assert ratio.fired is False
    # The threshold is echoed even when it could not be compared.
    assert ratio.threshold == 1.0
    assert ratio.comparison == "at_most"
    assert ratio.weight == 2

    assert [rule_input.known for rule_input in read.inputs] == [True, True, False, True]
    assert [rule_input.fired for rule_input in read.inputs] == [False, True, False, False]
    assert read.score == pytest.approx(2 / 6)
    assert read.warnings == (
        f"pace input volatility_ratio is not measurable as of {read.as_of.isoformat()}",
    )
    assert read.band == "slow"
    assert read.band_cut == 0.125


def test_no_known_input_gives_no_band_and_no_score() -> None:
    """With nothing measurable the read is ``None``, not ``very_slow`` (clause 6).

    Unreachable through :func:`buy_pace` on a non-empty series — ``drawdown`` and ``recovery`` need
    one observation — so it is driven through the seam, which is why the seam is public (clause 9).
    """
    thresholds = resolve_thresholds()
    unknown = tuple(
        RuleInput(
            name=name,
            value=None,
            threshold=thresholds.values[threshold_name],
            comparison=comparison,
            fired=False,
            weight=int(thresholds.values[weight_name]),
            known=False,
        )
        for name, threshold_name, weight_name, comparison in INPUT_SPECS
    )

    read = pace_read_from_inputs(unknown, as_of=AS_OF, thresholds=thresholds)

    assert read.band is None
    assert read.score is None
    assert read.band_cut is None
    assert read.inputs == unknown
    assert len(read.warnings) == 4
    assert read.warnings[0] == "pace input drawdown is not measurable as of 2024-03-01"


def test_a_flat_series_has_no_volatility_ratio() -> None:
    """``0/0`` is unmeasurable, not ``1.0``: a flat series has no spread to divide (clause 2)."""
    values = _business_series([100.0] * 300)

    read = buy_pace(values, thresholds=resolve_thresholds())

    assert read.inputs[2].value is None
    assert read.inputs[2].known is False
    # The slope of a flat series *is* measurable and is exactly zero, so it fires at pace_slope=0.
    assert read.inputs[1].value == 0.0
    assert read.inputs[1].fired is True
    assert read.band is not None


def test_an_empty_series_is_refused() -> None:
    """There is no observation to read a pace at (clause 6)."""
    with pytest.raises(ValueError, match="empty series"):
        buy_pace(_empty_series(), thresholds=resolve_thresholds())


# --- clauses 2 and 7: the units, the directions and the as-of date --------------------


def test_the_inputs_carry_their_documented_directions_and_weights() -> None:
    """Order, comparison directions and weights, restated by hand (clauses 1 and 2)."""
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 300)

    read = buy_pace(values, thresholds=resolve_thresholds())

    assert tuple(rule_input.name for rule_input in read.inputs) == EXPECTED_INPUT_ORDER
    assert tuple(rule_input.comparison for rule_input in read.inputs) == tuple(
        comparison for _, _, _, comparison in INPUT_SPECS
    )
    assert tuple(rule_input.weight for rule_input in read.inputs) == (2, 2, 2, 2)
    assert tuple(rule_input.threshold for rule_input in read.inputs) == (0.10, 0.0, 1.0, 0.90)
    assert all(rule_input.known for rule_input in read.inputs)


def test_as_of_is_the_last_observation_not_today() -> None:
    """A read stamped with a clock would claim to be current (clause 7)."""
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 40)

    read = buy_pace(values, thresholds=resolve_thresholds())

    # Written out by hand: 40 business days from Monday 2020-01-06 is eight whole weeks, so the last
    # observation is Friday of the eighth week. Any "today" would be a different date entirely.
    assert read.as_of == dt.date(2020, 2, 28)
    assert read.as_of == pd.Timestamp(values.index[-1]).date()


def test_recovery_and_drawdown_are_complements_at_the_defaults() -> None:
    """``recovery = 1 + current_drawdown`` identically, so the two fire together (clause 4).

    The running peak at the last observation *is* the all-time high, and ``0.10``/``0.90`` are the
    same comparison from both ends. Asserted with ``approx`` because ``(x - 1.0) + 1.0`` is not
    always bit-exact — but the *fired* flags must agree exactly, which is what makes two of the four
    signals one signal at the shipped thresholds.
    """
    read = buy_pace(_ordering_series(turned_up=False), thresholds=resolve_thresholds())
    drawdown, _, _, recovery = read.inputs

    assert recovery.value is not None
    assert drawdown.value == pytest.approx(1.0 - recovery.value)
    assert drawdown.fired is True
    assert recovery.fired is True


def test_a_deep_and_falling_read_scores_below_a_deep_and_turned_up_one() -> None:
    """The description's ordering, as an assertion: falling is slower than turned up (clause 4).

    Both reads are deep below their high (so ``drawdown`` and ``recovery`` fire in both). They
    differ in the last month only: a noisy fall leaves the one-month volatility far *above* the
    year's, so ``volatility_ratio`` cannot fire and the slope is negative; a calm rise does the
    opposite. That makes 0.5 against 1.0 — and 0.5 is **steady** at the shipped cuts, not the
    "slow" plan §6.2 claims, which is clause 4's recorded deviation.
    """
    falling = buy_pace(_ordering_series(turned_up=False), thresholds=resolve_thresholds())
    turned_up = buy_pace(_ordering_series(turned_up=True), thresholds=resolve_thresholds())

    # Each fixture's premise, asserted rather than assumed: the premise is what makes the pair a
    # designed experiment on ``volatility_ratio``.
    assert [rule_input.fired for rule_input in falling.inputs] == [True, False, False, True]
    assert [rule_input.fired for rule_input in turned_up.inputs] == [True, True, True, True]

    assert falling.score == 0.5
    assert falling.band == "steady"
    assert turned_up.score == 1.0
    assert turned_up.band == "very_fast"
    assert falling.score is not None
    assert turned_up.score is not None
    assert falling.score < turned_up.score


# --- clauses 10-12: the sell vocabulary, the order and the eight-row table -------------


def test_the_urgency_vocabulary_is_closed_at_four_bands() -> None:
    """The sell bands and the three sell inputs are closed vocabularies (clauses 10 and 11)."""
    assert set(get_args(UrgencyBand)) == {"hold", "trim_slowly", "trim_faster", "sell_all"}
    assert URGENCY_INPUT_NAMES == EXPECTED_URGENCY_INPUT_ORDER
    # The two engines share exactly one input *name*, and it is ``slope``.
    assert set(URGENCY_INPUT_NAMES) & set(PACE_INPUT_NAMES) == {"slope"}


@pytest.mark.parametrize(("mask", "score", "band"), EXPECTED_URGENCY_TABLE)
def test_every_urgency_flag_combination_lands_on_the_documented_band(
    mask: str, score: float, band: UrgencyBand
) -> None:
    """All eight masks land on the docstring's table, score and band (clause 11).

    Asserted on the arithmetic rather than on eight price series because masks ``001`` and ``101`` —
    a crash without a non-positive recent slope — are unreachable from price data: a fall deep
    enough to be an episode drags the one-month slope negative. Declaring them here is what makes
    the arithmetic total, and the seam is public so a test can drive them (clause 9).
    """
    read = _urgency_read_for_mask(mask)

    assert read.score == score
    assert read.band == band
    assert read.band_cut == EXPECTED_URGENCY_BAND_CUTS[band]
    assert read.warnings == ()
    assert read.as_of == AS_OF


def test_all_four_urgency_bands_are_reachable() -> None:
    """Every band appears in the table, and ``hold`` is the only one with no cut (clause 12)."""
    bands = {band for _, _, band in EXPECTED_URGENCY_TABLE}

    assert bands == set(EXPECTED_URGENCY_BAND_CUTS)
    no_cut = [mask for mask, _, band in EXPECTED_URGENCY_TABLE if band == "hold"]
    assert no_cut == ["000"]


def test_every_non_hold_band_starts_exactly_on_its_cut() -> None:
    """The lowest score in each non-hold band *is* that band's cut (clauses 11 and 12).

    The phase's cleanest boundary statement, and why the ``2/2/4`` weights were chosen: ``0.25``,
    ``0.5`` and ``0.75`` are all exact in binary, so a band's floor is a value rather than a
    straddle (plan §2.2, D6). ``sell_all`` covers two reachable scores, so its floor is asserted
    rather than its every member.
    """
    floors = {
        band: min(score for _, score, candidate in EXPECTED_URGENCY_TABLE if candidate == band)
        for band in EXPECTED_URGENCY_BAND_CUTS
        if band != "hold"
    }

    assert floors == {
        band: cut for band, cut in EXPECTED_URGENCY_BAND_CUTS.items() if cut is not None
    }
    # And each floor is the resolved cut itself, not merely equal to the literal above.
    thresholds = resolve_thresholds()
    assert floors["trim_slowly"] == thresholds.values["urgency_cut_1"] == 0.25
    assert floors["trim_faster"] == thresholds.values["urgency_cut_2"] == 0.5
    assert floors["sell_all"] == thresholds.values["urgency_cut_3"] == 0.75


def test_the_seam_normalises_the_urgency_score_over_eight() -> None:
    """A fully measured sell score is ``raised / 8``, so every reachable value is dyadic."""
    for mask, score, _ in EXPECTED_URGENCY_TABLE:
        read = _urgency_read_for_mask(mask)
        raised = sum(rule_input.weight for rule_input in read.inputs if rule_input.fired)
        assert read.score == raised / 8
        assert read.score == score


def test_a_reweighted_stretch_flag_lands_exactly_on_the_second_cut() -> None:
    """``4/8 == urgency_cut_2`` exactly, so a stretch-only read is ``trim_faster`` at weight four.

    A re-weighting of ``stretch 4, slope 2, crash 2`` totals eight, so
    :func:`app.analysis.rules.resolve_thresholds` accepts it, and it puts one fired input exactly on
    the second cut — plan D6's closed-lower rule stated where it is representable. The same mask at
    the shipped ``2/2/4`` is ``0.25``, which is ``trim_slowly``.
    """
    reweighted = resolve_thresholds(
        {"urgency_weight_stretch": 4.0, "urgency_weight_slope": 2.0, "urgency_weight_crash": 2.0}
    )
    assert reweighted.values["urgency_cut_2"] == 0.5

    exact = _urgency_read_for_mask("100", reweighted)
    assert exact.score == reweighted.values["urgency_cut_2"]
    assert exact.band == "trim_faster"
    assert exact.band_cut == 0.5

    shipped = _urgency_read_for_mask("100", resolve_thresholds())
    assert shipped.score == 0.25
    assert shipped.band == "trim_slowly"

    # The same edit on a real series, so the seam's arithmetic is not the only witness.
    stretched = sell_urgency(
        _price_series(_stretched_and_rising_values()),
        view=SeriesView(),
        thresholds=reweighted,
    )
    assert [rule_input.fired for rule_input in stretched.inputs] == [True, False, False]
    assert stretched.score == 0.5
    assert stretched.band == "trim_faster"


# --- clauses 10 and 14: the shared ``slope`` name, and the two engines' own wiring ------


def test_the_two_slope_inputs_carry_their_own_thresholds_and_weights() -> None:
    """``slope`` is the one shared name, and it is the likeliest wiring bug (clause 10).

    Both engines measure the same trailing slope, but a buyer wants "has turned up" (``at_least``)
    and a seller wants "has stopped rising" (``at_most``). The threshold name, the weight name and
    the direction must all be the urgency engine's inside an urgency read — a copy-paste of the pace
    wiring would read ``pace_slope``'s threshold and fire on the opposite sign.
    """
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 40)
    thresholds = resolve_thresholds()

    pace_read = buy_pace(values, thresholds=thresholds)
    urgency_read = sell_urgency(
        _price_series_from(values), view=SeriesView(), thresholds=thresholds
    )

    pace_slope = pace_read.inputs[1]
    urgency_slope = urgency_read.inputs[1]
    assert pace_slope.name == urgency_slope.name == "slope"
    assert pace_slope.comparison == "at_least"
    assert urgency_slope.comparison == "at_most"
    assert pace_slope.threshold == thresholds.values["pace_slope"]
    assert urgency_slope.threshold == thresholds.values["urgency_slope"]
    assert pace_slope.weight == 2
    assert urgency_slope.weight == 2
    # Same measurement, opposite verdict: a rising market turns a buyer on and a seller off.
    assert pace_slope.value == urgency_slope.value
    assert pace_slope.fired is True
    assert urgency_slope.fired is False


# --- clauses 10, 11 and 13: real-series fixtures ---------------------------------------


def test_a_calm_and_rising_market_is_a_hold() -> None:
    """Nothing is stretched, nothing has stopped rising, no crash: the empty mask is ``hold``.

    The fixture keeps its own business-day index (``_price_series_from``), because the slope is a
    fit against *calendar* days: relabelling the same values onto consecutive calendar days would
    compress a year of sessions into a season and change the number under test.
    """
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 300)

    read = sell_urgency(
        _price_series_from(values), view=SeriesView(), thresholds=resolve_thresholds()
    )

    # The premise, before the conclusion: an exact exponential sits *on* its own trend, so the
    # stretch is ~0 and the slope is the fixture's independent 10 %.
    assert read.inputs[0].value == pytest.approx(0.0, abs=1e-9)
    assert read.inputs[1].value == pytest.approx(0.10, rel=1e-9)
    assert [rule_input.fired for rule_input in read.inputs] == [False, False, False]
    assert read.score == 0.0
    assert read.band == "hold"
    assert read.band_cut is None


def test_a_stretched_but_rising_market_trims_slowly() -> None:
    """The description's ``trend_stretch`` case: stretched alone reads ``trim_slowly`` (clause 11).

    A designed experiment, not a tuned fixture. The premise is asserted first — the last
    observation really is at least ``urgency_trend_stretch`` above its log-linear trend *and* the
    one-month slope really is positive — because ``trend_deviation`` refits the whole history
    including the end-spurt, so the stretch is much smaller than the spurt itself. If that premise
    ever fails, the default is wrong rather than the implementation, and this test says which.
    """
    series = _price_series(_stretched_and_rising_values())

    read = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())

    stretch, slope, crash = read.inputs
    assert stretch.value is not None
    assert stretch.value >= 0.25
    assert slope.value is not None
    assert slope.value > 0.0
    assert stretch.fired is True
    assert slope.fired is False
    assert crash.fired is False
    assert read.score == 0.25
    assert read.band == "trim_slowly"
    assert read.band_cut == 0.25


def test_a_crash_under_way_reads_faster_than_a_stretched_but_rising_market() -> None:
    """The description's ordering on real fixtures: stretch alone is slower than a crash.

    The same assertion the eight-row table makes arithmetically (``100`` against ``001``/``011``),
    driven here through two price series so a fixture and its arithmetic cannot disagree.
    """
    stretched = sell_urgency(
        _price_series(_stretched_and_rising_values()),
        view=SeriesView(),
        thresholds=resolve_thresholds(),
    )
    crashing = sell_urgency(
        _price_series(_rise_then_fall_values()),
        view=SeriesView(),
        thresholds=resolve_thresholds(),
    )

    # Each premise: the first fires stretch alone, the second fires slope and crash.
    assert [rule_input.fired for rule_input in stretched.inputs] == [True, False, False]
    assert [rule_input.fired for rule_input in crashing.inputs] == [False, True, True]

    assert stretched.score is not None
    assert crashing.score is not None
    assert stretched.score < crashing.score
    assert stretched.band == "trim_slowly"
    assert crashing.band == "sell_all"


def test_a_rise_then_a_thirty_percent_fall_is_a_crash_under_way() -> None:
    """A 30 % fall off the peak is an unrecovered episode for an equity view, so ``crash`` fires."""
    series = _price_series(_rise_then_fall_values())

    read = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())

    crash = read.inputs[2]
    # The premise: the depth really is 30 %, well past the equity class' own 20 %.
    assert crash.value is not None
    assert crash.value == pytest.approx(0.30)
    assert crash.value >= 0.20
    assert crash.fired is True
    assert crash.threshold == 0.0
    assert crash.comparison == "at_least"
    assert read.band == "sell_all"


# --- clause 13: the crash flag is an episode state, not a scalar crossing ---------------


def test_a_partially_recovered_market_is_still_a_crash_under_way() -> None:
    """``100 → 70 → 95``: unrecovered, but only 5 % below the high (clause 13).

    The strongest test in the milestone. The episode's peak is 100 and its trough 70, and 95 is
    below 100, so ``episodes_for`` reports an unrecovered episode — "a crash is under way". The
    current depth, though, is 5 %: far under any flat ``urgency_crash`` and far under the view's own
    20 %. A second, scalar copy of the crash rule would therefore report no crash, and this test is
    what proves the flag comes from the episode scan.
    """
    series = _price_series(_partially_recovered_values())

    read = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())

    crash = read.inputs[2]
    assert crash.value is not None
    assert crash.value == pytest.approx(0.05)
    assert crash.value < 0.20
    assert crash.fired is True
    # The payload says so honestly: the flag and its own two numbers do not agree, by design.
    assert crash.threshold == 0.0

    # ``slope`` is unmeasurable on a 16-observation series, so the score is normalised over the
    # known weights — ``2 + 4`` — and ``4/6`` is not dyadic. That is clause 3's stated cost.
    slope = read.inputs[1]
    assert slope.known is False
    assert slope.fired is False
    assert read.score == pytest.approx(4 / 6)
    assert read.band == "trim_faster"
    assert read.warnings == (
        f"urgency input slope is not measurable as of {read.as_of.isoformat()}",
    )


@pytest.mark.parametrize(("meta", "expected_fired"), [(BOND_META, True), (SP500_META, False)])
def test_the_same_fifteen_percent_fall_is_a_crash_for_bonds_and_not_for_equities(
    meta: SeriesMeta, expected_fired: bool
) -> None:
    """``crash_threshold=None`` means the asset class' own default, resolved in one place.

    The same values, the same view, the same 15 % fall: a bond's default threshold is 10 % so the
    episode exists, an equity's is 20 % so it does not. That flip is only possible if
    :func:`app.analysis.correlation.episodes_for` is the single resolution of "what a crash is"
    rather than a second copy here — a copy would have to know ``asset_class`` and would either
    agree twice or drift.
    """
    series = _price_series(_flat_then_fall_values(25, fall=0.15), meta=meta)
    assert series.meta.asset_class == meta.asset_class

    read = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())

    crash = read.inputs[2]
    # The premise: the depth is the same 15 % under both metas, and the slope is measurable.
    assert crash.value == pytest.approx(0.15)
    assert read.inputs[1].known is True
    assert crash.fired is expected_fired


def test_a_positive_urgency_crash_threshold_overrides_the_view_with_a_flat_depth() -> None:
    """A positive ``urgency_crash`` is a flat threshold of its own, not the sentinel (clause 13).

    A 5 % dip is no crash under the equity view, and the sentinel run says so. Editing the threshold
    down to ``0.02`` makes the same depth fire — and ``0.10`` makes it not fire — so the override
    branch really is ``depth >= urgency_crash`` rather than a silently retained episode scan.
    """
    series = _price_series([100.0] * 20 + [95.0])

    sentinel = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())
    low = sell_urgency(
        series, view=SeriesView(), thresholds=resolve_thresholds({"urgency_crash": 0.02})
    )
    high = sell_urgency(
        series, view=SeriesView(), thresholds=resolve_thresholds({"urgency_crash": 0.10})
    )

    assert sentinel.inputs[2].value == pytest.approx(0.05)
    assert sentinel.inputs[2].fired is False
    assert low.inputs[2].threshold == 0.02
    assert low.inputs[2].fired is True
    assert high.inputs[2].threshold == 0.10
    assert high.inputs[2].fired is False


# --- clauses 9, 12 and 14: the seam's measurability states, refusals and echo -------------


def test_a_short_series_leaves_the_slope_unknown_and_warns() -> None:
    """Below one full window the slope is unmeasurable, fires nothing and is named."""
    series = _price_series([100.0 * (1.01**step) for step in range(SLOPE_WINDOW - 1)])

    read = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())

    slope = read.inputs[1]
    assert slope.value is None
    assert slope.known is False
    assert slope.fired is False
    # The threshold is echoed even when it could not be compared, and so is the direction.
    assert slope.threshold == 0.0
    assert slope.comparison == "at_most"
    assert slope.weight == 2
    assert read.warnings == (
        f"urgency input slope is not measurable as of {read.as_of.isoformat()}",
    )
    # The two measurable inputs still produce a band: this is clause 6's partially-measurable state.
    assert read.band is not None
    assert read.score is not None


def test_no_known_urgency_input_gives_no_band_and_no_score() -> None:
    """With nothing measurable the read is ``None``, not ``hold`` (clause 12).

    Unreachable through :func:`sell_urgency` on a non-empty series — the ``crash`` input is always
    measurable — so it is driven through the seam, which is why the seam is public (clause 9).
    """
    thresholds = resolve_thresholds()
    unknown = tuple(
        RuleInput(
            name=name,
            value=None,
            threshold=thresholds.values[threshold_name],
            comparison=comparison,
            fired=False,
            weight=int(thresholds.values[weight_name]),
            known=False,
        )
        for name, threshold_name, weight_name, comparison in URGENCY_INPUT_SPECS
    )

    read = urgency_read_from_inputs(unknown, as_of=AS_OF, thresholds=thresholds)

    assert read.band is None
    assert read.score is None
    assert read.band_cut is None
    assert read.inputs == unknown
    assert len(read.warnings) == 3
    # The urgency vocabulary, not the pace one: the two templates stay distinct.
    assert read.warnings[0] == "urgency input trend_stretch is not measurable as of 2024-03-01"


def test_an_empty_series_is_refused_by_the_sell_engine() -> None:
    """There is no observation to read an urgency at (clause 14)."""
    empty_index = pd.DatetimeIndex([], name="date")
    series = PriceSeries(
        meta=SP500_META,
        index=empty_index,
        values=_empty_series(),
        basis="price",
        source_span=(dt.date(2020, 1, 1), dt.date(2020, 1, 1)),
    )

    with pytest.raises(ValueError, match="empty series"):
        sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())
    # A one-observation series is *not* empty: it is a valid, if useless, read.
    single = _price_series([100.0])
    assert sell_urgency(single, view=SeriesView(), thresholds=resolve_thresholds()).band == "hold"


def test_a_sell_read_carries_its_documented_directions_and_provenance() -> None:
    """Order, directions, weights, thresholds, the date and the echoed set (clauses 10 and 7)."""
    thresholds = resolve_thresholds()
    series = _price_series(_stretched_and_rising_values())

    read = sell_urgency(series, view=SeriesView(), thresholds=thresholds)

    assert tuple(rule_input.name for rule_input in read.inputs) == EXPECTED_URGENCY_INPUT_ORDER
    assert tuple(rule_input.comparison for rule_input in read.inputs) == (
        "at_least",
        "at_most",
        "at_least",
    )
    assert tuple(rule_input.weight for rule_input in read.inputs) == (2, 2, 4)
    assert tuple(rule_input.threshold for rule_input in read.inputs) == (0.25, 0.0, 0.0)
    assert all(rule_input.known for rule_input in read.inputs)
    assert read.warnings == ()
    # The resolved object itself, not a copy, and the last observation's date rather than today.
    assert read.thresholds is thresholds
    assert read.as_of == series.index[-1].date()


def test_the_crash_input_reports_a_depth_in_the_buy_engines_own_unit() -> None:
    """``crash.value`` is the positive depth ``-current_drawdown``, not the episode's signed one.

    One input unit serves the phase: buy pace's ``drawdown`` and sell urgency's ``crash`` are the
    same number on the same series, so a reader comparing the two payloads is not asked to flip a
    sign. An episode's own ``depth`` is negative and is not what this payload carries.
    """
    series = _price_series(_rise_then_fall_values())

    urgency = sell_urgency(series, view=SeriesView(), thresholds=resolve_thresholds())
    pace = buy_pace(series.values, thresholds=resolve_thresholds())

    crash = urgency.inputs[2]
    drawdown = pace.inputs[0]
    assert crash.value is not None
    assert drawdown.value == crash.value
    assert crash.value > 0.0


# --- clause 15: the resolved read, the prefix and no look-ahead ------------------------


def _dip_then_new_high_values() -> pd.Series[float]:
    """Return a long fall, then a tail that soars past the old high (clause 15).

    The fixture the causality tests need, and the reason the obvious fixture would make them
    vacuous: for the first 150 observations the series falls steadily from 100 to 70, so a read
    *there* is deep below its running peak; the next 150 climb past the old high to 160, so the
    full series ends at its high with a depth of zero. A whole-series measurement and a prefix
    measurement therefore genuinely disagree, which is what a look-ahead bug would produce — a
    fixture whose future could not move an early read would let such a bug pass.

    Calendar days rather than business days: the only thing this fixture has to make disagree is
    the drawdown, and a plain daily index keeps the arithmetic checkable by hand.
    """
    index = pd.DatetimeIndex(
        [dt.date(2020, 1, 1) + dt.timedelta(days=offset) for offset in range(300)], name="date"
    )
    values = [
        100.0 - 0.2 * offset if offset < 150 else 70.0 + 0.6 * (offset - 150)
        for offset in range(300)
    ]
    return pd.Series(values, index=index, dtype="float64")


def _crash_then_recovery_values() -> list[float]:
    """Return ``100 → 70 → … → 110``: unrecovered through the fall, recovered by the end.

    The urgency counterpart of :func:`_dip_then_new_high_values`, and it has the same job. At
    observation 12 (the 70) the episode is unrecovered, so the ``crash`` flag is ``True``; by the
    end the price is a new high, the episode is recovered and the flag is ``False``. A read that
    looked ahead would report the recovered state at the earlier date, and the prefix read is what
    keeps the flag honest (clause 13).
    """
    return [100.0] * 10 + [90.0, 80.0, 70.0] + [80.0, 90.0, 100.0, 110.0]


def test_the_resolved_read_is_the_plain_read_on_the_whole_series() -> None:
    """``as_of=None`` is the last observation, and the read is the engine's own, field for field.

    ``buy_pace``/``sell_urgency`` answer "how does the series you handed me read at its own end";
    the resolved doors add the prefix and nothing else (clause 15). Asserted as dataclass equality
    over every field — band, score, inputs, cut, date, thresholds and warnings — so a second
    implementation creeping in behind one of the two names fails here.
    """
    thresholds = resolve_thresholds()
    values = _dip_then_new_high_values()
    rises = _price_series(_crash_then_recovery_values())

    assert read_pace(values, thresholds=thresholds) == buy_pace(values, thresholds=thresholds)
    assert read_urgency(rises, view=SeriesView(), thresholds=thresholds) == sell_urgency(
        rises, view=SeriesView(), thresholds=thresholds
    )


def test_a_read_at_a_date_is_the_read_of_the_series_truncated_there() -> None:
    """The causality, structurally: the read at ``t`` *is* the read of the prefix ending at ``t``.

    The equality that makes "computed from the prefix only" an assertion rather than a comment.
    A date is inclusive, so the prefix is observations ``0..k-1`` where ``k`` is the count at or
    before it — the read must not stop one short, and must not take one extra.
    """
    thresholds = resolve_thresholds()
    full = _dip_then_new_high_values()

    for position in (0, 5, 60, 119, 120, 240, len(full) - 1):
        day = pd.Timestamp(full.index[position]).date()
        assert read_pace(full, thresholds=thresholds, as_of=day) == buy_pace(
            full.iloc[: position + 1], thresholds=thresholds
        )

    rises = _price_series(_crash_then_recovery_values())
    for position in (0, 9, 12, 13, len(rises.values) - 1):
        day = pd.Timestamp(rises.index[position]).date()
        prefix = _price_series_from(rises.values.iloc[: position + 1])
        assert read_urgency(
            rises, view=SeriesView(), thresholds=thresholds, as_of=day
        ) == sell_urgency(prefix, view=SeriesView(), thresholds=thresholds)


def test_appending_later_observations_changes_no_earlier_read() -> None:
    """The no-look-ahead assertion: extending the series and re-reading an old date changes nothing.

    Plan D14 as an assertion. Each date is read three times — on the series cut at that date, on the
    series extended by fifty observations, and on the full series — and the three reads must be
    equal. The dates include ones *before* :data:`SLOPE_WINDOW` observations have accumulated, so
    the partially-measurable state is exercised on a prefix and not only on a whole series.

    Paired with :func:`test_a_look_ahead_read_would_report_the_future` deliberately: this assertion
    alone would pass on any fixture the future cannot touch, which is exactly how a look-ahead bug
    survives a suite.
    """
    thresholds = resolve_thresholds()
    full = _dip_then_new_high_values()
    length = len(full)

    for position in (0, 5, 20, 60, 119, 150, 210, length - 1):
        day = pd.Timestamp(full.index[position]).date()
        expected = read_pace(full.iloc[: position + 1], thresholds=thresholds, as_of=day)
        for extension in (position + 1, min(position + 50, length), length):
            assert read_pace(full.iloc[:extension], thresholds=thresholds, as_of=day) == expected

    rises = _price_series(_crash_then_recovery_values())
    size = len(rises.values)
    for position in (0, 9, 12, 13):
        day = pd.Timestamp(rises.index[position]).date()
        expected_urgency = read_urgency(
            _price_series_from(rises.values.iloc[: position + 1]),
            view=SeriesView(),
            thresholds=thresholds,
            as_of=day,
        )
        for extension in (position + 1, size):
            extended = _price_series_from(rises.values.iloc[:extension])
            assert (
                read_urgency(extended, view=SeriesView(), thresholds=thresholds, as_of=day)
                == expected_urgency
            )


def test_a_look_ahead_read_would_report_the_future() -> None:
    """The negative control that gives the no-look-ahead test teeth (clause 15).

    On this fixture the future genuinely moves the numbers, so a read that measured the whole
    series and merely stamped an earlier date on it would be a *different* read — and these two
    assertions name the difference:

    * the depth below the running peak at an early date is deep, while the whole-series read ends
      at a new high with none;
    * the ``crash`` flag inside the fall is ``True``, while the whole-series urgency read has the
      episode recovered and reads ``hold``.
    """
    thresholds = resolve_thresholds()
    full = _dip_then_new_high_values()

    look_ahead = buy_pace(full, thresholds=thresholds)
    # 2020-01-01 + 119 days = 2020-04-29, inside the fall, where the depth is 23.8 %.
    early = read_pace(full, thresholds=thresholds, as_of=dt.date(2020, 4, 29))
    assert early.inputs[0].value == pytest.approx(0.238)
    assert look_ahead.inputs[0].value == pytest.approx(0.0, abs=1e-12)
    assert early.inputs[0].value != look_ahead.inputs[0].value
    assert early.band == "fast"
    assert look_ahead.band == "steady"

    rises = _price_series(_crash_then_recovery_values())
    # 2020-01-01 + 12 days = 2020-01-13, the 80 on the way down to the 70.
    inside_the_fall = read_urgency(
        rises, view=SeriesView(), thresholds=thresholds, as_of=dt.date(2020, 1, 13)
    )
    recovered = sell_urgency(rises, view=SeriesView(), thresholds=thresholds)
    assert inside_the_fall.inputs[2].fired is True
    assert recovered.inputs[2].fired is False
    assert inside_the_fall.band == "trim_faster"
    assert recovered.band == "hold"


def test_a_request_between_observations_reads_the_preceding_one() -> None:
    """A date with no observation snaps back to the last one at or before it (clause 15).

    Load-bearing for M7's ``--lump-sum-date``, which a user types as an arbitrary date: a Saturday
    must read as the Friday, and the read's own ``as_of`` must *be* the Friday, because every input
    beside it was measured then and the warning text is dated from it.
    """
    thresholds = resolve_thresholds()
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 40)
    friday = dt.date(2020, 2, 28)
    assert pd.Timestamp(values.index[-1]).date() == friday

    saturday = read_pace(values, thresholds=thresholds, as_of=dt.date(2020, 2, 29))
    assert saturday.as_of == friday
    assert saturday == read_pace(values, thresholds=thresholds, as_of=friday)

    # A mid-series weekend behaves the same way, so this is not an artefact of reading the end.
    sunday = read_pace(values, thresholds=thresholds, as_of=dt.date(2020, 1, 19))
    assert sunday.as_of == dt.date(2020, 1, 17)
    assert sunday == read_pace(values, thresholds=thresholds, as_of=dt.date(2020, 1, 17))

    # A ``datetime`` is a ``date`` subclass; it is normalised, so the time component is not read
    # as "later that day".
    midday = read_pace(values, thresholds=thresholds, as_of=dt.datetime(2020, 2, 29, 15, 30))
    assert midday.as_of == friday
    assert midday == saturday


def test_a_date_before_the_series_starts_is_refused() -> None:
    """A decision date before the history begins is an integration bug, not a data finding.

    The message must name the request and the first observation, so a reader is not sent looking
    at the data for an empty series this function never received.
    """
    thresholds = resolve_thresholds()

    with pytest.raises(ValueError, match=r"as of 2019-12-31.*first observation is 2020-01-01"):
        read_pace(_dip_then_new_high_values(), thresholds=thresholds, as_of=dt.date(2019, 12, 31))
    with pytest.raises(ValueError, match=r"as of 2019-12-31.*first observation is 2020-01-01"):
        read_urgency(
            _price_series(_crash_then_recovery_values()),
            view=SeriesView(),
            thresholds=thresholds,
            as_of=dt.date(2019, 12, 31),
        )

    # One day later is a real read: the boundary is the first observation, not anything before it.
    assert read_pace(
        _dip_then_new_high_values(), thresholds=thresholds, as_of=dt.date(2020, 1, 1)
    ).as_of == dt.date(2020, 1, 1)


def test_an_empty_series_is_refused_through_both_resolved_reads() -> None:
    """Clause 6's refusal reaches the resolved doors unchanged, with and without a date."""
    thresholds = resolve_thresholds()
    empty_series = PriceSeries(
        meta=SP500_META,
        index=pd.DatetimeIndex([], name="date"),
        values=_empty_series(),
        basis="price",
        source_span=(dt.date(2020, 1, 1), dt.date(2020, 1, 1)),
    )

    with pytest.raises(ValueError, match="empty series"):
        read_pace(_empty_series(), thresholds=thresholds)
    with pytest.raises(ValueError, match="empty series"):
        read_pace(_empty_series(), thresholds=thresholds, as_of=AS_OF)
    with pytest.raises(ValueError, match="empty series"):
        read_urgency(empty_series, view=SeriesView(), thresholds=thresholds)
    with pytest.raises(ValueError, match="empty series"):
        read_urgency(empty_series, view=SeriesView(), thresholds=thresholds, as_of=AS_OF)


def test_a_prefix_reads_partially_or_fully_measurably_and_never_unmeasurably() -> None:
    """Both reachable measurability states, and the honest statement of the limit (clause 15).

    A 200-observation prefix cannot hold a 252-session volatility, so ``volatility_ratio`` is
    unknown, fires nothing, is named in the warning **dated at the prefix's own end**, and the score
    is normalised over the known weights (``2/6``). A 10-observation prefix also has no one-month
    slope, so two inputs are unknown and the score is over four.

    The sweep then states the limit rather than leaving a reader to infer it: no prefix of a
    non-empty series reads as unmeasurable, because ``drawdown`` and ``recovery`` are measurable
    from a single observation. ``band is None`` remains reachable through the seam only.
    """
    thresholds = resolve_thresholds()
    values = _exponential_series(GROWTH_10_PCT_PER_YEAR, 300)

    two_hundred = read_pace(
        values, thresholds=thresholds, as_of=pd.Timestamp(values.index[199]).date()
    )
    assert [rule_input.known for rule_input in two_hundred.inputs] == [True, True, False, True]
    assert [rule_input.fired for rule_input in two_hundred.inputs] == [False, True, False, False]
    assert two_hundred.score == pytest.approx(2 / 6)
    assert two_hundred.band == "slow"
    assert two_hundred.as_of == dt.date(2020, 10, 9)
    assert two_hundred.warnings == (
        f"pace input volatility_ratio is not measurable as of {two_hundred.as_of.isoformat()}",
    )

    ten = read_pace(values, thresholds=thresholds, as_of=pd.Timestamp(values.index[9]).date())
    assert [rule_input.known for rule_input in ten.inputs] == [True, False, False, True]
    assert [rule_input.fired for rule_input in ten.inputs] == [False, False, False, False]
    assert ten.score == 0.0
    assert ten.band == "very_slow"
    assert ten.warnings == (
        f"pace input slope is not measurable as of {ten.as_of.isoformat()}",
        f"pace input volatility_ratio is not measurable as of {ten.as_of.isoformat()}",
    )

    bands = {
        position: read_pace(
            values, thresholds=thresholds, as_of=pd.Timestamp(values.index[position]).date()
        ).band
        for position in range(len(values))
    }
    assert all(band is not None for band in bands.values())


def test_a_market_override_moves_one_market_and_a_global_one_moves_them_all() -> None:
    """Thresholds applied per market and globally, with the provenance M8 will print (clause 15).

    One name, three resolutions, one date. ``pace_drawdown = 0.30`` globally makes the 23.8 % dip
    read as *not* a drawdown for every market; the same name scoped to ``sp500`` at ``0.10`` moves
    only ``sp500``'s band and leaves another market on the global value. Plan §8.1 read literally:
    a market override changes that market's band, a global override changes every market's, and
    ``sources`` is what lets the report say whose edit produced the band.
    """
    thresholds = resolve_thresholds({"pace_drawdown": 0.30})
    sp500 = resolve_thresholds({"pace_drawdown": 0.30}, {"pace_drawdown": 0.10}, series_id="sp500")
    untouched = resolve_thresholds({"pace_drawdown": 0.30}, {}, series_id="gold")
    full = _dip_then_new_high_values()
    day = dt.date(2020, 4, 29)

    global_read = read_pace(full, thresholds=thresholds, as_of=day)
    market_read = read_pace(full, thresholds=sp500, as_of=day)
    other_read = read_pace(full, thresholds=untouched, as_of=day)

    assert global_read.inputs[0].threshold == 0.30
    assert global_read.inputs[0].fired is False
    assert global_read.score == pytest.approx(1 / 3)
    assert global_read.band == "slow"

    # The market value disagrees with the global one and wins, and its provenance says so.
    assert market_read.inputs[0].threshold == 0.10
    assert market_read.inputs[0].fired is True
    assert market_read.score == pytest.approx(2 / 3)
    assert market_read.band == "fast"
    assert market_read.thresholds.sources["pace_drawdown"] == "market"
    assert global_read.thresholds.sources["pace_drawdown"] == "global"

    # A market with no row of its own keeps the global value and therefore the global band.
    assert other_read == global_read
    assert untouched.sources["pace_drawdown"] == "global"

    # The echoed object is the one passed in, so the difference above is the override and not a
    # fresh resolution that happens to agree.
    assert market_read.thresholds is sp500


def test_a_resolved_read_echoes_the_thresholds_it_was_given() -> None:
    """``read.thresholds is thresholds`` through both doors, so a renderer can print the rule.

    These functions do not resolve, validate or read a threshold (clause 15, plan D4): the set
    arrives already resolved and is carried, not reconstructed.
    """
    thresholds = resolve_thresholds({"pace_drawdown": 0.15})

    pace_read = read_pace(
        _dip_then_new_high_values(), thresholds=thresholds, as_of=dt.date(2020, 4, 29)
    )
    urgency_read = read_urgency(
        _price_series(_crash_then_recovery_values()),
        view=SeriesView(),
        thresholds=thresholds,
        as_of=dt.date(2020, 1, 13),
    )

    assert pace_read.thresholds is thresholds
    assert urgency_read.thresholds is thresholds
    assert pace_read.inputs[0].threshold == 0.15


def test_a_view_window_does_not_bound_the_read() -> None:
    """``view.start``/``view.end`` govern what is displayed, not what is measured (clause 15).

    :func:`app.analysis.correlation.episodes_for` records that stance, and this is the resolved
    read living by it: a view whose ``end`` is years before ``as_of`` still reads to ``as_of``.
    """
    thresholds = resolve_thresholds()
    series = _price_series(_crash_then_recovery_values())
    windowed = SeriesView(start=dt.date(2020, 1, 1), end=dt.date(2020, 1, 5))
    last = pd.Timestamp(series.index[-1]).date()

    read = read_urgency(series, view=windowed, thresholds=thresholds, as_of=last)

    assert read.as_of == last
    assert read == sell_urgency(series, view=windowed, thresholds=thresholds)
