"""Tests for the console's user and tag screens.

What they pin: a deactivated account is refused by every
sign-in path *and* by a token it already holds while its contributions survive, a moderator cannot
reach the user screens, the system cannot be left without an admin who can sign in, and a tag
created here is immediately usable in a suggestion.

Harness notes, same as `test_panel.py`: `TestClient` sends no `Origin`, which the panel's
same-origin check treats as a failure, so every unsafe request passes `_origin()`; and
`follow_redirects=False` throughout, because the 303 is usually the answer being tested.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.passwords import hash_password
from app.core.security import create_access_token
from app.db.models import (
    Cluster,
    SuggestionStatus,
    SuggestionType,
    Tag,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointSuggestion,
)
from app.db.seed import CLUSTER_NAME
from app.panel import LOGIN_PATH, PANEL_PREFIX, TAGS_PATH, USERS_PATH
from app.panel.csrf import CSRF_COOKIE
from app.panel.session import SESSION_COOKIE, mint_session_token

LOGIN_URL = "/api/v1/auth/login"
GOOGLE_URL = "/api/v1/auth/google"
ME_URL = "/api/v1/me"
USERS_API = "/api/v1/users"
SUGGEST_URL = "/api/v1/utilities/suggest"

PASSWORD = "panel-users-test-password"


def _make_user(db: Session, role: UserRole = UserRole.ADMIN, *, is_active: bool = True) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
        password_hash=hash_password(PASSWORD),
        is_active=is_active,
    )
    db.add(user)
    db.flush()
    return user


def _origin(client: TestClient) -> dict[str, str]:
    return {"Origin": str(client.base_url)}


def _csrf(client: TestClient) -> str:
    client.get(LOGIN_PATH)
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return token


def _sign_in(client: TestClient, user: User) -> str:
    """Put a panel session cookie in the jar and return a fresh CSRF token."""
    token = _csrf(client)
    client.cookies.set(SESSION_COOKIE, mint_session_token(user), path=PANEL_PREFIX)
    return token


def _post(client: TestClient, url: str, data: dict[str, str], csrf: str):
    return client.post(
        url, data={**data, "_csrf": csrf}, headers=_origin(client), follow_redirects=False
    )


def _bearer(user: User) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {create_access_token(user.id, user.role, user.token_version)}"
    }


# --------------------------------------------------------------------------------------
# Access: the user screens are ADMIN-only
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [USERS_PATH, f"{USERS_PATH}/1"])
def test_a_moderator_cannot_reach_the_user_screens(
    client: TestClient, db_session: Session, path: str
):
    moderator = _make_user(db_session, UserRole.MODERATOR)
    _sign_in(client, moderator)

    response = client.get(path, follow_redirects=False)
    assert response.status_code == 403


def test_a_moderator_is_not_offered_the_users_link(client: TestClient, db_session: Session):
    moderator = _make_user(db_session, UserRole.MODERATOR)
    _sign_in(client, moderator)

    page = client.get(f"{PANEL_PREFIX}/").text
    assert USERS_PATH not in page
    # The tag screen is MODERATOR, the same bar as `POST /tags` — that one they do get.
    assert TAGS_PATH in page


def test_an_admin_browses_and_filters_accounts(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    listed = _make_user(db_session, UserRole.USER)
    disabled = _make_user(db_session, UserRole.USER, is_active=False)
    db_session.commit()
    _sign_in(client, admin)

    page = client.get(USERS_PATH).text
    assert listed.username in page
    assert disabled.username in page, "a deactivated account must still be findable"

    only_live = client.get(USERS_PATH, params={"active": "ACTIVE"}).text
    assert disabled.username not in only_live

    by_email = client.get(USERS_PATH, params={"q": listed.email}).text
    assert listed.username in by_email
    assert disabled.username not in by_email


# --------------------------------------------------------------------------------------
# Deactivation
# --------------------------------------------------------------------------------------


def test_deactivation_kills_the_live_token_and_the_next_login(
    client: TestClient, db_session: Session
):
    """The token they hold and the login they retry both fail."""
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    db_session.commit()
    live_token = _bearer(target)
    assert client.get(ME_URL, headers=live_token).status_code == 200

    csrf = _sign_in(client, admin)
    response = _post(client, f"{USERS_PATH}/{target.id}/active", {"active": "false"}, csrf)
    assert response.status_code == 303
    db_session.expire_all()

    assert client.get(ME_URL, headers=live_token).status_code == 401
    login = client.post(LOGIN_URL, json={"email": target.email, "password": PASSWORD})
    assert login.status_code == 401
    # No enumeration: the same body a wrong password gets.
    assert login.json()["error"]["code"] == "UNAUTHENTICATED"


def test_deactivation_keeps_the_contributions(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    db_session.flush()
    suggestion = UtilityPointSuggestion(
        user_id=target.id,
        suggestion_type=SuggestionType.CREATE_POINT,
        status=SuggestionStatus.PENDING,
        suggested_data={"name": "Kept"},
    )
    db_session.add(suggestion)
    db_session.commit()

    csrf = _sign_in(client, admin)
    _post(client, f"{USERS_PATH}/{target.id}/active", {"active": "false"}, csrf)
    db_session.expire_all()

    assert db_session.get(UtilityPointSuggestion, suggestion.id) is not None
    assert db_session.get(User, target.id).is_active is False


def test_reactivation_restores_sign_in(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER, is_active=False)
    db_session.commit()
    credentials = {"email": target.email, "password": PASSWORD}
    assert client.post(LOGIN_URL, json=credentials).status_code == 401

    csrf = _sign_in(client, admin)
    assert (
        _post(client, f"{USERS_PATH}/{target.id}/active", {"active": "true"}, csrf).status_code
        == 303
    )
    db_session.expire_all()

    assert client.post(LOGIN_URL, json=credentials).status_code == 200


def test_a_deactivated_operator_loses_the_console(client: TestClient, db_session: Session):
    """The panel resolver checks the flag too — a signed-in moderator is bounced, not served."""
    moderator = _make_user(db_session, UserRole.MODERATOR)
    db_session.commit()
    _sign_in(client, moderator)
    assert client.get(f"{PANEL_PREFIX}/", follow_redirects=False).status_code == 200

    moderator.is_active = False
    db_session.commit()

    bounced = client.get(f"{PANEL_PREFIX}/", follow_redirects=False)
    assert bounced.status_code == 303
    assert bounced.headers["location"] == LOGIN_PATH


def test_google_sign_in_cannot_resurrect_a_deactivated_account(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """Deactivation is a `token_version` bump, which a Google sign-in would mint straight past."""
    from app.core.google import GoogleProfile

    target = _make_user(db_session, UserRole.USER, is_active=False)
    db_session.commit()
    monkeypatch.setattr(
        "app.routers.auth.verify_google_id_token",
        lambda _token: GoogleProfile(email=target.email, name=None, surname=None),
    )

    response = client.post(GOOGLE_URL, json={"id_token": "irrelevant"})
    assert response.status_code == 401


# --------------------------------------------------------------------------------------
# The lockout guards
# --------------------------------------------------------------------------------------


def test_an_admin_cannot_deactivate_themselves(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    _make_user(db_session, UserRole.ADMIN)  # a second admin, so only the self-guard can fire
    db_session.commit()
    csrf = _sign_in(client, admin)

    response = _post(client, f"{USERS_PATH}/{admin.id}/active", {"active": "false"}, csrf)
    assert response.status_code == 403
    db_session.expire_all()
    assert db_session.get(User, admin.id).is_active is True


def test_an_unknown_account_state_is_refused(client: TestClient, db_session: Session):
    """`active` is matched against the two form values, not tested for equality with `"true"`.

    The distinction matters because the wrong reading fails *destructively*: every value but
    `"true"` would mean deactivate, so a typo in a hand-made request switches an account off.
    """
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.MODERATOR)
    db_session.commit()
    csrf = _sign_in(client, admin)

    response = _post(client, f"{USERS_PATH}/{target.id}/active", {"active": "1"}, csrf)
    assert response.status_code == 400
    db_session.expire_all()
    assert db_session.get(User, target.id).is_active is True


def test_the_last_active_admin_cannot_step_down(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    _make_user(db_session, UserRole.ADMIN, is_active=False)  # cannot sign in: not a recovery path
    db_session.commit()
    csrf = _sign_in(client, admin)

    response = _post(
        client, f"{USERS_PATH}/{admin.id}/role", {"role": "USER", "confirm": "1"}, csrf
    )
    assert response.status_code == 409
    db_session.expire_all()
    assert db_session.get(User, admin.id).role is UserRole.ADMIN


def test_an_admin_may_step_down_while_another_one_remains(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    _make_user(db_session, UserRole.ADMIN)
    db_session.commit()
    csrf = _sign_in(client, admin)

    response = _post(
        client, f"{USERS_PATH}/{admin.id}/role", {"role": "USER", "confirm": "1"}, csrf
    )
    assert response.status_code == 303
    db_session.expire_all()
    assert db_session.get(User, admin.id).role is UserRole.USER


def test_the_api_role_endpoint_inherits_the_last_admin_guard(
    client: TestClient, db_session: Session
):
    """The guard lives in the service, so both surfaces get it — this is the JSON one."""
    admin = _make_user(db_session, UserRole.ADMIN)
    db_session.commit()

    response = client.patch(
        f"{USERS_API}/{admin.id}/role", json={"role": "MODERATOR"}, headers=_bearer(admin)
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CONFLICT"


# --------------------------------------------------------------------------------------
# The role-change confirm step
# --------------------------------------------------------------------------------------


def test_a_role_change_needs_a_second_post(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    db_session.commit()
    csrf = _sign_in(client, admin)

    first = _post(client, f"{USERS_PATH}/{target.id}/role", {"role": "MODERATOR"}, csrf)
    assert first.status_code == 200, "the first POST confirms rather than applying"
    assert "Confirm role change" in first.text
    db_session.expire_all()
    assert db_session.get(User, target.id).role is UserRole.USER

    second = _post(
        client, f"{USERS_PATH}/{target.id}/role", {"role": "MODERATOR", "confirm": "1"}, csrf
    )
    assert second.status_code == 303
    db_session.expire_all()
    assert db_session.get(User, target.id).role is UserRole.MODERATOR


def test_a_role_change_signs_the_target_out(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    db_session.commit()
    live_token = _bearer(target)
    csrf = _sign_in(client, admin)

    _post(client, f"{USERS_PATH}/{target.id}/role", {"role": "MODERATOR", "confirm": "1"}, csrf)
    assert client.get(ME_URL, headers=live_token).status_code == 401


def test_a_no_op_role_change_writes_nothing(client: TestClient, db_session: Session):
    """Bumping `token_version` would sign someone out to record a decision that changed nothing."""
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    db_session.commit()
    version = target.token_version
    csrf = _sign_in(client, admin)

    response = _post(client, f"{USERS_PATH}/{target.id}/role", {"role": "USER"}, csrf)
    assert response.status_code == 200
    assert "already this account&#39;s role" in response.text
    db_session.expire_all()
    assert db_session.get(User, target.id).token_version == version


def test_an_unknown_role_is_refused(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    db_session.commit()
    csrf = _sign_in(client, admin)

    response = _post(
        client, f"{USERS_PATH}/{target.id}/role", {"role": "SUPERUSER", "confirm": "1"}, csrf
    )
    assert response.status_code == 400


# --------------------------------------------------------------------------------------
# Tags
# --------------------------------------------------------------------------------------


def test_a_moderator_created_tag_is_usable_in_a_suggestion(client: TestClient, seeded_db: Session):
    """Created on the console screen, referenced through the public write path."""
    moderator = _make_user(seeded_db, UserRole.MODERATOR)
    contributor = _make_user(seeded_db, UserRole.USER)
    cluster = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    seeded_db.commit()
    csrf = _sign_in(client, moderator)

    created = _post(client, TAGS_PATH, {"name": "book_swap", "display_name": "Book swap"}, csrf)
    assert created.status_code == 303
    assert seeded_db.scalar(select(Tag).where(Tag.name == "book_swap")) is not None

    suggestion = client.post(
        SUGGEST_URL,
        headers=_bearer(contributor),
        json={
            "suggestion_type": "CREATE_POINT",
            "suggested_data": {
                "name": "Shelf by the canal",
                "cluster_id": cluster.id,
                "coordinates": [13.4, 52.5],
                "tags": [{"name": "book_swap"}],
            },
        },
    )
    assert suggestion.status_code == 202, suggestion.text


def test_a_duplicate_tag_name_is_an_inline_message(client: TestClient, seeded_db: Session):
    moderator = _make_user(seeded_db, UserRole.MODERATOR)
    existing = seeded_db.scalars(select(Tag)).first()
    seeded_db.commit()
    csrf = _sign_in(client, moderator)

    response = _post(client, TAGS_PATH, {"name": existing.name, "display_name": "Duplicate"}, csrf)
    assert response.status_code == 200
    assert "already exists" in response.text


def test_a_raced_tag_name_is_an_inline_message_too(
    client: TestClient, seeded_db: Session, monkeypatch: pytest.MonkeyPatch
):
    """The constraint's branch has to land where the pre-check's does: on the form, not a 500.

    Standing in for the concurrent moderator by disabling the pre-check — the insert then fails on
    `uq_tags_name` exactly as it would in the race. What this pins is the `rollback()`: without it
    the session is left in a failed transaction and the re-render's own query raises
    `PendingRollbackError`, turning the message into an error page.
    """
    monkeypatch.setattr("app.db.tags._name_taken", lambda session, name: False)
    moderator = _make_user(seeded_db, UserRole.MODERATOR)
    existing = seeded_db.scalars(select(Tag)).first()
    seeded_db.commit()
    csrf = _sign_in(client, moderator)

    response = _post(client, TAGS_PATH, {"name": existing.name, "display_name": "Duplicate"}, csrf)
    assert response.status_code == 200
    assert "already exists" in response.text
    assert seeded_db.scalar(select(Tag).where(Tag.display_name == "Duplicate")) is None


def test_a_malformed_tag_name_is_an_inline_message(client: TestClient, db_session: Session):
    """`CreateTagRequest`'s pattern is the one vocabulary — a capital letter is not a 500."""
    moderator = _make_user(db_session, UserRole.MODERATOR)
    db_session.commit()
    csrf = _sign_in(client, moderator)

    response = _post(client, TAGS_PATH, {"name": "Book Swap", "display_name": "Book swap"}, csrf)
    assert response.status_code == 200
    assert db_session.scalar(select(Tag).where(Tag.display_name == "Book swap")) is None


def test_the_tag_screen_needs_a_session(client: TestClient):
    response = client.get(TAGS_PATH, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == LOGIN_PATH


# --------------------------------------------------------------------------------------
# Escaping
# --------------------------------------------------------------------------------------


def test_account_text_is_escaped_on_both_screens(client: TestClient, db_session: Session):
    admin = _make_user(db_session, UserRole.ADMIN)
    target = _make_user(db_session, UserRole.USER)
    target.username = "<script>alert(1)</script>"
    db_session.commit()
    _sign_in(client, admin)

    for path in (USERS_PATH, f"{USERS_PATH}/{target.id}"):
        page = client.get(path).text
        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;" in page


def test_a_point_owned_by_a_deactivated_user_still_reads(client: TestClient, seeded_db: Session):
    """Deactivation is not erasure: the map does not change when an account is switched off."""
    point = seeded_db.scalars(select(UtilityPoint).where(UtilityPoint.is_active.is_(True))).first()
    admin = _make_user(seeded_db, UserRole.ADMIN)
    author = _make_user(seeded_db, UserRole.USER)
    point.created_by = author.id
    seeded_db.commit()

    csrf = _sign_in(client, admin)
    _post(client, f"{USERS_PATH}/{author.id}/active", {"active": "false"}, csrf)

    assert client.get(f"/api/v1/utilities/{point.id}").status_code == 200
