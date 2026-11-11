"""Tests for drawdown, the underwater curve and percentage-threshold crash episodes.

Every series here is hand-built on **consecutive calendar days**, so the day arithmetic is exact
and ``step`` and ``day`` coincide where the plan's §8.1 numbers say they should; the one fixture
that crosses a weekend exists precisely to prove the fields are calendar days rather than steps.
Each clause of :mod:`app.analysis.episodes`' documented episode rule has its own section, so a
regression names the clause it broke.

Four properties are *pins* rather than features, and each is written down because it would be easy
to "fix" later in a way that breaks the phase's promise:

* **The threshold comparison is strict.** A fall of exactly the threshold starts nothing, which
  matches :mod:`app.ingest.validate`'s wording for the extreme-move rule. The boundary test uses
  25 %, not 20 %: ``80 / 100 - 1`` is ``-0.1999…96`` in float64, so a 20 % boundary test would
  assert the opposite of the intended rule (plan R13).
* **The running peak resets on recovery.** A naive ``cummax``-only implementation passes the
  canonical case and fails the two-cycle case; the peak-reset section is what catches it.
* **Recovery is "at or above" the prior peak** (plan Q3), so a one-day return to the old high
  recovers rather than needing a new high.
* **Durations are calendar days, interval-style**, so ``underwater_days`` equals
  ``peak_to_trough_days + trough_to_recovery_days`` for a recovered episode. The weekend-gap test
  is the tripwire for an implementation that counts steps.

M6 appends the volatility-scaled episode tests to this file.
"""

from __future__ import annotations

import datetime as dt
import itertools

import pandas as pd
import pytest
from pandas.testing import assert_series_equal

from app.analysis.episodes import (
    DEFAULT_CRASH_THRESHOLDS,
    FALLBACK_CRASH_THRESHOLD,
    Episode,
    current_drawdown,
    deepest_drawdown,
    default_threshold,
    drawdown,
    episodes,
)
from app.ingest.registry import ASSET_CLASSES, load_registry

# A Thursday, so consecutive days walk through a weekend inside a five-point fixture.
FIRST_DAY = dt.date(2020, 1, 2)
THRESHOLD = 0.20


# --- helpers --------------------------------------------------------------------------


def _day(offset: int) -> dt.date:
    """Return the calendar day ``offset`` days after the first fixture day."""
    return FIRST_DAY + dt.timedelta(days=offset)


def _series(
    values: list[float],
    days: list[dt.date] | None = None,
    name: str = "sp500",
) -> pd.Series[float]:
    """Return a float64 series over ``days``, or over consecutive days when none are given."""
    resolved = days if days is not None else [_day(offset) for offset in range(len(values))]
    index = pd.DatetimeIndex(resolved, name="date")
    return pd.Series(values, index=index, dtype="float64", name=name)


def _two_cycles() -> pd.Series[float]:
    """Return a series with one recovered episode followed by one still open at the end.

    ``[100, 120, 90, 60, 130, 140, 100, 120]`` at 20 %: peak 120 falls to 60 (-50 %) and recovers
    at 130, then the peak resets to 130, rises to 140 and falls to 100 (-28.6 %) with no recovery
    before the data ends. Two episodes, one of each kind, which is what the invariant sections
    need.
    """
    return _series([100.0, 120.0, 90.0, 60.0, 130.0, 140.0, 100.0, 120.0])


# --- the canonical series: the plan's §8.1 answers ------------------------------------


def test_drawdown_is_the_plans_hand_computed_curve() -> None:
    """``[100,120,90,60,130]`` gives ``[0, 0, -0.25, -0.50, 0]``, exactly (§8.1)."""
    curve = drawdown(_series([100.0, 120.0, 90.0, 60.0, 130.0]))

    # 90/120 and 60/120 are binary-exact, so these are equalities rather than tolerances.
    assert list(curve) == [0.0, 0.0, -0.25, -0.5, 0.0]


def test_deepest_and_current_drawdown_on_the_canonical_series() -> None:
    """The deepest point is -50 %, and a series back at its high is not underwater at the end."""
    values = _series([100.0, 120.0, 90.0, 60.0, 130.0])

    assert deepest_drawdown(values) == -0.5
    assert current_drawdown(values) == 0.0


def test_the_canonical_series_has_exactly_one_episode_with_the_plans_figures() -> None:
    """Every column of the description's episode table, on the plan's own series (§8.1)."""
    found = episodes(_series([100.0, 120.0, 90.0, 60.0, 130.0]), threshold=THRESHOLD)

    assert len(found) == 1
    episode = found[0]
    assert episode.peak_date == _day(1)
    assert episode.trough_date == _day(3)
    assert episode.recovery_date == _day(4)
    assert episode.depth == -0.5
    assert episode.peak_to_trough_days == 2
    assert episode.trough_to_recovery_days == 1
    assert episode.underwater_days == 3
    assert episode.recovered is True


# --- an episode still open at the last observation ------------------------------------


def test_unrecovered_episode_has_no_recovery_date_and_no_recovery_leg() -> None:
    """``[100,120,60,80]`` never recovers: three fields say so together (§8.1)."""
    found = episodes(_series([100.0, 120.0, 60.0, 80.0]), threshold=THRESHOLD)

    assert len(found) == 1
    episode = found[0]
    assert episode.recovery_date is None
    assert episode.trough_to_recovery_days is None
    assert episode.recovered is False


def test_unrecovered_episodes_underwater_clock_runs_to_the_last_observation() -> None:
    """The peak (2020-01-03) to the last observation (2020-01-05) is two days, not a clock read."""
    episode = episodes(_series([100.0, 120.0, 60.0, 80.0]), threshold=THRESHOLD)[0]

    assert episode.peak_date == _day(1)
    assert episode.trough_date == _day(2)
    assert episode.depth == -0.5
    assert episode.peak_to_trough_days == 1
    # The clock stops at the last stored bar: a wall-clock reading would grow with time.
    assert episode.underwater_days == 2
    assert episode.underwater_days == episode.peak_to_trough_days + 1


def test_two_point_series_yields_one_open_episode() -> None:
    """The shortest series ``build_series`` allows still has a drawdown and an episode."""
    found = episodes(_series([100.0, 70.0]), threshold=THRESHOLD)

    assert len(found) == 1
    assert found[0].peak_date == _day(0)
    assert found[0].trough_date == _day(1)
    assert found[0].underwater_days == 1
    assert found[0].recovered is False


# --- no episode: a dip that stops short of the threshold ------------------------------


def test_a_dip_below_the_threshold_starts_no_episode() -> None:
    """``[100,120,110,125]`` falls 8.3 % from its peak, so it is a dip and not a crash."""
    values = _series([100.0, 120.0, 110.0, 125.0])

    assert episodes(values, threshold=THRESHOLD) == []
    # The curve still shows the dip: "no episode" is a statement about the threshold, not the data.
    assert float(drawdown(values).iloc[2]) == pytest.approx(-1.0 / 12.0, rel=1e-12)


# --- the threshold boundary is strict -------------------------------------------------


def test_a_fall_exactly_at_the_threshold_starts_no_episode() -> None:
    """25 % is binary-exact, which is why the boundary is tested here and never at 20 % (R13)."""
    assert episodes(_series([100.0, 75.0]), threshold=0.25) == []


def test_a_fall_one_point_past_the_threshold_starts_one() -> None:
    """The other side of the same boundary: ``[100, 74]`` is a 26 % fall, so it is an episode."""
    found = episodes(_series([100.0, 74.0]), threshold=0.25)

    assert len(found) == 1
    assert found[0].depth == pytest.approx(-0.26, rel=1e-12)


# --- recovery is "at or above" the prior peak (Q3) ------------------------------------


def test_recovery_happens_at_the_peak_not_above_it() -> None:
    """``[100,70,100]`` recovers on the third observation: returning to the high is enough."""
    found = episodes(_series([100.0, 70.0, 100.0]), threshold=THRESHOLD)

    assert len(found) == 1
    assert found[0].recovery_date == _day(2)
    assert found[0].trough_to_recovery_days == 1
    assert found[0].recovered is True


# --- the running peak resets on recovery ----------------------------------------------


def test_two_cycles_produce_two_episodes_and_the_second_starts_where_the_first_ended() -> None:
    """``[100,79,100,79,100]``: the reset clause, which a ``cummax``-only pass would get wrong."""
    found = episodes(_series([100.0, 79.0, 100.0, 79.0, 100.0]), threshold=THRESHOLD)

    assert len(found) == 2
    first, second = found
    assert first.peak_date == _day(0)
    assert first.recovery_date == _day(2)
    assert second.peak_date == first.recovery_date == _day(2)
    assert second.recovery_date == _day(4)
    assert first.depth == pytest.approx(-0.21, rel=1e-12)
    assert second.depth == pytest.approx(-0.21, rel=1e-12)


def test_episodes_are_ordered_oldest_first_and_never_overlap() -> None:
    """The order M11's combined timeline reads, and the non-overlap the reset guarantees."""
    found = episodes(_two_cycles(), threshold=THRESHOLD)

    assert [episode.peak_date for episode in found] == [_day(1), _day(5)]
    assert all(
        earlier.recovery_date is not None and earlier.recovery_date <= later.peak_date
        for earlier, later in itertools.pairwise(found)
    )


# --- the running peak keeps the earlier date on an equal high -------------------------


def test_an_equal_high_keeps_the_earlier_peak_date() -> None:
    """``[100,120,120,90]`` topped out on the first 120: a repeat high adds no information."""
    found = episodes(_series([100.0, 120.0, 120.0, 90.0]), threshold=THRESHOLD)

    assert len(found) == 1
    assert found[0].peak_date == _day(1)
    assert found[0].trough_date == _day(3)
    assert found[0].peak_to_trough_days == 2


# --- durations are calendar days, not steps ------------------------------------------


def test_durations_are_calendar_days_across_a_weekend() -> None:
    """A Friday peak and a Monday trough are three days apart and one step apart."""
    friday = dt.date(2020, 1, 3)
    monday = dt.date(2020, 1, 6)
    values = _series([100.0, 70.0], [friday, monday])

    episode = episodes(values, threshold=THRESHOLD)[0]

    assert episode.peak_to_trough_days == 3
    assert len(values) == 2  # one step; a step-counting implementation would report 1


# --- the interval invariant ----------------------------------------------------------


def test_every_recovered_episode_satisfies_the_interval_invariant() -> None:
    """``underwater_days`` is the two legs added, and the three recovery fields agree."""
    found = episodes(_two_cycles(), threshold=THRESHOLD)

    assert len(found) == 2
    for episode in found:
        assert episode.recovered == (episode.recovery_date is not None)
        assert episode.recovered == (episode.trough_to_recovery_days is not None)
    for episode in (entry for entry in found if entry.recovered):
        assert episode.trough_to_recovery_days is not None
        assert (
            episode.underwater_days == episode.peak_to_trough_days + episode.trough_to_recovery_days
        )


# --- the curve functions agree with the episodes -------------------------------------


def test_deepest_drawdown_is_the_curve_minimum_and_the_deepest_depths_depth() -> None:
    """One number, three routes to it: the curve, its minimum, and the episode record."""
    values = _two_cycles()

    curve = drawdown(values)
    found = episodes(values, threshold=THRESHOLD)

    assert deepest_drawdown(values) == pytest.approx(float(curve.min()), rel=1e-12)
    assert deepest_drawdown(values) == pytest.approx(min(e.depth for e in found), rel=1e-12)


def test_current_drawdown_is_the_last_point_of_the_curve() -> None:
    """A series ending below its high is underwater now, and says by how much."""
    values = _two_cycles()

    assert current_drawdown(values) == pytest.approx(float(drawdown(values).iloc[-1]), rel=1e-12)
    assert current_drawdown(values) == pytest.approx(120.0 / 140.0 - 1.0, rel=1e-12)


def test_an_episodes_depth_is_the_curve_at_its_trough() -> None:
    """``depth`` and ``drawdown()`` are one arithmetic, so they cannot report different falls."""
    values = _two_cycles()
    curve = drawdown(values)

    for episode in episodes(values, threshold=THRESHOLD):
        assert episode.depth == pytest.approx(
            float(curve.loc[pd.Timestamp(episode.trough_date)]), rel=1e-12
        )


# --- the curve's own properties ------------------------------------------------------


def test_drawdown_starts_at_zero_is_never_positive_and_keeps_its_identity() -> None:
    """The underwater curve's contract: shape, name, index and sign."""
    values = _series([100.0, 120.0, 90.0, 60.0, 130.0])

    curve = drawdown(values)

    assert float(curve.iloc[0]) == 0.0
    assert (curve <= 0.0).all()
    assert curve.dtype == "float64"
    assert curve.name == "sp500"
    assert curve.index.name == "date"
    assert list(curve.index) == list(values.index)


def test_a_monotone_rising_series_is_never_underwater() -> None:
    """No crash is a fact, not a missing answer: ``0.0`` and no episodes rather than ``NaN``."""
    values = _series([100.0, 110.0, 121.0, 133.1])

    assert episodes(values, threshold=THRESHOLD) == []
    assert list(drawdown(values)) == [0.0, 0.0, 0.0, 0.0]
    assert deepest_drawdown(values) == 0.0
    assert current_drawdown(values) == 0.0


# --- the per-asset-class defaults ----------------------------------------------------


def test_every_asset_class_the_registry_uses_has_a_threshold() -> None:
    """No lookup from a stored ``asset_class`` can fail: the table covers the registry exactly."""
    classes = {entry.asset_class for entry in load_registry().entries}

    assert classes == set(DEFAULT_CRASH_THRESHOLDS)
    assert classes <= ASSET_CLASSES
    for asset_class in sorted(classes):
        assert 0.0 < default_threshold(asset_class) < 1.0


def test_the_documented_defaults_are_the_ones_the_description_names() -> None:
    """Equities ~20 %, bonds ~10 %, crypto 30 %: the three the plan states outright (§6.4)."""
    assert default_threshold("equity") == 0.20
    assert default_threshold("bond") == 0.10
    assert default_threshold("crypto") == 0.30


def test_an_unknown_asset_class_falls_back_instead_of_raising() -> None:
    """``asset_class`` mirrors a free-form registry field, so the lookup has to stay total."""
    assert default_threshold("not_an_asset_class") == FALLBACK_CRASH_THRESHOLD
    assert default_threshold("") == FALLBACK_CRASH_THRESHOLD


# --- refusals ------------------------------------------------------------------------


def test_an_empty_series_is_refused_by_every_curve_function() -> None:
    """No peak to be below: one rule for the three functions rather than an ``IndexError``."""
    empty = _series([])

    with pytest.raises(ValueError, match="empty"):
        drawdown(empty)
    with pytest.raises(ValueError, match="empty"):
        current_drawdown(empty)
    with pytest.raises(ValueError, match="empty"):
        deepest_drawdown(empty)
    with pytest.raises(ValueError, match="empty"):
        episodes(empty, threshold=THRESHOLD)


@pytest.mark.parametrize("threshold", [0.0, 1.0, -0.2, 20.0])
def test_a_threshold_that_is_not_a_fraction_is_refused(threshold: float) -> None:
    """``20`` for "20 %" is a plain caller bug: it would yield an empty table for ever, silently."""
    with pytest.raises(ValueError, match="fraction"):
        episodes(_series([100.0, 70.0]), threshold=threshold)


# --- purity --------------------------------------------------------------------------


def test_episodes_leaves_its_input_unchanged_and_is_deterministic() -> None:
    """No mutation of the caller's series, and the same list twice: pure by construction."""
    values = _two_cycles()
    before = values.copy(deep=True)

    first = episodes(values, threshold=THRESHOLD)
    second = episodes(values, threshold=THRESHOLD)

    assert_series_equal(values, before)
    assert first == second
    assert all(isinstance(episode, Episode) for episode in first)
