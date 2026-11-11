r"""The five data-quality rules, as one pure function over a series' observations.

Validation answers one question per series: *is the history we hold fit to be read?* It decides
the six flags of plan §6.2 that need stored bars — ``non_positive_price``, ``extreme_move``,
``duplicate_dates``, ``out_of_order_dates``, ``long_gap`` and ``stale`` — and returns the counts
that go with them. ``app/ingest/health.py`` owns the closed vocabulary and the persisted record;
this module owns the decision.

The five rules:

1. **Non-positive prices.** Any ``close`` or ``adj_close`` at or below zero, counted per row.
   Reachable only from data that did not pass through an adapter: ``Point`` rejects a
   non-positive value and every adapter builds ``Point``\\ s, while ``store.upsert_observations``
   accepts one and the schema has no ``CHECK`` on the column. That is deliberate — the rule
   describes stored history, it does not re-police the adapters.
2. **Extreme single-day moves.** A close-to-close change strictly beyond a percentage
   threshold. It fires for real market events (1987, a crypto crash) as well as for corruption;
   a flag is an honest label, not an error.
3. **Duplicated and out-of-order dates.** Two independent counters. They fire only on a
   sequence that is not already sorted, which is why the input order is taken **as given** and
   never repaired here: sorting first would make both permanently unreachable. A store read
   comes back sorted, so on stored data these two are legitimately quiet — the rule exists for
   a sequence handed over before it is written, and for any future reader that is not
   ``read_observations``.
4. **Long gaps.** More consecutive skipped sessions than a cadence-specific threshold, so a
   long weekend is not a gap and one absent month of CPI is publication lag rather than a hole.
5. **Staleness.** How many sessions the series is behind an injected ``today``, with a
   business-day tolerance so a foreign-exchange holiday or a source that lags one session is not
   a false alarm. Monthly series get their own rule, and there is no call to
   ``dt.date.today()`` anywhere in this module: the clock is an argument.

Nothing here does I/O — no file, no database, no clock — so the module is a pure function of its
arguments and a test can pin every boundary.

Two deliberate choices a reader may trip on:

* ``worst_gap_days`` is measured in **calendar** days (the column name says days, and one unit
  per column), while ``long_gap`` is decided in **skipped sessions or months**, which is the
  question that actually matters. A series can therefore report ``worst_gap_days = 21`` with
  ``gap_count = 2`` on a monthly cadence.
* The flag strings are repeated here as literals rather than imported from ``health``:
  ``health`` imports this module, so importing back would be a cycle. A test pins the six as a
  subset of ``health.FLAGS`` so the duplication cannot drift.
"""

from __future__ import annotations

import datetime as dt
import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app import config
from app.ingest.store import Observation
from app.sources.base import Measure

# ``daily`` means "sessions on consecutive weekdays"; ``monthly`` means "one row per month".
Cadence = Literal["daily", "monthly"]

# The six flags this module can decide, spelled exactly as plan §6.2 spells them.
FLAG_NON_POSITIVE_PRICE = "non_positive_price"
FLAG_EXTREME_MOVE = "extreme_move"
FLAG_DUPLICATE_DATES = "duplicate_dates"
FLAG_OUT_OF_ORDER_DATES = "out_of_order_dates"
FLAG_LONG_GAP = "long_gap"
FLAG_STALE = "stale"

VALIDATION_FLAGS: frozenset[str] = frozenset(
    {
        FLAG_NON_POSITIVE_PRICE,
        FLAG_EXTREME_MOVE,
        FLAG_DUPLICATE_DATES,
        FLAG_OUT_OF_ORDER_DATES,
        FLAG_LONG_GAP,
        FLAG_STALE,
    }
)

# Two business days of slack, reused from config where it is already documented as exactly this
# tolerance. Reading the module constant rather than ``settings`` keeps environment wiring a
# decision for the caller (M6) instead of this module.
DEFAULT_STALE_BUSINESS_DAYS = config.DEFAULT_GAP_TOLERANCE_DAYS

# The threshold for a single-day move. The same knob ``config`` already exposes.
DEFAULT_EXTREME_MOVE_PCT = config.DEFAULT_EXTREME_MOVE_PCT

# A gap needs its own number: five skipped sessions is a week of missing data, and reusing the
# two-day staleness tolerance here would fire on every long weekend. It stays a parameter so a
# caller can wire it to ``Settings`` once a milestone owns ``config.py``.
DEFAULT_GAP_ALERT_BUSINESS_DAYS = 5

# One absent month is publication lag (CPI is revised and released weeks late), not a hole.
DEFAULT_GAP_ALERT_MONTHS = 1

# CPI is routinely two months behind the calendar, so a monthly series is only stale after it
# has missed more than that.
DEFAULT_STALE_MONTHS = 2

# Spacing at or above this many days means the series is published monthly. Chosen to sit
# between a month (28-31 days) and a long weekend plus a holiday cluster (at most ~10 days),
# with the whole of that range to spare on both sides.
MONTHLY_SPACING_DAYS = 20

_ONE_DAY = dt.timedelta(days=1)


@dataclass(frozen=True)
class ValidationReport:
    """What one pass over a series' bars found, as counts and a sorted flag set.

    The counts are kept alongside the flags because a record says *how many* bad rows a series
    has, not only *that* it has some: two duplicate dates and two thousand are different
    problems, and only the count tells them apart.
    """

    rows: int
    first_date: dt.date | None
    last_date: dt.date | None
    flags: tuple[str, ...]
    non_positive: int
    extreme_moves: int
    duplicate_dates: int
    out_of_order: int
    gap_count: int
    worst_gap_days: int | None


def infer_cadence(observations: Sequence[Observation]) -> Cadence:
    """Infer ``daily`` or ``monthly`` from the median spacing between consecutive dates.

    The registry carries no cadence field and ``cpi_us`` is not a registry series at all, so the
    cadence has to be read off the data. The median rather than the mean, because a single hole
    (the committed CPI file is missing 2025-10) drags a mean upwards and would mislabel nothing
    else but is still the wrong statistic. Fewer than two dates, or none at all, is ``daily``:
    an empty series says nothing about its own cadence and daily is the common case.
    """
    spacings = sorted(
        (later.date - earlier.date).days
        for earlier, later in itertools.pairwise(observations)
        if later.date > earlier.date
    )
    if not spacings:
        return "daily"
    return "monthly" if spacings[len(spacings) // 2] >= MONTHLY_SPACING_DAYS else "daily"


def business_days_between(earlier: dt.date, later: dt.date) -> int:
    """Count weekdays in ``(earlier, later]`` — the sessions a series could have printed.

    Both ends are handled as a half-open weekday count, so ``earlier`` itself never counts and
    ``later`` does. That is what makes "Friday's close read on Monday" one session behind rather
    than two or zero. No holiday calendar is involved: the tolerance exists precisely so that
    exchange holidays, which this function cannot know about, are absorbed rather than guessed
    at.
    """
    return _weekdays_between(earlier + _ONE_DAY, later + _ONE_DAY)


def months_between(earlier: dt.date, later: dt.date) -> int:
    """Return the number of calendar months from ``earlier`` to ``later``.

    The day of the month is deliberately ignored: a monthly series reports on the 1st, and
    whether a release landed on the 1st or the 3rd must not change whether it is stale.
    """
    return (later.year - earlier.year) * 12 + (later.month - earlier.month)


def validate_series(
    observations: Sequence[Observation],
    *,
    measure: Measure,
    cadence: Cadence | None = None,
    today: dt.date | None = None,
    stale_business_days: int = DEFAULT_STALE_BUSINESS_DAYS,
    gap_alert_business_days: int = DEFAULT_GAP_ALERT_BUSINESS_DAYS,
    gap_alert_months: int = DEFAULT_GAP_ALERT_MONTHS,
    stale_months: int = DEFAULT_STALE_MONTHS,
    extreme_move_pct: float = DEFAULT_EXTREME_MOVE_PCT,
) -> ValidationReport:
    """Apply the five rules to ``observations`` and return the counts and flags.

    ``observations`` is read **in the order given** and is never sorted or de-duplicated — see
    the module docstring for why that is load-bearing. ``cadence`` defaults to the inferred one.
    ``today`` is injected so nothing here depends on the wall clock; ``None`` suppresses the
    staleness rule entirely, which is what a caller that has no reference date should say.

    A ``measure: yield`` series skips both price rules (``non_positive_price`` and
    ``extreme_move``): ``registry.yaml`` states that ``^TNX`` must never go through price
    validation, and a yield of ``0.00%`` is a real print rather than a corrupt one. Gaps and
    staleness still apply — a yield series can go missing or go quiet like anything else, so
    they are reported with the counts left at zero rather than fabricated.
    """
    resolved_cadence = infer_cadence(observations) if cadence is None else cadence
    check_prices = measure == "price"

    seen: set[dt.date] = set()
    non_positive = 0
    extreme_moves = 0
    duplicate_dates = 0
    out_of_order = 0
    gap_count = 0
    worst_gap_days: int | None = None
    first_date: dt.date | None = None
    last_date: dt.date | None = None
    previous: Observation | None = None

    for observation in observations:
        day = observation.date
        if day in seen:
            duplicate_dates += 1
        seen.add(day)
        first_date = day if first_date is None else min(first_date, day)
        last_date = day if last_date is None else max(last_date, day)

        if check_prices and (observation.close <= 0.0 or observation.adj_close <= 0.0):
            non_positive += 1

        if previous is not None:
            span = (day - previous.date).days
            if span > 0:
                # Only forward spans can be a gap: a backwards one is already counted as
                # out-of-order, and a negative width in a "worst gap" column would be a lie.
                worst_gap_days = span if worst_gap_days is None else max(worst_gap_days, span)
                if _breaks_cadence(
                    previous.date,
                    day,
                    cadence=resolved_cadence,
                    gap_alert_business_days=gap_alert_business_days,
                    gap_alert_months=gap_alert_months,
                ):
                    gap_count += 1
            elif span < 0:
                out_of_order += 1

            # A predecessor at or below zero is skipped: the non-positive rule already covers
            # it and the percentage change from zero is meaningless (or a division by zero).
            if check_prices and previous.close > 0.0:
                move = abs(observation.close - previous.close) / previous.close * 100.0
                if move > extreme_move_pct:
                    extreme_moves += 1
        previous = observation

    flags: list[str] = []
    if non_positive:
        flags.append(FLAG_NON_POSITIVE_PRICE)
    if extreme_moves:
        flags.append(FLAG_EXTREME_MOVE)
    if duplicate_dates:
        flags.append(FLAG_DUPLICATE_DATES)
    if out_of_order:
        flags.append(FLAG_OUT_OF_ORDER_DATES)
    if gap_count:
        flags.append(FLAG_LONG_GAP)
    if _is_stale(
        last_date,
        today,
        cadence=resolved_cadence,
        stale_business_days=stale_business_days,
        stale_months=stale_months,
    ):
        flags.append(FLAG_STALE)

    return ValidationReport(
        rows=len(observations),
        first_date=first_date,
        last_date=last_date,
        flags=tuple(sorted(flags)),
        non_positive=non_positive,
        extreme_moves=extreme_moves,
        duplicate_dates=duplicate_dates,
        out_of_order=out_of_order,
        gap_count=gap_count,
        worst_gap_days=worst_gap_days,
    )


def _breaks_cadence(
    earlier: dt.date,
    later: dt.date,
    *,
    cadence: Cadence,
    gap_alert_business_days: int,
    gap_alert_months: int,
) -> bool:
    """Return whether the stretch from ``earlier`` to ``later`` is a gap worth flagging."""
    if cadence == "monthly":
        return months_between(earlier, later) - 1 > gap_alert_months
    return _skipped_business_days(earlier, later) > gap_alert_business_days


def _is_stale(
    last_date: dt.date | None,
    today: dt.date | None,
    *,
    cadence: Cadence,
    stale_business_days: int,
    stale_months: int,
) -> bool:
    """Return whether a series ending at ``last_date`` is behind the expected last session.

    A series whose last bar is in the future is never stale: a mismatched clock or a source that
    stamps a bar with tomorrow's date is a different problem, and reporting it as staleness
    would send an operator looking for missing data that is not missing.
    """
    if today is None or last_date is None or last_date > today:
        return False
    if cadence == "monthly":
        return months_between(last_date, today) > stale_months
    return business_days_between(last_date, today) > stale_business_days


def _skipped_business_days(earlier: dt.date, later: dt.date) -> int:
    """Count the weekdays strictly between two dates — the sessions that never printed."""
    return _weekdays_between(earlier + _ONE_DAY, later)


def _weekdays_between(start: dt.date, end: dt.date) -> int:
    """Count weekdays in the half-open interval ``[start, end)``.

    Whole weeks contribute five each and the remainder is at most six days, so the cost is
    constant rather than proportional to the span: a fifty-year series asks this once per bar
    pair, and a per-day loop there would be the slowest thing in an ingest.
    """
    if end <= start:
        return 0
    days = (end - start).days
    weeks, remainder = divmod(days, 7)
    total = weeks * 5
    for offset in range(remainder):
        if (start + dt.timedelta(days=weeks * 7 + offset)).weekday() < 5:
            total += 1
    return total
