"""Static hosting: the built shell is served at / and at client-side routes."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import FRONTEND_DIST
from app.main import app, create_app

# A minimal stand-in for Vite's output: same shape, not the same bytes.
SHELL = (
    '<!doctype html><html lang="en"><head><title>Market Analysis</title></head>'
    '<body><div id="root"></div></body></html>'
)
SKIP_REASON = "frontend/dist is missing; run 'make build' first"

needs_build = pytest.mark.skipif(
    not (FRONTEND_DIST / "index.html").is_file(),
    reason=SKIP_REASON,
)


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    """Build a throwaway dist holding the shell and one hashed asset, as Vite writes it."""
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log('shell');\n")
    (tmp_path / "index.html").write_text(SHELL)
    return tmp_path


@pytest.fixture
def client(dist: Path) -> TestClient:
    """Return a client over an app built against the fixture dist."""
    return TestClient(create_app(frontend_dist=dist))


def test_shell_served_at_root(client: TestClient) -> None:
    """GET / answers with the shell HTML, not a 404."""
    response = client.get("/")

    assert response.status_code == 200
    assert 'id="root"' in response.text
    assert "text/html" in response.headers["content-type"]


@pytest.mark.parametrize("path", ["/markets/btc", "/markets/btc/overview"])
def test_spa_fallback_serves_shell(client: TestClient, path: str) -> None:
    """A nested client-side route falls back to the same shell."""
    response = client.get(path)

    assert response.status_code == 200
    assert 'id="root"' in response.text
    assert "text/html" in response.headers["content-type"]


def test_asset_is_served(client: TestClient) -> None:
    """A file under assets/ is served by the mount, not by the shell fallback."""
    response = client.get("/assets/index-abc123.js")

    assert response.status_code == 200
    assert response.text == "console.log('shell');\n"
    assert "text/html" not in response.headers["content-type"]


def test_api_route_survives_catch_all(client: TestClient) -> None:
    """/api/health keeps its JSON contract with the frontend mounted."""
    response = client.get("/api/health")

    assert response.status_code == 200
    # The field, not the whole body: the payload gained as_of/stale/counts when the route became a
    # real report, and this test exists to prove the catch-all did not swallow the API route.
    assert response.json()["status"] == "ok"


def test_unknown_api_path_is_not_the_shell(client: TestClient) -> None:
    """An API typo is a 404, not a 200 carrying index.html."""
    response = client.get("/api/nope")

    assert response.status_code == 404


def test_no_shell_without_a_build(tmp_path: Path) -> None:
    """With no index.html the app stays API-only instead of failing at import."""
    empty = TestClient(create_app(frontend_dist=tmp_path))

    assert empty.get("/").status_code == 404
    assert empty.get("/api/health").status_code == 200


@needs_build
def test_built_shell_served() -> None:
    """GET / on the real app returns the freshly built shell."""
    response = TestClient(app).get("/")

    assert response.status_code == 200
    assert 'id="root"' in response.text


@needs_build
def test_built_spa_fallback() -> None:
    """A nested route on the real app returns the built shell, not a 404."""
    response = TestClient(app).get("/markets/anything")

    assert response.status_code == 200
    assert 'id="root"' in response.text
