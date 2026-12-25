"""Health check endpoint.

Unversioned and served at the root path — this is an operational liveness probe
(load balancers, orchestration) rather than part of the versioned API contract.
"""

from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    """Return service liveness and the active environment."""
    settings = get_settings()
    return {"status": "ok", "environment": settings.environment}
