"""The buy pace engine: four named inputs, a weighted score, five bands and the "why" breakdown.

A pace read answers one question — "how willing should a buyer be today?" — and answers it the only
way this project will accept: four named inputs, each with its current value, the threshold it was
compared against, the direction of that comparison, whether it fired and the weight it carries;
one integer-weighted sum over those flags; and one of five named bands. Every number a band was
derived from is in the payload, so phase 7 can explain a level without re-deriving it and a reader
can disagree with a threshold rather than with a verdict. Nine decisions are written down because
the code cannot explain them on its own, and each has a test in
``tests/test_analysis_pace.py``:

1. **Four inputs, one fixed order, one arithmetic.** The inputs are, in this order and no other,
   ``drawdown``, ``slope``, ``volatility_ratio`` and ``recovery`` — the description's own order, and
   the order an *insertion-ordered* tuple carries into M8's report (``metrics.CAGR_KEYS``' lesson:
   a reordered report is a report nobody can diff). The score is
   ``(Σ wᵢ·firedᵢ) / (Σ wᵢ over the known inputs)`` — one sum, no per-input special case (plan D5).
   Nothing here decides a weight: they arrive resolved from
   :mod:`app.analysis.rules`, which has already proven each is a positive whole number and that the
   four total :data:`app.analysis.rules.WEIGHT_TOTAL`.

2. **Each input's unit and comparison direction is stated once, here, because two of them are the
   opposite way round from what a reader assumes.**

   ====================  ================================  ============  ==========================
   input                 measured as                       compared      threshold
   ====================  ================================  ============  ==========================
   ``drawdown``          depth below peak, ``1 - v/peak``   ``at_least``  ``pace_drawdown``
   ``slope``             trailing 21-session log slope      ``at_least``  ``pace_slope``
   ``volatility_ratio``  21-session vs 252-session vol      ``at_most``   ``pace_volatility_ratio``
   ``recovery``          ``last value / all-time high``     ``at_most``   ``pace_recovery``
   ====================  ================================  ============  ==========================

   ``drawdown`` is reported as a **positive depth**, not as
   :func:`app.analysis.episodes.current_drawdown`'s signed ``≤ 0`` curve, because ``pace_drawdown``
   is a positive ``fraction``: a signed value would make ``at_least 0.10`` fire on nothing at all,
   or — with a sign slip — on everything. Depth is what a reader says out loud ("18 % off the
   high"), and it is the one spelling under which "at least the threshold" means what it says.
   ``recovery`` keeps the fraction direction the description gives it, so "at most 0.90" reads
   "still at least 10 % below the high".

3. **The score is normalised over the weights of the *known* inputs, and it is exactly a dyadic
   ``k/8`` only when all four are measurable.** With every input known the denominator is
   :data:`app.analysis.rules.WEIGHT_TOTAL` (eight), so every reachable score is ``0.0``, ``0.25``,
   ``0.5``, ``0.75`` or ``1.0`` — bit-exact, which is what makes a band boundary a value rather
   than a float lottery (plan §2.2). An unmeasurable input fires nothing and is left out of the
   denominator, so the score stays "how much of what I can see is rising": on three known inputs
   the denominator is six and a score of ``1/3`` is not dyadic. That is harmless for the band
   comparison and it is stated rather than glossed, because the exactness claim above is what a
   test can lean on and a partially measured read is what real short histories produce — bitcoin's
   first 252 sessions, in the committed bundle, are exactly this case.

4. **The five bands, the four cuts, and all sixteen flag combinations.** Band ``b`` is selected
   when ``score >= cut_b`` and the lowest band has the implicit cut ``-inf`` (plan D6, closed at the
   bottom). The cuts are ``pace_cut_1..4`` = ``0.125, 0.375, 0.625, 0.875`` resolved from
   :mod:`app.analysis.rules`, which also refuses a set that does not strictly increase. On the
   shipped equal weights the whole scale is this table, with the mask written in the fixed input
   order ``drawdown, slope, volatility_ratio, recovery``:

   ======  =====================================  =====  =========
   mask    fired inputs                            score  band
   ======  =====================================  =====  =========
   ``0000`` —                                       0.0   very_slow
   ``0001`` recovery                              0.25   slow
   ``0010`` volatility_ratio                      0.25   slow
   ``0011`` volatility_ratio, recovery             0.5   steady
   ``0100`` slope                                 0.25   slow
   ``0101`` slope, recovery                        0.5   steady
   ``0110`` slope, volatility_ratio                0.5   steady
   ``0111`` slope, volatility_ratio, recovery     0.75   fast
   ``1000`` drawdown                              0.25   slow
   ``1001`` drawdown, recovery                     0.5   steady
   ``1010`` drawdown, volatility_ratio             0.5   steady
   ``1011`` drawdown, volatility_ratio, recovery  0.75   fast
   ``1100`` drawdown, slope                        0.5   steady
   ``1101`` drawdown, slope, recovery             0.75   fast
   ``1110`` drawdown, slope, volatility_ratio     0.75   fast
   ``1111`` all four                               1.0   very_fast
   ======  =====================================  =====  =========

   Two consequences are recorded rather than papered over, because the plan's prose says something
   different and the plan's *defaults* are :mod:`app.analysis.rules`' landed ones (M1, already
   tested and pinned — retuning them is separate work with its own tests):

   * **Deep and still falling reads ``steady``, not the "slow" of plan §6.2.** ``drawdown`` and
     ``recovery`` fire together at the defaults, so deep-and-falling scores ``0.5`` — the same
     level as "at the high and rising", which fires ``slope`` and ``volatility_ratio``. The
     *relative* requirement the description states still holds and is tested: deep-and-falling
     scores strictly below deep-and-turned-up (``0.5`` against ``1.0``). The level is ``steady``
     because the cut that divides ``0.5`` from ``0.25`` is ``0.375`` and the four weights are equal.
   * **``drawdown`` and ``recovery`` are complements at the defaults, not two signals.** The
     running peak at the last observation *is* the all-time high, so
     ``recovery = 1 + current_drawdown`` identically, and ``pace_drawdown = 0.10`` with
     ``pace_recovery = 0.90`` is the same comparison from both ends. The two masks where one fires
     without the other therefore need an edited split (``pace_recovery = 0.5``, say) and are not
     reachable from price data at the shipped thresholds. This is why clause 9's seam exists and why
     the sixteen-row table above is asserted on the score-to-band arithmetic rather than on sixteen
     contrived series.

5. **``band_cut`` is the cut that selected the band, and it is ``None`` for ``very_slow`` and for an
   unmeasurable read.** ``very_slow``'s cut is the implicit ``-inf`` (clause 4), which is not a
   number a caller may store or print, so the field is ``None`` there rather than a fabricated
   ``-inf`` or the lowest cut. It follows that ``band_cut is None`` does *not* mean "no band": the
   ``band`` field answers that, and a test pins both readings.

6. **Four measurability states, and only one of them is an error.** *Fully measurable*: all four
   inputs known, score over eight. *Partially measurable*: at least one known, the score normalised
   over the known weights and a warning naming each unknown input — plan §2.7's stance, taken from
   :func:`app.analysis.episodes.episodes_by_volatility` ("not measurable" is not "no signal").
   *Not measurable*: no input known, so ``band`` and ``score`` are both ``None`` and the warnings
   name all four. This state exists for the seam and for M4/M5; it is **not reachable through
   :func:`buy_pace` on a non-empty series**, because ``drawdown`` and ``recovery`` are measurable
   from a single observation. *Refused*: an empty series raises :class:`ValueError`, the same
   caller-error refusal every phase-3 sibling makes — there is no observation to read a pace at,
   which is not a data finding.

7. **``as_of`` is the last observation's date, never today.** Nothing here reads a clock (plan D3),
   so a series that ends in 2019 reports the date it ends at: the
   :func:`~app.analysis.peaks.all_time_high` / :func:`~app.analysis.episodes.current_drawdown`
   convention, and the one that keeps a rendered read from claiming to be current. M5 adds the
   *parameter* ``as_of`` with the prefix slice that makes it causal; this milestone reads the last
   observation, so every input is a function of the whole series it is handed.

8. **``recent_slope`` is delegation, not a second fit.** It is
   ``metrics.linear_trend(values.iloc[-window:]).annualised_slope``, so the closed-form OLS on
   ``log(value)`` against calendar days, the positivity guard, the zero-span ``None``, the
   ``OverflowError`` guard and the ``exp(slope * DAYS_PER_YEAR) - 1`` annualisation all come from
   :mod:`app.analysis.metrics` unchanged — and "a full window equals ``linear_trend``'s own
   annualised slope" becomes a one-line test. The window is a count of **observations**
   (:data:`SLOPE_WINDOW` = 21, one trading month) and not the calendar window plan §6.2's sentence
   asks for: ``peaks.window_start_positions`` exists and is reused where a calendar year is the
   unit, but it takes ``years: int`` with :data:`app.analysis.peaks.MIN_WINDOW_YEARS` = 1, so a
   trailing observation count has no representation there. A 21-session read is the "still falling
   or has flattened or turned up" signal the description describes; a trailing-year slope would be
   a twelve-month statement and a much slower buy rule. An unfilled window is ``None`` — the
   warm-up, the same stance :func:`app.analysis.peaks.rolling_high` takes — as is a fixed window
   whose fit is unmeasurable, and ``window < 2`` is refused because a line through one point has no
   slope.

9. **``pace_read_from_inputs`` is the public score-to-band seam.** It takes four :class:`RuleInput`
   values plus the date and the resolved thresholds and returns a :class:`PaceRead`, and
   :func:`buy_pace` is "evaluate the four inputs, then call this". It is public deliberately:
   clause 4's complementarity means the sixteen flag combinations cannot be produced by series
   fixtures, and M4's urgency engine, M6's band-to-multiplier table and phase 7's explanation all
   need exactly this arithmetic without re-deriving it. The alternative — a private band selector
   imported by a test — matches no convention in this repository.

What this module deliberately does *not* do: the sell urgency engine (M4 adds ``sell_urgency``,
:data:`UrgencyBand` and the ``trend_stretch``/``crash`` inputs declared in :data:`RuleInputName`
here); ``read_pace``/``read_urgency``, the ``as_of`` prefix slice and the no-look-ahead test (M5);
resolve, validate or persist a threshold (M1 and M2 own that, and this module reads a resolved set);
turn a band into a multiplier or a trade (M6 owns that table); and render, cache, store or explain
any of it, or read a clock, a file or a database (plan D3 — M8 and phase 7 own the surface). It
imports no ``sqlite3``, ``pathlib``, ``open`` or ``datetime.now``, so plan §7's purity walk passes
it unchanged.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from app.analysis.episodes import current_drawdown
from app.analysis.metrics import VOLATILITY_WINDOW, annualised_volatility, linear_trend
from app.analysis.peaks import all_time_high
from app.analysis.rules import ResolvedThresholds, RuleThresholdName

# The bands, worst to best. A closed vocabulary, so a report or a chart cannot invent a sixth level,
# and the order is load-bearing: selection walks this tuple and takes the last cut the score clears
# (docstring clause 4).
PaceBand = Literal["very_slow", "slow", "steady", "fast", "very_fast"]

# The band vocabulary in ascending order, from the literal so there is no second list to keep in
# step. ``very_slow`` has the implicit ``-inf`` cut, so the four names below pair with four cuts.
PACE_BANDS: tuple[PaceBand, ...] = ("very_slow", "slow", "steady", "fast", "very_fast")

# Which cut name selects each band above ``very_slow``, in band order (docstring clauses 4 and 5).
# Written out literally rather than built with an f-string: mypy strict refuses a plain ``str``
# where the ``RuleThresholdName`` literal is wanted, the same lesson ``rules.SPECS`` records.
BAND_CUT_NAMES: tuple[RuleThresholdName, ...] = (
    "pace_cut_1",
    "pace_cut_2",
    "pace_cut_3",
    "pace_cut_4",
)

# The closed input vocabulary. All six members are declared here even though M3 measures only the
# four buy-pace ones: the vocabulary is the module's and phase 4 declares it once (plan §6.2), so
# M4 adds arithmetic rather than a second literal. Order is the description's own, and
# ``RuleInput``s are built in it.
RuleInputName = Literal[
    "drawdown",
    "slope",
    "volatility_ratio",
    "recovery",
    "trend_stretch",
    "crash",
]

# The four inputs M3 evaluates, in the description's order: the order of ``PaceRead.inputs`` and of
# the mask column of the docstring's table (docstring clause 1).
PACE_INPUT_NAMES: tuple[RuleInputName, ...] = ("drawdown", "slope", "volatility_ratio", "recovery")

# Which direction of comparison fires an input (docstring clause 2). Spelled as a type rather than a
# bool so a payload can be read without knowing which side the input is on.
Comparison = Literal["at_least", "at_most"]

# The trailing observation window the "still falling or has turned up" slope is fitted over: one
# trading month of sessions. Sessions rather than a calendar window for the reason docstring
# clause 8 gives — this is a *sample* of the recent path, and a calendar month over a five-day week
# holds a variable number of observations.
SLOPE_WINDOW = 21

# The fewest points a line can be fitted through. One point has no slope to estimate, so the answer
# is a refusal for a *caller's* window (the same stand ``MIN_VOLATILITY_WINDOW`` takes) rather than
# a confident zero read off a single bar.
MIN_POINTS_FOR_SLOPE = 2

# The short leg of the volatility ratio: one month of sessions against
# :data:`app.analysis.metrics.VOLATILITY_WINDOW`'s year. "Volatility versus its own normal" is the
# description's wording, and the two legs are the only two windows in this module.
FAST_VOLATILITY_WINDOW = 21

# The warning vocabulary. ``PaceRead.warnings`` is a ``tuple[str, ...]``, so phase 7 can only match
# on text: pinning the shape here is what stops a renderer chasing drifting prose — the same
# discipline ``series.WARNING_FLAG_TEMPLATE`` states.
WARNING_UNKNOWN_INPUT_TEMPLATE = "pace input {name} is not measurable as of {as_of}"


@dataclass(frozen=True)
class RuleInput:
    """One input's current value, the threshold it met, and what that produced (docstring clause 1).

    This *is* the "why" breakdown: ``value`` and ``threshold`` are the two numbers a reader can
    disagree with, ``comparison`` says which side fires, ``fired`` is the flag, and ``weight`` is
    what the flag was worth. ``value`` is ``None`` exactly when the input could not be measured at
    this date, which ``known`` restates as a bool so a caller printing a line does not have to
    test for ``None`` — and an unknown input is ``fired=False`` rather than absent, because "the
    volatility ratio is unmeasurable" and "the volatility ratio is normal" are different facts and
    a missing tuple entry could not say which (docstring clause 6).

    ``threshold`` is echoed even when it cannot be compared: it is the value the input *would* have
    been judged against, and a report that dropped it would hide which threshold a short history
    never reached.
    """

    name: RuleInputName
    value: float | None
    threshold: float
    comparison: Comparison
    fired: bool
    weight: int
    known: bool


@dataclass(frozen=True)
class PaceRead:
    """A buy pace read: the band, the score, the inputs that produced them, and their provenance.

    ``inputs`` is the insertion-ordered tuple of the description's four inputs (docstring clause 1),
    so a report can print the breakdown in one pass without a lookup table. ``score`` is ``None``
    exactly when no input was measurable, and ``band`` is ``None`` with it (clause 6) — a read that
    can see nothing says so rather than reporting ``very_slow``, which would be a verdict about a
    market nobody measured. ``band_cut`` is the cut that selected the band and ``None`` for
    ``very_slow`` and for the unmeasurable read (clause 5), so it cannot be used to distinguish the
    two; ``band`` can.

    ``as_of`` is the **last observation's** date, never today (clause 7), and ``thresholds`` is the
    resolved set the read was computed from, carried so a reader — and phase 5's cache key — can
    ask what the rule was told without the call site. ``warnings`` names every unmeasurable input
    (clause 6) and is empty for a fully measured read.

    Frozen and scalars-only apart from the threshold record and the tuple, so a read is comparable
    and cannot be edited in place by the renderer that prints it.
    """

    band: PaceBand | None
    score: float | None
    inputs: tuple[RuleInput, ...]
    band_cut: float | None
    as_of: dt.date
    thresholds: ResolvedThresholds
    warnings: tuple[str, ...]


def recent_slope(values: pd.Series[float], *, window: int = SLOPE_WINDOW) -> float | None:
    """Return the annualised log-linear slope of the trailing ``window`` observations.

    The phase's one new primitive, and it is delegation rather than a second fit (docstring
    clause 8): :func:`app.analysis.metrics.linear_trend` over ``values.iloc[-window:]``, whose
    ``annualised_slope`` is ``exp(slope_per_day * DAYS_PER_YEAR) - 1`` — the same unit and the same
    annualisation as :func:`app.analysis.metrics.cagr`, so a market compounding at 10 % a year reads
    ``0.10`` here and the two agree on an exact exponential to float noise. Because the whole fit
    comes from that function, so do its answers: a flat window is exactly ``0.0``, a window that
    cannot be fitted (a zero calendar span, a non-finite intermediate, a slope too steep to
    annualise) is ``None``.

    ``None`` is also the answer for a series shorter than ``window`` — an unfilled window is the
    warm-up, not a partial trend, the stance :func:`app.analysis.peaks.rolling_high` takes — so a
    200-session history has no one-month slope until its 21st-from-last session.

    Raises
    ------
    ValueError
        ``values`` is empty (nothing to fit, the refusal every phase-3 sibling makes), holds a
        non-positive observation (``log`` of one is ``-inf``/``NaN``, through
        :func:`~app.analysis.metrics.linear_trend`), or ``window`` is below
        :data:`MIN_POINTS_FOR_SLOPE` — a line through one point has no slope.

    """
    if values.empty:
        raise ValueError("cannot compute a recent slope for an empty series")
    if window < MIN_POINTS_FOR_SLOPE:
        raise ValueError(
            f"a slope window needs at least {MIN_POINTS_FOR_SLOPE} observations, "
            f"got window={window}"
        )
    if len(values) < window:
        return None

    fit = linear_trend(values.iloc[-window:])
    if fit is None:
        return None
    return float(fit.annualised_slope)


def pace_read_from_inputs(
    inputs: Sequence[RuleInput], *, as_of: dt.date, thresholds: ResolvedThresholds
) -> PaceRead:
    """Turn four evaluated :class:`RuleInput` values into a score, a band and a warning tuple.

    The score-to-band seam (docstring clause 9): the weighted sum over the **known** inputs
    (clause 3), the ``>=`` cut selection (clause 4), ``band_cut`` (clause 5) and the unmeasurable
    input warnings (clause 6) live here once, so :func:`buy_pace`, M4's urgency engine and phase 7's
    explanation cannot disagree about how a score becomes a name. ``math.fsum`` rather than ``sum``:
    the weights are whole numbers, so an exactly-rounded total means a score of ``0.375`` is
    bit-for-bit ``pace_cut_2`` and the boundary is a value rather than a straddle (plan §2.2).

    ``inputs`` is echoed as a tuple in the order given, so the caller decides the order the
    breakdown prints in; ``as_of`` and ``thresholds`` are recorded rather than consulted, which is
    what lets this be called with a date M5's prefix slice produced.
    """
    warnings = tuple(
        WARNING_UNKNOWN_INPUT_TEMPLATE.format(name=rule_input.name, as_of=as_of.isoformat())
        for rule_input in inputs
        if not rule_input.known
    )
    known = tuple(rule_input for rule_input in inputs if rule_input.known)
    if not known:
        # Nothing measurable: no score, no band, and the warnings above name every input that could
        # not be read (clause 6). Deliberately not a score of zero, which would read as "very_slow".
        return PaceRead(
            band=None,
            score=None,
            inputs=tuple(inputs),
            band_cut=None,
            as_of=as_of,
            thresholds=thresholds,
            warnings=warnings,
        )

    total = math.fsum(rule_input.weight for rule_input in known)
    raised = math.fsum(rule_input.weight for rule_input in known if rule_input.fired)
    score = raised / total
    band, band_cut = _select_band(score, thresholds)
    return PaceRead(
        band=band,
        score=score,
        inputs=tuple(inputs),
        band_cut=band_cut,
        as_of=as_of,
        thresholds=thresholds,
        warnings=warnings,
    )


def buy_pace(values: pd.Series[float], *, thresholds: ResolvedThresholds) -> PaceRead:
    """Read the buy pace at the last observation of ``values``, with the full "why" breakdown.

    The four inputs, in the description's order, each measured through the phase-3 function that
    already owns the arithmetic (docstring clause 2):

    * ``drawdown`` — the depth below the running peak, ``-episodes.current_drawdown(values)``, fired
      at or above ``pace_drawdown``. Depth, so the positive threshold means what it says.
    * ``slope`` — :func:`recent_slope` over :data:`SLOPE_WINDOW` sessions, fired at or above
      ``pace_slope``; unmeasurable below one full window, which fires nothing and is warned about.
    * ``volatility_ratio`` — the 21-session annualised volatility divided by the 252-session one,
      fired at or below ``pace_volatility_ratio``; unmeasurable when either leg is (a series shorter
      than 253 observations has no year of returns) **or when the year leg is exactly ``0.0``**, a
      flat series whose ratio would be ``0/0`` — not ``1.0``, which would fabricate "as calm as
      usual" out of a series with no spread at all.
    * ``recovery`` — the last value divided by
      :func:`app.analysis.peaks.all_time_high`'s value, fired at or below ``pace_recovery``, i.e.
      "still at least this far below the high".

    The score, the band and the warnings are :func:`pace_read_from_inputs`' (docstring clause 9).
    ``as_of`` is the last observation's date (clause 7); this milestone takes no date parameter, so
    every input is a function of the whole series it is handed. At the shipped thresholds
    ``drawdown`` and ``recovery`` are complements — the running peak at the last observation is the
    all-time high — so a deep and still-falling read fires both and scores ``0.5``, which is
    ``steady`` (clause 4).

    Raises
    ------
    ValueError
        ``values`` is empty: there is no observation to read a pace at, and the two inputs that
        would otherwise be measurable from a single point have nothing to measure.

    """
    if values.empty:
        raise ValueError("cannot compute a buy pace read for an empty series")

    as_of = pd.Timestamp(values.index[-1]).date()
    inputs = (
        _drawdown_input(values, thresholds),
        _slope_input(values, thresholds),
        _volatility_ratio_input(values, thresholds),
        _recovery_input(values, thresholds),
    )
    return pace_read_from_inputs(inputs, as_of=as_of, thresholds=thresholds)


def _drawdown_input(values: pd.Series[float], thresholds: ResolvedThresholds) -> RuleInput:
    """Return the ``drawdown`` input: depth below the running peak, fired at or above (clause 2).

    The negation is the whole trap this input carries: ``current_drawdown`` returns ``≤ 0`` while
    ``pace_drawdown`` is a positive fraction, so reporting the signed curve against an ``at_least``
    threshold would fire on every observation (``-0.18 >= 0.10`` is false, ``-0.18 >= -0.10`` is
    true only for a shallow dip) and silently invert the rule.
    """
    depth = -current_drawdown(values)
    return _rule_input(
        "drawdown",
        depth,
        "at_least",
        thresholds=thresholds,
        threshold_name="pace_drawdown",
        weight_name="pace_weight_drawdown",
    )


def _slope_input(values: pd.Series[float], thresholds: ResolvedThresholds) -> RuleInput:
    """Return the ``slope`` input: the trailing one-month slope, fired at or above (clause 2)."""
    return _rule_input(
        "slope",
        recent_slope(values),
        "at_least",
        thresholds=thresholds,
        threshold_name="pace_slope",
        weight_name="pace_weight_slope",
    )


def _volatility_ratio_input(values: pd.Series[float], thresholds: ResolvedThresholds) -> RuleInput:
    """Return the ``volatility_ratio`` input: one month against one year of vol, fired at or below.

    Both legs are :func:`app.analysis.metrics.annualised_volatility`, so the annualisation, the
    ``ddof`` and the ``sqrt(252)`` come from phase 3 unchanged; this adds only the division. The
    ``0.0`` guard is docstring clause 2's: a flat series makes the ratio ``0/0``, which is not
    ``1.0`` and not an exception — it is an input that cannot be measured, and it says so.
    """
    fast = annualised_volatility(values, window=FAST_VOLATILITY_WINDOW)
    slow = annualised_volatility(values, window=VOLATILITY_WINDOW)
    ratio = None if fast is None or slow is None or slow == 0.0 else fast / slow
    return _rule_input(
        "volatility_ratio",
        ratio,
        "at_most",
        thresholds=thresholds,
        threshold_name="pace_volatility_ratio",
        weight_name="pace_weight_volatility_ratio",
    )


def _recovery_input(values: pd.Series[float], thresholds: ResolvedThresholds) -> RuleInput:
    """Return the ``recovery`` input: the last value over the all-time high, fired at or below.

    Always measurable on a non-empty series, which is why :func:`buy_pace` can never reach the
    "nothing known" state (docstring clause 6). A series at its high reads exactly ``1.0``.
    """
    high = all_time_high(values).value
    return _rule_input(
        "recovery",
        float(values.iloc[-1]) / high,
        "at_most",
        thresholds=thresholds,
        threshold_name="pace_recovery",
        weight_name="pace_weight_recovery",
    )


def _rule_input(
    name: RuleInputName,
    value: float | None,
    comparison: Comparison,
    *,
    thresholds: ResolvedThresholds,
    threshold_name: RuleThresholdName,
    weight_name: RuleThresholdName,
) -> RuleInput:
    """Build one :class:`RuleInput`, deciding ``fired`` from ``known`` and the comparison.

    The weight conversion to ``int`` happens here, at this one boundary, and is safe by
    construction: :func:`app.analysis.rules.validate_threshold`'s ``weight`` kind has already
    refused anything that is not a positive whole number over a total of ``WEIGHT_TOTAL``, so the
    resolved ``float`` is integral and ``int`` loses nothing. ``fired`` is decided *after* the
    ``None`` check so an unmeasurable input can never fire, whatever its comparison (clause 6).
    """
    weight = int(thresholds.values[weight_name])
    threshold = thresholds.values[threshold_name]
    if value is None:
        return RuleInput(
            name=name,
            value=None,
            threshold=threshold,
            comparison=comparison,
            fired=False,
            weight=weight,
            known=False,
        )
    return RuleInput(
        name=name,
        value=value,
        threshold=threshold,
        comparison=comparison,
        fired=_fires(value, threshold, comparison),
        weight=weight,
        known=True,
    )


def _fires(value: float, threshold: float, comparison: Comparison) -> bool:
    """Return whether ``value`` meets ``threshold`` in the direction ``comparison`` names."""
    return value >= threshold if comparison == "at_least" else value <= threshold


def _select_band(score: float, thresholds: ResolvedThresholds) -> tuple[PaceBand, float | None]:
    """Return the band ``score`` lands in and the cut that selected it (docstring clauses 4 and 5).

    The cuts strictly increase — :func:`app.analysis.rules.resolve_thresholds` refuses a set where
    they do not — so walking them in band order and keeping the last one the score clears is the
    same as taking the highest satisfied cut. ``very_slow`` keeps the implicit ``-inf`` and
    therefore a ``band_cut`` of ``None``, which is why the return type allows it.
    """
    band: PaceBand = PACE_BANDS[0]
    band_cut: float | None = None
    for candidate, cut_name in zip(PACE_BANDS[1:], BAND_CUT_NAMES, strict=True):
        cut = thresholds.values[cut_name]
        if score >= cut:
            band = candidate
            band_cut = cut
    return band, band_cut
