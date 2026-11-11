"""The analysis layer's value types: view settings, series metadata and the result envelope.

Everything the analysis layer hands out is immutable and carries the settings that produced it
(D8), so a chart, a cache entry and an explanation can never disagree about which view a number
belongs to. :class:`SeriesView` stays deliberately scalar-only — no list, no mapping, no pandas
object — because that is what lets phase 5 use it as a cache key at all.

``Measure`` and ``Basis`` are imported from :mod:`app.sources.base` rather than redefined here:
the registry, the adapters and the analysis layer must agree on one vocabulary (D9), and a second
copy of the two literals is exactly the drift that decision exists to prevent.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Literal

from app.sources.base import Basis, Measure

# ``Basis`` and ``Measure`` are re-exported on purpose: the analysis modules downstream take both
# from this module, so the package has one import site for the shared vocabulary. mypy's strict
# mode forbids implicit re-exports, which is why they are named here rather than merely imported.
__all__ = [
    "AnalysisResult",
    "Axis",
    "Basis",
    "CrashKind",
    "Currency",
    "Deflation",
    "Key",
    "Measure",
    "SeriesMeta",
    "SeriesView",
]

Deflation = Literal["nominal", "real"]
Currency = Literal["native", "usd"]
Axis = Literal["linear", "log"]
CrashKind = Literal["percentage", "volatility"]

# The closed set of statistic names (D9). Phase 6/7 must attach a plain-language explanation to
# every member, so a free-text key anywhere downstream is a bug: it would let a statistic exist
# that no explanation covers. Q5's "CAGR since several start points" cannot share one key — a
# ``Mapping[Key, float | None]`` carries exactly one CAGR — so each horizon gets its own, with
# full history spelled as plain ``cagr``. Grow this literal, never bypass it.
Key = Literal[
    "cagr",
    "cagr_20y",
    "cagr_15y",
    "cagr_10y",
    "cagr_5y",
    "cagr_3y",
    "volatility",
    "rolling_return_1y",
    "rolling_return_3y",
    "rolling_return_5y",
    "rolling_return_10y",
    "current_drawdown",
    "deepest_drawdown",
    "share_underwater",
    "longest_underwater",
    "all_time_high_age",
    "trend_deviation",
    "percentile",
]


@dataclass(frozen=True)
class SeriesMeta:
    """What an analysed series *is*, independent of any view applied to it (D3).

    The caller takes these five fields from the registry entry; the analysis layer never reads
    the ``series`` table itself, which keeps every function in this package pure. ``asset_class``
    is a plain ``str`` because it mirrors :attr:`app.sources.base.SeriesSpec.asset_class`: closing
    it here would mean two vocabularies for one registry field, and the per-asset-class crash
    defaults are a lookup that must stay total for any string either way.
    """

    id: str
    name: str
    asset_class: str
    measure: Measure
    currency: str


@dataclass(frozen=True)
class SeriesView:
    """How a series is displayed and analysed: the settings that produce a result (D8).

    Every field is scalar, which is deliberate and load-bearing: a frozen dataclass holding a
    list, a dict or a pandas object is neither hashable nor safely comparable, so adding one here
    would silently break phase 5's "cache key = settings" (D5). A new *collection* setting needs
    its own representation, not an exception to this rule.
    """

    basis: Basis = "price"
    deflation: Deflation = "nominal"
    currency: Currency = "native"
    start: dt.date | None = None  # comparison window, inclusive
    end: dt.date | None = None
    rebase_at: dt.date | None = None  # None = absolute
    moving_average: int | None = None  # observations
    smooth: int | None = None  # observations
    axis: Axis = "linear"
    crash: CrashKind = "percentage"
    crash_threshold: float | None = None  # None = the asset-class default
    volatility_k: float = 1.5


@dataclass(frozen=True)
class AnalysisResult[PayloadT]:
    """One analysis answer: the series it describes, the view that produced it, and the payload.

    Generic rather than concrete because one envelope has to serve the statistics block (a
    ``Mapping[Key, float | None]``), the episode table (a list of episodes) and the correlation
    matrix (a ``pd.DataFrame``) without each growing its own copy of the settings. ``warnings``
    records what the pipeline had to do to the data — a CPI truncation, a stored flag — so a
    surprising number always arrives with its caveat.
    """

    meta: SeriesMeta
    view: SeriesView
    payload: PayloadT
    warnings: tuple[str, ...] = ()
