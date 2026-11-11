"""Runtime settings, read once from the environment at import time."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_DB_PATH = "data/market.db"
DEFAULT_REFRESH_TTL_HOURS = 24
# Two business days: enough slack that a foreign exchange holiday or a source that lags
# by one session is not reported as stale, small enough to catch a genuinely dead series.
DEFAULT_GAP_TOLERANCE_DAYS = 2
DEFAULT_EXTREME_MOVE_PCT = 25.0
DEFAULT_SOURCE_MIN_INTERVAL_S = 1.0

TRUTHY = frozenset({"1", "true", "yes", "on"})
FALSY = frozenset({"0", "false", "no", "off"})

# backend/app/config.py -> repository root, so the dist path does not depend on the cwd.
REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
DEFAULT_DB_FILE = REPO_ROOT / DEFAULT_DB_PATH


@dataclass(frozen=True)
class Settings:
    """Everything the server and the ingest pipeline read from the environment.

    ``db_path`` anchors the SQLite file; ``offline`` collapses the source priority to the
    bundled dataset; the remaining fields are the tuning knobs for refresh and validation.
    """

    host: str
    port: int
    db_path: Path
    offline: bool
    refresh_ttl_hours: int
    gap_tolerance_days: int
    extreme_move_pct: float
    source_min_interval_s: float


def load_settings() -> Settings:
    """Build settings from the environment, falling back to the local defaults."""
    return Settings(
        host=os.environ.get("HOST", DEFAULT_HOST),
        port=_env_int("PORT", DEFAULT_PORT),
        db_path=_env_path("DB_PATH", DEFAULT_DB_FILE),
        offline=_env_bool("OFFLINE", default=False),
        refresh_ttl_hours=_env_int("REFRESH_TTL_HOURS", DEFAULT_REFRESH_TTL_HOURS),
        gap_tolerance_days=_env_int("GAP_TOLERANCE_DAYS", DEFAULT_GAP_TOLERANCE_DAYS),
        extreme_move_pct=_env_float("EXTREME_MOVE_PCT", DEFAULT_EXTREME_MOVE_PCT),
        source_min_interval_s=_env_float("SOURCE_MIN_INTERVAL_S", DEFAULT_SOURCE_MIN_INTERVAL_S),
    )


def _env_int(name: str, default: int) -> int:
    """Read an integer, naming the variable in the error instead of failing opaquely."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None


def _env_float(name: str, default: float) -> float:
    """Read a float, naming the variable in the error instead of failing opaquely."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def _env_bool(name: str, *, default: bool) -> bool:
    """Read a boolean strictly: ``0``/``false``/``no``/``off`` must not read as true."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    normalised = raw.strip().lower()
    if normalised in TRUTHY:
        return True
    if normalised in FALSY:
        return False
    accepted = ", ".join(sorted(TRUTHY | FALSY))
    raise ValueError(f"{name} must be one of {accepted}, got {raw!r}")


def _env_path(name: str, default: Path) -> Path:
    """Read a path, resolving a relative override against the repo root, not the cwd."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else REPO_ROOT / candidate


settings = load_settings()
