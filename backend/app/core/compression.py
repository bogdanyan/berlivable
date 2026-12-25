"""Response compression, scoped away from the console.

`GZipMiddleware` applies to every route it wraps, and one family of routes must not be compressed:
the panel. Compressing a TLS response leaks its length, which is exploitable (BREACH) when a single
response holds **both** a secret and text an attacker can influence — and a panel page is exactly
that shape. `base.html` renders the CSRF token into every page (the logout form and HTMX's
`hx-headers`), while `points.html` and `users.html` reflect the caller's `?q=` into the same
response, so a guessed prefix of the token shortens the body by a measurable amount.

`samesite="strict"` on both panel cookies means an attacker cannot make the victim's browser issue
those requests today, so this is defence in depth rather than a live hole — but it is one cookie
attribute away from not being, and a CDN or a relaxed SameSite would re-open it silently. The JSON
API has no such response: the only body carrying a secret is `/auth/login`'s token, whose two keys
reflect nothing. That is where the compression was wanted anyway — a 2000-point `FeatureCollection`
is mostly repeated JSON keys.

⚠️ A route that ever returns a secret *beside* caller-supplied text owes this question a fresh
answer, and the answer is to keep it out of the compressed set rather than to re-argue the risk.
"""

from fastapi.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send


class ScopedGZipMiddleware:
    """`GZipMiddleware` for every path except those under `exclude_prefix`.

    Pure ASGI wrapper rather than a subclass: Starlette decides to compress inside the response
    phase, so the only clean place to opt a path out is before the inner app is chosen at all.
    """

    def __init__(self, app: ASGIApp, *, exclude_prefix: str, minimum_size: int, compresslevel: int):
        self.app = app
        self.exclude_prefix = exclude_prefix
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path", "").startswith(self.exclude_prefix):
            await self.app(scope, receive, send)
            return
        await self.gzip(scope, receive, send)
