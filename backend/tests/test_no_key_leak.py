"""The phase's second exit clause as one sweep: a stored key appears in no response and no record.

Plan §4's exit condition has two halves. ``test_api_contracts.py`` is the first — a contract test
over every route. This module is the second, and it is deliberately shaped as **one ordered walk
over every route the app serves** rather than as a per-route parametrisation, because the claim is a
property of twenty real responses and of the log records they emit, and only a sweep can make it.

Four things are asserted, and they are different claims:

* **No response body and no response header carries the key.** Every route the app documents is
  called with a key stored, and each answer's ``text`` and rendered headers are scanned.
* **The deliberately malformed key-add of plan §2.2 is a 422 that echoes nothing.** The default
  handler returned the whole request body — key included — when a *sibling* field was the one that
  failed. The custom handler's ``loc``/``msg``/``type`` answer is asserted to carry no ``input``.
* **A real ``httpx`` access line is redacted at INFO**, with the ``httpx`` logger's level raised to
  undo the ``WARNING`` pin ``create_app`` installs. The line is produced by a **real keyed FRED
  fetch** over ``httpx.MockTransport``, not by a hand-written ``logger.info``.
* **The whole sweep's log capture carries no sentinel**, at INFO, with a secret-bearing record in
  the capture so it is known to be live.

**Why the real request matters, and what it found.** The first version of this file emitted the
§2.1 line the way ``test_api_keys.py`` does — ``logger.info("... %s ...", f"...api_key={key}")`` —
which passes, because that argument is a ``str``. ``httpx`` itself passes ``request.url``, an
``httpx.URL`` **object**, which :func:`app.redaction._scrub_value` was returning untouched. The belt
therefore masked every hand-written line and missed the one line plan §2.1 proved was real: driving
an actual keyed fetch through ``MockTransport`` leaked the sentinel in full. The fix is in
:mod:`app.redaction` — a non-``str`` argument is now rendered and scrubbed when it carries a secret
— and this module is what catches a regression, because it asserts the line a real request emits
rather than a stand-in for it.

**Order is load-bearing.** ``DELETE /api/settings/keys/{provider}`` removes the very key the other
cases prove absent from their answers, so it runs last, and the list is re-read afterwards to assert
the row really went. A rewrite into independent parametrised cases, or a reordering, would silently
weaken the sweep: a key removed before the cases would leave every "no sentinel" assertion passing
on an empty table.

**The belt is process-global, so the tests reset it.** :func:`app.redaction.install` wraps
``logging.setLogRecordFactory`` once per process, and ``caplog`` adds its handler *after* that, so
the sweep's log guarantee rests on the factory rather than on the root-handler filter — the same
late-added-handler case ``test_api_keys.py`` proves for a single record. ``_clean_belt`` clears
registered values around every test so one test's sentinel cannot mask another's.

**Only the full sentinel is asserted absent.** :func:`app.keystore.mask_key` deliberately keeps a
key's last four characters, so the list route's mask ends in the sentinel's tail. A substring sweep
would fail on correct behaviour; the mask's presence is asserted positively instead, which also
proves the stored key was really there rather than that nothing happened.

**Two calls per module, not one per test.** The sweep is expensive (``/api/markets`` alone is 1.8 s
on a full registry), so it runs once in a module-scoped fixture for the three claims that read its
answers, and once more inside the log-capture test — which needs the capture active *during* the
sweep and therefore cannot share it.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.ingest.refresh import run_refresh
from app.ingest.registry import Registry, load_registry
from app.keystore import mask_key
from app.main import create_app
from app.redaction import REDACTED, clear_secrets, register_secret
from app.sources.base import SeriesSpec, SourceSeries
from app.sources.bundled import DEFAULT_REFERENCE_ROOT, BundledSource
from app.sources.fred import FredSource
from app.sources.http import HttpClient, build_client

# A sentinel long enough that a stray occurrence anywhere is impossible, and distinctive enough that
# a search for it in a body, a header or a log line is unambiguous. It is the same value
# ``test_api_keys.py`` uses, which is safe: the two modules reset the belt between tests.
SENTINEL = "SUPERSECRETKEY123"

# The one keyed provider today, so the one whose routes carry a credential.
FRED = "fred"

# A fixed clock, so nothing in this module depends on when the suite runs.
NOW = dt.datetime(2026, 11, 12, 9, 0, tzinfo=dt.UTC)

# The one series the refresh case runs. ``only`` keeps it to a single series and the bundle keeps it
# offline: plan §2.5 measures a whole-registry run in seconds and a single-series one in a fraction
# of that.
CHEAP_SERIES = "sp500"

# How long a poll waits for the background run before failing rather than hanging the suite.
POLL_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 0.01

# A consistent two-name re-weighting: the pace weights must total 8, so a single-name edit would be
# refused and the ``PUT`` case would not be the success path this sweep wants to scan.
REWEIGHTING = {"pace_weight_drawdown": 3.0, "pace_weight_slope": 1.0}

# The four characters :func:`app.keystore.mask_key` keeps, named once so the mask assertions read as
# the rule rather than as magic.
MASKED_TAIL = SENTINEL[-4:]

# The add route's sweep case needs a slug no earlier call used, because ``_sweep`` runs twice
# against one module-scoped database: a fixed slug would make the second sweep a duplicate (409)
# rather than the 201 whose body this sweep exists to scan.
_SWEEP_MARKET_NUMBERS = itertools.count(1)


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry, which is what every route reads its ids from."""
    return load_registry()


@pytest.fixture(autouse=True)
def _clean_belt() -> Iterator[None]:
    """Forget registered secrets around every test, so one test's sentinel cannot mask another's.

    The belt is process-global by design (:mod:`app.redaction` says why), which makes it exactly the
    kind of state a test has to reset rather than inherit.
    """
    clear_secrets()
    yield
    clear_secrets()


def _today() -> dt.date:
    """Return the newest capture date in the bundle, read from the manifest rather than hardcoded.

    A regenerated bundle moves this date with it, so the fixture cannot pass or fail based on how
    long ago the data was built. The same helper shape ``test_api_markets.py`` uses.
    """
    manifest = json.loads((DEFAULT_REFERENCE_ROOT / "manifest.json").read_text(encoding="utf-8"))
    series: dict[str, Any] = manifest["series"]
    return max(dt.date.fromisoformat(entry["last_date"]) for entry in series.values())


@pytest.fixture(scope="module")
def bundle_db(tmp_path_factory: pytest.TempPathFactory, registry: Registry) -> Path:
    """Ingest the committed bundle once into a throwaway database and return its path.

    The real history is needed because the sweep calls the analysis routes, which refuse a series
    with no bars: a synthetic database would make most of them 409s and 422s, and the sweep would be
    scanning error bodies rather than payloads.
    """
    path = tmp_path_factory.mktemp("no_key_leak") / "market.db"
    connection = connect(path)
    try:
        init_db(connection)
        run_refresh(
            registry,
            {BundledSource.name: BundledSource()},
            connection,
            offline=True,
            full=True,
            today=_today(),
            now=lambda: NOW,
            max_seconds=None,
        )
    finally:
        connection.close()
    return path


def _fred_observations(request: httpx.Request) -> httpx.Response:
    """Answer a keyed FRED request with one usable observation, over ``MockTransport``.

    A real payload rather than an error, so the request reaches the adapter's parsing path and the
    ``httpx`` access line is the one a successful fetch emits. No socket is opened:
    ``httpx.MockTransport`` replaces the transport, and ``conftest.py`` blocks real sockets anyway.
    """
    assert "api_key" in request.url.params, "the probe must be a keyed request"
    return httpx.Response(200, json={"observations": [{"date": "2026-11-10", "value": "1.5"}]})


@pytest.fixture(scope="module")
def client(bundle_db: Path, registry: Registry) -> Iterator[TestClient]:
    """Yield a client whose ``fred`` source is a real adapter over a mock transport.

    The key-test route uses an injected source verbatim (``app.state.sources``), so handing it a
    :class:`~app.sources.fred.FredSource` keyed with the sentinel is what makes that route emit a
    **real** ``httpx`` access line carrying the key — the leak path plan §2.1 proved, driven through
    a route rather than through a hand-written log call (module docstring).

    ``frontend_dist`` names an absent directory so the SPA catch-all is not mounted: this module is
    about the API's answers, and a catch-all would turn an unclaimed path into a 200 carrying HTML.
    """
    http = HttpClient(build_client(transport=httpx.MockTransport(_fred_observations)))
    source = FredSource(http, api_key=SENTINEL)
    application: FastAPI = create_app(
        frontend_dist=bundle_db.parent / "no-frontend",
        registry=registry,
        db_path=bundle_db,
        sources={FRED: source},
        now=lambda: NOW,
    )
    try:
        with TestClient(application) as test_client:
            yield test_client
    finally:
        http.close()


# --- the sweep ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Hit:
    """One route's answer, with the route *template* that produced it.

    ``template`` is the contract path (``/api/markets/{market_id}``) rather than the concrete one
    requested, so the coverage assertion can compare like with like against the app's OpenAPI
    document.
    """

    method: str
    template: str
    response: httpx.Response

    @property
    def label(self) -> str:
        """Return ``GET /api/health``, for a failure message a reader can act on."""
        return f"{self.method} {self.template}"


def _wait_for_snapshot(client: TestClient, run_id: int) -> dict[str, Any]:
    """Poll the run's snapshot until it is no longer ``running``, and return it.

    A bounded poll rather than a sleep: the run is on a daemon thread, so the assertion should be
    about the finished snapshot and the wait should be about the thread. Separate, a slow machine is
    a slow test rather than a flaky one.
    """
    deadline = time.monotonic() + POLL_TIMEOUT_S
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(f"/api/refresh/{run_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(POLL_INTERVAL_S)
    raise AssertionError(f"timed out after {POLL_TIMEOUT_S:g}s waiting for run {run_id}")


def _wait_for_runner(client: TestClient) -> None:
    """Wait until the app's refresh runner holds no unfinished run.

    The trigger starts a daemon thread writing into the module's ``tmp_path``; without this the test
    can pass and then fail in teardown on a directory that no longer exists. Copied rather than
    imported from ``test_api_refresh.py`` because ``tests/`` is not a package and no module here
    imports another.
    """
    runner = client.app.state.refresh_runner  # type: ignore[attr-defined]

    deadline = time.monotonic() + POLL_TIMEOUT_S
    while time.monotonic() < deadline:
        latest = runner.latest()
        if latest is None or latest.is_finished():
            return
        time.sleep(POLL_INTERVAL_S)
    raise AssertionError(f"timed out after {POLL_TIMEOUT_S:g}s waiting for the refresh run")


def _sweep(client: TestClient) -> list[_Hit]:
    """Call every route the app serves, with a key stored, and return each answer in order.

    **The order is the assertion.** Four constraints, each a fact about the routes rather than a
    preference:

    1. the key is **added first**, so every later answer is produced with the sentinel in the table
       and registered with the belt — the state the phase's clause is about;
    2. the key-bearing reads (**list**, **test**, **``/api/settings``**) follow it, because they are
       the routes that could return or render the key;
    3. the **refresh** family runs after a ``POST`` that supplies the ``run_id`` the other two name;
       ``/latest`` is read after the run so it answers a snapshot rather than a 404;
    4. the **``DELETE`` is last**, because it removes the key everything above is proving absent.

    Every call goes through ``client.request`` directly, so the sweep cannot take a shortcut through
    a helper that pre-validates anything.
    """
    hits: list[_Hit] = []

    def hit(
        method: str,
        template: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        response: httpx.Response = client.request(method, path, json=json_body)
        hits.append(_Hit(method=method, template=template, response=response))
        return response

    # 1. The key is stored first (constraint 1).
    stored = hit(
        "POST",
        "/api/settings/keys",
        "/api/settings/keys",
        json_body={"provider": FRED, "api_key": SENTINEL},
    )
    assert stored.status_code == 200, stored.text

    # 2. The key-bearing reads (constraint 2).
    hit("GET", "/api/settings/keys", "/api/settings/keys")
    hit("POST", "/api/settings/keys/{provider}/test", f"/api/settings/keys/{FRED}/test")
    hit("GET", "/api/settings", "/api/settings")

    # 3. The rest of the API.
    hit("GET", "/api/health", "/api/health")
    hit("GET", "/api/markets", "/api/markets")
    hit("GET", "/api/markets/{market_id}", f"/api/markets/{CHEAP_SERIES}")
    hit("GET", "/api/markets/{market_id}/series", f"/api/markets/{CHEAP_SERIES}/series")
    hit("GET", "/api/markets/{market_id}/stats", f"/api/markets/{CHEAP_SERIES}/stats")
    hit("GET", "/api/markets/{market_id}/episodes", f"/api/markets/{CHEAP_SERIES}/episodes")
    hit("GET", "/api/markets/{market_id}/pace", f"/api/markets/{CHEAP_SERIES}/pace")
    hit("GET", "/api/markets/{market_id}/peaks", f"/api/markets/{CHEAP_SERIES}/peaks")
    # ``sp500`` with ``gold``: a real two-market compare, so the route is genuinely exercised rather
    # than answered with an empty list. Deliberately not ``bitcoin`` as the second market — the
    # sweep already times one crypto series' backtest, and this route is uncached (plan R3), so the
    # pair keeps the walk cheap while still crossing two different calendars and asset classes.
    hit("GET", "/api/compare", f"/api/compare?markets={CHEAP_SERIES},gold")
    # ``bitcoin`` with ``contributions``: plan §2.5 measures it at 0.37 s, against 4.8 s for the
    # same mode on ``sp500`` and 35.4 s for a lump-sum run. The sweep wants the route exercised, not
    # the arithmetic re-proved — ``test_api_rules.py`` owns the numbers.
    hit(
        "POST",
        "/api/markets/{market_id}/backtest",
        "/api/markets/bitcoin/backtest",
        json_body={"mode": "contributions"},
    )
    hit(
        "PUT",
        "/api/settings/thresholds",
        "/api/settings/thresholds",
        json_body={"values": REWEIGHTING},
    )
    hit("POST", "/api/settings/thresholds/reset", "/api/settings/thresholds/reset")
    hit(
        "PUT",
        "/api/settings/backtest",
        "/api/settings/backtest",
        json_body={"fee_rate": 0.0015},
    )

    # 4. The refresh family (constraint 3). Offline, so no source is built and the run reads the
    #    bundle the fixture already ingested; ``only`` keeps it to one series.
    started = hit(
        "POST",
        "/api/refresh",
        "/api/refresh",
        json_body={"only": CHEAP_SERIES, "offline": True},
    )
    assert started.status_code == 202, started.text
    run_id = int(started.json()["run_id"])
    _wait_for_snapshot(client, run_id)
    _wait_for_runner(client)
    hit("GET", "/api/refresh/latest", "/api/refresh/latest")
    hit("GET", "/api/refresh/{run_id}", f"/api/refresh/{run_id}")
    hit("GET", "/api/refresh/{run_id}/events", f"/api/refresh/{run_id}/events")

    # 5. The add route, which claims the same one-run lock as ``POST /api/refresh`` — so it runs
    #    after the family above has released it, or it would answer the 409 rather than the row.
    #    The slug is fresh per sweep because this function runs twice against one module-scoped
    #    database, and a fixed one would make the second sweep a duplicate rather than a 201.
    #    Nothing is fetched for it (the injected sources hold ``fred`` alone, and the default
    #    priority names ``yahoo``/``bundled``), so the run fails immediately and leaves the market
    #    flagged — which is the answer this sweep scans, not a state it asserts.
    slug = f"sweep_market_{next(_SWEEP_MARKET_NUMBERS)}"
    added = hit(
        "POST",
        "/api/markets",
        "/api/markets",
        json_body={
            "id": slug,
            "name": "Sweep Market",
            "asset_class": "equity",
            "currency": "USD",
            "symbols": {"yahoo": "^SWEEP"},
            "note": "a market this sweep adds, so the add route's own answer is scanned too",
        },
    )
    assert added.status_code == 201, added.text
    _wait_for_runner(client)

    # 6. The delete, last (constraint 4).
    removed = hit("DELETE", "/api/settings/keys/{provider}", f"/api/settings/keys/{FRED}")
    assert removed.status_code == 204, removed.text

    return hits


@pytest.fixture(scope="module")
def swept(client: TestClient) -> list[_Hit]:
    """Run the sweep once and share its answers with the three claims that read them.

    Module-scoped because a sweep costs a full ``/api/markets`` plus the analysis routes; the
    log-capture test cannot share it (it needs the capture live *during* the sweep) and runs its
    own.
    """
    return _sweep(client)


def _assert_clean(hit: _Hit) -> None:
    """Fail naming the route when its body or headers carry the sentinel."""
    assert SENTINEL not in hit.response.text, (
        f"{hit.label} returned the key in its body — the one place plan §6 V1 forbids it"
    )
    assert SENTINEL not in str(hit.response.headers), (
        f"{hit.label} returned the key in a response header"
    )


def _documented_routes(client: TestClient) -> set[tuple[str, str]]:
    """Return every ``(method, path template)`` the app documents, restricted to the API prefix.

    Read from the OpenAPI document rather than from ``app.routes``: this FastAPI version keeps an
    included router as one node whose ``path`` is ``None``, so a route walk sees the inclusion
    rather than the routes inside it. ``test_api_contracts.py`` states the same fact at length.
    """
    # ``TestClient.app`` is typed as the ASGI callable it wraps, so the cast states what
    # ``create_app`` actually put there — the form ``test_api_markets.py`` uses for the same reason.
    app = cast(FastAPI, client.app)
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    return {
        (method.upper(), path)
        for path, operations in paths.items()
        if path.startswith("/api")
        for method in operations
    }


# --- the sweep's claims ---------------------------------------------------------------------


def test_the_sweep_covers_every_route(client: TestClient, swept: list[_Hit]) -> None:
    """Every route the app serves was swept, so a route added later cannot escape this proof.

    Deliberately independent of ``test_api_contracts.py``'s declared table: it compares what was
    *called* against what the app *documents*. Adding a route without adding a case here therefore
    fails, which is the completeness guarantee restated where it also protects the leak proof.
    """
    called = {(hit.method, hit.template) for hit in swept}

    documented = _documented_routes(client)
    assert called == documented, (
        "the sweep and the app disagree about which routes exist; "
        f"unswept: {sorted(documented - called)}, unknown: {sorted(called - documented)}"
    )


def test_no_response_carries_the_key(swept: list[_Hit]) -> None:
    """Plan §6 V1: with a key stored, no route's body or any response header contains it.

    The positive half is what makes the negative half mean something: the list route really does
    report the stored key, as a mask ending in its last four characters. Without it, a sweep that
    never stored anything would pass every "absent" check.
    """
    for hit in swept:
        _assert_clean(hit)

    listed = next(
        hit for hit in swept if hit.method == "GET" and hit.template == "/api/settings/keys"
    )
    assert mask_key(SENTINEL) in listed.response.text, (
        "the key list did not report the stored key, so this sweep proved nothing about one"
    )
    assert MASKED_TAIL in listed.response.text
    # The mask is a mask: the tail survives and the part a person would recognise does not.
    assert "SUPERSECRET" not in listed.response.text


def test_the_sweep_removed_the_key(client: TestClient, swept: list[_Hit]) -> None:
    """The final ``DELETE`` really removed the row, so the sweep tore its own state down.

    Requesting ``swept`` orders this after the delete. A list that still held the key would mean the
    sweep's last case was a no-op, and that every case before it ran against a table a previous run
    had already emptied — the failure mode the ordered sweep exists to avoid.
    """
    assert swept[-1].method == "DELETE"

    response = client.get("/api/settings/keys")

    assert response.status_code == 200
    assert response.json()["keys"] == []
    assert SENTINEL not in response.text


def test_a_malformed_sibling_field_echoes_no_part_of_the_key(client: TestClient) -> None:
    """Plan §2.2's exact shape: a body with the key and no ``provider`` is a 422 carrying nothing.

    The default ``RequestValidationError`` handler answers with the offending ``input``, and when
    the offending field is a *sibling* of the key that input is the whole body. This is the highest
    severity leak in the plan because it needs no logging configuration at all — it hands the key
    back to the browser — so it is asserted on the exact request the plan probed.
    """
    response = client.post("/api/settings/keys", json={"api_key": SENTINEL})

    assert response.status_code == 422
    assert SENTINEL not in response.text
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["body", "provider"]
    assert problem["type"] == "missing"
    assert "input" not in problem, "the refusal echoed the offending input, which is the body"
    # And the refused request stored nothing.
    assert client.get("/api/settings/keys").json()["keys"] == []


def test_a_real_keyed_request_is_redacted_at_info_level(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Plan §2.1/§6 V3: the line ``httpx`` really emits, with the logger forced louder.

    The level is raised **on the ``httpx`` logger itself**, deliberately undoing the ``WARNING`` pin
    :func:`app.main.create_app` installs. That is the hostile configuration the plan asks for: if
    anything ever configured logging at ``INFO`` (``uvicorn --log-level info``, a
    ``basicConfig(level=INFO)``), the line would be emitted and the belt — not the level — must be
    what keeps the key out of it.

    **The request is real.** ``httpx`` passes ``request.url`` as an ``httpx.URL`` object, not a
    string, and that is exactly the shape a hand-written ``logger.info("... %s ...", text)`` does
    not reproduce — it is how the belt came to mask every line but this one. A real keyed
    ``FredSource.fetch`` over ``MockTransport`` emits the line ``httpx/_client.py`` emits, so this
    asserts the leak path rather than a stand-in for it.

    For how to prove this test can fail, see :func:`test_the_whole_sweep_logs_no_key_at_info`: an
    injection that removes ``install_redaction()`` from ``create_app`` does not defeat the belt,
    because ``register_secret`` re-installs it.
    """
    register_secret(SENTINEL)
    caplog.set_level(logging.INFO, logger="httpx")
    http = HttpClient(build_client(transport=httpx.MockTransport(_fred_observations)))
    spec = SeriesSpec(
        id="key_probe_fred",
        name="fred key probe",
        asset_class="rate",
        measure="price",
        currency="USD",
        symbols={FRED: "CPIAUCSL"},
        basis_hint="price",
    )
    try:
        series: SourceSeries = FredSource(http, api_key=SENTINEL).fetch(spec)
    finally:
        http.close()

    assert series.points, "the probe fetched nothing, so no access line was emitted"
    assert SENTINEL not in caplog.text, (
        "the httpx access line carried the key at INFO level — the belt did not cover it"
    )
    assert REDACTED in caplog.text, "the line was never emitted, so nothing was proved"
    # The rest of the line survives: the belt masks the key and nothing else.
    assert "api.stlouisfed.org" in caplog.text


def test_the_whole_sweep_logs_no_key_at_info(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Across every route, at INFO, no captured record carries the key.

    This is the claim that is genuinely new over M6, which proved the belt on unit-level records
    rather than across twenty real responses. The ``httpx`` logger is raised here too, so the
    key-test route's real keyed fetch emits its access line *inside* this capture — which is why
    ``REDACTED`` is asserted present: it proves a secret-bearing record was captured, so the absence
    of the sentinel is a fact about redaction rather than about a silent capture.

    ``caplog``'s handler is added after :func:`app.redaction.install` ran, so what covers it is the
    ``setLogRecordFactory`` hook rather than the root-handler filter. That is the late-added-handler
    case M6 proved; it is named here so nobody "simplifies" the factory away.

    **How this test is proved to fail, recorded because the obvious injection does not work.** Plan
    §7.3 says to prove it by "leaving the ``httpx`` logger at ``INFO`` with the redaction filter
    removed". Removing ``install_redaction()`` from
    :func:`app.main.create_app` is **not** enough, and that was measured rather than assumed:
    :func:`app.redaction.register_secret` calls :func:`app.redaction.install` itself, so storing the
    key through the route re-arms the belt and the sweep still passes. The gate that really fails is
    one level down — make :func:`app.redaction.install` a no-op — which fails this test **and**
    :func:`test_a_real_keyed_request_is_redacted_at_info_level`. That is the belt's designed
    property ("registering also installs the belt"), not a hole, and it is written down here so the
    next person does not conclude the test is weak when their injection turns out to be a no-op.
    """
    caplog.set_level(logging.INFO, logger="httpx")

    hits = _sweep(client)

    for record in caplog.records:
        assert SENTINEL not in record.getMessage(), (
            f"a log record from {record.name!r} carried the key: {record.getMessage()!r}"
        )
    assert SENTINEL not in caplog.text
    assert REDACTED in caplog.text, (
        "no redacted record was captured, so this sweep's log guarantee was never exercised"
    )
    # Every route still answered, so the capture spans the sweep rather than a prefix of it.
    for hit in hits:
        _assert_clean(hit)


def test_the_belt_scrubs_an_argument_that_is_not_a_string() -> None:
    """The regression test for the defect this milestone found, stated without a route.

    ``httpx`` logs ``request.url`` — an ``httpx.URL`` — as a formatting *argument*, so a scrub that
    only rewrites ``str`` arguments leaves it intact while ``getMessage`` renders the key into the
    line. The record is built through the installed factory, which is what a real ``logger.info``
    does, and the assertion is on ``getMessage`` because that is the string a handler writes.

    The second half is the control the fix must not break: a value carrying no secret keeps its own
    formatting, so an ``int`` under ``%d`` still renders as a number.
    """
    register_secret(SENTINEL)
    factory = logging.getLogRecordFactory()
    url = httpx.URL(f"https://api.stlouisfed.org/fred/series/observations?api_key={SENTINEL}")

    scrubbed = factory(
        "httpx",
        logging.INFO,
        __file__,
        1,
        'HTTP Request: %s %s "%s" %d',
        ("GET", url, "HTTP/1.1 200 OK", 200),
        None,
    )
    plain = factory("httpx", logging.INFO, __file__, 1, "took %d ms", (12345,), None)

    # The un-scrubbed URL is what the belt would have left in place, so the control is real.
    assert SENTINEL in str(url)
    assert SENTINEL not in scrubbed.getMessage()
    assert REDACTED in scrubbed.getMessage()
    assert plain.getMessage() == "took 12345 ms"
