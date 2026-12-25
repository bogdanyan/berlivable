"""Auth endpoint + admin-bootstrap tests.

Uses the shared `client` fixture (real app, `get_db` overridden onto the SAVEPOINT session)
and inserts users directly with a real argon2 hash. Endpoints are hit at the full versioned
path (`/api/v1/auth/...`).
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.passwords import hash_password, verify_password
from app.core.security import decode_access_token
from app.db.models import User, UserRole
from app.db.seed import bootstrap_admin

LOGIN = "/api/v1/auth/login"
CHANGE = "/api/v1/auth/change-password"


def _make_user(
    db: Session,
    *,
    password: str | None = None,
    role: UserRole = UserRole.USER,
    email: str | None = None,
) -> User:
    user = User(
        email=email or f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
        password_hash=hash_password(password) if password is not None else None,
    )
    db.add(user)
    db.flush()
    return user


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- POST /auth/login ------------------------------------------------------------------


def test_login_success_returns_token_and_role(client, db_session: Session) -> None:
    user = _make_user(db_session, password="correct-horse", role=UserRole.MODERATOR)

    resp = client.post(LOGIN, json={"email": user.email, "password": "correct-horse"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["token_type"] == "bearer"
    assert data["role"] == "MODERATOR"
    # The issued token is a valid Application JWT for this user.
    claims = decode_access_token(data["access_token"])
    assert claims.sub == user.id
    assert claims.role == UserRole.MODERATOR


def test_login_wrong_password_401(client, db_session: Session) -> None:
    user = _make_user(db_session, password="correct-horse")
    resp = client.post(LOGIN, json={"email": user.email, "password": "wrong"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_failed_login_is_logged_with_a_hashed_email(
    client, db_session: Session, log_records
) -> None:
    """The cause is recorded server-side — the caller still learns nothing from the 401.

    The email is hashed with the same helper the rate limiter uses, so the two lines for one
    address join; a raw address must never reach the log.
    """
    from app.core.logging import JsonFormatter
    from app.core.ratelimit import hash_identity

    user = _make_user(db_session, password="correct-horse")

    client.post(LOGIN, json={"email": user.email, "password": "wrong"})

    (record,) = [r for r in log_records if getattr(r, "event", None) == "login_failed"]
    assert record.levelno == logging.WARNING
    assert record.reason == "wrong password"
    rendered = JsonFormatter().format(record)
    assert hash_identity(user.email) in rendered
    assert user.email not in rendered


def test_login_unknown_email_401(client) -> None:
    resp = client.post(LOGIN, json={"email": "nobody@example.com", "password": "whatever"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_login_google_only_account_401(client, db_session: Session) -> None:
    # No local password_hash -> cannot log in with a password (generic 401, no enumeration).
    user = _make_user(db_session, password=None)
    resp = client.post(LOGIN, json={"email": user.email, "password": "anything"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_login_email_is_case_and_whitespace_insensitive(client, db_session: Session) -> None:
    _make_user(db_session, password="correct-horse", email="mixedcase@example.com")
    resp = client.post(
        LOGIN, json={"email": "  MixedCase@Example.COM ", "password": "correct-horse"}
    )
    assert resp.status_code == 200


def test_login_over_long_input_is_the_same_401_not_a_400(client, db_session: Session) -> None:
    """Login answers 401 to *everything* (API contract §1).

    The length bounds are real — argon2 processes the whole input on an unauthenticated path — but
    enforcing them as schema validation would 400, telling a prober that their input never reached
    the credential check. Over-long email and password must be indistinguishable from a wrong one.
    """
    user = _make_user(db_session, password="correct-horse")
    baseline = client.post(LOGIN, json={"email": user.email, "password": "wrong"})

    long_password = client.post(LOGIN, json={"email": user.email, "password": "p" * 1025})
    long_email = client.post(
        LOGIN, json={"email": "a" * 250 + "@example.com", "password": "correct-horse"}
    )

    assert baseline.status_code == 401
    for resp in (long_password, long_email):
        assert resp.status_code == 401
        assert resp.json() == baseline.json()


# --- POST /auth/change-password --------------------------------------------------------


def test_change_password_invalidates_old_token(client, db_session: Session) -> None:
    """Change-password bumps token_version, killing the old session."""
    user = _make_user(db_session, password="old-password")
    old_token = client.post(LOGIN, json={"email": user.email, "password": "old-password"}).json()[
        "access_token"
    ]

    resp = client.post(
        CHANGE,
        json={"current_password": "old-password", "new_password": "new-strong-pw"},
        headers=_bearer(old_token),
    )
    assert resp.status_code == 200
    assert resp.json() == {"message": "Password changed."}

    # The old token is now rejected on the guarded route (token_version mismatch).
    replay = client.post(
        CHANGE,
        json={"current_password": "new-strong-pw", "new_password": "another-strong-pw"},
        headers=_bearer(old_token),
    )
    assert replay.status_code == 401

    # The new password logs in; the old one no longer does.
    assert (
        client.post(LOGIN, json={"email": user.email, "password": "new-strong-pw"}).status_code
        == 200
    )
    assert (
        client.post(LOGIN, json={"email": user.email, "password": "old-password"}).status_code
        == 401
    )


def test_change_password_wrong_current_401(client, db_session: Session) -> None:
    user = _make_user(db_session, password="old-password")
    token = client.post(LOGIN, json={"email": user.email, "password": "old-password"}).json()[
        "access_token"
    ]

    resp = client.post(
        CHANGE,
        json={"current_password": "not-the-current", "new_password": "new-strong-pw"},
        headers=_bearer(token),
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_change_password_no_local_password_409(client, db_session: Session) -> None:
    # A Google-only user can hold a valid JWT but has no local password to change.
    from app.core.security import create_access_token

    user = _make_user(db_session, password=None)
    token = create_access_token(user.id, user.role, user.token_version)

    resp = client.post(
        CHANGE,
        json={"current_password": "irrelevant", "new_password": "new-strong-pw"},
        headers=_bearer(token),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"


def test_change_password_weak_new_400(client, db_session: Session) -> None:
    user = _make_user(db_session, password="old-password")
    token = client.post(LOGIN, json={"email": user.email, "password": "old-password"}).json()[
        "access_token"
    ]

    resp = client.post(
        CHANGE,
        json={"current_password": "old-password", "new_password": "short"},
        headers=_bearer(token),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_change_password_requires_auth_401(client) -> None:
    resp = client.post(CHANGE, json={"current_password": "a", "new_password": "b"})
    assert resp.status_code == 401


# --- bootstrap_admin -------------------------------------------------------------------


def test_bootstrap_admin_creates_admin_and_is_idempotent(db_session: Session) -> None:
    created = bootstrap_admin(
        db_session, email="admin@example.com", password_hash=hash_password("admin-pw-123")
    )
    assert created is True

    admin = db_session.scalar(select(User).where(User.email == "admin@example.com"))
    assert admin is not None
    assert admin.role == UserRole.ADMIN
    assert verify_password("admin-pw-123", admin.password_hash)

    # Second call is a no-op (does not duplicate or overwrite).
    again = bootstrap_admin(
        db_session, email="admin@example.com", password_hash=hash_password("different")
    )
    assert again is False
    assert db_session.scalar(select(User).where(User.email == "admin@example.com")).id == admin.id


def test_bootstrap_admin_normalizes_email(client, db_session: Session) -> None:
    bootstrap_admin(
        db_session, email="  Root2@Example.COM ", password_hash=hash_password("root-pw-1234")
    )
    # Stored in canonical (trimmed, lower-cased) form...
    admin = db_session.scalar(select(User).where(User.email == "root2@example.com"))
    assert admin is not None
    assert admin.role == UserRole.ADMIN
    # ...and login works regardless of the casing the operator types.
    resp = client.post(LOGIN, json={"email": "ROOT2@example.com", "password": "root-pw-1234"})
    assert resp.status_code == 200


def test_bootstrap_admin_noop_when_unconfigured(db_session: Session, monkeypatch) -> None:
    # Cleared on the cached Settings instance rather than the environment: the values a developer
    # has in `backend/.env` are read from the file, so `delenv` would not hide them and this test
    # would pass in CI and fail on their machine.
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_email", None)
    monkeypatch.setattr(settings, "admin_password_hash", None)

    # Neither explicit args nor settings are set -> opt-out no-op.
    assert bootstrap_admin(db_session, email=None, password_hash=None) is False


def test_bootstrapped_admin_can_login(client, db_session: Session) -> None:
    bootstrap_admin(
        db_session, email="root@example.com", password_hash=hash_password("root-pw-1234")
    )

    resp = client.post(LOGIN, json={"email": "root@example.com", "password": "root-pw-1234"})
    assert resp.status_code == 200
    assert resp.json()["role"] == "ADMIN"
