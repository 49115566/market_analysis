"""Return and volatility statistics: CAGR, annualised volatility and rolling N-year returns.

This is the first half of the statistics block of the project description ("CAGR since several
start points, rolling 1/3/5/10-year returns, annualized volatility"). Every function here is pure:
it takes a ``float64`` :class:`pandas.Series` (a :class:`~app.analysis.series.PriceSeries`'s
``values``) and returns a number, a series or a ``Mapping[Key, float | None]``. Nothing reads a
clock, a file or a database (plan D1), and nothing resolves a :class:`~app.analysis.settings.
SeriesView` into an argument (M12 does, and the view is why these functions take a bare series).

Four decisions are written down because the code cannot explain them on its own, and each has a
test in ``tests/test_analysis_metrics.py``:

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

The `Key` vocabulary is :mod:`app.analysis.settings`'s closed ``Literal`` (D9). This module owns
eleven of its eighteen members; the other seven belong to M9, which merges its own mapping into
this one. Every member is produced by exactly one place — :func:`return_statistics` — so phase 7 can
attach one explanation per key and cannot miss one.

What this module deliberately does *not* do: the underwater, trend and percentile statistics —
``current_drawdown``, ``deepest_drawdown``, ``share_underwater``, ``longest_underwater``,
``all_time_high_age``, ``trend_deviation`` and ``percentile`` — which are M9's seven keys, even
though :func:`app.analysis.episodes.drawdown` and :func:`app.analysis.peaks.all_time_high` already
exist and would be easy to wire up here; the :class:`~app.analysis.settings.AnalysisResult`
envelope, the ``SeriesView`` plumbing and the ``tnx`` yield guard (M2 owns the guard, M12 the
envelope); and any rendering, persistence or I/O of any kind.

One deliberate asymmetry with :mod:`app.analysis.episodes`, which a reader of the neighbouring
module will look for: ``episodes()`` demands the **full history** because a crash is measured from a
running peak, whereas :func:`rolling_return` is a statement about *the bars it is given*. Passing a
windowed series here is legitimate and means "the rolling return over this view"; it is not a
quiet way to change a definition.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from app.analysis.peaks import full_window_mask, window_start_positions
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


def _require_positive(values: pd.Series[float]) -> None:
    """Refuse an empty series or a non-positive observation, naming the first offender.

    The single guard all three public functions reach (docstring clause 4), so the refusal has one
    message rather than three phrasings. Empty comes first because it is a caller error about the
    input rather than a finding about the data, and it is the one refusal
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
