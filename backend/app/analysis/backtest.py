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

   **The discounted sum is evaluated in log space, and that is a repair rather than a preference.**
   Written directly, ``cf / (1 + r)**(span/DAYS_PER_YEAR)`` dies on this project's own longest
   series: at ``MWR_MIN_RATE``'s ``-0.9999`` a 78-year span already gives ``(1 + r)**78`` =
   ``1e-312`` and a 79-year span underflows to ``0.0``, so the reciprocal is ``inf`` and ``fsum``
   refuses with ``OverflowError: intermediate overflow in fsum``. The committed ``sp500`` holds
   98.9 years, so the full-history contributions run — the very run M8's acceptance test hand-checks
   — could not complete. The fix keeps the *quantity* and changes only the arithmetic: each term is
   ``log|cf| - (span/DAYS_PER_YEAR)·log1p(r)``, the largest such log is subtracted from every term
   (a positive scale factor, so the sign structure and the zero set are untouched), and the signed
   ``exp``s are summed with ``fsum``. Nothing overflows, the answer is bit-identical on the flows
   the old form could evaluate (asserted on the 40-year case and on the ``cagr`` anchor), and the
   ``None`` cases are the ones above. Two details are load-bearing: a **zero-amount flow is
   dropped**
   — ``log(0)`` is a domain error, and a lump-sum sale decision legitimately carries ``amount=0.0``
   (clause 12) — and an all-zero set evaluates to ``0.0``, which keeps the "no root" answer the old
   form gave.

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

11. **The view is a display setting for the contributions mode and a live input for the lump-sum
    one.** The buy pace engine takes a bare ``pd.Series``; nothing in the contributions loop
    resolves a crash definition, so there ``view`` reaches only the window warning of decision 10.
    The lump-sum mode is different: its decisions are sell-urgency reads, and
    :func:`~app.analysis.pace.read_urgency` resolves the crash input through the view's ``crash``
    kind, ``crash_threshold`` and ``volatility_k``. Both modes are therefore callable with the same
    keyword arguments — which is what lets M8 write one call site — while the value differs because
    the question does.

    ``start`` is the contributions backtest's own window and is not read from the view: a chart's
    window and a backtest's start are different questions, and one parameter cannot answer both.

12. **The sell-fraction table is four exact fractions of the units held, and it is not a notional.**
    ``hold 0.0``, ``trim_slowly 0.25``, ``trim_faster 0.5``, ``sell_all 1.0``, written as literals
    for decision 4's reason: each non-zero entry is an exact binary fraction, and ``sell_all``'s
    ``1.0`` times the units held is *exactly* those units, so
    :meth:`Ledger.sell`'s "cannot sell more than held" is unreachable rather than merely unlikely
    (plan §2.2). The fraction is taken of ``ledger.units`` and never of a money amount, because a
    fraction of value would have to be re-priced at the trade's own price and the two readings
    would drift apart.

    A consequence worth stating because it looks like a bug and is not: repeated trims leave a
    residue that never reaches zero. Eleven ``trim_slowly`` decisions keep ``0.75 ** 11`` of the
    original holding — a real, small, positive position. Only ``sell_all`` empties the ledger.

13. **An unmeasurable urgency read holds, and says so per date.** ``band is None`` falls back to
    :data:`BASELINE_URGENCY` — ``hold``, selling nothing — and the date joins the warnings, exactly
    as an unmeasurable *pace* read falls back to the baseline multiplier in decision 4. The
    asymmetry is the point: "I could not read the urgency" is emphatically not "sell everything",
    and a fallback that emptied the holding on a measurement failure would be the most expensive
    possible default. As with the pace read, this state is unreachable from
    :func:`~app.analysis.pace.read_urgency` on a non-empty prefix, so the tests reach it by
    ``monkeypatch``.

14. **A lump sum enters on the first observation at or after the requested date, and both modes are
    one loop over one ledger.** ``at`` is a request rather than a date the calendar may honour
    literally: before the series it invests at the first observation (``start``'s stance in decision
    3), between observations it invests at the next one (a plan cannot buy on a day the market did
    not trade), and after the last observation it is refused, naming that observation.

    Sale decisions are the month-first observations **strictly after** the entry, so the entry month
    is the entry and can never attempt a sale against an empty holding — prevented structurally
    rather than by a check. A lump sum entered in the final month therefore has no sale decision at
    all, and a bought-and-held result with ``rule_moves == 0`` is a legitimate answer rather than an
    error: unlike the contributions mode, nothing was left undone.

    Both modes are the same walk: :class:`_Decision` carries ``amount``, ``multiplier`` and
    ``sell_fraction``, so a contributions decision buys a fraction of a month's budget and a
    lump-sum decision sells a fraction of the holding, through one :class:`Ledger`. Neither mode
    has a budget-match check to make except the contributions one (decision 1): both lump-sum plans
    deposit ``lump_sum_amount`` exactly once, in the same decision, so their totals are equal by
    construction.

15. **The one-way sell rule is printed unconditionally, and the paired record is built in one
    place.** ``warnings`` is in-sample, then the terms, then — for every lump-sum result, whether or
    not a sale ever fired — the caveat that cash raised by a sale is never re-invested (plan D11).
    It is a property of the mode rather than of the run, so making it conditional would let a
    reader conclude that re-entry happened. The order is then the view's window and one line per
    unmeasurable read, in date order.

    :func:`_summary` builds all thirteen fields of :class:`BacktestSummary` from the two
    :class:`_PlanRun` objects, so "completes the record for both modes" is one construction rather
    than two that can drift. The mode-specific part is one argument: the observation the portfolio's
    life begins at — the first contribution's month, or the lump sum's entry — which is what
    drawdown and exposure are measured from (decision 8).

What this module deliberately does *not* do: re-entry after a sale (plan D11 — the rule is one-way
by decision, and the caveat above is how the limitation travels with the numbers); any threshold
resolution, validation or persistence (M1/M2 own those, and this module reads a resolved set);
rendering, caching or explaining any of it (M8 and phase 7). It reads no clock, opens no file and
touches no database — the plan §7 purity walk's deny-list — so a backtest can be driven from a
hand-built series and a test never needs a fixture from ``conftest.py``.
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
from app.analysis.pace import PaceBand, UrgencyBand, read_pace, read_urgency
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

# The fraction of the held units a sell-urgency band sells, per band (docstring clause 12). All
# three non-zero entries are exact binary fractions and the fourth is the identity on zero, which is
# what makes "sell a quarter of the holding" exact and "sell all of it" *exactly* the units held
# (``1.0 * units == units``), so ``Ledger.sell``'s "cannot sell more than held" stays unreachable
# rather than merely unlikely (plan §2.2).
LUMP_SUM_SELL_FRACTIONS: dict[UrgencyBand, float] = {
    "hold": 0.0,
    "trim_slowly": 0.25,
    "trim_faster": 0.5,
    "sell_all": 1.0,
}

# The band a sale decision falls back to when its urgency read is not measurable (docstring clause
# 13), and therefore the fraction it sells. ``hold`` rather than nothing or ``sell_all``:
# "I could not read the urgency" is emphatically not "sell everything" — the mirror of
# :data:`BASELINE_MULTIPLIER`, and for the same reason.
BASELINE_URGENCY: UrgencyBand = "hold"

# The money-weighted return's solver: a fixed iteration count over a fixed bracket (docstring
# clause 7). 200 halvings take the bracket ``10.0 - (-0.9999)`` to below ``1e-60``, which is far
# past float64's resolution, so the answer is the exact root of the bracket's arithmetic rather
# than a tolerance anyone has to tune. The lower bound keeps ``1 + r`` positive; the upper bound is
# well above any annual rate a market series can produce.
MWR_ITERATIONS = 200
MWR_MIN_RATE = -0.9999
MWR_MAX_RATE = 10.0

# Where the direct discount form stops being representable, in units of ``-log(discount)`` —
# i.e. the natural log of how many times the flow is divided down. ``exp(-700)`` is about the
# smallest float64 that still normalises, so a log-discount past that overflows the reciprocal and
# ``fsum`` refuses (docstring clause 7: measured as a 79-year span at ``MWR_MIN_RATE``). The direct
# form stays the primary path below the threshold, because it is the exact one at a rate of zero and
# it is what every landed answer was measured with.
LOG_SPACE_EXPONENT = 690.0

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
WARNING_UNMEASURED_URGENCY_TEMPLATE = (
    "urgency read as of {as_of} is not measurable; the holding was held (0% sold)"
)
WARNING_ONE_WAY_TEMPLATE = (
    "the sell rule is one-way: cash raised from a sale is never re-invested, so a sold holding "
    "stays sold"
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
    """One decision: where it happens, what it moves, and the date its rule was read at.

    The record is shared by both modes and says everything either of them needs: ``amount`` is what
    the plan is given at that observation (a month's budget, or the one lump sum), ``multiplier`` is
    what fraction of it the buy pace invests, and ``sell_fraction`` is what fraction of the *held
    units* the sell urgency sells. A contributions decision therefore carries a non-zero ``amount``
    and ``sell_fraction == 0.0``, and a lump-sum sale decision carries ``amount == 0.0`` and a
    non-zero ``sell_fraction`` — so one loop over one ledger serves both modes instead of a second
    ledger loop (docstring clauses 1, 12 and 14).

    Both new fields are plain floats with ``0.0`` defaults rather than ``float | None``: "this
    decision buys nothing" is a quantity of zero, not a missing quantity, and a three-way optional
    record is the kind of union mypy ``--strict`` fights over for no gain.
    """

    position: int
    as_of: dt.date
    multiplier: float
    amount: float = 0.0
    sell_fraction: float = 0.0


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
        """Return the discounted sum of the flows at ``rate``, in whichever space is representable.

        Two evaluations of one sum, and the choice is arithmetic rather than stylistic. Below
        :data:`LOG_SPACE_EXPONENT` units of log-discount the direct form is the *exact* one — at
        ``rate == 0.0`` every factor is exactly ``1.0``, so a fixture whose money in equals its
        money out sums to exactly zero — and it is the form every landed answer was measured with,
        so it stays the primary path with its results unchanged. Past that threshold the direct form
        cannot represent the discount factor at all: at ``MWR_MIN_RATE``'s ``-0.9999`` a 78-year
        span gives ``1e-312``, a 79-year span underflows to ``0.0``, the reciprocal is ``inf`` and
        ``fsum`` refuses with ``OverflowError``. Then, and only then, the sum is evaluated in log
        space (see :func:`_log_space_npv`).

        A zero-amount flow is dropped on both paths: it contributes nothing to the sum, ``log(0)``
        would be a domain error, and a lump-sum sale decision legitimately carries ``amount=0.0``
        (clause 12).
        """
        if max(spans) / DAYS_PER_YEAR * abs(math.log1p(rate)) > LOG_SPACE_EXPONENT:
            return _log_space_npv(flows, spans, rate)
        return math.fsum(
            amount / (1.0 + rate) ** (span / DAYS_PER_YEAR)
            for (_, amount), span in zip(flows, spans, strict=True)
            if amount != 0.0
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


def _log_space_npv(
    flows: Sequence[tuple[dt.date, float]], spans: Sequence[int], rate: float
) -> float:
    """Return the discounted sum of ``flows`` at ``rate``, evaluated without overflowing.

    The same sum :func:`money_weighted_return`'s direct form computes, rearranged so no intermediate
    can leave float64's range. Each term is
    ``log|cfᵢ| - (tᵢ/DAYS_PER_YEAR)·log1p(rate)``, and every term is then shifted by the largest
    before being exponentiated: the shift is a positive common factor, so the sum's sign and its
    zeros are exactly the direct form's while no individual ``exp`` can overflow or underflow to a
    hard zero that ``fsum`` would call an intermediate overflow.

    ``log1p`` rather than ``log(1 + rate)``: at a rate near zero — which the bisection visits right
    across its bracket — ``log1p`` keeps the precision that ``1 + rate`` has already lost, and
    ``rate`` is guaranteed above ``-1`` by :data:`MWR_MIN_RATE`.

    A zero-amount flow contributes nothing and is skipped: ``log(0)`` is a domain error, and a
    lump-sum sale decision legitimately carries ``amount=0.0`` (docstring clause 12). If every flow
    is zero the sum is ``0.0``, which is what the direct form returns too.
    """
    discount = math.log1p(rate)
    terms = [
        (math.copysign(1.0, amount), math.log(abs(amount)) - (span / DAYS_PER_YEAR) * discount)
        for (_, amount), span in zip(flows, spans, strict=True)
        if amount != 0.0
    ]
    if not terms:
        return 0.0
    scale = max(magnitude for _, magnitude in terms)
    return math.fsum(sign * math.exp(magnitude - scale) for sign, magnitude in terms)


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

    rule_calendar = _funded(
        _rule_calendar(series, thresholds=thresholds, positions=positions),
        amount=assumptions.monthly_amount,
    )
    baseline_calendar = _funded(
        _fixed_calendar(series, positions=positions), amount=assumptions.monthly_amount
    )

    rule_run = _run_plan(series, assumptions=assumptions, decisions=rule_calendar.decisions)
    baseline_run = _run_plan(series, assumptions=assumptions, decisions=baseline_calendar.decisions)
    if rule_run.contributed != baseline_run.contributed:
        raise RuntimeError(
            "the rule plan and the baseline must contribute the same total, got "
            f"{rule_run.contributed!r} and {baseline_run.contributed!r}: budget-matching "
            "(plan D10) is what makes their final values comparable"
        )

    first_position = positions[0]
    summary = _summary(
        series,
        rule_run,
        baseline_run,
        rule_decisions=rule_calendar.decisions,
        baseline_decisions=baseline_calendar.decisions,
        first_position=first_position,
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


def run_lump_sum(
    series: PriceSeries,
    *,
    view: SeriesView,
    thresholds: ResolvedThresholds,
    assumptions: BacktestAssumptions,
    at: dt.date,
) -> BacktestResult:
    """Run the one-way lump-sum sell rule against a buy-and-hold baseline (plan §6.4, D11).

    One amount goes in, once, at the first observation on or after ``at``; after that the plan only
    ever *sells*. At the first observation of each calendar month strictly after the entry,
    :func:`~app.analysis.pace.read_urgency` is read **as of that date** (the prefix door, never the
    ``as_of``-less engine — plan D14) and the band selects a fraction of the held units to move to
    cash through :data:`LUMP_SUM_SELL_FRACTIONS` (docstring clause 12). The cash is never
    re-invested: the rule is one-way by decision (plan D11), and that limitation is printed with the
    results rather than left for a reader to infer.

    The baseline is "buy and hold from the same date" — one decision, the same amount, the same
    date, with no sale ever — so the two plans differ in exactly the sell rule and in nothing else.

    Why the entry is "on or after" (docstring clause 14): ``at`` is a *request*, not a date the
    calendar may honour literally. An ``at`` before the series is the first observation, matching
    ``start``'s stance in :func:`run_contributions`; an ``at`` between two observations is the next
    one, because a plan cannot buy on a day the market did not trade; and an ``at`` after the last
    observation is refused, because there is no bar at which the money could go in.

    Sale decisions are the month-first observations **strictly after** the entry, so a sale can
    never be attempted against an empty holding: the entry month's decision *is* the entry, and it
    buys. A lump sum entered in the last month therefore has no sale decision at all, which is a
    legitimate bought-and-held result rather than an error.

    Returns
    -------
    BacktestResult
        ``mode="lump_sum"``, both curves, the paired summary and the warnings, which always begin
        with the in-sample line, the assumptions line and the one-way caveat (docstring clause 15).

    Raises
    ------
    ValueError
        ``at`` is after the last observation, ``assumptions`` refuses its terms, or an urgency read
        refuses its view's crash definition.

    """
    entry = _entry_position(series, at=at)
    rule_calendar = _lump_sum_calendar(
        series, view=view, thresholds=thresholds, assumptions=assumptions, entry=entry
    )
    baseline_calendar = _lump_sum_baseline_calendar(series, assumptions=assumptions, entry=entry)

    rule_run = _run_plan(series, assumptions=assumptions, decisions=rule_calendar.decisions)
    baseline_run = _run_plan(series, assumptions=assumptions, decisions=baseline_calendar.decisions)
    # No budget-match check here, unlike ``run_contributions``: both plans deposit
    # ``lump_sum_amount`` exactly once, in the same decision, so the equality is structural rather
    # than an invariant to enforce (docstring clause 14).

    summary = _summary(
        series,
        rule_run,
        baseline_run,
        rule_decisions=rule_calendar.decisions,
        baseline_decisions=baseline_calendar.decisions,
        first_position=entry,
    )
    return BacktestResult(
        mode="lump_sum",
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
            unmeasured=(),
            unmeasured_urgency=rule_calendar.unmeasured,
            one_way=True,
        ),
    )


def _entry_position(series: PriceSeries, *, at: dt.date) -> int:
    """Return the position of the first observation on or after ``at`` (docstring clause 14).

    ``searchsorted`` with ``side="left"`` on the normalised date is exactly "the first observation
    at or after ``at``", and it is the idiom :func:`app.analysis.peaks.window_start_positions`
    already uses. ``normalize`` makes a requested instant read as its own date, so a ``datetime``
    handed in where a ``date`` was wanted cannot slip into the next day.

    Two edges, both chosen rather than incidental: a position of ``0`` means ``at`` was before the
    series, which invests at the series' own first observation (the stance ``start`` takes in
    :func:`run_contributions`); a position at or past the end means ``at`` left no bar to invest at,
    which is refused and names the last observation — the mirror of "leaves no month to contribute
    in".
    """
    index = pd.DatetimeIndex(series.index)
    target = pd.Timestamp(at).normalize()
    position = int(index.searchsorted(target, side="left"))
    if position >= len(index):
        last = pd.Timestamp(index[-1]).date()
        raise ValueError(
            f"{series.meta.id}: at {target.date().isoformat()} is after the last observation, "
            f"{last.isoformat()}, so there is no observation to invest the lump sum at"
        )
    return position


def _lump_sum_calendar(
    series: PriceSeries,
    *,
    view: SeriesView,
    thresholds: ResolvedThresholds,
    assumptions: BacktestAssumptions,
    entry: int,
) -> _Calendar:
    """Read the urgency after the entry and turn each band into a sell fraction (clause 12).

    One read per sale decision, each through :func:`~app.analysis.pace.read_urgency` with ``as_of``
    set to the decision's own date, so the prefix discipline is the pace module's and this module
    cannot look ahead even by accident (plan D14). A read that is not measurable falls back to
    :data:`BASELINE_URGENCY` — ``hold``, selling nothing — and its date is collected for the
    warnings, because "I could not read the urgency" is emphatically not "sell everything".

    ``view`` reaches this read rather than the crash definition alone: ``read_urgency`` resolves the
    crash input through it, which is the reading docstring clause 11 always promised this mode would
    need.
    """
    entry_day = pd.Timestamp(series.index[entry]).date()
    decisions: list[_Decision] = [
        _Decision(
            position=entry,
            as_of=entry_day,
            multiplier=BASELINE_MULTIPLIER,
            amount=assumptions.lump_sum_amount,
        )
    ]
    unmeasured: list[dt.date] = []
    for position in decision_positions(series.index):
        if position <= entry:
            # The entry month is the entry: a sale here would sell an empty holding, so the
            # "strictly after" is structural rather than a guard against it (clause 14).
            continue
        as_of = pd.Timestamp(series.index[position]).date()
        read = read_urgency(series, view=view, thresholds=thresholds, as_of=as_of)
        if read.band is None:
            unmeasured.append(as_of)
            band = BASELINE_URGENCY
        else:
            band = read.band
        decisions.append(
            _Decision(
                position=position,
                as_of=as_of,
                multiplier=BASELINE_MULTIPLIER,
                sell_fraction=LUMP_SUM_SELL_FRACTIONS[band],
            )
        )
    return _Calendar(decisions=tuple(decisions), unmeasured=tuple(unmeasured))


def _lump_sum_baseline_calendar(
    series: PriceSeries, *, assumptions: BacktestAssumptions, entry: int
) -> _Calendar:
    """Return the lump-sum baseline: buy at the entry and hold, with no decision after it.

    "Buy and hold from the same date" (plan §6.4) is one decision and nothing else, so the baseline
    cannot drift into a second calendar the rule is compared against — the same reason
    :func:`_fixed_calendar` builds from the rule's own positions.
    """
    return _Calendar(
        decisions=(
            _Decision(
                position=entry,
                as_of=pd.Timestamp(series.index[entry]).date(),
                multiplier=BASELINE_MULTIPLIER,
                amount=assumptions.lump_sum_amount,
            ),
        ),
        unmeasured=(),
    )


def _last_price(series: PriceSeries) -> float:
    """Return the final observation's price, which the summary's split is valued at."""
    return float(series.values.iloc[-1])


def _summary(
    series: PriceSeries,
    rule: _PlanRun,
    baseline: _PlanRun,
    *,
    rule_decisions: Sequence[_Decision],
    baseline_decisions: Sequence[_Decision],
    first_position: int,
) -> BacktestSummary:
    """Return the paired record both modes return, field for field (plan §6.4, clause 10).

    One construction for two modes: the thirteen fields are the plan's own list, the ``baseline_``
    twins are filled from the second run rather than fetched later by a renderer, and
    ``first_position`` is the observation the portfolio's life begins at — the first contribution's
    month, or the lump sum's entry — so drawdown and exposure are measured over the plan's life and
    not over the leading run of zeros (clause 8). Deriving it here is what keeps the two modes from
    disagreeing about what a summary is.

    ``cash_value`` and ``invested_value`` are the last observation's split of the rule plan's final
    value; the baseline needs no split because its ``baseline_final_value`` is fully invested by
    construction. The two money-weighted returns are each plan's own flows, which is what makes the
    lump sum's a single deposit and the contributions plan's a calendar of them.
    """
    last_price = _last_price(series)
    return BacktestSummary(
        final_value=float(rule.curve.iloc[-1]),
        baseline_final_value=float(baseline.curve.iloc[-1]),
        total_contributed=rule.contributed,
        baseline_total_contributed=baseline.contributed,
        money_weighted_return=_plan_money_weighted_return(
            series, decisions=rule_decisions, final=rule
        ),
        baseline_money_weighted_return=_plan_money_weighted_return(
            series, decisions=baseline_decisions, final=baseline
        ),
        max_drawdown=_max_drawdown(rule.curve, first_position=first_position),
        baseline_max_drawdown=_max_drawdown(baseline.curve, first_position=first_position),
        time_in_market=_time_in_market(rule.exposures, first_position=first_position),
        baseline_time_in_market=_time_in_market(baseline.exposures, first_position=first_position),
        rule_moves=rule.moves,
        cash_value=rule.ledger.cash,
        invested_value=rule.ledger.invested(price=last_price),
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


def _funded(calendar: _Calendar, *, amount: float) -> _Calendar:
    """Return ``calendar`` with every decision's ``amount`` set to ``amount`` (clauses 1 and 14).

    The calendar builders are shared between the two modes, and a contributions calendar's funding
    is a property of the *run* (this month's budget) rather than of the date — so it is applied in
    one place, to both plans, after the reads. That also keeps
    :func:`_fixed_calendar`'s signature exactly as M6 pinned it, which a test monkeypatches to force
    the budget-mismatch refusal; growing that signature would have been a change to a landed
    contract for no gain.

    The unmeasured dates pass through untouched: funding a calendar has nothing to say about which
    reads failed.
    """
    return _Calendar(
        decisions=tuple(replace(decision, amount=amount) for decision in calendar.decisions),
        unmeasured=calendar.unmeasured,
    )


def _run_plan(
    series: PriceSeries, *, assumptions: BacktestAssumptions, decisions: Sequence[_Decision]
) -> _PlanRun:
    """Walk the observations once, applying ``decisions`` through one ledger (clauses 2, 5, 12).

    The order inside an observation is deliberate: accrue the cash held over the gap since the
    previous observation, then deposit this decision's amount, then buy, then sell. Accruing
    *before* the deposit is what makes a contribution earn nothing on the day it arrives; trading
    after the deposit is what makes the budget financeable.

    What a decision moves is read off the record rather than off the mode: ``amount`` is deposited
    whenever it is non-zero, ``amount * multiplier`` is invested up to the cash on hand,
    ``sell_fraction * units`` is sold whenever it is non-zero. A decision is a **move** when it does
    something the fixed-pace baseline would not have done — a multiplier other than
    :data:`BASELINE_MULTIPLIER`, or any sale at all (clause 9's rule, stated once for both modes).
    A lump sum's entry decision therefore counts as a move only when its multiplier is not ``1.0``,
    which by construction it always is.

    Two curves come out of the one walk — total value at every observation, and the exposure
    ``invested / total`` at every observation — because both are computed from the same ledger and
    recomputing either afterwards would be a second copy of the arithmetic (docstring clause 8).
    """
    prices = series.values
    decisions_at = {decision.position: decision for decision in decisions}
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

        decision = decisions_at.get(position)
        if decision is not None:
            moved = False
            if decision.amount != 0.0:
                contributed += decision.amount
                ledger = ledger.deposit(amount=decision.amount)
                # The budget rule (docstring clause 5): the multiplier may want more than the plan
                # holds, so the spend is capped at the cash on hand rather than borrowed.
                spend = min(decision.amount * decision.multiplier, ledger.cash)
                ledger = ledger.buy(price=price, amount=spend)
                moved = decision.multiplier != BASELINE_MULTIPLIER
            if decision.sell_fraction != 0.0:
                # A fraction of the *held units*, never of a notional: ``sell_all``'s ``1.0``
                # sells exactly what is held (clause 12), so the ledger's refusal is unreachable.
                sold = decision.sell_fraction * ledger.units
                ledger = ledger.sell(price=price, units=sold)
                # Only an actual sale is a move: a trim decision on a holding already sold out
                # trades nothing, and clause 9 counts trades rather than decision points.
                moved = moved or sold > 0.0
            if moved:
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
    decisions: Sequence[_Decision],
    final: _PlanRun,
) -> float | None:
    """Return the plan's IRR: every contribution out, the final value back in (plan §6.4).

    The terminal flow is the *last observation's* total value, dated the last observation's date, so
    the rate covers the whole span the plan was held rather than the span it was contributed over.
    A plan whose final value is ``0.0`` therefore has no sign change and reports ``None`` — the
    honest answer when the money did not come back.

    Each outflow is the decision's own ``amount`` rather than ``assumptions.monthly_amount``, so the
    solver works unchanged for a lump sum's single deposit of the whole amount (clause 14). A sale
    is deliberately *not* a flow: it moves money between two parts of the same portfolio, and an
    IRR that booked it as a withdrawal would credit the plan with money it never received.
    """
    terminal_day = pd.Timestamp(series.index[-1]).date()
    flows = [(decision.as_of, -decision.amount) for decision in decisions]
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
    unmeasured_urgency: Sequence[dt.date] = (),
    one_way: bool = False,
) -> tuple[str, ...]:
    """Return the caveats a result cannot be printed without (docstring clause 10 and 15).

    In-sample first and the terms second, always, so a reader who scans one line sees the label and
    a reader who scans two sees the label and what the curve cost. Then the mode's own
    unconditional caveat — the one-way sell rule, present in every lump-sum result whether or not a
    sale fired, because it is a property of the mode rather than of this run (plan D11) — then the
    view's window, then one conditional line per unmeasurable read, in date order. The order is
    fixed so a renderer can print the tuple as it stands and two runs whose data agrees render
    identically.
    """
    warnings = [
        WARNING_IN_SAMPLE,
        WARNING_ASSUMPTIONS_TEMPLATE.format(
            fee_rate=assumptions.fee_rate,
            slippage_rate=assumptions.slippage_rate,
            cash_return=assumptions.cash_return,
        ),
    ]
    if one_way:
        warnings.append(WARNING_ONE_WAY_TEMPLATE)
    window = _view_window_warning(view, series)
    if window is not None:
        warnings.append(window)
    warnings.extend(
        WARNING_UNMEASURED_PACE_TEMPLATE.format(
            as_of=day.isoformat(), multiplier=BASELINE_MULTIPLIER
        )
        for day in unmeasured
    )
    warnings.extend(
        WARNING_UNMEASURED_URGENCY_TEMPLATE.format(as_of=day.isoformat())
        for day in unmeasured_urgency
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
