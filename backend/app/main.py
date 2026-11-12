"""FastAPI application entry point: the API and the built frontend in one process.

``create_app`` takes every piece of wiring as a keyword with a default, so ``create_app()`` and
``create_app(frontend_dist=dist)`` keep meaning what they meant and a test can build an app around a
thrown-away database without patching anything. ``frontend_dist`` stays **first** on purpose: the
five call sites in ``tests/test_static.py`` pass it positionally, and keeping the position is what
leaves that file's wiring assertions alone.

Three of the keywords are accepted and recorded but not consumed here, which is a deliberate split
rather than an oversight:

* ``sources`` and ``now`` are the refresh route's (M7) and the startup check's (M8). Storing them on
  ``app.state`` now means neither has to change this signature later, and *constructing* nothing
  here matters: ``build_sources`` needs an HTTP client, and building one at app-creation time would
  make importing this module a network-shaped action.
* ``refresh_on_startup`` is M8's knob, defaulted to ``False`` so no existing test can acquire a
  background fetch by accident — which plan §2.6 makes safe anyway, because a plain ``TestClient``
  never runs the lifespan.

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
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.analysis.reference import ReferenceDataError
from app.analysis.series import NotAnalysable
from app.api.cache import AnalysisCache
from app.api.deps import UnknownSeries
from app.api.health import router as health_router
from app.api.markets import router as markets_router
from app.api.rules import router as rules_router
from app.api.series import router as series_router
from app.api.settings import router as settings_router
from app.config import FRONTEND_DIST, settings
from app.ingest.registry import Registry, load_registry
from app.sources.base import Source

__all__ = ["create_app"]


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
    * ``sources``/``refresh_on_startup``/``now`` — recorded for M7/M8, unused here (see the module
      docstring).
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

    _register_handlers(application)
    application.include_router(markets_router)
    application.include_router(series_router)
    application.include_router(rules_router)
    application.include_router(settings_router)
    application.include_router(health_router)
    _mount_frontend(application, FRONTEND_DIST if frontend_dist is None else frontend_dist)
    return application


def _register_handlers(application: FastAPI) -> None:
    """Register the refusal handlers, narrow classes first so MRO resolution picks them.

    Every handler is typed ``(Request, Exception)`` and returns ``str(exc)``: Starlette's registry
    is keyed by class but its typing says the handler takes ``Exception``, so a narrower callable
    reads as incompatible under mypy strict. Nothing here needs the exception's attributes — the
    message is the payload — so no narrowing is required either.
    """
    application.add_exception_handler(UnknownSeries, _refusal(404))
    application.add_exception_handler(NotAnalysable, _refusal(409))
    application.add_exception_handler(ReferenceDataError, _refusal(422))
    application.add_exception_handler(ValueError, _refusal(422))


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
