"""`PUBLIC_READ_ONLY`: only the public read routes exist."""

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.routing import Mount

from app.core.config import Settings
from app.db.session import get_db
from app.main import app as default_app
from app.main import create_app
from app.routers import metadata

ALLOWED = {
    ("GET", "/health"),
    ("GET", "/api/v1/tags"),
    ("GET", "/api/v1/clusters"),
    ("POST", "/api/v1/utilities/search"),
    ("POST", "/api/v1/utilities/search/clusters"),
    ("GET", "/api/v1/utilities/{point_id}"),
}


def _walk(app: FastAPI) -> set[tuple[str, str]]:
    """Every `(method, path)` the app serves. Fails on a kind of route it does not know."""
    found: set[tuple[str, str]] = set()

    def visit(routes, prefix: str) -> None:
        for route in routes:
            # FastAPI wraps an included router instead of flattening it into `app.routes`.
            included = getattr(route, "original_router", None)
            if included is not None:
                visit(included.routes, prefix + route.include_context.prefix)
            elif isinstance(route, Mount):
                found.add(("MOUNT", prefix + route.path))
            else:
                found.update((method, prefix + route.path) for method in route.methods)

    visit(app.routes, "")
    return found


@pytest.fixture
def read_only_app() -> FastAPI:
    return create_app(Settings(public_read_only=True))


@pytest.fixture
def read_only_client(read_only_app: FastAPI, seeded_db: Session) -> TestClient:
    read_only_app.dependency_overrides[get_db] = lambda: seeded_db
    return TestClient(read_only_app)


def test_only_the_allowed_routes_are_mounted(read_only_app: FastAPI) -> None:
    assert _walk(read_only_app) == ALLOWED


def test_every_other_route_answers_404(read_only_app: FastAPI) -> None:
    client = TestClient(read_only_app)
    others = _walk(default_app) - ALLOWED
    assert len(others) > 30, "the walk found too few routes to prove anything"

    for method, path in sorted(others):
        concrete = re.sub(r"\{[^}]+\}", "1", path)
        response = client.request("GET" if method == "MOUNT" else method, concrete)
        assert response.status_code == 404, f"{method} {concrete}"
    for path in ("/panel/static/panel.css", "/panel/login", "/docs", "/redoc", "/openapi.json"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json()["error"]["code"] == "NOT_FOUND"


def test_a_new_route_stays_private(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metadata.router, "routes", list(metadata.router.routes))
    metadata.router.add_api_route("/brand-new", lambda: {}, methods=["GET"])

    assert _walk(create_app(Settings(public_read_only=True))) == ALLOWED


def test_a_missing_public_route_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = [route for route in metadata.router.routes if route.path != "/clusters"]
    monkeypatch.setattr(metadata.router, "routes", kept)

    with pytest.raises(RuntimeError, match="/clusters"):
        create_app(Settings(public_read_only=True))


def test_the_public_routes_work(read_only_client: TestClient) -> None:
    api = "/api/v1"
    assert read_only_client.get("/health").status_code == 200
    assert read_only_client.get(f"{api}/clusters").json()["items"]
    assert read_only_client.get(f"{api}/tags").json()["items"]

    found = read_only_client.post(f"{api}/utilities/search", json={}).json()
    assert found["total"] > 0
    cells = read_only_client.post(
        f"{api}/utilities/search/clusters",
        json={"spatial_filter": {"bbox": [13.0, 52.3, 13.8, 52.7]}},
    ).json()
    assert cells["total"] == found["total"]
    point_id = found["features"][0]["id"]
    assert read_only_client.get(f"{api}/utilities/{point_id}").status_code == 200


def test_an_authorization_header_changes_nothing_here(read_only_client: TestClient) -> None:
    bad = {"Authorization": "Bearer not-a-token"}
    # As in the default mode: routes that never look at it serve, the others refuse a bad token.
    assert read_only_client.get("/api/v1/tags", headers=bad).status_code == 200
    response = read_only_client.post("/api/v1/utilities/search", json={}, headers=bad)
    assert response.status_code == 401


def test_the_default_mode_serves_everything() -> None:
    client = TestClient(default_app)
    assert ALLOWED < _walk(default_app)
    assert client.get("/panel/login").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200
    # A wrong method keeps its own answer outside the read-only mode.
    assert client.put("/api/v1/tags").status_code == 405


@pytest.mark.parametrize(
    "settings",
    [
        {"vercel": True, "jwt_secret": "x" * 32},
        {"vercel": True, "public_read_only": True},
        {"environment": "production", "public_read_only": True},
    ],
)
def test_a_forgotten_variable_stops_the_start(settings: dict[str, object]) -> None:
    with pytest.raises(RuntimeError, match="must be"):
        create_app(Settings(**settings))


def test_the_public_settings_start() -> None:
    create_app(
        Settings(vercel=True, environment="production", public_read_only=True, jwt_secret="x" * 32)
    )
