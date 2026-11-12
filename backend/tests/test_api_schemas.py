"""The API contract layer's proof: drift, the query surface, and the non-finite guard.

Everything here is a property of the mapping, not of history, so every test runs against a
**synthetic** monthly price series seeded straight into the store — a few dozen rows in
milliseconds — and the pipeline is invoked through
:func:`app.analysis.cli.run_analyze` wherever the assertion is about what a route would return.
The committed bundle's 3.5 s ingest buys nothing for that and would make this module a second
``test_analysis_end_to_end.py``.

What is pinned, in the order the module reads:

* **Drift, both directions.** :class:`~app.api.schemas.SeriesViewQuery`'s field names, order and
  defaults are compared against ``SeriesView``'s, so a thirteenth view setting fails here rather
  than in phase 6's chart; and each literal field's ``get_args`` is compared against the analysis
  layer's own literal, so a second vocabulary cannot appear (plan D2).
* **The query surface, through a real route.** A throwaway ``FastAPI()`` inside this module — no
  ``main.py`` change — takes ``Annotated[SeriesViewQuery, Query()]`` and proves the three behaviours
  §2.3 measured: an empty query string fills in the defaults, every ``Literal`` member is accepted,
  and an outsider is a 422 whose ``loc`` names the parameter.
* **The guard.** ``NaN``/``±inf`` become ``None``, a finite float survives, and every built payload
  dumps cleanly through both ``model_dump()`` and ``model_dump(mode="json")`` — the second half of
  the pair matters because a route that hands a dict to ``JSONResponse`` bypasses pydantic's own
  serialiser and Starlette's ``allow_nan=False`` would turn a stray ``NaN`` into a 500 (plan §2.8).
  A meta-test walks every model's fields and fails one that carries a float without the alias, so a
  field added later cannot quietly opt out.
* **Each payload against the pipeline it serialises.** The series' two axes line up and its first
  date is the window's first date; the statistics mapping has all eighteen ``Key`` members in the
  pipeline's own order; both rule reads carry all seven fields of every input; an unrecovered
  episode reports ``None`` rather than dropping the field; a backtest always carries
  ``in_sample`` and its assumptions; health's row keys are ``HealthRow.as_dict()``'s; and the
  settings blocks mirror ``Settings`` and ``BacktestAssumptions`` name for name.
"""

from __future__ import annotations

import calendar
import dataclasses
import datetime as dt
import json
import math
import sqlite3
from collections.abc import Iterator, Sequence
from typing import Annotated, Any, get_args

import pytest
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import AfterValidator, BaseModel, ValidationError

from app.analysis.backtest import (
    WARNING_IN_SAMPLE,
    BacktestAssumptions,
    BacktestSummary,
)
from app.analysis.cli import AnalysisPayload, BacktestRequest, run_analyze
from app.analysis.episodes import DEFAULT_CRASH_THRESHOLDS, DEFAULT_VOLATILITY_K, Episode
from app.analysis.pace import PACE_BANDS, URGENCY_BANDS, PaceRead, RuleInput, UrgencyRead
from app.analysis.rules import SPECS, resolve_thresholds
from app.analysis.series import PriceSeries, build_series
from app.analysis.settings import (
    AnalysisResult,
    Axis,
    Basis,
    CrashKind,
    Currency,
    Deflation,
    Key,
    SeriesMeta,
    SeriesView,
)
from app.api import schemas
from app.api.schemas import (
    EXCLUDED_SETTINGS_FIELDS,
    AnalysisEnvelope,
    BacktestAssumptionsOut,
    BacktestResponse,
    CrashDefaultsOut,
    EpisodesResponse,
    FiniteFloat,
    FiniteQueryFloat,
    HealthResponse,
    MaskedKeyOut,
    MetaOut,
    PaceResponse,
    RefreshPolicyOut,
    RuleInputOut,
    RuleReadOut,
    SeriesHealthRow,
    SeriesResponse,
    SeriesViewQuery,
    SettingsResponse,
    StatsResponse,
    ThresholdsOut,
    _finite,
    _require_finite,
    envelope,
)
from app.config import Settings
from app.ingest import store
from app.ingest.cli import HealthRow
from app.ingest.registry import Registry, load_registry
from app.ingest.store import SeriesHealth

# The synthetic series: 36 month-ends from here, so a 1-year window and a 6-month average are both
# measurable and an episode has room to open and stay open.
FIRST_MONTH = dt.date(2016, 1, 1)
MONTH_COUNT = 36

# Where the synthetic series turns: a rise to a peak, a fall well past the 20 % equity default, then
# a flat stretch that never recovers — which is what makes ``recovery_date is None`` a real case
# rather than a contrived branch.
PEAK_MONTH = 18
TROUGH_MONTH = 24


# --- fixtures and helpers ------------------------------------------------------------------


@pytest.fixture
def registry() -> Registry:
    """Load the committed registry, which is what ``run_analyze`` reads its metadata from."""
    return load_registry()


def _month_ends(count: int, first: dt.date) -> list[dt.date]:
    """Return ``count`` consecutive month-end dates starting at ``first``'s month."""
    dates: list[dt.date] = []
    year, month = first.year, first.month
    for _ in range(count):
        dates.append(dt.date(year, month, calendar.monthrange(year, month)[1]))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return dates


def _synthetic_values(count: int) -> list[float]:
    """Return a rising, falling, never-recovering month-end path."""
    values: list[float] = []
    for position in range(count):
        if position <= PEAK_MONTH:
            values.append(100.0 * (1.01**position))
        elif position <= TROUGH_MONTH:
            # A straight slide from the peak to 60 % of it, spread over the fall.
            progressed = (position - PEAK_MONTH) / (TROUGH_MONTH - PEAK_MONTH)
            values.append(100.0 * (1.01**PEAK_MONTH) * (1.0 - 0.4 * progressed))
        else:
            # Flat, holding 40 % below the peak: an episode that never recovers.
            values.append(100.0 * (1.01**PEAK_MONTH) * 0.6)
    return values


@pytest.fixture
def seeded(conn: sqlite3.Connection, price_series: str) -> str:
    """Seed the synthetic month-end path onto the ``sp500`` fixture series and return its id."""
    rows = list(
        zip(
            _month_ends(MONTH_COUNT, FIRST_MONTH),
            _synthetic_values(MONTH_COUNT),
            _synthetic_values(MONTH_COUNT),
            strict=True,
        )
    )
    store.upsert_observations(conn, price_series, rows)
    return price_series


def _meta(registry: Registry, series_id: str) -> SeriesMeta:
    """Return the metadata the analysis layer uses for one series."""
    entry = registry.get(series_id)
    assert entry is not None, f"the registry does not hold {series_id}"
    return SeriesMeta(
        id=entry.id,
        name=entry.name,
        asset_class=entry.asset_class,
        measure=entry.measure,
        currency=entry.currency,
    )


def _analyze(
    registry: Registry,
    conn: sqlite3.Connection,
    series_id: str,
    *,
    view: SeriesView | None = None,
    backtest: BacktestRequest | None = None,
) -> AnalysisResult[AnalysisPayload]:
    """Run the pipeline the way a route will: one series, one view, through ``run_analyze``."""
    return run_analyze(
        registry,
        conn,
        series_id=series_id,
        view=view,
        backtest=backtest,
    )


def _built_series(
    registry: Registry,
    conn: sqlite3.Connection,
    series_id: str,
    view: SeriesView,
) -> PriceSeries:
    """Compose the plotted series with the analysis layer's own builder, as M3 will.

    ``build_series`` applies the basis and the inclusive window, and every other adjustment is the
    identity for the views used here, so this is the pipeline's own series rather than a
    reimplementation of it. Recomputing an adjustment would be exactly the second code path plan D1
    forbids.
    """
    return build_series(
        _meta(registry, series_id),
        store.read_observations(conn, series_id),
        basis=view.basis,
        start=view.start,
        end=view.end,
    )


def _non_finite(value: object) -> list[float]:
    """Return every non-finite float anywhere inside a dumped payload."""
    if isinstance(value, float):
        return [] if math.isfinite(value) else [value]
    if isinstance(value, dict):
        return [found for item in value.values() for found in _non_finite(item)]
    if isinstance(value, (list, tuple)):
        return [found for item in value for found in _non_finite(item)]
    return []


def _is_finite_alias(annotation: object) -> bool:
    """Return whether ``annotation`` is one of this module's two finite-float aliases."""
    metadata = getattr(annotation, "__metadata__", None)
    return False if metadata is None else _carries_the_guard(metadata)


def _carries_the_guard(metadata: Sequence[object]) -> bool:
    """Return whether a pydantic field's (or an ``Annotated``'s) metadata holds the guard."""
    return any(
        isinstance(entry, AfterValidator) and entry.func in {_finite, _require_finite}
        for entry in metadata
    )


def _bare_floats(annotation: object, metadata: Sequence[object] = ()) -> list[object]:
    """Return every bare ``float`` in an annotation tree, i.e. one the guard does not wrap.

    ``metadata`` is needed as well as ``annotation`` because pydantic hoists a top-level
    ``Annotated[...]`` alias' metadata onto the field: ``FiniteFloat``'s field carries
    ``float | None`` as its annotation and the validator in ``field.metadata``, while a *nested*
    ``dict[str, FiniteFloat]`` keeps the ``Annotated`` inside. Both spellings must read as wrapped,
    and a plain ``float`` must not.
    """
    if _carries_the_guard(metadata):
        return []
    if _is_finite_alias(annotation):
        return []
    if annotation is float:
        return [annotation]
    found: list[object] = []
    for argument in get_args(annotation):
        found.extend(_bare_floats(argument, getattr(argument, "__metadata__", ())))
    return found


def _module_models() -> Iterator[type[BaseModel]]:
    """Yield every pydantic model this module defines."""
    for candidate in vars(schemas).values():
        if (
            isinstance(candidate, type)
            and issubclass(candidate, BaseModel)
            and candidate.__module__ == schemas.__name__
        ):
            yield candidate


# --- drift: the query model against the analysis layer's own view ---------------------------


def test_the_query_model_matches_the_view_field_for_field() -> None:
    """Every name, in order, with every default — so a new view setting cannot miss the API."""
    expected_names = [field.name for field in dataclasses.fields(SeriesView)]

    assert list(SeriesViewQuery.model_fields) == expected_names
    assert SeriesViewQuery().model_dump() == {
        field.name: getattr(SeriesView(), field.name) for field in dataclasses.fields(SeriesView)
    }


def test_the_default_query_view_is_the_analysis_layers_default_view() -> None:
    """``to_view()`` returns the frozen dataclass, which is the cache key (plan D4)."""
    view = SeriesViewQuery().to_view()

    assert view == SeriesView()
    assert isinstance(view, SeriesView)
    assert hash(view) == hash(SeriesView())


@pytest.mark.parametrize(
    ("field", "literal"),
    [
        ("basis", Basis),
        ("deflation", Deflation),
        ("currency", Currency),
        ("axis", Axis),
        ("crash", CrashKind),
    ],
)
def test_every_literal_field_uses_the_analysis_layers_own_vocabulary(
    field: str, literal: object
) -> None:
    """No second copy of a vocabulary: the model's members are the analysis layer's members."""
    annotation = SeriesViewQuery.model_fields[field].annotation

    assert get_args(annotation) == get_args(literal)


def test_the_query_model_carries_all_twelve_view_settings() -> None:
    """Twelve fields, not eleven: ``axis`` is display-only and phase 6's chart still needs it."""
    assert len(SeriesViewQuery.model_fields) == 12
    assert "axis" in SeriesViewQuery.model_fields


# --- the query surface, through a real FastAPI route ---------------------------------------

probe_app = FastAPI()


@probe_app.get("/probe")
def _probe(view: Annotated[SeriesViewQuery, Query()]) -> dict[str, Any]:
    """Echo the parsed query bundle, so a test can see exactly what the route received."""
    return view.model_dump(mode="json")


probe_client = TestClient(probe_app)


def test_no_query_string_yields_the_view_defaults() -> None:
    """§2.3's first row: defaults fill in, and they are the analysis layer's defaults."""
    response = probe_client.get("/probe")

    assert response.status_code == 200
    assert response.json() == SeriesViewQuery().model_dump(mode="json")


def test_a_typed_query_string_is_parsed_into_dates_and_numbers() -> None:
    """§2.3's second row: a date and an int come back typed rather than as strings."""
    response = probe_client.get(
        "/probe?basis=total_return&start=2017-01-31&moving_average=6&volatility_k=2"
    )

    assert response.status_code == 200
    observed = SeriesViewQuery.model_validate(response.json())
    assert observed.basis == "total_return"
    assert observed.start == dt.date(2017, 1, 31)
    assert observed.moving_average == 6
    assert observed.volatility_k == 2.0


@pytest.mark.parametrize("member", get_args(Basis))
def test_every_basis_member_is_accepted(member: str) -> None:
    """Each ``Basis`` member parses, so the vocabulary is complete in both directions."""
    response = probe_client.get("/probe", params={"basis": member})

    assert response.status_code == 200
    assert response.json()["basis"] == member


@pytest.mark.parametrize(
    ("parameter", "member"),
    [
        ("deflation", "real"),
        ("currency", "usd"),
        ("axis", "log"),
        ("crash", "volatility"),
    ],
)
def test_every_other_literal_member_is_accepted(parameter: str, member: str) -> None:
    """The four remaining vocabularies parse through the query string too."""
    response = probe_client.get("/probe", params={parameter: member})

    assert response.status_code == 200
    assert response.json()[parameter] == member


def test_an_outsider_literal_is_a_422_naming_the_parameter() -> None:
    """§2.3's third row, and §7.1's named assertion: the locator is what a UI needs."""
    response = probe_client.get("/probe?basis=nonsense")

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["type"] == "literal_error"
    assert problem["loc"] == ["query", "basis"]


def test_a_non_finite_number_in_a_query_is_refused() -> None:
    """``NaN`` in a request is a caller error, not "use the default": 422, not a silent ``None``."""
    response = probe_client.get("/probe?crash_threshold=nan")

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["query", "crash_threshold"]


def test_openapi_flattens_the_query_model_into_named_parameters() -> None:
    """§2.3's fourth row: twelve parameters beside the route's own, not one opaque object."""
    parameters = probe_client.get("/openapi.json").json()["paths"]["/probe"]["get"]["parameters"]

    assert [parameter["name"] for parameter in parameters] == list(SeriesViewQuery.model_fields)
    assert {parameter["in"] for parameter in parameters} == {"query"}


# --- the non-finite guard ------------------------------------------------------------------


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_values_normalise_to_none(value: float) -> None:
    """The three shapes a non-finite float arrives in, all become ``None``."""
    assert _finite(value) is None


def test_a_finite_float_survives_unchanged() -> None:
    """The guard normalises; it never rounds, rescales or re-types a real number."""
    assert _finite(1.5) == 1.5
    assert _finite(-0.0) == 0.0
    assert _finite(0.0) is not None


def test_none_survives_the_guard() -> None:
    """A missing measurement stays missing rather than becoming an error."""
    assert _finite(None) is None


def test_the_finite_alias_normalises_as_a_field_is_validated() -> None:
    """The alias is what a model field carries, so the guard runs on input, not on dump."""

    class _Probe(BaseModel):
        value: FiniteFloat

    assert _Probe(value=float("nan")).value is None
    assert _Probe(value=1.25).value == 1.25


def test_the_query_alias_refuses_a_non_finite_value() -> None:
    """The query direction is the opposite one: a ``NaN`` there is refused, not normalised."""

    class _Probe(BaseModel):
        value: FiniteQueryFloat

    with pytest.raises(ValidationError, match="finite"):
        _Probe(value=float("inf"))


def test_a_non_finite_statistic_cannot_reach_a_response(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """The real failure mode: a ``NaN`` in the data becomes ``null``, not a 500.

    Both dump modes are asserted because they are different paths out of the process: a route that
    returns the model uses pydantic's serialiser, and a route that hands ``model_dump()`` to
    ``JSONResponse`` uses ``json.dumps(..., allow_nan=False)`` — which is where a ``NaN`` becomes a
    ``ValueError`` inside Starlette (plan §2.8).
    """
    result = _analyze(registry, conn, seeded)
    poisoned = dict(result.payload.statistics)
    poisoned["volatility"] = float("nan")
    payload = {**StatsResponse.from_result(result).model_dump(), "statistics": poisoned}

    response = StatsResponse.model_validate(payload)

    assert response.statistics["volatility"] is None
    assert _non_finite(response.model_dump()) == []
    assert json.dumps(response.model_dump(mode="json"), allow_nan=False)


def test_every_response_float_is_behind_the_guard() -> None:
    """A meta-test: a float field added without the alias fails here, not on a user's screen."""
    offenders: list[str] = []
    for model in _module_models():
        for name, field in model.model_fields.items():
            if _bare_floats(field.annotation, field.metadata):
                offenders.append(f"{model.__name__}.{name}")

    assert offenders == []


def test_the_meta_test_would_catch_an_unguarded_float() -> None:
    """The negative control: the walker does flag a plain ``float`` and ``float | None``."""
    assert _bare_floats(float)
    assert _bare_floats(float | None)
    assert _bare_floats(dict[str, float])
    assert not _bare_floats(FiniteFloat)
    assert not _bare_floats(list[FiniteFloat])
    assert not _bare_floats(dict[Key, FiniteFloat])
    assert not _bare_floats(FiniteQueryFloat | None)


# --- the envelope and its one mapping ------------------------------------------------------


def test_the_envelope_carries_meta_view_warnings_and_thresholds(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """One mapping, four fields, all from the result — no route re-derives any of them."""
    result = _analyze(registry, conn, seeded, view=SeriesView(moving_average=6))

    built = envelope(result)

    assert built.meta == MetaOut.from_meta(result.meta)
    assert built.view.to_view() == result.view
    assert built.warnings == list(result.warnings)
    assert built.thresholds is not None
    assert built.thresholds.values == dict(result.payload.thresholds.values)  # type: ignore[union-attr]


def test_a_result_without_thresholds_reports_none(seeded: str) -> None:
    """A payload built without a rule read has no thresholds, and the envelope says so."""
    result = AnalysisResult[AnalysisPayload](
        meta=SeriesMeta(id="x", name="X", asset_class="equity", measure="price", currency="USD"),
        view=SeriesView(),
        payload=AnalysisPayload(
            statistics={},
            episodes=(),
            threshold=0.2,
            volatility_k=None,
            first_date=dt.date(2020, 1, 1),
            last_date=dt.date(2021, 1, 1),
            first_level=1.0,
            last_level=2.0,
        ),
    )

    assert envelope(result).thresholds is None


def test_thresholds_round_trip_a_resolved_set() -> None:
    """All 21 names and their sources survive, so a settings screen shows the state it left."""
    resolved = resolve_thresholds({}, {})

    built = ThresholdsOut.from_resolved(resolved)

    assert list(built.values) == list(resolved.values)
    assert list(built.sources) == list(resolved.sources)
    assert len(built.values) == len(SPECS) == 21
    assert set(built.sources.values()) == {"default"}


def test_thresholds_refuse_a_name_outside_the_vocabulary() -> None:
    """Keyed by the closed literal, so an unknown name is a validation error, not an 19th row."""
    with pytest.raises(ValidationError, match="pace_drawdown"):
        ThresholdsOut(values={"not_a_threshold": 0.1}, sources={})  # type: ignore[dict-item]


# --- the series payload --------------------------------------------------------------------


def _series_payload(
    conn: sqlite3.Connection, registry: Registry, seeded: str, view: SeriesView
) -> SeriesResponse:
    """Build the series payload the way M3 will: pipeline result plus the composed curve."""
    result = _analyze(registry, conn, seeded, view=view)
    built = _built_series(registry, conn, seeded, view)
    return SeriesResponse.from_result(
        result,
        dates=[timestamp.date() for timestamp in built.index],
        values=[float(value) for value in built.values.to_numpy()],
        basis=built.basis,
        source_span=built.source_span,
    )


def test_the_series_payload_lines_up_with_the_pipeline(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """Two axes, same length, strictly ascending, and the window the payload describes."""
    result = _analyze(registry, conn, seeded)

    payload = _series_payload(conn, registry, seeded, SeriesView())

    assert len(payload.dates) == len(payload.values) == MONTH_COUNT
    assert payload.dates == sorted(payload.dates)
    assert len(set(payload.dates)) == MONTH_COUNT
    assert payload.dates[0] == result.payload.first_date
    assert payload.dates[-1] == result.payload.last_date


def test_the_series_payload_honours_the_views_window(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """A ``start`` in the view truncates the axis, and the payload's first date follows it."""
    start = _month_ends(MONTH_COUNT, FIRST_MONTH)[12]
    view = SeriesView(start=start)

    result = _analyze(registry, conn, seeded, view=view)
    payload = _series_payload(conn, registry, seeded, view)

    assert payload.dates[0] == start == result.payload.first_date
    assert payload.dates[-1] == result.payload.last_date
    assert len(payload.dates) == MONTH_COUNT - 12


def test_the_series_payload_refuses_misaligned_axes(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """A chart handed two different windows draws a lie, so the model refuses the pair."""
    result = _analyze(registry, conn, seeded)
    dates = _month_ends(MONTH_COUNT, FIRST_MONTH)

    with pytest.raises(ValidationError, match="same length"):
        SeriesResponse.from_result(
            result,
            dates=dates,
            values=[1.0] * (MONTH_COUNT - 1),
            basis="price",
            source_span=(dates[0], dates[-1]),
        )


def test_the_series_payload_refuses_non_ascending_dates(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """Duplicate or reversed dates are refused by name rather than drawn."""
    result = _analyze(registry, conn, seeded)
    dates = _month_ends(MONTH_COUNT, FIRST_MONTH)
    reversed_dates = list(reversed(dates))

    with pytest.raises(ValidationError, match="strictly ascending"):
        SeriesResponse.from_result(
            result,
            dates=reversed_dates,
            values=[1.0] * MONTH_COUNT,
            basis="price",
            source_span=(dates[0], dates[-1]),
        )


# --- the statistics payload ----------------------------------------------------------------


def test_the_stats_payload_carries_all_eighteen_keys_in_the_pipelines_order(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """The mapping is keyed by the closed ``Key`` literal and keeps insertion order."""
    result = _analyze(registry, conn, seeded)

    payload = StatsResponse.from_result(result)

    assert list(payload.statistics) == list(result.payload.statistics)
    assert set(payload.statistics) == set(get_args(Key))
    assert len(payload.statistics) == 18


def test_the_stats_payload_echoes_the_crash_definition_that_fired(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """Exactly one of the two definitions is set, and the default reads as ``None`` + ``k``."""
    percentage = StatsResponse.from_result(_analyze(registry, conn, seeded))
    volatility = StatsResponse.from_result(
        _analyze(registry, conn, seeded, view=SeriesView(crash="volatility", volatility_k=2.0))
    )

    assert percentage.threshold == DEFAULT_CRASH_THRESHOLDS["equity"]
    assert percentage.volatility_k is None
    assert volatility.threshold is None
    assert volatility.volatility_k == 2.0


def test_the_stats_overlay_is_none_without_a_moving_average(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """No overlay means two ``None``s, and an overlay means two numbers."""
    plain = StatsResponse.from_result(_analyze(registry, conn, seeded))
    overlaid = StatsResponse.from_result(
        _analyze(registry, conn, seeded, view=SeriesView(moving_average=6))
    )

    assert plain.moving_average_level is None
    assert plain.moving_average_gap is None
    assert overlaid.moving_average_level is not None
    assert overlaid.moving_average_gap is not None


def test_the_stats_payload_describes_the_windows_span(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """``first_date``/``last_date`` are the windowed series' own ends, not the stored span."""
    start = _month_ends(MONTH_COUNT, FIRST_MONTH)[6]
    result = _analyze(registry, conn, seeded, view=SeriesView(start=start))

    payload = StatsResponse.from_result(result)

    assert payload.first_date == start == result.payload.first_date
    assert payload.last_date == result.payload.last_date


# --- the episodes payload ------------------------------------------------------------------


def test_the_episodes_payload_keeps_an_unrecovered_episode_open(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """An open episode reports ``None`` for both recovery fields rather than dropping them."""
    result = _analyze(registry, conn, seeded)

    payload = EpisodesResponse.from_result(result)

    assert len(payload.episodes) == len(result.payload.episodes) >= 1
    open_episodes = [episode for episode in payload.episodes if not episode.recovered]
    assert open_episodes, "the synthetic series never recovers, so an open episode must exist"
    for episode in open_episodes:
        assert episode.recovery_date is None
        assert episode.trough_to_recovery_days is None


def test_an_episode_maps_field_for_field() -> None:
    """Every field of the analysis layer's record survives the mapping, by name."""
    source = Episode(
        peak_date=dt.date(2020, 2, 19),
        trough_date=dt.date(2020, 3, 23),
        recovery_date=dt.date(2020, 8, 18),
        depth=-0.34,
        peak_to_trough_days=33,
        trough_to_recovery_days=148,
        underwater_days=181,
        recovered=True,
    )

    mapped = schemas.EpisodeOut.from_episode(source)

    assert mapped.model_dump() == {
        field.name: getattr(source, field.name) for field in dataclasses.fields(source)
    }


def test_the_episodes_payload_echoes_the_definition_in_force(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """One definition per response, and it is the one the episodes were found under."""
    threshold = EpisodesResponse.from_result(_analyze(registry, conn, seeded))
    volatility = EpisodesResponse.from_result(
        _analyze(registry, conn, seeded, view=SeriesView(crash="volatility", volatility_k=1.5))
    )

    assert threshold.threshold == DEFAULT_CRASH_THRESHOLDS["equity"]
    assert threshold.volatility_k is None
    assert volatility.threshold is None
    assert volatility.volatility_k == DEFAULT_VOLATILITY_K


# --- the pace payload ----------------------------------------------------------------------


def test_the_pace_payload_has_one_entry_per_input_with_all_seven_fields(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """Both reads, complete "why" breakdowns, and the four buy / three sell inputs in order."""
    result = _analyze(registry, conn, seeded)

    payload = PaceResponse.from_result(result)

    assert payload.pace.band in PACE_BANDS
    assert payload.urgency.band in URGENCY_BANDS
    assert [item.name for item in payload.pace.inputs] == [
        item.name
        for item in result.payload.pace.inputs  # type: ignore[union-attr]
    ]
    for item, source in zip(
        [*payload.pace.inputs, *payload.urgency.inputs],
        [
            *(result.payload.pace.inputs if result.payload.pace else ()),
            *(result.payload.urgency.inputs if result.payload.urgency else ()),
        ],
        strict=True,
    ):
        assert isinstance(item, RuleInputOut)
        assert isinstance(source, RuleInput)
        assert item.model_dump() == {
            field.name: getattr(source, field.name) for field in dataclasses.fields(source)
        }
        assert len(RuleInputOut.model_fields) == 7


def test_the_pace_payload_echoes_the_thresholds_in_force(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """The echoed set is the set the reads were computed from (plan R7)."""
    result = _analyze(registry, conn, seeded)
    payload = PaceResponse.from_result(result)

    assert payload.thresholds is not None
    assert payload.thresholds.values == dict(resolve_thresholds({}, {}).values)
    assert result.payload.thresholds is not None
    assert payload.thresholds.values == dict(result.payload.thresholds.values)
    # Both engines read the one resolved set the payload carries, so neither can differ from it.
    assert result.payload.pace is not None
    assert result.payload.pace.thresholds is result.payload.thresholds


def test_one_read_model_serves_both_engines() -> None:
    """``PaceRead`` and ``UrgencyRead`` are twins, so one model is what keeps them twins."""
    thresholds = resolve_thresholds({}, {})
    rule_input = RuleInput(
        name="drawdown",
        value=0.12,
        threshold=0.10,
        comparison="at_least",
        fired=True,
        weight=2,
        known=True,
    )
    pace = PaceRead(
        band="slow",
        score=0.25,
        inputs=(rule_input,),
        band_cut=0.125,
        as_of=dt.date(2021, 1, 29),
        thresholds=thresholds,
        warnings=(),
    )
    urgency = UrgencyRead(
        band="hold",
        score=None,
        inputs=(rule_input,),
        band_cut=None,
        as_of=dt.date(2021, 1, 29),
        thresholds=thresholds,
        warnings=("urgency input crash is not measurable as of 2021-01-29",),
    )

    pace_out = RuleReadOut.from_read(pace)
    urgency_out = RuleReadOut.from_read(urgency)

    assert type(pace_out) is type(urgency_out)
    assert pace_out.band == "slow"
    assert urgency_out.band == "hold"
    assert urgency_out.score is None
    assert urgency_out.band_cut is None
    assert urgency_out.warnings == list(urgency.warnings)


def test_a_read_refuses_a_band_outside_both_vocabularies() -> None:
    """The union of the two closed literals still refuses an outsider."""
    with pytest.raises(ValidationError, match="band"):
        RuleReadOut(
            band="euphoric",  # type: ignore[arg-type]
            score=0.5,
            inputs=[],
            band_cut=0.5,
            as_of=dt.date(2021, 1, 29),
        )


def test_a_payload_without_a_read_is_refused(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """A pace response cannot be built from a result whose payload carries no read."""
    result = AnalysisResult[AnalysisPayload](
        meta=_meta(registry, seeded),
        view=SeriesView(),
        payload=AnalysisPayload(
            statistics={},
            episodes=(),
            threshold=0.2,
            volatility_k=None,
            first_date=dt.date(2020, 1, 1),
            last_date=dt.date(2021, 1, 1),
            first_level=1.0,
            last_level=2.0,
        ),
    )

    with pytest.raises(ValueError, match="pace/urgency"):
        PaceResponse.from_result(result)


# --- the backtest payload ------------------------------------------------------------------


def _backtest_request() -> BacktestRequest:
    """Return the contributions request every backtest assertion runs."""
    return BacktestRequest(mode="contributions", assumptions=BacktestAssumptions())


def test_the_backtest_payload_always_labels_itself_in_sample(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """``in_sample`` is a non-nullable ``True``, and the caveat travels as text too."""
    result = _analyze(registry, conn, seeded, backtest=_backtest_request())

    payload = BacktestResponse.from_result(result, request=_backtest_request())

    assert payload.in_sample is True
    assert payload.mode == "contributions"
    assert WARNING_IN_SAMPLE in payload.warnings
    # The label is the *result's* own first backtest warning, not a string this module invented.
    assert result.payload.backtest is not None
    assert result.payload.backtest.warnings[0] == WARNING_IN_SAMPLE
    assert result.payload.backtest.in_sample is payload.in_sample


def test_the_backtest_payload_echoes_its_assumptions(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """The terms travel with the curves, so a reader can see the costs they do not have."""
    result = _analyze(registry, conn, seeded, backtest=_backtest_request())
    assert result.payload.backtest is not None

    payload = BacktestResponse.from_result(result, request=_backtest_request())

    assert payload.assumptions.model_dump() == {
        field.name: getattr(result.payload.backtest.assumptions, field.name)
        for field in dataclasses.fields(result.payload.backtest.assumptions)
    }


def test_the_backtest_payload_carries_three_aligned_curve_axes(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """One date axis, two parallel value axes — not 24 833 ``[date, value]`` pairs."""
    result = _analyze(registry, conn, seeded, backtest=_backtest_request())
    assert result.payload.backtest is not None
    curve = result.payload.backtest.rule_curve

    payload = BacktestResponse.from_result(result, request=_backtest_request())

    assert len(payload.dates) == len(payload.rule_values) == len(payload.baseline_values)
    assert len(payload.dates) == len(curve)
    assert payload.dates == [timestamp.date() for timestamp in curve.index]
    assert payload.summary.final_value == result.payload.backtest.summary.final_value


def test_a_result_without_a_backtest_is_refused(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """A backtest response cannot be built from a result that ran none."""
    result = _analyze(registry, conn, seeded)

    with pytest.raises(ValueError, match="contributions"):
        BacktestResponse.from_result(result, request=_backtest_request())


def test_the_assumption_model_mirrors_the_analysis_layer() -> None:
    """Every name, in order — and no default of its own, so it cannot fabricate a set of terms.

    The defaults live in :class:`BacktestAssumptions`, which is the one place a term is decided;
    this payload echoes whatever the run used and is refused without one, so
    ``BacktestAssumptionsOut()`` cannot present the honest defaults as if they had been applied.
    """
    assert list(BacktestAssumptionsOut.model_fields) == [
        field.name for field in dataclasses.fields(BacktestAssumptions)
    ]
    assert all(field.is_required() for field in BacktestAssumptionsOut.model_fields.values()), (
        "a response model with defaults could echo terms that never ran"
    )

    mapped = BacktestAssumptionsOut.from_assumptions(BacktestAssumptions())

    assert mapped.monthly_amount == 200.0
    assert mapped.lump_sum_amount == 10_000.0
    assert (mapped.fee_rate, mapped.slippage_rate, mapped.tax_rate, mapped.cash_return) == (
        0.0,
        0.0,
        0.0,
        0.0,
    )
    assert mapped.fill == "daily_close"


def test_the_summary_model_mirrors_the_analysis_layer() -> None:
    """All thirteen numbers, rule side beside baseline side."""
    assert list(schemas.BacktestSummaryOut.model_fields) == [
        field.name for field in dataclasses.fields(BacktestSummary)
    ]


# --- every payload dumps without a non-finite float ----------------------------------------


def test_every_built_payload_dumps_without_a_non_finite_float(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """The phase's serialisation guarantee, asserted on every model at once.

    ``json.dumps(..., allow_nan=False)`` is exactly what Starlette does inside
    ``JSONResponse.render``, so this is the 500 the guard exists to prevent.
    """
    result = _analyze(registry, conn, seeded, backtest=_backtest_request())
    built = _built_series(registry, conn, seeded, SeriesView(moving_average=6))
    payloads: list[BaseModel] = [
        envelope(result),
        SeriesResponse.from_result(
            result,
            dates=[timestamp.date() for timestamp in built.index],
            values=[float(value) for value in built.values.to_numpy()],
            basis=built.basis,
            source_span=built.source_span,
        ),
        StatsResponse.from_result(result),
        EpisodesResponse.from_result(result),
        PaceResponse.from_result(result),
        BacktestResponse.from_result(result, request=_backtest_request()),
        HealthResponse(),
        SettingsResponse(
            refresh=RefreshPolicyOut(
                offline=False,
                refresh_ttl_hours=24,
                gap_tolerance_days=2,
                extreme_move_pct=25.0,
                source_min_interval_s=1.0,
            ),
            crash_defaults=CrashDefaultsOut(),
            backtest=BacktestAssumptionsOut.from_assumptions(BacktestAssumptions()),
            thresholds=ThresholdsOut.from_resolved(resolve_thresholds({}, {})),
        ),
    ]

    for payload in payloads:
        assert _non_finite(payload.model_dump()) == [], type(payload).__name__
        assert json.dumps(payload.model_dump(mode="json"), allow_nan=False)
        assert json.dumps(json.loads(payload.model_dump_json()), allow_nan=False)


# --- the health payload --------------------------------------------------------------------


def _health_row(health: SeriesHealth | None) -> HealthRow:
    """Return one ``collect_health`` row with or without a stored record."""
    return HealthRow(
        slug="sp500",
        name="S&P 500",
        measure="price",
        currency="USD",
        health=health,
        flags=("price_only",),
    )


def _stored_health() -> SeriesHealth:
    """Return a stored health record, for the populated half of the key-set test."""
    return SeriesHealth(
        series_id="sp500",
        source="yahoo",
        rows=24_833,
        first_date=dt.date(1927, 12, 30),
        last_date=dt.date(2026, 11, 10),
        gap_count=3,
        worst_gap_days=11,
        basis="price",
        currency="USD",
        last_run_id=7,
        last_refresh_at=dt.datetime(2026, 11, 10, 9, 0, tzinfo=dt.UTC),
        last_refresh_status="ok",
    )


@pytest.mark.parametrize("stored", [_stored_health(), None], ids=["stored", "never-landed"])
def test_the_health_row_keys_are_the_existing_json_shape(stored: SeriesHealth | None) -> None:
    """M2 maps ``HealthRow.as_dict`` rather than renaming it, so the key sets must agree."""
    assert set(SeriesHealthRow.model_fields) == set(_health_row(stored).as_dict())


def test_the_health_payload_keeps_status_first_and_ok() -> None:
    """``{"status": "ok"}`` stays the endpoint's oldest contract, first in the payload."""
    dumped = HealthResponse().model_dump()

    assert next(iter(dumped)) == "status"
    assert dumped["status"] == "ok"
    assert HealthResponse(status="ok").model_dump()["status"] == "ok"


def test_the_health_payload_reports_its_additive_fields() -> None:
    """The richer block is additive: every new field has an honest default."""
    payload = HealthResponse(
        as_of=dt.date(2026, 11, 10),
        stale=False,
        offline=True,
        stale_series=0,
        unlanded_series=1,
        refresh_in_progress=False,
        series=[SeriesHealthRow(**_health_row(None).as_dict())],  # type: ignore[arg-type]
    )

    assert payload.as_of == dt.date(2026, 11, 10)
    assert payload.offline is True
    assert len(payload.series) == 1
    assert payload.series[0].first is None


# --- the settings payload ------------------------------------------------------------------


def test_the_refresh_policy_is_the_settings_knobs_minus_the_process_wiring() -> None:
    """Where to listen and where the file lives are not tuning a person may change in a browser."""
    expected = {field.name for field in dataclasses.fields(Settings)} - EXCLUDED_SETTINGS_FIELDS

    assert set(RefreshPolicyOut.model_fields) == expected
    assert {"host", "port", "db_path"} == EXCLUDED_SETTINGS_FIELDS


def test_the_crash_defaults_are_the_analysis_layers_own_constants() -> None:
    """Defaulted from the module that uses them, so a screen shows the numbers that apply."""
    payload = CrashDefaultsOut()

    assert payload.thresholds == DEFAULT_CRASH_THRESHOLDS
    assert payload.volatility_k == DEFAULT_VOLATILITY_K


def test_the_settings_payload_carries_every_threshold_with_its_source() -> None:
    """Twenty-one names, and a source for each, so the screen always shows the state it left."""
    resolved = resolve_thresholds({}, {})

    payload = SettingsResponse(
        refresh=RefreshPolicyOut(
            offline=False,
            refresh_ttl_hours=24,
            gap_tolerance_days=2,
            extreme_move_pct=25.0,
            source_min_interval_s=1.0,
        ),
        crash_defaults=CrashDefaultsOut(),
        backtest=BacktestAssumptionsOut.from_assumptions(BacktestAssumptions()),
        thresholds=ThresholdsOut.from_resolved(resolved),
    )

    assert len(payload.thresholds.values) == 21
    assert payload.thresholds.values == dict(resolved.values)
    assert payload.thresholds.sources == dict(resolved.sources)


def test_the_key_list_is_empty_until_a_key_can_be_stored() -> None:
    """Declared now, always empty until M6 — and it has no field for an unmasked key."""
    payload = SettingsResponse(
        refresh=RefreshPolicyOut(
            offline=False,
            refresh_ttl_hours=24,
            gap_tolerance_days=2,
            extreme_move_pct=25.0,
            source_min_interval_s=1.0,
        ),
        crash_defaults=CrashDefaultsOut(),
        backtest=BacktestAssumptionsOut.from_assumptions(BacktestAssumptions()),
        thresholds=ThresholdsOut.from_resolved(resolve_thresholds({}, {})),
    )

    assert payload.keys == []
    assert set(MaskedKeyOut.model_fields) == {"provider", "mask", "added_at", "used_by"}


def test_a_masked_key_has_nowhere_to_put_the_key() -> None:
    """The model's field set *is* the guarantee: adding a key field would fail here."""
    forbidden = {"key", "api_key", "secret", "token"}

    assert set(MaskedKeyOut.model_fields).isdisjoint(forbidden)


# --- serialisation shape -------------------------------------------------------------------


def test_dates_serialise_as_iso_strings(
    conn: sqlite3.Connection, registry: Registry, seeded: str
) -> None:
    """A date on the wire is ``YYYY-MM-DD``, in both the JSON mode and ``model_dump_json``."""
    payload = StatsResponse.from_result(_analyze(registry, conn, seeded))

    dumped = payload.model_dump(mode="json")

    assert dumped["first_date"] == payload.first_date.isoformat()
    assert isinstance(dumped["first_date"], str)
    assert json.loads(payload.model_dump_json())["first_date"] == payload.first_date.isoformat()


def test_the_payload_models_are_all_envelopes() -> None:
    """A flattened envelope is the contract for every analysis payload, so none can drift."""
    for model in (SeriesResponse, StatsResponse, EpisodesResponse, PaceResponse, BacktestResponse):
        assert issubclass(model, AnalysisEnvelope)
        assert {"meta", "view", "warnings"}.issubset(model.model_fields)


def test_an_unknown_field_is_refused_rather_than_dropped() -> None:
    """``extra="forbid"`` turns a mapper mistake into a loud error (plan §2.8's discipline)."""
    with pytest.raises(ValidationError, match="surprise"):
        MetaOut.model_validate(
            {
                "id": "x",
                "name": "X",
                "asset_class": "equity",
                "measure": "price",
                "currency": "USD",
                "surprise": 1,
            }
        )


def test_the_models_are_frozen() -> None:
    """A handler cannot edit a payload on the way out."""
    meta = MetaOut(id="x", name="X", asset_class="equity", measure="price", currency="USD")

    with pytest.raises(ValidationError, match="frozen"):
        meta.name = "Y"


def test_the_view_echo_refuses_an_outsider_literal() -> None:
    """The echoed view is the same model, so it carries the same refusal."""
    with pytest.raises(ValidationError, match="basis"):
        SeriesViewQuery(basis="nonsense")  # type: ignore[arg-type]


def test_a_backtest_curve_with_a_stray_length_is_refused() -> None:
    """Three axes or none: a chart cannot draw a pair that does not line up."""
    request = _backtest_request()
    with pytest.raises(ValidationError, match="same length"):
        BacktestResponse(
            meta=MetaOut(id="x", name="X", asset_class="equity", measure="price", currency="USD"),
            view=SeriesViewQuery(),
            warnings=[],
            mode="contributions",
            in_sample=True,
            assumptions=BacktestAssumptionsOut.from_assumptions(BacktestAssumptions()),
            summary=schemas.BacktestSummaryOut(
                final_value=1.0,
                baseline_final_value=1.0,
                total_contributed=1.0,
                baseline_total_contributed=1.0,
                money_weighted_return=None,
                baseline_money_weighted_return=None,
                max_drawdown=0.0,
                baseline_max_drawdown=0.0,
                time_in_market=1.0,
                baseline_time_in_market=1.0,
                rule_moves=0,
                cash_value=0.0,
                invested_value=1.0,
            ),
            dates=[dt.date(2020, 1, 1), dt.date(2020, 2, 1)],
            rule_values=[1.0],
            baseline_values=[1.0, 1.0],
        )
    assert request.mode == "contributions"


def test_the_module_exports_what_it_promises() -> None:
    """Every advertised name exists, so an import in a later milestone cannot 500 at runtime."""
    for name in schemas.__all__:
        assert hasattr(schemas, name), name


def _guard_of(alias: object) -> object:
    """Return the single ``AfterValidator`` an ``Annotated`` float alias carries."""
    metadata = getattr(alias, "__metadata__", None)
    assert metadata is not None, f"{alias!r} is not an annotated alias"
    (guard,) = metadata
    return guard


def test_the_two_float_aliases_carry_the_two_opposite_guards() -> None:
    """A response normalises and a query refuses, and the aliases are what tell them apart."""
    response_guard = _guard_of(FiniteFloat)
    query_guard = _guard_of(FiniteQueryFloat)

    assert isinstance(response_guard, AfterValidator)
    assert isinstance(query_guard, AfterValidator)
    assert response_guard.func is _finite
    assert query_guard.func is _require_finite
