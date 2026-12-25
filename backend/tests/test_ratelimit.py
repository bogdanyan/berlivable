"""Rate-limiting tests.

Two halves: the token bucket itself, driven with an **injected clock** so no test sleeps, and the
wiring — that each rule is attached to the right route, keyed on the right identity, and answers
the envelope with a `Retry-After`.

The buckets are module-level state; `conftest.py`'s autouse `_reset_rate_limits` clears them
around every test, so a test may exhaust one freely.
"""

import logging
import threading
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import ratelimit
from app.core.config import Settings, get_settings
from app.core.errors import APIError
from app.core.logging import JsonFormatter
from app.core.passwords import hash_password
from app.core.security import create_access_token
from app.db.models import Cluster, User, UserRole

LOGIN = "/api/v1/auth/login"
USERS = "/api/v1/users"
PRESIGN_URL = "/api/v1/uploads/presigned-url"
SUGGEST = "/api/v1/utilities/suggest"
SEARCH = "/api/v1/utilities/search"
SEARCH_CLUSTERS = "/api/v1/utilities/search/clusters"

PASSWORD = "a-strong-password"


def _make_user(
    db: Session,
    *,
    role: UserRole = UserRole.USER,
    email: str | None = None,
) -> User:
    user = User(
        email=email or f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    db.flush()
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(user.id, user.role, user.token_version)
    return {"Authorization": f"Bearer {token}"}


def _signup(email: str) -> dict:
    return {"email": email, "password": PASSWORD, "name": "New", "surname": "Bie"}


@pytest.fixture
def ratelimit_logs(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[logging.LogRecord]]:
    """The limiter's own log records.

    A handler on the module's logger rather than `caplog`, because two things in this suite break
    the usual route: `configure_logging` clears the root handlers when the app is imported
    (removing pytest's), and Alembic's `fileConfig` — run by the ephemeral-DB fixture — sets
    `disabled=True` on every logger that already exists. Both are harness artifacts; neither
    happens in the running service, where migrations are a separate process.
    """
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]

    logger = logging.getLogger("app.core.ratelimit")
    monkeypatch.setattr(logger, "disabled", False)
    logger.addHandler(handler)
    try:
        yield records
    finally:
        logger.removeHandler(handler)


@pytest.fixture
def limits() -> Settings:
    """The live (cached) Settings object, safe to retune per test.

    `get_settings` is `lru_cache`d, so every caller shares this instance; `monkeypatch.setattr`
    restores the original value on teardown. Retuning a limit down to 1-2 keeps the endpoint tests
    at a couple of requests instead of 60.
    """
    return get_settings()


# --- the token bucket ------------------------------------------------------------------


def test_bucket_admits_exactly_the_limit_then_refuses() -> None:
    allowed = [ratelimit.check("r", "id", 3, 60.0, now=100.0) for _ in range(3)]
    assert allowed == [None, None, None]

    retry_after = ratelimit.check("r", "id", 3, 60.0, now=100.0)
    assert retry_after == pytest.approx(20.0)  # one token refills every 60/3 seconds


def test_bucket_refills_continuously() -> None:
    for _ in range(3):
        ratelimit.check("r", "id", 3, 60.0, now=100.0)
    assert ratelimit.check("r", "id", 3, 60.0, now=100.0) is not None

    # Exactly one token's worth of time later, exactly one more request gets in.
    assert ratelimit.check("r", "id", 3, 60.0, now=120.0) is None
    assert ratelimit.check("r", "id", 3, 60.0, now=120.0) is not None


def test_bucket_never_refills_past_the_limit() -> None:
    ratelimit.check("r", "id", 2, 60.0, now=0.0)
    # An hour idle on a 60s window must not bank 60 requests' worth of burst.
    assert [ratelimit.check("r", "id", 2, 60.0, now=3600.0) for _ in range(3)] == [
        None,
        None,
        pytest.approx(30.0),
    ]


def test_buckets_are_independent_per_identity_and_per_rule() -> None:
    assert ratelimit.check("r", "a", 1, 60.0, now=0.0) is None
    assert ratelimit.check("r", "a", 1, 60.0, now=0.0) is not None
    assert ratelimit.check("r", "b", 1, 60.0, now=0.0) is None  # other identity, own bucket
    assert ratelimit.check("other", "a", 1, 60.0, now=0.0) is None  # other rule, own bucket


def test_backwards_clock_does_not_drain_tokens() -> None:
    assert ratelimit.check("r", "id", 2, 60.0, now=100.0) is None
    assert ratelimit.check("r", "id", 2, 60.0, now=50.0) is None
    assert ratelimit.check("r", "id", 2, 60.0, now=50.0) is not None


def test_misconfigured_rule_does_not_block_everything() -> None:
    assert all(ratelimit.check("r", "id", 0, 60.0, now=0.0) is None for _ in range(5))
    assert all(ratelimit.check("r", "id", 5, 0.0, now=0.0) is None for _ in range(5))


def test_table_is_hard_capped_by_lru_eviction() -> None:
    """Identity cardinality is attacker-controlled, so the cap must be a real bound.

    Every identity here stays mid-window — nothing is ever idle enough to expire — which is exactly
    the flood shape that an idle-only sweep would fail to contain.
    """
    for index in range(ratelimit._MAX_ENTRIES + 500):
        ratelimit.check("r", f"id{index}", 1, 3600.0, now=float(index))

    assert len(ratelimit._buckets) == ratelimit._MAX_ENTRIES
    assert ("r", "id0") not in ratelimit._buckets  # oldest touched, evicted first
    assert ("r", f"id{ratelimit._MAX_ENTRIES + 499}") in ratelimit._buckets


def test_touching_a_bucket_protects_it_from_eviction() -> None:
    ratelimit.check("r", "keeper", 5, 3600.0, now=0.0)
    for index in range(ratelimit._MAX_ENTRIES - 1):
        ratelimit.check("r", f"id{index}", 1, 3600.0, now=float(index))
    ratelimit.check("r", "keeper", 5, 3600.0, now=1.0)  # re-touched: moves to the fresh end

    for index in range(ratelimit._MAX_ENTRIES - 1, ratelimit._MAX_ENTRIES + 200):
        ratelimit.check("r", f"id{index}", 1, 3600.0, now=float(index))

    assert len(ratelimit._buckets) == ratelimit._MAX_ENTRIES
    assert ("r", "keeper") in ratelimit._buckets


def test_reset_clears_state() -> None:
    ratelimit.check("r", "id", 1, 60.0, now=0.0)
    assert ratelimit._buckets
    ratelimit.reset()
    assert not ratelimit._buckets


def test_concurrent_checks_admit_exactly_the_limit() -> None:
    """The property the lock exists for: no over-admission under real thread interleaving.

    Sync routes run in Starlette's threadpool, so this is exactly how the limiter is called. The
    bucket update is a read-modify-write; unsynchronized, threads racing on one identity would each
    read the same token count and all get in.
    """
    limit, threads_count = 5, 20
    results: list[float | None] = []
    results_lock = threading.Lock()
    start = threading.Barrier(threads_count)

    def worker() -> None:
        start.wait()  # maximize the overlap
        outcome = ratelimit.check("r", "shared", limit, 60.0, now=0.0)
        with results_lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(1 for outcome in results if outcome is None) == limit


def test_every_rule_resolves_to_real_settings() -> None:
    settings = get_settings()
    for rule, (limit_attr, window_attr) in ratelimit.RULE_SETTINGS.items():
        assert isinstance(getattr(settings, limit_attr), int), rule
        assert isinstance(getattr(settings, window_attr), int), rule
        assert ratelimit._limits_for(rule) == (
            getattr(settings, limit_attr),
            getattr(settings, window_attr),
        )


def test_unknown_rule_fails_at_dependency_construction() -> None:
    with pytest.raises(ValueError, match="unknown rate-limit rule"):
        ratelimit.rate_limit("no_such_rule")


def test_enforce_is_disabled_by_the_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", False)
    monkeypatch.setattr(get_settings(), "rate_limit_vote_limit", 1)
    for _ in range(10):
        ratelimit.enforce("vote", "someone")  # no raise


def test_enforce_logs_a_hashed_identity(
    monkeypatch: pytest.MonkeyPatch, ratelimit_logs: list[logging.LogRecord]
) -> None:
    """A throttle event must be diagnosable without leaking the identity into the log."""
    monkeypatch.setattr(get_settings(), "rate_limit_login_email_limit", 1)
    email = "victim@example.com"

    ratelimit.enforce("login_email", email)  # consumes the single token
    with pytest.raises(APIError) as exc_info:
        ratelimit.enforce("login_email", email)

    assert exc_info.value.status_code == 429
    (record,) = ratelimit_logs
    assert record.levelno == logging.WARNING
    # What actually ships: the rendered line carries the hash and no trace of the raw identity.
    rendered = JsonFormatter().format(record)
    assert ratelimit.hash_identity(email) in rendered
    assert email not in rendered
    assert record.identity_hash == ratelimit.hash_identity(email)  # structured, for log queries


def test_a_throttling_episode_logs_once_not_once_per_request(
    monkeypatch: pytest.MonkeyPatch, ratelimit_logs: list[logging.LogRecord]
) -> None:
    """Log volume must not scale with the flood the limiter is absorbing."""
    monkeypatch.setattr(get_settings(), "rate_limit_login_email_limit", 1)
    email = "victim@example.com"

    ratelimit.enforce("login_email", email)  # consumes the token
    for _ in range(50):
        with pytest.raises(APIError):
            ratelimit.enforce("login_email", email)

    assert len(ratelimit_logs) == 1  # one WARNING for the whole episode

    # An allowed request closes the episode, so the next refusal is reported again.
    ratelimit.reset()
    ratelimit.enforce("login_email", email)
    with pytest.raises(APIError):
        ratelimit.enforce("login_email", email)
    assert len(ratelimit_logs) == 2


def test_buckets_are_keyed_on_the_hash_not_the_raw_identity() -> None:
    """`identity` is caller-controlled text; keying on it verbatim would let a caller pick how much
    memory each request costs, and would hold raw email addresses in process memory."""
    email = "a" * 200 + "@example.com"
    ratelimit.enforce("login_email", email)

    (key,) = ratelimit._buckets
    assert key == ("login_email", ratelimit.hash_identity(email))
    assert email not in key[1]


# --- wiring: the rules on the real routes ----------------------------------------------


def test_login_limit_is_per_email_not_per_connection(
    client, db_session: Session, limits: Settings
) -> None:
    """The credential-stuffing rule: the bucket follows the email in the body, so hammering one
    account is throttled while other accounts on the same connection are unaffected."""
    victim = _make_user(db_session, email="victim@example.com")
    other = _make_user(db_session, email="bystander@example.com")

    for _ in range(limits.rate_limit_login_email_limit):
        resp = client.post(LOGIN, json={"email": victim.email, "password": "wrong"})
        assert resp.status_code == 401

    resp = client.post(LOGIN, json={"email": victim.email, "password": PASSWORD})
    assert resp.status_code == 429
    assert resp.json() == {
        "error": {"code": "RATE_LIMITED", "message": "Too many requests. Please try again later."}
    }
    assert 0 < int(resp.headers["Retry-After"]) <= limits.rate_limit_login_email_window_seconds

    # Same client, different email: its own bucket, so a real login still works.
    assert client.post(LOGIN, json={"email": other.email, "password": PASSWORD}).status_code == 200


def test_over_long_login_input_mints_no_bucket(client, limits: Settings) -> None:
    """The length bounds run before either rule, so unvalidated body text never becomes a key.

    Without this ordering every request — including one already refused — would add a bucket keyed
    on caller-chosen data, which is a memory-growth path an attacker controls.
    """
    resp = client.post(LOGIN, json={"email": "x" * 5000 + "@example.com", "password": "y" * 5000})

    assert resp.status_code == 401
    assert not ratelimit._buckets


def test_a_throttled_host_stops_minting_email_buckets(
    client, limits: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The per-IP rule is enforced first, so once it refuses, further attempts allocate nothing."""
    monkeypatch.setattr(limits, "rate_limit_login_ip_limit", 2)

    for index in range(2):
        client.post(LOGIN, json={"email": f"probe{index}@example.com", "password": "x"})
    size_when_throttled = len(ratelimit._buckets)

    for index in range(2, 40):  # every one a fresh, never-seen email
        assert (
            client.post(LOGIN, json={"email": f"probe{index}@x.com", "password": "x"}).status_code
            == 429
        )

    assert len(ratelimit._buckets) == size_when_throttled


def test_login_is_also_limited_per_ip(
    client, db_session: Session, limits: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reverse shape: many accounts probed from one host, which the per-email rule can't see."""
    monkeypatch.setattr(limits, "rate_limit_login_ip_limit", 2)

    for index in range(2):
        resp = client.post(LOGIN, json={"email": f"probe{index}@example.com", "password": "x"})
        assert resp.status_code == 401

    resp = client.post(LOGIN, json={"email": "probe2@example.com", "password": "x"})
    assert resp.status_code == 429


def test_registration_is_limited_per_ip(client, limits: Settings) -> None:
    for index in range(limits.rate_limit_register_ip_limit):
        resp = client.post(USERS, json=_signup(f"signup{index}@example.com"))
        assert resp.status_code == 201, resp.text

    resp = client.post(USERS, json=_signup("one-too-many@example.com"))
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "RATE_LIMITED"


def test_admin_is_exempt_from_the_registration_limit(
    client, db_session: Session, limits: Settings
) -> None:
    """`POST /users` is also how an ADMIN provisions moderators — a whole team from one office IP
    must not trip a limit aimed at anonymous signup floods."""
    admin = _make_user(db_session, role=UserRole.ADMIN)
    headers = _bearer(admin)

    for index in range(limits.rate_limit_register_ip_limit + 3):
        body = _signup(f"mod{index}@example.com") | {"role": "MODERATOR"}
        resp = client.post(USERS, json=body, headers=headers)
        assert resp.status_code == 201, resp.text

    # The exemption is the caller's role, not the IP: an anonymous signup from here still counts.
    assert client.post(USERS, json=_signup("anon@example.com")).status_code == 201


def test_user_keyed_rule_follows_the_token_not_the_connection(
    client, db_session: Session, limits: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "rate_limit_presigned_url_limit", 1)
    first = _make_user(db_session)
    second = _make_user(db_session)
    body = {"file_type": "IMAGE", "file_name": "photo.jpg"}

    assert client.post(PRESIGN_URL, json=body, headers=_bearer(first)).status_code == 200
    assert client.post(PRESIGN_URL, json=body, headers=_bearer(first)).status_code == 429
    # Same connection, different JWT: an independent bucket.
    assert client.post(PRESIGN_URL, json=body, headers=_bearer(second)).status_code == 200


def test_moderator_is_exempt_from_the_suggest_limit(
    client, seeded_db: Session, limits: Settings, monkeypatch: pytest.MonkeyPatch, minio_bucket: str
) -> None:
    """`/utilities/suggest` is the only write path for point data and a moderator's submissions
    auto-merge, so a curation session must not be throttled by a contributor-sized limit."""
    monkeypatch.setattr(limits, "rate_limit_suggest_limit", 1)
    cluster_id = seeded_db.scalars(select(Cluster.id)).first()
    moderator = _make_user(seeded_db, role=UserRole.MODERATOR)
    contributor = _make_user(seeded_db)

    def _create(name: str) -> dict:
        return {
            "suggestion_type": "CREATE_POINT",
            "suggested_data": {
                "name": name,
                "cluster_id": cluster_id,
                "coordinates": [13.405, 52.52],
                "tags": [{"name": "drinking_water"}],
            },
        }

    for index in range(4):
        resp = client.post(SUGGEST, json=_create(f"Mod point {index}"), headers=_bearer(moderator))
        assert resp.status_code == 201, resp.text

    # An ordinary contributor is still bounded on the same route.
    assert client.post(SUGGEST, json=_create("Ok"), headers=_bearer(contributor)).status_code == 202
    assert client.post(SUGGEST, json=_create("No"), headers=_bearer(contributor)).status_code == 429


def test_both_search_routes_share_one_bucket_per_ip(
    client, seeded_db: Session, limits: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both search routes share one budget.

    One rule name means one bucket, which is the intent — the two routes answer the same corpus,
    so budgeting them separately would just mean twice the traffic for the same map.
    """
    monkeypatch.setattr(limits, "rate_limit_search_ip_limit", 2)
    bbox = {"spatial_filter": {"bbox": [13.3, 52.4, 13.5, 52.6]}}

    assert client.post(SEARCH, json={}).status_code == 200
    assert client.post(SEARCH_CLUSTERS, json=bbox).status_code == 200

    throttled = client.post(SEARCH, json={})
    assert throttled.status_code == 429
    assert int(throttled.headers["Retry-After"]) >= 0
    assert client.post(SEARCH_CLUSTERS, json=bbox).status_code == 429


def test_kill_switch_disables_the_route_limits(
    client, db_session: Session, limits: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "rate_limit_enabled", False)
    victim = _make_user(db_session, email="victim@example.com")

    for _ in range(limits.rate_limit_login_email_limit + 3):
        resp = client.post(LOGIN, json={"email": victim.email, "password": "wrong"})
        assert resp.status_code == 401  # never 429
