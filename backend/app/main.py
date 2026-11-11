"""FastAPI application entry point."""

from __future__ import annotations

from fastapi import FastAPI

from app.api.health import router as health_router

app = FastAPI(title="Market Analysis", version="0.1.0")
app.include_router(health_router)
