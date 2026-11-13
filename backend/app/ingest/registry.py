"""The curated registry: load ``app/data/registry.yaml``, validate it, seed the series table.

The YAML file is the source of truth for *what* the app tracks. This module is the only reader
of it, and it is deliberately strict: a hand-edited file drifts, so every problem is collected
and reported in one :class:`RegistryError` rather than one per fix-and-rerun cycle.

Two design notes:

* **The registry entry composes a** :class:`~app.sources.base.SeriesSpec` **rather than
  defining a rival type.** Adapters take ``entry.spec`` unchanged, so a new adapter field never
  means a second mapping layer. The loader adds only what a fetch does not need: the source
  priority, ``min_years`` and the reliability note.
* **Only six fields of a curated entry reach SQLite.** ``series`` has columns for id, name,
  asset_class, measure, currency and basis_hint; a curated entry's ``symbols``, ``priority``,
  ``min_years`` and ``note`` stay in YAML, because the ``series`` table is the parent row
  observations and health reference and nothing more. A *user-added* market is the exception and
  keeps all four in ``user_series`` (schema version 4), because a row there is the only copy of
  what the person submitted. No statement is written here: seeding is a thin loop over
  :func:`app.ingest.store.upsert_series`, which is already idempotent.
* **The merged registry is opt-in.** :func:`load_registry` appends stored user markets only when
  it is handed a connection. Every existing caller passes a path and no database, so the curated
  file keeps meaning exactly what it meant; a caller holding a database — the app at boot, and any
  later reload — passes ``conn=`` and gets the curated entries followed by the stored ones.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.ingest.store import (
    UserSeriesRow,
    has_user_series_table,
    read_user_series,
    upsert_series,
)
from app.sources import SOURCE_NAMES
from app.sources.base import Basis, Measure, SeriesSpec

# Same ``parents[1]`` idiom the bundled adapter uses for data/reference: the path is resolved
# from this file, so it does not depend on the working directory.
DEFAULT_REGISTRY_PATH = Path(__file__).parents[1] / "data" / "registry.yaml"

# The one registry format this build understands. A newer file is refused rather than guessed
# at, because a silently ignored new field is a silently wrong set of markets.
REGISTRY_VERSION = 1

ASSET_CLASSES = frozenset(
    {"equity", "bond", "commodity", "real_asset", "currency", "crypto", "rate"}
)
MEASURES: frozenset[str] = frozenset({"price", "yield"})
BASES: frozenset[str] = frozenset({"price", "total_return"})

# The asset class whose entries may omit ``min_years``: a coin has no meaningful "years of
# history" requirement, and inventing one would make the flag meaningless on every run.
CLASSES_WITHOUT_MIN_YEARS = frozenset({"crypto"})

# ``bundled`` is the one source that resolves a series by ``spec.id`` and its manifest rather
# than by a symbol, so it is the one priority entry allowed to name no symbol.
SYMBOL_FREE_SOURCES = frozenset({"bundled"})

REQUIRED_KEYS = frozenset(
    {"id", "name", "asset_class", "measure", "currency", "symbols", "priority", "note"}
)
OPTIONAL_KEYS = frozenset({"basis_hint", "min_years"})
KNOWN_KEYS = REQUIRED_KEYS | OPTIONAL_KEYS

ROOT_KEYS = frozenset({"version", "updated", "series"})

# Lowercase snake_case: it is the ``series`` primary key and appears in file names, CSV
# columns and later URL paths, so a space or a capital would leak into all of them.
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class RegistryError(ValueError):
    """The registry file is unusable, with every problem found rather than only the first.

    A 21-entry hand-edited YAML file validated fail-fast turns one correction session into
    twenty; ``problems`` is the whole list, and the message shows the count and each item.
    """

    def __init__(self, source: str, problems: Iterable[str]) -> None:
        """Collect the problem strings and render them as one readable message."""
        self.source = source
        self.problems: tuple[str, ...] = tuple(problems)
        count = len(self.problems)
        listed = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(f"{source}: {count} problem(s) in the registry\n{listed}")


@dataclass(frozen=True)
class RegistryEntry:
    """One curated market: what an adapter needs, plus why it is here and how sure we are.

    ``spec`` is handed to adapters untouched. The remaining fields are registry-only: the
    priority order a fetch walks, the history length its long-horizon maths needs, and the
    one-line reliability note.
    """

    spec: SeriesSpec
    priority: tuple[str, ...]
    min_years: int | None
    note: str

    @property
    def id(self) -> str:
        """The series slug, which is also the ``series`` primary key."""
        return self.spec.id

    @property
    def name(self) -> str:
        """The human-readable name."""
        return self.spec.name

    @property
    def asset_class(self) -> str:
        """The asset class used for grouping and later per-class thresholds."""
        return self.spec.asset_class

    @property
    def measure(self) -> Measure:
        """``price`` or ``yield``; a yield must never go through price logic."""
        return self.spec.measure

    @property
    def currency(self) -> str:
        """The ISO code the series is denominated in."""
        return self.spec.currency

    @property
    def basis_hint(self) -> Basis | None:
        """The claimed basis, or ``None`` when the entry makes no claim."""
        return self.spec.basis_hint

    @property
    def is_context(self) -> bool:
        """Return whether this entry is context (a rate) rather than a tradable market."""
        return self.spec.asset_class == "rate"


@dataclass(frozen=True)
class Registry:
    """The loaded registry, in file order, with the lookups callers actually need."""

    entries: tuple[RegistryEntry, ...]
    updated: dt.date | None = None

    def __len__(self) -> int:
        """Return how many entries the registry holds."""
        return len(self.entries)

    def __iter__(self) -> Iterable[RegistryEntry]:
        """Iterate entries in file order, which is the order ``verify`` prints."""
        return iter(self.entries)

    @property
    def ids(self) -> tuple[str, ...]:
        """Every series id, in file order."""
        return tuple(entry.id for entry in self.entries)

    @property
    def markets(self) -> tuple[RegistryEntry, ...]:
        """The tradable markets, i.e. everything except the rate context series."""
        return tuple(entry for entry in self.entries if not entry.is_context)

    def get(self, series_id: str) -> RegistryEntry | None:
        """Return the entry for ``series_id``, or ``None`` when the registry has no such id."""
        for entry in self.entries:
            if entry.id == series_id:
                return entry
        return None

    def by_id(self) -> dict[str, RegistryEntry]:
        """Return the entries keyed by id, for callers that look up many at once."""
        return {entry.id: entry for entry in self.entries}


def load_registry(
    path: Path | None = None, *, conn: sqlite3.Connection | None = None
) -> Registry:
    """Load and validate the registry file, raising :class:`RegistryError` if it is unusable.

    ``yaml.safe_load`` is used deliberately: the registry is hand-edited data, and the
    arbitrary-object constructors behind ``yaml.load`` have no business reading it.

    ``conn`` is what makes the curated file and the stored user markets one registry: given a
    connection, every row of ``user_series`` is validated by the same rules as the file and appended
    after the curated entries, so a market a person added survives a restart. With ``conn is None``
    this is exactly the file loader it has always been — which is why a caller that only wants the
    curated set (a CLI run against a path, a test asserting the committed file) passes nothing and
    touches no database.

    A stored row that fails validation is **reported, not skipped**: a silently dropped market is a
    market that vanished from the rail, and the row is still on disk for someone to fix or remove.
    The consequence to accept knowingly is that such a row stops ``load_registry(conn=...)`` from
    returning, so a caller reloading a running app has to keep the previous registry when this
    raises.

    A database that predates the ``user_series`` table yields the curated registry alone, because
    "nothing is stored yet" is the truthful answer and the write path is what owns migration.
    """
    location = DEFAULT_REGISTRY_PATH if path is None else path
    try:
        text = location.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(str(location), [f"cannot read the registry file: {exc}"]) from None
    try:
        raw: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RegistryError(str(location), [f"the file is not valid YAML: {exc}"]) from None

    problems: list[str] = []
    root = _require_mapping(raw, where="the file", problems=problems)
    if root is None:
        raise RegistryError(str(location), problems or ["the file is empty"])

    version = root.get("version")
    if version != REGISTRY_VERSION:
        problems.append(
            f"version is {version!r}, but this build understands version {REGISTRY_VERSION}"
        )
    unknown_root = sorted(set(root) - ROOT_KEYS)
    if unknown_root:
        problems.append(
            f"unknown top-level key(s) {unknown_root}; known keys are {sorted(ROOT_KEYS)}"
        )

    updated = _as_date(root.get("updated"), where="updated", problems=problems)

    raw_series = root.get("series")
    if not isinstance(raw_series, list):
        problems.append(f"'series' is {_describe(raw_series)}, expected a list")
        raise RegistryError(str(location), problems)
    if not raw_series:
        problems.append("'series' is empty; the registry must list at least one market")

    entries = _validate_series(raw_series, problems=problems)
    stored = _validate_stored_entries(conn, curated=entries, problems=problems)
    if problems:
        raise RegistryError(_merged_source(location, conn), problems)
    return Registry(entries=tuple(entries) + tuple(stored), updated=updated)


def _validate_stored_entries(
    conn: sqlite3.Connection | None,
    *,
    curated: list[RegistryEntry],
    problems: list[str],
) -> list[RegistryEntry]:
    """Validate the user-added markets in ``conn``'s ``user_series`` table, in stored order.

    Each row becomes the mapping a YAML entry would have been, so the *one* entry validator decides
    whether it is usable: the same slug pattern, the same known-source check, the same note rule and
    the same ``min_years`` requirement a hand-edited file faces. A curated id is seeded as known, so
    a stored row that collides with one is a duplicate reported through that single dedupe path
    rather than a second loop nobody tests.
    """
    if conn is None or not has_user_series_table(conn):
        return []
    known = {entry.id: "the curated registry" for entry in curated}
    try:
        stored = read_user_series(conn)
    except ValueError as exc:
        # A row the store cannot parse means something wrote the table without going through it.
        # Reported as one problem naming the row and the column, which is what turns a corrupt
        # stored market into a message someone can act on rather than a market that vanished.
        problems.append(f"user_series: {exc}")
        return []

    return _validate_series(
        [_stored_mapping(row) for row in stored],
        problems=problems,
        where_prefix="user_series",
        known=known,
    )


def _stored_mapping(row: UserSeriesRow) -> dict[str, object]:
    """Present a stored row as the mapping a YAML registry entry would have been."""
    mapping: dict[str, object] = {
        "id": row.series_id,
        "name": row.name,
        "asset_class": row.asset_class,
        "measure": row.measure,
        "currency": row.currency,
        "symbols": dict(row.symbols),
        "priority": list(row.priority),
        "note": row.note,
    }
    # An absent optional key and a key holding None are the same statement to the validators, so
    # they are only spelled out when the row has a value for them.
    if row.basis_hint is not None:
        mapping["basis_hint"] = row.basis_hint
    if row.min_years is not None:
        mapping["min_years"] = row.min_years
    return mapping


def _merged_source(location: Path, conn: sqlite3.Connection | None) -> str:
    """Name where a merged registry's problems came from: the file, and the table when merged."""
    if conn is None or not has_user_series_table(conn):
        return str(location)
    return f"{location} and the user_series table"


def seed_series(conn: sqlite3.Connection, registry: Registry) -> int:
    """Write every entry's persisted fields to the ``series`` table and return the count.

    Idempotent by construction: ``upsert_series`` is an ``ON CONFLICT DO UPDATE``, so seeding a
    second time updates the metadata in place rather than inserting duplicates. Observations
    reference these rows, so this must run before any bar is written.
    """
    now = dt.datetime.now(dt.UTC)
    for entry in registry.entries:
        upsert_series(
            conn,
            series_id=entry.id,
            name=entry.name,
            asset_class=entry.asset_class,
            measure=entry.measure,
            currency=entry.currency,
            basis_hint=entry.basis_hint,
            created_at=now,
        )
    return len(registry.entries)


def entry_problems(
    mapping: Mapping[str, object],
    *,
    where: str = "series",
    known: Mapping[str, str] | None = None,
) -> tuple[RegistryEntry | None, tuple[str, ...]]:
    """Validate one entry, returning it when it is usable and otherwise every problem found.

    This is :func:`_validate_entry` made public, and it exists so a *submitted* entry is judged by
    the same rules a hand-edited file is: the slug pattern, the closed source vocabulary, the
    ``min_years`` requirement every class but crypto faces, the note that must not repeat the name,
    the yield-with-a-basis contradiction, and the priority list whose sources need a symbol. There
    is deliberately no second validator for the add route — a market a person typed and a market
    someone edited into ``registry.yaml`` must not be able to disagree about what is valid.

    ``where`` names the thing the entry came from, exactly as ``_validate_series`` uses it, so a
    problem reads ``series (new_market).id: …`` for a submission and ``user_series[1] (…).id: …``
    for a stored row. ``known`` maps ids already taken to where each came from, which is what makes
    a resubmitted slug a duplicate reported through the same rule the merged loader uses.

    **``entry`` is ``None`` exactly when ``problems`` is non-empty**, so a caller has one decision
    rather than two: a submission with any defect is refused whole. That is stricter than
    :func:`_validate_entry`, which returns an entry alongside its problems so that
    ``_validate_series`` can keep collecting on the rest of the list; one entry has nothing left to
    collect on, and handing back an entry a caller must remember not to use would be a trap.

    The overlap between this function's duplicate check and ``_validate_series``' own is one ``if``,
    and it is intentional: the loader has a loop to report duplicates inside, the route needs the
    same rule for a single entry, and neither can borrow the other's control flow without a
    refactor no test asks for.
    """
    problems: list[str] = []
    entry = _validate_entry(mapping, where=where, problems=problems)
    if entry is not None and known is not None and entry.id in known:
        problems.append(
            f"{where} ({entry.id}).id: duplicate id {entry.id!r} "
            f"(already used by {known[entry.id]})"
        )
    if entry is None or problems:
        return None, tuple(problems)
    return entry, ()


def _validate_series(
    raw_series: list[object],
    *,
    problems: list[str],
    where_prefix: str = "series",
    known: Mapping[str, str] | None = None,
) -> list[RegistryEntry]:
    """Validate every entry, appending problems rather than raising on the first one.

    ``where_prefix`` names where the entries came from — the file's ``series`` list or the
    ``user_series`` table — so one validator reports both in the words whoever wrote the entry
    needs. ``known`` maps ids already taken by an earlier source to where each came from, which is
    what makes "a stored id collides with a curated one" the same duplicate check as two colliding
    file entries rather than a second loop with its own message.
    """
    entries: list[RegistryEntry] = []
    seen: dict[str, str] = dict(known) if known is not None else {}
    for index, raw_entry in enumerate(raw_series, start=1):
        where = f"{where_prefix}[{index}]"
        mapping = _require_mapping(raw_entry, where=where, problems=problems)
        if mapping is None:
            continue
        entry = _validate_entry(mapping, where=where, problems=problems)
        if entry is None:
            continue
        if entry.id in seen:
            problems.append(
                f"{where}: duplicate id {entry.id!r} (already used by {seen[entry.id]})"
            )
            continue
        seen[entry.id] = where
        entries.append(entry)
    return entries


def _validate_entry(
    mapping: Mapping[str, object], *, where: str, problems: list[str]
) -> RegistryEntry | None:
    """Validate one entry, returning it when its id is usable enough to keep collecting on."""
    slug = _label(mapping, where=where)
    unknown = sorted(set(mapping) - KNOWN_KEYS)
    if unknown:
        # A misspelled key must fail loudly: a silently defaulted ``min_year`` is a limit
        # nobody is enforcing while the file appears to say otherwise.
        problems.append(f"{slug}: unknown key(s) {unknown}; known keys are {sorted(KNOWN_KEYS)}")
    missing = sorted(REQUIRED_KEYS - set(mapping))
    if missing:
        problems.append(f"{slug}: missing required key(s) {missing}")

    series_id = _as_text(mapping.get("id"), where=f"{slug}.id", problems=problems)
    if series_id is None:
        return None
    prefixed = f"{where} ({series_id})"
    slug = prefixed
    if not ID_PATTERN.match(series_id):
        problems.append(
            f"{prefixed}.id: {series_id!r} is not lowercase snake_case "
            "(it is a table key, a column name and later a URL path)"
        )

    name = _as_text(mapping.get("name"), where=f"{slug}.name", problems=problems)
    currency = _as_text(mapping.get("currency"), where=f"{slug}.currency", problems=problems)
    measure = _as_choice(
        mapping.get("measure"), where=f"{slug}.measure", allowed=MEASURES, problems=problems
    )
    asset_class = _as_choice(
        mapping.get("asset_class"),
        where=f"{slug}.asset_class",
        allowed=ASSET_CLASSES,
        problems=problems,
    )
    basis_hint = _as_basis(mapping.get("basis_hint"), where=f"{slug}.basis_hint", problems=problems)
    symbols = _as_symbols(mapping.get("symbols"), where=f"{slug}.symbols", problems=problems)
    priority = _as_priority(mapping.get("priority"), where=f"{slug}.priority", problems=problems)
    note = _as_note(mapping.get("note"), where=f"{slug}.note", problems=problems)
    min_years = _as_min_years(
        mapping,
        where=slug,
        asset_class=asset_class,
        problems=problems,
    )

    if note is not None and name is not None and len(note) <= len(name):
        problems.append(
            f"{slug}.note: {note!r} is no longer than the name; it must say why this market "
            "is a reliable long-term one, not repeat what it is called"
        )

    if priority is not None and symbols is not None:
        for source in priority:
            if source in SYMBOL_FREE_SOURCES or source == "bundled":
                continue
            if source not in symbols:
                problems.append(
                    f"{slug}.priority: names {source!r}, but {slug}.symbols has no {source!r} "
                    f"symbol (only {sorted(symbols)}); every source except 'bundled' needs one"
                )

    if measure == "yield" and basis_hint is not None:
        # A yield is not a price, so claiming a price basis for one makes "yields are
        # untouched by dividends" a lie the rest of the pipeline would act on.
        problems.append(
            f"{slug}.basis_hint: a measure: yield entry must leave basis_hint empty, "
            f"got {basis_hint!r}"
        )

    if (
        series_id is None
        or name is None
        or currency is None
        or measure is None
        or asset_class is None
        or symbols is None
        or priority is None
        or note is None
    ):
        return None
    return RegistryEntry(
        spec=SeriesSpec(
            id=series_id,
            name=name,
            asset_class=asset_class,
            measure=_measure(measure),
            currency=currency,
            symbols=symbols,
            basis_hint=basis_hint,
        ),
        priority=priority,
        min_years=min_years,
        note=note,
    )


def _require_mapping(value: object, *, where: str, problems: list[str]) -> dict[str, object] | None:
    """Narrow a parsed YAML value to a string-keyed mapping, or record why it is not one."""
    if not isinstance(value, dict):
        problems.append(f"{where} is {_describe(value)}, expected a mapping")
        return None
    return {str(key): item for key, item in value.items()}


def _as_text(value: object, *, where: str, problems: list[str]) -> str | None:
    """Narrow a YAML scalar to a non-blank string."""
    if not isinstance(value, str):
        problems.append(f"{where} is {_describe(value)}, expected a string")
        return None
    text = value.strip()
    if not text:
        problems.append(f"{where} is blank")
        return None
    return text


def _as_date(value: object, *, where: str, problems: list[str]) -> dt.date | None:
    """Read the optional ``updated`` stamp, accepting an ISO date or a YAML date."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value.strip())
        except ValueError:
            pass
    problems.append(f"{where} is {value!r}, expected an ISO-8601 date such as 2026-11-11")
    return None


def _as_choice(
    value: object, *, where: str, allowed: frozenset[str], problems: list[str]
) -> str | None:
    """Narrow a YAML scalar to one of a closed set of strings."""
    if not isinstance(value, str) or value.strip() not in allowed:
        problems.append(f"{where} is {value!r}, expected one of {sorted(allowed)}")
        return None
    return value.strip()


def _as_basis(value: object, *, where: str, problems: list[str]) -> Basis | None:
    """Read ``basis_hint``, where an absent or null value is a legitimate "no claim"."""
    if value is None:
        return None
    if not isinstance(value, str) or value.strip() not in BASES:
        problems.append(f"{where} is {value!r}, expected one of {sorted(BASES)} or null")
        return None
    basis = value.strip()
    return "price" if basis == "price" else "total_return"


def _as_symbols(value: object, *, where: str, problems: list[str]) -> dict[str, str] | None:
    """Read the per-source symbol mapping, rejecting unknown source names."""
    if not isinstance(value, dict):
        problems.append(f"{where} is {_describe(value)}, expected a mapping of source to symbol")
        return None
    symbols: dict[str, str] = {}
    for raw_source, raw_symbol in value.items():
        source = str(raw_source)
        if source not in SOURCE_NAMES:
            problems.append(
                f"{where}: {source!r} is not a known source; known sources are "
                f"{sorted(SOURCE_NAMES)}"
            )
            continue
        if not isinstance(raw_symbol, str) or not raw_symbol.strip():
            problems.append(f"{where}.{source} is {raw_symbol!r}, expected a non-empty symbol")
            continue
        symbols[source] = raw_symbol.strip()
    if not symbols:
        problems.append(f"{where} has no usable source symbol")
        return None
    return symbols


def _as_priority(value: object, *, where: str, problems: list[str]) -> tuple[str, ...] | None:
    """Read the per-series source priority list, rejecting unknown and repeated names."""
    if not isinstance(value, list):
        problems.append(f"{where} is {_describe(value)}, expected a list of source names")
        return None
    names: list[str] = []
    for raw_source in value:
        source = str(raw_source)
        if source not in SOURCE_NAMES:
            problems.append(
                f"{where}: {source!r} is not a known source; known sources are "
                f"{sorted(SOURCE_NAMES)}"
            )
            continue
        if source in names:
            problems.append(f"{where}: {source!r} appears twice; the order must be unambiguous")
            continue
        names.append(source)
    if not names:
        problems.append(f"{where} is empty; every series needs at least one source")
        return None
    return tuple(names)


def _as_note(value: object, *, where: str, problems: list[str]) -> str | None:
    """Read the one-line reliability note, which must say something."""
    if not isinstance(value, str):
        problems.append(f"{where} is {_describe(value)}, expected a one-line string")
        return None
    note = " ".join(value.split())
    if not note:
        problems.append(f"{where} is blank; every market needs a reason to be here")
        return None
    return note


def _as_min_years(
    mapping: Mapping[str, object],
    *,
    where: str,
    asset_class: str | None,
    problems: list[str],
) -> int | None:
    """Read ``min_years``, which is required for every class except crypto.

    The type is checked rather than coerced: a hand-edited ``min_years: "15"`` is a string,
    and ``15.5`` is a float, and both mean the author and the loader disagree about the field.
    """
    raw = mapping.get("min_years")
    if raw is None:
        if asset_class is not None and asset_class not in CLASSES_WITHOUT_MIN_YEARS:
            problems.append(
                f"{where}.min_years: required for asset_class {asset_class!r} "
                f"(only {sorted(CLASSES_WITHOUT_MIN_YEARS)} may omit it)"
            )
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        problems.append(f"{where}.min_years is {raw!r}, expected an integer number of years")
        return None
    if raw < 1:
        problems.append(f"{where}.min_years is {raw}, expected at least 1")
        return None
    return raw


def _measure(value: str) -> Measure:
    """Narrow a validated measure string to the ``Measure`` literal type."""
    return "yield" if value == "yield" else "price"


def _describe(value: object) -> str:
    """Describe a value's type for an error message without echoing a whole document."""
    if value is None:
        return "empty"
    return f"a {type(value).__name__}"


def _label(mapping: Mapping[str, object], *, where: str) -> str:
    """Render the most identifying prefix available for a problem message."""
    raw = mapping.get("id")
    return f"{where} ({raw})" if isinstance(raw, str) and raw.strip() else where
