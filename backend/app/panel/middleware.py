"""Panel response middleware: the hardening headers, and the rolled session cookie.

Both are things a route must not be able to forget, so neither is a route's job.

**Scoped to `/panel`, not app-wide.** The API's JSON answers gain nothing from a CSP, and a strict
one applied globally would break FastAPI's own `/docs` (Swagger UI loads scripts from a CDN and
bootstraps itself inline).

**Pure ASGI**, like `app.core.limits` and `app.core.requestlog`: it must stamp *every* panel
response, including the ones exception handlers produce, and it reads the ASGI scope's `state` —
where `app.panel.session` leaves a refreshed cookie — which `BaseHTTPMiddleware` would put in a
different task.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core import storage
from app.core.config import Settings, get_settings
from app.panel import PANEL_PREFIX
from app.panel.session import REFRESH_STATE_KEY, SESSION_COOKIE


def s3_image_origin(settings: Settings) -> str:
    """The origin objects are read from and written to — a CSP entry, not a link.

    Point images reach the browser as **presigned URLs to another host** (`build_read_url`), so
    `default-src 'self'` alone would blank every thumbnail in the moderation queue; the
    console also *uploads* to that host, which is the `connect-src` entry. Derived from
    the S3 settings rather than configured separately, so local MinIO and a real bucket both work
    without a second thing to keep in sync.

    ⚠️ Read off the boto3 client (`storage.endpoint_origin`) rather than assembled from the bucket
    and region here: path-style addressing keeps the bucket out of the host, and the region→host
    mapping has special cases. A CSP entry that names a host boto3 does not sign matches nothing,
    and it fails *only* against real AWS — locally the endpoint is set and everything looks fine.
    """
    return storage.endpoint_origin(settings)


def content_security_policy(settings: Settings) -> str:
    """The panel's CSP.

    No `'unsafe-inline'` and no `'unsafe-eval'` — which is a *constraint on the templates*, not
    just a header: all CSS and JS are vendored files under `/panel/static`, and HTMX's `hx-on:`
    attributes and `js:` prefixes are unusable (`panel.js` sets `htmx.config.allowEval = false` to
    make that explicit rather than a footgun).

    `connect-src` names the S3/MinIO origin: the point form uploads images **straight to
    object storage** with a presigned POST policy, the same path an API client uses, so the
    bytes never cross this service. That is the one same-origin relaxation the console makes, and
    it is a `fetch` — `form-action` stays `'self'`, so no form here can be retargeted at another
    host.
    """
    origin = s3_image_origin(settings)
    return "; ".join(
        (
            "default-src 'self'",
            "script-src 'self'",
            "style-src 'self'",
            f"img-src 'self' {origin}",
            f"connect-src 'self' {origin}",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        )
    )


def security_headers(settings: Settings) -> dict[str, str]:
    """Every hardening header the console sends, as defaults rather than per-route decoration."""
    return {
        "content-security-policy": content_security_policy(settings),
        # Belt and braces with `frame-ancestors 'none'`: clickjacking a console that can approve
        # points and change roles is worth defending twice.
        "x-frame-options": "DENY",
        "x-content-type-options": "nosniff",
        # `same-origin`: a presigned S3 URL must not carry a panel path (which can name a
        # suggestion id) into another host's logs.
        "referrer-policy": "same-origin",
        # Console pages carry the moderation queue and account data. Without this they survive in
        # the disk and back/forward caches, so a browser left signed out on a shared machine still
        # renders them on Back — the cookie being gone does not un-render a cached page.
        "cache-control": "no-store",
    }


def _sets_session_cookie(headers: MutableHeaders) -> bool:
    """Has the route already spoken about the session cookie itself?

    Logout is the case that matters: the resolver runs first and may stash a rolled cookie, then
    the handler deletes the cookie — and this middleware runs *after* both, so appending the stash
    unconditionally would hand the browser back a `panel_session` it had just been told to drop.
    The route's own decision wins, the same way `setdefault` lets a route tighten a header.
    """
    prefix = f"{SESSION_COOKIE}="
    return any(
        value.lstrip().startswith(prefix)
        for name, value in headers.items()
        if name.lower() == "set-cookie"
    )


class PanelSecurityMiddleware:
    """Stamp the panel's security headers, and flush a rolled session cookie if one is pending."""

    def __init__(self, app: ASGIApp, prefix: str = PANEL_PREFIX) -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith(self.prefix):
            await self.app(scope, receive, send)
            return

        # Read once per request rather than per response: `get_settings` is cached, but building
        # the CSP string is not.
        headers = security_headers(get_settings())

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                for name, value in headers.items():
                    # `setdefault`, so a route that deliberately tightens one keeps its version.
                    response_headers.setdefault(name, value)
                cookie = scope.get("state", {}).get(REFRESH_STATE_KEY)
                if cookie and not _sets_session_cookie(response_headers):
                    response_headers.append("set-cookie", cookie)
            await send(message)

        await self.app(scope, receive, send_with_headers)
