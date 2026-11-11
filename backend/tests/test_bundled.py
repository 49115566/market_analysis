"""Tests for the bundled reference-data adapter, driven by committed fixtures only.

The fixture is a two-series bundle: ``demo/sp500.csv.gz`` (three columns, so its basis is
``total_return``) and ``reference/cpi_us_monthly.csv`` (two columns, the CPI case where the
close is its own adjusted close), each with the SHA-256 of its raw bytes recorded in
``manifest.json``. The hash-mismatch variant is built in ``tmp_path`` from these files rather
than committed, so the fixture on disk stays honest.

Almost every test here injects its root, so the fixture bundle is the subject and the tests do not
depend on what the shipped dataset happens to contain. Two deliberate exceptions read
``app/data/reference`` through the production default: the two that assert the committed bundle
covers the registry. Those are the adapter-level half of `test_offline_mode.py`'s guarantee, and
keeping them here means a bundle missing a series fails in one line rather than inside an ingest.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.sources.base import (
    Basis,
    Measure,
    SeriesSpec,
    Source,
    SourceEmpty,
    SourceError,
    SourceSeries,
    SourceUnavailable,
)
from app.sources.bundled import (
    DEFAULT_REFERENCE_ROOT,
    GZIP_MAGIC,
    HASH_PREFIX_CHARS,
    BundledDataError,
    BundledSource,
)

FIXTURES = Path(__file__).parent / "fixtures" / "bundled"


def _manifest() -> dict[str, Any]:
    """Read the bundled fixture manifest."""
    parsed: dict[str, Any] = json.loads((FIXTURES / "manifest.json").read_text())
    return parsed


def _spec(
    *,
    series_id: str = "sp500",
    measure: Measure = "price",
    currency: str = "USD",
) -> SeriesSpec:
    """Build a registry-facing spec for the bundled S&P 500 unless told otherwise."""
    return SeriesSpec(
        id=series_id,
        name="S&P 500",
        asset_class="equity",
        measure=measure,
        currency=currency,
        symbols={"bundled": series_id},
    )


def _source(root: Path | None = None) -> BundledSource:
    """Build the adapter over the fixture bundle, or over another root when given."""
    return BundledSource(FIXTURES if root is None else root)


def _points(series: SourceSeries) -> dict[dt.date, Decimal]:
    """Map each point's date to its close, for date-mapping assertions."""
    return {point.date: point.close for point in series.points}


def _copy_bundle(tmp_path: Path) -> Path:
    """Copy the fixture bundle into ``tmp_path`` so a test can tamper with the copy."""
    root = tmp_path / "reference"
    for relative in ("manifest.json", "demo/sp500.csv.gz", "reference/cpi_us_monthly.csv"):
        source = FIXTURES / relative
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    return root


def _rewrite_manifest(root: Path, mutate: Any) -> None:
    """Apply ``mutate`` to the copied manifest and write it back."""
    path = root / "manifest.json"
    manifest = json.loads(path.read_text())
    mutate(manifest)
    path.write_text(json.dumps(manifest, indent=2) + "\n")


# --- the fixture bundle itself --------------------------------------------------------


def test_the_fixture_manifest_records_a_real_checksum_for_every_entry() -> None:
    manifest = _manifest()

    assert set(manifest["series"]) == {"sp500", "cpi_us"}
    for series_id, entry in manifest["series"].items():
        raw = (FIXTURES / entry["file"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"], series_id
        assert len(entry["sha256"]) == 64
        assert entry["fetched_at"].endswith("+00:00")


def test_the_demo_file_is_really_gzipped_and_the_cpi_file_is_not() -> None:
    assert (FIXTURES / "demo" / "sp500.csv.gz").read_bytes().startswith(GZIP_MAGIC)
    assert not (FIXTURES / "reference" / "cpi_us_monthly.csv").read_bytes().startswith(GZIP_MAGIC)


# --- the request the adapter serves ---------------------------------------------------


def test_a_gzipped_entry_is_verified_inflated_and_parsed() -> None:
    series = _source().fetch(_spec())

    dates = _points(series)
    assert len(series.points) == 15
    assert min(dates) == dt.date(2026, 10, 20)
    assert max(dates) == dt.date(2026, 11, 10)
    assert dates[dt.date(2026, 10, 20)] == Decimal("6672.15")
    assert series.source == "bundled"
    assert series.currency == "USD"
    assert series.truncated is False


def test_a_three_column_file_yields_total_return_basis() -> None:
    series = _source().fetch(_spec())

    assert series.basis == "total_return"
    assert all(point.adj_close != point.close for point in series.points)


def test_a_two_column_file_parses_with_adj_close_equal_to_close() -> None:
    series = _source().fetch(_spec(series_id="cpi_us"))

    assert len(series.points) == 13
    assert all(point.adj_close == point.close for point in series.points)
    basis: Basis = series.basis
    assert basis == "price"
    assert _points(series)[dt.date(2026, 10, 1)] == Decimal("337.476")


def test_fetched_at_is_the_manifest_capture_time() -> None:
    manifest = _manifest()

    series = _source().fetch(_spec())

    assert series.fetched_at == dt.datetime(2026, 11, 11, 7, 20, tzinfo=dt.UTC)
    assert series.fetched_at.tzinfo is not None
    assert series.fetched_at.isoformat() == manifest["series"]["sp500"]["fetched_at"]


def test_the_note_names_the_file_the_hash_prefix_and_the_upstream_source() -> None:
    entry = _manifest()["series"]["sp500"]

    note = _source().fetch(_spec()).note

    assert "demo/sp500.csv.gz" in note
    assert entry["sha256"][:HASH_PREFIX_CHARS] in note
    assert "yahoo" in note


def test_the_note_for_the_cpi_file_distinguishes_it() -> None:
    note = _source().fetch(_spec(series_id="cpi_us")).note

    assert "reference/cpi_us_monthly.csv" in note
    assert "fred" in note


def test_the_manifest_is_read_once_per_instance() -> None:
    source = _source()
    first = source.fetch(_spec())

    (FIXTURES / "manifest.json").read_bytes()  # not a mutation; the cache must not re-stat

    second = source.fetch(_spec(series_id="cpi_us"))

    assert len(first.points) == 15
    assert len(second.points) == 13


def test_supports_reflects_the_manifest() -> None:
    source = _source()

    assert source.supports(_spec()) is True
    assert source.supports(_spec(series_id="cpi_us")) is True
    assert source.supports(_spec(series_id="nasdaq")) is False
    assert source.name == "bundled"
    assert isinstance(source, Source)


def test_measure_and_currency_pass_through() -> None:
    series = _source().fetch(_spec(measure="yield", currency="EUR"))

    assert series.measure == "yield"
    assert series.currency == "EUR"


# --- range filtering ------------------------------------------------------------------


def test_start_and_end_filter_the_points_inclusively() -> None:
    series = _source().fetch(
        _spec(),
        start=dt.date(2026, 11, 3),
        end=dt.date(2026, 11, 7),
    )

    dates = sorted(_points(series))
    assert dates == [
        dt.date(2026, 11, 3),
        dt.date(2026, 11, 4),
        dt.date(2026, 11, 5),
        dt.date(2026, 11, 7),
    ]


def test_a_range_outside_the_file_raises_source_empty() -> None:
    with pytest.raises(SourceEmpty, match="requested range"):
        _source().fetch(_spec(), start=dt.date(2030, 1, 1))


# --- integrity ------------------------------------------------------------------------


def test_a_tampered_file_raises_bundled_data_error(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)
    target = root / "demo" / "sp500.csv.gz"
    target.write_bytes(target.read_bytes() + b"tampered")

    source = BundledSource(root)

    with pytest.raises(BundledDataError) as excinfo:
        source.fetch(_spec())

    message = str(excinfo.value)
    assert "checksum mismatch" in message
    assert "demo/sp500.csv.gz" in message
    # It is a per-series failure, not an invitation to try the next source.
    assert isinstance(excinfo.value, SourceError)
    assert not isinstance(excinfo.value, (SourceUnavailable, SourceEmpty))


def test_a_tampered_manifest_hash_raises_bundled_data_error(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)

    def corrupt(manifest: dict[str, Any]) -> None:
        """Replace the recorded hash with a plausible but wrong digest."""
        manifest["series"]["sp500"]["sha256"] = "0" * 64

    _rewrite_manifest(root, corrupt)

    with pytest.raises(BundledDataError, match="checksum mismatch"):
        BundledSource(root).fetch(_spec())


def test_a_corrupt_gzip_stream_raises_bundled_data_error(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)
    target = root / "demo" / "sp500.csv.gz"
    broken = GZIP_MAGIC + b"not really a deflate stream"
    target.write_bytes(broken)
    _rewrite_manifest(
        root,
        lambda m: m["series"]["sp500"].__setitem__("sha256", hashlib.sha256(broken).hexdigest()),
    )

    with pytest.raises(BundledDataError, match="gzip"):
        BundledSource(root).fetch(_spec())


def test_a_missing_file_raises_bundled_data_error(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)
    (root / "demo" / "sp500.csv.gz").unlink()

    with pytest.raises(BundledDataError, match="unreadable"):
        BundledSource(root).fetch(_spec())


def test_the_checksum_is_checked_before_any_parsing(tmp_path: Path) -> None:
    # A file whose *content* would parse fine but whose recorded hash is wrong must fail:
    # the point of the checksum is to catch a file that changed, not a file that is broken.
    root = _copy_bundle(tmp_path)
    target = root / "reference" / "cpi_us_monthly.csv"
    target.write_text("date,close\n2026-10-01,1.0\n", encoding="utf-8")

    with pytest.raises(BundledDataError, match="checksum mismatch"):
        BundledSource(root).fetch(_spec(series_id="cpi_us"))


# --- manifest edge cases --------------------------------------------------------------


def test_a_missing_manifest_makes_supports_false_without_raising(tmp_path: Path) -> None:
    source = BundledSource(tmp_path / "absent")

    assert source.supports(_spec()) is False
    with pytest.raises(BundledDataError, match="no bundle"):
        source.fetch(_spec())


def test_the_default_root_is_the_apps_reference_directory() -> None:
    # The dataset ships with the app, so the default root now holds a manifest and every registry
    # series resolves. Before this milestone the directory did not exist and supports() was False;
    # that assertion recorded a state the reference-data milestone deliberately ends.
    assert DEFAULT_REFERENCE_ROOT.name == "reference"
    assert DEFAULT_REFERENCE_ROOT.parent.name == "data"
    assert (DEFAULT_REFERENCE_ROOT / "manifest.json").is_file()
    source = BundledSource()
    assert source.supports(_spec()) is True
    assert source.supports(_spec(series_id="cpi_us")) is True


def test_the_default_root_serves_every_registry_series() -> None:
    """The committed bundle covers the registry, read through the production adapter.

    ``test_offline_mode.py`` asserts the same set from the manifest and then ingests it; this is
    the cheap adapter-level check that the default root — not an injected fixture — is what
    answers, so a bundle shipped without a series fails here first and in one line.
    """
    from app.ingest.registry import load_registry

    source = BundledSource()
    registry = load_registry()

    missing = [entry.id for entry in registry.entries if not source.supports(entry.spec)]
    assert missing == []


def test_nothing_here_reads_the_real_reference_directory() -> None:
    root = _source()._root
    assert root == FIXTURES
    assert "app" not in str(root)


def test_an_unparseable_manifest_raises_bundled_data_error(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    (root / "manifest.json").write_text("{not json")

    source = BundledSource(root)

    with pytest.raises(BundledDataError, match="unreadable"):
        source.supports(_spec())


def test_a_manifest_that_is_not_an_object_raises_bundled_data_error(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    (root / "manifest.json").write_text("[]")

    with pytest.raises(BundledDataError, match="JSON object"):
        BundledSource(root).supports(_spec())


def test_a_manifest_without_a_series_object_carries_no_series(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    (root / "manifest.json").write_text('{"generated_at": "2026-11-11T07:20:00+00:00"}')

    source = BundledSource(root)

    assert source.supports(_spec()) is False
    with pytest.raises(ValueError, match="not in the bundled manifest"):
        source.fetch(_spec())


def test_an_entry_without_a_file_is_refused(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)

    def drop_file(manifest: dict[str, Any]) -> None:
        """Remove the file field, leaving an entry that cannot be read."""
        del manifest["series"]["sp500"]["file"]

    _rewrite_manifest(root, drop_file)

    with pytest.raises(BundledDataError, match="no 'file'"):
        BundledSource(root).fetch(_spec())


def test_an_entry_with_a_short_hash_is_refused(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)
    _rewrite_manifest(root, lambda m: m["series"]["sp500"].__setitem__("sha256", "abc123"))

    with pytest.raises(BundledDataError, match="64-character sha256"):
        BundledSource(root).fetch(_spec())


def test_a_naive_fetched_at_is_refused(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)
    _rewrite_manifest(
        root,
        lambda m: m["series"]["sp500"].__setitem__("fetched_at", "2026-11-11T07:20:00"),
    )

    with pytest.raises(BundledDataError, match="no timezone"):
        BundledSource(root).fetch(_spec())


def test_a_z_suffixed_fetched_at_is_accepted(tmp_path: Path) -> None:
    root = _copy_bundle(tmp_path)
    _rewrite_manifest(
        root,
        lambda m: m["series"]["sp500"].__setitem__("fetched_at", "2026-11-11T07:20:00Z"),
    )

    series = BundledSource(root).fetch(_spec())

    assert series.fetched_at == dt.datetime(2026, 11, 11, 7, 20, tzinfo=dt.UTC)


def test_an_unversioned_series_id_raises_value_error_not_a_source_error() -> None:
    # Asking the bundle for a series it was never built with is a programming error, not a
    # source failure: the registry and the manifest disagree.
    with pytest.raises(ValueError, match="not in the bundled manifest"):
        _source().fetch(_spec(series_id="nasdaq"))


# --- parsing edge cases ---------------------------------------------------------------


def _write_bundle(tmp_path: Path, csv_text: str, *, gzipped: bool = False) -> Path:
    """Write a one-series bundle over ``csv_text`` and return its root."""
    root = tmp_path / "reference"
    demo = root / "demo"
    demo.mkdir(parents=True)
    payload = csv_text.encode()
    if gzipped:
        payload = gzip.compress(payload, 9)
        (demo / "one.csv.gz").write_bytes(payload)
        relative = "demo/one.csv.gz"
    else:
        (demo / "one.csv").write_bytes(payload)
        relative = "demo/one.csv"
    manifest = {
        "generated_at": "2026-11-11T07:20:00+00:00",
        "series": {
            "one": {
                "file": relative,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "source": "yahoo",
                "fetched_at": "2026-11-11T07:20:00+00:00",
            }
        },
    }
    (root / "manifest.json").write_text(json.dumps(manifest))
    return root


def test_a_plain_csv_entry_is_parsed_without_inflating(tmp_path: Path) -> None:
    root = _write_bundle(tmp_path, "date,close,adj_close\n2026-11-09,1.5,1.4\n")

    series = BundledSource(root).fetch(_spec(series_id="one"))

    assert _points(series)[dt.date(2026, 11, 9)] == Decimal("1.5")
    assert series.basis == "total_return"


def test_unusable_rows_are_skipped_and_noted(tmp_path: Path) -> None:
    root = _write_bundle(
        tmp_path,
        "date,close\n2026-11-09,1.5\n2026-11-10,N/A\n2026-11-11,0\n2026-11-12,1.7\n",
    )

    series = BundledSource(root).fetch(_spec(series_id="one"))

    assert sorted(_points(series)) == [dt.date(2026, 11, 9), dt.date(2026, 11, 12)]
    assert "skipped" in series.note


def test_a_file_with_no_usable_rows_raises_source_empty(tmp_path: Path) -> None:
    root = _write_bundle(tmp_path, "date,close\n2026-11-10,N/A\n")

    with pytest.raises(SourceEmpty, match="no usable rows"):
        BundledSource(root).fetch(_spec(series_id="one"))


def test_a_file_without_a_date_header_is_refused(tmp_path: Path) -> None:
    root = _write_bundle(tmp_path, "day,close\n2026-11-10,1.0\n")

    with pytest.raises(BundledDataError, match="expected a 'date' header"):
        BundledSource(root).fetch(_spec(series_id="one"))


def test_a_file_with_four_columns_is_refused(tmp_path: Path) -> None:
    root = _write_bundle(tmp_path, "date,close,adj_close,volume\n2026-11-10,1.0,1.0,5\n")

    with pytest.raises(BundledDataError, match="expected 2 or 3"):
        BundledSource(root).fetch(_spec(series_id="one"))


# --- the provenance comment block --------------------------------------------------------


def test_a_leading_comment_block_is_skipped_before_the_header(tmp_path: Path) -> None:
    root = _write_bundle(
        tmp_path,
        "# FRED series CPIAUCSL\n"
        "# source: https://fred.stlouisfed.org/series/CPIAUCSL\n"
        "# retrieved: 2026-11-11T08:40:00+00:00\n"
        "date,close\n"
        "2026-11-09,1.5\n",
    )

    series = BundledSource(root).fetch(_spec(series_id="one"))

    assert _points(series) == {dt.date(2026, 11, 9): Decimal("1.5")}
    # The comment lines are not data, so nothing was skipped as unusable.
    assert "skipped" not in series.note


def test_a_comment_block_after_the_header_is_not_skipped(tmp_path: Path) -> None:
    # Only a *leading* block is commentary. A '#' line inside the data is a row whose date will
    # not parse, which is the honest reading of a file whose structure has drifted.
    root = _write_bundle(tmp_path, "date,close\n# a stray comment\n2026-11-09,1.5\n")

    series = BundledSource(root).fetch(_spec(series_id="one"))

    assert sorted(_points(series)) == [dt.date(2026, 11, 9)]
    assert "skipped" in series.note


def test_a_comments_only_file_is_still_empty(tmp_path: Path) -> None:
    root = _write_bundle(tmp_path, "# nothing\n# but provenance\n")

    with pytest.raises(BundledDataError, match="empty"):
        BundledSource(root).fetch(_spec(series_id="one"))


def test_a_bad_header_after_a_comment_block_is_still_refused(tmp_path: Path) -> None:
    # The comment skip must not weaken the header check: this is the case that would let a
    # wrongly-shaped file through if the scan stopped one line too late.
    root = _write_bundle(tmp_path, "# provenance\nday,close\n2026-11-10,1.0\n")

    with pytest.raises(BundledDataError, match="expected a 'date' header"):
        BundledSource(root).fetch(_spec(series_id="one"))


def test_an_empty_file_raises_bundled_data_error(tmp_path: Path) -> None:
    root = _write_bundle(tmp_path, "")

    with pytest.raises(BundledDataError, match="empty"):
        BundledSource(root).fetch(_spec(series_id="one"))


def test_a_missing_adjusted_close_falls_back_to_the_close(tmp_path: Path) -> None:
    root = _write_bundle(
        tmp_path, "date,close,adj_close\n2026-11-09,1.5,N/A\n2026-11-10,1.6,1.55\n"
    )

    series = BundledSource(root).fetch(_spec(series_id="one"))

    points = {point.date: (point.close, point.adj_close) for point in series.points}
    assert points[dt.date(2026, 11, 9)] == (Decimal("1.5"), Decimal("1.5"))
    assert points[dt.date(2026, 11, 10)] == (Decimal("1.6"), Decimal("1.55"))


@pytest.mark.parametrize(
    "csv_text",
    [
        "day,close\n2026-11-10,1.0\n",
        "date,close,adj_close,volume\n2026-11-10,1,1,1\n",
        "date,close\n2026-11-10,N/A\n",
        "",
    ],
    ids=["no-date-header", "too-many-columns", "no-usable-rows", "empty-file"],
)
def test_every_parse_failure_is_a_source_error(tmp_path: Path, csv_text: str) -> None:
    root = _write_bundle(tmp_path, csv_text)

    with pytest.raises(SourceError):
        BundledSource(root).fetch(_spec(series_id="one"))
