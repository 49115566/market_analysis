"""FastAPI application entry point: the API and the built frontend in one process."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.health import router as health_router
from app.config import FRONTEND_DIST


def create_app(*, frontend_dist: Path | None = None) -> FastAPI:
    """Build the app: API routes first, then the frontend shell if it was built."""
    application = FastAPI(title="Market Analysis", version="0.1.0")
    application.include_router(health_router)
    _mount_frontend(application, FRONTEND_DIST if frontend_dist is None else frontend_dist)
    return application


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
