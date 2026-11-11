"""Build the committed reference dataset offline mode reads: one file per registry series.

This script is the only networked code path in phase 2 that is not an adapter, and it runs
once, by hand, so its output can be reviewed and committed. Everything it produces lives under
``app/data/reference``:

* ``demo/<slug>.csv.gz`` — one gzipped CSV per registry series, ``date,close,adj_close``, the
  full history that series' own source priority answers with.
* ``cpi_us_monthly.csv`` — the FRED ``CPIAUCSL`` monthly index, taken through the keyless
  ``fredgraph.csv`` route, with a three-line provenance header. It is a committed reference file
  rather than a demo one because CPI is something the app reads rather than a market it tracks:
  it is deliberately **not** a registry entry, so nothing here ingests it.
* ``manifest.json`` — the reviewable half of the bundle: per series the file, its SHA-256, the
  row count, the first and last date, the source that answered and when. ``bundled.py`` verifies
  every read against those hashes, so a tampered file is a loud failure rather than a silent
  half-read.

Four behaviours are deliberate:

* **Polite, via the one HTTP path.** The script builds the same ``HttpClient`` the CLI does, so
  Yahoo keeps its 2 s per-host pacing and every request carries the browser ``User-Agent``.
  There is no second client and no flag that widens the rate.
* **Resumable.** A series whose manifest entry is present, whose file still hashes and whose
  capture is inside ``--max-age-hours`` is reused rather than refetched. A run interrupted by a
  429 costs a second invocation, not the whole bundle.
* **Deterministic bytes.** gzip is written at level 9 with a fixed ``mtime`` of 0, so rebuilding
  unchanged data produces identical files instead of rewriting every hash and turning the diff
  into noise.
* **Loud about failure.** A registry series no source answered for makes the script exit
  non-zero, because a partial bundle that looks finished is exactly what offline mode would then
  trust.

Usage, from ``backend/``::

    uv run python -m scripts.build_reference_data            # build or resume
    uv run python -m scripts.build_reference_data --force    # refetch everything
    uv run python -m scripts.build_reference_data --only sp500

The commit is the point: run it with the network on, inspect ``manifest.json`` and the per-file
row counts, then commit both the data and this script.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.sources.base import Source, SourceSeries

# backend/scripts/build_reference_data.py -> backend, which is what ``import app`` needs when the
# file is run by path rather than as ``-m scripts.build_reference_data``.
BACKEND_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_REFERENCE_ROOT = BACKEND_ROOT / "app" / "data" / "reference"
DEMO_DIRNAME = "demo"
MANIFEST_NAME = "manifest.json"

# The CPI reference file and the two facts that give it provenance: the FRED id and the human
# page a reader can check the numbers against. ``cpi_us`` is not a registry series — see the
# module docstring — so its spec is built here rather than loaded from ``registry.yaml``.
CPI_SERIES_ID = "cpi_us"
CPI_FRED_ID = "CPIAUCSL"
CPI_FILENAME = "cpi_us_monthly.csv"
CPI_SERIES_URL = "https://fred.stlouisfed.org/series/CPIAUCSL"

# Level 9 with a fixed mtime is what makes a rebuild byte-identical; gzip otherwise stamps the
# current time into the header and changes every file's hash on every run.
GZIP_COMPRESS_LEVEL = 9
GZIP_FIXED_MTIME = 0

# A capture younger than this is reused rather than refetched, which is what "resumes rather
# than refetching series already present and fresh" means in practice.
DEFAULT_FRESH_HOURS = 24.0

# Exit codes: 0 fully built, 1 some series could not be fetched, 2 the request itself was wrong.
EXIT_OK = 0
EXIT_INCOMPLETE = 1
EXIT_BAD_REQUEST = 2

# Enough of a hash to read in a progress line; the manifest carries all 64 characters.
HASH_PREFIX_CHARS = 12

# The user agent this script sends, passed through ``build_client``'s existing ``user_agent``
# parameter rather than by changing ``app/sources/http.py``.
#
# Measured while building this milestone: Yahoo answers ``429`` to the shared ``http.USER_AGENT``
# — the long "…AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36…" string —
# on every attempt, and ``200`` to this shorter one, alternating the order to rule out pacing. The
# shared constant is a candidate for a fix in the milestone that owns the HTTP layer; until then
# this script needs *a* working header to produce the bundle, and a short honest UA that names
# the project is both the smaller claim and the one Yahoo accepts.
GEN_USER_AGENT = "Mozilla/5.0 (compatible; market-analysis/0.1; local keyless fetch)"


def main(argv: Sequence[str] | None = None) -> int:
    """Build or resume the reference bundle and report what was fetched and what was reused."""
    args = _build_parser().parse_args(argv)
    _ensure_import_path()

    from app.config import settings
    from app.ingest.refresh import describe_attempts, walk_priority
    from app.ingest.registry import RegistryError, load_registry
    from app.sources import build_sources
    from app.sources.http import HttpClient, build_client

    root: Path = DEFAULT_REFERENCE_ROOT if args.root is None else args.root
    try:
        registry = load_registry(args.registry)
    except RegistryError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_BAD_REQUEST

    if args.only is not None and args.only not in {*registry.ids, CPI_SERIES_ID}:
        print(f"the registry has no series {args.only!r}", file=sys.stderr)
        return EXIT_BAD_REQUEST

    targets = [entry for entry in registry.entries if args.only in (None, entry.id)]
    build_cpi = args.only in (None, CPI_SERIES_ID)
    now = dt.datetime.now(dt.UTC)
    manifest_path = root / MANIFEST_NAME
    existing_manifest = _load_manifest(manifest_path)
    records = _existing_records(existing_manifest)
    # ``--force`` and ``--only`` both mean "fetch it again": the first is explicit, and the
    # second is an operator pointing at one series precisely because something is wrong with it.
    reuse = not (args.force or args.only is not None)
    fresh_for = dt.timedelta(hours=args.max_age_hours)

    failures: list[str] = []
    fetched = 0
    (root / DEMO_DIRNAME).mkdir(parents=True, exist_ok=True)

    http = HttpClient(
        build_client(user_agent=GEN_USER_AGENT), min_interval_s=settings.source_min_interval_s
    )
    try:
        sources = build_sources(http, fred_api_key=None)
        for index, entry in enumerate(targets, start=1):
            label = f"[{index}/{len(targets)}] {entry.id}"
            if reuse and _is_fresh(records.get(entry.id), root=root, now=now, max_age=fresh_for):
                print(f"{label}: reused {records[entry.id]['file']} (present and fresh)")
                continue
            series, attempts = walk_priority(entry, sources)
            if series is None:
                detail = describe_attempts(attempts) or "no source was configured"
                failures.append(f"{entry.id}: {detail}")
                continue
            relative = f"{DEMO_DIRNAME}/{entry.id}.csv.gz"
            payload = _series_payload(series)
            _write_atomic(root / relative, payload)
            records[entry.id] = _record(
                file=relative,
                payload=payload,
                series=series,
            )
            fetched += 1
            print(f"{label}: {_describe_record(relative, records[entry.id])}")

        if build_cpi:
            fresh = reuse and _is_fresh(
                records.get(CPI_SERIES_ID), root=root, now=now, max_age=fresh_for
            )
            if fresh:
                print(f"[cpi] {CPI_SERIES_ID}: reused {CPI_FILENAME} (present and fresh)")
            else:
                outcome = _build_cpi(
                    root=root,
                    sources=sources,
                    existing=None if args.force else records.get(CPI_SERIES_ID),
                    max_age=fresh_for,
                    now=now,
                )
                if isinstance(outcome, str):
                    failures.append(outcome)
                else:
                    records[CPI_SERIES_ID] = outcome
                    fetched += 1
                    print(f"[cpi] {CPI_SERIES_ID}: {_describe_record(CPI_FILENAME, outcome)}")
    finally:
        http.close()

    # A resume that fetched nothing has nothing to record. Rewriting ``generated_at`` anyway would
    # make every no-op run dirty the working tree, which is exactly the diff noise the fixed gzip
    # mtime exists to prevent — and it would make "did the resume change anything?" unanswerable
    # from git alone.
    if fetched or not manifest_path.is_file():
        _write_manifest(manifest_path, generated_at=now, records=records)
    total_rows = sum(int(record.get("rows", 0)) for record in records.values())
    print(
        f"{'wrote' if fetched else 'unchanged:'} {len(records)} series ({total_rows} rows) "
        f"under {root}, via {manifest_path.name}"
    )
    if failures:
        print(f"{len(failures)} series could not be fetched:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        print("re-run to resume; the bundle is NOT complete", file=sys.stderr)
        return EXIT_INCOMPLETE
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    """Build the command line: where to write, whether to refetch, and whether to narrow."""
    parser = argparse.ArgumentParser(
        prog="python -m scripts.build_reference_data",
        description=(
            "Fetch every registry series plus FRED CPIAUCSL and write the committed bundle "
            "that offline mode reads."
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"reference directory to write (default: {DEFAULT_REFERENCE_ROOT})",
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
        metavar="PATH",
        help="registry file to read (default: app/data/registry.yaml)",
    )
    parser.add_argument(
        "--only",
        default=None,
        metavar="SLUG",
        help="build one series by slug (or 'cpi_us'), refetching that series regardless of age",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="refetch every series even when the manifest entry is present and fresh",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=DEFAULT_FRESH_HOURS,
        metavar="H",
        help=(
            "reuse a capture younger than this instead of refetching "
            f"(default: {DEFAULT_FRESH_HOURS:g})"
        ),
    )
    return parser


def _ensure_import_path() -> None:
    """Make ``import app`` work when the script is run by path rather than as ``-m scripts``."""
    entry = str(BACKEND_ROOT)
    if entry not in sys.path:
        sys.path.insert(0, entry)


def _build_cpi(
    *,
    root: Path,
    sources: dict[str, Source],
    existing: dict[str, Any] | None,
    max_age: dt.timedelta,
    now: dt.datetime,
) -> dict[str, Any] | str:
    """Fetch CPI and write its committed file, returning its manifest record or a failure note.

    The failure is returned rather than raised: one unreachable series must not abandon the
    other twenty, and the caller has already decided that a missing series makes the run non-zero.
    """
    from app.sources.base import SeriesSpec

    if existing is not None and _is_fresh(existing, root=root, now=now, max_age=max_age):
        return dict(existing)

    spec = SeriesSpec(
        id=CPI_SERIES_ID,
        name="US CPI (all urban consumers)",
        asset_class="rate",
        measure="price",
        currency="USD",
        symbols={"fred": CPI_FRED_ID},
        basis_hint="price",
    )
    fred = sources.get("fred")
    if fred is None:
        return "cpi_us: no 'fred' source is configured"
    try:
        series = fred.fetch(spec)
    except Exception as exc:
        return f"cpi_us: {type(exc).__name__}: {exc}"

    payload = _cpi_payload(series)
    _write_atomic(root / CPI_FILENAME, payload)
    return _record(file=CPI_FILENAME, payload=payload, series=series)


def _cpi_payload(series: SourceSeries) -> bytes:
    """Render CPI as a two-column CSV behind the provenance header.

    Two columns rather than three: a price index has no adjusted close, and ``bundled.py`` reads
    ``date,close`` as "the close is its own adjusted close", which is exactly right here. The
    header is what lets the file explain itself without the manifest beside it — plan §7 asks for
    a provenance header and the retrieval date, and the retrieval date is the fetch's own clock.
    """
    retrieved = series.fetched_at.astimezone(dt.UTC).isoformat()
    lines = [
        f"# FRED series {CPI_FRED_ID} - Consumer Price Index for All Urban Consumers: "
        "All Items (SA, 1982-84=100)",
        f"# source: {CPI_SERIES_URL} via the keyless fredgraph.csv endpoint, "
        "written by backend/scripts/build_reference_data.py",
        f"# retrieved: {retrieved}",
        "date,close",
    ]
    lines.extend(
        f"{point.date.isoformat()},{_decimal_text(point.close)}" for point in series.points
    )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _series_payload(series: SourceSeries) -> bytes:
    """Render one series as the gzipped ``date,close,adj_close`` the bundle carries.

    Three columns always, even for an index whose two columns are identical: the file then has
    one shape, and the basis is decided from the numbers (``resolve_basis``) rather than from the
    header's width.
    """
    lines = ["date,close,adj_close"]
    lines.extend(
        f"{point.date.isoformat()},{_decimal_text(point.close)},{_decimal_text(point.adj_close)}"
        for point in series.points
    )
    text = "\n".join(lines) + "\n"
    return gzip.compress(text.encode("utf-8"), GZIP_COMPRESS_LEVEL, mtime=GZIP_FIXED_MTIME)


def _decimal_text(value: Decimal) -> str:
    """Render a price without exponent notation, which is how the adapters received it.

    ``str(Decimal("1E+3"))`` is ``1E+3``; ``format(value, "f")`` is ``1000``. The second is what
    a CSV column must contain, and it round-trips through ``Decimal`` unchanged.
    """
    return format(value, "f")


def _record(*, file: str, payload: bytes, series: SourceSeries) -> dict[str, Any]:
    """Assemble one manifest entry, hashing the bytes actually written.

    The hash is taken over ``payload`` — the compressed bytes that went to disk — because that is
    what ``bundled.py`` re-reads and verifies. ``fetched_at`` is always offset-aware UTC:
    ``bundled._as_entry`` refuses a naive timestamp, since a naive one would be read as local time
    once stored and would make "when was this captured" a lie.
    """
    return {
        "file": file,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "rows": len(series.points),
        "first_date": series.points[0].date.isoformat(),
        "last_date": series.points[-1].date.isoformat(),
        "source": series.source,
        "fetched_at": series.fetched_at.astimezone(dt.UTC).isoformat(),
    }


def _describe_record(relative: str, record: dict[str, Any]) -> str:
    """Render one progress line: rows, span, source, file and the hash prefix."""
    digest = str(record["sha256"])[:HASH_PREFIX_CHARS]
    return (
        f"{record['rows']} rows {record['first_date']}..{record['last_date']} "
        f"from {record['source']} -> {relative} (sha256 {digest})"
    )


def _is_fresh(
    record: dict[str, Any] | None,
    *,
    root: Path,
    now: dt.datetime,
    max_age: dt.timedelta,
) -> bool:
    """Return whether a manifest entry can be reused instead of refetched.

    Three conditions, all necessary: the entry is present and readable, the file it names is
    still there and still hashes to the recorded digest (so a hand-edited file is rebuilt rather
    than trusted), and the capture is younger than ``max_age``. Anything unreadable is simply
    "not fresh": a refetch is always a safe answer, and this is not the place to raise.
    """
    if not record:
        return False
    relative = record.get("file")
    digest = record.get("sha256")
    fetched_at = record.get("fetched_at")
    if not isinstance(relative, str) or not isinstance(digest, str):
        return False
    captured = _parse_timestamp(fetched_at)
    if captured is None or now - captured > max_age:
        return False
    path = root / relative
    if not path.is_file():
        return False
    return hashlib.sha256(path.read_bytes()).hexdigest() == digest.lower()


def _parse_timestamp(raw: object) -> dt.datetime | None:
    """Parse a manifest ``fetched_at``, treating anything naive or unparseable as not fresh."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.UTC)


def _load_manifest(path: Path) -> dict[str, Any]:
    """Read the existing manifest, or return an empty one when there is nothing to resume from.

    A manifest that exists but will not parse is *not* fatal: this script is the thing that writes
    it, and refusing to rebuild because the old one is corrupt would leave the operator with no
    way forward. It is reported, then replaced.
    """
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ignoring unreadable {path}: {exc}", file=sys.stderr)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _existing_records(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the manifest's usable ``series`` records, dropping entries that cannot be trusted.

    A dropped entry is simply refetched, which is the safe direction: the alternative is carrying
    a record whose ``source`` or ``sha256`` is not a string into the written manifest, where
    ``bundled.py`` would refuse the read and take the whole series offline with it.
    """
    series = manifest.get("series")
    if not isinstance(series, dict):
        return {}
    return {
        str(key): value
        for key, value in series.items()
        if isinstance(value, dict)
        and isinstance(value.get("file"), str)
        and isinstance(value.get("sha256"), str)
        and isinstance(value.get("source"), str)
        and bool(str(value["source"]).strip())
    }


def _write_manifest(path: Path, *, generated_at: dt.datetime, records: dict[str, Any]) -> None:
    """Write the manifest with sorted series keys, so a rebuild produces a stable diff.

    Entries this run did not touch are preserved: ``--only`` and a resumed run both depend on
    that, and dropping them would quietly shrink the bundle to whatever was fetched last.
    """
    document = {
        "generated_at": generated_at.astimezone(dt.UTC).isoformat(),
        "series": {series_id: records[series_id] for series_id in sorted(records)},
    }
    text = json.dumps(document, indent=2) + "\n"
    _write_atomic(path, text.encode("utf-8"))


def _write_atomic(path: Path, payload: bytes) -> None:
    """Write ``payload`` to ``path`` via a sibling temporary file and one rename.

    A bundle file that is half-written because the script was interrupted is worse than one that
    was never written: the manifest would describe bytes that are not on disk. The rename is
    atomic within a directory, so a reader sees the old file or the new one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(payload)
    temporary.replace(path)


if __name__ == "__main__":
    raise SystemExit(main())
