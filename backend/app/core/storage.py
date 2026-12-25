"""S3 / object-storage helpers (presigned upload + read URLs).

Clients never stream binary through the API: they request a short-lived **presigned POST** and
upload the bytes direct-to-S3, then send back the resulting **key** (embedded later in a suggestion
payload — `image_s3_keys` / `proof_of_ownership_s3_key`). Read responses turn a stored key back
into a signed **GET** URL (the bucket is private).

**Staged vs confirmed keys.** A direct-to-S3 upload creates an object the moment the client POSTs
it, even if the user then abandons the flow — the DB never learns about it. Uploads therefore land
in a *staging* namespace (`images/` / `proofs/`) that is disposable by default, and **submitting a
suggestion** (`app.routers.suggestions`) promotes the keys it carries into the permanent
`confirmed/` prefix via `confirm_object`; the merge re-runs the same call as an idempotent backstop
for keys still in staging. `ensure_lifecycle_rules` configures the expiry that reclaims whatever
is left staged — an upload that was never attached to a suggestion at all.

Promotion at *submit* is what makes a short TTL correct: staging then only ever holds uploads with
no suggestion behind them (an upload→submit gap of minutes), so the rule can't reach an object a
suggestion still needs, however long it waits in the moderation queue. Objects a *rejected*
suggestion promoted are reclaimed explicitly (`app.db.suggestions.discard_released_objects`).

Promotion **copies**; it never deletes the staged original (the lifecycle rule collects that on its
own schedule). Nothing in this module destroys an object a request might still need: the only
delete lives in `delete_object_quietly`, which callers run *after* a successful commit.

Keys also encode who uploaded them (`{prefix}/user_{id}/…`, preserved under `confirmed/`), which
`is_staged_key_of` / `is_confirmed_key_of` turn into an ownership check — a submitted key must be
the submitter's own upload, so one user cannot attach another's file to a public point.

We use a presigned **POST policy** rather than a plain PUT specifically so the signature can carry
server-enforced conditions the client cannot exceed: a `content-length-range` cap (a PUT signature
can't bound object size at all) and an exact `Content-Type` (images only). Derivation
(`build_object_key`, `content_type_for`) is pure and unit-testable; the presign helpers need the
boto3 client.

Pure-ish module in the style of `app.core.security` / `app.core.google`. Works unchanged against
MinIO locally and real AWS S3 in production — the only difference is `s3_endpoint_url` (set for
MinIO, None on AWS).
"""

import logging
import mimetypes
import re
import time
from functools import lru_cache
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings, get_settings
from app.core.errors import service_unavailable

logger = logging.getLogger(__name__)

# Presign lifetimes. Uploads are one-shot and should expire quickly; read URLs are handed out on
# every detail fetch, so a longer window avoids the client re-signing mid-view.
UPLOAD_URL_EXPIRY_SECONDS = 900  # 15 min
READ_URL_EXPIRY_SECONDS = 3600  # 1 hour

# Hard cap on a single uploaded object, enforced by the POST policy's content-length-range so an
# authenticated client can't push arbitrarily large blobs into the bucket.
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB

# We store only images (a PROOF is a *photo* of an ownership document). The key prefix keeps
# sensitive ownership proofs in their own namespace for later access-control / per-purpose rules.
KEY_PREFIXES: dict[str, str] = {
    "IMAGE": "images",
    "PROOF": "proofs",
}

# Namespace for objects a suggestion has claimed. Everything outside it is staged and therefore
# disposable — the lifecycle rule expires the staging prefixes above, never this one.
CONFIRMED_PREFIX = "confirmed"

# A file extension we're willing to echo into the key: a dot plus a few alphanumerics.
_SAFE_SUFFIX = re.compile(r"^\.[A-Za-z0-9]{1,10}$")

# How long `ensure_lifecycle_rules` keeps retrying: it runs right after `docker compose up`, so the
# bucket may still be a second or two away from existing.
LIFECYCLE_RETRY_SECONDS = 30


@lru_cache
def _client_for(endpoint_url: str | None, region: str, access_key: str, secret_key: str):
    """Return a cached boto3 S3 client for a specific connection config.

    Keyed on the connection-relevant settings (not a zero-arg cache) so that if configuration
    changes — e.g. a test overrides the endpoint and clears `get_settings` — the next call builds a
    fresh client instead of returning a stale one. Path-style addressing (`endpoint/bucket/key`) is
    required for MinIO/localhost; SigV4 is what S3 presigned requests need.
    """
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def _client():
    """Return the S3 client for the current settings."""
    s = get_settings()
    return _client_for(s.s3_endpoint_url, s.s3_region, s.s3_access_key, s.s3_secret_key)


def endpoint_origin(settings: Settings | None = None) -> str:
    """The `scheme://host[:port]` a presigned URL will point at, as boto3 resolves it.

    Asked rather than reconstructed: the region→host mapping has special cases (`us-east-1` is the
    bare `s3.amazonaws.com`, not `s3.us-east-1.amazonaws.com`), and path-style addressing keeps the
    bucket out of the host, so any string-built guess is one AWS quirk away from being wrong. The
    panel's CSP `img-src` is the consumer, and there a wrong origin blanks every thumbnail.
    """
    s = settings or get_settings()
    client = _client_for(s.s3_endpoint_url, s.s3_region, s.s3_access_key, s.s3_secret_key)
    parts = urlsplit(client.meta.endpoint_url)
    return f"{parts.scheme}://{parts.netloc}"


def _safe_suffix(file_name: str) -> str:
    """Return a sanitized, lower-cased extension (incl. the dot) or '' if none is usable.

    `PurePosixPath(...).name` drops any directory components, so client-supplied traversal
    (`../../etc/passwd`) can't leak into the key; the regex rejects odd/multi-part suffixes.
    """
    suffix = PurePosixPath(file_name).suffix.lower()
    return suffix if _SAFE_SUFFIX.match(suffix) else ""


def content_type_for(file_name: str) -> str | None:
    """Return the `image/*` MIME type for `file_name`, or None if it isn't a recognized image.

    Pure (no network) so the router can reject non-image uploads before signing anything.
    """
    guessed, _ = mimetypes.guess_type(file_name)
    if guessed is not None and guessed.startswith("image/"):
        return guessed
    return None


def build_object_key(file_type: str, file_name: str, user_id: int) -> str:
    """Derive the S3 object key for an upload: `{prefix}/user_{id}/{uuid}{ext}`.

    A UUID base guarantees uniqueness (two users uploading `photo.jpg` must not collide) and the
    original name contributes only a sanitized extension, never a path.
    """
    return f"{staging_prefix_for(file_type, user_id)}{uuid4().hex}{_safe_suffix(file_name)}"


def staging_prefix_for(file_type: str, user_id: int) -> str:
    """The staging key prefix an upload of `file_type` by `user_id` must live under."""
    return f"{KEY_PREFIXES[file_type]}/user_{user_id}/"


def is_confirmed_key(s3_key: str) -> bool:
    """True for a key already promoted into the permanent namespace."""
    return s3_key.startswith(f"{CONFIRMED_PREFIX}/")


def is_staged_key_of(s3_key: str, file_type: str, user_id: int) -> bool:
    """True when `s3_key` is `user_id`'s own staged upload of `file_type`.

    Pure counterpart of `build_object_key`: the key layout is the authorization signal, so a
    caller can check entitlement without a database lookup. Rejects a bare prefix with no object
    name, so `images/user_1/` alone doesn't pass.
    """
    prefix = staging_prefix_for(file_type, user_id)
    return s3_key.startswith(prefix) and len(s3_key) > len(prefix)


def is_confirmed_key_of(s3_key: str, file_type: str, user_id: int) -> bool:
    """True when `s3_key` is `user_id`'s own **promoted** upload of `file_type`.

    Promotion prefixes the whole staged key, so the purpose + uploader survive into the permanent
    namespace and stay checkable without a database lookup. This is what lets a submit-promoted key
    pass the merge-time entitlement re-check: at that point it is confirmed but not yet referenced
    by any point.
    """
    if not is_confirmed_key(s3_key):
        return False
    return is_staged_key_of(s3_key.removeprefix(f"{CONFIRMED_PREFIX}/"), file_type, user_id)


def generate_upload_post(
    file_type: str, file_name: str, user_id: int, content_type: str
) -> tuple[str, str, dict[str, str]]:
    """Return `(s3_key, upload_url, upload_fields)` — a presigned POST the client uploads to.

    The client POSTs `upload_fields` plus the file part to `upload_url` (multipart/form-data). The
    policy pins the exact `Content-Type` and caps size at `MAX_UPLOAD_BYTES`; a request that exceeds
    either is rejected by S3, not by us.
    """
    key = build_object_key(file_type, file_name, user_id)
    resp = _client().generate_presigned_post(
        Bucket=get_settings().s3_bucket,
        Key=key,
        Fields={"Content-Type": content_type},
        Conditions=[
            {"Content-Type": content_type},
            ["content-length-range", 1, MAX_UPLOAD_BYTES],
        ],
        ExpiresIn=UPLOAD_URL_EXPIRY_SECONDS,
    )
    return key, resp["url"], resp["fields"]


def build_read_url(s3_key: str) -> str:
    """Turn a stored S3 key into a presigned GET URL (the bucket is private)."""
    return _client().generate_presigned_url(
        "get_object",
        Params={"Bucket": get_settings().s3_bucket, "Key": s3_key},
        ExpiresIn=READ_URL_EXPIRY_SECONDS,
    )


def confirmed_key(s3_key: str) -> str:
    """Return `s3_key`'s permanent-namespace form. Pure and idempotent."""
    if is_confirmed_key(s3_key):
        return s3_key
    return f"{CONFIRMED_PREFIX}/{s3_key}"


def confirm_object(s3_key: str) -> str:
    """Promote a staged upload to the permanent prefix; return **the key to store**.

    Called when a suggestion first claims a key — at **submit**, and again at merge, where it
    is a no-op for anything already promoted. It **copies** the object to `confirmed/…`, out of
    reach of the lifecycle rule that expires the staging prefixes. The staged original is
    deliberately left in place — the rule reclaims it on its own schedule, and not deleting it means
    a request that later fails or rolls back leaves the upload exactly as it found it, so a retry
    behaves identically.

    Degradation is one-directional — never lose a referenced object:

    - an already-confirmed key is returned untouched (no S3 call), so re-merging is idempotent;
    - a **missing source** is not an error *if* the confirmed copy already exists (a re-run whose
      staged original has since expired); otherwise the object was never uploaded and cannot be
      saved, so we log and keep the key rather than failing a moderator's approval over it;
    - **any other storage failure** — unreachable endpoint, throttling, a 5xx from S3 — raises 503,
      aborting the merge before it commits so the moderator can retry (mirrors `app.core.google`'s
      TransportError → 503). Only merges that actually carry keys touch S3 at all.
    """
    target = confirmed_key(s3_key)
    if target == s3_key:
        return s3_key

    bucket = get_settings().s3_bucket
    client = _client()
    try:
        client.copy_object(
            Bucket=bucket,
            CopySource={"Bucket": bucket, "Key": s3_key},
            Key=target,
        )
    except ClientError as exc:
        if _is_missing(exc):
            return _confirm_missing_source(client, bucket, s3_key, target)
        raise _unavailable() from exc
    except (BotoCoreError, OSError) as exc:
        raise _unavailable() from exc
    return target


def put_object(s3_key: str, data: bytes, content_type: str) -> None:
    """Upload `data` straight to the bucket.

    ⚠️ **Seeding only, and deliberately the one exception to "no binary crosses this service".**
    Every real upload goes browser/app → S3 through a presigned POST (`generate_upload_post`), so
    the API never handles file bytes; the demo seed has no browser to do that with, and its
    photos are generated rather than uploaded by anyone. `app.db.seed.seed_demo_activity` is the
    only caller — a route reaching for this is a bug.

    Raises 503 on any storage failure, like the rest of this module; the seed catches it, since a
    missing photo is not worth failing a demo seed over.
    """
    try:
        _client().put_object(
            Bucket=get_settings().s3_bucket,
            Key=s3_key,
            Body=data,
            ContentType=content_type,
        )
    except (BotoCoreError, ClientError, OSError) as exc:
        raise _unavailable() from exc


def delete_object_quietly(s3_key: str) -> None:
    """Best-effort delete of an object nothing references any more.

    For cleanup **after** a successful commit (an approved edit that replaced a point's images), so
    a storage hiccup must not turn a completed request into an error: every failure is logged and
    swallowed, leaving at worst an unreferenced object.
    """
    try:
        _client().delete_object(Bucket=get_settings().s3_bucket, Key=s3_key)
    except (ClientError, BotoCoreError, OSError) as exc:
        logger.warning("delete_object_quietly: could not delete %s: %s", s3_key, exc)


def ensure_lifecycle_rules() -> None:
    """Configure the bucket so staged uploads expire; confirmed objects never do.

    One expiry rule per staging prefix (`images/`, `proofs/`) at `s3_staging_expiry_days`, and
    deliberately **none** on `confirmed/` — that namespace holds objects a suggestion claimed, which
    must outlive any TTL (a suggestion may sit in the moderation queue for weeks). This is the local
    (MinIO) counterpart of the rule a production bucket declares; keep the two in sync.

    Ops-only (`make s3-lifecycle`, run by `make up`) — no request path calls it, so storage failures
    propagate as themselves rather than as the API's 503 envelope. The put is retried briefly so
    starting the stack doesn't race MinIO coming up.
    """
    settings = get_settings()
    rules = [
        {
            "ID": f"expire-staged-{prefix}",
            "Status": "Enabled",
            "Filter": {"Prefix": f"{prefix}/"},
            "Expiration": {"Days": settings.s3_staging_expiry_days},
        }
        for prefix in KEY_PREFIXES.values()
    ]

    deadline = time.monotonic() + LIFECYCLE_RETRY_SECONDS
    while True:
        try:
            _client().put_bucket_lifecycle_configuration(
                Bucket=settings.s3_bucket,
                LifecycleConfiguration={"Rules": rules},
            )
            return
        except (ClientError, BotoCoreError, OSError) as exc:
            if time.monotonic() >= deadline:
                raise
            logger.info("ensure_lifecycle_rules: storage not ready yet (%s); retrying", exc)
            time.sleep(1)


def main() -> None:
    """CLI: apply the staged-upload expiry rule and print what the bucket reports back."""
    ensure_lifecycle_rules()
    bucket = get_settings().s3_bucket
    config = _client().get_bucket_lifecycle_configuration(Bucket=bucket)
    print(f"lifecycle rules on {bucket}:")
    for rule in config["Rules"]:
        prefix = rule.get("Filter", {}).get("Prefix", "")
        days = rule.get("Expiration", {}).get("Days")
        print(f"  {rule['ID']}: {rule['Status']} — expire '{prefix}' after {days}d")


def _unavailable() -> Exception:
    """The retryable 503 the API contract promises for a storage failure."""
    return service_unavailable("Object storage is unavailable; please retry.")


def _is_missing(exc: ClientError) -> bool:
    """True when a ClientError means "that object isn't there" (S3 and MinIO differ in wording)."""
    return exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "NotFound", "404"}


def _confirm_missing_source(client, bucket: str, s3_key: str, target: str) -> str:
    """Resolve a confirm whose source object is gone: already-promoted re-run, or a bad key.

    Only an actual "not there" answer means the key was never uploaded. Anything else (403, a
    throttled HEAD) is a storage failure, and treating it as "never uploaded" would persist a
    staging key for a live point — which the lifecycle rule would then delete days later.
    """
    try:
        client.head_object(Bucket=bucket, Key=target)
    except ClientError as exc:
        if not _is_missing(exc):
            raise _unavailable() from exc
        logger.warning("confirm_object: no stored object for key %s; leaving key as-is", s3_key)
        return s3_key
    except (BotoCoreError, OSError) as exc:
        raise _unavailable() from exc
    return target


if __name__ == "__main__":
    main()
