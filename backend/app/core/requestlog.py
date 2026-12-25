"""Per-request correlation id + access logging.

One line per request — method, route, status, duration, caller — and one id shared by *every* log
line that request produces, echoed to the client as `X-Request-ID`. That id is what turns a user's
bug report ("it failed around 14:05") into a single grep.

Implemented as **pure ASGI middleware**, like `app.core.limits`, for two reasons. It runs in the
endpoint's own task, which is what lets the `ContextVar` in `app.core.logging` reach the route and
come back (`BaseHTTPMiddleware` runs the app in a separate task, where that breaks); and it sees
every response, including those Starlette produces before routing.

Mounted **outermost** (added last in `create_app`), so a request refused by the body-size guard
still gets an id, the response header, and an access line.
"""

import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.clientip import client_address
from app.core.logging import EventCategory, bind_request_context, clear_request_context
from app.core.ratelimit import hash_identity

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "x-request-id"

# A client-supplied id is honored only in this shape. It is never security-bearing — it authorizes
# nothing and keys nothing — so the bound is about log hygiene: it caps the field's width and
# excludes the control characters and quotes that would otherwise let a caller forge structure
# inside a log line (JSON encoding already escapes them; this makes the line readable too).
_SANITARY_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Query strings are logged for debugging (the moderation queue's filters live there); truncated
# because the value is caller-controlled. No endpoint accepts credentials in the query string.
_MAX_QUERY_LENGTH = 200

# Paths whose successful responses log at DEBUG. The load balancer polls `/health` every few
# seconds; at INFO it would be most of production's log volume and drown everything real. A
# *failing* health check still logs at the normal level — that one is worth seeing.
_QUIET_PATHS = frozenset({"/health"})


class RequestContextMiddleware:
    """Bind a correlation id to the request, echo it, and log the request's outcome."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(scope)
        context = bind_request_context(request_id)
        started = time.perf_counter()
        status_holder = {"status": 500}  # if the app raises, the outcome really was a 500

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            _log_request(
                scope,
                status=status_holder["status"],
                duration_ms=(time.perf_counter() - started) * 1000,
                user_id=context.user_id,
            )
            clear_request_context()


def _resolve_request_id(scope: Scope) -> str:
    """Reuse a sanitary client-supplied id, else mint one.

    Honoring the client's id lets a client correlate its own logs with the server's, and
    keeps whatever an upstream proxy already stamped.
    """
    supplied = Headers(scope=scope).get(REQUEST_ID_HEADER)
    if supplied is not None and _SANITARY_REQUEST_ID.match(supplied):
        return supplied
    return uuid.uuid4().hex


def _log_request(scope: Scope, *, status: int, duration_ms: float, user_id: int | None) -> None:
    """Emit the access line. The correlation id is added by the logging filter, not passed here."""
    path = scope.get("path", "")
    level = logging.INFO
    if status >= 500:
        level = logging.WARNING
    elif path in _QUIET_PATHS and status < 400:
        level = logging.DEBUG
    if not logger.isEnabledFor(level):
        return

    method = scope.get("method", "")
    # Populated in place by Starlette's router once a route matches, so it is available here even
    # though routing happens *inside* the app. The template (`/utilities/{point_id}`) is what makes
    # these lines aggregatable, instead of one bucket per point id; an unmatched request has none.
    # It is **router-relative** — FastAPI mounts the versioned routers as sub-routers and does not
    # write their prefix back into the scope — so it reads `/utilities/{point_id}`, not
    # `/api/v1/utilities/{point_id}`. That is unambiguous here (one versioned prefix, distinct leaf
    # templates) and `path` alongside it always carries the full concrete path.
    route = getattr(scope.get("route"), "path", None)
    client = client_address(scope)
    query = scope.get("query_string", b"").decode("latin-1")[:_MAX_QUERY_LENGTH]

    extra = {
        # Its own category, not a domain-event one: this is the line every other filter is trying
        # to get away from, and it carries no `event` because it is traffic, not something that
        # happened to the data.
        "category": EventCategory.REQUEST.value,
        "method": method,
        "path": path,
        "status": status,
        "duration_ms": round(duration_ms, 2),
        # Hashed, like every other address in these logs — see `app.core.ratelimit.enforce`. It
        # still joins an access line to the rate-limit warning for the same host.
        "client_ip_hash": hash_identity(client) if client else None,
    }
    if route is not None:
        extra["route"] = route
    if query:
        extra["query"] = query
    if user_id is not None:
        extra["user_id"] = user_id

    logger.log(
        level,
        "%s %s -> %s (%.1f ms)",
        method,
        path,
        status,
        duration_ms,
        extra=extra,
    )
