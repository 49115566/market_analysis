"""Tests for the health record built from stored data, and for the flag vocabulary it owns.

These drive the real store: ``upsert_series`` -> ``upsert_observations`` ->
``build_health_from_store`` -> ``save_health`` -> ``read_health`` + ``read_flags``. Nothing is
faked, because the point of the milestone is that a stored series produces the record plan §6.2
describes.

Two things here are pins rather than features:

* **The ordering rules' reachability.** ``read_observations`` sorts and de-duplicates, so
  ``duplicate_dates`` and ``out_of_order_dates`` cannot fire on a store read. They still fire on
  an unsorted sequence handed to ``build_health`` before it is written, and one test asserts
  both halves so nobody later "fixes" the rule by sorting its input.
* **``cli.py``'s copy of the vocabulary.** M5 may not edit ``cli.py``, so its six constants and
  its ``verify_flags`` are checked against this module instead. Drift in either direction — a
  typo or a changed rule — fails here rather than in phase 7's renderer.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

import pytest

from app.ingest import cli, health, store
from app.ingest.health import (
    FLAG_DUPLICATE_DATES,
    FLAG_EXTREME_MOVE,
    FLAG_LONG_GAP,
    FLAG_NON_POSITIVE_PRICE,
    FLAG_OUT_OF_ORDER_DATES,
    FLAG_PRICE_ONLY,
    FLAG_SHORT_HISTORY,
    FLAG_STALE,
    FLAG_TRUNCATED_SOURCE,
    FLAG_YIELD_SERIES,
    FLAGS,
    HealthRecord,
    basis_flags,
    build_health,
    build_health_from_store,
    save_health,
)
from app.ingest.store import Observation, SeriesHealth
from app.ingest.validate import VALIDATION_FLAGS
from app.sources.base import Basis, Measure

FIXTURES = Path(__file__).parent / "fixtures" / "bundled"

# A Wednesday after every fixture's last bar, so no test drifts with the calendar.
TODAY = dt.date(2026, 11, 11)
REFRESHED_AT = dt.datetime(2026, 11, 11, 7, 20, tzinfo=dt.UTC)

ETF_SERIES_ID = "msci_world"
YIELD_SERIES_ID = "tnx"


# --- helpers --------------------------------------------------------------------------


def _read_csv(name: str) -> list[Observation]:
    """Parse a committed fixture CSV into observations in file order."""
    observations: list[Observation] = []
    for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines()[1:]:
        if not line.strip():
            continue
        fields = line.split(",")
        close = float(fields[1])
        observations.append(
            Observation(
                date=dt.date.fromisoformat(fields[0]),
                close=close,
                adj_close=float(fields[2]) if len(fields) > 2 else close,
            )
        )
    return observations


def _weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    """Return every weekday from ``start`` to ``end`` inclusive."""
    days: list[dt.date] = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += dt.timedelta(days=1)
    return days


def _dense_rows(
    start: dt.date, end: dt.date, *, adjusted: float = 0.0
) -> list[tuple[dt.date, float, float]]:
    """Build store-ready rows for a dense daily series, optionally with a separate adjusted column.

    ``adjusted`` is an additive offset on ``adj_close``: zero makes the series index-shaped
    (``adj_close == close``), anything else makes it fund-shaped.
    """
    rows: list[tuple[dt.date, float, float]] = []
    for index, day in enumerate(_weekdays(start, end)):
        close = 100.0 + index * 0.05
        rows.append((day, close, close + adjusted))
    return rows


def _seed(
    conn: sqlite3.Connection,
    *,
    series_id: str,
    measure: Measure = "price",
    basis_hint: str | None = None,
) -> str:
    """Seed one series row and return its id."""
    store.upsert_series(
        conn,
        series_id=series_id,
        name=series_id.upper(),
        asset_class="yield" if measure == "yield" else "equity",
        measure=measure,
        currency="USD",
        basis_hint=basis_hint,
    )
    return series_id


def _run(conn: sqlite3.Connection) -> int:
    """Open a refresh run, so a record can reference it through the FK."""
    return store.start_run(conn, mode="full", started_at=REFRESHED_AT)


def _store_dense(
    conn: sqlite3.Connection,
    series_id: str,
    start: dt.date,
    end: dt.date,
    *,
    adjusted: float = 0.0,
) -> None:
    """Write a dense daily series straight to the store."""
    store.upsert_observations(conn, series_id, _dense_rows(start, end, adjusted=adjusted))


def _build(
    conn: sqlite3.Connection,
    series_id: str,
    *,
    basis: Basis | None = "price",
    measure: Measure = "price",
    last_run_id: int | None = None,
    **kwargs: object,
) -> HealthRecord:
    """Build a record from the store with this module's usual metadata."""
    return build_health_from_store(
        conn,
        series_id,
        source="yahoo",
        currency="USD",
        basis=basis,
        measure=measure,
        today=TODAY,
        last_refresh_at=REFRESHED_AT,
        last_run_id=last_run_id,
        **kwargs,  # type: ignore[arg-type]
    )


# --- the vocabulary -------------------------------------------------------------------


def test_the_flag_vocabulary_is_exactly_the_thirteen_names_of_plan_section_6_2() -> None:
    expected = {
        "non_positive_price",
        "extreme_move",
        "duplicate_dates",
        "out_of_order_dates",
        "long_gap",
        "stale",
        "short_history",
        "truncated_source",
        "price_only",
        "adjustment_changed",
        "yield_series",
        "all_sources_failed",
        "unverified",
    }

    assert expected == set(FLAGS)
    assert len(FLAGS) == 13


def test_validations_six_flags_are_a_subset_of_the_vocabulary() -> None:
    """``validate`` repeats the strings to avoid an import cycle; this is what stops the drift."""
    assert VALIDATION_FLAGS <= FLAGS
    assert len(VALIDATION_FLAGS) == 6


def test_the_cli_constants_still_agree_with_the_owner_of_the_vocabulary() -> None:
    """``cli.py`` keeps a local copy until M6 relocates it; the copy must not drift."""
    assert cli.FLAG_ALL_SOURCES_FAILED == health.FLAG_ALL_SOURCES_FAILED
    assert cli.FLAG_PRICE_ONLY == FLAG_PRICE_ONLY
    assert cli.FLAG_SHORT_HISTORY == FLAG_SHORT_HISTORY
    assert cli.FLAG_TRUNCATED_SOURCE == FLAG_TRUNCATED_SOURCE
    assert cli.FLAG_UNVERIFIED == health.FLAG_UNVERIFIED
    assert cli.FLAG_YIELD_SERIES == FLAG_YIELD_SERIES


@pytest.mark.parametrize(
    ("measure", "basis"),
    [("price", "price"), ("price", "total_return"), ("yield", "price"), ("yield", "total_return")],
)
def test_the_cli_and_the_health_module_decide_the_same_basis_flags(
    measure: Measure, basis: Basis
) -> None:
    """The two implementations must agree, not merely spell their constants the same way."""
    from_cli = cli.verify_flags(
        measure=measure, basis=basis, truncated=False, years=20.0, threshold=15
    )

    assert from_cli == basis_flags(measure=measure, basis=basis)


def test_a_yield_never_earns_price_only() -> None:
    assert basis_flags(measure="yield", basis="price") == (FLAG_YIELD_SERIES,)


def test_a_price_basis_earns_price_only_and_a_total_return_basis_does_not() -> None:
    assert basis_flags(measure="price", basis="price") == (FLAG_PRICE_ONLY,)
    assert basis_flags(measure="price", basis="total_return") == ()


def test_an_unknown_basis_earns_nothing() -> None:
    assert basis_flags(measure="price", basis=None) == ()


# --- the record, field by field -------------------------------------------------------


def test_a_stored_series_produces_the_expected_record(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2026, 11, 2), dt.date(2026, 11, 10))
    run_id = _run(conn)

    record = _build(conn, series_id, last_run_id=run_id)
    save_health(conn, record)

    stored = store.read_health(conn, series_id)
    assert stored is not None
    assert stored.source == "yahoo"
    assert stored.rows == 7
    assert stored.first_date == dt.date(2026, 11, 2)
    assert stored.last_date == dt.date(2026, 11, 10)
    assert stored.gap_count == 0
    # The series spans one weekend, so the widest consecutive span is Fri -> Mon: 3 calendar
    # days, and no gap, because zero weekdays were skipped.
    assert stored.worst_gap_days == 3
    assert stored.basis == "price"
    assert stored.currency == "USD"
    assert stored.last_refresh_at == REFRESHED_AT
    assert stored.last_run_id == run_id
    assert store.read_flags(conn, series_id) == [FLAG_PRICE_ONLY]


def test_an_index_shaped_series_earns_price_only(conn: sqlite3.Connection) -> None:
    """``adj_close == close`` across the series is the honest label for an index (Trap B)."""
    series_id = _seed(conn, series_id="sp500", basis_hint="price")
    _store_dense(conn, series_id, dt.date(2026, 11, 2), dt.date(2026, 11, 10))

    record = _build(conn, series_id, basis="price")

    assert FLAG_PRICE_ONLY in record.flags


def test_an_etf_shaped_series_does_not_earn_price_only(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id=ETF_SERIES_ID, basis_hint="total_return")
    store.upsert_observations(
        conn,
        series_id,
        _dense_rows(dt.date(2026, 11, 2), dt.date(2026, 11, 10), adjusted=2.5),
    )

    record = _build(conn, series_id, basis="total_return")

    assert FLAG_PRICE_ONLY not in record.flags
    assert record.flags == ()
    assert record.health.basis == "total_return"


def test_a_yield_is_flagged_and_skips_price_validation(conn: sqlite3.Connection) -> None:
    """A ``0.00%`` print and a 40% swing are both real for a yield and neither is a defect.

    The series ends the session before ``TODAY``, so the *only* flag it can earn is
    ``yield_series``: staleness and gaps are not in play, which makes the absence of the two
    price flags a statement about the measure rather than about the calendar.
    """
    series_id = _seed(conn, series_id=YIELD_SERIES_ID, measure="yield")
    rows = [
        (dt.date(2026, 11, 2), 100.0, 100.0),
        (dt.date(2026, 11, 3), 0.0, 0.0),
        (dt.date(2026, 11, 4), 60.0, 60.0),
        (dt.date(2026, 11, 5), 60.6, 60.6),
        (dt.date(2026, 11, 10), 61.0, 61.0),
    ]
    store.upsert_observations(conn, series_id, rows)

    record = _build(conn, series_id, basis=None, measure="yield")
    save_health(conn, record)

    assert record.flags == (FLAG_YIELD_SERIES,)
    assert FLAG_NON_POSITIVE_PRICE not in record.flags
    assert FLAG_EXTREME_MOVE not in record.flags
    assert store.read_flags(conn, series_id) == [FLAG_YIELD_SERIES]


def test_the_same_rows_as_a_price_earn_both_price_flags(conn: sqlite3.Connection) -> None:
    """The counterpart to the yield test: the rule is live, the yield measure is what skips it."""
    series_id = _seed(conn, series_id="weird_price")
    rows = [
        (dt.date(2026, 11, 2), 100.0, 100.0),
        (dt.date(2026, 11, 3), 0.0, 0.0),
        (dt.date(2026, 11, 4), 60.0, 60.0),
        (dt.date(2026, 11, 5), 60.6, 60.6),
    ]
    store.upsert_observations(conn, series_id, rows)

    record = _build(conn, series_id, basis="price", measure="price")

    assert FLAG_NON_POSITIVE_PRICE in record.flags
    assert FLAG_EXTREME_MOVE in record.flags


def test_the_gappy_fixture_lands_with_one_gap_and_its_real_span(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    store.upsert_observations(
        conn, series_id, [(row.date, row.close, row.adj_close) for row in _read_csv("gappy.csv")]
    )

    record = _build(conn, series_id)
    save_health(conn, record)

    stored = store.read_health(conn, series_id)
    assert stored is not None
    assert stored.rows == 32
    assert stored.gap_count == 1
    assert stored.worst_gap_days == 17
    assert store.read_flags(conn, series_id) == [FLAG_LONG_GAP, FLAG_PRICE_ONLY]


def test_the_extreme_move_fixture_lands_with_one_move(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    store.upsert_observations(
        conn,
        series_id,
        [(row.date, row.close, row.adj_close) for row in _read_csv("extreme_move.csv")],
    )

    record = _build(conn, series_id)

    assert FLAG_EXTREME_MOVE in record.flags
    assert record.health.rows == 15


def test_a_series_behind_the_calendar_is_flagged_stale(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2026, 10, 1), dt.date(2026, 11, 6))

    stale = _build(conn, series_id)
    fresh = build_health_from_store(
        conn,
        series_id,
        source="yahoo",
        currency="USD",
        basis="price",
        measure="price",
        today=dt.date(2026, 11, 9),
        last_refresh_at=REFRESHED_AT,
    )

    assert FLAG_STALE in stale.flags
    assert FLAG_STALE not in fresh.flags


def test_short_history_and_truncation_come_from_the_caller(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2026, 11, 2), dt.date(2026, 11, 10))

    plain = _build(conn, series_id)
    pinned = _build(conn, series_id, min_years=15)
    truncated = _build(conn, series_id, truncated=True)

    assert FLAG_SHORT_HISTORY not in plain.flags
    assert FLAG_SHORT_HISTORY in pinned.flags
    assert FLAG_TRUNCATED_SOURCE in truncated.flags


def test_a_series_long_enough_is_not_short(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2020, 1, 1), dt.date(2026, 11, 10))

    record = _build(conn, series_id, min_years=5)

    assert FLAG_SHORT_HISTORY not in record.flags


def test_no_refresh_metadata_is_recorded_as_null(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2026, 11, 2), dt.date(2026, 11, 10))

    record = build_health(
        series_id=series_id,
        observations=store.read_observations(conn, series_id),
        source="bundled",
        currency="USD",
        basis="price",
        measure="price",
        today=TODAY,
        last_refresh_at=None,
    )
    save_health(conn, record)

    stored = store.read_health(conn, series_id)
    assert stored is not None
    assert stored.last_refresh_at is None
    assert stored.last_run_id is None
    assert stored.last_refresh_status is None
    assert stored.source == "bundled"


# --- persistence ----------------------------------------------------------------------


def test_saving_the_same_record_twice_leaves_one_row_and_one_flag_set(
    conn: sqlite3.Connection,
) -> None:
    series_id = _seed(conn, series_id="sp500")
    store.upsert_observations(
        conn, series_id, [(row.date, row.close, row.adj_close) for row in _read_csv("gappy.csv")]
    )
    record = _build(conn, series_id)

    save_health(conn, record)
    save_health(conn, record)

    row = conn.execute("SELECT count(*) AS n FROM series_health").fetchone()
    assert row is not None
    assert int(row["n"]) == 1
    assert store.read_flags(conn, series_id) == [FLAG_LONG_GAP, FLAG_PRICE_ONLY]


def test_a_flag_that_stops_firing_disappears(conn: sqlite3.Connection) -> None:
    """``replace_flags`` is a full replacement, which is what makes a refresh self-healing."""
    series_id = _seed(conn, series_id="sp500")
    store.upsert_observations(
        conn, series_id, [(row.date, row.close, row.adj_close) for row in _read_csv("gappy.csv")]
    )
    save_health(conn, _build(conn, series_id))
    assert FLAG_LONG_GAP in store.read_flags(conn, series_id)

    # Same series, now dense: the gap is gone and its flag must go with it.
    _store_dense(conn, series_id, dt.date(2026, 9, 14), dt.date(2026, 11, 10))
    save_health(conn, _build(conn, series_id))

    assert FLAG_LONG_GAP not in store.read_flags(conn, series_id)
    assert store.read_flags(conn, series_id) == [FLAG_PRICE_ONLY]


def test_a_flag_outside_the_closed_vocabulary_is_refused(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2026, 11, 2), dt.date(2026, 11, 10))
    record = _build(conn, series_id)
    invented = HealthRecord(
        health=record.health,
        flags=(*record.flags, "price_onnly"),
    )

    with pytest.raises(ValueError, match="outside plan"):
        save_health(conn, invented)

    assert store.read_health(conn, series_id) is None


def test_an_empty_series_raises_rather_than_fabricating_a_record(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")

    with pytest.raises(ValueError, match="no observations"):
        _build(conn, series_id)


def test_a_saved_record_satisfies_the_stores_own_dataclass(conn: sqlite3.Connection) -> None:
    series_id = _seed(conn, series_id="sp500")
    _store_dense(conn, series_id, dt.date(2026, 11, 2), dt.date(2026, 11, 10))

    record = _build(conn, series_id)

    assert isinstance(record.health, SeriesHealth)
    assert record.health.series_id == series_id


# --- the ordering rules' reachability -------------------------------------------------


def test_unsorted_rows_are_flagged_unsorted_and_clean_after_a_store_read(
    conn: sqlite3.Connection,
) -> None:
    """The milestone's correctness trap, asserted from both sides.

    On the sequence as delivered, both ordering rules fire. Read back through
    ``read_observations`` — which sorts and de-duplicates — they are structurally quiet. That is
    a property of the path, not dead code: a later "simplification" that sorted the input, or a
    reader that trusted the store read to be the only caller, would silently retire two rules.
    """
    series_id = _seed(conn, series_id="sp500")
    delivered = _read_csv("unsorted.csv")
    store.upsert_observations(
        conn, series_id, [(row.date, row.close, row.adj_close) for row in delivered]
    )

    as_delivered = build_health(
        series_id=series_id,
        observations=delivered,
        source="yahoo",
        currency="USD",
        basis="price",
        measure="price",
        today=TODAY,
        last_refresh_at=REFRESHED_AT,
    )
    from_store = _build(conn, series_id)

    assert FLAG_DUPLICATE_DATES in as_delivered.flags
    assert FLAG_OUT_OF_ORDER_DATES in as_delivered.flags
    assert FLAG_DUPLICATE_DATES not in from_store.flags
    assert FLAG_OUT_OF_ORDER_DATES not in from_store.flags
    # The store collapsed the repeated date, so it holds one fewer row than was delivered.
    assert from_store.health.rows == len(delivered) - 1


def test_a_store_read_is_always_ordered_which_is_why_those_rules_are_quiet(
    conn: sqlite3.Connection,
) -> None:
    series_id = _seed(conn, series_id="sp500")
    store.upsert_observations(
        conn,
        series_id,
        [(row.date, row.close, row.adj_close) for row in _read_csv("unsorted.csv")],
    )

    dates = [row.date for row in store.read_observations(conn, series_id)]

    assert dates == sorted(dates)
    assert len(dates) == len(set(dates))
