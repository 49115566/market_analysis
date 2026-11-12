"""The rule-threshold vocabulary: one name, one default and one refusal per tunable number.

Every threshold the pace rules read has a member in :data:`RuleThresholdName`, exactly one
:class:`ThresholdSpec` carrying its default and the kind of number it may be, and exactly one
refusal in :func:`validate_threshold`. A tuning edit is therefore a *value* rather than a code
change, an invalid value is refused **before** it can reach the table (plan D4: validate-then-
persist), and a reader can ask what a rule was told without reading an expression.

Nine decisions are written down because the code cannot explain them on its own, and each has a
test in ``tests/test_analysis_rules.py``:

1. **The vocabulary is closed and complete by construction.** ``RuleThresholdName`` has exactly 21
   members and :data:`SPECS` has exactly one entry per member, asserted by ``get_args`` rather than
   assumed — the same discipline :data:`app.analysis.settings.Key` gets (plan D1/R2). A name without
   a spec would be a threshold nothing can resolve; a spec without a name would be a value no rule
   can read. Both are impossible here, and the completeness test is what keeps it that way once
   phase 5 adds a settings screen in front of this.
2. **Three families, seven members each.** The seven *inputs* (four for buy pace, three for sell
   urgency), the seven *band cuts* (four that divide five pace levels, three that divide four
   urgency levels) and the seven *weights*. The families are not decoration: the cuts must increase
   and the weights must total eight, and both rules are stated per family (clauses 5 and 6).
   Insertion order is load-bearing — ``resolve_thresholds`` iterates in vocabulary order because
   M8 prints the table in it and a reordered report is a report nobody can diff — so the mapping is
   built from :data:`SPECS` and never sorted.
3. **A threshold's *kind* is a property of its bound, not of its shape, and that is five kinds
   rather than the three the plan sketched.** The plan's §6.1 table calls ``pace_volatility_ratio``
   a ``"fraction"`` with a default of ``1.0`` while §8.1 says a fraction of ``0.0`` or ``1.0`` is
   refused, and both cannot hold: a ratio of exactly ``1.0`` ("at this series' own normal
   volatility") is the natural setting and must be legal, whereas a drawdown or a cut of ``1.0``
   makes a rule unreachable and is a typo. So a kind per bound: ``fraction`` is ``0 < v < 1``
   (``pace_drawdown``, ``pace_recovery``, ``urgency_trend_stretch`` and all seven cuts); ``ratio``
   is ``v > 0`` with no upper bound (``pace_volatility_ratio`` — "within 20 % of normal" is a
   legitimate ``1.2``); ``signed`` is any finite value (the two slopes, whose unit is a growth rate
   and whose sign is the whole signal); ``crash`` is ``v >= 0`` (``urgency_crash``, where ``0.0``
   means "use the view's own crash definition" and a positive value overrides the flat threshold —
   and where a value above ``1.0`` stays legal-because-unreachable, the lesson
   :mod:`app.analysis.episodes` records for its volatility-scaled thresholds); and ``weight`` is a
   positive **whole** number. This is a visible deviation from §6.1's three-member ``kind``
   literal, which is why it is clause 3 rather than a comment: the alternative was a per-name
   exception table, which is the vocabulary-by-anecdote this module exists to replace.
4. **Precedence is default → global → market, and ``sources`` records provenance, not comparison.**
   A global override *equal to the default* still reports ``"global"``, because the question
   ``sources`` answers is "who set this?" and not "does this differ?" — a report that said
   ``default`` there would tell a reader their edit had been ignored. Applying a scope overwrites
   the value *and* the source together, so the two can never disagree.
5. **Each family's weights must total** :data:`WEIGHT_TOTAL` **on the resolved set**, and that is a
   resolution rule rather than a per-name one (plan D5, §2.2 *decisive*). The score is
   ``(Σ wᵢ·firedᵢ)/8``, so whole weights over a total of eight are what make every reachable score a
   dyadic ``k/8`` and every default cut exactly representable — which is what makes "the boundary
   case is a value, not a straddle" (plan R5) true after an *edit* and not merely for the defaults.
   The cost is that a re-weighting is at least a two-name edit; the refusal says so, and M8's
   ``--set`` has to accept a pair. The alternative — normalising by whatever the weights happen to
   total — would weaken the exactness claim to "exact for the shipped defaults", which is exactly
   the float lottery §2.2 exists to remove.
6. **The resolved band cuts must strictly increase, per family, or the read is refused** (plan D8).
   ``pace_cut_3`` above ``pace_cut_4`` makes a level unreachable and silently reorders the scale;
   an equal pair makes one band empty. Both are refused by naming the two adjacent names and their
   values, because the edit that caused it is a single number in a table the caller can still fix —
   a refused read is recoverable, a reordered scale reported as an answer is not.
7. **An unknown name is refused, never defaulted, and the refusal names the vocabulary.** A silent
   default is precisely what hides the typo a CLI user makes (``--set pace_drawcall=0.2``), and it
   would also make a stored row written by a future name unreadable in a way that looks like a
   missing edit. ``validate_threshold`` is the single place this happens, and the message lists all
   21 names, so a mistyped argument is answered with the correct spelling rather than a traceback.
8. **Nothing here imports a numeric library, a file, a database or a clock.** The module is
   ``math``, ``dataclasses``, ``typing`` and two ``collections.abc``/``types`` names, so plan §7's
   purity walk over it passes trivially; a threshold is arithmetic, and reading one is somebody
   else's I/O. This is also what lets the whole vocabulary be exercised by unit tests with no
   fixture (plan D3).
9. **A resolved set is immutable, isolated from the caller and hashable by content.**
   ``ResolvedThresholds`` is frozen and wraps both mappings in :class:`types.MappingProxyType`, so a
   caller's dict mutated after the call cannot alter a resolved value and a resolved set cannot be
   edited in place. It hashes by its sorted items, which answers plan R7's question *before* phase 5
   asks it: the payload's ``thresholds`` field can be a cache key directly, rather than a value a
   phase-5 test discovers is unhashable. (``tuple(sorted(values.items()))`` remains the derivation
   if the type ever has to change shape.)

What this module deliberately does *not* do: read or write the ``rule_threshold`` table, decide
which rows are in scope, or reset anything to default (M2 and the CLI own persistence, and plan D4
keeps ``store.py`` from importing this vocabulary at all); compute a score, a band or an input's
current value (M3/M4 own the arithmetic, and ``resolve_thresholds`` hands them values); resolve the
per-asset-class *crash* defaults, which stay where phase 3 put them (plan D15 — ``episodes.py``
owns ``DEFAULT_CRASH_THRESHOLDS`` and this module tunes the rule thresholds only); and render,
explain or persist any of it (M8 and phase 7 own the report).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from types import MappingProxyType
from typing import Literal, TypeGuard, get_args

# Which scope a stored override belongs to: one market, or every market. ``market`` beats
# ``global``, which beats the default (clause 4). Named here rather than duplicated in ``store.py``,
# which plan §9/R15 forbids from importing this module at all: M2 reads and writes plain strings and
# the CLI passes a validated float.
ThresholdScope = Literal["market", "global"]

# Where a resolved value came from. ``default`` is the module's own spec, and the other two name the
# scope whose row won — provenance, never a comparison against the default (clause 4).
ThresholdSource = Literal["default", "global", "market"]

# The kinds of number a threshold may be (clause 3). One member per *bound*, not per shape:
# ``fraction`` excludes both ends, ``ratio`` excludes zero only, ``signed`` bounds nothing,
# ``crash`` admits zero, and ``weight`` is a positive whole number.
ThresholdKind = Literal["fraction", "ratio", "signed", "crash", "weight"]

# The closed vocabulary (plan D1: pace and backtest thresholds do not join ``settings.Key``, whose
# eighteen members are the statistics block's and are partitioned between two functions). Order is
# load-bearing and is the plan's §6.1 order: inputs, then band cuts, then weights. Grow this literal
# and :data:`SPECS` together — never one without the other — and the completeness test says so.
RuleThresholdName = Literal[
    # the four buy-pace inputs
    "pace_drawdown",
    "pace_slope",
    "pace_volatility_ratio",
    "pace_recovery",
    # the three sell-urgency inputs
    "urgency_trend_stretch",
    "urgency_slope",
    "urgency_crash",
    # the band cuts: four divide five pace levels, three divide four urgency levels
    "pace_cut_1",
    "pace_cut_2",
    "pace_cut_3",
    "pace_cut_4",
    "urgency_cut_1",
    "urgency_cut_2",
    "urgency_cut_3",
    # the weights, so a re-weighting is a threshold edit rather than a code change
    "pace_weight_drawdown",
    "pace_weight_slope",
    "pace_weight_volatility_ratio",
    "pace_weight_recovery",
    "urgency_weight_stretch",
    "urgency_weight_slope",
    "urgency_weight_crash",
]

# The vocabulary in declaration order, from the literal itself so there is no second list to keep
# in step with it. ``get_args`` is what the completeness test compares :data:`SPECS` against.
_NAMES: tuple[RuleThresholdName, ...] = get_args(RuleThresholdName)

# The three families (clause 2), each seven members. Written out literally rather than derived by
# prefix: a rename or a reordering then fails a test instead of silently changing a rule's scope.
_PACE_CUTS: tuple[RuleThresholdName, ...] = (
    "pace_cut_1",
    "pace_cut_2",
    "pace_cut_3",
    "pace_cut_4",
)
_URGENCY_CUTS: tuple[RuleThresholdName, ...] = ("urgency_cut_1", "urgency_cut_2", "urgency_cut_3")
_PACE_WEIGHTS: tuple[RuleThresholdName, ...] = (
    "pace_weight_drawdown",
    "pace_weight_slope",
    "pace_weight_volatility_ratio",
    "pace_weight_recovery",
)
_URGENCY_WEIGHTS: tuple[RuleThresholdName, ...] = (
    "urgency_weight_stretch",
    "urgency_weight_slope",
    "urgency_weight_crash",
)

# What each family's weights must total (plan D5, §2.2). A power of two so the score is a dyadic
# ``k/8``, which is what makes the band cuts exactly representable and the boundary test a value
# rather than a straddle (clause 5). M3 divides by this total; the resolution below enforces it.
WEIGHT_TOTAL = 8


@dataclass(frozen=True)
class ThresholdSpec:
    """One threshold's name, its default and the kind of number it may be (clauses 1 and 3).

    ``name`` duplicates the :data:`SPECS` key on purpose: it lets a caller that has been handed a
    spec speak about which threshold it describes without also being handed the key, and a test
    asserts the two agree so the duplication cannot drift.
    """

    name: RuleThresholdName
    default: float
    kind: ThresholdKind


# Every member of ``RuleThresholdName``, once, in vocabulary order, with the default and the
# rationale plan §6.1 gives. The keys are spelled out rather than built with an f-string: mypy
# ``--strict`` refuses a plain ``str`` where the ``Literal`` is wanted, so a generated key would
# need a ``cast`` (the same lesson ``metrics.CAGR_KEYS``' comment records).
SPECS: dict[RuleThresholdName, ThresholdSpec] = {
    # --- the four buy-pace inputs ---------------------------------------------------------
    # A fall of at least 10 % from the running peak is a real opportunity rather than noise; 0.10 is
    # the bond class' own crash default, so the pace rule and the crash rule agree on "a dip".
    "pace_drawdown": ThresholdSpec("pace_drawdown", 0.10, "fraction"),
    # "Flattened or turned up" is exactly a non-negative recent slope, so the threshold that makes
    # that comparison is zero. Signed: a negative threshold would ask for "still clearly falling".
    "pace_slope": ThresholdSpec("pace_slope", 0.0, "signed"),
    # At or below the series' own normal volatility: 1.0 is "as calm as usual", and a ratio above it
    # ("within 20 % of normal") is a legitimate tuning, which is why this kind excludes only zero.
    "pace_volatility_ratio": ThresholdSpec("pace_volatility_ratio", 1.0, "ratio"),
    # Within 10 % of the all-time high is late in a recovery: most of the fall has been undone.
    "pace_recovery": ThresholdSpec("pace_recovery", 0.90, "fraction"),
    # --- the three sell-urgency inputs ----------------------------------------------------
    # 25 % above the log-linear trend is "stretched": far enough out that a reversion is the
    # ordinary outcome, near enough that a trending market reaches it.
    "urgency_trend_stretch": ThresholdSpec("urgency_trend_stretch", 0.25, "fraction"),
    # Fires when the recent slope is at or below zero — "no longer rising" — so the threshold is
    # zero again, and the comparison's direction is M4's to state.
    "urgency_slope": ThresholdSpec("urgency_slope", 0.0, "signed"),
    # 0.0 means "use the view's crash definition" (so the rule follows the crash setting the chart
    # is drawn with); a positive value is a flat threshold of its own. Above 1.0 is legal and simply
    # unreachable, exactly as episodes.py allows for its volatility-scaled thresholds.
    "urgency_crash": ThresholdSpec("urgency_crash", 0.0, "crash"),
    # --- the seven band cuts --------------------------------------------------------------
    # Midpoints between the five reachable pace scores 0, .25, .5, .75, 1.0, so a small re-weighting
    # does not flip a band (§2.2). All four are exact in binary: 1/8, 3/8, 5/8, 7/8.
    "pace_cut_1": ThresholdSpec("pace_cut_1", 0.125, "fraction"),
    "pace_cut_2": ThresholdSpec("pace_cut_2", 0.375, "fraction"),
    "pace_cut_3": ThresholdSpec("pace_cut_3", 0.625, "fraction"),
    "pace_cut_4": ThresholdSpec("pace_cut_4", 0.875, "fraction"),
    # The reachable urgency scores are 0, .25, .5, .75, 1.0, so cuts at 2/8, 4/8, 6/8 give hold /
    # trim slowly / trim faster / sell all, with the top band covering .75 and 1.0.
    "urgency_cut_1": ThresholdSpec("urgency_cut_1", 0.25, "fraction"),
    "urgency_cut_2": ThresholdSpec("urgency_cut_2", 0.5, "fraction"),
    "urgency_cut_3": ThresholdSpec("urgency_cut_3", 0.75, "fraction"),
    # --- the seven weights ----------------------------------------------------------------
    # Equal weight for four comparable buy signals; they must total 8 (clause 5), so two of these
    # cannot be edited without a third.
    "pace_weight_drawdown": ThresholdSpec("pace_weight_drawdown", 2.0, "weight"),
    "pace_weight_slope": ThresholdSpec("pace_weight_slope", 2.0, "weight"),
    "pace_weight_volatility_ratio": ThresholdSpec("pace_weight_volatility_ratio", 2.0, "weight"),
    "pace_weight_recovery": ThresholdSpec("pace_weight_recovery", 2.0, "weight"),
    # A crash weighs as much as the other two together, which is what "everything when a crash is
    # underway" means in one arithmetic; total 8 again.
    "urgency_weight_stretch": ThresholdSpec("urgency_weight_stretch", 2.0, "weight"),
    "urgency_weight_slope": ThresholdSpec("urgency_weight_slope", 2.0, "weight"),
    "urgency_weight_crash": ThresholdSpec("urgency_weight_crash", 4.0, "weight"),
}


@dataclass(frozen=True)
class ResolvedThresholds:
    """All 21 resolved values and where each one came from (clauses 4 and 9).

    ``values`` iterates in vocabulary order and ``sources`` names the scope whose row produced each
    value, so a caller can print "0.2 (global)" without comparing anything to a default. Both are
    read-only mappings: a resolved set is a *record of a decision*, and a decision that can be
    edited in place is the kind of quiet disagreement between a chart and its explanation that
    phase 3's D8 exists to prevent.

    Frozen, content-hashable and free of pandas objects, so plan R7's "the payload carries the
    thresholds the read used" can be a cache key rather than a promise.
    """

    values: Mapping[RuleThresholdName, float]
    sources: Mapping[RuleThresholdName, ThresholdSource]

    def __hash__(self) -> int:
        """Hash by content, in name order, so two equal resolutions hash alike (clause 9)."""
        return hash((tuple(sorted(self.values.items())), tuple(sorted(self.sources.items()))))


def validate_threshold(name: str, value: float) -> float:
    """Return ``value`` as a ``float``, or refuse it naming ``name`` and the reason (clauses 3, 7).

    The one refusal in the phase's threshold story, and the gate plan D4 puts *before* persistence:
    the CLI validates a parsed candidate here and only then writes it, so a row in
    ``rule_threshold`` is a value this function has already accepted. ``name`` is a plain ``str``
    because every caller that matters — ``--set NAME=VALUE``, and a row read back from the table —
    holds a string that may be a typo; an unknown name is refused with the vocabulary in the
    message rather than defaulted (clause 7).

    A ``bool`` is refused explicitly even though Python treats it as an ``int``: ``True`` as a
    weight would otherwise become the weight ``1``, which is a JSON ``true`` silently re-weighting a
    rule. Every check after that is per-kind (clause 3), and the value is returned as a ``float`` so
    a whole-number weight of ``2`` and a stored ``2.0`` are the same resolved value.

    Raises
    ------
    ValueError
        ``name`` is not a member of :data:`RuleThresholdName`; ``value`` is a ``bool``, is not
        finite, or violates its kind's bound (strictly between 0 and 1, strictly positive, zero or
        positive, or a positive whole number).

    """
    spec = SPECS[name] if _known(name) else None
    if spec is None:
        raise ValueError(_unknown_name(name))
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, not a bool")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    kind = spec.kind
    if kind == "fraction" and not 0.0 < value < 1.0:
        raise ValueError(f"{name} must be strictly between 0 and 1, got {value!r}")
    if kind == "ratio" and value <= 0.0:
        raise ValueError(f"{name} must be strictly positive, got {value!r}")
    if kind == "crash" and value < 0.0:
        raise ValueError(f"{name} must be zero or positive, got {value!r}")
    if kind == "weight" and (value <= 0.0 or value != int(value)):
        raise ValueError(f"{name} must be a positive whole number, got {value!r}")
    return float(value)


def resolve_thresholds(
    global_overrides: Mapping[str, float] | None = None,
    market_overrides: Mapping[str, float] | None = None,
    *,
    series_id: str | None = None,
) -> ResolvedThresholds:
    """Resolve 21 thresholds from defaults, then the global rows, then this market's rows.

    Precedence is default → global → market (clause 4), each step validating the candidate with
    :func:`validate_threshold` and recording the scope that produced the value in
    ``sources``. The two mappings are snapshotted, so a caller that mutates its dict afterwards
    cannot change a resolved value (clause 9).

    Two rules are only meaningful once every scope has been applied, so they are enforced on the
    *resolved* set rather than per name: the four pace cuts and the three urgency cuts must each
    strictly increase (clause 6, plan D8), and the four pace weights and the three urgency weights
    must each total :data:`WEIGHT_TOTAL` (clause 5, plan D5). Both refusals name the names and
    values involved, because both are recoverable edits.

    ``market_overrides`` is what M2's ``read_rule_thresholds(conn, series_id)`` returns for one
    series, so a non-empty mapping without a ``series_id`` is a contradictory call and is refused
    rather than silently applied to every market — a scope nobody asked for is worse than an error.
    An empty mapping with no ``series_id`` is the ordinary global-only read.

    Raises
    ------
    ValueError
        An override names something outside the vocabulary, carries an invalid value (the message
        names the scope), arrives as market scope without a ``series_id``, breaks a weight total, or
        leaves a family's band cuts non-increasing.

    """
    values: dict[RuleThresholdName, float] = {name: spec.default for name, spec in SPECS.items()}
    sources: dict[RuleThresholdName, ThresholdSource] = dict.fromkeys(SPECS, "default")

    if market_overrides and series_id is None:
        raise ValueError(
            "market overrides need a series: pass series_id, or apply the edit globally"
        )
    if global_overrides:
        _overlay(values, sources, global_overrides, scope="global", where="global override")
    if market_overrides:
        _overlay(
            values,
            sources,
            market_overrides,
            scope="market",
            where=f"market override for {series_id!r}",
        )

    _require_increasing(_PACE_CUTS, values, "pace band cuts")
    _require_increasing(_URGENCY_CUTS, values, "urgency band cuts")
    _require_weight_total(_PACE_WEIGHTS, values, "pace weights")
    _require_weight_total(_URGENCY_WEIGHTS, values, "urgency weights")

    return ResolvedThresholds(values=MappingProxyType(values), sources=MappingProxyType(sources))


def _known(name: str) -> TypeGuard[RuleThresholdName]:
    """Return whether ``name`` is in the vocabulary, narrowing it for mypy (clause 7).

    A ``TypeGuard`` rather than a bare membership test because mypy cannot narrow a ``str`` to a
    ``Literal`` union from ``name in SPECS``, and the alternatives — a ``cast`` at every use, or a
    ``# type: ignore`` — are the escape hatches this module does not need.
    """
    return name in SPECS


def _unknown_name(name: str) -> str:
    """Return the refusal text for a name outside the vocabulary (clause 7)."""
    return f"unknown rule threshold {name!r}; the vocabulary holds {', '.join(_NAMES)}"


def _overlay(
    values: dict[RuleThresholdName, float],
    sources: dict[RuleThresholdName, ThresholdSource],
    overrides: Mapping[str, float],
    *,
    scope: ThresholdScope,
    where: str,
) -> None:
    """Apply one scope's overrides in place, validating each and recording its source (clause 4).

    ``where`` is the phrase the refusal starts with ("global override", "market override for
    'sp500'"), so a bad stored row says which scope it came from. The value and its source are
    written together, which is what keeps :attr:`ResolvedThresholds.sources` honest.
    """
    for raw_name, raw_value in overrides.items():
        if not _known(raw_name):
            raise ValueError(f"{where} refused: {_unknown_name(raw_name)}")
        try:
            value = validate_threshold(raw_name, raw_value)
        except ValueError as exc:
            raise ValueError(f"{where} refused: {exc}") from exc
        values[raw_name] = value
        sources[raw_name] = scope


def _require_increasing(
    names: Sequence[RuleThresholdName],
    values: Mapping[RuleThresholdName, float],
    label: str,
) -> None:
    """Refuse a family whose resolved cuts do not strictly increase (clause 6, plan D8).

    ``names`` is in band order, so the failure names the two *adjacent* cuts the caller has to look
    at rather than "the cuts are wrong".
    """
    for previous, current in pairwise(names):
        if values[current] <= values[previous]:
            raise ValueError(
                f"the resolved {label} must be strictly increasing, but "
                f"{previous}={values[previous]:g} is followed by {current}={values[current]:g}"
            )


def _require_weight_total(
    names: Sequence[RuleThresholdName],
    values: Mapping[RuleThresholdName, float],
    label: str,
) -> None:
    """Refuse a family whose resolved weights do not total :data:`WEIGHT_TOTAL` (clause 5).

    ``math.fsum`` rather than ``sum``: the weights are whole numbers by the time they reach here,
    and an exactly-rounded total means a total of eight cannot be refused for a rounding reason.
    """
    total = math.fsum(values[name] for name in names)
    if total != WEIGHT_TOTAL:
        raise ValueError(
            f"the resolved {label} must total {WEIGHT_TOTAL} "
            f"(a score is their weighted sum over {WEIGHT_TOTAL}); they total {total:g}. "
            "A re-weighting is therefore at least a two-name edit."
        )
