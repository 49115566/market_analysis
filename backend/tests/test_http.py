"""Tests for the shared HTTP layer: UA, timeout, pacing, backoff and the JSON boundary.

Every test drives ``httpx.MockTransport`` and injects a fake clock and sleep, so nothing
here waits on the wall clock or opens a socket. The helper disables per-host pacing by
default: pacing and retry backoff both call ``sleep``, and a test that asserts an exact
sleep list should only have one of the two mechanisms active unless it is testing both.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.sources.base import SourceUnavailable
from app.sources.http import (
    DEFAULT_TIMEOUT_S,
    HOST_MIN_INTERVAL_S,
    RETRY_AFTER_CAP_S,
    USER_AGENT,
    HttpClient,
    build_client,
)

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC"
OTHER = "https://fred.stlouisfed.org/graph/fredgraph.csv"

# Both test URLs belong to hosts that pace by default; zeroing them keeps a backoff
# assertion from also measuring the interval.
NO_PACING: dict[str, float] = {"query1.finance.yahoo.com": 0.0, "fred.stlouisfed.org": 0.0}


class _Clock:
    """A fake monotonic clock whose ``sleep`` advances it, so waiting is observable."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class _Recorder:
    """A transport handler that replays a script of responses and records the requests."""

    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self._responses = responses
        self.requests: list[httpx.Request] = []
        self.client: httpx.Client | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self._responses[min(len(self.requests), len(self._responses)) - 1]
        if isinstance(result, Exception):
            raise result
        return result


def _wrap(
    handler: object,
    clock: _Clock,
    *,
    min_interval_s: float = 0.0,
    host_min_interval_s: dict[str, float] | None = NO_PACING,
    max_attempts: int = 3,
) -> HttpClient:
    """Build a paced, retrying wrapper around a MockTransport, with a fake clock."""
    client = build_client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return HttpClient(
        client,
        min_interval_s=min_interval_s,
        host_min_interval_s=host_min_interval_s,
        max_attempts=max_attempts,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


def _http(handler: _Recorder, clock: _Clock, **kwargs: object) -> HttpClient:
    """Wrap a recording handler, remembering the client for the timeout assertion."""
    http = _wrap(handler, clock, **kwargs)  # type: ignore[arg-type]
    handler.client = http.client
    return http


def _ok(payload: dict[str, object] | None = None) -> httpx.Response:
    body = {"chart": {"result": [], "error": None}} if payload is None else payload
    return httpx.Response(
        200, headers={"content-type": "application/json"}, content=json.dumps(body)
    )


def test_429_then_200_succeeds_after_one_backoff() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(429, text="Too Many Requests"), _ok()])

    response = _http(handler, clock).get(CHART)

    assert response.status_code == 200
    assert len(handler.requests) == 2
    assert clock.slept == [1.0]


def test_persistent_429_raises_unavailable_after_max_attempts() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(429, text="Too Many Requests")])

    with pytest.raises(SourceUnavailable, match="429"):
        _http(handler, clock).get(CHART)

    assert len(handler.requests) == 3
    assert clock.slept == [1.0, 2.0]


def test_retry_after_is_honoured() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(429, headers={"Retry-After": "7"}), _ok()])

    assert _http(handler, clock).get(CHART).status_code == 200
    assert clock.slept == [7.0]


def test_retry_after_is_capped() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(429, headers={"Retry-After": "9999"}), _ok()])

    assert _http(handler, clock).get(CHART).status_code == 200
    assert clock.slept == [RETRY_AFTER_CAP_S]


def test_retry_after_http_date_falls_back_to_backoff() -> None:
    clock = _Clock()
    handler = _Recorder(
        [httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}), _ok()]
    )

    assert _http(handler, clock).get(CHART).status_code == 200
    assert clock.slept == [1.0]


def test_500_then_200_succeeds() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(503, text="unavailable"), _ok()])

    assert _http(handler, clock).get(CHART).status_code == 200
    assert clock.slept == [1.0]


def test_404_is_not_retried() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(404, text="not found")])

    with pytest.raises(SourceUnavailable, match="404"):
        _http(handler, clock).get(CHART)

    assert len(handler.requests) == 1
    assert clock.slept == []


def test_403_is_not_retried() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(403, text="forbidden")])

    with pytest.raises(SourceUnavailable, match="403"):
        _http(handler, clock).get(CHART)

    assert len(handler.requests) == 1


def test_transport_error_is_retried_then_raises() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.ConnectTimeout("timed out")])

    with pytest.raises(SourceUnavailable, match="ConnectTimeout"):
        _http(handler, clock).get(CHART)

    assert len(handler.requests) == 3
    assert clock.slept == [1.0, 2.0]


def test_transport_error_then_success() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.ConnectError("connection refused"), _ok()])

    assert _http(handler, clock).get(CHART).status_code == 200
    assert clock.slept == [1.0]


def test_every_request_carries_a_user_agent_and_a_timeout() -> None:
    clock = _Clock()
    handler = _Recorder([_ok()])

    _http(handler, clock).get(CHART)

    assert handler.requests[0].headers["User-Agent"] == USER_AGENT
    assert "Mozilla/5.0" in USER_AGENT
    assert handler.client is not None
    assert handler.client.timeout.read == DEFAULT_TIMEOUT_S == 20.0


def test_error_message_never_contains_the_query_string() -> None:
    clock = _Clock()
    handler = _Recorder([httpx.Response(404, text="nope")])

    with pytest.raises(SourceUnavailable) as caught:
        _http(handler, clock).get(CHART, params={"api_key": "SECRET-VALUE", "period1": "-1"})

    message = str(caught.value)
    assert "SECRET-VALUE" not in message
    assert "api_key" not in message
    assert "query1.finance.yahoo.com" in message
    assert "/v8/finance/chart" in message


def test_html_body_raises_unavailable() -> None:
    clock = _Clock()
    handler = _Recorder(
        [httpx.Response(200, headers={"content-type": "text/html"}, text="<html>429</html>")]
    )

    with pytest.raises(SourceUnavailable, match="expected JSON"):
        _http(handler, clock).get_json(CHART)


def test_truncated_json_body_raises_unavailable() -> None:
    clock = _Clock()
    handler = _Recorder(
        [httpx.Response(200, headers={"content-type": "application/json"}, text='{"chart": {')]
    )

    with pytest.raises(SourceUnavailable, match="invalid JSON"):
        _http(handler, clock).get_json(CHART)


def test_non_object_json_raises_unavailable() -> None:
    clock = _Clock()
    handler = _Recorder(
        [httpx.Response(200, headers={"content-type": "application/json"}, text="[1, 2]")]
    )

    with pytest.raises(SourceUnavailable, match="expected a JSON object"):
        _http(handler, clock).get_json(CHART)


def test_get_json_returns_a_parsed_object() -> None:
    clock = _Clock()
    handler = _Recorder([_ok({"chart": {"result": [1], "error": None}})])

    assert _http(handler, clock).get_json(CHART) == {"chart": {"result": [1], "error": None}}


def test_same_host_requests_are_paced() -> None:
    clock = _Clock()
    handler = _Recorder([_ok(), _ok()])
    # A host with no per-host override, so the returned interval is the plain default.
    http = _wrap(handler, clock, min_interval_s=2.0, host_min_interval_s={})
    unpaced = "https://example.test/data.csv"

    http.get(unpaced)
    http.get(unpaced)

    # The clock has not moved on its own, so the second call must wait the whole interval.
    assert clock.slept == [2.0]


def test_different_hosts_are_paced_independently() -> None:
    clock = _Clock()
    handler = _Recorder([_ok(), _ok()])
    http = _wrap(handler, clock, min_interval_s=2.0)

    http.get(CHART)
    http.get(OTHER)

    assert clock.slept == []


def test_yahoo_paces_at_two_seconds_by_default() -> None:
    clock = _Clock()
    handler = _Recorder([_ok(), _ok()])
    # ``host_min_interval_s=None`` keeps the module's own per-host defaults.
    http = _wrap(handler, clock, min_interval_s=0.5, host_min_interval_s=None)

    http.get(CHART)
    http.get(CHART)

    assert HOST_MIN_INTERVAL_S["query1.finance.yahoo.com"] == 2.0
    assert clock.slept == [2.0]


def test_client_is_a_context_manager() -> None:
    clock = _Clock()
    handler = _Recorder([_ok()])

    with _http(handler, clock) as http:
        assert http.get(CHART).status_code == 200


def test_invalid_construction_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        HttpClient(build_client(), max_attempts=0)
    with pytest.raises(ValueError, match="min_interval_s"):
        HttpClient(build_client(), min_interval_s=-1.0)
