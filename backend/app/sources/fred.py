r"""The FRED adapter: keyless ``fredgraph.csv`` first, the keyed JSON API only when asked.

Two endpoints, and which one is used is decided by one constructor argument:

* **Keyless (default)**: ``GET /graph/fredgraph.csv?id=<series>``. One id per request,
  because ``?id=A,B`` answers with a **ZIP archive** (``PK\x03\x04``), not with a CSV. The
  body's header is ``observation_date,<SERIES_ID>`` — the second column is *named after the
  series*, so the parser reads column position and never a fixed ``value`` name. ``cosd`` and
  ``coed`` bound the request.
* **Keyed (``api_key`` set)**: ``GET /series/observations`` on the JSON API, which adds
  revisions and reaches series the keyless graph will not.

Two units facts about the CSV, both verified against live captures:

* **A missing value is an empty field, not a ``.``.** Today's real ``CPIAUCSL`` carries
  ``2025-10-01,`` and ``DFII10`` has 255 such rows. The ``.`` sentinel belongs to the *JSON*
  API's convention, so both are treated as missing here and neither is ever zero-filled.
* **Some FRED series are negative** (``DFII10``, ``T10Y2Y``). :class:`~app.sources.base.Point`
  requires a positive value, so a non-positive observation is skipped and counted. Phase 2
  fetches only CPI through this adapter, but the behaviour is recorded rather than left to
  surface as a ``ValueError`` escaping the adapter contract in a later milestone.

The API key travels in the query string, so it must never reach an error message:
:class:`HttpClient` already drops the query from every message it writes, and nothing in this
module renders a URL.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import os
from collections.abc import Callable, Mapping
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

GRAPH_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

API_URL = "https://api.stlouisfed.org/fred/series/observations"

# D8: the environment variable is the only place the key lives in phase 2.
API_KEY_ENV = "FRED_API_KEY"

# The JSON API's missing-value sentinel. The CSV uses an empty field instead; both are gaps.
MISSING_TOKEN = "."  # noqa: S105 — a sentinel character, not a credential.


class FredSource:
    """Fetch one FRED series, keyless by default and keyed when a key is supplied."""

    name = "fred"

    def __init__(
        self,
        http: HttpClient,
        *,
        api_key: str | None = None,
        now: Callable[[], dt.datetime] = utc_now,
    ) -> None:
        """Bind the HTTP layer, the clock and (optionally) an API key.

        The key is held on the instance and never logged, never written to a file and never
        included in an exception message. ``from_env()`` is the only production entry point
        that reads it, so a test never has to mutate ``os.environ``.
        """
        self._http = http
        self._api_key = api_key or None
        self._now = now

    @classmethod
    def from_env(cls, http: HttpClient, *, now: Callable[[], dt.datetime] = utc_now) -> FredSource:
        """Build a source whose key comes from ``FRED_API_KEY``, read exactly once."""
        return cls(http, api_key=os.environ.get(API_KEY_ENV), now=now)

    @property
    def keyed(self) -> bool:
        """Return whether this instance will use the keyed JSON API."""
        return self._api_key is not None

    def supports(self, spec: SeriesSpec) -> bool:
        """Return whether the registry carries a FRED series id for ``spec``."""
        return "fred" in spec.symbols

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Fetch ``spec``, optionally bounded by ``start`` and ``end`` (both inclusive)."""
        symbol = spec.symbols.get("fred")
        if symbol is None:
            raise ValueError(f"series {spec.id!r} has no fred symbol")

        now = self._now()
        if self._api_key is None:
            points, skipped_missing, skipped_non_positive = self._fetch_csv(
                symbol, start=start, end=end
            )
            route = "keyless fredgraph.csv"
        else:
            points, skipped_missing, skipped_non_positive = self._fetch_json(
                symbol, start=start, end=end
            )
            route = "keyed JSON API"

        ordered = sorted_unique_points(points)
        if not ordered:
            raise SourceEmpty(
                f"{symbol}: no usable observations "
                f"({skipped_missing} missing, {skipped_non_positive} non-positive)"
            )

        return SourceSeries(
            points=ordered,
            source=self.name,
            currency=spec.currency,
            basis="price",
            measure=spec.measure,
            truncated=False,
            fetched_at=now,
            note=_note(
                route=route,
                skipped_missing=skipped_missing,
                skipped_non_positive=skipped_non_positive,
            ),
        )

    def _fetch_csv(
        self,
        symbol: str,
        *,
        start: dt.date | None,
        end: dt.date | None,
    ) -> tuple[list[Point], int, int]:
        """Fetch and parse the keyless CSV for exactly one series id."""
        params: dict[str, str | int] = {"id": symbol}
        if start is not None:
            params["cosd"] = start.isoformat()
        if end is not None:
            params["coed"] = end.isoformat()

        response = self._http.get(GRAPH_CSV_URL, params=params)
        text = response.content.decode("utf-8-sig", errors="replace")
        _sniff_csv(text, symbol=symbol)
        return _parse_csv(text, symbol=symbol)

    def _fetch_json(
        self,
        symbol: str,
        *,
        start: dt.date | None,
        end: dt.date | None,
    ) -> tuple[list[Point], int, int]:
        """Fetch and parse one series through the keyed JSON API.

        The key is required to be present by the caller; this method is unreachable without
        one, which is what keeps "keyed only when ``FRED_API_KEY`` is set" a structural
        property rather than a convention.
        """
        params: dict[str, str | int] = {
            "series_id": symbol,
            "api_key": self._api_key or "",
            "file_type": "json",
        }
        if start is not None:
            params["observation_start"] = start.isoformat()
        if end is not None:
            params["observation_end"] = end.isoformat()

        payload = self._http.get_json(API_URL, params=params)
        _raise_for_api_error(payload, symbol=symbol)
        return _parse_observations(payload, symbol=symbol)


def _sniff_csv(text: str, *, symbol: str) -> None:
    """Reject the three things the graph endpoint returns instead of a one-id CSV."""
    stripped = text.lstrip()
    if not stripped:
        raise SourceUnavailable(f"{symbol}: empty body from the FRED graph endpoint")
    if stripped.startswith("PK"):
        raise SourceUnavailable(
            f"{symbol}: FRED returned a ZIP archive; multiple ids return a ZIP, so request "
            "one id at a time"
        )
    lowered = stripped[:400].lower()
    if stripped.startswith("<") or "!doctype" in lowered or "<html" in lowered:
        raise SourceUnavailable(
            f"{symbol}: FRED returned an HTML page instead of CSV "
            f"({len(stripped)} characters); the series id is probably unknown"
        )


def _parse_csv(text: str, *, symbol: str) -> tuple[list[Point], int, int]:
    """Parse ``observation_date,<SERIES_ID>`` rows into points.

    The value column is taken **by position** — column two — because its name is the series
    id and therefore changes with every request. More than two columns means the body is not
    a one-id answer and is refused rather than half-read.
    """
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise SourceUnavailable(f"{symbol}: FRED CSV body has no rows")

    header = rows[0]
    if len(header) != 2:
        raise SourceUnavailable(
            f"{symbol}: expected 2 columns (observation_date, {symbol}), got {len(header)}: "
            f"{header!r}"
        )
    if header[0].strip().lower() != "observation_date":
        raise SourceUnavailable(
            f"{symbol}: unexpected FRED CSV header {header!r}; "
            "expected observation_date as the first column"
        )

    points: list[Point] = []
    skipped_missing = 0
    skipped_non_positive = 0
    for row in rows[1:]:
        if not row or not any(field.strip() for field in row):
            continue
        if len(row) != 2:
            raise SourceUnavailable(f"{symbol}: a FRED CSV row has {len(row)} fields: {row!r}")
        day = _parse_date(row[0])
        if day is None:
            raise SourceUnavailable(f"{symbol}: unparseable FRED observation date {row[0]!r}")
        value = _parse_value(row[1])
        if value is None:
            # The real CPIAUCSL capture has 2025-10-01 with an empty value; it is a gap.
            skipped_missing += 1
            continue
        if value <= 0:
            skipped_non_positive += 1
            continue
        points.append(Point(date=day, close=value, adj_close=value))
    return points, skipped_missing, skipped_non_positive


def _raise_for_api_error(payload: Mapping[str, object], *, symbol: str) -> None:
    """Turn the JSON API's error object into ``SourceUnavailable``.

    Only the message and the code are surfaced. The request URL is never rendered, because
    the API key travels in its query string.
    """
    message = payload.get("error_message")
    code = payload.get("error_code")
    if message is not None or code is not None:
        detail = f"{code}: {message}" if code is not None else str(message)
        raise SourceUnavailable(f"{symbol}: FRED API error {detail.strip()}")


def _parse_observations(
    payload: Mapping[str, object], *, symbol: str
) -> tuple[list[Point], int, int]:
    """Parse the keyed API's ``observations`` list, where a missing value is ``"."``."""
    raw = payload.get("observations")
    if not isinstance(raw, list):
        raise SourceUnavailable(f"{symbol}: observations is {type(raw).__name__}, expected a list")

    points: list[Point] = []
    skipped_missing = 0
    skipped_non_positive = 0
    for entry in raw:
        if not isinstance(entry, dict):
            raise SourceUnavailable(f"{symbol}: an observation is not an object: {entry!r}")
        raw_date = entry.get("date")
        if not isinstance(raw_date, str):
            raise SourceUnavailable(f"{symbol}: observation date is {raw_date!r}, expected text")
        day = _parse_date(raw_date)
        if day is None:
            raise SourceUnavailable(f"{symbol}: unparseable observation date {raw_date!r}")
        raw_value = entry.get("value")
        if not isinstance(raw_value, str):
            raise SourceUnavailable(f"{symbol}: observation value is {raw_value!r}, expected text")
        value = _parse_value(raw_value)
        if value is None:
            skipped_missing += 1
            continue
        if value <= 0:
            skipped_non_positive += 1
            continue
        points.append(Point(date=day, close=value, adj_close=value))
    return points, skipped_missing, skipped_non_positive


def _parse_date(raw: str) -> dt.date | None:
    """Parse FRED's ``YYYY-MM-DD`` observation date, or return ``None`` for junk."""
    try:
        return dt.date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _parse_value(raw: str) -> Decimal | None:
    """Parse one observation, returning ``None`` for the two missing-value spellings.

    An empty field (what the CSV really sends) and ``"."`` (what the JSON API sends) are the
    same thing: an observation the source declined to publish. Neither is a zero.
    """
    text = raw.strip()
    if not text or text == MISSING_TOKEN:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _note(*, route: str, skipped_missing: int, skipped_non_positive: int) -> str:
    """Assemble the rider: the route used, then whatever the body forced us to skip."""
    parts = [f"via {route}"]
    if skipped_missing:
        parts.append(f"{skipped_missing} observation(s) missing and skipped")
    if skipped_non_positive:
        parts.append(
            f"{skipped_non_positive} observation(s) skipped as non-positive "
            "(Point requires a positive value)"
        )
    return "; ".join(parts)
