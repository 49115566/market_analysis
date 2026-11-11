"""The statistics block: returns, volatility, time underwater, trend and percentile.

This is the whole statistics block of the project description — "CAGR since several start points,
rolling 1/3/5/10-year returns, annualized volatility" in :func:`return_statistics` (M8) and the
underwater, trend and percentile statistics in :func:`underwater_and_trend_statistics` (M9). Every
function here is pure: it takes a ``float64`` :class:`pandas.Series` (a
:class:`~app.analysis.series.PriceSeries`'s ``values``) and returns a number, a series or a
``Mapping[Key, float | None]``. Nothing reads a clock, a file or a database (plan D1), and nothing
resolves a :class:`~app.analysis.settings.SeriesView` into an argument (M12 does, and the view is
why these functions take a bare series).

Nine decisions are written down because the code cannot explain them on its own, and each has a
test in ``tests/test_analysis_metrics.py``. The first four are the return and volatility half
(M8); clauses 5 to 9 are the underwater, trend and percentile half (M9).

1. **CAGR is geometric over *calendar* days**, ``(last / start) ** (DAYS_PER_YEAR / days) - 1``
   with :data:`DAYS_PER_YEAR` = 365.25 — the same constant ``health.py`` and ``cli.py`` already use
   for "how many years is this series" (plan D12). Days, never a session count: 730 days is
   1.9986 years, not 2, so a 730-day doubling is 41.45 % and not the 41.42 % a "two years" spelling
   would report. The annualisation is an **extrapolation** when the span is under a year, and a
   90-day history will happily produce a 900 % CAGR; that is the definition, not a bug, but
   phase 7's explanation has to inherit the caveat rather than present the number as a forecast.
2. **Volatility is one trailing sample stdev of *log* returns**, annualised by
   ``sqrt(SESSIONS_PER_YEAR)``: ``std(ddof=1)`` over :data:`VOLATILITY_WINDOW` sessions, read at the
   last observation. This is deliberately the convention
   :func:`app.analysis.episodes.volatility_thresholds` already uses — plan §7 forbids importing it,
   so the three choices (log returns, ``ddof=1``, ``sqrt(252)``) are *restated* here and a test pins
   the restatement against that function's output. If the two ever drift, the volatility number
   beside a crash episode would disagree with the yardstick that fired it.
3. **Rolling returns are *calendar* windows, inclusive at both ends, and only a full window
   counts.** Row ``i`` is ``values[i] / values[start] - 1`` where ``start`` is the first observation
   at or after ``index[i] - DateOffset(years=n)``; rows whose window reaches back past the first
   observation are ``NaN``. The window arithmetic is *not* reimplemented here: it is
   :func:`app.analysis.peaks.window_start_positions` and
   :func:`app.analysis.peaks.full_window_mask`, per plan R3 and that module's own docstring
   ("M8's rolling returns import it from here"). Plan §7's table lists only ``numpy``/``pandas``/
   ``settings``/``series`` for this module, so the import is worth naming: it is a pure sibling
   module, the §7 purity walk looks for ``sqlite3``/``pathlib``/``datetime.now`` rather than for
   module names, and the alternative — a second implementation of the calendar rule — is exactly
   what R3 exists to prevent.
4. **A non-positive value is refused, not turned into a ``NaN`` statistic.** ``np.log(0)`` is
   ``-inf`` and ``np.log(-1)`` is ``NaN``, either of which poisons a volatility into
   ``NaN``/``inf`` — a number phase 7 cannot explain. The store refuses these on write and
   :mod:`app.ingest.validate` flags them on read, so seeing one here means a hand-built series or a
   future adapter went wrong, and one guard names the observation.

5. **Time underwater is measured in *calendar days*, interval-style, from the peak.** Both
   ``share_underwater`` and ``longest_underwater`` are derived from the intervals of
   :func:`app.analysis.episodes.drawdown` — a stretch opens at the observation that made the last
   high and closes at the first observation back at it, or at the last observation if it is still
   open — which is the same convention as :attr:`app.analysis.episodes.Episode.underwater_days`.
   Days, not bars, so the statistic and the episode table beside it mean the same thing by
   "underwater" (plan Q8: "using days in the statistics block"). On the plan's own fixture
   ``[100, 120, 90, 60, 130]`` over consecutive days that is a 3-day stretch and a share of
   ``0.75``, not the ``2/5`` a bar count would report. Nothing here takes a crash threshold: the
   statistics are about *any* time below a previous high, so a 15 % dip counts even when the
   episode rule at 20 % ignores it.
6. **A run is closed by a value exactly equal to the running peak.** ``drawdown`` is
   ``value / cummax - 1.0``, and IEEE division of a finite number by itself is exactly ``1.0``, so
   ``value == cummax`` gives exactly ``0.0`` and the ``< 0.0`` test needs no epsilon — the same
   discipline as :mod:`app.ingest.validate`'s binary-exact 25 % boundary (R13). A series that ends
   at a new high therefore never opens a run, and its share underwater is ``0.0`` while its longest
   stretch is ``None``: zero time underwater is a fact, but a stretch that never happened has no
   length.
7. **The trend is a closed-form OLS of ``log(value)`` on *calendar* days since the first
   observation**, not ``np.polyfit`` over row positions. Days, because a business-day series with a
   holiday gap has to give the same slope as a densely sampled one (clause 1's calendar rule in a
   new place); closed-form because ``polyfit`` on day-scale ``x`` is badly conditioned and raises
   ``RankWarning`` on a degenerate fit. ``annualised_slope`` is ``exp(slope_per_day *
   DAYS_PER_YEAR) - 1`` so it is directly comparable to :func:`cagr`, and
   :func:`trend_deviation` is the **fractional** distance from the fitted line,
   ``price / fitted - 1``, which is ``0.0`` on an exact exponential and the unit a dashboard reads.
   ``R²`` is computed over the log values; a flat series has no variance to explain and reports
   ``1.0``, since its own line fits it perfectly. On an exact exponential the deviation is ``0.0``
   to float noise rather than bit-for-bit, because the last residual is one residual of many and
   ordinary least squares only makes the residuals *sum* to zero.
8. **The percentile is the *rank of the last observation*, not a level.**
   ``percentile_rank`` answers "what fraction of this history is at or below the current level",
   ``(count(<= last) - 1) / (n - 1)``, so the highest observation reads ``1.0`` and the lowest
   ``0.0``. It is not ``np.percentile(history, p)``, which is the inverse operation: it takes a rank
   and returns a level. The tie convention is the weak rank rescaled to ``[0, 1]`` rather than
   ``count(< last) / (n - 1)``, and the fixture that separates them is ``[1, 2, 2]``: the last
   observation *is* the highest, so the answer must be ``1.0`` and not ``0.5``.
9. **Both mappings are merged by the caller, never inside a function.** :func:`return_statistics`
   produces exactly its eleven keys and :func:`underwater_and_trend_statistics` exactly its seven,
   so ``{**return_statistics(v), **underwater_and_trend_statistics(v)}`` is every member of ``Key``
   — which the merge's test proves by union, and which is what lets phase 7 attach one explanation
   per key and miss none.

The `Key` vocabulary is :mod:`app.analysis.settings`'s closed ``Literal`` (D9), and this module owns
all eighteen of its members across the two entry points of clause 9. Every member is produced by
exactly one of them.

Two cross-module imports are the price of one definition per number, and plan §7's table is a
*purity* list — ``numpy``/``pandas``/``settings``/``series`` — not an import ban: the §7 walk looks
for ``sqlite3``/``pathlib``/``datetime.now``, and both modules imported here are pure siblings.
:func:`app.analysis.peaks.window_start_positions` owns the calendar-window arithmetic (clause 3, and
that module's own docstring says "M8's rolling returns import it from here"), and the underwater
statistics read :func:`app.analysis.episodes.drawdown` / ``current_drawdown`` / ``deepest_drawdown``
plus :func:`app.analysis.peaks.all_time_high` rather than restating them — ``episodes`` says out
loud that there is "deliberately no second ``underwater()`` name for the same series", so a local
copy of ``value / cummax - 1`` here would be exactly the second definition it refuses. M8's
restatement of the *volatility* convention is the one place a copy is right, because plan §7's
wording pointed at it; the drawdown curve is not.

What this module deliberately does *not* do: the
:class:`~app.analysis.settings.AnalysisResult` envelope, the ``SeriesView`` plumbing and the ``tnx``
yield guard (M2 owns the guard, M12 the envelope); the crash-episode table and the all-time-high
record themselves (M5/M7 own them, and clause 5 only reads their numbers); and any rendering,
persistence or I/O of any kind.

One deliberate asymmetry with :mod:`app.analysis.episodes`, which a reader of the neighbouring
module will look for: ``episodes()`` demands the **full history** because a crash is measured from a
running peak, whereas :func:`rolling_return` is a statement about *the bars it is given*. Passing a
windowed series here is legitimate and means "the rolling return over this view"; it is not a
quiet way to change a definition. The same asymmetry applies to every statistic in
:func:`underwater_and_trend_statistics` — including the percentile, which is explicitly "of its own
history over the selected window" (the description's phrase), so a windowed series is the intended
input and not a mistake.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.analysis.episodes import current_drawdown, deepest_drawdown, drawdown
from app.analysis.peaks import all_time_high, full_window_mask, window_start_positions
from app.analysis.settings import Key

# How many calendar days a year holds for annualisation (plan D12): the same 365.25 ``health.py``
# and ``cli.py`` use. Stated as its own constant because "a year is 365.25 days" is a decision, and
# a 365-day spelling would report a different CAGR for every span that is not a whole year.
DAYS_PER_YEAR = 365.25

# The annualisation factor for a per-session stdev: the square root of the number of sessions in a
# year. Restated from :mod:`app.analysis.episodes` rather than imported, which plan §7 requires and
# a test pins the restatement against.
SESSIONS_PER_YEAR = 252

# The trailing window of log returns the volatility statistic is measured over: one trading year of
# sessions. Sessions rather than a calendar window because this is a *sample* stdev, and a 365-day
# calendar window over a five-day week holds a variable number of observations.
VOLATILITY_WINDOW = 252

# The sample-stdev divisor. ``ddof=1`` because these are returns *sampled* from a process, not a
# population of them; ``ddof=0`` would report 0.15874508 where the convention gives 0.15906099 on
# the same designed window, and a test separates the two.
STDEV_DDOF = 1

# A stdev over one observation is a divide by zero; one trailing session is a single return and no
# spread at all. ``window=None`` (the whole sample) is the documented alternative reading.
MIN_VOLATILITY_WINDOW = 2

# A CAGR needs a start and an end. One point has no return, so the answer is ``None`` — "not
# measurable" — rather than 0 % or an exception (plan §8.1: "CAGR over a single point is None").
MIN_POINTS_FOR_CAGR = 2

# A straight line through one point is not a trend (clause 7): with no spread in ``x`` there is no
# slope to estimate, so the fit is ``None`` rather than a confident number read off a single bar.
MIN_POINTS_FOR_TREND = 2

# The percentile is a *position among other observations* (clause 8). One observation is trivially
# both the highest and the lowest of its own history, which is a tautology rather than a rank, so
# the answer there is ``None``.
MIN_PERCENTILE_POINTS = 2

# Which horizons get a ``cagr_<n>y`` key, longest first (plan Q5). A ``dict`` rather than an
# f-string because ``f"cagr_{n}y"`` is a ``str`` and mypy strict refuses it where a ``Key`` is
# wanted: this mapping is the one place a horizon becomes a name.
CAGR_KEYS: dict[int, Key] = {
    20: "cagr_20y",
    15: "cagr_15y",
    10: "cagr_10y",
    5: "cagr_5y",
    3: "cagr_3y",
}

# Which horizons get a ``rolling_return_<n>y`` key, shortest first. The same four horizons Q5 picks
# for the rolling windows and M7 uses for the rolling extremes, so the three read together.
ROLLING_RETURN_KEYS: dict[int, Key] = {
    1: "rolling_return_1y",
    3: "rolling_return_3y",
    5: "rolling_return_5y",
    10: "rolling_return_10y",
}


@dataclass(frozen=True)
class TrendFit:
    """A log-linear trend line: the slope a reader compares to CAGR, and the line itself (clause 7).

    ``slope_per_day`` is in **log** units per calendar day, and ``annualised_slope`` is
    ``exp(slope_per_day * DAYS_PER_YEAR) - 1`` — the same unit and the same annualisation as
    :func:`cagr`, so on an exact exponential the two agree to float noise rather than merely
    "looking similar". ``intercept`` is ``log(value)`` at the first observation, because the fit's
    ``x`` is *days since the first observation* and therefore starts at zero; phase 6 draws the line
    from ``exp(intercept + slope_per_day * days)`` without a second fit.

    ``r_squared`` is computed over the log values, so the arithmetic and the fit share one scale,
    and a series with no spread in ``y`` at all reports ``1.0``: its own flat line fits it
    perfectly, and ``0.0`` would claim a trend it does not have.

    Frozen and scalars-only, so — like an :class:`~app.analysis.episodes.Episode` and an
    :class:`~app.analysis.peaks.AllTimeHigh` — a ``TrendFit`` is hashable and comparable.
    """

    slope_per_day: float
    annualised_slope: float
    intercept: float
    r_squared: float


def cagr(values: pd.Series[float], *, years: int | None = None) -> float | None:
    """Return the compound annual growth rate of ``values``, or ``None`` when unmeasurable.

    ``years=None`` measures over the whole history it is given; ``years=n`` measures over the
    trailing ``n``-year **calendar** window ending at the last observation, on exactly the rule
    :func:`rolling_return` uses — the first observation at or after the anniversary — so
    ``cagr(values, years=3)`` and the last value of ``rolling_return(values, years=3)`` are the same
    number computed the same way. A series that does not hold ``n`` full years of history returns
    ``None`` (plan Q5: the skip is *reported* rather than a ``NaN`` smuggled into the statistics
    block), which a ``Mapping[Key, float | None]`` expresses directly.

    ``None`` is also the answer for a single observation and for a zero-day span: an annualised
    growth rate over no time is not zero, it is undefined.

    The exponent is ``DAYS_PER_YEAR / days`` with ``days`` in **calendar** days between the two
    observations, never a session count and never an assumption that the span is a whole number of
    years (docstring clause 1). Over a span shorter than a year this is an extrapolation.

    Raises
    ------
    ValueError
        ``values`` is empty, or holds a non-positive observation (clause 4) — a logarithm and a
        ratio are both meaningless there.

    """
    _require_positive(values)
    if len(values) < MIN_POINTS_FOR_CAGR:
        return None

    start_position = 0
    if years is not None:
        index = pd.DatetimeIndex(values.index)
        # The same mask the rolling returns use: spanning *exactly* n years is a full window,
        # spanning less is not, and the leap-day asymmetry is inside the helper.
        if not bool(full_window_mask(index, years)[-1]):
            return None
        start_position = int(window_start_positions(index, years)[-1])

    first_day = pd.Timestamp(values.index[start_position]).date()
    last_day = pd.Timestamp(values.index[-1]).date()
    days = (last_day - first_day).days
    if days == 0:
        return None

    start_value = float(values.iloc[start_position])
    # Typed as its own name because ``pandas-stubs`` types float ``**`` as ``Any``: the cast at the
    # boundary is what makes the declared ``float | None`` honest without a ``# type: ignore``.
    rate: float = (float(values.iloc[-1]) / start_value) ** (DAYS_PER_YEAR / days) - 1.0
    return rate


def annualised_volatility(
    values: pd.Series[float], *, window: int | None = VOLATILITY_WINDOW
) -> float | None:
    """Return the annualised standard deviation of log returns at the last observation.

    The default reading (docstring clause 2) is the trailing :data:`VOLATILITY_WINDOW` sessions —
    one trading year — so the number is comparable across a 1927-onward index and a 2014-onward
    crypto series, and it is the same yardstick :func:`app.analysis.episodes.volatility_thresholds`
    multiplies by ``k`` to fire a volatility-scaled crash. ``window=None`` measures the whole sample
    instead, and ``window=n`` any other trailing count of sessions; the alternative convention is
    therefore one argument away rather than a rewrite.

    ``None`` is the honest answer during the warm-up: a ``window``-session stdev needs ``window``
    returns, so a series of exactly ``window`` observations has no measurable volatility yet. That
    is the same stance :func:`app.analysis.peaks.rolling_high` takes for an unfilled window — no
    full window, no statistic — rather than a confident number computed from three days of data.

    A flat series returns exactly ``0.0`` once the window is full: zero volatility is a fact, not a
    missing answer, and it is distinct from the ``None`` of a warm-up.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation (clause 4), or ``window`` is
        neither ``None`` nor at least :data:`MIN_VOLATILITY_WINDOW` sessions — a one-session window
        asks for the spread of a single return.

    """
    _require_positive(values)
    if window is not None and window < MIN_VOLATILITY_WINDOW:
        raise ValueError(
            f"a volatility window needs at least {MIN_VOLATILITY_WINDOW} sessions of returns, or "
            f"None for the whole sample; got window={window}"
        )

    # ``np.log`` on a Series types as an ``ndarray`` under ``pandas-stubs``, so the log-return
    # series is rebuilt explicitly rather than by attribute call on a mistyped value — the same
    # spelling :func:`app.analysis.episodes.volatility_thresholds` uses, for the same reason.
    logged = pd.Series(np.log(values.to_numpy()), index=values.index, dtype="float64")
    returns = logged.diff()

    stdev: float
    if window is None:
        # The whole sample: the first row is the unavoidable ``NaN`` of a ``diff`` and ``std``
        # drops it, so the count is ``len(values) - 1``.
        stdev = float(returns.std(ddof=STDEV_DDOF))
    else:
        rolling = returns.rolling(window, min_periods=window).std(ddof=STDEV_DDOF)
        stdev = float(rolling.iloc[-1])

    if not math.isfinite(stdev):
        return None
    return stdev * math.sqrt(SESSIONS_PER_YEAR)


def rolling_return(values: pd.Series[float], *, years: int) -> pd.Series[float]:
    """Return the trailing ``years``-year simple return ending at each observation.

    A **calendar** window, not a row count (docstring clause 3): ``252`` rows is a year of a
    five-day week and eighteen months of a three-day one, so a ``rolling(252)`` spelling would be
    wrong about a decade of daily history while passing a test named "rolling 1 year". Row ``i`` is
    ``values[i] / values[start] - 1`` where ``start`` is the first observation at or after
    ``index[i] - DateOffset(years=years)``, which makes the window inclusive at both ends. Rows
    whose window reaches back past the first observation are ``NaN`` — the warm-up, never a
    partial-window return — and a series shorter than the window is therefore all ``NaN``.

    The result is simple (not log) return, the unit a dashboard reads as "up 12 % over three
    years". Index, length and ``name`` are preserved and the dtype is ``float64``, so the series can
    be plotted beside the prices it came from.

    Unlike :func:`app.analysis.episodes.episodes`, this is a statement about the bars it is given:
    a windowed series is legitimate and means "the rolling return over this view".

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation (clause 4), or ``years`` is below
        :data:`app.analysis.peaks.MIN_WINDOW_YEARS` — refused through the shared window helper
        rather than by a second check here.

    """
    _require_positive(values)

    # One calendar rule for the whole package: the positions and the "is it full?" mask come from
    # :mod:`app.analysis.peaks`, so this function and the rolling extremes cannot disagree about
    # where a window opens or what a partial window is worth.
    index = pd.DatetimeIndex(values.index)
    starts = window_start_positions(index, years)
    full = full_window_mask(index, years)

    levels = values.to_numpy()
    out = np.full(len(levels), np.nan, dtype="float64")
    out[full] = levels[full] / levels[starts[full]] - 1.0
    result: pd.Series[float] = pd.Series(out, index=values.index, dtype="float64", name=values.name)
    return result


def return_statistics(values: pd.Series[float]) -> dict[Key, float | None]:
    """Return this milestone's eleven statistics, keyed by the closed ``Key`` literal.

    Insertion order is fixed and deliberate — ``cagr``, the five CAGR horizons longest first,
    ``volatility``, then the four rolling returns shortest first — so M9 can merge its own mapping
    into this one
    (``{**return_statistics(v), **underwater_and_trend_statistics(v)}``) and M12's CLI can print a
    deterministic block without sorting keys that have a natural reading order.

    Each ``rolling_return_<n>y`` is the **latest** value of its rolling series — the trailing
    ``n``-year return as of the last observation, which is what "the rolling 1-year return" means on
    a dashboard — or ``None`` while that window is still warming up. Each ``cagr_<n>y`` is
    ``None`` when the history is shorter than ``n`` years (plan Q5's "reported rather than a
    ``NaN``"), so phase 7 must have an explanation for the skip as well as for the number.

    Takes a bare ``float64`` series, not a :class:`~app.analysis.series.PriceSeries` and not a
    :class:`~app.analysis.settings.SeriesView`: every other function in this package takes values,
    and assembling the envelope is M12's.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation, through every function here.

    """
    _require_positive(values)

    statistics: dict[Key, float | None] = {"cagr": cagr(values)}
    for years, key in CAGR_KEYS.items():
        statistics[key] = cagr(values, years=years)
    statistics["volatility"] = annualised_volatility(values)
    for years, key in ROLLING_RETURN_KEYS.items():
        latest = float(rolling_return(values, years=years).iloc[-1])
        statistics[key] = None if not math.isfinite(latest) else latest
    return statistics


def linear_trend(values: pd.Series[float]) -> TrendFit | None:
    """Return the log-linear trend of ``values``, or ``None`` when it cannot be fitted.

    A closed-form least-squares fit of ``log(value)`` on ``x = (date - first date).days`` (docstring
    clause 7), so the slope is a growth rate **per calendar day** and a business-day series with a
    holiday gap fits the same line as a densely sampled one. ``np.polyfit`` would be the obvious
    spelling and is deliberately not used: it is badly conditioned on day-scale ``x``, it raises
    ``RankWarning`` on a degenerate fit, and ``pandas-stubs`` types its result as ``Any``.

    ``slope_per_day`` is in log units per day, ``annualised_slope`` is
    ``exp(slope_per_day * DAYS_PER_YEAR) - 1`` — the same unit and annualisation as :func:`cagr`, so
    the two agree on an exact exponential — and ``intercept`` is the fitted ``log(value)`` at the
    first observation, which is where the fit's ``x`` starts. ``r_squared`` is ``1 - ss_res/ss_tot``
    over the log values, and exactly ``1.0`` when there is no spread to explain: a flat series is
    fitted perfectly by its own horizontal line.

    ``None`` is the answer for fewer than :data:`MIN_POINTS_FOR_TREND` observations, for a zero
    **span** (every observation on one date, so ``Σ(x-x̄)² == 0`` and the slope is undefined), and
    for any non-finite intermediate — the same habit :func:`annualised_volatility` has, because a
    ``NaN`` escaping into the statistics block is a number phase 7 cannot explain.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation: ``log`` of one is ``-inf``/``NaN``
        (clause 4), which would poison every field of the fit at once.

    """
    _require_positive(values)
    if len(values) < MIN_POINTS_FOR_TREND:
        return None

    index = pd.DatetimeIndex(values.index)
    # Days since the first observation, as floats: ``x`` starts at zero, which keeps the intercept
    # meaningful and the conditioning far better than absolute timestamps would be.
    x = np.asarray((index - index[0]).days, dtype="float64")
    logged = np.log(values.to_numpy(dtype="float64"))

    if float(logged.max() - logged.min()) == 0.0:
        # Every value is bit-identical, so the fit is the flat line through them — exactly zero
        # slope and ``R² = 1.0``, the definition of a perfect fit. Written as its own case rather
        # than left to the arithmetic because ``Σ(y - ȳ)²`` is then a sum of rounding noise
        # (the mean of ``n`` copies of ``v`` is not always exactly ``v``), and dividing by it would
        # report a meaningless ``R²`` for a series with no spread to explain.
        return TrendFit(
            slope_per_day=0.0,
            annualised_slope=0.0,
            intercept=float(logged[0]),
            r_squared=1.0,
        )

    x_mean = float(x.mean())
    y_mean = float(logged.mean())
    dx = x - x_mean
    sxx = float(np.dot(dx, dx))
    if sxx == 0.0:
        # Every observation on one date: there is no line to fit through a single abscissa.
        return None

    slope = float(np.dot(dx, logged - y_mean) / sxx)
    intercept = y_mean - slope * x_mean
    residual = logged - (intercept + slope * x)
    ss_res = float(np.dot(residual, residual))
    ss_tot = float(np.dot(logged - y_mean, logged - y_mean))
    r_squared = 1.0 - ss_res / ss_tot

    try:
        annualised = math.exp(slope * DAYS_PER_YEAR) - 1.0
    except OverflowError:
        # A slope that large is not a market trend; "not measurable" is the honest answer rather
        # than an exception from a statistic that is only ever a number or a ``None``.
        return None

    if not all(math.isfinite(value) for value in (slope, intercept, r_squared, annualised)):
        return None
    return TrendFit(
        slope_per_day=slope,
        annualised_slope=annualised,
        intercept=intercept,
        r_squared=r_squared,
    )


def trend_deviation(values: pd.Series[float]) -> float | None:
    """Return how far the last observation sits from its log-linear trend, as a fraction.

    Signed ``value / fitted - 1`` — above the line is positive, below it negative — which is ``0.0``
    on an exact exponential and is the unit phase 7 explains as a percentage (docstring clause 7).
    The log residual is what the fit's ``R²`` is computed from; the fractional form is what a reader
    is owed, and the two differ by exactly the ``exp`` they are computed through.

    ``None`` whenever :func:`linear_trend` cannot fit a line: fewer than two observations, a zero
    span, or a non-finite result.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation, through :func:`linear_trend`.

    """
    fit = linear_trend(values)
    if fit is None:
        return None

    index = pd.DatetimeIndex(values.index)
    days = (pd.Timestamp(index[-1]) - pd.Timestamp(index[0])).days
    fitted_log = fit.intercept + fit.slope_per_day * days
    deviation = math.exp(math.log(float(values.iloc[-1])) - fitted_log) - 1.0
    if not math.isfinite(deviation):
        return None
    return deviation


def percentile_rank(values: pd.Series[float]) -> float | None:
    """Return the rank of the **last observation** within its own history, in ``[0, 1]``.

    The question is "what fraction of this history is at or below the current level", so the highest
    observation reads ``1.0`` and the lowest ``0.0``. The weak rank is rescaled to the interval by
    ``(count(values <= last) - 1) / (n - 1)`` (docstring clause 8): with ``n`` observations there
    are ``n - 1`` *other* observations, and ``count - 1`` of them are at or below the last one.

    This is **not** ``np.percentile(history, p)``, which is the inverse operation — it takes a rank
    and returns a level — and a test pins the disagreement on the same data so the name cannot
    mislead. The tie convention is what separates this from ``count(values < last) / (n - 1)``:
    on ``[1, 2, 2]`` the last observation *is* the highest, so the answer is ``1.0`` and not
    ``0.5``. A flat series is therefore ``1.0`` throughout: every observation, including the last,
    is at the top of its own range.

    ``None`` for fewer than :data:`MIN_PERCENTILE_POINTS` observations: one point is trivially both
    the highest and the lowest of its history, which is a tautology rather than a rank.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation (clause 4). The rank itself does not
        need positivity, but one guard for the block is what keeps the refusals uniform.

    """
    _require_positive(values)
    if len(values) < MIN_PERCENTILE_POINTS:
        return None

    levels = values.to_numpy(dtype="float64")
    at_or_below = int(np.count_nonzero(levels <= float(levels[-1])))
    rank: float = (at_or_below - 1) / (len(levels) - 1)
    return rank


def share_underwater(values: pd.Series[float]) -> float | None:
    """Return the fraction of the series' calendar span spent below a previous high.

    Derived from the intervals of :func:`app.analysis.episodes.drawdown` (docstring clause 5), not
    from ``episodes()``: the definition of "underwater" does not depend on any crash threshold, so a
    15 % dip counts here even where a 20 % episode rule ignores it. ``0.0`` means the series never
    fell below a previous high — a fact, not a missing answer — and that is what a series making
    only new highs reports.

    The unit is **calendar days over the span's calendar days**, so a long weekend between two bars
    is three days underwater rather than one step; on the plan's fixture ``[100, 120, 90, 60, 130]``
    over consecutive days the answer is ``3/4 = 0.75``, not the ``2/5`` a bar count would give.

    ``None`` when the span is zero days: a share of no time is undefined rather than 0 %.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation, through :func:`drawdown` and
        :func:`_require_positive`.

    """
    _require_positive(values)
    span = _span_days(values)
    if span == 0:
        return None

    underwater_days = sum((end - start).days for start, end in _underwater_runs(values))
    share: float = underwater_days / span
    return share


def longest_underwater(values: pd.Series[float]) -> float | None:
    """Return the length in calendar days of the longest stretch below a previous high.

    The same intervals and the same unit as :func:`share_underwater` (docstring clause 5), so the
    two numbers always describe the same stretches, and the interval's start is the observation that
    made the running high that the drawdown is measured from — the same ``peak_date`` an
    :class:`~app.analysis.episodes.Episode` would report.

    ``None`` when there is no stretch at all, which is *not* the same statement as
    :func:`share_underwater`'s ``0.0``: zero time underwater is a measurement, whereas a stretch
    that never happened has no length. A series still under water at the last observation
    contributes the stretch running to that last observation, never to a clock.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation, through :func:`drawdown` and
        :func:`_require_positive`.

    """
    _require_positive(values)
    lengths = [(end - start).days for start, end in _underwater_runs(values)]
    if not lengths:
        return None
    return float(max(lengths))


def underwater_and_trend_statistics(values: pd.Series[float]) -> dict[Key, float | None]:
    """Return M9's seven statistics, keyed by the closed ``Key`` literal.

    Insertion order is fixed and deliberate — the two drawdowns, then the two underwater
    statistics, then the high's age, the trend deviation and the percentile — so
    ``{**return_statistics(v), **underwater_and_trend_statistics(v)}`` is every member of ``Key``
    (docstring clause 9) and M12's CLI prints a deterministic block. The two mappings are disjoint
    and a test proves that by union rather than by merging them here: :func:`return_statistics` must
    keep producing exactly its own eleven keys.

    ``current_drawdown``, ``deepest_drawdown`` and ``all_time_high_age`` are the numbers
    :mod:`app.analysis.episodes` and :mod:`app.analysis.peaks` already define — read from there
    rather than recomputed, so the statistic beside an episode table cannot disagree with it
    (``all_time_high_age`` is the ``age_days`` measured to the last observation, not to today).

    Every value is either a finite ``float`` or ``None``, never a ``NaN``: ``None`` is the "not
    measurable on this history" skip that phase 7 explains, and it appears only on a degenerate
    input (fewer than two observations, or a zero span), never on a real series.

    Takes a bare ``float64`` series, not a :class:`~app.analysis.series.PriceSeries` and not a
    :class:`~app.analysis.settings.SeriesView`: every other function in this package takes values,
    and assembling the envelope is M12's.

    Raises
    ------
    ValueError
        ``values`` is empty or holds a non-positive observation, through :func:`_require_positive`.

    """
    _require_positive(values)
    statistics: dict[Key, float | None] = {
        "current_drawdown": current_drawdown(values),
        "deepest_drawdown": deepest_drawdown(values),
        "share_underwater": share_underwater(values),
        "longest_underwater": longest_underwater(values),
        "all_time_high_age": float(all_time_high(values).age_days),
        "trend_deviation": trend_deviation(values),
        "percentile": percentile_rank(values),
    }
    return statistics


def _underwater_runs(values: pd.Series[float]) -> list[tuple[dt.date, dt.date]]:
    """Return the disjoint ``(peak date, end date)`` intervals spent below a previous high.

    A run opens at the observation that made the running high the drawdown is measured from and
    closes at the first observation **back at that high** — ``drawdown`` is exactly ``0.0`` there,
    because ``value / cummax - 1.0`` with ``value == cummax`` is exactly ``1.0 - 1.0`` (docstring
    clause 6) — or at the last observation if the series is still under water. That is the interval
    convention :attr:`app.analysis.episodes.Episode.underwater_days` uses, so the statistics and the
    episode table mean the same thing by "underwater", and the two are derived from one curve
    (:func:`app.analysis.episodes.drawdown`) rather than from a second implementation of it.

    No threshold is involved anywhere: a run exists whether or not it would count as a crash, which
    is why a 15 % dip contributes to these statistics at a 20 % crash setting.

    The running peak moves only on a *strictly* higher close, so a series that touches its high
    twice keeps the earlier date — the rule :mod:`app.analysis.episodes` and
    :mod:`app.analysis.peaks` both state.
    """
    index = pd.DatetimeIndex(values.index)
    days = [pd.Timestamp(stamp).date() for stamp in index]
    curve = drawdown(values).to_numpy(dtype="float64")

    runs: list[tuple[dt.date, dt.date]] = []
    peak_day = days[0]
    open_day: dt.date | None = None
    for day, level in zip(days, curve, strict=True):
        if level < 0.0:
            if open_day is None:
                open_day = peak_day
        elif open_day is not None:
            # Back at (or above) the peak: the stretch ends here and a new high was just made.
            runs.append((open_day, day))
            open_day = None
            peak_day = day
        else:
            peak_day = day

    if open_day is not None:
        runs.append((open_day, days[-1]))
    return runs


def _span_days(values: pd.Series[float]) -> int:
    """Return the calendar-day span from the first observation to the last, both inclusive.

    One spelling of "how long is this series" for the underwater statistics, so ``share_underwater``
    can never take its numerator from one series and its denominator from another reading of the
    same span.
    """
    index = pd.DatetimeIndex(values.index)
    return (pd.Timestamp(index[-1]) - pd.Timestamp(index[0])).days


def _require_positive(values: pd.Series[float]) -> None:
    """Refuse an empty series or a non-positive observation, naming the first offender.

    The single guard every public function in this module reaches (docstring clause 4), so the
    refusal has one message rather than several phrasings. Empty comes first because it is a caller
    error about the input rather than a finding about the data, and it is the one refusal
    :mod:`app.analysis.episodes` and :mod:`app.analysis.peaks` also make.

    ``argmax`` over the boolean mask finds the **first** non-positive observation, so a series with
    several reports the earliest: a reader repairing data wants the first bad row, not the last
    one. The date and the value are both in the message, because "non-positive price" alone does not
    say which bar to look at.
    """
    if values.empty:
        raise ValueError("cannot compute a return statistic for an empty series")

    levels = values.to_numpy()
    non_positive = levels <= 0.0
    if not bool(non_positive.any()):
        return

    position = int(np.argmax(non_positive))
    day = pd.Timestamp(values.index[position]).date()
    raise ValueError(
        f"a return statistic needs strictly positive values, but the observation on "
        f"{day.isoformat()} is {float(levels[position])}"
    )
