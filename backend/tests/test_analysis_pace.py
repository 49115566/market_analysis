"""Tests for the buy pace engine: the slope primitive, the four inputs and the score-to-band table.

Every expected number here is written out in this file — the docstring's table and the plan's §6.1
thresholds, restated — so a wrong weight, a swapped comparison or a drifted cut cannot make a test
agree with the implementation. Each section names the docstring clause of :mod:`app.analysis.pace`
it pins, so a regression says which decision it broke.

Five fixtures carry the weight of this milestone, and each exists because a plausible wrong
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

What this file deliberately does *not* test: the sell urgency engine, ``read_pace``/``read_urgency``
and the causal prefix slice (M4/M5 own them), the threshold vocabulary and its defaults (M1), and
any band-to-multiplier or trading arithmetic (M6). Nothing here needs a database, a fixture from
``conftest.py`` or a clock.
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
    Comparison,
    PaceBand,
    PaceRead,
    RuleInput,
    RuleInputName,
    buy_pace,
    pace_read_from_inputs,
    recent_slope,
)
from app.analysis.rules import ResolvedThresholds, RuleThresholdName, resolve_thresholds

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
