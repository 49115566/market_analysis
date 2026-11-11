"""Tests for the adapter contract: invariants, failure classes and shared helpers."""

from __future__ import annotations

import datetime as dt
from dataclasses import FrozenInstanceError
from decimal import Decimal
from typing import get_args

import pytest

from app.sources.base import (
    Basis,
    Measure,
    Point,
    SeriesSpec,
    Source,
    SourceEmpty,
    SourceError,
    SourceSeries,
    SourceUnavailable,
    resolve_basis,
    sorted_unique_points,
)

FETCHED_AT = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)


def _point(day: str, close: str = "100.00", adj: str | None = None) -> Point:
    return Point(
        date=dt.date.fromisoformat(day),
        close=Decimal(close),
        adj_close=Decimal(close if adj is None else adj),
    )


def _series(points: list[Point], **overrides: object) -> SourceSeries:
    fields: dict[str, object] = {
        "points": points,
        "source": "yahoo",
        "currency": "USD",
        "basis": "price",
        "measure": "price",
        "truncated": False,
        "fetched_at": FETCHED_AT,
    }
    fields.update(overrides)
    return SourceSeries(**fields)  # type: ignore[arg-type]


class _FakeSource:
    """A hand-written implementation, to prove the protocol is satisfiable."""

    name = "fake"

    def supports(self, spec: SeriesSpec) -> bool:
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        return _series([_point("2026-11-10")])


def test_valid_series_constructs() -> None:
    series = _series([_point("2026-11-09"), _point("2026-11-10")])
    assert [point.date for point in series.points] == [
        dt.date(2026, 11, 9),
        dt.date(2026, 11, 10),
    ]
    assert series.note == ""


def test_unsorted_points_rejected() -> None:
    with pytest.raises(ValueError, match="ascending"):
        _series([_point("2026-11-10"), _point("2026-11-09")])


def test_duplicate_dates_rejected() -> None:
    with pytest.raises(ValueError, match="ascending"):
        _series([_point("2026-11-10"), _point("2026-11-10", "101.00")])


def test_empty_points_rejected() -> None:
    with pytest.raises(ValueError, match="at least one point"):
        _series([])


def test_zero_and_negative_closes_rejected() -> None:
    with pytest.raises(ValueError, match="close must be positive"):
        _point("2026-11-10", "0")
    with pytest.raises(ValueError, match="close must be positive"):
        _point("2026-11-10", "-1.5")


def test_non_finite_values_rejected() -> None:
    with pytest.raises(ValueError, match="must be finite"):
        Point(date=dt.date(2026, 11, 10), close=Decimal("NaN"), adj_close=Decimal("1"))
    with pytest.raises(ValueError, match="must be finite"):
        Point(date=dt.date(2026, 11, 10), close=Decimal("1"), adj_close=Decimal("Infinity"))


def test_naive_fetched_at_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _series([_point("2026-11-10")], fetched_at=dt.datetime(2026, 11, 11, 12, 0))


def test_empty_source_or_currency_rejected() -> None:
    with pytest.raises(ValueError, match="source must not be empty"):
        _series([_point("2026-11-10")], source="")
    with pytest.raises(ValueError, match="currency must not be empty"):
        _series([_point("2026-11-10")], currency="")


def test_payloads_are_frozen() -> None:
    point = _point("2026-11-10")
    with pytest.raises(FrozenInstanceError):
        point.close = Decimal("1")  # type: ignore[misc]


def test_literal_sets_are_exhaustive() -> None:
    assert set(get_args(Basis)) == {"price", "total_return"}
    assert set(get_args(Measure)) == {"price", "yield"}


def test_resolve_basis_price_when_columns_match() -> None:
    points = [_point("2026-11-09", "100", "100"), _point("2026-11-10", "101", "101")]
    assert resolve_basis(points) == "price"


def test_resolve_basis_total_return_when_any_bar_differs() -> None:
    points = [_point("2026-11-09", "100", "100"), _point("2026-11-10", "101", "98")]
    assert resolve_basis(points) == "total_return"


def test_sorted_unique_points_sorts_and_keeps_last() -> None:
    points = [
        _point("2026-11-10", "101"),
        _point("2026-11-09", "100"),
        _point("2026-11-10", "102"),
    ]
    result = sorted_unique_points(points)
    assert [point.date.day for point in result] == [9, 10]
    assert result[-1].close == Decimal("102")


def test_failure_classes_share_a_base() -> None:
    assert issubclass(SourceUnavailable, SourceError)
    assert issubclass(SourceEmpty, SourceError)
    assert not issubclass(SourceEmpty, SourceUnavailable)


def test_protocol_is_runtime_checkable() -> None:
    assert isinstance(_FakeSource(), Source)
    assert not isinstance(object(), Source)


def test_series_spec_defaults() -> None:
    spec = SeriesSpec(
        id="sp500",
        name="S&P 500",
        asset_class="equity",
        measure="price",
        currency="USD",
    )
    assert spec.symbols == {}
    assert spec.basis_hint is None
