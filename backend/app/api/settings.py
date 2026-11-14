"""The settings routes: the read payload, the two threshold writes, and the backtest defaults.

Four routes: ``GET /api/settings``, ``PUT /api/settings/thresholds``,
``POST /api/settings/thresholds/reset`` and ``PUT /api/settings/backtest``. The masked key routes
§4.1 lists under the same noun are M6's, and this module is where they will land beside these — one
router, one settings noun.

Five decisions shape what is here:

1. **The read route is a mapping job, not a design job.**
   :class:`~app.api.schemas.SettingsResponse` and its four blocks already exist, built by M1 from
   the analysis layer's own constants. This route fills them: the refresh policy from
   :mod:`app.config`, the crash defaults from :mod:`app.analysis.episodes`, the backtest terms from
   :class:`~app.analysis.backtest.BacktestAssumptions`, the thresholds from
   :func:`~app.analysis.rules.resolve_thresholds`. Nothing here restates a default, so a settings
   screen cannot show a number the analysis layer does not use.

   **The backtest block is built from an explicit**
   :class:`~app.analysis.backtest.BacktestAssumptions` rather than from defaults on the response
   model, which is why that model has none
   (:meth:`~app.api.schemas.BacktestAssumptionsOut.from_assumptions` is the only constructor): an
   echoed block must be the terms a run applied, and the honest no-cost terms are the analysis
   layer's to state. A *default* block — the crash thresholds — is exactly what
   :class:`~app.api.schemas.CrashDefaultsOut` is for, and there it takes its own defaults.

   That block is now **stored-or-default** rather than the analysis layer's terms every time
   (M4): :func:`_stored_assumptions` returns one whole ``BacktestAssumptions`` either way, built
   from the stored row when there is one and from ``BacktestAssumptions()`` when there is not, so
   this route still never restates a default itself — and never builds the block from the response
   model's field defaults, which would let a stored term and an echoed one disagree.

2. **A write is the CLI's validate-then-persist, with a JSON body where ``NAME=VALUE`` was.** The
   order is the milestone: read what is stored for the target scope, build the candidate set,
   resolve **the whole set** through :func:`~app.analysis.rules.resolve_thresholds` as the gate, and
   only then call :func:`~app.ingest.store.upsert_rule_threshold` per name. That is
   :func:`~app.analysis.cli._apply_threshold_sets`' order exactly, and it is why a refused weight
   total or a non-monotone band cut can never reach the table: the refusal happens while the
   candidate is still a local mapping. The refusal is the analysis layer's own ``ValueError``, which
   M2's handler turns into a 422 carrying its message — so the API and the CLI refuse the same
   things with the same words.

   **A global edit is also checked against every market's stored overrides** (see
   :func:`_refuse_stranding`). The gate above resolves the scope being written; a global write also
   changes the resolved set of every market that stores an override of its own, and one of those can
   stop resolving — a market holding ``pace_cut_3 = 0.5`` while someone sets the global
   ``pace_cut_2 = 0.6`` leaves that market's page a 422 until it is reset. Since the whole point of
   this milestone is that a refused edit never reaches the table, the check covers every scope the
   write touches rather than the one it names. It is the one place this module does more than the
   milestone sentence says, and the reason is stated here rather than left to be discovered.

3. **The writes read the real file, never the in-memory stand-in.**
   :func:`app.api.deps.get_connection` answers a missing or schema-less database with a
   schema-initialised *in-memory* one, which is honest for a read and silently wrong for a write: a
   ``PUT`` on a bare checkout would answer 200 with every source reading ``global`` while the row
   vanished with the connection. So the write routes depend on a write connection instead, which
   refuses a database it cannot write to with a 409 naming the fix. There are **two** of them,
   because the two surfaces write different tables: :func:`write_connection` probes
   ``rule_threshold`` for the threshold routes, and :func:`setting_write_connection` probes
   ``app_setting`` for the backtest defaults. Reusing the first for the second would pass a v3
   database through its gate — a v3 file *has* ``rule_threshold`` — and then raise
   ``OperationalError: no such table: app_setting`` from the upsert, i.e. a 500 where a 409 belongs.
   Neither dependency calls ``init_db``: "an API request never creates or migrates a schema" is a
   documented invariant of the read dependency, and the CLI's write path is what owns migration. The
   visible difference from ``make rules`` — a refused write where the CLI would have created the
   table — is deliberate and is the 409's message.

4. **Every response carries every threshold's resolved value and its source.** A write answers with
   the *re-read* set, not the candidate it just validated: re-reading is what makes "the state it
   left behind" a fact about the database rather than a claim about the request, and it is the same
   choice the CLI's ``thresholds`` command makes when it prints the resolved table after a reset.

5. **``market`` is the scope selector and ``None`` means global.** One spelling across the read and
   the two threshold writes, so the settings screen's URL round-trips: ``?market=sp500`` scopes a
   read, a write and a reset to that market's override, and its absence is the global scope. A reset
   with no market deletes every row, global and per-market alike ("reset to defaults in one click");
   a reset *with* a market forgets only that market's rows, so it falls back to the global values
   rather than to the module defaults. Those are two different questions and
   ``reset_rule_thresholds``' own docstring distinguishes them.

   The backtest defaults take no scope: the terms are global, unlike a threshold, so
   ``PUT /api/settings/backtest`` has no ``?market=`` and stores one row for the whole
   installation.

**The refusals this module raises itself are the app's rather than the analysis layer's**, all as
``HTTPException``. The threshold half has three, all 409s: the database a write needs does not exist
or predates the ``rule_threshold`` table (:func:`write_connection`); a market this request targets
has no ingested ``series`` row, so the foreign key would refuse it; and a global edit that would
strand a market's overrides (:func:`_refuse_stranding`). The backtest half has two: the database is
missing or predates the ``app_setting`` table (:func:`setting_write_connection`), and a stored row
this module cannot read as terms (:func:`_stored_assumptions`). ``HTTPException`` rather than a new
domain exception because it produces the same ``{"detail": ...}`` body M2's four handlers produce,
needs no registration in ``_register_handlers``, and ``_mount_frontend`` already raises one — a
fifth exception class for refusals about *state* (not about the vocabulary, which stays
``ValueError``) would be a distinction nothing else in the API draws.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.analysis.backtest import BacktestAssumptions
from app.analysis.rules import ThresholdScope, resolve_thresholds, validate_threshold
from app.api.cache import AnalysisCache, get_cache
from app.api.deps import get_connection, get_offline, get_registry, require_entry
from app.api.keys import key_usage
from app.api.schemas import (
    BacktestAssumptionsOut,
    BacktestDefaultsOut,
    CrashDefaultsOut,
    FiniteQueryFloat,
    MaskedKeyOut,
    RefreshPolicyOut,
    SettingsResponse,
    ThresholdsOut,
    ThresholdsResetOut,
    ThresholdsWrittenOut,
)
from app.config import settings
from app.db import connect
from app.ingest import store
from app.ingest.registry import Registry
from app.keystore import masked_records
from app.sources import KEYED_SOURCE_NAMES

router = APIRouter(prefix="/api")

# A number arriving in a JSON **body**, which is a different thing from a query string. ``strict``
# because pydantic's lax mode coerces JSON ``true`` to ``1.0``, and that would make
# ``validate_threshold``'s explicit bool refusal (``rules`` clause 3) unreachable through the API: a
# ``true`` for ``pace_slope`` or ``urgency_crash`` would be accepted as a slope of one, exactly the
# silent re-weighting that refusal exists to stop. A JSON integer is still accepted under ``strict``
# (``2`` is a legal weight), so the cost is a *string* being refused — which is right for a body:
# the CLI's ``NAME=VALUE`` spelling is the one place a threshold arrives as text, and a client that
# sends ``"0.2"`` has a bug worth naming rather than a number worth guessing at.
ThresholdValue = Annotated[FiniteQueryFloat, Field(strict=True)]

# The ``app_setting`` key the backtest defaults live under, and the six numeric names a stored value
# carries. One spelling here rather than a literal at each use: a rename would otherwise have to be
# found in the reader, the writer, the refusal and four tests, and a mismatched pair would read as
# "nothing is stored" rather than fail. ``fill`` is the seventh term and is a ``Literal``, so it is
# spelled where it is needed rather than listed here.
BACKTEST_SETTING_KEY = "backtest"

BACKTEST_TERM_NAMES: tuple[str, ...] = (
    "monthly_amount",
    "lump_sum_amount",
    "fee_rate",
    "slippage_rate",
    "tax_rate",
    "cash_return",
)


class ThresholdsIn(BaseModel):
    """The body of a threshold write: one or more names, each with the value to store.

    ``values`` is keyed by plain ``str`` rather than by
    :data:`~app.analysis.rules.RuleThresholdName` on purpose. Pinning the vocabulary through a
    ``Literal`` would answer a typo with pydantic's ``literal_error`` and a truncated list of
    allowed values; leaving the key a ``str`` hands it to
    :func:`~app.analysis.rules.validate_threshold`, whose refusal names the whole 21-name
    vocabulary — the same sentence the CLI gives a mistyped ``--set`` (``rules`` clause 7), in the
    app's ``{"detail": ...}`` shape.

    ``min_length=1`` because an empty write is not a no-op a caller meant: it is a body built from a
    form that lost its values, and answering 200 with ``written: 0`` would hide that.

    ``extra="forbid"`` is the stance every model in :mod:`app.api.schemas` takes — a field this
    model does not have is a typo, and dropping it silently would answer a question nobody asked.
    """

    model_config = ConfigDict(extra="forbid")

    values: dict[str, ThresholdValue] = Field(min_length=1)


class BacktestDefaultsIn(BaseModel):
    """The body of a backtest-defaults write: the terms to change, each optional.

    **The write is a partial overlay**, the same shape ``PUT /api/settings/thresholds`` has: a name
    that is absent is left alone, and a name that is present is applied over what is stored. Two
    reasons for that rather than a whole-record replace. A screen that sent all seven fields would
    have to have read them first, so a stale screen could clobber a term it never showed; and the
    sibling write is already partial, so one settings surface with two different body conventions
    would be the drift a client gets wrong once and distrusts afterwards.

    The counter-reading — "``PUT`` means replace" — is real, and the reason it is not chosen is that
    the seven terms are *stored* state rather than a submitted record: omitting ``fee_rate`` is not
    "no fee", it is "you did not tell me". A caller who wants the defaults back writes them back
    explicitly.

    Every float field is :data:`ThresholdValue` — :data:`~app.api.schemas.FiniteQueryFloat` under
    ``strict=True`` — for that alias' own reason: pydantic's lax mode turns JSON ``true`` into
    ``1.0``, which would let ``fee_rate: true`` reach the table as a full fee and make
    :class:`~app.analysis.backtest.BacktestAssumptions`' explicit bool refusal unreachable through
    this route. ``fill`` is a ``Literal``, which refuses a typo itself — the same choice
    :class:`~app.api.rules.BacktestIn` makes, and it means that record's ``fill`` refusal is
    unreachable here, as it already is there.

    ``extra="forbid"`` and the empty-body refusal follow :class:`ThresholdsIn`: a field this model
    does not have is a typo, and an empty body is a form that lost its values rather than a no-op
    worth answering 200 to.
    """

    model_config = ConfigDict(extra="forbid")

    monthly_amount: ThresholdValue | None = None
    lump_sum_amount: ThresholdValue | None = None
    fee_rate: ThresholdValue | None = None
    slippage_rate: ThresholdValue | None = None
    tax_rate: ThresholdValue | None = None
    cash_return: ThresholdValue | None = None
    fill: Literal["daily_close"] | None = None

    @model_validator(mode="after")
    def _check_body(self) -> Self:
        """Refuse an empty body and an explicitly null term.

        An explicit ``null`` is refused with this model's own sentence rather than silently ignored,
        because ``{"fee_rate": null}`` and ``{}`` are different questions: the first asked for a
        term to be cleared, and :class:`~app.analysis.backtest.BacktestAssumptions` has no null term
        to clear it to. ``exclude_unset`` is what tells the two apart — a field left out is unset, a
        field sent as ``null`` is set to ``None``.
        """
        submitted = self.submitted()
        if not submitted:
            raise ValueError(
                "a backtest-defaults write must name at least one term; an empty body is a form "
                "that lost its values, not a request to change nothing"
            )
        nulled = sorted(name for name, value in submitted.items() if value is None)
        if nulled:
            raise ValueError(
                f"{', '.join(nulled)} may not be null: a backtest term has no null value, and a "
                "term is left unchanged by omitting it rather than by sending null"
            )
        return self

    def submitted(self) -> dict[str, Any]:
        """Return the names this body actually carried, in field order.

        ``exclude_unset`` is the distinction the overlay rests on: a term the caller omitted must
        not be written at all, while a term the caller sent is written even when its value happens
        to equal the current one.
        """
        return self.model_dump(exclude_unset=True)

    def to_assumptions(self, stored: BacktestAssumptions) -> tuple[BacktestAssumptions, int]:
        """Overlay this body onto ``stored`` and return the whole record with the names submitted.

        **One whole record is built here**, not a merge of values: the returned
        :class:`~app.analysis.backtest.BacktestAssumptions` validates all seven terms together, so a
        submitted part that only conflicts with a *stored* one is refused exactly as it would be if
        the caller had sent the merged set. Its ``ValueError`` is deliberately allowed to escape —
        M2's handler turns it into a 422 carrying the analysis layer's own sentence, which is the
        milestone's claim about a refused term.

        The count is the number of names the body carried, which is what
        :attr:`~app.api.schemas.BacktestDefaultsOut.written` reports.
        """
        submitted = self.submitted()
        merged: dict[str, Any] = {
            name: submitted.get(name, getattr(stored, name))
            for name in (*BACKTEST_TERM_NAMES, "fill")
        }
        return BacktestAssumptions(**merged), len(submitted)


def write_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Yield a connection to a database a threshold write can actually persist into.

    Deliberately *not* :func:`~app.api.deps.get_connection`, whose in-memory fallback is right for a
    read and a lie for a write (module docstring, decision 3). Two states are refused with a 409
    that names the fix:

    * the file does not exist — nothing has been ingested, so there is nowhere to write;
    * the file exists but has no ``rule_threshold`` table — a database from before phase 4, which
      ``make ingest`` (or ``make rules``, whose write path owns migration) migrates.

    A file that exists and cannot be *opened* is not caught: a corrupt database is a fault and
    should read as one, the same distinction :func:`~app.api.deps._open` and ``health._collect``
    both draw.
    """
    db_path: Path = request.app.state.db_path
    if not db_path.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                f"there is no database at {db_path}, so there is nowhere to write a threshold; "
                "run `make ingest` first"
            ),
        )
    connection = connect(db_path)
    try:
        if not store.has_rule_threshold_table(connection):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"the database at {db_path} has no rule_threshold table (it predates stored "
                    "thresholds); run `make ingest` or `make rules` to migrate it"
                ),
            )
        yield connection
    finally:
        connection.close()


def setting_write_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Yield a connection to a database a backtest-defaults write can persist into.

    The same idea as :func:`write_connection` for a different table (module docstring, decision 3),
    and deliberately a second dependency rather than a reuse of the first. ``write_connection``
    probes ``rule_threshold``, which a **v3** database has: a v3 file would pass its gate and then
    fail inside :func:`~app.ingest.store.upsert_setting` with
    ``OperationalError: no such table: app_setting`` — a 500 where the honest answer is a 409 naming
    the fix. Two states are refused here:

    * the file does not exist — nothing has been ingested, so there is nowhere to store the terms;
    * the file exists but has no ``app_setting`` table — a database from before schema version 4,
      which ``make ingest`` migrates.

    A file that exists and cannot be *opened* is not caught, for :func:`write_connection`'s reason,
    and nothing here calls ``init_db``: an API request never creates or migrates a schema.
    """
    db_path: Path = request.app.state.db_path
    if not db_path.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                f"there is no database at {db_path}, so there is nowhere to store the backtest "
                "defaults; run `make ingest` first"
            ),
        )
    connection = connect(db_path)
    try:
        if not store.has_app_setting_table(connection):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"the database at {db_path} has no app_setting table (it predates stored "
                    "settings); run `make ingest` to migrate it"
                ),
            )
        yield connection
    finally:
        connection.close()


def market_scope(
    registry: Annotated[Registry, Depends(get_registry)],
    market: Annotated[str | None, Query()] = None,
) -> str | None:
    """Return the ``?market=`` scope, refusing an unknown slug with the existing 404.

    A dependency rather than two lines in each route body, because of *ordering* rather than
    tidiness: FastAPI resolves a route's dependencies in declaration order, so a slug checked inside
    the body would be answered only after :func:`write_connection` had already refused a missing
    database. An unknown slug is a fact about the request that costs no work to answer
    (:func:`~app.api.deps.require_entry`'s own reasoning), so it has to win over a fact about the
    storage — and declaring this dependency **before** the connection dependency is what makes the
    404 beat the 409 rather than the other way round. ``tests/test_api_settings.py`` pins that
    order from both sides.

    It is the same spelling on all three routes, which is what keeps a settings screen's URL
    round-trippable (module docstring, decision 5).
    """
    if market is not None:
        require_entry(registry, market)
    return market


@router.get("/settings", response_model=SettingsResponse)
def get_settings(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_connection)],
    offline: Annotated[bool, Depends(get_offline)],
    market: Annotated[str | None, Depends(market_scope)],
) -> SettingsResponse:
    """Return refresh policy, crash defaults, backtest terms and every resolved threshold.

    ``?market=<slug>`` resolves the threshold block for that market — its own overrides over the
    global ones — so a screen scoped to one market shows the numbers that market's pages are
    computed with. An unknown slug is the existing 404 naming the registry's ids, refused by
    :func:`market_scope` before any read.

    ``keys`` is the masked key list, the same records ``GET /api/settings/keys`` answers (M6). It
    is filled from the store rather than left empty, so a screen reading this one payload does not
    have to make a second request — and every entry is a mask, because
    :class:`~app.api.schemas.MaskedKeyOut` has no field for a key.

    The read goes through the ordinary connection dependency, whose in-memory fallback is the
    *honest* answer before the first ingest: nothing is stored, so every threshold resolves to its
    default with source ``default``. That is not the claim the write routes refuse to make — a read
    of an absent table reports an absent override, while a write into it would report a stored one
    (module docstring, decision 3).

    The ``backtest`` block is **stored-or-default**: :func:`_stored_assumptions` answers the terms
    ``PUT /api/settings/backtest`` last wrote, and ``BacktestAssumptions()`` when nothing is stored.
    A pre-v4 database is honest here for the same reason a bare one is —
    :func:`~app.ingest.store.read_setting` answers ``None`` for an absent table rather than raising,
    so an old checkout reports the analysis layer's defaults instead of a 500.
    """
    registry: Registry = request.app.state.registry
    return SettingsResponse(
        refresh=_refresh_policy(offline=offline),
        crash_defaults=CrashDefaultsOut(),
        backtest=BacktestAssumptionsOut.from_assumptions(_stored_assumptions(conn)),
        thresholds=_resolved(conn, market),
        keys=[
            MaskedKeyOut(
                provider=record.provider,
                mask=record.mask,
                added_at=record.added_at,
                used_by=list(record.used_by),
            )
            for record in masked_records(conn, used_by=key_usage(registry, KEYED_SOURCE_NAMES))
        ],
    )


@router.put("/settings/thresholds", response_model=ThresholdsWrittenOut)
def put_thresholds(
    body: ThresholdsIn,
    market: Annotated[str | None, Depends(market_scope)],
    registry: Annotated[Registry, Depends(get_registry)],
    conn: Annotated[sqlite3.Connection, Depends(write_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
) -> ThresholdsWrittenOut:
    """Set one or more thresholds in one scope, validating the whole resolved set first.

    The order is the milestone's claim, and it is exactly
    :func:`~app.analysis.cli._apply_threshold_sets`':

    1. read what is stored for this scope (and, for a market write, the global rows it layers on);
    2. overlay the request's names into **the scope being written only** — a global edit must not
       promote a value into a market override, and a market edit must not rewrite a global one;
    3. resolve the candidate set through :func:`~app.analysis.rules.resolve_thresholds`, which is
       the
       gate: per-name kinds, both band-cut orderings and both weight totals are checked here;
    4. only then persist each name, and only then re-read and re-resolve for the response.

    A refusal at step 3 is a 422 with the analysis layer's own message ("the resolved pace weights
    must total 8 ...", "the resolved pace band cuts must be strictly increasing, but ...") and
    **writes nothing** — nothing has been written at that point, which is what makes the refusal
    safe
    to answer and safe to retry. A re-weighting is therefore at least a two-name edit, in one
    request,
    exactly as it is one ``--set`` pair per name in one command.

    A ``market`` edit additionally requires that market's ``series`` row, because
    ``rule_threshold.series_id`` is a foreign key; a market the registry knows but the database has
    never ingested is a 409 naming both facts rather than a 500 from the constraint.

    The cache is invalidated **after** the rows land: a global write changes every market's resolved
    set, so it clears the whole cache; a market write drops that market's entries. The key already
    carries the resolved thresholds, so this is belt-and-braces (``AnalysisCache.invalidate``'s own
    docstring says so) — and it is the call site that docstring reserved for this milestone.
    """
    stored = store.read_rule_thresholds(conn, market)
    candidates: dict[ThresholdScope, dict[str, float]] = {
        "global": dict(stored["global"]),
        "market": dict(stored["market"]),
    }
    scope: ThresholdScope = "global" if market is None else "market"
    for name, value in body.values.items():
        # The one refusal for a name and a value, so a typo is answered with the vocabulary and a
        # value outside its kind with that kind's bound (``rules`` clauses 3 and 7).
        candidates[scope][name] = validate_threshold(name, value)

    # The gate. Everything below assumes every family rule holds on the resolved set.
    resolve_thresholds(candidates["global"], candidates["market"], series_id=market)
    if market is None:
        _refuse_stranding(registry, conn, candidates["global"])

    written = 0
    try:
        for name in body.values:
            store.upsert_rule_threshold(
                conn, series_id=market, name=name, value=candidates[scope][name]
            )
            written += 1
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail=_no_series_row(market)) from exc

    cache.invalidate(market)
    return ThresholdsWrittenOut(
        market=market,
        written=written,
        thresholds=_resolved(conn, market),
    )


@router.post("/settings/thresholds/reset", response_model=ThresholdsResetOut)
def reset_thresholds(
    market: Annotated[str | None, Depends(market_scope)],
    conn: Annotated[sqlite3.Connection, Depends(write_connection)],
    cache: Annotated[AnalysisCache, Depends(get_cache)],
) -> ThresholdsResetOut:
    """Delete stored overrides — every scope, or one market's — and report the state left behind.

    With no ``market`` every row goes, global and per-market alike: "reset to defaults in one
    click",
    after which every threshold reads source ``default``. With a market, only that market's rows go,
    so it falls back to the **global** values rather than to the module defaults. The two answers
    differ in ``removed`` and in the sources, which is exactly what lets a screen refresh without
    guessing.

    A reset with nothing stored answers ``removed: 0`` and 200 — asking for defaults when there are
    no overrides is a request that has already been satisfied, not an error.

    The deletion is not conditional on anything resolving afterwards, so a database whose
    *remaining*
    set does not resolve (a raw edit outside this API) answers the app's 422 naming the offending
    pair after the rows are gone. That is the honest order: the reset did what it said, and
    answering
    200 with a set the analysis layer refuses would leave a database nobody can analyse.
    """
    removed = store.reset_rule_thresholds(conn, series_id=market)
    cache.invalidate(market)
    return ThresholdsResetOut(
        market=market,
        removed=removed,
        thresholds=_resolved(conn, market),
    )


@router.put("/settings/backtest", response_model=BacktestDefaultsOut)
def put_backtest_defaults(
    body: BacktestDefaultsIn,
    conn: Annotated[sqlite3.Connection, Depends(setting_write_connection)],
) -> BacktestDefaultsOut:
    """Store one or more backtest terms, validating the whole merged record first.

    The same order the threshold write uses (module docstring, decision 2), with
    :class:`~app.analysis.backtest.BacktestAssumptions` as the gate instead of
    :func:`~app.analysis.rules.resolve_thresholds`:

    1. read what is stored (nothing stored means the analysis layer's own defaults);
    2. overlay the request's names onto it (``BacktestDefaultsIn.to_assumptions``);
    3. build **one whole** ``BacktestAssumptions``, which validates all seven terms together;
    4. only then persist, and only then re-read for the response.

    A refusal at step 3 is a 422 carrying the analysis layer's own sentence — "no tax is modelled
    (the project's non-goals forbid tax-lot accounting), so tax_rate must be 0.0 …" — and **writes
    nothing**, because nothing has been written at that point. That is what keeps phase 7's D10
    promise ("phase 8 owns persisting defaults") a fact about the database rather than about a
    screen's local state.

    **One stored row holds the whole set.** ``app_setting`` is string in, string out, so the seven
    terms are one JSON object under :data:`BACKTEST_SETTING_KEY`; :func:`~app.ingest.store.
    upsert_setting` opens one transaction, so the write is atomic by construction. Seven rows, one
    per term, would be seven transactions and could half-land — a database with a new fee and an old
    tax rate, which no caller asked for.

    No ``?market=``: these terms are global, unlike a threshold (module docstring, decision 5). No
    cache call either: the analysis cache is keyed by series and resolved thresholds, and no
    backtest reads these terms yet — ``POST /api/markets/{market_id}/backtest`` takes its terms from
    its own body. The stored block reaches the backtest tab because the tab is seeded from
    ``GET /api/settings``, which is the seam phase 7's D10 names.
    """
    assumptions, written = body.to_assumptions(_stored_assumptions(conn))
    store.upsert_setting(conn, key=BACKTEST_SETTING_KEY, value=_terms_json(assumptions))
    return BacktestDefaultsOut(
        written=written,
        backtest=BacktestAssumptionsOut.from_assumptions(_stored_assumptions(conn)),
    )


def _refresh_policy(*, offline: bool) -> RefreshPolicyOut:
    """Map this process' configuration onto the refresh block, field by field.

    Spelled out rather than ``RefreshPolicyOut(**dataclasses.asdict(settings))``: the response
    carries
    :data:`~app.api.schemas.EXCLUDED_SETTINGS_FIELDS`' complement and nothing else, so a knob added
    to
    :class:`~app.config.Settings` has to be *chosen* here. ``tests/test_api_settings.py`` asserts
    the
    two name sets agree, which is what turns that choice into a decision rather than an omission.

    ``offline`` comes from ``app.state`` (the ``get_offline`` dependency) rather than from this
    module's copy of the settings object, so it reports what *this app* was built with — the same
    value ``/api/health`` reports, from the same place.
    """
    return RefreshPolicyOut(
        offline=offline,
        refresh_ttl_hours=settings.refresh_ttl_hours,
        gap_tolerance_days=settings.gap_tolerance_days,
        extreme_move_pct=settings.extreme_move_pct,
        source_min_interval_s=settings.source_min_interval_s,
    )


def _resolved(conn: sqlite3.Connection, market: str | None) -> ThresholdsOut:
    """Read the stored rows for ``market``'s scope and return all 21 resolved values and sources.

    The single read-and-resolve in this module, used by all three threshold routes, so a read, a
    write's answer and a reset's answer cannot resolve differently. The store's reader is the
    v1-safe one: a database without the table resolves every value to its default rather than
    raising (the write routes have already refused that database; the read route reports it
    truthfully).
    """
    stored = store.read_rule_thresholds(conn, market)
    return ThresholdsOut.from_resolved(
        resolve_thresholds(stored["global"], stored["market"], series_id=market)
    )


def _stored_assumptions(conn: sqlite3.Connection) -> BacktestAssumptions:
    """Return the stored backtest terms, or the analysis layer's own when nothing is stored.

    ``None`` from :func:`~app.ingest.store.read_setting` is "nothing stored", which is the answer a
    caller turns into its own default — and here the default *is*
    :class:`~app.analysis.backtest.BacktestAssumptions`', so the module restates no number. A
    pre-v4 database answers ``None`` too, which is why ``GET /api/settings`` can keep the ordinary
    read connection: an old checkout reports the defaults rather than a 500.

    The stored value is one JSON object of the seven terms, read back **by name** rather than by
    ``BacktestAssumptions(**payload)``. Two reasons, both about what happens after this milestone:

    * ``app_setting`` is format-agnostic and unversioned — an **unknown** key is ignored, with the
      comment below, because a term renamed or dropped in a later phase must not make
      ``/api/settings`` unreadable. The ignored key simply stops applying.
    * a **missing** name falls back to that field's default, which is exactly what "falling back to
      the analysis layer's defaults" already means for the whole block.

    A present-but-unusable known name is refused with a 409 rather than a 500 or a quiet default: a
    ``"monthly_amount": "abc"`` row would otherwise raise ``TypeError``/``ValidationError`` out of
    the constructor (the former not even a ``ValueError``, so M2's handler would not catch it), or —
    worse — be silently replaced by a default so a screen showed terms the database does not hold.
    :func:`~app.ingest.store.read_user_series`' docstring refuses that hiding for the same reason. A
    409 rather than a 422 follows this module's split: it is a fact about *state*, not about the
    vocabulary a caller submitted.
    """
    raw = store.read_setting(conn, BACKTEST_SETTING_KEY)
    if raw is None:
        return BacktestAssumptions()
    try:
        payload: object = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"the stored {BACKTEST_SETTING_KEY} setting is not valid JSON ({exc.msg}); rewrite "
                "it with PUT /api/settings/backtest"
            ),
        ) from exc
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=409,
            detail=(
                f"the stored {BACKTEST_SETTING_KEY} setting is not a JSON object; rewrite it with "
                "PUT /api/settings/backtest"
            ),
        )
    # An unknown name is ignored rather than refused: a term this phase does not know about is one a
    # later phase renamed or dropped, and refusing it would brick the read for a database that is
    # merely newer than this code.
    terms: dict[str, object] = {str(name): value for name, value in payload.items()}
    defaults = BacktestAssumptions()
    known: dict[str, Any] = {}
    for name in BACKTEST_TERM_NAMES:
        known[name] = terms.get(name, getattr(defaults, name))
    known["fill"] = terms.get("fill", defaults.fill)
    try:
        return BacktestAssumptions(**known)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"the stored {BACKTEST_SETTING_KEY} setting holds a term this project will not "
                f"model: {exc}; rewrite it with PUT /api/settings/backtest"
            ),
        ) from exc


def _terms_json(assumptions: BacktestAssumptions) -> str:
    """Return the seven terms as the one JSON object :func:`_stored_assumptions` reads back.

    Written by name, in the record's own field order, rather than with ``dataclasses.asdict``: the
    shape stored is this module's decision (``store.upsert_setting`` is deliberately format-agnostic
    and has no opinion), so adding a field to the record should not silently change what is stored
    without a reader that understands it. Every value is a ``float`` already, so ``json.dumps``
    round-trips it exactly — ``0.0015`` comes back as ``0.0015``, which a test pins.
    """
    return json.dumps({name: getattr(assumptions, name) for name in (*BACKTEST_TERM_NAMES, "fill")})


def _no_series_row(market: str | None) -> str:
    """Return the 409 text for an override whose market has no ``series`` row to hang from."""
    return (
        f"cannot store an override for {market!r}: the database has no ingested series by that id, "
        "and a stored override must belong to one — run "
        f'`make ingest INGEST_FLAGS="--only {market}"` first'
    )


def _refuse_stranding(
    registry: Registry,
    conn: sqlite3.Connection,
    candidate_global: Mapping[str, float],
) -> None:
    """Refuse a global edit that would leave a market's stored overrides unresolvable.

    A global write changes the resolved set of *every* market, including the ones whose rows this
    request does not touch: a value that resolves globally can push a market's own override out of
    order against it. One market holding ``pace_cut_3 = 0.5`` while someone sets the global
    ``pace_cut_2 = 0.6`` resolves fine for the global scope alone and leaves that market's page a
    422
    for good — the edit is stored, and the only way out is a reset nobody was told about.

    So each market that stores any override is resolved against the candidate global set *before*
    anything is written, and the first one that fails stops the edit with a 409 naming that market,
    the reason and the fix. Twenty-one indexed reads (about 10 ms) is the cost, and only markets
    with
    stored overrides are resolved at all.

    A market whose overrides were *already* unresolvable is refused too, and that is deliberate
    rather
    than sloppy: the message names the market and the pair, so a person is told about a database
    that
    was already broken instead of silently widening the damage.
    """
    for series_id in registry.ids:
        overrides = store.read_rule_thresholds(conn, series_id)["market"]
        if not overrides:
            continue
        try:
            resolve_thresholds(candidate_global, overrides, series_id=series_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"this global edit would leave {series_id!r} unresolvable: {exc}. Reset that "
                    f"market's overrides first "
                    f"(POST /api/settings/thresholds/reset?market={series_id}), or choose a value "
                    "that keeps its set in order"
                ),
            ) from exc
