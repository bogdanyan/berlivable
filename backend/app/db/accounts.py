"""Shared account persistence and credential verification for the sign-in paths.

`add_user` is the single race-proof way to insert a `User`: it flushes inside a SAVEPOINT so the
DB's uniqueness constraints arbitrate immediately, and — when the `username` is *generated* rather
than supplied — regenerates the handle with a new salt if it collides with a different account
(`uq_users_username`). Any other unique violation (a duplicate email, or a *supplied* username
that's taken) propagates as `IntegrityError` for the caller to translate, since the two callers
handle an email collision differently:

- `POST /users` → a 409 conflict.
- Google get-or-create → reuse the concurrently-created row.

This lives in the db layer so both routers can share it without a router-to-router dependency;
constraint→HTTP mapping stays in the router.

`authenticate_password_user` is the other shared piece: the email/password check behind
*both* `POST /auth/login` and the web console's login form. It is one function rather than two
because everything subtle about it is invisible from the call site — the constant-time-ish dummy
hash, the two rate-limit rules and the order they run in, and the hashed `login_failed` line — and
a second copy would drift. It returns `None` for every failure and lets each caller shape the
answer (the API a generic 401, the panel a re-rendered form).

This module also holds the **administration** half — `change_user_role` and `set_user_active`,
shared by `PATCH /users/{id}/role` and the console's user screens — plus `list_users_page`, the
console's paged listing. The two mutations are one function each for the same reason as above: every
one of them writes the field *and* bumps `token_version` *and* runs the lockout guards, and a
surface that did two of those three would look correct and leave a revoked operator signed in.
"""

import logging

from fastapi import Request
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import conflict, forbidden
from app.core.logging import EventCategory, log_event
from app.core.passwords import verify_password
from app.core.ratelimit import client_ip, enforce, hash_identity
from app.core.usernames import generate_username
from app.db.models import User, UserRole
from app.db.points import escape_like  # the shared LIKE-escaper; see its note in that module
from app.schemas.auth import MAX_EMAIL_LENGTH, MAX_PASSWORD_LENGTH

logger = logging.getLogger(__name__)

USERNAME_CONSTRAINT = "uq_users_username"
_MAX_USERNAME_RETRIES = 5

# A fixed throwaway hash used to equalize login timing when the account is missing or has no
# local password, so a failed lookup still spends ~one verify's worth of work (mitigates user
# enumeration via response timing). Hard-coded (not computed at import) to avoid an argon2 hash
# on every startup / test collection; its plaintext is irrelevant — it never matches a real login.
_DUMMY_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$XlDB71UuoZOlikO/JCn0dA"
    "$k2Eabn+qQQccaqCQ2+Zu8U+Phr+Euz+W9/o4cXQtmEA"
)


def integrity_constraint_name(exc: IntegrityError) -> str | None:
    """The name of the violated constraint, if the driver exposes it (psycopg → `.diag`)."""
    return getattr(getattr(exc.orig, "diag", None), "constraint_name", None)


def add_user(
    db: Session,
    *,
    email: str,
    role: UserRole | None = None,
    password_hash: str | None = None,
    name: str | None = None,
    surname: str | None = None,
    supplied_username: str | None = None,
) -> User:
    """Add and flush a `User`, returning it (the caller commits).

    If `supplied_username` is None, a handle is generated from `(email, name, surname)`; a
    collision on `uq_users_username` regenerates it with an incremented salt (bounded). A supplied
    username, or an email collision, is not retried — the `IntegrityError` propagates.
    """
    base_kwargs: dict = {
        "email": email,
        "name": name,
        "surname": surname,
        "password_hash": password_hash,
    }
    if role is not None:
        base_kwargs["role"] = role  # else the column server-default (USER) applies

    salt = 0
    while True:
        username = (
            supplied_username
            if supplied_username is not None
            else generate_username(email, name, surname, salt=salt)
        )
        user = User(username=username, **base_kwargs)
        savepoint = db.begin_nested()
        db.add(user)
        try:
            db.flush()
            return user
        except IntegrityError as exc:
            savepoint.rollback()
            generated = supplied_username is None
            collided_username = integrity_constraint_name(exc) == USERNAME_CONSTRAINT
            if generated and collided_username and salt < _MAX_USERNAME_RETRIES:
                # Expected to be vanishingly rare (the handle carries an email-hash suffix). Logged
                # because a *rate* of these is the signal that `generate_username` has lost its
                # spread — invisible otherwise, since the retry succeeds and nobody notices.
                log_event(
                    logger,
                    logging.INFO,
                    "username_collision",
                    EventCategory.OPS,
                    "username collision, regenerating with salt=%s",
                    salt + 1,
                    salt=salt + 1,
                )
                salt += 1
                continue
            raise


def authenticate_password_user(
    db: Session,
    request: Request,
    email: str,
    password: str,
) -> User | None:
    """Verify email + password, returning the account or `None` on **any** failure.

    Shared by `POST /auth/login` and the web console's login form, so both get the same behaviour:

    - **Length bounds first** (`MAX_EMAIL_LENGTH` / `MAX_PASSWORD_LENGTH`). They allocate nothing
      and returning here is what stops an unauthenticated caller using argon2 as an amplifier.
      They live here rather than on `LoginRequest` because a schema bound would 400, and the API
      route must answer 401 to everything.
    - **Then the per-IP rule, then the per-email one** (the bounded-cardinality ordering): the
      email identity is caller-chosen and mints a bucket per distinct value, so a host that is
      already throttled must stop minting them. Both buckets are consumed on every attempt,
      successful or not — refunding a success would not stop an attacker exhausting an email's
      bucket with wrong passwords anyway.
    - **Then one argon2 verify**, against `_DUMMY_HASH` when the account is missing or is
      Google-only, so the three failure shapes cost the same wall-clock time.
    - **Then the `is_active` check** — deliberately *after* the verify, not before it. A
      deactivated account must cost exactly what a live one costs, or the response time tells an
      attacker which addresses were once real.

    The only exception it raises is the 429; every credential failure is `None`, logged
    server-side with the cause. Callers must not distinguish those causes to the client.
    """
    if len(email) > MAX_EMAIL_LENGTH or len(password) > MAX_PASSWORD_LENGTH:
        log_failed_login(email, "over-long credentials")
        return None

    enforce("login_ip", client_ip(request))
    enforce("login_email", email)

    user = db.scalar(select(User).where(User.email == email))
    stored_hash = user.password_hash if user and user.password_hash else _DUMMY_HASH
    password_ok = verify_password(password, stored_hash)

    if user is None or user.password_hash is None or not password_ok:
        if user is None:
            reason = "no such account"
        elif user.password_hash is None:
            reason = "google-only account"
        else:
            reason = "wrong password"
        log_failed_login(email, reason)
        return None
    if not user.is_active:
        log_failed_login(email, "deactivated account")
        return None
    return user


def log_failed_login(email: str, reason: str) -> None:
    """Record a refused login with the cause — server-side only.

    The causes are indistinguishable to the caller by design (one generic 401 / one generic form
    error, no enumeration), but an operator investigating a spike needs to tell "one account under
    a password-guessing attack" from "a client that forgot this account is Google-only". The email
    is **hashed**, per the same rule `app.core.ratelimit.enforce` follows — so this line joins that
    module's `rate limit exceeded` warning for the same address without either shipping a raw one.

    Exported because the panel logs one refusal of its own (`insufficient role`) that never reaches
    the credential check.
    """
    identity = hash_identity(email)
    log_event(
        logger,
        logging.WARNING,
        "login_failed",
        EventCategory.SECURITY,
        "login failed: %s (identity=%s)",
        reason,
        identity,
        reason=reason,
        identity_hash=identity,
    )


def list_users_page(
    session: Session,
    *,
    q: str | None = None,
    role: UserRole | None = None,
    active: bool | None = None,
    limit: int,
    offset: int,
) -> tuple[list[User], int]:
    """One page of accounts (oldest first) plus the unpaginated total for that filter.

    Console-only, and the reason `GET /users` stays as the contract documents it — unpaginated,
    unfiltered. That suits an API consumer with a specific id in hand, not the screen an operator
    searches from, which is why the paging lives here.

    `q` matches email **or** username as a substring; `active=None` means both.
    """
    conditions: list[ColumnElement[bool]] = []
    if q:
        pattern = f"%{escape_like(q)}%"
        conditions.append(
            or_(User.email.ilike(pattern, escape="\\"), User.username.ilike(pattern, escape="\\"))
        )
    if role is not None:
        conditions.append(User.role == role)
    if active is not None:
        conditions.append(User.is_active.is_(active))

    total = session.scalar(select(func.count()).select_from(User).where(*conditions))
    rows = session.scalars(
        select(User).where(*conditions).order_by(User.id).limit(limit).offset(offset)
    ).all()
    return list(rows), total or 0


def change_user_role(
    session: Session,
    *,
    target: User,
    admin: User,
    new_role: UserRole,
) -> bool:
    """Set `target`'s role, bump their `token_version`, and commit. Returns whether it changed.

    Shared by `PATCH /users/{id}/role` and the console's user screen, so both inherit the
    last-admin guard below and the WARNING audit line. A request that names the role the account
    already has writes **nothing**: the bump would sign that person out of every device to record
    a decision that changed no authorization.
    """
    if new_role == target.role:
        return False
    _ensure_admin_seat_survives(session, target=target, new_role=new_role)

    previous = target.role
    target.role = new_role
    target.token_version += 1
    session.commit()
    # WARNING, not INFO: this is the only way anyone gains moderation or admin power, so it is the
    # first line to look for after an incident and should stand out even in a filtered view.
    log_event(
        logger,
        logging.WARNING,
        "role_changed",
        EventCategory.IDENTITY,
        "role changed: user_id=%s %s -> %s by admin_id=%s",
        target.id,
        previous.value,
        target.role.value,
        admin.id,
        target_user_id=target.id,
        previous_role=previous.value,
        new_role=target.role.value,
        admin_id=admin.id,
    )
    return True


def set_user_active(
    session: Session,
    *,
    target: User,
    admin: User,
    active: bool,
) -> bool:
    """Flip `target.is_active`, bump their `token_version`, and commit. Returns whether it changed.

    ⚠️ **The bump is half the feature.** `is_active` is checked when a token is *minted* (both
    sign-in paths) and when one is *resolved*; the version bump is what makes the tokens already in
    the wild stop working, and this function is the only place the two are guaranteed to happen
    together. Reactivation bumps too — the rule is "any authorization change invalidates the
    outstanding tokens", and one rule with no exceptions is cheaper to hold than two.

    Deactivation is reversible and keeps every contribution the account made (points, suggestions
    and votes are owned by the row, not by its ability to sign in). Erasure is a different feature
    and is deferred.
    """
    if target.is_active == active:
        return False
    if not active:
        _ensure_not_self(target, admin)
        _ensure_admin_seat_survives(session, target=target, new_role=None)

    target.is_active = active
    target.token_version += 1
    session.commit()
    log_event(
        logger,
        logging.WARNING,
        "account_reactivated" if active else "account_deactivated",
        EventCategory.IDENTITY,
        "account %s: user_id=%s by admin_id=%s",
        "reactivated" if active else "deactivated",
        target.id,
        admin.id,
        target_user_id=target.id,
        target_role=target.role.value,
        admin_id=admin.id,
    )
    return True


def _ensure_not_self(target: User, admin: User) -> None:
    """Refuse an admin switching off their own account.

    A 403 rather than a 409: nothing about the *state* of the system forbids it, the caller is
    simply not permitted to do it to themselves. Changing one's own role is deliberately **not**
    blocked here — stepping down is legitimate, and doing it as the last admin is caught below.
    """
    if target.id == admin.id:
        raise forbidden("You cannot deactivate your own account.")


def _ensure_admin_seat_survives(
    session: Session, *, target: User, new_role: UserRole | None
) -> None:
    """Refuse the change that would leave the system with no admin who can sign in.

    Both ways of losing an admin come through here — a demotion (`new_role` set) and a
    deactivation (`new_role` is None) — because they have identical consequences and guarding only
    one leaves the door open. "Survives" counts *active* admins other than the target: an
    admin who cannot authenticate is not a recovery path.

    A 409, not a 403: the caller has the authority, the system's state is what forbids it. There is
    no cheap recovery from an empty admin seat — `bootstrap_admin` is get-or-create and leaves an
    existing row alone, so it cannot restore a demoted or deactivated admin — which is what makes
    this worth a guard rather than a runbook entry.

    ⚠️ **The count is taken under a row lock**, and that is the whole reason it reads the ids
    instead of asking for a `count(*)`. Unlocked, two admins deactivating each other concurrently
    each see the other as the survivor, both commit, and the console becomes unreachable with no
    way back in. Every caller locks *all* active admins in `id` order — one consistent order, so
    the transactions queue rather than deadlock — and the loser re-reads under READ COMMITTED,
    finds the seat already down to one, and gets the 409.
    """
    if target.role is not UserRole.ADMIN or not target.is_active:
        return
    if new_role is UserRole.ADMIN:
        return
    admin_ids = session.scalars(
        select(User.id)
        .where(User.role == UserRole.ADMIN, User.is_active.is_(True))
        .order_by(User.id)
        .with_for_update()
    ).all()
    if not any(admin_id != target.id for admin_id in admin_ids):
        raise conflict("The last active administrator cannot be demoted or deactivated.")
