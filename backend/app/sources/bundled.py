"""The bundled reference-data adapter: committed CSVs, checksum-verified on every read.

This is what offline mode falls back to, so it must be honest about provenance and strict
about integrity. A file on disk that does not match its recorded SHA-256 is *corrupt*, not
*unavailable*: there is no other source to fall through to when the network is off, and a
silent half-read would put fabricated numbers into the database. So corruption raises
:class:`BundledDataError`, a :class:`~app.sources.base.SourceError` that is neither
``SourceUnavailable`` nor ``SourceEmpty``; the refresh loop treats anything else as a
per-series failure, which is exactly right here.

The manifest is a JSON document mapping a series id to the file that carries it:

```json
{
  "generated_at": "2026-11-11T07:20:00+00:00",
  "series": {
    "sp500": {
      "file": "demo/sp500.csv.gz",
      "sha256": "…64 hex characters…",
      "rows": 15,
      "first_date": "2026-10-20",
      "last_date": "2026-11-10",
      "source": "yahoo",
      "fetched_at": "2026-11-11T07:20:00+00:00"
    }
  }
}
```

``fetched_at`` is the **manifest's** capture time rather than the moment of reading, so a
series ingested offline reports when the data was really collected. ``BundledDataError`` lives
here rather than in ``base.py`` so the adapter contract itself stays unchanged.

The files themselves are CSV with two or three columns: ``date,close`` or
``date,close,adj_close``. The CPI reference file is the two-column case, where the close is
its own adjusted close.

A file may open with a **comment block**: contiguous lines beginning with ``#`` before the
``date`` header. That is how ``reference/cpi_us_monthly.csv`` carries its provenance (the FRED
series id, the source URL and the retrieval date) inside the file rather than only beside it, so
a reader who finds the file alone still knows where it came from. Only a *leading* block is
skipped: a ``#`` line after the header is a data row that fails to parse, which is the honest
reading of a file whose structure has drifted.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.sources.base import (
    Point,
    SeriesSpec,
    SourceEmpty,
    SourceError,
    SourceSeries,
    resolve_basis,
    sorted_unique_points,
)

# Where the committed dataset lives. `scripts/build_reference_data.py` writes it; the files are
# committed, so this path is present in a checkout and offline mode can resolve every registry
# series from it. A build without the data simply has no manifest here, which is why
# ``supports()`` tolerates that state instead of raising.
DEFAULT_REFERENCE_ROOT = Path(__file__).parents[1] / "data" / "reference"
DEFAULT_MANIFEST_NAME = "manifest.json"

# The prefix length used when naming the hash in a note: enough to be checked by eye against
# a manifest, short enough to sit in one line of a CLI listing.
HASH_PREFIX_CHARS = 12

# gzip's magic number, checked instead of trusting the file extension alone.
GZIP_MAGIC = b"\x1f\x8b"

MISSING_TOKENS = frozenset({"", "n/a", "na", "-", "null", "none", "."})


class BundledDataError(SourceError):
    """The committed bundle is missing, corrupt, or does not match its recorded hash.

    Deliberately not a subclass of ``SourceUnavailable`` or ``SourceEmpty``: a corrupt file
    on disk is a per-series failure the operator has to fix, not a reason to try the next
    source or to flag a healthy series.
    """


class BundledSource:
    """Read one series out of the committed reference dataset.

    ``root`` is injected so the adapter tests read fixtures and never touch
    ``app/data/reference``; production passes nothing and gets
    :data:`DEFAULT_REFERENCE_ROOT`. The manifest is loaded once per instance and cached, so a
    refresh of twenty series parses it once.
    """

    name = "bundled"

    def __init__(self, root: Path | None = None, *, manifest_path: Path | None = None) -> None:
        """Bind the reference root and the manifest location, both overridable."""
        self._root = DEFAULT_REFERENCE_ROOT if root is None else root
        self._manifest_path = (
            self._root / DEFAULT_MANIFEST_NAME if manifest_path is None else manifest_path
        )
        self._manifest: Mapping[str, object] | None = None
        self._loaded = False

    def supports(self, spec: SeriesSpec) -> bool:
        """Return whether the manifest carries an entry for ``spec``.

        A missing manifest is not an error — it is the state of the tree before the data
        milestone lands, and offline mode should flag a series rather than crash. A manifest
        that exists but cannot be parsed *is* an error, because it means the bundle is broken
        and every subsequent read would be a guess.
        """
        manifest = self._load()
        if manifest is None:
            return False
        return spec.id in _entries(manifest)

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Read ``spec`` from the bundle, verifying its checksum before parsing it.

        ``start`` and ``end`` filter the returned points inclusively. They do not narrow the
        file read: a committed file is small and its hash covers the whole file.
        """
        manifest = self._load()
        if manifest is None:
            raise BundledDataError(
                f"{spec.id}: no bundle at {self._manifest_path}; "
                "the reference dataset has not been built"
            )

        entry = _entries(manifest).get(spec.id)
        if entry is None:
            raise ValueError(f"series {spec.id!r} is not in the bundled manifest")
        record = _as_entry(entry, series_id=spec.id)

        raw = self._read_verified(spec.id, record)
        text = _decompress(raw, series_id=spec.id).decode("utf-8-sig", errors="replace")
        points, skipped = _parse_csv(text, series_id=spec.id)
        ordered = sorted_unique_points(points)
        if not ordered:
            raise SourceEmpty(f"{spec.id}: bundled file {record.file} has no usable rows")

        windowed = [
            point
            for point in ordered
            if (start is None or point.date >= start) and (end is None or point.date <= end)
        ]
        if not windowed:
            raise SourceEmpty(
                f"{spec.id}: bundled file {record.file} has no rows in the requested range"
            )

        return SourceSeries(
            points=windowed,
            source=self.name,
            currency=spec.currency,
            basis=resolve_basis(windowed),
            measure=spec.measure,
            truncated=False,
            fetched_at=record.fetched_at,
            note=_note(record=record, skipped=skipped),
        )

    def _load(self) -> Mapping[str, object] | None:
        """Return the parsed manifest, or ``None`` when the bundle has not been built yet.

        Cached after the first successful read. ``_loaded`` is tracked separately from the
        value because ``None`` is a real answer here ("no manifest"), not a cache miss.
        """
        if self._loaded:
            return self._manifest
        path = self._manifest_path
        if not path.is_file():
            self._loaded = True
            self._manifest = None
            return None
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BundledDataError(f"manifest {path} is unreadable: {exc}") from None
        if not isinstance(parsed, dict):
            raise BundledDataError(
                f"manifest {path} is {type(parsed).__name__}, expected a JSON object"
            )
        self._manifest = {str(key): value for key, value in parsed.items()}
        self._loaded = True
        return self._manifest

    def _read_verified(self, series_id: str, record: _Entry) -> bytes:
        """Read the entry's file and check its SHA-256 against the manifest.

        The hash covers the bytes **as committed**, so it is checked before any decompression:
        a checksum of the decompressed stream would pass a file whose gzip container was
        tampered with in a way that still inflated cleanly.
        """
        path = self._root / record.file
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise BundledDataError(f"{series_id}: bundled file {path} is unreadable: {exc}") from (
                None
            )
        digest = hashlib.sha256(raw).hexdigest()
        if digest != record.sha256:
            raise BundledDataError(
                f"{series_id}: checksum mismatch for {record.file}: "
                f"manifest says {record.sha256[:HASH_PREFIX_CHARS]}, file is "
                f"{digest[:HASH_PREFIX_CHARS]}"
            )
        return raw


class _Entry:
    """One verified manifest entry, narrowed from JSON into the fields a read needs."""

    __slots__ = ("fetched_at", "file", "sha256", "source")

    def __init__(self, *, file: str, sha256: str, fetched_at: dt.datetime, source: str) -> None:
        """Hold the four fields a fetch actually uses."""
        self.file = file
        self.sha256 = sha256
        self.fetched_at = fetched_at
        self.source = source


def _entries(manifest: Mapping[str, object]) -> Mapping[str, object]:
    """Return the manifest's ``series`` mapping, or an empty one if it is absent.

    A manifest without a ``series`` object is treated as carrying no series rather than as
    corrupt: that is what an empty-but-valid bundle looks like.
    """
    series = manifest.get("series")
    if not isinstance(series, dict):
        return {}
    return {str(key): value for key, value in series.items()}


def _as_entry(value: object, *, series_id: str) -> _Entry:
    """Narrow one manifest entry, naming the field that is wrong if it cannot be read."""
    if not isinstance(value, dict):
        raise BundledDataError(
            f"{series_id}: manifest entry is {type(value).__name__}, expected an object"
        )
    file = value.get("file")
    if not isinstance(file, str) or not file.strip():
        raise BundledDataError(f"{series_id}: manifest entry has no 'file'")
    sha256 = value.get("sha256")
    if not isinstance(sha256, str) or len(sha256) != 64:
        raise BundledDataError(
            f"{series_id}: manifest entry needs a 64-character sha256, got {sha256!r}"
        )
    raw_fetched = value.get("fetched_at")
    if not isinstance(raw_fetched, str):
        raise BundledDataError(f"{series_id}: manifest entry has no 'fetched_at' timestamp")
    fetched_at = _parse_timestamp(raw_fetched, series_id=series_id)
    raw_source = value.get("source")
    source = raw_source.strip() if isinstance(raw_source, str) else "unknown"
    return _Entry(
        file=file.strip(),
        sha256=sha256.lower(),
        fetched_at=fetched_at,
        source=source or "unknown",
    )


def _parse_timestamp(raw: str, *, series_id: str) -> dt.datetime:
    """Parse the manifest's capture time, refusing a naive timestamp.

    A naive value would be read as local time once written to SQLite, which is the exact bug
    ``SourceSeries`` refuses. The manifest therefore has to say ``Z`` or an offset.
    """
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        raise BundledDataError(f"{series_id}: fetched_at is not ISO-8601: {raw!r}") from None
    if parsed.tzinfo is None:
        raise BundledDataError(
            f"{series_id}: fetched_at {raw!r} has no timezone; the manifest must say Z or an offset"
        )
    return parsed


def _decompress(raw: bytes, *, series_id: str) -> bytes:
    """Inflate ``raw`` if it is gzip, otherwise return it unchanged.

    The magic number is checked rather than the file extension: a ``.csv.gz`` that is really
    plain text is read as plain text, and a plain ``.csv`` that is really gzip is inflated.
    """
    if not raw.startswith(GZIP_MAGIC):
        return raw
    try:
        return gzip.decompress(raw)
    except (OSError, EOFError) as exc:
        raise BundledDataError(f"{series_id}: bundled gzip stream is corrupt: {exc}") from None


def _parse_csv(text: str, *, series_id: str) -> tuple[list[Point], int]:
    """Parse ``date,close[,adj_close]`` rows, returning the points and the skip count.

    Two columns mean the file carries no adjusted close, so ``adj_close`` mirrors ``close`` —
    which is the CPI case. Three columns are read as given, and the basis is then decided by
    comparing the columns rather than by their presence.

    A leading block of ``#`` comment lines is skipped before the header is examined. Only the
    leading block: a file of nothing but comments is still empty, and a non-comment first line
    that is not a ``date`` header is still refused, so the header check keeps its teeth.
    """
    lines: Iterable[str] = (line for line in _strip_leading_comments(text) if line.strip())
    rows = [line.split(",") for line in lines]
    if not rows:
        raise BundledDataError(f"{series_id}: bundled file is empty")

    header = [field.strip().lower() for field in rows[0]]
    if header[:1] != ["date"]:
        raise BundledDataError(
            f"{series_id}: bundled file starts with {rows[0][0]!r}, expected a 'date' header"
        )
    if len(header) not in (2, 3):
        raise BundledDataError(
            f"{series_id}: bundled file has {len(header)} columns, expected 2 or 3: {header!r}"
        )
    has_adjusted = len(header) == 3

    points: list[Point] = []
    skipped = 0
    for row in rows[1:]:
        fields = [field.strip() for field in row]
        if len(fields) < len(header):
            skipped += 1
            continue
        day = _parse_date(fields[0])
        close = _parse_decimal(fields[1])
        if day is None or close is None or close <= 0:
            skipped += 1
            continue
        adjusted = _parse_decimal(fields[2]) if has_adjusted else None
        if adjusted is None or adjusted <= 0:
            adjusted = close
        points.append(Point(date=day, close=close, adj_close=adjusted))
    return points, skipped


def _strip_leading_comments(text: str) -> list[str]:
    """Return ``text``'s lines with the leading commentary removed.

    Comments (``#`` as the first non-blank character) and blank lines are skipped while they
    still form a prefix; the first line that is neither ends the scan and everything from there
    on is returned untouched. A comments-only file therefore comes back empty and still reaches
    the "empty" refusal, while a non-comment first line is never skipped — which is what keeps
    the ``date`` header check authoritative.
    """
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped and not stripped.startswith("#"):
            break
        index += 1
    return lines[index:]


def _parse_date(raw: str) -> dt.date | None:
    """Parse a ``YYYY-MM-DD`` date, or return ``None`` for an unusable field."""
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def _parse_decimal(raw: str) -> Decimal | None:
    """Parse a numeric field, returning ``None`` for a missing token or junk."""
    if raw.lower() in MISSING_TOKENS:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _note(*, record: _Entry, skipped: int) -> str:
    """Name the file, the hash prefix and the upstream source a reader is trusting."""
    parts = [
        f"bundled {record.file} "
        f"(sha256 {record.sha256[:HASH_PREFIX_CHARS]}, upstream {record.source})"
    ]
    if skipped:
        parts.append(f"{skipped} row(s) skipped as unusable")
    return "; ".join(parts)
