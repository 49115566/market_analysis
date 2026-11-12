"""Tests for the backtest arithmetic: the ledger, the MWR, contributions and the lump sum.

Every expected number here is written out in this file — the module docstring's clauses and the
plan's §6.4 table, restated — so a wrong multiplier, a mis-ordered ledger operation or a drifted
solver cannot make a test agree with the implementation. Each section names the docstring clause of
:mod:`app.analysis.backtest` it pins, so a regression says which decision it broke.

Eight fixtures carry the weight of the phase, and each exists because a plausible wrong
implementation passes without it:

* **The flat series** (366 daily observations, every one ``100.0``, from 2020-01-01) is the plan's
  own hand-checkable arithmetic, and the milestone's one correction to it. Measured against the
  landed M5 engine: month one reads ``very_slow`` and every later month reads ``slow`` with score
  ``1/3``, so the rule plan holds cash — ``$1 250`` of it — while still finishing at exactly
  ``$2 400``. Plan §6.4's ``cash_value == 0.0`` holds for the **baseline only**, and §3 of the
  milestone plan asks for the assertion to be split rather than dropped. The flat fixture also pins
  that a flat series can never read ``steady`` (the volatility ratio is ``0/0``, so the score is
  normalised over six rather than eight and ``slope`` fires at ``0.0 >= 0.0``).
* **The ``steady``-throughout window** (a 1 000-day exponential rise with a decaying 21-day
  oscillation, evaluated from 2016-08-01) is the only fixture on which the rule and the baseline
  must agree **exactly**, and its premise is asserted before the conclusion: all 14 decision reads
  are
  ``steady``. Without that assertion the equality could pass on a fixture the rule never touched.
* **The dip-then-recovery series** (``100 -> 110``, down to ``80``, back past ``110`` and on) is the
  fixture budget-matching is *earned* on: 11 of 17 decisions are non-``steady``, so
  ``total_contributed`` equality is not trivial. It also carries the no-look-ahead pair — its
  whole-series band is ``steady`` while its band at 2018-04-11 is ``slow``, so a test that later
  data changes nothing has teeth.
* **The one-decision series** (25 daily observations inside a single month) is the MWR anchor: with
  one contribution and a terminal value the answer *is* :func:`app.analysis.metrics.cagr` on that
  pair, which ties the new solver to a phase-3 function with its own hand-checked test.
* **The re-cut thresholds** (every pace cut squeezed into ``0.05..0.30`` on the flat series) make
  every month read ``very_fast``, which is the case where ``budget * multiplier`` exceeds the cash
  on hand — the ``min`` rule of docstring clause 5 — and where the plan must still never go short.
* **The rise-and-fall series** (``100 -> 110`` over 21 days, back to ``100`` over 20, flat after) is
  the lump-sum mode's hand-checkable fixture: ``$1 000`` at ``100.0`` is exactly 10 units, and the
  only month-first observation whose price is not ``100.0`` is the first sale decision's, at
  ``104.5`` — so ``sell_all`` there is ``$1 045`` and a 1 % fee makes it ``$1 024.2045``. Its bands
  are earned by overriding thresholds (:func:`_hold_thresholds`, :func:`_sell_all_thresholds`,
  :func:`_trim_only_thresholds`) and **asserted as a premise** first, because a fixture cannot reach
  ``sell_all`` at the top of a rise on the shipped thresholds.
* **The crash series** (a long calm rise to 115, then a steep fall) is the lump-sum mode's causality
  pair and its negative control: the whole series reads ``sell_all`` while the series cut at the top
  of the rise reads ``hold``, so appending the crash genuinely changes what a later decision could
  see. It also gives a *negative* money-weighted return for the MWR anchor, so a sign error cannot
  hide in a plausible positive number.
* **The weekday-only series** (calendar days with weekends dropped) is the entry-date fixture: an
  ``at`` of a Saturday invests at the following Monday, asserted on the position rather than only
  the value.

Nothing here needs a database, a ``conftest.py`` fixture or a clock: every series is hand-built, and
the last section proves the module references none of them.
"""

from __future__ import annotations

import ast
import datetime as dt
import inspect
import math
import sys
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.analysis.backtest import (
    BASELINE_MULTIPLIER,
    BASELINE_URGENCY,
    CONTRIBUTION_MULTIPLIERS,
    LUMP_SUM_SELL_FRACTIONS,
    MWR_ITERATIONS,
    WARNING_ASSUMPTIONS_TEMPLATE,
    WARNING_IN_SAMPLE,
    WARNING_ONE_WAY_TEMPLATE,
    WARNING_UNMEASURED_PACE_TEMPLATE,
    WARNING_UNMEASURED_URGENCY_TEMPLATE,
    WARNING_VIEW_WINDOW_TEMPLATE,
    BacktestAssumptions,
    BacktestResult,
    BacktestSummary,
    Ledger,
    decision_positions,
    money_weighted_return,
    run_contributions,
    run_lump_sum,
)
from app.analysis.metrics import DAYS_PER_YEAR, cagr
from app.analysis.pace import buy_pace, read_pace, read_urgency
from app.analysis.rules import ResolvedThresholds, resolve_thresholds
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesMeta, SeriesView

# The module's exported constants, restated by hand. Derived from nothing, so a changed constant
# fails here first: four exact binary fractions and the identity (docstring clause 4), and a bracket
# deep enough that 200 halvings is far past float64's resolution (clause 7).
EXPECTED_MULTIPLIERS = {
    "very_slow": 0.25,
    "slow": 0.5,
    "steady": 1.0,
    "fast": 1.5,
    "very_fast": 2.0,
}
EXPECTED_MWR_ITERATIONS = 200

# The flat fixture's pinned numbers (docstring clause 6), every one of them hand-checkable:
# 12 months of $200 is $2 400; the rule plan invests $50 in month 1 (very_slow, 0.25) and $100 in
# each of the eleven slow months, so it holds $1 250 in cash and 11.5 units at $100.
EXPECTED_FLAT_CONTRIBUTED = 2400.0
EXPECTED_FLAT_DECISIONS = 12
EXPECTED_FLAT_RULE_UNITS = 11.5
EXPECTED_FLAT_RULE_CASH = 1250.0
EXPECTED_FLAT_RULE_INVESTED = 1150.0
EXPECTED_FLAT_BASELINE_UNITS = 24.0
EXPECTED_FLAT_TIME_IN_MARKET = 0.4353955982542048

# The flat fixture with a 1 % fee on the traded amount: the same trades, so the same $1 250 in cash,
# but $11.50 of fees and 11.385 units — `$2 388.50` in total. Hand-computed as
# `2400 - 11.5` with `0.5 + 11 x 1.0 = 11.5` charged on `50 + 1100 = 1150` of notional.
EXPECTED_FLAT_FEE_TOTAL = 2388.5
EXPECTED_FLAT_FEE_FEES = 11.5
EXPECTED_FLAT_FEE_UNITS = 11.385

# The sell-fraction table, restated by hand from plan §6.4: four bands, three exact binary fractions
# and the identity on nothing sold (docstring clause 12).
EXPECTED_SELL_FRACTIONS = {
    "hold": 0.0,
    "trim_slowly": 0.25,
    "trim_faster": 0.5,
    "sell_all": 1.0,
}

# The lump-sum fixture's pinned numbers, hand-computed from the trades themselves. $1 000 enters at
# 100.0, so the plan holds exactly 10 units; the first sale decision (2020-02-01) is the only month
# whose price is not the flat 100.0 of the tail, and it is 104.5.
EXPECTED_LUMP_SUM_AMOUNT = 1000.0
EXPECTED_LUMP_SUM_UNITS = 10.0
EXPECTED_LUMP_SUM_SALE_PRICE = 104.5
# `sell_all` at that price: 10 units x 104.5, with nothing left invested.
EXPECTED_LUMP_SUM_SOLD_ALL = 1045.0
# `sell_all` with a 1 % fee: the buy receives 9.9 units and the sale returns 9.9 x 104.5 x 0.99.
EXPECTED_LUMP_SUM_SOLD_ALL_FEE = 1024.2045
# Eleven 25 % trims leave `0.75 ** 11` of the holding — a residue that never reaches zero
# (clause 12).
EXPECTED_LUMP_SUM_RESIDUE_UNITS = 0.75**11 * 10.0
EXPECTED_LUMP_SUM_MONTHS = 12

META = SeriesMeta(
    id="probe",
    name="Probe market",
    asset_class="equity",
    measure="price",
    currency="USD",
)


# --- fixtures ---------------------------------------------------------------------------------


def _series_of(values: Sequence[float], *, start: dt.date) -> PriceSeries:
    """Build a ``PriceSeries`` over consecutive calendar days from ``start``, with no store.

    Constructed rather than built so these tests stay offline and independent of ``build_series``'s
    windowing and duplicate rules: the invariants ``PriceSeries`` documents (a sorted, unique index;
    ``float64`` values in one order) are written here by hand, exactly as ``test_analysis_pace.py``
    does for the same reason.
    """
    index = pd.DatetimeIndex(
        [start + dt.timedelta(days=offset) for offset in range(len(values))], name="date"
    )
    return PriceSeries(
        meta=META,
        index=index,
        values=pd.Series([float(value) for value in values], index=index, dtype="float64"),
        basis="price",
        source_span=(index[0].date(), index[-1].date()),
    )


def _flat_series(observations: int = 366, *, start: dt.date = dt.date(2020, 1, 1)) -> PriceSeries:
    """Return the plan's own fixture: a completely flat series at ``100.0`` (clause 6)."""
    return _series_of([100.0] * observations, start=start)


def _rise_series(observations: int = 1000, *, start: dt.date = dt.date(2015, 1, 1)) -> PriceSeries:
    """Return a rising series whose later months read ``steady`` at every decision (clause 4).

    An exact ``8 %``-a-year exponential with a 1 % oscillation whose amplitude decays over ~400
    days: the oscillation is what makes ``slope`` and ``volatility_ratio`` *measurable* (a perfectly
    smooth
    rise has zero year-long volatility, so its ratio is ``0/0`` and unmeasurable, exactly as on the
    flat series), and the decay is what stops it flipping the one-month slope negative once the
    year-long window is full. The premise that every decision reads ``steady`` is asserted in the
    test that uses it, not assumed here.
    """
    offsets = np.arange(observations, dtype="float64")
    growth = math.log(1.08) / DAYS_PER_YEAR
    amplitude = 0.01 * np.exp(-offsets / 400.0)
    values = (
        100.0
        * np.exp(growth * offsets)
        * (1.0 + amplitude * np.sin(2.0 * math.pi * offsets / 21.0))
    )
    return _series_of(values.tolist(), start=start)


def _dip_series() -> PriceSeries:
    """Return the dip fixture: a rise, a deep fall, then a sharp recovery past the earlier high.

    The one fixture where the rule genuinely differs from the baseline on most months (11 of 17),
    and the one whose whole-series read differs from an early prefix read — so both the
    budget-matching equality and the no-look-ahead assertion are earned rather than vacuous.
    """
    values = (
        [100.0 + 0.05 * i for i in range(200)]
        + [110.0 - 0.4 * i for i in range(1, 76)]
        + [80.0 + 0.5 * i for i in range(1, 121)]
        + [140.0 + 0.02 * i for i in range(1, 120)]
    )
    return _series_of(values, start=dt.date(2018, 1, 1))


def _one_month_series() -> PriceSeries:
    """Return 25 daily observations inside one calendar month: exactly one decision (clause 7)."""
    growth = math.log(1.25) / 200.0
    values = [100.0 * math.exp(growth * offset) for offset in range(25)]
    return _series_of(values, start=dt.date(2021, 3, 1))


def _rise_fall_values(observations: int = 366) -> list[float]:
    """Return ``100 -> 110`` over 21 days, back to ``100`` over 20, then flat for the rest.

    The lump-sum mode's hand-checkable fixture: ``$1 000`` at ``100.0`` is exactly 10 units, and the
    only month-first observation whose price is not ``100.0`` is the first sale decision's, at
    ``104.5``. The long flat tail is deliberate — it means every later sale decision trades at
    ``100.0``, so a hand-computed answer stays checkable after the interesting month.
    """
    rise = [100.0 + 0.5 * offset for offset in range(21)]
    fall = [110.0 - 0.5 * offset for offset in range(1, 21)]
    return rise + fall + [100.0] * (observations - len(rise) - len(fall))


def _rise_fall_series(observations: int = 366) -> PriceSeries:
    """Return :func:`_rise_fall_values` as a series from 2020-01-01 (clause 12's fixture)."""
    return _series_of(_rise_fall_values(observations), start=dt.date(2020, 1, 1))


def _crash_values(observations: int = 360) -> list[float]:
    """Return a long calm rise to 115 and then a steep, sustained fall.

    The fixture the no-look-ahead assertion needs a *negative control* for: its whole-series urgency
    read is ``sell_all`` while its read at the top of the rise is ``hold``, so truncating the series
    before the crash genuinely changes what a later decision would have seen. On
    :func:`_rise_fall_series` the whole and prefix reads agree, which would make the causality test
    vacuous there (the paired discipline ``test_analysis_pace.py`` states).
    """
    rise = [100.0 + 0.05 * offset for offset in range(300)]
    fall = [115.0 - 1.2 * offset for offset in range(1, observations - len(rise) + 1)]
    return rise + fall


def _crash_series(observations: int = 360) -> PriceSeries:
    """Return :func:`_crash_values` as a series from 2020-01-01."""
    return _series_of(_crash_values(observations), start=dt.date(2020, 1, 1))


def _weekday_series() -> PriceSeries:
    """Return a weekday-only series, so an ``at`` can fall between two observations (clause 14)."""
    start = dt.date(2020, 1, 1)
    days = [start + dt.timedelta(days=offset) for offset in range(60)]
    index = pd.DatetimeIndex([day for day in days if day.weekday() < 5], name="date")
    return PriceSeries(
        meta=META,
        index=index,
        values=pd.Series(
            [100.0 + 0.01 * offset for offset in range(len(index))], index=index, dtype="float64"
        ),
        basis="price",
        source_span=(index[0].date(), index[-1].date()),
    )


def _run(
    series: PriceSeries,
    *,
    assumptions: BacktestAssumptions | None = None,
    thresholds: ResolvedThresholds | None = None,
    view: SeriesView | None = None,
    start: dt.date | None = None,
) -> BacktestResult:
    """Run the contributions mode with the defaults these tests state in one place."""
    return run_contributions(
        series,
        view=SeriesView() if view is None else view,
        thresholds=resolve_thresholds() if thresholds is None else thresholds,
        assumptions=BacktestAssumptions() if assumptions is None else assumptions,
        start=start,
    )


def _run_lump_sum(
    series: PriceSeries,
    *,
    at: dt.date = dt.date(2020, 1, 1),
    assumptions: BacktestAssumptions | None = None,
    thresholds: ResolvedThresholds | None = None,
    view: SeriesView | None = None,
) -> BacktestResult:
    """Run the lump-sum mode with the defaults these tests state in one place."""
    return run_lump_sum(
        series,
        view=SeriesView() if view is None else view,
        thresholds=resolve_thresholds() if thresholds is None else thresholds,
        assumptions=BacktestAssumptions(lump_sum_amount=EXPECTED_LUMP_SUM_AMOUNT)
        if assumptions is None
        else assumptions,
        at=at,
    )


def _hold_thresholds() -> ResolvedThresholds:
    """Return thresholds under which every urgency input is unreachable, so every band is ``hold``.

    The mirror of :func:`_aggressive_thresholds`, and the honest way to earn ``hold``: rather than
    hunting a fixture whose scores happen to be zero, all three inputs are moved out of reach —
    ``urgency_trend_stretch=0.9`` and ``urgency_crash=10.0`` are legal ``fraction``/``crash`` values
    that no market reaches, and ``urgency_slope=-10.0`` is a *negative* ``signed`` threshold, so
    even a steep fall is above it and the ``at_most`` comparison never fires.
    """
    return resolve_thresholds(
        {"urgency_trend_stretch": 0.9, "urgency_slope": -10.0, "urgency_crash": 10.0}
    )


def _sell_all_thresholds() -> ResolvedThresholds:
    """Return thresholds that make every sale decision ``sell_all``, asserted as a premise.

    ``urgency_slope=10.0`` fires on any non-astronomical slope (weight 2) and
    ``urgency_crash=0.001`` fires on any dip at all (weight 4), so the score is ``6/8 = 0.75``,
    which is exactly ``urgency_cut_3``: the top band. A fixture cannot *reach* ``sell_all`` at the
    top of a rise with the shipped thresholds — at a peak the slope is positive and no episode is
    open, so only ``trend_stretch`` can fire, and that is ``trim_slowly`` at best — so overriding
    the thresholds is the honest way to pin the band rather than building a fixture that merely
    looks like the prose.
    """
    return resolve_thresholds({"urgency_slope": 10.0, "urgency_crash": 0.001})


def _trim_only_thresholds() -> ResolvedThresholds:
    """Return thresholds that make every sale decision ``trim_slowly`` and nothing else.

    ``urgency_slope=10.0`` alone fires (weight 2 of 8 = ``0.25``), which is exactly
    ``urgency_cut_1``. Used to pin the residue a repeated fractional trim leaves behind.
    """
    return resolve_thresholds(
        {"urgency_trend_stretch": 0.9, "urgency_slope": 10.0, "urgency_crash": 10.0}
    )


def _aggressive_thresholds() -> ResolvedThresholds:
    """Return thresholds whose cuts sit below every reachable score, so each month is ``very_fast``.

    The five cuts must strictly increase (``rules`` refuses anything else) and a readable ``slow``
    scores ``1/3``, so ``0.05 .. 0.30`` puts every month in the top band: the case where the
    multiplier wants twice the month's budget and only accumulated cash can pay for it.
    """
    return resolve_thresholds(
        {"pace_cut_1": 0.05, "pace_cut_2": 0.10, "pace_cut_3": 0.20, "pace_cut_4": 0.30}
    )


# --- the multiplier table and the baseline (docstring clauses 1 and 4) ------------------------


def test_the_band_to_multiplier_table_is_the_plans_five_exact_fractions() -> None:
    """The table is plan §6.4's, and every entry is exact in binary (clause 4, plan §2.2).

    The exactness is the point: a month's budget times its multiplier is a value, not an
    approximation, which is what makes the hand-checked ``$2 400`` a bit-exact assertion. Written
    as its own test because ``1 + something`` would pass a naive equality and fail this.
    """
    assert CONTRIBUTION_MULTIPLIERS == EXPECTED_MULTIPLIERS
    for band, multiplier in CONTRIBUTION_MULTIPLIERS.items():
        assert 200.0 * multiplier == 200.0 * EXPECTED_MULTIPLIERS[band], band
    assert CONTRIBUTION_MULTIPLIERS["very_slow"] == 0.25
    assert CONTRIBUTION_MULTIPLIERS["very_fast"] == 2.0
    assert 200.0 * CONTRIBUTION_MULTIPLIERS["very_slow"] == 50.0
    assert 200.0 * CONTRIBUTION_MULTIPLIERS["very_fast"] == 400.0


def test_the_baseline_multiplier_is_the_identity() -> None:
    """The fixed-pace baseline is the same table with ``1.0``, not a second loop (clause 1)."""
    assert BASELINE_MULTIPLIER == 1.0
    assert CONTRIBUTION_MULTIPLIERS["steady"] == BASELINE_MULTIPLIER


# --- BacktestAssumptions and its refusals (docstring clause 10, plan D12) ---------------------


def test_the_default_assumptions_model_no_cost_and_no_tax() -> None:
    """The defaults are the honest ones: nothing charged, and no tax claimed (clause 10)."""
    assumptions = BacktestAssumptions()

    assert assumptions.monthly_amount == 200.0
    assert assumptions.lump_sum_amount == 10_000.0
    assert assumptions.fee_rate == 0.0
    assert assumptions.slippage_rate == 0.0
    assert assumptions.tax_rate == 0.0
    assert assumptions.cash_return == 0.0
    assert assumptions.fill == "daily_close"


def test_a_non_zero_tax_rate_is_refused_and_the_message_names_the_non_goal() -> None:
    """Plan D12: no tax is modelled, so a positive rate is refused where it is asked for."""
    with pytest.raises(ValueError, match="tax") as refused:
        BacktestAssumptions(tax_rate=0.01)

    assert "tax-lot accounting" in str(refused.value)
    assert "0.0" in str(refused.value)


@pytest.mark.parametrize(
    ("kwargs", "named"),
    [
        ({"fee_rate": -0.01}, "fee_rate"),
        ({"slippage_rate": -0.5}, "slippage_rate"),
        ({"cash_return": -0.01}, "cash_return"),
        ({"monthly_amount": 0.0}, "monthly_amount"),
        ({"monthly_amount": -200.0}, "monthly_amount"),
        ({"lump_sum_amount": 0.0}, "lump_sum_amount"),
        ({"fee_rate": math.inf}, "fee_rate"),
        ({"slippage_rate": math.nan}, "slippage_rate"),
        ({"monthly_amount": math.nan}, "monthly_amount"),
        ({"cash_return": math.inf}, "cash_return"),
    ],
)
def test_an_impossible_assumption_is_refused_naming_itself(
    kwargs: dict[str, Any], named: str
) -> None:
    """Every field carries one bound and one message naming it (clause 10).

    The ``bool`` case is separate: Python treats it as an ``int``, so ``True`` as a monthly amount
    would otherwise fund a plan with one currency unit.
    """
    with pytest.raises(ValueError, match=named):
        BacktestAssumptions(**kwargs)


def test_a_bool_is_refused_as_an_amount_even_though_python_calls_it_an_int() -> None:
    """``True`` is not ``$1``: a JSON ``true`` must not silently fund a backtest (clause 10)."""
    with pytest.raises(ValueError, match="bool"):
        BacktestAssumptions(monthly_amount=True)


# --- the shared ledger (docstring clause 2) ---------------------------------------------------


def test_the_trade_cost_is_the_two_rates_added_in_one_place() -> None:
    """``fee_rate + slippage_rate``, read off the ledger rather than restated per call site."""
    ledger = Ledger(fee_rate=0.01, slippage_rate=0.01)

    assert ledger.trade_cost == 0.02
    assert Ledger().trade_cost == 0.0


def test_a_buy_deducts_the_cost_from_the_traded_amount() -> None:
    """``$100`` at ``10.0`` with a ``2 %`` round-trip cost buys exactly ``9.8`` units (clause 2).

    The cost comes out of the cash spent rather than out of somewhere outside the plan, which is
    what makes one subtraction explain a trade.
    """
    opened = (
        Ledger(fee_rate=0.01, slippage_rate=0.01)
        .deposit(amount=100.0)
        .buy(price=10.0, amount=100.0)
    )

    assert opened.units == 9.8
    assert opened.cash == 0.0


def test_a_round_trip_at_one_price_loses_exactly_the_two_costs() -> None:
    """Buy then sell at the same price: ``$100 -> $96.04``, so the two costs and nothing else."""
    opened = (
        Ledger(fee_rate=0.01, slippage_rate=0.01)
        .deposit(amount=100.0)
        .buy(price=10.0, amount=100.0)
    )
    closed = opened.sell(price=10.0, units=opened.units)

    assert closed.units == 0.0
    assert closed.cash == pytest.approx(96.04, abs=1e-12)
    assert closed.value(price=10.0) == pytest.approx(96.04, abs=1e-12)


def test_a_flat_buy_and_sell_leaves_the_value_alone_when_nothing_is_charged() -> None:
    """With no rates the same round trip is the identity, so the costs above are the whole story."""
    opened = Ledger().deposit(amount=100.0).buy(price=10.0, amount=100.0)

    assert opened.units == 10.0
    assert opened.value(price=10.0) == 100.0


def test_value_is_units_at_market_plus_cash_and_invested_is_units_alone() -> None:
    """The two readings a summary and a curve both need, kept apart (clause 2)."""
    ledger = Ledger(units=2.0, cash=50.0)

    assert ledger.invested(price=10.0) == 20.0
    assert ledger.value(price=10.0) == 70.0


def test_cash_accrues_at_the_annual_rate_and_zero_is_an_exact_no_op() -> None:
    """``100`` at ``10 %`` for a year is ``$109.99`` under the 365.25-day year, exactly no-op at 0.

    The ``0 %`` and ``0``-day cases are assertions rather than assumptions because an accrual that
    "rounds to nothing" would still move every downstream number.
    """
    growing = Ledger(cash=100.0, cash_return=0.10)

    assert growing.accrue(days=365).cash == pytest.approx(100.0 * 1.10 ** (365 / DAYS_PER_YEAR))
    assert growing.accrue(days=365).cash == pytest.approx(109.9928242451653, abs=1e-12)
    assert growing.accrue(days=0).cash == 100.0
    assert Ledger(cash=100.0, cash_return=0.0).accrue(days=365).cash == 100.0


def test_a_ledger_refuses_to_spend_more_than_its_cash_and_to_sell_more_than_its_units() -> None:
    """No going short: the budget rule's ``min`` is what keeps these unreachable (clause 5)."""
    with pytest.raises(ValueError, match="cash on hand") as overspent:
        Ledger(cash=50.0).buy(price=10.0, amount=60.0)
    assert "50.0" in str(overspent.value)

    with pytest.raises(ValueError, match="holding only"):
        Ledger(units=1.0).sell(price=10.0, units=2.0)


@pytest.mark.parametrize("price", [0.0, -1.0, math.nan, math.inf])
def test_a_ledger_refuses_a_price_that_is_not_finite_and_positive(price: float) -> None:
    """A price is a divisor in every trade, so an unusable one is refused at the ledger."""
    with pytest.raises(ValueError, match="price"):
        Ledger(cash=100.0).buy(price=price, amount=10.0)


def test_a_negative_deposit_and_a_negative_accrual_are_refused() -> None:
    """Money does not arrive negative and time does not run backwards (clause 2)."""
    with pytest.raises(ValueError, match="negative amount"):
        Ledger().deposit(amount=-1.0)
    with pytest.raises(ValueError, match="negative number of days"):
        Ledger(cash=10.0).accrue(days=-1)


# --- the decision calendar (docstring clause 3) -----------------------------------------------


def test_the_decision_calendar_is_the_first_observation_of_each_month() -> None:
    """Twelve months of the flat fixture, at the positions the data's own months begin (clause 3).

    Positions rather than dates, so the caller trades at the bar the calendar chose.
    """
    flat = _flat_series()

    assert decision_positions(flat.index) == (0, 31, 60, 91, 121, 152, 182, 213, 244, 274, 305, 335)
    assert len(decision_positions(flat.index)) == EXPECTED_FLAT_DECISIONS
    assert [pd.Timestamp(flat.index[p]).day for p in decision_positions(flat.index)] == [1] * 12


def test_a_mid_month_start_skips_that_whole_month() -> None:
    """``start`` filters months, not observations, so every month's budget is identical."""
    rise = _rise_series()
    positions = decision_positions(rise.index, start=dt.date(2016, 8, 15))

    assert pd.Timestamp(rise.index[positions[0]]).date() == dt.date(2016, 9, 1)
    assert all(pd.Timestamp(rise.index[position]).day == 1 for position in positions)


def test_a_start_before_the_series_is_the_series_own_first_month() -> None:
    """A start earlier than the data cannot invent a decision, so it changes nothing (clause 3).

    This is why the pace read can never be asked for a date before the series: the calendar only
    ever yields observation dates. The refusal plan §4's risk 4 anticipated through ``read_pace`` is
    therefore unreachable from here by construction — and the case that *is* refused is the next
    test.
    """
    rise = _rise_series()

    assert decision_positions(rise.index, start=dt.date(1990, 1, 1)) == decision_positions(
        rise.index
    )


def test_a_start_that_leaves_no_month_is_refused_rather_than_returning_an_empty_plan() -> None:
    """A plan with nothing to contribute in is a caller error, and the message names the date."""
    rise = _rise_series()

    with pytest.raises(ValueError, match="leaves no month to contribute in") as refused:
        _run(rise, start=dt.date(2017, 9, 2))
    assert "2017-09-26" in str(refused.value)


# --- money_weighted_return (docstring clause 7) -----------------------------------------------


def test_the_mwr_of_a_single_flow_equals_cagr_on_the_same_pair() -> None:
    """Plan §2.6's anchor: one contribution and one terminal value *is* a CAGR (clause 7).

    ``(1.1) ** (365.25/365) - 1`` is an independently computable number, and it is what
    :func:`app.analysis.metrics.cagr` has its own hand-checked test for, so the two cannot drift
    apart silently.
    """
    start, end = dt.date(2020, 1, 1), dt.date(2020, 12, 31)
    flows = [(start, -100.0), (end, 110.0)]
    pair = pd.Series([100.0, 110.0], index=pd.DatetimeIndex([start.isoformat(), end.isoformat()]))

    measured = money_weighted_return(flows)
    expected = cagr(pair)

    assert measured is not None
    assert expected is not None
    assert expected == pytest.approx(1.1 ** (DAYS_PER_YEAR / 365) - 1.0, abs=1e-12)
    assert measured == pytest.approx(expected, abs=1e-12)


def test_the_mwr_of_a_flat_outcome_is_zero_to_float_noise() -> None:
    """``-100`` and ``+100`` a year apart is a zero return, and the bisection says so (clause 7).

    Asserted with a tolerance rather than ``== 0.0``: the solver stops when its bracket is smaller
    than a float, so a flat outcome lands within ~``1e-17`` of zero rather than on it.
    """
    measured = money_weighted_return([(dt.date(2020, 1, 1), -100.0), (dt.date(2021, 1, 1), 100.0)])

    assert measured is not None
    assert measured == pytest.approx(0.0, abs=1e-12)
    assert abs(measured) < 1e-15


def test_the_mwr_of_one_flow_with_no_terminal_value_is_none() -> None:
    """A single flow is a sum with no rate in it (clause 7)."""
    assert money_weighted_return([(dt.date(2020, 1, 1), -100.0)]) is None
    assert money_weighted_return([]) is None


def test_flows_with_no_sign_change_have_no_rate_to_report() -> None:
    """All contributions, or every flow on one date, leaves the NPV curve without a root (clause 7).

    ``None`` rather than a plausible number: a widened search would report a rate the flows do not
    describe.
    """
    assert (
        money_weighted_return([(dt.date(2020, 1, 1), -100.0), (dt.date(2020, 6, 1), -50.0)]) is None
    )
    assert (
        money_weighted_return([(dt.date(2020, 1, 1), -100.0), (dt.date(2020, 1, 1), 100.0)]) is None
    )


def test_the_default_iteration_count_is_the_pinned_two_hundred() -> None:
    """A fixed iteration count is what makes the solver deterministic (clause 7)."""
    assert MWR_ITERATIONS == EXPECTED_MWR_ITERATIONS


def test_a_refused_iteration_count_is_a_caller_error() -> None:
    """Zero bisections cannot produce a rate, and a silent answer would be worse than a refusal."""
    with pytest.raises(ValueError, match="iterations"):
        money_weighted_return(
            [(dt.date(2020, 1, 1), -100.0), (dt.date(2021, 1, 1), 100.0)], iterations=0
        )


def test_a_non_finite_cash_flow_is_refused() -> None:
    """A ``NaN`` amount would make every comparison in the bisection false and return a number."""
    with pytest.raises(ValueError, match="not a finite number"):
        money_weighted_return([(dt.date(2020, 1, 1), -100.0), (dt.date(2021, 1, 1), math.nan)])


def test_a_century_long_flow_set_resolves_instead_of_overflowing() -> None:
    """A span past float64's discount range is answered, not raised on (docstring clause 7).

    The committed ``sp500`` runs 98.9 years, and the direct form of the sum cannot represent
    ``(1 + MWR_MIN_RATE)**78`` — it underflows to ``0.0`` at 79 years, the reciprocal is ``inf``
    and ``fsum`` raises ``OverflowError: intermediate overflow in fsum``. That made the full-history
    contributions run — the run M8's acceptance test hand-checks — impossible to complete. The
    log-space path is what answers it, and this is the regression test for it.
    """
    start, end = dt.date(1927, 12, 30), dt.date(2026, 11, 10)
    flows = [(start, -100.0), (end, 100_000.0)]
    pair = pd.Series(
        [100.0, 100_000.0], index=pd.DatetimeIndex([start.isoformat(), end.isoformat()])
    )

    measured = money_weighted_return(flows)
    expected = cagr(pair)

    assert measured is not None
    assert expected is not None
    # The same anchor as the one-year case, at a span the old form could not evaluate: one
    # contribution and one terminal value still *is* a CAGR.
    assert measured == pytest.approx(expected, abs=1e-12)


def test_a_flow_set_of_monthly_contributions_over_a_century_has_a_rate() -> None:
    """Ninety-nine years of monthly money, which is what the acceptance run actually faces.

    The shape matters as well as the span: many flows at many dates means the bisection visits
    rates where one term underflows while the others do not, which is the case a single-far-flow
    test would not reach. The answer is asserted as a number in a plausible range rather than
    against a hand value — the point here is that it resolves at all, and the ``cagr`` anchor above
    is what pins its accuracy.
    """
    start, end = dt.date(1927, 12, 30), dt.date(2026, 11, 10)
    flows = [
        (dt.date(start.year + year, month, 2), -200.0)
        for year in range(0, 98)
        for month in (1, 4, 7, 10)
    ]
    flows.append((end, 5_000_000.0))

    measured = money_weighted_return(flows)

    assert measured is not None
    assert -0.9999 < measured < 10.0


def test_a_zero_amount_flow_is_dropped_rather_than_logged() -> None:
    """A lump-sum sale decision carries ``amount=0.0``, and ``log(0)`` is a domain error.

    The log-space path is reached on a long span and *not* on a short one, so this asserts both:
    a zero flow is inert on the exact direct path and skipped on the log-space path instead of
    raising ``math domain error``. The two readings must agree, which is the assertion.
    """
    short = money_weighted_return(
        [(dt.date(2020, 1, 1), -100.0), (dt.date(2020, 6, 1), 0.0), (dt.date(2021, 1, 1), 110.0)]
    )
    long = money_weighted_return(
        [
            (dt.date(1927, 12, 30), -100.0),
            (dt.date(1960, 6, 1), 0.0),
            (dt.date(2026, 11, 10), 900.0),
        ]
    )

    assert short is not None
    assert long is not None
    assert short == pytest.approx(
        money_weighted_return([(dt.date(2020, 1, 1), -100.0), (dt.date(2021, 1, 1), 110.0)]),
        abs=1e-15,
    )


# --- the flat fixture: the plan's hand-checkable arithmetic (docstring clause 6) --------------


def test_a_flat_series_reads_very_slow_then_slow_and_never_steady() -> None:
    """The measured premise every number below rests on, asserted before it (docstring clause 6).

    Month one has a one-observation prefix: no slope and no volatility, so both inputs are unknown
    and the two that remain fire nothing — ``very_slow``, score ``0.0``. Every later month has
    ``slope`` measurable and exactly ``0.0``, which fires at ``pace_slope = 0.0``, while
    ``volatility_ratio`` stays unmeasurable because a flat series' year-long volatility is exactly
    ``0.0`` and the ratio would be ``0/0`` (``pace`` clause 2). The score is therefore ``2/6``,
    normalised over the six *known* weights rather than eight, and ``1/3`` sits above
    ``pace_cut_1 = 0.125`` and below ``pace_cut_2 = 0.375``: ``slow``.

    The consequence is the milestone's one correction to the approved plan: a flat series never
    reads ``steady``, so the rule plan cannot be fully invested, and it is the *cash* that makes
    both plans finish at ``$2 400``.
    """
    flat = _flat_series()
    thresholds = resolve_thresholds()
    positions = decision_positions(flat.index)

    first = read_pace(
        flat.values, thresholds=thresholds, as_of=pd.Timestamp(flat.index[positions[0]]).date()
    )
    assert first.band == "very_slow"
    assert first.score == 0.0
    assert [rule_input.known for rule_input in first.inputs] == [True, False, False, True]

    later = [
        read_pace(
            flat.values, thresholds=thresholds, as_of=pd.Timestamp(flat.index[position]).date()
        )
        for position in positions[1:]
    ]
    assert [read.band for read in later] == ["slow"] * (EXPECTED_FLAT_DECISIONS - 1)
    assert all(read.score == pytest.approx(1 / 3, abs=1e-12) for read in later)
    assert all(not read.inputs[2].known for read in later)
    assert all(read.inputs[1].fired for read in later)
    assert all(read.inputs[1].value == 0.0 for read in later)
    assert "steady" not in {read.band for read in later}


def test_twelve_contributions_into_a_flat_series_end_at_exactly_2400_in_both_plans() -> None:
    """The plan's headline arithmetic, and the one assertion it splits in two (clause 6).

    ``12 x $200 = $2 400``, and on a flat series every trade is at ``100.0``, so both plans' final
    value is exactly the total contributed — no rounding, no tolerance. ``max_drawdown`` is ``0.0``
    in both because a contribution curve on a flat price only ever rises.

    Plan §6.4 asserts ``cash_value == 0.0`` here. That is true of the **baseline** and false of the
    rule plan, which holds ``$1 250`` because its ``slow`` months invest half their budget
    (plan D10, budget-matching). The assertion is split rather than dropped: the baseline's zero is
    asserted,
    and the rule plan's cash is asserted as budget-matching working, which is the mechanism the
    ``$2 400`` rests on.
    """
    result = _run(_flat_series())
    summary = result.summary

    assert len(result.rule_curve) == len(_flat_series().index)
    assert result.mode == "contributions"
    assert result.series_id == "probe"
    assert result.in_sample is True

    assert summary.total_contributed == EXPECTED_FLAT_CONTRIBUTED
    assert summary.baseline_total_contributed == EXPECTED_FLAT_CONTRIBUTED
    assert summary.final_value == EXPECTED_FLAT_CONTRIBUTED
    assert summary.baseline_final_value == EXPECTED_FLAT_CONTRIBUTED
    assert summary.final_value == 2400.0
    assert summary.baseline_final_value == 2400.0

    assert summary.max_drawdown == 0.0
    assert summary.baseline_max_drawdown == 0.0

    # The rule plan: half the budget in eleven months, a quarter in the first.
    assert summary.cash_value == EXPECTED_FLAT_RULE_CASH
    assert summary.invested_value == EXPECTED_FLAT_RULE_INVESTED
    assert summary.invested_value / 100.0 == EXPECTED_FLAT_RULE_UNITS
    assert summary.cash_value + summary.invested_value == summary.final_value

    # The baseline: fully invested, which is where the plan's `cash_value == 0.0` really holds.
    assert summary.baseline_time_in_market == 1.0
    assert summary.baseline_final_value / 100.0 == EXPECTED_FLAT_BASELINE_UNITS


def test_the_flat_fixture_pins_the_exposure_and_the_move_count() -> None:
    """``time_in_market`` is a value-weighted exposure, and every decision is a move (clauses 8, 9).

    ``0.435...`` is the mean of ``invested / total`` over the portfolio's life: the rule holds cash
    in every month, so its exposure is necessarily below the baseline's ``1.0`` — which is what
    makes it a check on the rule rather than a restatement of the calendar. Twelve decisions, twelve
    non-``steady`` multipliers, so ``rule_moves == 12``.
    """
    summary = _run(_flat_series()).summary

    assert summary.time_in_market == pytest.approx(EXPECTED_FLAT_TIME_IN_MARKET, abs=1e-12)
    assert summary.baseline_time_in_market == 1.0
    assert summary.rule_moves == EXPECTED_FLAT_DECISIONS


def test_the_flat_fixtures_money_weighted_return_is_zero() -> None:
    """Money in equals money out, so the rate is zero to about ``1e-16`` — not ``0.0`` (clause 7).

    Measured ``3.4e-17``. The tolerance is stated rather than the exact value because the solver's
    answer is a bracket midpoint: asserting ``== 0.0`` would be asserting float luck.
    """
    summary = _run(_flat_series()).summary

    rule_rate = summary.money_weighted_return
    baseline_rate = summary.baseline_money_weighted_return

    assert rule_rate is not None
    assert baseline_rate is not None
    assert rule_rate == pytest.approx(0.0, abs=1e-12)
    assert baseline_rate == pytest.approx(0.0, abs=1e-12)
    assert abs(rule_rate) < 1e-15
    assert abs(baseline_rate) < 1e-15


def test_a_fee_reduces_the_flat_final_value_by_hand_computed_fees() -> None:
    """A ``1 %`` fee on the traded notional: ``$2 400 - $11.50 = $2 388.50`` (clause 2).

    Hand-computed from the trades themselves: month one trades ``$50`` and each of eleven slow
    months trades ``$100``, so ``$1 150`` of notional is traded and ``$11.50`` is charged; the units
    received are ``0.5 * 0.99 + 11 * 1.0 * 0.99 = 11.385``. The cash is untouched — the fee comes
    out of the traded amount, not out of the budget — which is why the fee's total cost is exactly
    its own figure and not a function of the price path.
    """
    result = _run(_flat_series(), assumptions=BacktestAssumptions(fee_rate=0.01))
    summary = result.summary

    assert summary.total_contributed == EXPECTED_FLAT_CONTRIBUTED
    assert summary.cash_value == EXPECTED_FLAT_RULE_CASH
    assert summary.final_value == pytest.approx(EXPECTED_FLAT_FEE_TOTAL, abs=1e-9)
    assert summary.final_value == pytest.approx(2400.0 - EXPECTED_FLAT_FEE_FEES, abs=1e-9)
    assert summary.invested_value / 100.0 == pytest.approx(EXPECTED_FLAT_FEE_UNITS, abs=1e-12)
    assert summary.final_value < EXPECTED_FLAT_CONTRIBUTED


def test_the_baseline_pays_the_same_fee_proportionally() -> None:
    """The baseline trades the full ``$2 400``, so its fee is ``$24`` and its value ``$2 376``.

    Two plans, one ledger: the cost per traded dollar is identical, which is the whole point of
    charging it in :class:`Ledger` rather than in each mode.
    """
    summary = _run(_flat_series(), assumptions=BacktestAssumptions(fee_rate=0.01)).summary

    assert summary.baseline_final_value == pytest.approx(2400.0 * 0.99, abs=1e-9)
    assert summary.baseline_final_value == pytest.approx(2376.0, abs=1e-9)


def test_a_very_fast_month_never_spends_more_than_the_cash_on_hand() -> None:
    """The ``min`` rule: a ``2.0`` multiplier wants two months of budget, and gets what is on hand.

    With every cut squeezed below ``1/3`` every month after the first reads ``very_fast`` and wants
    ``$400``, and the plan can only pay for that out of cash it did not deploy earlier — so the
    spend is capped at the cash on hand, never borrowed. The covered plan is hand-computable from
    probe's own reads: month one is ``very_slow`` and spends ``$50``, month two wants ``$400`` with
    ``$350`` behind it and spends all of it, and the remaining ten months each spend their ``$200``:

    ``50 + 350 + 10 x 200 = $2 400`` traded, ``$0`` left in cash, ``24`` units at ``$100``.

    The premise is asserted through the ledger first, because without it the ``min`` would be
    unreachable and the test would say nothing: a plan that spent ``$400`` in month two would hold
    ``24.5`` units, so the ``24.0`` below discriminates between the capped rule and a borrowing one.
    """
    premise = Ledger().deposit(amount=200.0).buy(price=100.0, amount=50.0).deposit(amount=200.0)
    assert premise.cash == 350.0
    assert premise.cash < 200.0 * CONTRIBUTION_MULTIPLIERS["very_fast"]
    with pytest.raises(ValueError, match="cash on hand"):
        premise.buy(price=100.0, amount=400.0)

    spent = [50.0, 350.0, *[200.0] * 10]
    assert sum(spent) == EXPECTED_FLAT_CONTRIBUTED

    result = _run(_flat_series(), thresholds=_aggressive_thresholds())
    summary = result.summary

    # Every decision reads very_fast after the first, so every month is a move and nothing is left.
    assert summary.rule_moves == EXPECTED_FLAT_DECISIONS
    assert summary.cash_value == 0.0
    assert summary.invested_value / 100.0 == sum(spent) / 100.0 == 24.0
    assert summary.invested_value == EXPECTED_FLAT_CONTRIBUTED
    assert summary.final_value == EXPECTED_FLAT_CONTRIBUTED
    assert summary.total_contributed == summary.baseline_total_contributed
    # The most aggressive rule there is still deploys exactly the money contributed, a month later.
    assert result.rule_curve.equals(result.baseline_curve)


def test_a_run_whose_two_plans_disagree_on_the_total_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Budget-matching is an invariant the run *checks*, not one it assumes (clause 1).

    The failure is forced by falsifying the baseline's decisions, which is the only way to reach it:
    a real edit to the calendar would change both plans together. ``RuntimeError`` rather than a
    ``ValueError`` because it is not the caller's input that is wrong — it is the module's own
    accounting that has been broken.
    """
    from app.analysis import backtest

    original = backtest._fixed_calendar
    monkeypatch.setattr(
        backtest,
        "_fixed_calendar",
        lambda series, *, positions: original(series, positions=positions[:-1]),
    )

    with pytest.raises(RuntimeError, match="must contribute the same total"):
        _run(_flat_series())


# --- the steady window: the one exact equality between the plans (docstring clause 4) ----------


def test_a_steady_throughout_run_equals_the_baseline_exactly() -> None:
    """When every decision is ``steady`` the rule *is* the baseline, to the bit (clause 4).

    The premise is asserted first, because the equality is vacuous on a fixture the rule never
    touches — the ``test_analysis_pace.py`` discipline. On the decaying-oscillation rise the
    one-month slope is measurable and the year-long volatility is not ``0/0`` in the later months,
    so ``slope`` and ``volatility_ratio`` fire together and the score is exactly ``0.5``, which is
    ``steady``; from 2016-08-01 every one of the 14 decisions reads it.

    ``pytest.approx`` is deliberately **not** used: the two curves are the same arithmetic with the
    same multipliers, so they must be bit-identical, and a tolerance here would hide a drift the
    next milestone could inherit.
    """
    rise = _rise_series()
    thresholds = resolve_thresholds()
    start = dt.date(2016, 8, 1)
    positions = decision_positions(rise.index, start=start)

    bands = [
        read_pace(
            rise.values, thresholds=thresholds, as_of=pd.Timestamp(rise.index[position]).date()
        ).band
        for position in positions
    ]
    assert len(positions) == 14
    assert bands == ["steady"] * len(positions)

    result = _run(rise, start=start)
    summary = result.summary

    assert result.rule_curve.equals(result.baseline_curve)
    assert summary.rule_moves == 0
    assert summary.final_value == summary.baseline_final_value
    assert summary.total_contributed == summary.baseline_total_contributed == 2800.0
    assert summary.cash_value == 0.0
    assert summary.time_in_market == summary.baseline_time_in_market == 1.0


# --- budget-matching on a fixture where it is earned (docstring clause 1) ---------------------


def test_both_plans_contribute_the_same_total_on_a_rule_that_constantly_moves() -> None:
    """11 of 17 decisions are non-``steady``, so the equal totals are earned rather than trivial.

    The dip-then-recovery series moves the rule away from the baseline in both directions —
    ``very_slow`` through ``very_fast`` — and both plans still put ``$3 400`` in. That is plan D10:
    only the *deployment* differs, so ``final_value`` compares two portfolios of the same size and
    ``money_weighted_return`` is not the only honest column.
    """
    result = _run(_dip_series())
    summary = result.summary

    assert len(decision_positions(_dip_series().index)) == 17
    assert summary.rule_moves == 11
    assert summary.total_contributed == summary.baseline_total_contributed
    assert summary.total_contributed == 17 * 200.0
    assert summary.final_value != summary.baseline_final_value
    assert 0.0 < summary.time_in_market < summary.baseline_time_in_market == 1.0
    assert summary.cash_value > 0.0
    assert summary.cash_value + summary.invested_value == summary.final_value


def test_the_rule_plan_is_less_drawdown_prone_than_the_always_invested_baseline() -> None:
    """A plan holding cash through a fall genuinely falls less, and the summary says so (clause 8).

    ``max_drawdown`` is :func:`app.analysis.episodes.drawdown`'s curve on the **total** value, so a
    contribution plan's drawdown is muted by the money flowing in — the caveat the warning line
    exists for. The direction is still the meaningful part: ``-0.067`` against the baseline's
    ``-0.126``.
    """
    summary = _run(_dip_series()).summary

    assert summary.max_drawdown == pytest.approx(-0.06705680901176958, abs=1e-12)
    assert summary.baseline_max_drawdown == pytest.approx(-0.12554112554112562, abs=1e-12)
    assert summary.max_drawdown > summary.baseline_max_drawdown
    assert summary.max_drawdown <= 0.0
    assert summary.baseline_max_drawdown < 0.0


# --- the single contribution: the MWR anchor through the run itself (docstring clause 7) ------


def test_one_contribution_money_weighted_return_is_cagr_on_the_same_pair() -> None:
    """The plan's second anchor, through the run rather than the solver alone (clause 7).

    A 25-day series inside one calendar month has exactly one decision, so the baseline has exactly
    one contribution and one terminal value — the case where the money-weighted return *must* equal
    :func:`app.analysis.metrics.cagr` on the first and last price. The premise is asserted before
    the conclusion, and the agreement is to ``1e-12`` on numbers the two functions compute by
    different routes: a discounted-sum bisection against a closed-form power.
    """
    series = _one_month_series()
    assert decision_positions(series.index) == (0,)

    result = _run(series)
    summary = result.summary
    prices = series.values
    pair = pd.Series(
        [float(prices.iloc[0]), float(prices.iloc[-1])],
        index=pd.DatetimeIndex([series.index[0], series.index[-1]]),
    )
    expected = cagr(pair)

    assert summary.total_contributed == 200.0
    assert summary.baseline_final_value == pytest.approx(
        200.0 * float(prices.iloc[-1]) / float(prices.iloc[0]), abs=1e-12
    )
    assert expected is not None
    assert summary.baseline_money_weighted_return is not None
    assert summary.baseline_money_weighted_return == pytest.approx(expected, abs=1e-12)
    assert summary.money_weighted_return is not None
    assert summary.money_weighted_return != pytest.approx(expected, abs=1e-6)


# --- no look-ahead (docstring clause 3, plan D14) ---------------------------------------------


def test_appending_later_observations_cannot_change_a_past_curve_point() -> None:
    """The causality assertion: a truncated series reproduces the whole run's prefix exactly.

    Written against the *curve* rather than a single read because the curve is what a caller sees:
    if any decision had been taken with the future in hand, the prefix of the long run would differ
    from the short run's own values — and on this fixture it is bit-identical.
    """
    dip = _dip_series()
    cut = 300
    whole = _run(dip)
    truncated = _run(
        _series_of([float(value) for value in dip.values.iloc[:cut]], start=dt.date(2018, 1, 1))
    )

    assert len(truncated.rule_curve) == cut
    assert whole.rule_curve.iloc[:cut].equals(truncated.rule_curve)
    assert whole.rule_curve.iloc[:cut].equals(whole.baseline_curve.iloc[:cut]) is False
    assert float((whole.rule_curve.iloc[:cut] - truncated.rule_curve).abs().max()) == 0.0


def test_the_no_look_ahead_fixture_is_one_the_future_actually_moves() -> None:
    """The negative control: on this fixture the full-series read differs from the prefix read.

    Without it the assertion above would pass on any series the future cannot touch, and a
    look-ahead bug would hide behind it — the paired discipline ``test_analysis_pace.py`` states.
    """
    dip = _dip_series()
    mid = pd.Timestamp(dip.index[100]).date()
    whole = buy_pace(dip.values, thresholds=resolve_thresholds())
    prefix = read_pace(dip.values, thresholds=resolve_thresholds(), as_of=mid)

    assert whole.band == "steady"
    assert prefix.band == "slow"

    whole_read: tuple[str, float | None] = (whole.band, whole.score)
    prefix_read: tuple[str, float | None] = (prefix.band, prefix.score)
    assert whole_read != prefix_read


# --- the assumptions echo and the warnings (docstring clause 10) ------------------------------


def test_every_result_carries_the_in_sample_label_then_the_terms() -> None:
    """In-sample first and the fees/slippage/cash-return line second, always (clause 10).

    A curve must never be printable without the terms that produced it, so the order is fixed and
    the first two lines are unconditional.
    """
    result = _run(
        _flat_series(), assumptions=BacktestAssumptions(fee_rate=0.01, slippage_rate=0.02)
    )

    assert result.warnings[0] == WARNING_IN_SAMPLE
    assert result.warnings[1] == WARNING_ASSUMPTIONS_TEMPLATE.format(
        fee_rate=0.01, slippage_rate=0.02, cash_return=0.0
    )
    assert "1.00%" in result.warnings[1]
    assert "2.00%" in result.warnings[1]
    assert "no tax modelled" in result.warnings[1]


def test_a_view_window_that_would_hide_used_observations_is_reported() -> None:
    """Plan §6.4's display-window caveat, emitted only when it is true (clause 11).

    The view's window does not bound the backtest — ``start`` does — so a restrictive window is
    reported rather than obeyed. A wide one says nothing, which is the difference between a caveat
    and a false alarm.
    """
    rise = _rise_series()
    restrictive = SeriesView(start=dt.date(2016, 1, 1), end=dt.date(2016, 6, 1))
    result = _run(rise, view=restrictive)

    assert len(result.warnings) == 3
    assert result.warnings[2] == WARNING_VIEW_WINDOW_TEMPLATE.format(
        start="2016-01-01",
        end="2016-06-01",
        span_start="2015-01-01",
        span_end="2017-09-26",
    )
    assert len(_run(rise, view=SeriesView(start=dt.date(2010, 1, 1))).warnings) == 2


def test_an_unmeasured_decision_invests_the_fixed_budget_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``band is None`` falls back to the baseline multiplier, warned, never to zero (clause 4).

    Reached by replacing the pace reader with one that reports no band, which is the state M5
    documents as unreachable from :func:`read_pace` on a non-empty series but which this module must
    still handle: "I could not read the pace" is not "buy nothing". The fallback is asserted two
    ways — the curve is bit-identical to the baseline's, and each decision date appears in a
    warning
    naming the ``1x`` budget that was invested instead.
    """
    import app.analysis.backtest as backtest

    class _Unmeasurable:
        """Stand-in for a ``PaceRead`` with nothing measurable (pace clause 6's state)."""

        band: None = None
        score: None = None

    def _blind(
        values: pd.Series[float],
        *,
        thresholds: ResolvedThresholds,
        as_of: dt.date | None = None,
    ) -> object:
        del values, thresholds, as_of
        return _Unmeasurable()

    monkeypatch.setattr(backtest, "read_pace", _blind)
    flat = _flat_series()
    result = _run(flat)
    summary = result.summary

    assert summary.rule_moves == 0
    assert result.rule_curve.equals(result.baseline_curve)
    assert summary.cash_value == 0.0
    assert summary.time_in_market == summary.baseline_time_in_market == 1.0

    # The first two lines are still unconditional, and one warning per decision follows them.
    assert result.warnings[:2] == (
        WARNING_IN_SAMPLE,
        WARNING_ASSUMPTIONS_TEMPLATE.format(fee_rate=0.0, slippage_rate=0.0, cash_return=0.0),
    )
    dates = [
        pd.Timestamp(flat.index[position]).date().isoformat()
        for position in decision_positions(flat.index)
    ]
    assert result.warnings[2:] == tuple(
        WARNING_UNMEASURED_PACE_TEMPLATE.format(as_of=day, multiplier=BASELINE_MULTIPLIER)
        for day in dates
    )


# --- the sell-fraction table (docstring clause 12) ---------------------------------------------


def test_the_sell_fraction_table_is_the_plans_four_exact_fractions() -> None:
    """Plan §6.4's table, restated by hand, and every entry exact in binary (clause 12).

    The exactness is what makes "sell all of it" *exactly* the units held rather than one unit short
    of a float, which is what keeps :meth:`Ledger.sell`'s over-sale refusal unreachable. Written as
    its own test so a table spelled ``1 - something`` fails here rather than in a rounding test
    nobody would think to write.
    """
    assert LUMP_SUM_SELL_FRACTIONS == EXPECTED_SELL_FRACTIONS
    assert LUMP_SUM_SELL_FRACTIONS["hold"] == 0.0
    assert LUMP_SUM_SELL_FRACTIONS["trim_slowly"] == 0.25
    assert LUMP_SUM_SELL_FRACTIONS["trim_faster"] == 0.5
    assert LUMP_SUM_SELL_FRACTIONS["sell_all"] == 1.0

    # A fraction of the holding is exact for every reachable holding, and `sell_all` is the
    # identity.
    for units in (10.0, 9.9, 0.4223513603210449):
        assert LUMP_SUM_SELL_FRACTIONS["trim_slowly"] * units == units / 4.0
        assert LUMP_SUM_SELL_FRACTIONS["trim_faster"] * units == units / 2.0
        assert LUMP_SUM_SELL_FRACTIONS["sell_all"] * units == units
        assert LUMP_SUM_SELL_FRACTIONS["hold"] * units == 0.0


def test_the_unmeasurable_urgency_fallback_is_hold() -> None:
    """The fallback sells nothing, mirroring the baseline multiplier (clause 13).

    "I could not read the urgency" is not "sell everything": a fallback that emptied the holding on
    a measurement failure would be the most expensive default the module could pick.
    """
    assert BASELINE_URGENCY == "hold"
    assert LUMP_SUM_SELL_FRACTIONS[BASELINE_URGENCY] == 0.0


# --- the lump-sum mode: hand-checked arithmetic (docstring clauses 12 and 14) ------------------


def test_a_sell_all_at_the_entry_months_price_leaves_the_plan_all_in_cash() -> None:
    """``$1 000`` at ``100`` is 10 units; ``sell_all`` at ``104.5`` is ``$1 045``, all in cash.

    The premise is the band sequence, asserted before the arithmetic: with
    :func:`_sell_all_thresholds` every sale decision scores ``0.75`` and reads ``sell_all``, so the
    first sale (2020-02-01, the fixture's only non-flat sale price) empties the holding. The plan
    then holds only cash, and the one-way rule keeps it there for the rest of the run — which is why
    ``invested_value`` is exactly ``0.0`` and ``cash_value`` equals ``final_value``.

    ``rule_moves`` is ``1``, not 11, and that is the point of counting trades rather than decision
    points (clause 9): ten of those eleven ``sell_all`` decisions sell an empty holding.
    """
    series = _rise_fall_series()
    thresholds = _sell_all_thresholds()

    positions = decision_positions(series.index)
    assert len(positions) == EXPECTED_LUMP_SUM_MONTHS
    bands = [
        read_urgency(
            series,
            view=SeriesView(),
            thresholds=thresholds,
            as_of=pd.Timestamp(series.index[p]).date(),
        ).band
        for p in positions
    ]
    assert bands == ["hold", *["sell_all"] * (EXPECTED_LUMP_SUM_MONTHS - 1)]
    assert float(series.values.iloc[positions[1]]) == EXPECTED_LUMP_SUM_SALE_PRICE

    # The purchase itself, through the shared ledger, before the run is trusted with it.
    opened = Ledger().deposit(amount=EXPECTED_LUMP_SUM_AMOUNT).buy(price=100.0, amount=1000.0)
    assert opened.units == EXPECTED_LUMP_SUM_UNITS
    assert opened.invested(price=EXPECTED_LUMP_SUM_SALE_PRICE) == EXPECTED_LUMP_SUM_SOLD_ALL

    summary = _run_lump_sum(series, thresholds=thresholds).summary

    assert summary.invested_value == 0.0
    assert summary.cash_value == EXPECTED_LUMP_SUM_SOLD_ALL
    assert summary.final_value == EXPECTED_LUMP_SUM_SOLD_ALL
    assert summary.final_value > summary.baseline_final_value
    assert summary.baseline_final_value == EXPECTED_LUMP_SUM_AMOUNT
    assert summary.rule_moves == 1
    assert summary.total_contributed == summary.baseline_total_contributed == 1000.0


def test_the_sell_all_round_trip_pays_the_fee_and_the_answer_is_hand_computable() -> None:
    """With a ``1 %`` fee the same run ends at ``9.9 x 104.5 x 0.99 = $1 024.2045`` (clause 2).

    The round trip is *understood* rather than observed: the buy receives ``1 000 x 0.99 / 100 =
    9.9`` units, and the sale returns those units at ``104.5`` net of the same rate. Two
    subtractions and no market path, which is what the shared ledger's one-place cost is for.
    """
    opened = Ledger(fee_rate=0.01).deposit(amount=1000.0).buy(price=100.0, amount=1000.0)
    assert opened.units == pytest.approx(9.9)
    assert opened.sell(
        price=EXPECTED_LUMP_SUM_SALE_PRICE, units=opened.units
    ).cash == pytest.approx(EXPECTED_LUMP_SUM_SOLD_ALL_FEE, abs=1e-12)

    summary = _run_lump_sum(
        _rise_fall_series(),
        thresholds=_sell_all_thresholds(),
        assumptions=BacktestAssumptions(lump_sum_amount=1000.0, fee_rate=0.01),
    ).summary

    assert summary.invested_value == pytest.approx(0.0, abs=1e-12)
    assert summary.final_value == pytest.approx(EXPECTED_LUMP_SUM_SOLD_ALL_FEE, abs=1e-9)
    assert summary.cash_value == pytest.approx(EXPECTED_LUMP_SUM_SOLD_ALL_FEE, abs=1e-9)
    assert summary.final_value < EXPECTED_LUMP_SUM_SOLD_ALL


def test_a_hold_throughout_run_equals_buy_and_hold_exactly() -> None:
    """When no sale fires the two curves are bit-identical, so a difference anywhere is a bug.

    A fixture whose bands happen to be ``hold`` proves nothing on its own, so all three urgency
    inputs are moved out of reach first and the ten ``hold`` bands are asserted as the premise. Then
    the equality is asserted with ``Series.equals`` rather than a tolerance: the two plans perform
    the *same* deposit and the *same* purchase, so the arithmetic is identical and a tolerance would
    hide the drift the next milestone inherits.
    """
    series = _rise_fall_series()
    thresholds = _hold_thresholds()
    positions = decision_positions(series.index)

    bands = [
        read_urgency(
            series,
            view=SeriesView(),
            thresholds=thresholds,
            as_of=pd.Timestamp(series.index[p]).date(),
        ).band
        for p in positions
    ]
    assert bands == ["hold"] * EXPECTED_LUMP_SUM_MONTHS

    result = _run_lump_sum(series, thresholds=thresholds)
    summary = result.summary

    assert result.rule_curve.equals(result.baseline_curve)
    assert summary.rule_moves == 0
    assert summary.cash_value == 0.0
    assert summary.invested_value == EXPECTED_LUMP_SUM_AMOUNT
    assert summary.time_in_market == summary.baseline_time_in_market == 1.0
    assert summary.final_value == summary.baseline_final_value == EXPECTED_LUMP_SUM_AMOUNT


def test_repeated_trims_leave_a_residue_that_never_reaches_zero() -> None:
    """Eleven ``trim_slowly`` decisions leave ``0.75 ** 11`` of the holding — correct, not a bug.

    Stated as a test because "trim to zero eventually" is a plausible *wrong* expectation: a
    fractional sale can only approach zero. The units are recomputed by hand from the compounding
    fraction and compared with the run's own invested value, so the residue is a number rather than
    an observation.
    """
    series = _rise_fall_series()
    thresholds = _trim_only_thresholds()
    positions = decision_positions(series.index)

    bands = [
        read_urgency(
            series,
            view=SeriesView(),
            thresholds=thresholds,
            as_of=pd.Timestamp(series.index[p]).date(),
        ).band
        for p in positions
    ]
    assert bands == ["hold", *["trim_slowly"] * (EXPECTED_LUMP_SUM_MONTHS - 1)]

    summary = _run_lump_sum(series, thresholds=thresholds).summary
    last_price = float(series.values.iloc[-1])
    units = summary.invested_value / last_price

    assert units == pytest.approx(EXPECTED_LUMP_SUM_RESIDUE_UNITS, abs=1e-12)
    assert 0.0 < units < 0.5
    assert summary.invested_value > 0.0
    assert summary.rule_moves == EXPECTED_LUMP_SUM_MONTHS - 1
    assert 0.0 < summary.time_in_market < 1.0


# --- the entry-date rules (docstring clause 14) -----------------------------------------------


def test_an_entry_before_the_series_invests_at_the_first_observation() -> None:
    """``at`` earlier than the data cannot invent a bar, so it is the series' own first (clause 14).

    The same stance ``start`` takes in the contributions mode, and the reason the urgency read can
    never be asked for a date before the series.
    """
    series = _rise_fall_series()
    early = _run_lump_sum(series, at=dt.date(2019, 6, 1), thresholds=_hold_thresholds())
    same = _run_lump_sum(series, at=dt.date(2020, 1, 1), thresholds=_hold_thresholds())

    assert early.rule_curve.equals(same.rule_curve)
    assert early.summary.final_value == same.summary.final_value
    assert float(early.rule_curve.iloc[0]) == EXPECTED_LUMP_SUM_AMOUNT


def test_an_entry_after_the_last_observation_is_refused_naming_it() -> None:
    """No bar to invest at is a caller error, and the message names the last observation (14).

    The mirror of "leaves no month to contribute in": the plan cannot put its money in, which is a
    different failure from a plan that put it in and never sold.
    """
    with pytest.raises(ValueError, match="after the last observation") as refused:
        _run_lump_sum(_rise_fall_series(), at=dt.date(2021, 6, 1))

    assert "2020-12-31" in str(refused.value)


def test_an_entry_between_observations_invests_at_the_next_one() -> None:
    """A weekday-only fixture with a Saturday entry buys on the following Monday (clause 14).

    Asserted on the *position* rather than the date, because the position is what the loop trades
    at: position 3 of the weekday index is 2020-01-06, and every observation before it is exactly
    ``0.0`` — money that had not arrived yet, not a temporary dip.
    """
    series = _weekday_series()
    result = _run_lump_sum(series, at=dt.date(2020, 1, 4), thresholds=_hold_thresholds())

    assert pd.Timestamp(series.index[3]).date() == dt.date(2020, 1, 6)
    assert [float(value) for value in result.rule_curve.iloc[:3]] == [0.0, 0.0, 0.0]
    assert float(result.rule_curve.iloc[3]) == EXPECTED_LUMP_SUM_AMOUNT


def test_an_entry_in_the_final_month_never_sells_and_is_not_an_error() -> None:
    """A bought-and-held lump sum has ``rule_moves == 0`` and no sale decision at all (clause 14).

    Deliberately *not* refused, unlike the contributions mode's empty calendar: the money went in
    and stayed in, which is a legitimate result. Sales are strictly after the entry, so there is
    nothing for the rule to do.
    """
    result = _run_lump_sum(_rise_fall_series(), at=dt.date(2020, 12, 1))
    summary = result.summary

    assert summary.rule_moves == 0
    assert summary.final_value == EXPECTED_LUMP_SUM_AMOUNT
    assert summary.cash_value == 0.0
    assert result.rule_curve.equals(result.baseline_curve)


def test_the_entry_month_is_never_a_sale_decision() -> None:
    """The sale calendar is the month-first observations strictly *after* the entry (clause 14).

    Structurally prevented rather than guarded: a sale in the entry month would sell an empty
    holding, and :meth:`Ledger.sell` would raise. Asserted through the curve, because a wrong
    calendar would show as a value at the entry observation that is not the full amount.
    """
    series = _rise_fall_series()
    entry = 14
    result = _run_lump_sum(
        series,
        at=pd.Timestamp(series.index[entry]).date(),
        thresholds=_sell_all_thresholds(),
    )

    # Entered at 100.0 with 10 units, sold only at the next month-first observation.
    assert float(result.rule_curve.iloc[entry]) == EXPECTED_LUMP_SUM_AMOUNT
    assert all(float(value) == 0.0 for value in result.rule_curve.iloc[:entry])
    assert result.summary.rule_moves == 1


# --- the paired comparison (docstring clauses 10 and 15) --------------------------------------


def test_both_lump_sum_plans_contribute_the_same_total_on_a_rule_that_sells() -> None:
    """Plan D10's analogue: both plans deposit ``lump_sum_amount`` once, so the totals are equal.

    Earned rather than trivial here, because the rule actually trades on this fixture: the rule
    sells, the baseline never does, and both still put in exactly ``$1 000`` — so ``final_value``
    compares two portfolios of the same size.
    """
    series = _crash_series()
    result = _run_lump_sum(series)
    summary = result.summary

    assert summary.rule_moves > 0
    assert summary.total_contributed == summary.baseline_total_contributed
    assert summary.total_contributed == EXPECTED_LUMP_SUM_AMOUNT
    assert summary.final_value != summary.baseline_final_value


def test_a_single_deposit_money_weighted_return_is_cagr_on_the_same_pair() -> None:
    """One deposit and a terminal value *is* a CAGR, even after sales (clause 7, plan §2.6).

    The anchor survives the sell rule because a sale is an internal transfer rather than a flow: the
    plan's money went in once, on the entry date, and its whole value came back on the last
    observation. Recomputing the same number through :func:`app.analysis.metrics.cagr` ties the
    solver to a phase-3 function with its own hand-checked test.

    A *falling* fixture is used deliberately: the answer is negative, so a sign error or a
    mis-ordered flow cannot hide in a plausible-looking positive number.
    """
    series = _crash_series()
    result = _run_lump_sum(series)
    summary = result.summary

    pair = pd.Series(
        [EXPECTED_LUMP_SUM_AMOUNT, summary.final_value],
        index=pd.DatetimeIndex([series.index[0], series.index[-1]]),
    )
    expected = cagr(pair)

    assert expected is not None
    assert expected < 0.0
    assert summary.money_weighted_return is not None
    assert summary.money_weighted_return == pytest.approx(expected, abs=1e-12)
    assert summary.baseline_money_weighted_return is not None
    assert summary.baseline_money_weighted_return < summary.money_weighted_return


def test_selling_into_a_crash_cuts_the_plans_drawdown_and_exposure() -> None:
    """Selling early genuinely falls less, and the summary says so in both paired fields (clause 8).

    The direction is the meaningful assertion; the values are hand-checked in the sense that the
    rule's curve is computed from the same drawdown arithmetic as the baseline's. Exposure is
    strictly below ``1.0`` for the rule and exactly ``1.0`` for a plan that never sells.
    """
    summary = _run_lump_sum(_crash_series()).summary

    assert summary.max_drawdown > summary.baseline_max_drawdown
    assert summary.max_drawdown < 0.0
    assert summary.baseline_max_drawdown < 0.0
    assert 0.0 < summary.time_in_market < summary.baseline_time_in_market == 1.0
    assert summary.cash_value + summary.invested_value == pytest.approx(
        summary.final_value, abs=1e-12
    )


# --- no look-ahead in the lump-sum mode (plan D14) ---------------------------------------------


def test_appending_a_crash_cannot_change_a_past_lump_sum_curve_point() -> None:
    """A truncated series reproduces the whole run's prefix exactly (clause 14, plan D14).

    Written against the curve rather than a single read because the curve is what a caller sees: if
    any sale decision had been taken with the future in hand, the prefix of the long run would
    differ from the short run's own values — and here it is bit-identical even though the long run
    goes on to sell.
    """
    cut = 300
    whole = _run_lump_sum(_crash_series())
    truncated = _run_lump_sum(_crash_series(cut))

    assert len(truncated.rule_curve) == cut
    assert whole.rule_curve.iloc[:cut].equals(truncated.rule_curve)
    assert float((whole.rule_curve.iloc[:cut] - truncated.rule_curve).abs().max()) == 0.0
    assert whole.summary.final_value != truncated.summary.final_value


def test_the_lump_sum_no_look_ahead_fixture_is_one_the_future_actually_moves() -> None:
    """The negative control: on this fixture the full-series urgency read differs from the prefix's.

    Without it the assertion above would pass on any series the future cannot touch, and a
    look-ahead bug would hide behind it. The whole series has crashed by its last observation and
    reads ``sell_all``; at the top of the rise, before the fall existed, the same series read
    ``hold`` — so the truncation genuinely removes information a careless implementation could use.

    The comparison is made through explicitly typed tuples, the same way the contributions mode's
    twin does it: mypy ``--strict`` narrows each ``band`` to its own literal, so comparing the two
    tuples directly would be reported as a non-overlapping comparison.
    """
    series = _crash_series()
    thresholds = resolve_thresholds()
    view = SeriesView()

    whole = read_urgency(series, view=view, thresholds=thresholds, as_of=None)
    at_the_top = read_urgency(
        series, view=view, thresholds=thresholds, as_of=pd.Timestamp(series.index[299]).date()
    )

    assert whole.band == "sell_all"
    assert at_the_top.band == "hold"

    whole_read: tuple[str, float | None] = (whole.band, whole.score)
    prefix_read: tuple[str, float | None] = (at_the_top.band, at_the_top.score)
    assert whole_read != prefix_read


def test_the_lump_sum_curve_is_the_series_shape_and_zero_before_the_entry() -> None:
    """``len(curve) == len(series.index)`` with the same index, and ``0.0`` before the entry.

    The reason ``first_position`` exists (clause 8): a plan with a later entry has observations
    before it holds anything, and those zeros are real curve values rather than interpolated gaps.
    Drawdown and exposure are measured from the entry, so the leading zeros never reach
    ``drawdown``'s cumulative maximum.
    """
    series = _rise_fall_series()
    entry = 14
    result = _run_lump_sum(
        series, at=pd.Timestamp(series.index[entry]).date(), thresholds=_hold_thresholds()
    )

    assert len(result.rule_curve) == len(series.index) == 366
    assert result.rule_curve.index.equals(series.index)
    assert result.baseline_curve.index.equals(series.index)
    assert [float(value) for value in result.rule_curve.iloc[:entry]] == [0.0] * entry
    assert [float(value) for value in result.baseline_curve.iloc[:entry]] == [0.0] * entry
    assert float(result.rule_curve.iloc[entry]) == EXPECTED_LUMP_SUM_AMOUNT


# --- the lump-sum warnings and the record (docstring clauses 10 and 15) ------------------------


def test_every_lump_sum_result_prints_the_label_the_terms_and_the_one_way_caveat() -> None:
    """In-sample, then the terms, then the one-way caveat — the first three lines are fixed.

    The one-way line is unconditional (clause 15): it is a property of the mode rather than of a
    particular run, so it prints even on a run where nothing was ever sold. Making it conditional
    would let a reader conclude that re-entry happened.
    """
    result = _run_lump_sum(_rise_fall_series(), thresholds=_hold_thresholds())

    assert result.warnings[0] == WARNING_IN_SAMPLE
    assert result.warnings[1] == WARNING_ASSUMPTIONS_TEMPLATE.format(
        fee_rate=0.0, slippage_rate=0.0, cash_return=0.0
    )
    assert result.warnings[2] == WARNING_ONE_WAY_TEMPLATE
    assert len(result.warnings) == 3
    # Unconditional means unconditional: the run above never sells, and still says so.
    assert result.summary.rule_moves == 0


def test_a_lump_sum_view_window_prints_after_the_one_way_caveat() -> None:
    """The display-window line follows the mode's own caveat, not the other way round (clause 15).

    The order is fixed so a renderer can print the tuple as it stands: label, terms, one-way, then
    whichever conditional lines apply.
    """
    view = SeriesView(start=dt.date(2020, 1, 1), end=dt.date(2020, 6, 1))
    result = _run_lump_sum(_rise_fall_series(), view=view, thresholds=_hold_thresholds())

    assert len(result.warnings) == 4
    assert result.warnings[3] == WARNING_VIEW_WINDOW_TEMPLATE.format(
        start="2020-01-01",
        end="2020-06-01",
        span_start="2020-01-01",
        span_end="2020-12-31",
    )


def test_an_unmeasured_urgency_holds_the_position_and_says_so_per_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``band is None`` falls back to ``hold``, warned, never to a sale (clause 13).

    Reached by replacing the urgency reader with one that reports no band, which is the state M5
    documents as unreachable from :func:`read_urgency` on a non-empty prefix but which this module
    must still handle: "I could not read the urgency" is emphatically not "sell everything". The
    fallback is asserted two ways — the curve is bit-identical to the baseline's, and each sale date
    appears in a warning naming the zero it sold.
    """
    from app.analysis import backtest

    class _Unmeasurable:
        """Stand-in for an ``UrgencyRead`` with nothing measurable (pace clause 12's state)."""

        band: None = None
        score: None = None

    def _blind(
        series: PriceSeries,
        *,
        view: SeriesView,
        thresholds: ResolvedThresholds,
        as_of: dt.date | None = None,
    ) -> object:
        del series, view, thresholds, as_of
        return _Unmeasurable()

    monkeypatch.setattr(backtest, "read_urgency", _blind)
    series = _rise_fall_series()
    result = _run_lump_sum(series)
    summary = result.summary

    assert summary.rule_moves == 0
    assert result.rule_curve.equals(result.baseline_curve)
    assert summary.cash_value == 0.0
    assert summary.time_in_market == summary.baseline_time_in_market == 1.0

    # The three unconditional lines, then one warning per sale decision.
    assert result.warnings[:3] == (
        WARNING_IN_SAMPLE,
        WARNING_ASSUMPTIONS_TEMPLATE.format(fee_rate=0.0, slippage_rate=0.0, cash_return=0.0),
        WARNING_ONE_WAY_TEMPLATE,
    )
    dates = [
        pd.Timestamp(series.index[position]).date().isoformat()
        for position in decision_positions(series.index)
        if position > 0
    ]
    assert result.warnings[3:] == tuple(
        WARNING_UNMEASURED_URGENCY_TEMPLATE.format(as_of=day) for day in dates
    )


def test_the_lump_sum_result_is_the_same_record_with_the_other_mode() -> None:
    """``mode == "lump_sum"``, ``in_sample is True``, and the thirteen fields are unchanged.

    The milestone is "completes the record for both modes", not "grows it": the summary's shape is
    M6's, asserted here from the lump-sum side so a future field would fail in both modes' tests.
    """
    result = _run_lump_sum(_rise_fall_series())

    assert result.mode == "lump_sum"
    assert result.series_id == "probe"
    assert result.in_sample is True
    assert result.assumptions.lump_sum_amount == EXPECTED_LUMP_SUM_AMOUNT
    assert list(BacktestSummary.__dataclass_fields__) == [
        "final_value",
        "baseline_final_value",
        "total_contributed",
        "baseline_total_contributed",
        "money_weighted_return",
        "baseline_money_weighted_return",
        "max_drawdown",
        "baseline_max_drawdown",
        "time_in_market",
        "baseline_time_in_market",
        "rule_moves",
        "cash_value",
        "invested_value",
    ]


# --- the result record (docstring clauses 10 and 11) ------------------------------------------


def test_the_curves_are_total_value_indexed_like_the_series() -> None:
    """``len(curve) == len(series.index)`` and the same index, so a chart can plot them together.

    The flat fixture makes the shape checkable by hand: on a flat price the total value equals the
    amount contributed so far, so at each decision it is ``$200`` times the number of months so far.
    """
    flat = _flat_series()
    result = _run(flat)
    positions = decision_positions(flat.index)

    assert len(result.rule_curve) == len(flat.index) == 366
    assert result.rule_curve.index.equals(flat.index)
    assert result.baseline_curve.index.equals(flat.index)
    assert [float(result.rule_curve.iloc[p]) for p in positions] == [
        200.0 * (month + 1) for month in range(len(positions))
    ]
    assert [float(result.baseline_curve.iloc[p]) for p in positions] == [
        200.0 * (month + 1) for month in range(len(positions))
    ]


def test_the_summary_is_the_record_plan_6_4_declares() -> None:
    """All thirteen fields, in the plan's order, so M7 does not re-open a frozen public type."""
    field_names = list(BacktestSummary.__dataclass_fields__)

    assert field_names == [
        "final_value",
        "baseline_final_value",
        "total_contributed",
        "baseline_total_contributed",
        "money_weighted_return",
        "baseline_money_weighted_return",
        "max_drawdown",
        "baseline_max_drawdown",
        "time_in_market",
        "baseline_time_in_market",
        "rule_moves",
        "cash_value",
        "invested_value",
    ]


# --- purity (plan D3 and §7) ------------------------------------------------------------------


FORBIDDEN_IMPORTS = frozenset({"sqlite3", "pathlib", "os", "subprocess"})
FORBIDDEN_CALLS = frozenset({"now", "today", "utcnow", "open"})


def test_the_backtest_module_references_no_file_database_or_clock() -> None:
    """Plan §7's deny-list, applied to this module: no database, no file, no clock (plan D3).

    The same walk ``test_analysis_end_to_end.py`` applies to ``PURE_MODULES``, written here rather
    than added to that tuple because ``PURE_MODULES`` is M8's to extend — the module must already be
    on the right side of the walk the day it is registered.
    """
    module = sys.modules["app.analysis.backtest"]
    tree = ast.parse(inspect.getsource(module))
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
            found.add(f".{node.attr}()")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FORBIDDEN_CALLS
        ):
            found.add(f"{node.func.id}()")

    assert found == set()


def test_the_module_imports_the_packages_days_per_year_rather_than_restating_it() -> None:
    """One annualisation constant in the package (clause 7): no ``365.25`` literal in this code.

    The MWR exponent and the cash accrual both annualise, and both must agree with
    :mod:`app.analysis.metrics` — the alternative is two constants that drift. Checked over the
    module's **code** rather than its text, because the docstring names the literal precisely to say
    it is not restated here; an AST walk is what distinguishes the two.
    """
    module = sys.modules["app.analysis.backtest"]

    assert module.DAYS_PER_YEAR is DAYS_PER_YEAR

    tree = ast.parse(inspect.getsource(module))
    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float)
    }
    assert 365.25 not in literals
    assert 365 not in literals
