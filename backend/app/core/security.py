"""Application JWT: minting and verifying the long-lived access token.

One token serves both identity providers (Google + local password). It
carries the user's `role` and `token_version` so RBAC and revocation are stateless-ish: the
guards in `app.core.deps` compare the token's `token_version` against the DB row and reject
stale tokens (bumped on logout / role change), rather than relying on short expiry.

There is an **audience-like `scope` claim**, and `decode_access_token` verifies it on every
call. The API's tokens are unscoped (`scope=None`, the default on both sides), the web console's
carry `scope="panel"`, and a mismatch either way is the generic 401 — so a long-lived API token
pasted into the panel cookie is refused, and a panel cookie replayed as a Bearer token is too.
Enforcing it *here* rather than in the resolvers is what makes that structural: a future decode
call site inherits the rule instead of having to remember it.

Pure module — no FastAPI or DB imports — so it stays trivially unit-testable. Verification
failures raise the standard `unauthenticated` envelope (generic, no user enumeration).
"""

import datetime

import jwt
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.errors import unauthenticated
from app.db.models import UserRole


class TokenClaims(BaseModel):
    """Decoded, validated JWT payload."""

    sub: int  # user id
    role: UserRole
    token_version: int
    iat: datetime.datetime
    exp: datetime.datetime
    # Absent on the API's tokens (the default), `"panel"` on the web console's cookie.
    scope: str | None = None


def create_access_token(
    user_id: int,
    role: UserRole,
    token_version: int,
    *,
    scope: str | None = None,
    issued_at: datetime.datetime | None = None,
    expires_in: datetime.timedelta | None = None,
) -> str:
    """Mint a signed HS256 access token for the given identity.

    `expires_in` overrides the configured `JWT_EXPIRY_DAYS` (the panel's idle window is minutes,
    not months). `issued_at` overrides `iat` and is what lets the panel **roll** a session forward:
    it re-mints with a fresh `exp` while carrying the original `iat` through, so the absolute cap
    measured from `iat` cannot be extended by staying active.
    """
    settings = get_settings()
    now = datetime.datetime.now(tz=datetime.UTC)
    lifetime = (
        expires_in if expires_in is not None else datetime.timedelta(days=settings.jwt_expiry_days)
    )
    payload = {
        "sub": str(user_id),  # RFC 7519: `sub` is a string
        "role": role.value,
        "token_version": token_version,
        "iat": issued_at if issued_at is not None else now,
        "exp": now + lifetime,
    }
    if scope is not None:
        payload["scope"] = scope
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, *, expected_scope: str | None = None) -> TokenClaims:
    """Verify signature, expiry **and scope**, returning the claims or raising 401.

    The scope check is exact and runs in both directions: the default `expected_scope=None`
    rejects any token that carries one, which is what keeps the versioned JSON API bearer-only
    without a single edit in `app.core.deps`.
    """
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        claims = TokenClaims.model_validate(payload)
    except (jwt.InvalidTokenError, ValueError) as exc:
        # InvalidTokenError covers expired/bad-signature/malformed; ValueError covers a
        # payload that decodes but fails claim validation (missing/wrong-typed claims). All of
        # them get the one generic 401 message — see `unauthenticated`.
        raise unauthenticated() from exc
    if claims.scope != expected_scope:
        raise unauthenticated()
    return claims
