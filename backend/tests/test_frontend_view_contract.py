"""The cross-language pin: ``view_contract.json`` is ``SeriesViewQuery``, field for field.

The frontend's ``ViewState`` (``frontend/src/api/types.ts``) has to mirror this backend's query
model exactly — the same twelve names, in the same order, with the same defaults — because
``SeriesViewQuery`` is both the query the browser sends and the ``view`` echo every analysis
response carries. Nothing in either language can check the other on its own, so this module is the
joint:

    SeriesViewQuery  ──(this test)──  view_contract.json  ──(client.test.ts)──  DEFAULT_VIEW

The fixture is generated, never hand-typed: it is the JSON ``SeriesViewQuery()`` dumps, as recorded
by the milestone's offline ingest, and the assertion below re-derives that object and
compares it whole. Comparing the *whole* object catches both failures that matter, and they are
different failures:

* **A thirteenth setting.** Equality of ``list(...)`` rather than of the dictionaries, so a field
  added to ``SeriesViewQuery`` fails here even if the frontend would never send it — the alternative
  is a browser control that silently does nothing.
* **A changed default.** Equality of the values, so ``volatility_k`` drifting from ``1.5`` fails
  here rather than as a frontend request that means something different from the CLI's.

``test_api_schemas.py`` already pins this model against ``SeriesView``; the last test below restates
the half of that chain this module depends on, so a single file names the whole path from the
analysis layer to the committed fixture.

Runs against no database and no network: it reads one JSON file and imports one model.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from app.analysis.settings import SeriesView
from app.api.schemas import SeriesViewQuery

# ``parents[2]`` is the repository root: this file lives at ``backend/tests/``.
CONTRACT_PATH = (
    Path(__file__).resolve().parents[2] / "frontend/src/api/__fixtures__/view_contract.json"
)


def _contract() -> dict[str, object]:
    """Return the committed fixture as a mapping, refusing anything but a JSON object.

    Annotated as ``object`` and narrowed here rather than declared ``dict[str, Any]``: mypy's strict
    mode treats ``json.loads``'s ``Any`` return as a ``no-any-return`` error when it is handed back
    from a function that promises a real type, and the explicit narrowing is what makes the promise
    true instead of assumed.
    """
    loaded: object = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{CONTRACT_PATH} must hold a JSON object"
    return {str(key): value for key, value in loaded.items()}


def test_the_fixture_has_the_query_models_field_names_in_order() -> None:
    """Twelve names, in the model's own order — a thirteenth setting fails here, not in the UI."""
    assert list(_contract()) == list(SeriesViewQuery.model_fields)


def test_the_fixture_has_the_query_models_defaults() -> None:
    """Every default, by value — a changed default fails here, not silently in a request."""
    assert _contract() == json.loads(SeriesViewQuery().model_dump_json())


def test_the_fixture_dates_are_iso_or_null() -> None:
    """The three date fields are ``YYYY-MM-DD`` strings or ``null``, which is what the URL carries.

    The frontend types them as ``string`` rather than ``Date`` on this evidence: the wire, a date
    input and a query parameter all agree on the text, so no boundary needs a timezone.
    """
    contract = _contract()

    for name in ("start", "end", "rebase_at"):
        assert contract[name] is None


def test_the_query_model_still_agrees_with_the_analysis_layers_view() -> None:
    """``SeriesViewQuery``'s names and defaults are ``SeriesView``'s — the other joint of the chain.

    A mirror of ``test_api_schemas.py``'s drift test, kept here so this file names the whole path
    from the analysis layer through the fixture to the frontend. If either joint moves, this module
    fails; if both moved together, the frontend's half would be wrong and nothing here would say so.
    """
    view_fields = dataclasses.fields(SeriesView)

    assert list(SeriesViewQuery.model_fields) == [field.name for field in view_fields]
    assert SeriesViewQuery().model_dump() == {
        field.name: getattr(SeriesView(), field.name) for field in view_fields
    }
