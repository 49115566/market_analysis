"""Tests for the registry loader, its validation and ``verify`` — all offline.

Two halves. The first drives :func:`load_registry` and :func:`seed_series`, building every
rejection case in ``tmp_path`` from a valid base so the committed file is only ever read, never
edited by a test. The second drives ``verify`` against fake adapters, which is why the command
takes its sources as a parameter: the network is a fact about the environment, and what this
milestone has to guarantee is the structure of the report, not the availability of Yahoo.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.db import SCHEMA_V1, connect, transaction
from app.ingest.cli import (
    EXIT_OK,
    EXIT_RUN_FAILED,
    FLAG_ALL_SOURCES_FAILED,
    FLAG_PRICE_ONLY,
    FLAG_SHORT_HISTORY,
    FLAG_TRUNCATED_SOURCE,
    FLAG_UNVERIFIED,
    FLAG_YIELD_SERIES,
    build_parser,
    format_summary,
    format_table,
    main,
    render_report,
    run_verify,
    verify_flags,
)
from app.ingest.registry import (
    ASSET_CLASSES,
    DEFAULT_REGISTRY_PATH,
    Registry,
    RegistryEntry,
    RegistryError,
    entry_problems,
    load_registry,
    seed_series,
)
from app.ingest.store import upsert_user_series
from app.sources import SOURCE_NAMES, build_sources
from app.sources.base import (
    Point,
    SeriesSpec,
    SourceEmpty,
    SourceSeries,
    SourceUnavailable,
)
from app.sources.fred import FredSource
from app.sources.http import HttpClient, build_client

# A fixed clock, so nothing in this file depends on when it runs.
NOW = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _base_entry(series_id: str = "test_market") -> dict[str, Any]:
    """Return one valid registry entry, mutated by the rejection tests below."""
    return {
        "id": series_id,
        "name": "Test Market",
        "asset_class": "equity",
        "measure": "price",
        "currency": "USD",
        "symbols": {"yahoo": "^TEST"},
        "basis_hint": "price",
        "priority": ["yahoo", "bundled"],
        "min_years": 15,
        "note": "a made-up market that exists only so validation has something valid to accept",
    }


def _base_document() -> dict[str, Any]:
    """Return a valid top-level registry document holding one valid entry."""
    return {"version": 1, "updated": "2026-11-11", "series": [_base_entry()]}


def _write(tmp_path: Path, document: object, name: str = "registry.yaml") -> Path:
    """Write ``document`` as YAML into ``tmp_path`` and return the path.

    ``yaml.safe_dump`` is used rather than hand-written text so a test can mutate a Python
    structure and still produce a syntactically valid file: the case under test must be the
    validation rule, never a YAML typo.
    """
    path = tmp_path / name
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def _load_errors(path: Path) -> tuple[str, ...]:
    """Load ``path`` expecting failure, and return the collected problems."""
    with pytest.raises(RegistryError) as excinfo:
        load_registry(path)
    return excinfo.value.problems


def _one_entry(tmp_path: Path, **mutations: object) -> tuple[str, ...]:
    """Build a one-entry registry with ``mutations`` applied to the entry, then load it."""
    document = _base_document()
    entry = document["series"][0]
    for key, value in mutations.items():
        if value is _DELETE:
            entry.pop(key, None)
        else:
            entry[key] = value
    return _load_errors(_write(tmp_path, document))


class _Delete:
    """Sentinel meaning "remove this key", which ``None`` cannot express."""

    def __repr__(self) -> str:
        """Render unmistakably in a parametrised test id."""
        return "DELETE"


_DELETE = _Delete()


class FakeSource:
    """A source that answers with a fixed series, or raises what it was told to raise."""

    def __init__(
        self,
        name: str,
        *,
        raises: BaseException | None = None,
        points: list[Point] | None = None,
        basis: str = "price",
        measure: str = "price",
        truncated: bool = False,
        note: str = "",
    ) -> None:
        """Store the canned answer; ``supports`` says no to symbols it was not given."""
        self.name = name
        self._raises = raises
        self._points = points if points is not None else _yearly_points(12)
        self._basis = basis
        self._measure = measure
        self._truncated = truncated
        self._note = note
        self.calls: list[str] = []

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim every series, which is what a real adapter with a symbol does."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Return the canned series, or raise the canned exception."""
        self.calls.append(spec.id)
        if self._raises is not None:
            raise self._raises
        return SourceSeries(
            points=list(self._points),
            source=self.name,
            currency=spec.currency,
            basis="total_return" if self._basis == "total_return" else "price",
            measure="yield" if self._measure == "yield" else "price",
            truncated=self._truncated,
            fetched_at=NOW,
            note=self._note,
        )


def _yearly_points(years: int) -> list[Point]:
    """Build ``years + 1`` annual bars, so the span is exactly ``years``."""
    start = dt.date(2000, 1, 3)
    points: list[Point] = []
    for index in range(years + 1):
        day = dt.date(start.year + index, 1, 3)
        value = Decimal(100 + index)
        points.append(Point(date=day, close=value, adj_close=value))
    return points


def _registry(*entries: RegistryEntry) -> Registry:
    """Wrap entries in a Registry, for the verify tests."""
    return Registry(entries=entries)


def _entry(series_id: str, *, measure: str = "price", min_years: int | None = 15) -> RegistryEntry:
    """Build one registry entry for the verify tests without touching YAML."""
    return RegistryEntry(
        spec=SeriesSpec(
            id=series_id,
            name=series_id.upper(),
            asset_class="rate" if measure == "yield" else "equity",
            measure="yield" if measure == "yield" else "price",
            currency="USD",
            symbols={"yahoo": f"^{series_id.upper()}"},
            basis_hint=None if measure == "yield" else "price",
        ),
        priority=("yahoo", "bundled"),
        min_years=min_years,
        note=f"a note about {series_id} that is longer than its name",
    )


# --------------------------------------------------------------------------------------
# the committed registry itself
# --------------------------------------------------------------------------------------


def test_the_committed_registry_loads() -> None:
    """The file that ships must be valid, or every later milestone inherits a broken tree."""
    registry = load_registry()

    assert len(registry) == 21
    assert len(registry.markets) == 20


def test_the_committed_registry_has_unique_ids() -> None:
    registry = load_registry()

    assert len(set(registry.ids)) == len(registry.ids)


def test_there_is_exactly_one_yield_series_and_it_is_the_ten_year() -> None:
    registry = load_registry()

    yields = [entry for entry in registry.entries if entry.measure == "yield"]
    assert [entry.id for entry in yields] == ["tnx"]
    assert yields[0].spec.symbols["yahoo"] == "^TNX"
    assert yields[0].basis_hint is None
    assert yields[0].is_context is True


def test_every_market_carries_a_symbol_a_priority_and_a_note() -> None:
    registry = load_registry()

    for entry in registry.markets:
        assert entry.spec.symbols, entry.id
        assert entry.priority, entry.id
        assert entry.note.strip(), entry.id
        assert len(entry.note) > len(entry.name), entry.id


def test_every_priority_list_ends_with_bundled_so_offline_mode_has_a_reader() -> None:
    registry = load_registry()

    for entry in registry.entries:
        assert entry.priority[-1] == "bundled", entry.id
        assert "yahoo" in entry.priority, entry.id


def test_no_stooq_symbols_are_claimed_because_they_cannot_be_verified() -> None:
    """A guessed Stooq symbol would fail safe today and read a wrong instrument later."""
    registry = load_registry()

    for entry in registry.entries:
        assert "stooq" not in entry.spec.symbols, entry.id
        assert "stooq" not in entry.priority, entry.id


def test_the_yield_series_has_no_fred_fallback_to_stop_the_x10_mismatch() -> None:
    """DGS10 quotes percent while ^TNX quotes tenths, so a fallback would change units."""
    tnx = load_registry().get("tnx")

    assert tnx is not None
    assert set(tnx.spec.symbols) == {"yahoo"}
    assert "fred" not in tnx.priority


def test_the_registry_ids_are_all_lowercase_snake_case() -> None:
    registry = load_registry()

    for entry in registry.ids:
        assert entry == entry.lower(), entry
        assert " " not in entry, entry
        assert "-" not in entry, entry


def test_every_entry_names_a_known_asset_class() -> None:
    registry = load_registry()

    for entry in registry.entries:
        assert entry.asset_class in ASSET_CLASSES, entry.id


def test_a_missing_registry_file_is_a_registry_error(tmp_path: Path) -> None:
    problems = _load_errors(tmp_path / "absent.yaml")

    assert len(problems) == 1
    assert "cannot read the registry file" in problems[0]


def test_invalid_yaml_is_a_registry_error(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text("series: [unclosed\n", encoding="utf-8")

    problems = _load_errors(path)

    assert "not valid YAML" in problems[0]


def test_an_empty_file_is_a_registry_error(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text("", encoding="utf-8")

    problems = _load_errors(path)

    assert problems


def test_an_unknown_version_is_refused_rather_than_guessed(tmp_path: Path) -> None:
    document = _base_document()
    document["version"] = 2

    problems = _load_errors(_write(tmp_path, document))

    assert any("version is 2" in problem for problem in problems), problems


def test_an_unknown_top_level_key_is_reported(tmp_path: Path) -> None:
    document = _base_document()
    document["seriez"] = []

    problems = _load_errors(_write(tmp_path, document))

    assert any("unknown top-level key" in problem for problem in problems), problems


def test_a_missing_series_list_is_reported(tmp_path: Path) -> None:
    document = _base_document()
    del document["series"]

    problems = _load_errors(_write(tmp_path, document))

    assert any("'series' is" in problem for problem in problems), problems


# --------------------------------------------------------------------------------------
# per-entry validation
# --------------------------------------------------------------------------------------


def test_a_duplicate_id_is_rejected(tmp_path: Path) -> None:
    document = _base_document()
    document["series"].append(_base_entry("test_market"))

    problems = _load_errors(_write(tmp_path, document))

    assert any("duplicate id 'test_market'" in problem for problem in problems), problems


def test_an_id_that_is_not_snake_case_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, id="Test-Market")

    assert any("not lowercase snake_case" in problem for problem in problems), problems


def test_a_blank_note_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, note="   ")

    assert any(".note is blank" in problem for problem in problems), problems


def test_a_note_that_repeats_the_name_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, note="Test Market")

    assert any("no longer than the name" in problem for problem in problems), problems


def test_an_unknown_asset_class_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, asset_class="cryptocurrency")

    assert any("asset_class" in problem for problem in problems), problems


def test_an_unknown_measure_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, measure="total_return")

    assert any(".measure" in problem for problem in problems), problems


def test_an_unknown_source_in_symbols_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, symbols={"bloomberg": "SPX"})

    assert any("'bloomberg' is not a known source" in problem for problem in problems), problems


def test_an_unknown_source_in_priority_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, priority=["yahoo", "bloomberg", "bundled"])

    assert any("'bloomberg' is not a known source" in problem for problem in problems), problems


def test_a_priority_naming_a_known_source_with_no_symbol_is_rejected(tmp_path: Path) -> None:
    """Every source except ``bundled`` resolves a series by a symbol, so a missing one fails."""
    problems = _one_entry(tmp_path, priority=["yahoo", "coingecko", "bundled"])

    assert any("has no 'coingecko' symbol" in problem for problem in problems), problems


def test_bundled_may_be_named_in_priority_without_a_symbol(tmp_path: Path) -> None:
    """BundledSource keys off ``spec.id`` and the manifest, so this is the legal shape."""
    registry = load_registry(_write(tmp_path, _base_document()))

    assert registry.entries[0].priority == ("yahoo", "bundled")


def test_a_repeated_priority_source_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, priority=["yahoo", "yahoo", "bundled"])

    assert any("appears twice" in problem for problem in problems), problems


def test_a_missing_min_years_on_a_non_crypto_entry_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, min_years=_DELETE)

    assert any("min_years" in problem and "required" in problem for problem in problems), problems


def test_a_crypto_entry_may_omit_min_years(tmp_path: Path) -> None:
    registry = load_registry(
        _write(tmp_path, _base_document_with(asset_class="crypto", min_years=_DELETE))
    )

    assert registry.entries[0].min_years is None


def test_min_years_as_a_string_is_rejected(tmp_path: Path) -> None:
    """A hand-edited ``min_years: "15"`` is a string, and a limit nobody is enforcing."""
    problems = _one_entry(tmp_path, min_years="15")

    assert any("expected an integer" in problem for problem in problems), problems


def test_min_years_as_a_float_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, min_years=15.5)

    assert any("expected an integer" in problem for problem in problems), problems


def test_a_zero_min_years_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, min_years=0)

    assert any("expected at least 1" in problem for problem in problems), problems


def test_a_misspelled_entry_key_is_rejected(tmp_path: Path) -> None:
    """``min_year:`` must fail, not silently default to no limit at all."""
    document = _base_document()
    entry = document["series"][0]
    del entry["min_years"]
    entry["min_year"] = 15

    problems = _load_errors(_write(tmp_path, document))

    assert any("unknown key" in problem and "min_year" in problem for problem in problems), problems


def test_a_yield_entry_claiming_a_price_basis_is_rejected(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, measure="yield", basis_hint="total_return")

    assert any("must leave basis_hint empty" in problem for problem in problems), problems


def test_a_yield_entry_with_no_basis_hint_is_accepted(tmp_path: Path) -> None:
    document = _base_document_with(measure="yield", basis_hint=None)

    registry = load_registry(_write(tmp_path, document))

    assert registry.entries[0].measure == "yield"
    assert registry.entries[0].basis_hint is None


def test_a_missing_name_is_reported(tmp_path: Path) -> None:
    problems = _one_entry(tmp_path, name=_DELETE)

    assert any("missing required key(s)" in problem for problem in problems), problems


def test_an_entry_that_is_not_a_mapping_is_reported(tmp_path: Path) -> None:
    document = _base_document()
    document["series"].append("not an entry")

    problems = _load_errors(_write(tmp_path, document))

    assert any("expected a mapping" in problem for problem in problems), problems


def test_two_faults_produce_one_error_naming_both(tmp_path: Path) -> None:
    """The whole reason problems are collected: one edit pass, not one fix per run."""
    document = _base_document()
    entry = document["series"][0]
    entry["note"] = ""
    entry["priority"] = ["yahoo", "bloomberg"]

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, document))

    error = excinfo.value
    assert len(error.problems) == 2
    assert "2 problem(s)" in str(error)
    assert "note is blank" in str(error)
    assert "bloomberg" in str(error)


def _base_document_with(**mutations: object) -> dict[str, Any]:
    """Return a one-entry document with ``mutations`` applied to that entry."""
    document = _base_document()
    entry = document["series"][0]
    for key, value in mutations.items():
        if value is _DELETE:
            entry.pop(key, None)
        else:
            entry[key] = value
    return document


# --------------------------------------------------------------------------------------
# seeding the series table
# --------------------------------------------------------------------------------------


def test_seeding_writes_one_row_per_entry(conn: sqlite3.Connection) -> None:
    registry = load_registry()

    written = seed_series(conn, registry)

    rows = conn.execute("SELECT count(*) AS n FROM series").fetchone()
    assert written == len(registry) == 21
    assert rows is not None
    assert int(rows["n"]) == 21


def test_seeding_persists_the_measure_so_a_yield_is_labelled_in_the_table(
    conn: sqlite3.Connection,
) -> None:
    seed_series(conn, load_registry())

    row = conn.execute(
        "SELECT measure, basis_hint, asset_class FROM series WHERE id = 'tnx'"
    ).fetchone()

    assert row is not None
    assert row["measure"] == "yield"
    assert row["basis_hint"] is None
    assert row["asset_class"] == "rate"


def test_seeding_twice_updates_in_place_rather_than_inserting(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    seed_series(conn, load_registry())
    renamed = _write(tmp_path, _base_document_with(name="Renamed Market"))

    seed_series(conn, load_registry(renamed))

    rows = conn.execute("SELECT count(*) AS n FROM series").fetchone()
    name = conn.execute("SELECT name FROM series WHERE id = 'test_market'").fetchone()
    assert rows is not None
    assert int(rows["n"]) == 22
    assert name is not None
    assert name["name"] == "Renamed Market"


# --------------------------------------------------------------------------------------
# build_sources: the one definition of source names
# --------------------------------------------------------------------------------------


def test_source_names_matches_the_adapters_that_are_built() -> None:
    http = HttpClient(build_client(transport=None))

    with http:
        sources = build_sources(http)

    assert set(sources) == SOURCE_NAMES
    assert set(sources) == {"yahoo", "stooq", "coingecko", "fred", "bundled"}


def test_build_sources_arms_fred_only_when_a_key_is_given() -> None:
    http = HttpClient(build_client())

    with http:
        keyless = build_sources(http)
        keyed = build_sources(http, fred_api_key="not-a-real-key")

    fred_keyless = keyless["fred"]
    fred_keyed = keyed["fred"]
    assert isinstance(fred_keyless, FredSource)
    assert isinstance(fred_keyed, FredSource)
    assert fred_keyless.keyed is False
    assert fred_keyed.keyed is True


# --------------------------------------------------------------------------------------
# verify: the walk
# --------------------------------------------------------------------------------------


def test_verify_produces_one_row_per_entry_in_registry_order() -> None:
    registry = _registry(_entry("alpha"), _entry("beta"))

    rows = run_verify(registry, {"yahoo": FakeSource("yahoo")})

    assert [row.slug for row in rows] == ["alpha", "beta"]
    assert all(row.verified for row in rows)
    assert all(row.source == "yahoo" for row in rows)


def test_a_series_falls_through_an_unavailable_source_to_the_next() -> None:
    registry = _registry(_entry("alpha"))
    broken = FakeSource("yahoo", raises=SourceUnavailable("HTTP 429"))
    working = FakeSource("bundled")

    rows = run_verify(registry, {"yahoo": broken, "bundled": working})

    row = rows[0]
    assert row.source == "bundled"
    assert [attempt.outcome for attempt in row.attempts] == ["unavailable", "ok"]
    assert "HTTP 429" in row.attempts[0].error


def test_a_source_that_answers_with_nothing_moves_on_to_the_next() -> None:
    registry = _registry(_entry("alpha"))
    empty = FakeSource("yahoo", raises=SourceEmpty("no usable closes"))

    rows = run_verify(registry, {"yahoo": empty, "bundled": FakeSource("bundled")})

    assert rows[0].source == "bundled"
    assert rows[0].attempts[0].outcome == "empty"


def test_every_source_failing_flags_the_series_and_records_every_reason() -> None:
    registry = _registry(_entry("alpha"))
    broken_yahoo = FakeSource("yahoo", raises=SourceUnavailable("HTTP 429"))
    broken_bundled = FakeSource("bundled", raises=SourceUnavailable("no bundle"))

    rows = run_verify(registry, {"yahoo": broken_yahoo, "bundled": broken_bundled})

    row = rows[0]
    assert row.verified is False
    assert FLAG_UNVERIFIED in row.flags
    assert FLAG_ALL_SOURCES_FAILED in row.flags
    assert len(row.attempts) == 2
    assert all(attempt.outcome == "unavailable" for attempt in row.attempts)


def test_an_unexpected_exception_is_a_per_series_failure_not_a_run_failure() -> None:
    registry = _registry(_entry("alpha"), _entry("beta"))
    exploding = FakeSource("yahoo", raises=RuntimeError("adapter bug"))

    rows = run_verify(registry, {"yahoo": exploding, "bundled": FakeSource("bundled")})

    first = rows[0]
    assert first.verified is False
    assert first.attempts[0].outcome == "error"
    assert "RuntimeError: adapter bug" in first.attempts[0].error
    # The second series still ran: one bad series does not end the run.
    assert len(rows) == 2


def test_a_source_with_no_symbol_for_the_series_is_skipped_not_failed() -> None:
    registry = _registry(_entry("alpha"))

    class PickySource(FakeSource):
        """A source that declines every series, as a wrong symbol would."""

        def supports(self, spec: SeriesSpec) -> bool:
            """Decline this series."""
            return False

    rows = run_verify(registry, {"yahoo": PickySource("yahoo")})

    assert rows[0].verified is False
    assert rows[0].attempts[0].outcome == "skipped"


def test_the_row_reports_first_last_rows_and_years_for_a_real_answer() -> None:
    registry = _registry(_entry("alpha"))

    row = run_verify(registry, {"yahoo": FakeSource("yahoo", points=_yearly_points(12))})[0]

    assert row.rows == 13
    assert row.first == dt.date(2000, 1, 3)
    assert row.last == dt.date(2012, 1, 3)
    assert row.years == pytest.approx(12.0, abs=0.1)


def test_the_note_from_the_winning_source_reaches_the_report() -> None:
    registry = _registry(_entry("alpha"))
    source = FakeSource("yahoo", note="2 bar(s) skipped as non-positive")

    row = run_verify(registry, {"yahoo": source})[0]

    assert row.note == "2 bar(s) skipped as non-positive"


# --------------------------------------------------------------------------------------
# verify: the flags
# --------------------------------------------------------------------------------------


def test_a_price_basis_earns_price_only() -> None:
    flags = verify_flags(measure="price", basis="price", truncated=False, years=20.0, threshold=15)

    assert flags == (FLAG_PRICE_ONLY,)


def test_a_total_return_basis_does_not_earn_price_only() -> None:
    flags = verify_flags(
        measure="price", basis="total_return", truncated=False, years=20.0, threshold=15
    )

    assert flags == ()


def test_a_yield_is_flagged_and_never_gets_price_only() -> None:
    """``price_only`` means "no dividends in the adjusted column", which is vacuous here."""
    flags = verify_flags(measure="yield", basis="price", truncated=False, years=20.0, threshold=15)

    assert flags == (FLAG_YIELD_SERIES,)


def test_a_series_shorter_than_its_threshold_earns_short_history() -> None:
    flags = verify_flags(measure="price", basis="price", truncated=False, years=12.0, threshold=15)

    assert flags == (FLAG_PRICE_ONLY, FLAG_SHORT_HISTORY)


def test_a_series_exactly_at_its_threshold_is_not_short() -> None:
    flags = verify_flags(measure="price", basis="price", truncated=False, years=15.0, threshold=15)

    assert FLAG_SHORT_HISTORY not in flags


def test_a_truncated_source_is_flagged() -> None:
    flags = verify_flags(measure="price", basis="price", truncated=True, years=1.0, threshold=15)

    assert flags == (FLAG_PRICE_ONLY, FLAG_TRUNCATED_SOURCE, FLAG_SHORT_HISTORY)


def test_a_missing_threshold_never_earns_short_history() -> None:
    flags = verify_flags(measure="price", basis="price", truncated=False, years=1.0, threshold=None)

    assert FLAG_SHORT_HISTORY not in flags


def test_an_explicit_min_years_overrides_every_entry_threshold() -> None:
    registry = _registry(_entry("alpha", min_years=15))
    source = FakeSource("yahoo", points=_yearly_points(12))

    default_rows = run_verify(registry, {"yahoo": source})
    overridden = run_verify(registry, {"yahoo": source}, min_years=5)

    assert FLAG_SHORT_HISTORY in default_rows[0].flags
    assert FLAG_SHORT_HISTORY not in overridden[0].flags
    assert overridden[0].threshold == 5


def test_the_flag_vocabulary_is_the_closed_set_of_plan_section_6_2() -> None:
    """A typo would invent a flag that phase 7 has no renderer for."""
    vocabulary = {
        FLAG_UNVERIFIED,
        FLAG_ALL_SOURCES_FAILED,
        FLAG_TRUNCATED_SOURCE,
        FLAG_PRICE_ONLY,
        FLAG_YIELD_SERIES,
        FLAG_SHORT_HISTORY,
    }

    assert vocabulary == {
        "unverified",
        "all_sources_failed",
        "truncated_source",
        "price_only",
        "yield_series",
        "short_history",
    }


# --------------------------------------------------------------------------------------
# verify: the table
# --------------------------------------------------------------------------------------


def test_the_table_has_a_header_with_every_contract_column() -> None:
    table = format_table([])

    header = table.splitlines()[0]
    for column in (
        "slug",
        "source",
        "rows",
        "first",
        "last",
        "years",
        "basis",
        "measure",
        "currency",
        "flags",
    ):
        assert column in header, column


def test_the_table_has_one_line_per_series() -> None:
    rows = run_verify(_registry(_entry("alpha"), _entry("beta")), {"yahoo": FakeSource("yahoo")})

    table = format_table(rows)

    assert len(table.splitlines()) == 3
    assert table.splitlines()[1].startswith("alpha")


def test_the_table_is_ascii_only() -> None:
    rows = run_verify(_registry(_entry("alpha")), {"yahoo": FakeSource("yahoo")})

    format_table(rows).encode("ascii")


def test_the_table_marks_an_unverified_series_without_inventing_numbers() -> None:
    registry = _registry(_entry("alpha"))
    broken = FakeSource("yahoo", raises=SourceUnavailable("HTTP 429"))

    table = format_table(run_verify(registry, {"yahoo": broken}))

    line = table.splitlines()[1]
    assert "alpha" in line
    assert "unverified" in line


def test_a_basis_agreeing_with_its_hint_is_not_annotated() -> None:
    """The hint is about the instrument, the computed basis is about the payload."""
    registry = _registry(_entry("alpha"))
    source = FakeSource("yahoo", basis="price")

    table = format_table(run_verify(registry, {"yahoo": source}))

    assert "(hint:" not in table
    assert "price" in table.splitlines()[1]


def test_a_hint_of_total_return_against_a_price_payload_is_named() -> None:
    entry = RegistryEntry(
        spec=SeriesSpec(
            id="alpha",
            name="Alpha",
            asset_class="equity",
            measure="price",
            currency="USD",
            symbols={"yahoo": "^A"},
            basis_hint="total_return",
        ),
        priority=("yahoo",),
        min_years=15,
        note="a note long enough to describe the market without repeating its name",
    )

    table = format_table(run_verify(_registry(entry), {"yahoo": FakeSource("yahoo")}))

    assert "price (hint: total_return)" in table


def test_the_notes_block_carries_the_failure_reasons_after_the_table() -> None:
    registry = _registry(_entry("alpha"))
    broken = FakeSource("yahoo", raises=SourceUnavailable("HTTP 429"))
    out = io.StringIO()

    render_report(run_verify(registry, {"yahoo": broken}), as_json=False, out=out)

    text = out.getvalue()
    assert "notes:" in text
    assert "alpha: yahoo: HTTP 429" in text
    # The table itself stays one line per series, so the reason is not wrapped into a column.
    assert text.index("slug") < text.index("notes:")


def test_the_summary_counts_verified_and_flagged_series() -> None:
    rows = run_verify(_registry(_entry("alpha")), {"yahoo": FakeSource("yahoo")})

    summary = format_summary(rows)

    assert summary == "1 series: 1 verified, 1 flagged\n"


def test_the_json_form_round_trips_with_the_contract_keys() -> None:
    registry = _registry(_entry("alpha"))
    broken = FakeSource("yahoo", raises=SourceUnavailable("HTTP 429"))
    out = io.StringIO()

    render_report(run_verify(registry, {"yahoo": broken}), as_json=True, out=out)

    parsed = json.loads(out.getvalue())
    assert isinstance(parsed, list)
    row = parsed[0]
    for key in (
        "slug",
        "source",
        "rows",
        "first",
        "last",
        "years",
        "basis",
        "measure",
        "currency",
        "flags",
        "attempts",
    ):
        assert key in row, key
    assert row["attempts"][0]["source"] == "yahoo"
    assert row["attempts"][0]["outcome"] == "unavailable"


# --------------------------------------------------------------------------------------
# verify: the command line
# --------------------------------------------------------------------------------------


def test_the_parser_accepts_the_contract_command_line() -> None:
    args = build_parser().parse_args(["verify", "--min-years", "15", "--json"])

    assert args.command == "verify"
    assert args.min_years == 15
    assert args.as_json is True


def test_verify_returns_two_and_names_every_problem_for_an_invalid_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _base_document()
    entry = document["series"][0]
    entry["note"] = ""
    entry["priority"] = ["yahoo", "bloomberg"]
    path = _write(tmp_path, document)

    code = main(["verify", "--registry", str(path), "--db", str(tmp_path / "market.db")])

    captured = capsys.readouterr()
    assert code == EXIT_RUN_FAILED
    assert "note is blank" in captured.err
    assert "bloomberg" in captured.err


def test_verify_returns_two_for_a_missing_registry_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "verify",
            "--registry",
            str(tmp_path / "absent.yaml"),
            "--db",
            str(tmp_path / "market.db"),
        ]
    )

    assert code == EXIT_RUN_FAILED
    assert "cannot read the registry file" in capsys.readouterr().err


def test_verify_seeds_the_series_table_and_writes_no_observations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seeding is metadata; observations are ``refresh``'s job, so this must leave them empty."""
    registry_path = _write(tmp_path, _base_document())
    db_path = tmp_path / "market.db"

    monkeypatch.setattr(
        "app.ingest.cli.build_sources", lambda http, **_: {"yahoo": FakeSource("yahoo")}
    )

    code = main(["verify", "--registry", str(registry_path), "--db", str(db_path)])

    assert code == EXIT_OK
    out = capsys.readouterr().out
    assert "seeded 1 series" in out
    conn = sqlite3.connect(str(db_path))
    try:
        series_rows = conn.execute("SELECT count(*) FROM series").fetchone()
        observation_rows = conn.execute("SELECT count(*) FROM observations").fetchone()
    finally:
        conn.close()
    assert series_rows is not None
    assert series_rows[0] == 1
    assert observation_rows is not None
    assert observation_rows[0] == 0


def test_verify_exits_zero_even_when_every_series_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """§6.3: non-zero only on a run-level failure; a per-series failure is exit 0."""
    registry_path = _write(tmp_path, _base_document())
    db_path = tmp_path / "market.db"
    broken = FakeSource("yahoo", raises=SourceUnavailable("HTTP 429"))

    monkeypatch.setattr("app.ingest.cli.build_sources", lambda http, **_: {"yahoo": broken})

    code = main(["verify", "--registry", str(registry_path), "--db", str(db_path)])

    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "HTTP 429" in captured.out
    assert "all_sources_failed" in captured.out


def test_verify_json_mode_emits_parseable_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = _write(tmp_path, _base_document())
    db_path = tmp_path / "market.db"

    monkeypatch.setattr(
        "app.ingest.cli.build_sources", lambda http, **_: {"yahoo": FakeSource("yahoo")}
    )

    code = main(["verify", "--registry", str(registry_path), "--db", str(db_path), "--json"])

    parsed = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert parsed[0]["slug"] == "test_market"
    assert parsed[0]["source"] == "yahoo"


def test_the_committed_registry_path_is_the_one_the_loader_defaults_to() -> None:
    assert DEFAULT_REGISTRY_PATH.name == "registry.yaml"
    assert DEFAULT_REGISTRY_PATH.parent.name == "data"
    assert DEFAULT_REGISTRY_PATH.exists()


# --------------------------------------------------------------------------------------
# the merge: curated entries, then the stored user markets
# --------------------------------------------------------------------------------------


def _store_user_market(
    connection: sqlite3.Connection,
    *,
    series_id: str = "new_market",
    name: str = "New Market",
    symbols: dict[str, str] | None = None,
    priority: tuple[str, ...] = ("yahoo", "bundled"),
    min_years: int | None = 15,
    note: str = "a market added from the form, longer than its name so the note rule passes",
    created_at: dt.datetime = dt.datetime(2024, 1, 2, 9, 0, tzinfo=dt.UTC),
) -> None:
    """Store one user market through the store, as the add flow will."""
    upsert_user_series(
        connection,
        series_id=series_id,
        name=name,
        asset_class="equity",
        measure="price",
        currency="USD",
        basis_hint="price",
        symbols={"yahoo": "^NEW"} if symbols is None else symbols,
        priority=priority,
        min_years=min_years,
        note=note,
        created_at=created_at,
    )


def _v1_connection(db_path: Path) -> sqlite3.Connection:
    """Open a database that predates the ``user_series`` table, as a v1 file is."""
    connection = connect(db_path)
    with transaction(connection):
        for statement in SCHEMA_V1:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")
    return connection


def test_the_merge_is_opt_in_so_the_curated_file_means_what_it_meant() -> None:
    """With no connection, the loader is the file loader and nothing else.

    This is the fact that keeps every path-based caller — the CLIs, the scripts and this file's own
    21-entry assertion — from opening a database it never asked about.
    """
    registry = load_registry()

    assert len(registry) == 21
    assert registry.ids[0] == "sp500"


def test_a_stored_market_is_appended_after_every_curated_entry(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """One tuple comparison: curated ids in file order, then stored ids in add order."""
    document = _base_document()
    document["series"].append(_base_entry("second_curated"))
    path = _write(tmp_path, document)
    _store_user_market(conn, series_id="added_first", created_at=NOW)
    _store_user_market(
        conn,
        series_id="added_second",
        note="the second market added, whose note also has to say more than its name",
        created_at=NOW + dt.timedelta(hours=1),
    )

    registry = load_registry(path, conn=conn)

    assert registry.ids == ("test_market", "second_curated", "added_first", "added_second")


def test_a_stored_market_carries_every_field_onto_the_entry(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """The stored entry is the same object shape the routes already consume."""
    _store_user_market(
        conn,
        symbols={"yahoo": "^NEW", "stooq": "new.us"},
        priority=("yahoo", "bundled"),
        min_years=20,
    )

    registry = load_registry(_write(tmp_path, _base_document()), conn=conn)
    entry = registry.get("new_market")

    assert entry is not None
    assert entry.name == "New Market"
    assert entry.asset_class == "equity"
    assert entry.currency == "USD"
    assert entry.basis_hint == "price"
    assert entry.spec.symbols == {"yahoo": "^NEW", "stooq": "new.us"}
    assert entry.priority == ("yahoo", "bundled")
    assert entry.min_years == 20
    assert entry.note == (
        "a market added from the form, longer than its name so the note rule passes"
    )
    assert entry.is_context is False


def test_a_stored_crypto_market_keeps_its_absent_min_years(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """A crypto row with no ``min_years`` is not refused for the key being absent."""
    upsert_user_series(
        conn,
        series_id="new_coin",
        name="New Coin",
        asset_class="crypto",
        measure="price",
        currency="USD",
        symbols={"yahoo": "NEW-USD"},
        priority=("yahoo",),
        note="a coin added from the form, which needs no years-of-history floor",
        min_years=None,
    )

    registry = load_registry(_write(tmp_path, _base_document()), conn=conn)

    entry = registry.get("new_coin")
    assert entry is not None
    assert entry.min_years is None


def test_a_stored_slug_that_is_not_snake_case_is_rejected(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """The same rule the file faces, and the stored row is named in the sentence."""
    _store_user_market(conn, series_id="Not-Snake-Case")

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, _base_document()), conn=conn)

    assert any("not lowercase snake_case" in problem for problem in excinfo.value.problems)
    assert "user_series[1]" in excinfo.value.problems[0]


def test_a_stored_unknown_source_is_rejected(tmp_path: Path, conn: sqlite3.Connection) -> None:
    """A symbol from a source the app has no adapter for is refused on read-back too."""
    _store_user_market(conn, symbols={"nosuchsource": "XYZ"})

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, _base_document()), conn=conn)

    assert any("is not a known source" in problem for problem in excinfo.value.problems)


def test_a_stored_note_that_repeats_the_name_is_rejected(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """The note rule is the file's rule: a note must say why, not repeat what."""
    _store_user_market(conn, name="New Market", note="New Marke")

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, _base_document()), conn=conn)

    assert any("is no longer than the name" in problem for problem in excinfo.value.problems)


def test_a_stored_slug_colliding_with_a_curated_one_is_reported(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """A collision names both sides rather than silently dropping the stored market."""
    _store_user_market(conn, series_id="test_market")

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, _base_document()), conn=conn)

    problems = excinfo.value.problems
    assert any(
        "duplicate id 'test_market'" in problem and "the curated registry" in problem
        for problem in problems
    ), problems


def test_a_malformed_stored_row_is_reported_as_a_problem(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """A row the store cannot parse is surfaced, not skipped: a skipped market is a lost one."""
    conn.execute(
        "INSERT INTO user_series (id, name, asset_class, measure, currency, symbols, priority,"
        " note, created_at)"
        " VALUES ('broken', 'Broken', 'equity', 'price', 'USD', 'not json', '[]', 'a note',"
        " '2024-01-02T00:00:00+00:00')"
    )

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, _base_document()), conn=conn)

    assert any(
        "user_series" in problem and "not valid JSON" in problem
        for problem in excinfo.value.problems
    )


def test_the_merged_registry_has_unique_ids(tmp_path: Path, conn: sqlite3.Connection) -> None:
    """``markets.py`` zips ids against rows, so the merged set has to be unique by construction."""
    _store_user_market(conn, series_id="added_one", created_at=NOW)
    _store_user_market(
        conn,
        series_id="added_two",
        note="another market added from the form, with a note longer than its name",
        created_at=NOW + dt.timedelta(hours=1),
    )

    registry = load_registry(_write(tmp_path, _base_document()), conn=conn)

    assert len(set(registry.ids)) == len(registry.ids)
    assert len(registry) == 3


def test_a_database_without_the_table_yields_the_curated_registry_alone(
    tmp_path: Path, db_path: Path
) -> None:
    """A pre-v4 file is not an error: nothing is stored, so the file is the whole registry."""
    connection = _v1_connection(db_path)
    try:
        registry = load_registry(_write(tmp_path, _base_document()), conn=connection)

        assert registry.ids == ("test_market",)
    finally:
        connection.close()


def test_a_broken_file_names_both_sources_when_a_table_was_merged(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """A merged load names the file *and* the table, so the source says what was read."""
    document = _base_document()
    document["series"].append(_base_entry("Bad Slug"))

    with pytest.raises(RegistryError) as excinfo:
        load_registry(_write(tmp_path, document), conn=conn)

    assert excinfo.value.source.endswith("and the user_series table")


# --------------------------------------------------------------------------------------
# entry_problems: the one public validator, which the add route leans on
# --------------------------------------------------------------------------------------


def test_entry_problems_accepts_a_valid_entry_and_returns_it() -> None:
    """The committed file's own shape is accepted, and the entry carries what the mapping said.

    ``sp500``'s real fields are used rather than a synthetic entry, because the claim this test
    makes is "a curated market is a valid submission" — a claim a made-up entry could satisfy while
    the real file's shape was refused.
    """
    mapping: dict[str, object] = {
        "id": "sp500",
        "name": "S&P 500",
        "asset_class": "equity",
        "measure": "price",
        "currency": "USD",
        "symbols": {"yahoo": "^GSPC"},
        "priority": ["yahoo", "bundled"],
        "min_years": 15,
        "note": "the deepest, most-watched equity benchmark there is",
    }

    entry, problems = entry_problems(mapping)

    assert problems == ()
    assert entry is not None
    assert entry.id == "sp500"
    assert entry.name == "S&P 500"
    assert entry.asset_class == "equity"
    assert entry.measure == "price"
    assert entry.currency == "USD"
    assert entry.priority == ("yahoo", "bundled")
    assert entry.min_years == 15
    assert entry.note == "the deepest, most-watched equity benchmark there is"
    assert entry.spec.symbols == {"yahoo": "^GSPC"}


def test_entry_problems_refuses_a_slug_that_is_not_snake_case() -> None:
    """The slug rule the file faces, in the same sentence, for a submitted entry."""
    mapping = _base_entry("Not A Slug")

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert any("not lowercase snake_case" in problem for problem in problems)
    assert problems[0].startswith("series (Not A Slug)")


def test_entry_problems_refuses_an_unknown_source() -> None:
    """A source with no adapter is refused, because the fetch could never ask it."""
    mapping = _base_entry()
    mapping["symbols"] = {"nosuchsource": "XYZ"}

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert any("is not a known source" in problem for problem in problems)


def test_entry_problems_refuses_a_non_crypto_entry_without_min_years() -> None:
    """``min_years: None`` on an equity is the file's own refusal, not a defaulted 15.

    The key is present and null rather than absent, which is the only spelling that reaches this
    rule once ``MarketIn`` defaults the field to 15 — the case the add route's test depends on.
    """
    mapping = _base_entry()
    mapping["min_years"] = None

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert any("min_years: required for asset_class 'equity'" in problem for problem in problems)


def test_entry_problems_allows_a_crypto_entry_without_min_years() -> None:
    """The one class that may leave it out stays allowed, so the rule is not a blanket one."""
    mapping = _base_entry("new_coin")
    mapping["asset_class"] = "crypto"
    mapping["min_years"] = None

    entry, problems = entry_problems(mapping)

    assert problems == ()
    assert entry is not None
    assert entry.min_years is None


def test_entry_problems_refuses_a_note_that_repeats_the_name() -> None:
    """The note must say why the market is here, not restate what it is called."""
    mapping = _base_entry()
    mapping["note"] = "Test Market"

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert any("is no longer than the name" in problem for problem in problems)


def test_entry_problems_names_every_problem_rather_than_the_first() -> None:
    """Four faults produce four sentences — the whole point of porting the loader's habit.

    A person who mistyped a slug should not have to resubmit three times to find out that the
    source is unknown and the note is too short as well. The count is four rather than three
    because ``_as_symbols`` reports the unknown source *and* the usual "no usable symbol" that
    leaves behind — the loader has always said both, and this function adds no message of its own.
    """
    mapping = _base_entry("Bad Slug")
    mapping["symbols"] = {"nosuchsource": "XYZ"}
    mapping["note"] = "Bad Slug"

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert len(problems) == 4, problems
    assert any("not lowercase snake_case" in problem for problem in problems)
    assert any("is not a known source" in problem for problem in problems)
    assert any("has no usable source symbol" in problem for problem in problems)
    assert any("is no longer than the name" in problem for problem in problems)


def test_entry_problems_refuses_a_duplicate_against_the_known_ids() -> None:
    """A resubmitted slug is the loader's duplicate rule, and it names where the id came from."""
    mapping = _base_entry("sp500")

    entry, problems = entry_problems(mapping, known={"sp500": "the curated registry"})

    assert entry is None
    assert len(problems) == 1
    assert "duplicate id 'sp500'" in problems[0]
    assert "the curated registry" in problems[0]


def test_entry_problems_without_known_ids_accepts_the_same_entry() -> None:
    """The duplicate rule is opt-in, exactly as ``load_registry``'s ``known`` is.

    Otherwise a caller checking one entry in isolation — a test, a CLI — would have to invent an
    empty mapping to say "nothing is taken yet", which is a trap rather than an API.
    """
    entry, problems = entry_problems(_base_entry("sp500"))

    assert problems == ()
    assert entry is not None


def test_entry_problems_refuses_an_unknown_key() -> None:
    """A misspelled key fails loudly: a silently ignored one is a rule nobody is enforcing."""
    mapping = _base_entry()
    mapping["min_year"] = 15

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert any("unknown key(s) ['min_year']" in problem for problem in problems)


def test_entry_problems_reports_a_missing_required_key_against_the_entry() -> None:
    """A missing key has no field to name, so the sentence names the entry — the ``loc`` case."""
    mapping = _base_entry()
    del mapping["note"]

    entry, problems = entry_problems(mapping)

    assert entry is None
    assert any("missing required key(s) ['note']" in problem for problem in problems)
    # The sentence's prefix stops at the entry: there is no ``.field:`` for the route to quote,
    # which is the branch `_field_of` answers with `"body"`.
    missing = [problem for problem in problems if "missing required key(s)" in problem]
    assert missing[0].startswith("series (test_market): ")


def test_entry_problems_is_the_same_rule_the_file_faces(tmp_path: Path) -> None:
    """One mapping, judged twice: through the loader and through the public function.

    This is the assertion that keeps the promotion honest — a copy of the rules that drifted would
    agree with itself and disagree with the file only here. The two spellings differ in exactly one
    place, and it is the ``where`` prefix: the loader says ``series[1]`` because it numbers a list,
    a single submission says ``series``. Everything after that prefix must be identical.
    """
    mapping = _base_entry("Bad Slug")

    _, direct = entry_problems(mapping)
    from_file = _load_errors(_write(tmp_path, {"version": 1, "series": [mapping]}))

    assert direct
    assert direct == tuple(problem.replace("series[1]", "series", 1) for problem in from_file)


def test_a_broken_file_on_a_pre_v4_database_names_the_file_alone(
    tmp_path: Path, db_path: Path
) -> None:
    """With no table there was no merge, so the source is the file and nothing else."""
    connection = _v1_connection(db_path)
    try:
        document = _base_document()
        document["series"].append(_base_entry("Bad Slug"))

        with pytest.raises(RegistryError) as excinfo:
            load_registry(_write(tmp_path, document), conn=connection)

        assert "user_series" not in excinfo.value.source
    finally:
        connection.close()

