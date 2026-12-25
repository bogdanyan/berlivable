"""Presigned-upload tests for `POST /uploads/presigned-url`.

Layers:
- **Unit** — `build_object_key` / `content_type_for` (pure, no network): prefix per file_type, the
  `user_{id}` segment, extension handling, path-traversal stripping, uniqueness, image detection.
- **Auth / validation** — the endpoint requires a USER token and rejects non-image file names.
- **Round-trip vs real MinIO** — mint a presigned POST, upload bytes as multipart, then fetch them
  back through a presigned GET (`build_read_url`) and assert they match; also assert the policy's
  size cap rejects an oversized upload. Needs MinIO (`make up`); the `minio_bucket` fixture skips
  when it's unreachable, the same spirit as the DB-up requirement. CI waits for MinIO to be ready
  so these execute there too.
- **Confirm** (the orphan-reclamation hook) — `confirm_object` *copies* a staged object into the
  permanent prefix (leaving the original for the lifecycle rule), is idempotent, degrades to "keep
  the key" only when the object genuinely never existed, and maps every other storage failure to a
  retryable 503. Plus the pure key-entitlement predicates.
- **Lifecycle** — `ensure_lifecycle_rules` writes the expiry the disposability of staging
  rests on, and MinIO reads it back: both staging prefixes, never `confirmed/`.
"""

import uuid
from types import SimpleNamespace

import pytest
import requests
from botocore.exceptions import ClientError

from app.core import storage
from app.core.config import get_settings
from app.core.errors import APIError
from app.core.security import create_access_token
from app.db.models import User, UserRole

PRESIGN_URL = "/api/v1/uploads/presigned-url"


# --- unit: key derivation (no network) --------------------------------------------------


def test_build_object_key_image_prefix_and_extension():
    key = storage.build_object_key("IMAGE", "photo.jpg", 7)
    assert key.startswith("images/user_7/")
    assert key.endswith(".jpg")


def test_build_object_key_proof_prefix_and_lowercased_extension():
    key = storage.build_object_key("PROOF", "Deed.PNG", 42)
    assert key.startswith("proofs/user_42/")
    assert key.endswith(".png")  # extension lower-cased


def test_build_object_key_strips_path_traversal():
    key = storage.build_object_key("IMAGE", "../../etc/passwd.jpg", 1)
    assert ".." not in key
    assert key.startswith("images/user_1/")
    assert key.endswith(".jpg")  # only the sanitized extension survives, never the path


def test_build_object_key_drops_unsafe_extension():
    # A suffix with spaces isn't a real extension — dropped rather than echoed into the key.
    key = storage.build_object_key("IMAGE", "weird.j p g", 1)
    assert key.startswith("images/user_1/")
    assert "." not in key.rsplit("/", 1)[-1]  # no extension on the final segment


def test_build_object_key_is_unique_per_call():
    keys = {storage.build_object_key("IMAGE", "photo.jpg", 1) for _ in range(50)}
    assert len(keys) == 50


def test_content_type_for_images_and_non_images():
    assert storage.content_type_for("photo.jpg") == "image/jpeg"
    assert storage.content_type_for("shot.PNG") == "image/png"
    assert storage.content_type_for("doc.pdf") is None  # not an image → rejected upstream
    assert storage.content_type_for("noext") is None


# --- auth & validation ------------------------------------------------------------------


def test_presigned_url_requires_auth(client):
    resp = client.post(PRESIGN_URL, json={"file_type": "IMAGE", "file_name": "photo.jpg"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_presigned_url_rejects_non_image(client, db_session):
    user = _make_user(db_session)
    headers = {"Authorization": f"Bearer {create_access_token(user.id, user.role, 1)}"}
    resp = client.post(
        PRESIGN_URL,
        json={"file_type": "PROOF", "file_name": "ownership.pdf"},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


# --- round-trip against real MinIO ------------------------------------------------------


def _make_user(db) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=UserRole.USER,
    )
    db.add(user)
    db.flush()
    return user


def _presign(client, db_session, file_name: str = "photo.jpg") -> dict:
    user = _make_user(db_session)
    headers = {"Authorization": f"Bearer {create_access_token(user.id, user.role, 1)}"}
    resp = client.post(
        PRESIGN_URL,
        json={"file_type": "IMAGE", "file_name": file_name},
        headers=headers,
    )
    assert resp.status_code == 200
    return resp.json()


def _post_to_s3(payload: dict, body: bytes):
    # Presigned POST: the signed form fields go in `data`, the file part must come last.
    return requests.post(
        payload["upload_url"],
        data=payload["upload_fields"],
        files={"file": ("photo.jpg", body, payload["upload_fields"]["Content-Type"])},
        timeout=10,
    )


def test_presigned_upload_round_trip(client, db_session, minio_bucket):
    payload = _presign(client, db_session)
    assert payload["s3_key"].startswith("images/user_")

    # Unlike the DB (rolled back per test), MinIO writes are permanent — delete the object in a
    # finally so repeated runs don't accumulate orphans in the shared bucket.
    try:
        body = b"hello-berlivable-image-bytes"
        put = _post_to_s3(payload, body)
        assert put.status_code in (200, 204), put.text

        # The stored key is later usable: a presigned GET returns exactly what we uploaded.
        read_url = storage.build_read_url(payload["s3_key"])
        got = requests.get(read_url, timeout=10)
        assert got.status_code == 200
        assert got.content == body
    finally:
        storage._client().delete_object(Bucket=get_settings().s3_bucket, Key=payload["s3_key"])


def test_presigned_upload_rejects_oversized(client, db_session, minio_bucket):
    payload = _presign(client, db_session)

    # One byte over the policy's content-length-range: S3/MinIO rejects it, nothing is stored.
    oversized = b"x" * (storage.MAX_UPLOAD_BYTES + 1)
    resp = _post_to_s3(payload, oversized)
    assert resp.status_code >= 400, resp.text

    got = requests.get(storage.build_read_url(payload["s3_key"]), timeout=10)
    assert got.status_code == 404  # the oversized object was never written


# --- confirm (orphan reclamation) --------------------------------------------------


def test_confirmed_key_is_idempotent():
    assert storage.confirmed_key("images/user_1/a.jpg") == "confirmed/images/user_1/a.jpg"
    # Re-confirming an already-promoted key must not stack prefixes.
    assert storage.confirmed_key("confirmed/images/user_1/a.jpg") == "confirmed/images/user_1/a.jpg"


def test_confirm_object_copies_and_leaves_the_staged_original(minio_bucket):
    key = f"images/user_9/{uuid.uuid4().hex}.jpg"
    body = b"confirm-me"
    storage._client().put_object(Bucket=minio_bucket, Key=key, Body=body)

    try:
        stored = storage.confirm_object(key)
        assert stored == f"confirmed/{key}"

        # The promoted object is what a read URL now serves...
        got = requests.get(storage.build_read_url(stored), timeout=10)
        assert got.status_code == 200
        assert got.content == body
        # ...and the staged original survives: promotion is a copy, so a merge that later fails
        # leaves the upload exactly as it found it. The lifecycle rule reclaims it.
        assert requests.get(storage.build_read_url(key), timeout=10).status_code == 200
    finally:
        for k in (key, storage.confirmed_key(key)):
            storage._client().delete_object(Bucket=minio_bucket, Key=k)


def test_confirm_object_is_idempotent(minio_bucket):
    key = f"images/user_9/{uuid.uuid4().hex}.jpg"
    storage._client().put_object(Bucket=minio_bucket, Key=key, Body=b"x")

    try:
        first = storage.confirm_object(key)
        assert storage.confirm_object(key) == first
        # Confirming the promoted key itself is a no-op (no S3 call at all).
        assert storage.confirm_object(first) == first
        # And with the staged original gone (as the lifecycle rule will eventually leave it), a
        # re-run still resolves to the promoted copy rather than failing.
        storage._client().delete_object(Bucket=minio_bucket, Key=key)
        assert storage.confirm_object(key) == first
    finally:
        storage._client().delete_object(Bucket=minio_bucket, Key=storage.confirmed_key(key))


def test_confirm_object_keeps_key_when_nothing_was_uploaded(minio_bucket):
    # A key referencing an object that never existed can't be saved; the merge must not fail over
    # it, so the key is stored as-is (and stays subject to lifecycle expiry).
    key = f"images/user_9/{uuid.uuid4().hex}.jpg"
    assert storage.confirm_object(key) == key


def test_confirm_object_maps_storage_failure_to_503(monkeypatch):
    # A non-"missing" S3 error (throttling, 5xx) is infrastructure, not a bad key: it must surface
    # as the retryable 503 the API contract promises, never as a bare 500.
    def _boom(**_kwargs):
        raise ClientError({"Error": {"Code": "SlowDown"}}, "CopyObject")

    monkeypatch.setattr(storage, "_client", lambda: SimpleNamespace(copy_object=_boom))
    with pytest.raises(APIError) as excinfo:
        storage.confirm_object("images/user_9/x.jpg")
    assert excinfo.value.status_code == 503


def test_confirm_object_does_not_treat_a_denied_head_as_missing(monkeypatch):
    # The source is gone *and* we can't tell whether the promoted copy exists. Returning the
    # staging key here would persist it for a live point, which the lifecycle rule would then
    # delete days later — so this must fail loudly instead.
    def _missing(**_kwargs):
        raise ClientError({"Error": {"Code": "NoSuchKey"}}, "CopyObject")

    def _denied(**_kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "HeadObject")

    monkeypatch.setattr(
        storage, "_client", lambda: SimpleNamespace(copy_object=_missing, head_object=_denied)
    )
    with pytest.raises(APIError) as excinfo:
        storage.confirm_object("images/user_9/x.jpg")
    assert excinfo.value.status_code == 503


def test_delete_object_quietly_swallows_failures(monkeypatch):
    # Post-commit cleanup must never turn a completed request into an error.
    def _boom(**_kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject")

    monkeypatch.setattr(storage, "_client", lambda: SimpleNamespace(delete_object=_boom))
    storage.delete_object_quietly("confirmed/images/user_9/x.jpg")  # does not raise


# --- unit: key entitlement (pure) -------------------------------------------------------


def test_is_staged_key_of_matches_only_the_owner_and_namespace():
    assert storage.is_staged_key_of("images/user_7/a.jpg", "IMAGE", 7)
    assert not storage.is_staged_key_of("images/user_9/a.jpg", "IMAGE", 7)  # someone else's
    assert not storage.is_staged_key_of("proofs/user_7/a.jpg", "IMAGE", 7)  # wrong namespace
    assert not storage.is_staged_key_of("images/user_7/", "IMAGE", 7)  # bare prefix, no object
    # A `user_70` key must not pass as `user_7`'s.
    assert not storage.is_staged_key_of("images/user_70/a.jpg", "IMAGE", 7)


def test_is_confirmed_key():
    assert storage.is_confirmed_key("confirmed/images/user_7/a.jpg")
    assert not storage.is_confirmed_key("images/user_7/a.jpg")


def test_is_confirmed_key_of_matches_only_the_owner_and_namespace():
    # Promotion prefixes the whole staged key, so purpose + uploader stay checkable afterwards.
    assert storage.is_confirmed_key_of("confirmed/images/user_7/a.jpg", "IMAGE", 7)
    assert storage.is_confirmed_key_of("confirmed/proofs/user_7/a.jpg", "PROOF", 7)
    assert not storage.is_confirmed_key_of("confirmed/images/user_8/a.jpg", "IMAGE", 7)
    assert not storage.is_confirmed_key_of("confirmed/proofs/user_7/a.jpg", "IMAGE", 7)
    assert not storage.is_confirmed_key_of("confirmed/images/user_7/", "IMAGE", 7)
    # A staged key is not a confirmed one (that is `is_staged_key_of`'s job).
    assert not storage.is_confirmed_key_of("images/user_7/a.jpg", "IMAGE", 7)


def test_ensure_lifecycle_rules_expires_staging_only(minio_bucket):
    """The rule that makes staged uploads disposable: both staging prefixes expire, `confirmed/`
    never does — an object a suggestion claimed must outlive any queue wait."""
    storage.ensure_lifecycle_rules()

    rules = storage._client().get_bucket_lifecycle_configuration(Bucket=minio_bucket)["Rules"]
    expiry = {
        rule["Filter"]["Prefix"]: rule["Expiration"]["Days"]
        for rule in rules
        if rule["Status"] == "Enabled"
    }
    days = get_settings().s3_staging_expiry_days
    assert expiry == {"images/": days, "proofs/": days}
    assert not any(prefix.startswith("confirmed/") for prefix in expiry)
