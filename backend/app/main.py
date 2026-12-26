"""FastAPI application entrypoint.

`create_app()` builds and configures the application; `app` is the module-level
instance used by `uvicorn app.main:app`.
"""

import logging
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from sqlalchemy.engine import make_url

from app.core.compression import ScopedGZipMiddleware
from app.core.config import Settings, get_settings
from app.core.errors import customize_openapi, error_response, register_error_handlers
from app.core.limits import BodySizeLimitMiddleware
from app.core.logging import configure_logging
from app.core.requestlog import RequestContextMiddleware
from app.panel import PANEL_PREFIX, STATIC_PATH
from app.panel import routes as panel_routes
from app.panel.errors import register_panel_error_handlers
from app.panel.middleware import PanelSecurityMiddleware
from app.routers import (
    auth,
    health,
    metadata,
    moderation,
    suggestions,
    uploads,
    users,
    utilities,
)

_PANEL_STATIC_DIR = Path(__file__).parent / "panel" / "static"

# Mounted under `api_v1_prefix`, in this order.
_API_ROUTERS = (
    auth.router,
    users.router,
    metadata.router,
    utilities.router,
    uploads.router,
    suggestions.router,
    moderation.router,
)

# Everything `PUBLIC_READ_ONLY` serves besides `/health`, relative to `api_v1_prefix`. An allowlist,
# so a new route stays private until it is named here.
PUBLIC_ROUTES = frozenset(
    {
        ("GET", "/tags"),
        ("GET", "/clusters"),
        ("POST", "/utilities/search"),
        ("POST", "/utilities/search/clusters"),
        ("GET", "/utilities/{point_id}"),
    }
)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. `settings` decides what is mounted; requests read `get_settings()`."""
    settings = settings or get_settings()
    settings.check_hosting()
    configure_logging(
        settings.log_level,
        log_sql=settings.log_sql,
        service=settings.app_name,
        environment=settings.environment,
        release=settings.release,
    )

    # Without a schema URL FastAPI serves neither the schema nor `/docs` and `/redoc`.
    app = FastAPI(
        title=settings.app_name,
        openapi_url=None if settings.public_read_only else "/openapi.json",
    )
    register_error_handlers(app)
    if settings.public_read_only:
        # `POST /tags` would answer 405 because `GET /tags` exists; here it does not exist at all.
        app.add_exception_handler(405, _not_found_handler)
    else:
        # Wraps the four handlers above so `/panel` gets HTML instead of the JSON envelope. Must
        # come after them, and before the middleware stack is built.
        register_panel_error_handlers(app)
    # An oversized body is refused before any route or dependency runs.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    # Panel-only hardening headers + the rolled session cookie. Inside the request-context
    # middleware (added before it), so a panel request still gets a correlation id.
    if not settings.public_read_only:
        app.add_middleware(PanelSecurityMiddleware)
    # Compression, added *before* the request-context middleware so it stays inside it and
    # the correlation id still wraps everything. Earns its place on the search path, where a
    # 2000-point FeatureCollection is mostly repeated JSON keys.
    #
    # ⚠️ The console is excluded, and the BREACH reasoning behind that is in `app.core.compression`
    # — a panel page reflects `?q=` beside a rendered CSRF token, which is the one response shape
    # compression must not see. Level 6, not zlib's 9: ~2-3x the CPU for 1-2% of the size, on the
    # largest anonymous route of a one-worker-per-container service.
    app.add_middleware(
        ScopedGZipMiddleware,
        exclude_prefix=PANEL_PREFIX,
        minimum_size=500,
        compresslevel=6,
    )
    # Added last => outermost, so even a request the body-size guard refuses gets a correlation id,
    # the `X-Request-ID` response header, and an access line.
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health.router)
    if settings.public_read_only:
        app.include_router(_public_router(), prefix=settings.api_v1_prefix)
    else:
        _mount_everything(app, settings)

    logging.getLogger(__name__).info(
        "application started: environment=%s log_level=%s",
        settings.environment,
        settings.log_level,
        extra=_effective_config(settings),
    )
    return app


def _mount_everything(app: FastAPI, settings: Settings) -> None:
    """The whole API and the web console."""
    for router in _API_ROUTERS:
        app.include_router(router, prefix=settings.api_v1_prefix)

    # The web console: outside `api_v1_prefix` — it is not part of the versioned
    # contract — and cookie-authenticated by `app.panel.session` alone.
    app.include_router(panel_routes.router, prefix=PANEL_PREFIX)
    app.mount(
        STATIC_PATH,
        StaticFiles(directory=_PANEL_STATIC_DIR),
        name="panel-static",
    )

    # After the routers are mounted: the schema is generated from `app.routes`.
    customize_openapi(app)


def _public_router() -> APIRouter:
    """The `PUBLIC_ROUTES`, picked out of routers that also hold private ones.

    Raises when one is missing, so a renamed route stops the start instead of vanishing.
    """
    public = APIRouter()
    found: set[tuple[str, str]] = set()
    for router in _API_ROUTERS:
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            keys = {(method, route.path) for method in route.methods}
            if keys <= PUBLIC_ROUTES:
                public.routes.append(route)
                found |= keys
    if missing := PUBLIC_ROUTES - found:
        raise RuntimeError(f"public routes not found: {sorted(missing)}")
    return public


def _not_found_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return error_response(404, "NOT_FOUND", "Resource not found.")


def _effective_config(settings: Settings) -> dict[str, object]:
    """The levers an operator needs echoed back at boot, to answer "what is this container running".

    **Secrets never appear here** — no `jwt_secret`, `s3_secret_key`, `admin_password_hash`, and no
    database password: the URL is decomposed rather than logged, since it carries credentials.
    """
    url = make_url(settings.database_url)
    return {
        "environment": settings.environment,
        "log_level": settings.log_level,
        "log_sql": settings.log_sql,
        "api_prefix": settings.api_v1_prefix,
        "public_read_only": settings.public_read_only,
        "db_host": url.host,
        "db_name": url.database,
        "db_transaction_pooler": settings.database_transaction_pooler,
        "s3_bucket": settings.s3_bucket,
        "s3_endpoint": settings.s3_endpoint_url or "aws",
        "rate_limit_enabled": settings.rate_limit_enabled,
        "client_ip_header": settings.client_ip_header,
        "client_ip_trusted_hops": settings.client_ip_trusted_hops,
        "max_request_bytes": settings.max_request_bytes,
        "google_sign_in": settings.google_client_id is not None,
        "panel_idle_minutes": settings.panel_session_idle_minutes,
        "panel_max_hours": settings.panel_session_max_hours,
        "panel_cookie_secure": settings.cookie_secure,
    }


app = create_app()
