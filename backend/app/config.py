"""Runtime settings, read once from the environment at import time."""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


@dataclass(frozen=True)
class Settings:
    """Where the local server listens."""

    host: str
    port: int


def load_settings() -> Settings:
    """Build settings from HOST and PORT, falling back to local defaults."""
    return Settings(
        host=os.environ.get("HOST", DEFAULT_HOST),
        port=int(os.environ.get("PORT", str(DEFAULT_PORT))),
    )


settings = load_settings()
