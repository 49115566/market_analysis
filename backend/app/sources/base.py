"""The one adapter interface: typed payloads, failure classes and shared helpers.

Every source module implements :class:`Source` and returns a :class:`SourceSeries`. The
refresh loop keys its behaviour off the two failure classes defined here: falling through
to the next source on :class:`SourceUnavailable`, and flagging the series on
:class:`SourceEmpty`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable

Measure = Literal["price", "yield"]
Basis = Literal["price", "total_return"]


@dataclass(frozen=True)
class Point:
    """One daily observation, with values kept at their parsed precision.

    Prices are ``Decimal`` so the parse is faithful to the source text and so
    ``Decimal("1.10") == Decimal("1.1")``; the store converts to ``REAL`` on write. A
    non-positive or non-finite value is rejected here rather than stored: such a bar is
    almost always a parse artefact, and §6.1 requires the series to be positive.
    """

    date: dt.date
    close: Decimal
    adj_close: Decimal

    def __post_init__(self) -> None:
        """Reject non-finite or non-positive prices, naming the offending field."""
        for name, value in (("close", self.close), ("adj_close", self.adj_close)):
            if not value.is_finite():
                raise ValueError(f"{self.date}: {name} must be finite, got {value!r}")
            if value <= 0:
                raise ValueError(f"{self.date}: {name} must be positive, got {value!r}")


@dataclass(frozen=True)
class SourceSeries:
    """A complete answer from one source: sorted, de-duplicated, positive points.

    ``truncated`` records a source-imposed history limit (CoinGecko's 365-day window) so a
    short series is never passed off as a long one. ``fetched_at`` must be timezone-aware:
    a naive timestamp would silently be read as local time once it is written to SQLite.
    """

    points: list[Point]
    source: str
    currency: str
    basis: Basis
    measure: Measure
    truncated: bool
    fetched_at: dt.datetime
    note: str = ""

    def __post_init__(self) -> None:
        """Enforce the ordering and completeness invariants the store relies on."""
        if not self.points:
            raise ValueError(f"{self.source}: a series must have at least one point")
        if not self.source:
            raise ValueError("source must not be empty")
        if not self.currency:
            raise ValueError(f"{self.source}: currency must not be empty")
        if self.fetched_at.tzinfo is None:
            raise ValueError(f"{self.source}: fetched_at must be timezone-aware")
        previous: dt.date | None = None
        for point in self.points:
            if previous is not None and point.date <= previous:
                raise ValueError(
                    f"{self.source}: points must be strictly ascending by date, "
                    f"{point.date} follows {previous}"
                )
            previous = point.date


@dataclass(frozen=True)
class SeriesSpec:
    """What an adapter needs to know about a series in order to fetch it.

    This is the adapter-facing slice of the registry entry. The registry loader extends it
    additively (priority, ``min_years``, the reliability note) rather than defining a rival
    type, so the fields here stay exactly what a fetch needs.
    """

    id: str
    name: str
    asset_class: str
    measure: Measure
    currency: str
    # Source name -> that source's symbol, e.g. {"yahoo": "^GSPC", "stooq": "^spx"}.
    symbols: Mapping[str, str] = field(default_factory=dict)
    basis_hint: Basis | None = None


class SourceError(Exception):
    """Base class for the two failure classes the refresh loop distinguishes."""


class SourceUnavailable(SourceError):  # noqa: N818 — named in plan §6.1; M6 catches these.
    """The source could not be reached or refused the request (429, challenge page, 5xx).

    The refresh loop falls through to the next source in the series' priority list.
    """


class SourceEmpty(SourceError):  # noqa: N818 — named in plan §6.1; M6 catches these.
    """The source answered, but with no usable observations.

    The refresh loop flags the series instead of falling through: another source may still
    have data, but this one's answer was about the series, not about our access to it.
    """


@runtime_checkable
class Source(Protocol):
    """One market data source. ``runtime_checkable`` so tests can assert conformance."""

    name: str

    def supports(self, spec: SeriesSpec) -> bool:
        """Return whether this source has a symbol for ``spec``."""
        ...

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Fetch ``spec``, optionally bounded by ``start`` and ``end``."""
        ...


def sorted_unique_points(points: Iterable[Point]) -> list[Point]:
    """Sort points by date, keeping the last value seen for a repeated date.

    Yahoo occasionally repeats a timestamp, and a repeated date is not a data-quality
    finding at the adapter boundary — it is the same bar twice. Later input wins so an
    incremental overlap that re-fetches a day gets the newer value.
    """
    by_date: dict[dt.date, Point] = {}
    for point in points:
        by_date[point.date] = point
    return [by_date[day] for day in sorted(by_date)]


def resolve_basis(points: Iterable[Point]) -> Basis:
    """Decide ``price`` versus ``total_return`` by comparing the two columns (Trap B).

    For an index, Yahoo returns an ``adjclose`` array that is identical to ``close``, so the
    key's *presence* says nothing about the basis. Only an actual difference between the two
    columns means dividends or splits were applied.
    """
    for point in points:
        if point.adj_close != point.close:
            return "total_return"
    return "price"
