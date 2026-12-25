"""FastAPI auth dependencies (route guards).

Four building blocks for the whole API:
- `get_optional_user` — `Auth: Optional`. No token -> anonymous (`None`). A *present* token
  must be valid: bad signature/expiry, an unknown user, or a stale `token_version` all 401
  (so a revoked token surfaces even on public endpoints).
- `get_optional_user_lenient` — like the above, but a *present-yet-unusable* token resolves to
  anonymous (`None`) instead of 401. Only for the public self-registration path (`POST /users`),
  where a client's leftover expired token must not block signing up.
- `get_current_user` — `Auth: USER`. Requires a valid token; missing/invalid -> 401.
- `require_min_role(role)` — minimum-role RBAC (a MODERATOR route also admits ADMIN); too
  low -> 403.

`token_version` **and** `is_active` are re-checked against the DB on every request (revocation and
deactivation). The lookup is not cached.
"""

import logging
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.errors import APIError, forbidden, unauthenticated
from app.core.logging import set_current_user_id
from app.core.security import decode_access_token
from app.db.models import User, UserRole
from app.db.session import get_db

logger = logging.getLogger(__name__)

# auto_error=False: we render 401s through the standard envelope rather than HTTPBearer's
# own {"detail": ...} body.
_bearer = HTTPBearer(auto_error=False)

# Minimum-role ordering: USER < MODERATOR < ADMIN.
ROLE_RANK: dict[UserRole, int] = {
    UserRole.USER: 1,
    UserRole.MODERATOR: 2,
    UserRole.ADMIN: 3,
}


def _identify(user: User) -> None:
    """Stamp the resolved caller on the request context, so every later log line names them.

    Both optional-user resolvers call it; `get_current_user` and `require_min_role` are downstream
    of them, so the whole API is covered by these two call sites.
    """
    set_current_user_id(user.id)


def _is_usable(user: User | None, token_version: int) -> bool:
    """Whether a decoded token's subject may act: it exists, is current, and is not deactivated.

    The `is_active` half is a backstop rather than the control — `set_user_active` bumps
    `token_version`, so a deactivated account's outstanding tokens are already stale by the time
    they arrive. It is here because the row is loaded anyway, and because "deactivated accounts
    cannot act" should be true of this resolver on its own terms, not only as a consequence of
    something another module remembered to do.
    """
    return user is not None and user.token_version == token_version and user.is_active


def _log_rejected_token(subject: int, user: User | None) -> None:
    """Record *why* a syntactically valid token was refused.

    DEBUG on purpose. The 401 a caller sees is deliberately uniform, which makes "my token
    stopped working" the single most common local-debugging question — this line answers it. It
    stays off by default in production because an unauthenticated caller controls how often it
    fires, and log volume is not something they get to choose.
    """
    if user is None:
        reason = "unknown user"
    elif not user.is_active:
        reason = "deactivated account"
    else:
        reason = "stale token_version"
    logger.debug(
        "token rejected: %s (sub=%s)", reason, subject, extra={"reason": reason, "sub": subject}
    )


def get_optional_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> User | None:
    """Resolve the caller from a Bearer token, or `None` when no token is presented.

    A present token is fully validated; any failure raises 401 (never silently anonymous).
    """
    if credentials is None:
        return None

    claims = decode_access_token(credentials.credentials)
    user = db.get(User, claims.sub)
    if not _is_usable(user, claims.token_version):
        # Unknown/deleted user, a deactivated one, or a token invalidated by logout / role change.
        # Deliberately the same generic message as "no token at all": a caller must not be
        # able to tell a revoked token from a malformed one.
        _log_rejected_token(claims.sub, user)
        raise unauthenticated()
    _identify(user)
    return user


def get_optional_user_lenient(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> User | None:
    """Resolve the caller from a Bearer token, treating an unusable token as anonymous.

    Unlike `get_optional_user`, a present-but-invalid/expired/stale token does **not** 401 — it
    resolves to `None` (anonymous). Reserved for `POST /users`: a client attaches its
    stored JWT to every request, so a leftover expired token would otherwise block a legitimate
    self-registration. A *valid* token is still honored (so an admin can provision here).
    """
    if credentials is None:
        return None
    try:
        claims = decode_access_token(credentials.credentials)
    except APIError:
        return None
    user = db.get(User, claims.sub)
    if not _is_usable(user, claims.token_version):
        _log_rejected_token(claims.sub, user)
        return None
    _identify(user)
    return user


def get_current_user(
    user: Annotated[User | None, Depends(get_optional_user)],
) -> User:
    """Require an authenticated user; 401 when no valid token is presented."""
    if user is None:
        raise unauthenticated()
    return user


def require_min_role(min_role: UserRole):
    """Build a dependency enforcing a minimum role (higher roles are admitted)."""

    def _guard(user: Annotated[User, Depends(get_current_user)]) -> User:
        if ROLE_RANK[user.role] < ROLE_RANK[min_role]:
            raise forbidden("Insufficient permissions.")
        return user

    return _guard
