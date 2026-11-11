"""Health endpoint used to prove the API process is up."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api")


@router.get("/health")
def health() -> dict[str, str]:
    """Return a fixed OK payload."""
    return {"status": "ok"}
