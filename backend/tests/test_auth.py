"""Auth core + guard tests.

Mounts three probe routes on a throwaway app
wired to the real dependencies (`get_optional_user`, `get_current_user`,
`require_min_role`), with `get_db` overridden onto the SAVEPOINT-isolated test session.
Users are inserted directly and tokens minted via
`create_access_token`.
"""

import datetime
import uuid

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.deps import get_current_user, get_optional_user, require_min_role
from app.core.errors import register_error_handlers
from app.core.security import create_access_token
from app.db.models import User, UserRole
from app.db.session import get_db


def _make_user(db: Session, role: UserRole = UserRole.USER, token_version: int = 1) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
        token_version=token_version,
    )
    db.add(user)
    db.flush()
    return user


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# Build the guard once at module scope (the intended usage; avoids a call in a default arg).
require_moderator = require_min_role(UserRole.MODERATOR)


@pytest.fixture
def auth_client(db_session: Session) -> TestClient:
    """A minimal app exposing the guards as probe routes, sharing the test session."""
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/optional")
    def optional(user: User | None = Depends(get_optional_user)) -> dict:
        return {"user_id": user.id if user else None}

    @app.get("/required")
    def required(user: User = Depends(get_current_user)) -> dict:
        return {"user_id": user.id, "role": user.role.value}

    @app.get("/moderator")
    def moderator(user: User = Depends(require_moderator)) -> dict:
        return {"user_id": user.id}

    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


# --- get_current_user (required) -----------------------------------------------------


def test_required_no_token_401(auth_client) -> None:
    resp = auth_client.get("/required")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_required_valid_token_200(auth_client, db_session: Session) -> None:
    user = _make_user(db_session, role=UserRole.USER)
    token = create_access_token(user.id, user.role, user.token_version)

    resp = auth_client.get("/required", headers=_bearer(token))
    assert resp.status_code == 200
    assert resp.json() == {"user_id": user.id, "role": "USER"}


def test_required_expired_token_401(auth_client, db_session: Session) -> None:
    user = _make_user(db_session)
    settings = get_settings()
    past = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=1)
    token = jwt.encode(
        {"sub": str(user.id), "role": "USER", "token_version": 1, "iat": past, "exp": past},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    resp = auth_client.get("/required", headers=_bearer(token))
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_required_bad_signature_401(auth_client, db_session: Session) -> None:
    user = _make_user(db_session)
    token = jwt.encode(
        {"sub": str(user.id), "role": "USER", "token_version": 1},
        "a-different-secret-of-sufficient-length-000000",
        algorithm="HS256",
    )
    resp = auth_client.get("/required", headers=_bearer(token))
    assert resp.status_code == 401


def test_required_malformed_token_401(auth_client) -> None:
    resp = auth_client.get("/required", headers=_bearer("not.a.jwt"))
    assert resp.status_code == 401


def test_required_token_version_mismatch_401(auth_client, db_session: Session) -> None:
    user = _make_user(db_session, token_version=1)
    token = create_access_token(user.id, user.role, user.token_version)

    # Simulate a logout / role change bumping the stored version after the token was issued.
    user.token_version = 2
    db_session.flush()

    resp = auth_client.get("/required", headers=_bearer(token))
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_required_unknown_user_401(auth_client) -> None:
    # A well-formed token whose subject doesn't exist in the DB.
    token = create_access_token(999999, UserRole.USER, 1)
    resp = auth_client.get("/required", headers=_bearer(token))
    assert resp.status_code == 401


# --- get_optional_user -----------------------------------------------------------------


def test_optional_no_token_anonymous(auth_client) -> None:
    resp = auth_client.get("/optional")
    assert resp.status_code == 200
    assert resp.json() == {"user_id": None}


def test_optional_valid_token_identified(auth_client, db_session: Session) -> None:
    user = _make_user(db_session)
    token = create_access_token(user.id, user.role, user.token_version)
    resp = auth_client.get("/optional", headers=_bearer(token))
    assert resp.status_code == 200
    assert resp.json() == {"user_id": user.id}


def test_optional_present_but_invalid_token_401(auth_client) -> None:
    # Confirmed semantics: a present-but-invalid token is rejected, not silently anonymous.
    resp = auth_client.get("/optional", headers=_bearer("not.a.jwt"))
    assert resp.status_code == 401


# --- require_min_role ------------------------------------------------------------------


def test_min_role_user_forbidden_403(auth_client, db_session: Session) -> None:
    user = _make_user(db_session, role=UserRole.USER)
    token = create_access_token(user.id, user.role, user.token_version)
    resp = auth_client.get("/moderator", headers=_bearer(token))
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"


def test_min_role_moderator_allowed(auth_client, db_session: Session) -> None:
    user = _make_user(db_session, role=UserRole.MODERATOR)
    token = create_access_token(user.id, user.role, user.token_version)
    resp = auth_client.get("/moderator", headers=_bearer(token))
    assert resp.status_code == 200
    assert resp.json() == {"user_id": user.id}


def test_min_role_admin_allowed(auth_client, db_session: Session) -> None:
    # Higher role admitted by the minimum-role convention.
    user = _make_user(db_session, role=UserRole.ADMIN)
    token = create_access_token(user.id, user.role, user.token_version)
    resp = auth_client.get("/moderator", headers=_bearer(token))
    assert resp.status_code == 200


def test_min_role_no_token_401(auth_client) -> None:
    resp = auth_client.get("/moderator")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"
