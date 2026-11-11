"""Tests for the Yahoo chart adapter, driven by committed fixtures only.

No test touches the network: ``httpx.MockTransport`` answers every request, and every
assertion is about the request the adapter builds or the series it returns from a fixture.

The fixtures are hand-authored to Yahoo's documented chart shape (live Yahoo answered ``429``
to every attempt made while this milestone was built — Trap C). Nothing here depends on the
values being live: only on the shape, which is what the adapter parses.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.sources.base import (
    Basis,
    Measure,
    SeriesSpec,
    Source,
    SourceEmpty,
    SourceSeries,
    SourceUnavailable,
)
from app.sources.http import HttpClient, build_client
from app.sources.yahoo import FULL_HISTORY_PERIOD1, YahooSource

FIXTURES = Path(__file__).parent / "fixtures" / "yahoo"
FROZEN_NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)


def _fixture(name: str) -> bytes:
    """Read one committed fixture payload."""
    return (FIXTURES / name).read_bytes()


def _load(name: str) -> dict[str, Any]:
    """Parse a fixture, for deriving a variant payload in the test rather than on disk."""
    parsed: dict[str, Any] = json.loads(_fixture(name))
    return parsed


def _result(name: str) -> dict[str, Any]:
    """Return ``chart.result[0]`` of a fixture: the block the adapter actually reads."""
    result: dict[str, Any] = _load(name)["chart"]["result"][0]
    return result


def _closes(name: str) -> list[float | None]:
    """Return the fixture's ``quote.close`` array."""
    closes: list[float | None] = _result(name)["indicators"]["quote"][0]["close"]
    return closes


def _adj_closes(name: str) -> list[float | None]:
    """Return the fixture's ``adjclose.adjclose`` array."""
    adj: list[float | None] = _result(name)["indicators"]["adjclose"][0]["adjclose"]
    return adj


def _gmtoffset(name: str) -> int:
    """Return the fixture's ``meta.gmtoffset`` in seconds."""
    offset: int = _result(name)["meta"]["gmtoffset"]
    return offset


def _spec(
    *,
    symbols: dict[str, str] | None = None,
    currency: str = "USD",
    measure: Measure = "price",
) -> SeriesSpec:
    """Build a registry-facing spec for the S&P 500 unless told otherwise."""
    return SeriesSpec(
        id="sp500",
        name="S&P 500",
        asset_class="equity",
        measure=measure,
        currency=currency,
        symbols={"yahoo": "^GSPC"} if symbols is None else symbols,
    )


class _Server:
    """A MockTransport handler that serves fixed bytes and records each request."""

    def __init__(self, body: bytes, *, content_type: str = "application/json") -> None:
        """Serve ``body`` with a fixed content type for every request."""
        self._body = body
        self._content_type = content_type
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Record the request and return the canned response."""
        self.requests.append(request)
        return httpx.Response(200, headers={"content-type": self._content_type}, content=self._body)

    @property
    def params(self) -> httpx.QueryParams:
        """The query parameters of the last request seen."""
        return self.requests[-1].url.params


def _source(handler: Callable[[httpx.Request], httpx.Response]) -> YahooSource:
    """Wrap a handler in a nominal client and the adapter under test."""
    client = build_client(transport=httpx.MockTransport(handler))
    return YahooSource(HttpClient(client), now=lambda: FROZEN_NOW)


def _points(series: SourceSeries) -> dict[dt.date, Decimal]:
    """Map each point's date to its close, for date-mapping assertions."""
    return {point.date: point.close for point in series.points}


# --- the request the adapter builds ---------------------------------------------------


def test_full_history_request_uses_a_negative_period1() -> None:
    server = _Server(_fixture("gspc_1y.json"))

    _source(server).fetch(_spec())

    params = server.params
    assert int(params["period1"]) == FULL_HISTORY_PERIOD1
    assert int(params["period1"]) < 0, "period1=0 silently truncates history at 1970"
    assert int(params["period2"]) == int(FROZEN_NOW.timestamp())
    assert params["interval"] == "1d"
    assert server.requests[-1].url.host == "query1.finance.yahoo.com"
    assert server.requests[-1].url.path == "/v8/finance/chart/^GSPC"


def test_incremental_request_sends_the_requested_range() -> None:
    server = _Server(_fixture("gspc_1y.json"))

    _source(server).fetch(_spec(), start=dt.date(2026, 11, 1), end=dt.date(2026, 11, 10))

    params = server.params
    # 2026-11-01T00:00:00Z; period2 is exclusive, so the end date's whole day is added.
    assert int(params["period1"]) == 1793491200
    assert int(params["period2"]) == 1794355200


def test_supports_depends_on_a_yahoo_symbol() -> None:
    source = _source(_Server(_fixture("gspc_1y.json")))
    assert source.supports(_spec()) is True
    assert source.supports(_spec(symbols={"stooq": "^spx"})) is False
    assert source.name == "yahoo"
    assert isinstance(source, Source)


def test_missing_symbol_is_a_programming_error() -> None:
    source = _source(_Server(_fixture("gspc_1y.json")))
    with pytest.raises(ValueError, match="no yahoo symbol"):
        source.fetch(_spec(symbols={"stooq": "^spx"}))


# --- dates (Trap D) -------------------------------------------------------------------


def _shifted_bar(name: str) -> tuple[dt.date, dt.date, float]:
    """Return the first bar whose UTC date differs from its exchange date.

    The tuple is ``(utc_date, exchange_date, close)``. A fixture without such a bar cannot
    prove the adapter uses ``gmtoffset`` at all, so its absence is an assertion failure
    rather than a silent skip.
    """
    result = _result(name)
    stamps: list[int] = result["timestamp"]
    closes = _closes(name)
    exchange_tz = dt.timezone(dt.timedelta(seconds=_gmtoffset(name)))
    for stamp, close in zip(stamps, closes, strict=True):
        utc_date = dt.datetime.fromtimestamp(stamp, dt.UTC).date()
        exchange_date = dt.datetime.fromtimestamp(stamp, exchange_tz).date()
        if utc_date != exchange_date and close is not None:
            return utc_date, exchange_date, close
    raise AssertionError(f"{name}: no bar straddles UTC midnight; Trap D goes untested")


def test_bar_dates_use_the_negative_exchange_offset() -> None:
    series = _source(_Server(_fixture("gspc_1y.json"))).fetch(_spec())
    dates = _points(series)

    # 02:30 UTC on the 16th is 21:30 on the 15th in New York, so the exchange date must
    # carry that bar's close and the UTC date must carry a different session's.
    utc_date, exchange_date, close = _shifted_bar("gspc_1y.json")
    assert exchange_date == dt.date(2026, 6, 15)
    assert utc_date == dt.date(2026, 6, 16)
    assert dates[exchange_date] == Decimal(str(close))
    assert dates[utc_date] != Decimal(str(close))
    assert min(dates) == dt.date(2025, 11, 10)
    assert max(dates) == dt.date(2026, 11, 10)


def test_positive_exchange_offset_moves_a_bar_forward() -> None:
    series = _source(_Server(_fixture("stoxx50e_no_currency.json"))).fetch(
        _spec(symbols={"yahoo": "^STOXX50E"}, currency="EUR")
    )
    dates = _points(series)

    # 23:30 UTC on the 4th is 01:30 on the 5th at +02:00: the mirror of the US case, and the
    # reason a UTC-only mapping cannot be right for every exchange.
    utc_date, exchange_date, close = _shifted_bar("stoxx50e_no_currency.json")
    assert utc_date == dt.date(2026, 11, 4)
    assert exchange_date == dt.date(2026, 11, 5)
    assert dates[exchange_date] == Decimal(str(close))


# --- closes, basis and currency -------------------------------------------------------


def test_null_closes_are_skipped_not_zero_filled() -> None:
    closes = _closes("gspc_1y.json")
    null_count = sum(1 for close in closes if close is None)
    assert null_count == 1, "the fixture must pin exactly one null close"

    series = _source(_Server(_fixture("gspc_1y.json"))).fetch(_spec())

    assert len(series.points) == len(closes) - null_count
    assert all(point.close > 0 for point in series.points)
    assert "null close" in series.note


def test_matching_columns_mean_price_basis_even_with_adjclose_present() -> None:
    adj = _adj_closes("adjclose_equals_close.json")
    assert len(adj) > 0, "the fixture must carry the adjclose key"
    assert adj == _closes("adjclose_equals_close.json")

    series = _source(_Server(_fixture("adjclose_equals_close.json"))).fetch(_spec())

    assert series.basis == "price"


def test_differing_adjclose_means_total_return_basis() -> None:
    payload = _load("gspc_1y.json")
    adj = payload["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"]
    adj[-1] = round(adj[-1] * 0.98, 2)

    series = _source(_Server(json.dumps(payload).encode())).fetch(_spec())

    assert series.basis == "total_return"


def test_missing_currency_falls_back_to_the_registry() -> None:
    assert _result("stoxx50e_no_currency.json")["meta"]["currency"] is None

    series = _source(_Server(_fixture("stoxx50e_no_currency.json"))).fetch(
        _spec(symbols={"yahoo": "^STOXX50E"}, currency="EUR")
    )

    assert series.currency == "EUR"
    assert "registry" in series.note


def test_present_currency_wins_over_the_registry() -> None:
    series = _source(_Server(_fixture("gspc_1y.json"))).fetch(_spec(currency="XYZ"))
    assert series.currency == "USD"


def test_measure_passes_through_for_a_yield_series() -> None:
    series = _source(_Server(_fixture("gspc_1y.json"))).fetch(_spec(measure="yield"))
    assert series.measure == "yield"


def test_basis_and_measure_are_the_declared_literals() -> None:
    series = _source(_Server(_fixture("gspc_1y.json"))).fetch(_spec())
    basis: Basis = series.basis
    measure: Measure = series.measure
    assert basis == "price"
    assert measure == "price"


def test_fetched_at_is_aware_and_truncated_is_false() -> None:
    series = _source(_Server(_fixture("gspc_1y.json"))).fetch(_spec())
    assert series.fetched_at == FROZEN_NOW
    assert series.fetched_at.tzinfo is not None
    assert series.truncated is False
    assert series.source == "yahoo"


# --- failure mapping ------------------------------------------------------------------


def test_chart_error_maps_to_source_empty() -> None:
    source = _source(_Server(_fixture("not_found.json")))

    with pytest.raises(SourceEmpty, match="Not Found"):
        source.fetch(_spec())


def test_null_result_maps_to_source_empty() -> None:
    body = json.dumps({"chart": {"result": None, "error": None}}).encode()
    with pytest.raises(SourceEmpty, match="null"):
        _source(_Server(body)).fetch(_spec())


def test_empty_result_list_maps_to_source_empty() -> None:
    body = json.dumps({"chart": {"result": [], "error": None}}).encode()
    with pytest.raises(SourceEmpty, match="empty"):
        _source(_Server(body)).fetch(_spec())


def test_html_body_maps_to_source_unavailable() -> None:
    source = _source(_Server(b"<html>Too Many Requests</html>", content_type="text/html"))

    with pytest.raises(SourceUnavailable, match="expected JSON"):
        source.fetch(_spec())


def test_all_null_bars_map_to_source_empty() -> None:
    payload = _load("adjclose_equals_close.json")
    result = payload["chart"]["result"][0]
    result["indicators"]["quote"][0]["close"] = [None] * len(result["timestamp"])

    with pytest.raises(SourceEmpty, match="no usable closes"):
        _source(_Server(json.dumps(payload).encode())).fetch(_spec())


def test_missing_indicators_maps_to_source_unavailable() -> None:
    payload = _load("adjclose_equals_close.json")
    del payload["chart"]["result"][0]["indicators"]

    with pytest.raises(SourceUnavailable, match="indicators"):
        _source(_Server(json.dumps(payload).encode())).fetch(_spec())


def test_missing_meta_maps_to_source_unavailable() -> None:
    payload = _load("adjclose_equals_close.json")
    del payload["chart"]["result"][0]["meta"]

    with pytest.raises(SourceUnavailable, match="meta"):
        _source(_Server(json.dumps(payload).encode())).fetch(_spec())


def test_missing_adjclose_block_still_yields_a_price_series() -> None:
    payload = _load("adjclose_equals_close.json")
    del payload["chart"]["result"][0]["indicators"]["adjclose"]

    series = _source(_Server(json.dumps(payload).encode())).fetch(_spec())

    assert series.basis == "price"
    assert "price-only" in series.note
    assert all(point.adj_close == point.close for point in series.points)


# --- composition with the retry layer --------------------------------------------------


def test_fetch_succeeds_through_a_429_retry() -> None:
    payload = _fixture("adjclose_equals_close.json")
    slept: list[float] = []
    now = 0.0

    def clock() -> float:
        """Return the fake monotonic clock."""
        return now

    def sleep(seconds: float) -> None:
        """Advance the fake clock and record the wait."""
        nonlocal now
        slept.append(seconds)
        now += seconds

    responses = [
        httpx.Response(429, text="Too Many Requests"),
        httpx.Response(200, headers={"content-type": "application/json"}, content=payload),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        """Serve the 429 once, then the payload."""
        return responses.pop(0) if len(responses) > 1 else responses[0]

    http = HttpClient(
        build_client(transport=httpx.MockTransport(handler)),
        # Yahoo's per-host interval is disabled so the only sleep recorded is the backoff.
        host_min_interval_s={"query1.finance.yahoo.com": 0.0},
        sleep=sleep,
        monotonic=clock,
    )

    series = YahooSource(http, now=lambda: FROZEN_NOW).fetch(_spec())

    assert len(series.points) == len(_closes("adjclose_equals_close.json"))
    assert slept == [1.0]
