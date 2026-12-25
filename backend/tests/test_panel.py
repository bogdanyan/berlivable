"""Tests for the panel shell — session, CSRF and hardening.

What they pin: the two token worlds stay separate,
both expiry bounds bite, CSRF cannot be forgotten by a route, and the security headers are on every
panel response.

Two harness notes:

- `TestClient` sends no `Origin`/`Referer`, which the panel's same-origin check treats as a
  failure. Every unsafe request here therefore passes `_origin()` explicitly — the omission case is
  itself a test (`test_post_without_origin_is_refused`).
- `follow_redirects=False` throughout: the interesting answer is usually the 303 and its
  `Location`, not the page it lands on.
"""

import datetime
import re
import uuid
from pathlib import Path

import botocore.exceptions
import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import get_settings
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
    UtilityPointSource,
    UtilityPointSuggestion,
)
from app.db.seed import CLUSTER_NAME
from app.panel import LOGIN_PATH, PANEL_PREFIX, POINTS_PATH, SUGGESTIONS_PATH
from app.panel.csrf import CSRF_COOKIE
from app.panel.middleware import s3_image_origin
from app.panel.session import SESSION_COOKIE, mint_session_token

DASHBOARD = f"{PANEL_PREFIX}/"
LOGOUT = f"{PANEL_PREFIX}/logout"
QUEUE = SUGGESTIONS_PATH
SUGGEST_URL = "/api/v1/utilities/suggest"
ME_SUGGESTIONS_URL = "/api/v1/me/suggestions"
SEARCH_URL = "/api/v1/utilities/search"
STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "panel" / "static"
TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "app" / "panel" / "templates"

PASSWORD = "panel-test-password"


def _make_user(db: Session, role: UserRole = UserRole.MODERATOR) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    db.flush()
    return user


def _origin(client: TestClient) -> dict[str, str]:
    """The `Origin` header a browser would send for a same-origin form post."""
    return {"Origin": str(client.base_url)}


def _csrf(client: TestClient) -> str:
    """Prime a CSRF cookie by fetching the login page, and return the token it carries."""
    page = client.get(LOGIN_PATH)
    token = client.cookies.get(CSRF_COOKIE)
    assert token, "the login page must issue a CSRF cookie"
    assert token in page.text, "the token must also be rendered into the form"
    return token


def _login(client: TestClient, user: User, password: str = PASSWORD):
    token = _csrf(client)
    return client.post(
        LOGIN_PATH,
        data={"email": user.email, "password": password, "_csrf": token},
        headers=_origin(client),
        follow_redirects=False,
    )


def _set_session(client: TestClient, token: str) -> None:
    client.cookies.set(SESSION_COOKIE, token, path=PANEL_PREFIX)


# --------------------------------------------------------------------------------------
# Sign-in
# --------------------------------------------------------------------------------------


def test_moderator_signs_in_and_reaches_the_dashboard(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)

    response = _login(client, user)
    assert response.status_code == 303
    assert response.headers["location"] == DASHBOARD
    assert SESSION_COOKIE in response.cookies

    dashboard = client.get(DASHBOARD)
    assert dashboard.status_code == 200
    assert "Dashboard" in dashboard.text
    assert user.username in dashboard.text


def test_wrong_password_re_renders_the_form_without_a_session(
    client: TestClient, db_session: Session
):
    user = _make_user(db_session, UserRole.MODERATOR)

    response = _login(client, user, password="not-the-password")

    assert response.status_code == 401
    assert "Sign-in failed" in response.text
    assert SESSION_COOKIE not in response.cookies
    # The same message an unknown account gets — no enumeration.
    unknown = client.post(
        LOGIN_PATH,
        data={"email": "nobody@example.com", "password": PASSWORD, "_csrf": _csrf(client)},
        headers=_origin(client),
    )
    assert "Sign-in failed" in unknown.text


def test_plain_user_cannot_sign_in(client: TestClient, db_session: Session):
    """Correct credentials, insufficient role: refused with the same generic message."""
    user = _make_user(db_session, UserRole.USER)

    response = _login(client, user)

    assert response.status_code == 401
    assert "Sign-in failed" in response.text
    assert SESSION_COOKIE not in response.cookies


def test_unauthenticated_dashboard_redirects_to_login(client: TestClient):
    response = client.get(DASHBOARD, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == LOGIN_PATH


def test_htmx_request_gets_hx_redirect_instead_of_303(client: TestClient):
    """A 303 would be followed by `fetch` and swap the login page into a fragment."""
    response = client.get(DASHBOARD, headers={"HX-Request": "true"}, follow_redirects=False)
    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == LOGIN_PATH


def test_logout_bumps_token_version_and_clears_the_cookie(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    before = user.token_version
    _login(client, user)

    response = client.post(
        LOGOUT,
        data={"_csrf": client.cookies.get(CSRF_COOKIE)},
        headers=_origin(client),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == LOGIN_PATH
    db_session.refresh(user)
    assert user.token_version == before + 1
    # The old cookie is now stale even if someone kept a copy.
    assert client.get(DASHBOARD, follow_redirects=False).status_code == 303


def test_logout_wins_over_a_pending_session_roll(client: TestClient, db_session: Session):
    """Signing out of a half-spent session must not hand the cookie straight back.

    The resolver runs first and stashes a rolled `Set-Cookie`; the handler then deletes the cookie;
    the middleware runs last. Without a guard it would append the stash *after* the deletion and
    the browser would keep a `panel_session` — harmless only because `token_version` moved.
    """
    user = _make_user(db_session, UserRole.MODERATOR)
    _csrf(client)
    _set_session(
        client,
        create_access_token(
            user.id,
            user.role,
            user.token_version,
            scope="panel",
            expires_in=datetime.timedelta(minutes=5),  # below half the 30-minute window: rolls
        ),
    )

    response = client.post(
        LOGOUT,
        data={"_csrf": client.cookies.get(CSRF_COOKIE)},
        headers=_origin(client),
        follow_redirects=False,
    )

    assert response.status_code == 303
    session_cookies = [
        value
        for name, value in response.headers.multi_items()
        if name.lower() == "set-cookie" and value.startswith(f"{SESSION_COOKIE}=")
    ]
    assert len(session_cookies) == 1, f"logout must speak about the cookie once: {session_cookies}"
    deletion = session_cookies[0]
    assert deletion.startswith(f'{SESSION_COOKIE}=""') or deletion.startswith(f"{SESSION_COOKIE}=;")
    assert "01 Jan 1970" in deletion or "Max-Age=0" in deletion, f"not a deletion: {deletion}"


# --------------------------------------------------------------------------------------
# The two token worlds
# --------------------------------------------------------------------------------------


def test_api_ignores_a_panel_cookie(client: TestClient, db_session: Session):
    """A panel cookie is not an API credential — neither as a cookie nor replayed as a bearer."""
    user = _make_user(db_session, UserRole.MODERATOR)
    token = mint_session_token(user)

    client.cookies.set(SESSION_COOKIE, token, path="/")
    assert client.get("/api/v1/me").status_code == 401

    replayed = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert replayed.status_code == 401
    assert replayed.json()["error"]["code"] == "UNAUTHENTICATED"


def test_panel_rejects_an_api_token(client: TestClient, db_session: Session):
    """The scope claim is what stops a 90-day API token bypassing the idle timeout."""
    user = _make_user(db_session, UserRole.MODERATOR)
    _set_session(client, create_access_token(user.id, user.role, user.token_version))

    response = client.get(DASHBOARD, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == LOGIN_PATH


def test_stale_token_version_ends_the_session(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    _set_session(client, mint_session_token(user))
    user.token_version += 1
    db_session.flush()

    assert client.get(DASHBOARD, follow_redirects=False).status_code == 303


# --------------------------------------------------------------------------------------
# Expiry: idle, absolute, and the roll in between
# --------------------------------------------------------------------------------------


def test_idle_expiry_logs_you_out(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    # `exp` already past: the same token a browser would send after 31 idle minutes.
    _set_session(
        client,
        create_access_token(
            user.id,
            user.role,
            user.token_version,
            scope="panel",
            expires_in=datetime.timedelta(minutes=-1),
        ),
    )

    response = client.get(DASHBOARD, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == LOGIN_PATH


def test_absolute_expiry_logs_you_out_despite_activity(client: TestClient, db_session: Session):
    """A fresh `exp` (the operator has been clicking all day) but an `iat` past the 12h cap."""
    user = _make_user(db_session, UserRole.MODERATOR)
    _set_session(
        client,
        create_access_token(
            user.id,
            user.role,
            user.token_version,
            scope="panel",
            issued_at=datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=13),
            expires_in=datetime.timedelta(minutes=30),
        ),
    )

    response = client.get(DASHBOARD, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == LOGIN_PATH


def test_rolling_the_session_preserves_the_original_iat(client: TestClient, db_session: Session):
    """Activity past the refresh threshold re-mints — with a new `exp` but the same `iat`."""
    from app.core.security import decode_access_token

    user = _make_user(db_session, UserRole.MODERATOR)
    issued = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=2)
    _set_session(
        client,
        create_access_token(
            user.id,
            user.role,
            user.token_version,
            scope="panel",
            issued_at=issued,
            expires_in=datetime.timedelta(minutes=5),  # below half the 30-minute window
        ),
    )

    response = client.get(DASHBOARD)

    assert response.status_code == 200
    assert SESSION_COOKIE in response.cookies, "a half-spent session must be rolled forward"
    rolled = decode_access_token(response.cookies[SESSION_COOKIE], expected_scope="panel")
    assert rolled.iat == issued.replace(microsecond=0), "re-issuing must not extend the cap"
    assert rolled.exp > datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(minutes=20)


def test_a_fresh_session_is_not_re_minted_on_every_request(client: TestClient, db_session: Session):
    """Otherwise a busy screen would emit a `Set-Cookie` per click."""
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    response = client.get(DASHBOARD)

    assert response.status_code == 200
    assert SESSION_COOKIE not in response.cookies


# --------------------------------------------------------------------------------------
# CSRF
# --------------------------------------------------------------------------------------


def test_post_without_a_csrf_token_is_refused(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    response = client.post(LOGOUT, data={}, headers=_origin(client), follow_redirects=False)

    assert response.status_code == 403
    assert "could not be verified" in response.text


def test_post_with_a_wrong_csrf_token_is_refused(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    response = client.post(
        LOGOUT,
        data={"_csrf": "not-the-token"},
        headers=_origin(client),
        follow_redirects=False,
    )

    assert response.status_code == 403
    db_session.refresh(user)
    assert client.get(DASHBOARD).status_code == 200, "the session must survive a refused post"


def test_post_without_origin_is_refused(client: TestClient, db_session: Session):
    """Unverifiable origin is a failure, not a pass."""
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    response = client.post(LOGOUT, data={"_csrf": client.cookies.get(CSRF_COOKIE)})

    assert response.status_code == 403


def test_post_from_another_origin_is_refused(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    response = client.post(
        LOGOUT,
        data={"_csrf": client.cookies.get(CSRF_COOKIE)},
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403


def test_a_non_ascii_csrf_token_is_refused_not_a_crash(client: TestClient, db_session: Session):
    """`secrets.compare_digest` raises `TypeError` on non-ASCII `str` — a wrong token must 403."""
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    for submitted in ("ü" * 8, "tökén"):
        response = client.post(
            LOGOUT,
            data={"_csrf": submitted},
            headers=_origin(client),
            follow_redirects=False,
        )
        assert response.status_code == 403, "a junk token is a refusal, never a 500"
        assert "could not be verified" in response.text


def test_csrf_token_may_travel_as_a_header(client: TestClient, db_session: Session):
    """How HTMX sends it (`hx-headers` on <body>), so the cookie can stay HttpOnly."""
    user = _make_user(db_session, UserRole.MODERATOR)
    _login(client, user)

    response = client.post(
        LOGOUT,
        headers={"X-CSRF-Token": client.cookies.get(CSRF_COOKIE), **_origin(client)},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_every_unsafe_panel_route_carries_the_csrf_dependency():
    """The control is the router-level dependency; this is what keeps it true as screens land."""
    from app.core.deps import get_current_user
    from app.main import app
    from app.panel.csrf import SAFE_METHODS, csrf_protect

    checked = 0
    for methods, path, dependant in _walk_panel_routes(app):
        if methods <= SAFE_METHODS:
            continue
        calls = {dependency.call for dependency in dependant.dependencies}
        assert csrf_protect in calls, f"{sorted(methods)} {path} is missing CSRF protection"
        # And the panel never reaches for the API's bearer guard.
        assert get_current_user not in calls, f"{path} must not use the API's bearer resolver"
        checked += 1

    assert checked >= 2, "the walk found no unsafe panel routes — it is not testing anything"


def _walk_panel_routes(app):
    """Yield `(methods, path, dependant)` for every panel route.

    FastAPI keeps included routers as wrapper objects rather than flattening them into
    `app.routes`, and which shape you get has changed between versions — so handle both, and let
    the caller assert the walk actually found something.
    """
    for route in app.routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            prefix = getattr(route.include_context, "prefix", "")
            for sub in original.routes:
                if not hasattr(sub, "dependant"):
                    continue
                if (prefix + sub.path).startswith(PANEL_PREFIX):
                    yield set(sub.methods), prefix + sub.path, sub.dependant
        elif hasattr(route, "dependant") and route.path.startswith(PANEL_PREFIX):
            yield set(route.methods), route.path, route.dependant


# --------------------------------------------------------------------------------------
# Hardening
# --------------------------------------------------------------------------------------


def test_security_headers_on_panel_responses(client: TestClient):
    from app.core.config import get_settings

    response = client.get(LOGIN_PATH)

    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "form-action 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp
    assert "unsafe-eval" not in csp
    # Thumbnails are presigned URLs to the object store, so its origin must be allowed.
    assert s3_image_origin(get_settings()) in csp
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "same-origin"
    # Signing out must not leave the queue readable from the back/forward cache.
    assert response.headers["cache-control"] == "no-store"


def test_panel_responses_are_not_compressed(client: TestClient, seeded_db: Session):
    """BREACH: a panel page holds a rendered CSRF token *and* reflects the caller's `?q=`.

    `GZipMiddleware` exists for the search path; `ScopedGZipMiddleware` is what keeps it off
    this one. `samesite="strict"` is the control that makes it defence in depth rather than a live
    hole, which is exactly why the exclusion must not quietly lapse.
    """
    _login(client, _make_user(seeded_db, UserRole.MODERATOR))
    headers = {"Accept-Encoding": "gzip"}

    page = client.get(f"{PANEL_PREFIX}/points", params={"q": "a"}, headers=headers)
    assert page.status_code == 200
    assert "csrf" in page.text.lower(), "the page must still be the one carrying a token"
    assert len(page.content) > 500, "shorter than `minimum_size` would pass this test vacuously"
    assert "content-encoding" not in page.headers

    # The same client, the same header, on the route compression was added for.
    api = client.post(
        "/api/v1/utilities/search",
        json={"pagination": {"limit": 2000}},
        headers=headers,
    )
    assert api.status_code == 200
    assert api.headers["content-encoding"] == "gzip"


@pytest.mark.parametrize(
    ("endpoint", "region"),
    [
        (None, "eu-central-1"),  # production: no endpoint, regional host
        (None, "us-east-1"),  # AWS's special case — the bare `s3.amazonaws.com`
        ("http://localhost:9000", "us-east-1"),  # local MinIO
    ],
)
def test_csp_image_origin_matches_what_boto_actually_signs(endpoint: str | None, region: str):
    """`img-src` must name the host a presigned thumbnail URL really has.

    Path-style addressing keeps the bucket out of the host and `us-east-1` resolves to a
    non-regional one, so a hand-assembled origin is wrong in production and nowhere else — the
    branch every other test skips, because they all run against MinIO.
    """
    from urllib.parse import urlsplit

    from app.core import storage
    from app.core.config import get_settings

    settings = get_settings().model_copy(update={"s3_endpoint_url": endpoint, "s3_region": region})
    signed = storage._client_for(
        endpoint, region, settings.s3_access_key, settings.s3_secret_key
    ).generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.s3_bucket, "Key": "confirmed/images/user_1/x.jpg"},
    )
    parts = urlsplit(signed)

    assert s3_image_origin(settings) == f"{parts.scheme}://{parts.netloc}"
    assert settings.s3_bucket not in urlsplit(s3_image_origin(settings)).netloc


def test_security_headers_are_on_panel_error_pages_too(client: TestClient):
    response = client.get(f"{PANEL_PREFIX}/nope", follow_redirects=False)

    assert response.status_code == 404
    assert "text/html" in response.headers["content-type"]
    assert response.headers["x-frame-options"] == "DENY"


def test_an_unhandled_panel_error_renders_html_and_leaks_nothing():
    """The catch-all is the wrapper worth testing: it must keep the behaviour, not replace it.

    A throwaway app (as in `test_errors`) because no real panel route raises.
    """
    from fastapi import FastAPI

    from app.core.errors import register_error_handlers
    from app.panel.errors import register_panel_error_handlers

    app = FastAPI()
    register_error_handlers(app)
    register_panel_error_handlers(app)

    @app.get(f"{PANEL_PREFIX}/boom")
    def boom() -> None:
        raise RuntimeError("secret connection string: postgres://user:pw@host/db")

    response = TestClient(app, raise_server_exceptions=False).get(f"{PANEL_PREFIX}/boom")

    assert response.status_code == 500
    assert "text/html" in response.headers["content-type"]
    assert "Something went wrong" in response.text
    assert "postgres://" not in response.text
    assert "RuntimeError" not in response.text


def test_the_api_keeps_the_json_envelope(client: TestClient):
    """The wrapper must only re-render `/panel`; the contract is unchanged everywhere else."""
    response = client.get("/api/v1/utilities/999999")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    assert "content-security-policy" not in response.headers


def test_panel_cookies_are_hardened(client: TestClient, db_session: Session):
    user = _make_user(db_session, UserRole.MODERATOR)
    response = _login(client, user)

    session_cookie = next(
        value for key, value in response.headers.items() if key.lower() == "set-cookie"
    )
    assert "HttpOnly" in session_cookie
    assert "SameSite=strict" in session_cookie.replace("SameSite=Strict", "SameSite=strict")
    assert f"Path={PANEL_PREFIX}" in session_cookie
    # ENVIRONMENT=local in tests, so `Secure` is correctly absent; the flag is derived, not set.
    assert "Secure" not in session_cookie


def test_panel_is_absent_from_the_openapi_schema(client: TestClient):
    paths = client.get("/openapi.json").json()["paths"]
    assert not [path for path in paths if path.startswith(PANEL_PREFIX)]


def test_vendored_assets_are_served_and_disable_htmx_eval(client: TestClient):
    """HTMX is vendored, not CDN-loaded — the CSP forbids remote script."""
    htmx = client.get(f"{PANEL_PREFIX}/static/htmx.min.js")
    assert htmx.status_code == 200
    assert "htmx" in htmx.text[:200]

    bootstrap = (STATIC_DIR / "panel.js").read_text()
    assert "allowEval = false" in bootstrap

    page = client.get(LOGIN_PATH).text
    assert "<script src=" in page
    assert "//unpkg" not in page and "//cdn" not in page


@pytest.mark.parametrize("template", sorted(TEMPLATE_DIR.rglob("*.html")), ids=lambda p: p.name)
def test_templates_never_disable_autoescaping(template: Path):
    """The first XSS layer is autoescaping; this is what keeps it on in six months.

    This extends the rule to the queue's templates, where the escaped content is user-submitted.
    """
    source = template.read_text()
    assert not re.search(r"\|\s*safe\b", source)
    assert "autoescape false" not in source
    assert "Markup(" not in source


# --------------------------------------------------------------------------------------
# Moderation queue
# --------------------------------------------------------------------------------------


def _submit(
    client: TestClient, db: Session, submitter: User, *, reason: str | None = None, **data
) -> int:
    """Submit a CREATE suggestion over HTTP as `submitter` and return its id.

    Deliberately the real endpoint rather than a direct insert: the queue must show what the
    contribution path actually stores, including the payload's re-validated shape.

    `**data` lands inside `suggested_data`; `reason` is a **top-level** field and so is
    named explicitly — splicing it in with the rest would be a 400 under `extra="forbid"`.
    """
    cluster_id = db.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))
    payload = {
        "suggestion_type": "CREATE_POINT",
        "suggested_data": {
            "name": "Panel Fountain",
            "coordinates": [13.40, 52.52],
            "cluster_id": cluster_id,
            "description": "Submitted for the console tests.",
            "tags": [{"name": "drinking_water", "description": "Potable"}],
            **data,
        },
    }
    if reason is not None:
        payload["reason"] = reason
    token = create_access_token(submitter.id, submitter.role, submitter.token_version)
    bearer = {"Authorization": f"Bearer {token}"}
    assert client.post(SUGGEST_URL, json=payload, headers=bearer).status_code == 202
    return client.get(ME_SUGGESTIONS_URL, headers=bearer).json()["items"][0]["id"]


def _operator(client: TestClient, db: Session, role: UserRole = UserRole.MODERATOR) -> User:
    """A signed-in console operator (the returned client carries the session cookie)."""
    user = _make_user(db, role)
    assert _login(client, user).status_code == 303
    return user


def _decide(
    client: TestClient, suggestion_id: int, action: str, reason: str = "", status: str = "PENDING"
):
    return client.post(
        f"{QUEUE}/{suggestion_id}/resolve",
        data={"action": action, "reason": reason, "status": status, "_csrf": _csrf_of(client)},
        headers=_origin(client),
        follow_redirects=False,
    )


def _staged_object(bucket: str, owner: User) -> str:
    """A staged image key with a real object behind it — a fabricated one is refused at submit.

    MinIO is not rolled back with the DB, so the two tests using this delete what they leave
    (`_forget_object` covers the staged key and the promoted copy submit makes of it).
    """
    key = f"images/user_{owner.id}/{uuid.uuid4().hex}.jpg"
    storage._client().put_object(Bucket=bucket, Key=key, Body=b"bytes")
    return key


def _forget_object(bucket: str, key: str) -> None:
    for variant in (key, storage.confirmed_key(key)):
        storage._client().delete_object(Bucket=bucket, Key=variant)


def _csrf_of(client: TestClient) -> str:
    token = client.cookies.get(CSRF_COOKIE)
    assert token, "the session flow must have issued a CSRF cookie by now"
    return token


def test_queue_lists_pending_suggestions_and_filters_by_status(
    client: TestClient, seeded_db: Session
):
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter)
    _operator(client, seeded_db)

    queue = client.get(QUEUE)
    assert queue.status_code == 200
    assert f"{QUEUE}/{suggestion_id}" in queue.text
    assert "Panel Fountain" in queue.text
    assert submitter.username in queue.text

    # The same row must not show up under a status it does not have.
    resolved = client.get(QUEUE, params={"status": "APPROVED"})
    assert resolved.status_code == 200
    assert f"{QUEUE}/{suggestion_id}" not in resolved.text
    assert "Nothing to review here" in resolved.text


def test_queue_refuses_an_unknown_status_filter(client: TestClient, seeded_db: Session):
    """The filter reaches a query and a redirect, so it is validated against a fixed set."""
    _operator(client, seeded_db)
    response = client.get(QUEUE, params={"status": "DROP TABLE"})
    assert response.status_code == 400
    assert "<html" in response.text.lower()  # the HTML error page, not the JSON envelope


def test_queue_and_detail_require_an_operator_session(client: TestClient, seeded_db: Session):
    """A USER's session token is refused by the route guard, not merely by the sign-in form.

    403 rather than the login redirect: the session is perfectly valid, the role is not — signing
    in again would change nothing.
    """
    plain = _make_user(seeded_db, UserRole.USER)
    _set_session(client, mint_session_token(plain))

    for path in (QUEUE, f"{QUEUE}/1"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 403

    # And with no session at all, the same routes bounce to the login page.
    client.cookies.delete(SESSION_COOKIE, path=PANEL_PREFIX)
    anonymous = client.get(QUEUE, follow_redirects=False)
    assert anonymous.status_code == 303
    assert anonymous.headers["location"] == LOGIN_PATH


def test_detail_renders_the_payload_and_a_thumbnail(
    client: TestClient, seeded_db: Session, minio_bucket: str
):
    """The submitted payload is shown field by field, and images as `<img>` thumbnails.

    Needs MinIO: submitting an image key promotes it, and a key with no object behind it is
    refused at submit.
    """
    submitter = _make_user(seeded_db, UserRole.USER)
    image_key = _staged_object(minio_bucket, submitter)
    suggestion_id = _submit(
        client, seeded_db, submitter, image_s3_keys=[image_key], address="Somewhere in Berlin"
    )
    _operator(client, seeded_db)

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert page.status_code == 200
    assert "Panel Fountain" in page.text
    assert "Somewhere in Berlin" in page.text
    assert "drinking_water" in page.text
    # A presigned URL to the storage origin — the same origin the CSP's `img-src` allows.
    from app.core.config import get_settings

    assert f'src="{s3_image_origin(get_settings())}' in page.text
    assert "X-Amz-Signature" in page.text
    _forget_object(minio_bucket, image_key)


def test_detail_renders_the_submitters_reason(client: TestClient, seeded_db: Session):
    """The reason is the submitter's own words and has to reach the person deciding.

    It is rendered above the payload, and headed so it cannot be read as the moderator's
    `resolution_reason` — the two are written by different people about different things.
    """
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter, reason="The tap has been dry all summer.")
    _operator(client, seeded_db)

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert page.status_code == 200
    # The heading is literal template text (autoescaping applies to *variables*); the reason
    # itself is the escaped part, and it is what has to be on the page.
    assert "Submitter's reason" in page.text
    assert "The tap has been dry all summer." in page.text

    # A submission without one shows no such block at all, rather than an empty heading.
    plain_id = _submit(client, seeded_db, submitter)
    assert "Submitter's reason" not in client.get(f"{QUEUE}/{plain_id}").text


def _submit_against(
    client: TestClient,
    submitter: User,
    point_id: int,
    *,
    suggestion_type: str,
    reason: str | None = None,
    **data,
) -> int:
    """Submit an EDIT/DELETE against a live point over HTTP, as `submitter`, and return its id.

    The counterpart to `_submit` above, which only ever builds a CREATE.
    """
    payload: dict[str, object] = {
        "suggestion_type": suggestion_type,
        "target_point_id": point_id,
    }
    if data:
        payload["suggested_data"] = data
    if reason is not None:
        payload["reason"] = reason
    token = create_access_token(submitter.id, submitter.role, submitter.token_version)
    bearer = {"Authorization": f"Bearer {token}"}
    response = client.post(SUGGEST_URL, json=payload, headers=bearer)
    assert response.status_code == 202, response.text
    return client.get(ME_SUGGESTIONS_URL, headers=bearer).json()["items"][0]["id"]


def _proposed_changes(html: str) -> str:
    """Just the diff table. The raw payload card underneath repeats every submitted field, so an
    unscoped `not in page.text` can never show that the table *omitted* one."""
    start = html.index("Proposed changes")
    return html[start : html.index("Submitted payload", start)]


def test_an_edit_shows_its_target_and_only_what_it_changes(client: TestClient, seeded_db: Session):
    """5.14. An EDIT's payload is a delta, so proposed values alone are unreviewable.

    Two halves, and the second is what keeps the first readable: the target point is named and
    linked, and the table carries a row **only** for a field that actually differs — an edit
    usually touches one thing, and twelve rows with one interesting line hides it.
    """
    _operator(client, seeded_db)
    point_id = _create_from_console(
        client,
        seeded_db,
        name="Tempelhof Tap",
        address="Columbiadamm 10",
        description="An old description.",
        fees_desc="Free",
    )
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit_against(
        client,
        submitter,
        point_id,
        suggestion_type="EDIT_POINT",
        description="A new description.",
        fees_desc="Free",  # supplied, unchanged — must not become a row
    )

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert page.status_code == 200
    assert "Target point" in page.text
    assert "Tempelhof Tap" in page.text
    assert f'href="{POINTS_PATH}/{point_id}"' in page.text
    assert "An old description." in page.text  # the current value, which only the diff carries
    assert "A new description." in page.text

    # Scoped to the table: the raw payload card below it still lists **everything** submitted,
    # `fees_desc` included, and it should — the diff decides what is worth reading, not what
    # the page is allowed to say.
    table = _proposed_changes(page.text)
    assert "description" in table
    assert "fees_desc" not in table


def test_an_edit_says_a_collection_replaces_rather_than_adds(
    client: TestClient, seeded_db: Session
):
    """Approval *replaces* a supplied collection, so the page has to say so.

    "toilet" beside "drinking_water" reads as an addition and is a deletion — the one way this
    table could mislead the person acting on it.
    """
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Swap Tap", tags=("drinking_water",))
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit_against(
        client,
        submitter,
        point_id,
        suggestion_type="EDIT_POINT",
        tags=[{"name": "toilet"}],
    )

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert page.status_code == 200
    assert "replaces the set" in page.text
    # Both sides are on the page: the tag that goes as well as the one that arrives. Only the
    # diff carries the outgoing one — the submitted payload names `toilet` alone.
    assert "drinking_water" in page.text
    assert "toilet" in page.text


def test_a_season_change_reads_as_months_not_numbers(client: TestClient, seeded_db: Session):
    """The diff row. `[]` is the clear, so it has to render as "year-round" and not a blank."""
    _operator(client, seeded_db)
    point_id = _create_from_console(
        client, seeded_db, name="Winter Tap", season_start_month="11", season_end_month="3"
    )
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit_against(
        client, submitter, point_id, suggestion_type="EDIT_POINT", season=[]
    )

    page = client.get(f"{QUEUE}/{suggestion_id}").text
    assert "November – March" in page
    assert "year-round" in page


def test_the_payload_reads_in_the_contracts_order_not_jsonbs(
    client: TestClient, seeded_db: Session
):
    """⚠️ `suggested_data` is `jsonb`, so Postgres re-sorts its keys by length then bytes —
    an order nothing in the system chose, and one that splits fields that belong
    together. The card renders in `SuggestedData`'s own order, which is
    how `season` ends up beside the `operating_hours` it qualifies."""
    _operator(client, seeded_db)
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(
        client,
        seeded_db,
        submitter,
        name="Winter Room",
        address="Somewhere in Berlin",
        season=[11, 3],
        operating_hours=[{"day_of_week": 1, "open_time": "09:00", "close_time": "17:00"}],
    )

    page = client.get(f"{QUEUE}/{suggestion_id}").text
    order = [
        page.index(f"<dt>{field}</dt>")
        for field in ("name", "description", "address", "coordinates", "tags", "season")
    ]
    assert order == sorted(order), "the payload must read in SuggestedData's field order"
    # The point of the exercise: the season sits immediately before the hours it qualifies.
    assert page.index("<dt>season</dt>") < page.index("<dt>operating_hours</dt>")
    assert "<dt>tags</dt>" in page  # nothing was dropped on the way through


def test_the_target_card_states_the_season_either_way(client: TestClient, seeded_db: Session):
    """The reviewer's card says what the place *is*, and "year-round" is an answer, not a blank —
    a missing line would read as "no season considered" rather than "no season"."""
    _operator(client, seeded_db)
    submitter = _make_user(seeded_db, UserRole.USER)

    seasonal = _create_from_console(
        client, seeded_db, name="Summer Tap", season_start_month="5", season_end_month="10"
    )
    removal = _submit_against(
        client, submitter, seasonal, suggestion_type="DELETE_POINT", reason="Gone."
    )
    # A DELETE carries no payload at all, so the card is the only thing that can say this.
    assert "May – October" in client.get(f"{QUEUE}/{removal}").text

    year_round = _create_from_console(client, seeded_db, name="All Year Tap")
    other = _submit_against(
        client, submitter, year_round, suggestion_type="DELETE_POINT", reason="Gone too."
    )
    assert "year-round" in client.get(f"{QUEUE}/{other}").text


def test_a_delete_names_the_point_it_would_remove(client: TestClient, seeded_db: Session):
    """A `DELETE_POINT` carries no payload by contract, so without the target card the page said
    a point should go and never which one — and it must keep saying it after approval, when the
    point is soft-deleted and every API read has stopped returning it."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Doomed Tap")
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit_against(
        client,
        submitter,
        point_id,
        suggestion_type="DELETE_POINT",
        reason="Fenced off since spring.",
    )

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert page.status_code == 200
    assert "Doomed Tap" in page.text
    assert "Fenced off since spring." in page.text
    # No delta to draw: the table belongs to EDIT alone.
    assert "Proposed changes" not in page.text

    assert _decide(client, suggestion_id, "APPROVE").status_code == 303
    resolved = client.get(f"{QUEUE}/{suggestion_id}", params={"status": "APPROVED"})
    assert resolved.status_code == 200
    assert "Doomed Tap" in resolved.text
    assert "deleted" in resolved.text


def test_a_create_has_no_target_card(client: TestClient, seeded_db: Session):
    """There is nothing to compare a new place against, and an empty card would read as a gap."""
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter)
    _operator(client, seeded_db)

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert page.status_code == 200
    assert "Target point" not in page.text
    assert "Proposed changes" not in page.text
    assert "Panel Fountain" in page.text  # the payload card still carries everything


def test_a_suggestion_whose_target_is_gone_still_opens(client: TestClient, seeded_db: Session):
    """A row a moderator cannot open is a row nobody can reject.

    Inserted through the ORM, like `test_me_suggestions_point_name_is_null_when_the_target_is_gone`:
    `target_point_id` is a real FK, so the nullable column is the constructible stand-in for a
    target that cannot be resolved.
    """
    submitter = _make_user(seeded_db, UserRole.USER)
    row = UtilityPointSuggestion(
        user_id=submitter.id,
        suggestion_type=SuggestionType.EDIT_POINT,
        target_point_id=None,
        suggested_data={"name": "Proposed, Not Live"},
    )
    seeded_db.add(row)
    seeded_db.flush()
    _operator(client, seeded_db)

    page = client.get(f"{QUEUE}/{row.id}")
    assert page.status_code == 200
    assert "no target point" in page.text
    # Still decidable — which is the whole point of rendering rather than 500ing.
    assert _decide(client, row.id, "REJECT", reason="Target is gone.").status_code == 303


def test_a_point_name_is_escaped_in_the_target_card(client: TestClient, seeded_db: Session):
    """The target card renders a *point* name, which is contributor text like any other."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="<script>alert(1)</script>")
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit_against(
        client, submitter, point_id, suggestion_type="DELETE_POINT", reason="Gone."
    )

    page = client.get(f"{QUEUE}/{suggestion_id}")
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_approving_from_the_browser_puts_the_point_on_the_map(
    client: TestClient, seeded_db: Session
):
    """A moderator approves from the console and the point is live."""
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter)
    _operator(client, seeded_db)

    before = {f["properties"]["name"] for f in client.post(SEARCH_URL, json={}).json()["features"]}
    assert "Panel Fountain" not in before

    response = _decide(client, suggestion_id, "APPROVE")
    assert response.status_code == 303
    assert response.headers["location"] == f"{QUEUE}?status=PENDING"

    after = {f["properties"]["name"] for f in client.post(SEARCH_URL, json={}).json()["features"]}
    assert "Panel Fountain" in after

    seeded_db.expire_all()
    assert seeded_db.get(UtilityPointSuggestion, suggestion_id).status is SuggestionStatus.APPROVED


def test_a_second_decision_is_a_conflict_page(client: TestClient, seeded_db: Session):
    """The shared service's 409 reaches the operator as HTML, not as the JSON envelope."""
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter)
    _operator(client, seeded_db)

    assert _decide(client, suggestion_id, "APPROVE").status_code == 303
    again = _decide(client, suggestion_id, "APPROVE")
    assert again.status_code == 409
    assert "already been resolved" in again.text


def test_rejecting_without_a_reason_is_refused_and_changes_nothing(
    client: TestClient, seeded_db: Session
):
    """The console's own rule: the submitter only ever sees this text, so it cannot be blank."""
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter)
    _operator(client, seeded_db)

    response = _decide(client, suggestion_id, "REJECT", reason="   ")
    assert response.status_code == 400
    assert "Tell the submitter why" in response.text

    seeded_db.expire_all()
    assert seeded_db.get(UtilityPointSuggestion, suggestion_id).status is SuggestionStatus.PENDING


def test_a_refusal_is_readable_even_when_the_row_was_resolved_meanwhile(
    client: TestClient, seeded_db: Session
):
    """The blank-reason check runs before the service sees the row, so a raced decision re-renders
    a page with no decision form — the message must survive outside it, or the operator gets a
    bare 400 that looks exactly like the detail view."""
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter)
    _operator(client, seeded_db)

    assert _decide(client, suggestion_id, "APPROVE").status_code == 303

    response = _decide(client, suggestion_id, "REJECT", reason="")
    assert response.status_code == 400
    assert "Tell the submitter why" in response.text


def test_an_out_of_range_page_is_refused_not_a_server_error(client: TestClient, seeded_db: Session):
    """`page` multiplies into the SQL OFFSET, so it is bounded rather than handed to Postgres."""
    _operator(client, seeded_db)

    assert client.get(f"{QUEUE}?page=100000000000000000000").status_code == 400
    assert client.get(f"{QUEUE}?page=2").status_code == 200


def test_rejecting_stores_the_reason_and_reclaims_the_objects(
    client: TestClient, seeded_db: Session, minio_bucket: str
):
    """A rejection from the console reclaims what the submission promoted at submit time."""
    submitter = _make_user(seeded_db, UserRole.USER)
    staged_key = _staged_object(minio_bucket, submitter)
    suggestion_id = _submit(client, seeded_db, submitter, image_s3_keys=[staged_key])
    _operator(client, seeded_db)

    promoted = storage.confirmed_key(staged_key)
    storage._client().head_object(Bucket=minio_bucket, Key=promoted)  # promoted at submit

    assert _decide(client, suggestion_id, "REJECT", reason="Duplicate of #12.").status_code == 303

    seeded_db.expire_all()
    row = seeded_db.get(UtilityPointSuggestion, suggestion_id)
    assert row.status is SuggestionStatus.REJECTED
    assert row.resolution_reason == "Duplicate of #12."
    with pytest.raises(botocore.exceptions.ClientError):
        storage._client().head_object(Bucket=minio_bucket, Key=promoted)
    storage._client().delete_object(Bucket=minio_bucket, Key=staged_key)


def test_user_submitted_text_is_escaped_on_both_screens(client: TestClient, seeded_db: Session):
    """The queue is where user content first reaches a page — autoescaping, asserted."""
    payload = "<script>alert(1)</script>"
    submitter = _make_user(seeded_db, UserRole.USER)
    suggestion_id = _submit(client, seeded_db, submitter, name=payload, description=payload)
    _operator(client, seeded_db)

    for page in (client.get(QUEUE), client.get(f"{QUEUE}/{suggestion_id}")):
        assert page.status_code == 200
        assert payload not in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text


# --------------------------------------------------------------------------------------
# Point browser, authoring and restore
# --------------------------------------------------------------------------------------


def _tag_names(db: Session) -> list[str]:
    return [tag.name for tag in db.scalars(select(Tag).order_by(Tag.display_name)).all()]


def _point_form(
    client: TestClient,
    db: Session,
    *,
    name: str = "Console Fountain",
    lon: str = "13.41",
    lat: str = "52.53",
    tags: tuple[str, ...] = (),
    keep_image: tuple[str, ...] = (),
    new_image: tuple[str, ...] = (),
    **overrides: str,
) -> dict[str, object]:
    """The authoring form exactly as the browser would send it.

    `tag_name`/`tag_note` are sent for every tag in the vocabulary — that positional pairing is the
    template's contract with the handler, so the tests have to honour it too.
    """
    names = _tag_names(db)
    return {
        "name": name,
        "description": overrides.get("description", ""),
        "address": overrides.get("address", ""),
        "lon": lon,
        "lat": lat,
        "cluster_id": str(db.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))),
        "fees_desc": overrides.get("fees_desc", ""),
        "tag_name": names,
        "tag_note": ["" for _ in names],
        "tags": list(tags),
        # Both blank is the "Year-round" option the two selects default to.
        "season_start_month": overrides.get("season_start_month", ""),
        "season_end_month": overrides.get("season_end_month", ""),
        "keep_image": list(keep_image),
        "new_image": list(new_image),
        "_csrf": _csrf_of(client),
    }


def _create_from_console(client: TestClient, db: Session, **kwargs) -> int:
    """Author a point through the console and return the id the redirect points at."""
    response = client.post(
        POINTS_PATH,
        data=_point_form(client, db, **kwargs),
        headers=_origin(client),
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return int(response.headers["location"].rsplit("/", 1)[1])


def _post(client: TestClient, url: str, data: dict[str, object] | None = None):
    body = {"_csrf": _csrf_of(client), **(data or {})}
    return client.post(url, data=body, headers=_origin(client), follow_redirects=False)


def _search_ids(client: TestClient) -> set[int]:
    """What the map would show — the check that a restore is real and a delete took."""
    return {feature["id"] for feature in client.post(SEARCH_URL, json={}).json()["features"]}


def test_the_browser_lists_deleted_points_and_filters_on_state(
    client: TestClient, seeded_db: Session
):
    """The reason the screen exists: a soft-deleted point is invisible to every API read."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Doomed Bench")
    assert _post(client, f"{POINTS_PATH}/{point_id}/delete").status_code == 303
    assert point_id not in _search_ids(client)

    everything = client.get(POINTS_PATH)
    assert everything.status_code == 200
    assert "Doomed Bench" in everything.text

    deleted_only = client.get(POINTS_PATH, params={"active": "INACTIVE"})
    assert "Doomed Bench" in deleted_only.text

    live_only = client.get(POINTS_PATH, params={"active": "ACTIVE"})
    assert "Doomed Bench" not in live_only.text


def test_the_browser_filters_by_id_name_cluster_and_tag(client: TestClient, seeded_db: Session):
    _operator(client, seeded_db)
    point_id = _create_from_console(
        client, seeded_db, name="Findable Fountain", tags=("drinking_water",)
    )
    cluster_id = seeded_db.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))

    assert "Findable Fountain" in client.get(POINTS_PATH, params={"point_id": point_id}).text
    assert "Findable Fountain" in client.get(POINTS_PATH, params={"q": "ndable Foun"}).text
    assert "Findable Fountain" in client.get(POINTS_PATH, params={"cluster_id": cluster_id}).text
    assert "Findable Fountain" in client.get(POINTS_PATH, params={"tag": "drinking_water"}).text

    # A filter that excludes it must actually exclude it, or the assertions above prove nothing.
    assert "Findable Fountain" not in client.get(POINTS_PATH, params={"q": "no such point"}).text
    assert (
        "Findable Fountain" not in client.get(POINTS_PATH, params={"point_id": point_id + 1}).text
    )
    assert "Findable Fountain" not in client.get(POINTS_PATH, params={"tag": "toilet"}).text


def test_a_wildcard_in_the_name_filter_is_a_character(client: TestClient, seeded_db: Session):
    """`%` and `_` are quoted before the ILIKE, so operator text stays literal text."""
    _operator(client, seeded_db)
    _create_from_console(client, seeded_db, name="Fifty% Bench")
    _create_from_console(client, seeded_db, name="Plain Bench")

    matched = client.get(POINTS_PATH, params={"q": "y%"})
    assert "Fifty% Bench" in matched.text
    assert "Plain Bench" not in matched.text


def test_a_non_numeric_id_filter_is_an_empty_result_not_an_error(
    client: TestClient, seeded_db: Session
):
    _operator(client, seeded_db)
    name = "Unmatchable Bench"
    _create_from_console(client, seeded_db, name=name)
    response = client.get(POINTS_PATH, params={"point_id": "abc"})
    assert response.status_code == 200
    assert "No point has that ID" in response.text
    # And the table below the message is empty — "0 points matching" above a page of unrelated
    # rows would be worse than the error this avoids.
    assert name not in response.text
    assert "No points match this filter" in response.text


def test_the_filter_bar_submits_its_empty_fields(client: TestClient, seeded_db: Session):
    """What a browser actually sends: a GET form submits every field, unset ones as `name=`.

    An `int | None` query parameter would answer `cluster_id=` with a 400 error page, so filtering
    on state alone — the screen's most ordinary action — would fail. Sent here exactly as the form
    does, blanks and all.
    """
    _operator(client, seeded_db)
    _create_from_console(client, seeded_db, name="Filterable Bench")

    response = client.get(
        POINTS_PATH,
        params={"q": "", "point_id": "", "cluster_id": "", "tag": "", "active": "INACTIVE"},
    )
    assert response.status_code == 200
    assert "Filterable Bench" not in response.text  # it is active, so INACTIVE excludes it


def test_an_unknown_state_filter_is_refused(client: TestClient, seeded_db: Session):
    _operator(client, seeded_db)
    response = client.get(POINTS_PATH, params={"active": "MAYBE"})
    assert response.status_code == 400
    assert "<html" in response.text.lower()


def test_creating_a_point_from_the_console_puts_it_on_the_map(
    client: TestClient, seeded_db: Session
):
    """A staff submission auto-merges, so authoring here is immediate — no queue round trip."""
    _operator(client, seeded_db)
    point_id = _create_from_console(
        client, seeded_db, name="Console Kiosk", address="Alexanderplatz 1", tags=("wifi",)
    )

    assert point_id in _search_ids(client)
    detail = client.get(f"/api/v1/utilities/{point_id}").json()
    assert detail["name"] == "Console Kiosk"
    assert detail["address"] == "Alexanderplatz 1"
    assert [tag["name"] for tag in detail["tags"]] == ["wifi"]


def test_a_full_week_with_a_split_day_fits_in_one_save(client: TestClient, seeded_db: Session):
    """Eight rules in one submission: every weekday, and Monday twice.

    Two properties at once. The form offers a **week** of blank rows, so a whole schedule does not
    need three saves; and several windows on one day really are legal all the way down —
    `(utility_point_id, day_of_week)` is a plain index, only exact-duplicate rules are refused, and
    the detail endpoint returns a list sorted by `(day_of_week, open_time)`.
    """
    _operator(client, seeded_db)
    form = _point_form(client, seeded_db, name="Café Bench")
    days = [str(day) for day in range(7)]
    form.update(
        {
            "hour_day": [*days, "1"],  # Monday twice: morning, then after the lunch break
            "hour_mode": ["window"] * 8,
            "hour_open": ["08:00"] * 7 + ["14:00"],
            "hour_close": ["12:00"] * 7 + ["18:00"],
        }
    )
    response = client.post(POINTS_PATH, data=form, headers=_origin(client), follow_redirects=False)
    assert response.status_code == 303, response.text
    point_id = int(response.headers["location"].rsplit("/", 1)[1])

    schedule = client.get(f"/api/v1/utilities/{point_id}").json()["schedule"]
    assert len(schedule) == 8
    assert [entry["day_of_week"] for entry in schedule] == [0, 1, 1, 2, 3, 4, 5, 6]
    monday = [entry for entry in schedule if entry["day_of_week"] == 1]
    assert [entry["open_time"] for entry in monday] == ["08:00", "14:00"]

    # Re-opening the form must render every stored rule, plus a fresh week to keep editing.
    page = client.get(f"{POINTS_PATH}/{point_id}")
    assert page.text.count('name="hour_day"') == 15


def test_editing_sends_only_what_changed(client: TestClient, seeded_db: Session):
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Before")

    edited = _point_form(client, seeded_db, name="After")
    assert _post(client, f"{POINTS_PATH}/{point_id}", edited).status_code == 303

    seeded_db.expire_all()
    point = seeded_db.get(UtilityPoint, point_id)
    assert point.name == "After"

    # The stored suggestion is the delta, not the form: everything else was left untouched.
    suggestion = seeded_db.scalars(
        select(UtilityPointSuggestion)
        .where(UtilityPointSuggestion.target_point_id == point_id)
        .order_by(UtilityPointSuggestion.id.desc())
    ).first()
    assert suggestion.suggested_data == {"name": "After"}


def test_saving_an_unchanged_form_writes_nothing(client: TestClient, seeded_db: Session):
    """A no-op save must not advance `updated_at` — that timestamp is the map's freshness signal."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Unchanged")
    seeded_db.expire_all()
    before = seeded_db.get(UtilityPoint, point_id).updated_at

    response = _post(
        client, f"{POINTS_PATH}/{point_id}", _point_form(client, seeded_db, name="Unchanged")
    )
    assert response.status_code == 400
    assert "Nothing to save" in response.text

    seeded_db.expire_all()
    assert seeded_db.get(UtilityPoint, point_id).updated_at == before


def test_the_season_round_trips_through_the_form(client: TestClient, seeded_db: Session):
    """Author a season, see it selected on the way back, then take it off again."""
    _operator(client, seeded_db)
    point_id = _create_from_console(
        client, seeded_db, name="Seasonal Tap", season_start_month="5", season_end_month="10"
    )

    seeded_db.expire_all()
    point = seeded_db.get(UtilityPoint, point_id)
    assert (point.season_start_month, point.season_end_month) == (5, 10)
    # The edit page comes back with the operator's months chosen, not the blank default.
    page = client.get(f"{POINTS_PATH}/{point_id}").text
    assert "selected>May</option>" in page
    assert "selected>October</option>" in page
    assert "selected>June</option>" not in page

    # Both selects back to "Year-round" is the clear, and it reaches the point as `season: []`.
    cleared = _point_form(client, seeded_db, name="Seasonal Tap")
    assert _post(client, f"{POINTS_PATH}/{point_id}", cleared).status_code == 303

    suggestion = seeded_db.scalars(
        select(UtilityPointSuggestion)
        .where(UtilityPointSuggestion.target_point_id == point_id)
        .order_by(UtilityPointSuggestion.id.desc())
    ).first()
    assert suggestion.suggested_data == {"season": []}

    seeded_db.expire_all()
    point = seeded_db.get(UtilityPoint, point_id)
    assert (point.season_start_month, point.season_end_month) == (None, None)


def test_half_a_season_is_refused_without_losing_the_form(client: TestClient, seeded_db: Session):
    _operator(client, seeded_db)
    form = _point_form(client, seeded_db, name="Half Season Tap", season_start_month="5")
    response = client.post(POINTS_PATH, data=form, headers=_origin(client), follow_redirects=False)

    assert response.status_code == 400
    assert "A season needs both a first and a last month." in response.text
    assert "Half Season Tap" in response.text  # re-rendered, not thrown away


def test_a_bad_coordinate_keeps_the_operators_typing(client: TestClient, seeded_db: Session):
    _operator(client, seeded_db)
    form = _point_form(client, seeded_db, name="Typo Bench", lon="thirteen")
    response = client.post(POINTS_PATH, data=form, headers=_origin(client), follow_redirects=False)

    assert response.status_code == 400
    assert "Longitude must be a number" in response.text
    assert "Typo Bench" in response.text  # re-rendered, not thrown away


def test_delete_then_restore_from_the_browser(client: TestClient, seeded_db: Session):
    """End to end: a moderator finds a deleted point and puts it back."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Restorable Tap")

    assert _post(client, f"{POINTS_PATH}/{point_id}/delete").status_code == 303
    seeded_db.expire_all()
    seeded_db.get(UtilityPoint, point_id).updated_at = datetime.datetime(2020, 1, 1)
    seeded_db.flush()
    assert point_id not in _search_ids(client)

    page = client.get(f"{POINTS_PATH}/{point_id}")
    assert page.status_code == 200
    assert "Restore point" in page.text  # a deleted point offers restore, not save

    assert _post(client, f"{POINTS_PATH}/{point_id}/restore").status_code == 303
    seeded_db.expire_all()
    point = seeded_db.get(UtilityPoint, point_id)
    assert point.is_active is True
    assert point.updated_at > datetime.datetime(2020, 1, 1)
    assert point_id in _search_ids(client)


def test_restoring_a_live_point_does_not_bump_updated_at(client: TestClient, seeded_db: Session):
    """A resubmitted restore (back button, double-click, two operators) is not an information
    change. `is_active` is the one target filter the submit path widens to inactive points, so a
    second restore reaches the merge — and must leave the freshness timestamp alone."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="Twice Restored Tap")
    assert _post(client, f"{POINTS_PATH}/{point_id}/delete").status_code == 303
    assert _post(client, f"{POINTS_PATH}/{point_id}/restore").status_code == 303

    seeded_db.expire_all()
    restored_at = seeded_db.get(UtilityPoint, point_id).updated_at

    assert _post(client, f"{POINTS_PATH}/{point_id}/restore").status_code == 303
    seeded_db.expire_all()
    point = seeded_db.get(UtilityPoint, point_id)
    assert point.is_active is True
    assert point.updated_at == restored_at


def test_point_screens_require_an_operator_session(client: TestClient, seeded_db: Session):
    for url in (POINTS_PATH, f"{POINTS_PATH}/new", f"{POINTS_PATH}/1"):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == LOGIN_PATH


def test_the_point_screen_names_where_the_data_came_from(client: TestClient, seeded_db: Session):
    """The console credits a point's feed from the same module the card reads, so the two
    surfaces cannot attribute one point to two different places. An operator must also be able to
    tell a contributed point from an imported one **in words** — never by a blank line."""
    _operator(client, seeded_db)
    contributed = _create_from_console(client, seeded_db, name="Hand-entered place")
    imported = _create_from_console(client, seeded_db, name="Imported place")
    seeded_db.add(
        UtilityPointSource(
            utility_point_id=imported,
            source="berlin_toilets",
            natural_key="u33d-imported",
            content_hash="deadbeef",
            snapshot={"name": "Imported place"},
        )
    )
    seeded_db.flush()

    assert "Source: community" in client.get(f"{POINTS_PATH}/{contributed}").text

    page = client.get(f"{POINTS_PATH}/{imported}").text
    assert "Geoportal Berlin — Öffentliche Toiletten (berlin_toilets)" in page
    assert "DL-DE/Zero-2.0" in page


def test_a_point_name_is_escaped_on_both_screens(client: TestClient, seeded_db: Session):
    """Point names are contributor text on every other surface; the console must not execute one."""
    _operator(client, seeded_db)
    point_id = _create_from_console(client, seeded_db, name="<script>alert(1)</script>")

    for page in (client.get(POINTS_PATH), client.get(f"{POINTS_PATH}/{point_id}")):
        assert "<script>alert(1)</script>" not in page.text
        assert "&lt;script&gt;" in page.text


def test_the_csp_lets_the_form_upload_to_object_storage(client: TestClient):
    """The uploader posts cross-origin, so `connect-src` must name the bucket's host."""
    policy = client.get(LOGIN_PATH).headers["content-security-policy"]
    origin = s3_image_origin(get_settings())
    assert f"connect-src 'self' {origin}" in policy
    assert "form-action 'self'" in policy  # a form still cannot be retargeted


def test_upload_url_needs_a_session_and_a_csrf_token(client: TestClient, seeded_db: Session):
    """Both guards apply to the uploader's JSON route, in the order the router declares them.

    CSRF is the *router's* dependency, so it runs before the session resolver: a POST with no token
    is refused outright rather than redirected. With a token but no session, the panel's usual
    redirect to the login page takes over.
    """
    url = f"{POINTS_PATH}/upload-url"
    token = _csrf(client)  # priming the cookie does not sign anyone in

    no_token = client.post(url, json={"file_name": "a.jpg"}, headers=_origin(client))
    assert no_token.status_code == 403

    signed_out = client.post(
        url,
        json={"file_name": "a.jpg"},
        headers={**_origin(client), "X-CSRF-Token": token},
        follow_redirects=False,
    )
    assert signed_out.status_code == 303
    assert signed_out.headers["location"] == LOGIN_PATH


def test_an_uploaded_image_survives_a_console_create(
    client: TestClient, seeded_db: Session, minio_bucket: str
):
    """The whole upload path: policy → object storage → the form → the point's images."""
    _operator(client, seeded_db)
    policy = client.post(
        f"{POINTS_PATH}/upload-url",
        json={"file_name": "kiosk.jpg"},
        headers={**_origin(client), "X-CSRF-Token": _csrf_of(client)},
    )
    assert policy.status_code == 200
    body = policy.json()

    stored = requests.post(
        body["upload_url"],
        data=body["upload_fields"],
        files={"file": ("kiosk.jpg", b"image-bytes", body["upload_fields"]["Content-Type"])},
    )
    assert stored.status_code in (200, 204), stored.text

    try:
        point_id = _create_from_console(
            client, seeded_db, name="Photographed Kiosk", new_image=(body["s3_key"],)
        )
        seeded_db.expire_all()
        keys = [image.s3_key for image in seeded_db.get(UtilityPoint, point_id).images]
        # Submitting promotes the key out of the expiring staging namespace.
        assert keys == [storage.confirmed_key(body["s3_key"])]
        assert client.get(f"{POINTS_PATH}/{point_id}").status_code == 200
    finally:
        _forget_object(minio_bucket, body["s3_key"])


def test_upload_url_refuses_a_non_image(client: TestClient, seeded_db: Session):
    _operator(client, seeded_db)
    response = client.post(
        f"{POINTS_PATH}/upload-url",
        json={"file_name": "ledger.pdf"},
        headers={**_origin(client), "X-CSRF-Token": _csrf_of(client)},
    )
    assert response.status_code == 400
