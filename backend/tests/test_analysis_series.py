"""Tests for the series bridge: basis selection, the window, refusals and the warning wires.

Everything here is a hand-built sequence of :class:`~app.ingest.store.Observation`, so no test
needs a database, a socket or a fixture: the builder is pure and these are the answers it must
produce. Three properties are *pins* rather than features, and each is written down because it
would be easy to "fix" later in a way that breaks the phase's promise:

* **Basis never falls back.** A price read of a dividend-paying series returns ``close`` exactly
  and says so via ``basis``; the adjusted column is never substituted, and a total-return read of
  an index returns the (identical) numbers labelled ``total_return`` rather than refusing.
* **The yield guard fires before the data is looked at.** ``tnx`` refuses even with a healthy
  two-point series, because a yield cannot be measured with price maths (plan D4).
* **The warning strings are a vocabulary.** Phase 7 renders them and can only match on text, so the
  templates are asserted through the module constants instead of by re-typing the prose here.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from app.analysis.series import (
    WARNING_CPI_TRUNCATION_TEMPLATE,
    WARNING_FLAG_TEMPLATE,
    NotAnalysable,
    PriceSeries,
    build_series,
    build_warnings,
)
from app.analysis.settings import SeriesMeta, SeriesView
from app.ingest.store import Observation

D1 = dt.date(2020, 1, 2)
D2 = dt.date(2020, 1, 3)
D3 = dt.date(2020, 1, 6)
D4 = dt.date(2020, 1, 7)
D5 = dt.date(2020, 1, 8)


# --- helpers --------------------------------------------------------------------------


def _meta(
    series_id: str = "msci_world",
    *,
    measure: str = "price",
) -> SeriesMeta:
    """Return the registry-shaped metadata for a market series, or for ``tnx``."""
    return SeriesMeta(
        id=series_id,
        name="MSCI World" if series_id != "tnx" else "10-year Treasury yield",
        asset_class="equity" if series_id != "tnx" else "rate",
        measure=measure,  # type: ignore[arg-type]
        currency="USD",
    )


def _obs(day: dt.date, close: float, adj_close: float | None = None) -> Observation:
    """Return one observation, with ``adj_close`` defaulting to ``close`` (an index)."""
    return Observation(date=day, close=close, adj_close=close if adj_close is None else adj_close)


def _dividend_series() -> list[Observation]:
    """Return a total-return series: every ``adj_close`` differs from its ``close``."""
    return [
        _obs(D1, 100.0, 90.0),
        _obs(D2, 101.0, 91.5),
        _obs(D3, 102.0, 93.0),
    ]


# --- basis: which column, and never the other one -------------------------------------


def test_price_basis_reads_close_and_not_the_adjusted_column() -> None:
    """A price read returns ``close`` exactly; it must not silently use ``adj_close``."""
    series = build_series(_meta(), _dividend_series(), basis="price")

    assert list(series.values) == [100.0, 101.0, 102.0]
    assert list(series.values) != [90.0, 91.5, 93.0]
    assert series.basis == "price"


def test_total_return_basis_reads_the_adjusted_column() -> None:
    """A total-return read returns ``adj_close`` exactly."""
    series = build_series(_meta(), _dividend_series(), basis="total_return")

    assert list(series.values) == [90.0, 91.5, 93.0]
    assert series.basis == "total_return"


def test_index_series_yields_the_same_values_under_either_basis() -> None:
    """Where the two columns agree, both bases return those numbers — values, not a relabel."""
    observations = [_obs(D1, 100.0), _obs(D2, 101.0)]

    price = build_series(_meta("sp500"), observations, basis="price")
    total_return = build_series(_meta("sp500"), observations, basis="total_return")

    assert list(price.values) == list(total_return.values) == [100.0, 101.0]
    assert price.basis == "price"
    assert total_return.basis == "total_return"


# --- the comparison window ------------------------------------------------------------


def test_window_is_inclusive_at_both_ends() -> None:
    """Both boundary days survive: ``start`` and ``end`` are bounds, not half-open edges."""
    observations = [_obs(D1, 100.0), _obs(D2, 101.0), _obs(D3, 102.0), _obs(D4, 103.0)]

    series = build_series(_meta(), observations, start=D2, end=D3)

    assert [day.date() for day in series.index] == [D2, D3]
    assert list(series.values) == [101.0, 102.0]


def test_open_ended_windows() -> None:
    """A missing bound is unbounded, and no bound at all keeps everything."""
    observations = [_obs(D1, 100.0), _obs(D2, 101.0), _obs(D3, 102.0)]

    assert [day.date() for day in build_series(_meta(), observations, start=D2).index] == [D2, D3]
    assert [day.date() for day in build_series(_meta(), observations, end=D2).index] == [D1, D2]
    assert len(build_series(_meta(), observations).index) == 3


def test_source_span_is_the_pre_window_span() -> None:
    """A windowed series still reports the full span it was cut from (the truncation baseline)."""
    observations = [_obs(D1, 100.0), _obs(D2, 101.0), _obs(D3, 102.0), _obs(D4, 103.0)]

    full = build_series(_meta(), observations)
    windowed = build_series(_meta(), observations, start=D3)

    assert full.source_span == (D1, D4)
    assert windowed.source_span == (D1, D4)
    assert [day.date() for day in windowed.index] == [D3, D4]


# --- duplicates and ordering ----------------------------------------------------------


def test_duplicate_dates_collapse_to_the_last_value() -> None:
    """A repeated date keeps the later value, matching ``sources.base.sorted_unique_points``."""
    observations = [_obs(D1, 100.0), _obs(D2, 101.0), _obs(D1, 102.0)]

    series = build_series(_meta(), observations)

    assert len(series.index) == 2
    assert series.index.is_monotonic_increasing
    assert series.values.loc[pd.Timestamp(D1)] == 102.0
    assert series.values.loc[pd.Timestamp(D2)] == 101.0


def test_out_of_order_input_reads_back_sorted() -> None:
    """The index is ascending however the caller ordered the sequence."""
    observations = [_obs(D3, 102.0), _obs(D1, 100.0), _obs(D2, 101.0)]

    series = build_series(_meta(), observations)

    assert [day.date() for day in series.index] == [D1, D2, D3]
    assert list(series.values) == [100.0, 101.0, 102.0]


# --- the invariants the maths modules are allowed to assume ---------------------------


def test_series_invariants() -> None:
    """The index/values pairing a downstream module may rely on without re-checking."""
    series = build_series(_meta(), _dividend_series(), basis="total_return")

    assert isinstance(series, PriceSeries)
    assert series.values.dtype == "float64"
    assert series.index.is_unique
    assert series.index.is_monotonic_increasing
    assert len(series.index) == len(series.values)
    assert series.index.name == "date"
    assert series.values.name == "msci_world"
    assert series.meta.id == "msci_world"


# --- refusals -------------------------------------------------------------------------


def test_yield_series_is_refused_by_name() -> None:
    """``measure: yield`` refuses even with a healthy series: a yield is not a price (D4)."""
    with pytest.raises(NotAnalysable, match="tnx"):
        build_series(
            _meta("tnx", measure="yield"),
            [_obs(D1, 4.0), _obs(D2, 4.1)],
        )


def test_empty_input_is_refused_with_a_zero_count() -> None:
    """No observations at all is a refusal naming the count, not an empty pandas object."""
    with pytest.raises(NotAnalysable, match=r"0"):
        build_series(_meta(), [])


def test_one_point_is_refused_with_the_count() -> None:
    """One price has no return, no drawdown and no volatility, so it cannot be analysed."""
    with pytest.raises(NotAnalysable, match=r"1 point"):
        build_series(_meta(), [_obs(D1, 100.0)])


def test_a_window_leaving_one_point_is_refused_with_the_count() -> None:
    """The count in the message is the count *after* windowing, not the input length."""
    observations = [_obs(day, 100.0) for day in (D1, D2, D3, D4, D5)]

    with pytest.raises(NotAnalysable, match=r"1 point"):
        build_series(_meta(), observations, start=D5)


def test_start_after_end_is_a_caller_error_not_a_data_verdict() -> None:
    """``start > end`` is a ``ValueError`` the CLI can tell apart from ``NotAnalysable``."""
    observations = [_obs(D1, 100.0), _obs(D2, 101.0)]

    with pytest.raises(ValueError, match="after end") as raised:
        build_series(_meta(), observations, start=D2, end=D1)

    assert not isinstance(raised.value, NotAnalysable)


def test_not_analysable_is_a_value_error() -> None:
    """The refusal subclasses ``ValueError``, matching the registry and source error pattern."""
    assert issubclass(NotAnalysable, ValueError)


# --- the warning wires ----------------------------------------------------------------


def _view(**overrides: object) -> SeriesView:
    """Return a view with the given settings replaced."""
    return SeriesView(**overrides)  # type: ignore[arg-type]


def test_no_flags_and_a_nominal_view_produce_no_warnings() -> None:
    """The common case is silent: an empty tuple, not a placeholder line."""
    span = (dt.date(2000, 1, 3), dt.date(2020, 1, 2))

    assert build_warnings(view=_view(), source_span=span) == ()


def test_flags_become_sorted_warning_lines() -> None:
    """An unsorted flag set cannot make the output order-dependent."""
    warnings = build_warnings(view=_view(), flags=("stale", "short_history"))

    assert warnings == (
        WARNING_FLAG_TEMPLATE.format(flag="short_history"),
        WARNING_FLAG_TEMPLATE.format(flag="stale"),
    )
    assert all(line.startswith("stored flag: ") for line in warnings)


def test_real_view_reports_the_cpi_truncation() -> None:
    """A real series starting before CPI gets exactly the plan's line (§8.2, acceptance step 6)."""
    warnings = build_warnings(
        view=_view(deflation="real"),
        source_span=(dt.date(1927, 12, 30), dt.date(2026, 11, 10)),
        cpi_start=dt.date(1947, 1, 1),
    )

    assert warnings == ("real series starts 1947-01-01 (CPI)",)
    assert warnings == (WARNING_CPI_TRUNCATION_TEMPLATE.format(start="1947-01-01"),)


def test_nominal_view_never_reports_a_truncation() -> None:
    """Nothing is cut from a nominal series, so CPI's start is irrelevant to it."""
    warnings = build_warnings(
        view=_view(deflation="nominal"),
        source_span=(dt.date(1927, 12, 30), dt.date(2026, 11, 10)),
        cpi_start=dt.date(1947, 1, 1),
    )

    assert warnings == ()


def test_a_span_starting_at_or_after_cpi_start_is_not_truncated() -> None:
    """Only a *shorter* CPI history is truncation; starting on the same day loses nothing."""
    at_start = build_warnings(
        view=_view(deflation="real"),
        source_span=(dt.date(1947, 1, 1), dt.date(2026, 11, 10)),
        cpi_start=dt.date(1947, 1, 1),
    )
    after_start = build_warnings(
        view=_view(deflation="real"),
        source_span=(dt.date(1990, 1, 2), dt.date(2026, 11, 10)),
        cpi_start=dt.date(1947, 1, 1),
    )

    assert at_start == ()
    assert after_start == ()


def test_unknown_cpi_start_is_not_a_reassurance() -> None:
    """``cpi_start=None`` means "no CPI knowledge", so no truncation claim is invented."""
    assert (
        build_warnings(
            view=_view(deflation="real"),
            source_span=(dt.date(1927, 12, 30), dt.date(2026, 11, 10)),
            cpi_start=None,
        )
        == ()
    )


def test_truncation_line_precedes_the_flags() -> None:
    """Order is stable so a rendered caveat list cannot shuffle between runs."""
    warnings = build_warnings(
        view=_view(deflation="real"),
        source_span=(dt.date(1927, 12, 30), dt.date(2026, 11, 10)),
        flags=("stale", "price_only"),
        cpi_start=dt.date(1947, 1, 1),
    )

    assert warnings[0] == "real series starts 1947-01-01 (CPI)"
    assert warnings[1:] == ("stored flag: price_only", "stored flag: stale")
