"""Tests for the Stooq CSV adapter, driven by committed fixtures only.

No test touches the network. ``challenge.html`` is a verbatim 796-byte capture of what
Stooq's download endpoint actually serves; ``spx.csv`` is authored, because the endpoint is
behind that wall and never returned a CSV while this milestone was built (see the fixture
README).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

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
from app.sources.http import HttpClient, build_client
from app.sources.stooq import CSV_URL, StooqSource

FIXTURES = Path(__file__).parent / "fixtures" / "stooq"
FROZEN_NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)


def _fixture(name: str) -> bytes:
    """Read one committed fixture payload."""
    return (FIXTURES / name).read_bytes()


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
        symbols={"stooq": "^spx"} if symbols is None else symbols,
    )


class _Server:
    """A MockTransport handler that serves fixed bytes and records each request."""

    def __init__(
        self,
        body: bytes,
        *,
        content_type: str = "text/csv",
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


def _source(handler: Callable[[httpx.Request], httpx.Response]) -> StooqSource:
    """Wrap a handler in a nominal client and the adapter under test."""
    client = build_client(transport=httpx.MockTransport(handler))
    return StooqSource(HttpClient(client), now=lambda: FROZEN_NOW)


def _points(series: SourceSeries) -> dict[dt.date, Decimal]:
    """Map each point's date to its close, for date-mapping assertions."""
    return {point.date: point.close for point in series.points}


# --- the request the adapter builds ---------------------------------------------------


def test_full_history_request_names_the_symbol_and_interval() -> None:
    server = _Server(_fixture("spx.csv"))

    _source(server).fetch(_spec())

    request = server.requests[-1]
    assert request.url.host == "stooq.com"
    assert request.url.path == "/q/d/l/"
    assert server.params["s"] == "^spx"
    assert server.params["i"] == "d"
    assert "d1" not in server.params
    assert "d2" not in server.params
    assert str(request.url).startswith(CSV_URL)


def test_range_is_sent_as_d1_and_d2() -> None:
    server = _Server(_fixture("spx.csv"))

    _source(server).fetch(_spec(), start=dt.date(2026, 10, 20), end=dt.date(2026, 11, 10))

    assert server.params["d1"] == "20261020"
    assert server.params["d2"] == "20261110"


def test_supports_depends_on_a_stooq_symbol() -> None:
    source = _source(_Server(_fixture("spx.csv")))
    assert source.supports(_spec()) is True
    assert source.supports(_spec(symbols={"yahoo": "^GSPC"})) is False
    assert source.name == "stooq"
    assert isinstance(source, Source)


def test_missing_symbol_is_a_programming_error() -> None:
    source = _source(_Server(_fixture("spx.csv")))
    with pytest.raises(ValueError, match="no stooq symbol"):
        source.fetch(_spec(symbols={"yahoo": "^GSPC"}))


# --- parsing --------------------------------------------------------------------------


def test_csv_parses_into_sorted_price_only_points() -> None:
    series = _source(_Server(_fixture("spx.csv"))).fetch(_spec())

    dates = [point.date for point in series.points]
    assert dates == sorted(dates)
    assert len(dates) == len(set(dates))
    assert min(dates) == dt.date(2026, 10, 20)
    assert max(dates) == dt.date(2026, 11, 10)
    # Stooq publishes no adjusted close, so every bar is price-only.
    assert all(point.adj_close == point.close for point in series.points)
    assert series.basis == "price"
    assert series.truncated is False
    assert "price-only" in series.note
    assert series.source == "stooq"
    assert series.currency == "USD"
    assert series.fetched_at == FROZEN_NOW
    assert series.fetched_at.tzinfo is not None


def test_close_is_parsed_from_the_close_column_not_the_last_one() -> None:
    series = _source(_Server(_fixture("spx.csv"))).fetch(_spec())

    # The first row's close is 6672.15 and its volume is 2893340000: reading the last CSV
    # field instead of the `close` column would produce a value three orders of magnitude
    # too large, so this pins the column lookup.
    assert _points(series)[dt.date(2026, 10, 20)] == Decimal("6672.15")


def test_lowercase_header_is_accepted() -> None:
    body = _fixture("spx.csv").lower().replace(b"n/a", b"N/A")

    series = _source(_Server(body)).fetch(_spec())

    assert len(series.points) == 15


def test_na_close_is_skipped_not_zero_filled() -> None:
    raw = _fixture("spx.csv").decode()
    assert "N/A" in raw, "the fixture must carry Stooq's missing-value token"
    assert raw.count("\n") == 17

    series = _source(_Server(_fixture("spx.csv"))).fetch(_spec())

    # The 2026-11-06 row has an N/A close: it must be absent, not present as zero.
    assert dt.date(2026, 11, 6) not in _points(series)
    assert all(point.close > 0 for point in series.points)
    assert len(series.points) == 15
    assert "skipped" in series.note


def test_empty_close_field_is_also_skipped() -> None:
    body = _fixture("spx.csv").replace(
        b"2026-11-07,6706.44,6740.29,6695.10,6733.08",
        b"2026-11-07,6706.44,6740.29,6695.10,",
    )

    series = _source(_Server(body)).fetch(_spec())

    assert dt.date(2026, 11, 7) not in _points(series)
    assert "skipped" in series.note


def test_measure_passes_through() -> None:
    series = _source(_Server(_fixture("spx.csv"))).fetch(_spec(measure="yield"))
    assert series.measure == "yield"


def test_currency_comes_from_the_registry() -> None:
    series = _source(_Server(_fixture("spx.csv"))).fetch(_spec(currency="GBP"))
    assert series.currency == "GBP"


# --- the JavaScript challenge (the reason this adapter exists) ------------------------


def test_the_captured_challenge_page_raises_source_unavailable() -> None:
    body = _fixture("challenge.html")
    # Belt and braces: the markers identify the page, and the byte count catches a page that
    # changed shape while keeping them. A failure here means "the wall changed".
    assert len(body) == 796
    assert b"<noscript>" in body
    assert b"requires JavaScript" in body
    assert b"/__verify" in body

    source = _source(_Server(body, content_type="text/html"))

    with pytest.raises(SourceUnavailable) as excinfo:
        source.fetch(_spec())

    message = str(excinfo.value)
    assert "challenge" in message
    assert "^spx" in message
    # The wall is served with 200, so only content sniffing can catch it.
    assert "HTTP 200" not in message


def test_challenge_page_is_detected_even_if_served_as_csv() -> None:
    source = _source(_Server(_fixture("challenge.html"), content_type="text/csv"))

    with pytest.raises(SourceUnavailable, match="challenge"):
        source.fetch(_spec())


def test_a_plain_html_error_page_also_raises_source_unavailable() -> None:
    source = _source(_Server(b"<html><body>Not Found</body></html>", content_type="text/html"))

    with pytest.raises(SourceUnavailable, match="HTML"):
        source.fetch(_spec())


def test_a_doctype_prefixed_page_is_detected() -> None:
    body = b"\n  <!DOCTYPE html>\n<html><body>moved</body></html>"

    with pytest.raises(SourceUnavailable, match="HTML"):
        _source(_Server(body, content_type="text/html")).fetch(_spec())


def test_a_zip_body_raises_source_unavailable() -> None:
    with pytest.raises(SourceUnavailable, match="ZIP"):
        _source(_Server(b"PK\x03\x04binary", content_type="application/zip")).fetch(_spec())


def test_an_empty_body_raises_source_unavailable() -> None:
    with pytest.raises(SourceUnavailable, match="empty body"):
        _source(_Server(b"   \n", content_type="text/csv")).fetch(_spec())


def test_a_wrong_header_raises_source_unavailable_naming_the_header() -> None:
    body = b"Symbol,Day,Last\nSPX,2026-11-10,6750.36\n"

    with pytest.raises(SourceUnavailable, match="header"):
        _source(_Server(body)).fetch(_spec())


def test_stooqs_no_data_body_raises_source_empty() -> None:
    with pytest.raises(SourceEmpty, match="no data"):
        _source(_Server(b"No data\n", content_type="text/csv")).fetch(_spec())


def test_every_row_unusable_raises_source_empty() -> None:
    body = b"Date,Open,High,Low,Close,Volume\n2026-11-10,1,2,3,N/A,4\n"

    with pytest.raises(SourceEmpty, match="no usable closes"):
        _source(_Server(body)).fetch(_spec())


def test_header_only_body_raises_source_empty() -> None:
    body = b"Date,Open,High,Low,Close,Volume\n"

    with pytest.raises(SourceEmpty, match="no usable closes"):
        _source(_Server(body)).fetch(_spec())


@pytest.mark.parametrize(
    "body",
    [
        _fixture("challenge.html"),
        b"<html>error</html>",
        b"PK\x03\x04zip",
        b"",
        b"Symbol,Day,Last\nSPX,2026-11-10,1\n",
        b"Date,Open,High,Low,Close,Volume\n2026-11-10,1,2,3,N/A,4\n",
    ],
    ids=[
        "challenge",
        "html",
        "zip",
        "empty",
        "bad-header",
        "no-usable-rows",
    ],
)
def test_every_failure_is_a_source_error(body: bytes) -> None:
    # The refresh loop distinguishes the two SourceError subclasses from everything else, so
    # a parse crash escaping as ValueError would break per-series failure tolerance.
    with pytest.raises(SourceError):
        _source(_Server(body, content_type="text/csv")).fetch(_spec())
