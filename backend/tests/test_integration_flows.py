"""Full-flow integration tests.

The per-router suites each prove one endpoint; this one walks the **journeys** those endpoints
compose into — sign up, upload, suggest, moderate, read back, vote, log out — so a change that
keeps every unit test green but breaks the hand-off between two steps is still caught.

Everything runs over HTTP with **one** deliberate exception: `_admin_row` inserts the initial ADMIN
directly, because an elevated account has no self-service creation path (that is the point of
`bootstrap_admin`). From there the flows use the real routes — the admin provisions the moderator
via `POST /users`, the contributor self-registers and logs in — so registration, login and the
role-based create authorization are themselves under test.

Caveats inherited from the suites these overlap:

- **Timestamps.** The whole test runs inside one outer transaction, so Postgres `now()` is frozen;
  assertions check *effects* (a value appearing, a value staying equal), never advancement.
- **Storage.** Flows 1 and 2 upload real objects and therefore need MinIO (`minio_bucket`) and
  clean up after themselves — MinIO writes are not rolled back. Flows 3–5 carry no S3 keys and run
  without it.
- **Rate limits.** The autouse `_reset_rate_limits` fixture keeps each flow's registrations and
  logins from spilling into the next; a flow that registers more than
  `RATE_LIMIT_REGISTER_IP_LIMIT` users anonymously would 429 on its own.
"""

import uuid

import pytest
import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.passwords import hash_password
from app.db.models import Cluster, User, UserRole, UtilityPoint
from app.db.seed import CLUSTER_NAME

LOGIN_URL = "/api/v1/auth/login"
LOGOUT_URL = "/api/v1/auth/logout"
CHANGE_PASSWORD_URL = "/api/v1/auth/change-password"
ME_URL = "/api/v1/me"
USERS_URL = "/api/v1/users"
PRESIGN_URL = "/api/v1/uploads/presigned-url"
SUGGEST_URL = "/api/v1/utilities/suggest"
ME_SUGGESTIONS_URL = "/api/v1/me/suggestions"
MODERATION_URL = "/api/v1/moderation/suggestions"
RESOLVE_URL = "/api/v1/moderation/suggestions/{}/resolve"
SEARCH_URL = "/api/v1/utilities/search"
DETAIL_URL = "/api/v1/utilities/{}"
VOTE_URL = "/api/v1/utilities/{}/vote"

PASSWORD = "integration-flow-password"

_uploaded_keys: list[str] = []


@pytest.fixture
def uploads(minio_bucket: str):
    """Real-MinIO flows: hand out the bucket and delete every object the flow uploaded.

    Both variants of each key go — the flow's own staged upload and the `confirmed/` copy submitting
    promotes it into — since only the DB half of a test is rolled back.
    """
    _uploaded_keys.clear()
    yield minio_bucket
    for key in _uploaded_keys:
        for variant in (key, storage.confirmed_key(key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=variant)
    _uploaded_keys.clear()


# --- actors ------------------------------------------------------------------------------


def _admin_row(db: Session) -> str:
    """Insert the initial ADMIN and return its email — the suite's only non-HTTP write."""
    email = f"admin-{uuid.uuid4().hex}@example.com"
    db.add(
        User(
            email=email,
            username=uuid.uuid4().hex[:12],
            role=UserRole.ADMIN,
            password_hash=hash_password(PASSWORD),
        )
    )
    db.flush()
    return email


def _login(client, email: str, password: str = PASSWORD) -> dict[str, str]:
    resp = client.post(LOGIN_URL, json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _register(client, *, role: str = "USER", headers: dict[str, str] | None = None) -> str:
    """Create an account through `POST /users`; an elevated `role` needs an ADMIN's `headers`."""
    email = f"{role.lower()}-{uuid.uuid4().hex}@example.com"
    resp = client.post(
        USERS_URL,
        json={"email": email, "password": PASSWORD, "role": role, "name": "Flow", "surname": role},
        headers=headers or {},
    )
    assert resp.status_code == 201, resp.text
    return email


# --- helpers -----------------------------------------------------------------------------


def _cluster_id(db: Session) -> int:
    return db.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))


def _point(db: Session, point_id: int) -> UtilityPoint:
    db.expire_all()  # drop identity-map state so we read what the committed request wrote
    return db.get(UtilityPoint, point_id)


def _search_ids(client, headers: dict[str, str] | None = None) -> set[int]:
    body = client.post(SEARCH_URL, json={}, headers=headers or {}).json()
    return {f["id"] for f in body["features"]}


def _feature(client, point_id: int, headers: dict[str, str] | None = None) -> dict:
    body = client.post(SEARCH_URL, json={}, headers=headers or {}).json()
    return next(f for f in body["features"] if f["id"] == point_id)["properties"]


def _upload(client, headers: dict[str, str], *, file_type: str = "IMAGE") -> str:
    """Presign → real multipart POST to MinIO → the staged key, as a client would do it."""
    file_name = "photo.jpg" if file_type == "IMAGE" else "deed.jpg"
    resp = client.post(
        PRESIGN_URL, json={"file_type": file_type, "file_name": file_name}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()

    put = requests.post(
        payload["upload_url"],
        data=payload["upload_fields"],
        files={
            "file": (file_name, b"integration-flow-bytes", payload["upload_fields"]["Content-Type"])
        },
        timeout=10,
    )
    assert put.status_code in (200, 204), put.text
    _uploaded_keys.append(payload["s3_key"])
    return payload["s3_key"]


def _url_ok(url: str) -> bool:
    """Does an already-signed URL (as a response hands it out) resolve?"""
    return requests.get(url, timeout=10).status_code == 200


def _readable(key: str) -> bool:
    """Does the object behind an S3 *key* exist? Signs the URL ourselves."""
    return _url_ok(storage.build_read_url(key))


def _queue_item(client, headers: dict[str, str], suggestion_id: int) -> dict:
    body = client.get(MODERATION_URL, params={"status": "PENDING"}, headers=headers).json()
    return next(item for item in body["items"] if item["id"] == suggestion_id)


def _my_suggestion(client, headers: dict[str, str]) -> dict:
    body = client.get(ME_SUGGESTIONS_URL, headers=headers).json()
    assert body["total"] >= 1
    return body["items"][0]  # newest first


# --- 1. contribute -----------------------------------------------------------------------


def test_contribution_journey_from_signup_to_live_point(
    client, seeded_db: Session, uploads
) -> None:
    """Sign up → upload → suggest → moderator approves → the point is live, with its image."""
    admin = _login(client, _admin_row(seeded_db))
    moderator = _login(client, _register(client, role="MODERATOR", headers=admin))
    contributor = _login(client, _register(client))

    image_key = _upload(client, contributor)
    proof_key = _upload(client, contributor, file_type="PROOF")

    name = f"Integration Charging Bench {uuid.uuid4().hex[:6]}"
    submit = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "CREATE_POINT",
            "proof_of_ownership_s3_key": proof_key,
            "suggested_data": {
                "name": name,
                "description": "Bench with sockets, submitted end-to-end.",
                "address": "Integrationsweg 1, 10178 Berlin",
                "coordinates": [13.4100, 52.5200],
                "cluster_id": _cluster_id(seeded_db),
                "is_accessible": True,
                "tags": [{"name": "device_charging", "description": "Two Schuko sockets."}],
                "image_s3_keys": [image_key],
                "operating_hours": [
                    {"day_of_week": 1, "open_time": "08:00", "close_time": "20:00"},
                ],
            },
        },
        headers=contributor,
    )
    assert submit.status_code == 202, submit.text
    assert "point_id" not in submit.json()  # a user's submission merges nothing yet

    # Pending: invisible to readers, visible to the moderator — with the uploads already promoted
    # out of staging, so the queue's signed URLs resolve while it waits.
    before = _search_ids(client)
    assert name not in {
        f["properties"]["name"] for f in client.post(SEARCH_URL, json={}).json()["features"]
    }

    suggestion_id = _my_suggestion(client, contributor)["id"]
    item = _queue_item(client, moderator, suggestion_id)
    assert item["suggested_data"]["name"] == name
    assert item["username"]  # the submitter is identifiable in the queue
    assert _url_ok(item["image_urls"][0])
    assert _url_ok(item["proof_of_ownership_url"])

    approve = client.patch(
        RESOLVE_URL.format(suggestion_id), json={"action": "APPROVE"}, headers=moderator
    )
    assert approve.status_code == 200, approve.text

    point_id = (_search_ids(client) - before).pop()
    detail = client.get(DETAIL_URL.format(point_id)).json()
    assert detail["name"] == name
    assert detail["is_owner_verified"] is True  # the proof key flipped it on merge
    assert [tag["name"] for tag in detail["tags"]] == ["device_charging"]
    assert len(detail["images_urls"]) == 1
    assert _url_ok(detail["images_urls"][0])

    # The stored key is the promoted one: no live reference points into the expiring namespace.
    stored = _point(seeded_db, point_id).images[0].s3_key
    assert stored == storage.confirmed_key(image_key)
    assert storage.is_confirmed_key(stored)

    assert _my_suggestion(client, contributor)["status"] == "APPROVED"


# --- 2. edit, rejected -------------------------------------------------------------------


def test_edit_rejected_leaves_the_point_and_reclaims_the_upload(
    client, seeded_db: Session, uploads
) -> None:
    """A rejected edit changes nothing and takes its promoted objects with it."""
    admin = _login(client, _admin_row(seeded_db))
    moderator = _login(client, _register(client, role="MODERATOR", headers=admin))
    contributor = _login(client, _register(client))

    target_id = sorted(_search_ids(client))[0]
    before = client.get(DETAIL_URL.format(target_id)).json()
    image_key = _upload(client, contributor)

    submit = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "EDIT_POINT",
            "target_point_id": target_id,
            "suggested_data": {
                "description": "Rewritten by a contributor.",
                "image_s3_keys": [image_key],
            },
        },
        headers=contributor,
    )
    assert submit.status_code == 202, submit.text
    assert _readable(storage.confirmed_key(image_key))  # claimed at submit

    suggestion_id = _my_suggestion(client, contributor)["id"]
    reject = client.patch(
        RESOLVE_URL.format(suggestion_id),
        json={"action": "REJECT", "reason": "Description is inaccurate."},
        headers=moderator,
    )
    assert reject.status_code == 200, reject.text

    after = client.get(DETAIL_URL.format(target_id)).json()
    assert after["description"] == before["description"]
    assert after["images_urls"] == before["images_urls"]
    assert (
        after["updated_at"] == before["updated_at"]
    )  # a rejected edit is not an information change

    mine = _my_suggestion(client, contributor)
    assert mine["status"] == "REJECTED"
    assert mine["resolution_reason"] == "Description is inaccurate."
    assert mine["resolved_at"] is not None

    # Nothing else would ever collect the promoted copy, so the rejection did.
    assert not _readable(storage.confirmed_key(image_key))
    assert _readable(image_key)  # the staged twin is left to the lifecycle rule

    # And the queue no longer offers it.
    pending = client.get(MODERATION_URL, params={"status": "PENDING"}, headers=moderator).json()
    assert all(item["id"] != suggestion_id for item in pending["items"])


# --- 3. read and vote --------------------------------------------------------------------


def test_read_then_vote_journey(client, seeded_db: Session) -> None:
    """Browse anonymously, sign in, vote — and watch both read views agree."""
    body = client.post(SEARCH_URL, json={"attribute_filters": {"tags": ["wifi"]}}).json()
    assert body["total"] >= 1
    point_id = body["features"][0]["id"]
    assert body["features"][0]["properties"]["user_vote"] is None  # anonymous has no vote

    before = client.get(DETAIL_URL.format(point_id)).json()
    assert before["likes"] == 0
    assert before["last_confirmed_at"] is None

    voter = _login(client, _register(client))
    like = client.post(VOTE_URL.format(point_id), json={"vote_type": "LIKE"}, headers=voter)
    assert like.status_code == 200, like.text

    detail = client.get(DETAIL_URL.format(point_id), headers=voter).json()
    assert (detail["likes"], detail["dislikes"]) == (1, 0)
    assert detail["user_vote"] == "LIKE"
    # The freshness contract: a LIKE confirms the point, it does not edit it.
    assert detail["last_confirmed_at"] is not None
    assert detail["updated_at"] == before["updated_at"]

    props = _feature(client, point_id, voter)
    assert (props["likes"], props["user_vote"]) == (1, "LIKE")
    assert _feature(client, point_id)["user_vote"] is None  # personal, not part of the public read

    clear = client.post(VOTE_URL.format(point_id), json={"vote_type": "NONE"}, headers=voter)
    assert clear.status_code == 200, clear.text
    cleared = client.get(DETAIL_URL.format(point_id), headers=voter).json()
    assert (cleared["likes"], cleared["user_vote"]) == (0, None)
    assert cleared["last_confirmed_at"] is not None  # the confirmation itself still happened


# --- 4. account & session ----------------------------------------------------------------


def test_account_session_lifecycle(client) -> None:
    """Register → login → /me → change password kills the old session → logout kills the new."""
    new_password = "another-integration-password"
    email = _register(client)
    headers = _login(client, email)

    me = client.get(ME_URL, headers=headers).json()
    assert me["email"] == email
    assert me["role"] == "USER"
    assert me["username"]  # generated handle

    change = client.post(
        CHANGE_PASSWORD_URL,
        json={"current_password": PASSWORD, "new_password": new_password},
        headers=headers,
    )
    assert change.status_code == 200, change.text

    # token_version bumped: the token minted before the change is dead, and so is the old password.
    assert client.get(ME_URL, headers=headers).status_code == 401
    assert client.post(LOGIN_URL, json={"email": email, "password": PASSWORD}).status_code == 401

    reissued = _login(client, email, new_password)
    assert client.get(ME_URL, headers=reissued).status_code == 200
    assert client.post(LOGOUT_URL, headers=reissued).status_code == 200
    assert client.get(ME_URL, headers=reissued).status_code == 401


# --- 5. staff write path -----------------------------------------------------------------


def test_staff_submissions_merge_immediately(client, seeded_db: Session) -> None:
    """A MODERATOR's create is live at once and never enters the queue; delete is the same path."""
    admin = _login(client, _admin_row(seeded_db))
    moderator_email = _register(client, role="MODERATOR", headers=admin)
    moderator = _login(client, moderator_email)

    # Self-registering as a MODERATOR is not a thing — the elevated role needs the admin above.
    escalation = client.post(
        USERS_URL,
        json={
            "email": f"nope-{uuid.uuid4().hex}@example.com",
            "password": PASSWORD,
            "role": "ADMIN",
        },
    )
    assert escalation.status_code in (401, 403)

    name = f"Moderator Curated Fountain {uuid.uuid4().hex[:6]}"
    created = client.post(
        SUGGEST_URL,
        json={
            "suggestion_type": "CREATE_POINT",
            "suggested_data": {
                "name": name,
                "coordinates": [13.3900, 52.5100],
                "cluster_id": _cluster_id(seeded_db),
                "tags": [{"name": "drinking_water"}],
            },
        },
        headers=moderator,
    )
    assert created.status_code == 201, created.text
    point_id = created.json()["point_id"]
    assert point_id in _search_ids(client)
    assert client.get(DETAIL_URL.format(point_id)).json()["name"] == name

    mine = _my_suggestion(client, moderator)
    assert mine["status"] == "APPROVED"
    pending = client.get(MODERATION_URL, params={"status": "PENDING"}, headers=moderator).json()
    assert all(item["id"] != mine["id"] for item in pending["items"])

    deleted = client.post(
        SUGGEST_URL,
        json={"suggestion_type": "DELETE_POINT", "target_point_id": point_id},
        headers=moderator,
    )
    assert deleted.status_code == 201, deleted.text
    assert point_id not in _search_ids(client)
    assert client.get(DETAIL_URL.format(point_id)).status_code == 404
    assert _point(seeded_db, point_id).is_active is False  # soft-removed, not dropped
