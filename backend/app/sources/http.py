"""One HTTP client for every adapter: pacing, backoff and a single parse boundary.

Nothing outside this module constructs an ``httpx.Client``. That keeps three promises in
one place: every request carries a browser ``User-Agent`` (Yahoo answers ``429`` to a
missing or bot-ish one) and an explicit timeout; requests to the same host are spaced out;
and error text never contains a query string, because a future keyed source will put its
API key there.

Yahoo was observed returning ``429`` without a browser ``User-Agent`` and also under a
burst, so retries honour ``Retry-After`` and the delay is capped. The worst case per URL is
bounded: ``MAX_ATTEMPTS`` sleeps of at most ``RETRY_AFTER_CAP_S`` each.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from app.sources.base import SourceUnavailable

# A real browser UA (Yahoo 429s a bare client UA) with a project token appended so the
# traffic is still identifiable as ours rather than as a bot pretending to be a person.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 "
    "market-analysis/0.1 (local, keyless fetch)"
)

DEFAULT_TIMEOUT_S = 20.0
MAX_ATTEMPTS = 3
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 30.0
# A server that asks us to wait longer than this is better answered with "unavailable now"
# than with a stalled ingest; the refresh loop's next source or the next run picks it up.
RETRY_AFTER_CAP_S = 60.0

# Yahoo's own guidance and the planner's probes both want >= 2 s between requests; every
# other host uses the configured default (``Settings.source_min_interval_s``).
HOST_MIN_INTERVAL_S: Mapping[str, float] = {
    "query1.finance.yahoo.com": 2.0,
    "query2.finance.yahoo.com": 2.0,
}

# Enough of a non-JSON body to recognise an HTML challenge or error page without dumping it.
BODY_SNIPPET_CHARS = 120


def build_client(
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    user_agent: str = USER_AGENT,
) -> httpx.Client:
    """Build the ONE shared client; production passes nothing, tests pass a transport.

    ``transport`` is how the adapter tests stay offline: ``httpx.MockTransport(handler)``
    needs no socket, so the autouse network block in ``conftest.py`` never fires.
    """
    return httpx.Client(
        timeout=httpx.Timeout(timeout_s),
        headers={"User-Agent": user_agent},
        follow_redirects=True,
        transport=transport,
    )


class HttpClient:
    """A pacing, retrying wrapper around one ``httpx.Client``.

    ``sleep`` and ``monotonic`` are injected so the retry tests run instantly and
    deterministically. The per-host last-request map makes this class **not thread-safe**;
    phase 2's ingest is sequential by design, and a future worker-thread refresh would need
    a lock or a client per thread.
    """

    def __init__(
        self,
        client: httpx.Client,
        *,
        min_interval_s: float = 0.0,
        host_min_interval_s: Mapping[str, float] | None = None,
        max_attempts: int = MAX_ATTEMPTS,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wrap ``client``, pacing each host at its override or ``min_interval_s``."""
        if max_attempts < 1:
            raise ValueError(f"max_attempts must be at least 1, got {max_attempts}")
        if min_interval_s < 0:
            raise ValueError(f"min_interval_s must not be negative, got {min_interval_s}")
        self._client = client
        self._min_interval_s = min_interval_s
        self._host_min_interval_s = dict(HOST_MIN_INTERVAL_S)
        self._host_min_interval_s.update(host_min_interval_s or {})
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at: dict[str, float] = {}

    @property
    def client(self) -> httpx.Client:
        """The wrapped client, for a caller that needs its configuration (tests do)."""
        return self._client

    def get(self, url: str, *, params: Mapping[str, str | int] | None = None) -> httpx.Response:
        """GET ``url``, retrying transient failures and raising ``SourceUnavailable``.

        Retried: ``429`` and ``5xx`` (with backoff, honouring ``Retry-After``) and transport
        errors including timeouts. Not retried: any other ``4xx``, which will not improve.
        """
        host = httpx.URL(url).host
        target = _describe(url)
        reason = ""
        for attempt in range(1, self._max_attempts + 1):
            self._pace(host)
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                reason = f"{type(exc).__name__}: {exc}"
                if attempt == self._max_attempts:
                    break
                self._sleep(self._backoff(attempt))
                continue

            status = response.status_code
            if status == 429 or 500 <= status <= 599:
                reason = f"HTTP {status}"
                if attempt == self._max_attempts:
                    break
                delay = self._backoff(attempt)
                retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
                if retry_after is not None:
                    delay = max(delay, min(retry_after, RETRY_AFTER_CAP_S))
                self._sleep(delay)
                continue
            if status >= 400:
                # A 404 or a 403 will not become a 200 on a second try; say so immediately.
                raise SourceUnavailable(f"GET {target}: HTTP {status}")

            return response

        raise SourceUnavailable(f"GET {target}: {reason} after {self._max_attempts} attempts")

    def get_json(
        self, url: str, *, params: Mapping[str, str | int] | None = None
    ) -> dict[str, object]:
        """GET ``url`` and parse a JSON object, mapping every other outcome to unavailable.

        This is the single place a non-JSON body — an HTML challenge page, a truncated
        response — is detected and described, so each adapter inherits one consistent
        behaviour instead of re-deriving it.
        """
        response = self.get(url, params=params)
        target = _describe(url)
        content_type = response.headers.get("content-type", "")
        body = response.text
        if "json" not in content_type.lower():
            raise SourceUnavailable(
                f"GET {target}: expected JSON, got content-type {content_type!r}: {_snippet(body)}"
            )
        try:
            payload: Any = json.loads(body)
        except json.JSONDecodeError as exc:
            raise SourceUnavailable(
                f"GET {target}: invalid JSON ({exc.msg}): {_snippet(body)}"
            ) from None
        if not isinstance(payload, dict):
            raise SourceUnavailable(
                f"GET {target}: expected a JSON object, got {type(payload).__name__}"
            )
        return {str(key): value for key, value in payload.items()}

    def close(self) -> None:
        """Close the underlying client and its connection pool."""
        self._client.close()

    def __enter__(self) -> HttpClient:
        """Enter the context, returning self so the wrapper is what gets used."""
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Close the client on the way out, whether or not the block raised."""
        self.close()

    def _pace(self, host: str) -> None:
        """Sleep for whatever is left of ``host``'s minimum interval, then stamp the clock.

        The stamp is taken before the request rather than after it, so a slow response does
        not also earn a second wait.
        """
        last = self._last_request_at.get(host)
        interval = self._host_min_interval_s.get(host, self._min_interval_s)
        if last is not None:
            elapsed = self._monotonic() - last
            remaining = interval - elapsed
            if remaining > 0:
                self._sleep(remaining)
        # Stamped after the wait, so the interval is measured from the request we are about
        # to make rather than from the moment we started waiting for it.
        self._last_request_at[host] = self._monotonic()

    @staticmethod
    def _backoff(attempt: int) -> float:
        """Return the exponential delay after a failed ``attempt`` (1 s, 2 s, 4 s …)."""
        # A float base keeps this a float: ``int ** int`` is typed as Any by typeshed.
        return min(BACKOFF_BASE_S * 2.0 ** (attempt - 1), BACKOFF_CAP_S)


def _describe(url: str) -> str:
    """Render a URL as ``host/path`` for an error message.

    The query string is deliberately dropped: a keyed source puts its API key there (``FRED``'s
    ``?api_key=`` is the one in use), and an error message is exactly the thing that ends up in a
    log or a CLI line. Plan §6 V6 proves this closes the transport-message vector; §2.1's other
    path — ``httpx``'s own ``INFO`` access line, which renders the full URL — is closed by
    :func:`app.main.create_app` (the logger at ``WARNING``) and :mod:`app.redaction` (the belt),
    because neither can be reached from here.
    """
    parsed = httpx.URL(url)
    return f"{parsed.host}{parsed.path}"


def _snippet(body: str) -> str:
    """Return a short single-line excerpt of a body, for describing a bad response."""
    collapsed = " ".join(body.split())
    if len(collapsed) <= BODY_SNIPPET_CHARS:
        return collapsed or "<empty body>"
    return collapsed[:BODY_SNIPPET_CHARS] + "…"


def _retry_after_seconds(raw: str | None) -> float | None:
    """Parse a ``Retry-After`` header as delay-seconds.

    The HTTP-date form (and anything unparseable) returns ``None`` so the caller falls back
    to plain exponential backoff instead of crashing on a server's formatting choice.
    """
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    try:
        seconds = int(value)
    except ValueError:
        return None
    if seconds < 0:
        return None
    return float(seconds)


def utc_now() -> dt.datetime:
    """Return the current time as an aware UTC timestamp.

    Kept here so both the adapter and its tests share one definition of "now"; a naive
    ``datetime.now()`` is the bug ``SourceSeries`` exists to prevent.
    """
    return dt.datetime.now(dt.UTC)
