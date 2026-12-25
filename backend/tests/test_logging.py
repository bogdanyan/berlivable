"""Observability: JSON rendering, correlation ids, and the access line.

Three properties are worth pinning, and only these:

1. `JsonFormatter` renders whatever a caller passed via `extra=` — which every structured log
   line in the app depends on.
2. One request produces one access line, with the fields an operator needs.
3. **Every** line a request produces carries the *same* `request_id`, and the client is told what
   it was. That is the correlation property; without it the other two are just prettier printing.

Individual `logger.info` texts elsewhere in `app/` are deliberately **not** asserted — pinning them
would turn log wording into an API. The two exceptions live in `test_auth_endpoints.py` and
`test_user_endpoints.py`, where the log *is* the security control.

Log capture is the shared `log_records` fixture (`conftest.py`) — a hand-rolled root handler rather
than `caplog`, for the reasons documented there.
"""

import json
import logging
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.logging import (
    EventCategory,
    JsonFormatter,
    RequestContext,
    _ContextFilter,
    bind_request_context,
    clear_request_context,
    configure_logging,
    log_event,
    set_current_user_id,
)
from app.core.requestlog import REQUEST_ID_HEADER, RequestContextMiddleware
from app.core.security import create_access_token
from app.db.models import User


def _rendered(record: logging.LogRecord) -> dict:
    return json.loads(JsonFormatter().format(record))


def _access_lines(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    return [r for r in records if r.name == "app.core.requestlog"]


# --- formatter --------------------------------------------------------------------------


def test_extra_fields_are_rendered_as_json_fields() -> None:
    """The widening: an `extra=` payload must actually ship, not be dropped to a bare message."""
    record = logging.LogRecord(
        "app.test", logging.INFO, "f.py", 1, "something happened", None, None
    )
    record.event = "custom_event"
    record.point_id = 42

    payload = _rendered(record)

    assert payload["message"] == "something happened"
    assert payload["event"] == "custom_event"
    assert payload["point_id"] == 42
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"


def test_standard_record_attributes_do_not_leak_into_the_payload() -> None:
    """Only the four fixed keys plus genuine extras — not the whole `LogRecord.__dict__`."""
    record = logging.LogRecord("app.test", logging.INFO, "/abs/f.py", 7, "hi", None, None)

    payload = _rendered(record)

    assert set(payload) == {"timestamp", "level", "logger", "message"}
    assert "pathname" not in payload and "lineno" not in payload


def test_unserializable_extra_values_do_not_break_the_log_call() -> None:
    """`extra=` is a free-for-all; a log line must never be the thing that raises."""

    class Opaque:
        def __repr__(self) -> str:
            return "<opaque>"

    record = logging.LogRecord("app.test", logging.INFO, "f.py", 1, "hi", None, None)
    record.thing = Opaque()

    assert _rendered(record)["thing"] == "<opaque>"


def test_logs_are_written_to_stdout() -> None:
    """Twelve-factor: the log *is* the service's output, and one stream beats two.

    Worth pinning because it is not the `StreamHandler` default — a future edit that drops the
    explicit stream would silently split the log across stdout and stderr again.
    """
    root = logging.getLogger()
    previous = list(root.handlers)
    previous_level = root.level
    try:
        configure_logging("INFO")
        (handler,) = root.handlers
        assert isinstance(handler, logging.StreamHandler)
        assert handler.stream is sys.stdout
    finally:
        root.handlers[:] = previous
        root.setLevel(previous_level)


def test_context_filter_attaches_the_active_request_id() -> None:
    bind_request_context("req-abc")
    set_current_user_id(7)
    try:
        record = logging.LogRecord("app.test", logging.INFO, "f.py", 1, "hi", None, None)
        _ContextFilter().filter(record)
        payload = _rendered(record)
    finally:
        clear_request_context()

    assert payload["request_id"] == "req-abc"
    assert payload["user_id"] == 7


def test_context_filter_is_inert_outside_a_request() -> None:
    """Scripts (`make seed`) and startup log through the same handler and must not break."""
    clear_request_context()
    record = logging.LogRecord("app.test", logging.INFO, "f.py", 1, "hi", None, None)

    _ContextFilter().filter(record)

    assert "request_id" not in _rendered(record)


def test_request_context_is_mutated_in_place() -> None:
    """The threadpool contract: a sync dependency's write must reach the middleware's object.

    `set_current_user_id` mutates the instance the middleware holds rather than re-`set()`ting the
    contextvar, because the worker thread runs against a *copy* of the context.
    """
    context = bind_request_context("req-1")
    try:
        set_current_user_id(99)
    finally:
        clear_request_context()

    assert context == RequestContext(request_id="req-1", user_id=99)


# --- correlation id ---------------------------------------------------------------------


@pytest.fixture
def echo_client() -> TestClient:
    """A throwaway app carrying only the middleware, for the cases the real API cannot produce."""
    app = FastAPI()

    @app.get("/echo")
    def echo() -> dict[str, str]:
        logging.getLogger("app.test.route").info("inside the route")
        return {"ok": "yes"}

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("kaboom")

    app.add_middleware(RequestContextMiddleware)
    return TestClient(app, raise_server_exceptions=False)


def test_response_carries_a_generated_request_id(echo_client: TestClient) -> None:
    resp = echo_client.get("/echo")

    request_id = resp.headers[REQUEST_ID_HEADER]
    assert len(request_id) == 32  # uuid4().hex


def test_a_sanitary_client_supplied_id_is_reused(echo_client: TestClient) -> None:
    """So a client can correlate its own logs with the server's."""
    resp = echo_client.get("/echo", headers={REQUEST_ID_HEADER: "client.req-42_A"})

    assert resp.headers[REQUEST_ID_HEADER] == "client.req-42_A"


@pytest.mark.parametrize(
    "hostile",
    [
        "with space",
        "inject\nlevel=CRITICAL",
        'quote"and<angle>',
        "x" * 65,
        "",
    ],
)
def test_a_hostile_client_supplied_id_is_replaced(echo_client: TestClient, hostile: str) -> None:
    """The id reaches every log line, so its shape is bounded rather than trusted."""
    resp = echo_client.get("/echo", headers={REQUEST_ID_HEADER: hostile})

    assert resp.headers[REQUEST_ID_HEADER] != hostile
    assert len(resp.headers[REQUEST_ID_HEADER]) == 32


def test_every_line_of_one_request_shares_its_id(
    echo_client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    """The property the whole step exists for: one grep returns the request's full story."""
    resp = echo_client.get("/echo", headers={REQUEST_ID_HEADER: "trace-me"})

    route_line = next(r for r in log_records if r.name == "app.test.route")
    (access_line,) = _access_lines(log_records)
    assert _rendered(route_line)["request_id"] == "trace-me"
    assert _rendered(access_line)["request_id"] == "trace-me"
    assert resp.headers[REQUEST_ID_HEADER] == "trace-me"


# --- access line ------------------------------------------------------------------------


def test_access_line_carries_the_request_outcome(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    client.get("/api/v1/tags")

    (access_line,) = _access_lines(log_records)
    payload = _rendered(access_line)
    assert payload["method"] == "GET"
    assert payload["path"] == "/api/v1/tags"
    assert payload["route"] == "/tags"  # router-relative template, for aggregation
    assert payload["status"] == 200
    assert payload["level"] == "INFO"
    assert isinstance(payload["duration_ms"], float)
    assert payload["client_ip_hash"]  # hashed, never the address itself
    assert "testclient" not in json.dumps(payload)


def test_access_line_records_the_route_template_not_just_the_path(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    """A per-id path must not become a per-id log dimension.

    The template is router-relative (FastAPI does not write the mount prefix back into the scope);
    the concrete `path` alongside it is the full one.
    """
    client.get("/api/v1/utilities/123456")

    payload = _rendered(_access_lines(log_records)[0])
    assert payload["path"] == "/api/v1/utilities/123456"
    assert payload["route"] == "/utilities/{point_id}"


def test_access_line_for_a_server_error_is_a_warning(
    echo_client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    echo_client.get("/boom")

    (access_line,) = _access_lines(log_records)
    assert access_line.levelno == logging.WARNING
    assert _rendered(access_line)["status"] == 500


def test_health_probes_are_quiet_at_info(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    """The load balancer polls /health constantly; at INFO it must not drown the real traffic."""
    client.get("/health")

    assert _access_lines(log_records) == []


def test_health_probes_are_visible_at_debug(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    logging.getLogger().setLevel(logging.DEBUG)  # `log_records` restores the level on teardown

    client.get("/health")

    (access_line,) = _access_lines(log_records)
    assert access_line.levelno == logging.DEBUG


def test_access_line_names_the_authenticated_caller(
    client: TestClient, db_session: Session, log_records: list[logging.LogRecord]
) -> None:
    """Stamped by the auth dependency, which runs in a worker thread — see the mutation contract."""
    user = User(email=f"{uuid.uuid4().hex}@example.com", username=uuid.uuid4().hex[:12])
    db_session.add(user)
    db_session.flush()
    token = create_access_token(user.id, user.role, user.token_version)

    client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})

    (access_line,) = _access_lines(log_records)
    assert _rendered(access_line)["user_id"] == user.id


def test_access_line_omits_the_caller_when_anonymous(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    client.get("/api/v1/tags")

    assert "user_id" not in _rendered(_access_lines(log_records)[0])


def test_a_request_refused_before_routing_is_still_logged_and_correlated(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    """The middleware is outermost, so the body-size guard's 413 is not an observability hole."""
    resp = client.post("/api/v1/utilities/suggest", content=b"x" * (64 * 1024 + 1))

    assert resp.status_code == 413
    payload = _rendered(_access_lines(log_records)[0])
    assert payload["status"] == 413
    assert payload["request_id"] == resp.headers[REQUEST_ID_HEADER]


# --- domain events ----------------------------------------------------------------------
#
# The queryable half of the log. `event` names *what* happened and `category` names which stream it
# belongs to — a dashboard or a log query keys on the category, so it has to be
# impossible for an event to ship without one, and impossible for *any* line to be unclassified.
# `identity` + `content` together are "what changed", which is the query the split exists for.


def test_log_event_stamps_the_event_and_its_category(
    log_records: list[logging.LogRecord],
) -> None:
    log_event(
        logging.getLogger("app.test"),
        logging.INFO,
        "point_created",
        EventCategory.CONTENT,
        "point created: point_id=%s",
        42,
        point_id=42,
    )

    payload = _rendered(log_records[-1])
    assert payload["event"] == "point_created"
    assert payload["category"] == "content"
    # The identifier is a *field*, not only interpolated text: a query can filter on a field.
    assert payload["point_id"] == 42
    assert payload["message"] == "point created: point_id=42"


def test_every_record_is_classified_even_without_an_event() -> None:
    """A category filter must be a partition, not a sieve.

    SQLAlchemy, uvicorn and any ad-hoc `logger.debug` land in `runtime` rather than in no bucket
    at all, so "not in the categories I asked for" can never quietly mean "forgot to declare one".
    """
    record = logging.LogRecord("sqlalchemy.engine", logging.INFO, "f.py", 1, "SELECT 1", None, None)

    _ContextFilter().filter(record)

    assert _rendered(record)["category"] == "runtime"


def test_the_access_line_is_its_own_category(
    client: TestClient, log_records: list[logging.LogRecord]
) -> None:
    """One per request — the volume every other filter is trying to exclude, so it is separable."""
    client.get("/api/v1/tags")

    payload = _rendered(_access_lines(log_records)[0])
    assert payload["category"] == "request"
    assert "event" not in payload  # traffic, not something that happened to the data


def test_log_event_carries_a_traceback_when_given_one(
    log_records: list[logging.LogRecord],
) -> None:
    """The unhandled-error handler routes through the helper, so `exc_info` must survive it."""
    error = ValueError("boom")
    log_event(
        logging.getLogger("app.test"),
        logging.ERROR,
        "unhandled_error",
        EventCategory.OPS,
        "unhandled application error",
        exc_info=error,
    )

    payload = _rendered(log_records[-1])
    assert payload["category"] == "ops"
    assert "ValueError: boom" in payload["exception"]


def test_every_domain_event_in_the_app_goes_through_log_event() -> None:
    """No bare `extra={"event": ...}` anywhere in `app/`.

    A source walk rather than a runtime assertion because the failure it guards against is a *new*
    call site — one nobody wrote a test for, whose event would then be invisible to every
    category-keyed query and alarm. `app/core/logging.py` is the one legitimate mention.
    """
    root = Path(__file__).resolve().parents[1] / "app"
    offenders = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if path.name != "logging.py" and '"event":' in path.read_text()
    ]

    assert offenders == []


def test_static_service_fields_are_stamped_on_every_record() -> None:
    """Every line, not just domain events — one cloud log group holds many services and deploys."""
    root = logging.getLogger()
    previous, previous_level = list(root.handlers), root.level
    try:
        configure_logging("INFO", service="svc", environment="staging", release="abc123")
        record = logging.LogRecord(
            "sqlalchemy.engine", logging.INFO, "f.py", 1, "SELECT 1", None, None
        )
        _ContextFilter().filter(record)
        payload = _rendered(record)
    finally:
        root.handlers[:] = previous
        root.setLevel(previous_level)

    assert payload["service"] == "svc"
    assert payload["environment"] == "staging"
    assert payload["release"] == "abc123"


def test_a_records_own_field_beats_the_process_default() -> None:
    """`environment` is also an explicit field on the boot line; the default must not clobber it."""
    root = logging.getLogger()
    previous, previous_level = list(root.handlers), root.level
    try:
        configure_logging("INFO", service="svc", environment="staging", release="abc123")
        record = logging.LogRecord("app.test", logging.INFO, "f.py", 1, "hi", None, None)
        record.environment = "local"
        _ContextFilter().filter(record)
        payload = _rendered(record)
    finally:
        root.handlers[:] = previous
        root.setLevel(previous_level)

    assert payload["environment"] == "local"
