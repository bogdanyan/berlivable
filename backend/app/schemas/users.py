"""User wire schemas (API contract §1 `GET /me`, §6 User Administration).

`UserOut` is read off ORM rows (`from_attributes`); the request models are plain `BaseModel`.
`name`/`surname` are schema-optional here (kept nullable so `UserOut` can echo Google-only
accounts, which have no name), but the router **requires both** on every `POST /users` — the check
lives there, returning the 400 VALIDATION_ERROR envelope rather than a raw 422. `username` is
optional in the request — omitted/blank means "generate one".
"""

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.emails import normalize_email
from app.db.models import UserRole
from app.schemas.auth import MAX_EMAIL_LENGTH

# Simple length bounds on the free-text profile fields (mirrors the password bound's intent:
# don't accept unbounded strings, especially on the unauthenticated registration path).
_MAX_NAME_LENGTH = 100
_MAX_USERNAME_LENGTH = 50


class UserOut(BaseModel):
    """A user profile as returned by `GET /me`, `POST /users`, and `GET /users` items."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    role: UserRole
    username: str
    name: str | None
    surname: str | None
    # Only ever `false` on the ADMIN-only listing in practice — a deactivated account cannot
    # authenticate, so it never sees its own `GET /me`. Exposed so that listing does not have to
    # present a disabled account as an ordinary one.
    is_active: bool


class CreateUserRequest(BaseModel):
    """Provision an account. Public for `role=USER` (self-registration); ADMIN for higher roles.

    `email` is validated as an address here — unlike `LoginRequest`, which keeps a plain `str` so a
    malformed address can't be distinguished from a wrong password. This is the only place an email
    is *created*, so it is the only place worth rejecting garbage: `email` is the account's identity
    key, and a future password-reset flow has to be able to deliver to it.
    """

    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=MAX_EMAIL_LENGTH)
    password: str = Field(max_length=1024)
    role: UserRole = UserRole.USER  # safety default: an omitted role never mints a privileged one
    username: str | None = Field(default=None, max_length=_MAX_USERNAME_LENGTH)
    name: str | None = Field(default=None, max_length=_MAX_NAME_LENGTH)
    surname: str | None = Field(default=None, max_length=_MAX_NAME_LENGTH)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        # Runs after EmailStr's syntax check; account identity is case-insensitive.
        return normalize_email(v)

    @field_validator("username", "name", "surname")
    @classmethod
    def _trim_to_none(cls, v: str | None) -> str | None:
        """Trim surrounding whitespace and coerce a blank string to None (an omitted/blank
        username triggers generation; a blank name is treated as absent)."""
        if v is None:
            return None
        v = v.strip()
        return v or None


class UpdateRoleRequest(BaseModel):
    """Change a user's role (`PATCH /users/{id}/role`)."""

    role: UserRole


class UserListResponse(BaseModel):
    """The `{ items: [...], total }` envelope for `GET /users`."""

    items: list[UserOut]
    total: int
