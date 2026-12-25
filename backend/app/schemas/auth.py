"""Auth wire schemas (API contract §1).

Requests are plain `BaseModel` (no `from_attributes` — they are not read off ORM rows).

Transport note: `password`/`new_password` cross the wire as plaintext inside the JSON body;
confidentiality is TLS's job (terminated at the LB/ingress in prod), not the app's.
Client-side hashing is deliberately avoided (it would turn the hash into a replayable
credential and break server-side argon2). The server hashes at rest via `app.core.passwords`
and never logs the plaintext.
"""

from pydantic import BaseModel, Field, field_validator

from app.core.emails import normalize_email
from app.db.models import UserRole

# Upper bound on any password field: argon2 processes the whole input, so an unbounded body is
# an amplification vector on the (unauthenticated) login path. Generous enough for passphrases.
MAX_PASSWORD_LENGTH = 1024

# RFC 5321's maximum forward-path length. Bounds the field without asserting the address is
# *well-formed* — see `LoginRequest`.
MAX_EMAIL_LENGTH = 254


class LoginRequest(BaseModel):
    """Email + password exchanged for an Application JWT.

    Both fields are plain unbounded `str` — the one place in the API where a write payload carries
    no schema constraint at all, and deliberately so. `/auth/login` answers **only** 401
    (API contract §1): every rejection, including a malformed or absurdly long input, must look
    identical, so nothing here may fail schema validation into a 400 that tells a prober their
    input never reached the credential check. That is also why `email` is not the `EmailStr` used
    on registration.

    The bounds still exist — `MAX_EMAIL_LENGTH` / `MAX_PASSWORD_LENGTH` are enforced by the
    handler, which answers the same generic 401 — and the 64 KiB body cap
    (`app.core.limits`) is what bounds the body before it is parsed at all.
    """

    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        return normalize_email(v)


class GoogleAuthRequest(BaseModel):
    """A Google IdToken exchanged for an Application JWT (shared `TokenResponse` shape)."""

    # Real Google IdTokens are ~1-2 KB JWTs; bound the body so this unauthenticated path can't
    # be used to push arbitrarily large payloads.
    id_token: str = Field(max_length=8192)


class TokenResponse(BaseModel):
    """The issued Application JWT (shared shape with `/auth/google`)."""

    access_token: str
    token_type: str = "bearer"
    role: UserRole  # serialized to its value, e.g. "MODERATOR"


class ChangePasswordRequest(BaseModel):
    """Rotate the current user's password (bumps token_version, ending other sessions)."""

    current_password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH)
