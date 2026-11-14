"""The API's contract layer: one query model, one envelope mapping and a non-finite guard.

Every route phase 5 adds serialises through a model defined here, and this module exists so that
none of them can invent its own shape. Four rules hold across the whole file:

1. **One mapping from :class:`~app.analysis.settings.AnalysisResult` to the response envelope.**
   :func:`envelope` is the only place ``meta``, ``view``, ``warnings`` and the resolved thresholds
   are read off a result, and every payload model's ``from_result`` goes through it. A route that
   re-derived them could disagree with the CLI about which view produced a number, which is exactly
   what the analysis layer's ``AnalysisResult`` docstring says must not happen.

2. **One view vocabulary, imported.** :class:`SeriesViewQuery` is typed by the analysis layer's own
   ``Basis``/``Deflation``/``Currency``/``Axis``/``CrashKind`` literals, never by a second copy of
   them (plan D2). It carries all twelve of :class:`~app.analysis.settings.SeriesView`'s fields —
   eleven that change the numbers and ``axis``, which changes only the rendering — because the
   chart in phase 6 needs every one of them.

3. **One model for the query and for the echo.** The route parameter is
   ``Annotated[SeriesViewQuery, Query()]`` and the same model is the ``view`` field of every
   response, so the query default and the analysis default cannot drift apart: they are compared,
   field for field, in ``tests/test_api_schemas.py``.

4. **Every float leaving the process goes through the finite guard.** Starlette's
   ``JSONResponse.render`` calls ``json.dumps(..., allow_nan=False)``, so a single ``NaN`` or
   ``inf`` reaching a response is a ``ValueError`` inside the serialiser — a 500 with a traceback,
   on data the user cannot fix (plan §2.8). :data:`FiniteFloat` normalises a non-finite value to
   ``None`` as the model is built, so both ``model_dump()`` and ``model_dump_json()`` are incapable
   of carrying one: the second half matters because a route that dumps to a dict and hands it to
   ``JSONResponse`` bypasses pydantic's own serialiser entirely.

Nothing here validates a *view*. A refused ``start``/``end`` pair, a threshold outside ``(0, 1)``
or a ``k`` that is not positive stays the analysis layer's refusal (plan D1/D2), so the route and
the CLI refuse the same things in the same place and M2's handlers turn the ``ValueError`` into a
422. What a *type* can refuse — an outsider literal, a malformed date, a non-finite number in a
query string — is refused here, with a locator naming the parameter.

Later milestones extend this module rather than restating it: M2 adds the markets and health rows,
M5 the settings writes, M6 the masked key records (:class:`MaskedKeyOut`, :class:`KeysResponse` and
:class:`KeyTestOut`).
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.analysis.backtest import (
    BacktestAssumptions,
    BacktestMode,
    BacktestResult,
    BacktestSummary,
)
from app.analysis.cli import AnalysisPayload, BacktestRequest
from app.analysis.correlation import CrashTimeline, TimelineEntry
from app.analysis.episodes import (
    DEFAULT_CRASH_THRESHOLDS,
    DEFAULT_VOLATILITY_K,
    Episode,
)
from app.analysis.pace import (
    Comparison,
    PaceBand,
    PaceRead,
    RuleInput,
    RuleInputName,
    UrgencyBand,
    UrgencyRead,
)
from app.analysis.peaks import AllTimeHigh, PeakTroughRow
from app.analysis.rules import (
    ResolvedThresholds,
    RuleThresholdName,
    ThresholdSource,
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

if TYPE_CHECKING:  # pragma: no cover - annotations only, so app.ingest.cli is not a runtime dep
    from app.ingest.cli import HealthRow
    from app.ingest.registry import RegistryEntry

__all__ = [
    "EXCLUDED_SETTINGS_FIELDS",
    "AllTimeHighOut",
    "AnalysisEnvelope",
    "BacktestAssumptionsOut",
    "BacktestDefaultsOut",
    "BacktestResponse",
    "BacktestSummaryOut",
    "CompareResponse",
    "CompareViewQuery",
    "CorrelationMatrixOut",
    "CrashDefaultsOut",
    "CrashTimelineOut",
    "EpisodeOut",
    "EpisodesUnderDefinition",
    "FiniteFloat",
    "FiniteQueryFloat",
    "HealthResponse",
    "KeyTestOut",
    "KeysResponse",
    "MarketAddedOut",
    "MarketDetailResponse",
    "MarketIn",
    "MarketRow",
    "MarketsResponse",
    "MaskedKeyOut",
    "MetaOut",
    "OverlayCurveOut",
    "PaceBadge",
    "PaceResponse",
    "PeakTroughRowOut",
    "PeaksResponse",
    "RefreshPolicyOut",
    "RuleInputOut",
    "RuleReadOut",
    "SeriesHealthRow",
    "SeriesResponse",
    "SeriesViewQuery",
    "SettingsResponse",
    "StatsResponse",
    "ThresholdsOut",
    "ThresholdsResetOut",
    "ThresholdsWrittenOut",
    "TimelineEntryOut",
    "envelope",
]

# The three ``Settings`` fields a settings screen must never render: they are process wiring
# (where to listen, where the file lives), not tuning a person may change from a browser. Kept here
# rather than in the test so the exclusion is part of the contract and the test asserts against it.
EXCLUDED_SETTINGS_FIELDS: frozenset[str] = frozenset({"host", "port", "db_path"})


def _finite(value: float | None) -> float | None:
    """Return ``value`` when it is a finite number, and ``None`` when it is not.

    The response half of rule 4: ``NaN`` and both infinities become ``None``, because ``null`` is
    what "this statistic is not measurable" already means in every payload (``return_statistics``
    maps a non-finite latest value to ``None`` by construction), and ``None`` survives
    ``allow_nan=False``. ``None`` passes straight through.
    """
    if value is None:
        return None
    return value if math.isfinite(value) else None


def _require_finite(value: float) -> float:
    """Refuse a non-finite number, naming it — the query half of rule 4.

    A ``NaN`` in a *request* is a caller error rather than a missing measurement, so it is a 422
    naming the parameter instead of a silent ``None``: turning ``?crash_threshold=nan`` into "use
    the asset-class default" would answer a different question than the one asked.
    """
    if not math.isfinite(value):
        raise ValueError(f"must be a finite number, got {value!r}")
    return value


# The response alias: nullable, and a non-finite value becomes ``None``. ``AfterValidator`` rather
# than ``BeforeValidator`` so the value is already coerced to a ``float`` when the guard sees it —
# a ``BeforeValidator`` would be handed the raw ``str``/``None`` and ``math.isfinite`` would be a
# type error under mypy strict. Every float field of every response model uses this and nothing
# else; ``test_no_response_float_escapes_the_guard`` walks the models to prove it.
FiniteFloat = Annotated[float | None, AfterValidator(_finite)]

# The query alias: non-optional, and a non-finite value is refused. Two aliases because the two
# directions answer different questions (see ``_require_finite``), and because a query float is
# never "absent" — ``volatility_k`` always has a number, so making it nullable would push a
# ``None`` into a field the analysis layer requires.
FiniteQueryFloat = Annotated[float, AfterValidator(_require_finite)]

# ``strict=True`` is deliberately absent: values arrive from pandas as ``np.float64`` (and from a
# query string as ``str``), and strict float validation would turn every one of them into a 500.
# ``extra="forbid"`` is deliberate: a mapper that passes a field this model does not have should
# fail loudly rather than have it silently dropped. ``frozen=True`` matches the analysis layer's
# frozen-dataclass habit, so a handler cannot edit a payload on the way out.
_MODEL_CONFIG = ConfigDict(extra="forbid", frozen=True)


class _Model(BaseModel):
    """The base every model here subclasses, so one config governs the whole contract."""

    model_config = _MODEL_CONFIG


class SeriesViewQuery(_Model):
    """How a series is displayed and analysed, as one query-parameter bundle (plan §2.3, D2).

    One field per :class:`~app.analysis.settings.SeriesView` field, in the same order and with the
    same defaults, so the route's default view *is* the analysis layer's default view.
    ``tests/test_api_schemas.py`` compares both against ``SeriesView`` field for field, which is
    what stops a thirteenth setting from landing in the analysis layer and silently missing the
    query surface (phase 6's chart needs ``axis``, which is why all twelve are here).

    Every literal is the analysis layer's own — ``Basis``, ``Deflation``, ``Currency``, ``Axis``,
    ``CrashKind`` — so an outsider is a 422 whose ``loc`` names the parameter rather than a second
    vocabulary this module would have to keep in step.

    **No numeric bounds and no cross-field validator.** ``start > end``, a ``crash_threshold``
    outside ``(0, 1)`` and a non-positive ``volatility_k`` are the analysis layer's refusals, and
    duplicating them here would give the route and the CLI two places to disagree (plan D1/D2).
    What a *type* can refuse it refuses: an unknown literal, a malformed date, a non-finite number.

    :meth:`to_view` hands back the frozen dataclass, which is the cache key (plan D4, §2.4) — the
    model is a wire format and is never hashed.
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
    crash_threshold: FiniteQueryFloat | None = None  # None = the asset-class default
    volatility_k: FiniteQueryFloat = 1.5

    def to_view(self) -> SeriesView:
        """Return this request as the analysis layer's frozen view — the cache key, never this."""
        return SeriesView(
            basis=self.basis,
            deflation=self.deflation,
            currency=self.currency,
            start=self.start,
            end=self.end,
            rebase_at=self.rebase_at,
            moving_average=self.moving_average,
            smooth=self.smooth,
            axis=self.axis,
            crash=self.crash,
            crash_threshold=self.crash_threshold,
            volatility_k=self.volatility_k,
        )


def _view_out(view: SeriesView) -> SeriesViewQuery:
    """Map a resolved view onto the query model, field by field, so the echo cannot drift.

    Spelled out rather than ``model_validate(..., from_attributes=True)`` on purpose: each argument
    is type-checked against the literal it must be, so a change to a field's type in the analysis
    layer fails ``make typecheck`` here instead of surfacing as a serialisation surprise.
    """
    return SeriesViewQuery(
        basis=view.basis,
        deflation=view.deflation,
        currency=view.currency,
        start=view.start,
        end=view.end,
        rebase_at=view.rebase_at,
        moving_average=view.moving_average,
        smooth=view.smooth,
        axis=view.axis,
        crash=view.crash,
        crash_threshold=view.crash_threshold,
        volatility_k=view.volatility_k,
    )


class MetaOut(_Model):
    """What an analysed series is, mirroring :class:`~app.analysis.settings.SeriesMeta`."""

    id: str
    name: str
    asset_class: str
    measure: Measure
    currency: str

    @classmethod
    def from_meta(cls, meta: SeriesMeta) -> Self:
        """Map the analysis layer's metadata record onto its wire shape."""
        return cls(
            id=meta.id,
            name=meta.name,
            asset_class=meta.asset_class,
            measure=meta.measure,
            currency=meta.currency,
        )


class ThresholdsOut(_Model):
    """The 21 resolved rule thresholds and, for each, the scope that produced it.

    ``values`` is keyed by the closed :data:`~app.analysis.rules.RuleThresholdName` literal, so an
    unknown name is a validation error rather than a nineteenth threshold. ``sources`` names
    ``default``/``global``/``market``, which is what lets a settings screen say "0.2 (global)"
    without comparing anything to a default (plan D4, R7).
    """

    values: dict[RuleThresholdName, FiniteFloat]
    sources: dict[RuleThresholdName, ThresholdSource]

    @classmethod
    def from_resolved(cls, resolved: ResolvedThresholds) -> Self:
        """Snapshot a resolved set, so a later edit to the table cannot change a sent payload."""
        return cls(
            values=dict(resolved.values),
            sources=dict(resolved.sources),
        )


class AnalysisEnvelope(_Model):
    """The four things every analysis response carries beside its payload (plan §4.1).

    ``meta`` and ``view`` say which series and which settings produced the numbers, ``warnings``
    carries the pipeline's caveats (a CPI truncation, a stored flag, an unmeasurable rule input) and
    ``thresholds`` is the set the pace/urgency reads were computed from. Built by
    :func:`envelope` — never field by field in a route.

    The payload models *subclass* this and flatten it, because §4.1's contract puts these four at
    the top level of the response rather than under a nested ``envelope`` key.
    """

    meta: MetaOut
    view: SeriesViewQuery
    warnings: list[str]
    thresholds: ThresholdsOut | None = None


def envelope(result: AnalysisResult[AnalysisPayload]) -> AnalysisEnvelope:
    """Map one analysis result onto the envelope every analysis route shares.

    The single ``AnalysisResult`` → JSON mapping this module exists for: it reads ``meta``,
    ``view``, ``warnings`` and the payload's resolved thresholds, and nothing else. Typed to
    ``AnalysisResult[AnalysisPayload]`` rather than ``Any`` because every route in this phase goes
    through :func:`~app.analysis.cli.run_analyze` (plan D1), which is what makes the mapping a
    fact about this codebase instead of a hope about its callers.

    ``thresholds`` is ``None`` only when the payload carries none — a payload built without a rule
    read reports that it has no thresholds rather than a fabricated all-default set.
    """
    resolved = result.payload.thresholds
    return AnalysisEnvelope(
        meta=MetaOut.from_meta(result.meta),
        view=_view_out(result.view),
        warnings=list(result.warnings),
        thresholds=None if resolved is None else ThresholdsOut.from_resolved(resolved),
    )


class EpisodeOut(_Model):
    """One crash episode, mirroring :class:`~app.analysis.episodes.Episode`.

    ``recovery_date`` and ``trough_to_recovery_days`` are ``None`` for an episode still open at the
    end of the data — and they are ``None`` rather than dropped, so a reader can tell "not yet
    recovered" from "this field is not part of the payload" (the distinction ``Episode``'s own
    docstring makes).
    """

    peak_date: dt.date
    trough_date: dt.date
    recovery_date: dt.date | None
    depth: FiniteFloat
    peak_to_trough_days: int
    trough_to_recovery_days: int | None
    underwater_days: int
    recovered: bool

    @classmethod
    def from_episode(cls, episode: Episode) -> Self:
        """Map one episode record onto its wire shape."""
        return cls(
            peak_date=episode.peak_date,
            trough_date=episode.trough_date,
            recovery_date=episode.recovery_date,
            depth=episode.depth,
            peak_to_trough_days=episode.peak_to_trough_days,
            trough_to_recovery_days=episode.trough_to_recovery_days,
            underwater_days=episode.underwater_days,
            recovered=episode.recovered,
        )


class RuleInputOut(_Model):
    """One rule input's "why": the value, the threshold, the comparison and what it produced.

    All seven fields of :class:`~app.analysis.pace.RuleInput` travel, because they are the whole
    explanation a band rests on: a UI that shows a level without them is asking a reader to trust an
    arithmetic they cannot check (phase 7's requirement). ``value`` is ``None`` exactly when the
    input could not be measured at this date, which ``known`` restates as a bool — and an unknown
    input is ``fired=False`` rather than absent, because "unmeasurable" and "normal" are different
    facts.
    """

    name: RuleInputName
    value: FiniteFloat
    threshold: FiniteFloat
    comparison: Comparison
    fired: bool
    weight: int
    known: bool

    @classmethod
    def from_input(cls, rule_input: RuleInput) -> Self:
        """Map one evaluated rule input onto its wire shape."""
        return cls(
            name=rule_input.name,
            value=rule_input.value,
            threshold=rule_input.threshold,
            comparison=rule_input.comparison,
            fired=rule_input.fired,
            weight=rule_input.weight,
            known=rule_input.known,
        )


class RuleReadOut(_Model):
    """A pace *or* an urgency read — one model for both, because they are field-for-field twins.

    ``PaceRead`` and ``UrgencyRead`` differ only in their band vocabulary, so ``band`` is the union
    of the two closed literals and everything else is shared. Two models would be two places to add
    a field to, and the engines' twinship is what phase 4's docstring pins as deliberate.

    ``band`` is ``None`` exactly when nothing was measurable, and ``band_cut`` is ``None`` both for
    an unmeasurable read and for the bottom band (whose cut is the implicit ``-inf``) — ``band`` is
    what tells those apart. ``thresholds`` is deliberately *not* here: it belongs to the envelope,
    so the two reads and the echoed set cannot disagree.
    """

    band: PaceBand | UrgencyBand | None
    score: FiniteFloat
    inputs: list[RuleInputOut]
    band_cut: FiniteFloat
    as_of: dt.date
    warnings: list[str] = Field(default_factory=list)

    @classmethod
    def from_read(cls, read: PaceRead | UrgencyRead) -> Self:
        """Map either engine's read onto the shared wire shape."""
        return cls(
            band=read.band,
            score=read.score,
            inputs=[RuleInputOut.from_input(rule_input) for rule_input in read.inputs],
            band_cut=read.band_cut,
            as_of=read.as_of,
            warnings=list(read.warnings),
        )


class SeriesResponse(AnalysisEnvelope):
    """The adjusted series under a view, as one date axis and one value axis (plan §4.1).

    The two arrays are parallel and the dates are strictly ascending, both enforced here rather
    than trusted: a chart that receives a misaligned pair draws a lie, and a route that builds the
    pair from two different windows is the mistake this validator catches.

    **The curve is passed in, not derived.** ``AnalysisPayload`` carries the four summary fields
    (first/last date and level) but not the plotted point sequence, because the analysis layer is
    not extended in this phase. M3 composes the pair from the analysis layer's own functions and
    hands it to :meth:`from_result`; nothing here recomputes an adjustment, and there is no
    ``max_points`` or decimation here either — that is the chart's concern, in phase 6.
    """

    dates: list[dt.date]
    values: list[FiniteFloat]
    basis: Basis
    source_span: tuple[dt.date, dt.date]

    @model_validator(mode="after")
    def _check_curve(self) -> Self:
        """Refuse a curve whose two axes disagree in length or whose dates do not ascend."""
        if len(self.dates) != len(self.values):
            raise ValueError(
                "dates and values must be the same length, "
                f"got {len(self.dates)} and {len(self.values)}"
            )
        for earlier, later in itertools.pairwise(self.dates):
            if earlier >= later:
                raise ValueError(f"dates must be strictly ascending, got {earlier} then {later}")
        return self

    @classmethod
    def from_result(
        cls,
        result: AnalysisResult[AnalysisPayload],
        *,
        dates: Sequence[dt.date],
        values: Sequence[float | None],
        basis: Basis,
        source_span: tuple[dt.date, dt.date],
    ) -> Self:
        """Build the payload from the pipeline's result plus the curve the caller composed."""
        built = envelope(result)
        return cls(
            meta=built.meta,
            view=built.view,
            warnings=built.warnings,
            thresholds=built.thresholds,
            dates=list(dates),
            values=list(values),
            basis=basis,
            source_span=source_span,
        )


class StatsResponse(AnalysisEnvelope):
    """The 18-key statistics mapping under a view, with the window that produced it (plan §4.1).

    ``statistics`` is keyed by the closed ``Key`` literal so an unknown statistic is a validation
    error rather than a nineteenth entry, and the mapping's order is the pipeline's own — insertion
    order is the reading order the analysis layer fixed deliberately, so this model preserves it
    instead of sorting.

    ``first_date``/``last_date`` and the two levels describe the **windowed** series the numbers
    were computed over, which is not necessarily the span the episodes were found in. ``threshold``
    and ``volatility_k`` record which crash definition actually fired: exactly one is set, and a
    ``None`` threshold means the asset class' default was used rather than the caller's number. The
    overlay fields are ``None`` when the view asked for no moving average.
    """

    statistics: dict[Key, FiniteFloat]
    first_date: dt.date
    last_date: dt.date
    first_level: FiniteFloat
    last_level: FiniteFloat
    moving_average_level: FiniteFloat
    moving_average_gap: FiniteFloat
    threshold: FiniteFloat
    volatility_k: FiniteFloat

    @classmethod
    def from_result(cls, result: AnalysisResult[AnalysisPayload]) -> Self:
        """Build the payload from the pipeline's result — the numbers the CLI prints."""
        payload = result.payload
        built = envelope(result)
        return cls(
            meta=built.meta,
            view=built.view,
            warnings=built.warnings,
            thresholds=built.thresholds,
            statistics=dict(payload.statistics),
            first_date=payload.first_date,
            last_date=payload.last_date,
            first_level=payload.first_level,
            last_level=payload.last_level,
            moving_average_level=payload.moving_average_level,
            moving_average_gap=payload.moving_average_gap,
            threshold=payload.threshold,
            volatility_k=payload.volatility_k,
        )


class EpisodesUnderDefinition(_Model):
    """One crash definition's episode table, with the definition that produced it.

    The episode list and the ``threshold``/``volatility_k`` pair travel together because they are
    one answer: exactly one of the pair is set, and an episode row beside a definition it was not
    found under would be a lie a reader cannot detect. This is :class:`EpisodesResponse`'s own
    payload without the envelope, which is what lets one response carry two tables while the
    envelope — the series, the view, the warnings, the thresholds in force — stays once, describing
    the request rather than either table.

    ``from_result`` takes the result the *alternate* definition was computed under, so a caller
    cannot pair one table with the other definition's numbers by passing the wrong two arguments.
    """

    episodes: list[EpisodeOut]
    threshold: FiniteFloat
    volatility_k: FiniteFloat

    @classmethod
    def from_result(cls, result: AnalysisResult[AnalysisPayload]) -> Self:
        """Build one definition's table from the pipeline result computed under it."""
        payload = result.payload
        return cls(
            episodes=[EpisodeOut.from_episode(episode) for episode in payload.episodes],
            threshold=payload.threshold,
            volatility_k=payload.volatility_k,
        )


class EpisodesResponse(AnalysisEnvelope):
    """The episode table, oldest first, plus the definition that produced it (plan §4.1).

    ``threshold`` and ``volatility_k`` are the same pair :class:`StatsResponse` carries: exactly one
    is set, so a reader can always say which crash definition these episodes were found under.

    ``alternate`` is the *other* definition's table, present only when the request asked for both.
    It is a second entry rather than a second top-level field pair because the two definitions
    answer one question each and mixing their fields would make "which threshold produced these
    rows" unanswerable. The envelope around it stays once: ``view``, ``warnings`` and ``thresholds``
    describe the request's own view, and the alternate is derived from that view by replacing only
    the crash definition, so repeating them would invite the two copies to disagree.
    """

    episodes: list[EpisodeOut]
    threshold: FiniteFloat
    volatility_k: FiniteFloat
    alternate: EpisodesUnderDefinition | None = None

    @classmethod
    def from_result(
        cls,
        result: AnalysisResult[AnalysisPayload],
        *,
        alternate: AnalysisResult[AnalysisPayload] | None = None,
    ) -> Self:
        """Build the payload from the pipeline's result, preserving the episode order.

        ``alternate`` is the pipeline's result under the other crash definition — the route runs it
        as a second, separately cached analysis rather than deriving it here, so these episodes are
        the numbers a standalone request for that definition would return.
        """
        payload = result.payload
        built = envelope(result)
        return cls(
            meta=built.meta,
            view=built.view,
            warnings=built.warnings,
            thresholds=built.thresholds,
            episodes=[EpisodeOut.from_episode(episode) for episode in payload.episodes],
            threshold=payload.threshold,
            volatility_k=payload.volatility_k,
            alternate=None if alternate is None else EpisodesUnderDefinition.from_result(alternate),
        )


class AllTimeHighOut(_Model):
    """The highest observation, the date it was first made, and how long ago that was.

    Mirrors :class:`~app.analysis.peaks.AllTimeHigh`, field for field, because every one of the four
    is a fact the Peaks & crashes tab renders: a level with no date says nothing, and an age is what
    makes the level a statement about *now* rather than about a chart. ``date`` is the **earliest**
    observation that touched ``value`` and both ages run to the last observation rather than to
    today (``peaks.py``'s clauses 1 and 2), which is the analysis layer's rule and is not restated
    here.

    ``value`` is :data:`FiniteFloat`, so it is ``number | null`` on the wire even though
    :func:`~app.analysis.peaks.all_time_high` cannot emit a non-finite one — it reads a
    ``PriceSeries``, whose invariant is finite positive values. The consequence is for M2's mirrored
    TypeScript type: it must accept ``null`` on both ``value`` and ``PeakTroughRowOut``'s ``high``/
    ``low``, because the alias is what makes a ``NaN`` a ``null`` rather than a 500 (rule 4).
    """

    value: FiniteFloat
    date: dt.date
    age_days: int
    age_sessions: int

    @classmethod
    def from_high(cls, high: AllTimeHigh) -> Self:
        """Map the analysis layer's record onto its wire shape."""
        return cls(
            value=high.value,
            date=high.date,
            age_days=high.age_days,
            age_sessions=high.age_sessions,
        )


class PeakTroughRowOut(_Model):
    """One row of the peak/trough table: a window's high and low, each with the date it was made.

    Mirrors :class:`~app.analysis.peaks.PeakTroughRow`, field for field. ``window_start`` and
    ``window_end`` are **observation dates** from the series rather than the nominal window edges,
    so a row click can write them into a chart's ``start``/``end`` and land on a bar.

    ``high`` and ``low`` are :data:`FiniteFloat` — ``number | null`` on the wire — for the same
    reason as :class:`AllTimeHighOut`'s ``value``, and for the same M2 consequence.
    """

    window_start: dt.date
    window_end: dt.date
    high: FiniteFloat
    high_date: dt.date
    low: FiniteFloat
    low_date: dt.date

    @classmethod
    def from_row(cls, row: PeakTroughRow) -> Self:
        """Map one table row onto its wire shape."""
        return cls(
            window_start=row.window_start,
            window_end=row.window_end,
            high=row.high,
            high_date=row.high_date,
            low=row.low,
            low_date=row.low_date,
        )


class PeaksResponse(AnalysisEnvelope):
    """The all-time high and the peak/trough table over a documented window (plan §4.1, D1).

    ``window_years`` states the width :func:`~app.analysis.peaks.peak_trough_table` was asked for,
    so the tab's caption can say which window the rows describe without a second constant kept in
    step on the client. It is a payload field rather than a hidden default on purpose: D2 makes the
    width a module constant, and a payload that names it turns a later change into a visible one.

    **The high and the rows are computed on the composed curve**, not on the stored series: the
    route hands :func:`~app.api.series.compose_curve`'s output to ``peaks.py``, so a view carrying
    ``start``/``end`` reports the high *of that window* and a view carrying ``smooth`` reports the
    table over the smoothed curve. That is ``peaks.py``'s clause 5 taken at its word, and it is what
    makes this payload agree with the chart drawn beside it. ``peak_trough`` is an empty list —
    never ``null`` and never a partial row — when the curve holds no full window (clause 3).

    ``_check_rows`` refuses a row set whose dates contradict their own window, or whose windows do
    not ascend: both are comparisons over non-nullable dates, so they can be made unconditionally.
    ``high >= low`` is deliberately **not** checked here — both are the nullable alias, so the
    comparison would be a conditional that reads as assurance it does not give. ``test_api_peaks``
    owns that assertion, on real payloads where both values are present.
    """

    window_years: int
    all_time_high: AllTimeHighOut
    peak_trough: list[PeakTroughRowOut]

    @model_validator(mode="after")
    def _check_rows(self) -> Self:
        """Refuse a row whose dates fall outside its own window, or windows that do not ascend."""
        for row in self.peak_trough:
            if not row.window_start <= row.high_date <= row.window_end:
                raise ValueError(
                    f"high_date {row.high_date} falls outside {row.window_start}..{row.window_end}"
                )
            if not row.window_start <= row.low_date <= row.window_end:
                raise ValueError(
                    f"low_date {row.low_date} falls outside {row.window_start}..{row.window_end}"
                )
        for earlier, later in itertools.pairwise(self.peak_trough):
            if earlier.window_end >= later.window_end:
                raise ValueError(
                    "peak_trough windows must ascend, got window_end "
                    f"{earlier.window_end} then {later.window_end}"
                )
        return self

    @classmethod
    def from_result(
        cls,
        result: AnalysisResult[AnalysisPayload],
        *,
        high: AllTimeHigh,
        peak_trough: Sequence[PeakTroughRow],
        window_years: int,
    ) -> Self:
        """Build the payload from the pipeline's result plus the two records a caller computed."""
        built = envelope(result)
        return cls(
            meta=built.meta,
            view=built.view,
            warnings=built.warnings,
            thresholds=built.thresholds,
            window_years=window_years,
            all_time_high=AllTimeHighOut.from_high(high),
            peak_trough=[PeakTroughRowOut.from_row(row) for row in peak_trough],
        )


class CompareViewQuery(SeriesViewQuery):
    """The compare route's query bundle: every view setting, plus *which* series to compare.

    ``markets`` selects **which series**, not **how a series is looked at**, so it must not reach
    :class:`~app.analysis.settings.SeriesView` or a cache key: adding a thirteenth view field would
    break ``view_contract.json`` for something that is not a way of looking at a series (plan D5,
    §2.1). It is therefore a field on this route's query model and not on
    :class:`SeriesViewQuery`, which M1's drift test pins to ``SeriesView`` field for field and which
    is the *view* echo every analysis response carries.

    It cannot be a sibling ``Query()`` parameter beside an unmodified ``SeriesViewQuery`` either,
    for the reason :class:`~app.api.rules.EpisodesViewQuery`'s docstring records: FastAPI feeds
    every
    query key the route's other parameters did not consume into the param model, and
    ``extra="forbid"`` turns that into a 422 on *every* call. Extending the model is what makes one
    spelling of the view service both routes.

    **Both spellings of the list are one request.** The milestone says "repeatable"
    (``?markets=a&markets=b``) and plan D5 and the Compare screen spell it
    ``?markets=a,b,c``; the validator below splits each element on commas and strips whitespace, so
    a client may use either without this route knowing which. There is no default, so a request
    that names no market at all is FastAPI's own 422 naming the parameter.
    """

    markets: list[str]

    @field_validator("markets", mode="before")
    @classmethod
    def _split_each_element(cls, value: object) -> object:
        """Split comma-separated elements and drop the empties a stray separator leaves behind.

        An empty element is a client artefact rather than a market id — ``?markets=sp500,`` names
        one market, and answering "unknown series ''" for the trailing comma would be a 404 about
        something nobody asked for. Dropping them here also means the route's minimum-count check
        sees the list the caller meant.
        """
        if isinstance(value, str):
            elements: list[object] = [value]
        elif isinstance(value, (list, tuple)):
            elements = list(value)
        else:
            return value
        if not all(isinstance(element, str) for element in elements):
            return value
        split = [
            part.strip() for element in elements for part in str(element).split(",") if part.strip()
        ]
        return split


class OverlayCurveOut(_Model):
    """One market's curve for the overlay: a date axis and a parallel value axis.

    Each market keeps **its own dates** (plan D6): the overlay is a picture, and an inner join of
    three markets' calendars would draw a line through bars no single market holds. The correlation
    matrix is the paired statistic and pays for the inner join — which is why
    :class:`CorrelationMatrixOut` carries ``paired_count`` and this model carries none.

    The two arrays are enforced parallel and strictly ascending here rather than trusted, exactly as
    :meth:`SeriesResponse._check_curve` does and for the same reason: a chart handed a misaligned
    pair draws a lie. ``values`` is :data:`FiniteFloat`, so a curve is incapable of carrying a
    ``NaN`` into ``json.dumps(..., allow_nan=False)``.
    """

    series_id: str
    dates: list[dt.date]
    values: list[FiniteFloat]

    @model_validator(mode="after")
    def _check_curve(self) -> Self:
        """Refuse a curve whose two axes disagree in length or whose dates do not ascend."""
        if len(self.dates) != len(self.values):
            raise ValueError(
                f"{self.series_id}: dates and values must be the same length, "
                f"got {len(self.dates)} and {len(self.values)}"
            )
        for earlier, later in itertools.pairwise(self.dates):
            if earlier >= later:
                raise ValueError(
                    f"{self.series_id}: dates must be strictly ascending, "
                    f"got {earlier} then {later}"
                )
        return self


class CorrelationMatrixOut(_Model):
    """The pairwise Pearson matrix, its paired count and the two warning tuples (plan §4.1, D6).

    **Over levels, not returns.** The number is Pearson's r on the **aligned levels**, which is what
    plan §8.1 pins with ``[0, 1, 0, 1]`` against ``[0, 0, 1, 1]`` giving exactly ``0.0``; two series
    that merely trend upwards over one window correlate strongly without moving together, so a cell
    describes two paths and is never evidence of a common driver. The Compare screen must repeat
    that caveat (plan R6), and it is stated here because it cannot be read off a single number.

    ``series`` is the request's ids in request order, and ``cells[i][j]`` pairs ``series[i]`` with
    ``series[j]``. ``_check_matrix`` refuses anything but a square, exactly symmetric frame —
    ``matrix.equals(matrix.T)`` on the analysis layer's side, identity here — because a matrix whose
    two readings of one pair disagreed would be two answers to one question. **An unmeasurable pair
    is ``null``, never ``0.0``**: :data:`FiniteFloat` maps the analysis layer's ``NaN`` to ``None``,
    and ``0.0`` would read as "uncorrelated", which is a different and confident claim.

    ``paired_count`` is :attr:`~app.analysis.correlation.AlignedSeries.paired_count` — the number of
    observations **every** series shares, measured on the full overlap **before** the view's window
    narrows which rows the statistic sees. It is the headline honesty number of decision 1, and the
    window's own row count is visible as the matrix's size only to a caller who has the axis; the
    two warning tuples say which series paid for the join (``overlap_warnings``) and whether rows
    were dropped for a non-finite value (``incomplete_warnings``).
    """

    series: list[str]
    cells: list[list[FiniteFloat]]
    paired_count: int
    overlap_warnings: list[str]
    incomplete_warnings: list[str]
    window_start: dt.date | None = None
    window_end: dt.date | None = None

    @model_validator(mode="after")
    def _check_matrix(self) -> Self:
        """Refuse a frame that is not square, or one whose two readings of a pair disagree."""
        size = len(self.series)
        for row_index, row in enumerate(self.cells):
            if len(row) != size:
                raise ValueError(
                    f"correlation row {row_index} holds {len(row)} cell(s) for {size} series"
                )
        if len(self.cells) != size:
            raise ValueError(
                f"the correlation matrix holds {len(self.cells)} row(s) for {size} series"
            )
        for row_index in range(size):
            for column_index in range(row_index, size):
                left = self.cells[row_index][column_index]
                right = self.cells[column_index][row_index]
                if left != right:
                    raise ValueError(
                        "the correlation matrix must be symmetric, got "
                        f"{left!r} at ({row_index}, {column_index}) and {right!r} at "
                        f"({column_index}, {row_index})"
                    )
        return self


class TimelineEntryOut(_Model):
    """One crash episode on the shared timeline: which market, and the episode itself.

    The episode is :class:`EpisodeOut` unchanged rather than a second flattening of the eight fields
    — one mapping from :class:`~app.analysis.episodes.Episode` onto the wire, so ``depth`` keeps
    whichever alias ``EpisodeOut`` gives it and the finite-float guard is never restated. The dates
    are **that market's own observation dates** (plan D6, correlation decision 5): a timeline
    deliberately does not inner-join, so a peak on a date no other market traded is still reported
    on that date.
    """

    series_id: str
    episode: EpisodeOut

    @classmethod
    def from_entry(cls, entry: TimelineEntry) -> Self:
        """Map one analysis-layer timeline entry onto its wire shape."""
        return cls(series_id=entry.series_id, episode=EpisodeOut.from_episode(entry.episode))


class CrashTimelineOut(_Model):
    """Every market's crash episodes on one axis, with the axis stated (plan §4.1, D6).

    ``start`` and ``end`` are the **union** of the markets' own spans, clipped to the view's window
    — not the intersection, so the S&P's 1929 is visible beside bitcoin's 2014. Both are ``None``
    exactly when no observation of any series falls inside the window, an empty axis with empty
    ``entries``, so a reader can tell "nothing here" from "a one-day axis".

    ``warnings`` names every series whose own span does not cover the axis, which is what stops a
    timeline mixing 1929 and 2014 from implying the short series was quietly complete. ``entries``
    ascends by ``peak_date``; episodes sharing a peak date keep the request's market order, the only
    stable tie-break available without inventing one.
    """

    start: dt.date | None
    end: dt.date | None
    entries: list[TimelineEntryOut]
    warnings: list[str]

    @classmethod
    def from_timeline(cls, timeline: CrashTimeline) -> Self:
        """Map the analysis layer's timeline onto its wire shape, order preserved."""
        return cls(
            start=timeline.start,
            end=timeline.end,
            entries=[TimelineEntryOut.from_entry(entry) for entry in timeline.entries],
            warnings=list(timeline.warnings),
        )


class CompareResponse(_Model):
    """Three markets' worth of answer in one payload: overlay, matrix and timeline (plan §4.1, D1).

    **Not** an :class:`AnalysisEnvelope` subclass, and deliberately: ``meta``, ``view`` and
    ``thresholds`` are facts about *one* series, and there are N here. ``markets`` is the resolved
    request order instead, so the three payloads can be read against one list, and ``view`` is the
    view echo every other analysis response carries — no ``thresholds``, because this route reads no
    rule thresholds and inventing an all-default set would report a resolved table nothing used.

    Two facts the docstrings above establish and this one restates because a reader may start here:

    * **This payload is uncached** (plan §2.1, R3). :func:`~app.api.cache.cached_analyze`'s key
      carries one series id and :meth:`~app.api.cache.AnalysisCache.invalidate` is per series, so a
      multi-series answer has no key in that shape and inventing a second key type is a cache
      redesign no milestone here owns. Every compare request re-reads each market's observations.
    * **The matrix is over levels, not returns** (correlation decision 2, plan R6), and its
      ``paired_count``/warnings describe an inner join the overlay does not use.
    """

    view: SeriesViewQuery
    markets: list[str]
    overlay: list[OverlayCurveOut]
    correlation: CorrelationMatrixOut
    timeline: CrashTimelineOut


class PaceResponse(AnalysisEnvelope):
    """Buy pace and sell urgency, each with its full "why" breakdown (plan §4.1).

    Both reads travel with every input's value, threshold, comparison, fired flag and weight, so a
    client can explain a band without re-deriving it. The thresholds they were computed from are on
    the envelope, once, so the two reads and the echoed set cannot disagree (plan R7).
    """

    pace: RuleReadOut
    urgency: RuleReadOut

    @classmethod
    def from_result(cls, result: AnalysisResult[AnalysisPayload]) -> Self:
        """Build the payload from the pipeline's result, refusing a result with no reads."""
        payload = result.payload
        if payload.pace is None or payload.urgency is None:
            raise ValueError(
                f"{result.meta.id}: the analysis result carries no pace/urgency read, so it cannot "
                "answer a pace response"
            )
        built = envelope(result)
        return cls(
            meta=built.meta,
            view=built.view,
            warnings=built.warnings,
            thresholds=built.thresholds,
            pace=RuleReadOut.from_read(payload.pace),
            urgency=RuleReadOut.from_read(payload.urgency),
        )


class BacktestAssumptionsOut(_Model):
    """The terms a backtest ran on, mirrored from ``BacktestAssumptions`` (plan §6.4).

    Every default is the honest one — no fee, no slippage, cash at 0 %, no tax — and the echoed
    block is what lets a reader see that rather than infer it. ``fill`` restates the analysis
    layer's inline ``Literal["daily_close"]``: it is not one of the five view vocabularies D2 is
    about, and a plain ``str`` here would let a typo through.

    Since M4 this model serves two callers: a run's echoed terms, and — inside
    :class:`SettingsResponse` — the *stored* defaults, which are the terms the next run would start
    from. Both are built by :meth:`from_assumptions` from an explicit
    :class:`~app.analysis.backtest.BacktestAssumptions`, so the block still cannot invent a number:
    the route decides whether that record is stored or the analysis layer's own.
    """

    monthly_amount: FiniteFloat
    lump_sum_amount: FiniteFloat
    fee_rate: FiniteFloat
    slippage_rate: FiniteFloat
    tax_rate: FiniteFloat
    cash_return: FiniteFloat
    fill: Literal["daily_close"]

    @classmethod
    def from_assumptions(cls, assumptions: BacktestAssumptions) -> Self:
        """Map the analysis layer's assumptions record onto its wire shape."""
        return cls(
            monthly_amount=assumptions.monthly_amount,
            lump_sum_amount=assumptions.lump_sum_amount,
            fee_rate=assumptions.fee_rate,
            slippage_rate=assumptions.slippage_rate,
            tax_rate=assumptions.tax_rate,
            cash_return=assumptions.cash_return,
            fill=assumptions.fill,
        )


class BacktestSummaryOut(_Model):
    """One plan's numbers beside the baseline's, field for field, mirrored from ``BacktestSummary``.

    Every rule-side field keeps its ``baseline_`` twin so a renderer never has to fetch the second
    result, and ``cash_value``/``invested_value`` are the split of ``final_value`` at the last
    observation — on a contributions run a non-zero cash balance is budget-matching working.
    """

    final_value: FiniteFloat
    baseline_final_value: FiniteFloat
    total_contributed: FiniteFloat
    baseline_total_contributed: FiniteFloat
    money_weighted_return: FiniteFloat
    baseline_money_weighted_return: FiniteFloat
    max_drawdown: FiniteFloat
    baseline_max_drawdown: FiniteFloat
    time_in_market: FiniteFloat
    baseline_time_in_market: FiniteFloat
    rule_moves: int
    cash_value: FiniteFloat
    invested_value: FiniteFloat

    @classmethod
    def from_summary(cls, summary: BacktestSummary) -> Self:
        """Map the analysis layer's summary record onto its wire shape."""
        return cls(
            final_value=summary.final_value,
            baseline_final_value=summary.baseline_final_value,
            total_contributed=summary.total_contributed,
            baseline_total_contributed=summary.baseline_total_contributed,
            money_weighted_return=summary.money_weighted_return,
            baseline_money_weighted_return=summary.baseline_money_weighted_return,
            max_drawdown=summary.max_drawdown,
            baseline_max_drawdown=summary.baseline_max_drawdown,
            time_in_market=summary.time_in_market,
            baseline_time_in_market=summary.baseline_time_in_market,
            rule_moves=summary.rule_moves,
            cash_value=summary.cash_value,
            invested_value=summary.invested_value,
        )


class BacktestResponse(AnalysisEnvelope):
    """One backtest: its terms, its two curves and the summary that compares them (plan §4.1).

    ``in_sample`` is a **non-nullable** bool and always ``True``: a backtest reads the rule off the
    history it then measures, and a field that could be ``None`` or missing would let a client drop
    the label the analysis layer calls non-negotiable (plan D13). The caveat is also first in
    ``warnings``, as text, so it survives a client that only prints strings.

    The two curves share one ``dates`` axis and are carried as parallel ``rule_values`` and
    ``baseline_values`` rather than as 24 833 ``[date, value]`` pairs — a third of the payload for
    the same information, on the response §2.5 already measures at 792 KiB.
    """

    mode: BacktestMode
    in_sample: bool
    assumptions: BacktestAssumptionsOut
    summary: BacktestSummaryOut
    dates: list[dt.date]
    rule_values: list[FiniteFloat]
    baseline_values: list[FiniteFloat]

    @model_validator(mode="after")
    def _check_curves(self) -> Self:
        """Refuse three axes that do not line up, which no chart could draw honestly."""
        lengths = (len(self.dates), len(self.rule_values), len(self.baseline_values))
        if len(set(lengths)) != 1:
            raise ValueError(
                "dates, rule_values and baseline_values must be the same length, "
                f"got {lengths[0]}, {lengths[1]} and {lengths[2]}"
            )
        for earlier, later in itertools.pairwise(self.dates):
            if earlier >= later:
                raise ValueError(f"dates must be strictly ascending, got {earlier} then {later}")
        return self

    @classmethod
    def from_result(
        cls,
        result: AnalysisResult[AnalysisPayload],
        *,
        request: BacktestRequest,
    ) -> Self:
        """Build the payload from the pipeline's result, which must carry the run's backtest.

        ``request`` is read for nothing but the refusal message: the *mode* comes from the result,
        because only the result can say what actually ran.
        """
        payload = result.payload
        backtest = payload.backtest
        if backtest is None:
            raise ValueError(
                f"{result.meta.id}: the analysis result carries no {request.mode} backtest, so it "
                "cannot answer a backtest response"
            )
        built = envelope(result)
        return cls(
            meta=built.meta,
            view=built.view,
            warnings=built.warnings,
            thresholds=built.thresholds,
            mode=backtest.mode,
            in_sample=backtest.in_sample,
            assumptions=BacktestAssumptionsOut.from_assumptions(backtest.assumptions),
            summary=BacktestSummaryOut.from_summary(backtest.summary),
            dates=_curve_dates(backtest),
            rule_values=[float(value) for value in backtest.rule_curve.to_numpy()],
            baseline_values=[float(value) for value in backtest.baseline_curve.to_numpy()],
        )


def _curve_dates(backtest: BacktestResult) -> list[dt.date]:
    """Return one backtest curve's index as plain dates, the axis both curves share."""
    return [timestamp.date() for timestamp in backtest.rule_curve.index]


class SeriesHealthRow(_Model):
    """One series' stored health, with the same keys :meth:`HealthRow.as_dict` already emits.

    The key set is mirrored deliberately rather than renamed: M2 maps
    :func:`~app.ingest.cli.collect_health`'s existing left join straight into this model, so a
    series that never landed is still a row with ``health``-shaped ``None``s instead of vanishing
    from the list. ``first``/``last`` are dates here rather than the stored ISO strings, so the
    JSON carries the same text the CLI's JSON does without a second formatting step.
    """

    slug: str
    name: str
    source: str | None
    rows: int | None
    first: dt.date | None
    last: dt.date | None
    gap_count: int | None
    worst_gap_days: int | None
    basis: str | None
    measure: str
    currency: str
    last_refresh_at: dt.datetime | None
    last_refresh_status: str | None
    flags: list[str] = Field(default_factory=list)

    @classmethod
    def from_health_row(cls, row: HealthRow) -> Self:
        """Map one ``collect_health`` row through :meth:`HealthRow.as_dict` — its JSON shape.

        ``model_validate`` on the dict rather than thirteen keyword arguments: the mapping already
        exists and ``tests/test_api_schemas.py`` already pins its key set against this model's, so
        going through it means the two cannot drift without a test failing. The stored ISO strings
        are re-parsed to ``date``/``datetime`` — pydantic's own coercion, in the direction the types
        want, so the wire form is the same text the CLI's JSON emits.
        """
        return cls.model_validate(row.as_dict())


class HealthResponse(_Model):
    """What the process knows about itself and its data (plan §4.1, §2.6).

    ``status`` is **first** and defaults to ``"ok"``, because ``tests/test_health.py`` pins
    ``{"status": "ok"}`` as the endpoint's oldest contract and the richer payload must not break it.
    Everything else is additive: ``as_of`` is the newest bar any series holds, ``stale`` says
    whether any series is behind its tolerance, ``offline`` whether the process may fetch at all,
    ``stale_series``/``unlanded_series`` are the counts behind that verdict, and
    ``refresh_in_progress`` reports a run this process started (plan D10).
    """

    status: str = "ok"
    as_of: dt.date | None = None
    stale: bool = False
    offline: bool = False
    stale_series: int = 0
    unlanded_series: int = 0
    refresh_in_progress: bool = False
    series: list[SeriesHealthRow] = Field(default_factory=list)


class PaceBadge(_Model):
    """The left rail's small buy-pace badge, and the date it was read at (plan §4.1, Q7).

    Three fields and no more: the band, the score behind it and the observation date, which is what
    a rail cell has room for. The full "why" breakdown — every :class:`RuleInputOut` — is
    ``GET /api/markets/{id}/pace``'s payload (M4), and repeating it here would put twenty copies of
    four rule inputs on every rail load.

    Every field is nullable for the same reason ``PaceRead``'s are: a series with too little history
    has an unmeasurable read rather than a fabricated ``very_slow``, and a series this build refuses
    to analyse at all (a ``measure: yield`` context series) has **no** badge at all — which the
    enclosing ``badge: PaceBadge | None`` expresses. The two states are different: "measured, and
    nothing was known" against "not measured, by construction".
    """

    band: PaceBand | None
    score: FiniteFloat
    as_of: dt.date | None


class MarketRow(_Model):
    """One market as the rail lists it: registry metadata, its stored health and its pace badge.

    **Registry first, storage second.** ``id``/``name``/``asset_class``/``measure``/``currency``/
    ``note``/``min_years``/``is_context`` come from the curated registry and exist whether or not a
    bar was ever stored, which is what makes this route answerable before the first ingest. The
    stored half — ``health`` — is ``None`` for a series that never landed, and it is ``None`` rather
    than absent so a reader can tell "not ingested" from "not part of the payload" (the distinction
    ``EpisodeOut``'s docstring makes).

    ``flags`` sits at the top level *as well as* inside ``health`` for one concrete reason:
    ``series_health.source`` is ``NOT NULL``, so a series that has never landed has no health row —
    but it still earns ``unverified`` and ``all_sources_failed``, and those flags are the only
    record of the attempt (see ``refresh._report_failure``). Burying them inside a ``None`` would
    hide the one thing an operator most needs to see.

    ``badge`` is ``None`` exactly when the series cannot be analysed — the yield context series —
    and not when it merely has no data yet, which is the unmeasurable read with ``band: null``.
    """

    id: str
    name: str
    asset_class: str
    measure: Measure
    currency: str
    note: str
    min_years: int | None
    is_context: bool
    priority: list[str]
    basis_hint: Basis | None
    health: SeriesHealthRow | None
    flags: list[str] = Field(default_factory=list)
    badge: PaceBadge | None = None

    @classmethod
    def from_entry(
        cls,
        entry: RegistryEntry,
        *,
        row: HealthRow,
        badge: PaceBadge | None = None,
    ) -> Self:
        """Map one registry entry plus its joined health row onto this model.

        ``row`` is the :class:`~app.ingest.cli.HealthRow` ``collect_health`` produced for this
        entry, so the left join's verdict — a registry entry with a stored health record or without
        one — arrives here already decided and this method never re-queries anything.
        """
        return cls(
            id=entry.id,
            name=entry.name,
            asset_class=entry.asset_class,
            measure=entry.measure,
            currency=entry.currency,
            note=entry.note,
            min_years=entry.min_years,
            is_context=entry.is_context,
            priority=list(entry.priority),
            basis_hint=entry.basis_hint,
            health=None if row.health is None else SeriesHealthRow.from_health_row(row),
            flags=list(row.flags),
            badge=badge,
        )


class MarketsResponse(_Model):
    """Every registry entry, in registry order — the rail's whole payload (plan §4.1).

    ``markets`` is the entry list rather than a mapping keyed by id: registry order *is* the
    reading order the curated file fixes, and a JSON object would lose it. There is no
    ``symbols`` field anywhere in this payload: §4.1 does not ask for it and the symbol map is
    fetch-time wiring, not something a screen shows.
    """

    markets: list[MarketRow]


class MarketDetailResponse(MarketRow):
    """One market: the rail row plus the two facts only a single series is worth asking for.

    ``source_span`` is the span of the stored bars *before* any view window, read off the health
    record's ``first``/``last`` rather than by re-scanning ``observations`` — the two are the same
    values (``validate_series`` measured them from the stored rows) and one of them is already in
    the payload. It is ``None`` when no bar has landed, which is also when ``health`` is ``None``.

    ``min_years``/``priority`` are inherited from :class:`MarketRow` — §4.1 lists both for this
    route, and flattening rather than nesting keeps the detail payload the row plus two fields
    instead of the row under a ``market`` key.
    """

    source_span: tuple[dt.date, dt.date] | None


class MarketIn(BaseModel):
    """One market a person submitted, as the wire carries it — deliberately not validated here.

    **Every value rule is the registry's, and that is the whole point.** :func:`entry_problems` in
    :mod:`app.ingest.registry` decides whether an entry is usable, so a market typed into the add
    form and a market hand-edited into ``registry.yaml`` cannot disagree about what is legal. This
    model therefore uses the *widest* JSON type for every field — ``str`` rather than a closed
    literal, ``dict``/``list`` rather than a narrowed shape — so that one submission reports
    **every** defect at once instead of stopping at the first field pydantic dislikes. A second,
    narrower vocabulary here would be a second place to keep in step, which is exactly what the
    plan's D4 refuses.

    ``extra="forbid"`` is the stance every request model in this codebase takes: a field the server
    does not know is a typo, and dropping it silently would accept a submission that means
    something other than what it says.

    Two defaults, from plan D12, and both are the curated file's own: ``min_years: 15`` (the
    description's long-horizon floor for a curated market, and a *flag* rather than a refusal — a
    short series lands with ``short_history``) and ``priority: [yahoo, bundled]`` (what all 21
    curated entries carry, so an added market is fetched by the same route as a curated one).
    ``min_years`` defaults to 15 rather than being required, so the refusal for a non-crypto entry
    without it is reachable only by submitting an explicit ``null``; ``crypto`` is the class that
    may leave it null, exactly as the registry file allows.

    ``note`` is **required**: it is a ``REQUIRED_KEYS`` member of a registry entry, and "the note
    must not repeat the name" needs one to exist. A server-composed default sentence would invent
    prose on the person's behalf and could still trip the length rule on a long name.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    asset_class: str
    measure: str = "price"
    currency: str
    symbols: dict[str, str]
    note: str
    basis_hint: str | None = None
    min_years: int | None = 15
    priority: list[str] = Field(default_factory=lambda: ["yahoo", "bundled"])


class MarketAddedOut(_Model):
    """What a successful add answers: the new row, and the refresh run it handed the fetch to.

    ``market`` is a whole :class:`MarketRow` — **not** the fields flattened in — so it is
    byte-identical to one element of ``GET /api/markets`` and a client can drop it straight into
    the rail it already has. Nesting is what makes that true; a flattened copy would be a second
    row shape that could drift from the list's.

    ``health`` on that row is ``null`` by construction: nothing has been fetched when the 201 is
    written, and the run that will fetch is on its own thread. ``run_id``/``status`` are
    :class:`~app.api.refresh.RefreshStartedOut`'s two fields, so the caller polls
    ``GET /api/refresh/{run_id}`` with a value it was handed rather than one it guessed — and only
    after that run closes does ``flags`` deterministically read ``unverified`` +
    ``all_sources_failed`` for a ticker no source could answer for.
    """

    market: MarketRow
    run_id: int
    status: str


class RefreshPolicyOut(_Model):
    """The refresh knobs a person may tune — not where the process listens or where the file is.

    The names are :class:`~app.config.Settings`' own minus :data:`EXCLUDED_SETTINGS_FIELDS`, so the
    payload and the configuration cannot drift: a knob added to ``Settings`` and missed here fails a
    test that compares the two name sets.
    """

    offline: bool
    refresh_ttl_hours: int
    gap_tolerance_days: int
    extreme_move_pct: FiniteFloat
    source_min_interval_s: FiniteFloat


def _default_crash_thresholds() -> dict[str, float | None]:
    """Return the per-asset-class crash defaults as this payload carries them.

    A named function rather than ``dict(DEFAULT_CRASH_THRESHOLDS)`` inline because the field's value
    type is the nullable alias: the loop states that widening once, instead of asking mypy to widen
    an invariant ``dict[str, float]`` into ``dict[str, float | None]``.
    """
    values: dict[str, float | None] = {}
    for asset_class, threshold in DEFAULT_CRASH_THRESHOLDS.items():
        values[asset_class] = threshold
    return values


class CrashDefaultsOut(_Model):
    """The per-asset-class crash defaults and the volatility multiplier (plan §6.4).

    The values are not restated here: they are :mod:`app.analysis.episodes`' own constants, and
    defaulting the fields from them is what keeps a settings screen showing the numbers the analysis
    layer actually uses. Unlike :class:`BacktestAssumptionsOut` — which echoes terms a run applied
    and so may not invent any — a *default* block is exactly what this payload is for.
    """

    thresholds: dict[str, FiniteFloat] = Field(default_factory=_default_crash_thresholds)
    volatility_k: FiniteFloat = DEFAULT_VOLATILITY_K


class MaskedKeyOut(_Model):
    """A stored provider key as it may be *shown*: a provider, a mask and its provenance.

    There is no field for the key itself and there will not be one (plan D5, §6 V1). ``used_by``
    names the registry entries the provider currently drives, which today is always empty — every
    entry in the committed registry is ``[yahoo, bundled]`` (plan R11, D13), so a stored FRED key
    changes no fetch yet, and reporting that honestly is the point.

    Declared in M1 so :class:`SettingsResponse` has its final shape from the start; M6 fills it.
    """

    provider: str
    mask: str
    added_at: dt.datetime
    used_by: list[str] = Field(default_factory=list)


class KeysResponse(_Model):
    """The masked key list on its own route: every stored provider, and nothing unmasked.

    A wrapper object rather than a bare list because §4.1's other list route
    (:class:`MarketsResponse`) is one too, so a client reads the same shape in both places and a
    later field — a count, a "which providers could take a key" list — can be added without
    changing the type of the response.
    """

    keys: list[MaskedKeyOut] = Field(default_factory=list)


class KeyTestOut(_Model):
    """One key test's answer: whether the provider accepted the stored key, and a line saying why.

    ``message`` is the adapter's own sentence on failure and a short confirmation on success,
    passed through :func:`app.redaction.redact` first — a transport message is written by code
    this codebase does not own, so the belt is applied even though
    :func:`app.sources.http._describe` already drops a key's query string.

    ``ok`` rather than an HTTP status for the failure case: a provider rejecting a key is a
    *successful test* that reports a negative answer, and answering 4xx would make a screen unable
    to distinguish "your key is wrong" from "this route does not exist".
    """

    provider: str
    ok: bool
    message: str


class SettingsResponse(_Model):
    """Everything the settings screen shows: policy, defaults, assumptions, thresholds and keys.

    Four blocks and one list: the refresh policy (M5's write surface), the crash defaults, the
    backtest terms, the 21 resolved thresholds with their sources, and the masked key list. Three of
    the four blocks are the analysis layer's own constants every time — the refresh policy from
    :mod:`app.config`, the crash defaults from :mod:`app.analysis.episodes`, the thresholds from
    :func:`~app.analysis.rules.resolve_thresholds` — while ``backtest`` is **stored-or-default**:
    what ``PUT /api/settings/backtest`` last wrote, falling back to ``BacktestAssumptions()``. No
    field here can carry an unmasked key.
    """

    refresh: RefreshPolicyOut
    crash_defaults: CrashDefaultsOut
    backtest: BacktestAssumptionsOut
    thresholds: ThresholdsOut
    keys: list[MaskedKeyOut] = Field(default_factory=list)


class ThresholdsWrittenOut(_Model):
    """One threshold write's answer: which scope was written, how many rows, and the state it left.

    ``thresholds`` is the **re-read** resolved set rather than the candidate the route validated,
    so a screen that renders it is showing what the database holds. That is the same choice the
    CLI's ``thresholds`` command makes when it re-reads after a write, and it is why this model
    exists at all: a write that answered only ``{"written": 2}`` would leave the caller to a second
    ``GET`` to find out whether its edit is the one in force.

    ``market`` is ``None`` for a global write and the slug for a market override, so the answer
    names the scope it changed — and ``written`` is the number of names the request carried, all of
    which landed, because a refusal at the validation gate persists nothing.
    """

    market: str | None
    written: int
    thresholds: ThresholdsOut


class ThresholdsResetOut(_Model):
    """One reset's answer: which scope was cleared, how many rows went, and the state it left.

    ``removed`` is the row count, which distinguishes the two questions a reset can answer: with no
    ``market`` every row goes (``removed`` counts both scopes) and every threshold reads source
    ``default``; with a market only that market's rows go, so ``removed`` counts those and the
    market's thresholds fall back to the **global** values with source ``global``.

    ``removed: 0`` with a 200 is a real answer — a reset with nothing stored has already been
    satisfied — and is why the count is reported rather than the response being a bare 204.
    """

    market: str | None
    removed: int
    thresholds: ThresholdsOut


class BacktestDefaultsOut(_Model):
    """One backtest-defaults write's answer: how many terms the body named, and the state it left.

    ``backtest`` is the **re-read** record rather than the body echoed back, the same choice
    :class:`ThresholdsWrittenOut` makes for thresholds: a screen that renders it is showing the
    terms the next run would start from, and a database that stored something other than what the
    request validated is a fact the caller can see instead of infer.

    ``written`` is the number of terms the body carried — not seven, because the write is a partial
    overlay: ``{"fee_rate": 0.0015}`` answers ``written: 1`` and a record whose other six terms are
    the ones already stored. That is the same *meaning* as ``ThresholdsWrittenOut.written`` (what
    the request asked for) with a different unit: terms rather than rows, because the whole set is
    one stored row.
    """

    written: int
    backtest: BacktestAssumptionsOut
