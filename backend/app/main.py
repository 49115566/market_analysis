"""FastAPI application entry point: the API and the built frontend in one process.

``create_app`` takes every piece of wiring as a keyword with a default, so ``create_app()`` and
``create_app(frontend_dist=dist)`` keep meaning what they meant and a test can build an app around a
thrown-away database without patching anything. ``frontend_dist`` stays **first** on purpose: the
five call sites in ``tests/test_static.py`` pass it positionally, and keeping the position is what
leaves that file's wiring assertions alone.

* ``sources`` is consumed by the key-test route (M6) and by the refresh trigger (M7), whose knob it
  was recorded for. Storing it on ``app.state`` means neither had to change this signature, and
  *constructing* nothing here matters: ``build_sources`` needs an HTTP client, and building one at
  app-creation time would make importing this module a network-shaped action.
* ``now`` is the refresh trigger's clock (M7) — the one ``run_refresh`` is given, so a test can make
  ``today``, the TTL and the ``max_seconds`` deadline deterministic — and the startup check's (M8),
  which reads it for the ``today`` the staleness report is measured against.
* ``refresh_on_startup`` is M8's, and it is a knob with a default that cannot surprise a test run:
  it starts a background refresh only when it was passed **and** the startup staleness report says
  a series is behind **and** this process is not offline. ``False`` here means the hook still
  computes and stores the report; it just never reaches for a source.
* ``refresh_runner`` is the one-run-at-a-time lock and the live run it guards, built per app for the
  same reason ``analysis_cache`` is: two apps over two databases are two deployments, and a run
  started through one must not block a run started through the other.

The four refusal handlers are registered here, in one place, because they are a property of the app
rather than of any route:

====================  ======  =====================================================
raised                status  why that status
====================  ======  =====================================================
``UnknownSeries``     404     the path named a slug the registry does not hold
``NotAnalysable``     409     the series exists but must not go through price maths
``ReferenceDataError`` 422    the request asked for reference data that is unusable
``ValueError``        422     every refused view setting, and the house base class
====================  ======  =====================================================

The order they are registered in is the order Starlette resolves them — it walks
``type(exc).__mro__`` and takes the first match — so the three narrow classes win over
``ValueError`` even though all three subclass it. ``tests/test_api_markets.py`` pins that
precedence rather than leaving it to a reading of Starlette's source.

``ValueError → 422`` is a wide net, and it is what plan R16 asks for: every refusal the analysis
layer makes is a ``ValueError`` subclass, and none of them is a server fault. The cost is that a
genuine bug raising a bare ``ValueError`` answers 422 instead of 500; the three narrower handlers
are what keeps the interesting cases off that path.

Every handler returns ``{"detail": ...}`` and nothing else — never a traceback, never the request
body. That is the shape M6's no-key-leak work leans on (plan §2.2), which is why the handlers read
the exception's message and nothing else about it.

**Six registrations, not four, and the extra two are M6's leak fixes.** A fifth handler answers
:class:`~fastapi.exceptions.RequestValidationError` with ``loc``/``msg``/``type`` and **never**
``input`` (plan D6, §6 V2): the default handler echoes the offending input, and when the
offending field is a *sibling* of the key, that input is the whole request body — the key
included, returned to the browser with no logging configuration involved. The sixth is not an
exception handler at all: the ``httpx`` logger is pinned to ``WARNING`` here, at app
construction, because §2.1 proves its ``INFO`` access line carries the full URL including the
query string, and :func:`app.redaction.install` puts the belt over every log record for the
loggers this codebase does not own.

**The startup staleness check (M8) is a ``lifespan`` hook, and it is deliberately inert by
default.** :func:`_lifespan` computes :func:`app.staleness.staleness_report_at` once, stores it on
``app.state.staleness``, and starts a background refresh only when *all three* of plan D9's
conditions hold: the report says a landed series is behind, ``refresh_on_startup`` was passed, and
this process is not offline. Three consequences worth stating rather than discovering:

* **A plain ``TestClient`` runs no lifespan at all** (plan §2.6), so every existing test — including
  the five static ones — keeps seeing ``app.state.staleness is None`` and can never trip a network
  call from this hook. That fact is load-bearing twice over: it is why the default cannot regress an
  existing test, and why a test of the hook must use the context-manager client to mean anything
  (``tests/test_api_staleness.py`` does exactly that, and pins the plain form's inertness).
* **A startup run and a ``POST /api/refresh`` share M7's one-run lock**, so the POST answers 409
  naming the startup run's id while it holds the claim. That is the lock working, not a bug.
* **"Never landed" is not stale** (:mod:`app.staleness` states why), so ``refresh_on_startup=True``
  on a bare checkout starts nothing: the first seed stays an explicit ``POST /api/refresh`` or
  ``make ingest``. ``make run`` therefore leaves the knob at its default ``False`` — plan Q3's
  "on in ``make run``" needs a ``Settings`` key this milestone does not own.

A corrupt database must not stop the app booting, so :func:`_startup_staleness` catches
``sqlite3.Error`` and leaves ``app.state.staleness`` at ``None``; ``/api/health`` stays the surface
that reports a database it cannot read.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.analysis.reference import ReferenceDataError
from app.analysis.series import NotAnalysable
from app.api.cache import AnalysisCache
from app.api.compare import router as compare_router
from app.api.deps import UnknownSeries
from app.api.health import router as health_router
from app.api.keys import router as keys_router
from app.api.markets import router as markets_router
from app.api.peaks import router as peaks_router
from app.api.refresh import RefreshRunner, RefreshSettings, _run_target
from app.api.refresh import router as refresh_router
from app.api.rules import router as rules_router
from app.api.series import router as series_router
from app.api.settings import router as settings_router
from app.config import FRONTEND_DIST, settings
from app.db import connect
from app.ingest.refresh import DEFAULT_MAX_SECONDS, utc_now
from app.ingest.registry import Registry, RegistryError, load_registry
from app.redaction import HTTPX_LOGGER, redact
from app.redaction import install as install_redaction
from app.sources.base import Source
from app.staleness import staleness_report_at

__all__ = ["create_app"]

# The level the ``httpx`` logger is pinned to. ``WARNING`` is also the root default, which is the
# point: this line changes nothing today and is what keeps a future
# ``logging.basicConfig(level=INFO)`` or ``uvicorn --log-level info`` from printing every keyed
# request's URL (plan §2.1, D7).
HTTPX_LOG_LEVEL = logging.WARNING


def create_app(
    frontend_dist: Path | None = None,
    *,
    db_path: Path | None = None,
    registry: Registry | None = None,
    sources: Mapping[str, Source] | None = None,
    refresh_on_startup: bool = False,
    now: Callable[[], dt.datetime] | None = None,
) -> FastAPI:
    """Build the app: API routes first, then the frontend shell if it was built.

    Everything the routes need is resolved **once**, here, and stored on ``application.state``:

    * ``registry`` — loaded lazily when not passed, so a broken registry fails at startup rather
      than on the first request that happens to need it.
    * ``db_path`` — the effective path, defaulting to :data:`app.config.settings`' ``db_path``.
      ``app.api.deps`` opens it per request and never creates it.
    * ``offline`` — from settings, so ``/api/health`` can say whether this process may fetch at all.
    * ``sources`` — the mapping the key-test route asks for a provider's adapter and the refresh
      trigger (M7) drives; recorded here because constructing one needs an HTTP client, and doing
      that at app-creation time would make importing this module a network-shaped action.
    * ``now`` — the refresh trigger's clock (M7) and the startup check's (M8).
    ``refresh_on_startup``
      is M8's alone: it decides whether the startup hook may start a background refresh, and it
      defaults to ``False`` so no default-built app reaches for a source.
    * ``staleness`` — ``None`` until the lifespan hook runs, which is what a plain ``TestClient``
      leaves it as (plan §2.6): no hook, no report, and no network call.
    """
    application = FastAPI(title="Market Analysis", version="0.1.0", lifespan=_lifespan)
    application.state.registry = load_registry() if registry is None else registry
    # Whether that registry was the caller's choice or the curated file's. The lifespan hook merges
    # the stored user markets into the curated set only when nothing was passed: an app built around
    # an explicit registry (every test that builds one) must keep exactly the registry it was given,
    # or a test's fixture registry would silently grow the rows of whatever database it was handed.
    application.state.registry_explicit = registry is not None
    application.state.db_path = settings.db_path if db_path is None else db_path
    application.state.offline = settings.offline
    application.state.sources = sources
    application.state.refresh_on_startup = refresh_on_startup
    application.state.now = now
    # The startup check's verdict, filled in by the lifespan hook and never written otherwise.
    application.state.staleness = None
    # One cache per app, so two apps over two databases can never share an entry — see
    # ``app.api.cache.get_cache`` for why a module-level singleton would be wrong.
    application.state.analysis_cache = AnalysisCache()
    # One runner per app for the same reason: it is the one-run-at-a-time lock, and two apps in one
    # process are two deployments that must not block each other.
    application.state.refresh_runner = RefreshRunner()

    # Plan §2.1's two leak fixes, applied to every app this function builds: the logger silenced and
    # the belt installed. Both are idempotent, so building a second app in the same process (every
    # test that builds one) costs one extra filter comparison.
    logging.getLogger(HTTPX_LOGGER).setLevel(HTTPX_LOG_LEVEL)
    install_redaction()

    _register_handlers(application)
    application.include_router(markets_router)
    application.include_router(series_router)
    application.include_router(rules_router)
    application.include_router(peaks_router)
    # The compare route reads no rule thresholds and its payload is uncached (see
    # ``app.api.compare``), so it sits with the analysis family rather than beside the caches.
    application.include_router(compare_router)
    application.include_router(settings_router)
    application.include_router(keys_router)
    application.include_router(health_router)
    # ``/api/refresh/latest`` is declared before ``/api/refresh/{run_id}`` inside that module,
    # because Starlette matches path segments positionally; including the router here keeps the two
    # adjacent.
    application.include_router(refresh_router)
    _mount_frontend(application, FRONTEND_DIST if frontend_dist is None else frontend_dist)
    return application


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Merge the stored markets into the registry, check staleness, then serve.

    The hook is this short on purpose: everything it decides lives in :func:`_startup_registry` and
    :func:`_startup_staleness`, and the ``yield`` is here so the app has a lifespan at all rather
    than to hold anything open. There is no shutdown work — the refresh thread is a daemon that
    owns its own connection — so a run still in flight when the process exits is cut off rather
    than joined, which is the same budget ``run_refresh``'s ``max_seconds`` already assumes.

    Plan §2.6: a plain ``TestClient`` never enters this function, so nothing here can run inside a
    test that did not ask for it. A test that means to exercise the hook has to use the
    context-manager form. That is also what keeps :func:`create_app`'s "building the app opens
    nothing" true: `app = create_app()` runs at import and must not read the default database, so
    the one thing that does read it happens here, once, at the moment the process starts serving.
    """
    _startup_registry(application)
    _startup_staleness(application)
    yield


def _startup_registry(application: FastAPI) -> None:
    """Replace the curated registry with the merged one, so a stored market survives a restart.

    Phase 8's whole add-market promise is that a market a person added is still there next time, and
    the merge that makes that true is
    :func:`~app.ingest.registry.load_registry`'s ``conn=`` argument. Nothing called it at boot
    before this milestone, so a persisted market vanished from the rail on the next start — the
    schema earning nothing.

    **Written here rather than in** :func:`create_app` **for three reasons**, and each one is a fact
    about this app rather than a preference:

    * ``create_app`` documents that building an app opens nothing, and ``app = create_app()`` runs
      at import time. Reading the default database there would make importing this module touch a
      file the repository does not ship.
    * ``tests/test_api_contracts.py`` builds an app against ``settings.db_path`` with no database
      passed; on an ingested checkout that is a real file, so a merge at construction would make
      this module's answer depend on the developer's ``data/`` directory.
    * The hook is where the app already opens the database once (``_startup_staleness`` does, and
      it now sees the merged list, since it runs after this).

    ``registry_explicit`` is the guard: an app built around a registry the caller passed keeps
    exactly that registry. Without it, every test that builds an app around a fixture registry over
    a temp database would find the fixture silently extended by whatever that database stores.

    A database that is absent, unreadable, or holds a row the validators refuse leaves the curated
    registry in place rather than stopping the boot — the same stance :func:`_startup_staleness`
    takes with ``sqlite3.Error``, and plan R2's "a failed reload must not empty the app's market
    list" applied to the boot path. ``/api/health`` remains the surface that reports a database the
    app cannot read.
    """
    if application.state.registry_explicit:
        return
    db_path: Path = application.state.db_path
    if not db_path.exists():
        return
    connection: sqlite3.Connection | None = None
    try:
        connection = connect(db_path)
        application.state.registry = load_registry(conn=connection)
    except (RegistryError, sqlite3.Error):
        # The curated registry stays; a stored row someone hand-edited badly is reported by the
        # write path and by `make ingest`, not by refusing to start the app.
        return
    finally:
        if connection is not None:
            connection.close()


def _startup_staleness(application: FastAPI) -> None:
    """Compute the staleness report, store it, and start one background refresh if it is stale.

    Plan D9's three conditions, all required: the report must name a landed series that is behind,
    ``refresh_on_startup`` must have been passed, and the process must not be offline. Any one of
    them missing means the report is still computed and stored — the check is the milestone's
    content, the auto-refresh is the knob — and no thread is started.

    The thread is started and **not** joined: ``run_refresh`` allows itself up to
    ``DEFAULT_MAX_SECONDS`` (90 s) between series, so joining would turn a throttled source into a
    boot failure. It is a daemon for the same reason, and it opens its own connection because
    SQLite refuses one used off its creating thread (plan §2.7).

    ``sqlite3.Error`` is caught rather than raised: a corrupt database must not stop the app
    booting, and ``/api/health`` is already the surface that reports a file it cannot read. The
    report stays ``None`` in that case, so "the check did not run" is distinguishable from "the
    check ran and found nothing".
    """
    clock: Callable[[], dt.datetime] = (
        utc_now if application.state.now is None else application.state.now
    )
    try:
        report = staleness_report_at(
            application.state.registry,
            application.state.db_path,
            today=clock().date(),
            stale_business_days=settings.gap_tolerance_days,
        )
    except sqlite3.Error:
        application.state.staleness = None
        return
    application.state.staleness = report
    if not report.stale or application.state.offline or not application.state.refresh_on_startup:
        return
    _start_startup_refresh(application, clock=clock)


def _start_startup_refresh(application: FastAPI, *, clock: Callable[[], dt.datetime]) -> None:
    """Claim the app's runner and start one incremental run on a daemon thread.

    ``full=False``/``force=False`` because a startup run is a catch-up, not a re-fetch: the TTL and
    the stored last date decide what is worth asking for, exactly as ``make ingest`` does. ``only``
    is ``None`` — the whole registry is behind or it is not — and ``offline=False`` because the
    caller has already established the process may fetch.

    If another run already holds the lock, ``try_claim`` returns ``None`` and this is a no-op: the
    startup check is a convenience, and refusing to start is the same answer a second ``POST``
    gets, which is why the docstring above records the collision rather than discovering it.
    """
    run = application.state.refresh_runner.try_claim(
        RefreshSettings(
            full=False,
            force=False,
            only=None,
            offline=False,
            max_seconds=DEFAULT_MAX_SECONDS,
        ),
        now=clock,
    )
    if run is None:
        return
    thread = threading.Thread(
        target=_run_target,
        args=(
            run,
            application.state.registry,
            application.state.db_path,
            application.state.analysis_cache,
            application.state.refresh_runner,
        ),
        kwargs={"injected": application.state.sources, "clock": clock},
        name=f"startup-refresh-{id(run):x}",
        daemon=True,
    )
    thread.start()


def _register_handlers(application: FastAPI) -> None:
    """Register the refusal handlers, narrow classes first so MRO resolution picks them.

    Every handler is typed ``(Request, Exception)`` and returns ``str(exc)``: Starlette's registry
    is keyed by class but its typing says the handler takes ``Exception``, so a narrower callable
    reads as incompatible under mypy strict. Nothing here needs the exception's attributes — the
    message is the payload — so no narrowing is required either.

    The validation handler is the one exception, and it is why it is appended here rather than
    written as an inline decorator on the app: a fifth ``add_exception_handler`` call is the same
    registration path as the other four, so "every handler the app has is installed in one function"
    stays true — which is what ``tests/test_api_markets.py``'s registration assertion checks.
    """
    application.add_exception_handler(UnknownSeries, _refusal(404))
    application.add_exception_handler(NotAnalysable, _refusal(409))
    application.add_exception_handler(ReferenceDataError, _refusal(422))
    application.add_exception_handler(ValueError, _refusal(422))
    application.add_exception_handler(RequestValidationError, _validation_refusal)


def _validation_refusal(_request: Request, exc: Exception) -> Response:
    """Answer a pydantic validation failure with ``loc``/``msg``/``type``, and never ``input``.

    Plan §2.2 is the reason this exists: FastAPI's default handler includes the offending
    ``input``, so a key-bearing body with one malformed *sibling* field answers with the entire
    body — the key — in the response. Dropping ``input`` is the whole fix, and it is one line of
    comprehension away from being lost, so the shape is pinned by ``tests/test_api_keys.py``.

    The ``detail`` list is kept exactly as FastAPI shapes it otherwise. Three existing tests
    (``test_api_schemas.py``, ``test_api_markets.py``, ``test_api_series.py``) read
    ``detail[0]["loc"]`` and one reads ``detail[0]["type"]``, so this handler may only *remove* the
    ``input`` key — reformatting it into the app's string-shaped ``{"detail": "..."}`` would break
    the locator those tests exist to prove.

    ``exc`` is typed ``Exception`` because that is what Starlette's registry stores; the cast is
    safe because this handler is registered for exactly one class. A non-dict error entry is
    rendered as-is rather than dropped, so a pydantic change cannot make a 422 silently empty.
    """
    if not isinstance(exc, RequestValidationError):  # pragma: no cover - registration guarantees it
        raise exc
    return JSONResponse(
        status_code=422,
        content={"detail": [_problem(error) for error in exc.errors()]},
    )


def _problem(error: Mapping[str, object]) -> dict[str, object]:
    """Render one pydantic error as ``type``/``loc``/``msg``/``ctx``, with ``input`` removed.

    ``ctx`` is kept when pydantic supplies it because several errors carry the *reason* there (a
    ``literal_error``'s ``expected``, a ``greater_than`` bound) and the locator tests rely on
    ``type``/``loc`` being unchanged.

    Every value in ``ctx`` is coerced to something ``JSONResponse`` can render, which is the one
    thing this handler must not forget. FastAPI's default handler ran the whole error list through
    ``jsonable_encoder``; a validator that raises ``ValueError`` — which is exactly what
    :func:`app.api.schemas._require_finite` does — puts the **exception object** in
    ``ctx["error"]``, and handing that to ``json.dumps`` is a ``TypeError`` in the response
    serialiser, i.e. a 500 on the response to a refusal. ``_json_scalar`` states the coercion
    rather than leaving it to ``jsonable_encoder``'s per-type guesswork.

    Every rendered string is then scrubbed with :func:`app.redaction.redact`: ``ctx`` is the one
    part of an error pydantic composes from validator arguments, and this handler is the last place
    a request value could reach a response.
    """
    rendered: dict[str, object] = {
        key: error[key] for key in ("type", "loc", "msg") if key in error
    }
    context = error.get("ctx")
    if isinstance(context, dict):
        rendered["ctx"] = {str(key): _json_scalar(value) for key, value in context.items()}
    return rendered


def _json_scalar(value: object) -> object:
    """Return ``value`` if JSON can carry it, and its redacted ``str`` otherwise.

    A ``str`` is redacted; ``None``/``bool``/``int``/``float`` pass through untouched so a bound or
    an ``expected`` list stays typed for a client; anything else — a ``ValueError`` from a
    validator, a custom exception class, a Decimal — becomes its own message, which is the part a
    person needs.
    """
    if isinstance(value, str):
        return redact(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_scalar(item) for item in value]
    return redact(str(value))


def _refusal(status: int) -> Callable[[Request, Exception], Response]:
    """Return a handler answering ``status`` with the exception's message, and nothing else.

    A factory rather than four near-identical functions: the only thing that differs between them is
    the status, and spelling the body once is what keeps every refusal free of a traceback and of a
    request echo. Letting exception handlers raise out of here would be the one way to get a
    traceback into a response, so they never do.
    """

    def _handler(_request: Request, exc: Exception) -> Response:
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    return _handler


def _mount_frontend(application: FastAPI, dist: Path) -> None:
    """Serve ``dist/assets`` and fall back to its ``index.html`` for every other path."""
    index_html = dist / "index.html"
    if not index_html.is_file():
        # Nothing built yet: stay API-only so the tiers pass before the first build.
        return

    assets = dist / "assets"
    if assets.is_dir():
        application.mount("/assets", StaticFiles(directory=assets), name="assets")

    # Registered last on purpose: /docs, /openapi.json and /api/* already exist, so the
    # catch-all only sees paths nothing else claimed.
    @application.get("/{full_path:path}", include_in_schema=False)
    def spa_shell(full_path: str) -> FileResponse:
        """Return the shell for any client-side route, but not for API typos."""
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(index_html)


app = create_app()
