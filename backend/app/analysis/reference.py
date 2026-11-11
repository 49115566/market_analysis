"""The committed reference data the view adjustments need: the monthly US CPI index and the rates.

:func:`load_cpi` and :func:`load_fx` are the only functions in the analysis package that read a
file, and both do so by delegating to :class:`~app.sources.bundled.BundledSource` — the
checksum-verified reader phase 2 already built — rather than growing a second CSV parser (plan D2).
What comes back from the CPI side is a :class:`CpiSeries`: a ``float64``
:class:`pandas.Series` keyed by **month start**, sorted, unique and strictly positive, plus the
two facts that travel with it, ``start`` and ``missing_months``. The FX side answers an
:class:`FxSeries`, which is the same series shape with the rate in one stated direction.
Six rules live here, each with a test in ``tests/test_analysis_reference.py``:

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
* **Every rate leaves here as USD per one foreign unit, and the inversion is this module's.**
  FRED publishes ``DEXJPUS`` as *yen per dollar* and ``DEXUSEU``/``DEXUSUK`` as *dollars per
  euro/pound* (plan §2.6), so the committed files keep the published direction — the header of each
  says which — and ``load_fx`` inverts the one pair that needs it. The inversion cannot live in
  :mod:`app.analysis.adjust`: plan §7 lets this module import only ``bundled``, ``series`` and
  ``settings``, so a ``to_usd`` that inverted would be a cycle. The consequence is that
  ``jpyusd.csv`` holds ``158.23``-style values while ``load_fx("JPY").values`` holds
  ``0.006319…``-style ones, and the pair's name is its identity rather than a claim about units.
* **The FX files are read through their own manifest, not the bundle's.** Plan D11 keeps FX out of
  ``registry.yaml`` and out of ``reference/manifest.json``, whose key set
  ``tests/test_offline_mode.py`` pins; but :class:`~app.sources.bundled.BundledSource` resolves a
  file only out of the manifest it was pointed at. So ``--fx`` writes ``reference/fx/manifest.json``
  beside the three CSVs and this module reads them through
  ``BundledSource(root=.../fx)`` — same reader, same SHA-256 verification, no second parser and no
  entry in the bundle manifest. *Do not "simplify" this back to ``BundledSource()``*: the bundle
  manifest does not and must not name an FX pair.

Refusals all raise :class:`ReferenceDataError`, a :class:`ValueError` in the house pattern
(:class:`~app.ingest.registry.RegistryError`, :class:`~app.analysis.series.NotAnalysable`), so M12's
CLI can report a bad reference file distinctly from a bug: a file that is not monthly, that carries
a total-return column, or whose values are not strictly positive is not a CPI index, and deflating
with it would produce numbers that look like answers. The same class refuses an unknown currency.

One thing worth knowing before editing: a genuinely repeated date never reaches this module.
``BundledSource`` de-duplicates through
:func:`~app.sources.base.sorted_unique_points` (last value wins) and drops rows whose close is
missing, unparsable or ``<= 0``, counting them only in a prose note. The month-start check below is
therefore what refuses two rows inside one month (the second is dated mid-month), and the positivity
check is defensive: :class:`~app.sources.base.Point` already rejects a non-positive value upstream.

What this module deliberately does *not* do: multiplying a price by a rate (that is
:func:`~app.analysis.adjust.to_usd`, M10), the monthly-to-daily alignment and any interpolation
across a hole (M3), the truncation warning text (M2), and assembling an
:class:`~app.analysis.settings.AnalysisResult` (M12).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pandas as pd

# ``app.sources.base`` is the adapter *contract* — the spec a fetch takes and the payload it
# returns. It opens nothing; the read is ``bundled``'s, which plan §7 names explicitly.
from app.sources.base import SeriesSpec, SourceSeries
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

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

# The FX directory under the reference root, and the pair table. ``scripts/build_reference_data.py``
# holds the same three pairs for the writing side; ``tests/test_analysis_reference.py`` pins the two
# tables against each other so a fetch and a read cannot disagree about a FRED id or a direction.
FX_DIRNAME = "fx"

# The one direction this module hands out. FRED publishes two of the three pairs the other way
# round, so the direction is a property of the pair, not a convention of the file.
USD_PER_FOREIGN = "usd_per_foreign"
FOREIGN_PER_USD = "foreign_per_usd"


@dataclass(frozen=True)
class FxPair:
    """One committed rate: the file it lives in, the FRED id behind it and its published direction.

    ``direction`` is what the *committed file* holds, not what :func:`load_fx` returns: the load
    inverts a ``FOREIGN_PER_USD`` pair so every caller sees USD per one foreign unit.
    """

    pair: str
    currency: str
    fred_id: str
    direction: str


FX_PAIRS: dict[str, FxPair] = {
    "EUR": FxPair(pair="eurusd", currency="EUR", fred_id="DEXUSEU", direction=USD_PER_FOREIGN),
    "GBP": FxPair(pair="gbpusd", currency="GBP", fred_id="DEXUSUK", direction=USD_PER_FOREIGN),
    "JPY": FxPair(pair="jpyusd", currency="JPY", fred_id="DEXJPUS", direction=FOREIGN_PER_USD),
}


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


@dataclass(frozen=True)
class FxSeries:
    """One bilateral rate in the app's convention, plus the facts that have to travel with it.

    ``values`` is the series :func:`~app.analysis.adjust.to_usd` multiplies by: a ``float64``
    :class:`pandas.Series` over a sorted, unique :class:`~pandas.DatetimeIndex` named ``date``,
    named after the pair (``jpyusd``, not ``JPY``), every value strictly positive, and — the point
    of the type — always **USD per one unit of** ``currency``. Pass ``fx.values`` to ``to_usd``.

    ``inverted`` records what the load had to do to get there: ``True`` for JPY, whose committed
    file holds yen per dollar because that is how FRED publishes ``DEXJPUS``. It is a fact about
    the file rather than about the result, which is why it is stored instead of inferred later: a
    reader who sees ``0.00632`` needs to know it was ``158.23`` upside down, and a test that only
    checked the magnitude would pass on a yen-squared Nikkei built from the un-inverted file.

    ``start`` and ``end`` are the covered span, so a caller can report a truncation (a USD DAX
    begins in 1999-01, eleven years after its euro one — R14's FX twin) without re-reading the
    index.

    Frozen, with the same caveat as :class:`CpiSeries`: a dataclass holding pandas objects is
    neither hashable nor comparable, so an ``FxSeries`` can never be a dict key and two cannot be
    compared with ``==``.
    """

    values: pd.Series[float]
    pair: str
    currency: str
    start: dt.date
    end: dt.date
    inverted: bool


def load_fx(currency: str, *, source: BundledSource | None = None) -> FxSeries:
    """Read one committed bilateral rate and return it as **USD per one foreign unit**.

    ``currency`` is an ISO code — ``"EUR"``, ``"GBP"``, ``"JPY"`` — matched case-insensitively
    against :data:`FX_PAIRS`. ``"USD"`` is refused rather than answered with a series of 1.0: a
    rate of exactly one is not data, and a caller that aligned and multiplied by it would produce
    a converted series whose basis it never checked.

    ``source`` is the adapter, injected rather than a path, exactly as in :func:`load_cpi`. It must
    be pointed at the **FX** root — ``BundledSource(root=.../reference/fx)`` — because the three
    CSVs are named in ``fx/manifest.json`` and deliberately not in the bundle manifest (D11, R4);
    production passes nothing and gets that root. A test passes a tampered ``tmp_path`` bundle.

    The inversion is here, not in :func:`~app.analysis.adjust.to_usd`: plan §7 lets this module
    import only ``bundled``, ``series`` and ``settings``, and ``adjust`` is none of those. A
    ``FOREIGN_PER_USD`` pair (JPY today) is inverted with ``1 / values``, which is what turns
    FRED's ``158.23`` into the ``0.006319…`` a yen-priced Nikkei needs.

    Raises
    ------
    ReferenceDataError
        The currency is not one the app commits a rate for, or is ``"USD"``. The message names
        both the request and the pairs that do exist, because "unknown currency" alone does not
        tell an operator whether the table or the caller is wrong.
    BundledDataError
        Propagated from the adapter unchanged: an FX manifest that is absent (so the ``--fx`` run
        has not been done in this checkout), an entry that is missing, or a file whose SHA-256 does
        not match.
    SourceEmpty
        Also propagated: a file whose every row is unusable.

    """
    pair = _pair_for(currency)
    adapter = BundledSource(root=DEFAULT_REFERENCE_ROOT / FX_DIRNAME) if source is None else source
    values = _rate_series(adapter.fetch(pair_spec(pair)), pair=pair)
    start = values.index[0].date()
    end = values.index[-1].date()
    return FxSeries(
        values=values,
        pair=pair.pair,
        currency=pair.currency,
        start=start,
        end=end,
        inverted=pair.direction == FOREIGN_PER_USD,
    )


def _pair_for(currency: str) -> FxPair:
    """Return the pair for ``currency``, refusing ``USD`` and anything not in the table by name."""
    code = currency.strip().upper()
    if code == "USD":
        raise ReferenceDataError(
            "load_fx('USD'): the US dollar is the app's base currency, so there is no rate to "
            "load; a series of 1.0 would invite a caller to align and multiply by it"
        )
    pair = FX_PAIRS.get(code)
    if pair is None:
        known = ", ".join(sorted(FX_PAIRS))
        raise ReferenceDataError(
            f"load_fx({currency!r}): no committed rate for that currency; the committed pairs are "
            f"{known}"
        )
    return pair


def _rate_series(source_series: SourceSeries, *, pair: FxPair) -> pd.Series[float]:
    """Turn one adapter answer into the USD-per-foreign series ``to_usd`` accepts.

    The adapter has already dropped missing and non-positive rows (``Point`` refuses a
    non-positive value), so the checks here are the ones that are about a *rate*: there is at least
    one observation, and — defensively, as in :func:`_monthly_series` — every value is positive.
    The inversion is one division, applied to the whole series at once so the result keeps its
    index, its order and its length.
    """
    points = source_series.points
    if not points:
        raise ReferenceDataError(
            f"{pair.pair}: the bundled FX file has no usable rows; a rate needs at least one day"
        )
    if source_series.basis != "price":
        raise ReferenceDataError(
            f"{pair.pair}: the bundled FX file carries a second value column that differs from "
            f"close (basis {source_series.basis!r}); a bilateral rate has no adjusted close"
        )

    values: pd.Series[float] = pd.Series(
        [float(point.close) for point in points],
        index=pd.DatetimeIndex([point.date for point in points], name="date"),
        dtype="float64",
        name=pair.pair,
    )
    _require_positive(values, series_id=pair.pair)
    if pair.direction == FOREIGN_PER_USD:
        # One division over the whole series, so the index and the name survive it.
        values = 1.0 / values
        values.name = pair.pair
    return values


def pair_spec(pair: FxPair) -> SeriesSpec:
    """Return the adapter spec for one pair, with no ``symbols``: the read resolves by ``id``."""
    return SeriesSpec(
        id=pair.pair,
        name=f"{pair.pair.upper()} bilateral rate",
        asset_class="rate",
        measure="price",
        currency="USD",
        basis_hint="price",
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


def _require_positive(
    values: pd.Series[float],
    *,
    series_id: str = CPI_SERIES_ID,
    consequence: str = "a price index is strictly positive, and deflating by a non-positive one "
    "is undefined",
) -> None:
    """Refuse a series with a zero or negative value, naming the first such date.

    Defensive rather than reachable through the adapter: :class:`~app.sources.base.Point` rejects a
    non-positive close on construction and ``BundledSource`` skips such a row before that. The rule
    is still stated and tested, because a CPI of zero would make every deflated value ``inf`` and a
    negative one would flip the sign of a "real" return — and a zero rate would flatten a converted
    series to nothing.

    ``series_id`` and ``consequence`` default to the CPI phrasing so the CPI message is
    byte-identical to what it was before FX existed; :func:`load_fx` passes the pair id and what a
    bad *rate* would cost, so a bad rate is named by its file and its own arithmetic.
    """
    offending = values[values <= 0]
    if not offending.empty:
        first = offending.index[0]
        raise ReferenceDataError(
            f"{series_id}: the bundled value for {first.date().isoformat()} is "
            f"{float(offending.iloc[0])}; {consequence}"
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
