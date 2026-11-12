"""The analysis command line: ``analyze``, one series, one view, one report.

``analyze`` answers a single question — "what does this series look like under this view?" — and
prints it in two blocks: the statistics mapping and the crash-episode table. It writes nothing, so
a report can be produced from a read-only checkout of the database, and it takes no clock, so two
runs over the same database produce the same text.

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
from app.analysis.correlation import episodes_for
from app.analysis.episodes import Episode, default_threshold
from app.analysis.metrics import return_statistics, underwater_and_trend_statistics
from app.analysis.reference import CpiSeries, FxSeries, load_cpi, load_fx
from app.analysis.series import (
    MINIMUM_POINTS,
    NotAnalysable,
    PriceSeries,
    build_series,
    build_warnings,
)
from app.analysis.settings import AnalysisResult, Key, SeriesMeta, SeriesView
from app.config import settings
from app.db import connect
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
    "build_parser",
    "format_episode_table",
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


def run_analyze(
    registry: Registry,
    conn: sqlite3.Connection,
    *,
    series_id: str,
    view: SeriesView | None = None,
    cpi: CpiSeries | None = None,
    fx: FxSeries | None = None,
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
        that ends before it starts. All three of the classes above are ``ValueError`` subclasses by
        the house pattern, which is why the CLI catches one type.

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
    )
    return AnalysisResult(meta=meta, view=resolved, payload=payload, warnings=tuple(warnings))


def render_report(result: AnalysisResult[AnalysisPayload], *, out: TextIO) -> None:
    """Write the report: the header line, both blocks, the counts and the trailer.

    A freed function so a test can render into a ``StringIO`` and assert the text without capturing
    stdout — the same seam ``ingest/cli.py`` uses.
    """
    payload = result.payload
    out.write(_format_header(result))
    out.write(format_statistics(payload.statistics))
    out.write(format_episode_table(payload))
    out.write(_format_trailer(result))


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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the requested command and return its process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "analyze":
        return _analyze_command(args, out=sys.stdout, err=sys.stderr)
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
    view = _view_from_args(args)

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
        result = run_analyze(registry, connection, series_id=series_id, view=view)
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
