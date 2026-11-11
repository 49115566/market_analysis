"""The Yahoo Finance chart adapter — the only keyless source that works reliably.

Endpoint: ``/v8/finance/chart/<symbol>?period1=&period2=&interval=1d``.

Four behaviours here are load-bearing, each verified against the live API while planning:

* **Full history needs a negative ``period1``** (Trap A). ``period1=0`` starts at 1970-01-02
  and silently drops 45 years of ``^GSPC``; a negative epoch reaches 1927.
* **Dates come from ``meta.gmtoffset``, not UTC** (Trap D), or a bar whose session straddles
  UTC midnight lands on the wrong calendar day.
* **``adjclose`` present does not mean total return** (Trap B): for indices it equals
  ``close`` exactly, so the basis is decided by comparing the two columns.
* **``quote.close`` contains nulls** on some bars. They are skipped, never zero-filled: a
  zero would poison every downstream percentage change.

A malformed 200 payload raises :class:`SourceUnavailable` rather than a parse error: the
source is misbehaving, so falling through to the next source is the right response, and the
message names the missing field.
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
    resolve_basis,
    sorted_unique_points,
)
from app.sources.http import HttpClient, utc_now

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

# 1900-01-01. Yahoo's history for the oldest indices predates 1970, and ``period1=0``
# truncates at 1970-01-02, so "everything" has to be asked for with a negative epoch.
FULL_HISTORY_PERIOD1 = -2208988800

INTERVAL = "1d"

SECONDS_PER_DAY = 86400


class YahooSource:
    """Fetch daily bars for any symbol Yahoo carries, keyless.

    ``now`` is injected so a test can pin ``period2`` and ``fetched_at`` instead of
    depending on the wall clock.
    """

    name = "yahoo"

    def __init__(self, http: HttpClient, *, now: Callable[[], dt.datetime] = utc_now) -> None:
        """Bind the shared HTTP layer and the clock."""
        self._http = http
        self._now = now

    def supports(self, spec: SeriesSpec) -> bool:
        """Return whether the registry carries a Yahoo symbol for ``spec``."""
        return "yahoo" in spec.symbols

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Fetch ``spec``; a missing range means everything Yahoo has for the symbol.

        ``start`` and ``end`` are both inclusive calendar dates. An omitted ``start`` sends
        the negative full-history epoch (Trap A) rather than ``0``.
        """
        symbol = spec.symbols.get("yahoo")
        if symbol is None:
            raise ValueError(f"series {spec.id!r} has no yahoo symbol")

        now = self._now()
        period1 = FULL_HISTORY_PERIOD1 if start is None else _epoch(start)
        # Yahoo's period2 is exclusive, so an inclusive end date needs the whole day added.
        period2 = int(now.timestamp()) if end is None else _epoch(end) + SECONDS_PER_DAY
        payload = self._http.get_json(
            CHART_URL.format(symbol=symbol),
            params={"period1": period1, "period2": period2, "interval": INTERVAL},
        )

        chart = _as_dict(payload.get("chart"), field="chart", symbol=symbol)
        error = chart.get("error")
        if error is not None:
            raise SourceEmpty(f"{symbol}: {_describe_error(error)}")
        raw_results = chart.get("result")
        if raw_results is None:
            # A null result with a null error is Yahoo's way of saying "nothing here".
            raise SourceEmpty(f"{symbol}: chart.result is null")
        results = _as_list(raw_results, field="chart.result", symbol=symbol)
        if not results:
            raise SourceEmpty(f"{symbol}: chart.result is empty")

        result = _as_dict(results[0], field="chart.result[0]", symbol=symbol)
        meta = _as_dict(result.get("meta"), field="chart.result[0].meta", symbol=symbol)
        offset_seconds = _as_int(_defaulted(meta, "gmtoffset", 0), field="meta.gmtoffset")
        exchange_tz = dt.timezone(dt.timedelta(seconds=offset_seconds))

        timestamps = _as_list(result.get("timestamp"), field="timestamp", symbol=symbol)
        indicators = _as_dict(result.get("indicators"), field="indicators", symbol=symbol)
        quotes = _as_list(indicators.get("quote"), field="indicators.quote", symbol=symbol)
        if not quotes:
            raise SourceUnavailable(f"{symbol}: indicators.quote is empty")
        quote = _as_dict(quotes[0], field="indicators.quote[0]", symbol=symbol)
        closes = _as_list(quote.get("close"), field="indicators.quote[0].close", symbol=symbol)
        # A missing adjclose block must not shorten the zip to nothing: pad it so the
        # per-bar fallback below makes every such bar price-only.
        adj_closes = _adj_closes(indicators, symbol) or [None] * len(closes)

        points: list[Point] = []
        skipped_null = 0
        skipped_non_positive = 0
        adjusted_missing = 0
        # The three arrays are not guaranteed to be equal length, so a short one simply ends
        # the zip rather than raising: a usable prefix beats failing the whole series.
        for stamp, raw_close, raw_adj in zip(timestamps, closes, adj_closes, strict=False):
            close = _to_decimal(raw_close, field="close", symbol=symbol)
            if close is None:
                # A null close is a real hole in the source's answer (a halted session or a
                # placeholder row). Skip it; zero-filling would fabricate a -100% move.
                skipped_null += 1
                continue
            if close <= 0:
                skipped_non_positive += 1
                continue
            adj = _to_decimal(raw_adj, field="adjclose", symbol=symbol)
            if adj is None or adj <= 0:
                # The series stays usable, but this bar is price-only from here on.
                adj = close
                adjusted_missing += 1
            seconds = _as_int(stamp, field="timestamp[]")
            day = dt.datetime.fromtimestamp(seconds, tz=exchange_tz).date()
            points.append(Point(date=day, close=close, adj_close=adj))

        ordered = sorted_unique_points(points)
        if not ordered:
            raise SourceEmpty(f"{symbol}: no usable closes in {len(timestamps)} bars")

        source_currency = _present(meta.get("currency"))
        return SourceSeries(
            points=ordered,
            source=self.name,
            currency=_currency(meta, spec),
            basis=resolve_basis(ordered),
            measure=spec.measure,
            truncated=False,
            fetched_at=now,
            note=_note(
                fallback_currency=None if source_currency else spec.currency,
                skipped_null=skipped_null,
                skipped_non_positive=skipped_non_positive,
                adjusted_missing=adjusted_missing,
            ),
        )


def _adj_closes(indicators: Mapping[str, object], symbol: str) -> Sequence[object]:
    """Return ``indicators.adjclose[0].adjclose``, or an empty list when it is absent.

    Some chart responses omit the block entirely; that is a price-only answer rather than a
    failure, so the caller substitutes ``close`` bar by bar.
    """
    blocks = indicators.get("adjclose")
    if blocks is None:
        return []
    parsed = _as_list(blocks, field="indicators.adjclose", symbol=symbol)
    if not parsed:
        return []
    block = _as_dict(parsed[0], field="indicators.adjclose[0]", symbol=symbol)
    return _as_list(block.get("adjclose"), field="indicators.adjclose[0].adjclose", symbol=symbol)


def _currency(meta: Mapping[str, object], spec: SeriesSpec) -> str:
    """Return the payload's currency, falling back to the registry for ``^STOXX50E``.

    ``^STOXX50E`` reports ``currency: None``. The registry's value is authoritative when the
    source declines to say, and the note records that the fallback happened.
    """
    raw = meta.get("currency")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return spec.currency


def _note(
    *,
    fallback_currency: str | None,
    skipped_null: int,
    skipped_non_positive: int,
    adjusted_missing: int,
) -> str:
    """Assemble the human-readable rider for whatever the payload forced us to do."""
    parts: list[str] = []
    if fallback_currency is not None:
        parts.append(f"currency {fallback_currency} taken from the registry (source sent none)")
    if skipped_null:
        parts.append(f"{skipped_null} bar(s) skipped with a null close")
    if skipped_non_positive:
        parts.append(f"{skipped_non_positive} bar(s) skipped as non-positive")
    if adjusted_missing:
        parts.append(f"{adjusted_missing} bar(s) had no usable adjclose and are price-only")
    return "; ".join(parts)


def _epoch(day: dt.date) -> int:
    """Convert a calendar date to the epoch second Yahoo means at UTC midnight."""
    return int(dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC).timestamp())


def _present(value: object) -> bool:
    """Return whether a JSON scalar is a non-blank string."""
    return isinstance(value, str) and bool(value.strip())


def _defaulted(meta: Mapping[str, object], key: str, fallback: object) -> object:
    """Read ``meta[key]``, treating an explicit JSON null like an absent key."""
    value = meta.get(key)
    return fallback if value is None else value


def _describe_error(error: object) -> str:
    """Render ``chart.error`` as ``code: description``, tolerating an unexpected shape."""
    if isinstance(error, Mapping):
        code = error.get("code")
        description = error.get("description")
        text = f"{code}: {description}" if code is not None else str(description)
        return text.strip() or "unspecified chart error"
    return str(error).strip() or "unspecified chart error"


def _as_dict(value: object, *, field: str, symbol: str = "") -> dict[str, object]:
    """Narrow a parsed JSON value to an object, or raise naming the field that was wrong."""
    if not isinstance(value, dict):
        raise SourceUnavailable(
            f"{_label(symbol)}: {field} is {type(value).__name__}, expected an object"
        )
    return {str(key): item for key, item in value.items()}


def _as_list(value: object, *, field: str, symbol: str = "") -> list[object]:
    """Narrow a parsed JSON value to a list, or raise naming the field that was wrong."""
    if not isinstance(value, list):
        raise SourceUnavailable(
            f"{_label(symbol)}: {field} is {type(value).__name__}, expected a list"
        )
    return list(value)


def _as_int(value: object, *, field: str, symbol: str = "") -> int:
    """Narrow a JSON number to ``int``, rejecting booleans and fractional surprises."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise SourceUnavailable(f"{_label(symbol)}: {field} is {value!r}, expected an integer")
    return value


def _to_decimal(value: object, *, field: str, symbol: str = "") -> Decimal | None:
    """Parse a JSON price as ``Decimal``, returning ``None`` for an explicit JSON null.

    ``Decimal(str(value))`` preserves the digits Yahoo actually sent. ``Decimal(value)`` on a
    float would surface binary artefacts such as ``4567.7899999999997``, so that "cleanup"
    must not be applied later. ``NaN`` and the infinities reach the caller, which rejects
    them the same way it rejects a null.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise SourceUnavailable(
            f"{_label(symbol)}: {field} is {type(value).__name__}, expected a number"
        )
    try:
        return Decimal(str(value))
    except InvalidOperation:
        raise SourceUnavailable(f"{_label(symbol)}: {field} is not a number: {value!r}") from None


def _label(symbol: str) -> str:
    """Render the symbol prefix for an error message, or just ``yahoo`` without one."""
    return symbol or "yahoo"
