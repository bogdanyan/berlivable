"""Tests for the moderation review path.

Covers `GET /moderation/suggestions` (queue, filter, pagination, item shape) and
`PATCH /moderation/suggestions/{id}/resolve` — the approval merge end-to-end (user suggests →
moderator approves → the point shows up in search/detail), rejection, and the conflict cases.

Driven through FastAPI (`client`) against the seeded Berlin dataset (`seeded_db`); callers are
inserted directly, mirroring `test_suggestions`/`test_vote`.

Timestamp caveat (as in `test_suggestions`): the whole test runs in one outer transaction, so
Postgres `now()` is constant — a test that needs to observe an `updated_at` bump forces an old
value first.

Storage caveat: submitting promotes the payload's S3 keys, so every test here touches MinIO
(hence the module-wide `minio_bucket`); a key that was never actually uploaded is kept as-is.
"""

import datetime
import uuid

import pytest
import requests
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.models import (
    Cluster,
    SuggestionStatus,
    Tag,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointSuggestion,
    UtilityPointTag,
)
from app.db.seed import CLUSTER_NAME

SUGGEST_URL = "/api/v1/utilities/suggest"
ME_SUGGESTIONS_URL = "/api/v1/me/suggestions"
MODERATION_URL = "/api/v1/moderation/suggestions"
RESOLVE_URL = "/api/v1/moderation/suggestions/{}/resolve"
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


def _suggestion(db: Session, suggestion_id: int) -> UtilityPointSuggestion:
    db.expire_all()
    return db.get(UtilityPointSuggestion, suggestion_id)


def _cluster_id(db: Session) -> int:
    return db.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))


def _staged_key(prefix: str, user: User) -> str:
    """A staged key the user is entitled to submit, backed by a real object (submitting promotes
    it, and a key with nothing behind it is rejected — see `test_suggestions`)."""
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
            "name": "Community Fountain",
            "coordinates": [13.40, 52.52],
            "cluster_id": cluster_id,
            "description": "Submitted by a regular user.",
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


def _search_ids(client) -> set[int]:
    return {f["id"] for f in client.post(SEARCH_URL, json={}).json()["features"]}


def _submit(client, db: Session, user: User, payload: dict | None = None) -> int:
    """Submit a suggestion as `user` and return its id (via the submitter's own listing)."""
    payload = payload if payload is not None else _create_payload(_cluster_id(db), user)
    assert client.post(SUGGEST_URL, json=payload, headers=_bearer(user)).status_code == 202
    body = client.get(ME_SUGGESTIONS_URL, headers=_bearer(user)).json()
    return body["items"][0]["id"]


def _moderator_create_point(client, db: Session, mod: User) -> int:
    """A live point, created through the moderator fast path (201 + immediate merge)."""
    resp = client.post(
        SUGGEST_URL, json=_create_payload(_cluster_id(db), mod), headers=_bearer(mod)
    )
    return resp.json()["point_id"]


def _resolve(client, mod: User, suggestion_id: int, action: str, reason: str | None = None):
    return client.patch(
        RESOLVE_URL.format(suggestion_id),
        json={"action": action, "reason": reason},
        headers=_bearer(mod),
    )


# --- auth ------------------------------------------------------------------------------


def test_list_requires_auth(client, seeded_db: Session) -> None:
    resp = client.get(MODERATION_URL)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_list_forbidden_for_regular_user(client, seeded_db: Session) -> None:
    resp = client.get(MODERATION_URL, headers=_bearer(_make_user(seeded_db)))
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"


def test_list_allowed_for_moderator_and_admin(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    admin = _make_user(seeded_db, role=UserRole.ADMIN)
    assert client.get(MODERATION_URL, headers=_bearer(mod)).status_code == 200
    assert client.get(MODERATION_URL, headers=_bearer(admin)).status_code == 200


def test_resolve_requires_auth(client, seeded_db: Session) -> None:
    resp = client.patch(RESOLVE_URL.format(1), json={"action": "APPROVE"})
    assert resp.status_code == 401


def test_resolve_forbidden_for_regular_user(client, seeded_db: Session) -> None:
    user = _make_user(seeded_db)
    suggestion_id = _submit(client, seeded_db, user)
    # Not even on one's own suggestion.
    resp = _resolve(client, user, suggestion_id, "APPROVE")
    assert resp.status_code == 403


# --- GET /moderation/suggestions -------------------------------------------------------


def test_list_returns_pending_queue_with_submitter(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    proof = _proof_key(user)
    payload = _create_payload(_cluster_id(seeded_db), user, proof_of_ownership_s3_key=proof)
    suggestion_id = _submit(client, seeded_db, user, payload)

    body = client.get(MODERATION_URL, params={"status": "PENDING"}, headers=_bearer(mod)).json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["id"] == suggestion_id
    assert item["suggestion_type"] == "CREATE_POINT"
    assert item["target_point_id"] is None
    assert item["status"] == "PENDING"
    assert item["suggested_data"]["name"] == "Community Fountain"
    assert item["proof_of_ownership_s3_key"] == f"confirmed/{proof}"  # promoted at submit
    assert item["user_id"] == user.id
    assert item["username"] == user.username
    assert item["reviewed_by"] is None
    assert item["resolution_reason"] is None
    assert item["resolved_at"] is None
    assert item["created_at"].endswith("Z")
    # Signed URLs for what is being judged: approving with a proof key flips is_owner_verified,
    # so the document has to be viewable from the queue itself.
    assert len(item["image_urls"]) == 1
    assert item["image_urls"][0].startswith("http")
    assert item["proof_of_ownership_url"].startswith("http")


def test_list_carries_the_submitters_reason(client, seeded_db: Session) -> None:
    """On a DELETE the payload is empty by contract, so this is the whole case for the row."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)
    _submit(
        client,
        seeded_db,
        user,
        {
            "suggestion_type": "DELETE_POINT",
            "target_point_id": point_id,
            "reason": "Boarded up since June.",
        },
    )

    item = client.get(MODERATION_URL, headers=_bearer(mod)).json()["items"][0]
    assert item["submitter_reason"] == "Boarded up since June."
    # ⚠️ Distinct from the moderator's own note, which is still unwritten at this point.
    assert item["resolution_reason"] is None


def test_list_item_without_uploads_has_no_urls(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"].pop("image_s3_keys")
    _submit(client, seeded_db, user, payload)

    item = client.get(MODERATION_URL, headers=_bearer(mod)).json()["items"][0]
    assert item["image_urls"] == []
    assert item["proof_of_ownership_url"] is None


def test_queue_image_url_resolves_before_approval(client, seeded_db: Session, minio_bucket) -> None:
    """The moderator must be able to *see* a pending upload. Now the queue signs the key the
    submission promoted, so no lifecycle rule can expire it from under the queue."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    image_key = _image_key(user)
    storage._client().put_object(Bucket=minio_bucket, Key=image_key, Body=b"pending-bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), user)
        payload["suggested_data"]["image_s3_keys"] = [image_key]
        _submit(client, seeded_db, user, payload)

        item = client.get(MODERATION_URL, headers=_bearer(mod)).json()["items"][0]
        assert item["suggested_data"]["image_s3_keys"] == [f"confirmed/{image_key}"]
        got = requests.get(item["image_urls"][0], timeout=10)
        assert got.status_code == 200
        assert got.content == b"pending-bytes"
    finally:
        for variant in (image_key, storage.confirmed_key(image_key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_list_shows_every_submitter(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    alice, bob = _make_user(seeded_db), _make_user(seeded_db)
    _submit(client, seeded_db, alice)
    _submit(client, seeded_db, bob)

    body = client.get(MODERATION_URL, headers=_bearer(mod)).json()
    assert {item["user_id"] for item in body["items"]} == {alice.id, bob.id}


def test_list_status_filter(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    _submit(client, seeded_db, user)  # PENDING
    _moderator_create_point(client, seeded_db, mod)  # APPROVED (fast path)

    unfiltered = client.get(MODERATION_URL, headers=_bearer(mod)).json()
    assert unfiltered["total"] == 2  # no default filter

    pending = client.get(MODERATION_URL, params={"status": "PENDING"}, headers=_bearer(mod)).json()
    assert pending["total"] == 1
    assert pending["items"][0]["user_id"] == user.id

    approved = client.get(
        MODERATION_URL, params={"status": "APPROVED"}, headers=_bearer(mod)
    ).json()
    assert approved["total"] == 1
    assert approved["items"][0]["user_id"] == mod.id


def test_list_pagination(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    for _ in range(3):
        client.post(
            SUGGEST_URL, json=_create_payload(_cluster_id(seeded_db), user), headers=_bearer(user)
        )

    body = client.get(MODERATION_URL, params={"limit": 2}, headers=_bearer(mod)).json()
    assert body["total"] == 3  # total ignores pagination
    assert len(body["items"]) == 2
    # Newest first.
    assert body["items"][0]["id"] > body["items"][1]["id"]

    page2 = client.get(
        MODERATION_URL, params={"limit": 2, "offset": 2}, headers=_bearer(mod)
    ).json()
    assert len(page2["items"]) == 1


# --- APPROVE ---------------------------------------------------------------------------


def test_approve_create_merges_into_search_and_detail(client, seeded_db: Session) -> None:
    """End to end: user suggests → moderator approves → the point is live."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    proof = _proof_key(user)
    payload = _create_payload(_cluster_id(seeded_db), user, proof_of_ownership_s3_key=proof)
    before = _search_ids(client)
    suggestion_id = _submit(client, seeded_db, user, payload)
    assert _search_ids(client) == before  # nothing live yet

    resp = _resolve(client, mod, suggestion_id, "APPROVE")
    assert resp.status_code == 200
    assert resp.json() == {"message": "Suggestion resolved."}

    new_ids = _search_ids(client) - before
    assert len(new_ids) == 1
    point_id = new_ids.pop()

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["name"] == "Community Fountain"
    assert detail["coordinates"] == [13.40, 52.52]
    assert detail["is_accessible"] is True
    assert detail["fees_desc"] == "Free"
    assert detail["is_owner_verified"] is True  # proof key promoted the claim on merge
    assert detail["tags"] == [
        {"name": "drinking_water", "display_name": "Drinking Water", "description": "Potable"}
    ]
    assert detail["schedule"] == [
        {"day_of_week": 1, "is_24h": False, "open_time": "08:00", "close_time": "20:00"}
    ]
    assert len(detail["images_urls"]) == 1

    # The point is credited to the submitter, not the approving moderator.
    assert _point(seeded_db, point_id).created_by == user.id

    row = _suggestion(seeded_db, suggestion_id)
    assert row.status is SuggestionStatus.APPROVED
    assert row.reviewed_by == mod.id
    assert row.resolved_at is not None


def test_approve_edit_applies_delta(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    edit = {
        "suggestion_type": "EDIT_POINT",
        "target_point_id": point_id,
        "suggested_data": {
            "name": "Renamed By User",
            "tags": [{"name": "wifi", "description": "Lobby only"}],
        },
    }
    suggestion_id = _submit(client, seeded_db, user, edit)
    assert _point(seeded_db, point_id).name == "Community Fountain"  # not yet applied

    assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 200

    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["name"] == "Renamed By User"
    assert [t["name"] for t in detail["tags"]] == ["wifi"]  # collection replaced
    assert detail["description"] == "Submitted by a regular user."  # untouched field survives


def test_approve_delete_drops_point_and_bumps_updated_at(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)
    assert point_id in _search_ids(client)

    suggestion_id = _submit(
        client,
        seeded_db,
        user,
        {"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
    )
    assert point_id in _search_ids(client)  # still live while PENDING

    # now() is constant within the test transaction — force an old value so a bump is observable.
    old = datetime.datetime(2020, 1, 1, 0, 0, 0)
    _point(seeded_db, point_id).updated_at = old
    seeded_db.flush()

    assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 200

    point = _point(seeded_db, point_id)
    assert point.is_active is False
    assert point.updated_at > old
    assert point_id not in _search_ids(client)
    assert client.get(DETAIL_URL.format(point_id)).status_code == 404


def test_approve_confirms_uploaded_objects(client, seeded_db: Session, minio_bucket) -> None:
    """The merged point references the promoted object. Promotion itself happened at submit;
    the merge re-runs `confirm_object` as an idempotent backstop and stores the key it returns."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)

    image_key, proof_key = _image_key(user), _proof_key(user)
    for key in (image_key, proof_key):
        storage._client().put_object(Bucket=minio_bucket, Key=key, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), user, proof_of_ownership_s3_key=proof_key)
        payload["suggested_data"]["image_s3_keys"] = [image_key]
        before = _search_ids(client)
        suggestion_id = _submit(client, seeded_db, user, payload)

        assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 200

        point_id = (_search_ids(client) - before).pop()
        stored = _point(seeded_db, point_id).images[0].s3_key
        assert stored == f"confirmed/{image_key}"
        assert requests.get(storage.build_read_url(stored), timeout=10).status_code == 200
        # The proof the moderator acted on is promoted too, and the suggestion points at it.
        assert _suggestion(seeded_db, suggestion_id).proof_of_ownership_s3_key == (
            f"confirmed/{proof_key}"
        )
        # Promotion copies: the staged original is left for the lifecycle rule, so nothing a
        # request touched can go missing if it later has to be retried.
        assert requests.get(storage.build_read_url(image_key), timeout=10).status_code == 200
    finally:
        for key in (image_key, proof_key):
            for variant in (key, storage.confirmed_key(key)):
                storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_approve_delete_confirms_the_ownership_proof(
    client, seeded_db: Session, minio_bucket
) -> None:
    """A DELETE can be an owner-requested takedown; the evidence must outlive staging too."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)
    proof_key = _proof_key(user)
    storage._client().put_object(Bucket=minio_bucket, Key=proof_key, Body=b"deed")

    try:
        suggestion_id = _submit(
            client,
            seeded_db,
            user,
            {
                "suggestion_type": "DELETE_POINT",
                "target_point_id": point_id,
                "proof_of_ownership_s3_key": proof_key,
            },
        )
        assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 200
        assert _suggestion(seeded_db, suggestion_id).proof_of_ownership_s3_key == (
            f"confirmed/{proof_key}"
        )
        assert requests.get(storage.build_read_url(f"confirmed/{proof_key}"), timeout=10).ok
    finally:
        for variant in (proof_key, storage.confirmed_key(proof_key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_approved_edit_deletes_the_images_it_replaced(
    client, seeded_db: Session, minio_bucket
) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    old_key, new_key = _image_key(mod), _image_key(user)
    for key in (old_key, new_key):
        storage._client().put_object(Bucket=minio_bucket, Key=key, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), mod)
        payload["suggested_data"]["image_s3_keys"] = [old_key]
        point_id = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]
        assert requests.get(storage.build_read_url(f"confirmed/{old_key}"), timeout=10).ok

        suggestion_id = _submit(
            client,
            seeded_db,
            user,
            {
                "suggestion_type": "EDIT_POINT",
                "target_point_id": point_id,
                "suggested_data": {"image_s3_keys": [new_key]},
            },
        )
        assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 200

        assert _point(seeded_db, point_id).images[0].s3_key == f"confirmed/{new_key}"
        # The replaced object is nothing's business any more — reclaimed after the commit.
        assert (
            requests.get(storage.build_read_url(f"confirmed/{old_key}"), timeout=10).status_code
            == 404
        )
        assert requests.get(storage.build_read_url(f"confirmed/{new_key}"), timeout=10).ok
    finally:
        for key in (old_key, new_key):
            for variant in (key, storage.confirmed_key(key)):
                storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_approved_edit_keeps_an_object_another_point_still_uses(
    client, seeded_db: Session, minio_bucket
) -> None:
    """Two points may reference the same object, so a release is only safe after a reference
    check — otherwise editing one point would blank out the other's image."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    shared_key = _image_key(mod)
    storage._client().put_object(Bucket=minio_bucket, Key=shared_key, Body=b"shared")

    try:
        ids = []
        for _ in range(2):
            payload = _create_payload(_cluster_id(seeded_db), mod)
            payload["suggested_data"]["image_s3_keys"] = [shared_key]
            ids.append(
                client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]
            )

        # Drop the image from the first point only.
        edit = {
            "suggestion_type": "EDIT_POINT",
            "target_point_id": ids[0],
            "suggested_data": {"image_s3_keys": []},
        }
        assert client.post(SUGGEST_URL, json=edit, headers=_bearer(mod)).status_code == 201

        assert _point(seeded_db, ids[0]).images == []
        # The second point still shows it, so the bytes must still be there.
        assert _point(seeded_db, ids[1]).images[0].s3_key == f"confirmed/{shared_key}"
        assert requests.get(storage.build_read_url(f"confirmed/{shared_key}"), timeout=10).ok
    finally:
        for variant in (shared_key, storage.confirmed_key(shared_key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_failed_merge_leaves_the_objects_untouched(
    client, seeded_db: Session, minio_bucket
) -> None:
    """A merge that can no longer run must change nothing in the bucket either: the suggestion goes
    back to PENDING with both its promoted object and its staged twin exactly as submit left them,
    so a moderator can retry or reject it without an image having gone missing in between."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    image_key = _image_key(user)
    storage._client().put_object(Bucket=minio_bucket, Key=image_key, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), user)
        payload["suggested_data"]["image_s3_keys"] = [image_key]
        suggestion_id = _submit(client, seeded_db, user, payload)

        # The referenced tag disappears between submission and review.
        seeded_db.execute(
            delete(UtilityPointTag).where(
                UtilityPointTag.tag_id.in_(select(Tag.id).where(Tag.name == "drinking_water"))
            )
        )
        seeded_db.execute(delete(Tag).where(Tag.name == "drinking_water"))
        seeded_db.flush()

        assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 400
        assert _suggestion(seeded_db, suggestion_id).status is SuggestionStatus.PENDING
        assert requests.get(storage.build_read_url(f"confirmed/{image_key}"), timeout=10).ok
        assert requests.get(storage.build_read_url(image_key), timeout=10).ok
    finally:
        for variant in (image_key, storage.confirmed_key(image_key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


# --- REJECT ----------------------------------------------------------------------------


def test_reject_records_reason_and_changes_nothing(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    before = _search_ids(client)
    suggestion_id = _submit(client, seeded_db, user)

    resp = _resolve(client, mod, suggestion_id, "REJECT", reason="Duplicate of an existing point.")
    assert resp.status_code == 200

    assert _search_ids(client) == before  # no point created

    # The submitter sees the outcome on their own listing.
    mine = client.get(ME_SUGGESTIONS_URL, headers=_bearer(user)).json()["items"][0]
    assert mine["status"] == "REJECTED"
    assert mine["resolution_reason"] == "Duplicate of an existing point."
    assert mine["resolved_at"] is not None

    row = _suggestion(seeded_db, suggestion_id)
    assert row.reviewed_by == mod.id


def test_reject_without_reason_is_allowed(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    suggestion_id = _submit(client, seeded_db, user)

    assert (
        client.patch(
            RESOLVE_URL.format(suggestion_id), json={"action": "REJECT"}, headers=_bearer(mod)
        ).status_code
        == 200
    )
    assert _suggestion(seeded_db, suggestion_id).resolution_reason is None


def test_reject_reclaims_the_promoted_objects(client, seeded_db: Session, minio_bucket) -> None:
    """A rejected submission's uploads left staging at submit, so nothing else will ever collect
    them — the rejection has to. The staged twins stay for the lifecycle rule."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    image_key, proof_key = _image_key(user), _proof_key(user)
    for key in (image_key, proof_key):
        storage._client().put_object(Bucket=minio_bucket, Key=key, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), user, proof_of_ownership_s3_key=proof_key)
        payload["suggested_data"]["image_s3_keys"] = [image_key]
        suggestion_id = _submit(client, seeded_db, user, payload)
        assert requests.get(storage.build_read_url(f"confirmed/{image_key}"), timeout=10).ok

        assert _resolve(client, mod, suggestion_id, "REJECT", "Not a real place").status_code == 200

        for key in (image_key, proof_key):
            confirmed = requests.get(storage.build_read_url(f"confirmed/{key}"), timeout=10)
            assert confirmed.status_code == 404
            assert requests.get(storage.build_read_url(key), timeout=10).ok
    finally:
        for key in (image_key, proof_key):
            for variant in (key, storage.confirmed_key(key)):
                storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_reject_keeps_an_object_a_point_uses(client, seeded_db: Session, minio_bucket) -> None:
    """An edit keeps an existing image by resubmitting its key; rejecting that edit must not blank
    out the live point the key still belongs to."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    image_key = _image_key(mod)
    storage._client().put_object(Bucket=minio_bucket, Key=image_key, Body=b"bytes")

    try:
        payload = _create_payload(_cluster_id(seeded_db), mod)
        payload["suggested_data"]["image_s3_keys"] = [image_key]
        point_id = client.post(SUGGEST_URL, json=payload, headers=_bearer(mod)).json()["point_id"]
        stored = _point(seeded_db, point_id).images[0].s3_key

        suggestion_id = _submit(
            client,
            seeded_db,
            user,
            {
                "suggestion_type": "EDIT_POINT",
                "target_point_id": point_id,
                "suggested_data": {"name": "Renamed", "image_s3_keys": [stored]},
            },
        )
        assert _resolve(client, mod, suggestion_id, "REJECT").status_code == 200

        assert _point(seeded_db, point_id).images[0].s3_key == stored
        assert requests.get(storage.build_read_url(stored), timeout=10).ok
    finally:
        for variant in (image_key, storage.confirmed_key(image_key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


def test_reject_keeps_an_image_another_suggestion_claims(
    client, seeded_db: Session, minio_bucket
) -> None:
    """Two submissions can name the same upload (a retry, or resubmitting one's own promoted key).
    Rejecting one must not delete it: the merge would store the key regardless — `confirm_object`
    short-circuits on a confirmed key — leaving the live point with a permanently broken image."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    image_key = _image_key(user)
    promoted = f"confirmed/{image_key}"

    payload = _create_payload(_cluster_id(seeded_db), user)
    payload["suggested_data"]["image_s3_keys"] = [image_key]
    first = _submit(client, seeded_db, user, payload)
    second = _submit(client, seeded_db, user, payload)

    assert _resolve(client, mod, first, "REJECT", "Duplicate").status_code == 200
    assert requests.get(storage.build_read_url(promoted), timeout=10).ok

    assert _resolve(client, mod, second, "APPROVE").status_code == 200
    point_id = _suggestion(seeded_db, second).target_point_id or max(_search_ids(client))
    assert _point(seeded_db, point_id).images[0].s3_key == promoted
    assert requests.get(storage.build_read_url(promoted), timeout=10).ok


def test_rejecting_every_claim_reclaims_the_object(
    client, seeded_db: Session, minio_bucket
) -> None:
    """The flip side of the two tests around this one: once no live suggestion holds the key, the
    last rejection must collect it. A REJECTED row is not a reference — otherwise two of them would
    protect each other forever and nothing would ever delete the object, since `confirmed/` has no
    lifecycle rule behind it."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    proof_key = _proof_key(user)
    promoted = f"confirmed/{proof_key}"

    def _claim(key: str) -> int:
        # ⚠️ A point of its own per claim: one contributor may hold only one PENDING
        # suggestion per point, and neither the point nor the count of them is what this test is
        # about — the two claims only have to be live *at the same time*, carrying one key.
        point_id = _moderator_create_point(client, seeded_db, mod)
        return _submit(
            client,
            seeded_db,
            user,
            {
                "suggestion_type": "EDIT_POINT",
                "target_point_id": point_id,
                "proof_of_ownership_s3_key": key,
            },
        )

    first, second = _claim(proof_key), _claim(promoted)

    assert _resolve(client, mod, first, "REJECT").status_code == 200
    assert _resolve(client, mod, second, "REJECT").status_code == 200

    assert requests.get(storage.build_read_url(promoted), timeout=10).status_code == 404
    assert requests.get(storage.build_read_url(proof_key), timeout=10).ok


def test_reject_keeps_a_proof_another_suggestion_carries(
    client, seeded_db: Session, minio_bucket
) -> None:
    """A proof key is never referenced by a point, so the reference check has to look at the other
    suggestions too — a rejected resubmission must not destroy evidence another one rests on."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)
    proof_key = _proof_key(user)
    storage._client().put_object(Bucket=minio_bucket, Key=proof_key, Body=b"deed")

    try:
        first = _submit(
            client,
            seeded_db,
            user,
            {
                "suggestion_type": "EDIT_POINT",
                "target_point_id": point_id,
                "proof_of_ownership_s3_key": proof_key,
            },
        )
        promoted = _suggestion(seeded_db, first).proof_of_ownership_s3_key
        assert promoted == f"confirmed/{proof_key}"

        # The submitter reuses their own promoted proof on a second claim, which is then rejected.
        # ⚠️ On a *second* point: one contributor holds at most one PENDING suggestion
        # per point, and what this test needs is two live claims on one key, not on one place.
        second = _submit(
            client,
            seeded_db,
            user,
            {
                "suggestion_type": "EDIT_POINT",
                "target_point_id": _moderator_create_point(client, seeded_db, mod),
                "proof_of_ownership_s3_key": promoted,
            },
        )
        assert _resolve(client, mod, second, "REJECT", "Duplicate claim").status_code == 200

        assert requests.get(storage.build_read_url(promoted), timeout=10).ok
        assert _resolve(client, mod, first, "APPROVE").status_code == 200
        assert _point(seeded_db, point_id).is_owner_verified is True
    finally:
        for variant in (proof_key, storage.confirmed_key(proof_key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)


# --- conflicts & failures ---------------------------------------------------------------


def test_resolve_unknown_suggestion_is_404(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    resp = _resolve(client, mod, 999999, "APPROVE")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_resolving_twice_is_409(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    suggestion_id = _submit(client, seeded_db, user)

    assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 200
    resp = _resolve(client, mod, suggestion_id, "REJECT")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"


def test_resolving_an_auto_approved_suggestion_is_409(client, seeded_db: Session) -> None:
    """A moderator's own fast-path submission is already APPROVED — not re-resolvable."""
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    _moderator_create_point(client, seeded_db, mod)
    suggestion_id = client.get(ME_SUGGESTIONS_URL, headers=_bearer(mod)).json()["items"][0]["id"]

    assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 409


def test_approving_edit_of_deleted_point_is_404_and_stays_pending(
    client, seeded_db: Session
) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)

    suggestion_id = _submit(
        client,
        seeded_db,
        user,
        {
            "suggestion_type": "EDIT_POINT",
            "target_point_id": point_id,
            "suggested_data": {"name": "Too Late"},
        },
    )
    # The target is deleted after submission, before review.
    client.post(
        SUGGEST_URL,
        json={"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
        headers=_bearer(mod),
    )

    resp = _resolve(client, mod, suggestion_id, "APPROVE")
    assert resp.status_code == 404
    # Nothing committed: the suggestion is still reviewable (the moderator can reject it).
    assert _suggestion(seeded_db, suggestion_id).status is SuggestionStatus.PENDING


def test_failed_approve_can_then_be_rejected(client, seeded_db: Session) -> None:
    mod = _make_user(seeded_db, role=UserRole.MODERATOR)
    user = _make_user(seeded_db)
    point_id = _moderator_create_point(client, seeded_db, mod)
    suggestion_id = _submit(
        client,
        seeded_db,
        user,
        {"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
    )
    client.post(
        SUGGEST_URL,
        json={"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
        headers=_bearer(mod),
    )

    assert _resolve(client, mod, suggestion_id, "APPROVE").status_code == 404
    resp = _resolve(client, mod, suggestion_id, "REJECT", reason="Point already removed.")
    assert resp.status_code == 200
    assert _suggestion(seeded_db, suggestion_id).status is SuggestionStatus.REJECTED
