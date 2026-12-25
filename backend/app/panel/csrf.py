"""CSRF protection for the panel: double-submit token + same-origin check.

Wired as a **router-level dependency** (`app.panel.routes`), never per route, because the failure
mode of per-route discipline is a later screen that quietly forgets it. A test walks
`app.routes` and asserts every non-safe panel method carries this dependency.

Two independent checks, both cheap:

- **Double submit.** A random token lives in its own cookie and is echoed back in the `_csrf` form
  field or the `X-CSRF-Token` header. A cross-site page can *send* the cookie but cannot read it,
  so it cannot produce the echo. The cookie stays `HttpOnly`: the echo is server-rendered into the
  form and into HTMX's `hx-headers`, so no script ever needs to read it.
- **Same-origin `Origin`/`Referer`.** Absent-and-unverifiable counts as a failure, not a pass —
  every browser sends `Origin` on a cross-origin form POST, and the panel's own pages always send
  one of the two.

The session cookie is additionally `SameSite=Strict`, so this is defence in depth rather than the
only control. ⚠️ The origin comparison uses `request.base_url`, which behind a TLS-terminating
proxy needs uvicorn's `--proxy-headers` for the scheme to come out `https`.
"""

import logging
import secrets
from typing import NoReturn
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import Response

from app.core.config import get_settings
from app.core.logging import EventCategory, log_event
from app.panel import PANEL_PREFIX
from app.panel.errors import PanelError

logger = logging.getLogger(__name__)

CSRF_COOKIE = "panel_csrf"
CSRF_FIELD = "_csrf"
CSRF_HEADER = "x-csrf-token"

# RFC 9110 safe methods: no state change, so nothing to forge.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

_TOKEN_BYTES = 32


def issue_csrf_token() -> str:
    """A fresh, unguessable double-submit token."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def set_csrf_cookie(response: Response, token: str) -> None:
    """Attach the CSRF cookie with the same hardening as the session cookie."""
    response.set_cookie(
        CSRF_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=get_settings().cookie_secure,
        path=PANEL_PREFIX,
    )


def clear_csrf_cookie(response: Response) -> None:
    """Drop the CSRF cookie (logout). Path must match the one it was set with."""
    response.delete_cookie(CSRF_COOKIE, path=PANEL_PREFIX, httponly=True, samesite="strict")


async def csrf_protect(request: Request) -> None:
    """Router-level guard: verify the CSRF token and the request's origin on unsafe methods.

    A failure is a 403 HTML page rather than a redirect — a wrong token is not "your session
    ended", and bouncing to the login screen would hide a genuine bug behind a plausible one.
    """
    if request.method.upper() in SAFE_METHODS:
        return

    _require_same_origin(request)

    expected = request.cookies.get(CSRF_COOKIE)
    if not expected:
        _refuse(request, "no csrf cookie")

    submitted = request.headers.get(CSRF_HEADER)
    if submitted is None:
        # Starlette caches the parsed form on the request, so the endpoint's own `Form(...)`
        # parameters still resolve after this read.
        form = await request.form()
        value = form.get(CSRF_FIELD)
        submitted = value if isinstance(value, str) else None

    if not submitted or not _tokens_match(submitted, expected):
        _refuse(request, "csrf token mismatch")


def _tokens_match(submitted: str, expected: str) -> bool:
    """Constant-time compare of two tokens, tolerant of whatever the client actually sent.

    `secrets.compare_digest` raises `TypeError` on a `str` containing non-ASCII, so comparing the
    raw form field would turn `_csrf=ü` — a refusal — into an unhandled 500 with a traceback.
    Encoding first keeps every wrong token on the same 403 path; our own tokens are `token_urlsafe`,
    so UTF-8 is a faithful round-trip for anything that could legitimately match.
    """
    return secrets.compare_digest(submitted.encode("utf-8"), expected.encode("utf-8"))


def _require_same_origin(request: Request) -> None:
    """Reject a request whose `Origin`/`Referer` is not this host — or is missing entirely."""
    own = _origin_of(str(request.base_url))
    origin = request.headers.get("origin")
    if origin is not None:
        if origin != own:
            _refuse(request, "cross-origin request")
        return

    referer = request.headers.get("referer")
    if referer is None:
        _refuse(request, "no origin or referer")
    if _origin_of(referer) != own:
        _refuse(request, "cross-origin referer")


def _origin_of(url: str) -> str:
    """`scheme://host[:port]` — the comparable part of a URL."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _refuse(request: Request, reason: str) -> NoReturn:
    """Log the cause (an operator debugging a broken form needs it) and raise the 403."""
    log_event(
        logger,
        logging.WARNING,
        "panel_csrf_refused",
        EventCategory.SECURITY,
        "panel request refused: %s",
        reason,
        reason=reason,
        path=request.url.path,
    )
    raise PanelError(403, "Request refused", "This request could not be verified. Please retry.")
