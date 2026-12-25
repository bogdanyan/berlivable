"""HTML error rendering for the panel, layered over the app-wide JSON envelope.

The four handlers are registered on the *application*, so they would answer a browser with
`{"error": {...}}` — correct for the API, useless on a screen. Rather than teach `app.core.errors`
about the console (the coupling would point the wrong way), `register_panel_error_handlers`
**wraps** those handlers: the original runs first — so the status, the code table and the 500's
traceback logging are unchanged and stay in one place — and its JSON envelope is then re-rendered
as HTML for requests under `/panel` only. Everything else is passed straight through.

Two panel-specific exceptions sit on top:

- `PanelRedirect` — "you are not (or no longer) signed in". An HTMX request gets `HX-Redirect`
  instead of a 303, because a 303 is followed transparently by `fetch` and the login page would be
  swapped into whatever fragment the operator clicked.
- `PanelError` — a refusal with a status, rendered as a page.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import APIError
from app.panel import LOGIN_PATH, PANEL_PREFIX

logger = logging.getLogger(__name__)

# Statuses that reach an operator, mapped to a heading. The envelope's own message is shown
# underneath; it is either ours or the contract's, never framework internals or exception text.
_TITLES: dict[int, str] = {
    400: "Invalid request",
    401: "Sign-in required",
    403: "Not permitted",
    404: "Not found",
    405: "Not allowed",
    409: "Conflict",
    413: "Too large",
    429: "Slow down",
    500: "Something went wrong",
    503: "Temporarily unavailable",
}

_HANDLED = (APIError, RequestValidationError, StarletteHTTPException, Exception)


class PanelRedirect(Exception):
    """Bounce the operator to another panel page — in practice, always the login screen."""

    def __init__(self, location: str = LOGIN_PATH) -> None:
        super().__init__(location)
        self.location = location


class PanelError(Exception):
    """A refusal rendered as an HTML page rather than the JSON envelope."""

    def __init__(self, status_code: int, title: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.title = title
        self.message = message


def is_panel_request(request: Request) -> bool:
    """Whether this request belongs to the console (and so wants HTML, not the envelope)."""
    return request.url.path.startswith(PANEL_PREFIX)


def register_panel_error_handlers(app: FastAPI) -> None:
    """Wrap the app-wide envelope handlers with HTML rendering for `/panel`.

    Must run **after** `register_error_handlers` (the originals are read out of
    `app.exception_handlers`) and before the middleware stack is built — i.e. inside `create_app`.
    """
    app.add_exception_handler(PanelRedirect, _redirect_handler)
    app.add_exception_handler(PanelError, _panel_error_handler)
    for exc_type in _HANDLED:
        app.add_exception_handler(exc_type, _html_for_panel(app.exception_handlers[exc_type]))


def _redirect_handler(request: Request, exc: PanelRedirect) -> Response:
    if request.headers.get("hx-request") == "true":
        # 204 + HX-Redirect: HTMX performs a full page navigation. A 303 here would be followed by
        # `fetch` and the login page swapped into a fragment of the current one.
        return Response(status_code=204, headers={"HX-Redirect": exc.location})
    # 303 so a POST that lost its session becomes a GET of the login page.
    return RedirectResponse(exc.location, status_code=303)


def _panel_error_handler(request: Request, exc: PanelError) -> Response:
    return render_error(request, exc.status_code, exc.title, exc.message)


def _html_for_panel(
    inner: Callable[[Request, Any], Response | Awaitable[Response]],
) -> Callable[[Request, Any], Awaitable[Response]]:
    """Delegate to the handler, then re-render its envelope as HTML for panel requests."""

    async def _handler(request: Request, exc: Any) -> Response:
        response = inner(request, exc)
        if isinstance(response, Awaitable):
            response = await response
        if not is_panel_request(request):
            return response
        return _from_envelope(request, response)

    return _handler


def _from_envelope(request: Request, response: Response) -> Response:
    """Turn an error-envelope `JSONResponse` into the panel's error page."""
    status = response.status_code
    message = _TITLES.get(status, "Request failed")
    try:
        payload = json.loads(bytes(response.body))
        message = payload["error"]["message"]
    except (ValueError, KeyError, TypeError):
        # The envelope is generated by `app.core.errors`, so this should not happen; if it ever
        # does, the status alone is still a usable page.
        logger.warning("panel error page: unparsable envelope", extra={"status": status})
    page = render_error(request, status, _TITLES.get(status, "Request failed"), message)
    # A 429's `Retry-After` is part of the answer, not decoration — carry it across.
    if "retry-after" in response.headers:
        page.headers["Retry-After"] = response.headers["retry-after"]
    return page


def render_error(request: Request, status_code: int, title: str, message: str) -> Response:
    """The one error page. Imported lazily: `templating` imports `csrf`, which imports this."""
    from app.panel.templating import render

    return render(
        request,
        "error.html",
        {"status_code": status_code, "title": title, "message": message},
        status_code=status_code,
    )
