"""The Stooq CSV adapter, and the bot wall it currently answers with.

Endpoint: ``/q/d/l/?s=<symbol>&i=d``, optionally bounded with ``d1``/``d2``.

Every path tried against Stooq — a real symbol, an unknown one, its own database page, with
and without a browser ``User-Agent`` and ``Accept: text/csv`` — answered ``200`` with the
same 796-byte HTML page, which runs a SHA-256 proof-of-work and POSTs the result to
``/__verify``. So detection cannot key off the status code or the content type: the body is
sniffed, and any HTML answer is reported as :class:`SourceUnavailable` so the refresh loop
falls through to the next source. Solving the proof-of-work to get around the wall is
deliberately not implemented here.

The CSV itself is ``Date,Open,High,Low,Close,Volume``. Stooq publishes no adjusted close, so
every point is price-only and ``adj_close`` is the close.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Callable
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

CSV_URL = "https://stooq.com/q/d/l/"

# Stooq's own "this symbol produced nothing" body, as opposed to a wall or a bad request.
NO_DATA_TOKENS = frozenset({"no data", "brak danych"})

# Markers of the JavaScript challenge page. The page is 796 bytes today; these markers are
# what actually identify it, because the nonce and the byte count can both change.
CHALLENGE_MARKERS = ("requires javascript", "/__verify", "<noscript")

# Values Stooq writes instead of a number. They are gaps, never zeros: a zero close would
# fabricate a -100% move in every downstream percentage change.
MISSING_TOKENS = frozenset({"", "n/a", "na", "-", "null", "none"})


class StooqSource:
    """Fetch daily price bars from Stooq's CSV download endpoint."""

    name = "stooq"

    def __init__(self, http: HttpClient, *, now: Callable[[], dt.datetime] = utc_now) -> None:
        """Bind the shared HTTP layer and the clock used for ``fetched_at``."""
        self._http = http
        self._now = now

    def supports(self, spec: SeriesSpec) -> bool:
        """Return whether the registry carries a Stooq symbol for ``spec``."""
        return "stooq" in spec.symbols

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Fetch ``spec`` as a price-only series, or raise one of the two failure classes.

        ``start`` and ``end`` are inclusive calendar dates and travel as Stooq's ``d1`` and
        ``d2`` (``YYYYMMDD``).
        """
        symbol = spec.symbols.get("stooq")
        if symbol is None:
            raise ValueError(f"series {spec.id!r} has no stooq symbol")

        params = {"s": symbol, "i": "d"}
        if start is not None:
            params["d1"] = start.strftime("%Y%m%d")
        if end is not None:
            params["d2"] = end.strftime("%Y%m%d")

        response = self._http.get(CSV_URL, params=params)
        text = _decode(response.content)
        _sniff(text, symbol=symbol)

        points, skipped_missing, skipped_bad = _parse_csv(text, symbol=symbol)
        ordered = sorted_unique_points(points)
        if not ordered:
            raise SourceEmpty(
                f"{symbol}: no usable closes ({skipped_missing} missing, {skipped_bad} unparseable)"
            )

        note = "price-only, no adjusted close"
        if skipped_missing or skipped_bad:
            note += (
                f"; {skipped_missing} row(s) skipped with no close, "
                f"{skipped_bad} row(s) unparseable"
            )
        return SourceSeries(
            points=ordered,
            source=self.name,
            currency=spec.currency,
            basis="price",
            measure=spec.measure,
            truncated=False,
            fetched_at=self._now(),
            note=note,
        )


def _decode(body: bytes) -> str:
    """Decode a response body as UTF-8, dropping a BOM if Stooq ever sends one.

    ``httpx.Response.text`` picks its encoding from the headers, which Stooq does not always
    send for a CSV; decoding the bytes ourselves keeps the parse independent of that.
    """
    return body.decode("utf-8-sig", errors="replace")


def _sniff(text: str, *, symbol: str) -> None:
    """Raise ``SourceUnavailable`` unless ``text`` is plausibly a Stooq CSV payload.

    Order matters: a ZIP first (Stooq's database export), then any HTML answer, because the
    challenge page is HTML served with a ``200`` and a plausible content type.
    """
    stripped = text.lstrip()
    if not stripped:
        raise SourceUnavailable(f"{symbol}: empty body from the Stooq CSV endpoint")

    if stripped.startswith("PK"):
        raise SourceUnavailable(f"{symbol}: Stooq returned a ZIP archive, not a CSV")

    lowered = stripped[:400].lower()
    looks_html = stripped.startswith("<") or "!doctype" in lowered or "<html" in lowered
    if looks_html or any(marker in lowered for marker in CHALLENGE_MARKERS):
        challenge = any(marker in lowered for marker in CHALLENGE_MARKERS)
        kind = "JavaScript challenge page" if challenge else "HTML page"
        raise SourceUnavailable(
            f"{symbol}: Stooq answered with a {kind} ({len(text)} characters), not CSV; "
            "the download endpoint is behind a browser verification wall"
        )

    if stripped.splitlines()[0].strip().lower() in NO_DATA_TOKENS:
        raise SourceEmpty(f"{symbol}: Stooq says it has no data for this symbol")


def _parse_csv(text: str, *, symbol: str) -> tuple[list[Point], int, int]:
    """Parse the CSV body into points, returning the list and the two skip counts.

    The header must contain ``date`` and ``close`` (any capitalisation). Stooq publishes no
    adjusted close, so ``adj_close`` mirrors ``close``. A row with no close is a gap and is
    counted, never zero-filled.
    """
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise SourceUnavailable(f"{symbol}: Stooq CSV body has no rows")

    header = [field.strip().lower() for field in rows[0]]
    if "date" not in header or "close" not in header:
        raise SourceUnavailable(
            f"{symbol}: unexpected Stooq CSV header {rows[0]!r}; "
            "expected date,open,high,low,close,volume"
        )
    date_at = header.index("date")
    close_at = header.index("close")
    needed = max(date_at, close_at)

    points: list[Point] = []
    skipped_missing = 0
    skipped_bad = 0
    for row in rows[1:]:
        if not any(field.strip() for field in row):
            continue
        if len(row) <= needed:
            skipped_bad += 1
            continue
        day = _parse_date(row[date_at])
        if day is None:
            skipped_bad += 1
            continue
        close = _parse_decimal(row[close_at])
        if close is None:
            skipped_missing += 1
            continue
        if close <= 0:
            # Not a price. Counted as a gap for the same reason a missing close is.
            skipped_missing += 1
            continue
        points.append(Point(date=day, close=close, adj_close=close))
    return points, skipped_missing, skipped_bad


def _parse_date(raw: str) -> dt.date | None:
    """Parse Stooq's ``YYYY-MM-DD`` date, or return ``None`` for an unusable field."""
    try:
        return dt.date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _parse_decimal(raw: str) -> Decimal | None:
    """Parse a close, returning ``None`` for Stooq's missing-value tokens or junk."""
    text = raw.strip()
    if text.lower() in MISSING_TOKENS:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    return value
