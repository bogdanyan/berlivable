"""Error-envelope helpers (API contract "Error format").

Every non-2xx body uses a single envelope: `{ "error": { "code", "message" } }`.

`APIError` is a raise-able exception carrying that shape; `register_error_handlers` wires the
handlers that render it. Raising (rather than returning a response) is what lets FastAPI
*dependencies* — e.g. the auth guards in `app.core.deps` — short-circuit a request. Factory
helpers (`not_found`, `unauthenticated`, `forbidden`, …) build the common cases.

The envelope is **total**: four handlers cover every way a response can fail, not just
the errors this app raises deliberately.

- `APIError`            — what routers and guards raise.
- `RequestValidationError` — FastAPI's own schema validation, which otherwise renders a raw
  `{"detail": [...]}` **422**. By decision, every request-validation failure is reported as
  **400 `VALIDATION_ERROR`**, the same code the routers raise for semantic checks: one status, one
  code, one shape for "your request was invalid".
- `StarletteHTTPException` — an unknown path (404) or wrong method (405) never reaches our code, so
  Starlette would answer `{"detail": "Not Found"}` outside the envelope. FastAPI raises this
  internally for other statuses too (a 400 when the body can't be read), so the handler answers
  from the contract's status→code table alone and never echoes `detail`; an undocumented status is
  logged and rendered as a generic 500.
- `Exception`           — an uncaught bug renders as **plain text** `Internal Server Error` by
  default. It is logged with a traceback and answered with a generic envelope; the exception text
  is never sent to the client.

**Middleware note:** exception handlers do not wrap middleware, so anything running there (the
body-size guard in `app.core.limits`) must build its response with `error_response` directly
instead of raising. Everything that runs *inside* the app — routers, and dependencies such as the
auth guards and the rate limiter — raises `APIError` and is rendered by the handlers.
"""

import logging
import math

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import EventCategory, log_event

logger = logging.getLogger(__name__)

# Longest validation message rendered back to the caller. Pydantic can produce very long messages
# for deeply nested unions; truncating keeps the envelope small and predictable.
_MAX_MESSAGE_LENGTH = 300

# The contract's full status → code table (API design, "Error format"). A `StarletteHTTPException`
# is answered from this map alone, so no undocumented code can reach a client; the message is ours
# too, since the framework's `detail` is not written for callers.
_HTTP_STATUS_CODES: dict[int, tuple[str, str]] = {
    400: ("VALIDATION_ERROR", "Invalid request."),
    401: ("UNAUTHENTICATED", "Authentication required."),
    403: ("FORBIDDEN", "Insufficient permissions."),
    404: ("NOT_FOUND", "Resource not found."),
    405: ("METHOD_NOT_ALLOWED", "Method not allowed for this resource."),
    409: ("CONFLICT", "State conflict."),
    413: ("PAYLOAD_TOO_LARGE", "Request body is too large."),
    429: ("RATE_LIMITED", "Too many requests."),
    500: ("INTERNAL_ERROR", "An unexpected error occurred."),
    503: ("SERVICE_UNAVAILABLE", "Service temporarily unavailable."),
}


class APIError(Exception):
    """An application error rendered as the contract's `{ "error": {...} }` envelope.

    `headers` carries the response headers a status semantically requires — `WWW-Authenticate` on
    a 401, `Retry-After` on a 429 — since a bare body would be an incomplete HTTP answer.
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers


def not_found(message: str = "Resource not found.") -> APIError:
    """404 NOT_FOUND."""
    return APIError(404, "NOT_FOUND", message)


def validation_error(message: str = "Invalid request.") -> APIError:
    """400 VALIDATION_ERROR — a malformed or semantically invalid request."""
    return APIError(400, "VALIDATION_ERROR", message)


def conflict(message: str = "State conflict.") -> APIError:
    """409 CONFLICT — the request conflicts with current state (e.g. no local password)."""
    return APIError(409, "CONFLICT", message)


def unauthenticated(message: str = "Authentication required.") -> APIError:
    """401 UNAUTHENTICATED.

    The message is deliberately uniform across *every* cause — no token, a malformed token, an
    expired one, a `token_version` revoked by logout — so a caller can't probe token or account
    state by reading it. `WWW-Authenticate` is required by RFC 7235 on a 401.
    """
    return APIError(401, "UNAUTHENTICATED", message, {"WWW-Authenticate": "Bearer"})


def forbidden(message: str = "Insufficient permissions.") -> APIError:
    """403 FORBIDDEN — authenticated but the role is too low."""
    return APIError(403, "FORBIDDEN", message)


def payload_too_large(message: str = "Request body is too large.") -> APIError:
    """413 PAYLOAD_TOO_LARGE — the request body exceeds `settings.max_request_bytes`."""
    return APIError(413, "PAYLOAD_TOO_LARGE", message)


def rate_limited(
    retry_after: float,
    message: str = "Too many requests. Please try again later.",
) -> APIError:
    """429 RATE_LIMITED — a rate-limit rule refused the request.

    `Retry-After` is required for the caller to back off usefully; RFC 9110 specifies whole
    seconds, so a sub-second wait is rounded **up** to 1 (never 0, which would invite an immediate
    retry that is guaranteed to fail).
    """
    seconds = max(1, math.ceil(retry_after))
    return APIError(429, "RATE_LIMITED", message, {"Retry-After": str(seconds)})


def service_unavailable(message: str = "Service temporarily unavailable.") -> APIError:
    """503 SERVICE_UNAVAILABLE — a transient failure, typically an unreachable upstream
    dependency (e.g. Google's cert endpoint during token verification). Signals *retry*, unlike
    a 4xx that blames the caller."""
    return APIError(503, "SERVICE_UNAVAILABLE", message)


def error_response(
    status_code: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build an envelope response directly.

    For code that cannot raise — middleware, which runs outside FastAPI's exception handlers.
    Everything else should raise an `APIError`.
    """
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


def _describe_validation_error(exc: RequestValidationError) -> str:
    """Render the first validation failure as `"<dotted.location>: <reason>"`.

    Only the first is reported: the envelope carries a single human-readable `message`, and a
    caller fixing one field at a time gets the next error on the next attempt. The `loc` tuple's
    leading segment is the source (`body`/`query`/`path`), which is kept — "query.limit" tells a
    client where to look.
    """
    errors = exc.errors()
    if not errors:
        return "Invalid request."
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    reason = first.get("msg", "Invalid value.")
    message = f"{location}: {reason}" if location else reason
    if len(message) > _MAX_MESSAGE_LENGTH:
        message = message[: _MAX_MESSAGE_LENGTH - 1] + "…"
    return message


def _api_error_handler(_request: Request, exc: APIError) -> JSONResponse:
    return error_response(exc.status_code, exc.code, exc.message, exc.headers)


def _validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(400, "VALIDATION_ERROR", _describe_validation_error(exc))


def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Render a framework-raised `HTTPException` as the envelope.

    The status is answered from `_HTTP_STATUS_CODES` only — `exc.detail` is never echoed. Beyond
    404/405 this exception is raised *inside* FastAPI (e.g. `HTTPException(400, "There was an error
    parsing the body")` whenever reading the body fails for a non-JSON reason, such as a client
    disconnecting mid-upload), and those messages describe framework internals, not something a
    caller can act on. Nothing in `app/` raises `HTTPException` — deliberate errors are `APIError`,
    which keeps its own message.

    A status outside the contract's table can only be a bug or a dependency doing something
    unexpected, so it is logged and answered as a generic 500 rather than inventing a code the
    documented client would not recognize.
    """
    mapped = _HTTP_STATUS_CODES.get(exc.status_code)
    if mapped is None:
        log_event(
            logger,
            logging.WARNING,
            "undocumented_http_status",
            EventCategory.OPS,
            "undocumented HTTP status raised",
            path=request.url.path,
            method=request.method,
            status=exc.status_code,
        )
        return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred.")

    code, message = mapped
    headers = dict(getattr(exc, "headers", None) or {})  # copied: never mutate the exception's
    if exc.status_code == 401:
        headers.setdefault("WWW-Authenticate", "Bearer")  # RFC 7235 requires it on a 401
    return error_response(exc.status_code, code, message, headers or None)


def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Last resort: log the bug, answer with a generic envelope.

    The exception text never reaches the client — it can carry SQL, file paths, or config values.
    """
    log_event(
        logger,
        logging.ERROR,
        "unhandled_error",
        EventCategory.OPS,
        "unhandled application error",
        exc_info=exc,
        path=request.url.path,
        method=request.method,
    )
    return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred.")


def register_error_handlers(app: FastAPI) -> None:
    """Register every envelope handler on the application (see the module docstring)."""
    app.add_exception_handler(APIError, _api_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)


def customize_openapi(app: FastAPI) -> None:
    """Drop FastAPI's auto-inserted `422` from the generated schema.

    FastAPI adds a `422 HTTPValidationError` response to every operation that takes a body or
    parameters. Since `_validation_error_handler` answers those with a **400** envelope instead,
    leaving the 422 in the schema would document a status the API never returns — and generated
    clients would type the wrong error model for it.
    """
    from fastapi.openapi.utils import get_openapi

    def _openapi() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
        for operations in schema.get("paths", {}).values():
            for operation in operations.values():
                if isinstance(operation, dict):
                    operation.get("responses", {}).pop("422", None)
        components = schema.get("components", {}).get("schemas", {})
        components.pop("HTTPValidationError", None)
        components.pop("ValidationError", None)
        app.openapi_schema = schema
        return schema

    app.openapi = _openapi
