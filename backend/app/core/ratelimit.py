"""In-process token-bucket rate limiting.

Enforces only the **identity-aware** rules the hosting edge cannot express: it cannot decode a JWT,
so it cannot say "20 suggestions per *user* per hour". Volumetric per-IP defense is deliberately not
here — it belongs at the front door, where a flood is absorbed before it costs TLS, an ASGI task,
and a DB connection.

**Shape.** A `dict[(rule, identity)] -> bucket` of token buckets: each holds `limit` tokens,
refills continuously at `limit / per_seconds` per second, and a request consumes one. A bucket is
strictly better than a fixed window here — it admits a short burst (a user attaching three images
fires three presigned-url calls back to back) while still bounding the long-run rate, and it has no
window edge for an attacker to straddle with 2x the limit.

**Accepted limitation:** the state is per *process*, so N tasks admit up to N x the limit. That is
fine for anti-abuse — these are not contractual quotas, and the hard ceilings elsewhere are the
storage lifecycle's 24h staging TTL and max-3-images. It does impose one deployment rule: **one
uvicorn worker per container**, scaling by task count. If exactness is ever needed the
upgrade path is a Postgres counter table (no new infra; these endpoints are low-frequency) before
reaching for Redis.

Rules attach to routes through the `rate_limit(...)` dependency factory, mirroring
`require_min_role` in `app.core.deps`. Two callers cannot: `/auth/login` (its identity is the
request *body's* email, which a dependency cannot see) and `POST /users` (elevated roles are
exempt), so those call `enforce` inline.
"""

import hashlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Annotated, Literal, NamedTuple

from fastapi import Depends, Request

from app.core.config import get_settings
from app.core.deps import ROLE_RANK, get_current_user
from app.core.errors import rate_limited
from app.core.logging import EventCategory, log_event
from app.db.models import User, UserRole

logger = logging.getLogger(__name__)

# rule name -> (limit setting, window setting) on `Settings`. Spelled out rather than derived by
# convention so a renamed setting fails a test here instead of at runtime on a live route.
RULE_SETTINGS: dict[str, tuple[str, str]] = {
    "login_email": ("rate_limit_login_email_limit", "rate_limit_login_email_window_seconds"),
    "login_ip": ("rate_limit_login_ip_limit", "rate_limit_login_ip_window_seconds"),
    "google_ip": ("rate_limit_google_ip_limit", "rate_limit_google_ip_window_seconds"),
    "register_ip": ("rate_limit_register_ip_limit", "rate_limit_register_ip_window_seconds"),
    "change_password": (
        "rate_limit_change_password_limit",
        "rate_limit_change_password_window_seconds",
    ),
    "presigned_url": ("rate_limit_presigned_url_limit", "rate_limit_presigned_url_window_seconds"),
    "suggest": ("rate_limit_suggest_limit", "rate_limit_suggest_window_seconds"),
    "vote": ("rate_limit_vote_limit", "rate_limit_vote_window_seconds"),
    # Both search routes share this one bucket per IP — they answer the same corpus, so
    # budgeting them separately would only mean twice the traffic for the same map.
    "search_ip": ("rate_limit_search_ip_limit", "rate_limit_search_ip_window_seconds"),
}

# Hard cap on the table, enforced by LRU eviction — **not** a hint. Identity cardinality is
# attacker-controlled (any string that reaches `enforce` mints a bucket), so a size-triggered sweep
# of idle entries is not a bound: under a flood of fresh identities nothing is ever idle and the
# table grows until the process dies. Evicting the least-recently-touched entry is O(1) and bounds
# memory at ~320 B/entry — measured with `tracemalloc`, so ≈ 3 MiB at this cap.
#
# `OrderedDict` (C-implemented) rather than a plain dict for `move_to_end`/`popitem(last=False)`.
# Measured cost of the ordering: ~25 ns per request out of `enforce`'s ~1.2 µs, itself ~0.1% of a
# request that does a DB round trip — the sha256 of the identity costs an order of magnitude more.
#
# The trade-off, accepted deliberately: at capacity, a throttled identity can be evicted early,
# which resets its limit. Reaching that requires minting `_MAX_ENTRIES` distinct identities, and
# per-IP rules are enforced *before* per-identity ones precisely so one host cannot — a distributed
# attempt is volumetric, which is the edge's job.
_MAX_ENTRIES = 10_000


class _Bucket(NamedTuple):
    tokens: float
    last_refill: float
    # True once a refusal has been logged, cleared by the next allowed request: one WARNING per
    # throttling episode instead of one per refused request, so log volume does not scale with the
    # flood the limiter exists to absorb.
    notified: bool = False


# Guards `_buckets`. Every route in this app is a sync `def`, so Starlette runs it in the anyio
# worker threadpool: the read-modify-write below genuinely executes concurrently, and CPython can
# switch threads between its bytecodes. Unsynchronized, two threads both read `tokens=1`, both
# consume, and both store 0 — one request got in for free. The critical section is a lookup, two
# float ops, a store and at most one `popitem` (no I/O, no logging, no raising), so it is a few
# hundred nanoseconds against a request that already spends milliseconds in the DB.
_lock = threading.Lock()
# Ordered by recency of use: `move_to_end` on touch makes the first item the eviction candidate.
_buckets: OrderedDict[tuple[str, str], _Bucket] = OrderedDict()


def _limits_for(rule: str) -> tuple[int, int]:
    """Resolve `(limit, per_seconds)` for a rule. Read at call time — never at import."""
    limit_attr, window_attr = RULE_SETTINGS[rule]
    settings = get_settings()
    return getattr(settings, limit_attr), getattr(settings, window_attr)


def _store(key: tuple[str, str], bucket: _Bucket) -> None:
    """Write a bucket as the most recently used, evicting the oldest if over cap. Holds `_lock`."""
    _buckets[key] = bucket
    _buckets.move_to_end(key)
    while len(_buckets) > _MAX_ENTRIES:
        _buckets.popitem(last=False)


def check(
    rule: str,
    identity: str,
    limit: int,
    per_seconds: float,
    *,
    now: float | None = None,
) -> float | None:
    """Consume one token for `(rule, identity)`.

    Returns `None` when the request is allowed, or the number of seconds until the next token is
    available when it is refused. `now` injects the clock for tests.
    """
    if limit <= 0 or per_seconds <= 0:  # a misconfigured rule must not silently block everything
        return None

    moment = time.monotonic() if now is None else now
    key = (rule, identity)
    refill_rate = limit / per_seconds

    with _lock:
        tokens, last_refill, notified = _buckets.get(key, _Bucket(float(limit), moment))
        # Elapsed is clamped at 0: a caller-supplied clock can go backwards, and monotonic()
        # cannot, so a negative would only ever be a test artifact — but it must not drain tokens.
        elapsed = max(0.0, moment - last_refill)
        tokens = min(float(limit), tokens + elapsed * refill_rate)

        if tokens < 1.0:
            _store(key, _Bucket(tokens, moment, notified))
            return (1.0 - tokens) / refill_rate

        # Allowed: the episode (if any) is over, so the next refusal logs again.
        _store(key, _Bucket(tokens - 1.0, moment, False))
        return None


def _claim_notification(rule: str, identity: str) -> bool:
    """Return True if this refusal is the first of its episode, marking it as reported.

    Separate from `check` so its return stays the simple "allowed / retry after" contract. A second
    lock acquisition costs a few hundred nanoseconds and only happens on the refused path.
    """
    key = (rule, identity)
    with _lock:
        bucket = _buckets.get(key)
        if bucket is None or bucket.notified:
            return False
        _buckets[key] = bucket._replace(notified=True)
        return True


def enforce(rule: str, identity: str) -> None:
    """Apply a configured rule, raising `429 RATE_LIMITED` when it refuses.

    The bucket is keyed on the **hash**, not the raw identity: `identity` is caller-controlled text
    (a login body's email), so keying on it verbatim would let a caller choose how much memory each
    of their requests costs. The hash also keeps raw addresses out of the process's memory, and
    matches the tag used in the log line below.

    Only the *first* refusal of an episode is logged, at WARNING with that hash — the raw value is
    an email address or an IP, and neither belongs in a log line.
    """
    if not get_settings().rate_limit_enabled:
        return

    identity_hash = hash_identity(identity)
    limit, per_seconds = _limits_for(rule)
    retry_after = check(rule, identity_hash, limit, per_seconds)
    if retry_after is None:
        return

    if not _claim_notification(rule, identity_hash):
        raise rate_limited(retry_after)  # already reported this episode; stay quiet

    # The rule and hash go in the *message*, not only in `extra`: `JsonFormatter` (which will widen
    # it) renders `message` alone, so an extras-only line would ship as a contextless
    # "rate limit exceeded". The structured fields are passed too, for when it does render them.
    log_event(
        logger,
        logging.WARNING,
        "rate_limit_exceeded",
        EventCategory.SECURITY,
        "rate limit exceeded: rule=%s identity=%s limit=%s/%ss",
        rule,
        identity_hash,
        limit,
        per_seconds,
        rule=rule,
        identity_hash=identity_hash,
        limit=limit,
        window_seconds=per_seconds,
    )
    raise rate_limited(retry_after)


def hash_identity(identity: str) -> str:
    """A short, stable, non-reversible tag for logs — enough to correlate, never to identify.

    Public: it is the house rule for *every* pre-authentication identity that reaches a
    log line (an email on a failed login, a client IP on the access line), not just this module's
    bucket keys. Sharing one function is what lets those lines join on a single tag.
    """
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]


def client_ip(request: Request) -> str:
    """The caller's IP.

    Behind a load balancer this stays correct without an app change: uvicorn's
    `--forwarded-allow-ips` rewrites the ASGI scope's client from `X-Forwarded-For` before the app
    ever sees it. Without that flag every request would appear to come from the balancer and all
    per-IP buckets would collapse into one — so a deployment behind a proxy must set it.
    """
    return request.client.host if request.client else "unknown"


def is_exempt(user: User | None) -> bool:
    """Whether a caller outranks the limits aimed at ordinary contributors.

    MODERATOR/ADMIN work *is* bulk work — curating points, provisioning a moderator team — so a
    limit sized for one person's honest contribution rate would throttle the staff mid-task. The
    protection against a rogue moderator is the role grant itself, not a token bucket.
    """
    return user is not None and ROLE_RANK[user.role] >= ROLE_RANK[UserRole.MODERATOR]


def rate_limit(
    rule: str,
    key: Literal["ip", "user"] = "ip",
    *,
    exempt_elevated: bool = False,
) -> Callable[..., None]:
    """Build a route dependency enforcing `rule`, keyed on the client IP or the caller's id.

    `key="user"` depends on `get_current_user`, so it only fits an authenticated route — and
    FastAPI's dependency cache means the guard shares the route's own user lookup rather than
    repeating it. `exempt_elevated` skips the rule for MODERATOR/ADMIN (see `is_exempt`); it
    implies a user lookup, so it is only meaningful with `key="user"`.
    """
    if rule not in RULE_SETTINGS:  # fail at import of the router, not on a live request
        raise ValueError(f"unknown rate-limit rule: {rule}")
    if exempt_elevated and key != "user":
        raise ValueError("exempt_elevated requires key='user'")

    if key == "ip":

        def _guard_ip(request: Request) -> None:
            enforce(rule, client_ip(request))

        return _guard_ip

    def _guard_user(user: Annotated[User, Depends(get_current_user)]) -> None:
        if exempt_elevated and is_exempt(user):
            return
        enforce(rule, str(user.id))

    return _guard_user


def reset() -> None:
    """Drop all bucket state (tests; never called by the application)."""
    with _lock:
        _buckets.clear()
