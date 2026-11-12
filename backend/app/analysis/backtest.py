"""Backtests: one cash/units ledger, budget-matched contributions, and a money-weighted return.

A backtest answers "what would following this rule have been worth?" and this module answers it with
arithmetic a reader can redo by hand: a contribution calendar, one ledger of ``units`` and ``cash``,
one place a trade's cost is deducted, and an IRR solved by a fixed number of bisections. Eleven
decisions are written down because the code cannot explain them on its own, and each has a test in
``tests/test_analysis_backtest.py``:

1. **Cash is a real position, and that is what makes the two plans comparable (plan D10).** Every
   month the plan is *given* ``monthly_amount`` and invests ``monthly_amount * multiplier``; what it
   does not invest stays in cash at ``cash_return``. The fixed-pace baseline is the same calendar
   with the same budget and a constant multiplier of :data:`BASELINE_MULTIPLIER`.
   ``total_contributed`` is therefore equal in both plans **by construction**, and
   :func:`run_contributions` refuses to
   return a result where it is not — otherwise "final value" would compare two portfolios of
   different size and the comparison would be dominated by how much money went in rather than by
   the rule. The price of the decision is stated rather than hidden: a plan that invests half of
   each month genuinely sits on cash, and its curve is genuinely less exposed.

2. **One ledger, and the trade cost is deducted in exactly one place.** :class:`Ledger` owns
   ``units``, ``cash`` and the three rates, so ``buy``, ``sell`` and ``accrue`` are the only
   arithmetic a mode ever performs on money, and the two modes cannot disagree about what a trade
   costs. A trade costs ``fee_rate + slippage_rate`` of the **traded amount**, taken out of the cash
   spent (on a buy) or out of the proceeds (on a sell): ``$100`` at ``1 %`` buys ``99/price`` units.
   Reading the rate off the notional rather than off the units bought is the plain reading of "a
   percentage of the trade", it makes one subtraction explain a round trip, and it keeps the
   ledger's two directions mirrors of each other.

3. **The decision calendar is the first observation of each calendar month, and a decision date is
   always an observation.** :func:`decision_positions` returns the position of the first observation
   in each calendar month at or after ``start``; ``start`` selects which of those decisions happen
   and never invents a date in between, so the plan's months are the data's months and a month the
   data begins in the middle of is a month the plan contributes in. Two consequences, both chosen:
   a ``start`` earlier than the series changes nothing (the first decision is the series' own first
   observation), and a ``start`` **after** the last month-first observation leaves no month to
   contribute in, which is refused rather than returned as a plan that put nothing in.

   Because every decision date is an observation date, the causal read below can never be asked for
   a date before the series starts — :func:`~app.analysis.pace.read_pace`'s "too early" refusal is
   unreachable from here by construction rather than by a check.

4. **The band-to-multiplier table is written as literals, and the baseline is the same table with
   every multiplier ``1.0``.** ``very_slow 0.25``, ``slow 0.5``, ``steady 1.0``, ``fast 1.5``,
   ``very_fast 2.0`` — four exact binary fractions and the identity, so a month's budget times its
   multiplier is exact (plan §2.2) and a test's expected units are not approximations. The table is
   deliberately *not* ``1 + something``: that spelling would put every reachable trade on a float
   that only happens to round. An unmeasurable read (``band is None``) falls back to
   :data:`BASELINE_MULTIPLIER` with a warning naming the date, never to ``0.0``: "I could not read
   the pace" is not "buy nothing".

5. **``min(budget * multiplier, cash)`` is the budget rule, and the ledger refuses to go short.**
   A ``very_fast`` month wants twice the month's budget, which the plan can only afford out of cash
   it did not deploy earlier — that is exactly what budget-matching accumulating cash is for. The
   ``min`` is here, in the loop, and stated: the plan spends what it has and no more.
   :meth:`Ledger.buy` refuses an amount above the cash on hand, so a mode that forgot the ``min``
   would raise instead of quietly borrowing.

6. **What a flat series measures, and the one correction to the approved plan's arithmetic.** On a
   flat series — every observation ``100.0`` — the pace read is *not* ``steady``, and this module's
   numbers rest on the measured fact rather than on plan §6.4's prose. Month one is ``very_slow``
   (a one-observation prefix has no slope and no volatility, so both inputs are unknown and the
   only measurable inputs fire nothing). Every later month is ``slow`` with score ``1/3``:
   ``volatility_ratio`` stays unmeasurable because a flat series' year-long volatility is exactly
   ``0.0`` and the ratio would be ``0/0``, so the score is normalised over the *six* known weights
   instead of eight, and ``slope`` fires because ``0.0 >= pace_slope = 0.0``. The consequences, all
   asserted in the tests:

   * twelve ``$200`` contributions end at **exactly** ``2400.0`` in **both** plans;
   * the baseline holds ``0.0`` cash and ``24.0`` units; the rule plan holds ``1250.0`` cash and
     ``11.5`` units — plan §6.4's ``cash_value == 0.0`` holds for the **baseline only**, and the
     rule plan's cash is decision 1 doing exactly what it was chosen to do;
   * both plans' maximum drawdown is ``0.0`` (a monotone curve), and every decision is a move, so
     ``rule_moves == 12``;
   * the money-weighted return is ``0.0`` to about ``1e-16``, not ``0.0`` exactly — the bisection
     stops when the bracket is smaller than that, so the assertion is a tolerance and the test says
     which one.

   A flat series can therefore *not* be used to prove the "``steady`` throughout equals the
   baseline" case; that case needs a fixture whose every decision reads ``steady``, asserted as a
   premise before the equality.

7. **``money_weighted_return`` is a fixed number of bisections, and its two answers are pinned.**
   :data:`MWR_ITERATIONS` halvings of ``(-0.9999, 10.0)`` on
   ``Σ cfᵢ / (1+r)^(tᵢ/DAYS_PER_YEAR)``, with ``t`` in calendar days from the earliest flow: no
   library, no clock and no tolerance loop, so the same flows give the same number on every
   machine. ``None`` is the answer for fewer than two flows, for flows with no sign change in the
   bracket (all contributions, all withdrawals, or every flow on one date — a flat NPV curve), and
   for ``iterations < 1`` (a caller error, refused). ``DAYS_PER_YEAR`` is imported from
   :mod:`app.analysis.metrics` rather than restated: one annualisation constant in the package is
   the point of the phase-3 module, and re-declaring ``365.25`` here would be the drift this
   project refuses elsewhere. On a single contribution and a terminal value the answer equals
   :func:`app.analysis.metrics.cagr` on that pair, which ties the new solver to a function with its
   own hand-checked test.

8. **Drawdown and exposure are measured from the first decision, not from the series' first
   observation.** A plan with a later ``start`` has observations before it holds anything, and
   :func:`app.analysis.episodes.drawdown` on a leading run of zeros divides by a cumulative maximum
   of zero — ``NaN`` in, ``NaN`` out. So ``max_drawdown`` is the minimum of the drawdown curve over
   the observations **at or after the first decision**, and ``time_in_market`` is the mean of
   ``invested / total`` over the same window. Both are about the portfolio's life, which begins when
   money first goes in; a curve that predates the portfolio is not part of it.

9. **``rule_moves`` counts trades the baseline did not make, not decision points.** A decision is a
   move when its multiplier is not :data:`BASELINE_MULTIPLIER`; an unmeasurable read that fell back
   to it is not a move, because the plan did what the baseline did. So a ``steady``-throughout run
   reports ``0`` on a calendar of twelve decisions, and "the rule acted in 12 of 12 months" cannot
   be confused with "the rule was measured 12 times".

10. **The assumptions are echoed and the caveats cannot be dropped.** ``result.assumptions`` is a
    required field, and ``result.warnings`` always begins with :data:`WARNING_IN_SAMPLE` (plan D13)
    and then :data:`WARNING_ASSUMPTIONS_TEMPLATE`'s line naming the fees, the slippage and the cash
    return in force — and stating that no tax is modelled (plan D12), which is the other half of
    refusing a non-zero rate. Two further lines are added when they apply: the view's display window
    being ignored (only when the window would exclude observations the plan actually used) and a
    decision whose pace read was unmeasurable. The order is fixed so a renderer can print the tuple
    as it stands.

11. **The view is a display setting here, and this module says so instead of pretending.** The buy
    pace engine takes a bare ``pd.Series``; nothing in the contributions loop resolves a crash
    definition, so ``view`` reaches only the window warning of decision 10. It is taken anyway
    because plan §6.4 fixes the signature and M7's lump-sum mode *does* need it for
    :func:`~app.analysis.pace.read_urgency`, and both modes being callable with the same keyword
    arguments is what lets M8 write one call site.

    ``start`` is the backtest's own window and is not read from the view: a chart's window and a
    backtest's start are different questions, and one parameter cannot answer both.

What this module deliberately does *not* do: the lump-sum mode, the sell fractions and re-entry
(plan D11, M7's ``run_lump_sum``); any threshold resolution, validation or persistence (M1/M2 own
those, and this module reads a resolved set); rendering, caching or explaining any of it (M8 and
phase 7). It reads no clock, opens no file and touches no database — the plan §7 purity walk's
deny-list — so a backtest can be driven from a hand-built series and a test never needs a fixture
from ``conftest.py``.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

import pandas as pd

from app.analysis.episodes import drawdown
from app.analysis.metrics import DAYS_PER_YEAR
from app.analysis.pace import PaceBand, read_pace
from app.analysis.rules import ResolvedThresholds
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesView

# The two modes the phase ships. A closed vocabulary so a result cannot claim a third, and so M7's
# ``run_lump_sum`` returns the same record with the other member (plan §6.4).
BacktestMode = Literal["contributions", "lump_sum"]

# What a month's budget is multiplied by, per buy-pace band (docstring clause 4). Written as
# literals on purpose: 0.25, 0.5, 1.5 and 2.0 are exact binary fractions, while the same table
# spelled ``1 + something`` would put every trade on a rounded float (plan §2.2). ``steady`` is the
# which is what makes the fixed-pace baseline expressible as "this table with every entry 1.0"
# rather than as a second loop.
CONTRIBUTION_MULTIPLIERS: dict[PaceBand, float] = {
    "very_slow": 0.25,
    "slow": 0.5,
    "steady": 1.0,
    "fast": 1.5,
    "very_fast": 2.0,
}

# The multiplier the fixed-pace baseline invests every month, and the fallback for a decision whose
# pace read was not measurable (docstring clauses 1 and 4). One constant, because "invest the whole
# month's budget" is one rule and it must not be spelled 1.0 in three places.
BASELINE_MULTIPLIER = 1.0

# The money-weighted return's solver: a fixed iteration count over a fixed bracket (docstring
# clause 7). 200 halvings take the bracket ``10.0 - (-0.9999)`` to below ``1e-60``, which is far
# past float64's resolution, so the answer is the exact root of the bracket's arithmetic rather
# than a tolerance anyone has to tune. The lower bound keeps ``1 + r`` positive; the upper bound is
# well above any annual rate a market series can produce.
MWR_ITERATIONS = 200
MWR_MIN_RATE = -0.9999
MWR_MAX_RATE = 10.0

# The warning vocabulary. ``BacktestResult.warnings`` is a ``tuple[str, ...]``, so a renderer can
# only match on text: pinning the three shapes here is what stops phase 7 chasing drifting prose —
# the same discipline ``series.WARNING_FLAG_TEMPLATE`` states.
WARNING_IN_SAMPLE = "in-sample: the rule was read from the same history it is backtested on"
WARNING_ASSUMPTIONS_TEMPLATE = (
    "assumptions: fees {fee_rate:.2%} of the traded amount, slippage {slippage_rate:.2%}, "
    "cash at {cash_return:.2%} a year, no tax modelled"
)
WARNING_UNMEASURED_PACE_TEMPLATE = (
    "pace read as of {as_of} is not measurable; the fixed {multiplier:g}x budget was invested"
)
WARNING_VIEW_WINDOW_TEMPLATE = (
    "the view's display window ({start} to {end}) is ignored: the backtest ran over {span_start} "
    "to {span_end}"
)


@dataclass(frozen=True)
class BacktestAssumptions:
    """The terms a backtest runs on, echoed by every result (plan §6.4, docstring clause 10).

    Every default is the honest one: no fee, no slippage, no tax, cash at 0 % — so a curve with no
    assumptions stated is a curve with no costs, and the warning line beside it says so out loud.
    ``lump_sum_amount`` is declared here and unused until M7 so that the record does not have to be
    re-opened by the next milestone; a caller may set it today and it will change nothing.

    ``tax_rate`` exists only to be refused when non-zero (plan D12): the project's non-goals forbid
    tax-lot accounting, so a positive rate could only produce a number that is not the owner's tax.
    Keeping the field — rather than omitting it — means "this backtest models no tax" is a stated
    assumption a caller can see, and an attempt to model one fails where it is made.

    Raises
    ------
    ValueError
        ``tax_rate`` is anything but ``0.0``; ``fee_rate``, ``slippage_rate`` or ``cash_return`` is
        negative; ``monthly_amount`` or ``lump_sum_amount`` is not positive; any of them is a
        ``bool`` or not finite; or ``fill`` is not ``"daily_close"``.

    """

    monthly_amount: float = 200.0
    lump_sum_amount: float = 10_000.0
    fee_rate: float = 0.0
    slippage_rate: float = 0.0
    tax_rate: float = 0.0
    cash_return: float = 0.0
    fill: Literal["daily_close"] = "daily_close"

    def __post_init__(self) -> None:
        """Refuse a set of terms this project will not model (docstring clause 10, plan D12)."""
        for name, value in (
            ("monthly_amount", self.monthly_amount),
            ("lump_sum_amount", self.lump_sum_amount),
            ("fee_rate", self.fee_rate),
            ("slippage_rate", self.slippage_rate),
            ("tax_rate", self.tax_rate),
            ("cash_return", self.cash_return),
        ):
            _require_finite(name, value)
        if self.tax_rate != 0.0:
            raise ValueError(
                "no tax is modelled (the project's non-goals forbid tax-lot accounting), so "
                f"tax_rate must be 0.0, got {self.tax_rate!r}; a non-zero rate could only produce "
                "a number that is not the owner's tax"
            )
        for name, value in (
            ("monthly_amount", self.monthly_amount),
            ("lump_sum_amount", self.lump_sum_amount),
        ):
            if value <= 0.0:
                raise ValueError(f"{name} must be strictly positive, got {value!r}")
        for name, value in (
            ("fee_rate", self.fee_rate),
            ("slippage_rate", self.slippage_rate),
            ("cash_return", self.cash_return),
        ):
            if value < 0.0:
                raise ValueError(f"{name} must be zero or positive, got {value!r}")
        if self.fill != "daily_close":
            raise ValueError(f"fill must be 'daily_close', got {self.fill!r}")


@dataclass(frozen=True)
class Ledger:
    """The plan's money: units held, cash held, and the rates a trade and a deposit move it at.

    The one piece of arithmetic both modes share (docstring clause 2). Every method returns a new
    ledger rather than mutating this one, so a caller cannot hold a half-traded position by
    accident and a test can assert an intermediate ledger without copying it first.

    ``fee_rate + slippage_rate`` is deducted from the traded amount in :meth:`buy` and
    :meth:`sell` and nowhere else, which is what makes "what a trade costs" answerable by reading
    one property. ``cash_return`` accrues on cash between observations through :meth:`accrue`, and
    at ``0.0`` it is an exact no-op — arithmetic that must not move the numbers when it is off.
    """

    units: float = 0.0
    cash: float = 0.0
    fee_rate: float = 0.0
    slippage_rate: float = 0.0
    cash_return: float = 0.0

    @classmethod
    def from_assumptions(cls, assumptions: BacktestAssumptions) -> Ledger:
        """Return an empty ledger carrying ``assumptions``' three rates (docstring clause 2).

        The rates are copied rather than looked up per trade because the ledger is the object that
        knows what a trade costs; an assumption edited after the plan started must not retcon a
        trade that already happened.
        """
        return cls(
            fee_rate=assumptions.fee_rate,
            slippage_rate=assumptions.slippage_rate,
            cash_return=assumptions.cash_return,
        )

    @property
    def trade_cost(self) -> float:
        """Return the fraction of a traded amount that the trade costs (docstring clause 2)."""
        return self.fee_rate + self.slippage_rate

    def deposit(self, *, amount: float) -> Ledger:
        """Return this ledger with ``amount`` added to cash — a contribution, not a trade.

        No fee is charged: a contribution is money arriving from outside the portfolio, and charging
        it a trade cost would price something nobody traded.

        Raises
        ------
        ValueError
            ``amount`` is negative or not finite.

        """
        _require_finite("deposit amount", amount)
        if amount < 0.0:
            raise ValueError(f"cannot deposit a negative amount, got {amount!r}")
        return replace(self, cash=self.cash + amount)

    def buy(self, *, price: float, amount: float) -> Ledger:
        """Return this ledger after spending ``amount`` of cash on units at ``price``.

        ``amount`` is what leaves cash and what the trade cost is charged on; the units received are
        ``(amount - amount * trade_cost) / price``, so a ``1 %`` fee on ``$100`` at ``$100`` buys
        ``0.99`` units rather than charging the fee from somewhere outside the plan.

        Raises
        ------
        ValueError
            ``price`` is not finite and strictly positive, ``amount`` is negative or not finite, or
            ``amount`` exceeds the cash on hand — the plan may not go short, and the caller's
            ``min(budget * multiplier, cash)`` is what keeps this unreachable (docstring clause 5).

        """
        _require_price(price)
        _require_finite("buy amount", amount)
        if amount < 0.0:
            raise ValueError(f"cannot buy a negative amount, got {amount!r}")
        if amount > self.cash:
            raise ValueError(
                f"cannot spend {amount!r} on units with only {self.cash!r} in cash: "
                "the budget rule must cap the spend at the cash on hand"
            )
        received = amount - amount * self.trade_cost
        return replace(self, units=self.units + received / price, cash=self.cash - amount)

    def sell(self, *, price: float, units: float) -> Ledger:
        """Return this ledger after selling ``units`` at ``price``, net of the trade cost.

        The mirror of :meth:`buy`: the proceeds are ``units * price * (1 - trade_cost)`` and they
        land in cash, so a round trip at one price loses exactly the two costs and nothing else.
        Unused by the contributions mode — M7's sell rule is the caller (plan D11) — but declared
        here because the ledger is the one place a trade's arithmetic lives, and a mode that grew
        its own ``sell`` would be the second copy this design exists to prevent.

        Raises
        ------
        ValueError
            ``price`` is not finite and strictly positive, ``units`` is negative or not finite, or
            ``units`` exceeds the units held.

        """
        _require_price(price)
        _require_finite("sell units", units)
        if units < 0.0:
            raise ValueError(f"cannot sell a negative number of units, got {units!r}")
        if units > self.units:
            raise ValueError(f"cannot sell {units!r} units while holding only {self.units!r}")
        proceeds = units * price * (1.0 - self.trade_cost)
        return replace(self, units=self.units - units, cash=self.cash + proceeds)

    def accrue(self, *, days: int) -> Ledger:
        """Return this ledger with ``days`` of ``cash_return`` applied to its cash.

        Annual rate, calendar days, compounded once per call: ``cash * (1 + r)^(days/365.25)`` — the
        same annualisation :mod:`app.analysis.metrics` uses, so "0 % a year" and "the plan holds no
        cash" are the only two ways the balance stands still. ``0.0`` is an exact no-op rather than
        a rounding operation that happens to be close to one (docstring clause 2).

        Raises
        ------
        ValueError
            ``days`` is negative: time does not run backwards between observations, and a negative
            span is a caller's index bug rather than a data finding.

        """
        if days < 0:
            raise ValueError(f"cannot accrue a negative number of days, got {days!r}")
        if days == 0 or self.cash_return == 0.0 or self.cash == 0.0:
            return self
        growth = (1.0 + self.cash_return) ** (days / DAYS_PER_YEAR)
        return replace(self, cash=self.cash * growth)

    def invested(self, *, price: float) -> float:
        """Return the market value of the units held at ``price``, excluding cash."""
        return self.units * price

    def value(self, *, price: float) -> float:
        """Return the plan's total value at ``price``: units at market plus cash."""
        return self.invested(price=price) + self.cash


@dataclass(frozen=True)
class BacktestSummary:
    """One plan's numbers beside the baseline's, field for field (plan §6.4).

    Every rule-side field has a ``baseline_`` twin for the ones that can differ, so a renderer never
    has to fetch the second result to print the comparison. ``total_contributed`` and its twin are
    both present and must be equal — the invariant :func:`run_contributions` enforces — because a
    reader asking "did the two plans get the same money?" should be able to see the answer rather
    than infer it.

    ``cash_value`` and ``invested_value`` are the last observation's split of ``final_value``; on a
    contributions run a non-zero ``cash_value`` is budget-matching working, not a leak (docstring
    clause 6). ``rule_moves`` counts rule-driven trades rather than decision points (clause 9), and
    ``time_in_market`` is the mean exposure over the portfolio's life (clause 8).
    """

    final_value: float
    baseline_final_value: float
    total_contributed: float
    baseline_total_contributed: float
    money_weighted_return: float | None
    baseline_money_weighted_return: float | None
    max_drawdown: float
    baseline_max_drawdown: float
    time_in_market: float
    baseline_time_in_market: float
    rule_moves: int
    cash_value: float
    invested_value: float


@dataclass(frozen=True)
class BacktestResult:
    """One backtest: its terms, its two curves and the summary that compares them (plan §6.4).

    ``rule_curve`` and ``baseline_curve`` are total values — units at market plus cash — indexed by
    the series' own observations, so a chart can plot them against the prices they came from and
    ``len(curve) == len(series.index)`` always holds. They are pandas objects, so this record is
    neither hashable nor comparable with ``==``, exactly as
    :class:`~app.analysis.series.PriceSeries` documents; :class:`BacktestSummary` and
    :attr:`assumptions` are the parts that can be.

    ``in_sample`` is always ``True`` (plan D13): a backtest reads the rule off the history it then
    measures, and a field that could say otherwise would let a caller drop the label. ``warnings``
    carries it as text too, first, so the caveat survives into a report that only prints strings
    (docstring clause 10).
    """

    mode: BacktestMode
    series_id: str
    assumptions: BacktestAssumptions
    in_sample: bool
    rule_curve: pd.Series[float]
    baseline_curve: pd.Series[float]
    summary: BacktestSummary
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class _Decision:
    """One contribution: where it happens, what the plan invests, and the date its pace was read at.

    ``multiplier`` is the whole decision — the baseline's decisions carry
    :data:`BASELINE_MULTIPLIER` and the rule's carry the band's, so the two plans are one loop over
    one ledger with different numbers (docstring clauses 1 and 4).
    """

    position: int
    as_of: dt.date
    multiplier: float


@dataclass(frozen=True)
class _Calendar:
    """A plan's decisions and the dates whose pace read was not measurable (docstring clause 4)."""

    decisions: tuple[_Decision, ...]
    unmeasured: tuple[dt.date, ...]


@dataclass(frozen=True)
class _PlanRun:
    """What one pass of the ledger over the observations produced (docstring clauses 2 and 8)."""

    curve: pd.Series[float]
    exposures: tuple[float, ...]
    ledger: Ledger
    contributed: float
    moves: int


def money_weighted_return(
    flows: Sequence[tuple[dt.date, float]], *, iterations: int = MWR_ITERATIONS
) -> float | None:
    """Return the annualised IRR of ``flows``, or ``None`` when there is no rate to report.

    ``flows`` pairs a date with a signed cash flow — contributions negative, the terminal value
    positive — and the answer is the ``r`` satisfying
    ``Σ cfᵢ / (1 + r)^(tᵢ/DAYS_PER_YEAR) = 0`` with ``t`` in calendar days from the earliest flow.
    That is the definition of a money-weighted return: the constant rate at which the plan's own
    money grew, given when it went in and when it came out.

    Solved by :data:`MWR_ITERATIONS` bisections of the bracket ``(MWR_MIN_RATE, MWR_MAX_RATE)``
    (docstring clause 7): deterministic, reproducible and free of any tolerance to tune. A bracket
    whose ends agree in sign contains no root this method can find — all contributions, all
    withdrawals, or every flow on one date, where the NPV curve is flat — and the honest answer
    there is ``None`` rather than a plausible number.

    On a single contribution and a terminal value the answer equals
    :func:`app.analysis.metrics.cagr` on that pair to within float noise, which is the test that
    ties this solver to phase 3's (docstring clause 7).

    Raises
    ------
    ValueError
        ``iterations`` is less than 1 (a caller error), or a flow's date or amount is unusable — a
        non-finite amount, or a flow dated before the earliest one, which no date arithmetic can
        express as a positive elapsed span.

    """
    if iterations < 1:
        raise ValueError(f"iterations must be at least 1, got {iterations!r}")
    if len(flows) < 2:
        # One flow is a sum with no rate in it: nothing was held for any length of time.
        return None

    for day, amount in flows:
        if isinstance(amount, bool) or not math.isfinite(amount):
            raise ValueError(f"cash flow on {day.isoformat()} is not a finite number: {amount!r}")
    start = min(day for day, _ in flows)
    spans = [(day - start).days for day, _ in flows]
    if any(span < 0 for span in spans):
        # Unreachable: ``start`` is the minimum, and the loop reads its own arithmetic rather than
        # trusting that; a negative exponent would silently invert the discounting.
        raise ValueError("a cash flow is dated before the earliest flow")
    if max(spans) == 0:
        # Every flow on one date, so the NPV does not depend on ``r`` at all.
        return None

    def npv(rate: float) -> float:
        """Return the discounted sum of the flows at ``rate`` (docstring clause 7)."""
        return math.fsum(
            amount / (1.0 + rate) ** (span / DAYS_PER_YEAR)
            for (_, amount), span in zip(flows, spans, strict=True)
        )

    low, high = MWR_MIN_RATE, MWR_MAX_RATE
    npv_low, npv_high = npv(low), npv(high)
    if npv_low == 0.0:
        return low
    if npv_high == 0.0:
        return high
    if (npv_low > 0.0) == (npv_high > 0.0):
        # No sign change: no root inside the bracket. Deliberately not a widened search, which
        # would report a rate the flows do not describe.
        return None

    for _ in range(iterations):
        middle = (low + high) / 2.0
        npv_middle = npv(middle)
        if npv_middle == 0.0:
            return middle
        if (npv_middle > 0.0) == (npv_low > 0.0):
            low, npv_low = middle, npv_middle
        else:
            high = middle
    return (low + high) / 2.0


def decision_positions(index: pd.DatetimeIndex, *, start: dt.date | None = None) -> tuple[int, ...]:
    """Return the position of the first observation in each calendar month at or after ``start``.

    The contribution calendar (docstring clause 3), written the plain way rather than through
    ``resample``: walk the index once, keep the first observation of each ``(year, month)``, and
    drop the months that begin before ``start``. The result is **positions**, not dates, so the
    caller trades at exactly the observation the calendar chose — a calendar of dates would have to
    be searched back into the index and could land on a different bar.

    ``start`` filters *months*, not observations: a start in the middle of a month skips that month
    rather than contributing a partial one, which is what keeps every month's budget identical and
    ``total_contributed`` a whole multiple of ``monthly_amount``.

    An empty or unsorted index is not policed here — :class:`~app.analysis.series.PriceSeries`
    guarantees the sorted, unique index this assumes, and its builder is the one place that promise
    is made.
    """
    chosen: list[int] = []
    seen: set[tuple[int, int]] = set()
    for position, stamp in enumerate(index):
        day = pd.Timestamp(stamp).date()
        key = (day.year, day.month)
        if key in seen:
            continue
        seen.add(key)
        if start is not None and day < start:
            continue
        chosen.append(position)
    return tuple(chosen)


def run_contributions(
    series: PriceSeries,
    *,
    view: SeriesView,
    thresholds: ResolvedThresholds,
    assumptions: BacktestAssumptions,
    start: dt.date | None = None,
) -> BacktestResult:
    """Run the budget-matched contributions plan against a fixed-pace baseline (plan §6.4).

    One loop over the observations, one :class:`Ledger`, and a decision on the first observation of
    each calendar month: deposit ``monthly_amount``, read the buy pace **as of that date** through
    :func:`~app.analysis.pace.read_pace` (the prefix-based door, never the ``as_of``-less engine —
    plan D14), and invest ``min(monthly_amount * multiplier, cash)``. The baseline is the same loop
    with :data:`BASELINE_MULTIPLIER` for every decision, so the two plans differ in exactly one
    number per month and in nothing else.

    The pace is read once per decision and never again, so the read cannot see an observation after
    its own date (docstring clause 3). The curves are total value at every observation, so the days
    between decisions are in the result rather than interpolated away.

    ``view`` reaches only the warning about a display window that would have hidden observations the
    plan used (docstring clause 11); ``start`` is this run's own window and is not taken from it.

    Returns
    -------
    BacktestResult
        ``mode="contributions"``, both curves, the paired summary and the warnings, which always
        begin with the in-sample line followed by the assumptions line (docstring clause 10).

    Raises
    ------
    ValueError
        ``start`` leaves no month to contribute in (it is after the last month-first observation),
        ``assumptions`` refuses its terms, or the pace read refuses a date — unreachable from here,
        because every decision date is an observation date (docstring clause 3).

    RuntimeError
        The two plans' ``total_contributed`` differ, which by construction they cannot; the check
        exists so that a future edit to the calendar or the ledger fails loudly here rather than
        producing a comparison of two differently funded portfolios (docstring clause 1).

    """
    positions = decision_positions(series.index, start=start)
    if not positions:
        last = pd.Timestamp(series.index[-1]).date()
        raise ValueError(
            f"{series.meta.id}: start {start.isoformat() if start else 'None'} leaves no month to "
            f"contribute in; the last observation is {last.isoformat()}"
        )

    rule_calendar = _rule_calendar(series, thresholds=thresholds, positions=positions)
    baseline_calendar = _fixed_calendar(series, positions=positions)

    rule_run = _run_plan(series, assumptions=assumptions, decisions=rule_calendar.decisions)
    baseline_run = _run_plan(series, assumptions=assumptions, decisions=baseline_calendar.decisions)
    if rule_run.contributed != baseline_run.contributed:
        raise RuntimeError(
            "the rule plan and the baseline must contribute the same total, got "
            f"{rule_run.contributed!r} and {baseline_run.contributed!r}: budget-matching "
            "(plan D10) is what makes their final values comparable"
        )

    first_position = positions[0]
    last_price = float(series.values.iloc[-1])
    summary = BacktestSummary(
        final_value=float(rule_run.curve.iloc[-1]),
        baseline_final_value=float(baseline_run.curve.iloc[-1]),
        total_contributed=rule_run.contributed,
        baseline_total_contributed=baseline_run.contributed,
        money_weighted_return=_plan_money_weighted_return(
            series, assumptions=assumptions, decisions=rule_calendar.decisions, final=rule_run
        ),
        baseline_money_weighted_return=_plan_money_weighted_return(
            series,
            assumptions=assumptions,
            decisions=baseline_calendar.decisions,
            final=baseline_run,
        ),
        max_drawdown=_max_drawdown(rule_run.curve, first_position=first_position),
        baseline_max_drawdown=_max_drawdown(baseline_run.curve, first_position=first_position),
        time_in_market=_time_in_market(rule_run.exposures, first_position=first_position),
        baseline_time_in_market=_time_in_market(
            baseline_run.exposures, first_position=first_position
        ),
        rule_moves=rule_run.moves,
        cash_value=rule_run.ledger.cash,
        invested_value=rule_run.ledger.invested(price=last_price),
    )
    return BacktestResult(
        mode="contributions",
        series_id=series.meta.id,
        assumptions=assumptions,
        in_sample=True,
        rule_curve=rule_run.curve,
        baseline_curve=baseline_run.curve,
        summary=summary,
        warnings=_warnings(
            assumptions=assumptions,
            view=view,
            series=series,
            unmeasured=rule_calendar.unmeasured,
        ),
    )


def _rule_calendar(
    series: PriceSeries, *, thresholds: ResolvedThresholds, positions: Sequence[int]
) -> _Calendar:
    """Read the pace at every decision date and turn each band into its multiplier (clause 4).

    One read per decision, each through :func:`~app.analysis.pace.read_pace` with ``as_of`` set to
    the decision's own date, so the prefix discipline is the pace module's and this module cannot
    look ahead even by accident (plan D14). A read that is not measurable falls back to
    :data:`BASELINE_MULTIPLIER` and its date is collected for the warnings: the plan still invests
    the month's budget, because "I could not read the pace" is not a trading decision.
    """
    decisions: list[_Decision] = []
    unmeasured: list[dt.date] = []
    for position in positions:
        as_of = pd.Timestamp(series.index[position]).date()
        read = read_pace(series.values, thresholds=thresholds, as_of=as_of)
        if read.band is None:
            unmeasured.append(as_of)
            multiplier = BASELINE_MULTIPLIER
        else:
            multiplier = CONTRIBUTION_MULTIPLIERS[read.band]
        decisions.append(_Decision(position=position, as_of=as_of, multiplier=multiplier))
    return _Calendar(decisions=tuple(decisions), unmeasured=tuple(unmeasured))


def _fixed_calendar(series: PriceSeries, *, positions: Sequence[int]) -> _Calendar:
    """Return the baseline's decisions: the same months, every multiplier ``1.0`` (clause 1).

    Built from the rule calendar's *positions* rather than by a second walk of the index, so the
    two plans cannot drift into different calendars — the one thing budget-matching must not allow.
    Nothing is unmeasured here, because nothing is read.
    """
    return _Calendar(
        decisions=tuple(
            _Decision(
                position=position,
                as_of=pd.Timestamp(series.index[position]).date(),
                multiplier=BASELINE_MULTIPLIER,
            )
            for position in positions
        ),
        unmeasured=(),
    )


def _run_plan(
    series: PriceSeries, *, assumptions: BacktestAssumptions, decisions: Sequence[_Decision]
) -> _PlanRun:
    """Walk the observations once, applying ``decisions``' multipliers through one ledger.

    The order inside an observation is deliberate: accrue the cash held over the gap since the
    previous observation, then deposit this month's budget, then trade. Accruing *before* the
    deposit is what makes a contribution earn nothing on the day it arrives; trading after the
    deposit is what makes the budget financeable.

    Two curves come out of the one walk — total value at every observation, and the exposure
    ``invested / total`` at every observation — because both are computed from the same ledger and
    recomputing either afterwards would be a second copy of the arithmetic (docstring clause 8).
    """
    prices = series.values
    multiplier_at = {decision.position: decision.multiplier for decision in decisions}
    ledger = Ledger.from_assumptions(assumptions)
    curve: list[float] = []
    exposures: list[float] = []
    contributed = 0.0
    moves = 0
    previous: dt.date | None = None

    for position in range(len(prices)):
        day = pd.Timestamp(series.index[position]).date()
        price = float(prices.iloc[position])
        if previous is not None:
            ledger = ledger.accrue(days=(day - previous).days)
        previous = day

        multiplier = multiplier_at.get(position)
        if multiplier is not None:
            budget = assumptions.monthly_amount
            contributed += budget
            ledger = ledger.deposit(amount=budget)
            # The budget rule (docstring clause 5): the month's multiplier may want more than the
            # plan holds, so the spend is capped at the cash on hand rather than borrowed.
            ledger = ledger.buy(price=price, amount=min(budget * multiplier, ledger.cash))
            if multiplier != BASELINE_MULTIPLIER:
                moves += 1

        total = ledger.value(price=price)
        curve.append(total)
        exposures.append(ledger.invested(price=price) / total if total > 0.0 else 0.0)

    return _PlanRun(
        curve=pd.Series(
            curve,
            index=pd.DatetimeIndex(series.index, name=series.index.name),
            dtype="float64",
            name="total_value",
        ),
        exposures=tuple(exposures),
        ledger=ledger,
        contributed=contributed,
        moves=moves,
    )


def _plan_money_weighted_return(
    series: PriceSeries,
    *,
    assumptions: BacktestAssumptions,
    decisions: Sequence[_Decision],
    final: _PlanRun,
) -> float | None:
    """Return the plan's IRR: every contribution out, the final value back in (plan §6.4).

    The terminal flow is the *last observation's* total value, dated the last observation's date, so
    the rate covers the whole span the plan was held rather than the span it was contributed over.
    A plan whose final value is ``0.0`` therefore has no sign change and reports ``None`` — the
    honest answer when the money did not come back.
    """
    terminal_day = pd.Timestamp(series.index[-1]).date()
    flows = [(decision.as_of, -assumptions.monthly_amount) for decision in decisions]
    flows.append((terminal_day, float(final.curve.iloc[-1])))
    return money_weighted_return(flows)


def _max_drawdown(curve: pd.Series[float], *, first_position: int) -> float:
    """Return the deepest fall of the plan's total value, from its first decision on (clause 8).

    :func:`app.analysis.episodes.drawdown`'s own curve, minimised — the phase-3 arithmetic rather
    than a restatement of ``value / cummax - 1`` — over the observations at or after the first
    contribution, because a curve that predates the portfolio is a run of zeros and its cumulative
    maximum is zero.
    """
    return float(drawdown(curve.iloc[first_position:]).min())


def _time_in_market(exposures: Sequence[float], *, first_position: int) -> float:
    """Return the mean share of the plan's value that was in the market (clause 8).

    A value-weighted exposure rather than a day count: it is ``1.0`` for a plan that holds no cash
    and moves exactly when the rule moves money, which is what makes it a check on the rule rather
    than a restatement of the calendar. Measured over the portfolio's life — from the first decision
    — for :func:`_max_drawdown`'s reason.
    """
    window = exposures[first_position:]
    return math.fsum(window) / len(window)


def _warnings(
    *,
    assumptions: BacktestAssumptions,
    view: SeriesView,
    series: PriceSeries,
    unmeasured: Sequence[dt.date],
) -> tuple[str, ...]:
    """Return the caveats a result cannot be printed without (docstring clause 10).

    In-sample first and the terms second, always, so a reader who scans one line sees the label and
    a reader who scans two sees the label and what the curve cost. Everything after that is
    conditional and in date order, so two runs whose data agrees render identically.
    """
    warnings = [
        WARNING_IN_SAMPLE,
        WARNING_ASSUMPTIONS_TEMPLATE.format(
            fee_rate=assumptions.fee_rate,
            slippage_rate=assumptions.slippage_rate,
            cash_return=assumptions.cash_return,
        ),
    ]
    window = _view_window_warning(view, series)
    if window is not None:
        warnings.append(window)
    warnings.extend(
        WARNING_UNMEASURED_PACE_TEMPLATE.format(
            as_of=day.isoformat(), multiplier=BASELINE_MULTIPLIER
        )
        for day in unmeasured
    )
    return tuple(warnings)


def _view_window_warning(view: SeriesView, series: PriceSeries) -> str | None:
    """Return the "display window ignored" line, or ``None`` when there is nothing to say.

    Only emitted when the view's window would actually have excluded observations this run used
    (docstring clause 11). A caller that has already windowed its series — M8's CLI does, through
    ``build_series`` — therefore gets no warning about a window that was applied upstream, which is
    the difference between a caveat and a false alarm.
    """
    first = pd.Timestamp(series.index[0]).date()
    last = pd.Timestamp(series.index[-1]).date()
    if (view.start is None or view.start <= first) and (view.end is None or view.end >= last):
        return None
    return WARNING_VIEW_WINDOW_TEMPLATE.format(
        start=view.start.isoformat() if view.start is not None else first.isoformat(),
        end=view.end.isoformat() if view.end is not None else last.isoformat(),
        span_start=first.isoformat(),
        span_end=last.isoformat(),
    )


def _require_finite(name: str, value: float) -> None:
    """Refuse a ``bool`` or a non-finite number, naming it (the discipline ``rules`` keeps).

    A ``bool`` is refused explicitly even though Python treats it as an ``int``: ``True`` as a
    monthly amount would otherwise deposit one currency unit, which is a JSON ``true`` silently
    funding a plan.
    """
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, not a bool")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")


def _require_price(price: float) -> None:
    """Refuse a price that is not a finite, strictly positive number (the ledger's only input).

    A price is a divisor in every trade, so a zero or a ``NaN`` here would not produce a wrong
    number — it would produce an infinity that propagates into every later observation, which phase
    7 could not explain.
    """
    _require_finite("price", price)
    if price <= 0.0:
        raise ValueError(f"price must be strictly positive, got {price!r}")
