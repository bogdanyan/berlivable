"""Session profile + user-administration endpoints (API contract §1 `GET /me`, §6).

- `GET /me` — the caller's own profile (any authenticated user).
- `POST /users` — provision an account. Authorization is **role-based**: creating a plain USER is
  public self-registration (no auth); creating a MODERATOR/ADMIN requires an ADMIN caller. Name and
  surname are required for every account created here (self-registration and admin provisioning
  alike); only the Google get-or-create path may create a user without them.
- `GET /users` / `PATCH /users/{id}/role` — ADMIN-only listing and role changes. The role change
  cannot empty the admin seat: demoting the last *active* ADMIN is a 409.

Account creation goes through `app.db.accounts.add_user` (shared with the Google path), which
flushes inside a SAVEPOINT so the DB's uniqueness constraints arbitrate race-free; this router maps
a surviving `IntegrityError` to the right 409 by inspecting the violated constraint.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_optional_user_lenient, require_min_role
from app.core.errors import conflict, forbidden, not_found, unauthenticated, validation_error
from app.core.logging import EventCategory, log_event
from app.core.passwords import MIN_PASSWORD_LENGTH, hash_password, is_strong_password
from app.core.ratelimit import client_ip, enforce, is_exempt
from app.db.accounts import (
    USERNAME_CONSTRAINT,
    add_user,
    change_user_role,
    integrity_constraint_name,
)
from app.db.models import User, UserRole
from app.db.session import get_db
from app.schemas.common import MessageResponse, error_responses
from app.schemas.users import (
    CreateUserRequest,
    UpdateRoleRequest,
    UserListResponse,
    UserOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    tags=["users"], responses=error_responses(400, 401, 403, 404, 409, 413, 429, 500)
)


@router.get("/me", response_model=UserOut)
def get_me(user: Annotated[User, Depends(get_current_user)]) -> User:
    """Return the current user's profile."""
    return user


def _authorize_user_creation(caller: User | None, role: UserRole) -> None:
    """Role-based gate for `POST /users`.

    Creating a plain USER is public self-registration (no auth). Any elevated role must be
    provisioned by an ADMIN: no token → 401, a non-admin token → 403.
    """
    if role == UserRole.USER:
        return
    if caller is None:
        raise unauthenticated()
    if caller.role != UserRole.ADMIN:
        raise forbidden("Insufficient permissions.")


def _existing_account_conflict(db: Session, *, email: str, username: str | None) -> str | None:
    """Cheap pre-insert existence check for a taken email/username, or `None` if free.

    A deterministic fast-path so a conflicting request is rejected *before* the expensive argon2
    hash (a DoS-amplification lever on this unauthenticated endpoint) and without relying on the
    driver exposing a constraint name. Not the authority: `add_user`'s constraint-arbitrated insert
    still settles concurrent races (this read can't).
    """
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        return "Email already registered."
    if username is not None and db.scalar(select(User.id).where(User.username == username)):
        return "Username already taken."
    return None


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    body: CreateUserRequest,
    request: Request,
    caller: Annotated[User | None, Depends(get_optional_user_lenient)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Provision an email/password account (see the module docstring for the authorization rule)."""
    _authorize_user_creation(caller, body.role)

    # The per-IP account-flooding bound, applied inline rather than as a dependency because an
    # elevated caller is exempt: this route is also how an ADMIN provisions moderators, and a
    # team set up from one office IP would otherwise trip a limit aimed at anonymous signup floods.
    if not is_exempt(caller):
        enforce("register_ip", client_ip(request))

    # Name and surname are mandatory for every `POST /users` account (self-registration and admin
    # provisioning alike); only the Google get-or-create path may create a user without them.
    if body.name is None or body.surname is None:
        raise validation_error("Name and surname are required.")

    if not is_strong_password(body.password):
        raise validation_error(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")

    # Reject known-conflicting requests before paying the argon2 hash cost (see helper).
    if conflict_message := _existing_account_conflict(db, email=body.email, username=body.username):
        raise conflict(conflict_message)

    try:
        user = add_user(
            db,
            email=body.email,
            role=body.role,
            password_hash=hash_password(body.password),
            name=body.name,
            surname=body.surname,
            supplied_username=body.username,
        )
    except IntegrityError as exc:
        # Reached only on a race the pre-check missed (a concurrent insert in between). A generated
        # username never reaches here — add_user retries it. Classify by the violated constraint;
        # if the driver didn't expose one we can't tell email from username apart, so log loudly
        # rather than silently mislabel.
        constraint = integrity_constraint_name(exc)
        if constraint == USERNAME_CONSTRAINT:
            raise conflict("Username already taken.") from exc
        if constraint is None:
            logger.warning("User-insert IntegrityError without a constraint name: %s", exc)
        raise conflict("Email already registered.") from exc

    db.commit()  # get_db does not commit for us
    db.refresh(user)  # load server-default id / token_version
    log_event(
        logger,
        logging.INFO,
        "account_created",
        EventCategory.IDENTITY,
        "account created: user_id=%s role=%s provisioned_by=%s",
        user.id,
        user.role.value,
        caller.id if caller is not None else "self-registration",
        created_user_id=user.id,
        role=user.role.value,
        # Two fields rather than one nullable id: `provisioned_by` answers "how was this account
        # made" for every row (a query grouping on it needs no null-handling), and the id is there
        # for the admin-provisioned half. A single null-for-self field would make the
        # common case unqueryable.
        provisioned_by="admin" if caller is not None else "self-registration",
        provisioned_by_user_id=caller.id if caller is not None else None,
    )
    return user


@router.get("/users", response_model=UserListResponse)
def list_users(
    _admin: Annotated[User, Depends(require_min_role(UserRole.ADMIN))],
    db: Annotated[Session, Depends(get_db)],
) -> UserListResponse:
    """List all users (ADMIN). The admin list is small — no pagination."""
    users = db.scalars(select(User).order_by(User.id)).all()
    items = [UserOut.model_validate(u) for u in users]
    return UserListResponse(items=items, total=len(items))


@router.patch("/users/{user_id}/role", response_model=MessageResponse)
def update_user_role(
    user_id: int,
    body: UpdateRoleRequest,
    admin: Annotated[User, Depends(require_min_role(UserRole.ADMIN))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Change a user's role and bump their `token_version` so existing tokens pick up the change.

    A wrapper: `app.db.accounts.change_user_role` owns the write, the bump, the audit
    line and the last-admin guard (a 409 — the system cannot be left with no admin who can sign
    in), and the console's user screen is its second caller.
    """
    target = db.get(User, user_id)
    if target is None:
        raise not_found("User not found.")

    changed = change_user_role(db, target=target, admin=admin, new_role=body.role)
    return MessageResponse(message="Role updated." if changed else "Role unchanged.")
