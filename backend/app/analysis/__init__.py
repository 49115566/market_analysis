"""Analysis: pure statistics, crash episodes and correlation over stored price series.

This module is the package's front door: the stable value types, the entry points and the warning
vocabulary a caller needs, gathered in one place so phase 5's API and phase 6's charts import
``app.analysis`` rather than reaching into a submodule whose name is an implementation detail.

**The command line is deliberately not re-exported.** ``python -m app.analysis.cli`` is the only
way to reach it. Importing :mod:`app.analysis.cli` here would drag ``sqlite3`` (through
``app.db``/``app.ingest.store``) and the source adapters (through ``app.sources``) onto the import
path of the ten pure modules, and it would close a cycle, because ``cli`` imports this package.
The purity walk in ``tests/test_analysis_end_to_end.py`` reads those ten modules' own sources and
so could never catch the regression; this docstring is the rule, and the surface below is what keeps
it cheap to follow.

**Phase 4's three modules — ``rules``, ``pace`` and ``backtest`` — are on the surface, and the walk
is what makes that mandatory.** Each is arithmetic that reads no database, file or clock (plan D3),
so each belongs in ``PURE_MODULES``; the surface test asserts that every module this package imports
is either pure, ``reference``, or ``__future__``, and it would fail the moment one of the three was
exported without being listed.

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
:class:`FxSeries`, :class:`ResolvedThresholds`, :class:`PaceRead`, :class:`UrgencyRead`,
:class:`RuleInput`, :class:`BacktestAssumptions`, :class:`BacktestResult`,
:class:`BacktestSummary`),
the one refusal (:class:`NotAnalysable`), the reference-data failure (:class:`ReferenceDataError`),
the warning vocabulary a caller must be able to match on (:data:`WARNING_IN_SAMPLE`), or a function
that computes an answer. Private helpers, module-level constants and the raw pandas frames stay out:
a surface that re-exports everything has no surface.

``Ledger`` and ``decision_positions`` are exported too, and they are the two entries worth arguing
about: the ledger is the one place a trade's arithmetic lives and phase 5's explanation has to be
able to say what a trade cost, while the calendar is how a caller reproduces a backtest's decisions
without re-running it. Neither is a private helper — a private helper is not something a caller has
to name to check an answer.
"""

from __future__ import annotations

from app.analysis.adjust import deflate, moving_average, rebase, smooth, to_usd
from app.analysis.backtest import (
    WARNING_IN_SAMPLE,
    BacktestAssumptions,
    BacktestMode,
    BacktestResult,
    BacktestSummary,
    Ledger,
    decision_positions,
    money_weighted_return,
    run_contributions,
    run_lump_sum,
)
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
from app.analysis.pace import (
    Comparison,
    PaceBand,
    PaceRead,
    RuleInput,
    RuleInputName,
    UrgencyBand,
    UrgencyRead,
    buy_pace,
    pace_read_from_inputs,
    read_pace,
    read_urgency,
    recent_slope,
    sell_urgency,
    urgency_read_from_inputs,
)
from app.analysis.peaks import AllTimeHigh, all_time_high
from app.analysis.reference import CpiSeries, FxSeries, ReferenceDataError, load_cpi, load_fx
from app.analysis.rules import (
    ResolvedThresholds,
    RuleThresholdName,
    ThresholdKind,
    ThresholdScope,
    ThresholdSource,
    ThresholdSpec,
    resolve_thresholds,
    validate_threshold,
)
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

# Deliberately in Python's plain ``sorted()`` order, which is what
# ``test_the_package_surface_is_sorted_and_complete`` asserts. Ruff's RUF022 sorts
# SCREAMING_CASE names first (isort's convention) and would disagree with that test over
# ``WARNING_IN_SAMPLE``, so the list opts out of that one rule rather than changing what the
# surface test means.
__all__ = [  # noqa: RUF022
    "AlignedSeries",
    "AllTimeHigh",
    "AnalysisResult",
    "Axis",
    "BacktestAssumptions",
    "BacktestMode",
    "BacktestResult",
    "BacktestSummary",
    "Basis",
    "Comparison",
    "CpiSeries",
    "CrashKind",
    "CrashTimeline",
    "Currency",
    "Deflation",
    "Episode",
    "FxSeries",
    "Key",
    "Ledger",
    "Measure",
    "NotAnalysable",
    "PaceBand",
    "PaceRead",
    "PriceSeries",
    "ReferenceDataError",
    "ResolvedThresholds",
    "RuleInput",
    "RuleInputName",
    "RuleThresholdName",
    "SeriesMeta",
    "SeriesView",
    "ThresholdKind",
    "ThresholdScope",
    "ThresholdSource",
    "ThresholdSpec",
    "TimelineEntry",
    "TrendFit",
    "UrgencyBand",
    "UrgencyRead",
    "WARNING_IN_SAMPLE",
    "align",
    "all_time_high",
    "annualised_volatility",
    "build_series",
    "build_warnings",
    "buy_pace",
    "cagr",
    "correlation_matrix",
    "crash_timeline",
    "decision_positions",
    "default_threshold",
    "deflate",
    "episodes_by_volatility",
    "episodes_for",
    "linear_trend",
    "load_cpi",
    "load_fx",
    "longest_underwater",
    "money_weighted_return",
    "moving_average",
    "pace_read_from_inputs",
    "percentile_rank",
    "read_pace",
    "read_urgency",
    "rebase",
    "recent_slope",
    "resolve_thresholds",
    "return_statistics",
    "rolling_return",
    "run_contributions",
    "run_lump_sum",
    "sell_urgency",
    "share_underwater",
    "smooth",
    "to_usd",
    "trend_deviation",
    "underwater_and_trend_statistics",
    "urgency_read_from_inputs",
    "validate_threshold",
]
