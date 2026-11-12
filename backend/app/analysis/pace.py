"""The two pace engines: four buy inputs over five bands, three sell inputs over four.

A read answers one of two questions — "how willing should a buyer be today?" or "how urgent is a
seller's case?" — and answers it the only way this project will accept: a fixed, named, ordered set
of inputs, each carrying its current value, the threshold it was compared against, the direction of
that comparison, whether it fired and the weight it carries; one integer-weighted sum over those
flags; and one of a closed set of named bands. Every number a band was derived from is in the
payload, so phase 7 can explain a level without re-deriving it and a reader can disagree with a
threshold rather than with a verdict. Fifteen decisions are written down because the code cannot
explain them on its own, and each has a test in ``tests/test_analysis_pace.py``:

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
   convention, and the one that keeps a rendered read from claiming to be current. The two engines
   therefore take no date at all: :func:`buy_pace` and :func:`sell_urgency` answer "how does the
   series you handed me read at its own end?". The *causal* question — "how did it read on this
   date?" — is :func:`read_pace`'s and :func:`read_urgency`'s, which take ``as_of`` and slice the
   prefix before delegating (clause 15). Two plainly different functions rather than one parameter
   that changes what the others measure.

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

9. **``pace_read_from_inputs`` is the public score-to-band seam, and ``urgency_read_from_inputs`` is
   its urgency twin.** Each takes the evaluated :class:`RuleInput` values plus the date and the
   resolved thresholds and returns the matching read, and :func:`buy_pace`/:func:`sell_urgency` are
   "evaluate the inputs, then call this". Both are public deliberately: clause 4's complementarity
   puts half the pace masks out of reach of series fixtures, the two engines' scores must not drift
   apart, and M5's resolved read, M6's band-to-multiplier table and phase 7's explanation all need
   exactly this arithmetic without re-deriving it. The alternative — a private band selector
   imported by a test — matches no convention in this repository.

10. **The sell engine: three inputs, one fixed order, the *opposite* slope polarity from buy pace.**

    ================  ================================  ============  ==========================
    input             measured as                       compared      threshold
    ================  ================================  ============  ==========================
    ``trend_stretch`` ``metrics.trend_deviation``       ``at_least``  ``urgency_trend_stretch``
    ``slope``         trailing 21-session log slope     ``at_most``   ``urgency_slope``
    ``crash``         depth below the running peak      ``at_least``  ``urgency_crash``
    ================  ================================  ============  ==========================

    The order is the description's own ("stretched … no longer rising … a crash is under way"), the
    order of ``UrgencyRead.inputs`` and the column order of the table in clause 11. **``slope`` is
    the mirror image of its buy-pace namesake**: a buyer wants "has turned up", so ``pace_slope``
    fires at or *above* zero; a seller wants "has stopped rising", so ``urgency_slope`` fires at or
    *below* zero. The two inputs share a name and differ in every other respect — a different
    threshold name and a different weight name — which is why a test pins the wiring rather than a
    comment.

11. **The four urgency bands, the three cuts, and all eight flag combinations.** Same closed-lower
    selection as clause 4, with ``urgency_cut_1..3`` = ``0.25, 0.5, 0.75`` and the shipped weights
    ``2, 2, 4`` (a crash weighs as much as the other two together). The mask is written in the fixed
    input order ``trend_stretch, slope, crash``:

    ======  ===========================  =====  ===========
    mask    fired inputs                 score  band
    ======  ===========================  =====  ===========
    ``000`` —                            0.0   hold
    ``001`` crash                        0.5   trim_faster
    ``010`` slope                       0.25   trim_slowly
    ``011`` slope, crash                0.75   sell_all
    ``100`` trend_stretch               0.25   trim_slowly
    ``101`` trend_stretch, crash        0.75   sell_all
    ``110`` trend_stretch, slope         0.5   trim_faster
    ``111`` all three                    1.0   sell_all
    ======  ===========================  =====  ===========

    The description's ordering requirement falls out of this and is asserted as a test:
    stretched-but-rising (``100``, ``trim_slowly``) reads strictly *slower* than a crash under way
    (``001``, ``trim_faster``). Masks ``001`` and ``101`` — a crash *without* a non-positive recent
    slope — are unreachable from price data, because a crash of any depth drags the one-month slope
    negative; they are declared here so the arithmetic is total, and clause 9's seam is what drives
    them.

12. **``band_cut is None`` means *hold*, and unlike ``very_slow`` that is a real state.** ``hold``
    has the implicit ``-inf`` cut (``urgency_cut_0`` is not a threshold and is not invented), so the
    field is ``None`` there; ``band`` is what distinguishes "holding" from "nothing measurable", and
    only an all-unknown read reports ``band is None``. That state is reachable through
    :func:`urgency_read_from_inputs` and not through :func:`sell_urgency`, because ``crash`` is
    measurable from a single observation — it is always either an episode state or a depth.

13. **The ``crash`` input reports a *depth* and echoes ``urgency_crash``, but its flag comes from
    the episode scan — the one input whose ``fired`` is not ``value >= threshold``.**
    ``urgency_crash`` is a sentinel: ``0.0`` means "use the view's crash definition" (plan §6.1), so
    it cannot also be a live comparison threshold — with a ``0``-or-``1`` indicator, ``0.0 >= 0.0``
    would fire on a calm market, which is the inversion this whole module exists to prevent. So:

    * ``value`` is always the current depth below the running peak, ``-episodes.current_drawdown``,
      which is the same unit as buy pace's ``drawdown`` so one unit serves the phase;
    * ``threshold`` always echoes ``urgency_crash``;
    * ``fired`` is **the episode state** when ``urgency_crash == 0.0`` — an episode exists and its
      last one is not recovered — and the flat test ``value >= urgency_crash`` when it is positive.

    The consequence is stated rather than hidden: in sentinel mode the payload contains a flag its
    own two numbers do not explain, because a crash is an episode *state* and not a scalar crossing.
    A market that peaked at 100, fell to 70 and has climbed back to 95 is unrecovered — still "a
    crash under way" — while its current depth is 5 %, far under any flat threshold. That series is
    a test, and it is what proves the flag comes from :func:`app.analysis.correlation.episodes_for`
    rather than from a second, scalar copy of the crash rule.

14. **Two refusals and one import that changes this module's dependency story.** An empty series is
    refused by :func:`sell_urgency` exactly as by :func:`buy_pace` (clause 6's *Refused* state), and
    so is an empty ``values`` passed to any input builder. And :func:`sell_urgency` takes a
    :class:`~app.analysis.series.PriceSeries` plus a
    :class:`~app.analysis.settings.SeriesView` where :func:`buy_pace` takes a bare ``pd.Series``: a
    crash is defined relative to the *view* — its ``crash`` kind, its ``crash_threshold`` and its
    ``volatility_k`` — and :func:`~app.analysis.correlation.episodes_for` resolves that three-way
    choice in one place. Importing it makes this module transitively import
    ``correlation → series → app.ingest.store → sqlite3``, which plan §7's walk allows because it
    checks what a module *references* (no connection, no file, no clock — this module still has
    none) rather than what its imports drag in; :mod:`app.analysis.series` records the same fact.
    The alternative, taking the crash answer as a pre-computed value from the caller, would put the
    view resolution at every call site and let two of them disagree.

15. **The resolved read: ``read_pace``/``read_urgency`` are the causal doors, and the prefix is the
    causality.** They are what the CLI, the backtest and phase 5 call; the two engines above answer
    "how does this series read at its own end", these answer "how did it read on ``as_of``?".

    * **Prefix-only by construction.** ``as_of`` selects the observations at or before it —
      ``index.searchsorted(Timestamp(as_of).normalize(), side="right")``, the house
      ``searchsorted`` idiom from :func:`app.analysis.peaks.window_start_positions`, with
      ``side="right"`` making ``as_of`` inclusive and ``normalize()`` making it a *date* rather than
      an instant. The prefix is then handed to :func:`buy_pace`/:func:`sell_urgency` unchanged, so
      a later observation is not masked out of the read — it is not in the data structure at all
      (plan §2.3, D14). There is no second copy of the input builders and no vectorised path.
    * **Two names for one read, deliberately.** The equivalence is a *test*
      (``read_pace(values, …) == buy_pace(values, …)``), which it could not be if one were an alias
      of the other. Threading ``as_of`` into :func:`buy_pace` would instead give one function whose
      meaning depends on whether an argument was passed, and it would move a milestone's worth of
      behaviour under 1103 tests that pin the whole-series read.
    * **``as_of=None`` is the last observation, never a clock** (clause 7, plan D3). The
      whole-series case is exactly :func:`buy_pace`, and the read's own ``as_of`` is the **effective
      observation date** rather than the date requested: a read requested as of a Saturday reports
      the Friday, because every input printed beside it was measured at that observation and the
      warning text is dated from it. That is load-bearing for M7's ``--lump-sum-date``, which a user
      types as an arbitrary date.
    * **A date before the series starts is refused, not reported as unmeasurable.** A backtest
      asking for a decision date before its series begins is an integration bug, and the message
      names the request, the first observation and how many observations precede the request;
      letting it fall through to the engines' "empty series" refusal would send a reader looking at
      the data.
    * **Three measurability states, and only two are reachable through these doors.** *Partially
      measurable* (a short prefix leaves ``slope`` and/or ``volatility_ratio`` unknown, named in
      ``warnings``, score normalised over the known weights) and *fully measurable* are both
      ordinary prefix reads. *Not measurable* — ``band is None`` — is not reachable through
      :func:`read_pace`/:func:`read_urgency` on a non-empty prefix, because
      ``drawdown``/``recovery`` (and urgency's ``crash``) are measurable from a single observation.
      It stays reachable through clause 9's seam, which is where phase 5's seam-level path will meet
      it. *Refused* is the empty series and the too-early date above.
    * **The names do not mean "resolve".** These functions take an **already-resolved** set; they do
      not resolve, validate or read ``rule_threshold``, and they persist nothing (plan D4, M1/M2).
      A call to the store from here would invert the ``app.ingest → app.analysis`` dependency and
      break plan §7's purity walk.
    * **The causality is asserted twice**, structurally (the slice above) and in
      ``tests/test_analysis_pace.py``: a read at a date equals the read of the series truncated at
      that date, and appending later observations leaves every earlier read unchanged — paired with
      a negative control on a fixture the future *would* move, so the assertion cannot pass on a
      series the future cannot touch.

What this module deliberately does *not* do: resolve, validate or persist a threshold (M1 and M2
own that, and this module reads a resolved set); turn a band into a multiplier or a trade (M6 owns
that table); and render, cache, store or explain any of it, or read a clock, a file or a database
(plan D3 — M8 and phase 7 own the surface). It references no ``sqlite3``, ``pathlib``, ``open`` or
``datetime.now``, so plan §7's purity walk passes it unchanged.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from app.analysis.correlation import episodes_for
from app.analysis.episodes import current_drawdown
from app.analysis.metrics import (
    VOLATILITY_WINDOW,
    annualised_volatility,
    linear_trend,
    trend_deviation,
)
from app.analysis.peaks import all_time_high
from app.analysis.rules import ResolvedThresholds, RuleThresholdName
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesView

# The bands, worst to best. A closed vocabulary, so a report or a chart cannot invent a sixth level,
# and the order is load-bearing: selection walks this tuple and takes the last cut the score clears
# (docstring clause 4).
PaceBand = Literal["very_slow", "slow", "steady", "fast", "very_fast"]

# The sell bands, least urgent to most (docstring clause 11). Closed for the same reason, and
# ``hold`` is the implicit ``-inf`` cut, so ``band_cut`` is ``None`` there (clause 12).
UrgencyBand = Literal["hold", "trim_slowly", "trim_faster", "sell_all"]

# The band vocabulary in ascending order, from the literal so there is no second list to keep in
# step. ``very_slow`` has the implicit ``-inf`` cut, so the four names below pair with four cuts.
PACE_BANDS: tuple[PaceBand, ...] = ("very_slow", "slow", "steady", "fast", "very_fast")

# The urgency band vocabulary in ascending order (docstring clause 11). ``hold`` is the implicit
# ``-inf`` cut, so the three names below pair with the three urgency cuts.
URGENCY_BANDS: tuple[UrgencyBand, ...] = ("hold", "trim_slowly", "trim_faster", "sell_all")

# Which cut name selects each band above ``very_slow``, in band order (docstring clauses 4 and 5).
# Written out literally rather than built with an f-string: mypy strict refuses a plain ``str``
# where the ``RuleThresholdName`` literal is wanted, the same lesson ``rules.SPECS`` records.
BAND_CUT_NAMES: tuple[RuleThresholdName, ...] = (
    "pace_cut_1",
    "pace_cut_2",
    "pace_cut_3",
    "pace_cut_4",
)

# Which cut name selects each urgency band above ``hold``, in band order (clause 11). Three cuts
# divide four bands, and the same literal-vs-``str`` lesson applies.
URGENCY_CUT_NAMES: tuple[RuleThresholdName, ...] = (
    "urgency_cut_1",
    "urgency_cut_2",
    "urgency_cut_3",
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

# The three inputs the sell engine evaluates, in the description's order: the order of
# ``UrgencyRead.inputs`` and of the mask column of clause 11's table.
URGENCY_INPUT_NAMES: tuple[RuleInputName, ...] = ("trend_stretch", "slope", "crash")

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
# discipline ``series.WARNING_FLAG_TEMPLATE`` states. The urgency engine gets its *own* template
# rather than sharing "rule input …": the pace string is asserted verbatim in M3's tests, so a
# renaming here would be a phase-wide edit, not this milestone's.
WARNING_UNKNOWN_INPUT_TEMPLATE = "pace input {name} is not measurable as of {as_of}"
WARNING_UNKNOWN_URGENCY_INPUT_TEMPLATE = "urgency input {name} is not measurable as of {as_of}"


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


@dataclass(frozen=True)
class UrgencyRead:
    """A sell urgency read: the band, the score, the inputs that produced them, and provenance.

    Field for field :class:`PaceRead`'s twin, differing only in the band vocabulary, so a renderer
    that can print one can print the other and neither can grow a field the other lacks. ``inputs``
    is the insertion-ordered tuple of the description's three inputs (docstring clause 10);
    ``score`` is ``None`` exactly when no input was measurable, and ``band`` is ``None`` with it
    (clause 12). ``band_cut`` is the cut that selected the band, and it is ``None`` for ``hold`` —
    whose cut is the implicit ``-inf`` — and for the unmeasurable read, so ``band`` is what tells
    those two apart.

    ``as_of`` is the **last observation's** date, never today (clause 7), and ``thresholds`` is the
    resolved set the read was computed from, carried for the reader and for phase 5's cache key.
    ``warnings`` names every unmeasurable input and is empty for a fully measured read.

    Frozen and scalars-only apart from the threshold record and the tuple, so a read is comparable
    and cannot be edited in place by the renderer that prints it.
    """

    band: UrgencyBand | None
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
    band, band_cut = _select_band(score, PACE_BANDS, BAND_CUT_NAMES, thresholds)
    return PaceRead(
        band=band,
        score=score,
        inputs=tuple(inputs),
        band_cut=band_cut,
        as_of=as_of,
        thresholds=thresholds,
        warnings=warnings,
    )


def urgency_read_from_inputs(
    inputs: Sequence[RuleInput], *, as_of: dt.date, thresholds: ResolvedThresholds
) -> UrgencyRead:
    """Turn three evaluated :class:`RuleInput` values into an urgency score, band and warnings.

    The sell engine's twin of :func:`pace_read_from_inputs`, and deliberately the same arithmetic:
    the weighted sum over the **known** inputs, ``math.fsum`` for the same bit-exact reason, the
    closed-lower ``>=`` cut selection and the unmeasurable-input warnings, differing only in the
    band vocabulary it selects from (docstring clauses 11 and 12) and in the warning template, so
    the two engines' payloads cannot drift apart. Public for the same reason as its twin (clause 9):
    masks ``001``/``101`` are unreachable from price data (clause 11), so the eight-row table is
    only testable through this seam.

    ``inputs`` is echoed as a tuple in the order given, so the caller decides the order the
    breakdown prints in; ``as_of`` and ``thresholds`` are recorded rather than consulted, which is
    what lets this be called with a date M5's prefix slice produced.
    """
    warnings = tuple(
        WARNING_UNKNOWN_URGENCY_INPUT_TEMPLATE.format(name=rule_input.name, as_of=as_of.isoformat())
        for rule_input in inputs
        if not rule_input.known
    )
    known = tuple(rule_input for rule_input in inputs if rule_input.known)
    if not known:
        # Nothing measurable: no score, no band, and the warnings above name every input that could
        # not be read (clause 12). Deliberately not a score of zero, which would read as "hold".
        return UrgencyRead(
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
    band, band_cut = _select_band(score, URGENCY_BANDS, URGENCY_CUT_NAMES, thresholds)
    return UrgencyRead(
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
    ``as_of`` is the last observation's date (clause 7) and this function takes no date: every input
    is a function of the whole series it is handed. The causal question — "how did it read on this
    date?" — is :func:`read_pace`'s, which slices the prefix and calls this (clause 15). At the
    shipped thresholds ``drawdown`` and ``recovery`` are complements — the running peak at the last
    observation is the all-time high — so a deep and still-falling read fires both and scores
    ``0.5``, which is ``steady`` (clause 4).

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


def read_pace(
    values: pd.Series[float], *, thresholds: ResolvedThresholds, as_of: dt.date | None = None
) -> PaceRead:
    """Read the buy pace **as of ``as_of``**, from the observations at or before it only.

    The entry point the CLI, the backtest and phase 5 call (docstring clause 15). It adds exactly
    one thing to :func:`buy_pace` — the prefix slice — and then delegates: ``as_of`` is inclusive,
    ``as_of=None`` means the last observation (never today, clause 7), and the return value is
    :func:`buy_pace`'s own read, field for field, on the prefix. That equivalence is a test, so the
    two doors cannot drift into two implementations.

    The causality is structural rather than a mask: ``values.iloc[:k]`` for the number of
    observations at or before ``as_of`` means a later observation is not hidden from the read, it is
    absent from it (plan §2.3, D14), and appending later data therefore cannot change an earlier
    read. Every input is a whole-prefix statistic — ``trend_deviation`` and the crash episode scan
    included — so a read at an early date and the same read a year later measure different fits.
    That is intended, and it is why a backtest's early decisions are noisier than its late ones.

    ``read.thresholds`` is the set passed in, not a re-resolution: this function does not resolve,
    validate or read ``rule_threshold`` (clause 15, plan D4). ``read.as_of`` is the **effective
    observation date** — a request as of a Saturday reports the Friday — because every input value
    beside it was measured at that observation and the warning text is dated from it.

    Raises
    ------
    ValueError
        ``values`` is empty (through :func:`buy_pace`'s own refusal), or ``as_of`` is earlier than
        the first observation — a decision date before the series starts is an integration bug, and
        the message names the request, the first observation and the count at or before it.

    """
    if as_of is None:
        return buy_pace(values, thresholds=thresholds)
    return buy_pace(_prefix_values(values, as_of), thresholds=thresholds)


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


def sell_urgency(
    series: PriceSeries, *, view: SeriesView, thresholds: ResolvedThresholds
) -> UrgencyRead:
    """Read the sell urgency at the last observation of ``series``, with the "why" breakdown.

    The three inputs, in the description's order, each measured through the phase-3 function that
    already owns the arithmetic (docstring clauses 10 and 11):

    * ``trend_stretch`` — :func:`app.analysis.metrics.trend_deviation`, the signed fraction by which
      the last observation sits above its log-linear trend, fired at or above
      ``urgency_trend_stretch``. Unmeasurable only for a series too short to fit a line, which fires
      nothing and is warned about.
    * ``slope`` — :func:`recent_slope` over :data:`SLOPE_WINDOW` sessions, fired at or **below**
      ``urgency_slope``: "no longer rising", the mirror image of buy pace's ``at_least``.
    * ``crash`` — "a crash is under way", which is
      :func:`app.analysis.correlation.episodes_for`'s last episode being unrecovered while
      ``urgency_crash`` holds its ``0.0`` sentinel, or a flat depth comparison when it is positive
      (clause 13). Always measurable on a non-empty series.

    The score, the band and the warnings are :func:`urgency_read_from_inputs`' (clause 9).
    ``as_of`` is the last observation's date (clause 7) and this function takes no date: every input
    is a function of the whole series it is handed. The causal read — "how urgent was it on this
    date?" — is :func:`read_urgency`'s, which slices the prefix and calls this (clause 15).

    ``view`` reaches only the crash input: a crash is defined relative to it, so
    :func:`~app.analysis.correlation.episodes_for` resolves the view's ``crash`` kind,
    ``crash_threshold`` and ``volatility_k`` in one place rather than every call site deciding
    (clause 14).

    Raises
    ------
    ValueError
        ``series`` is empty: there is no observation to read an urgency at. Or ``view`` asks for a
        crash definition :mod:`app.analysis.episodes` refuses — no observations, a threshold that is
        not a fraction in ``(0, 1)``, or a ``k`` that is not finite and positive.

    """
    if series.values.empty:
        raise ValueError("cannot compute a sell urgency read for an empty series")

    as_of = pd.Timestamp(series.index[-1]).date()
    inputs = (
        _trend_stretch_input(series.values, thresholds),
        _urgency_slope_input(series.values, thresholds),
        _crash_input(series, view=view, thresholds=thresholds),
    )
    return urgency_read_from_inputs(inputs, as_of=as_of, thresholds=thresholds)


def read_urgency(
    series: PriceSeries,
    *,
    view: SeriesView,
    thresholds: ResolvedThresholds,
    as_of: dt.date | None = None,
) -> UrgencyRead:
    """Read the sell urgency **as of ``as_of``**, from the observations at or before it only.

    :func:`read_pace`'s urgency twin (docstring clause 15), and the same shape: it slices the prefix
    and delegates to :func:`sell_urgency`, so the arithmetic stays single-implementation and
    ``read_urgency(series, …, as_of=None) == sell_urgency(series, …)``.

    ``view.start``/``view.end`` keep their display-only meaning and do **not** bound the read: a
    crash is defined relative to the view's ``crash`` kind, ``crash_threshold`` and
    ``volatility_k``, and :func:`~app.analysis.correlation.episodes_for`'s recorded stance is that
    the episode scan reads the history it is given. So a view with a restrictive ``end`` and a later
    ``as_of`` still reads to ``as_of`` — the window governs what is shown, not what is measured
    (clause 14).

    The prefix carries the *same* ``meta`` (so an equity view still gets the equity crash default
    rather than the fallback), the same ``basis``, the prefix's own ``index``/``values`` and the
    prefix's own ``source_span`` — that field is "the span of the observations handed to the
    constructor", so reporting the full original span would contradict its own words. Nothing on the
    read path consults it (``build_warnings`` is its only consumer and this module never calls it),
    which is why it is a consistency point rather than a behavioural one.

    Raises
    ------
    ValueError
        ``series`` is empty (through :func:`sell_urgency`'s own refusal), ``as_of`` is earlier than
        the first observation, or ``view`` asks for a crash definition
        :mod:`app.analysis.episodes` refuses.

    """
    if as_of is None:
        return sell_urgency(series, view=view, thresholds=thresholds)
    return sell_urgency(_prefix_series(series, as_of), view=view, thresholds=thresholds)


def _trend_stretch_input(values: pd.Series[float], thresholds: ResolvedThresholds) -> RuleInput:
    """Return the ``trend_stretch`` input: the signed trend deviation, fired at or above.

    A whole-history statistic, so "stretched" on a thirty-year series and on a three-year one mean
    different things; that is the plan's unit (``metrics.trend_deviation``) and it is documented
    rather than corrected, because no shorter window is given for it.
    """
    return _rule_input(
        "trend_stretch",
        trend_deviation(values),
        "at_least",
        thresholds=thresholds,
        threshold_name="urgency_trend_stretch",
        weight_name="urgency_weight_stretch",
    )


def _urgency_slope_input(values: pd.Series[float], thresholds: ResolvedThresholds) -> RuleInput:
    """Return the ``slope`` input: the trailing one-month slope, fired at or **below** (clause 10).

    The wiring trap this function exists next to: the input name is shared with buy pace's
    ``slope``, but the threshold, the weight and the direction are all the urgency engine's. A
    seller wants a market that has *stopped* rising, so ``at_most``; a test pins the pair.
    """
    return _rule_input(
        "slope",
        recent_slope(values),
        "at_most",
        thresholds=thresholds,
        threshold_name="urgency_slope",
        weight_name="urgency_weight_slope",
    )


def _crash_input(
    series: PriceSeries, *, view: SeriesView, thresholds: ResolvedThresholds
) -> RuleInput:
    """Return the ``crash`` input: depth as the value, the episode state as the flag (clause 13).

    The one input whose ``fired`` is not ``value >= threshold``, and deliberately so:
    ``urgency_crash``'s ``0.0`` is the sentinel "use the view's crash definition", so it is echoed
    as ``threshold`` but never compared when it holds that value — a ``0.0 >= 0.0`` test on an
    indicator would fire on a calm market. ``value`` is the current depth below the running peak, in
    buy pace's own ``drawdown`` unit, so one input unit serves the phase.

    A crash is an episode *state*, not a scalar crossing: a market that peaked at 100, fell to 70
    and has since climbed to 95 is unrecovered while its current depth is only 5 %. That is why the
    payload can hold a flag its own two numbers do not explain, and it is stated in the docstring
    rather than hidden.
    """
    depth = -current_drawdown(series.values)
    threshold = thresholds.values["urgency_crash"]
    if threshold == 0.0:
        fired = _crash_under_way(series, view=view)
    else:
        fired = _fires(depth, threshold, "at_least")
    return _rule_input(
        "crash",
        depth,
        "at_least",
        thresholds=thresholds,
        threshold_name="urgency_crash",
        weight_name="urgency_weight_crash",
        fired=fired,
    )


def _crash_under_way(series: PriceSeries, *, view: SeriesView) -> bool:
    """Return whether ``view``'s crash definition leaves an episode unrecovered (clause 13).

    Kept as its own small function on purpose: ``episodes_for`` is an O(n) full-history scan, so
    when M6 needs the crash flag faster this is the one place to change it rather than a rule
    scattered through the builder.
    """
    found = episodes_for(series, view=view)
    return bool(found) and not found[-1].recovered


def _rule_input(
    name: RuleInputName,
    value: float | None,
    comparison: Comparison,
    *,
    thresholds: ResolvedThresholds,
    threshold_name: RuleThresholdName,
    weight_name: RuleThresholdName,
    fired: bool | None = None,
) -> RuleInput:
    """Build one :class:`RuleInput`, deciding ``fired`` from ``known`` and the comparison.

    The weight conversion to ``int`` happens here, at this one boundary, and is safe by
    construction: :func:`app.analysis.rules.validate_threshold`'s ``weight`` kind has already
    refused anything that is not a positive whole number over a total of ``WEIGHT_TOTAL``, so the
    resolved ``float`` is integral and ``int`` loses nothing. ``fired`` is decided *after* the
    ``None`` check so an unmeasurable input can never fire, whatever its comparison (clause 6).

    ``fired`` overrides the value-against-threshold decision, and exists for exactly one caller:
    the urgency ``crash`` input, whose flag is an episode *state* rather than a scalar crossing
    (docstring clause 13). The override is still filtered through ``known``, so an unmeasurable
    input cannot fire through it either. Every other input leaves it ``None`` and gets the
    comparison.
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
        fired=_fires(value, threshold, comparison) if fired is None else fired,
        weight=weight,
        known=True,
    )


def _fires(value: float, threshold: float, comparison: Comparison) -> bool:
    """Return whether ``value`` meets ``threshold`` in the direction ``comparison`` names."""
    return value >= threshold if comparison == "at_least" else value <= threshold


def _prefix_position(index: pd.DatetimeIndex, as_of: dt.date) -> int:
    """Return how many observations sit at or before ``as_of`` (docstring clause 15).

    One rule, one place: ``searchsorted`` on the normalised date with ``side="right"`` *is* "the
    observations at or before ``as_of``", and it is the idiom
    :func:`app.analysis.peaks.window_start_positions` already uses. ``side="right"`` makes ``as_of``
    inclusive — an observation *on* the requested date belongs to the read — and ``normalize()``
    makes it a date rather than an instant, which also neutralises the ``datetime``-is-a-``date``
    subclass case: a requested ``2024-03-01 15:30`` is the first of March, not a moment after it.
    The index is wrapped in a ``DatetimeIndex`` first so mypy strict sees a typed ``searchsorted``
    rather than ``Any``, the same boundary :func:`app.analysis.peaks.window_start_positions` takes.

    A date before the series starts is refused rather than returned as an unmeasurable read: a
    backtest asking for a decision date before its own history begins is an integration bug, and the
    message names the request, the first observation and the count at or before it. An *empty*
    index is not refused here — it yields position ``0`` so the engines' own empty-series refusal
    speaks, which keeps one message for one mistake.
    """
    if index.empty:
        return 0

    target = pd.Timestamp(as_of).normalize()
    position = int(pd.DatetimeIndex(index).searchsorted(target, side="right"))
    if position == 0:
        first = pd.Timestamp(index[0]).date()
        raise ValueError(
            f"cannot read as of {target.date().isoformat()}: the series' first observation is "
            f"{first.isoformat()}, so {position} observations sit at or before the requested date"
        )
    return position


def _prefix_values(values: pd.Series[float], as_of: dt.date) -> pd.Series[float]:
    """Return ``values`` truncated after the last observation at or before ``as_of`` (clause 15).

    A positional ``iloc`` slice, so the result is a *new* series holding only the prefix: no label
    slice whose end-inclusivity a reader has to know, and no later observation left in place for an
    input to reach past. That is what makes the causality structural rather than a convention.
    """
    return values.iloc[: _prefix_position(pd.DatetimeIndex(values.index), as_of)]


def _prefix_series(series: PriceSeries, as_of: dt.date) -> PriceSeries:
    """Return ``series`` truncated at ``as_of``, as a :class:`~app.analysis.series.PriceSeries`.

    :func:`sell_urgency` takes a carrier rather than a bare series, so the urgency door has to build
    one. Every field but the data is carried through unchanged, and ``meta`` especially: the crash
    input resolves its default from ``meta.asset_class``, so a dropped class would silently swap an
    equity's 20 % for the fallback. ``source_span`` is recomputed from the *prefix's* own first and
    last observation rather than copied, because the field's own words are "the span of the
    observations handed to the constructor" — copying the full span would make the carrier
    contradict its docstring. Nothing on the read path consults it (``build_warnings`` is its only
    consumer and this module never calls it), so this is consistency, not behaviour.
    """
    position = _prefix_position(series.index, as_of)
    index = pd.DatetimeIndex(series.index[:position], name=series.index.name)
    values = series.values.iloc[:position]
    if values.empty:
        # No prefix at all: there is no span to report, and the caller's own empty-series refusal
        # is what should speak. Carrying the full span keeps the carrier self-consistent until then.
        return PriceSeries(
            meta=series.meta,
            index=index,
            values=values,
            basis=series.basis,
            source_span=series.source_span,
        )
    return PriceSeries(
        meta=series.meta,
        index=index,
        values=values,
        basis=series.basis,
        source_span=(
            pd.Timestamp(index[0]).date(),
            pd.Timestamp(index[-1]).date(),
        ),
    )


def _select_band[BandType: str](
    score: float,
    bands: tuple[BandType, ...],
    cut_names: tuple[RuleThresholdName, ...],
    thresholds: ResolvedThresholds,
) -> tuple[BandType, float | None]:
    """Return the band ``score`` lands in and the cut that selected it (docstring clauses 4, 5, 11).

    Parameterised over the band vocabulary so the two engines share one selection rather than two
    copies that can drift: ``bands`` is the closed vocabulary in ascending order and ``cut_names``
    the cut that divides each band from the one below, in the same order. The ``zip``'s
    ``strict=True`` is what keeps the 5-bands/4-cuts and 4-bands/3-cuts pairings checked rather than
    assumed.

    The cuts strictly increase — :func:`app.analysis.rules.resolve_thresholds` refuses a set where
    they do not — so walking them in band order and keeping the last one the score clears is the
    same as taking the highest satisfied cut. The lowest band (``very_slow`` for pace, ``hold`` for
    urgency) keeps the implicit ``-inf`` and therefore a ``band_cut`` of ``None``, which is why the
    return type allows it.
    """
    band: BandType = bands[0]
    band_cut: float | None = None
    for candidate, cut_name in zip(bands[1:], cut_names, strict=True):
        cut = thresholds.values[cut_name]
        if score >= cut:
            band = candidate
            band_cut = cut
    return band, band_cut
