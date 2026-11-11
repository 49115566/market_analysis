"""The five view adjustments: deflation, rebasing, moving average, smoothing and USD conversion.

Every function here is pure: it takes a ``float64`` :class:`pandas.Series` (a
:class:`~app.analysis.series.PriceSeries`'s ``values``), plus whatever reference data it needs as
an argument, and returns a new series. Nothing loads the CPI or FX file (M4, M10) or decides the
order the adjustments run in (M12). Five rules live here, each with a test in
``tests/test_analysis_adjust.py``:

* **``deflate`` is anchored on a CPI month.** ``real = nominal x CPI(base) / CPI(t)``, where the
  monthly CPI is *carried forward* from its month start to each price date and never interpolated:
  a price date inside a month uses that month's value, and a month missing from the CPI file
  (2025-10 is missing) reuses the previous month's rather than inventing one. ``base=None``
  anchors on the first covered observation, so the first real value equals the first nominal one
  by construction.
* **Rows before the first CPI month are dropped, not carried backwards.** The real series is
  genuinely shorter than the nominal one (R14) and never contains ``NaN``. *This module does not
  report that truncation*: the caller must pass ``cpi.index[0]`` to
  :func:`~app.analysis.series.build_warnings` as ``cpi_start``, which is where the caveat the
  reader sees is assembled.
* **The two anchors are different kinds of thing, which is why they take different arguments.**
  ``deflate(base=...)`` is a *CPI-month* anchor: any date inside a month uses that month's value,
  and the date need not be a trading day. ``rebase(at=...)`` is a *price-bar* anchor: the first
  observation on or after ``at`` is the one that becomes :data:`REBASE_BASE`. A Saturday ``at``
  therefore anchors on Monday's bar, and an ``at`` before the series anchors on the first bar.
* **``moving_average`` and ``smooth`` are trailing and counted in observations.** The window is
  ``window`` rows, not calendar days, ``min_periods=window`` means the first ``window - 1`` rows
  are ``NaN``, and those ``NaN`` are preserved rather than backfilled. A window longer than the
  series yields an all-``NaN`` series of the same shape instead of a partial mean or an exception.
* **``to_usd`` multiplies by USD per one foreign unit, and is the identity for a USD series.**
  ``fx`` arrives already in that convention (M10's :func:`~app.analysis.reference.load_fx` inverts
  the JPY pair at load, because plan §7 forbids this module from importing that one), so the
  arithmetic is one multiply. The rate is carried forward to each price date with the *same*
  ``reindex(..., method="ffill")`` :func:`deflate` uses — a Wednesday price takes Monday's fixing
  and never Tuesday's — and rows before the first rate are dropped rather than filled, exactly as
  a pre-CPI price is.

Preconditions these functions rely on instead of re-validating (each belongs to the module that
establishes it): ``values`` has a sorted, unique :class:`~pandas.DatetimeIndex` and finite values,
which is :class:`~app.analysis.series.PriceSeries`'s invariant and what the store enforces on
write; ``cpi`` is keyed by month start, sorted and positive, which is M4's loader; ``fx`` is daily,
sorted and positive, which is M10's. Re-checking either here would duplicate a rule without being
able to keep it in step.

What this module deliberately does *not* do: ``load_cpi`` and ``load_fx`` or the FX files
themselves (M4, M10), the pipeline's ``rebase_at is None`` means "absolute" branch, the order the
adjustments are applied in — including whether ``to_usd`` runs before or after ``deflate`` — and
the warning for the truncation a conversion causes (M12).
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

# Rebasing is expressed in percent: the bar at the anchor becomes this value (plan §6.3, "x 100").
REBASE_BASE = 100.0
# A mean over zero observations is not a mean; a window that small is a caller error, not data.
MIN_WINDOW = 1
# The base currency of the app: a series already priced in it needs no rate, which is why
# ``to_usd`` matches this rather than looking it up in a table it does not have.
BASE_CURRENCY = "USD"


def moving_average(values: pd.Series[float], window: int) -> pd.Series[float]:
    """Return the trailing mean of ``values`` over ``window`` observations.

    Trailing, not centred: row ``i`` is the mean of rows ``i - window + 1 .. i``, so the last row
    of the input is always the last row of the output and there is no look-ahead. ``NaN`` in the
    leading ``window - 1`` rows is the warm-up, kept as ``NaN`` rather than backfilled, because a
    mean of one observation presented as a 200-day average is a fabricated statistic.

    The window is counted in **observations, not calendar days**: three rows three months apart
    are still a three-observation window. ``window`` longer than the series is all ``NaN`` — a
    caller asking for more history than exists gets the warm-up, not a shorter window.

    Raises
    ------
    ValueError
        ``window < MIN_WINDOW``: there is no average of nothing, and a zero or negative window
        would silently become pandas' own meaning of it.

    """
    if window < MIN_WINDOW:
        raise ValueError(
            f"a moving average needs at least {MIN_WINDOW} observation(s), got window={window}"
        )
    return values.rolling(window=window, min_periods=window).mean()


def smooth(values: pd.Series[float], window: int) -> pd.Series[float]:
    """Return ``values`` smoothed with the same trailing mean :func:`moving_average` computes.

    One implementation, two call sites on purpose. Plan §6.3 gives both the same contract
    (trailing, ``min_periods=window``, leading ``NaN`` preserved), and the description's two
    settings — a moving-average *overlay* beside an optional *smoothing* — are two ways of showing
    one number, not two numbers. Delegating is what stops the two from drifting apart; a test pins
    the equality, so if a later phase wants a genuinely different smoother (an EWMA, say) that is a
    deliberate change with one test to update rather than an accidental one.

    Raises
    ------
    ValueError
        ``window < MIN_WINDOW``, exactly as :func:`moving_average` refuses it.

    """
    return moving_average(values, window)


def rebase(values: pd.Series[float], at: dt.date) -> pd.Series[float]:
    """Return ``values`` rescaled so the bar at or after ``at`` equals :data:`REBASE_BASE`.

    The anchor is the **first observation on or after ``at``**
    (``index.searchsorted(at, side="left")``), which is the stated policy for a non-trading day:
    ``at`` on a Saturday anchors on Monday's bar, ``at`` on a holiday anchors on the next traded
    day, and ``at`` before the series anchors on the first bar. Only the level changes — every
    pairwise ratio in the series, and therefore every return, drawdown and volatility, is
    unchanged.

    An ``at`` *after* the last observation has no bar to anchor on and raises rather than quietly
    using the last value: a rebase dated 2025 applied to data ending in 2024 would otherwise draw
    a chart whose "100" means something the caller never asked for.

    Raises
    ------
    ValueError
        ``at`` is after the last observation (the message names ``at`` and the last date), or the
        anchor bar's value is not strictly positive, so rebasing would divide by zero and poison
        every later metric with ``inf`` and no diagnostic.

    """
    position = int(values.index.searchsorted(pd.Timestamp(at), side="left"))
    if position >= len(values):
        last = values.index[-1]
        raise ValueError(
            f"cannot rebase at {at.isoformat()}: it is after the last observation "
            f"({last.date().isoformat()})"
        )

    anchor_date = values.index[position]
    anchor = float(values.iloc[position])
    if anchor <= 0:
        raise ValueError(
            f"cannot rebase at {anchor_date.date().isoformat()}: the value at that bar is "
            f"{anchor}, and rebasing divides by it"
        )
    rebased: pd.Series[float] = values / anchor * REBASE_BASE
    rebased.name = values.name
    return rebased


def deflate(
    values: pd.Series[float],
    cpi: pd.Series[float],
    *,
    base: dt.date | None = None,
) -> pd.Series[float]:
    """Return ``values`` in ``base``-month money: ``real = nominal x CPI(base) / CPI(t)``.

    ``cpi`` is the monthly index keyed by month start (M4's loader). It is carried **forward** to
    each price date with one ``reindex(..., method="ffill")``, so a price date inside a month uses
    that month's value, a price date in a month the file omits reuses the previous month's, and
    nothing is ever interpolated across a hole: a smoothed curve here would imply monthly
    knowledge the data does not have.

    ``base`` is a date, not a CPI row, and it is resolved the same way as the alignment — through
    the CPI month that contains it — so a ``base`` of 2020-01-15 and one of 2020-01-31 give the
    identical answer, and neither has to be a trading day. ``base=None`` anchors on the first
    covered observation, which makes the first real value equal the first nominal value.

    Rows before the first CPI month are dropped: there is no deflator to apply to them, and a
    ``NaN`` real price would propagate through every statistic downstream. The result is therefore
    shorter than the input and free of ``NaN`` — and the caller is responsible for saying so, by
    passing ``cpi.index[0]`` to :func:`~app.analysis.series.build_warnings`; this function does not
    warn, because it has no warning channel and no view to check.

    The arithmetic multiplies before it divides (``nominal * cpi(base) / cpi(t)`` rather than
    ``nominal * (cpi(base) / cpi(t))``) so that a price up 10 % in a month whose CPI is up 10 % is
    exactly flat instead of a fraction of an ulp off; R12 asks for tolerances on stored floats
    anyway, but the order costs nothing.

    Raises
    ------
    ValueError
        ``values`` is empty; the CPI covers none of the price dates; or ``base`` precedes the
        first CPI month, where there is no month to anchor on. Each message names the gap.

    """
    if values.empty:
        raise ValueError("cannot deflate an empty series")
    if cpi.empty:
        raise ValueError("cannot deflate without a CPI series")

    cpi_start = cpi.index[0]
    covered = values[values.index >= cpi_start]
    if covered.empty:
        raise ValueError(
            f"no CPI coverage for this series: the CPI starts {cpi_start.date().isoformat()}, "
            f"the series runs {values.index[0].date().isoformat()}.."
            f"{values.index[-1].date().isoformat()}"
        )

    base_date = covered.index[0] if base is None else pd.Timestamp(base)
    # Same ffill path as the alignment below, so a mid-month ``base`` cannot resolve differently
    # from the prices it anchors.
    base_cpi = cpi.reindex(pd.DatetimeIndex([base_date]), method="ffill").iloc[0]
    if pd.isna(base_cpi):
        raise ValueError(
            f"deflation base {base_date.date().isoformat()} is before the first CPI month "
            f"({cpi_start.date().isoformat()}); there is no CPI to anchor on"
        )
    anchor = float(base_cpi)

    aligned = cpi.reindex(covered.index, method="ffill")
    # Multiply before dividing, so a price and a CPI that rose by the same factor cancel exactly.
    real: pd.Series[float] = covered * anchor / aligned
    real.name = values.name
    return real


def to_usd(
    values: pd.Series[float],
    fx: pd.Series[float] | None = None,
    *,
    quote_currency: str,
) -> pd.Series[float]:
    """Return ``values`` converted to US dollars at ``fx``, the *USD per one foreign unit* rate.

    ``quote_currency`` is the currency ``values`` is priced in. It is matched case-insensitively
    and **``"USD"`` is the identity**: a dollar series is already in dollars, so it comes back as a
    copy with its index, name and dtype intact, and ``fx`` is ignored — not validated, not aligned.
    Ignoring it is deliberate: the pipeline applies this function to every series and passes
    whatever reference data it loaded, so a USD series handed a rate is the ordinary case rather
    than a contradiction. A *contradiction* would be a USD series with a missing rate, and the
    identity branch must not refuse that either, because there is nothing to multiply by.

    Otherwise ``fx`` is required and must be non-empty. It arrives in the app's one convention
    (M10's :func:`~app.analysis.reference.load_fx` does the JPY inversion at load, because plan §7
    keeps this module from importing that one), so the arithmetic is one multiply. The rate is
    carried forward to each price date with the module's single
    ``reindex(..., method="ffill")``: a Wednesday price uses the last fixing on or before
    Wednesday, a price on a holiday uses the previous trading day's, and nothing is interpolated or
    backfilled. The rate is *not* divided out, so a 1.10 rate on ``[100, 110]`` gives
    ``[110, 121]``.

    Rows before the first rate are **dropped**, exactly as :func:`deflate` drops pre-CPI rows, and
    a series with no overlap at all is refused. This makes a converted series shorter than the
    native one, and for FX that gap is large: the committed euro rate starts 1999-01-04 while
    ``dax`` starts 1987-12-30, and the yen rate starts 1971-01-04 while ``nikkei_225`` starts
    1965-01-05. A USD DAX is therefore about eleven years shorter than a EUR one. *This function
    does not report that truncation* — it has no warning channel and no view to check — so the
    caller is responsible for saying so, as it already is for CPI (R14).

    Raises
    ------
    ValueError
        ``values`` is empty; ``quote_currency`` is not ``"USD"`` and ``fx`` is ``None`` or empty
        (the message names the currency, because a missing yen rate and a missing euro rate are
        different operator problems); or the rate covers none of the price dates. Each message
        names what is missing.

    """
    if values.empty:
        raise ValueError("cannot convert an empty series to USD")

    if quote_currency.strip().upper() == BASE_CURRENCY:
        usd: pd.Series[float] = values.copy()
        usd.name = values.name
        return usd

    if fx is None or fx.empty:
        raise ValueError(
            f"cannot convert a {quote_currency} series to USD without an FX rate: "
            "load_fx(quote_currency) supplies one"
        )
    fx_start = fx.index[0]
    covered = values[values.index >= fx_start]
    if covered.empty:
        raise ValueError(
            f"no FX coverage for this series: the {quote_currency} rate starts "
            f"{fx_start.date().isoformat()}, the series runs "
            f"{values.index[0].date().isoformat()}..{values.index[-1].date().isoformat()}"
        )

    aligned = fx.reindex(covered.index, method="ffill")
    converted: pd.Series[float] = covered * aligned
    converted.name = values.name
    return converted
