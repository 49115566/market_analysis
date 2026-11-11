"""The offline guarantee: with sockets blocked, the whole offline path still passes.

The point of this file is not that offline mode *works* — ``test_offline_mode.py`` covers that.
It is that offline mode cannot be **silently online**. Two things are asserted, and either alone
would be a weaker claim than the plan makes:

* Every socket call raises immediately (the autouse ``conftest`` block, which this file
  deliberately does not opt out of), and a full offline ingest of every registry series still
  passes. If ``BundledSource`` or the refresh loop grew an HTTP dependency, this fails.
* A source that would reach the network is never even consulted. The map handed to
  ``run_refresh`` carries a deliberately broken HTTP adapter beside the bundle; if the narrowing
  in :func:`app.ingest.refresh._available_sources` let it through, the ingest would fail with its
  error rather than the bundle's data.

No marker opts out of the socket block, and nothing here monkeypatches a socket: the guard has to
be the one ``conftest.py`` installs for every test, or it would only prove something about this
file.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.db import connect, init_db
from app.ingest import store
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.sources.base import Point, SeriesSpec, SourceSeries
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

MANIFEST_PATH = DEFAULT_REFERENCE_ROOT / "manifest.json"
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)


def _today() -> dt.date:
    """Return the newest capture date in the bundle, so staleness is pinned, not wall-clock."""
    manifest: dict[str, Any] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    series = manifest["series"]
    return max(dt.date.fromisoformat(entry["last_date"]) for entry in series.values())


class NetworkSource:
    """A source that must never be asked anything: it asserts on every entry point.

    A fake that returned data would not prove narrowing worked, because a passing test would say
    only that the bundle answered first. This one raises on ``supports`` as well as ``fetch``: a
    live adapter is consulted for support before it is fetched, so a check that only guarded
    ``fetch`` would still let a request-building adapter be reached.
    """

    name = "yahoo"

    def __init__(self) -> None:
        """Record that this source was constructed, without doing anything else."""
        self.touched: list[str] = []

    def supports(self, spec: SeriesSpec) -> bool:
        """Fail: an offline run must not even ask this source what it can serve."""
        self.touched.append(f"supports:{spec.id}")
        raise AssertionError(f"offline mode consulted {self.name}.supports({spec.id!r})")

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Fail: an offline run must never fetch from this source."""
        self.touched.append(f"fetch:{spec.id}")
        raise AssertionError(f"offline mode fetched {spec.id!r} from {self.name}")


class SneakyBundled:
    """A bundled-shaped source whose ``fetch`` also fails, to prove *which* bundled answered.

    Used only where a test wants a ``bundled`` entry in the map that is not the real one, so a
    pass cannot come from ``BundledSource`` doing the work.
    """

    name = "bundled"

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim support, so the walk gets as far as ``fetch``."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Answer with one synthetic point, marking which source really served the series."""
        return SourceSeries(
            points=[Point(date=dt.date(2026, 11, 10), close=Decimal(1), adj_close=Decimal(1))],
            source=self.name,
            currency="USD",
            basis="price",
            measure=spec.measure,
            truncated=False,
            fetched_at=NOW,
        )


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the real registry: these tests are about the real offline path, not a stand-in."""
    return load_registry()


def _run(conn: sqlite3.Connection, registry: Registry, sources: dict[str, Any]) -> Any:
    """Run a full offline refresh with the file's clock and pinned reference date."""
    return run_refresh(
        registry,
        sources,
        conn,
        offline=True,
        full=True,
        today=_today(),
        now=lambda: NOW,
        max_seconds=None,
    )


# --- sockets --------------------------------------------------------------------------


def test_a_socket_call_really_fails_in_this_suite() -> None:
    """The premise: the autouse block is in force, so the next test's guarantee has teeth.

    Without this, a ``conftest`` change that quietly disabled the block would leave every other
    test in the file passing for the wrong reason. ``socket.socket().connect`` is called on an
    unconnected socket object, which is the cheapest call that would otherwise open a connection.
    """
    import socket

    with pytest.raises(RuntimeError, match="network access is blocked"):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM).connect(("127.0.0.1", 9))


def test_the_whole_offline_ingest_passes_with_sockets_blocked(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """Every registry series lands from the committed bundle with the network unreachable."""
    summary = _run(conn, registry, {"bundled": BundledSource()})

    assert summary.mode == "offline"
    assert summary.total == 21
    assert summary.failed == 0
    assert summary.ok == 21
    for entry in registry.entries:
        health = store.read_health(conn, entry.id)
        assert health is not None, entry.id
        assert health.rows > 0, entry.id
        assert health.source == "bundled", entry.id


def test_no_adapter_opens_a_connection_while_resolving_the_bundle(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """The bundle answers from disk alone, with no client object anywhere in the map."""
    sources = {"bundled": BundledSource()}

    _run(conn, registry, sources)

    # Nothing in the map but the bundle: there is no adapter that could reach out, so the
    # socket block is never approached rather than merely never crossed.
    assert set(sources) == {"bundled"}


# --- narrowing ------------------------------------------------------------------------


def test_an_http_source_beside_the_bundle_is_never_consulted(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """The source map may carry an HTTP adapter; offline mode must not touch it.

    This is the assertion that "no HTTP client is constructed" rests on at the loop level: the
    CLI also avoids building one, but a caller that passes a full map must still be safe.
    """
    network = NetworkSource()

    summary = _run(conn, registry, {"bundled": BundledSource(), "yahoo": network})

    assert network.touched == []
    assert summary.ok == 21
    assert summary.failed == 0


def test_narrowing_keeps_the_bundle_and_drops_the_rest(conn: sqlite3.Connection) -> None:
    """A ``bundled`` in the map is the one that answers, even when another claims the same name."""
    registry = load_registry()

    summary = _run(conn, registry, {"bundled": SneakyBundled(), "yahoo": NetworkSource()})

    assert summary.ok == 21
    health = store.read_health(conn, "sp500")
    assert health is not None
    assert health.rows == 1  # the synthetic point, not the bundle's thousands


def test_offline_refuses_a_map_with_no_bundle(conn: sqlite3.Connection) -> None:
    """An HTTP-only map offline is a wiring error the run names, rather than 21 failures."""
    from app.ingest.refresh import RefreshError

    with pytest.raises(RefreshError, match="bundled"):
        _run(conn, load_registry(), {"yahoo": NetworkSource()})


# --- the bundle is the committed one --------------------------------------------------


def test_the_bundle_read_here_is_the_committed_reference_dataset(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """The ingest reads ``app/data/reference``, not a fixture: this is the shipped data."""
    source = BundledSource()

    _run(conn, registry, {"bundled": source})

    resolved = Path(source._manifest_path).resolve()
    assert resolved == MANIFEST_PATH.resolve()
    assert resolved.parts[-3:] == ("data", "reference", "manifest.json")


def test_a_bundle_with_no_manifest_fails_every_series_without_raising(
    tmp_path: Path, registry: Registry
) -> None:
    """A missing dataset is per-series failure, not a crash: offline mode still reports honestly.

    This is the state a checkout without the generated data is in, and it is the behaviour that
    makes a broken bundle diagnosable from the health table rather than from a traceback.
    """
    connection = connect(tmp_path / "absent.db")
    try:
        init_db(connection)
        summary = _run(connection, registry, {"bundled": BundledSource(tmp_path / "absent")})

        assert summary.failed == 21
        assert summary.ok == 0
        for entry in registry.entries:
            flags = store.read_flags(connection, entry.id)
            assert "all_sources_failed" in flags, entry.id
    finally:
        connection.close()
