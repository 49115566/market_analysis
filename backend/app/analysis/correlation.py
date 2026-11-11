"""Cross-market alignment, the correlation matrix, and the combined crash timeline.

Every function here is pure: it takes :class:`~app.analysis.series.PriceSeries` objects or an
:class:`AlignedSeries` and returns a number, a frame, a frozen record or a list of
:class:`~app.analysis.episodes.Episode` values. Nothing reads a clock, a file or a database (plan
D1), and nothing assembles an :class:`~app.analysis.settings.AnalysisResult` (M12 does).

Seven decisions are written down because the code cannot explain them on its own, and each has a
section of ``tests/test_analysis_correlation.py`` named after it:

1. **Alignment is an *inner* join, and the paired count is the headline number.** Two markets do
   not share a calendar: ``dax`` and ``sp500`` share 9 588 dates over their full history and 2 715
   in 2010-2020 against 2 785 and 2 769 of their own, so a daily inner join discards about 2.5 %
   of each side (plan §2.7, R11). A correlation is a *paired-observation* statistic, so
   :func:`align` hands back the shared index **and** each series' own count, and
   :meth:`AlignedSeries.overlap_warnings` says which series paid for the join in rows. Losing rows
   quietly is the failure mode this decision exists to prevent. (Test section: *alignment*.)
2. **The matrix is Pearson over the aligned levels, not over returns.** That is what plan §8.1
   pins with ``[0, 1, 0, 1]`` versus ``[0, 0, 1, 1]`` giving **exactly** ``0.0`` — the same
   fixture's differences give **exactly** ``-1.0``, so the test states which operation it
   implements instead of leaving it to prose, and an implementation that differenced first fails by
   name. The caveat travels with it: two series that merely trend upwards over the same window
   correlate strongly without moving together, so a level correlation describes two paths and is
   never evidence of one common driver. Phase 7's explanation must repeat that. A returns
   correlation, if a later phase wants one, is an explicit second statistic rather than a silent
   change here. (Test section: *correlation*.)
3. **The matrix is built pairwise and mirrored, so it is exactly symmetric.** Cell ``(i, j)`` is the
   one float :func:`correlation` returned for that pair, written into ``(j, i)`` as well rather
   than recomputed with the arguments swapped, so ``matrix.equals(matrix.T)`` holds bit for bit
   instead of nearly. The diagonal is measured too — ``correlation(v, v)`` — so ``NaN`` means
   "unmeasurable" everywhere in the frame, and a constant series (zero variance) reports ``NaN`` on
   its own diagonal instead of a comfortable ``1.0``. (Test section: *matrix*.)
4. **Fewer than :data:`MIN_OVERLAP_OBSERVATIONS` pairs, or a zero-variance pair, gives ``None`` and
   ``NaN`` — never a confident number.** The floor is a sample-size floor, not a significance test:
   a correlation over a handful of shared dates is arithmetic, not information, and an ``r = 0.99``
   over six rows must not be able to reach a dashboard. ``None`` for a pair that happens to be a
   constant series is the same honesty, and ``NaN`` is how it travels through a ``float64`` frame.
   (Test sections: *correlation*, *matrix*.)
5. **The timeline deliberately does not inner-join.** Each market's episodes are found on its own
   calendar, from its full history — :mod:`app.analysis.episodes`' clause 8, "always computed from
   the full history" — so an episode's peak, trough and recovery dates are its own market's
   observation dates and need not exist on any other axis. Only the time axis is shared: the union
   of the series' spans, clipped to the view's window. An episode is kept when the interval from its
   peak to its recovery (or to the series' last observation while it is still open) overlaps that
   axis, so a crash that began before the window and is still under water inside it cannot vanish,
   while one that ended before the window does. The invented part is exactly the axis-plus-overlap
   pair of choices, which is why each clause of this decision has a test. (Test section:
   *timeline*.)
6. **The view is resolved here, once.** :func:`episodes_for` turns
   ``SeriesView.crash``/``crash_threshold``/``volatility_k`` into the ``threshold`` or ``k`` that
   :mod:`app.analysis.episodes` takes, including the ``None``-means-the-class-default lookup. M12
   needs the same resolution for its episode table, and a second copy would drift from this one; one
   public helper is the alternative to two implementations of the same three-way choice. (Test
   section: *the view*.)
7. **What is left to M12:** the :class:`~app.analysis.settings.AnalysisResult` envelope (the paired
   count belongs in its ``warnings``, not in a payload a renderer has to reinterpret), the CLI, and
   the bundle-scale acceptance numbers. The 9 588 / 2 715 figures of plan §2.7 are stated above as
   the reason for decision 1 and are asserted by the end-to-end test, not here.

Preconditions these functions rely on instead of re-validating (each belongs to the module that
establishes it): every incoming ``values`` is a ``float64`` series over a sorted, unique
:class:`~pandas.DatetimeIndex` with finite values, which is
:class:`~app.analysis.series.PriceSeries`'s invariant and what the store enforces on the write path.
A duplicated or unsorted index would make ``pd.concat``'s inner join mean something else, so it is
not policed here — the same stance :mod:`app.analysis.peaks` and :mod:`app.analysis.episodes` take.

The things refused here are caller errors: an empty mapping, a window that ends before it starts,
and a pair of series handed to :func:`correlation` on different indexes. :func:`correlation_matrix`
only ever pairs series it has already aligned, so a mismatch there is a bug, not a data finding.

Importing :mod:`app.analysis.episodes` is one import beyond plan §7's table for this module, taken
deliberately: it is the episode rule, and a second copy of it — or of ``default_threshold`` — would
be exactly the drift R8 exists to prevent. :mod:`app.analysis.metrics` reads §7 the same way (it
imports ``peaks``), and §7's own check walks the source for ``sqlite3``/``pathlib``/
``datetime.now`` rather than for module names.

What this module deliberately does *not* do: resample to month-end when calendars differ (plan Q6
recommends the daily inner join with the count reported, which is decision 1); deflate, rebase or
otherwise adjust a series (M3); implement the episode rule itself (M6, reached through
:func:`episodes_for`); the envelope, the CLI and any bundle-scale number (M12); and any rendering —
the combined timeline is data, and the chart is phase 8.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np
import pandas as pd

from app.analysis.episodes import (
    Episode,
    default_threshold,
    episodes,
    episodes_by_volatility,
)
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesView

# The sample-size floor below which a correlation is not reported at all (decision 4). Thirty paired
# observations is the conventional hand-waving threshold for "a correlation is worth looking at".
# It is a floor on information, not a significance test, and this module computes no p-value. A
# caller that genuinely wants an r over four rows for a demonstration passes ``min_overlap=4`` and
# says so; the default is what a dashboard gets.
MIN_OVERLAP_OBSERVATIONS = 30

# The warning vocabulary, pinned as templates for the same reason ``series.py`` pins its own:
# ``AnalysisResult.warnings`` is a ``tuple[str, ...]``, so a renderer can only match on text.
WARNING_OVERLAP_TEMPLATE = (
    "{series_id}: {own_count} observation(s) of its own, {paired_count} in the inner join"
)
WARNING_INCOMPLETE_TEMPLATE = (
    "{count} date(s) dropped from the inner join: a non-finite value in at least one series"
)
WARNING_TIMELINE_SPAN_TEMPLATE = (
    "{series_id}: covers {start} to {end}, not the timeline's {axis_start} to {axis_end}"
)


class AlignedSeries(NamedTuple):
    """Series inner-joined onto one shared index, with what the join cost (plan §6.5, decision 1).

    This *is* the ``tuple[pd.DatetimeIndex, dict[str, pd.Series]]`` plan §6.5 asks for, given
    names: ``index`` is the shared, sorted ``DatetimeIndex``; ``values_by_id`` holds one ``float64``
    series per input id, each over exactly that index and in the caller's order. ``paired_count`` is
    ``len(index)`` — the number of observations any pair of these series has in common — and
    ``observation_counts`` holds each series' own count from before the join, so the loss is visible
    instead of inferred.

    ``dropped_incomplete`` counts the rows the join *would* have kept but for a non-finite value in
    at least one series — a hole that survived the date match. It is counted apart from the dates
    lost to the join because the two are different findings: one is two markets not trading
    together, the other is one stored value that is not a number, and
    :meth:`incomplete_warnings` is what says so.

    A ``NamedTuple`` rather than a frozen dataclass because that is the shape §6.5 names, and it
    keeps ``index, values_by_id = aligned`` working. It holds pandas objects and a mutable ``dict``,
    so — like a :class:`~app.analysis.series.PriceSeries` — it is not hashable; the value type that
    is safe as a cache key stays :class:`~app.analysis.settings.SeriesView`.
    """

    # ``index`` is the name §6.5 uses and the word every caller reaches for, but it also collides
    # with the ``tuple.index`` method a ``NamedTuple`` inherits. mypy flags that shadowing, not a
    # real incompatibility — the attribute is what is read and written — so the rule is narrowed
    # here rather than the field renamed to something the plan does not say (plan R16's stance).
    index: pd.DatetimeIndex  # type: ignore[assignment]
    values_by_id: dict[str, pd.Series[float]]
    observation_counts: dict[str, int]
    dropped_incomplete: int

    @property
    def paired_count(self) -> int:
        """Return how many observations every pair of the aligned series shares."""
        return len(self.index)

    def overlap_warnings(self) -> tuple[str, ...]:
        """Return one warning per series that lost observations to the inner join.

        A series whose own count equals :attr:`paired_count` gets no line — nothing was lost, and a
        caveat for every series would be noise a renderer learns to skip. ``dropped_incomplete`` is
        deliberately not reported here: such a row is lost to every series at once, so naming one of
        them would be arbitrary — :meth:`incomplete_warnings` says that instead. The order is the
        caller's mapping order, so the same inputs always produce the same tuple.
        """
        paired = self.paired_count
        return tuple(
            WARNING_OVERLAP_TEMPLATE.format(
                series_id=series_id, own_count=own_count, paired_count=paired
            )
            for series_id, own_count in self.observation_counts.items()
            if own_count > paired
        )

    def incomplete_warnings(self) -> tuple[str, ...]:
        """Return one warning when rows were dropped for a non-finite value, else nothing.

        One line rather than one per series: the join cannot say which series held the bad value
        without a second pass, and the count is the actionable part. Whose value it was is phase 2's
        flag vocabulary, not this layer's.
        """
        if self.dropped_incomplete == 0:
            return ()
        return (WARNING_INCOMPLETE_TEMPLATE.format(count=self.dropped_incomplete),)


@dataclass(frozen=True)
class TimelineEntry:
    """One crash episode placed on the shared timeline: which market, and the episode itself.

    The episode is carried unchanged — peak, trough, recovery and depth are that market's own dates
    and numbers (decision 5) — so nothing here restates a field
    :class:`~app.analysis.episodes.Episode` already owns, and a renderer needs no translation.
    """

    series_id: str
    episode: Episode


@dataclass(frozen=True)
class CrashTimeline:
    """Every market's episodes on one shared axis, with the axis stated (decision 5).

    ``start`` and ``end`` are the axis: the union of the series' own spans, clipped to the view's
    window. Both are ``None`` exactly when no observation of any series falls inside the window — an
    empty axis, with empty ``entries``. ``None`` rather than a fabricated span, so a caller can tell
    "nothing here" from "a one-day axis".

    ``entries`` is sorted by ``peak_date``; episodes sharing a peak date keep the caller's mapping
    order, which is the only stable tie-break available without inventing one.

    ``warnings`` names every series whose own span does not cover the axis, so a timeline that puts
    the S&P's 1929 beside bitcoin's 2014 says out loud which series is short (the R14 habit
    :mod:`app.analysis.series` already established for CPI truncation).
    """

    start: dt.date | None
    end: dt.date | None
    entries: tuple[TimelineEntry, ...] = ()
    warnings: tuple[str, ...] = ()


def align(series_by_id: Mapping[str, PriceSeries]) -> AlignedSeries:
    """Inner-join ``series_by_id`` on its observation dates and report what the join cost.

    One ``pd.concat(axis=1, join="inner")`` over the series' values, then rows carrying a non-finite
    value in *any* series are dropped and counted in ``dropped_incomplete``: "inner join" is about
    which dates survive, and a ``NaN`` at a surviving date is the same lost pair. Each returned
    series is ``float64`` over the shared index, so :func:`correlation` can pair any two of them
    without checking anything.

    The caller's mapping order is preserved for the values, the counts and the warnings, and the
    shared index is the sorted intersection, named ``"date"`` the way
    :func:`app.analysis.series.build_series` builds it. A single series aligns to itself, which is
    legal (a 1x1 matrix), and series that share no date at all yield an empty panel with
    ``paired_count == 0`` rather than a raise: two markets that never traded on the same day is a
    finding, not an error.

    Raises
    ------
    ValueError
        ``series_by_id`` is empty: there is nothing to align, and an empty ``DataFrame`` would let
        a caller read a fabricated answer out of a frame with no rows and no columns.

    """
    if not series_by_id:
        raise ValueError("cannot align no series: an inner join needs at least one series")

    series_ids = list(series_by_id)
    # ``rename`` pins each column to its mapping key: ``PriceSeries.values.name`` is the series id
    # in practice but not by contract, and two hand-built series may share a name — the join is
    # keyed by the mapping, so the columns must be too.
    frame = pd.concat(
        [series_by_id[series_id].values.rename(series_id) for series_id in series_ids],
        axis=1,
        join="inner",
    )
    numeric = np.asarray(frame.to_numpy(dtype="float64"), dtype="float64")

    # A row survives only if every series has a real number at that date. ``isfinite`` covers both
    # the ``NaN`` a missing stored value would leave and the ``inf`` a bad price would.
    complete = np.isfinite(numeric).all(axis=1)
    dropped_incomplete = int((~complete).sum())
    kept = np.asarray(numeric[complete], dtype="float64").reshape(-1, len(series_ids))

    index = pd.DatetimeIndex(frame.index[complete], name="date")
    values_by_id: dict[str, pd.Series[float]] = {
        series_id: pd.Series(kept[:, position], index=index, dtype="float64", name=series_id)
        for position, series_id in enumerate(series_ids)
    }
    observation_counts = {
        series_id: len(series_by_id[series_id].values) for series_id in series_ids
    }
    return AlignedSeries(
        index=index,
        values_by_id=values_by_id,
        observation_counts=observation_counts,
        dropped_incomplete=dropped_incomplete,
    )


def correlation(
    a: pd.Series[float],
    b: pd.Series[float],
    *,
    min_overlap: int = MIN_OVERLAP_OBSERVATIONS,
) -> float | None:
    """Return the Pearson correlation of ``a`` and ``b``, or ``None`` if it is not measurable.

    Pearson's r on the values as given — levels, not returns (decision 2) — computed as
    ``sum(xc * yc) / sqrt(sum(xc**2) * sum(yc**2))`` around the two means rather than through
    ``np.corrcoef``, because the explicit form makes the exactly-zero answer of plan §8.1's fixture
    a property of the arithmetic instead of a rounding accident: ``[0, 1, 0, 1]`` against
    ``[0, 0, 1, 1]`` has centred values of plus or minus ``0.5``, so every product is plus or minus
    ``0.25`` and they sum to ``0.0`` exactly.

    ``None`` — never a confident number — in three cases: fewer than ``min_overlap`` paired
    observations (``len(a)``, the count this statistic is paired on; decision 4); a zero-variance
    input, where the denominator is ``0.0``; and a non-finite result, which a finite ``float64``
    input cannot otherwise produce. ``min_overlap`` is a caller-settable floor so a demonstration
    over four rows is possible, explicitly rather than by lowering the default everyone else gets.

    Parameters
    ----------
    a, b:
        Two ``float64`` series of the same length over the same index — normally two columns of an
        :class:`AlignedSeries`, which is what guarantees it.
    min_overlap:
        The smallest number of paired observations that may produce a number.

    Raises
    ------
    ValueError
        ``a`` and ``b`` are not on one index (different length, or different dates). An inner join
        is this module's alignment step, so a mismatched pair here means a caller skipped
        :func:`align`, and silently intersecting the two indexes would hide that bug behind a
        number.

    """
    if len(a) != len(b) or not a.index.equals(b.index):
        raise ValueError(
            "a correlation needs two series on one aligned index; got "
            f"{len(a)} and {len(b)} observation(s) over different dates — pass the columns of one "
            "align() result"
        )
    if len(a) < min_overlap:
        return None

    x = np.asarray(a.to_numpy(dtype="float64"), dtype="float64")
    y = np.asarray(b.to_numpy(dtype="float64"), dtype="float64")
    x_centred = x - x.mean()
    y_centred = y - y.mean()
    x_spread = float((x_centred * x_centred).sum())
    y_spread = float((y_centred * y_centred).sum())
    denominator = math.sqrt(x_spread * y_spread)
    if denominator == 0.0:
        # A constant series: every observation sits on its own mean, so the numerator is zero for a
        # reason that is not "these two move independently".
        return None

    value = float((x_centred * y_centred).sum()) / denominator
    return value if math.isfinite(value) else None


def correlation_matrix(
    panel: AlignedSeries,
    *,
    window: tuple[dt.date | None, dt.date | None] | None = None,
) -> pd.DataFrame:
    """Return the Pearson correlation of every pair in ``panel``, as a symmetric frame.

    Rows and columns are the caller's series ids, in the caller's order, so the frame can be handed
    to a renderer without a sort it did not ask for. Every cell — the diagonal included (decision 3)
    — is :func:`correlation`'s answer for that pair over the aligned values, mirrored into the
    transposed cell so ``matrix.equals(matrix.T)`` holds exactly; ``NaN`` marks an unmeasurable pair
    (too few paired observations, a constant series) and never ``0.0``, which would read as
    "uncorrelated".

    ``window`` is ``(start, end)``, inclusive at both ends, applied to the aligned index — the same
    vocabulary as :class:`~app.analysis.settings.SeriesView.start`/``end``, so a caller writes
    ``window=(view.start, view.end)`` and gets the rows the view names. ``None`` for either bound is
    open-ended, and ``None`` for the whole argument is the full overlap. The window narrows which
    rows the statistic sees, never which dates were aligned first: the paired count a caller reports
    beside the matrix is :attr:`AlignedSeries.paired_count`, and the window's row count is visible
    for itself as ``matrix.shape``.

    Raises
    ------
    ValueError
        The window ends before it starts — a caller bug in the same sense as
        :func:`app.analysis.series.build_series`' ``start > end`` refusal.

    """
    start, end = window if window is not None else (None, None)
    positions = np.flatnonzero(_window_mask(panel.index, start=start, end=end))
    series_ids = list(panel.values_by_id)
    in_window = {
        series_id: panel.values_by_id[series_id].iloc[positions] for series_id in series_ids
    }

    labels = pd.Index(series_ids, name="series")
    matrix = pd.DataFrame(np.nan, index=labels, columns=labels, dtype="float64")
    for row, first in enumerate(series_ids):
        for column in range(row, len(series_ids)):
            second = series_ids[column]
            measured = correlation(in_window[first], in_window[second])
            if measured is None:
                continue
            # The same float into both cells, which is what makes the frame exactly symmetric: two
            # separate calls would agree to the last bit today and stop doing so after any edit.
            matrix.iloc[row, column] = measured
            matrix.iloc[column, row] = measured
    return matrix


def episodes_for(series: PriceSeries, *, view: SeriesView) -> list[Episode]:
    """Return ``series``' crash episodes as ``view`` defines them, oldest first (decision 6).

    The three-way resolution in one place: ``view.crash == "volatility"`` reads
    ``view.volatility_k`` through :func:`~app.analysis.episodes.episodes_by_volatility`; otherwise
    ``view.crash_threshold`` is the flat fraction, and ``None`` means the asset-class default via
    :func:`~app.analysis.episodes.default_threshold`. The series is always the full history —
    :mod:`app.analysis.episodes`' clause 8, "always computed from the full history" — so the view's
    ``start``/``end`` never reach this function: they govern what is displayed, not which peak a
    trough is measured from.

    Public because M12's episode table needs the identical resolution, and two copies of "volatility
    means k, a number means itself, ``None`` means the class default" would eventually disagree
    about one of the three.

    Raises
    ------
    ValueError
        ``view`` asks for something :mod:`app.analysis.episodes` refuses — no observations, a
        threshold that is not a fraction in ``(0, 1)``, or a ``k`` that is not finite and positive.
        A bad :class:`~app.analysis.settings.SeriesView` is a caller bug, and the message names it.

    """
    if view.crash == "volatility":
        return episodes_by_volatility(series.values, k=view.volatility_k)
    threshold = (
        view.crash_threshold
        if view.crash_threshold is not None
        else default_threshold(series.meta.asset_class)
    )
    return episodes(series.values, threshold=threshold)


def crash_timeline(series_by_id: Mapping[str, PriceSeries], *, view: SeriesView) -> CrashTimeline:
    """Place every market's episodes on one shared axis (decision 5, plan §6.5).

    Two jobs, deliberately not merged:

    * **Episodes are found per series, on that series' own calendar and over its full history**
      (:func:`episodes_for`). No alignment happens, so an episode's peak, trough and recovery keep
      their own market's dates — a peak on a date no other market traded is still reported on that
      date. This is the one place in this module where the inner join is not the answer, because a
      crash is a fact about one market.
    * **Only the axis is shared:** ``start`` is the earliest first observation among the series and
      ``end`` the latest last observation — the union, not the intersection, so the S&P's 1929 is
      visible beside bitcoin — with the view's window clipping the union at either end. An episode
      is kept when the interval from its ``peak_date`` to its ``recovery_date`` — or to the series'
      last observation while the episode is still open — overlaps that axis. Overlap rather than
      "peak inside", so a market still under water from a crash that began before the window's start
      is not dropped at the moment it matters most.

    ``entries`` is sorted by ``peak_date``, with the caller's mapping order breaking ties. Every
    series whose span does not cover the axis contributes one warning naming it and both spans, so a
    timeline mixing 1929 and 2014 says which series is short.

    Raises
    ------
    ValueError
        ``series_by_id`` is empty (no markets, no axis), or ``view`` names a window that ends before
        it starts.

    """
    if not series_by_id:
        raise ValueError("cannot build a crash timeline from no series")
    _refuse_reversed_window(view.start, view.end)

    series_ids = list(series_by_id)
    spans = {
        series_id: (
            _as_date(series_by_id[series_id].index[0]),
            _as_date(series_by_id[series_id].index[-1]),
        )
        for series_id in series_ids
    }

    axis_start = min(span[0] for span in spans.values())
    axis_end = max(span[1] for span in spans.values())
    if view.start is not None:
        axis_start = max(axis_start, view.start)
    if view.end is not None:
        axis_end = min(axis_end, view.end)

    if axis_start > axis_end:
        # The window lies entirely outside every series' history: no axis, so no entries and no span
        # warnings (each of which would name a series for a gap the caller asked for).
        return CrashTimeline(start=None, end=None)

    warnings = tuple(
        WARNING_TIMELINE_SPAN_TEMPLATE.format(
            series_id=series_id,
            start=span[0].isoformat(),
            end=span[1].isoformat(),
            axis_start=axis_start.isoformat(),
            axis_end=axis_end.isoformat(),
        )
        for series_id, span in spans.items()
        if span[0] > axis_start or span[1] < axis_end
    )

    entries: list[TimelineEntry] = []
    for series_id in series_ids:
        last_observation = spans[series_id][1]
        for episode in episodes_for(series_by_id[series_id], view=view):
            # An open episode is under water as far as the stored history goes, so its interval ends
            # at the series' last observation — the same reading as ``Episode.underwater_days``.
            ended = episode.recovery_date if episode.recovery_date is not None else last_observation
            if ended >= axis_start and episode.peak_date <= axis_end:
                entries.append(TimelineEntry(series_id=series_id, episode=episode))
    # A stable sort, so equal peak dates stay in the caller's mapping order instead of an arbitrary
    # one — the only tie-break this module can justify.
    entries.sort(key=lambda entry: entry.episode.peak_date)

    return CrashTimeline(start=axis_start, end=axis_end, entries=tuple(entries), warnings=warnings)


def _window_mask(
    index: pd.DatetimeIndex, *, start: dt.date | None, end: dt.date | None
) -> np.ndarray[tuple[int], np.dtype[np.bool_]]:
    """Return, per observation, whether it falls inside the inclusive ``start``/``end`` window.

    Bounds are compared as :class:`pandas.Timestamp` values rather than by testing a
    ``DatetimeIndex`` against a :class:`datetime.date` — the reason :mod:`app.analysis.series`
    compares dates in Python: that comparison's behaviour has moved between pandas versions, and the
    inclusive-at-both-ends rule is worth keeping boring. ``None`` on either side is open-ended, so
    ``(None, None)`` keeps every row.
    """
    _refuse_reversed_window(start, end)
    mask = np.ones(len(index), dtype=np.bool_)
    if start is not None:
        mask &= np.asarray(index >= pd.Timestamp(start))
    if end is not None:
        mask &= np.asarray(index <= pd.Timestamp(end))
    return mask


def _refuse_reversed_window(start: dt.date | None, end: dt.date | None) -> None:
    """Refuse a window that ends before it starts: a request bug, not a data finding.

    One function, so :func:`correlation_matrix` and :func:`crash_timeline` cannot disagree about
    whether a reversed window is an error, and the message matches
    :func:`app.analysis.series.build_series`' wording for the same mistake.
    """
    if start is not None and end is not None and start > end:
        raise ValueError(
            f"a comparison window ends before it starts: start {start} is after end {end}"
        )


def _as_date(stamp: pd.Timestamp) -> dt.date:
    """Return ``stamp`` as a :class:`datetime.date`, which is how every date leaves this module.

    A one-line boundary so pandas' date types stay inside the module (plan R16) and callers compare
    plain dates: an index entry and an :class:`~app.analysis.episodes.Episode`'s ``peak_date`` are
    then the same type, which is what lets the timeline's overlap test be an ordinary comparison.
    """
    return pd.Timestamp(stamp).date()
