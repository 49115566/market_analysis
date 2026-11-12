"""The series and statistics routes: one series, under one view, as the CLI would report it.

Both routes answer from :func:`~app.analysis.cli.run_analyze` and nothing else (plan D1), so the
numbers a browser sees are the numbers ``make analysis`` prints: one pipeline, one place a statistic
is derived. What differs between them is only which part of the returned payload travels:

* ``GET /api/markets/{id}/stats`` maps :class:`~app.analysis.cli.AnalysisPayload` onto
  :class:`~app.api.schemas.StatsResponse`, field for field. The window it reports is the *windowed*
  series' span, which is what the statistics were computed over.
* ``GET /api/markets/{id}/series`` additionally composes the plotted point sequence, because
  :class:`~app.analysis.cli.AnalysisPayload` carries the four summary fields and not the curve (M1's
  ``SeriesResponse`` docstring reserves that for this milestone).

**Composing the curve is the one piece of arithmetic in this module, and its order is the pipeline's
order.** :func:`_compose_curve` restates ``run_analyze``'s five steps — basis, then currency, then
deflation, then rebase, then smoothing, then the inclusive window — because the composition of
adjustments is not exposed as a public analysis-layer function and promoting it would be an
analysis-layer change this phase does not own (plan §4). Restating it is a real hazard, and it is
mitigated rather than dismissed: ``run_analyze`` derives ``first_date``/``first_level``/
``last_date``/``last_level`` from the same windowed series this module draws, so
``tests/test_api_series.py`` asserts the curve's own first and last points against them across a
view matrix. If the two orders ever diverge, that test fails on the first view that applies two
adjustments.

Three details of that order are load-bearing and easy to get wrong:

* **No window inside :func:`~app.analysis.series.build_series`.** The curve is built from the whole
  history and windowed last, exactly as the pipeline does it, so a rebase anchors on the same bar
  ``run_analyze`` anchors on and ``source_span`` describes what was stored rather than what survived
  a window.
* **Currency before deflation.** Both are multiplicative and commute; their *truncations* do not (a
  USD DAX starts at the euro rate, a real one at the CPI). Converting first means the CPI applies to
  the rows that survive the conversion, which is the order ``run_analyze``'s docstring explains at
  length.
* **``smooth`` drops its warm-up.** A trailing mean's leading ``NaN`` is not a plot point, and the
  pipeline drops it before measuring anything, so the curve drops it too. **``moving_average`` is
  not applied here at all**: it is an overlay the statistics report beside the series, not a
  transformation of it.

**The cache**: both routes resolve the thresholds and the data fingerprint, look the result up in
:class:`~app.api.cache.AnalysisCache`, and only call the pipeline on a miss. A hit serves
``/stats`` and ``/series`` from one pipeline run, which is why one cache entry covers both. A hit on
``/series`` still re-reads the observations and re-applies the adjustments — the curve is not in the
cached result (see ``app.api.cache``'s docstring for why) — so the saving is the statistics, the
episode table and the two rule reads.

**Nothing here catches a refusal.** ``require_entry`` answers an unknown slug with a 404 before any
work; ``NotAnalysable`` (``tnx``, or a window with fewer than two points) and a refused view's
``ValueError`` propagate to the app-wide handlers and become a 409 and a 422. Catching one here
would put a second copy of the plan's status mapping in a second place.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Sequence
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, Query

from app.analysis.adjust import deflate, rebase, smooth, to_usd
from app.analysis.cli import AnalysisPayload, run_analyze
from app.analysis.reference import load_cpi, load_fx
from app.analysis.rules import resolve_thresholds
from app.analysis.series import MINIMUM_POINTS, NotAnalysable, build_series
from app.analysis.settings import AnalysisResult, SeriesMeta, SeriesView
from app.api.cache import AnalysisCache, AnalysisKey, fingerprint, get_cache
from app.api.deps import get_connection, get_registry, require_entry
from app.api.schemas import SeriesResponse, SeriesViewQuery, StatsResponse
from app.ingest import store
from app.ingest.registry import Registry
from app.ingest.store import Observation

router = APIRouter(prefix="/api")


@router.get("/markets/{market_id}/stats", response_model=StatsResponse)
def get_stats(
    market_id: str,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    view: Annotated[SeriesViewQuery, Query()],
) -> StatsResponse:
    """Return the eighteen statistics, the window and the crash definition that produced them.

    The mapping is ``StatsResponse.from_result``'s, which is M1's single mapping from an
    ``AnalysisResult`` — so this route adds the cache lookup and nothing else. ``moving_average_*``
    are ``null`` unless the view asked for an overlay, and ``threshold``/``volatility_k`` say which
    of the two crash definitions fired.
    """
    require_entry(registry, market_id)
    return StatsResponse.from_result(_analyze(registry, conn, cache, market_id, view.to_view()))


@router.get("/markets/{market_id}/series", response_model=SeriesResponse)
def get_series(
    market_id: str,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    view: Annotated[SeriesViewQuery, Query()],
) -> SeriesResponse:
    """Return the adjusted series under the view, as one date axis and one value axis.

    ``source_span`` is the span the stored data covers — measured **before** any window, which is
    the same value the pipeline's truncation warnings are measured against — so a caller can tell a
    windowed curve from a truncated one by comparing the curve's own first date with it.

    The curve is composed after the cached pipeline result comes back, on a miss and on a hit alike;
    a refused view or series raises out of the pipeline before anything is composed.
    """
    require_entry(registry, market_id)
    resolved = view.to_view()
    result = _analyze(registry, conn, cache, market_id, resolved)
    observations = store.read_observations(conn, market_id)
    dates, values, span = _compose_curve(result.meta, observations, resolved)
    return SeriesResponse.from_result(
        result,
        dates=dates,
        values=values,
        basis=resolved.basis,
        source_span=span,
    )


def _analyze(
    registry: Registry,
    conn: sqlite3.Connection,
    cache: AnalysisCache,
    series_id: str,
    view: SeriesView,
) -> AnalysisResult[AnalysisPayload]:
    """Return the pipeline's result for ``series_id`` under ``view``, from the cache when possible.

    The key is assembled exactly as plan §2.4 fixes it: the resolved thresholds (read through the
    store's v1-safe reader, so a database that predates ``rule_threshold`` resolves every value to
    its default rather than raising) and the data fingerprint. Both are read **before** the lookup,
    so a threshold edit and a landed bar each turn into a different key and therefore a miss — which
    is what makes the answer follow the data rather than the request.

    A miss runs the pipeline and stores its result; a refusal escapes before the ``put``, so a 409
    or a 422 is never memoised. The thresholds passed to ``run_analyze`` are deliberately *not* the
    ones resolved here: the pipeline resolves its own from the same two rows, and handing it a
    private copy would be a second way for a result to disagree with the key that holds it.
    """
    stored = store.read_rule_thresholds(conn, series_id)
    thresholds = resolve_thresholds(stored["global"], stored["market"], series_id=series_id)
    key = AnalysisKey(
        series_id=series_id,
        view=view,
        thresholds=thresholds,
        fingerprint=fingerprint(conn, series_id),
    )
    cached = cache.get(key)
    if cached is not None:
        return cached
    result = run_analyze(registry, conn, series_id=series_id, view=view)
    cache.put(key, result)
    return result


def _compose_curve(
    meta: SeriesMeta,
    observations: Sequence[Observation],
    view: SeriesView,
) -> tuple[list[dt.date], list[float], tuple[dt.date, dt.date]]:
    """Return ``(dates, values, source_span)`` for the curve, in the pipeline's own order.

    The five steps are ``run_analyze``'s, restated here because the analysis layer does not expose
    the composition (see the module docstring). Each is the analysis layer's own function, applied
    only when the view asks for it, and in the order its docstring fixes:

    1. :func:`~app.analysis.series.build_series` — the basis, **with no window**, so ``source_span``
       survives and a rebase can anchor on a bar the window would have removed;
    2. :func:`~app.analysis.adjust.to_usd` when the view asks for dollars and the series is not
       already priced in them;
    3. :func:`~app.analysis.adjust.deflate` when the view asks for real money;
    4. :func:`~app.analysis.adjust.rebase` when the view names an anchor;
    5. :func:`~app.analysis.adjust.smooth` when the view asks for smoothing, dropping the warm-up
       ``NaN``s the pipeline also drops;
    6. the inclusive ``start``/``end`` slice, **last**, because that is when the pipeline windows.

    Raises
    ------
    NotAnalysable
        The window leaves fewer than :data:`~app.analysis.series.MINIMUM_POINTS` observations. In
        practice unreachable from these routes — ``run_analyze`` refuses that same window with the
        same class before this function is called — but stated rather than assumed, because the
        alternative is an empty curve serialised as a chart with nothing to draw.
    ValueError
        ``start > end``, which :func:`~app.analysis.series.build_series` refuses, or the
        rebase/FX/CPI refusals the adjustment functions make.

    """
    series = build_series(meta, observations, basis=view.basis)
    values = series.values

    if view.currency == "usd" and meta.currency.strip().upper() != "USD":
        rate = load_fx(meta.currency)
        values = to_usd(values, rate.values, quote_currency=meta.currency)

    if view.deflation == "real":
        values = deflate(values, load_cpi().values)

    if view.rebase_at is not None:
        values = rebase(values, view.rebase_at)

    if view.smooth is not None:
        values = smooth(values, view.smooth).dropna()

    windowed = values
    if view.start is not None:
        windowed = windowed[windowed.index >= pd.Timestamp(view.start)]
    if view.end is not None:
        windowed = windowed[windowed.index <= pd.Timestamp(view.end)]

    if len(windowed) < MINIMUM_POINTS:
        raise NotAnalysable(
            f"{meta.id}: {len(windowed)} point(s) inside the comparison window; at least "
            f"{MINIMUM_POINTS} are needed to draw a series"
        )

    dates = [timestamp.date() for timestamp in windowed.index]
    return dates, [float(value) for value in windowed.to_numpy()], series.source_span
