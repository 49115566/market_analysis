"""The series bridge: the immutable, pandas-backed price series the maths modules accept.

:class:`PriceSeries` is a *data carrier*, not a constructor. Building one from stored
observations, choosing ``close`` versus ``adj_close``, applying the comparison window and
refusing a ``measure: yield`` series all belong to ``build_series`` in the next milestone, so
this module validates, truncates and raises nothing of its own.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pandas as pd

from app.analysis.settings import Basis, SeriesMeta


@dataclass(frozen=True)
class PriceSeries:
    """One series ready for analysis: metadata, a date index, values and their basis.

    ``index`` is sorted and unique and ``values`` is a float64 ``Series`` in the same order and
    of the same length; that pairing is the only invariant the maths modules may assume, and the
    builder is what establishes it.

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
