"""Tests for the rule-threshold vocabulary: completeness, kinds, precedence and both band rules.

Every expected value here is written out in this file — the plan's §6.1 default table, restated —
so a wrong default, a swapped kind or an accidental reordering cannot make a test agree with the
implementation. Each section names the docstring clause of :mod:`app.analysis.rules` it pins, so a
regression says which decision it broke.

Six fixtures carry the weight of this milestone, and each exists because a plausible wrong
implementation passes without it:

* **The restated table** (:data:`EXPECTED_SPECS`) pins all 21 names, defaults and kinds *and their
  order* in one comparison. A module that iterated a set, or that sorted its mapping, would pass a
  per-name lookup test and fail this one — which matters because M8 prints the table in vocabulary
  order and a reordered report is a report nobody can diff.
* **The `=>`-on-the-default test** (:func:`test_every_default_validates`) is the one that catches a
  default/kind mismatch. ``pace_volatility_ratio``'s ``1.0`` is illegal under a uniform
  ``0 < v < 1`` reading of "fraction", so this test is what forces the five kinds of clause 3 to
  stay honest: change the kind without the default, or the default without the kind, and it fails.
* **The equal-value provenance test** (:func:`test_a_global_override_equal_to_the_default_still_\
says_global`) is the one a comparison-based ``sources`` passes wrongly. Reporting ``default`` there
  would tell a reader their edit had been ignored, which is exactly the D8 failure the vocabulary
  exists to make visible.
* **The single-name market edit**
  (:func:`test_one_legal_market_cut_breaks_the_order_of_a_global_set`) is the sharpest monotonicity
  case: the override is a perfectly valid fraction and legal against the defaults *on its own*, and
  is refused only because the global set it layers onto puts a neighbouring cut above it. A per-name
  validator cannot catch that; resolution can.
* **The exact-cut test** (:func:`test_a_reweighting_lands_a_score_exactly_on_a_cut`) states plan
  D6's closed-lower reading where it is representable: a weight of ``3`` over a total of ``8`` is
  ``0.375``, which is bit-for-bit ``pace_cut_2``'s default, so the band boundary is a *value* rather
  than a straddle (plan §2.2, R5).
* **The isolation tests** (:func:`test_mutating_the_callers_mapping_cannot_change_a_resolved_set`,
  :func:`test_a_resolved_set_is_frozen_and_its_mappings_are_read_only`) cover the D4 promise that
  a resolved set is a record rather than a live view: a caller's later edit, or an in-place edit of
  the result, must not change what a read was told.

What this file deliberately does *not* test: the score, the band arithmetic or the input
comparisons (M3/M4 own them and this module hands them values), and the ``rule_threshold`` table
(M2 owns persistence). Nothing here needs a database, a fixture or a clock.
"""

from __future__ import annotations

import dataclasses
import math
from typing import get_args

import pytest

from app.analysis.rules import (
    SPECS,
    WEIGHT_TOTAL,
    ResolvedThresholds,
    RuleThresholdName,
    ThresholdKind,
    ThresholdSpec,
    resolve_thresholds,
    validate_threshold,
)
from app.analysis.settings import Key

# The plan's §6.1 table, restated by hand: every member of ``RuleThresholdName``, its default and
# the kind of number it is, in vocabulary order. Deliberately not derived from ``SPECS`` — this is
# the independent copy a drift test needs, and it is also the pin on insertion order.
EXPECTED_SPECS: tuple[tuple[RuleThresholdName, float, ThresholdKind], ...] = (
    # the four buy-pace inputs
    ("pace_drawdown", 0.10, "fraction"),
    ("pace_slope", 0.0, "signed"),
    ("pace_volatility_ratio", 1.0, "ratio"),
    ("pace_recovery", 0.90, "fraction"),
    # the three sell-urgency inputs
    ("urgency_trend_stretch", 0.25, "fraction"),
    ("urgency_slope", 0.0, "signed"),
    ("urgency_crash", 0.0, "crash"),
    # four cuts for five pace levels, three for four urgency levels
    ("pace_cut_1", 0.125, "fraction"),
    ("pace_cut_2", 0.375, "fraction"),
    ("pace_cut_3", 0.625, "fraction"),
    ("pace_cut_4", 0.875, "fraction"),
    ("urgency_cut_1", 0.25, "fraction"),
    ("urgency_cut_2", 0.5, "fraction"),
    ("urgency_cut_3", 0.75, "fraction"),
    # the seven weights; each family totals eight (plan D5, §2.2)
    ("pace_weight_drawdown", 2.0, "weight"),
    ("pace_weight_slope", 2.0, "weight"),
    ("pace_weight_volatility_ratio", 2.0, "weight"),
    ("pace_weight_recovery", 2.0, "weight"),
    ("urgency_weight_stretch", 2.0, "weight"),
    ("urgency_weight_slope", 2.0, "weight"),
    ("urgency_weight_crash", 4.0, "weight"),
)

# One representative name per kind, for the refusals that are about the kind rather than the name.
FRACTION_NAME: RuleThresholdName = "pace_drawdown"
RATIO_NAME: RuleThresholdName = "pace_volatility_ratio"
SIGNED_NAME: RuleThresholdName = "pace_slope"
CRASH_NAME: RuleThresholdName = "urgency_crash"
WEIGHT_NAME: RuleThresholdName = "pace_weight_drawdown"


# --- clause 1: the vocabulary is closed and complete ----------------------------------


def test_every_member_of_the_vocabulary_has_exactly_one_spec() -> None:
    """``SPECS`` covers ``RuleThresholdName`` and nothing more (clause 1, plan D1/R2).

    The same discipline ``Key`` gets, applied to a *separate* literal: a name without a spec is a
    threshold nothing can resolve, and a spec without a name is a value no rule can read.
    """
    names = set(get_args(RuleThresholdName))
    assert set(SPECS) == names
    assert len(names) == 21
    assert len(SPECS) == len(names)


def test_the_three_families_hold_seven_members_each() -> None:
    """Seven inputs, seven cuts and seven weights, in the shapes clause 2 describes."""
    names = set(get_args(RuleThresholdName))
    pace_cuts = {name for name in names if name.startswith("pace_cut_")}
    urgency_cuts = {name for name in names if name.startswith("urgency_cut_")}
    pace_weights = {name for name in names if name.startswith("pace_weight_")}
    urgency_weights = {name for name in names if name.startswith("urgency_weight_")}
    inputs = names - pace_cuts - urgency_cuts - pace_weights - urgency_weights

    assert len(inputs) == 7
    assert pace_cuts == {"pace_cut_1", "pace_cut_2", "pace_cut_3", "pace_cut_4"}
    assert urgency_cuts == {"urgency_cut_1", "urgency_cut_2", "urgency_cut_3"}
    assert len(pace_weights) == 4
    assert len(urgency_weights) == 3
    assert len(inputs | pace_cuts | urgency_cuts | pace_weights | urgency_weights) == 21


def test_the_specs_match_the_plans_table_in_vocabulary_order() -> None:
    """Defaults, kinds *and order*: one comparison with the independently written table (§6.1)."""
    actual = tuple((name, spec.default, spec.kind) for name, spec in SPECS.items())
    assert actual == EXPECTED_SPECS
    assert tuple(spec.name for spec in SPECS.values()) == tuple(
        name for name, _, _ in EXPECTED_SPECS
    )


def test_every_spec_names_itself() -> None:
    """A spec's duplicate ``name`` field cannot drift from the key it is filed under (clause 1)."""
    for key, spec in SPECS.items():
        assert isinstance(spec, ThresholdSpec)
        assert spec.name == key


@pytest.mark.parametrize("name", get_args(RuleThresholdName))
def test_every_default_validates(name: RuleThresholdName) -> None:
    """No default violates its own kind — the test that catches a default/kind mismatch (§6.1)."""
    spec = SPECS[name]
    assert validate_threshold(name, spec.default) == spec.default


def test_the_threshold_vocabulary_is_separate_from_the_statistics_keys() -> None:
    """Plan D1: no pace threshold joins ``Key``, which stays at eighteen for phase 7 to explain."""
    assert len(set(get_args(Key))) == 18
    assert set(get_args(RuleThresholdName)).isdisjoint(get_args(Key))


def test_the_weight_total_is_eight() -> None:
    """Plan §2.2's decisive number: a power of two, so every reachable score is a dyadic ``k/8``."""
    assert WEIGHT_TOTAL == 8
    pace = math.fsum(
        spec.default for name, spec in SPECS.items() if name.startswith("pace_weight_")
    )
    urgency = math.fsum(
        spec.default for name, spec in SPECS.items() if name.startswith("urgency_weight_")
    )
    assert pace == WEIGHT_TOTAL
    assert urgency == WEIGHT_TOTAL


# --- clause 3: one refusal per kind ---------------------------------------------------


@pytest.mark.parametrize("name", ["pace_drawdown", "pace_recovery", "urgency_trend_stretch"])
@pytest.mark.parametrize("bad", [0.0, 1.0, -0.1, 2.0])
def test_a_fraction_that_is_not_strictly_inside_zero_and_one_is_refused(
    name: RuleThresholdName, bad: float
) -> None:
    """``0`` disables the input and ``1`` makes a drawdown or a band unreachable: both are typos."""
    with pytest.raises(ValueError, match="strictly between 0 and 1"):
        validate_threshold(name, bad)


@pytest.mark.parametrize(
    "name",
    [
        "pace_cut_1",
        "pace_cut_2",
        "pace_cut_3",
        "pace_cut_4",
        "urgency_cut_1",
        "urgency_cut_2",
        "urgency_cut_3",
    ],
)
@pytest.mark.parametrize("bad", [0.0, 1.0, -0.5, 1.5])
def test_every_band_cut_is_refused_outside_the_open_unit_interval(
    name: RuleThresholdName, bad: float
) -> None:
    """A cut of ``0`` or ``1`` leaves a band empty; the seven cuts share the fraction rule."""
    with pytest.raises(ValueError, match="strictly between 0 and 1"):
        validate_threshold(name, bad)


def test_the_volatility_ratio_admits_exactly_one_and_anything_above_it() -> None:
    """Clause 3's deviation from §6.1: a ratio of ``1.0`` is "at its own normal volatility"."""
    assert validate_threshold(RATIO_NAME, 1.0) == 1.0
    assert validate_threshold(RATIO_NAME, 1.2) == 1.2
    assert validate_threshold(RATIO_NAME, 0.5) == 0.5
    with pytest.raises(ValueError, match="strictly positive"):
        validate_threshold(RATIO_NAME, 0.0)
    with pytest.raises(ValueError, match="strictly positive"):
        validate_threshold(RATIO_NAME, -1.0)


@pytest.mark.parametrize("value", [0.0, -0.0, -0.15, 0.15, 2.5])
def test_a_slope_is_signed_so_any_finite_value_is_accepted(value: float) -> None:
    """A slope's unit is a growth rate: its sign is the signal, so only finiteness bounds it."""
    assert validate_threshold(SIGNED_NAME, value) == value
    assert validate_threshold("urgency_slope", value) == value


@pytest.mark.parametrize("value", [0.0, 0.1, 0.5, 2.0])
def test_the_crash_threshold_admits_zero_and_any_positive_value(value: float) -> None:
    """``0.0`` means "use the view"; a value above ``1.0`` is legal but unreachable (§6.1)."""
    assert validate_threshold(CRASH_NAME, value) == value


def test_a_negative_crash_threshold_is_refused() -> None:
    """A negative flat crash threshold asks for "a rise of 10 %", which is not a crash."""
    with pytest.raises(ValueError, match="zero or positive"):
        validate_threshold(CRASH_NAME, -0.1)


@pytest.mark.parametrize("bad", [0.0, -1.0, 1.5, 2.5, 3.25])
def test_a_weight_that_is_not_a_positive_whole_number_is_refused(bad: float) -> None:
    """Plan D5: whole weights over a total of eight are what make every score a dyadic ``k/8``."""
    with pytest.raises(ValueError, match="whole number"):
        validate_threshold(WEIGHT_NAME, bad)


@pytest.mark.parametrize("value", [1, 2, 4, 7, 8])
def test_a_weight_that_is_a_whole_number_is_accepted_and_returned_as_a_float(value: int) -> None:
    """An integer weight and a stored ``REAL`` of the same value are one resolved value."""
    result = validate_threshold(WEIGHT_NAME, value)
    assert result == value
    assert isinstance(result, float)


@pytest.mark.parametrize("name", get_args(RuleThresholdName))
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_no_threshold_accepts_a_non_finite_value(name: RuleThresholdName, bad: float) -> None:
    """Every kind is finite-checked first, so a ``NaN`` cannot become an unreadable comparison."""
    with pytest.raises(ValueError, match="finite"):
        validate_threshold(name, bad)


@pytest.mark.parametrize("name", get_args(RuleThresholdName))
@pytest.mark.parametrize("flag", [True, False])
def test_no_threshold_accepts_a_bool(name: RuleThresholdName, flag: bool) -> None:
    """A JSON ``true`` must not become weight ``1``; ``bool`` is refused before any kind rule."""
    with pytest.raises(ValueError, match="bool"):
        validate_threshold(name, flag)


@pytest.mark.parametrize("name", ["pace_drawcall", "pace_cut_5", "weight_drawdown", ""])
def test_an_unknown_name_is_refused_with_the_vocabulary_in_the_message(name: str) -> None:
    """A silent default would hide exactly the typo a CLI user makes (clause 7)."""
    with pytest.raises(ValueError, match="unknown rule threshold") as caught:
        validate_threshold(name, 0.5)
    assert repr(name) in str(caught.value)
    assert "pace_drawdown" in str(caught.value)
    assert "urgency_weight_crash" in str(caught.value)


# --- clause 4: precedence and provenance -----------------------------------------------


def test_the_defaults_alone_resolve_to_one_value_per_name() -> None:
    """The three-step resolution with no overrides is the plan's §6.1 table, sourced ``default``."""
    resolved = resolve_thresholds()

    assert tuple(resolved.values) == get_args(RuleThresholdName)
    assert tuple(resolved.sources) == get_args(RuleThresholdName)
    assert len(resolved.values) == 21
    assert set(resolved.sources.values()) == {"default"}
    assert dict(resolved.values) == {name: default for name, default, _ in EXPECTED_SPECS}


def test_a_global_override_beats_the_default() -> None:
    """One global row changes one value and says so."""
    resolved = resolve_thresholds({"pace_drawdown": 0.2})

    assert resolved.values["pace_drawdown"] == 0.2
    assert resolved.sources["pace_drawdown"] == "global"
    assert resolved.sources["pace_slope"] == "default"


def test_a_market_override_beats_a_global_override() -> None:
    """Default → global → market, with the market row winning for its own series only."""
    resolved = resolve_thresholds({"pace_drawdown": 0.2}, {"pace_drawdown": 0.3}, series_id="sp500")

    assert resolved.values["pace_drawdown"] == 0.3
    assert resolved.sources["pace_drawdown"] == "market"
    assert resolved.sources["pace_recovery"] == "default"


def test_a_global_override_equal_to_the_default_still_says_global() -> None:
    """``sources`` records provenance, not comparison (clause 4): the edit is visible, not lost."""
    default = SPECS["pace_drawdown"].default
    resolved = resolve_thresholds({"pace_drawdown": default})

    assert resolved.values["pace_drawdown"] == default
    assert resolved.sources["pace_drawdown"] == "global"


def test_market_overrides_without_a_series_are_refused() -> None:
    """A market scope with no market is a contradictory call, not an implicit global edit."""
    with pytest.raises(ValueError, match="series_id"):
        resolve_thresholds(market_overrides={"pace_drawdown": 0.2})


def test_an_empty_market_mapping_without_a_series_is_the_ordinary_global_read() -> None:
    """M2 returns ``{}`` for a series with no rows, so an empty scope must not trip the guard."""
    resolved = resolve_thresholds({}, {}, series_id=None)

    assert set(resolved.sources.values()) == {"default"}


@pytest.mark.parametrize("name", ["pace_drawcall", "pace_cut_5"])
def test_an_unknown_name_in_a_global_mapping_is_refused_not_ignored(name: str) -> None:
    """An ignored typo in a stored row is the D8 failure: the read would look edited and not be."""
    with pytest.raises(ValueError, match="global override") as caught:
        resolve_thresholds({name: 0.2})
    assert repr(name) in str(caught.value)


@pytest.mark.parametrize("name", ["urgency_cut_4", "urgency_weight_stretchy"])
def test_an_unknown_name_in_a_market_mapping_is_refused_naming_the_market(name: str) -> None:
    """The refusal names the scope, so a bad stored row is traceable to the row."""
    with pytest.raises(ValueError, match="market override") as caught:
        resolve_thresholds(market_overrides={name: 0.2}, series_id="sp500")
    assert repr(name) in str(caught.value)
    assert "'sp500'" in str(caught.value)


def test_an_invalid_global_value_names_the_global_scope() -> None:
    """Validation happens on the stored value too, not only on an argument (plan D4)."""
    with pytest.raises(ValueError, match="global override") as caught:
        resolve_thresholds({"pace_drawdown": 1.5})
    assert "strictly between 0 and 1" in str(caught.value)


def test_an_invalid_market_value_names_the_market_scope() -> None:
    """The same, for the per-series scope, with the series id in the message."""
    with pytest.raises(ValueError, match="market override") as caught:
        resolve_thresholds(market_overrides={"pace_drawdown": 0.0}, series_id="sp500")
    assert "strictly between 0 and 1" in str(caught.value)


def test_a_bool_in_either_scope_is_refused() -> None:
    """``--set pace_weight_drawdown=true`` is refused rather than becoming weight ``1``."""
    with pytest.raises(ValueError, match="bool"):
        resolve_thresholds({"pace_weight_drawdown": True})
    with pytest.raises(ValueError, match="bool"):
        resolve_thresholds(market_overrides={"pace_drawdown": True}, series_id="sp500")


# --- clause 5: both weight families must total eight ----------------------------------


def test_the_default_weights_resolve_and_are_whole_numbers() -> None:
    """The shipped calibration totals eight in both families, so a score is always a dyadic."""
    resolved = resolve_thresholds()
    pace = [value for name, value in resolved.values.items() if name.startswith("pace_weight_")]
    urgency = [
        value for name, value in resolved.values.items() if name.startswith("urgency_weight_")
    ]

    assert pace == [2.0, 2.0, 2.0, 2.0]
    assert urgency == [2.0, 2.0, 4.0]
    assert all(value.is_integer() for value in pace + urgency)
    assert math.fsum(pace) == 8.0
    assert math.fsum(urgency) == 8.0


def test_a_reweighting_that_keeps_the_total_is_accepted() -> None:
    """Plan Q6's "a later change is a deliberate edit": a two-name swap totalling eight resolves."""
    resolved = resolve_thresholds(
        {"pace_weight_drawdown": 1.0, "pace_weight_slope": 3.0},
        {"urgency_weight_stretch": 1.0, "urgency_weight_slope": 3.0},
        series_id="sp500",
    )

    assert resolved.values["pace_weight_drawdown"] == 1.0
    assert resolved.values["pace_weight_slope"] == 3.0
    assert (
        math.fsum(
            value for name, value in resolved.values.items() if name.startswith("pace_weight_")
        )
        == WEIGHT_TOTAL
    )


@pytest.mark.parametrize("bad", [1.0, 3.0])
def test_a_global_set_whose_pace_weights_total_seven_or_nine_is_refused(bad: float) -> None:
    """A total other than eight would make the score a non-dyadic and the cuts approximate (R5)."""
    with pytest.raises(ValueError, match="total 8"):
        resolve_thresholds({"pace_weight_drawdown": bad})


@pytest.mark.parametrize("bad", [1.0, 3.0])
def test_a_global_set_whose_urgency_weights_total_seven_or_nine_is_refused(bad: float) -> None:
    """The urgency family is enforced on its own total, not on a combined one."""
    with pytest.raises(ValueError, match="total 8"):
        resolve_thresholds({"urgency_weight_stretch": bad})


def test_one_legal_market_weight_edit_that_breaks_the_total_is_refused() -> None:
    """A single ``3`` is a legal weight and still refused: the total is a resolution-level rule."""
    with pytest.raises(ValueError, match="total 8"):
        resolve_thresholds(market_overrides={"pace_weight_slope": 3.0}, series_id="sp500")


def test_the_weight_refusal_says_a_reweighting_is_a_two_name_edit() -> None:
    """The recovery from the refusal has to be discoverable, so the message names the cost."""
    with pytest.raises(ValueError, match="two-name edit"):
        resolve_thresholds({"pace_weight_drawdown": 1.0})


# --- clause 6: both cut families must strictly increase --------------------------------


@pytest.mark.parametrize(
    ("scope_name", "overrides"),
    [
        ("global", {"pace_cut_2": 0.125}),
        ("global", {"pace_cut_2": 0.10}),
        ("global", {"pace_cut_4": 0.625}),
    ],
)
def test_a_non_increasing_pace_cut_family_is_refused(
    scope_name: str, overrides: dict[str, float]
) -> None:
    """An equal pair empties a band and a decrease reorders the scale (plan D8, R6)."""
    assert scope_name == "global"
    with pytest.raises(ValueError, match="strictly increasing"):
        resolve_thresholds(overrides)


@pytest.mark.parametrize(
    "overrides",
    [{"urgency_cut_2": 0.25}, {"urgency_cut_3": 0.4}, {"urgency_cut_1": 0.9}],
)
def test_a_non_increasing_urgency_cut_family_is_refused(overrides: dict[str, float]) -> None:
    """Both families are covered, because a check written for one would pass the other's cases."""
    with pytest.raises(ValueError, match="strictly increasing"):
        resolve_thresholds(overrides)


def test_the_cut_refusal_names_the_two_adjacent_cuts_and_their_values() -> None:
    """The caller has one number to fix, so the message names that number's neighbour too."""
    with pytest.raises(ValueError, match="strictly increasing") as caught:
        resolve_thresholds({"pace_cut_2": 0.125})
    assert "pace_cut_1" in str(caught.value)
    assert "pace_cut_2" in str(caught.value)


def test_a_market_cut_above_a_global_neighbour_is_refused() -> None:
    """A legal global edit and a legal market edit can still compose into a broken scale."""
    with pytest.raises(ValueError, match="strictly increasing"):
        resolve_thresholds({"pace_cut_3": 0.7}, {"pace_cut_4": 0.65}, series_id="sp500")


def test_one_legal_market_cut_breaks_the_order_of_a_global_set() -> None:
    """The sharpest case: one market override, a valid fraction, legal against the defaults alone.

    Against the defaults ``pace_cut_3 = 0.75`` sits below ``pace_cut_4 = 0.875``; against a global
    set that lowered ``pace_cut_4`` to ``0.7`` it no longer does. A per-name validator cannot see
    that, which is why the rule is enforced on the resolved set (clause 6).
    """
    global_overrides = {"pace_cut_4": 0.7}
    market_overrides = {"pace_cut_3": 0.75}

    on_its_own = resolve_thresholds(market_overrides=market_overrides, series_id="sp500")
    assert on_its_own.values["pace_cut_3"] == 0.75
    assert on_its_own.sources["pace_cut_4"] == "default"

    with pytest.raises(ValueError, match="strictly increasing"):
        resolve_thresholds(global_overrides, market_overrides, series_id="sp500")


def test_a_legal_market_widening_of_the_scale_resolves() -> None:
    """The same two edits in the safe direction are accepted: the rule is order, not change."""
    resolved = resolve_thresholds({"pace_cut_4": 0.95}, {"pace_cut_3": 0.7}, series_id="sp500")

    assert resolved.values["pace_cut_3"] == 0.7
    assert resolved.values["pace_cut_4"] == 0.95


# --- plan D6 and §2.2: a score lands exactly on a cut ----------------------------------


def test_a_reweighting_lands_a_score_exactly_on_a_cut() -> None:
    """``3/8`` is bit-for-bit ``pace_cut_2``'s default, so the ``>=`` boundary is a value (D6, R5).

    The arithmetic belongs to M3; what this pins is that the *cut* is exactly representable against
    a weight the resolver accepts, so the boundary test M3 writes can compare the score to the cut
    rather than straddle it. ``0.375 == 3 / 8`` exactly in binary, and ``0.25``/``0.75`` likewise,
    so the closed-lower reading ``score >= cut`` is stated once and never inferred from a float.
    """
    resolved = resolve_thresholds(
        {"pace_weight_drawdown": 1.0, "pace_weight_slope": 3.0},
        {"urgency_weight_stretch": 3.0, "urgency_weight_slope": 1.0},
        series_id="sp500",
    )

    pace_score_at_cut = resolved.values["pace_weight_slope"] / WEIGHT_TOTAL
    urgency_score_at_cut = resolved.values["urgency_weight_crash"] / WEIGHT_TOTAL

    assert pace_score_at_cut == resolved.values["pace_cut_2"] == 0.375
    assert urgency_score_at_cut == resolved.values["urgency_cut_2"] == 0.5
    # The exactness claim itself, written as the division rather than as a decimal literal.
    assert 3 / 8 == 0.375
    assert 4 / 8 == 0.5


# --- clause 9: isolation, immutability and hashability --------------------------------


def test_mutating_the_callers_mapping_cannot_change_a_resolved_set() -> None:
    """Both mappings are snapshotted, so a later edit of the caller's dict changes nothing."""
    overrides: dict[str, float] = {"pace_drawdown": 0.2}
    resolved = resolve_thresholds(overrides)

    overrides["pace_drawdown"] = 0.05
    overrides["pace_cut_1"] = 0.4

    assert resolved.values["pace_drawdown"] == 0.2
    assert resolved.sources["pace_drawdown"] == "global"
    assert resolved.values["pace_cut_1"] == 0.125


def test_a_resolved_set_is_frozen_and_its_mappings_are_read_only() -> None:
    """A record of a decision that can be edited in place is a disagreement waiting to happen."""
    resolved = resolve_thresholds()

    with pytest.raises(dataclasses.FrozenInstanceError):
        resolved.values = {}  # type: ignore[misc]
    with pytest.raises(TypeError):
        resolved.values["pace_drawdown"] = 0.5  # type: ignore[index]
    with pytest.raises(TypeError):
        resolved.sources["pace_drawdown"] = "market"  # type: ignore[index]


def test_two_equal_resolutions_are_equal_and_hash_alike() -> None:
    """Plan R7: the payload's thresholds can be a cache key, so equal sets must hash equally."""
    first = resolve_thresholds({"pace_drawdown": 0.2})
    second = resolve_thresholds({"pace_drawdown": 0.2})
    other = resolve_thresholds({"pace_drawdown": 0.3})

    assert first == second
    assert isinstance(hash(first), int)
    assert hash(first) == hash(second)
    assert first != other
    assert isinstance(first, ResolvedThresholds)
