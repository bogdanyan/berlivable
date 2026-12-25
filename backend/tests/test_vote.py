"""Voting tests for `POST /utilities/{id}/vote`.

Also covers `user_vote` in the two reads (search + detail), where sign-in is
optional. Driven through FastAPI (`client`) against the seeded Berlin
dataset (`seeded_db`); both share the same rolled-back `db_session`, and callers are inserted
directly (mirrors `test_user_endpoints`).

Note on timestamps: the whole test runs inside one outer transaction (the endpoint's
`db.commit()` only releases a SAVEPOINT), so Postgres `now()` is constant across requests —
`last_confirmed_at` set by one LIKE and re-read after another statement compares equal, which
is why refresh assertions use equality/`>=` rather than strict inequality.
"""

import uuid

from geoalchemy2.elements import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.models import Cluster, User, UserRole, UtilityPoint
from app.db.seed import CLUSTER_NAME

SEARCH_URL = "/api/v1/utilities/search"
DETAIL_URL = "/api/v1/utilities/{}"
VOTE_URL = "/api/v1/utilities/{}/vote"


def _make_user(db: Session) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=UserRole.USER,
    )
    db.add(user)
    db.flush()
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(user.id, user.role, user.token_version)
    return {"Authorization": f"Bearer {token}"}


def _point_id(db: Session, name: str = "Hauptbahnhof Public Toilets") -> int:
    return db.scalar(select(UtilityPoint.id).where(UtilityPoint.name == name))


def _point(db: Session, point_id: int) -> UtilityPoint:
    db.expire_all()  # discard identity-map state so we read what the committed vote wrote
    return db.get(UtilityPoint, point_id)


def _search_feature(client, point_id: int, headers: dict[str, str] | None = None) -> dict:
    body = client.post(SEARCH_URL, json={}, headers=headers or {}).json()
    return next(f for f in body["features"] if f["id"] == point_id)


# --- auth & validation -----------------------------------------------------------------


def test_vote_requires_auth(client, seeded_db: Session) -> None:
    resp = client.post(VOTE_URL.format(_point_id(seeded_db)), json={"vote_type": "LIKE"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_vote_invalid_type_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        VOTE_URL.format(_point_id(seeded_db)), json={"vote_type": "MEH"}, headers=_bearer(user)
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_vote_nonexistent_point_is_404(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(VOTE_URL.format(999999), json={"vote_type": "LIKE"}, headers=_bearer(user))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_vote_inactive_point_is_404(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    berlin = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    point = UtilityPoint(
        name="Hidden Inactive Point",
        geom=WKTElement("POINT(13.4132 52.5219)", srid=4326),
        cluster_id=berlin.id,
        is_active=False,
    )
    seeded_db.add(point)
    seeded_db.flush()

    resp = client.post(VOTE_URL.format(point.id), json={"vote_type": "LIKE"}, headers=_bearer(user))
    assert resp.status_code == 404


# --- vote transitions ------------------------------------------------------------------


def test_like_increments_and_surfaces_in_reads(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    point_id = _point_id(seeded_db)
    before_updated_at = _point(seeded_db, point_id).updated_at

    resp = client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(user))
    assert resp.status_code == 200
    assert resp.json() == {"message": "Interaction state updated."}

    point = _point(seeded_db, point_id)
    assert point.like_count == 1
    assert point.dislike_count == 0
    assert point.last_confirmed_at is not None
    # Voting must NOT bump updated_at (freshness contract).
    assert point.updated_at == before_updated_at

    # user_vote is surfaced to the voter in both reads.
    detail = client.get(DETAIL_URL.format(point_id), headers=_bearer(user)).json()
    assert detail["user_vote"] == "LIKE"
    assert detail["likes"] == 1
    assert _search_feature(client, point_id, _bearer(user))["properties"]["user_vote"] == "LIKE"


def test_switch_like_to_dislike_moves_counts(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    point_id = _point_id(seeded_db)

    client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(user))
    confirmed_after_like = _point(seeded_db, point_id).last_confirmed_at
    assert confirmed_after_like is not None

    resp = client.post(
        VOTE_URL.format(point_id), json={"vote_type": "DISLIKE"}, headers=_bearer(user)
    )
    assert resp.status_code == 200

    point = _point(seeded_db, point_id)
    assert point.like_count == 0
    assert point.dislike_count == 1
    # DISLIKE does not touch last_confirmed_at — it keeps the value the earlier LIKE set.
    assert point.last_confirmed_at == confirmed_after_like

    detail = client.get(DETAIL_URL.format(point_id), headers=_bearer(user)).json()
    assert detail["user_vote"] == "DISLIKE"


def test_relike_is_idempotent_and_reconfirms(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    point_id = _point_id(seeded_db)

    client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(user))
    first_confirmed = _point(seeded_db, point_id).last_confirmed_at

    resp = client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(user))
    assert resp.status_code == 200

    point = _point(seeded_db, point_id)
    assert point.like_count == 1  # not doubled
    assert point.last_confirmed_at >= first_confirmed  # re-liking re-confirms


def test_none_clears_vote(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    point_id = _point_id(seeded_db)

    client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(user))
    resp = client.post(VOTE_URL.format(point_id), json={"vote_type": "NONE"}, headers=_bearer(user))
    assert resp.status_code == 200

    point = _point(seeded_db, point_id)
    assert point.like_count == 0
    assert point.dislike_count == 0

    detail = client.get(DETAIL_URL.format(point_id), headers=_bearer(user)).json()
    assert detail["user_vote"] is None
    assert _search_feature(client, point_id, _bearer(user))["properties"]["user_vote"] is None


# --- isolation & anonymity -------------------------------------------------------------


def test_vote_is_per_user(client, seeded_db: Session) -> None:
    alice = _make_user(seeded_db)
    bob = _make_user(seeded_db)
    point_id = _point_id(seeded_db)

    client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(alice))

    # Bob sees the aggregate like but no personal vote.
    bob_detail = client.get(DETAIL_URL.format(point_id), headers=_bearer(bob)).json()
    assert bob_detail["likes"] == 1
    assert bob_detail["user_vote"] is None


def test_anonymous_reads_have_null_user_vote(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    point_id = _point_id(seeded_db)
    client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=_bearer(user))

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["user_vote"] is None
    assert detail["likes"] == 1
    assert _search_feature(client, point_id)["properties"]["user_vote"] is None
