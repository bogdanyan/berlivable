"""Google sign-in endpoint tests.

There is no runtime verification bypass — the endpoint always calls the google-auth verifier.
Tests activate the path by configuring a `google_client_id` and stubbing `verify_oauth2_token`
to return canned claims (or raise), so the suite stays hermetic without contacting Google.
"""

import uuid

import pytest
from google.auth.exceptions import TransportError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import google as google_module
from app.core.config import get_settings
from app.core.google import GoogleProfile
from app.core.security import decode_access_token
from app.db.models import User, UserRole
from app.routers.auth import _get_or_create_google_user

GOOGLE = "/api/v1/auth/google"


@pytest.fixture
def google_verified(monkeypatch: pytest.MonkeyPatch):
    """Activate the real path (a configured client_id) and let a test choose what the
    google-auth verifier returns for the token — or raise, to simulate a bad token."""
    monkeypatch.setattr(
        get_settings(), "google_client_id", "test-client-id.apps.googleusercontent.com"
    )

    def _set(claims: dict | None = None, *, error: Exception | None = None) -> None:
        def _fake(raw, request, audience):
            if error is not None:
                raise error
            return claims

        monkeypatch.setattr(google_module.google_id_token, "verify_oauth2_token", _fake)

    return _set


def _make_user(db: Session, *, role: UserRole = UserRole.USER, email: str | None = None) -> User:
    user = User(
        email=email or f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
    )
    db.add(user)
    db.flush()
    return user


# --- happy paths (verifier stubbed) ----------------------------------------------------


def test_google_new_user_issues_jwt_and_creates_account(
    google_verified, client, db_session: Session
) -> None:
    """A (mocked) token yields a JWT; a Google-only USER row is created."""
    google_verified(
        {
            "email": "newcomer@example.com",
            "email_verified": True,
            "given_name": "New",
            "family_name": "Comer",
        }
    )

    resp = client.post(GOOGLE, json={"id_token": "any-token"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["token_type"] == "bearer"
    assert data["role"] == "USER"

    user = db_session.scalar(select(User).where(User.email == "newcomer@example.com"))
    assert user is not None
    assert user.password_hash is None  # Google-only account
    assert user.role == UserRole.USER
    # Given/family name from the token seed the profile; a username is generated (non-null).
    assert user.name == "New"
    assert user.surname == "Comer"
    assert user.username
    claims = decode_access_token(data["access_token"])
    assert claims.sub == user.id
    assert claims.role == UserRole.USER


def test_google_links_to_existing_account(google_verified, client, db_session: Session) -> None:
    """An email matching a seeded account signs into it (no duplicate row)."""
    existing = _make_user(db_session, role=UserRole.ADMIN, email="admin@example.com")
    google_verified({"email": "admin@example.com", "email_verified": True})

    resp = client.post(GOOGLE, json={"id_token": "any-token"})

    assert resp.status_code == 200
    assert resp.json()["role"] == "ADMIN"  # reflects the existing account, not the USER default
    assert decode_access_token(resp.json()["access_token"]).sub == existing.id
    # No duplicate account was created.
    count = db_session.scalar(
        select(func.count()).select_from(User).where(User.email == "admin@example.com")
    )
    assert count == 1


def test_google_email_is_case_insensitive(google_verified, client, db_session: Session) -> None:
    existing = _make_user(db_session, email="mixedcase@example.com")
    google_verified({"email": "  MixedCase@Example.COM ", "email_verified": True})

    resp = client.post(GOOGLE, json={"id_token": "any-token"})

    assert resp.status_code == 200
    assert decode_access_token(resp.json()["access_token"]).sub == existing.id
    count = db_session.scalar(
        select(func.count()).select_from(User).where(User.email == "mixedcase@example.com")
    )
    assert count == 1


def test_google_email_verified_string_true_accepted(
    google_verified, client, db_session: Session
) -> None:
    # Some Google tokens carry `email_verified` as the string "true" rather than a JSON bool.
    google_verified({"email": "stringy@example.com", "email_verified": "true"})

    resp = client.post(GOOGLE, json={"id_token": "any-token"})

    assert resp.status_code == 200
    assert db_session.scalar(select(User).where(User.email == "stringy@example.com")) is not None


# --- rejections ------------------------------------------------------------------------


def test_google_unverified_email_401(google_verified, client) -> None:
    google_verified({"email": "x@example.com", "email_verified": False})
    resp = client.post(GOOGLE, json={"id_token": "any-token"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_google_missing_email_verified_401(google_verified, client) -> None:
    google_verified({"email": "x@example.com"})  # no email_verified claim
    resp = client.post(GOOGLE, json={"id_token": "any-token"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_google_invalid_token_401(google_verified, client) -> None:
    # verify_oauth2_token raises ValueError on a bad/expired/wrong-audience token.
    google_verified(error=ValueError("bad token"))
    resp = client.post(GOOGLE, json={"id_token": "tampered"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_google_no_client_id_configured_401(client) -> None:
    # No GOOGLE_CLIENT_ID in tests -> nothing to verify the audience against -> generic 401.
    resp = client.post(GOOGLE, json={"id_token": "any-token"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


def test_google_transport_error_maps_to_503(google_verified, client) -> None:
    # Google's cert endpoint unreachable -> our problem, not a bad credential -> retryable 503.
    google_verified(error=TransportError("google unreachable"))
    resp = client.post(GOOGLE, json={"id_token": "any-token"})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_google_id_token_over_max_length_rejected(client) -> None:
    resp = client.post(GOOGLE, json={"id_token": "x" * 8193})
    assert resp.status_code == 400  # schema bound, rendered as the envelope
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


# --- get-or-create race recovery (unit-tested on a fake session) -----------------------


class _FakeSavepoint:
    def __init__(self) -> None:
        self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True


class _FakeSession:
    """Minimal Session stand-in exercising `add_user`'s SAVEPOINT flush + the get-or-create
    refetch: `scalar` returns queued rows in order; `flush` raises an email-collision
    IntegrityError (constraint name absent → treated as non-username, so `add_user` re-raises)."""

    def __init__(self, scalar_results: list[User | None]) -> None:
        self._scalar_results = scalar_results
        self.savepoints: list[_FakeSavepoint] = []

    def scalar(self, _stmt) -> User | None:
        return self._scalar_results.pop(0)

    def begin_nested(self) -> _FakeSavepoint:
        sp = _FakeSavepoint()
        self.savepoints.append(sp)
        return sp

    def add(self, _obj) -> None:
        pass

    def flush(self) -> None:
        raise IntegrityError("INSERT", {}, Exception("duplicate key: users.email"))

    def commit(self) -> None:  # pragma: no cover - not reached when flush raises
        pass

    def refresh(self, _obj) -> None:  # pragma: no cover - not reached when flush raises
        pass


_RACE_PROFILE = GoogleProfile(email="race@example.com", name=None, surname=None)


def test_get_or_create_recovers_from_concurrent_insert() -> None:
    winner = User(email="race@example.com", username="racewinner", role=UserRole.USER)
    # First select misses (we try to create); after the losing insert's savepoint rollback, the
    # winner's row is visible on re-select.
    db = _FakeSession([None, winner])

    result = _get_or_create_google_user(db, _RACE_PROFILE)

    assert result is winner
    assert db.savepoints and db.savepoints[-1].rolled_back is True


def test_get_or_create_reraises_unexpected_integrity_error() -> None:
    # Insert fails but no row appears on re-select -> not the anticipated race -> surface it.
    db = _FakeSession([None, None])

    with pytest.raises(IntegrityError):
        _get_or_create_google_user(db, _RACE_PROFILE)
    assert db.savepoints and db.savepoints[-1].rolled_back is True
