"""The rules routes: the episode table, the two rule reads' "why", and one backtest.

Three routes, and one pipeline behind all of them: :func:`~app.analysis.cli.run_analyze`, reached
through :func:`~app.api.cache.cached_analyze` so each answer is the analysis layer's own numbers on
a miss and the previous caller's answer on a hit (plan D1). Nothing here re-derives a statistic,
re-resolves a threshold or re-reads a series.

What each route adds to that pipeline, and nothing else:

* ``GET /api/markets/{id}/episodes`` maps the payload's episode table onto
  :class:`~app.api.schemas.EpisodesResponse`. With ``both=true`` it runs the pipeline a **second**
  time under the other crash definition, as an ordinary, separately cached request — see the route's
  own docstring for why that is a second analysis rather than a locally rebuilt series.
* ``GET /api/markets/{id}/pace`` maps the two rule reads onto
  :class:`~app.api.schemas.PaceResponse`. Every :class:`~app.analysis.pace.RuleInput`'s seven fields
  travel and the resolved thresholds ride the envelope once, which is the whole of the "why".
* ``POST /api/markets/{id}/backtest`` builds a :class:`~app.analysis.cli.BacktestRequest` from the
  body and maps the result onto :class:`~app.api.schemas.BacktestResponse`, which always carries
  ``in_sample`` and the assumptions block.

**The backtest body is built here, not validated by pydantic into submission.** ``BacktestIn``
refuses what a *type* can refuse — an outsider mode, a malformed date, a non-finite number — and
:class:`~app.analysis.backtest.BacktestAssumptions` refuses the terms: a non-zero ``tax_rate``, a
negative rate, an amount that is not positive. Building it in the route rather than in a
``model_validator`` is deliberate: a ``ValueError`` raised inside a validator reaches the client in
pydantic's error format, while one raised here is the app's ``{"detail": str(exc)}`` — the analysis
layer's own wording, which is the message that actually explains the refusal (plan §2.2, R16). The
same is true of a lump-sum request with no date, which ``run_analyze`` refuses.

**The request body lives in this module rather than in ``app.api.schemas``.** Plan §7's M5 sets the
precedent (its own file list is a route module plus a test, not ``schemas.py``), and there is a
mechanical reason too: ``tests/test_api_schemas.py`` walks *every* pydantic model defined in
``schemas.py`` and asserts none carries a bare ``float``, so a request model there would have to use
the response-oriented aliases the module is organised around. Its floats use
:data:`~app.api.schemas.FiniteQueryFloat` regardless, so a ``NaN`` in a body is a 422 naming the
field rather than a 500 from the ledger.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from app.analysis.backtest import BacktestAssumptions, BacktestMode
from app.analysis.cli import BacktestRequest
from app.analysis.settings import CrashKind, SeriesView
from app.api.cache import AnalysisCache, cached_analyze, get_cache
from app.api.deps import get_connection, get_registry, require_entry
from app.api.schemas import (
    BacktestResponse,
    EpisodesResponse,
    FiniteQueryFloat,
    PaceResponse,
    SeriesViewQuery,
)
from app.ingest.registry import Registry

router = APIRouter(prefix="/api")


class EpisodesViewQuery(SeriesViewQuery):
    """The episode route's query bundle: every view setting, plus the one payload selector.

    ``both`` selects **which payload to build**, not which computation to run, so it must not reach
    the analysis layer or the cache key — the alternate table's key is the replaced view's own. It
    is therefore a field on this route's query model and not on
    :class:`~app.api.schemas.SeriesViewQuery`, which M1's drift test pins to ``SeriesView`` field
    for field and which is the *view* echo every analysis response carries.

    It cannot be a sibling ````Query()`` parameter either, and that is a fact about FastAPI rather
    than a preference: the request handler feeds every query key the route's parameters did not
    consume into the param model, so ``?both=true`` beside an unmodified ``SeriesViewQuery`` is an
    ``extra_forbidden`` 422 — the model sees a key it does not have. Extending the model is what
    makes one spelling of the view service both routes: inherited fields, inherited defaults, and
    ``to_view()`` still handing back the frozen dataclass.
    """

    both: bool = False


@router.get("/markets/{market_id}/episodes", response_model=EpisodesResponse)
def get_episodes(
    market_id: str,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    view: Annotated[EpisodesViewQuery, Query()],
) -> EpisodesResponse:
    """Return the crash episodes under the view's definition, oldest first.

    ``threshold``/``volatility_k`` say which of the two definitions fired, exactly one of them set.

    ``both=true`` additionally returns the **other** definition's table, so a client that offers a
    switch between the two can hold both without a second round trip. It costs a second pipeline
    run on the first call — ~330 ms on ``sp500`` (plan §2.5) — and nothing on a repeat, because the
    alternate is an ordinary request under a replaced view and therefore its own cache entry. That
    is why it is opt-in and defaults to ``False``: a caller that does not switch should not pay for
    it.

    **The alternate is a second analysis, not a locally rebuilt series.** The implementation runs
    ``run_analyze`` again under :func:`dataclasses.replace`'s ``crash=<the other kind>``, so the
    numbers are by construction the ones a standalone request for that definition returns. Calling
    ``episodes_for`` on a series rebuilt here would be cheaper and would duplicate ``run_analyze``'s
    five-step adjustment order — the exact hazard ``app.api.series._compose_curve`` documents and
    mitigates with a test, and not a second instance worth adding.

    The replaced view keeps ``crash_threshold`` and ``volatility_k`` unchanged, which is correct
    rather than sloppy: ``episodes_for`` resolves the threshold three ways (``volatility`` reads
    ``k``, a number is itself, ``None`` is the asset class' default) and both settings are carried
    by a view of either kind, so nothing needs rewriting for the other definition to be well posed.

    ``both`` is a field of this route's query model and **not** of
    :class:`~app.api.schemas.SeriesViewQuery` deliberately: it selects which payload to build, not
    which computation to run, so it must not reach the cache key. The alternate's key is the
    replaced view's own. :class:`EpisodesViewQuery`'s docstring records why a sibling query
    parameter cannot carry it.

    ``tnx`` is refused as data before either build — the pipeline's ``NotAnalysable`` and M2's 409.
    """
    require_entry(registry, market_id)
    resolved = view.to_view()
    primary = cached_analyze(registry, conn, cache, market_id, resolved)
    if not view.both:
        return EpisodesResponse.from_result(primary)
    alternate = cached_analyze(registry, conn, cache, market_id, _other_definition(resolved))
    return EpisodesResponse.from_result(primary, alternate=alternate)


@router.get("/markets/{market_id}/pace", response_model=PaceResponse)
def get_pace(
    market_id: str,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    view: Annotated[SeriesViewQuery, Query()],
) -> PaceResponse:
    """Return buy pace and sell urgency, each with its full why-breakdown.

    Every :class:`~app.analysis.pace.RuleInput` carries its ``value``, ``threshold``,
    ``comparison``, ``fired``, ``weight`` and ``known`` — the seven fields phase 7 needs to explain
    a band without re-deriving it — and the ``ResolvedThresholds`` the two reads were computed from
    is on the envelope, once, so a read and the set beside it cannot disagree (plan R7).

    The mapping is :meth:`~app.api.schemas.PaceResponse.from_result`'s, which refuses a result
    carrying no reads; ``run_analyze`` always fills them for an analysable series, so that refusal
    is unreachable here and stated rather than assumed. ``tnx`` is M2's 409: a yield is not a price,
    so no band is fabricated for it.
    """
    require_entry(registry, market_id)
    return PaceResponse.from_result(
        cached_analyze(registry, conn, cache, market_id, view.to_view())
    )


@router.post("/markets/{market_id}/backtest", response_model=BacktestResponse)
def post_backtest(
    market_id: str,
    body: BacktestIn,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
    view: Annotated[SeriesViewQuery, Query()],
) -> BacktestResponse:
    """Run one backtest over the view's series and return its curves, summary and terms.

    The view travels as query parameters like every other route's, because it is the same closed
    vocabulary and the same defaults; the body carries only what is specific to a backtest — the
    mode, its date, and the six terms. That split keeps one spelling of a view in the API and keeps
    the two genuinely different things (how to look at a series, what to do with money) from sharing
    a payload.

    The result always carries ``in_sample: true`` and the assumptions block, and its ``warnings``
    begin with the in-sample caveat — the analysis layer's ``BacktestResult`` guarantees all three
    (plan D13), and this route neither reorders nor filters them.

    A request the analysis layer refuses is a 422 with its own message: a ``lump_sum`` mode with no
    ``lump_sum_date``, a ``tax_rate`` that is not zero, a negative rate, an amount that is not
    positive. A ``lump_sum_date`` past the last observation and a ``start`` that leaves no month to
    contribute are refusals too, so both modes answer honestly rather than with a truncated run.

    The path's slug is checked before the body is used for anything, so an unknown market is a 404
    naming the registry's ids rather than a 422 about the terms.
    """
    require_entry(registry, market_id)
    request = body.to_request()
    result = cached_analyze(registry, conn, cache, market_id, view.to_view(), backtest=request)
    return BacktestResponse.from_result(result, request=request)


class BacktestIn(BaseModel):
    """The body of one backtest request: which mode, which date, and the terms it runs on.

    The seven terms mirror :class:`~app.analysis.backtest.BacktestAssumptions`' defaults exactly, so
    a body that names only its mode and date runs the honest no-cost plan the analysis layer would
    run — no ``None`` on a rate field, and no second set of defaults to keep in step.

    ``extra="forbid"`` is deliberate: a field this model does not have is a typo in a caller, and
    dropping it silently would answer a question nobody asked. It is the same stance every model in
    :mod:`app.api.schemas` takes.

    The floats are :data:`~app.api.schemas.FiniteQueryFloat`, so a ``NaN`` or an infinity in the
    body is a 422 whose locator names the field — the same treatment a query parameter gets, and a
    different one from the response alias's ``None`` normalisation, because a non-finite *request*
    is a caller error rather than a measurement that could not be taken.

    ``to_request`` builds the analysis layer's two value types and deliberately lets their own
    refusals escape as ``ValueError``: that is what makes a non-zero ``tax_rate`` answer with the
    sentence explaining why no tax is modelled, in the app's ``{"detail": ...}`` shape, instead of
    an echo of the request body (plan §2.2).
    """

    model_config = ConfigDict(extra="forbid")

    mode: BacktestMode
    start: dt.date | None = None
    lump_sum_date: dt.date | None = None
    monthly_amount: FiniteQueryFloat = 200.0
    lump_sum_amount: FiniteQueryFloat = 10_000.0
    fee_rate: FiniteQueryFloat = 0.0
    slippage_rate: FiniteQueryFloat = 0.0
    tax_rate: FiniteQueryFloat = 0.0
    cash_return: FiniteQueryFloat = 0.0
    fill: Literal["daily_close"] = "daily_close"

    def to_request(self) -> BacktestRequest:
        """Return the analysis layer's request, letting its refusals escape as ``ValueError``."""
        return BacktestRequest(
            mode=self.mode,
            assumptions=BacktestAssumptions(
                monthly_amount=self.monthly_amount,
                lump_sum_amount=self.lump_sum_amount,
                fee_rate=self.fee_rate,
                slippage_rate=self.slippage_rate,
                tax_rate=self.tax_rate,
                cash_return=self.cash_return,
                fill=self.fill,
            ),
            start=self.start,
            lump_sum_date=self.lump_sum_date,
        )


def _other_definition(view: SeriesView) -> SeriesView:
    """Return ``view`` with the crash definition swapped for the other one.

    Only ``crash`` moves: ``crash_threshold`` and ``volatility_k`` stay as the caller set them,
    because ``episodes_for`` reads whichever one the kind names and both are legal under either
    definition. A view that set only ``volatility_k`` therefore still reports the asset class'
    default threshold under the percentage branch, which is exactly what a standalone request with
    that view would report.
    """
    other: CrashKind = "percentage" if view.crash == "volatility" else "volatility"
    return dataclasses.replace(view, crash=other)
