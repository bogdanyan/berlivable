"""FastAPI application entrypoint.

`create_app()` builds and configures the application; `app` is the module-level
instance used by `uvicorn app.main:app`.
"""

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.engine import make_url

from app.core.compression import ScopedGZipMiddleware
from app.core.config import Settings, get_settings
from app.core.errors import customize_openapi, register_error_handlers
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


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_sql=settings.log_sql,
        service=settings.app_name,
        environment=settings.environment,
        release=settings.release,
    )

    app = FastAPI(title=settings.app_name)
    register_error_handlers(app)
    # Wraps the four handlers above so `/panel` gets HTML instead of the JSON envelope. Must come
    # after them, and before the middleware stack is built.
    register_panel_error_handlers(app)
    # An oversized body is refused before any route or dependency runs.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    # Panel-only hardening headers + the rolled session cookie. Inside the request-context
    # middleware (added before it), so a panel request still gets a correlation id.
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
    app.include_router(auth.router, prefix=settings.api_v1_prefix)
    app.include_router(users.router, prefix=settings.api_v1_prefix)
    app.include_router(metadata.router, prefix=settings.api_v1_prefix)
    app.include_router(utilities.router, prefix=settings.api_v1_prefix)
    app.include_router(uploads.router, prefix=settings.api_v1_prefix)
    app.include_router(suggestions.router, prefix=settings.api_v1_prefix)
    app.include_router(moderation.router, prefix=settings.api_v1_prefix)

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

    logging.getLogger(__name__).info(
        "application started: environment=%s log_level=%s",
        settings.environment,
        settings.log_level,
        extra=_effective_config(settings),
    )
    return app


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
        "db_host": url.host,
        "db_name": url.database,
        "s3_bucket": settings.s3_bucket,
        "s3_endpoint": settings.s3_endpoint_url or "aws",
        "rate_limit_enabled": settings.rate_limit_enabled,
        "max_request_bytes": settings.max_request_bytes,
        "google_sign_in": settings.google_client_id is not None,
        "panel_idle_minutes": settings.panel_session_idle_minutes,
        "panel_max_hours": settings.panel_session_max_hours,
        "panel_cookie_secure": settings.cookie_secure,
    }


app = create_app()
