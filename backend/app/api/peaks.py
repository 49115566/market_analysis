"""The peaks route: the all-time high and one peak/trough row per calendar year, under one view.

One route, and one pipeline behind it: :func:`~app.analysis.cli.run_analyze`, reached through
:func:`~app.api.cache.cached_analyze` exactly as :mod:`app.api.rules` and :mod:`app.api.series`
reach it (plan D1). What this route adds to that pipeline is the **adjusted curve**, so the peak
table the Peaks & crashes tab renders is the table of the series the chart beside it draws.

**The curve is composed by :func:`~app.api.series.compose_curve`, not restated here.** That function
is the one implementation of ``run_analyze``'s five-step order — basis, currency, deflation, rebase,
smoothing, then the inclusive window — and its own docstring records why duplicating the order is a
real hazard rather than a stylistic one: the adjustments commute, but their *truncations* do not, so
a second copy would produce a plausible curve and therefore a plausible peak. Plan §2.1 promotes the
name for this caller; the dependency is one-way (``app.api.series`` never imports this module), and
the alternative — deriving a peak table from ``/series`` in the browser — has no wire counterpart to
pin the per-year rows against, which is why the analysis layer answers the question.

**Which series the analysis layer is given, and what that means.** :func:`~app.analysis.peaks.
all_time_high` keeps the earliest observation that touched the maximum and measures both ages to the
last observation (``peaks.py``'s clauses 1 and 2), and :func:`~app.analysis.peaks.peak_trough_table`
reports one row per calendar year over calendar windows that are inclusive at both ends and omitted
when they are not fully covered (clauses 3 and 4). This route restates none of that: it hands over
the composed curve and maps the returned records field for field. Two consequences are stated rather
than discovered:

* **Clause 5.** The high and the table are computed on the curve this route composes, so a view
  carrying ``start``/``end`` reports the high **of that window** and a view carrying ``smooth``
  reports the table over the smoothed curve. That is deliberate: the pipeline's own order applies
  the window last, and a payload that reported a full-history high beside a windowed chart would be
  describing a series the reader cannot see.
* **A view can empty the table.** A window narrower than :data:`PEAK_WINDOW_YEARS`, or a smoothing
  window that eats the warm-up, leaves no fully covered row: the answer is an empty
  ``peak_trough`` list, never a partial row and never ``null``. The tab has to render that honestly;
  this route must not paper over it with a best-effort maximum.

**The window is a module constant, not a query parameter (plan D2).**
:func:`~app.analysis.peaks.peak_trough_table` needs an ``N``, and a route-level ``years`` would be a
number that changes the answer while :func:`~app.api.cache.cached_analyze` keys on the frozen
``SeriesView`` only — so one window's table would be served for another window's request. ``both``
on ``/episodes`` is the opposite case (it selects which payload to build) and its precedent does not
transfer. The value travels in the payload as ``window_years``, so the caption can state it and a
later change is visible rather than silent.

**Nothing here catches a refusal.** ``require_entry`` answers an unknown slug with a 404 before any
work; ``NotAnalysable`` (``tnx``, or a window with fewer than two points) and a refused view's
``ValueError`` propagate to the app-wide handlers and become a 409 and a 422 — the same closing
paragraph :mod:`app.api.series` makes, for the same reason: a local catch would be a second copy of
the plan's status mapping in a second place.

``moving_average`` and ``axis`` ride the view and change nothing in this payload, exactly as they
change nothing in ``/series``'s curve: the first is an overlay the statistics report beside the
series, and the second is a rendering choice.
"""

from __future__ import annotations

import sqlite3
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, Query

from app.analysis.peaks import all_time_high, peak_trough_table
from app.api.cache import AnalysisCache, cached_analyze, get_cache
from app.api.deps import get_connection, get_registry, require_entry
from app.api.schemas import PeaksResponse, SeriesViewQuery
from app.api.series import compose_curve
from app.ingest import store
from app.ingest.registry import Registry

router = APIRouter(prefix="/api")

# The width of the window :func:`~app.analysis.peaks.peak_trough_table` scans, in years. A constant
# rather than a query parameter because it changes the numbers and the cache key does not carry it
# (plan D2, and the module docstring records the argument at length).
PEAK_WINDOW_YEARS = 1


@router.get("/markets/{market_id}/peaks", response_model=PeaksResponse)
def get_peaks(
    market_id: str,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    view: Annotated[SeriesViewQuery, Query()],
) -> PeaksResponse:
    """Return the all-time high and the peak/trough table of the curve under the view.

    The high carries its value, the date it was first made and both ages (calendar days and
    observations); the table carries one row per calendar year with the window's two observation
    dates, its high and low, and the dates those were made. ``window_years`` states the width the
    table was scanned over.

    The curve is composed after the cached pipeline result comes back, on a miss and on a hit alike,
    so a hit still re-reads the observations and re-applies the adjustments — the peak scan is not
    in the cache either, for the same reason ``/series``'s composition is not (see
    :mod:`app.api.cache`). A windowed view reports the window's high rather than the full history's:
    that is ``peaks.py``'s clause 5, and the module docstring states why.
    """
    require_entry(registry, market_id)
    resolved = view.to_view()
    result = cached_analyze(registry, conn, cache, market_id, resolved)
    observations = store.read_observations(conn, market_id)
    dates, values, _ = compose_curve(result.meta, observations, resolved)

    # ``peaks.py`` takes a ``float64`` series over a sorted ``DatetimeIndex``, which is exactly what
    # ``PriceSeries.values`` is; the two lists ``compose_curve`` returns are that curve already, so
    # this converts rather than rebuilds. Declared as ``pd.Series[float]`` so a widened constructor
    # would be a typecheck failure instead of a runtime surprise.
    curve: pd.Series[float] = pd.Series(
        values, index=pd.DatetimeIndex(dates, name="date"), dtype="float64"
    )
    return PeaksResponse.from_result(
        result,
        high=all_time_high(curve),
        peak_trough=peak_trough_table(curve, years=PEAK_WINDOW_YEARS),
        window_years=PEAK_WINDOW_YEARS,
    )
