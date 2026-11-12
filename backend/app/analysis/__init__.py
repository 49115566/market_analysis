"""Analysis: pure statistics, crash episodes and correlation over stored price series.

This module is the package's front door: the stable value types, the entry points and the warning
vocabulary a caller needs, gathered in one place so phase 5's API and phase 6's charts import
``app.analysis`` rather than reaching into a submodule whose name is an implementation detail.

**The command line is deliberately not re-exported.** ``python -m app.analysis.cli`` is the only
way to reach it. Importing :mod:`app.analysis.cli` here would drag ``sqlite3`` (through
``app.db``/``app.ingest.store``) and the source adapters (through ``app.sources``) onto the import
path of the seven pure modules, and it would close a cycle, because ``cli`` imports this package.
The purity walk in ``tests/test_analysis_end_to_end.py`` reads those seven modules' own sources and
so could never catch the regression; this docstring is the rule, and the surface below is what keeps
it cheap to follow.

**Two names are modules, not functions, and that is deliberate.** ``app.analysis.episodes`` and
``app.analysis.correlation`` are submodules whose names two functions also want. A package attribute
can only hold one of them, and here **the module keeps the name**, because that is what Python's
dotted path already means to every caller:

* ``app.analysis.episodes`` is the module, so the flat-threshold episode list is
  ``app.analysis.episodes.episodes(values, threshold=...)``. ``tests/test_analysis_metrics.py``
  imports it that way on purpose, to pin that :mod:`app.analysis.metrics` reads the drawdown curve
  :mod:`app.analysis.episodes` owns instead of restating it.
* ``app.analysis.correlation`` is the module, so the Pearson coefficient is
  ``app.analysis.correlation.correlation(...)``.
* Every other entry point whose name no submodule claims — ``episodes_by_volatility``,
  ``default_threshold``, ``episodes_for``, ``correlation_matrix``, ``crash_timeline``, ``align`` and
  the rest — is bound directly below.

Neither ``"episodes"`` nor ``"correlation"`` appears in ``__all__``: a name there promises "what
``from app.analysis import *`` gives you", and promising a module in a list of functions would be
the wrong kind of surprise. They remain reachable by their dotted paths, which need no export.

**Basis of the export list.** Everything named is one of: a value type a caller must be able to
speak about (:class:`SeriesMeta`, :class:`SeriesView`, :class:`AnalysisResult`, :class:`Key`, the
shared literals, :class:`PriceSeries`, :class:`Episode`, :class:`AlignedSeries`,
:class:`CrashTimeline`, :class:`TrendFit`, :class:`AllTimeHigh`, :class:`CpiSeries`,
:class:`FxSeries`), the one refusal (:class:`NotAnalysable`), the reference-data failure
(:class:`ReferenceDataError`), or a function that computes an answer. Private helpers, module-level
constants and the raw pandas frames stay out: a surface that re-exports everything has no surface.
"""

from __future__ import annotations

from app.analysis.adjust import deflate, moving_average, rebase, smooth, to_usd
from app.analysis.correlation import (
    AlignedSeries,
    CrashTimeline,
    TimelineEntry,
    align,
    correlation_matrix,
    crash_timeline,
    episodes_for,
)
from app.analysis.episodes import (
    Episode,
    default_threshold,
    episodes_by_volatility,
)
from app.analysis.metrics import (
    TrendFit,
    annualised_volatility,
    cagr,
    linear_trend,
    longest_underwater,
    percentile_rank,
    return_statistics,
    rolling_return,
    share_underwater,
    trend_deviation,
    underwater_and_trend_statistics,
)
from app.analysis.peaks import AllTimeHigh, all_time_high
from app.analysis.reference import CpiSeries, FxSeries, ReferenceDataError, load_cpi, load_fx
from app.analysis.series import (
    NotAnalysable,
    PriceSeries,
    build_series,
    build_warnings,
)
from app.analysis.settings import (
    AnalysisResult,
    Axis,
    Basis,
    CrashKind,
    Currency,
    Deflation,
    Key,
    Measure,
    SeriesMeta,
    SeriesView,
)

# The two submodules the `from` imports above already pulled in keep their own names as package
# attributes: importing a submodule binds it on its parent package, and nothing below rebinds
# `episodes` or `correlation`, so the dotted paths survive without an explicit re-import (see the
# docstring). Binding the *functions* of those names here is exactly what would shadow them.

__all__ = [
    "AlignedSeries",
    "AllTimeHigh",
    "AnalysisResult",
    "Axis",
    "Basis",
    "CpiSeries",
    "CrashKind",
    "CrashTimeline",
    "Currency",
    "Deflation",
    "Episode",
    "FxSeries",
    "Key",
    "Measure",
    "NotAnalysable",
    "PriceSeries",
    "ReferenceDataError",
    "SeriesMeta",
    "SeriesView",
    "TimelineEntry",
    "TrendFit",
    "align",
    "all_time_high",
    "annualised_volatility",
    "build_series",
    "build_warnings",
    "cagr",
    "correlation_matrix",
    "crash_timeline",
    "default_threshold",
    "deflate",
    "episodes_by_volatility",
    "episodes_for",
    "linear_trend",
    "load_cpi",
    "load_fx",
    "longest_underwater",
    "moving_average",
    "percentile_rank",
    "rebase",
    "return_statistics",
    "rolling_return",
    "share_underwater",
    "smooth",
    "to_usd",
    "trend_deviation",
    "underwater_and_trend_statistics",
]
