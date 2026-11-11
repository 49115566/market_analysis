"""Tests for the committed reference data: the CPI month-start key and hole, and the FX rates.

Four sections, and the split is the point:

* **The committed CPI bundle** is read through the production default, so the numbers phase 7 will
  actually deflate against are pinned here: 957 months from 1947-01, the 2025-10 hole reported,
  ``dtype``, index name and series name. The row count is the tripwire for a rebuild that silently
  drops or gains a month.
* **The alignment is proved by driving :func:`~app.analysis.adjust.deflate`**, not by asserting
  anything about alignment in ``reference.py``. That ``ffill`` is M3's and this milestone must not
  grow a second one; a test that drove a local aligner would prove the wrong implementation works.
* **The refusals** run against tampered bundles in ``tmp_path``, each written with the SHA-256 of
  its *own* bytes so the failure under test is the intended one rather than a checksum mismatch.
* **The committed FX rates** (M10) are read through ``load_fx``, and what is pinned is the
  *direction*, not the numbers: EUR and GBP above 0.8, JPY below 0.01, and ``inverted`` true for
  the yen pair alone. That triple is what would catch a Nikkei priced in yen-squared — the trap
  plan §2.6 names — while leaving the row counts and last values free to move when the rates are
  refetched (unlike CPI's 957, a rebuild legitimately changes them).

Two properties are *pins* rather than features:

* **A CPI hole is reported, never smoothed.** 2025-10 is genuinely absent from the file, so a price
  date inside it takes September's 324.245 carried forward — never an interpolated value and never
  ``NaN`` (R5).
* **The warning texts are vocabulary.** The missing-month line is asserted through
  ``WARNING_CPI_MISSING_MONTH_TEMPLATE``, and the truncation line is asserted through M2's
  ``WARNING_CPI_TRUNCATION_TEMPLATE``, because phase 7 can only match on text.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from app.analysis.adjust import deflate, to_usd
from app.analysis.reference import (
    CPI_SERIES_ID,
    FX_PAIRS,
    WARNING_CPI_MISSING_MONTH_TEMPLATE,
    CpiSeries,
    FxSeries,
    ReferenceDataError,
    _missing_months,
    _require_positive,
    load_cpi,
    load_fx,
)
from app.analysis.series import WARNING_CPI_TRUNCATION_TEMPLATE, build_warnings
from app.analysis.settings import SeriesView
from app.sources.base import SourceEmpty
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledDataError, BundledSource

# The committed file's own figures, read once by hand from `app/data/reference/cpi_us_monthly.csv`
# and checked through the adapter before these were written.
FIRST_MONTH = dt.date(1947, 1, 1)
FIRST_VALUE = 21.480
LAST_MONTH = dt.date(2026, 10, 1)
LAST_VALUE = 337.476
ROW_COUNT = 957
SEPTEMBER_2025 = 324.245
NOVEMBER_2025 = 325.063

# The three committed FX files' first dates, read once by hand from `app/data/reference/fx/`. These
# are pinned because a *first* date is a fact about FRED's coverage rather than about when the file
# was fetched (DEXUSEU begins with the euro's 1999 introduction); row counts and last dates are
# floors for the opposite reason.
FX_FIRST_DATE = {
    "EUR": dt.date(1999, 1, 4),
    "GBP": dt.date(1971, 1, 4),
    "JPY": dt.date(1971, 1, 4),
}
# The earliest row count each file legitimately has. A rebuild moves these upward; a truncated or
# half-fetched file moves them down, which is the failure worth catching.
FX_MIN_ROWS = {"EUR": 6900, "GBP": 13900, "JPY": 13900}

# Where the committed rates live, and the FRED id behind each — the ids the provenance headers must
# name, spelled out here rather than imported so a header that stopped naming its source fails here.
FX_ROOT = DEFAULT_REFERENCE_ROOT / "fx"
FX_FRED_IDS = {"EUR": "DEXUSEU", "GBP": "DEXUSUK", "JPY": "DEXJPUS"}


# --- helpers --------------------------------------------------------------------------


def _bundle(
    tmp_path: Path,
    rows: str,
    *,
    series_id: str = CPI_SERIES_ID,
    filename: str = "cpi_us_monthly.csv",
    header: str = "date,close",
) -> Path:
    """Write a one-file bundle under ``tmp_path`` and return its root.

    The manifest records the SHA-256 of the bytes written here, so a test's refusal comes from the
    rule it is about and not from the integrity check. ``filename`` and ``header`` are parameters
    because the FX tests reuse this helper for a rate file; the defaults keep every CPI call site
    (which passes positionally) exactly as it was.
    """
    payload = f"{header}\n{rows}" if rows else f"{header}\n"
    raw = payload.encode()
    (tmp_path / filename).write_bytes(raw)
    manifest = {
        "generated_at": "2026-11-11T07:20:00+00:00",
        "series": {
            series_id: {
                "file": filename,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "source": "fred",
                "fetched_at": "2026-11-11T07:20:00+00:00",
            }
        },
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return tmp_path


def _fx_bundle(tmp_path: Path, rows: str, *, pair: str = "jpyusd") -> Path:
    """Write a one-pair FX bundle under ``tmp_path``, in the layout ``load_fx`` reads."""
    return _bundle(tmp_path, rows, series_id=pair, filename=f"{pair}.csv")


def _daily(nominal: float = 100.0) -> pd.Series[float]:
    """Return a daily nominal series spanning the CPI hole and past the file's last month."""
    days = pd.date_range(start="2025-09-01", end="2026-11-10", freq="D")
    return pd.Series(
        [nominal] * len(days),
        index=pd.DatetimeIndex(days, name="date"),
        dtype="float64",
        name="sp500",
    )


def _month(year: int, month: int) -> dt.date:
    """Return the first day of ``month``: the key a monthly CPI row carries."""
    return dt.date(year, month, 1)


# --- the committed bundle -------------------------------------------------------------


def test_load_cpi_reads_the_committed_bundle_exactly() -> None:
    """957 months from 1947-01 to 2026-10, with the first and last values the file holds (§8.1)."""
    cpi = load_cpi()

    assert len(cpi.values) == ROW_COUNT
    assert cpi.start == FIRST_MONTH
    assert cpi.end == LAST_MONTH
    assert float(cpi.values.iloc[0]) == pytest.approx(FIRST_VALUE, rel=1e-12)
    assert float(cpi.values.loc[pd.Timestamp(LAST_MONTH)]) == pytest.approx(LAST_VALUE, rel=1e-12)


def test_the_committed_cpi_is_keyed_sorted_unique_float64_and_named() -> None:
    """The shape ``deflate`` documents as its precondition, asserted field by field."""
    values = load_cpi().values

    assert values.dtype == "float64"
    assert values.index.name == "date"
    assert values.name == CPI_SERIES_ID
    assert values.index.is_monotonic_increasing
    assert values.index.is_unique
    assert (values > 0).all()


def test_every_committed_cpi_date_is_a_month_start_and_no_month_repeats() -> None:
    """The monthly rule on the real file: any row off a month start is what the loader refuses."""
    values = load_cpi().values

    assert {stamp.day for stamp in values.index} == {1}
    assert len({(stamp.year, stamp.month) for stamp in values.index}) == ROW_COUNT


def test_the_committed_cpi_reports_its_one_missing_month_with_its_caveat() -> None:
    """The 2025-10 hole is named, and the carried month is the one whose value stands in (R5)."""
    cpi = load_cpi()

    assert cpi.missing_months == (_month(2025, 10),)
    assert cpi.warnings == (
        WARNING_CPI_MISSING_MONTH_TEMPLATE.format(month="2025-10-01", previous="2025-09-01"),
    )
    # The neighbourhood of the hole, so a rebuild that silently inserted or shifted a month fails
    # here rather than as a slightly different deflated number.
    assert float(cpi.values.loc[pd.Timestamp(_month(2025, 9))]) == pytest.approx(
        SEPTEMBER_2025, rel=1e-12
    )
    assert float(cpi.values.loc[pd.Timestamp(_month(2025, 11))]) == pytest.approx(
        NOVEMBER_2025, rel=1e-12
    )


def test_the_1947_start_is_handed_to_the_truncation_warning_unchanged() -> None:
    """M2 owns the truncation text; this loader only supplies the ``cpi_start`` it formats."""
    cpi = load_cpi()

    warnings = build_warnings(
        view=SeriesView(deflation="real"),
        source_span=(dt.date(1927, 12, 30), dt.date(2026, 11, 10)),
        cpi_start=cpi.start,
    )

    assert warnings == (WARNING_CPI_TRUNCATION_TEMPLATE.format(start="1947-01-01"),)


# --- the monthly-to-daily alignment, proved through deflate ---------------------------


def test_a_price_date_inside_the_missing_month_carries_the_previous_cpi_forward() -> None:
    """2025-10-15 uses September's 324.245: no interpolation across the hole, and no ``NaN``."""
    cpi = load_cpi()
    nominal = _daily()

    real = deflate(nominal, cpi.values)

    assert not real.isna().any()
    assert len(real) == len(nominal)
    # With a constant nominal price and a September base, any October date is exactly the nominal
    # value: interpolating between 324.245 and 325.063 would give ≈99.87 here instead.
    assert float(real.loc[pd.Timestamp("2025-10-15")]) == pytest.approx(100.0, rel=1e-12)
    assert float(real.loc[pd.Timestamp("2025-10-01")]) == pytest.approx(100.0, rel=1e-12)


def test_the_month_after_the_hole_uses_its_own_cpi() -> None:
    """2025-11-03 deflates by November's 325.063, not by October's carried September value."""
    cpi = load_cpi()

    real = deflate(_daily(), cpi.values)

    assert float(real.loc[pd.Timestamp("2025-11-03")]) == pytest.approx(
        100.0 * SEPTEMBER_2025 / NOVEMBER_2025, rel=1e-12
    )


def test_a_price_date_inside_a_month_uses_that_months_value_not_the_next() -> None:
    """2025-09-30 is still September: the month-start key carries forward within the month."""
    cpi = load_cpi()

    real = deflate(_daily(), cpi.values)

    assert float(real.loc[pd.Timestamp("2025-09-30")]) == pytest.approx(100.0, rel=1e-12)


def test_a_price_date_after_the_last_cpi_month_carries_the_last_value_forward() -> None:
    """CPI publishes late, so 2026-11-05 uses 2026-10's 337.476 rather than being dropped."""
    cpi = load_cpi()

    real = deflate(_daily(), cpi.values)

    assert pd.Timestamp("2026-11-05") in real.index
    assert float(real.loc[pd.Timestamp("2026-11-05")]) == pytest.approx(
        100.0 * SEPTEMBER_2025 / LAST_VALUE, rel=1e-12
    )


# --- refusals: a file that is not a CPI index -----------------------------------------


def test_a_daily_cpi_file_is_refused_as_not_monthly(tmp_path: Path) -> None:
    """A daily file is refused by name rather than snapped to month starts."""
    root = _bundle(tmp_path, "2025-09-01,324.245\n2025-09-02,324.250\n2025-09-03,324.300\n")

    with pytest.raises(ReferenceDataError, match=r"not monthly.*2025-09-02"):
        load_cpi(BundledSource(root))


def test_a_single_mid_month_date_is_refused(tmp_path: Path) -> None:
    """One row off a month start is enough: the key would otherwise be a guess."""
    root = _bundle(tmp_path, "2025-09-15,324.245\n2025-10-01,325.000\n")

    with pytest.raises(ReferenceDataError, match="2025-09-15 is not a month start"):
        load_cpi(BundledSource(root))


def test_two_rows_inside_one_month_are_refused_rather_than_collapsed(tmp_path: Path) -> None:
    """Two rows for September is ambiguous: the second is dated mid-month and refused as such."""
    root = _bundle(tmp_path, "2025-09-01,324.245\n2025-09-15,324.500\n")

    with pytest.raises(ReferenceDataError, match="not monthly"):
        load_cpi(BundledSource(root))


def test_a_file_with_a_second_value_column_is_refused_as_not_a_price_index(
    tmp_path: Path,
) -> None:
    """An ``adj_close`` that differs makes it a total-return series, which CPI is not (§8.1)."""
    payload = "date,close,adj_close\n2025-09-01,324.245,300.000\n2025-10-01,325.000,301.000\n"
    raw = payload.encode()
    (tmp_path / "cpi_us_monthly.csv").write_bytes(raw)
    manifest = {
        "series": {
            CPI_SERIES_ID: {
                "file": "cpi_us_monthly.csv",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "source": "fred",
                "fetched_at": "2026-11-11T07:20:00+00:00",
            }
        }
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))

    with pytest.raises(ReferenceDataError, match="total-return"):
        load_cpi(BundledSource(tmp_path))


def test_a_file_of_only_non_positive_values_propagates_the_adapters_refusal(
    tmp_path: Path,
) -> None:
    """Every row is skipped, so the adapter's ``SourceEmpty`` stands rather than becoming ``[]``."""
    root = _bundle(tmp_path, "2025-09-01,0\n2025-10-01,-1.5\n")

    with pytest.raises(SourceEmpty):
        load_cpi(BundledSource(root))


def test_a_non_positive_value_is_refused_by_date_when_it_reaches_the_validator() -> None:
    """The positivity rule itself, driven directly because the adapter drops such rows first."""
    values = pd.Series(
        [324.245, 0.0, -1.0],
        index=pd.DatetimeIndex([_month(2025, 9), _month(2025, 10), _month(2025, 11)], name="date"),
        dtype="float64",
        name=CPI_SERIES_ID,
    )

    with pytest.raises(ReferenceDataError, match=r"2025-10-01 is 0\.0"):
        _require_positive(values)


def test_a_manifest_without_a_cpi_entry_is_refused(tmp_path: Path) -> None:
    """No entry means no CPI: the adapter says so, and this loader does not invent an empty one."""
    root = _bundle(tmp_path, "2025-09-01,324.245\n", series_id="sp500")

    with pytest.raises(ValueError, match="not in the bundled manifest"):
        load_cpi(BundledSource(root))


def test_a_checksum_mismatch_propagates_so_a_corrupt_bundle_is_never_read(tmp_path: Path) -> None:
    """A tampered file is corrupt, not short: ``BundledDataError`` reaches the caller unchanged."""
    root = _bundle(tmp_path, "2025-09-01,324.245\n")
    (root / "cpi_us_monthly.csv").write_bytes(b"date,close\n2025-09-01,999.999\n")

    with pytest.raises(BundledDataError, match="checksum mismatch"):
        load_cpi(BundledSource(root))


def test_an_unbuilt_bundle_is_refused(tmp_path: Path) -> None:
    """No manifest at all is the pre-data state, and it is reported rather than read as empty."""
    with pytest.raises(BundledDataError, match="no bundle at"):
        load_cpi(BundledSource(tmp_path))


# --- the hole, the warnings and the type -----------------------------------------------


def test_missing_months_are_interior_and_bounded_by_the_file_itself(tmp_path: Path) -> None:
    """Only the months between the first and last covered are holes; the tail is publication lag."""
    root = _bundle(tmp_path, "2025-09-01,324.245\n2025-11-01,325.063\n2026-01-01,326.000\n")

    cpi = load_cpi(BundledSource(root))

    assert cpi.missing_months == (_month(2025, 10), _month(2025, 12))
    assert cpi.warnings == (
        WARNING_CPI_MISSING_MONTH_TEMPLATE.format(month="2025-10-01", previous="2025-09-01"),
        WARNING_CPI_MISSING_MONTH_TEMPLATE.format(month="2025-12-01", previous="2025-11-01"),
    )


def test_a_complete_monthly_file_reports_no_hole_and_no_warning(tmp_path: Path) -> None:
    """A file with every month present is quiet: the warning is about the data, not the calendar."""
    root = _bundle(tmp_path, "2025-09-01,324.245\n2025-10-01,324.500\n2025-11-01,325.063\n")

    cpi = load_cpi(BundledSource(root))

    assert cpi.missing_months == ()
    assert cpi.warnings == ()


def test_missing_months_helper_is_bounded_by_its_arguments() -> None:
    """Spelled out on a hand-built index, so the ``MS`` walk cannot drift into the tail."""
    present = pd.DatetimeIndex([_month(2025, 1), _month(2025, 3)], name="date")

    assert _missing_months(present, start=_month(2025, 1), end=_month(2025, 3)) == (
        _month(2025, 2),
    )
    assert _missing_months(present, start=_month(2025, 1), end=_month(2025, 1)) == ()


def test_reference_data_error_is_a_value_error() -> None:
    """The house pattern: M12 catches it by name, so it must be a ``ValueError`` subclass."""
    assert issubclass(ReferenceDataError, ValueError)


def test_cpi_series_warnings_are_derived_from_the_month_tuple() -> None:
    """The text and the list cannot disagree, because the text is computed from the list."""
    values = pd.Series(
        [100.0, 110.0],
        index=pd.DatetimeIndex([_month(2020, 1), _month(2020, 3)], name="date"),
        dtype="float64",
        name=CPI_SERIES_ID,
    )

    cpi = CpiSeries(values=values, start=_month(2020, 1), end=_month(2020, 3), missing_months=())

    assert cpi.warnings == ()
    with_hole = CpiSeries(
        values=values,
        start=_month(2020, 1),
        end=_month(2020, 3),
        missing_months=(_month(2020, 2),),
    )
    assert with_hole.warnings == (
        WARNING_CPI_MISSING_MONTH_TEMPLATE.format(month="2020-02-01", previous="2020-01-01"),
    )


# --- the FX reference: the committed rates, in one stated direction -------------------
#
# The provenance header is asserted here, in the module that reads the loaders, rather than only in
# ``test_offline_mode.py``: a file that explains itself lets a reader who finds ``jpyusd.csv``
# alone learn that its numbers are yen per dollar.


@pytest.mark.parametrize("currency", ["EUR", "GBP", "JPY"])
def test_each_committed_fx_file_carries_a_direction_stating_provenance_header(
    currency: str,
) -> None:
    """Three ``#`` lines naming the FRED id, the source URL and the fetch time, then a header."""
    pair = currency.lower() + "usd"
    path = FX_ROOT / f"{pair}.csv"
    lines = path.read_text(encoding="utf-8").splitlines()

    comments = [line for line in lines if line.startswith("#")]
    assert len(comments) == 3
    assert FX_FRED_IDS[currency] in comments[0]
    assert "fred.stlouisfed.org" in comments[1]
    assert "retrieved:" in comments[2]
    assert lines[len(comments)] == "date,close"
    # The direction is the file's own claim about units, and only the yen pair is the odd one out.
    assert ("INVERTED" in comments[0]) is (currency == "JPY")


@pytest.mark.parametrize("currency", ["EUR", "GBP", "JPY"])
def test_each_committed_fx_file_loads_in_the_usd_per_foreign_convention(currency: str) -> None:
    """The shape ``to_usd`` documents as its precondition, plus the direction pin (plan §8.1).

    The *first* date is pinned exactly because it is a fact about FRED's coverage — ``DEXUSEU``
    begins on the euro's first trading day — while the row count and the last date are floors: a
    refetch legitimately extends them, so pinning them would turn every bundle rebuild red (unlike
    CPI's 957, which is a fact about the calendar).
    """
    fx = load_fx(currency)

    assert isinstance(fx, FxSeries)
    assert fx.currency == currency
    assert fx.pair == f"{currency.lower()}usd"
    assert fx.values.name == fx.pair
    assert fx.values.dtype == "float64"
    assert fx.values.index.name == "date"
    assert fx.values.index.is_monotonic_increasing
    assert fx.values.index.is_unique
    assert (fx.values > 0).all()
    assert fx.start == FX_FIRST_DATE[currency]
    assert len(fx.values) >= FX_MIN_ROWS[currency]
    assert fx.end >= dt.date(2026, 11, 1)


def test_the_rate_directions_are_what_distinguishes_a_usd_dax_from_a_yen_squared_nikkei() -> None:
    """EUR ≈ 1.1 and GBP ≈ 1.3 USD per unit, while the yen is ≈ 0.0063 USD per yen.

    This is the assertion that would catch the plan §2.6 trap: if ``load_fx`` handed back FRED's
    published direction unchanged, ``JPY`` would be 158.23 and a converted Nikkei would be 158 times
    *larger* than the yen one rather than 158 times smaller. The bands are wide on purpose — they
    pin the order of magnitude and the direction, not today's fixing.
    """
    eur = float(load_fx("EUR").values.iloc[-1])
    gbp = float(load_fx("GBP").values.iloc[-1])
    jpy = float(load_fx("JPY").values.iloc[-1])

    assert 0.8 < eur < 1.6
    assert 0.8 < gbp < 2.0
    assert 0.0 < jpy < 0.01
    # The pair only inverts, and says so.
    assert load_fx("JPY").inverted is True
    assert load_fx("EUR").inverted is False
    assert load_fx("GBP").inverted is False


def test_the_pair_table_agrees_with_the_generator_that_wrote_the_files() -> None:
    """``reference.py`` reads and ``build_reference_data.py`` writes; both must name the same pairs.

    Two tables is one too many, but plan §7 keeps the analysis layer from importing a script, so the
    agreement is pinned by a test: a FRED id or a direction captured in only one place would make
    ``load_fx`` invert a file the generator wrote the other way round.
    """
    from scripts.build_reference_data import FX_PAIRS as WRITER_PAIRS

    assert set(WRITER_PAIRS) == {pair.pair for pair in FX_PAIRS.values()}
    for code, pair in FX_PAIRS.items():
        fred_id, direction, _ = WRITER_PAIRS[pair.pair]
        assert (pair.fred_id, pair.direction) == (fred_id, direction), code


def test_the_jpy_file_holds_yen_per_dollar_while_the_loader_returns_dollars_per_yen() -> None:
    """The file is FRED's direction and the loader's answer is the app's: both are asserted.

    ``jpyusd.csv`` holding ``158.23`` is not a bug — inverting at *write* time would put a derived
    number in a file whose header names FRED as its source. The inversion belongs at load, and this
    pins both halves so neither side can be "fixed" alone.
    """
    lines = (FX_ROOT / "jpyusd.csv").read_text(encoding="utf-8").splitlines()
    on_disk = float(lines[-1].split(",")[1])

    assert on_disk > 100.0
    assert float(load_fx("JPY").values.iloc[-1]) == pytest.approx(1.0 / on_disk, rel=1e-12)


def test_a_converted_nikkei_is_smaller_than_the_yen_one_and_not_yen_squared() -> None:
    """The end-to-end direction check: 20 000 yen at ≈0.00632 is ≈126 dollars, not ≈3 164 000.

    Driven through the committed rate rather than a hand-built one so the *pair of real files* is
    what is proved together; the exact 0.00625 arithmetic is ``test_analysis_adjust.py``'s.
    """
    yen_prices = pd.Series(
        [20000.0],
        index=pd.DatetimeIndex([dt.date(2026, 11, 5)], name="date"),
        dtype="float64",
        name="nikkei_225",
    )
    rate = float(load_fx("JPY").values.loc[pd.Timestamp(dt.date(2026, 11, 5))])

    usd = to_usd(yen_prices, load_fx("JPY").values, quote_currency="JPY")

    assert float(usd.iloc[0]) == pytest.approx(20000.0 * rate, rel=1e-12)
    assert 50.0 < float(usd.iloc[0]) < 300.0


def test_an_unknown_currency_is_refused_by_name() -> None:
    """No committed rate means no conversion, and the message says which pairs do exist."""
    with pytest.raises(ReferenceDataError, match=r"CHF.*EUR, GBP, JPY"):
        load_fx("CHF")


def test_usd_is_refused_rather_than_answered_with_a_series_of_ones() -> None:
    """A 1.0 rate invites a caller to align and multiply by it; the base currency has no rate."""
    with pytest.raises(ReferenceDataError, match="base currency"):
        load_fx("USD")


def test_the_currency_lookup_is_case_insensitive() -> None:
    """``"eur"`` and ``"EUR"`` are the same request: an ISO code is not case-sensitive input."""
    assert load_fx("eur").pair == "eurusd"


def test_a_tampered_fx_file_is_refused_by_the_checksum(tmp_path: Path) -> None:
    """The FX manifest is checked exactly like the bundle's, because it is the same reader."""
    root = _fx_bundle(tmp_path, "2020-01-02,158.23\n")
    (root / "jpyusd.csv").write_bytes(b"date,close\n2020-01-02,1.0\n")

    with pytest.raises(BundledDataError, match="checksum mismatch"):
        load_fx("JPY", source=BundledSource(root))


def test_an_unbuilt_fx_bundle_is_refused(tmp_path: Path) -> None:
    """No FX manifest is the state of a checkout before ``--fx`` has been run; say so."""
    with pytest.raises(BundledDataError, match="no bundle at"):
        load_fx("JPY", source=BundledSource(tmp_path))


def test_an_fx_manifest_without_the_pair_is_refused(tmp_path: Path) -> None:
    """The bundle names other series and not this pair: no entry, no rate."""
    root = _bundle(tmp_path, "2020-01-02,1.10\n", series_id="eurusd")

    with pytest.raises(ValueError, match="not in the bundled manifest"):
        load_fx("JPY", source=BundledSource(root))


def test_a_non_positive_rate_is_reached_by_the_validator() -> None:
    """The positivity rule for a rate, driven directly: the adapter drops such a row first."""
    values = pd.Series(
        [158.23, 0.0],
        index=pd.DatetimeIndex([dt.date(2020, 1, 2), dt.date(2020, 1, 3)], name="date"),
        dtype="float64",
        name="jpyusd",
    )

    with pytest.raises(ReferenceDataError, match=r"jpyusd.*2020-01-03 is 0\.0"):
        _require_positive(values, series_id="jpyusd", consequence="a rate must be positive")


def test_an_empty_fx_file_propagates_the_adapters_refusal(tmp_path: Path) -> None:
    """Every row unusable parses to no points, which is the adapter's verdict rather than ours."""
    root = _fx_bundle(tmp_path, "2020-01-02,0\n")

    with pytest.raises(SourceEmpty):
        load_fx("JPY", source=BundledSource(root))


def test_the_bundle_manifest_still_names_only_the_registry_and_cpi() -> None:
    """The one line that makes D11 safe: FX is in neither the registry nor the bundle manifest.

    Asserted here so a future "just add the pairs to the manifest" edit fails in the milestone
    that would make it, rather than as an unrelated count assertion in ``test_offline_mode.py``.
    """
    from app.ingest.registry import load_registry

    manifest = json.loads((DEFAULT_REFERENCE_ROOT / "manifest.json").read_text(encoding="utf-8"))

    assert set(manifest["series"]) == {*load_registry().ids, CPI_SERIES_ID}
