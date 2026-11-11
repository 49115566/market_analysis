"""Offline mode against the committed reference dataset: a real ingest, and no HTTP client.

Two claims are proved here, and they are different claims:

* **The committed bundle is complete enough to serve every registry series.** This test runs a
  full :func:`~app.ingest.refresh.run_refresh` in offline mode with nothing but
  ``BundledSource()`` over ``app/data/reference`` into a throwaway database, then asserts every
  registry series landed with a health row and real bars. That is the assertion that would catch
  a bundle rebuilt with a series missing, a manifest hash that drifted from its file, or a
  registry entry added without regenerating the data.
* **The CLI never builds an HTTP client offline.** ``OFFLINE=1`` is read from settings, not only
  from ``--offline``, and the command must reach the source map without touching
  ``build_client``. The monkeypatch makes that structural: if anything in the offline path
  constructed a client, the command would raise instead of returning 0.

``today`` is pinned to the newest ``last_date`` in the manifest rather than left to the wall
clock. A bundle captured when the milestone was built would otherwise start reporting ``stale``
the moment it aged past the two-business-day tolerance (R11), turning a passing milestone into a
time bomb for whoever runs the suite next quarter. The pin is read from the manifest, so
regenerating the data moves the pin with it.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from app.config import settings
from app.db import connect
from app.ingest import cli, store
from app.ingest.health import (
    FLAG_ALL_SOURCES_FAILED,
    FLAG_PRICE_ONLY,
    FLAG_YIELD_SERIES,
)
from app.ingest.refresh import RefreshError, RefreshEvent, run_refresh
from app.ingest.registry import Registry, load_registry
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource

# The committed dataset and its manifest, read the way production reads them.
BUNDLE_ROOT = DEFAULT_REFERENCE_ROOT
MANIFEST_PATH = BUNDLE_ROOT / "manifest.json"

# A fixed clock, so ``last_refresh_at`` and the TTL never depend on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)


def _manifest() -> dict[str, Any]:
    """Read the committed manifest."""
    parsed: dict[str, Any] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return parsed


def _today() -> dt.date:
    """Return the newest capture date in the bundle, which staleness is measured against.

    Read from the manifest rather than hardcoded: a regenerated bundle moves this date with it,
    so the test cannot pass or fail based on how long ago the data was built.
    """
    series = _manifest()["series"]
    return max(dt.date.fromisoformat(entry["last_date"]) for entry in series.values())


def _run_offline(conn: sqlite3.Connection, registry: Registry) -> tuple[Any, list[RefreshEvent]]:
    """Run a full offline refresh over the committed bundle and collect its events."""
    events: list[RefreshEvent] = []
    summary = run_refresh(
        registry,
        {"bundled": BundledSource()},
        conn,
        offline=True,
        full=True,
        today=_today(),
        now=lambda: NOW,
        max_seconds=None,
        emit=events.append,
    )
    return summary, events


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the real registry, which is what defines "every series" for these tests."""
    return load_registry()


# --- the dataset itself ---------------------------------------------------------------


def test_the_committed_bundle_covers_every_registry_series(registry: Registry) -> None:
    """Every registry id has a manifest entry, and the bundle carries nothing illegal.

    This is the cheap structural check that runs before the ingest: a missing key here is a
    clearer failure than twenty-one per-series errors from the refresh loop.
    """
    manifest = _manifest()

    assert set(manifest["series"]) == {*registry.ids, "cpi_us"}
    assert len(registry.ids) == 21
    for series_id in registry.ids:
        entry = manifest["series"][series_id]
        assert (BUNDLE_ROOT / entry["file"]).is_file(), series_id
        assert entry["rows"] > 0, series_id
        assert entry["fetched_at"].endswith("+00:00"), series_id


def test_the_cpi_reference_file_carries_a_provenance_header() -> None:
    """Plan §7 asks for a provenance header with the retrieval date; the reader must skip it."""
    lines = (BUNDLE_ROOT / "cpi_us_monthly.csv").read_text(encoding="utf-8").splitlines()

    comments = [line for line in lines if line.startswith("#")]
    assert len(comments) == 3
    assert "CPIAUCSL" in comments[0]
    assert "fred.stlouisfed.org" in comments[1]
    assert "retrieved:" in comments[2]
    assert lines[len(comments)] == "date,close"


def test_cpi_is_not_a_registry_series(registry: Registry) -> None:
    # ``observations`` has a foreign key to ``series``, and the registry defines no cpi row, so
    # ingesting CPI offline would need a series entry this milestone must not invent.
    assert "cpi_us" not in registry.ids


# --- the ingest -----------------------------------------------------------------------


def test_offline_ingest_lands_every_registry_series(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """A full offline run resolves all 21 series from the bundle, with bars and health rows."""
    summary, events = _run_offline(conn, registry)

    assert summary.mode == "offline"
    assert summary.total == len(registry.ids) == 21
    assert summary.failed == 0, [event.message for event in events if event.slug]
    assert summary.ok == 21
    for entry in registry.entries:
        health = store.read_health(conn, entry.id)
        assert health is not None, entry.id
        assert health.rows > 0, entry.id
        assert health.source == "bundled", entry.id
        assert store.count_observations(conn, entry.id) == health.rows, entry.id


def test_offline_ingest_serves_at_least_twenty_markets(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """The registry's non-rate markets all land: the phase's "20 markets" is met offline too."""
    _run_offline(conn, registry)

    markets = [entry for entry in registry.markets if entry.measure != "yield"]
    assert len(markets) >= 20
    for entry in markets:
        health = store.read_health(conn, entry.id)
        assert health is not None, entry.id
        assert health.rows > 0, entry.id
        assert health.basis in ("price", "total_return"), entry.id


def test_the_yield_series_is_flagged_and_not_price_validated(
    conn: sqlite3.Connection, registry: Registry
) -> None:
    """``tnx`` keeps its yield flag and never earns a price-only one."""
    _run_offline(conn, registry)

    flags = store.read_flags(conn, "tnx")
    assert FLAG_YIELD_SERIES in flags
    assert FLAG_PRICE_ONLY not in flags


def test_index_series_are_flagged_price_only(conn: sqlite3.Connection, registry: Registry) -> None:
    """An index's ``adjclose`` equals its ``close``, so it is honestly labelled ``price_only``."""
    _run_offline(conn, registry)

    # The indices whose Yahoo adjclose block is identical to close (Trap B).
    for series_id in ("sp500", "nasdaq_composite", "russell_2000", "ftse_100", "dax"):
        flags = store.read_flags(conn, series_id)
        assert FLAG_PRICE_ONLY in flags, series_id


def test_no_series_fails_offline(conn: sqlite3.Connection, registry: Registry) -> None:
    """No series reports ``all_sources_failed``: the bundle answered for all of them."""
    _run_offline(conn, registry)

    for entry in registry.entries:
        assert FLAG_ALL_SOURCES_FAILED not in store.read_flags(conn, entry.id), entry.id


def test_the_run_is_recorded_as_offline(conn: sqlite3.Connection, registry: Registry) -> None:
    """The persisted run row says ``offline``, so a later reader can tell how data arrived."""
    summary, _ = _run_offline(conn, registry)

    run = store.read_run(conn, summary.run_id)
    assert run is not None
    assert run.mode == "offline"
    assert run.status == "ok"
    assert run.series_ok == 21
    assert store.open_runs(conn) == []


def test_offline_without_a_bundled_source_is_refused(conn: sqlite3.Connection) -> None:
    """An offline run with no bundle is a wiring error, not twenty-one series failures."""
    with pytest.raises(RefreshError, match="bundled"):
        run_refresh(
            load_registry(),
            {},
            conn,
            offline=True,
            today=_today(),
            now=lambda: NOW,
        )


# --- the CLI --------------------------------------------------------------------------


def _offline_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``app.ingest.cli`` read ``OFFLINE=1``, without mutating the frozen dataclass.

    ``Settings`` is frozen, so the field cannot be patched in place; the module attribute is
    replaced with a modified copy. The string target is used because ``settings`` is imported into
    ``cli`` rather than defined there, and mypy's strict mode refuses attribute access to a name
    the module does not explicitly re-export.
    """
    monkeypatch.setattr("app.ingest.cli.settings", dataclasses.replace(settings, offline=True))


def test_offline_settings_construct_no_http_client(
    monkeypatch: pytest.MonkeyPatch, db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``OFFLINE=1`` alone is enough, and the command must not touch ``build_client``.

    ``--offline`` is deliberately *not* passed: this asserts that the environment variable wired in
    :mod:`app.ingest.cli` is what takes effect.
    """

    def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("offline refresh must not construct an HTTP client")

    monkeypatch.setattr("app.ingest.cli.build_client", _boom)
    _offline_settings(monkeypatch)

    exit_code = cli.main(["refresh", "--db", str(db_path)])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "offline: resolving every series" in out
    assert "(offline) ok:" in out


def test_the_cli_offline_run_populates_every_series(
    monkeypatch: pytest.MonkeyPatch, db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The end-to-end command writes bars for every registry series, not just a summary line."""
    _offline_settings(monkeypatch)

    assert cli.main(["refresh", "--db", str(db_path)]) == 0

    connection = connect(db_path)
    try:
        for entry in load_registry().entries:
            health = store.read_health(connection, entry.id)
            assert health is not None, entry.id
            assert health.rows > 0, entry.id
    finally:
        connection.close()
    capsys.readouterr()
