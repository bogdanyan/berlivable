"""Shared wire types for response schemas.

`UtcDatetime` fixes the API's timestamp convention in one place: the DB stores naive
`TIMESTAMP` columns in UTC (session TimeZone is UTC), so on the wire we tag them as UTC and
emit RFC 3339 with a `Z` suffix (e.g. `2026-07-05T19:00:00Z`) — the standard, unambiguous
form clients parse as an absolute instant. Reused by every timestamped response.

`ErrorEnvelope` is the documentation-side mirror of `app.core.errors`: the runtime handlers there
render the body, this model teaches OpenAPI what that body looks like, and `error_responses(...)`
attaches it to a router so generated clients know every endpoint answers failures the same way.
"""

import datetime
from typing import Annotated, Any

from pydantic import BaseModel, Field, PlainSerializer


def _to_utc_z(value: datetime.datetime) -> str:
    # Naive values are UTC by our storage contract; aware values are normalized to UTC.
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.UTC)
    else:
        value = value.astimezone(datetime.UTC)
    return value.isoformat().replace("+00:00", "Z")


UtcDatetime = Annotated[datetime.datetime, PlainSerializer(_to_utc_z, return_type=str)]


class MessageResponse(BaseModel):
    """A simple `{ "message": ... }` acknowledgement, shared across write endpoints."""

    message: str


class ErrorBody(BaseModel):
    """The `error` member of the envelope."""

    code: str = Field(description="Stable machine-readable code, e.g. VALIDATION_ERROR.")
    message: str = Field(description="Human-readable explanation. Not intended for parsing.")


class ErrorEnvelope(BaseModel):
    """The body of *every* non-2xx response (API contract "Error format")."""

    error: ErrorBody


# One human label per status we document, so the generated OpenAPI reads sensibly.
_STATUS_DESCRIPTIONS: dict[int, str] = {
    400: "Malformed or semantically invalid request (`VALIDATION_ERROR`).",
    401: "Missing, expired, or revoked token (`UNAUTHENTICATED`).",
    403: "Authenticated but the role is insufficient (`FORBIDDEN`).",
    404: "Resource does not exist (`NOT_FOUND`).",
    409: "Conflicts with current state (`CONFLICT`).",
    413: "Request body exceeds the size limit (`PAYLOAD_TOO_LARGE`).",
    429: "Rate limit exceeded (`RATE_LIMITED`); see the `Retry-After` header.",
    500: "Unexpected server error (`INTERNAL_ERROR`).",
    503: "Transient upstream failure; retryable (`SERVICE_UNAVAILABLE`).",
}


def error_responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """Build an OpenAPI `responses=` map declaring the envelope for each status.

    Applied at the `APIRouter(responses=...)` level rather than per-route: every route in a router
    shares the same auth and validation failure modes, so listing them once keeps the declaration
    honest and the diff small.
    """
    return {
        status: {
            "model": ErrorEnvelope,
            "description": _STATUS_DESCRIPTIONS.get(status, "Error."),
        }
        for status in statuses
    }
