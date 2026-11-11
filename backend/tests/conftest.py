"""Shared fixtures: a throwaway database per test and a hard block on real sockets."""

from __future__ import annotations

import socket
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.ingest.store import upsert_series

PRICE_SERIES_ID = "sp500"


@pytest.fixture(autouse=True)
def _block_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any real socket call fail, unless the test asks for the network by marker.

    Every adapter test drives ``httpx.MockTransport``, and the offline guarantee only means
    something if an accidental request cannot silently succeed. ``TestClient`` and
    ``MockTransport`` never open a socket, so they are unaffected.
    """
    if request.node.get_closest_marker("allow_network") is not None:
        return

    def _blocked(*args: object, **kwargs: object) -> None:
        raise RuntimeError(
            "network access is blocked in tests; use httpx.MockTransport or mark the test "
            "with @pytest.mark.allow_network"
        )

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Return a database path inside the test's own temp directory."""
    return tmp_path / "market.db"


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Yield an initialised connection to a fresh database, closed afterwards.

    Function-scoped because ``tmp_path`` is: a per-test database costs a few milliseconds
    and keeps tests from sharing state.
    """
    connection = connect(db_path)
    try:
        init_db(connection)
        yield connection
    finally:
        connection.close()


@pytest.fixture
def price_series(conn: sqlite3.Connection) -> str:
    """Seed one price series and return its id, for tests that need an FK parent."""
    upsert_series(
        conn,
        series_id=PRICE_SERIES_ID,
        name="S&P 500",
        asset_class="equity",
        measure="price",
        currency="USD",
        basis_hint="price",
    )
    return PRICE_SERIES_ID
