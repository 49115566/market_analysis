"""The CoinGecko market-chart adapter: one year of daily prices, and a flagged truncation.

Endpoints: ``/coins/<id>/market_chart`` and ``/coins/<id>/market_chart/range``, both
``vs_currency=usd``.

Three verified behaviours decide the design:

* **The keyless tier caps history at 365 days.** ``days=365`` answers ``200`` with 365 daily
  points; ``days=366`` and a ``from`` older than a year answer ``HTTP 401`` carrying
  ``error_code 10012`` ("exceeds the allowed time range"). So the request is clamped to the
  window *before* it is sent, and the result is marked ``truncated=True`` rather than passed
  off as a long history.
* **``/range`` defaults to hourly.** Without ``interval=daily`` it returns 720 points at
  3600-second steps, so the parameter is sent unconditionally.
* **A ``days``-based answer carries 366 points over 365 dates**: the last point is the live
  intraday value stamped on today's date, duplicating the last full day. Points go through
  ``sorted_unique_points``, where the later value wins — the live bar, which is what a
  "latest price" means.

``HttpClient.get`` raises on the 401 before the body is visible, so the ``10012`` message is
unreachable on the real failure path. The body still raises :class:`SourceUnavailable` naming
the code when it arrives with a ``200``, because a source that starts answering errors with
``200`` should not be misparsed into an empty series.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation

from app.sources.base import (
    Point,
    SeriesSpec,
    SourceEmpty,
    SourceSeries,
    SourceUnavailable,
    sorted_unique_points,
)
from app.sources.http import HttpClient, utc_now

MARKET_CHART_URL = "https://api.coingecko.com/api/v3/coins/{coin}/market_chart"
MARKET_CHART_RANGE_URL = "https://api.coingecko.com/api/v3/coins/{coin}/market_chart/range"

# The keyless window. Asking for anything longer is an HTTP 401 with error_code 10012.
KEYLESS_WINDOW_DAYS = 365
WINDOW = dt.timedelta(days=KEYLESS_WINDOW_DAYS)

VS_CURRENCY = "usd"

# Sent on both endpoints: /range is hourly without it (720 points at 3600-second steps).
INTERVAL = "daily"

MILLISECONDS_PER_SECOND = 1000


class CoinGeckoSource:
    """Fetch daily prices for one coin id, clamped to CoinGecko's keyless window."""

    name = "coingecko"

    def __init__(self, http: HttpClient, *, now: Callable[[], dt.datetime] = utc_now) -> None:
        """Bind the shared HTTP layer and the clock that defines the 365-day window."""
        self._http = http
        self._now = now

    def supports(self, spec: SeriesSpec) -> bool:
        """Return whether the registry carries a CoinGecko coin id for ``spec``."""
        return "coingecko" in spec.symbols

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Fetch ``spec``, clamped to the last 365 days and labelled when clamped.

        With no ``start`` the ``days=`` endpoint is used, which is the keyless maximum. With
        a ``start`` the ``range`` endpoint is used and ``from`` is raised to the window floor
        when the caller asked for anything older.
        """
        coin = spec.symbols.get("coingecko")
        if coin is None:
            raise ValueError(f"series {spec.id!r} has no coingecko symbol")

        now = self._now()
        floor = _window_floor(now)
        truncated = False
        if start is None:
            url = MARKET_CHART_URL.format(coin=coin)
            params: dict[str, str | int] = {
                "vs_currency": VS_CURRENCY,
                "days": KEYLESS_WINDOW_DAYS,
                "interval": INTERVAL,
            }
            # The days= endpoint always returns exactly one keyless window.
            truncated = True
        else:
            wanted = dt.datetime.combine(start, dt.time(), tzinfo=dt.UTC)
            floor_dt = dt.datetime.combine(floor, dt.time(), tzinfo=dt.UTC)
            clamped = wanted < floor_dt
            if clamped:
                truncated = True
            to_day = end if end is not None else now.date()
            url = MARKET_CHART_RANGE_URL.format(coin=coin)
            params = {
                "vs_currency": VS_CURRENCY,
                "from": int(max(wanted, floor_dt).timestamp()),
                "to": int(_end_of_day(to_day).timestamp()),
                "interval": INTERVAL,
            }

        payload = self._http.get_json(url, params=params)
        _raise_for_error(payload, coin=coin)

        points, skipped_non_positive = _parse_prices(payload, coin=coin)
        ordered = sorted_unique_points(points)
        if not ordered:
            raise SourceEmpty(f"{coin}: no usable prices ({skipped_non_positive} non-positive)")

        return SourceSeries(
            points=ordered,
            source=self.name,
            currency="USD",
            basis="price",
            measure=spec.measure,
            truncated=truncated,
            fetched_at=now,
            note=_note(
                truncated=truncated,
                first=ordered[0].date,
                skipped_non_positive=skipped_non_positive,
            ),
        )


def _window_floor(now: dt.datetime) -> dt.date:
    """Return the oldest date the keyless tier will serve, as a calendar date."""
    return (now - WINDOW).date()


def _end_of_day(day: dt.date) -> dt.datetime:
    """Return ``day`` at 23:59:59 UTC, so an inclusive end date includes its whole day."""
    return dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=dt.UTC)


def _raise_for_error(payload: Mapping[str, object], *, coin: str) -> None:
    """Turn an ``error`` key in a 200 body into ``SourceUnavailable``, naming the code.

    CoinGecko's real failures arrive as a ``401``, which :class:`HttpClient` rejects before a
    body is readable. This path is the defensive one: a source that starts answering ``200``
    with an error object must not be parsed into an empty series.
    """
    error = payload.get("error")
    if error is None:
        return
    raise SourceUnavailable(f"{coin}: CoinGecko returned an error: {_describe_error(error)}")


def _describe_error(error: object) -> str:
    """Render CoinGecko's nested error object as ``code: message``, tolerating any shape."""
    if isinstance(error, Mapping):
        status = error.get("status")
        if isinstance(status, Mapping):
            code = status.get("error_code")
            message = status.get("error_message")
            if code is not None and message is not None:
                return f"{code}: {str(message).strip()}"
            if code is not None:
                return f"error_code {code}"
            if message is not None:
                return str(message).strip()
        code = error.get("code")
        message = error.get("message")
        if code is not None and message is not None:
            return f"{code}: {message}"
        return str(error.get("status") or "unspecified error").strip()
    return str(error).strip() or "unspecified error"


def _parse_prices(payload: Mapping[str, object], *, coin: str) -> tuple[list[Point], int]:
    """Parse ``payload["prices"]`` into points, returning them with the non-positive count."""
    raw_points = payload.get("prices")
    if not isinstance(raw_points, list):
        raise SourceUnavailable(
            f"{coin}: prices is {type(raw_points).__name__}, expected a list of [ms, price]"
        )
    entries: Sequence[object] = raw_points

    points: list[Point] = []
    skipped_non_positive = 0
    for entry in entries:
        if not isinstance(entry, list) or len(entry) < 2:
            raise SourceUnavailable(f"{coin}: a prices entry is not [timestamp, price]: {entry!r}")
        stamp, raw_price = entry[0], entry[1]
        day = _to_date(stamp, coin=coin)
        price = _to_decimal(raw_price, coin=coin)
        if price is None or price <= 0:
            # A non-positive crypto price is a bad parse, not a market event. Skipped, never
            # clamped to something positive, and never allowed to reach Point's invariant.
            skipped_non_positive += 1
            continue
        points.append(Point(date=day, close=price, adj_close=price))
    return points, skipped_non_positive


def _to_date(value: object, *, coin: str) -> dt.date:
    """Convert an epoch-millisecond timestamp to its UTC calendar date.

    Integer division by 1000, not a float division: a float would round a stamp near a day
    boundary to the neighbouring day for some values.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceUnavailable(f"{coin}: timestamp is {type(value).__name__}, expected a number")
    millis = int(value)
    seconds = millis // MILLISECONDS_PER_SECOND
    return dt.datetime.fromtimestamp(seconds, tz=dt.UTC).date()


def _to_decimal(value: object, *, coin: str) -> Decimal | None:
    """Parse a price as ``Decimal``, returning ``None`` for a non-finite or null value.

    ``Decimal(str(value))`` keeps the digits CoinGecko sent; ``Decimal(value)`` on a float
    would surface binary artefacts such as ``103112.21006199117``.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise SourceUnavailable(f"{coin}: price is {type(value).__name__}, expected a number")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise SourceUnavailable(f"{coin}: price is not a number: {value!r}") from None
    return parsed if parsed.is_finite() else None


def _note(*, truncated: bool, first: dt.date, skipped_non_positive: int) -> str:
    """Assemble the rider: the truncation is always stated, the skips only when nonzero."""
    parts: list[str] = []
    if truncated:
        parts.append(
            f"keyless tier: history clamped to the {KEYLESS_WINDOW_DAYS}-day window "
            f"(series starts {first.isoformat()})"
        )
    if skipped_non_positive:
        parts.append(f"{skipped_non_positive} point(s) skipped as non-positive")
    return "; ".join(parts)
