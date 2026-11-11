"""Peaks and troughs: the all-time high and its age, rolling N-year highs and lows, and the table.

Every function here is pure: it takes a ``float64`` :class:`pandas.Series` (a
:class:`~app.analysis.series.PriceSeries`'s ``values``) and returns a number, a series or a list of
frozen rows. Nothing reads a clock, a file or a database (plan D1), and nothing here decides which
N a view gets — that is the caller's (M12). Five decisions are written down because the code cannot
explain them on its own, and each has a test in ``tests/test_analysis_peaks.py``:

1. **The all-time high keeps the earliest date.** The high is the maximum of the values, and its
   date is the *first* observation that touched it, so a series that reaches a level twice reports
   the day the level was first made. This matches the running-peak clause of
   :mod:`app.analysis.episodes` ("a series that touches its high twice keeps the earlier date: the
   high was made then, and the repeat adds no information"). Rolling highs and lows follow the same
   rule, so a peak list and a drawdown table cannot date the same high differently.
2. **An age is measured to the last observation, not to today.** ``age_days`` is
   ``last_observation - high_date`` in calendar days and ``age_sessions`` is the number of
   *observations* after the high. A series that ends in 2019 reports the age it ended at rather
   than a fabricated 2026 one — the same stance
   :func:`~app.analysis.episodes.current_drawdown` takes. "Age today" is a caller's question and
   needs a caller's date; this module takes none.
3. **Rolling windows are calendar windows, closed at both ends, and only a full window counts.**
   Row ``i`` covers the observations from ``index[i] - DateOffset(years=n)`` to ``index[i]``
   inclusive, found by ``searchsorted`` on the target dates — see :func:`window_start_positions`
   for why pandas' own ``rolling("<n>YE")`` is not an option. A window that reaches back past the
   first observation is *not* a full N-year window, so its row is ``NaN`` rather than the partial
   maximum: a "2-year high" computed from six months of data is a fabricated statistic, exactly as
   the leading ``NaN`` in :func:`~app.analysis.adjust.moving_average` is the honest warm-up.
4. **The peak/trough table reads one row per calendar year of the data.** Row ``n`` covers the
   window ending at the last observation of year ``n``, and the two bounds it carries are **actual
   observation dates**, not the nominal window edges: a chart zoom has to land on a bar. The final
   year contributes its row even while it is incomplete, because "the high of the last twelve
   months" is the row a reader looks for first. Anything finer would be the rolling series again;
   anything coarser would not sort usefully.
5. **These are computed on the history they are given.** The all-time high is only all-time if the
   caller passes the whole history: on a windowed series it is the high *of that window*. Which
   series to pass is M12's decision, and the docstrings say so out loud rather than guessing.

The rolling window cannot be spelled with pandas' own rolling machinery, and that is worth knowing
before editing: ``values.rolling("2YE")`` raises ``ValueError: <2 * YearEnds: month=12> is a
non-fixed frequency``, and ``values.rolling(pd.DateOffset(years=2))`` raises ``... is not compatible
with a datetimelike index``. Calendar-year windows therefore have to be turned into positions once,
which is what :func:`window_start_positions` does; plan R3 asks for it to exist once rather than
twice, and M8's rolling returns import it from here (plan §7 lets ``metrics.py`` import
``series``/``settings``, so this one cross-module import is the price of not writing it twice).

The extremes are computed with a monotonic deque over the precomputed, non-decreasing window starts
— O(n) for the whole series, and the same helper for both directions so the high and the low cannot
drift apart. The earliest-touch **date** a peak or a trough is reported on is decided where a date
actually appears: ``argmax``/``argmin`` in :func:`all_time_high` and in the table's per-window
slice, both of which return the first occurrence and both of which have a tie test. A rolling
series carries values only, so no tie rule is visible in it.

Preconditions these functions rely on instead of re-validating (each belongs to the module that
establishes it): ``values`` is a ``float64`` series over a sorted, unique
:class:`~pandas.DatetimeIndex` with finite positive values, which is
:class:`~app.analysis.series.PriceSeries`'s invariant and what the store enforces on the write path.
The things refused here are caller errors: an empty series (nothing to measure) and a window
shorter than :data:`MIN_WINDOW_YEARS`.

What this module deliberately does *not* do: the ``all_time_high_age`` statistic key (M9 restates
this computation as ``Mapping[Key, float | None]``, and the convention it must inherit is "days
since the earliest-touch high, measured to the last observation"); rolling N-year *returns* (M8,
which shares only the window helper); the yield guard (``build_series``'s, M2 — it must not be
duplicated here); and any rendering, persistence or I/O of any kind.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import deque
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

# A window of zero years is the observation itself, which is not a window; a negative one is a
# look-ahead. Both are caller errors rather than data findings.
MIN_WINDOW_YEARS = 1

# Which end of the window to read. Spelling it once keeps the high and the low on one code path.
Extreme = Literal["max", "min"]


@dataclass(frozen=True)
class AllTimeHigh:
    """The highest observation in the series, with the date it was made and how long ago that was.

    ``date`` is the **earliest** observation that touched ``value`` (docstring clause 1), and the
    two ages are measured from it to the **last observation** rather than to today (clause 2):
    ``age_days`` counts calendar days and ``age_sessions`` counts observations after the high, so a
    market that is still at its high reports ``0`` and ``0``.

    Frozen and free of pandas objects, so — like an :class:`~app.analysis.episodes.Episode` — an
    ``AllTimeHigh`` is hashable and comparable.
    """

    value: float
    date: dt.date
    age_days: int
    age_sessions: int


@dataclass(frozen=True)
class PeakTroughRow:
    """One row of the peak/trough table: a window's high and low, each with the date it was made.

    ``window_start`` and ``window_end`` are **observation dates** taken from the series, never the
    nominal ``index[i] - N years`` boundary (docstring clause 4): a zoom driven by this row has to
    land on a bar. ``window_end`` is the last observation of its calendar year, which for the final,
    possibly incomplete year is the last observation of the series.

    ``high_date`` and ``low_date`` are earliest-touch dates within the window, the same rule
    :func:`all_time_high` applies, so a row's ``high_date`` agrees with what a peak list says about
    that high.
    """

    window_start: dt.date
    window_end: dt.date
    high: float
    high_date: dt.date
    low: float
    low_date: dt.date


def all_time_high(values: pd.Series[float]) -> AllTimeHigh:
    """Return the highest observation of ``values``, its date and its age in days and sessions.

    The high is only "all-time" over the history it is given (docstring clause 5): pass the full
    series, or read the answer as "the high of this window". ``date`` is the first observation to
    touch the maximum, and the ages run from there to the last observation, so a series still at its
    high gives ``age_days == 0`` and ``age_sessions == 0``.

    ``age_sessions`` counts rows, not trading days: it is ``len(values) - 1 - position``, so it is
    the number of observations the series has moved on since the high, which is the only "sessions"
    this module can know without a trading calendar.

    Raises
    ------
    ValueError
        ``values`` is empty: there is no high to date.

    """
    if values.empty:
        raise ValueError("cannot compute an all-time high for an empty series")

    # ``argmax`` returns the first occurrence of the maximum, which is exactly clause 1's rule.
    position = int(np.argmax(values.to_numpy()))
    high_date = pd.Timestamp(values.index[position]).date()
    last_date = pd.Timestamp(values.index[-1]).date()
    return AllTimeHigh(
        value=float(values.iloc[position]),
        date=high_date,
        age_days=(last_date - high_date).days,
        age_sessions=len(values) - 1 - position,
    )


def window_start_positions(
    index: pd.DatetimeIndex, years: int
) -> np.ndarray[tuple[int], np.dtype[np.intp]]:
    """Return, per observation, the first position inside its trailing ``years``-year window.

    ``result[i]`` is ``index.searchsorted(index[i] - DateOffset(years=years), side="left")`` — the
    first observation at or after the window's opening date, which makes the window **inclusive**
    at both ends (clause 3). The result is non-decreasing and clipped at ``0`` for rows too early in
    the series to have a full window; :func:`full_window_mask` is what says which rows those are.

    This exists because pandas cannot express the window: ``rolling("2YE")`` raises ``ValueError:
    <2 * YearEnds: month=12> is a non-fixed frequency`` and ``rolling(DateOffset(years=2))`` raises
    ``... is not compatible with a datetimelike index``. The positions are computed from one
    :class:`~pandas.DateOffset` subtraction per row, so M8's rolling returns and this module's
    rolling extremes go through one implementation of the calendar rule instead of two.

    Raises
    ------
    ValueError
        ``index`` is empty, or ``years < MIN_WINDOW_YEARS``.

    """
    targets = _window_targets(index, years)
    return pd.DatetimeIndex(index).searchsorted(targets, side="left")


def full_window_mask(
    index: pd.DatetimeIndex, years: int
) -> np.ndarray[tuple[int], np.dtype[np.bool_]]:
    """Return, per observation, whether its trailing ``years``-year window is completely covered.

    ``result[i]`` is true when the window's opening date is at or after the first observation, i.e.
    when the series actually holds ``years`` years of history at row ``i``. This is the mask that
    turns the warm-up of a rolling extreme into ``NaN`` instead of a partial maximum (clause 3).

    It is derived from the **same target dates** as :func:`window_start_positions` rather than from
    ``index >= index[0] + DateOffset(years=years)``, and that is not a stylistic choice: the two
    spellings disagree around a leap day, because ``2020-02-29 + 1y`` is ``2021-02-28`` while
    ``2021-02-28 - 1y`` is ``2020-02-28``. A test pins the boundary.

    Raises
    ------
    ValueError
        ``index`` is empty, or ``years < MIN_WINDOW_YEARS``.

    """
    targets = _window_targets(index, years)
    return targets >= pd.DatetimeIndex(index)[0]


def rolling_high(values: pd.Series[float], *, years: int) -> pd.Series[float]:
    """Return the highest observation in the trailing ``years``-year window ending at each row.

    A calendar window, not a row count (clause 3): ``252`` rows is a year of a five-day week and
    eighteen months of a three-day one, which is why the test fixture is chosen where the two
    disagree. Rows whose window is not fully covered are ``NaN`` — the warm-up, never a partial
    maximum — and a series shorter than the window is therefore all ``NaN``.

    Index, length and ``name`` are preserved and the dtype is ``float64``, so the result can be
    plotted beside the prices it came from.

    Raises
    ------
    ValueError
        ``values`` is empty, or ``years < MIN_WINDOW_YEARS`` — a zero or negative window would ask
        for "the row itself" or for a look-ahead, not for a high.

    """
    if values.empty:
        raise ValueError("cannot compute rolling highs for an empty series")
    return _rolling_extreme(values, years=years, kind="max")


def rolling_low(values: pd.Series[float], *, years: int) -> pd.Series[float]:
    """Return the lowest observation in the trailing ``years``-year window ending at each row.

    Exactly :func:`rolling_high`'s contract with the comparison reversed — one helper computes both,
    so the warm-up rule, the tie rule (earliest touch) and the index/name preservation cannot drift
    between them.

    Raises
    ------
    ValueError
        ``values`` is empty, or ``years < MIN_WINDOW_YEARS``, as :func:`rolling_high` refuses them.

    """
    if values.empty:
        raise ValueError("cannot compute rolling lows for an empty series")
    return _rolling_extreme(values, years=years, kind="min")


def peak_trough_table(values: pd.Series[float], *, years: int) -> list[PeakTroughRow]:
    """Return one :class:`PeakTroughRow` per calendar year of the data, oldest year first.

    The cadence is clause 4's: the row for year ``n`` ends at that year's last observation and
    covers the trailing ``years``-year window ending there, so the table is a short, sortable list
    of the windows a reader wants to jump to rather than the whole rolling series again. Years whose
    window is not fully covered are omitted rather than reported with a partial extreme, so a
    two-year table over two years of data is short — and legitimately empty.

    Both bounds and both dates are observation dates from ``values``, because a zoom has to land on
    a bar. The high and low are the same numbers :func:`rolling_high` and :func:`rolling_low` report
    at ``window_end``, and their dates are the earliest-touch dates within that window.

    Raises
    ------
    ValueError
        ``values`` is empty, or ``years < MIN_WINDOW_YEARS``, both through
        :func:`window_start_positions`.

    """
    if values.empty:
        raise ValueError("cannot compute a peak/trough table for an empty series")

    # Refuse a bad window before the pass, and reuse the one calendar rule for the bounds.
    index = pd.DatetimeIndex(values.index)
    starts = window_start_positions(index, years)
    highs = rolling_high(values, years=years).to_numpy()
    lows = rolling_low(values, years=years).to_numpy()
    levels = values.to_numpy()

    # The last observation of each calendar year, in year order: the dict preserves insertion order
    # and the index is sorted, so a later year always overwrites and never interleaves.
    last_position_by_year: dict[int, int] = {}
    for position, stamp in enumerate(index):
        last_position_by_year[int(stamp.year)] = position

    rows: list[PeakTroughRow] = []
    for position in last_position_by_year.values():
        high, low = float(highs[position]), float(lows[position])
        # A NaN is the warm-up: the window is not fully covered, so there is no statistic to show.
        if not (math.isfinite(high) and math.isfinite(low)):
            continue
        start = int(starts[position])
        window = levels[start : position + 1]
        # ``argmax``/``argmin`` return the first occurrence, which is the earliest-touch rule.
        high_position = start + int(np.argmax(window))
        low_position = start + int(np.argmin(window))
        rows.append(
            PeakTroughRow(
                window_start=pd.Timestamp(index[start]).date(),
                window_end=pd.Timestamp(index[position]).date(),
                high=high,
                high_date=pd.Timestamp(index[high_position]).date(),
                low=low,
                low_date=pd.Timestamp(index[low_position]).date(),
            )
        )
    return rows


def _window_targets(index: pd.DatetimeIndex, years: int) -> pd.DatetimeIndex:
    """Return each observation's window-opening date, ``index[i] - DateOffset(years=years)``.

    The one place the calendar subtraction happens — and the one place the two refusals are made,
    since every public window function reaches this first. ``pd.DatetimeIndex`` narrows
    ``Series.index`` (which ``pandas-stubs`` types as ``Index[Any]``) so ``searchsorted``
    type-checks under ``mypy --strict``; it is a no-copy view of the same dates.
    """
    if len(index) == 0:
        raise ValueError("cannot compute a rolling window for an empty series")
    if years < MIN_WINDOW_YEARS:
        raise ValueError(
            f"a rolling window needs at least {MIN_WINDOW_YEARS} year(s), got years={years}"
        )
    dates = pd.DatetimeIndex(index)
    return pd.DatetimeIndex(dates - pd.DateOffset(years=years))


def _rolling_extreme(values: pd.Series[float], *, years: int, kind: Extreme) -> pd.Series[float]:
    """Return the windowed ``kind`` extreme of ``values`` over trailing ``years``-year windows.

    One monotonic deque for both directions: positions in the deque hold candidate extremes with
    their index values decreasing (``max``) or increasing (``min``) from front to back, so the front
    is always the window's answer and a new position only evicts entries it strictly beats. Evicting
    on a *strict* improvement is what keeps an equal value's **earlier** position — the tie rule of
    clause 1 — rather than silently swapping in the later date.

    The starts are non-decreasing (a trailing window only ever opens later), which is what lets the
    front be dropped positionally: no candidate can leave the window before one after it does. Cost
    is O(n) for the whole series, against O(n · window width) for a per-row slice.

    ``NaN`` in the warm-up rows is written by the caller's mask, not computed: no partial extreme is
    ever read, so a value the deque holds from before the window opened can never leak out.
    """
    index = pd.DatetimeIndex(values.index)
    starts = window_start_positions(index, years)
    full = full_window_mask(index, years)
    levels = values.to_numpy()

    out = np.full(len(levels), np.nan, dtype="float64")
    candidates: deque[int] = deque()
    for position in range(len(levels)):
        while candidates and _is_improvement(levels[position], levels[candidates[-1]], kind):
            candidates.pop()
        candidates.append(position)
        while candidates[0] < starts[position]:
            candidates.popleft()
        if full[position]:
            out[position] = levels[candidates[0]]
    result = pd.Series(out, index=values.index, dtype="float64", name=values.name)
    return result


def _is_improvement(candidate: float, incumbent: float, kind: Extreme) -> bool:
    """Return whether ``candidate`` strictly beats ``incumbent`` for ``kind``.

    Strict, so an equal value never evicts the earlier position: the tie rule of clause 1
    (earliest touch) is enforced here, once, for both extremes.
    """
    if kind == "max":
        return bool(candidate > incumbent)
    return bool(candidate < incumbent)
