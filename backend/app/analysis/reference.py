"""The committed reference data the view adjustments need: today, the monthly US CPI index.

:func:`load_cpi` is the only function in the analysis package that reads a file, and it does so by
delegating to :class:`~app.sources.bundled.BundledSource` — the checksum-verified reader phase 2
already built — rather than growing a second CSV parser (plan D2). What comes back is a
:class:`CpiSeries`: a ``float64`` :class:`pandas.Series` keyed by **month start**, sorted, unique
and strictly positive, plus the two facts that travel with it, ``start`` and ``missing_months``.
Four rules live here, each with a test in ``tests/test_analysis_reference.py``:

* **The key is the month start, and that is this module's whole contribution to alignment.** A
  daily price has to be matched to a monthly index, and the only honest key is the month the price
  falls in. The series handed back therefore has one row per month, dated the first of that month,
  and every row is a month start or the file is refused — a mid-month row would be snapped to a
  month by somebody downstream, and a silent snap is exactly the kind of invented precision this
  phase exists to avoid.
* **Carrying forward is :func:`~app.analysis.adjust.deflate`'s job, not this module's.** M3 owns
  the one ``reindex(..., method="ffill")`` that spreads a monthly value across daily price dates,
  and it documents the key, the order and the positivity it needs as a precondition. Re-deriving
  an aligned series here would be a second ``ffill`` that can drift from that one; this module
  stops at the month-start key and the tests drive ``deflate`` to prove the alignment.
* **A hole in the CPI is reported, never filled.** ``cpi_us_monthly.csv`` has no 2025-10 row (R5).
  ``missing_months`` names it and :attr:`CpiSeries.warnings` says which month is carried forward
  instead, so a value computed across the hole arrives with its caveat rather than as a smooth
  curve implying monthly knowledge the data does not have.
* **The 1947-01 start is exposed, not reworded.** Because CPI begins in 1947 a real series
  starting earlier is genuinely truncated (R14). That caveat already exists as
  :data:`~app.analysis.series.WARNING_CPI_TRUNCATION_TEMPLATE` and is assembled by
  :func:`~app.analysis.series.build_warnings` from ``cpi_start``; a second truncation string here
  would give phase 7 two texts for one fact, so ``load_cpi``'s caller passes ``cpi.start``.

Refusals all raise :class:`ReferenceDataError`, a :class:`ValueError` in the house pattern
(:class:`~app.ingest.registry.RegistryError`, :class:`~app.analysis.series.NotAnalysable`), so M12's
CLI can report a bad reference file distinctly from a bug: a file that is not monthly, that carries
a total-return column, or whose values are not strictly positive is not a CPI index, and deflating
with it would produce numbers that look like answers.

One thing worth knowing before editing: a genuinely repeated date never reaches this module.
``BundledSource`` de-duplicates through
:func:`~app.sources.base.sorted_unique_points` (last value wins) and drops rows whose close is
missing, unparsable or ``<= 0``, counting them only in a prose note. The month-start check below is
therefore what refuses two rows inside one month (the second is dated mid-month), and the positivity
check is defensive: :class:`~app.sources.base.Point` already rejects a non-positive value.

What this module deliberately does *not* do: ``load_fx`` and the three FX CSVs (M10), the
monthly-to-daily alignment and any interpolation across a hole (M3), the truncation warning text
(M2), and assembling an :class:`~app.analysis.settings.AnalysisResult` (M12).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pandas as pd

# ``app.sources.base`` is the adapter *contract* — the spec a fetch takes and the payload it
# returns. It opens nothing; the read is ``bundled``'s, which plan §7 names explicitly.
from app.sources.base import SeriesSpec, SourceSeries
from app.sources.bundled import BundledSource

# The identifier, name and class mirror ``scripts/build_reference_data.py::_build_cpi`` so the file
# that is written and the file that is read agree about what CPI is. ``symbols`` is deliberately
# empty: ``BundledSource`` resolves by ``spec.id``, and a ``{"fred": "CPIAUCSL"}`` here would imply
# a fetch this module never does.
CPI_SERIES_ID = "cpi_us"
CPI_NAME = "US CPI (all urban consumers)"
CPI_ASSET_CLASS = "rate"
CPI_CURRENCY = "USD"

# A monthly index is keyed by the first day of the month, and every row has to be one.
MONTH_START_DAY = 1

# The warning vocabulary, alongside ``series.WARNING_*``. Phase 7 can only match on text, so the
# shape is pinned here and asserted through this constant rather than by re-typing the prose.
WARNING_CPI_MISSING_MONTH_TEMPLATE = "CPI month {month} is missing; {previous} is carried forward"

CPI_SPEC = SeriesSpec(
    id=CPI_SERIES_ID,
    name=CPI_NAME,
    asset_class=CPI_ASSET_CLASS,
    measure="price",
    currency=CPI_CURRENCY,
    basis_hint="price",
)


class ReferenceDataError(ValueError):
    """The reference file exists and was read, but it is not what the analysis layer can use.

    Raised for a CPI file that is not monthly, that carries a second value column (a
    ``total_return`` basis), or whose values are not strictly positive. A :class:`ValueError`
    rather than a bare ``Exception`` to match the house pattern
    (:class:`~app.ingest.registry.RegistryError`, :class:`~app.analysis.series.NotAnalysable`), so
    M12's CLI reports a refused reference file specifically. A bundle that is *missing* or corrupt
    is not this: :class:`~app.sources.bundled.BundledDataError` propagates unchanged, because that
    is a broken checkout rather than a file this module can judge.
    """


@dataclass(frozen=True)
class CpiSeries:
    """The monthly CPI index plus the two facts that have to travel with it.

    ``values`` is the series :func:`~app.analysis.adjust.deflate` accepts: a ``float64``
    :class:`pandas.Series` over a sorted, unique :class:`~pandas.DatetimeIndex` named ``date``,
    keyed by month start, named :data:`CPI_SERIES_ID`, every value strictly positive. Pass
    ``cpi.values`` to ``deflate`` — passing this dataclass instead is an ``AttributeError`` deep
    inside pandas, which is why the field is worth naming here.

    ``start`` is the first month covered, and it is the value a caller hands to
    :func:`~app.analysis.series.build_warnings` as ``cpi_start`` so a real series that begins
    before 1947-01 is reported as truncated. ``missing_months`` lists the interior months the file
    omits — 2025-10 today — and :attr:`warnings` turns each into one line of caveat text. The two
    cannot drift because the text is derived from the months, not stored beside them. Nothing here
    consults a clock, so a hole at the end of the file (CPI publishes late) is never reported as
    one.

    Frozen, but note what freezing does *not* buy: a dataclass holding pandas objects is neither
    hashable nor comparable (``hash`` raises on the index, ``==`` raises on the values), so a
    ``CpiSeries`` can never be a dict key and two cannot be compared with ``==``.
    """

    values: pd.Series[float]
    start: dt.date
    end: dt.date
    missing_months: tuple[dt.date, ...] = ()

    @property
    def warnings(self) -> tuple[str, ...]:
        """Return one caveat per missing month, naming the month whose value stands in.

        Derived from :attr:`missing_months` rather than stored, so the list and the text cannot
        disagree. The truncation caveat is *not* here: it depends on the price series' span, so it
        is :func:`~app.analysis.series.build_warnings`'s to assemble from :attr:`start`.
        """
        return tuple(
            WARNING_CPI_MISSING_MONTH_TEMPLATE.format(
                month=month.isoformat(), previous=self._carried_from(month).isoformat()
            )
            for month in self.missing_months
        )

    def _carried_from(self, month: dt.date) -> dt.date:
        """Return the most recent covered month before ``month``, whose value carries forward.

        A missing month is strictly interior — it lies between the first and last covered month —
        so there is always a month before it to carry.
        """
        position = int(self.values.index.searchsorted(pd.Timestamp(month), side="left"))
        return pd.Timestamp(self.values.index[position - 1]).date()


def load_cpi(source: BundledSource | None = None) -> CpiSeries:
    """Read the committed CPI index and return it keyed by month start.

    ``source`` is the adapter, injected rather than a path: production passes nothing and gets
    ``BundledSource()`` over the committed bundle, and a test passes
    ``BundledSource(tmp_path / "reference")`` to drive a tampered bundle. That keeps paths out of
    the analysis layer entirely and reuses the seam ``test_bundled.py`` already uses.

    Nothing is aligned, interpolated or carried forward here — see the module docstring. The
    guarantee this function makes is the precondition
    :func:`~app.analysis.adjust.deflate` documents it needs: month-start keys, sorted and unique,
    strictly positive values.

    Raises
    ------
    ReferenceDataError
        The file has no usable rows, carries a second value column that makes it a total-return
        series rather than a price index, has a row that is not a month start (so it is not
        monthly), repeats a month, or holds a non-positive value. Each message names the offending
        dates.
    BundledDataError
        Propagated from the adapter unchanged: a manifest entry that is absent, a file whose
        SHA-256 does not match, or a bundle that has not been built. A corrupt bundle must not be
        mistaken for a short one.
    SourceEmpty
        Also propagated: a file whose every row is unusable parses to no points, which is the
        adapter's verdict to give rather than something to paper over with an empty series.

    """
    adapter = BundledSource() if source is None else source
    values = _monthly_series(adapter.fetch(CPI_SPEC))
    start = values.index[0].date()
    end = values.index[-1].date()
    return CpiSeries(
        values=values,
        start=start,
        end=end,
        missing_months=_missing_months(values.index, start=start, end=end),
    )


def _monthly_series(source_series: SourceSeries) -> pd.Series[float]:
    """Turn one adapter answer into the month-start keyed series ``deflate`` accepts.

    The checks run in the order that keeps each message about the real problem: is there data at
    all, is it a price index rather than a total-return one, is every date a month start, then are
    the values positive.
    """
    points = source_series.points
    if not points:
        raise ReferenceDataError(
            f"{CPI_SERIES_ID}: the bundled CPI file has no usable rows; a monthly index needs at "
            "least one month"
        )
    if source_series.basis != "price":
        raise ReferenceDataError(
            f"{CPI_SERIES_ID}: the bundled CPI file carries a second value column that differs "
            f"from close (basis {source_series.basis!r}); a consumer price index is a price index, "
            "not a total-return series, and deflating by an adjusted one would double-count"
        )

    not_month_starts = [point.date for point in points if point.date.day != MONTH_START_DAY]
    if not_month_starts:
        raise ReferenceDataError(
            f"{CPI_SERIES_ID}: the bundled CPI file is not monthly: "
            f"{not_month_starts[0].isoformat()} is not a month start "
            f"({len(not_month_starts)} of {len(points)} row(s) are not); a monthly index is keyed "
            "by the first of its month"
        )

    # Unreachable today — the dates are strictly ascending and every one is a month start — but a
    # month is the key downstream code joins on, so two rows for one month is refused by name
    # rather than collapsed by whoever gets there second.
    months = [point.date for point in points]
    if len(set(months)) != len(months):
        repeated = sorted({month for month in months if months.count(month) > 1})
        raise ReferenceDataError(
            f"{CPI_SERIES_ID}: the bundled CPI file has more than one row for "
            f"{repeated[0].strftime('%Y-%m')}; one row per month is what the key means"
        )

    values: pd.Series[float] = pd.Series(
        [float(point.close) for point in points],
        index=pd.DatetimeIndex(months, name="date"),
        dtype="float64",
        name=CPI_SERIES_ID,
    )
    _require_positive(values)
    return values


def _require_positive(values: pd.Series[float]) -> None:
    """Refuse an index with a zero or negative value, naming the first such date.

    Defensive rather than reachable through the adapter: :class:`~app.sources.base.Point` rejects a
    non-positive close on construction and ``BundledSource`` skips such a row before that. The rule
    is still stated and tested, because a CPI of zero would make every deflated value ``inf`` and a
    negative one would flip the sign of a "real" return.
    """
    offending = values[values <= 0]
    if not offending.empty:
        first = offending.index[0]
        raise ReferenceDataError(
            f"{CPI_SERIES_ID}: the bundled CPI value for {first.date().isoformat()} is "
            f"{float(offending.iloc[0])}; a price index is strictly positive, and deflating by a "
            "non-positive one is undefined"
        )


def _missing_months(present: pd.Index, *, start: dt.date, end: dt.date) -> tuple[dt.date, ...]:
    """Return the month starts between ``start`` and ``end`` that ``present`` omits.

    Bounded by the file's own span, so the answer is a property of the data rather than of when it
    was read: this module takes no clock, and a series that ends before the latest CPI release is
    not a hole. A gap is strictly interior by construction, which is what makes it a fact worth
    warning about.
    """
    covered = {pd.Timestamp(stamp).date() for stamp in present}
    return tuple(
        stamp.date()
        for stamp in pd.date_range(start=pd.Timestamp(start), end=pd.Timestamp(end), freq="MS")
        if stamp.date() not in covered
    )
