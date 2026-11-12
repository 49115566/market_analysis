"""The analysis command line: ``analyze``, one series, one view, one report.

``analyze`` answers a single question — "what does this series look like under this view?" — and
prints it in blocks: the statistics mapping, the crash-episode table, and — since phase 4 — a pace
and an urgency read with the "why" behind each band, plus a backtest when one was asked for. It
writes nothing, so a report can be produced from a read-only checkout of the database, and it takes
no clock, so two runs over the same database produce the same text.

**``thresholds`` is the phase's one write path, and it is a separate subcommand for that reason.**
``analyze`` opens the database and never creates a schema; that promise is what makes it safe on a
read-only checkout, and it is why the rule overrides are read through
:func:`app.ingest.store.read_rule_thresholds`, whose ``sqlite_master`` check makes a v1 database
read
as "everything at its default" instead of raising (plan D9). ``thresholds`` *does* call ``init_db``
—
a write path may migrate — and it validates a candidate set with
:func:`app.analysis.rules.resolve_thresholds` **before** persisting any of it, so a refused weight
total or a non-monotone band cut can never reach the table (plan D4, D8).

**The pipeline, in order.** Read it before changing anything here, because the order is the
behaviour:

1. **The registry gives the metadata.** ``load_registry``, then the
   :class:`~app.ingest.registry.RegistryEntry`, then the
   :class:`~app.analysis.settings.SeriesMeta`. Analysis never reads the ``series`` table (plan D3),
   so this is where a series' id, name, asset class, measure and currency come from. An unknown
   ``--only`` slug is a run-level failure that names every id the registry does hold.
2. **The database is opened, never initialised.** ``connect`` but no ``init_db``, exactly as
   ``health`` behaves: a database with no schema is a run-level failure naming ``make ingest``,
   rather than a report of blanks about data that was never ingested. Checking
   ``db_path.exists()`` *before* ``connect`` matters, because ``connect`` creates the file.
3. **The full history is read and built.** ``store.read_observations`` with no window, because
   episodes are always computed from the full history (plan §6.4 clause 8) and
   :attr:`~app.analysis.series.PriceSeries.source_span` has to survive for the truncation warning.
4. **Adjustments run in this order: currency, then deflation, then rebase, then smoothing.** Each
   only when the view asks for it. ``to_usd`` precedes ``deflate`` because both are multiplicative
   and therefore commute, but their *truncations* do not: a USD DAX starts 1999-01-04 (the euro
   rate) and a real one starts 1947-01-01 (the CPI). Converting first means the CPI is applied to
   the rows that actually survive the conversion, so the reported start is a real observation and
   not one of two independent gaps that happen to overlap. ``rebase`` follows both because it is a
   display anchor — 100 belongs on the final scale — and ``smooth`` follows everything because it is
   the last transform whose output the statistics read.
5. **Two series are derived from the adjusted one.** A **full** one for
   :func:`~app.analysis.correlation.episodes_for`, and a **windowed** one for
   ``{**return_statistics(v), **underwater_and_trend_statistics(v)}``.
   :mod:`app.analysis.metrics` says explicitly that a windowed series is the intended input for
   those and that it is the opposite for episodes; this is the one place both conventions are
   resolved, and the renderer prints the window so a reader can see which is which.
6. **Warnings are assembled last**, because they are statements about what steps 3-5 had to do to
   the data: the CPI truncation and the stored flags through
   :func:`~app.analysis.series.build_warnings`, and an FX truncation line of this module's own.

**``moving_average`` is an overlay and ``smooth`` is a transform.** The overlay changes the printed
line — the last level, the average, and the gap between them — and deliberately leaves every
statistic alone, because "price versus its 200-day average" is a second number beside the series,
not a different series. ``smooth`` replaces the values the statistics and the episodes read, so it
changes ``volatility``, ``share_underwater`` and ``deepest_drawdown``. Phase 6 inherits this split.

**``axis`` is display-only and this milestone says so out loud.** No analysis function reads
``view.axis``: a log axis changes how a level is *drawn*, not what it is. The view-sensitivity test
in ``tests/test_analysis_end_to_end.py`` therefore asserts it changes the rendering and that the
other ten settings change numbers; pretending otherwise would make "every setting changes an
output" true by echoing the field into the payload.

**What the CLI does not do**: print the cross-market timeline or the correlation matrix (both stay
reachable through the package surface for phase 8), serialise to JSON (an untested second surface
that phase 5's API will define for itself), or cache anything.
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import pandas as pd

from app.analysis.adjust import deflate, moving_average, rebase, smooth, to_usd
from app.analysis.backtest import (
    WARNING_IN_SAMPLE,
    BacktestAssumptions,
    BacktestMode,
    BacktestResult,
    run_contributions,
    run_lump_sum,
)
from app.analysis.correlation import episodes_for
from app.analysis.episodes import Episode, default_threshold
from app.analysis.metrics import return_statistics, underwater_and_trend_statistics
from app.analysis.pace import PaceRead, RuleInput, UrgencyRead, read_pace, read_urgency
from app.analysis.reference import CpiSeries, FxSeries, load_cpi, load_fx
from app.analysis.rules import (
    ResolvedThresholds,
    ThresholdScope,
    resolve_thresholds,
    validate_threshold,
)
from app.analysis.series import (
    MINIMUM_POINTS,
    NotAnalysable,
    PriceSeries,
    build_series,
    build_warnings,
)
from app.analysis.settings import AnalysisResult, Key, SeriesMeta, SeriesView
from app.config import settings
from app.db import connect, init_db
from app.ingest import store
from app.ingest.registry import (
    DEFAULT_REGISTRY_PATH,
    Registry,
    RegistryError,
    load_registry,
)

__all__ = [
    "EXIT_OK",
    "EXIT_RUN_FAILED",
    "WARNING_FX_TRUNCATION_TEMPLATE",
    "AnalysisPayload",
    "BacktestRequest",
    "build_parser",
    "format_backtest_block",
    "format_episode_table",
    "format_pace_block",
    "format_statistics",
    "main",
    "render_report",
    "run_analyze",
]

EXIT_OK = 0
EXIT_RUN_FAILED = 2

# The FX truncation caveat, in the shape ``series.WARNING_CPI_TRUNCATION_TEMPLATE`` already uses:
# ``AnalysisResult.warnings`` is a ``tuple[str, ...]``, so phase 7 can only match on text and the
# string has to be a pinned constant rather than an inline f-string. It lives here because
# ``series.py``'s vocabulary is outside this milestone; promoting it into that module's two
# ``WARNING_*`` names and calling it from ``build_warnings`` is a later one-line move.
WARNING_FX_TRUNCATION_TEMPLATE = "usd series starts {start} ({currency} rate)"

# Which statistics are fractions and which are day counts, so the block prints ``-86.19%`` and
# ``41 228 d`` rather than eighteen bare floats. Keyed by string rather than annotated onto every
# call site: the ``Key`` literal is closed (plan D9), and an unlisted key falls back to a plain
# number instead of a fabricated unit.
PERCENT_STAT_KEYS = frozenset(
    {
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
        "trend_deviation",
        "percentile",
    }
)
DAY_STAT_KEYS = frozenset({"all_time_high_age", "longest_underwater"})

# Missing values in the report. ASCII only, exactly as ``ingest/cli.py`` does it: a box-drawing
# dash turns into mojibake in the terminal someone is using to diagnose a data problem.
MISSING = "-"


@dataclass(frozen=True)
class BacktestRequest:
    """Which backtest to run, and the terms it runs on — the caller's request, not the result.

    A separate value type from :class:`~app.analysis.backtest.BacktestAssumptions` because the two
    answer different questions: the assumptions are *money* (an amount, a fee, a rate) while this is
    *which question* ("contributions from this date" or "a lump sum from that one"). Folding the
    mode
    and the dates into the assumptions record would let a result echo a mode it did not run.

    ``mode`` selects the function and therefore which of the two dates is read: ``contributions``
    reads ``start`` and ignores ``lump_sum_date``; ``lump_sum`` requires ``lump_sum_date``. The date
    a mode does not use is carried as the caller resolved it, because validating a field the chosen
    mode ignores would refuse a request that is perfectly answerable.
    """

    mode: BacktestMode
    assumptions: BacktestAssumptions
    start: dt.date | None = None
    lump_sum_date: dt.date | None = None


@dataclass(frozen=True)
class AnalysisPayload:
    """Everything one ``analyze`` report shows, gathered in one place.

    ``statistics`` is the merged ``Mapping[Key, float | None]`` — eighteen keys, insertion order
    fixed by the two functions that produce it, so the block prints in a natural reading order
    without sorting a closed vocabulary alphabetically. ``episodes`` is the full-history table,
    oldest first, and ``threshold`` / ``volatility_k`` record **which definition actually fired**:
    exactly one of them is set, and ``None`` on the flat branch means "the asset class' default was
    used, not the caller's number".

    ``first_date``/``last_date`` and ``first_level``/``last_level`` describe the **statistics**
    series — the windowed one — so a reader can see the span the numbers were computed over, which
    is not necessarily the span the episodes were found in. ``moving_average_level`` and
    ``moving_average_gap`` are the overlay: the average's last value and how far the last level sits
    above or below it, both ``None`` when the view asked for no overlay.

    ``pace`` and ``urgency`` are the two rule reads **as of the series' last observation**, and
    ``thresholds`` is the one resolved set they were computed from — carried once here rather than
    twice inside the reads, so a renderer cannot print a read beside a different set of thresholds
    than the one that produced it (plan R7). ``backtest`` is the paired result, and it is ``None``
    unless the caller asked for one.

    The four new fields are **defaulted and appended after** the existing ones: a dataclass raises
    at import if a non-defaulted field follows a defaulted one, so appending is the only legal
    order, and defaulting them is what leaves an existing caller's report unchanged (plan R13).
    """

    statistics: Mapping[Key, float | None]
    episodes: tuple[Episode, ...]
    threshold: float | None
    volatility_k: float | None
    first_date: dt.date
    last_date: dt.date
    first_level: float
    last_level: float
    moving_average_level: float | None = None
    moving_average_gap: float | None = None
    thresholds: ResolvedThresholds | None = None
    pace: PaceRead | None = None
    urgency: UrgencyRead | None = None
    backtest: BacktestResult | None = None


def run_analyze(
    registry: Registry,
    conn: sqlite3.Connection,
    *,
    series_id: str,
    view: SeriesView | None = None,
    cpi: CpiSeries | None = None,
    fx: FxSeries | None = None,
    backtest: BacktestRequest | None = None,
) -> AnalysisResult[AnalysisPayload]:
    """Run the whole analysis for one series and return the envelope, printing nothing.

    Returning data rather than text is what lets ``tests/test_analysis_end_to_end.py`` assert the
    anchors of plan §8.2 without parsing the report, and what lets phase 5 reuse the pipeline behind
    a route. :func:`render_report` is the only function here that writes.

    ``view`` defaults to :class:`~app.analysis.settings.SeriesView` — every setting at its own
    default — so a caller can ask for "the plain view" without spelling it out. ``cpi`` and ``fx``
    are injected reference data for tests; left as ``None`` they are loaded from the committed
    bundle, and ``fx`` is only loaded for a non-USD series, because
    :func:`~app.analysis.adjust.to_usd` is the identity for a USD one.

    ``backtest`` is the phase's one *question* rather than a setting: ``None`` reports no backtest
    at
    all, and a :class:`BacktestRequest` runs exactly one of the two modes over the adjusted series.
    The thresholds are resolved **once** and handed to the report's two reads *and* the backtest, so
    the block and the curve cannot disagree about the rule they were computed under (plan R7).

    **This function stays read-only.** The rule overrides arrive from
    :func:`app.ingest.store.read_rule_thresholds`, which checks ``sqlite_master`` and returns two
    empty mappings on a v1 database rather than raising (plan D9), so a report still prints a pace
    read on a database that predates the table. No ``init_db`` call may appear here: ``analyze``'s
    documented promise is that it opens the database and never creates a schema, which is what makes
    it safe on a read-only checkout. The write path is the ``thresholds`` subcommand.

    Raises
    ------
    NotAnalysable
        ``series_id`` is a ``measure: yield`` series (``tnx``) or the view's window leaves fewer
        than two observations. This is a verdict about the data, and plan R7 wants it to reach the
        exit code rather than be papered over with a fabricated table.
    RegistryError
        The registry does not hold ``series_id``.
    ReferenceDataError
        The CPI or FX file exists but is not usable.
    ValueError
        A view setting the maths modules refuse — a threshold that is not a fraction in ``(0, 1)``,
        a ``k`` that is not finite and positive, a rebase date after the last observation, a window
        that ends before it starts; a stored threshold override that does not resolve, which is a
        refused weight total or a non-monotone band cut (plan D8); or a backtest request the run
        refuses. All three of the classes above are ``ValueError`` subclasses by the house pattern,
        which is why the CLI catches one type.

    """
    entry = registry.get(series_id)
    if entry is None:
        held = ", ".join(registry.ids)
        # A ``ValueError`` rather than ``RegistryError``: the registry file loaded perfectly, so
        # what is wrong is the request. Forcing it through ``RegistryError(source, problems)`` would
        # report "1 problem(s) in the registry" about a file that has none. ``ValueError`` is still
        # the class the CLI's one handler catches.
        raise ValueError(f"unknown series {series_id!r}; the registry holds: {held}")

    resolved = SeriesView() if view is None else view
    meta = SeriesMeta(
        id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
    )

    # The full history: episodes are measured from a running peak over everything stored (plan §6.4
    # clause 8), and ``source_span`` is what the truncation warnings are measured against.
    observations = store.read_observations(conn, series_id)
    series = build_series(meta, observations, basis=resolved.basis)
    flags = store.read_flags(conn, series_id)

    warnings: list[str] = []
    values = series.values

    # 1. Currency, then 2. deflation (see the module docstring on why that order), reporting each
    # truncation against the series it actually shortened.
    fx_lines: tuple[str, ...] = ()
    if resolved.currency == "usd" and meta.currency.strip().upper() != "USD":
        rate = load_fx(meta.currency) if fx is None else fx
        converted = to_usd(values, rate.values, quote_currency=meta.currency)
        if converted.index[0] > values.index[0]:
            fx_lines = (
                WARNING_FX_TRUNCATION_TEMPLATE.format(
                    start=_as_date(converted.index[0]), currency=meta.currency
                ),
            )
        values = converted

    cpi_start: dt.date | None = None
    if resolved.deflation == "real":
        reference = load_cpi() if cpi is None else cpi
        cpi_start = reference.start
        values = deflate(values, reference.values)

    # 3. Rebasing is the display anchor, so it comes after every multiplicative change.
    if resolved.rebase_at is not None:
        values = rebase(values, resolved.rebase_at)

    # 4. Smoothing is a transform: it replaces what the statistics and the episodes read.
    if resolved.smooth is not None:
        values = smooth(values, resolved.smooth).dropna()

    # The overlay is computed beside the series, never instead of it — clause 4 of the docstring.
    overlay_level: float | None = None
    overlay_gap: float | None = None
    if resolved.moving_average is not None:
        average = moving_average(values, resolved.moving_average)
        last_average = float(average.iloc[-1])
        if not _is_nan(last_average):
            overlay_level = last_average
            overlay_gap = float(values.iloc[-1]) / last_average - 1.0

    adjusted = PriceSeries(
        meta=meta,
        index=pd.DatetimeIndex(values.index),
        values=values,
        basis=series.basis,
        source_span=series.source_span,
    )
    windowed = _window(values, resolved, series_id=series_id)

    statistics = {
        **return_statistics(windowed),
        **underwater_and_trend_statistics(windowed),
    }

    # One of the two definitions fired; recording which is what makes the payload reproducible.
    threshold: float | None = None
    volatility_k: float | None = None
    if resolved.crash == "volatility":
        volatility_k = resolved.volatility_k
    else:
        threshold = (
            resolved.crash_threshold
            if resolved.crash_threshold is not None
            else default_threshold(meta.asset_class)
        )

    # Two calls, one warning channel: the CPI line needs ``source_span`` and the flag lines need
    # ``flags``; passing neither to the other call is how the two blocks stay ordered (truncation,
    # then FX, then flags) without a second copy of either template.
    cpi_lines = build_warnings(view=resolved, source_span=series.source_span, cpi_start=cpi_start)
    warnings.extend(cpi_lines)
    warnings.extend(fx_lines)
    warnings.extend(build_warnings(view=resolved, flags=flags))

    # The rule reads, over the adjusted series and as of its last observation. Five steps, and the
    # order is the behaviour:
    #
    # 1. The overrides are *stored values*, read through the store's v1-safe reader (plan D9), so no
    #    ``init_db`` appears here and ``analyze`` keeps its read-only promise. An unresolvable set —
    #    a refused weight total or a non-monotone band cut — raises out of ``resolve_thresholds``
    # and
    #    the CLI's existing handler turns it into exit 2 rather than a plausible band (plan D8).
    # 2. One resolution serves both reads *and* the backtest: resolving twice would let a report
    #    print a band computed under thresholds different from the ones it names (plan R7).
    # 3. ``read_pace`` takes the bare adjusted values; ``read_urgency`` takes the ``PriceSeries``
    # plus
    #    the view, because a crash is defined relative to the view and ``episodes_for`` resolves
    # that
    #    three-way choice in one place (``pace`` clause 14). Both are the *causal* doors called with
    #    no ``as_of``, which is the series' last observation — never a clock (clause 7).
    # 4. The unmeasurable-input lines join the trailer, because they are statements about how much
    #    history exists ("no year of returns yet") and that is what the warnings block is for.
    # 5. The backtest runs on the same adjusted series and the same thresholds, and its own warnings
    # —
    #    in-sample first, then the terms — join the trailer so the label cannot be dropped (D13).
    stored = store.read_rule_thresholds(conn, series_id)
    thresholds = resolve_thresholds(stored["global"], stored["market"], series_id=series_id)
    pace = read_pace(adjusted.values, thresholds=thresholds)
    urgency = read_urgency(adjusted, view=resolved, thresholds=thresholds)
    warnings.extend(pace.warnings)
    warnings.extend(urgency.warnings)

    backtest_result: BacktestResult | None = None
    if backtest is not None:
        backtest_result = _run_backtest(
            adjusted, view=resolved, thresholds=thresholds, request=backtest
        )
        warnings.extend(backtest_result.warnings)

    payload = AnalysisPayload(
        statistics=statistics,
        episodes=tuple(episodes_for(adjusted, view=resolved)),
        threshold=threshold,
        volatility_k=volatility_k,
        first_date=_as_date(windowed.index[0]),
        last_date=_as_date(windowed.index[-1]),
        first_level=float(windowed.iloc[0]),
        last_level=float(windowed.iloc[-1]),
        moving_average_level=overlay_level,
        moving_average_gap=overlay_gap,
        thresholds=thresholds,
        pace=pace,
        urgency=urgency,
        backtest=backtest_result,
    )
    return AnalysisResult(meta=meta, view=resolved, payload=payload, warnings=tuple(warnings))


def _run_backtest(
    series: PriceSeries,
    *,
    view: SeriesView,
    thresholds: ResolvedThresholds,
    request: BacktestRequest,
) -> BacktestResult:
    """Dispatch one :class:`BacktestRequest` to its mode, refusing a request that names no date.

    One call site for two modes, which is what ``backtest``'s clause 11 promised: both are callable
    with the same keyword arguments. The two branches differ only in *which* date they read, so a
    mode added later has one place to be wired rather than a second pipeline.

    A ``lump_sum`` request with no ``lump_sum_date`` is refused rather than defaulted to the series'
    first observation: a transcript that measured a different window than the reader assumes is
    worse
    than one that asked. The CLI makes the flag required in that case, so this is the library-level
    backstop for a caller that builds the request itself.

    Raises
    ------
    ValueError
        ``mode`` is ``"lump_sum"`` and no ``lump_sum_date`` was given, or the mode refuses the run —
        a lump-sum date after the last observation, assumptions with a non-zero tax, or a view whose
        crash definition the episodes module refuses.

    """
    if request.mode == "contributions":
        return run_contributions(
            series,
            view=view,
            thresholds=thresholds,
            assumptions=request.assumptions,
            start=request.start,
        )
    if request.lump_sum_date is None:
        raise ValueError(
            "a lump-sum backtest needs a date to invest at; pass --lump-sum-date (YYYY-MM-DD)"
        )
    return run_lump_sum(
        series,
        view=view,
        thresholds=thresholds,
        assumptions=request.assumptions,
        at=request.lump_sum_date,
    )


def render_report(result: AnalysisResult[AnalysisPayload], *, out: TextIO) -> None:
    """Write the report: the header line, every block, the counts and the trailer.

    A freed function so a test can render into a ``StringIO`` and assert the text without capturing
    stdout — the same seam ``ingest/cli.py`` uses.

    The two rule blocks sit **after** the episode table and before the trailer, so the report reads
    outward from the measured history to what the rules say about it: statistics, episodes, pace,
    backtest, then the caveats that qualify all of them. The ``backtest:`` block is omitted entirely
    when no backtest ran — an empty heading is one a reader learns to skip (plan §6.5).
    """
    payload = result.payload
    out.write(_format_header(result))
    out.write(format_statistics(payload.statistics))
    out.write(format_episode_table(payload))
    out.write(format_pace_block(payload))
    out.write(format_backtest_block(payload))
    out.write(_format_trailer(result))


def format_pace_block(payload: AnalysisPayload) -> str:
    """Render the ``pace:`` and ``urgency:`` blocks: the band, the score, and every input's "why".

    One line per input, in the read's own insertion order, each carrying name, value, threshold,
    comparison, whether it fired and its weight — the six things a reader needs in order to disagree
    with the band rather than with the verdict. The order is the read's tuple rather than a sorting,
    so the breakdown prints in the description's own words (``pace`` clause 1) and a reordered
    report
    is a diff nobody can read.

    An unknown input prints :data:`MISSING` for its value and ``no`` for ``fired``, with the
    ``unknown`` column saying why, because "the volatility ratio is unmeasurable" and "it is normal"
    are different facts and the read carries both (``pace`` clause 6). An entirely unmeasurable read
    renders as an explicit **not measurable** line — never as ``very_slow`` or ``hold``, which would
    be a verdict about a market nobody measured (clauses 6 and 12).

    How many thresholds have been edited is printed beside the band: the per-input line already
    carries the one threshold each input was judged against, and what those numbers cannot show is
    whether any of them is still a default.
    """
    lines: list[str] = []
    if payload.pace is not None:
        lines.extend(_format_rule_read("pace", payload.pace, payload.thresholds))
    if payload.urgency is not None:
        lines.extend(_format_rule_read("urgency", payload.urgency, payload.thresholds))
    return "\n".join(lines) + "\n" if lines else ""


def _format_rule_read(
    label: str,
    read: PaceRead | UrgencyRead,
    thresholds: ResolvedThresholds | None,
) -> list[str]:
    """Render one rule read: the band line, then one line per input (:func:`format_pace_block`).

    :class:`~app.analysis.pace.PaceRead` and :class:`~app.analysis.pace.UrgencyRead` are
    field-for-field twins (``pace`` clause 10), so one renderer serves both and neither can grow a
    field the other lacks. The band line names the cut that selected it — ``band_cut`` — or says the
    cut was the implicit ``-inf`` where it is ``None``, which is a real state for both ``very_slow``
    and ``hold`` (clauses 5 and 12).
    """
    edited = (
        0
        if thresholds is None
        else sum(1 for source in thresholds.sources.values() if source != "default")
    )
    if read.band is None:
        # Not "very_slow"/"hold": nothing was measurable, and the trailer names which inputs could
        # not be read. The band is what distinguishes the two states (``pace`` clauses 6, 12).
        return [f"{label}:", f"  not measurable as of {read.as_of.isoformat()}"]

    score = MISSING if read.score is None else f"{read.score:.4f}"
    cut = "cut >= -inf" if read.band_cut is None else f"cut >= {read.band_cut:g}"
    summary = f"  {read.band:<12} score {score}  ({cut}"
    summary += f"; {edited} threshold(s) edited)" if edited else ")"
    return [f"{label}:", summary, *_format_rule_inputs(read.inputs)]


def _format_rule_inputs(inputs: Sequence[RuleInput]) -> list[str]:
    """Render one rule-input row: its value, comparison, flag and weight.

    Column widths are computed from the rows rather than fixed, the way the episode table already
    does it, so a longer input name or a wide threshold widens its column instead of colliding with
    its neighbour.
    """
    rows = [
        (
            rule_input.name,
            MISSING if rule_input.value is None else f"{rule_input.value:+.4f}",
            "" if rule_input.known else "unknown",
            f"{rule_input.comparison.replace('_', ' ')} {rule_input.threshold:g}",
            "yes" if rule_input.fired else "no",
            str(rule_input.weight),
        )
        for rule_input in inputs
    ]
    headers = ("input", "value", "", "fires when", "fired", "weight")
    widths = [
        max(len(header), *(len(row[index]) for row in rows)) for index, header in enumerate(headers)
    ]
    return [
        "  " + _render_line(headers, widths),
        *("  " + _render_line(row, widths) for row in rows),
    ]


def format_backtest_block(payload: AnalysisPayload) -> str:
    """Render the ``backtest:`` block, or nothing at all when no backtest ran (plan §6.5).

    Ordered so a reader can check the comparison in one pass: the **assumptions** first, because a
    curve without its terms is not a result; then the two sides of the comparison, rule column
    beside
    baseline column, for every quantity that can differ; then the **in-sample line**, which is
    unconditional (plan D13) and printed here as well as in the trailer, so a reader who scans only
    the numbers still meets it.

    ``total contributed`` is printed on both sides from the payload rather than assumed equal: in
    contributions mode the two *are* equal by construction (plan D10) and in lump-sum mode both
    deposit the same amount once, so printing both lets a reader see the invariant instead of
    inferring it. A money-weighted return of ``None`` prints as :data:`MISSING` — "there was no rate
    to report" — rather than as ``0.00%``, which would claim the money did not grow.
    """
    result = payload.backtest
    if result is None:
        return ""

    assumptions = result.assumptions
    summary = result.summary
    rows = (
        (
            "final value",
            _format_money(summary.final_value),
            _format_money(summary.baseline_final_value),
        ),
        (
            "total contributed",
            _format_money(summary.total_contributed),
            _format_money(summary.baseline_total_contributed),
        ),
        (
            "money-weighted return",
            _format_optional_percent(summary.money_weighted_return),
            _format_optional_percent(summary.baseline_money_weighted_return),
        ),
        (
            "max drawdown",
            _format_percent(summary.max_drawdown),
            _format_percent(summary.baseline_max_drawdown),
        ),
        (
            "time in market",
            _format_percent(summary.time_in_market),
            _format_percent(summary.baseline_time_in_market),
        ),
    )
    widths = [max(len(row[index]) for row in rows) for index in range(3)]
    lines = [
        f"backtest: {result.mode}, {result.series_id}, in-sample={result.in_sample}",
        (
            f"  assumptions: {_format_money(assumptions.monthly_amount)} a month, "
            f"{_format_money(assumptions.lump_sum_amount)} lump sum, "
            f"fees {_format_percent(assumptions.fee_rate)}, "
            f"slippage {_format_percent(assumptions.slippage_rate)}, "
            f"cash {_format_percent(assumptions.cash_return)} a year, no tax, "
            f"fill {assumptions.fill}"
        ),
        "  " + _render_line(("", "rule", "baseline"), widths),
        *("  " + _render_line(row, widths) for row in rows),
        (
            f"  rule moves: {summary.rule_moves}  "
            f"cash {_format_money(summary.cash_value)}  "
            f"invested {_format_money(summary.invested_value)}"
        ),
        f"  {WARNING_IN_SAMPLE}",
    ]
    return "\n".join(lines) + "\n"


def format_statistics(statistics: Mapping[Key, float | None]) -> str:
    """Render the statistics block, one ``name: value`` line per key in the mapping's own order.

    The order is the two producer functions' insertion order, not alphabetical: ``cagr`` followed by
    its horizons and then ``volatility`` reads like the description's sentence, whereas sorting the
    closed ``Key`` literal would put ``all_time_high_age`` first and separate the five CAGRs. Each
    value is rendered in its own unit (:data:`PERCENT_STAT_KEYS`, :data:`DAY_STAT_KEYS`) and a
    ``None`` — the "not measurable on this history" skip of plan Q5 — prints as
    :data:`MISSING` rather than as ``nan``.
    """
    width = max((len(key) for key in statistics), default=0)
    lines = ["statistics:"]
    for key, value in statistics.items():
        lines.append(f"  {key.ljust(width)}  {_format_statistic(key, value)}")
    return "\n".join(lines) + "\n"


def format_episode_table(payload: AnalysisPayload) -> str:
    """Render the episode table, or the one line that says there are no episodes.

    A series with no episode at the chosen definition is a finding, not an empty report, so the
    table collapses to ``episodes at ...: none`` and the reader can tell it apart from a failure.
    """
    definition = _format_definition(payload)
    episodes = payload.episodes
    if not episodes:
        return f"episodes at {definition}: none\n"

    recovered = sum(1 for episode in episodes if episode.recovered)
    headers = (
        "peak",
        "trough",
        "recovery",
        "depth",
        "peak>trough",
        "trough>recovery",
        "underwater",
    )
    cells = [
        (
            episode.peak_date.isoformat(),
            episode.trough_date.isoformat(),
            MISSING if episode.recovery_date is None else episode.recovery_date.isoformat(),
            _format_percent(episode.depth),
            f"{episode.peak_to_trough_days} d",
            MISSING
            if episode.trough_to_recovery_days is None
            else f"{episode.trough_to_recovery_days} d",
            f"{episode.underwater_days} d",
        )
        for episode in episodes
    ]
    widths = [
        max(len(header), *(len(cell[index]) for cell in cells))
        for index, header in enumerate(headers)
    ]
    lines = [f"episodes at {definition}: {len(episodes)} found, {recovered} recovered"]
    lines.append("  " + _render_line(headers, widths))
    lines.extend("  " + _render_line(cell, widths) for cell in cells)
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser, with the one ``analyze`` subcommand this milestone implements."""
    parser = argparse.ArgumentParser(
        prog="python -m app.analysis.cli",
        description="Market analysis: statistics and crash episodes for one stored series.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    analyze = subparsers.add_parser(
        "analyze",
        help="print the statistics block and the episode table for one series",
        description=(
            "Read one registry series from the database and print its statistics and crash "
            "episodes under the requested view. Read-only: it opens the database and never "
            "creates a schema."
        ),
    )
    analyze.add_argument(
        "--only",
        required=True,
        metavar="SLUG",
        help=(
            "the registry series to analyse, e.g. sp500. Required rather than defaulted: a bare "
            "report would not say which series it described."
        ),
    )
    analyze.add_argument(
        "--real",
        action="store_true",
        help=(
            "deflate with the committed CPI index; the series is then truncated to the CPI's start"
        ),
    )
    analyze.add_argument(
        "--total-return",
        action="store_true",
        dest="total_return",
        help="read adj_close (dividends reinvested) instead of close",
    )
    analyze.add_argument(
        "--usd",
        action="store_true",
        help="convert a non-USD series at the committed rate; truncated to the rate's start",
    )
    analyze.add_argument(
        "--start",
        type=_parse_date,
        default=None,
        metavar="DATE",
        help="comparison window start, inclusive (YYYY-MM-DD). Episodes ignore the window",
    )
    analyze.add_argument(
        "--end",
        type=_parse_date,
        default=None,
        metavar="DATE",
        help="comparison window end, inclusive (YYYY-MM-DD). Episodes ignore the window",
    )
    analyze.add_argument(
        "--rebase",
        type=_parse_date,
        default=None,
        metavar="DATE",
        help="rescale so the first bar on or after DATE is 100 (levels change, returns do not)",
    )
    analyze.add_argument(
        "--moving-average",
        type=int,
        default=None,
        metavar="N",
        help="add a trailing N-observation average as an overlay; the statistics are unchanged",
    )
    analyze.add_argument(
        "--smooth",
        type=int,
        default=None,
        metavar="N",
        help="analyse a trailing N-observation mean instead of the series; statistics do change",
    )
    analyze.add_argument(
        "--log",
        action="store_const",
        dest="axis",
        const="log",
        default="linear",
        help="mark the axis as logarithmic (display only: no statistic reads it)",
    )
    analyze.add_argument(
        "--crash",
        choices=("percentage", "volatility"),
        default="percentage",
        help=(
            "how an episode's threshold is set: a flat percentage, or a multiple of the series' "
            "own trailing volatility (default: percentage)"
        ),
    )
    analyze.add_argument(
        "--threshold",
        type=float,
        default=None,
        metavar="F",
        help="the flat crash threshold as a fraction, e.g. 0.2 (default: the asset class' own)",
    )
    analyze.add_argument(
        "--volatility-k",
        type=float,
        default=1.5,
        metavar="F",
        help="the multiple of trailing volatility a volatility-scaled crash needs (default: 1.5)",
    )
    analyze.add_argument(
        "--backtest",
        choices=("contributions", "lump-sum"),
        default=None,
        help=(
            "add a backtest block: monthly contributions modulated by the buy pace, or one lump "
            "sum with the sell urgency moving value to cash (default: no backtest)"
        ),
    )
    analyze.add_argument(
        "--monthly-amount",
        type=float,
        default=None,
        metavar="F",
        dest="monthly_amount",
        help="the contributions backtest's monthly budget (default: 200)",
    )
    analyze.add_argument(
        "--lump-sum",
        type=float,
        default=None,
        metavar="F",
        dest="lump_sum",
        help="the lump-sum backtest's one-off amount (default: 10000)",
    )
    analyze.add_argument(
        "--lump-sum-date",
        type=_parse_date,
        default=None,
        metavar="DATE",
        dest="lump_sum_date",
        help=(
            "the date the lump sum goes in, honoured at the first observation on or after it; "
            "required by --backtest lump-sum"
        ),
    )
    analyze.add_argument(
        "--backtest-start",
        type=_parse_date,
        default=None,
        metavar="DATE",
        dest="backtest_start",
        help="the contributions backtest's first month; earlier than the data changes nothing",
    )
    analyze.add_argument(
        "--registry",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"registry file to read (default: {DEFAULT_REGISTRY_PATH})",
    )
    analyze.add_argument(
        "--db",
        type=Path,
        default=None,
        metavar="PATH",
        help="database to read (default: the configured DB_PATH)",
    )

    # The phase's one write path, and a separate subcommand rather than a flag on ``analyze``
    # because ``analyze`` documents that it opens the database and never creates a schema while a
    # write path *may* migrate. ``--show``/``--set``/``--reset`` are mutually exclusive and one is
    # required: a bare `thresholds` would have to guess which of the three was meant.
    thresholds = subparsers.add_parser(
        "thresholds",
        help="show, set or reset the stored rule thresholds",
        description=(
            "Read and edit the tunable thresholds the pace rules use: the seven input thresholds, "
            "the seven band cuts and the seven weights. Unlike `analyze` this creates the "
            "schema it needs. A --set is resolved in full before anything is written, so a "
            "refused weight total or a non-monotone band cut is reported rather than stored."
            "total or a non-monotone band cut is reported rather than stored."
        ),
    )
    action = thresholds.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--show",
        action="store_true",
        help="print every threshold's resolved value and where it came from",
    )
    action.add_argument(
        "--set",
        action="append",
        default=None,
        metavar="NAME=VALUE",
        help=(
            "set a threshold; repeatable, so a re-weighting is one command "
            "(e.g. --set pace_weight_drawdown=3 --set pace_weight_slope=1)"
        ),
    )
    action.add_argument(
        "--reset",
        action="store_true",
        help="delete the stored overrides so every threshold falls back to its default",
    )
    thresholds.add_argument(
        "--only",
        default=None,
        metavar="SLUG",
        help=(
            "act on this market's overrides instead of the global ones. With --reset it forgets "
            "this market only, so the market falls back to the global values rather than to the "
            "module defaults"
        ),
    )
    thresholds.add_argument(
        "--registry",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"registry file to read to validate --only (default: {DEFAULT_REGISTRY_PATH})",
    )
    thresholds.add_argument(
        "--db",
        type=Path,
        default=None,
        metavar="PATH",
        help="database to read and write (default: the configured DB_PATH)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the requested command and return its process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "analyze":
        return _analyze_command(args, out=sys.stdout, err=sys.stderr)
    if args.command == "thresholds":
        return _thresholds_command(args, out=sys.stdout, err=sys.stderr)
    # Unreachable while the subparsers above are exhaustive; kept explicit so a future command
    # cannot be silently accepted and ignored.
    parser.error(f"unknown command {args.command!r}")  # pragma: no cover
    return EXIT_RUN_FAILED  # pragma: no cover


def _analyze_command(args: argparse.Namespace, *, out: TextIO, err: TextIO) -> int:
    """Run ``analyze``: load, read, analyse, print. Returns 2 only on a run-level failure.

    Every attribute read is copied into a typed local first, because ``argparse.Namespace``
    attribute access is ``Any`` and ``mypy --strict`` will not carry it into a ``SeriesView``.
    """
    registry_path: Path | None = args.registry
    db_path: Path = settings.db_path if args.db is None else args.db
    series_id: str = args.only

    try:
        view = _view_from_args(args)
        request = _backtest_request_from_args(args)
    except ValueError as exc:
        # Both builders refuse bad *arguments* — a window that ends before it starts, a lump-sum
        # backtest with no date, a backtest flag with no --backtest to belong to — and each is a
        # usage error rather than a data finding, so it is reported the way the rest of this
        # function reports one: a message and exit 2, never a traceback.
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED

    try:
        registry = load_registry(registry_path)
    except RegistryError as exc:
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED

    if not db_path.exists():
        err.write(f"no database at {db_path}; run `make ingest` first\n")
        return EXIT_RUN_FAILED

    connection: sqlite3.Connection
    try:
        connection = connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot open the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED

    try:
        if not _has_schema(connection):
            err.write(f"the database at {db_path} has no schema yet; run `make ingest` first\n")
            return EXIT_RUN_FAILED
        result = run_analyze(registry, connection, series_id=series_id, view=view, backtest=request)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot read {series_id} from {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    except ValueError as exc:
        # ``NotAnalysable``, ``RegistryError`` and ``ReferenceDataError`` are all ``ValueError``
        # subclasses by the house pattern, so one handler names a refused series, an unknown slug, a
        # bad reference file and a view setting the maths refuses — never a traceback, and never a
        # fabricated table.
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED
    finally:
        connection.close()

    render_report(result, out=out)
    return EXIT_OK


def _thresholds_command(args: argparse.Namespace, *, out: TextIO, err: TextIO) -> int:
    """Run ``thresholds``: show, set or reset the stored overrides. The phase's one write path.

    The one place in this module that calls ``init_db``. ``analyze`` documents that it opens the
    database and never creates a schema, which is what makes it safe on a read-only checkout; a
    command that *writes* thresholds may reasonably create the table it writes to, and keeping the
    two in different subcommands is what makes "``analyze`` writes nothing" checkable by reading one
    function instead of reasoning about branches.

    **``--set`` is validate-then-persist** (plan D4, D8): the parsed pairs are applied to a
    candidate
    mapping of what is already stored, that candidate is resolved through
    :func:`app.analysis.rules.resolve_thresholds`, and only a set that resolves is written. The
    order is the whole point — a single-name edit of a weight would otherwise store a total of nine
    and leave a *later* ``analyze`` refusing a database the user had just edited. Because the
    weights
    must total :data:`app.analysis.rules.WEIGHT_TOTAL`, ``--set`` is repeatable so a re-weighting is
    one command rather than two commands where the first is refused.

    ``--reset`` with no ``--only`` deletes every row, global and per-market — "reset to defaults in
    one click", which is what phase 5's button will call. With ``--only`` it forgets just that
    market's rows, so the market falls back to the **global** values rather than to the module
    defaults: two different questions, and the output says which was answered.

    Every operation ends by printing each name with its resolved value and its source, so the
    command
    always shows the state it leaves behind rather than only the change it made.

    Returns
    -------
    int
        :data:`EXIT_OK` on success; :data:`EXIT_RUN_FAILED` for a usage error (an unparsable
        ``--set``, a name outside the vocabulary, a candidate set that does not resolve), a bad
        registry, or a database that cannot be opened or written.

    """
    db_path: Path = settings.db_path if args.db is None else args.db
    registry_path: Path | None = args.registry
    series_id: str | None = args.only
    pairs: list[str] | None = args.set
    do_reset: bool = args.reset

    if series_id is not None:
        # The foreign key would refuse an unknown id anyway, but with a bare
        # "FOREIGN KEY constraint failed". Naming the registry's ids is the same refusal
        # ``analyze`` gives an unknown ``--only``, and it comes before anything is written.
        try:
            registry = load_registry(registry_path)
        except RegistryError as exc:
            err.write(f"{exc}\n")
            return EXIT_RUN_FAILED
        if registry.get(series_id) is None:
            err.write(
                f"unknown series {series_id!r}; the registry holds: {', '.join(registry.ids)}\n"
            )
            return EXIT_RUN_FAILED

    connection: sqlite3.Connection
    try:
        connection = connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot open the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED

    try:
        init_db(connection)
        stored = store.read_rule_thresholds(connection, series_id)
        if do_reset:
            removed = store.reset_rule_thresholds(connection, series_id=series_id)
            scope = "every scope" if series_id is None else f"the market {series_id!r}"
            out.write(f"reset {removed} stored override(s) in {scope}\n")
            stored = store.read_rule_thresholds(connection, series_id)
        elif pairs:
            written = _apply_threshold_sets(
                connection, stored=stored, pairs=pairs, series_id=series_id
            )
            out.write(f"set {written} threshold(s)\n")
            stored = store.read_rule_thresholds(connection, series_id)
        resolved = resolve_thresholds(stored["global"], stored["market"], series_id=series_id)
    except (OSError, sqlite3.Error) as exc:
        err.write(f"cannot use the database at {db_path}: {exc}\n")
        return EXIT_RUN_FAILED
    except ValueError as exc:
        # The refusal a --set earns: an unparsable pair, an unknown name, a value outside its kind,
        # or a candidate set that breaks the weight total or the band-cut ordering. Nothing has been
        # written at this point, which is the promise this handler keeps.
        err.write(f"{exc}\n")
        return EXIT_RUN_FAILED
    finally:
        connection.close()

    out.write(_format_thresholds(resolved, series_id=series_id))
    return EXIT_OK


def _apply_threshold_sets(
    conn: sqlite3.Connection,
    *,
    stored: dict[ThresholdScope, dict[str, float]],
    pairs: Sequence[str],
    series_id: str | None,
) -> int:
    """Validate the whole ``--set`` candidate, then persist it, returning the row count.

    Split out of :func:`_thresholds_command` so the validate-then-persist order is one readable
    function: parse every pair, build the candidate mapping from what is stored plus the new values,
    resolve it, and only then write. A refusal therefore cannot leave half an edit in the table.

    The candidate is built per scope: with ``--only`` the pairs go to the market scope on top of the
    stored market rows and the global rows are carried through unchanged, so an edit cannot silently
    promote a global value into a market override.

    Raises
    ------
    ValueError
        A pair is not ``NAME=VALUE``, the value is not a number, the name is outside the vocabulary,
        the value violates its kind, or the resulting set does not resolve — a weight total or a
        non-increasing pair of band cuts.

    """
    scope: ThresholdScope = "global" if series_id is None else "market"
    candidates: dict[ThresholdScope, dict[str, float]] = {
        "global": dict(stored["global"]),
        "market": dict(stored["market"]),
    }
    for pair in pairs:
        name, separator, raw = pair.partition("=")
        if not separator or not name.strip():
            raise ValueError(f"--set expects NAME=VALUE, got {pair!r}")
        try:
            value = float(raw)
        except ValueError:
            raise ValueError(f"--set {pair!r}: {raw!r} is not a number") from None
        # ``validate_threshold`` is the one refusal, and it is what names an unknown threshold with
        # the vocabulary in the message — a typo answered with the correct spelling (rules clause
        # 7).
        candidates[scope][name.strip()] = validate_threshold(name.strip(), value)

    # The whole set, resolved: this is the gate. Nothing below runs unless every family rule holds.
    resolve_thresholds(candidates["global"], candidates["market"], series_id=series_id)

    written = 0
    for pair in pairs:
        name = pair.partition("=")[0].strip()
        store.upsert_rule_threshold(
            conn, series_id=series_id, name=name, value=candidates[scope][name]
        )
        written += 1
    return written


def _format_thresholds(resolved: ResolvedThresholds, *, series_id: str | None) -> str:
    """Render every threshold with its resolved value and the scope it came from.

    The order is the vocabulary's own (:func:`app.analysis.rules.resolve_thresholds` iterates in
    it),
    not alphabetical: the seven inputs, then the seven band cuts, then the seven weights reads like
    the rule it describes, and a reordered listing is a diff nobody can read (``rules`` clause 2).
    The source column is what makes an edit visible — ``global`` and ``market`` name the scope whose
    row won, and ``default`` says nothing has been set (clause 4).
    """
    scope = "global" if series_id is None else f"global + {series_id}"
    names = list(resolved.values)
    width = max(len(name) for name in names)
    lines = [f"thresholds ({scope}): {len(names)} names"]
    for name in names:
        value = resolved.values[name]
        source = resolved.sources[name]
        lines.append(f"  {name.ljust(width)}  {value:<12g} {source}")
    return "\n".join(lines) + "\n"


def _view_from_args(args: argparse.Namespace) -> SeriesView:
    """Resolve the parsed arguments into the one value type the analysis layer accepts (D8)."""
    only: str = args.only
    real: bool = args.real
    total_return: bool = args.total_return
    usd: bool = args.usd
    start: dt.date | None = args.start
    end: dt.date | None = args.end
    rebase_at: dt.date | None = args.rebase
    moving_average_window: int | None = args.moving_average
    smooth_window: int | None = args.smooth
    axis: str = args.axis
    crash: str = args.crash
    threshold: float | None = args.threshold
    volatility_k: float = args.volatility_k

    del only  # the series id is not a view setting; it selects the series
    if start is not None and end is not None and start > end:
        raise ValueError(f"--start {start.isoformat()} is after --end {end.isoformat()}")

    view = SeriesView(
        basis="total_return" if total_return else "price",
        deflation="real" if real else "nominal",
        currency="usd" if usd else "native",
        start=start,
        end=end,
        rebase_at=rebase_at,
        moving_average=moving_average_window,
        smooth=smooth_window,
        axis="log" if axis == "log" else "linear",
        crash="volatility" if crash == "volatility" else "percentage",
        crash_threshold=threshold,
        volatility_k=volatility_k,
    )
    return view


def _backtest_request_from_args(args: argparse.Namespace) -> BacktestRequest | None:
    """Resolve the ``--backtest`` family into one :class:`BacktestRequest`, or ``None``.

    The same style as :func:`_view_from_args`: every namespace attribute is copied into a typed
    local
    first, because ``argparse.Namespace`` access is ``Any`` under ``mypy --strict``.

    Three refusals, each a usage error rather than a data finding, and each named rather than
    silently ignored:

    * a backtest flag with no ``--backtest`` to belong to — a ``--monthly-amount`` that changed
      nothing would leave a reader believing it had;
    * ``--backtest lump-sum`` with no ``--lump-sum-date`` — defaulted to the series' first
      observation it would measure a window the reader never chose;
    * ``--lump-sum-date`` with ``--backtest contributions`` — the same silence in the other
      direction.

    The amounts are passed only when given, so ``BacktestAssumptions``' own defaults (200 a month,
    10 000 lump sum) stay the single place a default is written.

    Raises
    ------
    ValueError
        A backtest flag was given without ``--backtest``, a lump-sum run has no date, or a
        contributions run was given a lump-sum date.

    """
    mode: str | None = args.backtest
    monthly_amount: float | None = args.monthly_amount
    lump_sum: float | None = args.lump_sum
    lump_sum_date: dt.date | None = args.lump_sum_date
    start: dt.date | None = args.backtest_start

    if mode is None:
        supplied = [
            name
            for name, value in (
                ("--monthly-amount", monthly_amount),
                ("--lump-sum", lump_sum),
                ("--lump-sum-date", lump_sum_date),
                ("--backtest-start", start),
            )
            if value is not None
        ]
        if supplied:
            raise ValueError(
                f"{', '.join(supplied)} need --backtest "
                "{contributions,lump-sum}: without it no backtest block is produced"
            )
        return None

    assumptions = BacktestAssumptions(
        monthly_amount=(
            BacktestAssumptions().monthly_amount if monthly_amount is None else monthly_amount
        ),
        lump_sum_amount=(BacktestAssumptions().lump_sum_amount if lump_sum is None else lump_sum),
    )
    if mode == "lump-sum":
        if lump_sum_date is None:
            raise ValueError(
                "--backtest lump-sum needs --lump-sum-date DATE: the entry date is not defaulted, "
                "because a reader has to be able to tell which window was measured"
            )
        return BacktestRequest(
            mode="lump_sum", assumptions=assumptions, lump_sum_date=lump_sum_date
        )
    if lump_sum_date is not None:
        raise ValueError(
            "--lump-sum-date belongs to --backtest lump-sum; the contributions run reads "
            "--backtest-start instead"
        )
    return BacktestRequest(mode="contributions", assumptions=assumptions, start=start)


def _window(values: pd.Series[float], view: SeriesView, *, series_id: str) -> pd.Series[float]:
    """Return the statistics series: the adjusted values clipped to the view's window.

    The window governs what the statistics block describes — :mod:`app.analysis.metrics` calls a
    windowed series its intended input, the exact opposite of :mod:`app.analysis.episodes` — so it
    is applied here, after every adjustment and only for this one purpose. The bounds are
    **inclusive** at both ends, matching :func:`~app.analysis.series.build_series`'s window, so the
    two cannot mean different things by the same two dates.

    Fewer than :data:`~app.analysis.series.MINIMUM_POINTS` observations left is
    :class:`~app.analysis.series.NotAnalysable` rather than a one-row statistics block: a single
    price has no return, no drawdown and no volatility.

    Raises
    ------
    NotAnalysable
        The window leaves fewer than :data:`~app.analysis.series.MINIMUM_POINTS` observations.

    """
    windowed = values
    if view.start is not None:
        windowed = windowed[windowed.index >= pd.Timestamp(view.start)]
    if view.end is not None:
        windowed = windowed[windowed.index <= pd.Timestamp(view.end)]
    if len(windowed) < MINIMUM_POINTS:
        raise NotAnalysable(
            f"{series_id}: {len(windowed)} point(s) inside the comparison window; at least "
            f"{MINIMUM_POINTS} are needed for a return, a drawdown or a volatility"
        )
    return windowed


def _format_header(result: AnalysisResult[AnalysisPayload]) -> str:
    """Render the lines above the statistics: which series, under which view, over which span.

    The span printed here is the **statistics** series' span, and it is the only place a reader can
    see that a window, a deflation or a conversion shortened the data. The episode table covers the
    full history regardless (plan §6.4 clause 8), which is why the two spans are stated separately
    rather than once.
    """
    payload = result.payload
    view = result.view
    settings_shown = [
        f"basis={view.basis}",
        f"deflation={view.deflation}",
        f"currency={view.currency}",
        f"axis={view.axis}",
    ]
    if view.start is not None or view.end is not None:
        window = f"{_optional_date(view.start)}..{_optional_date(view.end)}"
        settings_shown.append(f"window={window}")
    if view.rebase_at is not None:
        settings_shown.append(f"rebase={view.rebase_at.isoformat()}")
    if view.moving_average is not None:
        settings_shown.append(f"moving_average={view.moving_average}")
    if view.smooth is not None:
        settings_shown.append(f"smooth={view.smooth}")

    lines = [
        f"{result.meta.id}: {result.meta.name} ({result.meta.asset_class}, {result.meta.currency})",
        "  " + ", ".join(settings_shown),
        (
            f"  span {payload.first_date.isoformat()}..{payload.last_date.isoformat()}: "
            f"{payload.first_level:.2f} -> {payload.last_level:.2f}"
        ),
    ]
    if payload.moving_average_level is not None and payload.moving_average_gap is not None:
        lines.append(
            f"  moving average {payload.moving_average_level:.2f}, "
            f"price {_format_percent(payload.moving_average_gap)} from it"
        )
    return "\n".join(lines) + "\n"


def _format_trailer(result: AnalysisResult[AnalysisPayload]) -> str:
    """Render the warnings block and the closing line that names the two spans' difference.

    The warnings come last, below both blocks, because they are caveats about the numbers above
    rather than part of them — the same position the ingest CLI gives its ``notes:`` block. When
    there are none the block is omitted entirely instead of printing an empty heading a reader
    learns to skip.
    """
    lines: list[str] = []
    if result.warnings:
        lines.append("warnings:")
        lines.extend(f"  {warning}" for warning in result.warnings)
    return "\n".join(lines) + "\n" if lines else ""


def _format_definition(payload: AnalysisPayload) -> str:
    """Name the crash definition that produced the table: a flat fraction or a volatility multiple.

    Exactly one of the two fields is set, so this is a two-way choice rather than a formatting
    preference. A ``None`` ``threshold`` on the flat branch means the asset class' own default was
    used, which is why the rendered value is the *resolved* one.
    """
    if payload.volatility_k is not None:
        return f"volatility x{payload.volatility_k:g}"
    if payload.threshold is not None:
        return _format_percent(payload.threshold)
    return MISSING


def _format_statistic(key: Key, value: float | None) -> str:
    """Render one statistic in its own unit, or :data:`MISSING` when it was not measurable."""
    if value is None:
        return MISSING
    if key in PERCENT_STAT_KEYS:
        return _format_percent(value)
    if key in DAY_STAT_KEYS:
        return f"{value:.0f} d"
    return f"{value:.4f}"


def _format_percent(fraction: float) -> str:
    """Render a fraction as a percentage with two decimals, e.g. ``-0.8619`` as ``-86.19%``."""
    return f"{fraction * 100:.2f}%"


def _format_optional_percent(fraction: float | None) -> str:
    """Render a fraction, or :data:`MISSING` when the run had no rate to report.

    ``None`` is a real answer for a money-weighted return — no sign change in the flows — so it must
    not print as ``0.00%``: "the money did not grow" and "there was no rate to measure" are
    different
    findings and a reader is entitled to tell them apart.
    """
    return MISSING if fraction is None else _format_percent(fraction)


def _format_money(amount: float) -> str:
    """Render a money amount with two decimals and thousands separators, but no currency symbol.

    No constant currency tag: the backtest runs on whatever the view produced — nominal index
    points,
    or deflated or converted values under ``--real``/``--usd`` — and a ``$`` here would claim a unit
    the run never guaranteed. The assumptions line says what the amounts mean in words.
    """
    return f"{amount:,.2f}"


def _render_line(cells: Sequence[str], widths: Sequence[int]) -> str:
    """Render one table row, padded to ``widths`` and stripped on the right."""
    return "  ".join(cell.ljust(width) for cell, width in zip(cells, widths, strict=True)).rstrip()


def _has_schema(conn: sqlite3.Connection) -> bool:
    """Return whether the database holds the two tables an analysis report reads.

    The same check ``ingest/cli.py`` makes before ``health``, and for the same reason: ``connect``
    creates a missing file, so without this a typo in ``--db`` produces a report of zeros about a
    database that was never ingested rather than a pointed failure.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
        ("series", "observations"),
    ).fetchone()
    return row is not None and int(row["n"]) == 2


def _parse_date(raw: str) -> dt.date:
    """Parse ``YYYY-MM-DD``, raising ``ArgumentTypeError`` so argparse reports it as usage."""
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date in YYYY-MM-DD form: {raw!r}") from None


def _as_date(value: dt.date | pd.Timestamp) -> dt.date:
    """Return a ``Timestamp``-like value as a :class:`datetime.date`.

    One narrowing helper for the three places a pandas index entry has to become a date, so the
    ``Timestamp(...).date()`` spelling does not appear three times with a differing cast.
    """
    return pd.Timestamp(value).date()


def _optional_date(value: dt.date | None) -> str:
    """Render an optional window bound, with :data:`MISSING` standing in for "unbounded"."""
    return MISSING if value is None else value.isoformat()


def _is_nan(value: float) -> bool:
    """Return whether ``value`` is ``NaN``, which a warming-up moving average legitimately is."""
    return math.isnan(value)


if __name__ == "__main__":
    raise SystemExit(main())
