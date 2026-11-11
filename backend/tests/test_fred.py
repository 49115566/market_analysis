"""Tests for the FRED adapter, driven by committed fixtures only.

No test touches the network. ``cpiaucsl.csv`` is a real ``fredgraph.csv?id=CPIAUCSL`` capture
trimmed to 21 rows, keeping the genuine ``2025-10-01,`` row whose value is an **empty field** —
which is what a missing FRED observation really looks like, and the reason a parser written to
the milestone text's "``.``" alone would silently zero-fill 255 rows of ``DFII10``.
"""

from __future__ import annotations

import datetime as dt
import json
import os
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
from app.sources.fred import (
    API_KEY_ENV,
    API_URL,
    GRAPH_CSV_URL,
    FredSource,
)
from app.sources.http import HttpClient, build_client

FIXTURES = Path(__file__).parent / "fixtures" / "fred"
FROZEN_NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)

# A 64-character sentinel, so a leak into any message is unmistakable.
FAKE_KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _fixture(name: str) -> bytes:
    """Read one committed fixture payload."""
    return (FIXTURES / name).read_bytes()


def _spec(
    *,
    symbols: dict[str, str] | None = None,
    currency: str = "USD",
    measure: Measure = "price",
) -> SeriesSpec:
    """Build a registry-facing spec for US CPI unless told otherwise."""
    return SeriesSpec(
        id="cpi_us",
        name="US Consumer Price Index",
        asset_class="inflation",
        measure=measure,
        currency=currency,
        symbols={"fred": "CPIAUCSL"} if symbols is None else symbols,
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


def _source(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    api_key: str | None = None,
) -> FredSource:
    """Wrap a handler in a nominal client and the adapter under test."""
    client = build_client(transport=httpx.MockTransport(handler))
    return FredSource(HttpClient(client), api_key=api_key, now=lambda: FROZEN_NOW)


def _points(series: SourceSeries) -> dict[dt.date, Decimal]:
    """Map each point's date to its close, for date-mapping assertions."""
    return {point.date: point.close for point in series.points}


def _observations(*pairs: tuple[str, str]) -> bytes:
    """Build a keyed-API JSON body from ``(date, value)`` pairs."""
    return json.dumps(
        {"observations": [{"date": day, "value": value} for day, value in pairs]}
    ).encode()


# --- the request the adapter builds ---------------------------------------------------


def test_keyless_request_sends_exactly_one_id() -> None:
    server = _Server(_fixture("cpiaucsl.csv"))

    _source(server).fetch(_spec())

    request = server.requests[-1]
    assert request.url.host == "fred.stlouisfed.org"
    assert request.url.path == "/graph/fredgraph.csv"
    assert str(request.url).startswith(GRAPH_CSV_URL)
    # ?id=A,B answers with a ZIP archive, so exactly one id must travel.
    assert server.params["id"] == "CPIAUCSL"
    assert "," not in server.params["id"]
    assert "cosd" not in server.params
    assert "coed" not in server.params
    assert len(server.requests) == 1


def test_range_is_sent_as_cosd_and_coed() -> None:
    server = _Server(_fixture("cpiaucsl.csv"))

    _source(server).fetch(_spec(), start=dt.date(2020, 1, 1), end=dt.date(2021, 1, 1))

    assert server.params["cosd"] == "2020-01-01"
    assert server.params["coed"] == "2021-01-01"


def test_supports_depends_on_a_fred_symbol() -> None:
    source = _source(_Server(_fixture("cpiaucsl.csv")))
    assert source.supports(_spec()) is True
    assert source.supports(_spec(symbols={"yahoo": "^GSPC"})) is False
    assert source.name == "fred"
    assert isinstance(source, Source)


def test_missing_symbol_is_a_programming_error() -> None:
    source = _source(_Server(_fixture("cpiaucsl.csv")))
    with pytest.raises(ValueError, match="no fred symbol"):
        source.fetch(_spec(symbols={"yahoo": "^GSPC"}))


# --- keyless parsing ------------------------------------------------------------------


def test_real_csv_parses_into_sorted_price_only_points() -> None:
    series = _source(_Server(_fixture("cpiaucsl.csv"))).fetch(_spec())

    dates = [point.date for point in series.points]
    assert dates == sorted(dates)
    assert len(dates) == len(set(dates))
    assert series.source == "fred"
    assert series.currency == "USD"
    assert series.basis == "price"
    assert series.truncated is False
    assert all(point.adj_close == point.close for point in series.points)
    assert series.fetched_at == FROZEN_NOW
    assert series.fetched_at.tzinfo is not None


def test_the_header_names_the_series_so_the_value_column_is_read_by_position() -> None:
    raw = _fixture("cpiaucsl.csv").decode()
    assert raw.splitlines()[0] == "observation_date,CPIAUCSL"

    series = _source(_Server(_fixture("cpiaucsl.csv"))).fetch(_spec())

    # 1947-01-01 is the first observation, 21.480 in the capture.
    assert _points(series)[dt.date(1947, 1, 1)] == Decimal("21.480")


def test_a_different_series_id_in_the_header_is_accepted() -> None:
    # The column name changes with the series, so the parser must not look for CPIAUCSL.
    body = b"observation_date,DGS10\n2026-11-06,4.11\n2026-11-09,4.08\n"

    series = _source(_Server(body)).fetch(_spec(symbols={"fred": "DGS10"}))

    assert _points(series)[dt.date(2026, 11, 6)] == Decimal("4.11")


def test_the_real_empty_field_becomes_a_gap_not_a_zero() -> None:
    raw = _fixture("cpiaucsl.csv").decode()
    assert "\n2025-10-01,\n" in raw, "the capture must carry FRED's genuine empty value"
    assert "\n2025-10-01,0" not in raw

    series = _source(_Server(_fixture("cpiaucsl.csv"))).fetch(_spec())
    dates = _points(series)

    assert dt.date(2025, 10, 1) not in dates
    assert all(point.close > 0 for point in series.points)
    assert "missing" in series.note
    # The neighbouring observations survive, so the gap is a gap and not a truncation.
    assert dt.date(2025, 9, 1) in dates
    assert dt.date(2025, 11, 1) in dates


def test_a_dot_value_is_also_a_gap() -> None:
    # "." is the JSON API's sentinel, not the CSV's, but a series that starts using it must
    # not become a zero.
    body = _fixture("cpiaucsl.csv").replace(b"2025-10-01,\n", b"2025-10-01,.\n")

    series = _source(_Server(body)).fetch(_spec())

    assert dt.date(2025, 10, 1) not in _points(series)
    assert "missing" in series.note


def test_negative_observations_are_skipped_and_noted() -> None:
    # DFII10 and T10Y2Y really do carry negative values, and Point rejects non-positive ones,
    # so this is the pinned record of a limitation rather than a market fact.
    body = b"observation_date,DFII10\n2026-11-06,1.82\n2026-11-09,-0.05\n2026-11-10,1.90\n"

    series = _source(_Server(body)).fetch(_spec(symbols={"fred": "DFII10"}))

    dates = _points(series)
    assert dt.date(2026, 11, 9) not in dates
    assert dates[dt.date(2026, 11, 10)] == Decimal("1.90")
    assert "non-positive" in series.note


def test_a_quoted_value_is_parsed() -> None:
    body = b'observation_date,CPIAUCSL\n2026-11-01,"337.476"\n'

    series = _source(_Server(body)).fetch(_spec())

    assert _points(series)[dt.date(2026, 11, 1)] == Decimal("337.476")


def test_a_bom_is_stripped_from_the_header() -> None:
    body = _fixture("cpiaucsl.csv").decode().encode("utf-8-sig")

    series = _source(_Server(body)).fetch(_spec())

    assert dt.date(1947, 1, 1) in _points(series)


def test_measure_and_currency_pass_through() -> None:
    series = _source(_Server(_fixture("cpiaucsl.csv"))).fetch(
        _spec(measure="yield", currency="EUR")
    )
    assert series.measure == "yield"
    assert series.currency == "EUR"


# --- failure mapping, keyless ---------------------------------------------------------


def test_a_zip_body_names_the_one_id_at_a_time_rule() -> None:
    source = _source(_Server(b"PK\x03\x04binary", content_type="application/zip"))

    with pytest.raises(SourceUnavailable) as excinfo:
        source.fetch(_spec())

    message = str(excinfo.value)
    assert "ZIP" in message
    assert "one id at a time" in message


def test_an_unknown_id_html_page_maps_to_source_unavailable() -> None:
    # A real unknown id answers 404 with a ~29 KB HTML page; HttpClient turns the status into
    # SourceUnavailable before the body is read, and this covers the 200-with-HTML variant.
    source = _source(_Server(b"<!DOCTYPE html><html>not found</html>", content_type="text/html"))

    with pytest.raises(SourceUnavailable, match="HTML"):
        source.fetch(_spec())


def test_a_404_maps_to_source_unavailable() -> None:
    source = _source(_Server(b"not found", content_type="text/html", status=404))

    with pytest.raises(SourceUnavailable, match="HTTP 404"):
        source.fetch(_spec())


def test_three_columns_are_refused() -> None:
    body = b"observation_date,CPIAUCSL,extra\n2026-11-01,337.476,x\n"

    with pytest.raises(SourceUnavailable, match="2 columns"):
        _source(_Server(body)).fetch(_spec())


def test_a_wrong_first_column_is_refused() -> None:
    body = b"date,CPIAUCSL\n2026-11-01,337.476\n"

    with pytest.raises(SourceUnavailable, match="observation_date"):
        _source(_Server(body)).fetch(_spec())


def test_an_empty_body_maps_to_source_unavailable() -> None:
    with pytest.raises(SourceUnavailable, match="empty body"):
        _source(_Server(b"  \n")).fetch(_spec())


def test_every_value_missing_maps_to_source_empty() -> None:
    body = b"observation_date,CPIAUCSL\n2025-10-01,\n2025-11-01,.\n"

    with pytest.raises(SourceEmpty, match="no usable observations"):
        _source(_Server(body)).fetch(_spec())


# --- the keyed path -------------------------------------------------------------------


def test_the_keyed_api_is_not_used_without_a_key() -> None:
    server = _Server(_fixture("cpiaucsl.csv"))

    series = _source(server).fetch(_spec())

    assert server.requests[-1].url.host == "fred.stlouisfed.org"
    assert server.requests[-1].url.path == "/graph/fredgraph.csv"
    assert "api_key" not in server.params
    assert "via keyless" in series.note


def test_the_keyed_api_is_used_when_a_key_is_supplied() -> None:
    server = _Server(
        _observations(("2026-11-06", "4.11"), ("2026-11-09", "4.08")),
        content_type="application/json",
    )

    series = _source(server, api_key=FAKE_KEY).fetch(
        _spec(symbols={"fred": "DGS10"}, measure="yield")
    )

    request = server.requests[-1]
    assert request.url.host == "api.stlouisfed.org"
    assert request.url.path == "/fred/series/observations"
    assert str(request.url).startswith(API_URL)
    assert server.params["series_id"] == "DGS10"
    assert server.params["file_type"] == "json"
    assert _points(series)[dt.date(2026, 11, 9)] == Decimal("4.08")
    assert "keyed" in series.note


def test_the_keyed_path_sends_observation_start_and_end() -> None:
    server = _Server(_observations(("2020-01-02", "1.5")), content_type="application/json")

    _source(server, api_key=FAKE_KEY).fetch(
        _spec(symbols={"fred": "DGS10"}), start=dt.date(2020, 1, 1), end=dt.date(2020, 1, 31)
    )

    assert server.params["observation_start"] == "2020-01-01"
    assert server.params["observation_end"] == "2020-01-31"


def test_the_keyed_path_treats_a_dot_as_missing() -> None:
    body = _observations(("2026-11-06", "4.11"), ("2026-11-09", "."), ("2026-11-10", "4.09"))

    series = _source(_Server(body, content_type="application/json"), api_key=FAKE_KEY).fetch(
        _spec()
    )

    assert dt.date(2026, 11, 9) not in _points(series)
    assert "missing" in series.note


def test_the_key_never_appears_in_an_error_message() -> None:
    body = json.dumps(
        {"error_code": 400, "error_message": "Bad Request. The series does not exist."}
    ).encode()

    source = _source(_Server(body, content_type="application/json"), api_key=FAKE_KEY)

    with pytest.raises(SourceUnavailable) as excinfo:
        source.fetch(_spec())

    message = str(excinfo.value)
    assert "does not exist" in message
    assert FAKE_KEY not in message
    assert "api_key" not in message
    assert "api.stlouisfed.org" not in message


def test_the_key_never_appears_in_a_transport_failure_message() -> None:
    source = _source(_Server(b"", status=500), api_key=FAKE_KEY)

    with pytest.raises(SourceUnavailable) as excinfo:
        source.fetch(_spec())

    assert FAKE_KEY not in str(excinfo.value)
    assert "api_key" not in str(excinfo.value)


def test_the_keyed_path_surfaces_an_api_error_code() -> None:
    body = json.dumps({"error_code": 400, "error_message": "Bad Request"}).encode()

    with pytest.raises(SourceUnavailable, match="400: Bad Request"):
        _source(_Server(body, content_type="application/json"), api_key=FAKE_KEY).fetch(_spec())


def test_keyed_by_empty_string_falls_back_to_keyless() -> None:
    server = _Server(_fixture("cpiaucsl.csv"))

    source = _source(server, api_key="")

    assert source.keyed is False
    source.fetch(_spec())
    assert server.requests[-1].url.path == "/graph/fredgraph.csv"


# --- the environment factory (D8) ------------------------------------------------------


def test_from_env_reads_the_key_without_touching_the_environment_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, FAKE_KEY)
    client = build_client(transport=httpx.MockTransport(_Server(_observations())))

    source = FredSource.from_env(HttpClient(client), now=lambda: FROZEN_NOW)

    assert source.keyed is True
    assert source.name == "fred"


def test_from_env_without_the_variable_is_keyless(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    assert API_KEY_ENV not in os.environ
    client = build_client(transport=httpx.MockTransport(_Server(_fixture("cpiaucsl.csv"))))

    source = FredSource.from_env(HttpClient(client), now=lambda: FROZEN_NOW)

    assert source.keyed is False


# --- the contract every failure obeys --------------------------------------------------


@pytest.mark.parametrize(
    ("body", "content_type", "status"),
    [
        (b"PK\x03\x04zip", "application/zip", 200),
        (b"<html>error</html>", "text/html", 200),
        (b"", "text/csv", 200),
        (b"date,CPIAUCSL\n2026-11-01,1\n", "text/csv", 200),
        (b"observation_date,CPIAUCSL,extra\n2026-11-01,1,x\n", "text/csv", 200),
        (b"observation_date,CPIAUCSL\n2025-10-01,\n", "text/csv", 200),
        (b"not found", "text/html", 404),
    ],
    ids=["zip", "html", "empty", "bad-header", "three-columns", "no-values", "http-404"],
)
def test_every_failure_is_a_source_error(body: bytes, content_type: str, status: int) -> None:
    with pytest.raises(SourceError):
        _source(_Server(body, content_type=content_type, status=status)).fetch(_spec())


@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"observations": "nope"}).encode(),
        json.dumps({"observations": [{"date": "2026-11-01"}]}).encode(),
        json.dumps({"observations": [{"value": "1.0"}]}).encode(),
        json.dumps({"error_code": 400, "error_message": "Bad Request"}).encode(),
    ],
    ids=["observations-not-a-list", "missing-value", "missing-date", "api-error"],
)
def test_every_keyed_failure_is_a_source_error(body: bytes) -> None:
    with pytest.raises(SourceError):
        _source(_Server(body, content_type="application/json"), api_key=FAKE_KEY).fetch(_spec())


def test_every_keyed_payload_shape_is_typed() -> None:
    payload: dict[str, Any] = json.loads(_observations(("2026-11-06", "4.11")))
    assert payload["observations"][0]["value"] == "4.11"
