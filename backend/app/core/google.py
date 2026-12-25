"""Google OAuth2 IdToken verification for the Google sign-in path (API contract §1).

Turns a Google `IdToken` into a verified `GoogleProfile` (email + optional given/family name),
which `POST /auth/google` then uses to locate-or-create the user. Pure module (no FastAPI/DB
imports) mirroring `app.core.security` / `app.core.passwords` — it reads `get_settings()` and
raises the `app.core.errors` envelope on any failure, so it stays trivially unit-testable.

Verification always goes through the `google-auth` library: `verify_oauth2_token` checks the
signature against Google's rotating public certs and the `aud` (must equal `google_client_id`),
issuer, and expiry. There is deliberately **no runtime bypass** — a verification-disabling
switch has no place on the production config surface. Tests exercise the endpoint by mocking
`verify_oauth2_token` (see `tests/test_auth_google.py`).

Failure mapping is deliberate: a bad/expired/wrong-audience token → generic 401 (anti-enumeration,
like the login path), but being *unable to reach* Google to fetch its certs is our problem, not a
bad credential, so it surfaces as a retryable 503 rather than a misleading 401.
"""

import logging
from typing import NamedTuple

from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from app.core.config import get_settings
from app.core.emails import normalize_email
from app.core.errors import service_unavailable, unauthenticated
from app.core.logging import EventCategory, log_event

logger = logging.getLogger(__name__)

_INVALID = "Invalid Google token."


class GoogleProfile(NamedTuple):
    """A verified Google identity. `name`/`surname` are optional OpenID claims (present only when
    the `profile` scope was granted, and `family_name` is often absent), so both may be None."""

    email: str
    name: str | None
    surname: str | None


# One shared transport reused across sign-ins so the underlying requests.Session (HTTP keep-alive
# / connection pooling to Google's cert endpoint) is not rebuilt on every login. Stateless and
# thread-safe for concurrent GETs. (Caching the cert *response* itself is a later hardening
# concern — google-auth refetches per call.)
_request = google_requests.Request()


def verify_google_id_token(raw_id_token: str) -> GoogleProfile:
    """Verify a Google IdToken and return the verified `GoogleProfile` (normalized email + optional
    given/family name).

    Raises `unauthenticated` (401) on a bad/expired/wrong-audience token or a server with no
    configured `google_client_id`; raises `service_unavailable` (503) if Google can't be reached
    to verify the token.
    """
    client_id = get_settings().google_client_id
    if not client_id:
        # Without a configured audience we cannot safely accept any token; treat as an auth
        # failure (generic, so a misconfigured server doesn't leak its state to callers).
        # WARNING because the cause is *ours*: every Google sign-in 401s until GOOGLE_CLIENT_ID is
        # provisioned, and the uniform 401 gives the caller no way to tell us.
        log_event(
            logger,
            logging.WARNING,
            "google_verify_unconfigured",
            EventCategory.OPS,
            "google sign-in rejected: GOOGLE_CLIENT_ID is not configured",
        )
        raise unauthenticated(_INVALID)

    try:
        claims = google_id_token.verify_oauth2_token(raw_id_token, _request, client_id)
    except TransportError as exc:
        # Couldn't fetch Google's signing certs (network blip / outage). Not the caller's fault —
        # a 401 here would tell clients to stop retrying and mislead debugging. (TransportError is
        # a GoogleAuthError subclass, so this must be caught before the generic clause below.)
        # The 503 body is deliberately vague, so this line is the only record of *why*.
        log_event(
            logger,
            logging.WARNING,
            "google_verify_unreachable",
            EventCategory.OPS,
            "google sign-in unavailable: could not reach Google to verify (%s)",
            exc,
        )
        raise service_unavailable("Could not reach Google to verify the token.") from exc
    except (ValueError, GoogleAuthError) as exc:
        # DEBUG: an invalid token is an ordinary, caller-controlled outcome — the volume belongs to
        # them, not in production logs. Locally it answers "why is my test token rejected".
        log_event(
            logger,
            logging.DEBUG,
            "google_verify_failed",
            EventCategory.SECURITY,
            "google token verification failed: %s",
            exc,
        )
        raise unauthenticated(_INVALID) from None

    email = claims.get("email")
    # Google normally sends `email_verified` as a JSON bool, but some tokens carry the string
    # "true"; accept both and reject anything else, so we never mint an account for an email the
    # provider hasn't confirmed.
    email_verified = claims.get("email_verified")
    verified = email_verified is True or email_verified == "true"
    if not email or not verified:
        raise unauthenticated(_INVALID)
    return GoogleProfile(
        email=normalize_email(email),
        name=claims.get("given_name") or None,
        surname=claims.get("family_name") or None,
    )
