"""Tests for the CoinGecko market-chart adapter, driven by committed fixtures only.

No test touches the network. ``btc_365.json`` is a real ``/market_chart?days=365`` capture
trimmed to 30 points, keeping the whole envelope and the duplicated live tail bar that makes
the 366-points-over-365-dates shape. ``range_10012.json`` is the real 335-byte ``401`` body.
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
    Measure,
    SeriesSpec,
    Source,
    SourceEmpty,
    SourceError,
    SourceSeries,
    SourceUnavailable,
)
from app.sources.coingecko import (
    INTERVAL,
    KEYLESS_WINDOW_DAYS,
    MARKET_CHART_RANGE_URL,
    MARKET_CHART_URL,
    VS_CURRENCY,
    CoinGeckoSource,
)
from app.sources.http import HttpClient, build_client

FIXTURES = Path(__file__).parent / "fixtures" / "coingecko"
FROZEN_NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)


def _fixture(name: str) -> bytes:
    """Read one committed fixture payload."""
    return (FIXTURES / name).read_bytes()


def _load(name: str) -> dict[str, Any]:
    """Parse a fixture, for deriving a variant payload in the test rather than on disk."""
    parsed: dict[str, Any] = json.loads(_fixture(name))
    return parsed


def _prices(name: str = "btc_365.json") -> list[list[float]]:
    """Return the fixture's ``prices`` array."""
    parsed: list[list[float]] = _load(name)["prices"]
    return parsed


def _spec(
    *,
    symbols: dict[str, str] | None = None,
    currency: str = "USD",
    measure: Measure = "price",
) -> SeriesSpec:
    """Build a registry-facing spec for Bitcoin unless told otherwise."""
    return SeriesSpec(
        id="btc",
        name="Bitcoin",
        asset_class="crypto",
        measure=measure,
        currency=currency,
        symbols={"coingecko": "bitcoin"} if symbols is None else symbols,
    )


class _Server:
    """A MockTransport handler that serves fixed bytes and records each request."""

    def __init__(
        self,
        body: bytes,
        *,
        content_type: str = "application/json",
        status: int = 200,
    ) -> None:
        """Serve ``body`` with a fixed status and content type for every request."""
        self._body = body
        self._content_type = content_type
        self._status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Record the request and return the canned response."""
        self.requests.append(request)
        return httpx.Response(
            self._status,
            headers={"content-type": self._content_type},
            content=self._body,
        )

    @property
    def params(self) -> httpx.QueryParams:
        """The query parameters of the last request seen."""
        return self.requests[-1].url.params


def _source(handler: Callable[[httpx.Request], httpx.Response]) -> CoinGeckoSource:
    """Wrap a handler in a nominal client and the adapter under test."""
    client = build_client(transport=httpx.MockTransport(handler))
    return CoinGeckoSource(HttpClient(client), now=lambda: FROZEN_NOW)


def _points(series: SourceSeries) -> dict[dt.date, Decimal]:
    """Map each point's date to its close, for date-mapping assertions."""
    return {point.date: point.close for point in series.points}


def _window_floor_epoch() -> int:
    """Return the epoch second a request must not ask below: the 365-day floor at midnight."""
    floor = FROZEN_NOW.date() - dt.timedelta(days=KEYLESS_WINDOW_DAYS)
    return int(dt.datetime.combine(floor, dt.time(), tzinfo=dt.UTC).timestamp())


# --- the request the adapter builds ---------------------------------------------------


def test_keyless_request_uses_the_days_endpoint_with_a_daily_interval() -> None:
    server = _Server(_fixture("btc_365.json"))

    _source(server).fetch(_spec())

    request = server.requests[-1]
    assert request.url.host == "api.coingecko.com"
    assert request.url.path == "/api/v3/coins/bitcoin/market_chart"
    assert str(request.url).startswith(MARKET_CHART_URL.format(coin="bitcoin"))
    assert server.params["vs_currency"] == VS_CURRENCY == "usd"
    assert int(server.params["days"]) == KEYLESS_WINDOW_DAYS == 365
    assert server.params["interval"] == INTERVAL == "daily"


def test_days_366_is_never_requested() -> None:
    server = _Server(_fixture("btc_365.json"))

    _source(server).fetch(_spec())

    # days=366 answers HTTP 401 with error_code 10012 on the keyless tier.
    assert int(server.params["days"]) <= KEYLESS_WINDOW_DAYS


def test_range_request_sends_daily_interval_and_both_bounds() -> None:
    server = _Server(_fixture("btc_365.json"))

    _source(server).fetch(_spec(), start=dt.date(2026, 6, 1), end=dt.date(2026, 11, 10))

    request = server.requests[-1]
    assert request.url.path == "/api/v3/coins/bitcoin/market_chart/range"
    assert str(request.url).startswith(MARKET_CHART_RANGE_URL.format(coin="bitcoin"))
    # /range is hourly without interval=daily: 720 points at 3600-second steps.
    assert server.params["interval"] == "daily"
    assert server.params["vs_currency"] == "usd"
    # 2026-06-01T00:00:00Z and 2026-11-10T23:59:59Z; the end date's whole day is included.
    assert int(server.params["from"]) == 1780272000
    assert int(server.params["to"]) == 1794355199


def test_range_older_than_the_window_is_clamped_in_the_request() -> None:
    server = _Server(_fixture("btc_365.json"))

    # 2014 is far outside the keyless window; the request must be raised to the floor rather
    # than sent and rejected with 10012.
    series = _source(server).fetch(_spec(), start=dt.date(2014, 1, 2))

    assert int(server.params["from"]) >= _window_floor_epoch()
    assert int(server.params["from"]) == _window_floor_epoch()
    assert series.truncated is True


def test_range_inside_the_window_is_not_marked_truncated() -> None:
    server = _Server(_fixture("btc_365.json"))

    series = _source(server).fetch(
        _spec(), start=FROZEN_NOW.date() - dt.timedelta(days=90), end=FROZEN_NOW.date()
    )

    assert int(server.params["from"]) == _window_floor_epoch() + 275 * 86400
    assert series.truncated is False


def test_an_omitted_end_defaults_to_now() -> None:
    server = _Server(_fixture("btc_365.json"))

    _source(server).fetch(_spec(), start=FROZEN_NOW.date() - dt.timedelta(days=10))

    assert int(server.params["to"]) == int(
        dt.datetime.combine(FROZEN_NOW.date(), dt.time(23, 59, 59), tzinfo=dt.UTC).timestamp()
    )


def test_supports_depends_on_a_coingecko_id() -> None:
    source = _source(_Server(_fixture("btc_365.json")))
    assert source.supports(_spec()) is True
    assert source.supports(_spec(symbols={"yahoo": "BTC-USD"})) is False
    assert source.name == "coingecko"
    assert isinstance(source, Source)


def test_missing_symbol_is_a_programming_error() -> None:
    source = _source(_Server(_fixture("btc_365.json")))
    with pytest.raises(ValueError, match="no coingecko symbol"):
        source.fetch(_spec(symbols={"yahoo": "BTC-USD"}))


# --- epoch milliseconds to dates ------------------------------------------------------


def test_epoch_milliseconds_become_utc_dates() -> None:
    series = _source(_Server(_fixture("btc_365.json"))).fetch(_spec())
    dates = _points(series)

    first_ms, first_price = _prices()[0]
    assert first_ms == 1762905600000
    # 1762905600000 ms is 2025-11-12T00:00:00Z exactly.
    assert min(dates) == dt.date(2025, 11, 12)
    assert dates[dt.date(2025, 11, 12)] == Decimal(str(first_price))


def test_a_midnight_adjacent_timestamp_does_not_slip_a_day() -> None:
    payload = {
        "prices": [
            # 1762992000000 ms is 2025-11-13T00:00:00Z exactly, so these three are the last
            # millisecond of the 12th, midnight on the 13th, and midnight on the 14th. Rounding
            # the division by 1000 could carry the first one forward into the 13th; flooring
            # cannot, so it must stay on the 12th.
            [1762991999999, 100.0],
            [1762992000000, 101.0],
            [1763078400000, 102.0],
        ]
    }

    series = _source(_Server(json.dumps(payload).encode())).fetch(_spec())
    dates = _points(series)

    assert len(dates) == 3
    assert dates[dt.date(2025, 11, 12)] == Decimal("100")
    assert dates[dt.date(2025, 11, 13)] == Decimal("101")
    assert dates[dt.date(2025, 11, 14)] == Decimal("102")


def test_366_points_over_365_dates_collapse_with_the_last_value_winning() -> None:
    prices = _prices()
    assert len(prices) == 30, "the fixture pins 30 points"
    duplicate_day = prices[-1][0] // 1000 // 86400
    assert duplicate_day == prices[-2][0] // 1000 // 86400, "the tail must duplicate a day"
    assert prices[-1][1] != prices[-2][1], "the duplicate must carry a different live price"

    series = _source(_Server(_fixture("btc_365.json"))).fetch(_spec())
    dates = _points(series)

    assert len(series.points) == len(prices) - 1
    # The live intraday bar is the later entry, so its price is the one kept.
    assert dates[dt.date(2026, 11, 11)] == Decimal(str(prices[-1][1]))
    assert series.points[-1].date == dt.date(2026, 11, 11)


def test_the_capture_really_is_one_keyless_window() -> None:
    prices = _prices()

    first = dt.datetime.fromtimestamp(prices[0][0] // 1000, dt.UTC)
    last = dt.datetime.fromtimestamp(prices[-1][0] // 1000, dt.UTC)

    assert (last.date() - first.date()) <= dt.timedelta(days=KEYLESS_WINDOW_DAYS)


# --- series shape ---------------------------------------------------------------------


def test_series_is_price_only_usd_and_truncated() -> None:
    series = _source(_Server(_fixture("btc_365.json"))).fetch(_spec())

    assert series.source == "coingecko"
    assert series.currency == "USD"
    assert series.basis == "price"
    assert all(point.adj_close == point.close for point in series.points)
    assert series.truncated is True
    assert "365-day window" in series.note
    assert series.fetched_at == FROZEN_NOW
    assert series.fetched_at.tzinfo is not None


def test_truncation_is_stateable_not_hidden() -> None:
    series = _source(_Server(_fixture("btc_365.json"))).fetch(_spec())
    dates = [point.date for point in series.points]

    assert series.truncated is True
    assert max(dates) - min(dates) < dt.timedelta(days=KEYLESS_WINDOW_DAYS)
    assert "clamped" in series.note


def test_measure_passes_through() -> None:
    series = _source(_Server(_fixture("btc_365.json"))).fetch(_spec(measure="yield"))
    assert series.measure == "yield"


def test_prices_are_kept_at_their_parsed_precision() -> None:
    series = _source(_Server(_fixture("btc_365.json"))).fetch(_spec())

    first_price = _prices()[0][1]
    assert series.points[0].close == Decimal(str(first_price))
    assert str(series.points[0].close) == str(first_price)


# --- failure mapping ------------------------------------------------------------------


def test_the_real_401_body_maps_to_source_unavailable() -> None:
    body = _fixture("range_10012.json")
    assert len(body) == 335
    assert b"10012" in body

    source = _source(_Server(body, status=401))

    with pytest.raises(SourceUnavailable, match="HTTP 401"):
        source.fetch(_spec(), start=dt.date(2014, 1, 2))


def test_the_10012_body_served_as_200_names_the_error_code() -> None:
    source = _source(_Server(_fixture("range_10012.json")))

    with pytest.raises(SourceUnavailable) as excinfo:
        source.fetch(_spec())

    message = str(excinfo.value)
    assert "10012" in message
    assert "365 days" in message
    assert "pricing" in message.lower()


def test_a_simple_error_string_maps_to_source_unavailable() -> None:
    body = json.dumps({"error": "coin not found"}).encode()

    with pytest.raises(SourceUnavailable, match="coin not found"):
        _source(_Server(body)).fetch(_spec())


def test_an_error_code_without_a_message_still_names_the_code() -> None:
    body = json.dumps({"error": {"status": {"error_code": 10012}}}).encode()

    with pytest.raises(SourceUnavailable, match="10012"):
        _source(_Server(body)).fetch(_spec())


def test_non_positive_prices_are_skipped_and_noted() -> None:
    payload = _load("btc_365.json")
    payload["prices"][0][1] = 0
    payload["prices"][1][1] = -5.0

    series = _source(_Server(json.dumps(payload).encode())).fetch(_spec())

    assert len(series.points) == len(payload["prices"]) - 3
    assert all(point.close > 0 for point in series.points)
    assert "non-positive" in series.note


def test_a_missing_prices_key_maps_to_source_unavailable() -> None:
    body = json.dumps({"market_caps": []}).encode()

    with pytest.raises(SourceUnavailable, match="prices"):
        _source(_Server(body)).fetch(_spec())


def test_all_points_non_positive_maps_to_source_empty() -> None:
    body = json.dumps({"prices": [[1762905600000, 0], [1762992000000, -1]]}).encode()

    with pytest.raises(SourceEmpty, match="no usable prices"):
        _source(_Server(body)).fetch(_spec())


def test_a_malformed_prices_entry_maps_to_source_unavailable() -> None:
    body = json.dumps({"prices": [[1762905600000]]}).encode()

    with pytest.raises(SourceUnavailable, match="timestamp, price"):
        _source(_Server(body)).fetch(_spec())


def test_an_html_body_maps_to_source_unavailable() -> None:
    source = _Server(b"<html>rate limited</html>", content_type="text/html")

    with pytest.raises(SourceUnavailable, match="expected JSON"):
        _source(source).fetch(_spec())


@pytest.mark.parametrize(
    "body",
    [
        _fixture("range_10012.json"),
        json.dumps({"error": "coin not found"}).encode(),
        json.dumps({"market_caps": []}).encode(),
        json.dumps({"prices": [[1762905600000, 0]]}).encode(),
        json.dumps({"prices": "nope"}).encode(),
        b"<html>rate limited</html>",
    ],
    ids=[
        "10012-as-200",
        "error-string",
        "no-prices",
        "all-non-positive",
        "prices-not-a-list",
        "html",
    ],
)
def test_every_failure_is_a_source_error(body: bytes) -> None:
    with pytest.raises(SourceError):
        _source(_Server(body, content_type="application/json")).fetch(_spec())
