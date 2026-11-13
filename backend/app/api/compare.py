"""The compare route: N markets' overlay curves, correlation matrix and crash timeline, one payload.

One route, and three analysis-layer answers behind it — :func:`~app.analysis.correlation.align` +
:func:`~app.analysis.correlation.correlation_matrix`, and
:func:`~app.analysis.correlation.crash_timeline` — over the same observation read. Plan D1 puts all
three in one payload deliberately: three routes would read the same histories three times, and the
Compare screen asks its three questions about one selection at one moment.

**The overlay is composed, not stored.** Each market's curve is
:func:`~app.api.series.compose_curve`'s output, the one implementation of ``run_analyze``'s
five-step order (basis, currency, deflation, rebase, smoothing, then the inclusive window). A second
copy of that order would produce a plausible curve and therefore a plausible overlay — the hazard
``app.api.series`` documents at length and mitigates with a test — so this route imports the
function and adds nothing to it. ``moving_average`` and ``axis`` ride the view and change nothing
here, exactly as they change nothing in ``/series``: the first is an overlay the statistics report
beside the series, and the second is a rendering choice.

**The matrix and the timeline are given the *unwindowed* curve, and this is the load-bearing
paragraph.** Both are composed a second time under
``dataclasses.replace(view, start=None, end=None)``:

* The timeline's episodes are found from the **full history**
  (:func:`app.analysis.correlation.episodes_for`'s own docstring,
  :mod:`app.analysis.episodes`' clause 8) and the view's window only clips which episodes overlap
  the shared axis. Handing ``crash_timeline`` a window-clipped curve would measure a crash's peak
  from the window's first bar and fabricate a depth — a plausible number about a peak that never
  happened, which no other test in this phase would catch.
* :func:`~app.analysis.correlation.correlation_matrix`'s window "narrows which rows the statistic
  sees, never which dates were aligned first", so the panel is aligned over the full overlap and
  the window is passed separately as ``window=(view.start, view.end)``. ``paired_count`` is
  therefore the full-overlap count, which is what the payload promises and what the Compare screen
  prints beside the table.

The overlay keeps the windowed curve, because a chart draws what the view names. That asymmetry is
the whole point: a picture wants each market's own dates inside the window, a paired statistic
wants the inner join, and a crash wants the peak it actually had.

**Nothing here catches a refusal.** ``require_entry`` answers an unknown slug with a 404 before any
work; ``NotAnalysable`` — a yield context series, or a market with no observations, which is the
"never landed" case — propagates to the app-wide handlers and becomes a 409 naming the series; a
list shorter than :data:`MIN_COMPARE_MARKETS` or longer than :data:`MAX_COMPARE_MARKETS` is a
``ValueError`` and becomes a 422. This module raises the two list refusals itself because they are
*this route's* rules and nothing in the analysis layer knows about a market list; every other
refusal is a second copy this module does not keep.

**The payload is uncached** (plan §2.1, R3): :func:`~app.api.cache.cached_analyze`'s key carries
one series id and :meth:`~app.api.cache.AnalysisCache.invalidate` is per series, so a multi-series
answer has no key in that shape. Every request reads each market's observations **once** and
composes each curve **twice** — the DB read is not doubled, only the arithmetic — and reads no rule
thresholds at all, since nothing here needs one (``episodes_for`` resolves the crash definition from
the view and the asset class).

The two spellings of the market list are one request: ``?markets=a,b,c`` (plan D5, and what the
Compare screen sends) and ``?markets=a&markets=b`` (the milestone's "repeatable") both arrive as one
list, because :class:`~app.api.schemas.CompareViewQuery` splits each element on commas. A repeated
slug is de-duplicated in first-occurrence order before the cap is counted, so a client that appends
every click cannot both duplicate a curve and dodge the cap.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, Query

from app.analysis.correlation import align, correlation_matrix, crash_timeline
from app.analysis.series import PriceSeries
from app.analysis.settings import SeriesMeta, SeriesView
from app.api.deps import get_connection, get_registry, require_entry
from app.api.schemas import (
    CompareResponse,
    CompareViewQuery,
    CorrelationMatrixOut,
    CrashTimelineOut,
    OverlayCurveOut,
    _view_out,
)
from app.api.series import compose_curve
from app.ingest import store
from app.ingest.registry import Registry, RegistryEntry

router = APIRouter(prefix="/api")

# The documented floor and cap on a compare request. Two is the smallest number that makes the
# question a comparison at all: one market's correlation matrix is a 1x1 diagonal, and its timeline
# is an ordinary episode table another route already answers.
MIN_COMPARE_MARKETS = 2

# Eight markets, chosen for plan R3's cost: a four-market compare over four 24 833-row histories is
# already the case the wall-clock ceiling measures, and eight leaves headroom for a picker selection
# without letting one request read the whole bundled registry twice. The cap is a resource guarantee
# rather than a UI rule — it is enforced on the de-duplicated list, so it cannot be dodged.
MAX_COMPARE_MARKETS = 8


@router.get("/compare", response_model=CompareResponse)
def get_compare(
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    view: Annotated[CompareViewQuery, Query()],
) -> CompareResponse:
    """Return the overlay, the correlation matrix and the crash timeline for one market list.

    ``markets`` is the resolved request order after de-duplication, and ``overlay`` carries one
    curve per market in that same order, each over **its own** dates inside the view's window. The
    matrix is square, exactly symmetric, ``null`` wherever a pair is unmeasurable, and accompanied
    by ``paired_count`` and both warning tuples from the inner join it was measured over. The
    timeline's ``start``/``end`` are the union of the markets' spans clipped to the window, and
    every entry's dates are its own market's observation dates.

    ``crash``/``crash_threshold``/``volatility_k`` reach
    :func:`~app.analysis.correlation.episodes_for` through the view, so switching the crash
    definition changes the timeline's rows; the matrix is unaffected by them, because a correlation
    is not a crash question.

    Raises
    ------
    ValueError
        The de-duplicated list holds fewer than :data:`MIN_COMPARE_MARKETS` or more than
        :data:`MAX_COMPARE_MARKETS` markets: the app-wide handler answers 422. A reversed
        ``start``/``end`` window is the analysis layer's own ``ValueError`` and is refused by it.
    UnknownSeries
        A slug the registry does not hold; every one is resolved before the first read.
    NotAnalysable
        A market that cannot go through price maths: a ``measure: yield`` context series, or one
        with nothing stored — a 409 naming it, which is what makes a hand-edited ``markets=tnx``
        answerable.

    """
    markets = _distinct(view.markets)
    _refuse_count(markets)
    # Every slug is resolved before the first read, so the 404 that names the registry's ids arrives
    # before any history is opened — the same order every ``{market_id}`` route uses.
    entries: dict[str, RegistryEntry] = {
        series_id: require_entry(registry, series_id) for series_id in markets
    }
    observations = {series_id: store.read_observations(conn, series_id) for series_id in markets}
    resolved = view.to_view()

    overlay = [
        _overlay_curve(entries[series_id], observations[series_id], resolved)
        for series_id in markets
    ]
    panel = _panel(entries, observations, resolved)
    aligned = align(panel)
    matrix = correlation_matrix(aligned, window=(resolved.start, resolved.end))

    return CompareResponse(
        view=_view_out(resolved),
        markets=markets,
        overlay=overlay,
        correlation=CorrelationMatrixOut(
            series=[str(series_id) for series_id in matrix.index],
            cells=[[float(value) for value in row] for row in matrix.to_numpy()],
            paired_count=aligned.paired_count,
            overlap_warnings=list(aligned.overlap_warnings()),
            incomplete_warnings=list(aligned.incomplete_warnings()),
            window_start=resolved.start,
            window_end=resolved.end,
        ),
        timeline=CrashTimelineOut.from_timeline(crash_timeline(panel, view=resolved)),
    )


def _distinct(markets: list[str]) -> list[str]:
    """Return ``markets`` with repeats dropped, keeping each slug's first position.

    A repeated slug is a client artefact — a picker that appends on every click — rather than a
    request meant to fail, so it is collapsed instead of refused with a 422. Doing it *before* the
    count check is what makes the cap a resource guarantee: otherwise ``markets=a&markets=a&…``
    would pass the check and then put a repeated label into :func:`align`'s mapping and into the
    matrix's index.
    """
    seen: dict[str, None] = {}
    for series_id in markets:
        seen.setdefault(series_id, None)
    return list(seen)


def _refuse_count(markets: list[str]) -> None:
    """Refuse a list outside ``[MIN_COMPARE_MARKETS, MAX_COMPARE_MARKETS]``, naming the rule.

    A ``ValueError`` rather than an ``HTTPException``: that is the app's 422, registered once in
    :func:`app.main.create_app`, so this route states its own rule without also stating its status.
    The message carries the count and the bound, because "422" alone would leave a hand-edited URL's
    author guessing which of the two limits was hit.
    """
    if len(markets) < MIN_COMPARE_MARKETS:
        raise ValueError(
            f"a compare needs at least {MIN_COMPARE_MARKETS} markets to compare, got {len(markets)}"
        )
    if len(markets) > MAX_COMPARE_MARKETS:
        raise ValueError(
            f"a compare takes at most {MAX_COMPARE_MARKETS} markets, got {len(markets)}: split the "
            "selection into more than one request"
        )


def _overlay_curve(
    entry: RegistryEntry,
    observations: list[store.Observation],
    view: SeriesView,
) -> OverlayCurveOut:
    """Return one market's windowed curve for the overlay, exactly as ``/series`` would draw it.

    ``compose_curve`` is handed the view unchanged, window included, because a chart draws what the
    view names. A yield series or a market with nothing stored raises ``NotAnalysable`` out of
    :func:`~app.analysis.series.build_series` here, naming the series — the 409 plan D7 asks for,
    and the first thing this route does that can touch the data, so a doubly-bad request answers
    404 before it ever answers 409.
    """
    dates, values, _ = compose_curve(_meta(entry), observations, view)
    # ``compose_curve`` returns ``list[float]`` and the model's field is the nullable alias —
    # ``float | None``, because :data:`FiniteFloat` has to be able to speak about a missing point. The
    # widening is stated here rather than in the field's type: a curve the analysis layer produced is
    # never null, and a nullable field nobody widens would be a marker with no meaning.
    curve: list[float | None] = list(values)
    return OverlayCurveOut(series_id=entry.id, dates=dates, values=curve)


def _panel(
    entries: dict[str, RegistryEntry],
    observations: dict[str, list[store.Observation]],
    view: SeriesView,
) -> dict[str, PriceSeries]:
    """Return each market's **full-history** composed curve, keyed in request order.

    The correctness trap this function exists to keep in one place, and the reason it is a separate
    call rather than the overlay's curve reused (module docstring): both
    :func:`~app.analysis.correlation.correlation_matrix` and
    :func:`~app.analysis.correlation.crash_timeline` need the series the view's window must not have
    clipped — one because the window "narrows which rows the statistic sees, never which dates were
    aligned first", the other because a crash's peak is measured from the full history. So the view
    is composed with ``start``/``end`` replaced by ``None`` and the window travels to the matrix as
    its own ``window`` argument.

    Everything else in the view is kept, so a rebased overlay has a rebased matrix behind it: the
    two are the same transformation of the same bars, and they differ only in where the window
    lands.
    """
    unwindowed = dataclasses.replace(view, start=None, end=None)
    panel: dict[str, PriceSeries] = {}
    for series_id, entry in entries.items():
        dates, values, span = compose_curve(_meta(entry), observations[series_id], unwindowed)
        # ``compose_curve`` already returns the curve the analysis layer's functions take — a
        # ``float64`` series over a sorted ``DatetimeIndex`` — so this converts rather than
        # rebuilds, the idiom ``app.api.peaks`` establishes for the same reason (see its comment at
        # the ``PriceSeries`` construction). Declared as ``pd.Series[float]`` so a widened
        # constructor would be a typecheck failure instead of a runtime surprise.
        index = pd.DatetimeIndex(dates, name="date")
        curve: pd.Series[float] = pd.Series(values, index=index, dtype="float64", name=series_id)
        panel[series_id] = PriceSeries(
            meta=_meta(entry),
            index=index,
            values=curve,
            basis=view.basis,
            source_span=span,
        )
    return panel


def _meta(entry: RegistryEntry) -> SeriesMeta:
    """Return the analysis layer's metadata record for one registry entry.

    Spelled out rather than derived, matching ``app.api.markets``: the five fields are the
    registry's and the analysis layer's ``SeriesMeta`` is the boundary between them, so a renamed or
    retyped field fails ``make typecheck`` here instead of surfacing as a serialisation surprise.
    """
    return SeriesMeta(
        id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
    )
