"""The series bridge: building the immutable, pandas-backed series the maths modules accept.

:class:`PriceSeries` is the *data carrier* every later analysis module accepts; this module also
owns the one function that builds it, :func:`build_series`, and the warning vocabulary that travels
beside it. Four rules live here, each with a test in ``tests/test_analysis_series.py``:

* **The yield guard.** A ``measure: yield`` series (``tnx``) raises :class:`NotAnalysable` before
  any data is looked at. A yield is not a price, and a "drawdown" on one would be an invented
  insight (plan D4, registry trap 3).
* **Basis never falls back.** ``basis="price"`` reads ``close`` and ``basis="total_return"`` reads
  ``adj_close`` — nothing else, ever. A price read of a dividend-paying series returns the price
  column and records ``basis="price"``, so the caveat can be said out loud; it never quietly
  switches to the adjusted column. Asking for ``total_return`` on an index whose two columns are
  identical returns those same numbers labelled ``total_return``: the label is what was asked for
  and read, and "this series carries no dividends" is phase 2's ``price_only`` flag, not a second
  vocabulary invented here.
* **The window is inclusive at both ends and is applied to already-selected values**, so no
  ordering of the arguments can produce a different series, and ``source_span`` still reports the
  full pre-window span a truncation warning is measured against.
* **At least two points after windowing**, or :class:`NotAnalysable` carrying the count: one price
  has no return, no drawdown and no volatility.

Two details worth knowing before editing:

* Bounds are compared as :class:`datetime.date` in Python, before any pandas object exists, rather
  than by testing a ``DatetimeIndex`` against a ``date`` — that comparison's behaviour has moved
  between pandas versions, and there is no reason to depend on it.
* Importing :class:`app.ingest.store.Observation` pulls ``sqlite3`` in transitively through
  ``store -> app.db``; nothing in this module opens a connection, executes SQL or reads a file.
  Plan §7 allows the import, and the end-to-end purity walk looks at names referenced here, not at
  what those names drag in.

What this module deliberately does *not* do: read the CPI file (M4), deflate anything (M3),
assemble an :class:`~app.analysis.settings.AnalysisResult` or catch its own refusals for an exit
code (M12). Non-finite or non-positive values are also not policed here — the store rejects them
on the write path and phase 2 flags rather than refuses them on the read path; the log-return maths
in M8 is where a non-positive price actually bites.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import pandas as pd

from app.analysis.settings import Basis, SeriesMeta, SeriesView
from app.ingest.store import Observation

# The warning vocabulary. ``AnalysisResult.warnings`` is a ``tuple[str, ...]``, so phase 7 can only
# match on text: pinning the shapes here is what stops the renderer from chasing drifting prose.
WARNING_FLAG_TEMPLATE = "stored flag: {flag}"
WARNING_CPI_TRUNCATION_TEMPLATE = "real series starts {start} (CPI)"

# A price series needs a return, a drawdown or a spread, and every one of those needs two points.
MINIMUM_POINTS = 2


class NotAnalysable(ValueError):  # noqa: N818 — the name plan §6.2 fixes; M12 catches it.
    """The series exists, but it must not go through price maths.

    Raised for a ``measure: yield`` series and for fewer than two points left after windowing.
    A :class:`ValueError` rather than a bare ``Exception`` to match the house pattern
    (:class:`~app.ingest.registry.RegistryError`, :class:`~app.sources.base.SourceError`); M12's
    CLI catches it specifically, so a refused series exits non-zero with this message instead of
    printing a fabricated statistic. A caller error such as ``start > end`` is *not* this: that
    stays a plain :class:`ValueError`, because it is a bug in the request, not a verdict about the
    data.
    """


@dataclass(frozen=True)
class PriceSeries:
    """One series ready for analysis: metadata, a date index, values and their basis.

    ``index`` is sorted and unique and ``values`` is a float64 ``Series`` in the same order and
    of the same length; that pairing is the only invariant the maths modules may assume, and
    :func:`build_series` is what establishes it.

    ``basis`` records which stored column the values came from — ``price`` for ``close``,
    ``total_return`` for ``adj_close`` — so a dividend-adjusted series is never silently read as
    a price series. ``source_span`` is the span of the observations handed to the constructor,
    **before** any comparison window: it is the baseline a truncation warning is measured
    against, so a windowed series still knows how much history it was cut from.

    Frozen, but note what freezing does *not* buy here: a dataclass holding pandas objects is
    neither hashable nor comparable (``hash`` raises on the index, ``==`` raises on the values),
    so a ``PriceSeries`` can never be a dict key and two of them cannot be compared with ``==``.
    :class:`~app.analysis.settings.SeriesView` is the value type that is safe to use as a key.
    """

    meta: SeriesMeta
    index: pd.DatetimeIndex
    values: pd.Series[float]
    basis: Basis
    source_span: tuple[dt.date, dt.date]


def build_series(
    meta: SeriesMeta,
    observations: Sequence[Observation],
    *,
    basis: Basis = "price",
    start: dt.date | None = None,
    end: dt.date | None = None,
) -> PriceSeries:
    """Build the analysable series for ``meta`` from stored observations.

    The order is deliberate: refuse a yield before touching data, collapse duplicates and sort,
    record ``source_span`` from the *full* input, read the one column the basis names, then apply
    the inclusive window and only then check that enough is left. Windowing first would make
    ``source_span`` a lie, and selecting the column after windowing would make a duplicate's
    "last value wins" depend on the window.

    Duplicate dates collapse to the **last** value seen, matching
    :func:`app.sources.base.sorted_unique_points`: the store cannot produce one
    (``PRIMARY KEY (series_id, date)``), but a hand-built sequence can, and a repeated date is the
    same bar twice rather than a data-quality finding.

    Raises
    ------
    NotAnalysable
        ``meta.measure == "yield"`` (naming the series), no observations at all, or fewer than two
        points left after the window (the message carries the count).
    ValueError
        ``start > end``: a request bug, not a verdict about the data.

    """
    # Kind before data: a yield refuses even with an empty sequence, because the reason it cannot
    # be analysed is what it *is*, not what happens to be stored for it.
    if meta.measure == "yield":
        raise NotAnalysable(
            f"{meta.id}: a yield series cannot be analysed as a price series "
            "(no drawdown, return or volatility is defined on it)"
        )

    if not observations:
        raise NotAnalysable(f"{meta.id}: no observations to analyse (0 points)")

    if start is not None and end is not None and start > end:
        raise ValueError(f"{meta.id}: start {start} is after end {end}")

    by_date: dict[dt.date, Observation] = {}
    for observation in observations:
        by_date[observation.date] = observation
    dates = sorted(by_date)

    # Before the window: a windowed series still has to know what it was cut from.
    span = (dates[0], dates[-1])

    # Exactly one column, chosen by the basis, with no fallback in either direction.
    values = [
        (by_date[day].adj_close if basis == "total_return" else by_date[day].close) for day in dates
    ]

    kept = [
        (day, value)
        for day, value in zip(dates, values, strict=True)
        if (start is None or day >= start) and (end is None or day <= end)
    ]
    if len(kept) < MINIMUM_POINTS:
        raise NotAnalysable(
            f"{meta.id}: {len(kept)} point(s) after windowing; at least {MINIMUM_POINTS} are "
            "needed to compute a return, a drawdown or a volatility"
        )

    kept_dates = [day for day, _ in kept]
    index = pd.DatetimeIndex(kept_dates, name="date")
    series = pd.Series([value for _, value in kept], index=index, dtype="float64", name=meta.id)
    return PriceSeries(meta=meta, index=index, values=series, basis=basis, source_span=span)


def build_warnings(
    *,
    view: SeriesView,
    source_span: tuple[dt.date, dt.date] | None = None,
    flags: Iterable[str] = (),
    cpi_start: dt.date | None = None,
) -> tuple[str, ...]:
    """Assemble the caveats that belong beside a series' numbers, as envelope-ready text.

    Pure by construction: it takes what it needs as arguments and reads neither the store nor the
    CPI file, so it can be tested without either and cannot smuggle a clock into the analysis
    layer. The CPI truncation line comes first, then one line per stored flag in sorted order —
    sorted because ``read_flags`` sorts but a caller may not, and the same caveat set must always
    render in the same order.

    The truncation line needs all three pieces of evidence: a ``real`` view, a pre-window span, and
    a known CPI start earlier than that span. ``cpi_start is None`` deliberately means "no CPI
    knowledge", not "no truncation" — the caller that has not loaded the CPI series must not get a
    reassurance this function cannot justify.

    ``meta`` is not a parameter: the envelope already carries it, and these strings are facts about
    data coverage rather than about which series the coverage belongs to.
    """
    warnings: list[str] = []
    if (
        view.deflation == "real"
        and cpi_start is not None
        and source_span is not None
        and source_span[0] < cpi_start
    ):
        warnings.append(WARNING_CPI_TRUNCATION_TEMPLATE.format(start=cpi_start.isoformat()))
    warnings.extend(WARNING_FLAG_TEMPLATE.format(flag=flag) for flag in sorted(set(flags)))
    return tuple(warnings)
