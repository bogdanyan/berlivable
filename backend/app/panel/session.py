"""The panel's cookie session: minting, resolving, and its two expiry bounds.

The API model (a stored JWT sent as `Authorization: Bearer`) does not translate to a
browser, so the console gets its own resolver here — and *only* here. Everything that makes this
safe is a property of the token or the cookie, not of a session table:

- **`scope="panel"`.** `decode_access_token` compares the claim exactly, so an API token pasted
  into the cookie is refused (it would otherwise bring its 90-day expiry along and defeat the idle
  timeout) and this cookie replayed as a Bearer token is refused by the API.
- **Idle expiry** is the token's `exp` (`PANEL_SESSION_IDLE_MINUTES`), rolled forward on activity.
- **Absolute expiry** is measured from `iat` (`PANEL_SESSION_MAX_HOURS`), and re-minting carries
  the *original* `iat` through — so staying active cannot extend the session past the cap.
- **Rolling, but not on every request.** A re-mint happens only once the remaining idle window
  falls below half, so a busy screen emits one `Set-Cookie` per ~15 minutes rather than per click.
  The new cookie is attached by `PanelSecurityMiddleware`, not by the route, which is what stops a
  future screen from silently dropping the roll.
- **Revocation** is the existing `token_version`, re-read from the DB on every request. Logout
  bumps it — which also signs that person out of every API client. There is no per-session
  revoke; it would need a session table.

Every failure resolves to the same thing: `PanelRedirect` to the login page. There is nothing to
enumerate here — reaching this code at all requires a cookie we minted.
"""

import datetime
import logging
from typing import Annotated

from fastapi import Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.deps import ROLE_RANK
from app.core.errors import APIError
from app.core.logging import EventCategory, log_event, set_current_user_id
from app.core.security import create_access_token, decode_access_token
from app.db.models import User, UserRole
from app.db.session import get_db
from app.panel import PANEL_PREFIX
from app.panel.errors import PanelError, PanelRedirect

logger = logging.getLogger(__name__)

PANEL_SCOPE = "panel"
SESSION_COOKIE = "panel_session"

# The state key the resolver uses to hand a rolled cookie to the middleware. It lives on
# `request.state`, which is backed by the ASGI scope — the only channel a pure-ASGI middleware
# outside the router can read.
REFRESH_STATE_KEY = "panel_refresh_cookie"

# Anything below this cannot reach the console at all. Admin-only screens are guarded
# separately; the navigation merely reflects the role, it is never the control.
PANEL_MIN_ROLE = UserRole.MODERATOR


def idle_window() -> datetime.timedelta:
    return datetime.timedelta(minutes=get_settings().panel_session_idle_minutes)


def absolute_window() -> datetime.timedelta:
    return datetime.timedelta(hours=get_settings().panel_session_max_hours)


def mint_session_token(user: User, *, issued_at: datetime.datetime | None = None) -> str:
    """Mint a panel-scoped token expiring at the end of the idle window.

    `issued_at` is passed on a roll to preserve the original login time, which is what the absolute
    cap is measured from.
    """
    return create_access_token(
        user.id,
        user.role,
        user.token_version,
        scope=PANEL_SCOPE,
        issued_at=issued_at,
        expires_in=idle_window(),
    )


def set_session_cookie(response: Response, token: str) -> None:
    """Attach the session cookie.

    `Secure` comes from `settings.cookie_secure` (derived from `ENVIRONMENT`, so production fails
    closed). `SameSite=Strict` is a deliberate choice over `Lax`: `Lax` still attaches the cookie
    to top-level GET navigations, which would leave "state-changing requests are POSTs" doing real
    security work. The console is self-contained, so the only cost is that an emailed deep link
    lands on the login screen. `max_age` mirrors the token's own idle expiry so the browser drops
    a dead cookie rather than sending it.
    """
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(idle_window().total_seconds()),
        httponly=True,
        samesite="strict",
        secure=get_settings().cookie_secure,
        path=PANEL_PREFIX,
    )


def clear_session_cookie(response: Response) -> None:
    """Drop the session cookie. Path must match the one it was set with."""
    response.delete_cookie(SESSION_COOKIE, path=PANEL_PREFIX, httponly=True, samesite="strict")


def resolve_panel_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Resolve the signed-in operator from the panel cookie, or redirect to the login page.

    The order is deliberate: decode (signature, expiry **and** scope) → absolute cap → account and
    `token_version` → identify → schedule the roll. Nothing touches the DB until the token has
    proven itself.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise PanelRedirect()

    try:
        claims = decode_access_token(token, expected_scope=PANEL_SCOPE)
    except APIError:
        # Idle expiry lands here (PyJWT checks `exp`), as does an API token, a forged one, and a
        # cookie signed with a rotated secret. All of them mean the same thing to an operator.
        logger.debug("panel session rejected: bad or expired token")
        raise PanelRedirect() from None

    now = datetime.datetime.now(tz=datetime.UTC)
    if now - claims.iat >= absolute_window():
        log_event(
            logger,
            logging.INFO,
            "panel_session_expired",
            EventCategory.SESSION,
            "panel session hit the absolute cap (user_id=%s)",
            claims.sub,
            user_id=claims.sub,
            reason="absolute",
        )
        raise PanelRedirect()

    user = db.get(User, claims.sub)
    if user is None or user.token_version != claims.token_version or not user.is_active:
        logger.debug("panel session rejected: unknown, deactivated, or stale token_version")
        raise PanelRedirect()

    set_current_user_id(user.id)
    _schedule_roll(request, user, claims.iat, claims.exp, now)
    return user


def require_panel_role(min_role: UserRole = PANEL_MIN_ROLE):
    """Build a dependency requiring a minimum role, reusing the API's `ROLE_RANK` ordering.

    A too-low role is a 403 page, not a redirect: the operator *is* signed in, and bouncing them to
    a login form they would pass again is a loop, not an explanation. In practice a demotion also
    bumps `token_version` and kills the cookie first — this is the backstop.
    """

    def _guard(user: Annotated[User, Depends(resolve_panel_user)]) -> User:
        if ROLE_RANK[user.role] < ROLE_RANK[min_role]:
            raise PanelError(
                403, "Not permitted", "This account does not have access to that screen."
            )
        return user

    return _guard


def _schedule_roll(
    request: Request,
    user: User,
    issued_at: datetime.datetime,
    expires_at: datetime.datetime,
    now: datetime.datetime,
) -> None:
    """Stash a refreshed `Set-Cookie` for the middleware when the idle window is half spent."""
    if expires_at - now > idle_window() / 2:
        return
    carrier = Response()
    set_session_cookie(carrier, mint_session_token(user, issued_at=issued_at))
    setattr(request.state, REFRESH_STATE_KEY, carrier.headers["set-cookie"])
