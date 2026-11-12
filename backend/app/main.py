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
  ``today``, the TTL and the ``max_seconds`` deadline deterministic — and the startup check's (M8).
  ``refresh_on_startup`` remains M8's: accepted and recorded, not consumed here.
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
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable, Mapping
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.analysis.reference import ReferenceDataError
from app.analysis.series import NotAnalysable
from app.api.cache import AnalysisCache
from app.api.deps import UnknownSeries
from app.api.health import router as health_router
from app.api.keys import router as keys_router
from app.api.markets import router as markets_router
from app.api.refresh import RefreshRunner
from app.api.refresh import router as refresh_router
from app.api.rules import router as rules_router
from app.api.series import router as series_router
from app.api.settings import router as settings_router
from app.config import FRONTEND_DIST, settings
from app.ingest.registry import Registry, load_registry
from app.redaction import HTTPX_LOGGER, redact
from app.redaction import install as install_redaction
from app.sources.base import Source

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
      is M8's alone: accepted and recorded, not consumed here.
    """
    application = FastAPI(title="Market Analysis", version="0.1.0")
    application.state.registry = load_registry() if registry is None else registry
    application.state.db_path = settings.db_path if db_path is None else db_path
    application.state.offline = settings.offline
    application.state.sources = sources
    application.state.refresh_on_startup = refresh_on_startup
    application.state.now = now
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
    application.include_router(settings_router)
    application.include_router(keys_router)
    application.include_router(health_router)
    # ``/api/refresh/latest`` is declared before ``/api/refresh/{run_id}`` inside that module,
    # because Starlette matches path segments positionally; including the router here keeps the two
    # adjacent.
    application.include_router(refresh_router)
    _mount_frontend(application, FRONTEND_DIST if frontend_dist is None else frontend_dist)
    return application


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
