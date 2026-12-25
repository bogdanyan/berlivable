"""User-management + session endpoint tests.

Covers `GET /me`, `POST /auth/logout`, and the §6 user-administration routes. Uses the shared
`client` fixture (real app, `get_db` overridden onto the SAVEPOINT session) and inserts callers
directly; endpoints are hit at the full versioned path.
"""

import logging
import uuid

from sqlalchemy.orm import Session

from app.core.passwords import hash_password
from app.core.security import create_access_token
from app.db.models import User, UserRole

ME = "/api/v1/me"
LOGOUT = "/api/v1/auth/logout"
LOGIN = "/api/v1/auth/login"
USERS = "/api/v1/users"


def _make_user(
    db: Session,
    *,
    role: UserRole = UserRole.USER,
    password: str | None = None,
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


def _token(user: User) -> str:
    return create_access_token(user.id, user.role, user.token_version)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _signup(email: str = "newbie@example.com", **overrides) -> dict:
    body = {
        "email": email,
        "password": "a-strong-password",
        "name": "New",
        "surname": "Bie",
    }
    body.update(overrides)
    return body


# --- GET /me ---------------------------------------------------------------------------


def test_me_returns_full_profile(client, db_session: Session) -> None:
    user = _make_user(db_session, role=UserRole.MODERATOR)
    user.name, user.surname = "Mod", "Erator"
    db_session.flush()

    resp = client.get(ME, headers=_bearer(_token(user)))

    assert resp.status_code == 200
    data = resp.json()
    assert data == {
        "id": user.id,
        "email": user.email,
        "role": "MODERATOR",
        "username": user.username,
        "name": "Mod",
        "surname": "Erator",
        "is_active": True,
    }


def test_me_requires_auth_401(client) -> None:
    resp = client.get(ME)
    assert resp.status_code == 401


# --- POST /auth/logout -----------------------------------------------------------------


def test_logout_bumps_token_version_and_kills_old_token(client, db_session: Session) -> None:
    user = _make_user(db_session)
    token = _token(user)

    resp = client.post(LOGOUT, headers=_bearer(token))
    assert resp.status_code == 200
    assert resp.json() == {"message": "Logged out."}

    # The token that was valid a moment ago is now rejected (token_version advanced).
    assert client.get(ME, headers=_bearer(token)).status_code == 401


def test_logout_requires_auth_401(client) -> None:
    assert client.post(LOGOUT).status_code == 401


# --- POST /users: public self-registration ---------------------------------------------


def test_public_registration_creates_user_and_can_login(client) -> None:
    resp = client.post(USERS, json=_signup())

    assert resp.status_code == 201
    data = resp.json()
    assert data["role"] == "USER"
    assert data["email"] == "newbie@example.com"
    assert data["name"] == "New" and data["surname"] == "Bie"
    assert data["username"]  # a handle was generated

    # The account is real: it can log in, and /me echoes the persisted profile.
    login = client.post(
        LOGIN, json={"email": "newbie@example.com", "password": "a-strong-password"}
    )
    assert login.status_code == 200
    me = client.get(ME, headers=_bearer(login.json()["access_token"]))
    assert me.json()["username"] == data["username"]


def test_public_registration_requires_name_and_surname(client) -> None:
    resp = client.post(USERS, json=_signup(surname=None))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_authenticated_non_admin_creating_user_requires_name(client, db_session: Session) -> None:
    # The name requirement is keyed on the request, not "no token": a logged-in non-admin
    # self-registering a USER must still supply name/surname; a valid token does not skip the check.
    caller = _make_user(db_session, role=UserRole.MODERATOR)
    resp = client.post(USERS, json=_signup(surname=None), headers=_bearer(_token(caller)))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_registration_succeeds_despite_stale_or_garbage_bearer(client, db_session: Session) -> None:
    # A client attaches its stored JWT to every request; a leftover invalid/stale token
    # must not block anonymous self-registration (it resolves to anonymous, not 401).
    stale = _make_user(db_session)
    token = _token(stale)
    stale.token_version += 1  # the token is now stale (logout/role-change would do this)
    db_session.flush()

    for header in (_bearer("garbage.not.a.jwt"), _bearer(token)):
        email = f"{uuid.uuid4().hex}@example.com"
        resp = client.post(USERS, json=_signup(email=email), headers=header)
        assert resp.status_code == 201


def test_public_registration_username_is_generated_when_omitted(client) -> None:
    a = client.post(USERS, json=_signup(email="a@example.com"))
    b = client.post(USERS, json=_signup(email="b@example.com"))
    assert a.status_code == b.status_code == 201
    # Distinct emails -> distinct generated handles.
    assert a.json()["username"] != b.json()["username"]


def test_public_registration_honors_supplied_username(client) -> None:
    resp = client.post(USERS, json=_signup(username="chosen_handle"))
    assert resp.status_code == 201
    assert resp.json()["username"] == "chosen_handle"


def test_public_registration_weak_password_400(client) -> None:
    resp = client.post(USERS, json=_signup(password="short"))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_registration_duplicate_email_409(client, db_session: Session) -> None:
    _make_user(db_session, email="taken@example.com")
    resp = client.post(USERS, json=_signup(email="taken@example.com"))
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"


def test_registration_duplicate_email_is_case_insensitive_409(client, db_session: Session) -> None:
    _make_user(db_session, email="mixed@example.com")
    resp = client.post(USERS, json=_signup(email="  Mixed@Example.COM "))
    assert resp.status_code == 409


def test_registration_duplicate_username_409(client, db_session: Session) -> None:
    existing = _make_user(db_session)
    resp = client.post(USERS, json=_signup(username=existing.username))
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"


# --- POST /users: elevated roles need ADMIN --------------------------------------------


def test_create_moderator_without_token_401(client) -> None:
    resp = client.post(USERS, json=_signup(role="MODERATOR"))
    assert resp.status_code == 401


def test_create_moderator_as_non_admin_403(client, db_session: Session) -> None:
    caller = _make_user(db_session, role=UserRole.MODERATOR)
    resp = client.post(USERS, json=_signup(role="MODERATOR"), headers=_bearer(_token(caller)))
    assert resp.status_code == 403


def test_admin_provisions_moderator_201(client, db_session: Session) -> None:
    admin = _make_user(db_session, role=UserRole.ADMIN)
    resp = client.post(
        USERS,
        json=_signup(email="mod@example.com", role="MODERATOR"),
        headers=_bearer(_token(admin)),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["role"] == "MODERATOR"
    assert data["name"] == "New" and data["surname"] == "Bie"
    assert data["username"]  # still generated


def test_admin_provisioning_still_requires_name(client, db_session: Session) -> None:
    # Name/surname are required for every POST /users, admin provisioning included (only the
    # Google path may omit them).
    admin = _make_user(db_session, role=UserRole.ADMIN)
    resp = client.post(
        USERS,
        json={"email": "mod@example.com", "password": "a-strong-password", "role": "MODERATOR"},
        headers=_bearer(_token(admin)),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_admin_can_create_admin(client, db_session: Session) -> None:
    admin = _make_user(db_session, role=UserRole.ADMIN)
    resp = client.post(
        USERS,
        json=_signup(email="admin2@example.com", role="ADMIN"),
        headers=_bearer(_token(admin)),
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "ADMIN"


# --- GET /users ------------------------------------------------------------------------


def test_list_users_admin_sees_all(client, db_session: Session) -> None:
    admin = _make_user(db_session, role=UserRole.ADMIN)
    _make_user(db_session)
    _make_user(db_session)

    resp = client.get(USERS, headers=_bearer(_token(admin)))

    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert len(data["items"]) == 3
    assert {"id", "email", "role", "username", "name", "surname", "is_active"} == set(
        data["items"][0]
    )


def test_list_users_non_admin_403(client, db_session: Session) -> None:
    caller = _make_user(db_session, role=UserRole.MODERATOR)
    resp = client.get(USERS, headers=_bearer(_token(caller)))
    assert resp.status_code == 403


def test_list_users_requires_auth_401(client) -> None:
    assert client.get(USERS).status_code == 401


# --- PATCH /users/{id}/role ------------------------------------------------------------


def test_admin_promotes_user_and_invalidates_their_token(client, db_session: Session) -> None:
    admin = _make_user(db_session, role=UserRole.ADMIN)
    target = _make_user(db_session, role=UserRole.USER)
    target_token = _token(target)  # valid before the role change

    resp = client.patch(
        f"{USERS}/{target.id}/role", json={"role": "MODERATOR"}, headers=_bearer(_token(admin))
    )
    assert resp.status_code == 200
    assert resp.json() == {"message": "Role updated."}

    db_session.refresh(target)
    assert target.role == UserRole.MODERATOR
    # The target's pre-change token is now stale (token_version bumped).
    assert client.get(ME, headers=_bearer(target_token)).status_code == 401


def test_role_change_is_logged_with_both_parties(client, db_session: Session, log_records) -> None:
    """Privilege escalation is the first thing an incident review looks for, so it is a
    WARNING naming who did it, to whom, and from which role."""
    admin = _make_user(db_session, role=UserRole.ADMIN)
    target = _make_user(db_session, role=UserRole.USER)

    client.patch(
        f"{USERS}/{target.id}/role", json={"role": "ADMIN"}, headers=_bearer(_token(admin))
    )

    (record,) = [r for r in log_records if getattr(r, "event", None) == "role_changed"]
    assert record.levelno == logging.WARNING
    assert (record.admin_id, record.target_user_id) == (admin.id, target.id)
    assert (record.previous_role, record.new_role) == ("USER", "ADMIN")


def test_patch_role_unknown_user_404(client, db_session: Session) -> None:
    admin = _make_user(db_session, role=UserRole.ADMIN)
    resp = client.patch(
        f"{USERS}/999999/role", json={"role": "MODERATOR"}, headers=_bearer(_token(admin))
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_patch_role_non_admin_403(client, db_session: Session) -> None:
    caller = _make_user(db_session, role=UserRole.MODERATOR)
    target = _make_user(db_session)
    resp = client.patch(
        f"{USERS}/{target.id}/role", json={"role": "ADMIN"}, headers=_bearer(_token(caller))
    )
    assert resp.status_code == 403
