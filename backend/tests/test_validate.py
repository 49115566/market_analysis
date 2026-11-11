"""Tests for the five validation rules: each one fires, and each boundary stays quiet.

Fixed ``TODAY`` and an injected clock mean nothing here is a time bomb. The three committed
CSVs under ``fixtures/bundled/`` are read **in file order**, which is the only way the duplicate
and out-of-order rules can fire at all — see the note on the ordering tests below.

Boundary values are chosen to be exact in binary (``100.0``, ``75.0``, ``125.0``), so "exactly at
the threshold" is a real equality rather than a float coincidence.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from pathlib import Path

import pytest

from app.ingest import health
from app.ingest.store import Observation
from app.ingest.validate import (
    DEFAULT_EXTREME_MOVE_PCT,
    FLAG_DUPLICATE_DATES,
    FLAG_EXTREME_MOVE,
    FLAG_LONG_GAP,
    FLAG_NON_POSITIVE_PRICE,
    FLAG_OUT_OF_ORDER_DATES,
    FLAG_STALE,
    VALIDATION_FLAGS,
    business_days_between,
    infer_cadence,
    months_between,
    validate_series,
)

FIXTURES = Path(__file__).parent / "fixtures" / "bundled"

# A Wednesday. Every staleness test is relative to it, so the suite cannot expire.
TODAY = dt.date(2026, 11, 11)


# --- helpers --------------------------------------------------------------------------


def _read_csv(name: str) -> list[Observation]:
    """Parse a committed fixture CSV into observations **in file order**.

    Deliberately not ``BundledSource``: that adapter sorts and de-duplicates, which would make
    two of the five rules unreachable before validation ever saw the rows. Two columns mean the
    file carries no adjusted close, so it mirrors the close — the CPI case.
    """
    observations: list[Observation] = []
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    for line in lines[1:]:
        if not line.strip():
            continue
        fields = line.split(",")
        close = float(fields[1])
        adjusted = float(fields[2]) if len(fields) > 2 else close
        observations.append(
            Observation(
                date=dt.date.fromisoformat(fields[0]),
                close=close,
                adj_close=adjusted,
            )
        )
    return observations


def _obs(day: dt.date, close: float, adjusted: float | None = None) -> Observation:
    """Build one observation, defaulting the adjusted close to the close."""
    return Observation(date=day, close=close, adj_close=close if adjusted is None else adjusted)


def _weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    """Return every weekday from ``start`` to ``end`` inclusive."""
    days: list[dt.date] = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += dt.timedelta(days=1)
    return days


def _daily(
    start: dt.date,
    end: dt.date,
    *,
    hole: tuple[dt.date, dt.date] | None = None,
    close: float = 100.0,
) -> list[Observation]:
    """Build a flat daily series, optionally with an inclusive hole removed from it.

    Closes drift by a hundredth a day so the series is not suspiciously constant while every
    consecutive move stays far below any sane extreme-move threshold.
    """
    rows: list[Observation] = []
    for index, day in enumerate(_weekdays(start, end)):
        if hole is not None and hole[0] <= day <= hole[1]:
            continue
        rows.append(_obs(day, close + index * 0.01))
    return rows


def _monthly(
    start_year: int, month: int, count: int, *, skip: Collection[int] = ()
) -> list[Observation]:
    """Build ``count`` monthly observations from ``start_year``/``month``, skipping indices."""
    rows: list[Observation] = []
    year, current = start_year, month
    for index in range(count):
        if index not in skip:
            rows.append(_obs(dt.date(year, current, 1), 300.0 + index))
        year, current = (year + 1, 1) if current == 12 else (year, current + 1)
    return rows


# --- the fixture files themselves -----------------------------------------------------


def test_the_gappy_fixture_has_exactly_one_hole_and_a_flat_price_path() -> None:
    rows = _read_csv("gappy.csv")

    assert len(rows) == 32
    assert rows[0].date == dt.date(2026, 9, 14)
    assert rows[-1].date == dt.date(2026, 11, 10)
    # The hole is 2026-09-28 .. 2026-10-09: ten skipped weekday sessions across 17 calendar days.
    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)
    assert report.gap_count == 1
    assert report.worst_gap_days == 17
    assert report.flags == (FLAG_LONG_GAP,)


def test_the_unsorted_fixture_repeats_one_date_and_inverts_one_pair() -> None:
    rows = _read_csv("unsorted.csv")

    assert len(rows) == 10
    assert [row.date for row in rows][3:6] == [
        dt.date(2026, 11, 4),
        dt.date(2026, 11, 6),
        dt.date(2026, 11, 6),
    ]


def test_the_extreme_move_fixture_has_exactly_one_large_step() -> None:
    rows = _read_csv("extreme_move.csv")

    assert len(rows) == 15
    assert [row.close for row in rows][6] == 60.0
    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)
    assert report.extreme_moves == 1
    assert report.flags == (FLAG_EXTREME_MOVE,)


# --- rule 1: non-positive prices ------------------------------------------------------


def test_a_single_non_positive_close_fires_the_rule_exactly_once() -> None:
    rows = _daily(dt.date(2026, 11, 2), dt.date(2026, 11, 10))
    rows[4] = _obs(rows[4].date, -1.0)

    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)

    assert report.non_positive == 1
    assert FLAG_NON_POSITIVE_PRICE in report.flags


def test_a_zero_adjusted_close_also_fires_the_rule() -> None:
    rows = _daily(dt.date(2026, 11, 2), dt.date(2026, 11, 10))
    rows[2] = _obs(rows[2].date, 100.0, adjusted=0.0)

    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)

    assert report.non_positive == 1
    assert FLAG_NON_POSITIVE_PRICE in report.flags


def test_a_healthy_series_earns_no_price_flag() -> None:
    rows = _daily(dt.date(2026, 11, 2), dt.date(2026, 11, 10))

    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)

    assert report.non_positive == 0
    assert report.flags == ()


# --- rule 2: extreme single-day moves -------------------------------------------------


def test_a_move_exactly_at_the_threshold_does_not_fire() -> None:
    up = [_obs(dt.date(2026, 11, 2), 100.0), _obs(dt.date(2026, 11, 3), 125.0)]
    down = [_obs(dt.date(2026, 11, 2), 100.0), _obs(dt.date(2026, 11, 3), 75.0)]

    for rows in (up, down):
        report = validate_series(rows, measure="price", cadence="daily", today=None)
        assert report.extreme_moves == 0, rows[1].close
        assert FLAG_EXTREME_MOVE not in report.flags


def test_a_move_one_point_past_the_threshold_fires() -> None:
    rows = [_obs(dt.date(2026, 11, 2), 100.0), _obs(dt.date(2026, 11, 3), 126.0)]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.extreme_moves == 1
    assert report.flags == (FLAG_EXTREME_MOVE,)


def test_the_threshold_is_configurable_and_used_as_given() -> None:
    rows = [_obs(dt.date(2026, 11, 2), 100.0), _obs(dt.date(2026, 11, 3), 110.0)]

    lenient = validate_series(rows, measure="price", cadence="daily", today=None)
    strict = validate_series(
        rows, measure="price", cadence="daily", today=None, extreme_move_pct=5.0
    )

    assert lenient.extreme_moves == 0
    assert strict.extreme_moves == 1


def test_the_threshold_defaults_to_the_configured_percentage() -> None:
    rows = [
        _obs(dt.date(2026, 11, 2), 100.0),
        _obs(dt.date(2026, 11, 3), 100.0 + DEFAULT_EXTREME_MOVE_PCT + 1),
    ]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.extreme_moves == 1


def test_a_pair_whose_predecessor_is_not_positive_is_skipped() -> None:
    # The non-positive rule already reports the bad bar; a percentage change from zero would
    # be a division by zero, so it is not attempted.
    rows = [
        _obs(dt.date(2026, 11, 2), 0.0),
        _obs(dt.date(2026, 11, 3), 100.0),
    ]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.non_positive == 1
    assert report.extreme_moves == 0
    assert FLAG_EXTREME_MOVE not in report.flags


# --- rule 3: duplicated and out-of-order dates ----------------------------------------
#
# These two rules can only fire on a sequence that is not sorted, which is why the input order
# is taken as given. A store read comes back ordered, so on stored data they are legitimately
# quiet; the last test in this block pins that so nobody "fixes" the rule by sorting.


def test_a_repeated_date_fires_the_duplicate_rule_exactly_once() -> None:
    report = validate_series(
        _read_csv("unsorted.csv"), measure="price", cadence="daily", today=TODAY
    )

    assert report.duplicate_dates == 1
    assert report.flags == (FLAG_DUPLICATE_DATES, FLAG_OUT_OF_ORDER_DATES)


def test_a_date_before_its_predecessor_fires_the_out_of_order_rule_exactly_once() -> None:
    report = validate_series(
        _read_csv("unsorted.csv"), measure="price", cadence="daily", today=TODAY
    )

    assert report.out_of_order == 1


def test_the_two_ordering_rules_are_independent_counters() -> None:
    # Out of order but never repeated: 5th, 6th, 3rd, 8th.
    rows = [
        _obs(dt.date(2026, 11, 5), 100.0),
        _obs(dt.date(2026, 11, 6), 100.1),
        _obs(dt.date(2026, 11, 3), 100.2),
        _obs(dt.date(2026, 11, 8), 100.3),
    ]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.out_of_order == 1
    assert report.duplicate_dates == 0
    assert report.flags == (FLAG_OUT_OF_ORDER_DATES,)


def test_a_repeated_date_on_an_otherwise_sorted_series_does_not_fire_out_of_order() -> None:
    rows = [
        _obs(dt.date(2026, 11, 2), 100.0),
        _obs(dt.date(2026, 11, 3), 100.1),
        _obs(dt.date(2026, 11, 3), 100.2),
        _obs(dt.date(2026, 11, 4), 100.3),
    ]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.duplicate_dates == 1
    assert report.out_of_order == 0
    assert report.flags == (FLAG_DUPLICATE_DATES,)


def test_a_sorted_series_is_clean_and_the_same_rows_shuffled_are_not() -> None:
    """Reachability, both ways round: the rule is live on unsorted input, quiet on sorted.

    ``read_observations`` sorts *and* de-duplicates, so the ordering rules cannot fire on a
    store read. That is a property of the path, not dead code — and this test is what stops a
    later reader from "simplifying" the checks away, or from adding a sort that would make them
    unreachable.
    """
    rows = _read_csv("unsorted.csv")
    by_date = {row.date: row for row in rows}
    read_back = [by_date[day] for day in sorted(by_date)]

    shuffled = validate_series(rows, measure="price", cadence="daily", today=TODAY)
    sorted_report = validate_series(read_back, measure="price", cadence="daily", today=TODAY)

    assert FLAG_DUPLICATE_DATES in shuffled.flags
    assert FLAG_OUT_OF_ORDER_DATES in shuffled.flags
    assert FLAG_DUPLICATE_DATES not in sorted_report.flags
    assert FLAG_OUT_OF_ORDER_DATES not in sorted_report.flags


def test_validation_never_mutates_the_sequence_it_is_given() -> None:
    rows = _read_csv("unsorted.csv")
    before = [(row.date, row.close) for row in rows]

    validate_series(rows, measure="price", cadence="daily", today=TODAY)

    assert [(row.date, row.close) for row in rows] == before


# --- rule 4: long gaps ----------------------------------------------------------------


def test_a_gap_exactly_at_the_tolerance_does_not_fire_and_one_beyond_does() -> None:
    # 2026-11-09 -> 2026-11-17 skips exactly five sessions (10th, 11th, 12th, 13th, 16th);
    # -> 2026-11-18 skips six.
    at_limit = [_obs(dt.date(2026, 11, 9), 100.0), _obs(dt.date(2026, 11, 17), 100.1)]
    one_beyond = [_obs(dt.date(2026, 11, 9), 100.0), _obs(dt.date(2026, 11, 18), 100.1)]

    quiet = validate_series(at_limit, measure="price", cadence="daily", today=None)
    flagged = validate_series(one_beyond, measure="price", cadence="daily", today=None)

    assert quiet.gap_count == 0
    assert FLAG_LONG_GAP not in quiet.flags
    assert flagged.gap_count == 1
    assert FLAG_LONG_GAP in flagged.flags


def test_a_weekend_is_never_a_gap() -> None:
    friday = _obs(dt.date(2026, 11, 6), 100.0)
    monday = _obs(dt.date(2026, 11, 9), 100.1)

    report = validate_series([friday, monday], measure="price", cadence="daily", today=None)

    assert report.gap_count == 0
    assert report.worst_gap_days == 3


def test_a_long_weekend_with_a_holiday_is_not_a_gap_either() -> None:
    # Friday -> Tuesday, with the Monday a market holiday: one skipped session.
    rows = [_obs(dt.date(2026, 11, 6), 100.0), _obs(dt.date(2026, 11, 10), 100.1)]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.gap_count == 0


def test_a_daily_gap_is_counted_once_and_reported_in_calendar_days() -> None:
    report = validate_series(_read_csv("gappy.csv"), measure="price", cadence="daily", today=TODAY)

    assert report.gap_count == 1
    assert report.worst_gap_days == 17
    assert report.rows == 32


def test_two_holes_are_two_gaps_and_the_widest_sets_the_worst_span() -> None:
    rows = [
        _obs(dt.date(2026, 9, 1), 100.0),
        _obs(dt.date(2026, 9, 14), 100.1),
        _obs(dt.date(2026, 9, 28), 100.2),
    ]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.gap_count == 2
    assert report.worst_gap_days == 14


def test_a_backwards_pair_never_makes_the_worst_gap_negative() -> None:
    rows = [
        _obs(dt.date(2026, 11, 9), 100.0),
        _obs(dt.date(2026, 11, 6), 100.1),
        _obs(dt.date(2026, 11, 12), 100.2),
    ]

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert report.out_of_order == 1
    assert report.worst_gap_days == 6


def test_a_single_row_has_no_worst_gap() -> None:
    report = validate_series([_obs(dt.date(2026, 11, 9), 100.0)], measure="price", today=None)

    assert report.rows == 1
    assert report.worst_gap_days is None
    assert report.gap_count == 0


def test_an_empty_sequence_reports_nothing_and_raises_nothing() -> None:
    report = validate_series([], measure="price", today=TODAY)

    assert report.rows == 0
    assert report.first_date is None
    assert report.last_date is None
    assert report.worst_gap_days is None
    assert report.flags == ()


# --- rule 5: staleness ----------------------------------------------------------------


def test_a_friday_close_read_on_monday_is_not_stale() -> None:
    report = validate_series(
        _daily(dt.date(2026, 10, 1), dt.date(2026, 11, 6)),
        measure="price",
        cadence="daily",
        today=dt.date(2026, 11, 9),
    )

    assert FLAG_STALE not in report.flags


def test_a_monday_holiday_does_not_make_tuesday_stale() -> None:
    """The business-day tolerance exists for exactly this: two sessions, neither reported."""
    report = validate_series(
        _daily(dt.date(2026, 10, 1), dt.date(2026, 11, 6)),
        measure="price",
        cadence="daily",
        today=dt.date(2026, 11, 10),
    )

    assert business_days_between(dt.date(2026, 11, 6), dt.date(2026, 11, 10)) == 2
    assert FLAG_STALE not in report.flags


def test_three_sessions_behind_the_calendar_is_stale() -> None:
    report = validate_series(
        _daily(dt.date(2026, 10, 1), dt.date(2026, 11, 6)),
        measure="price",
        cadence="daily",
        today=dt.date(2026, 11, 11),
    )

    assert report.flags == (FLAG_STALE,)


def test_the_staleness_tolerance_is_configurable() -> None:
    rows = _daily(dt.date(2026, 10, 1), dt.date(2026, 11, 6))

    lenient = validate_series(
        rows, measure="price", cadence="daily", today=TODAY, stale_business_days=3
    )
    strict = validate_series(
        rows, measure="price", cadence="daily", today=TODAY, stale_business_days=1
    )

    assert FLAG_STALE not in lenient.flags
    assert FLAG_STALE in strict.flags


def test_a_missing_today_suppresses_the_staleness_rule() -> None:
    rows = _daily(dt.date(2026, 1, 1), dt.date(2026, 2, 2))

    report = validate_series(rows, measure="price", cadence="daily", today=None)

    assert FLAG_STALE not in report.flags


def test_a_last_date_in_the_future_is_never_stale() -> None:
    rows = [_obs(dt.date(2026, 11, 20), 100.0)]

    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)

    assert FLAG_STALE not in report.flags


# --- cadence --------------------------------------------------------------------------


def test_cadence_is_inferred_daily_from_weekday_spacing() -> None:
    assert infer_cadence(_daily(dt.date(2026, 11, 2), dt.date(2026, 11, 20))) == "daily"


def test_cadence_is_inferred_daily_even_with_one_long_hole() -> None:
    # The median, not the mean: one 17-day hole in 31 spacings must not relabel the series.
    rows = _read_csv("gappy.csv")

    assert infer_cadence(rows) == "daily"


def test_cadence_is_inferred_monthly_from_monthly_spacing() -> None:
    assert infer_cadence(_monthly(2025, 9, 14, skip={1})) == "monthly"


def test_cadence_defaults_to_daily_when_there_is_nothing_to_measure() -> None:
    assert infer_cadence([]) == "daily"
    assert infer_cadence([_obs(dt.date(2026, 11, 9), 100.0)]) == "daily"


def test_an_inferred_monthly_cadence_does_not_flag_the_committed_cpi_hole() -> None:
    """The real CPI file is missing 2025-10, which is publication lag, not a gap.

    Without this, the bundled reference series would be flagged on the day it lands.
    """
    rows = _read_csv("reference/cpi_us_monthly.csv")

    report = validate_series(rows, measure="price", today=TODAY)

    assert report.rows == 13
    assert report.gap_count == 0
    assert FLAG_LONG_GAP not in report.flags
    # It is two months of history in one step (2025-09 -> 2025-11), so the worst span is real
    # while the skipped-month count is exactly at the tolerance.
    assert report.worst_gap_days == 61


def test_two_missing_months_in_a_row_are_a_gap() -> None:
    rows = _monthly(2025, 9, 6, skip={1, 2})

    report = validate_series(rows, measure="price", cadence="monthly", today=None)

    assert report.gap_count == 1
    assert report.flags == (FLAG_LONG_GAP,)


def test_monthly_staleness_allows_two_months_and_flags_the_third() -> None:
    rows = _monthly(2025, 9, 14)

    within = validate_series(rows, measure="price", cadence="monthly", today=dt.date(2026, 12, 15))
    behind = validate_series(rows, measure="price", cadence="monthly", today=dt.date(2027, 1, 15))

    assert rows[-1].date == dt.date(2026, 10, 1)
    assert months_between(rows[-1].date, dt.date(2026, 12, 15)) == 2
    assert FLAG_STALE not in within.flags
    assert FLAG_STALE in behind.flags


def test_a_monthly_series_one_month_behind_is_not_stale() -> None:
    rows = _monthly(2025, 9, 14, skip={1})

    report = validate_series(rows, measure="price", cadence="monthly", today=TODAY)

    assert FLAG_STALE not in report.flags


# --- yield series ---------------------------------------------------------------------


def test_a_yield_skips_both_price_rules() -> None:
    rows = [
        _obs(dt.date(2026, 11, 2), 0.0),
        _obs(dt.date(2026, 11, 3), 4.88),
        _obs(dt.date(2026, 11, 4), 1.20),
    ]

    as_price = validate_series(rows, measure="price", cadence="daily", today=TODAY)
    as_yield = validate_series(rows, measure="yield", cadence="daily", today=TODAY)

    assert FLAG_NON_POSITIVE_PRICE in as_price.flags
    assert FLAG_EXTREME_MOVE in as_price.flags
    assert FLAG_NON_POSITIVE_PRICE not in as_yield.flags
    assert FLAG_EXTREME_MOVE not in as_yield.flags
    assert as_yield.non_positive == 0
    assert as_yield.extreme_moves == 0


def test_a_yield_still_reports_gaps_and_staleness() -> None:
    rows = [_obs(dt.date(2026, 9, 1), 4.1), _obs(dt.date(2026, 9, 25), 4.2)]

    report = validate_series(rows, measure="yield", cadence="daily", today=TODAY)

    assert report.gap_count == 1
    assert report.flags == (FLAG_LONG_GAP, FLAG_STALE)


# --- the report shape -----------------------------------------------------------------


def test_flags_are_sorted_and_drawn_only_from_the_closed_vocabulary() -> None:
    rows = _read_csv("unsorted.csv")

    report = validate_series(rows, measure="price", cadence="daily", today=dt.date(2027, 3, 1))

    assert list(report.flags) == sorted(report.flags)
    assert set(report.flags) <= VALIDATION_FLAGS
    assert VALIDATION_FLAGS <= health.FLAGS


def test_the_report_carries_the_series_span() -> None:
    rows = _read_csv("gappy.csv")

    report = validate_series(rows, measure="price", cadence="daily", today=TODAY)

    assert report.first_date == dt.date(2026, 9, 14)
    assert report.last_date == dt.date(2026, 11, 10)


# --- the two date helpers -------------------------------------------------------------


@pytest.mark.parametrize(
    ("earlier", "later", "expected"),
    [
        ("2026-11-06", "2026-11-09", 1),  # Friday -> Monday
        ("2026-11-06", "2026-11-10", 2),  # Friday -> Tuesday across a Monday holiday
        ("2026-11-09", "2026-11-09", 0),  # same day
        ("2026-11-09", "2026-11-06", 0),  # backwards is not a count
        ("2026-11-02", "2026-11-09", 5),  # a full week of sessions
    ],
)
def test_business_days_between_counts_weekdays_excluding_the_start(
    earlier: str, later: str, expected: int
) -> None:
    assert business_days_between(dt.date.fromisoformat(earlier), dt.date.fromisoformat(later)) == (
        expected
    )


@pytest.mark.parametrize(
    ("earlier", "later", "expected"),
    [
        ("2025-09-01", "2025-11-01", 2),
        ("2025-09-01", "2025-12-01", 3),
        ("2025-09-01", "2026-09-01", 12),
        ("2025-09-30", "2025-10-01", 1),  # the day of the month is ignored
        ("2026-10-01", "2026-10-01", 0),
    ],
)
def test_months_between_ignores_the_day_of_the_month(
    earlier: str, later: str, expected: int
) -> None:
    assert months_between(dt.date.fromisoformat(earlier), dt.date.fromisoformat(later)) == expected
