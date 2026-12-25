"""Tests for the contribution write path.

Covers `POST /utilities/suggest` — the 202 (user, PENDING) vs 201 (moderator/admin, immediate
merge) split across CREATE/EDIT/DELETE — and `GET /me/suggestions`. Driven through FastAPI
(`client`) against the seeded Berlin dataset (`seeded_db`); callers are inserted directly
(mirrors `test_vote`).

Timestamp caveat (as in `test_vote`): the whole test runs in one outer transaction, so Postgres
`now()` is constant — assertions check merge *effects* (field values, `is_active`, row status),
not strict `updated_at` advancement.

Storage caveat: submitting promotes the payload's S3 keys, so every test here touches MinIO
(hence the module-wide `minio_bucket`). Most submit *fabricated* keys that were never uploaded —
`confirm_object` logs and keeps such a key, so those tests still see exactly what they sent.
"""

import datetime
import uuid

import pytest
import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.models import (
    Cluster,
    SuggestionStatus,
    SuggestionType,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointSuggestion,
)
from app.db.seed import CLUSTER_NAME
from app.db.suggestions import submit_suggestion
from app.schemas.suggestions import MAX_SUBMITTER_REASON_LENGTH, SuggestRequest

SUGGEST_URL = "/api/v1/utilities/suggest"
ME_SUGGESTIONS_URL = "/api/v1/me/suggestions"
SEARCH_URL = "/api/v1/utilities/search"
DETAIL_URL = "/api/v1/utilities/{}"


_uploaded_keys: list[str] = []


@pytest.fixture(autouse=True)
def _storage_bucket(minio_bucket: str):
    """Submitting reaches S3, so the bucket must exist for every test in this module — and
    every key `_image_key`/`_proof_key` hands out is a real object, which this removes again (MinIO
    writes are not rolled back like the DB)."""
    _uploaded_keys.clear()
    yield minio_bucket
    for key in _uploaded_keys:
        for variant in (key, storage.confirmed_key(key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)
    _uploaded_keys.clear()


def _make_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
    )
    db.add(user)
    db.flush()
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(user.id, user.role, user.token_version)
    return {"Authorization": f"Bearer {token}"}


def _point(db: Session, point_id: int) -> UtilityPoint:
    db.expire_all()  # discard identity-map state so we read what the committed request wrote
    return db.get(UtilityPoint, point_id)


def _cluster_id(db: Session) -> int:
    return db.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))


def _suggestions(db: Session, user_id: int) -> list[UtilityPointSuggestion]:
    db.expire_all()
    return list(
        db.scalars(
            select(UtilityPointSuggestion).where(UtilityPointSuggestion.user_id == user_id)
        ).all()
    )


def _staged_key(prefix: str, user: User) -> str:
    """A staged key the user is entitled to submit, backed by a real object.

    The object matters: submitting promotes the key, and a key with nothing behind it is
    rejected (it would otherwise store a live reference into the expiring namespace).
    """
    key = f"{prefix}/user_{user.id}/{uuid.uuid4().hex}.jpg"
    storage._client().put_object(Bucket=get_settings().s3_bucket, Key=key, Body=b"bytes")
    _uploaded_keys.append(key)
    return key


def _image_key(user: User) -> str:
    return _staged_key("images", user)


def _proof_key(user: User) -> str:
    return _staged_key("proofs", user)


def _create_payload(cluster_id: int, user: User, **overrides) -> dict:
    payload = {
        "suggestion_type": "CREATE_POINT",
        "suggested_data": {
            "name": "Test Fountain",
            "coordinates": [13.40, 52.52],
            "cluster_id": cluster_id,
            "description": "A test point.",
            "address": "Somewhere in Berlin",
            "is_accessible": True,
            "is_pet_allowed": True,
            "fees_desc": "Free",
            "tags": [{"name": "drinking_water", "description": "Potable"}],
            "image_s3_keys": [_image_key(user)],
            "operating_hours": [
                {"day_of_week": 1, "is_24h": False, "open_time": "08:00", "close_time": "20:00"},
            ],
        },
    }
    payload.update(overrides)
    return payload


def _search_ids(client, headers: dict[str, str] | None = None) -> set[int]:
    body = client.post(SEARCH_URL, json={}, headers=headers or {}).json()
    return {f["id"] for f in body["features"]}


# --- auth ------------------------------------------------------------------------------


def test_suggest_requires_auth(client, seeded_db: Session) -> None:
    payload = _create_payload(_cluster_id(seeded_db), _make_user(seeded_db))
    resp = client.post(SUGGEST_URL, json=payload)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_me_suggestions_requires_auth(client, seeded_db: Session) -> None:
    assert client.get(ME_SUGGESTIONS_URL).status_code == 401


# --- CREATE ----------------------------------------------------------------------------


def test_user_create_is_pending_202(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    before = _search_ids(client)

    resp = client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), user), headers=_bearer(user)
    )
    assert resp.status_code == 202
    assert resp.json() == {"message": "Suggestion submitted."}  # no point_id key

    rows = _suggestions(seeded_db, user.id)
    assert len(rows) == 1
    assert rows[0].status is SuggestionStatus.PENDING
    assert rows[0].suggestion_type is SuggestionType.CREATE_POINT
    assert rows[0].reviewed_by is None
    # No live point was created.
    assert _search_ids(client) == before


def test_moderator_create_merges_201(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)

    resp = client.post(
        SUGGEST_URL,
        json=_create_payload(
            _cluster_id(seeded_db), mod, proof_of_ownership_s3_key=_proof_key(mod)
        ),
        headers=_bearer(mod),
    )
    assert resp.status_code == 201
    point_id = resp.json()["point_id"]
    assert isinstance(point_id, int)

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["name"] == "Test Fountain"
    assert detail["coordinates"] == [13.40, 52.52]
    assert detail["is_accessible"] is True
    assert detail["is_pet_allowed"] is True
    assert detail["fees_desc"] == "Free"
    assert detail["is_owner_verified"] is True  # proof provided
    assert detail["tags"] == [
        {"name": "drinking_water", "display_name": "Drinking Water", "description": "Potable"}
    ]
    assert detail["schedule"] == [
        {"day_of_week": 1, "is_24h": False, "open_time": "08:00", "close_time": "20:00"}
    ]
    assert len(detail["images_urls"]) == 1
    assert detail["images_urls"][0].startswith("http")

    rows = _suggestions(seeded_db, mod.id)
    assert rows[0].status is SuggestionStatus.APPROVED
    assert rows[0].reviewed_by == mod.id
    assert rows[0].resolved_at is not None


def test_admin_create_merges_201(client, seeded_db: Session) -> None:
    admin = _make_user(seeded_db, role=UserRole.ADMIN)
    resp = client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), admin), headers=_bearer(admin)
    )
    assert resp.status_code == 201


def test_create_without_proof_is_not_owner_verified(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    resp = client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), mod), headers=_bearer(mod)
    )
    point_id = resp.json()["point_id"]
    assert _point(seeded_db, point_id).is_owner_verified is False


# --- EDIT ------------------------------------------------------------------------------


def _moderator_create_point(client, db: Session, mod: User) -> int:
    payload = _create_payload(_cluster_id(db), mod)
    return client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]


def test_user_edit_is_pending(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"name": "User Wants This Name"},
    }
    resp = client.post(SUGGEST_URL, json=edit, headers=_bearer(user))
    assert resp.status_code == 202
    # Live point unchanged.
    assert _point(seeded_db, point_id).name == "Test Fountain"


def test_moderator_edit_merges_and_replaces_collections(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {
            "name": "Renamed Fountain",
            "tags": [{"name": "wifi", "description": "Lobby only"}],
            "operating_hours": [{"day_of_week": 2, "open_time": "09:00", "close_time": "17:00"}],
        },
    }
    resp = client.post(SUGGEST_URL, json=edit, headers=_bearer(mod))
    assert resp.status_code == 201

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["name"] == "Renamed Fountain"
    assert [t["name"] for t in detail["tags"]] == ["wifi"]  # tags replaced
    assert len(detail["schedule"]) == 1
    assert detail["schedule"][0]["day_of_week"] == 2  # hours replaced
    # A field not in the delta is left untouched.
    assert detail["description"] == "A test point."


def test_moderator_edit_can_clear_collections(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"tags": [], "operating_hours": []},
    }
    assert client.post(SUGGEST_URL, json=edit, headers=_bearer(mod)).status_code == 201

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["tags"] == []
    assert detail["schedule"] == []


def test_create_stores_the_season(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    payload = _create_payload(_cluster_id(seeded_db), mod)
    payload["suggested_data"]["season"] = [5, 10]

    point_id = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["season_start_month"] == 5
    assert detail["season_end_month"] == 10


def test_create_without_a_season_is_year_round(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["season_start_month"] is None
    assert detail["season_end_month"] is None


def test_edit_can_clear_the_season(client, seeded_db: Session) -> None:
    """`season: []` is the clear — the whole reason the field is a collection and not two scalars.

    A scalar pair could not express this: the stored payload drops nulls, so "back to year-round"
    would be indistinguishable from "leave the season alone".
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    payload = _create_payload(_cluster_id(seeded_db), mod)
    payload["suggested_data"]["season"] = [11, 3]
    point_id = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]
    # Postgres `now()` is constant inside the suite's transaction, so an old value has to be
    # forced for the bump to be observable at all (the idiom `test_moderation` uses).
    stale = datetime.datetime(2020, 1, 1, 0, 0, 0)
    _point(seeded_db, point_id).updated_at = stale
    seeded_db.flush()

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"season": []},
    }
    assert client.post(SUGGEST_URL, json=edit, headers=_bearer(mod)).status_code == 201

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["season_start_month"] is None
    assert detail["season_end_month"] is None
    # Removing a season is an information change, so the freshness contract applies.
    seeded_db.expire_all()
    assert _point(seeded_db, point_id).updated_at > stale


def test_edit_leaves_an_unmentioned_season_alone(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    payload = _create_payload(_cluster_id(seeded_db), mod)
    payload["suggested_data"]["season"] = [5, 10]
    point_id = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"name": "Renamed Fountain"},
    }
    assert client.post(SUGGEST_URL, json=edit, headers=_bearer(mod)).status_code == 201

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert (detail["season_start_month"], detail["season_end_month"]) == (5, 10)


@pytest.mark.parametrize("season", [[5], [5, 10, 11], [0, 10], [5, 13]])
def test_a_malformed_season_is_400(client, seeded_db: Session, season: list[int]) -> None:
    """Half a season, three months, and a month outside 1..12 are all refused at the door.

    The database repeats the pair check (`ck_utility_points_season_months`); this is the half
    that turns it into something the contributor can act on rather than a 500.
    """
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["season"] = season

    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_noop_edit_is_rejected(client, seeded_db: Session) -> None:
    """An EDIT proposing nothing at all is refused at the door.

    It could only merge to a no-op that doesn't bump `updated_at` (the freshness contract),
    so accepting it would put a row in the moderation queue that means nothing. The merge still
    tracks `changed` as a backstop.
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)

    # Force an old updated_at so an accidental bump would be observable.
    old = datetime.datetime(2020, 1, 1, 0, 0, 0)
    _point(seeded_db, point_id).updated_at = old
    seeded_db.flush()

    edit = {"suggestion_type": "EDIT_POINT", "target_point_id": point_id, "suggested_data": None}
    resp = client.post(SUGGEST_URL, json=edit, headers=_bearer(mod))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _point(seeded_db, point_id).updated_at == old


def test_edit_with_only_proof_verifies_owner(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)  # created without proof
    assert _point(seeded_db, point_id).is_owner_verified is False

    # An ownership claim rides on the top-level proof key, with no suggested_data changes.
    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": None,
        "proof_of_ownership_s3_key": _proof_key(mod),
    }
    assert client.post(SUGGEST_URL, json=edit, headers=_bearer(mod)).status_code == 201
    assert _point(seeded_db, point_id).is_owner_verified is True


# --- DELETE ----------------------------------------------------------------------------


def test_moderator_delete_soft_removes(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)
    assert point_id in _search_ids(client)

    delete = {"suggestion_type": "DELETE_POINT", "target_point_id": point_id}
    resp = client.post(SUGGEST_URL, json=delete, headers=_bearer(mod))
    assert resp.status_code == 201
    assert resp.json()["point_id"] == point_id

    assert _point(seeded_db, point_id).is_active is False
    assert client.get(DETAIL_URL.format(point_id)).status_code == 404
    assert point_id not in _search_ids(client)


def test_user_delete_is_pending(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    delete = {"suggestion_type": "DELETE_POINT", "target_point_id": point_id}
    resp = client.post(SUGGEST_URL, json=delete, headers=_bearer(user))
    assert resp.status_code == 202
    assert _point(seeded_db, point_id).is_active is True


# --- one pending request per contributor per point -------------------------------
#
# The rule keys on the *point*, not the type: two rows for one place are either the same claim
# twice or two contradictory ones, and both cost a moderator a reconciliation by hand.


def _edit(point_id: int, name: str = "Renamed Again") -> dict:
    return {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"name": name},
    }


def _delete(point_id: int) -> dict:
    return {"suggestion_type": "DELETE_POINT", "target_point_id": point_id}


def test_a_second_edit_on_one_point_is_409(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    assert client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(user)).status_code == 202
    second = client.post(SUGGEST_URL, json=_edit(point_id, "Third Name"), headers=_bearer(user))
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "CONFLICT"
    # Refused before the insert, not after: the queue keeps exactly one row for this claim.
    assert len(_suggestions(seeded_db, user.id)) == 1


def test_a_removal_is_blocked_by_a_pending_edit(client, seeded_db: Session) -> None:
    """The rule is per point, not per type — a queued edit and a queued removal for one place are
    contradictory instructions, and approving both applies the edit to a point that then goes."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    assert client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(user)).status_code == 202
    blocked = client.post(SUGGEST_URL, json=_delete(point_id), headers=_bearer(user))
    assert blocked.status_code == 409


def test_resolving_the_first_frees_the_second(client, seeded_db: Session) -> None:
    """Both outcomes free it: the rule is about the *queue*, not about the point's history."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    for action in ("APPROVE", "REJECT"):
        user = _make_user(seeded_db)
        point_id = _moderator_create_point(client, seeded_db, mod)

        first = client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(user))
        assert first.status_code == 202
        suggestion_id = _suggestions(seeded_db, user.id)[0].id
        resolved = client.patch(
            f"/api/v1/moderation/suggestions/{suggestion_id}/resolve",
            json={"action": action, "reason": "Handled."},
            headers=_bearer(mod),
        )
        assert resolved.status_code == 200, resolved.text

        again = client.post(SUGGEST_URL, json=_edit(point_id, "Once More"), headers=_bearer(user))
        assert again.status_code == 202, action


def test_another_contributor_is_not_blocked(client, seeded_db: Session) -> None:
    """The bound is per submitter. Two people noticing the same problem is the app working."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    first = _make_user(seeded_db)
    second = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    assert client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(first)).status_code == 202
    assert (
        client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(second)).status_code == 202
    )


def test_staff_are_exempt_from_the_one_pending_rule(client, seeded_db: Session) -> None:
    """⚠️ Load-bearing: staff submissions auto-approve and never queue, *and* the console authors
    points through this same service — without the exemption a moderator's console edit would 409
    against a user's queued row, i.e. the queue would block the person clearing it."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    assert client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(user)).status_code == 202
    assert client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(mod)).status_code == 201
    assert client.post(SUGGEST_URL, json=_edit(point_id), headers=_bearer(mod)).status_code == 201


def test_creates_are_unaffected(client, seeded_db: Session) -> None:
    """A CREATE names no target, so there is nothing to be a second request *for*. Two proposals
    for the same new place are genuinely two claims — only a moderator can see they are one."""
    user = _make_user(seeded_db)
    cluster_id = _cluster_id(seeded_db)
    for _ in range(2):
        payload = _create_payload(cluster_id, user)
        assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202
    assert len(_suggestions(seeded_db, user.id)) == 2


# --- validation ------------------------------------------------------------------------


def test_create_with_target_point_id_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json=_create_payload(_cluster_id(seeded_db), user, target_point_id=1),
        headers=_bearer(user),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_create_missing_name_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json={"suggestion_type": "CREATE_POINT", "suggested_data": {"coordinates": [13.4, 52.5]}},
        headers=_bearer(user),
    )
    assert resp.status_code == 400


def test_create_missing_coordinates_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json={"suggestion_type": "CREATE_POINT", "suggested_data": {"name": "No Coords"}},
        headers=_bearer(user),
    )
    assert resp.status_code == 400


def test_create_bad_coordinates_length_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "CREATE_POINT",
            "suggested_data": {"name": "Bad", "coordinates": [13.4]},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_create_missing_cluster_id_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "CREATE_POINT",
            "suggested_data": {"name": "No Cluster", "coordinates": [13.4, 52.5]},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_create_unknown_cluster_id_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(999999, user)  # no such cluster
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert "cluster_id" in resp.json()["error"]["message"]


def test_create_outside_cluster_bounds_is_400(client, seeded_db: Session) -> None:
    """The seeded Berlin box is what a coordinate is checked against — Paris is not in it."""
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["coordinates"] = [2.35, 48.86]

    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert CLUSTER_NAME in resp.json()["error"]["message"]


def test_create_without_cluster_bounds_accepts_anything(client, seeded_db: Session) -> None:
    """A cluster with no box imposes no limit — the honest state for a region nobody has drawn."""
    cluster = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    cluster.min_lon = cluster.min_lat = cluster.max_lon = cluster.max_lat = None
    seeded_db.flush()

    user = _make_user(seeded_db)
    payload = _create_payload(cluster.id, user)
    payload["suggested_data"]["coordinates"] = [2.35, 48.86]

    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 202


def test_edit_moving_point_outside_bounds_is_400(client, seeded_db: Session) -> None:
    """An EDIT names no cluster, so the check falls back to the one the point is already in."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"coordinates": [2.35, 48.86]},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 400


def test_edit_moving_point_to_another_cluster_checks_the_new_box(
    client, seeded_db: Session
) -> None:
    """The other half of the pair: a `cluster_id` with no coordinate is still a placement change.

    Checking only `coordinates` let an edit drop a Berlin point into a Paris-shaped box by naming
    the cluster and saying nothing about where the point is.
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    paris = Cluster(
        name="Paris",
        timezone="Europe/Paris",
        min_lon=2.2,
        min_lat=48.8,
        max_lon=2.5,
        max_lat=48.9,
    )
    seeded_db.add(paris)
    seeded_db.flush()

    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"cluster_id": paris.id},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 400
    assert "Paris" in resp.json()["error"]["message"]


def test_edit_moving_point_into_a_cluster_that_contains_it_is_accepted(
    client, seeded_db: Session
) -> None:
    """The same edit against a box the point *is* inside goes through — the check is the box, not
    the fact that the cluster changed."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    wider = Cluster(name="Brandenburg", min_lon=12.0, min_lat=52.0, max_lon=14.5, max_lat=53.0)
    seeded_db.add(wider)
    seeded_db.flush()

    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"cluster_id": wider.id},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 202


def test_edit_missing_target_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json={"suggestion_type": "EDIT_POINT", "suggested_data": {"name": "x"}},
        headers=_bearer(user),
    )
    assert resp.status_code == 400


def test_edit_nonexistent_target_is_404(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": 999999,
            "suggested_data": {"name": "x"},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 404


def test_delete_inactive_target_is_404(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)
    client.post(
        SUGGEST_URL,
        json={"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
        headers=_bearer(mod),
    )
    # Already inactive -> a second delete finds no active target.
    resp = client.post(
        SUGGEST_URL,
        json={"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
        headers=_bearer(mod),
    )
    assert resp.status_code == 404


def test_unknown_tag_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["tags"] = [{"name": "not_a_real_tag"}]
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400


def test_foreign_image_key_is_400(client, seeded_db: Session) -> None:
    # A key naming somebody else's staged upload would let the merge copy a stranger's private
    # file onto a public point.
    user, other = _make_user(seeded_db), _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [_image_key(other)]
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_proof_key_as_point_image_is_400(client, seeded_db: Session) -> None:
    # Ownership proofs keep their own namespace precisely so they are never published as images.
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [_proof_key(user)]
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 400


def test_foreign_proof_key_is_400(client, seeded_db: Session) -> None:
    user, other = _make_user(seeded_db), _make_user(seeded_db)
    payload = _create_payload(
        _cluster_id(seeded_db), user, proof_of_ownership_s3_key=_proof_key(other)
    )
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 400


def test_foreign_unreferenced_confirmed_key_is_400(client, seeded_db: Session) -> None:
    # Somebody else's `confirmed/…` key is admissible only as "keep this existing image", so it
    # must actually be in use by a point.
    user, other = _make_user(seeded_db), _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [f"confirmed/images/user_{other.id}/nothing.jpg"]
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 400


def test_own_confirmed_key_is_accepted(client, seeded_db: Session) -> None:
    """The caller's own promoted key needs no reference: that is the shape a submission's own
    keys take the moment it is stored, and the merge re-checks entitlement later."""
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [f"confirmed/{_image_key(user)}"]
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202


def test_overlong_promoted_key_is_400(client, seeded_db: Session) -> None:
    """A key that only fits the 512-char bound *before* promotion would store a row the merge can
    never re-parse — so it is rejected at submit rather than becoming an unapprovable suggestion."""
    user = _make_user(seeded_db)
    padding = "k" * (512 - len(f"images/user_{user.id}/") - len(".jpg"))
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [f"images/user_{user.id}/{padding}.jpg"]
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_submit_without_the_uploaded_object_is_400(client, seeded_db: Session) -> None:
    """A key with nothing behind it (client submitted before/without uploading) must not be stored:
    it would be a live reference sitting in the namespace the lifecycle rule deletes from, so the
    suggestion would silently lose its image a day later. The submitter can simply re-upload."""
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [f"images/user_{user.id}/{uuid.uuid4().hex}.jpg"]
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _suggestions(seeded_db, user.id) == []


def test_submit_promotes_uploaded_keys(client, seeded_db: Session, minio_bucket) -> None:
    """Submitting claims the uploads: the stored keys are promoted out of staging, which is
    what lets the staging prefixes expire after a day while the queue takes as long as it takes."""
    user = _make_user(seeded_db)
    image_key, proof_key = _image_key(user), _proof_key(user)
    for key in (image_key, proof_key):
        storage._client().put_object(Bucket=minio_bucket, Key=key, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), user, proof_of_ownership_s3_key=proof_key)
        payload["suggested_data"]["image_s3_keys"] = [image_key]
        assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202

        stored = _suggestions(seeded_db, user.id)[0]
        assert stored.suggested_data["image_s3_keys"] == [f"confirmed/{image_key}"]
        assert stored.proof_of_ownership_s3_key == f"confirmed/{proof_key}"
        for key in (image_key, proof_key):
            # Promotion copies, so the staged twin is still there for the lifecycle rule to collect
            # — a resubmit after a failure finds its upload exactly where it left it.
            assert requests.get(storage.build_read_url(key), timeout=10).ok
            assert requests.get(storage.build_read_url(f"confirmed/{key}"), timeout=10).ok
    finally:
        for key in (image_key, proof_key):
            for variant in (key, storage.confirmed_key(key)):
                storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_a_submission_failing_after_promotion_releases_its_uploads(
    seeded_db: Session, minio_bucket
) -> None:
    """⚠️ Promotion is a copy nothing rolls back, so a submission that fails *after* it has to hand
    the objects back on the way out. Otherwise every failed staff write leaves one in `confirmed/`,
    which — unlike the staging prefixes — has no lifecycle rule to collect it.

    Driven through the `after_merge` hook because that is the live way to fail late: the importer
    writes its ledger row there, inside the merge's transaction (`app.ingest.merge.apply_action`).
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    body = SuggestRequest.model_validate(_create_payload(_cluster_id(seeded_db), mod))
    staged = body.suggested_data.image_s3_keys[0]

    def fail_the_ledger_write(session: Session, result) -> None:
        raise RuntimeError("the ledger row could not be written")

    with pytest.raises(RuntimeError):
        submit_suggestion(seeded_db, body=body, user=mod, after_merge=fail_the_ledger_write)

    assert requests.get(storage.build_read_url(staged), timeout=10).ok  # the upload itself survives
    promoted = requests.get(storage.build_read_url(storage.confirmed_key(staged)), timeout=10)
    assert promoted.status_code == 404  # and the copy nobody references is gone
    assert _suggestions(seeded_db, mod.id) == []


def test_edit_can_keep_an_existing_image_by_its_confirmed_key(
    client, seeded_db: Session, minio_bucket
) -> None:
    """An EDIT replaces the whole list, so keeping an image means resubmitting its stored key —
    which another user uploaded, and which is therefore only admissible because it is in use."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    editor = _make_user(seeded_db, role=UserRole.MODERATOR)
    uploaded = _image_key(mod)
    storage._client().put_object(Bucket=minio_bucket, Key=uploaded, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), mod)
        payload["suggested_data"]["image_s3_keys"] = [uploaded]
        point_id = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]
        stored = _point(seeded_db, point_id).images[0].s3_key
        assert stored == f"confirmed/{uploaded}"

        edit = {
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"image_s3_keys": [stored, _image_key(editor)]},
        }
        assert client.post(SUGGEST_URL, json=edit, headers=_bearer(editor)).status_code == 201
        # Kept alongside the new one — and the kept object was not released.
        assert len(_point(seeded_db, point_id).images) == 2
        assert requests.get(storage.build_read_url(stored), timeout=10).ok
    finally:
        for variant in (uploaded, storage.confirmed_key(uploaded)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_duplicate_tag_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["tags"] = [{"name": "wifi"}, {"name": "wifi"}]
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400


# --- GET /me/suggestions ---------------------------------------------------------------


def test_me_suggestions_lists_only_own(client, seeded_db: Session) -> None:
    alice = _make_user(seeded_db)
    bob = _make_user(seeded_db)
    client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), alice), headers=_bearer(alice)
    )
    client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), alice), headers=_bearer(alice)
    )
    client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), bob), headers=_bearer(bob)
    )

    body = client.get(ME_SUGGESTIONS_URL, headers=_bearer(alice)).json()
    assert body["total"] == 2
    assert len(body["items"]) == 2
    assert all(item["status"] == "PENDING" for item in body["items"])
    assert body["items"][0]["suggestion_type"] == "CREATE_POINT"


def test_me_suggestions_status_filter(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    # A moderator's own submissions are APPROVED immediately.
    client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), mod), headers=_bearer(mod)
    )

    approved = client.get(
        ME_SUGGESTIONS_URL, params={"status": "APPROVED"}, headers=_bearer(mod)
    ).json()
    assert approved["total"] == 1
    pending = client.get(
        ME_SUGGESTIONS_URL, params={"status": "PENDING"}, headers=_bearer(mod)
    ).json()
    assert pending["total"] == 0


def test_me_suggestions_pagination(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    for _ in range(3):
        client.post(
            SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), user), headers=_bearer(user)
        )

    body = client.get(ME_SUGGESTIONS_URL, params={"limit": 2, "offset": 0}, headers=_bearer(user))
    data = body.json()
    assert data["total"] == 3  # total ignores pagination
    assert len(data["items"]) == 2


# --- the submitter's reason ------------------------------------------------------
#
# Free text explaining *why*, accepted on all three types and stored alongside the payload. It
# matters most on a DELETE_POINT, whose `suggested_data` must be absent by contract — without it
# the queue shows that a point should go and nothing about why.


@pytest.mark.parametrize(
    "suggestion_type",
    ["CREATE_POINT", "EDIT_POINT", "DELETE_POINT"],
)
def test_reason_is_stored_on_every_type(client, seeded_db: Session, suggestion_type: str) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    payload: dict = {"reason": "Closed down last month — the sign is off the door."}
    if suggestion_type == "CREATE_POINT":
        payload |= _create_payload(_cluster_id(seeded_db), user)
    else:
        payload |= {"suggestion_type": suggestion_type, "target_point_id": point_id}
        if suggestion_type == "EDIT_POINT":
            payload["suggested_data"] = {"name": "Renamed By A User"}

    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202

    stored = _suggestions(seeded_db, user.id)[-1]
    assert stored.submitter_reason == "Closed down last month — the sign is off the door."


def test_reason_is_read_back_in_my_suggestions(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user) | {"reason": "  Found it yesterday.  "}
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202

    item = client.get(ME_SUGGESTIONS_URL, headers=_bearer(user)).json()["items"][0]
    # Trimmed on the way in, so what the submitter reads back is what a moderator sees.
    assert item["submitter_reason"] == "Found it yesterday."


def test_blank_reason_is_stored_as_none(client, seeded_db: Session) -> None:
    """A form's untouched optional field must not become "explained nothing"."""
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user) | {"reason": "   "}
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202

    assert _suggestions(seeded_db, user.id)[-1].submitter_reason is None


def test_overlong_reason_is_400(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user) | {
        "reason": "x" * (MAX_SUBMITTER_REASON_LENGTH + 1)
    }
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _suggestions(seeded_db, user.id) == []


def test_edit_with_only_a_reason_is_still_a_noop(client, seeded_db: Session) -> None:
    """⚠️ A reason is not a change.

    It explains one. An EDIT carrying nothing but a reason would merge to nothing and never bump
    `updated_at`, so it stays the refusal `test_noop_edit_is_rejected` pins — the proof key remains
    the only thing that can stand in for a delta, because it really does change the point.
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "reason": "The opening hours look wrong to me.",
    }
    resp = client.post(SUGGEST_URL, json=edit, headers=_bearer(user))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _suggestions(seeded_db, user.id) == []


# --- the display label, `point_name` ---------------------------------------------
#
# Derived at read time so a *My submissions* row is readable on its own: the submitted name for a
# CREATE (nothing else exists yet), the target's **live** name for an EDIT/DELETE.


def test_me_suggestions_names_a_created_point(client, seeded_db: Session) -> None:
    """CREATE has no target, so the label is what the payload proposed."""
    user = _make_user(seeded_db)
    client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), user), headers=_bearer(user)
    )

    item = client.get(ME_SUGGESTIONS_URL, headers=_bearer(user)).json()["items"][0]
    assert item["point_name"] == "Test Fountain"


def test_me_suggestions_names_the_live_point_for_an_edit(client, seeded_db: Session) -> None:
    """An EDIT lists under the name the point has **today**, not the rename it proposes."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"name": "User Wants This Name"},
    }
    assert client.post(SUGGEST_URL, json=edit, headers=_bearer(user)).status_code == 202

    item = client.get(ME_SUGGESTIONS_URL, headers=_bearer(user)).json()["items"][0]
    assert item["point_name"] == "Test Fountain"


def test_me_suggestions_still_names_a_deleted_point(client, seeded_db: Session) -> None:
    """The removal request keeps naming what it removed — the join carries no `is_active` filter.

    Submitted by a moderator, so the DELETE auto-merges (201) and the point is already soft-deleted
    by the time the list is read; a user's pending DELETE would not prove anything.
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)

    delete = {"suggestion_type": "DELETE_POINT", "target_point_id": point_id}
    assert client.post(SUGGEST_URL, json=delete, headers=_bearer(mod)).status_code == 201
    assert _point(seeded_db, point_id).is_active is False

    items = client.get(ME_SUGGESTIONS_URL, headers=_bearer(mod)).json()["items"]
    deleted = next(i for i in items if i["suggestion_type"] == "DELETE_POINT")
    assert deleted["point_name"] == "Test Fountain"


def test_me_suggestions_point_name_is_null_when_the_target_is_gone(
    client, seeded_db: Session
) -> None:
    """An unresolvable target is `null`, not a failed request — and never the submitted name.

    Inserted straight through the ORM: `target_point_id` is a real FK, so a referenced point row
    cannot actually vanish, and `SuggestRequest` refuses an EDIT without a target. The nullable
    column is the constructible stand-in, and the payload carries a name on purpose — an EDIT must
    not fall back to it.
    """
    user = _make_user(seeded_db)
    seeded_db.add(
        UtilityPointSuggestion(
            user_id=user.id,
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=None,
            suggested_data={"name": "Proposed, Not Live"},
        )
    )
    seeded_db.flush()

    resp = client.get(ME_SUGGESTIONS_URL, headers=_bearer(user))
    assert resp.status_code == 200
    assert resp.json()["items"][0]["point_name"] is None


# --- payload validation ----------------------------------------------
#
# Shape is enforced by `SuggestRequest`/`SuggestedData`, so these all surface as the 400
# VALIDATION_ERROR envelope. What they pin is *which* payloads a contributor can no longer send —
# the router keeps only the checks that need a query (cluster/tag existence, target active, key
# entitlement), which are covered above.


def _assert_rejected(resp) -> None:
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def _payload_with(cluster_id: int, user: User, **data_fields) -> dict:
    """A CREATE payload with `suggested_data` fields overridden.

    Distinct from `_create_payload`'s `**overrides`, which patch the *top level* (that is how
    `proof_of_ownership_s3_key` is set) — a `suggested_data` field passed there would now be
    rejected as an unknown top-level key.
    """
    payload = _create_payload(cluster_id, user)
    payload["suggested_data"].update(data_fields)
    return payload


def test_create_rejects_more_than_three_images(client, seeded_db: Session) -> None:
    """The "up to 3" photos cap (docs/FUNCTIONAL.md) — the DB has no constraint for it."""
    user = _make_user(seeded_db)
    payload = _payload_with(
        _cluster_id(seeded_db), user, image_s3_keys=[_image_key(user) for _ in range(4)]
    )
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_create_accepts_exactly_three_images(client, seeded_db: Session) -> None:
    """The boundary is inclusive — three images is the documented maximum, not one too many."""
    user = _make_user(seeded_db)
    payload = _payload_with(
        _cluster_id(seeded_db), user, image_s3_keys=[_image_key(user) for _ in range(3)]
    )
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202


def test_create_rejects_duplicate_image_keys(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    key = _image_key(user)
    payload = _payload_with(_cluster_id(seeded_db), user, image_s3_keys=[key, key])
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_unknown_field_in_suggested_data_is_rejected(client, seeded_db: Session) -> None:
    """`extra="forbid"`: a typo must fail loudly rather than vanish into a 202."""
    user = _make_user(seeded_db)
    payload = _payload_with(_cluster_id(seeded_db), user, is_acessible=True)  # typo
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_unknown_top_level_field_is_rejected(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user, auto_approve=True)  # not a thing
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_create_rejects_out_of_range_coordinates(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    for coordinates in ([181.0, 52.5], [13.4, 91.0], [-181.0, 52.5]):
        payload = _payload_with(_cluster_id(seeded_db), user, coordinates=coordinates)
        _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_create_rejects_blank_name(client, seeded_db: Session) -> None:
    """Whitespace is stripped first, so "   " is an empty name, not a 3-character one."""
    user = _make_user(seeded_db)
    payload = _payload_with(_cluster_id(seeded_db), user, name="   ")
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_create_rejects_overlong_name(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _payload_with(_cluster_id(seeded_db), user, name="x" * 201)
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_create_rejects_target_point_id(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user, target_point_id=1)
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_delete_rejects_suggested_data(client, seeded_db: Session) -> None:
    """The merge ignores it, so accepting it would imply an edit-on-delete that never happens."""
    user = _make_user(seeded_db)
    point_id = seeded_db.scalar(select(UtilityPoint.id).where(UtilityPoint.is_active.is_(True)))
    payload = {
        "suggestion_type": "DELETE_POINT",
        "target_point_id": point_id,
        "suggested_data": {"name": "Renamed on the way out"},
    }
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_edit_rejects_duplicate_tags(client, seeded_db: Session) -> None:
    """One entry per tag name — a duplicate carries two conflicting per-point notes."""
    user = _make_user(seeded_db)
    point_id = seeded_db.scalar(select(UtilityPoint.id).where(UtilityPoint.is_active.is_(True)))
    payload = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"tags": [{"name": "wifi", "description": "fast"}, {"name": "wifi"}]},
    }
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_edit_with_only_proof_is_allowed(client, seeded_db: Session) -> None:
    """A bare ownership claim is a legitimate edit: the proof *is* the change (it flips
    `is_owner_verified`), so the "must propose something" rule counts it."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)
    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "proof_of_ownership_s3_key": _proof_key(mod),
    }
    assert client.post(SUGGEST_URL, json=edit, headers=_bearer(mod)).status_code == 201
    assert _point(seeded_db, point_id).is_owner_verified is True


def test_hours_reject_out_of_range_day(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    payload = _payload_with(
        _cluster_id(seeded_db),
        user,
        operating_hours=[{"day_of_week": 7, "open_time": "09:00", "close_time": "17:00"}],
    )
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_hours_reject_zero_length_window(client, seeded_db: Session) -> None:
    """Equal open/close describes a window open for zero seconds; `is_24h` is how you say
    "always open"."""
    user = _make_user(seeded_db)
    payload = _payload_with(
        _cluster_id(seeded_db),
        user,
        operating_hours=[{"day_of_week": 1, "open_time": "09:00", "close_time": "09:00"}],
    )
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_hours_24h_normalizes_times(client, seeded_db: Session) -> None:
    """`open_time`/`close_time` are NOT NULL but ignored when `is_24h`; store them canonically
    instead of keeping values that read as meaningful."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    payload = _payload_with(
        _cluster_id(seeded_db),
        mod,
        operating_hours=[
            {"day_of_week": 2, "is_24h": True, "open_time": "09:00", "close_time": "17:00"}
        ],
    )
    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod))
    assert resp.status_code == 201
    rule = _point(seeded_db, resp.json()["point_id"]).operating_hours[0]
    assert rule.is_24h is True
    assert rule.open_time == datetime.time(0, 0)
    assert rule.close_time == datetime.time(0, 0)


def test_hours_reject_duplicate_rules(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    rule = {"day_of_week": 3, "open_time": "09:00", "close_time": "17:00"}
    payload = _payload_with(_cluster_id(seeded_db), user, operating_hours=[rule, dict(rule)])
    _assert_rejected(client.post(SUGGEST_URL, json=payload, headers=_bearer(user)))


def test_multiple_windows_on_one_day_are_allowed(client, seeded_db: Session) -> None:
    """`(utility_point_id, day_of_week)` is a non-unique index — a café closing over lunch is
    two rules on the same day, so only *exact* duplicates are rejected."""
    user = _make_user(seeded_db)
    payload = _payload_with(
        _cluster_id(seeded_db),
        user,
        operating_hours=[
            {"day_of_week": 3, "open_time": "09:00", "close_time": "12:00"},
            {"day_of_week": 3, "open_time": "14:00", "close_time": "18:00"},
        ],
    )
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202


def test_approving_a_now_invalid_stored_payload_is_400_and_stays_pending(
    client, seeded_db: Session
) -> None:
    """Tightening `SuggestedData` can invalidate a row that was legal when it was written.

    The merge re-parses stored JSONB, so that must surface as a 400 the moderator can act on —
    not a 500 — and (per the merge-before-bookkeeping ordering) must leave the row PENDING so it
    can be rejected instead.
    """
    user = _make_user(seeded_db)
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    resp = client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), user), headers=_bearer(user)
    )
    assert resp.status_code == 202
    suggestion = _suggestions(seeded_db, user.id)[0]

    # Simulate a payload stored under looser rules: four images, which the schema caps at three.
    stored = dict(suggestion.suggested_data)
    stored["image_s3_keys"] = [_image_key(user) for _ in range(4)]
    suggestion.suggested_data = stored
    seeded_db.flush()

    resolve = f"/api/v1/moderation/suggestions/{suggestion.id}/resolve"
    approve = client.patch(resolve, json={"action": "APPROVE"}, headers=_bearer(mod))
    assert approve.status_code == 400
    assert approve.json()["error"]["code"] == "VALIDATION_ERROR"

    seeded_db.expire_all()
    assert seeded_db.get(UtilityPointSuggestion, suggestion.id).status is SuggestionStatus.PENDING


def test_approving_a_stored_payload_missing_a_required_field_is_400_not_500(
    client, seeded_db: Session
) -> None:
    """The merge re-validates the whole `SuggestRequest`, not just `SuggestedData`.

    Every `SuggestedData` field is optional (an EDIT is a delta), so the per-`suggestion_type`
    rules are the only thing asserting a CREATE has coordinates. Re-parsing the payload alone let a
    `CREATE_POINT` without them through to the `lon, lat = data.coordinates` unpack — a `TypeError`
    surfacing as a 500 mid-approval, the outcome the guard exists to prevent.
    """
    user = _make_user(seeded_db)
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    resp = client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), user), headers=_bearer(user)
    )
    assert resp.status_code == 202
    suggestion = _suggestions(seeded_db, user.id)[0]

    stored = dict(suggestion.suggested_data)
    del stored["coordinates"]
    suggestion.suggested_data = stored
    seeded_db.flush()

    resolve = f"/api/v1/moderation/suggestions/{suggestion.id}/resolve"
    approve = client.patch(resolve, json={"action": "APPROVE"}, headers=_bearer(mod))
    assert approve.status_code == 400
    assert approve.json()["error"]["code"] == "VALIDATION_ERROR"

    seeded_db.expire_all()
    assert seeded_db.get(UtilityPointSuggestion, suggestion.id).status is SuggestionStatus.PENDING


# --- restore: the staff-only `is_active` field ------------------------------------


def _delete_point(client, mod: User, point_id: int) -> None:
    resp = client.post(
        SUGGEST_URL,
        json={"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
        headers=_bearer(mod),
    )
    assert resp.status_code == 201


def test_moderator_restores_a_deleted_point(client, seeded_db: Session) -> None:
    """`DELETE_POINT` is not a one-way door.

    An `EDIT_POINT` carrying `is_active=true` is the only submission allowed to name an inactive
    target, and merging it puts the point back into `/utilities/search` and `/utilities/{id}`.
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)
    _delete_point(client, mod, point_id)
    assert point_id not in _search_ids(client)

    restore = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {"is_active": True},
    }
    resp = client.post(SUGGEST_URL, json=restore, headers=_bearer(mod))
    assert resp.status_code == 201
    assert resp.json()["point_id"] == point_id

    assert _point(seeded_db, point_id).is_active is True
    assert point_id in _search_ids(client)
    assert client.get(DETAIL_URL.format(point_id)).status_code == 200


def test_restoring_bumps_updated_at(client, seeded_db: Session) -> None:
    """A point coming back is an information change, so it advances the freshness timestamp.

    `now()` is frozen inside the test transaction (see the module docstring), so this asserts the
    merge *wrote* the column rather than comparing two clock readings: the row is back-dated first
    and the restore has to move it.
    """
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)
    _delete_point(client, mod, point_id)

    stale = datetime.datetime(2020, 1, 1)
    seeded_db.get(UtilityPoint, point_id).updated_at = stale
    seeded_db.flush()

    client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"is_active": True},
        },
        headers=_bearer(mod),
    )
    assert _point(seeded_db, point_id).updated_at > stale


def test_a_plain_edit_still_cannot_name_a_deleted_point(client, seeded_db: Session) -> None:
    """`is_active` widens the target rule for restores only — an ordinary edit still 404s."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)
    _delete_point(client, mod, point_id)

    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"name": "Resurrected by accident"},
        },
        headers=_bearer(mod),
    )
    assert resp.status_code == 404


def test_user_submitting_is_active_is_forbidden(client, seeded_db: Session) -> None:
    """Restoring is a staff decision — the field is a permission, so the refusal is a 403."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"is_active": True},
        },
        headers=_bearer(user),
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"
    assert _suggestions(seeded_db, user.id) == []  # nothing queued for a moderator to triage


def test_is_active_false_is_rejected_in_favour_of_delete_point(client, seeded_db: Session) -> None:
    """One vocabulary for removal: `is_active` only ever restores."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    point_id = _moderator_create_point(client, seeded_db, mod)

    resp = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"is_active": False},
        },
        headers=_bearer(mod),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _point(seeded_db, point_id).is_active is True


def test_create_rejects_is_active(client, seeded_db: Session) -> None:
    """A point is created live; a "draft point" state exists nowhere else in the system."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    payload = _create_payload(_cluster_id(seeded_db), mod)
    payload["suggested_data"]["is_active"] = True

    resp = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
