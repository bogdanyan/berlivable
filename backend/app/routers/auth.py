"""Authentication endpoints (API contract §1).

Two entry points issue the shared Application JWT — local email/password (`/auth/login`) and
Google OAuth (`/auth/google`) — plus password rotation and `/auth/logout`. The `/me` and
user-management endpoints live in `app.routers.users`.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.errors import conflict, unauthenticated, validation_error
from app.core.google import GoogleProfile, verify_google_id_token
from app.core.logging import EventCategory, log_event
from app.core.passwords import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    is_strong_password,
    verify_password,
)
from app.core.ratelimit import rate_limit
from app.core.security import create_access_token
from app.db.accounts import add_user, authenticate_password_user, log_failed_login
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import (
    ChangePasswordRequest,
    GoogleAuthRequest,
    LoginRequest,
    TokenResponse,
)
from app.schemas.common import MessageResponse, error_responses

router = APIRouter(tags=["auth"], responses=error_responses(400, 401, 409, 413, 429, 500, 503))

logger = logging.getLogger(__name__)


@router.post("/auth/login", response_model=TokenResponse)
def login(
    body: LoginRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """Exchange email + password for an Application JWT.

    A single generic 401 covers a bad password, an unknown email, and a Google-only account
    (no local `password_hash`) alike — no distinction, to avoid user enumeration. The email is
    already normalized (lower-cased) by `LoginRequest`, matching how accounts are stored.

    The credential check itself — the field bounds, the two rate-limit rules and the
    timing-equalizing dummy verify — lives in `app.db.accounts.authenticate_password_user`, shared
    with the web console's login form. Only the *shape of the refusal* differs between the
    two callers, and this one has exactly one shape: 401.
    """
    user = authenticate_password_user(db, request, body.email, body.password)
    if user is None:
        raise unauthenticated("Invalid email or password.")

    log_event(
        logger,
        logging.INFO,
        "login",
        EventCategory.SESSION,
        "login succeeded: user_id=%s role=%s",
        user.id,
        user.role.value,
        user_id=user.id,
        role=user.role.value,
    )
    token = create_access_token(user.id, user.role, user.token_version)
    return TokenResponse(access_token=token, role=user.role)


@router.post(
    "/auth/google",
    response_model=TokenResponse,
    dependencies=[Depends(rate_limit("google_ip"))],
)
def google_login(body: GoogleAuthRequest, db: Annotated[Session, Depends(get_db)]) -> TokenResponse:
    """Exchange a Google IdToken for an Application JWT.

    The token is verified and the account is located-or-created by its verified email — identity
    is the email, so a Google login for an already-provisioned address (e.g. the seeded admin)
    signs into that same account. New accounts are Google-only (`password_hash` stays NULL) with
    the default USER role; the token's given/family name seed `name`/`surname` and a username is
    generated.
    """
    profile = verify_google_id_token(body.id_token)
    user = _get_or_create_google_user(db, profile)
    token = create_access_token(user.id, user.role, user.token_version)
    return TokenResponse(access_token=token, role=user.role)


def _get_or_create_google_user(db: Session, profile: GoogleProfile) -> User:
    """Return the existing account for the profile's email, or create a Google-only USER for it.

    Concurrency-safe: if two first-ever sign-ins for the same new email race, the loser's insert
    hits the unique-email constraint — we return the row the winner created rather than surfacing a
    500. `add_user` flushes inside a SAVEPOINT, so after such a collision the session stays usable
    for the refetch.

    A **deactivated** account is refused here rather than resurrected. Everything else about
    deactivation is a `token_version` bump, which a Google sign-in would happily mint straight past
    — the verified email matches an existing row, so this path never asks whether that row is still
    allowed to sign in.
    """
    user = db.scalar(select(User).where(User.email == profile.email))
    if user is not None:
        if not user.is_active:
            # The same generic 401 the rest of the sign-in surface returns (no enumeration);
            # the cause goes to the log, hashed, like every other refused credential.
            log_failed_login(profile.email, "deactivated account")
            raise unauthenticated()
        log_event(
            logger,
            logging.INFO,
            "google_signin",
            EventCategory.SESSION,
            "google sign-in: existing account user_id=%s",
            user.id,
            user_id=user.id,
        )
        return user

    try:
        user = add_user(db, email=profile.email, name=profile.name, surname=profile.surname)
    except IntegrityError:
        user = db.scalar(select(User).where(User.email == profile.email))
        if user is None:
            raise  # not the race we anticipated — let it surface
        # Worth a line: this is the concurrency path the try/except exists for, and if it ever
        # fires at volume it is a client retry storm, not the rare double-tap it is sized for.
        log_event(
            logger,
            logging.WARNING,
            "google_signin_race",
            EventCategory.OPS,
            "google sign-in: lost the first-sign-in race, using user_id=%s",
            user.id,
            user_id=user.id,
        )
        return user
    db.commit()  # get_db does not commit for us
    db.refresh(user)  # load server-default id / role / token_version before minting the JWT
    log_event(
        logger,
        logging.INFO,
        "google_account_created",
        EventCategory.IDENTITY,
        "google sign-in: provisioned new account user_id=%s",
        user.id,
        user_id=user.id,
    )
    return user


@router.post(
    "/auth/change-password",
    response_model=MessageResponse,
    dependencies=[Depends(rate_limit("change_password", key="user"))],
)
def change_password(
    body: ChangePasswordRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Rotate the caller's password and bump `token_version`, invalidating all other sessions."""
    if user.password_hash is None:
        raise conflict("This account has no local password to change.")
    if not verify_password(body.current_password, user.password_hash):
        # A wrong *current* password on an authenticated session is a different signal from a
        # failed login: it means someone holding a valid token does not know the password.
        log_event(
            logger,
            logging.WARNING,
            "change_password_failed",
            EventCategory.SECURITY,
            "password change refused: wrong current password (user_id=%s)",
            user.id,
            user_id=user.id,
        )
        raise unauthenticated("Current password is incorrect.")
    if not is_strong_password(body.new_password):
        raise validation_error(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")

    user.password_hash = hash_password(body.new_password)
    user.token_version += 1  # invalidate every previously issued token
    db.commit()  # get_db does not commit for us
    log_event(
        logger,
        logging.INFO,
        "password_changed",
        EventCategory.IDENTITY,
        "password changed: user_id=%s token_version=%s",
        user.id,
        user.token_version,
        user_id=user.id,
        token_version=user.token_version,
    )
    return MessageResponse(message="Password changed.")


@router.post("/auth/logout", response_model=MessageResponse)
def logout(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Invalidate all of the caller's existing tokens by bumping `token_version`."""
    user.token_version += 1
    db.commit()  # get_db does not commit for us
    log_event(
        logger,
        logging.INFO,
        "logout",
        EventCategory.SESSION,
        "logout: user_id=%s token_version=%s",
        user.id,
        user.token_version,
        user_id=user.id,
        token_version=user.token_version,
    )
    return MessageResponse(message="Logged out.")
