"""The route table plan §4.1 owes, as one equality between a declared list and the app's own.

This module is the phase's exit condition made mechanical: **every declared route exists, and every
route is declared**. A route added to a router without a row here fails the set comparison, which is
the point — the failure lands in the same commit as the route rather than in a review nobody runs.

Three facts about this FastAPI version shape how the enumeration has to be written, and all three
were probed against this checkout rather than assumed:

1. **``app.routes`` does not see the routes.** ``create_app`` includes nine routers, and this
   version keeps each inclusion as one ``_IncludedRouter`` node whose ``path`` and ``methods`` are
   both ``None``; walking ``app.routes`` alone yields those nine nodes plus ``/openapi.json``,
   ``/docs``, ``/docs/oauth2-redirect`` and ``/redoc``. ``test_api_settings.py`` records the same
   thing for its three-path assertion.
2. **``app.openapi()["paths"]`` does flatten them**, so that is the document the equality is stated
   against: it is also the contract a client actually reads.
3. **A duplicate registration is invisible in both** — a second ``(path, method)`` from another
   router is one key in the paths dict, and Starlette dispatches to the first match. So the
   duplicate check needs the raw route objects, which are reachable through the inclusion node's
   ``original_router``; :func:`_raw_api_routes` walks it and the test asserts the walk still agrees
   with the document, so a future FastAPI that changes the node shape fails loudly instead of
   quietly checking nothing.

**Two departures from the milestone's wording, both recorded rather than smuggled.**

* The milestone says this module "builds the app once over the committed bundle". It does not
  ingest anything, and the reason is that the claim is data-independent: the route table is a
  property of ``create_app``'s wiring, and a 3.5 s ingest would buy an assertion this module does
  not make. The app is built the same way the rest of the suite builds a cheap one — with
  ``frontend_dist`` pointing at a path that does not exist — and that argument is load-bearing
  rather than cosmetic: :func:`app.main._mount_frontend` returns early only when ``index.html`` is
  absent, so an app built after ``make build`` would also register ``/assets`` and the SPA
  catch-all, and this tier would mean something different on a built checkout.
* The milestone says "walks ``app.routes``". It walks the inclusion nodes as described above,
  because walking ``app.routes`` as written sees no route at all.

The second test here is not in the milestone's sentence and is worth its line: it scans the OpenAPI
document for a key-bearing **query or path** parameter, which is plan §6 V4 (``uvicorn``'s access
format includes the request line, so a ``?api_key=…`` route would write the key into the access log
with no logging configuration involved) turned from a README rule into a failing test. A later route
that took a key in a query string would otherwise pass every other test in the phase.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from app.main import create_app

# Plan §4.1's nineteen routes plus phase 7's one addition and phase 8's three — twenty-three in
# all, in the plan's order, spelled the way the app spells them. The twentieth is ``GET …/peaks``,
# which plan §2.1 adds as phase 7's own route and which phase 5's table therefore does not list; the
# twenty-first is ``GET /api/compare``, the twenty-second ``POST /api/markets`` and the
# twenty-third ``PUT /api/settings/backtest`` — phase 8's milestones 1, 3 and 4. Plan §4.1 counts 23
# for the whole phase, and the table below now reaches it.
#
# The plan's table says ``{id}``; every market route in ``app/api/`` spells the parameter
# ``{market_id}``, and refresh spells ``{run_id}`` and keys spell ``{provider}``. The table has to
# use the app's own spelling or the equality is unsatisfiable, so the correspondence is recorded
# here instead: plan ``{id}`` → ``{market_id}`` (routes 3-8), and ``{run_id}``/``{provider}`` are
# the plan's own names for the other two families.
DECLARED_ROUTES: tuple[tuple[str, str], ...] = (
    # health
    ("GET", "/api/health"),
    # markets
    ("GET", "/api/markets"),
    ("POST", "/api/markets"),
    ("GET", "/api/markets/{market_id}"),
    # series and statistics
    ("GET", "/api/markets/{market_id}/series"),
    ("GET", "/api/markets/{market_id}/stats"),
    # episodes, pace and backtest
    ("GET", "/api/markets/{market_id}/episodes"),
    ("GET", "/api/markets/{market_id}/pace"),
    ("POST", "/api/markets/{market_id}/backtest"),
    # peaks, the one route phase 7 adds
    ("GET", "/api/markets/{market_id}/peaks"),
    # compare: the overlay, the correlation matrix and the crash timeline (phase 8 M1)
    ("GET", "/api/compare"),
    # settings
    ("GET", "/api/settings"),
    ("PUT", "/api/settings/thresholds"),
    ("POST", "/api/settings/thresholds/reset"),
    ("PUT", "/api/settings/backtest"),
    # keys, which are settings' writable half
    ("GET", "/api/settings/keys"),
    ("POST", "/api/settings/keys"),
    ("POST", "/api/settings/keys/{provider}/test"),
    ("DELETE", "/api/settings/keys/{provider}"),
    # refresh
    ("POST", "/api/refresh"),
    ("GET", "/api/refresh/{run_id}"),
    ("GET", "/api/refresh/{run_id}/events"),
    ("GET", "/api/refresh/latest"),
)

# Plan §4.1's own count, stated once so an edit that removes a row from both the table and the app
# is a visible test change rather than a quietly smaller contract.
DECLARED_ROUTE_COUNT = 23

# The prefix the API owns. Everything under it is a route this phase owes; everything outside it is
# FastAPI's own document routes or the SPA catch-all, neither of which is part of §4.1.
API_PREFIX = "/api"

# The names a key must never travel under in a query string or a path segment (plan §6 V4). The set
# is generous on purpose: a route spelling it ``token`` or ``apikey`` is the same leak.
FORBIDDEN_KEY_PARAMETER_NAMES = frozenset(
    {"api_key", "apikey", "api-key", "key", "token", "access_token", "secret"}
)


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> FastAPI:
    """Build the app once, with no frontend on disk, so the inventory is the API's alone.

    ``frontend_dist`` names an absent directory rather than the real ``frontend/dist`` so that this
    module's answer cannot depend on whether ``make build`` has run in the checkout (module
    docstring). No database is passed because no route is called: building the app opens nothing.
    """
    absent = tmp_path_factory.mktemp("no-frontend") / "dist"
    return create_app(frontend_dist=absent)


def _iter_leaf_routes(routes: Iterable[Any]) -> Iterator[Any]:
    """Yield every real route, descending through this FastAPI's router-inclusion nodes.

    An inclusion node is recognised by its ``original_router`` attribute; anything else with a
    ``path`` is a route. The descent is what makes the duplicate check in
    :func:`test_no_route_is_registered_twice` possible at all — see the module docstring.
    """
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _iter_leaf_routes(included.routes)
            continue
        yield route


def _raw_api_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Return ``(method, path)`` for every API route the app really registered, duplicates kept.

    Read off the route objects rather than the document, because this is the enumeration a duplicate
    is visible in. Paths outside :data:`API_PREFIX` are skipped: the document routes and the SPA
    catch-all are not §4.1's business.
    """
    table: list[tuple[str, str]] = []
    for route in _iter_leaf_routes(app.routes):
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if not isinstance(path, str) or not path.startswith(API_PREFIX) or not methods:
            continue
        for method in sorted(methods):
            table.append((str(method).upper(), path))
    return table


def _documented_api_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Return ``(method, path)`` for every API operation in the app's OpenAPI document."""
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    table: list[tuple[str, str]] = []
    for path, operations in paths.items():
        if not path.startswith(API_PREFIX):
            continue
        for method in operations:
            table.append((str(method).upper(), path))
    return table


def _describe(routes: Iterable[tuple[str, str]]) -> str:
    """Render a route table as one sorted line per route, for a failure message worth reading."""
    return "\n".join(f"  {method} {path}" for method, path in sorted(routes))


def _schema_properties(schema: dict[str, Any], components: dict[str, Any]) -> dict[str, Any]:
    """Return a schema's own property names, following a local ``$ref`` one level.

    A body model is emitted as ``{"$ref": "#/components/schemas/KeyIn"}`` rather than inlined —
    probed against this checkout, and the reason the first version of the scan below found nothing.
    One level is all a Pydantic body model needs here, and a deeper chain is a shape this scan does
    not claim to walk: an unresolvable reference answers an empty mapping, which the positive
    control in :func:`test_no_route_takes_a_key_in_a_query_parameter_or_a_path_segment` catches.
    """
    reference = schema.get("$ref")
    if isinstance(reference, str):
        name = reference.rsplit("/", 1)[-1]
        resolved = components.get(name, {})
        return dict(resolved.get("properties", {})) if isinstance(resolved, dict) else {}
    return dict(schema.get("properties", {}))


def test_the_declared_table_is_twenty_three_distinct_routes() -> None:
    """The table's count, asserted against itself before it is compared to anything.

    The set equality below cannot see this: a table that lost one row and gained another would still
    be a set. This is the assertion that makes "twenty-three" a number rather than an adjective.
    """
    assert len(DECLARED_ROUTES) == DECLARED_ROUTE_COUNT
    assert len(set(DECLARED_ROUTES)) == DECLARED_ROUTE_COUNT


def test_every_declared_route_exists_and_every_route_is_declared(app: FastAPI) -> None:
    """The phase's exit condition: the table and the app agree, in both directions.

    Both halves matter and they fail for different mistakes. A declared route the app does not serve
    is a table row that promises something absent; an app route the table omits is a route that
    shipped without a contract test — the failure the milestone exists to make automatic.
    """
    declared = set(DECLARED_ROUTES)
    actual = set(_documented_api_routes(app))

    missing = declared - actual
    assert not missing, f"declared in §4.1 but not served by the app:\n{_describe(missing)}"

    undeclared = actual - declared
    assert not undeclared, (
        "served by the app but missing from DECLARED_ROUTES — a route was added without a contract "
        f"test:\n{_describe(undeclared)}"
    )

    assert actual == declared


def test_no_route_is_registered_twice(app: FastAPI) -> None:
    """Two routers registering one ``(path, method)`` is a route only one of them serves.

    A ``set`` comparison cannot see this and neither can the OpenAPI document — the second
    registration overwrites the first's entry and Starlette dispatches to whichever route matched
    first. So the count is taken over the raw route objects, which is why
    :func:`_iter_leaf_routes` descends into the inclusion nodes.

    The second assertion is the guard on the mechanism: if a FastAPI upgrade renames the inclusion
    node's ``original_router``, the raw walk would find nothing, every count would be zero, and this
    test would pass while proving nothing. Requiring the raw enumeration to equal the documented one
    turns that into a failure that names the cause.
    """
    raw = _raw_api_routes(app)

    duplicated = {route: count for route, count in Counter(raw).items() if count > 1}
    assert not duplicated, f"registered more than once:\n{_describe(duplicated)}"

    assert set(raw) == set(_documented_api_routes(app)), (
        "the raw route walk and the OpenAPI document disagree, so the walk is no longer reading "
        "the app's real routes — check _iter_leaf_routes against this FastAPI version's "
        "router-inclusion node"
    )


def test_no_route_takes_a_key_in_a_query_parameter_or_a_path_segment(app: FastAPI) -> None:
    """Plan §6 V4: a key in the URL is a key in ``uvicorn.access``'s request line.

    ``uvicorn``'s access format is ``'%(client_addr)s - "%(request_line)s" %(status_code)s'`` and a
    request line includes the query string, so a ``?api_key=…`` route writes the key into the access
    log on every request with no logging configuration involved — the one leak path the belt cannot
    cover, because the log line is written by the server rather than by Python logging.

    The rule is therefore structural: keys travel in a JSON body only (the add route) or never at
    all (the test and remove routes name the *provider* in the path and read the stored key
    themselves). This test is that rule as a failing check rather than a paragraph in ``README.md``.

    The positive control at the end is what keeps the scan honest: the OpenAPI document does expose
    body property names, so a query-parameter scan over this same document is scanning a real
    description of each route rather than a document with nothing in it.
    """
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    components: dict[str, Any] = app.openapi().get("components", {}).get("schemas", {})
    offenders: list[str] = []
    body_carries_a_key = False

    for path, operations in paths.items():
        if not path.startswith(API_PREFIX):
            continue
        for method, operation in operations.items():
            for parameter in operation.get("parameters", []):
                where = str(parameter.get("in", ""))
                name = str(parameter.get("name", ""))
                if where in {"query", "path"} and name.lower() in FORBIDDEN_KEY_PARAMETER_NAMES:
                    offenders.append(f"{method.upper()} {path} takes {name!r} in {where}")
            body = operation.get("requestBody", {})
            schema = body.get("content", {}).get("application/json", {}).get("schema", {})
            if any(
                str(name).lower() in FORBIDDEN_KEY_PARAMETER_NAMES
                for name in _schema_properties(schema, components)
            ):
                body_carries_a_key = True

    assert not offenders, "a key must never travel in the URL:\n" + "\n".join(offenders)
    assert body_carries_a_key, (
        "no route was found carrying a key in a JSON body, so this scan may be reading an empty "
        "document rather than the app's — check the requestBody shape it walks"
    )


def test_the_frontend_never_contributes_an_api_route(tmp_path: Path) -> None:
    """A built checkout registers more routes, and none of them is under the API prefix.

    The inventory above is deliberately taken with no frontend on disk, so this is the other half:
    with the shell mounted, the catch-all and the ``/assets`` mount appear — and the API's own
    inventory must not move. Otherwise the tier would mean something different after ``make build``,
    which is exactly what the ``frontend_dist`` argument in the fixture prevents.
    """
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>shell</body></html>", encoding="utf-8")
    built = create_app(frontend_dist=dist)

    assert set(_documented_api_routes(built)) == set(DECLARED_ROUTES)
    assert set(_raw_api_routes(built)) == set(DECLARED_ROUTES)
    # The shell really was mounted, so the assertion above is about an app with a catch-all.
    assert any(getattr(route, "path", "") == "/{full_path:path}" for route in built.routes)
