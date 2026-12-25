"""Metadata endpoint tests (`GET /clusters`, `GET /tags`, `POST /tags`).

Exercised through FastAPI (`client` fixture) against seeded test data. `client` and
`seeded_db` share the same function-scoped `db_session`, so the request sees the seeded
rows inside the rolled-back test transaction. Callers for the write path are inserted
directly, mirroring `test_moderation`/`test_suggestions`.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.models import Cluster, User, UserRole
from app.db.seed import CLUSTER_BOUNDS, CLUSTER_NAME, CLUSTER_TIMEZONE, TAGS

TAGS_URL = "/api/v1/tags"


def _make_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(email=f"{uuid.uuid4().hex}@example.com", username=uuid.uuid4().hex[:12], role=role)
    db.add(user)
    db.flush()
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(user.id, user.role, user.token_version)
    return {"Authorization": f"Bearer {token}"}


def test_list_clusters_returns_seeded_cluster(client: TestClient, seeded_db: Session) -> None:
    response = client.get("/api/v1/clusters")
    assert response.status_code == 200

    items = response.json()["items"]
    assert len(items) == 1
    cluster = items[0]
    assert set(cluster) == {"id", "name", "timezone", "is_active", "bounds"}
    assert cluster["name"] == CLUSTER_NAME
    assert cluster["timezone"] == CLUSTER_TIMEZONE
    assert cluster["is_active"] is True
    # The box the app refuses an out-of-area coordinate against, in [W, S, E, N] order.
    min_lon, min_lat, max_lon, max_lat = CLUSTER_BOUNDS
    assert cluster["bounds"] == {
        "min_lon": min_lon,
        "min_lat": min_lat,
        "max_lon": max_lon,
        "max_lat": max_lat,
    }


def test_cluster_without_bounds_reports_null(client: TestClient, seeded_db: Session) -> None:
    """No box means no limit, and the client must be able to tell that from an empty one."""
    cluster = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    cluster.min_lon = cluster.min_lat = cluster.max_lon = cluster.max_lat = None
    seeded_db.flush()

    items = client.get("/api/v1/clusters").json()["items"]
    assert items[0]["bounds"] is None


def test_list_tags_returns_seeded_tags_sorted_by_name(
    client: TestClient, seeded_db: Session
) -> None:
    response = client.get("/api/v1/tags")
    assert response.status_code == 200

    items = response.json()["items"]
    assert len(items) == len(TAGS)
    for tag in items:
        assert set(tag) == {"id", "name", "display_name"}

    names = [tag["name"] for tag in items]
    assert set(names) == set(TAGS)
    assert names == sorted(names)
    # display_name matches the seed mapping.
    assert {tag["name"]: tag["display_name"] for tag in items} == TAGS


def test_metadata_endpoints_on_empty_db(client: TestClient) -> None:
    # No seed: endpoints return an empty envelope rather than erroring.
    assert client.get("/api/v1/clusters").json() == {"items": []}
    assert client.get("/api/v1/tags").json() == {"items": []}


# --------------------------------------------------------------------------------------
# POST /tags
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [UserRole.MODERATOR, UserRole.ADMIN])
def test_create_tag_allows_moderator_and_admin(
    client: TestClient, seeded_db: Session, role: UserRole
) -> None:
    name = f"tag_{uuid.uuid4().hex[:8]}"
    response = client.post(
        TAGS_URL,
        json={"name": name, "display_name": "Cooling Zone"},
        headers=_bearer(_make_user(seeded_db, role=role)),
    )
    assert response.status_code == 201

    body = response.json()
    assert set(body) == {"id", "name", "display_name"}
    assert (body["name"], body["display_name"]) == (name, "Cooling Zone")

    # Immediately part of the vocabulary the client reads.
    listed = client.get(TAGS_URL).json()["items"]
    assert name in {tag["name"] for tag in listed}


def test_create_tag_rejects_user_and_anonymous(client: TestClient, seeded_db: Session) -> None:
    payload = {"name": "cooling_zone", "display_name": "Cooling Zone"}
    assert client.post(TAGS_URL, json=payload).status_code == 401
    forbidden = client.post(TAGS_URL, json=payload, headers=_bearer(_make_user(seeded_db)))
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"


def test_create_tag_conflicts_on_existing_name(client: TestClient, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    existing = next(iter(TAGS))
    response = client.post(
        TAGS_URL, json={"name": existing, "display_name": "Duplicate"}, headers=_bearer(mod)
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"name": "Cooling Zone", "display_name": "X"}, id="spaces-and-caps"),
        pytest.param({"name": "cooling-zone", "display_name": "X"}, id="hyphen"),
        pytest.param({"name": "_cooling", "display_name": "X"}, id="leading-underscore"),
        pytest.param({"name": "", "display_name": "X"}, id="empty-name"),
        pytest.param({"name": "cooling", "display_name": ""}, id="empty-display-name"),
        pytest.param({"name": "cooling"}, id="missing-display-name"),
        pytest.param({"name": "cooling", "display_name": "X", "icon": "snow"}, id="unknown-field"),
    ],
)
def test_create_tag_rejects_invalid_payloads(
    client: TestClient, seeded_db: Session, payload: dict
) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    response = client.post(TAGS_URL, json=payload, headers=_bearer(mod))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_created_tag_is_usable_in_a_suggestion(client: TestClient, seeded_db: Session) -> None:
    """The point of the endpoint: a fresh name passes `suggest`'s tag validation."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    name = f"tag_{uuid.uuid4().hex[:8]}"
    assert (
        client.post(
            TAGS_URL, json={"name": name, "display_name": "Fresh"}, headers=_bearer(mod)
        ).status_code
        == 201
    )

    cluster_id = client.get("/api/v1/clusters").json()["items"][0]["id"]
    suggestion = client.post(
        "/api/v1/utilities/suggest",
        json={
            "suggestion_type": "CREATE_POINT",
            "suggested_data": {
                "name": "Tagged Point",
                "coordinates": [13.41, 52.51],
                "cluster_id": cluster_id,
                "tags": [{"name": name}],
            },
        },
        headers=_bearer(mod),
    )
    assert suggestion.status_code == 201  # moderator submissions auto-merge
