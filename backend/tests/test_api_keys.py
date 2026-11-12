"""The masked key routes, schema version 3's store, and the two leak paths plan §2.1/§2.2 proved.

This module is the milestone's proof, and its shape follows the two leaks rather than the four
routes, because the routes are the easy half:

* **Nothing that goes out carries a key.** The add route answers a mask and nothing else, the list
  route masks every row, a malformed sibling field on the add body is a 422 whose body contains no
  part of the key (plan §2.2's exact probe), and ``repr()`` of the request model does not render the
  key field (plan D8, §6 V5).
* **Nothing that goes to a log carries a key.** A registered key is rewritten out of a recorded
  ``httpx`` access line, out of a ``logger.exception`` traceback, and out of a record emitted on a
  logger this codebase does not own **including one whose handler is added after the belt was
  installed** — the case §2.1 says a root-logger filter alone does not cover (plan D7, §6 V3/V7).

The store half is tested through the routes because the routes are what the phase promises; the
three properties a route cannot show — the mask rule for an odd key, the file's mode, and a read
against a database that predates the table — are tested directly.

**Synthetic only.** ``db_path``, ``conn`` and ``price_series`` are one ``tmp_path`` file, so
``create_app(registry=…, db_path=db_path)`` reads exactly what the fixture wrote and no bundle
ingest is needed: none of these routes runs the analysis pipeline. The one test that needs a
provider to answer drives a fake through ``create_app(sources=…)`` — the seam ``create_app`` has
recorded since M2 for M7's refresh route — so no test here can reach a socket (``conftest.py``
blocks them anyway).
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
import stat
from collections.abc import Iterator, Mapping
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from app.api.keys import KeyIn, key_usage
from app.api.schemas import KeysResponse, KeyTestOut, MaskedKeyOut, SettingsResponse
from app.db import connect, init_db
from app.ingest.registry import Registry, load_registry
from app.keystore import (
    MASK_VISIBLE_CHARS,
    add_or_replace,
    mask_key,
    read,
    restrict_permissions,
    validate_key,
)
from app.main import create_app
from app.redaction import REDACTED, clear_secrets, register_secret, registered_secrets
from app.sources.base import Point, SeriesSpec, Source, SourceSeries, SourceUnavailable

# A sentinel long enough that an accidental occurrence anywhere is impossible, and distinctive
# enough that a substring search for it in a log line or a response body is unambiguous.
SENTINEL = "SUPERSECRETKEY123"

# The provider every case here uses: the one keyed adapter today.
FRED = "fred"

# POSIX modes are the only place ``chmod 0600`` means anything; a host without them skips the mode
# assertions rather than reporting a failure about the host.
_posix_only = pytest.mark.skipif(
    os.name != "posix", reason="file modes are a POSIX concept; this host has none to assert"
)


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> Registry:
    """Load the committed registry, which is what the key routes read ``used_by`` from."""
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


class _FakeFred:
    """A keyed source stand-in: records what it was asked, and answers or raises on demand.

    Conforms to :class:`~app.sources.base.Source` structurally, which the first test below asserts,
    so a change to the protocol fails here rather than at the next real adapter.
    """

    name = FRED

    def __init__(self, *, error: SourceUnavailable | None = None) -> None:
        """Build a fake that answers with one point, or raises ``error`` when asked to fetch."""
        self.error = error
        self.calls: list[SeriesSpec] = []

    def supports(self, spec: SeriesSpec) -> bool:
        """Claim to support anything: the route already decided the provider is keyed."""
        return True

    def fetch(
        self,
        spec: SeriesSpec,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
    ) -> SourceSeries:
        """Record the request and answer one point, or raise the configured error."""
        self.calls.append(spec)
        if self.error is not None:
            raise self.error
        return SourceSeries(
            points=[
                Point(date=dt.date(2026, 11, 10), close=Decimal("1.0"), adj_close=Decimal("1.0"))
            ],
            source=self.name,
            currency=spec.currency,
            basis="price",
            measure=spec.measure,
            truncated=False,
            fetched_at=dt.datetime(2026, 11, 11, tzinfo=dt.UTC),
        )


def _seeded_database(db_path: Path) -> None:
    """Create and initialise ``db_path``, which the key write routes require to exist."""
    connection = connect(db_path)
    try:
        init_db(connection)
    finally:
        connection.close()


def _client(
    registry: Registry,
    db_path: Path,
    *,
    sources: Mapping[str, Source] | None = None,
) -> TestClient:
    """Return a plain client over an app wired to ``db_path``, optionally with injected sources."""
    application: FastAPI = create_app(registry=registry, db_path=db_path, sources=sources)
    return TestClient(application)


def _stored(db_path: Path) -> list[tuple[str, str]]:
    """Read the ``provider_key`` table **directly**, on a connection of this test's own.

    Deliberately not the route's answer: a route that stored nothing but answered a mask would look
    healthy through the client, and this is the read that catches it.
    """
    connection = connect(db_path)
    try:
        rows = connection.execute("SELECT provider, key FROM provider_key").fetchall()
        return [(str(row["provider"]), str(row["key"])) for row in rows]
    finally:
        connection.close()


def _add(client: TestClient, *, provider: str = FRED, key: str = SENTINEL) -> MaskedKeyOut:
    """Add one key through the route and validate the masked record it answers."""
    response = client.post("/api/settings/keys", json={"provider": provider, "api_key": key})
    assert response.status_code == 200
    return MaskedKeyOut.model_validate(response.json())


# --- the store's own rules -------------------------------------------------------------------
#
# Tested here rather than in test_db.py because they are keystore behaviour, not schema behaviour:
# test_db.py owns the table's constraints, this file owns what the store does with a value.


def test_the_mask_shows_the_last_four_characters_of_a_long_key() -> None:
    """Plan §9 open question 2: four characters is what tells two stored keys apart."""
    assert mask_key(SENTINEL) == f"••••{SENTINEL[-MASK_VISIBLE_CHARS:]}"
    assert mask_key(SENTINEL).endswith("Y123")
    # Everything before the last four is gone, including the part a person would recognise.
    assert "SUPERSECRET" not in mask_key(SENTINEL)


def test_the_mask_discloses_nothing_for_a_key_below_the_visible_length() -> None:
    """A value too short to mask partly is bullets alone, so nothing of it is disclosed."""
    assert mask_key("abcdefghij") == "••••"
    assert mask_key(SENTINEL) != "••••"


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("", "not be empty"),
        ("   ", "not be empty"),
        ("short", "at least"),
        ("key-with-\nnewline", "control characters"),
        ("key-with-\x00null", "control characters"),
    ],
)
def test_a_bad_key_is_refused_by_the_store_naming_the_reason(key: str, reason: str) -> None:
    """The store's validation is what the route leans on, so it is proved without a route.

    A ``ValueError`` is the app's 422: the same class ``validate_threshold`` raises, so the API's
    existing handler answers it and the refusal is the app's ``{"detail": ...}`` shape.
    """
    with pytest.raises(ValueError, match=reason):
        validate_key(key)


def test_a_refusal_never_repeats_the_key() -> None:
    """A 422 is a response body, so the refusal's own text must not carry the value (plan §2.2)."""
    with pytest.raises(ValueError, match="control characters") as caught:
        validate_key("has-a-\ttab-in-it")

    assert "has-a" not in str(caught.value)


def test_a_valid_key_is_stored_exactly_as_given(db_path: Path) -> None:
    """No trimming and no normalisation: a key is stored verbatim or refused."""
    padded = f" {SENTINEL} "
    _seeded_database(db_path)
    connection = connect(db_path)
    try:
        add_or_replace(connection, provider=FRED, key=padded)

        assert read(connection, FRED) == padded
    finally:
        connection.close()


def test_the_store_answers_no_key_before_schema_version_3(db_path: Path) -> None:
    """A database with no ``provider_key`` table reads as "nothing stored", not as an error."""
    connection = connect(db_path)
    try:
        # No init_db: a file with no schema at all is the oldest case.
        assert read(connection, FRED) is None
    finally:
        connection.close()


# --- the four routes -------------------------------------------------------------------------


def test_the_fake_conforms_to_the_source_protocol() -> None:
    """The stand-in is a ``Source``, so the route is driving the real interface and not a stub."""
    assert isinstance(_FakeFred(), Source)


def test_add_answers_a_masked_record_and_never_the_key(registry: Registry, db_path: Path) -> None:
    """The milestone's headline: what comes back is a mask, and the response body has no key."""
    _seeded_database(db_path)
    client = _client(registry, db_path)

    response = client.post("/api/settings/keys", json={"provider": FRED, "api_key": SENTINEL})

    assert response.status_code == 200
    assert SENTINEL not in response.text
    record = MaskedKeyOut.model_validate(response.json())
    assert record.provider == FRED
    assert record.mask == f"••••{SENTINEL[-4:]}"
    assert SENTINEL not in record.mask
    # Stored honestly: the database holds the real value, which is the point of storing it.
    assert _stored(db_path) == [(FRED, SENTINEL)]


def test_the_list_answers_masks_only(registry: Registry, db_path: Path) -> None:
    """Every row the list route answers is a mask, and the key is nowhere in the payload."""
    _seeded_database(db_path)
    client = _client(registry, db_path)
    _add(client)

    response = client.get("/api/settings/keys")

    assert response.status_code == 200
    assert SENTINEL not in response.text
    payload = KeysResponse.model_validate(response.json())
    assert [record.provider for record in payload.keys] == [FRED]
    assert payload.keys[0].mask.endswith(SENTINEL[-4:])


def test_a_second_add_for_one_provider_replaces_rather_than_duplicates(
    registry: Registry, db_path: Path
) -> None:
    """``provider`` is the primary key, so replacement is one upsert and one row survives."""
    _seeded_database(db_path)
    client = _client(registry, db_path)
    _add(client, key="FIRSTKEYVALUE01")

    record = _add(client, key="SECONDKEYVALUE2")

    assert _stored(db_path) == [(FRED, "SECONDKEYVALUE2")]
    assert record.mask.endswith("UE2")
    listed = KeysResponse.model_validate(client.get("/api/settings/keys").json())
    assert len(listed.keys) == 1


def test_remove_answers_204_and_a_second_remove_is_a_404(registry: Registry, db_path: Path) -> None:
    """A delete that happened is a 204; a delete with nothing to do is a 404, not a second 204."""
    _seeded_database(db_path)
    client = _client(registry, db_path)
    _add(client)

    first = client.delete(f"/api/settings/keys/{FRED}")
    second = client.delete(f"/api/settings/keys/{FRED}")

    assert first.status_code == 204
    assert first.text == ""
    assert second.status_code == 404
    assert FRED in second.json()["detail"]
    assert _stored(db_path) == []


def test_remove_unregisters_the_key_so_it_is_no_longer_masked(
    registry: Registry, db_path: Path
) -> None:
    """A removed key is no longer a secret this process holds, so the belt forgets it."""
    _seeded_database(db_path)
    client = _client(registry, db_path)
    _add(client)
    assert SENTINEL in registered_secrets()

    client.delete(f"/api/settings/keys/{FRED}")

    assert SENTINEL not in registered_secrets()


def test_an_unknown_provider_is_a_404_naming_the_keyed_vocabulary(
    registry: Registry, db_path: Path
) -> None:
    """A provider no keyed adapter answers is a 404 on all three routes that name one."""
    _seeded_database(db_path)
    client = _client(registry, db_path)

    add_route = client.post("/api/settings/keys", json={"provider": "yahoo", "api_key": SENTINEL})
    test_route = client.post("/api/settings/keys/yahoo/test")
    remove_route = client.delete("/api/settings/keys/yahoo")

    for response in (add_route, test_route, remove_route):
        assert response.status_code == 404
        assert "yahoo" in response.json()["detail"]
        assert FRED in response.json()["detail"]
    assert _stored(db_path) == []


def test_a_test_on_a_provider_with_no_stored_key_is_a_404(
    registry: Registry, db_path: Path
) -> None:
    """There is no credential to ask about, so the answer is "absent", not "rejected"."""
    _seeded_database(db_path)

    response = _client(registry, db_path).post(f"/api/settings/keys/{FRED}/test")

    assert response.status_code == 404
    assert "no stored key" in response.json()["detail"]


def test_a_test_route_drives_the_injected_provider_and_reports_ok(
    registry: Registry, db_path: Path
) -> None:
    """A stored key is tested against the adapter the app was built with, and reports success."""
    _seeded_database(db_path)
    fake = _FakeFred()
    client = _client(registry, db_path, sources={FRED: fake})
    _add(client)

    response = client.post(f"/api/settings/keys/{FRED}/test")

    assert response.status_code == 200
    assert SENTINEL not in response.text
    answer = KeyTestOut.model_validate(response.json())
    assert answer.ok is True
    assert answer.provider == FRED
    # The fake was asked once, for a spec that carries the provider's symbol.
    assert len(fake.calls) == 1
    assert fake.calls[0].symbols[FRED]


def test_a_test_route_reports_a_rejection_without_the_key(
    registry: Registry, db_path: Path
) -> None:
    """A provider refusing the key is ``ok: false`` with its own message, and no key in it."""
    _seeded_database(db_path)
    fake = _FakeFred(error=SourceUnavailable(f"the provider rejected key {SENTINEL}"))
    client = _client(registry, db_path, sources={FRED: fake})
    _add(client)

    response = client.post(f"/api/settings/keys/{FRED}/test")

    assert response.status_code == 200
    assert SENTINEL not in response.text
    answer = KeyTestOut.model_validate(response.json())
    assert answer.ok is False
    # The message is masked: the adapter's own sentence went through the belt on the way out.
    assert REDACTED in answer.message
    assert "rejected" in answer.message


def test_the_key_list_sits_inside_the_settings_payload_too(
    registry: Registry, db_path: Path
) -> None:
    """``/api/settings`` answers the same masked records, so a screen needs one request."""
    _seeded_database(db_path)
    client = _client(registry, db_path)
    _add(client)

    response = client.get("/api/settings")

    assert response.status_code == 200
    assert SENTINEL not in response.text
    payload = SettingsResponse.model_validate(response.json())
    assert [record.provider for record in payload.keys] == [FRED]
    assert payload.keys[0].mask.endswith(SENTINEL[-4:])
    # Plan D13/R11: no registry entry lists fred, so a key drives nothing yet, and says so.
    assert payload.keys[0].used_by == []


def test_a_used_by_list_names_the_entries_whose_priority_holds_the_provider(
    registry: Registry, db_path: Path
) -> None:
    """``used_by`` is a registry walk, so a provider an entry did list would be named.

    No committed entry lists ``fred`` (plan R11), so the honest assertion has two halves: a stored
    key reports an empty list today, and the walk itself names an entry when its priority contains
    the provider. A test that only asserted ``== []`` would pass on an implementation that always
    answered ``[]``.
    """
    _seeded_database(db_path)
    _add(_client(registry, db_path))

    assert key_usage(registry, [FRED]) == {FRED: []}
    # The same walk with a provider every entry lists names every entry, so it is not a stub.
    assert key_usage(registry, ["yahoo"])["yahoo"] == list(registry.ids)


# --- the leak paths --------------------------------------------------------------------------


def test_a_malformed_sibling_field_is_a_422_with_no_part_of_the_key(
    registry: Registry, db_path: Path
) -> None:
    """Plan §2.2's exact probe: the default handler echoed the whole body here, key included."""
    _seeded_database(db_path)
    client = _client(registry, db_path)

    response = client.post("/api/settings/keys", json={"api_key": SENTINEL})

    assert response.status_code == 422
    body = response.json()
    assert SENTINEL not in response.text
    assert "SUPERSECRET" not in response.text
    (problem,) = body["detail"]
    assert problem["loc"] == ["body", "provider"]
    assert problem["type"] == "missing"
    # The whole point of the handler: no ``input`` key, so nothing of the body is echoed.
    assert "input" not in problem
    # And nothing was stored by the refused request.
    assert _stored(db_path) == []


def test_an_extra_field_on_the_add_body_is_refused_and_echoes_nothing(
    registry: Registry, db_path: Path
) -> None:
    """``extra="forbid"`` makes a typo a refusal, and that refusal must not quote the body."""
    _seeded_database(db_path)
    client = _client(registry, db_path)

    response = client.post(
        "/api/settings/keys",
        json={"provider": FRED, "api_key": SENTINEL, "extra": "typo"},
    )

    assert response.status_code == 422
    assert SENTINEL not in response.text
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["body", "extra"]
    assert "input" not in problem


def test_the_request_model_does_not_render_the_key() -> None:
    """Plan D8/§6 V5: ``repr()`` of the body model must not carry the key field's value.

    ``Field(repr=False)`` removes the field from the rendered form altogether, and the pinned
    ``repr`` below is what says so — an assertion that only searched for the sentinel would also
    pass on a model that rendered ``api_key='<hidden>'``, which is a different (and weaker)
    guarantee.
    """
    rendered = repr(KeyIn(provider=FRED, api_key=SENTINEL))

    assert SENTINEL not in rendered
    assert rendered == "KeyIn(provider='fred')"
    # A model dump *does* carry it — which is why no route logs or returns a body.
    assert KeyIn(provider=FRED, api_key=SENTINEL).model_dump()["api_key"] == SENTINEL


def test_the_validation_handler_is_registered_on_the_real_app() -> None:
    """The 422 fix is a handler on the app, not a route's private behaviour (plan D6)."""
    application = create_app(frontend_dist=Path("/nonexistent/dist"))

    assert RequestValidationError in application.exception_handlers


def test_a_non_key_validation_failure_keeps_its_locator(registry: Registry, db_path: Path) -> None:
    """The handler drops ``input`` and *keeps* the shape the existing locator tests read.

    ``tests/test_api_schemas.py`` and ``tests/test_api_series.py`` assert
    ``detail[0]["loc"] == ["query", …]``; this handler must not reformat them into a string.
    """
    response = _client(registry, db_path).get("/api/markets", params={"crash": "nonsense"})

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["type"] == "literal_error"
    assert problem["loc"] == ["query", "crash"]
    assert isinstance(problem["msg"], str)


# --- the belt over log records ---------------------------------------------------------------


def _capture(caplog: pytest.LogCaptureFixture) -> None:
    """Enable a root-level capture at DEBUG, which is louder than the leak's INFO.

    ``caplog.set_level`` with no logger argument configures the root logger, which is what a
    ``--log-level info`` uvicorn does; the deliberately hostile level is the point (plan §7.3).
    """
    caplog.set_level(logging.DEBUG)


def test_an_httpx_access_line_is_redacted(caplog: pytest.LogCaptureFixture) -> None:
    """Plan §2.1/§6 V3: the exact line ``httpx`` emits, with a registered key in its query string.

    The level is raised **on the ``httpx`` logger itself**, which deliberately undoes the prevention
    :func:`app.main.create_app` installs. That is the hostile configuration the plan asks for: if
    someone later runs uvicorn with ``--log-level info`` (or a dependency calls
    ``basicConfig(level=INFO)``), the line is emitted and the belt — not the level — must be what
    keeps the key out of it.
    """
    register_secret(SENTINEL)
    caplog.set_level(logging.DEBUG, logger="httpx")

    logging.getLogger("httpx").info(
        'HTTP Request: GET %s "HTTP/1.1 200 OK"',
        f"https://api.stlouisfed.org/fred/series/observations?api_key={SENTINEL}&file_type=json",
    )

    assert SENTINEL not in caplog.text
    assert REDACTED in caplog.text
    # The line still names the endpoint, so the redaction masks the key and nothing else.
    assert "api.stlouisfed.org" in caplog.text


def test_a_late_added_handler_still_sees_a_redacted_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The case a root-logger filter misses: a handler added *after* the belt was installed.

    This is what ``pytest``'s ``caplog`` and uvicorn's own logging configuration both do, and it is
    the reason :func:`app.redaction.install` wraps the record factory rather than only filtering the
    root logger (see that module's docstring).
    """
    register_secret(SENTINEL)
    _capture(caplog)
    late_handler = logging.StreamHandler()
    late_logger = logging.getLogger("a-logger-this-codebase-does-not-own")
    late_logger.addHandler(late_handler)
    late_logger.setLevel(logging.DEBUG)
    try:
        late_logger.info("fetching with key=%s", SENTINEL)
    finally:
        late_logger.removeHandler(late_handler)

    assert SENTINEL not in caplog.text
    assert REDACTED in caplog.text


def test_an_exception_traceback_is_redacted(caplog: pytest.LogCaptureFixture) -> None:
    """Plan §6 V7: a traceback printed by a handler at ERROR must not carry the key either."""
    register_secret(SENTINEL)
    _capture(caplog)

    try:
        raise RuntimeError(f"the request failed for {SENTINEL}")
    except RuntimeError:
        logging.getLogger("uvicorn.error").exception("a request failed")

    assert SENTINEL not in caplog.text
    assert "RuntimeError" in caplog.text


def test_a_record_with_no_registered_secret_is_untouched(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The belt costs one truth test per record and changes nothing when it holds no secret."""
    _capture(caplog)

    logging.getLogger("any").info("a plain line with %s", "ordinary text")

    assert "a plain line with ordinary text" in caplog.text


def test_a_short_value_is_not_registered() -> None:
    """A one- or two-character "secret" occurs inside ordinary words, so it is never registered."""
    register_secret("ab")

    assert "ab" not in registered_secrets()


def test_a_stored_key_is_registered_by_the_add_route(registry: Registry, db_path: Path) -> None:
    """Storing a key arms the belt, so the process holding a key is protected from then on."""
    _seeded_database(db_path)

    _add(_client(registry, db_path))

    assert SENTINEL in registered_secrets()


# --- the database file's permissions ---------------------------------------------------------


@_posix_only
def test_a_stored_key_locks_the_database_file(db_path: Path) -> None:
    """Plan §6 V8: a freshly created database holding a key is readable only by its owner.

    The sidecars are the part V8's wording misses: ``connect`` puts every database in WAL mode, so
    the key is in ``market.db-wal`` too, a separate file with its own mode. Whichever sidecars exist
    at this moment must be locked as well.
    """
    _seeded_database(db_path)
    connection = connect(db_path)
    try:
        add_or_replace(connection, provider=FRED, key=SENTINEL)

        locked = restrict_permissions(db_path)

        assert db_path in locked
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
        for sidecar in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            if sidecar.is_file():
                assert sidecar in locked
                assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600
    finally:
        connection.close()


@_posix_only
def test_a_chmod_that_cannot_be_applied_does_not_raise(tmp_path: Path) -> None:
    """A filesystem that refuses ``chmod`` must not turn a key-add into a 500.

    The path does not exist, which reaches the same "nothing to lock" branch a FAT mount or a
    network share takes: the function reports no locked paths rather than raising.
    """
    assert restrict_permissions(tmp_path / "absent.db") == ()


def test_the_write_routes_refuse_a_missing_database_naming_the_fix(
    registry: Registry, tmp_path: Path
) -> None:
    """A key write never answers from ``get_connection``'s in-memory stand-in."""
    absent = tmp_path / "absent.db"
    client = _client(registry, absent)

    response = client.post("/api/settings/keys", json={"provider": FRED, "api_key": SENTINEL})

    assert response.status_code == 409
    assert "make ingest" in response.json()["detail"]
    assert not absent.exists()


def test_the_write_routes_refuse_a_database_without_the_table(
    registry: Registry, tmp_path: Path
) -> None:
    """A file from before schema version 3 is refused rather than migrated by a request."""
    old = tmp_path / "old.db"
    connection = sqlite3.connect(str(old), isolation_level=None)
    connection.execute("CREATE TABLE series (id TEXT PRIMARY KEY) STRICT")
    connection.commit()
    connection.close()

    response = _client(registry, old).post(
        "/api/settings/keys", json={"provider": FRED, "api_key": SENTINEL}
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "provider_key" in detail
    assert "make ingest" in detail
