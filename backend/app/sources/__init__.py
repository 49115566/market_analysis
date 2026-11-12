"""Data sources: adapters behind one interface, plus the shared HTTP layer.

:data:`SOURCE_NAMES` and :func:`build_sources` live here rather than in the CLI so that the
set of adapter names has exactly one definition. The registry validator checks symbol and
priority keys against it, so a new adapter becomes usable in the registry by existing — not by
someone remembering to edit a second hardcoded list. Both are the *construction* of adapters;
choosing between them per series is the refresh loop's job.
"""

from __future__ import annotations

from app.sources.base import (
    Basis,
    Measure,
    Point,
    SeriesSpec,
    Source,
    SourceEmpty,
    SourceError,
    SourceSeries,
    SourceUnavailable,
    resolve_basis,
    sorted_unique_points,
)
from app.sources.bundled import BundledDataError, BundledSource
from app.sources.coingecko import CoinGeckoSource
from app.sources.fred import FredSource
from app.sources.http import HttpClient
from app.sources.stooq import StooqSource
from app.sources.yahoo import YahooSource

__all__ = [
    "KEYED_SOURCE_NAMES",
    "SOURCE_NAMES",
    "Basis",
    "BundledDataError",
    "BundledSource",
    "CoinGeckoSource",
    "FredSource",
    "HttpClient",
    "Measure",
    "Point",
    "SeriesSpec",
    "Source",
    "SourceEmpty",
    "SourceError",
    "SourceSeries",
    "SourceUnavailable",
    "StooqSource",
    "YahooSource",
    "build_sources",
    "resolve_basis",
    "sorted_unique_points",
]

# Every adapter's ``name``, derived from the classes themselves. ``BundledSource`` is in the
# set even though it keys off ``spec.id`` rather than a symbol: it is a legitimate priority
# entry, just not one that needs a ``symbols`` mapping.
SOURCE_NAMES: frozenset[str] = frozenset(
    {
        YahooSource.name,
        StooqSource.name,
        CoinGeckoSource.name,
        FredSource.name,
        BundledSource.name,
    }
)

# The adapters that accept an API key: the one place a stored key changes a request. Named here
# rather than derived from ``build_sources``' signature, so a second keyed adapter is a change to
# ``build_sources`` *and* to this set — an edit that is visible rather than inferred. Kept beside
# ``SOURCE_NAMES`` because it is the same kind of fact: which names mean something to a fetch.
KEYED_SOURCE_NAMES: frozenset[str] = frozenset({"fred"})


def build_sources(http: HttpClient, *, fred_api_key: str | None = None) -> dict[str, Source]:
    """Build every adapter, keyed by its ``name``.

    ``fred_api_key`` is passed in rather than read here so a caller decides whether the key
    comes from the environment (:meth:`FredSource.from_env`) or not at all; both routes stay
    available without this function touching ``os.environ``. Since M6 it can also come from the
    ``provider_key`` table, which is what ``POST /api/settings/keys`` writes.
    """
    fred = FredSource(http) if fred_api_key is None else FredSource(http, api_key=fred_api_key)
    return {
        YahooSource.name: YahooSource(http),
        StooqSource.name: StooqSource(http),
        CoinGeckoSource.name: CoinGeckoSource(http),
        FredSource.name: fred,
        BundledSource.name: BundledSource(),
    }
