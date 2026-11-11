"""Drawdown, the underwater curve, and both crash-episode definitions.

One arithmetic underlies every function here: the distance below a running peak. The
:func:`drawdown` curve *is* the underwater curve — there is deliberately no second
``underwater()`` name for the same series — and an episode is one stretch of it that fell further
than a threshold before climbing back.

**The episode rule**, stated in full because three readings of "a crash" are defensible and only
one of them can be tested (plan R8). Every clause below has a test in
``tests/test_analysis_episodes.py``:

1. **Start.** An episode begins at the first observation whose fall from the running peak
   *strictly* exceeds the threshold: ``value / peak - 1 < -threshold``. Strict, because a fall of
   exactly the threshold is not "a crash" — this matches :mod:`app.ingest.validate`'s wording for
   the extreme-move rule (R13), and it is why the boundary test uses a binary-exact 25 % rather
   than 20 %.
2. **Peak.** The episode's ``peak_date`` is the date of that running peak. The running peak moves
   only on a *strictly* higher close, so a series that touches its high twice keeps the earlier
   date: the high was made then, and the repeat adds no information.
3. **Trough.** The episode's ``trough_date`` is the lowest observation between the peak and the
   recovery — the observation where the curve bottoms out, so ``depth`` equals the drawdown curve
   at that date exactly.
4. **Recovery.** The episode recovers at the first observation **at or above** the peak value
   (plan Q3). "At" rather than "above", so a market that returns exactly to its old high has
   recovered; requiring a new high would leave a flat market underwater forever.
5. **Reset.** On recovery the running peak resets *to the recovery observation*, so the next
   episode is measured from there and two episodes can never share a peak window. This is the
   clause a naive ``cummax``-only implementation gets wrong: it would report one drawdown series
   sliced into pieces rather than successive, non-overlapping crashes.
6. **Not yet recovered.** An episode still open at the last observation is emitted with
   ``recovery_date=None``, ``recovered=False``, ``trough_to_recovery_days=None`` and its
   underwater clock running to that last observation. Nothing here consults a clock (plan D1), so
   "not yet recovered" means "not recovered as far as the stored history goes" — a stale series
   reports what it can see and no more.
7. **Durations are calendar days, interval-style.** ``peak_to_trough_days = (trough - peak).days``
   and ``underwater_days = (recovery or last observation - peak).days``, so a recovered episode
   always satisfies ``underwater_days == peak_to_trough_days + trough_to_recovery_days``. Days,
   not sessions: the episode table's columns are days in the description's own wording, and a
   weekend between two bars is three days of being underwater, not one step. Sessions can be
   counted off the curve by whoever needs them (M9) without a second field here.
8. **The maths always uses the full history.** ``episodes()`` never receives a windowed series:
   the comparison window governs the table's *display*, not which peak a trough is measured from
   (the description's "always computed from the full history"). Rendering "not yet recovered" and
   a depth as a percentage belongs to phase 6/7; this module emits ``recovered: bool`` and a
   negative fraction.

The scan is one forward pass over the values holding a running peak and the open episode's trough
— O(n), no per-episode recomputation and no ``cummax`` per candidate. Both definitions share it
(plan R10): recomputing a threshold per peak measured 31.9 s against 0.7 s for one precomputed
pass over the committed bundle, so :func:`volatility_thresholds` builds the whole threshold *series*
once and :func:`_scan` merely reads a number per position.

**The volatility-scaled definition** (:func:`episodes_by_volatility`) replaces the flat fraction
with ``k`` times the series' *own* trailing annualised volatility, so a sleepy bond series and
bitcoin are judged on one yardstick rather than against a percentage chosen for equities (plan
§2.4). Five consequences are stated here because each is a defensible alternative that is not what
this module does, and each has a test:

- **The threshold is read at the peak and fixed for the episode's life.** It is the volatility of
  the window ending at the running peak — the same peak every other field is measured from. It is
  *not* re-read at each observation: a crash raises volatility, so a per-observation threshold would
  let an episode un-fire halfway down and then re-fire, which is not one crash. Plan §2.4's episode
  counts (sp500 22/15/9, treasuries 14/2/1, bitcoin 3/1/0 at ``K`` 1/1.5/2) are at-peak numbers.
- **Warm-up: no threshold, no episode.** A trailing 252-session stdev needs 252 returns, so the
  first 252 observations have no measurable volatility. A peak inside that stretch starts nothing —
  "not measurable", not "no crash". The rule is a peak *without a finite positive threshold* starts
  nothing, which also covers a zero-variance window: a pegged or exactly-flat series has no
  yardstick to exceed, so it yields no episodes rather than one per wiggle (plan §8.1).
- **A threshold above 1.0 is legal and simply unreachable** — a fall can be at most 100 % of the
  peak. High-volatility series reach it: bitcoin at 55 % annualised with ``k=2`` gives 1.10. So the
  ``(0, 1)`` guard on :func:`episodes`' ``threshold`` must **not** be copied here; adding it would
  silently delete every crypto episode.
- **The asset class plays no part.** Nothing here reads ``asset_class`` or
  :data:`DEFAULT_CRASH_THRESHOLDS`: the yardstick is the series' own volatility, which is the whole
  point (plan §2.4: bonds 2 episodes, bitcoin 1 at ``K=1.5``, rather than 12 and 8 from a flat
  20 %).
- **The convention M8 must inherit.** One trailing sample stdev (``ddof=1``) of **log** returns over
  :data:`VOLATILITY_WINDOW` sessions, annualised by ``sqrt(SESSIONS_PER_YEAR)``. Plan §7 forbids
  ``metrics.py`` importing this module, so M8's scalar ``volatility`` statistic has to restate the
  same three choices; a different ``ddof`` or a simple-return variant would disagree with the
  threshold that fired the episode beside it.

Preconditions these functions rely on instead of re-validating (each belongs to the module that
establishes it): ``values`` is a ``float64`` series over a sorted, unique
:class:`~pandas.DatetimeIndex` with finite **positive** values, which is
:class:`~app.analysis.series.PriceSeries`'s invariant and what the store enforces on the write
path. A zero or negative price would make the drawdown meaningless — and would make the log
return ``-inf``/``NaN`` here, quietly disabling episodes rather than failing; that is a stored-data
bug, not a state this module invents a policy for, the same stance :mod:`app.analysis.adjust` takes
on its own preconditions. The things refused here are caller errors: an empty series (nothing to
measure), a percentage threshold that is not a fraction in ``(0, 1)``, and a volatility multiplier
``k`` that is not finite and positive.

What this module deliberately does *not* do: the underwater statistics ``share_underwater`` and
``longest_underwater`` (M9); the combined cross-market timeline (M11); resolving a
``SeriesView.crash``/``crash_threshold``/``volatility_k`` into the argument these functions take,
and any wall-clock performance assertion over the committed bundle (M12 — plan R10); and any
rendering, persistence or I/O of any kind — this module takes no clock, opens no file and touches no
database.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

# The per-asset-class default crash thresholds (plan §6.4, D7): the description's "roughly 20 % for
# equities, 10 % for bonds" plus a stated value for every class the registry actually uses, so that
# no lookup from a stored ``asset_class`` can fail. Crypto gets 30 % because a 20 % fall is an
# ordinary month for it, and a default that fires ten times a decade is not a crash alert.
DEFAULT_CRASH_THRESHOLDS: dict[str, float] = {
    "equity": 0.20,
    "bond": 0.10,
    "commodity": 0.20,
    "real_asset": 0.20,
    "crypto": 0.30,
    "currency": 0.10,
    "rate": 0.10,
}

# An unrecognised class is not an error: the lookup has to stay total for any string, because
# ``asset_class`` mirrors a registry field and a caller may hand over anything (``settings.py``
# makes the same point). It falls back to the equity default, which is the description's headline
# number, rather than to "no episode ever".
FALLBACK_CRASH_THRESHOLD = 0.20

# The trailing window of log returns a volatility threshold is measured over: one trading year of
# sessions. Sessions rather than a calendar window because the statistic is a *sample* stdev, and a
# 365-day calendar window on a 5-day week holds a variable number of observations; plan §2.4's
# evidence table was measured with 252.
VOLATILITY_WINDOW = 252

# The annualisation factor for a per-session stdev: the square root of the number of sessions in a
# year. Stated as its own name rather than folded into the window, so M8's scalar volatility
# statistic can name the same convention (plan §7 forbids importing it from here).
SESSIONS_PER_YEAR = 252

# How many of the series' own annualised volatilities make a crash (plan Q4). 1.5 is the documented
# default because it gives a comparable number of episodes across the three classes the probe
# measured — bonds 2, equities 15, bitcoin 1 — rather than being tuned to any one of them. It must
# stay equal to ``SeriesView.volatility_k``, which a test pins.
DEFAULT_VOLATILITY_K = 1.5


@dataclass(frozen=True)
class Episode:
    """One peak-to-recovery crash, or one still open at the end of the data (plan §6.4).

    ``recovery_date is None`` means exactly "not yet recovered" and always travels with
    ``recovered=False`` and ``trough_to_recovery_days=None``; the three cannot disagree because
    only :func:`_make_episode` builds one, so an unrecovered episode cannot be constructed with a
    stale recovery day.

    ``depth`` is a **negative** fraction of the peak, e.g. ``-0.568`` for a fall of 56.8 %, which
    is the same unit as the :func:`drawdown` curve: rendering it as a percentage belongs to phase
    6/7. ``underwater_days`` runs from the peak to the recovery, or to the last observation while
    the episode is open, and equals ``peak_to_trough_days + trough_to_recovery_days`` for a
    recovered episode. Every duration is in calendar days (docstring clause 7).

    Frozen and free of pandas objects, so — unlike a ``PriceSeries`` — an ``Episode`` is hashable
    and comparable, which is what lets a later phase put it in a set or a cache key.
    """

    peak_date: dt.date
    trough_date: dt.date
    recovery_date: dt.date | None
    depth: float
    peak_to_trough_days: int
    trough_to_recovery_days: int | None
    underwater_days: int
    recovered: bool


def default_threshold(asset_class: str) -> float:
    """Return the default crash threshold for ``asset_class``, falling back for an unknown one.

    A total lookup rather than a raise: every class the registry uses is in
    :data:`DEFAULT_CRASH_THRESHOLDS`, and an unrecognised string gets
    :data:`FALLBACK_CRASH_THRESHOLD` so that one odd ``asset_class`` cannot turn an entire table
    into an exception. M12 resolves a ``SeriesView.crash_threshold`` of ``None`` through this
    function; nothing here decides *whether* to use the default.
    """
    return DEFAULT_CRASH_THRESHOLDS.get(asset_class, FALLBACK_CRASH_THRESHOLD)


def drawdown(values: pd.Series[float]) -> pd.Series[float]:
    """Return the drawdown curve: each observation's fall from the running peak, as a fraction.

    This *is* the underwater curve — the series a chart shades below zero — so there is no second
    function for the same numbers. Every value is at most ``0.0`` (exactly ``0.0`` at the first
    observation and at every new high) and ``name``, index and length are preserved, which is what
    lets it be plotted beside the prices it came from.

    Raises
    ------
    ValueError
        ``values`` is empty: there is no peak to be below, and the three curve functions share
        one refusal so ``current_drawdown``/``deepest_drawdown`` cannot die in an ``IndexError``
        instead.

    """
    if values.empty:
        raise ValueError("cannot compute a drawdown for an empty series")
    curve: pd.Series[float] = values / values.cummax() - 1.0
    curve.name = values.name
    return curve


def current_drawdown(values: pd.Series[float]) -> float:
    """Return how far the **last observation** sits below the running peak, as a fraction.

    "Current" means at the last observation, not today: this module takes no clock (plan D1), so a
    series that ends in 2019 reports the drawdown it ended at rather than a fabricated zero. The
    value is ``0.0`` when the series ends at its high.

    Raises
    ------
    ValueError
        ``values`` is empty, through :func:`drawdown`.

    """
    return float(drawdown(values).iloc[-1])


def deepest_drawdown(values: pd.Series[float]) -> float:
    """Return the lowest point of the drawdown curve — the worst fall over the whole history.

    Exactly ``0.0`` for a series that never fell below a previous high, never ``NaN``: a deep
    history with no crash is a fact, not a missing answer. This equals the depth of the deepest
    :class:`Episode` and the minimum of :func:`drawdown`, and a test pins all three together.

    Raises
    ------
    ValueError
        ``values`` is empty, through :func:`drawdown`.

    """
    return float(drawdown(values).min())


def episodes(values: pd.Series[float], *, threshold: float) -> list[Episode]:
    """Return every crash episode in ``values`` as a fraction-fall of at least ``threshold``.

    One forward pass (see the module docstring for the rule and for why it is one pass): a running
    peak, the open episode's trough, and nothing recomputed per candidate. Episodes come back
    **oldest first**, which the combined cross-market timeline (M11) reads as a sequence; they
    never overlap, because recovery resets the peak (clause 5).

    ``threshold`` is a fraction of the peak, so 20 % is ``0.20``, and it is resolved from the
    asset class' default by the caller (``default_threshold``). ``values`` must be the **full
    history**, not a windowed slice: a comparison window changes what the table displays, never
    which peak a trough is measured from.

    Raises
    ------
    ValueError
        ``values`` is empty, or ``threshold`` is not strictly between 0 and 1 — a caller passing
        ``20`` for "20 %" would otherwise get an empty table for ever with no diagnostic.

    """
    if values.empty:
        raise ValueError("cannot find crash episodes in an empty series")
    if not 0.0 < threshold < 1.0:
        raise ValueError(
            f"a crash threshold is a fraction of the peak strictly between 0 and 1, so 20% is "
            f"0.2; got threshold={threshold}"
        )

    return _scan(values, [threshold] * len(values))


def volatility_thresholds(
    values: pd.Series[float], *, k: float = DEFAULT_VOLATILITY_K
) -> pd.Series[float]:
    """Return each observation's crash threshold: ``k`` times the series' own trailing volatility.

    One precomputed series rather than a stdev per peak, which is what keeps the scan linear (plan
    R10: 0.7 s against 31.9 s). Each value is ``k`` times the annualised sample stdev of the log
    returns over the trailing :data:`VOLATILITY_WINDOW` sessions, so a value of ``0.30`` means "a
    fall of more than 30 % from the peak", exactly the unit :func:`episodes`' ``threshold`` takes.
    Index, length and ``name`` are preserved so the series can be plotted beside the prices, and the
    dtype is ``float64``.

    The first :data:`VOLATILITY_WINDOW` observations are ``NaN``: 252 returns need 253 prices, so
    the *first* measurable date is the 253rd observation. ``NaN`` is the honest answer for the
    warm-up — see the module docstring — and :func:`episodes_by_volatility` reads it as "no episode
    can start here", not as "no crash".

    There is deliberately **no** ``(0, 1)`` check on the result: a threshold above ``1.0`` is legal
    and merely unreachable, because a fall cannot exceed the whole peak. Bitcoin at 55 % annualised
    with ``k=2`` gives 1.10, and refusing that would silently delete every crypto episode. A
    threshold of exactly ``0.0`` (a zero-variance window) is legal too and never triggers, since the
    firing test is a *strict* fall past zero.

    Raises
    ------
    ValueError
        ``values`` is empty (nothing to measure), or ``k`` is not a finite positive number — a
        zero or negative ``k`` would ask for "no yardstick" or a *rise* as a crash, which is a
        caller bug rather than a market with no volatility.

    """
    if values.empty:
        raise ValueError("cannot compute volatility thresholds for an empty series")
    if not math.isfinite(k) or k <= 0.0:
        raise ValueError(
            f"a volatility multiplier is a finite positive number of the series' own annualised "
            f"volatility, so 1.5 means '1.5 sigma'; got k={k}"
        )

    # ``np.log`` on a Series types as an ``ndarray`` under ``pandas-stubs``, so the log-return
    # series is rebuilt explicitly rather than by attribute call on a mistyped value: same index,
    # same name, float64, and the leading ``NaN`` that makes the first return unmeasurable.
    logged = pd.Series(np.log(values.to_numpy()), index=values.index, dtype="float64")
    returns = logged.diff()
    stdev = returns.rolling(VOLATILITY_WINDOW, min_periods=VOLATILITY_WINDOW).std(ddof=1)
    thresholds: pd.Series[float] = stdev * math.sqrt(SESSIONS_PER_YEAR) * k
    thresholds.name = values.name
    return thresholds


def episodes_by_volatility(
    values: pd.Series[float], *, k: float = DEFAULT_VOLATILITY_K
) -> list[Episode]:
    """Return every crash episode in ``values`` as a fall of at least ``k`` times its volatility.

    The same :class:`Episode` records as :func:`episodes`, found by the same scan over the same
    values, with only the source of the threshold differing — so the two definitions can be switched
    without touching a single episode field, and a test asserts the two lists are equal when both
    fire on the same data. ``k`` is described in :func:`volatility_thresholds`.

    An episode's threshold is fixed at its **peak**: a crash raises volatility, so re-reading it per
    observation would let one fall un-fire and re-fire. A peak in the warm-up — or any peak without
    a finite positive threshold, such as a zero-variance stretch — starts nothing, so a series
    shorter than 253 observations (and a purely flat one) yields ``[]`` rather than raising: that is
    the definition being "not measurable", not the data being wrong. Switching a view between the
    two crash definitions therefore never turns a short series into an error.

    Raises
    ------
    ValueError
        ``values`` is empty, or ``k`` is not finite and positive, both through
        :func:`volatility_thresholds`.

    """
    if values.empty:
        raise ValueError("cannot find crash episodes in an empty series")
    return _scan(values, volatility_thresholds(values, k=k).tolist())


def _scan(values: pd.Series[float], thresholds: Sequence[float]) -> list[Episode]:
    """Return the episodes of ``values`` whose per-position threshold is in ``thresholds``.

    The one forward pass both definitions share, so they cannot diverge in their clauses. Each
    episode's threshold is ``thresholds[peak_position]`` — the value at its running peak, fixed for
    the episode's life — and an episode can only start from a finite, strictly positive threshold:
    a ``NaN`` (warm-up) or ``0.0`` (zero-variance window) cannot be exceeded, so neither can start
    one. ``thresholds`` must be one number per observation, in the same order as ``values``.

    Peaks, troughs, the reset and the ``_make_episode`` call are exactly :func:`episodes`' rule, so
    the percentage path is this scan with a constant threshold list rather than a second
    implementation of the same clauses. ``thresholds`` is a plain sequence rather than a series
    because the caller has already resolved it — positional reading keeps the loop free of index
    labels, and every caller passes a list from the same series.
    """
    days = [pd.Timestamp(stamp).date() for stamp in values.index]
    observations = zip(days, (float(value) for value in values.tolist()), strict=True)
    peak_date, peak_value = next(observations)
    peak_position = 0

    found: list[Episode] = []
    in_episode = False
    trough_date = peak_date
    trough_value = peak_value

    for position, (day, value) in enumerate(observations, start=1):
        if in_episode:
            if value >= peak_value:
                found.append(
                    _make_episode(
                        peak_date=peak_date,
                        peak_value=peak_value,
                        trough_date=trough_date,
                        trough_value=trough_value,
                        recovery_date=day,
                        last_date=days[-1],
                    )
                )
                # The reset: the next episode is measured from the recovery observation, so two
                # episodes can never share a peak window.
                peak_date, peak_value = day, value
                peak_position = position
                in_episode = False
            elif value < trough_value:
                trough_date, trough_value = day, value
        elif value > peak_value:
            peak_date, peak_value = day, value
            peak_position = position
        else:
            measured = thresholds[peak_position]
            # A threshold that is NaN (warm-up) or zero (a zero-variance window) is not a yardstick
            # any fall can exceed, so it starts nothing: "not measurable", not "no crash".
            if math.isfinite(measured) and measured > 0.0 and value / peak_value - 1.0 < -measured:
                in_episode = True
                trough_date, trough_value = day, value

    if in_episode:
        found.append(
            _make_episode(
                peak_date=peak_date,
                peak_value=peak_value,
                trough_date=trough_date,
                trough_value=trough_value,
                recovery_date=None,
                last_date=days[-1],
            )
        )
    return found


def _make_episode(
    *,
    peak_date: dt.date,
    peak_value: float,
    trough_date: dt.date,
    trough_value: float,
    recovery_date: dt.date | None,
    last_date: dt.date,
) -> Episode:
    """Build one :class:`Episode` from the raw facts, so the two append sites cannot drift.

    The five derived fields — ``depth``, the two leg lengths, ``underwater_days`` and
    ``recovered`` — are computed in exactly one place, which is what keeps clause 7's interval
    invariant true for a recovered episode instead of depending on two call sites being written
    the same way. ``last_date`` is the final observation and is used only for an episode still
    open, whose underwater clock runs to the edge of the data rather than to a clock.
    """
    if recovery_date is None:
        trough_to_recovery_days: int | None = None
        underwater_days = (last_date - peak_date).days
    else:
        trough_to_recovery_days = (recovery_date - trough_date).days
        underwater_days = (recovery_date - peak_date).days
    return Episode(
        peak_date=peak_date,
        trough_date=trough_date,
        recovery_date=recovery_date,
        depth=trough_value / peak_value - 1.0,
        peak_to_trough_days=(trough_date - peak_date).days,
        trough_to_recovery_days=trough_to_recovery_days,
        underwater_days=underwater_days,
        recovered=recovery_date is not None,
    )
