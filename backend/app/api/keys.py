"""The masked key routes: add-or-replace, list, test and remove, and nothing that returns a key.

Four routes, and every one of them is shaped by the two leaks plan §2.1 and §2.2 proved:

* **The key travels in a JSON body only, never a query parameter** (plan D5). ``uvicorn``'s access
  format includes the request line, query string and all, so a ``?api_key=…`` route would write the
  key into the access log with no logging configuration involved. The add route is a ``POST`` with a
  body; the test and remove routes name the *provider* in the path and read the stored key
  themselves, so no route ever accepts a key as a path or query value.
* **The key field is ``repr=False``** (plan D8, §6 V5). ``repr()`` of a Pydantic model includes
  every field, so a model carrying a key is one ``logger.debug("body=%r", body)`` — or one
  exception message — away from a leak. No route here logs a body at all, and the field's repr is
  a second guard on the same path.

Three more decisions:

1. **A stored key is never returned, in any shape.**
   :func:`~app.keystore.add_or_replace` hands back a masked record,
   :func:`~app.keystore.masked_records` builds masks inside its own loop, and
   :class:`~app.api.schemas.MaskedKeyOut` has no field for a key (plan §6 V1). The only unmasked
   read is :func:`~app.keystore.read`, called by the test route for the fetch it is about to
   make.

2. **The provider vocabulary is the set of adapters that accept a key**, not the whole source list:
   :data:`app.sources.KEYED_SOURCE_NAMES`, which is ``{"fred"}`` today. A key stored for a source
   that takes no key would be a row that changes nothing while looking like configuration, so it is
   refused with the vocabulary named. That refusal is a 404 on all three routes that name a provider
   — the two that take one in a path and the add route that takes one in a body — because all three
   go through :func:`keyed_provider`, and one vocabulary answering two different statuses would be a
   distinction nothing else in the API draws.

3. **The write routes refuse a database they cannot write to**, exactly as the threshold writes do:
   the file must exist and must have the ``provider_key`` table (schema version 3), otherwise 409
   naming ``make ingest``. No route calls ``init_db`` — "an API request never creates or migrates a
   schema" is :mod:`app.api.deps`' documented invariant, and the CLI's write path owns migration.
   After a successful write :func:`~app.keystore.restrict_permissions` locks the file **and its WAL
   sidecars** (see that function for why the sidecars are not optional).

**Testing a key needs a provider to ask, and this route takes it off ``app.state.sources``** — the
mapping ``create_app`` has recorded since M2 for the refresh route (M7). Reading it here rather than
building a source unconditionally is what lets a test drive a fake provider without a network and
without changing ``create_app``'s signature: an injected mapping wins, and only when it is missing
does this module build the real adapter. That is M7's knob borrowed one milestone early,
deliberately and narrowly — it is the same object M7 will wire to
``build_sources(fred_api_key=…)``, so nothing here has to be undone when that milestone lands.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_connection, get_registry
from app.api.schemas import KeysResponse, KeyTestOut, MaskedKeyOut
from app.db import connect
from app.ingest.registry import Registry
from app.keystore import (
    KeyRecord,
    add_or_replace,
    masked_records,
    read,
    remove,
    restrict_permissions,
)
from app.redaction import redact
from app.sources import KEYED_SOURCE_NAMES, build_sources
from app.sources.base import SeriesSpec, Source, SourceError
from app.sources.http import HttpClient, build_client

router = APIRouter(prefix="/api")

# The spec a keyed probe fetches when the registry holds no entry for that provider's symbol.
# ``CPIAUCSL`` is the one FRED series this repository already treats as its reference CPI
# (``app.analysis.reference`` documents the same id), so the probe asks about a series the app
# already depends on rather than inventing one. A registry entry that *does* carry a symbol for the
# provider wins over this fallback — see :func:`_probe_spec`.
PROBE_FRED_SYMBOL = "CPIAUCSL"

# How much history the probe asks for. A test is about whether the provider accepts the key, not
# about how much data exists, so a month keeps the request small and the answer fast.
PROBE_WINDOW_DAYS = 30


class KeyIn(BaseModel):
    """The body of a key write: which provider, and the key to store.

    ``repr=False`` on ``api_key`` is plan D8: ``repr()`` of a Pydantic model renders every field
    value, so this one is excluded from the rendered form that an exception message or a stray debug
    line would print. It is a second line of defence rather than the first — no route logs a body —
    and it is asserted directly in ``tests/test_api_keys.py``.

    ``extra="forbid"`` follows every body model in this phase: a field this model does not have is a
    typo, and dropping it silently would answer a question nobody asked. It also makes the leak test
    of §2.2 realistic — a malformed or extra field is refused by pydantic, and the refusal must not
    carry the body (which is why :func:`app.main._validation_refusal` exists).

    The key is a plain ``str`` with no length or character constraints here on purpose: those are
    :func:`app.keystore.validate_key`'s, so the API and any future CLI refuse the same things with
    the same words, and so the refusal is the app's 422 rather than a pydantic error shape.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str
    api_key: str = Field(repr=False)


def keyed_provider(provider: str) -> str:
    """Return ``provider`` when a keyed adapter exists for it, or raise the unknown-provider 404.

    The vocabulary is :data:`app.sources.KEYED_SOURCE_NAMES` and the message names it, which is the
    house style for a closed vocabulary (``require_entry``'s registry ids, ``validate_threshold``'s
    threshold names). The same function answers the path routes' dependency and the add route's body
    check, so "which providers exist" cannot be answered two ways (module docstring, clause 2).
    """
    if provider not in KEYED_SOURCE_NAMES:
        raise HTTPException(
            status_code=404,
            detail=(
                f"unknown keyed provider {provider!r}; the keyed sources are: "
                f"{', '.join(sorted(KEYED_SOURCE_NAMES))}"
            ),
        )
    return provider


def keystore_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Yield a connection to a database a key write can persist into; refuse one it cannot.

    Deliberately not :func:`app.api.deps.get_connection`, whose in-memory fallback is right for a
    read and a lie for a write (:mod:`app.api.settings`' decision 3 makes the same distinction). Two
    states are a 409 naming the fix:

    * the file does not exist — nothing has been ingested, so there is nowhere to store a key;
    * the file exists but has no ``provider_key`` table — a database from before schema version 3,
      which ``make ingest`` (whose write path owns migration) brings forward.
    """
    db_path: Path = request.app.state.db_path
    if not db_path.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                f"there is no database at {db_path}, so there is nowhere to store a key; "
                "run `make ingest` first"
            ),
        )
    connection = connect(db_path)
    try:
        if not _has_provider_key_table(connection):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"the database at {db_path} has no provider_key table (it predates stored "
                    "keys); run `make ingest` to migrate it"
                ),
            )
        yield connection
    finally:
        connection.close()


@router.get("/settings/keys", response_model=KeysResponse)
def list_keys(
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(_read_connection)],
) -> KeysResponse:
    """Every stored key as a mask, with the registry entries that provider currently drives.

    ``used_by`` is computed from the registry the app was built with (plan D13): an entry is listed
    when its priority names the provider. Every committed entry is ``[yahoo, bundled]``, so a stored
    FRED key reports ``used_by: []`` — the honest answer plan R11 asks for rather than an implied
    benefit.

    The read goes through the ordinary connection dependency, whose in-memory fallback means a
    checkout with no database answers "no keys stored" instead of a 500. That is a read of an absent
    table reporting absent rows, which is the truthful answer; the write routes refuse that database
    rather than writing into a stand-in.
    """
    return KeysResponse(
        keys=[
            _masked(record)
            for record in masked_records(conn, used_by=key_usage(registry, KEYED_SOURCE_NAMES))
        ]
    )


@router.post("/settings/keys", response_model=MaskedKeyOut)
def add_key(
    body: KeyIn,
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(keystore_connection)],
) -> MaskedKeyOut:
    """Store a provider key, replacing any existing one, and answer the **masked** record only.

    The order is: refuse an unknown provider, validate the key through
    :func:`app.keystore.validate_key` (empty, too short, or a control character — all 422s through
    the app's existing handler and all writing nothing), then persist with one upsert. A second add
    for one provider replaces the row, because ``provider`` is the primary key.

    The response is a mask and the timestamp, and nothing else: the caller already knows the key it
    sent, so echoing any part of it would only be a way to leak it. The mask's last four characters
    are enough to tell two stored keys apart (plan §9 open question 2).

    The database file and its WAL sidecars are locked to ``0600`` **after** the write lands, so the
    key is never on disk with looser permissions than that for longer than one statement. A refused
    chmod is not an error — see :func:`app.keystore.restrict_permissions`.
    """
    provider = keyed_provider(body.provider)
    record = add_or_replace(
        conn,
        provider=provider,
        key=body.api_key,
        used_by=key_usage(registry, [provider]).get(provider, ()),
    )
    restrict_permissions(_database_path(conn))
    return _masked(record)


@router.post("/settings/keys/{provider}/test", response_model=KeyTestOut)
def probe_key(
    provider: Annotated[str, Depends(keyed_provider)],
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(_read_connection)],
) -> KeyTestOut:
    """Fetch one observation window with the stored key and report whether the provider accepted it.

    A rejected key is a **successful test with a negative answer** (``ok: false`` plus the adapter's
    own sentence), not a 4xx: a screen has to be able to tell "your key is wrong" apart from "this
    route does not exist", and answering 422 for a provider that declined the credential would
    collapse those two facts into one status.

    The message passes through :func:`app.redaction.redact` on both paths. The adapter's message
    is already clean — :func:`app.sources.http._describe` drops the query string, which is where
    the key travels (plan §6 V6) — so the redaction is belt-and-braces for a message written by
    code this codebase does not own, which is exactly what §6 V3 asks the belt to cover.

    A provider with no stored key is a 404 rather than a test against nothing: there is no
    credential to ask about, and answering ``ok: false`` would look like a rejected key.

    The source comes from ``app.state.sources`` when the app was built with one (see the module
    docstring), so a test drives a fake and no request in the suite reaches a socket. Otherwise the
    real adapter is built for this one call and closed again, keyed with the stored value — the only
    place in the API that puts a stored key into a request.
    """
    api_key = read(conn, provider)
    if api_key is None:
        raise HTTPException(
            status_code=404,
            detail=f"there is no stored key for {provider!r}; add one first",
        )
    injected = _injected_source(request, provider)
    if injected is not None:
        return _probe_with(provider, injected, _probe_spec(request, provider))
    http = HttpClient(build_client())
    try:
        source = build_sources(http, fred_api_key=api_key).get(provider)
        if source is None:  # pragma: no cover - keyed_provider already checked the vocabulary
            raise HTTPException(status_code=404, detail=f"no adapter builds for {provider!r}")
        return _probe_with(provider, source, _probe_spec(request, provider))
    finally:
        http.close()


@router.delete("/settings/keys/{provider}", status_code=204, response_class=Response)
def remove_key(
    provider: Annotated[str, Depends(keyed_provider)],
    conn: Annotated[sqlite3.Connection, Depends(keystore_connection)],
) -> Response:
    """Remove one stored key: 204 when a row went, 404 when there was none.

    ``404`` rather than an idempotent ``204`` for the second call, because the two requests mean
    different things: "remove my key" answered 204 twice would tell a screen its key was there when
    it had already been removed — and the plan's own transcript expects the second remove to be a
    404.

    The write is refused on a database with no ``provider_key`` table for the same reason an add is:
    reporting a deletion that could not have happened is worse than naming the migration.
    """
    if not remove(conn, provider):
        raise HTTPException(
            status_code=404,
            detail=f"there is no stored key for {provider!r} to remove",
        )
    restrict_permissions(_database_path(conn))
    return Response(status_code=204)


def _read_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Two lines, not a re-implementation: the read routes use the read dependency verbatim.

    Spelled as a named dependency rather than putting ``Annotated[sqlite3.Connection,
    Depends(get_connection)]`` on the two signatures, because the two write routes need a
    *different* dependency of the same type. Naming both here is what makes the read/write split
    legible at the route signatures, which is the same choice :mod:`app.api.settings` makes with
    ``write_connection``.
    """
    yield from get_connection(request)


def _probe_with(provider: str, source: Source, spec: SeriesSpec) -> KeyTestOut:
    """Fetch ``spec`` from ``source`` and turn either outcome into a :class:`KeyTestOut`."""
    today = dt.datetime.now(dt.UTC).date()
    start = today - dt.timedelta(days=PROBE_WINDOW_DAYS)
    try:
        series = source.fetch(spec, start=start, end=today)
    except SourceError as exc:
        return KeyTestOut(provider=provider, ok=False, message=redact(str(exc)))
    return KeyTestOut(
        provider=provider,
        ok=True,
        message=(
            f"{provider} accepted the stored key: "
            f"{len(series.points)} observations via {series.source}"
        ),
    )


def _probe_spec(request: Request, provider: str) -> SeriesSpec:
    """Return the spec a keyed probe should fetch for ``provider``.

    A registry entry that carries a symbol for the provider is used first, so the probe asks about a
    market the app actually tracks the moment one exists. Today no entry lists ``fred`` (plan R11),
    so the fallback is :data:`PROBE_FRED_SYMBOL` under a spec id that names what it is; a provider
    with neither a registry symbol nor a fallback cannot be probed, and that is a fact about the
    vocabulary rather than about the key.

    The fallback spec is constructed here rather than in the registry because it is not a market
    the app tracks: adding it to ``registry.yaml`` would seed a series, list it in the rail and
    ingest it, which is a phase 2 decision this milestone does not own.
    """
    registry: Registry = request.app.state.registry
    for entry in registry.entries:
        symbol = entry.spec.symbols.get(provider)
        if symbol is not None:
            return entry.spec
    return SeriesSpec(
        id=f"key_probe_{provider}",
        name=f"{provider} key probe",
        asset_class="rate",
        measure="price",
        currency="USD",
        symbols={provider: PROBE_FRED_SYMBOL},
        basis_hint="price",
    )


def _injected_source(request: Request, provider: str) -> Source | None:
    """Return the source an app was built with for ``provider``, or ``None`` when it built none.

    ``create_app`` records its ``sources`` keyword on ``app.state`` since M2 and does not consume it
    (M7 does). Reading it here is what makes a fake provider injectable in a test without changing
    ``create_app``'s signature — see the module docstring.
    """
    sources: Mapping[str, Source] | None = request.app.state.sources
    if sources is None:
        return None
    return sources.get(provider)


def key_usage(registry: Registry, providers: Iterable[str]) -> dict[str, list[str]]:
    """Map each provider to the registry ids whose priority list names it, in registry order.

    The registry walk lives here rather than in :mod:`app.keystore` so that module keeps knowing
    only about keys (its docstring says so), and so this answer is computed from the registry the
    app was built with rather than from a default one. Exported because ``/api/settings``'s key
    block needs exactly this answer, and two spellings of "which markets use this provider" is the
    drift plan D13 is about.
    """
    return {
        name: [entry.id for entry in registry.entries if name in entry.priority]
        for name in sorted(set(providers))
    }


def _masked(record: KeyRecord) -> MaskedKeyOut:
    """Map a store record onto the wire model, which has no field for the key."""
    return MaskedKeyOut(
        provider=record.provider,
        mask=record.mask,
        added_at=record.added_at,
        used_by=list(record.used_by),
    )


def _database_path(conn: sqlite3.Connection) -> Path:
    """Return the file this connection is writing, for :func:`app.keystore.restrict_permissions`.

    ``PRAGMA database_list`` rather than ``app.state.db_path`` because the write routes connect
    to the file themselves: the path this locks is the path that was just written, which is a fact
    about the connection rather than a claim about the app's configuration.
    """
    row = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'main'").fetchone()
    if row is None or not str(row[0]):
        raise RuntimeError("the key write ran against a database with no file on disk")
    return Path(str(row[0]))


def _has_provider_key_table(conn: sqlite3.Connection) -> bool:
    """Return whether this database has the schema-version-3 ``provider_key`` table."""
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name = 'provider_key'"
    ).fetchone()
    return row is not None and int(row["n"]) == 1
