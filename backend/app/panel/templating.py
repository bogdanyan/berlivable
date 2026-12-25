"""Jinja2 environment and the one way a panel page is rendered.

Autoescaping is the console's first line of defence against XSS — the queue renders
*user-submitted* names, descriptions and addresses, and an operator's session is worth far more
than a contributor's. It is therefore **pinned explicitly** here rather than left to Starlette's
default, and a test greps the template tree for the three ways to turn it off (`|safe`,
`{% autoescape false %}`, `Markup(`).

`render` is also where the CSRF token reaches the page: get-or-mint from the cookie, into the
template context *and* onto the response, so a new screen cannot forget to carry one.
"""

from pathlib import Path
from typing import Any

import jinja2
from fastapi import Request
from fastapi.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from app.db.models import User, UserRole
from app.panel import (
    DASHBOARD_PATH,
    IMPORTS_PATH,
    LOGIN_PATH,
    POINTS_PATH,
    STATIC_PATH,
    SUGGESTIONS_PATH,
    TAGS_PATH,
    USERS_PATH,
)
from app.panel.csrf import CSRF_COOKIE, issue_csrf_token, set_csrf_cookie

_TEMPLATE_DIR = Path(__file__).parent / "templates"

# The environment is built here rather than left to `Jinja2Templates(directory=...)`, so both
# settings are **pinned in this file** instead of inherited from a framework default that a
# dependency bump could change. `autoescape` is the XSS control above; `StrictUndefined` turns a
# mistyped context key into a loud 500 in tests rather than a silently blank cell — which on a
# moderation screen would read as "this point has no address", not as a bug.
_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(_TEMPLATE_DIR),
    autoescape=True,
    undefined=jinja2.StrictUndefined,
)

templates = Jinja2Templates(env=_env)

# Constants every page needs for links; exposed as globals so no route has to pass them.
templates.env.globals.update(
    login_path=LOGIN_PATH,
    dashboard_path=DASHBOARD_PATH,
    static_path=STATIC_PATH,
    suggestions_path=SUGGESTIONS_PATH,
    points_path=POINTS_PATH,
    users_path=USERS_PATH,
    tags_path=TAGS_PATH,
    imports_path=IMPORTS_PATH,
)


def render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
    user: User | None = None,
) -> HTMLResponse:
    """Render a panel template, ensuring the page carries a CSRF token.

    The token is reused from the cookie when there is one and minted (plus `Set-Cookie`) when there
    is not, which is what makes the login page — the first request of a session, with no cookie
    yet — work without a special case.
    """
    token = request.cookies.get(CSRF_COOKIE)
    minted = token is None
    if token is None:
        token = issue_csrf_token()

    response = templates.TemplateResponse(
        request,
        template,
        {
            **(context or {}),
            "csrf_token": token,
            "user": user,
            "is_admin": user is not None and user.role is UserRole.ADMIN,
        },
        status_code=status_code,
    )
    if minted:
        set_csrf_cookie(response, token)
    return response
