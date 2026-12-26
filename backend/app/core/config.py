"""Application configuration via pydantic-settings.

Settings are read from the environment (and an optional `.env` file). Every setting
has a local-development default, so the service starts without a `.env`.
"""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-insecure-secret-change-me-in-production-0000"


class Settings(BaseSettings):
    """Runtime configuration for the backend service."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Berlivable API"
    environment: str = "local"
    log_level: str = "INFO"
    # Echo every SQLAlchemy statement. A separate knob from `log_level` on purpose:
    # SQL is the one stream far too loud to reach by dropping the whole app to DEBUG, and it is a
    # local-debugging tool ("what query did that endpoint actually run"), not a production setting.
    log_sql: bool = False
    # Stamped onto every log line (`app.core.logging`) so a log query can attribute a spike
    # to the deploy that caused it. Set from the image tag / git sha at build time; `dev` locally,
    # where the answer is always "whatever is checked out".
    release: str = "dev"
    api_v1_prefix: str = "/api/v1"
    database_url: str = "postgresql+psycopg://berlivable:berlivable@localhost:5432/berlivable"
    # Set when `database_url` points at a transaction pooler (PgBouncer, Supavisor). See
    # `app.db.session`.
    database_transaction_pooler: bool = False

    # Public hosting: serve only the routes in `app.main.PUBLIC_ROUTES`.
    public_read_only: bool = False
    # Vercel sets `VERCEL=1` itself. See `check_hosting`.
    vercel: bool = False

    # Auth / JWT. The default secret is for local dev only and MUST be overridden in
    # production (strong random value); tokens are HS256-signed and long-lived (revocation
    # is handled via the token_version claim, not short expiry).
    jwt_secret: str = DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_expiry_days: int = 90

    # Initial-admin bootstrap. Both must be set for `make seed-users` to provision the first ADMIN;
    # `admin_password_hash` is a *pre-computed* argon2id hash (generate with `python -m
    # app.core.passwords <plaintext>`) so plaintext never lives in config.
    admin_email: str | None = None
    admin_password_hash: str | None = None

    # Google OAuth2 sign-in. `google_client_id` is the audience (`aud`) a Google IdToken must
    # match; required for verification (obtain from Google Cloud Console).
    # There is deliberately no verification bypass — tests mock the google-auth verifier instead
    # (see `app.core.google`), so no verification-disabling switch reaches production.
    google_client_id: str | None = None

    # S3 / object storage (presigned uploads). Defaults target the local
    # MinIO emulator from docker-compose; production overrides these with the real bucket/region
    # and IAM credentials. `s3_endpoint_url` is None on real AWS so boto3 uses the standard S3
    # endpoints; locally it points at MinIO (path-style addressing, wired in `app.core.storage`).
    s3_bucket: str = "berlivable-local"
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_region: str = "us-east-1"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"

    # Staged-upload TTL: how long an object may sit in the disposable staging prefixes
    # (`images/`, `proofs/`) before the bucket's lifecycle rule expires it. Since a suggestion
    # promotes its keys to `confirmed/` at *submit*, staging only ever holds uploads that were
    # never attached to anything, so one day is generous. Applied by
    # `app.core.storage.ensure_lifecycle_rules` (`make s3-lifecycle`); a production bucket needs the
    # same rule. Whole days is the S3 lifecycle granularity.
    s3_staging_expiry_days: int = 1

    # Request hardening. No binary flows through the API — images go direct-to-S3 via
    # presigned POSTs — so every body is small JSON and 64 KiB is generous. Enforced by
    # `app.core.limits.BodySizeLimitMiddleware`.
    max_request_bytes: int = 64 * 1024

    # Rate limiting. An in-process token bucket enforcing only the *identity-aware*
    # rules the hosting edge cannot express, because it cannot decode a JWT; volumetric
    # per-IP defence belongs to the edge. Each rule is a
    # `<limit>` per `<window_seconds>` pair so an operator can retune one without touching code.
    # `rate_limit_enabled=False` disables every rule (local load testing, and the escape hatch if
    # a limit ever misfires in production).
    rate_limit_enabled: bool = True

    # Where the caller's IP comes from behind a proxy (`app.core.clientip`). Name only a header the
    # proxy itself sets: a client can forge any other, and with it a fresh rate limit per request.
    client_ip_header: str | None = None
    client_ip_trusted_hops: int = Field(default=1, ge=1)

    # /auth/login — keyed on the request body's **email**: credential stuffing arrives from
    # thousands of IPs against one account, which a per-IP rule cannot see. The per-IP companion
    # bounds the reverse shape (many accounts probed from one host). Both are checked before the
    # argon2 verify, so they also cap the CPU an unauthenticated caller can spend.
    rate_limit_login_email_limit: int = 5
    rate_limit_login_email_window_seconds: int = 15 * 60
    rate_limit_login_ip_limit: int = 20
    rate_limit_login_ip_window_seconds: int = 15 * 60

    # /auth/google — per IP; the identity inside the IdToken is only known after verification,
    # which is the expensive part being protected.
    rate_limit_google_ip_limit: int = 20
    rate_limit_google_ip_window_seconds: int = 15 * 60

    # POST /users — per IP; the only unauthenticated *write*, so this is the account-flooding
    # bound. MODERATOR/ADMIN callers are exempt (the route doubles as admin provisioning).
    rate_limit_register_ip_limit: int = 5
    rate_limit_register_ip_window_seconds: int = 60 * 60

    # Authenticated per-user rules. The presigned-url one is load-bearing for storage cost: the
    # POST policy pins the exact key, so repeated POSTs to one minted URL overwrite the *same*
    # object — mint rate therefore *is* the object-creation rate (60/h/user x 10 MiB ~ 14 GB/day),
    # which the 24h staging TTL turns into a rolling rather than cumulative ceiling.
    rate_limit_change_password_limit: int = 10
    rate_limit_change_password_window_seconds: int = 60 * 60
    rate_limit_presigned_url_limit: int = 60
    rate_limit_presigned_url_window_seconds: int = 60 * 60
    rate_limit_suggest_limit: int = 20
    rate_limit_suggest_window_seconds: int = 60 * 60
    rate_limit_vote_limit: int = 120
    rate_limit_vote_window_seconds: int = 60 * 60

    # Both search routes, per IP.
    # Generous on purpose: the key is an **IP** on a read path, so a hotel or a CGNAT egress shares
    # one bucket, and a map that pans and zooms fires a request per gesture. It is a floor, not the
    # defence — the durable answer to a read flood is edge throttling, which absorbs it
    # before it costs TLS, an ASGI task and a DB connection.
    rate_limit_search_ip_limit: int = 600
    rate_limit_search_ip_window_seconds: int = 5 * 60

    # Admin/moderator web console session. The panel cookie carries an Application JWT
    # with a `scope="panel"` claim and two independent bounds: `exp` is the **idle** window, rolled
    # forward on activity, while `iat` — which re-minting deliberately preserves — caps the
    # **absolute** session length. Idle out and you are logged out; stay active and you are still
    # logged out at the end of the working day.
    panel_session_idle_minutes: int = 30
    panel_session_max_hours: int = 12

    # Trusted-places filter. The net-likes floor (`like_count - dislike_count`) at which
    # a point counts as having "positive community confirmation". Derived at query time from the
    # denormalized vote counts — nothing is stored — so retuning it re-classifies every point at
    # once. The same number is the user-facing definition in docs/FUNCTIONAL.md
    # (*Trusted place*); change one and change both.
    trusted_min_net_likes: int = 3

    # Import runs. A run holds the single-flight lock on its source, so a run whose process
    # was killed mid-flight — a restart is the ordinary cause — wedges that source until
    # somebody fails it. `ingest_run_stale_seconds` is how long its heartbeat may go unrefreshed
    # before the console is allowed to: long enough to clear a slow feed fetch, short enough that a
    # dead run is recoverable within one admin's attention span. The fetch is the only stretch of a
    # run with no heartbeat in it, and the largest Berlin feed downloads in under a second — so a
    # minute is many times the slowest legitimate silence, and waiting longer only leaves an
    # operator watching a spinner for a worker that is already gone. `ingest_heartbeat_items` is
    # how often the worker refreshes it while applying, counted in records.
    ingest_run_stale_seconds: int = 60
    ingest_heartbeat_items: int = 25

    # How many plan items one console Apply request writes. An apply of 510 records is
    # minutes of work, and no single request may run that long — so the console applies a window at
    # a time and the browser asks again until the run is done. Per-item status is what makes that
    # resumable. Small enough that one request stays well inside any proxy's read timeout; large
    # enough that 510 records is ~10 requests rather than 500.
    ingest_apply_chunk_items: int = 50

    def check_hosting(self) -> None:
        """Refuse to serve with a local default that is unsafe in public, so a forgotten variable
        stops the start instead of opening the API."""
        if self.vercel and not self.public_read_only:
            raise RuntimeError("PUBLIC_READ_ONLY must be true on Vercel")
        if (self.vercel or self.environment != "local") and self.jwt_secret == DEV_JWT_SECRET:
            raise RuntimeError("JWT_SECRET must be set outside local development")

    @property
    def cookie_secure(self) -> bool:
        """Whether panel cookies carry `Secure` (HTTPS-only).

        Derived rather than configured, so it **fails closed**: only an explicit `local`
        environment — where the console is served over plain HTTP — drops the flag. A missing or
        misspelled `ENVIRONMENT` in production therefore still marks the session cookie Secure.
        """
        return self.environment != "local"

    @field_validator("client_ip_header", mode="after")
    @classmethod
    def _empty_header_is_none(cls, value: str | None) -> str | None:
        """Treat a blank `CLIENT_IP_HEADER` as unset."""
        return (value or "").strip() or None

    @field_validator("s3_endpoint_url", mode="after")
    @classmethod
    def _empty_endpoint_is_none(cls, value: str | None) -> str | None:
        """Treat a blank `S3_ENDPOINT_URL` as unset (real AWS S3).

        pydantic-settings parses an empty/whitespace env var as `""`, which boto3 rejects as an
        endpoint. Production unsets the endpoint to use the standard S3 endpoints, so normalize a
        blank value to `None` rather than let it presign against an empty host.
        """
        if value is not None and not value.strip():
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
