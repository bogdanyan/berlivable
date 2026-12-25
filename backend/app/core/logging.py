"""Structured JSON logging + per-request correlation.

Installs a stdlib logging formatter that emits one JSON object per line, so logs are
machine-parseable in local docker output and in cloud log aggregation. Pure stdlib — no extra
dependency.

Three things happen here:

- **`JsonFormatter`** renders `message` *and* every non-standard attribute a caller passed via
  `extra={...}` as a top-level JSON field. Rendering `message` alone would silently
  drop the structured payloads other modules pass.
- **`RequestContext`** carries the correlation id (and the resolved caller) for the request in
  flight, in a `ContextVar`. `app.core.requestlog` binds it; `app.core.deps` stamps the user onto
  it.
- **`_ContextFilter`** copies that context onto every record, so *any* logger — a router,
  `errors.py`, `ratelimit.py`, SQLAlchemy — is correlated without being aware of it.

⚠️ **`RequestContext` is mutated, never re-`set()`.** Every route in this app is a sync `def`, so
Starlette runs it (and its dependencies) in the anyio worker threadpool, which *copies* the
context: a `ContextVar.set` inside a dependency would be invisible to the middleware that resumes
afterwards. The copy shares the *object*, so mutating the one instance is what makes `user_id`
visible to both sides.
"""

import json
import logging
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

# Attributes every `LogRecord` carries. Anything outside this set arrived through `extra=` (or
# `logging.makeLogRecord`) and is caller-supplied structure worth rendering. Spelled out rather
# than diffed against a probe record so a new stdlib attribute cannot silently start leaking into
# the payload.
_RESERVED_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class EventCategory(StrEnum):
    """What kind of thing a log line records — the axis a query or an alarm filters on.

    **Every** record carries one: `_ContextFilter` stamps `RUNTIME` on anything that did not
    declare its own, so "no category" never means "unclassified". The split is by *how often it
    fires and what it means*, not by module — grouping by module would just be the `logger` field
    again.

    - `REQUEST` — the access line, one per request. The volume, and the only reason the rest of the
      stream needs filtering at all.
    - `SESSION` — someone arrived or left: sign-in, sign-out, a session that timed out. Common and
      routine; nothing about the system changed.
    - `SECURITY` — something was refused: a bad password, a failed CSRF check, a throttled caller.
      Rare, and a *rate* of it is the signal.
    - `IDENTITY` — an account or an authorization **changed**: provisioned, password rotated, role
      granted. Rare and consequential — `role_changed` is the first line to look for after an
      incident.
    - `CONTENT` — the map's data **changed**, plus the upload grants feeding it: suggestions
      queued, merged, decided.
    - `OPS` — internal conditions nobody asked for: reclaimed storage, a stranded payload, a crash,
      a dependency that is misconfigured or unreachable. Should normally be empty.
    - `RUNTIME` — the default for everything that is not a domain event: uvicorn's startup lines,
      SQLAlchemy statements, ad-hoc debug logging.

    The two that answer "what changed" are `IDENTITY` and `CONTENT`, and that is the point of
    splitting them out of one audit bucket: they are the rare, consequential half, and mixing them
    with the sign-in stream meant the interesting query drowned in the common one.
    """

    REQUEST = "request"
    SESSION = "session"
    SECURITY = "security"
    IDENTITY = "identity"
    CONTENT = "content"
    OPS = "ops"
    RUNTIME = "runtime"


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    category: EventCategory,
    message: str,
    *args: object,
    exc_info: BaseException | bool | None = None,
    **fields: object,
) -> None:
    """Emit a named domain event: `message % args` for humans, `fields` for queries.

    The **one** way an `event` is logged, so `event` and `category` cannot come apart — a dashboard
    or a log query keyed on `category` would otherwise silently stop seeing an event
    somebody added with a bare `extra={"event": ...}`. `test_logging` walks the app's sources to
    keep that true.

    `fields` land as top-level JSON keys, so put the *identifiers* there (`point_id=`, not only an
    interpolated message): a query can filter and aggregate on a field, but only regex a message.
    """
    logger.log(
        level,
        message,
        *args,
        exc_info=exc_info,
        extra={"event": event, "category": category.value, **fields},
    )


@dataclass
class RequestContext:
    """Correlation state for the request in flight.

    `user_id` starts unset and is filled in by the auth dependencies once a token resolves — see
    the module docstring for why this is a mutable object rather than a re-`set()` contextvar.
    """

    request_id: str
    user_id: int | None = None


_request_context: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)


def current_context() -> RequestContext | None:
    """The active request's context, or `None` outside a request (scripts, startup, tests)."""
    return _request_context.get()


def bind_request_context(request_id: str) -> RequestContext:
    """Start a new request context. Returns it so the caller can reset the token in a `finally`."""
    context = RequestContext(request_id=request_id)
    _request_context.set(context)
    return context


def clear_request_context() -> None:
    """Drop the active context (the middleware's `finally`; also used by tests)."""
    _request_context.set(None)


def set_current_user_id(user_id: int) -> None:
    """Stamp the resolved caller onto the active context, if there is one.

    A no-op outside a request, so the auth dependencies stay usable from a script or a unit test
    that never went through the middleware.
    """
    context = _request_context.get()
    if context is not None:
        context.user_id = user_id


# Service identity, filled in by `configure_logging`. One log group can carry more than one
# service and more than one deploy of it, so a query needs these to say *whose* line it is.
_STATIC_FIELDS: dict[str, str] = {}


class _ContextFilter(logging.Filter):
    """Attach the service identity and the active request's correlation fields to every record.

    A filter rather than a formatter concern: the fields then also reach any *other* handler an
    operator attaches, and they show up as real record attributes.

    The static fields go on here — rather than being passed at each call site — so they reach
    *every* logger including uvicorn's and SQLAlchemy's. They are never allowed to overwrite a
    field the caller set: a log line's own `service=` beats the process default, which matters the
    day something logs on behalf of another component.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in _STATIC_FIELDS.items():
            if not hasattr(record, key):
                setattr(record, key, value)
        # Every line is classified, so a category filter is a partition rather than a sieve: a
        # query for one stream cannot silently miss a line that simply forgot to declare itself.
        if not hasattr(record, "category"):
            record.category = EventCategory.RUNTIME.value
        context = _request_context.get()
        if context is not None:
            record.request_id = context.request_id
            if context.user_id is not None:
                record.user_id = context.user_id
        return True


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON objects, including any `extra=` fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED_ATTRS or key in payload or key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        # `default=str` because `extra=` is a free-for-all: an enum, a UUID or a datetime slipped
        # into it must not turn a log call into an unhandled TypeError mid-request.
        return json.dumps(payload, default=str)


def configure_logging(
    level: str = "INFO",
    *,
    log_sql: bool = False,
    service: str = "berlivable-api",
    environment: str = "local",
    release: str = "dev",
) -> None:
    """Configure the root logger to emit correlated JSON lines at the given level.

    `log_sql` echoes every SQLAlchemy statement (local debugging — see backend/CLAUDE.md); it is a
    separate knob because it is far too loud to reach by lowering `LOG_LEVEL` to DEBUG.

    `service`/`environment`/`release` are stamped onto **every** record by `_ContextFilter`. They
    cost nothing locally and are what makes a shared cloud log group queryable: without them,
    staging and production lines are indistinguishable inside one query, and no result can be
    attributed to the deploy that produced it.

    Uvicorn's loggers are re-pointed at this handler, so a container emits **one** format. Uvicorn
    configures its own plain-text logging before it imports the app, which is why undoing it here
    works:

    - `uvicorn.access` is silenced outright — `app.core.requestlog` already emits a richer,
      structured line for the same event, and uvicorn's carries no correlation id.
    - the `uvicorn` logger (which owns the handler its `uvicorn.error` child propagates *to*)
      loses that handler, so startup, shutdown and protocol-error lines render as JSON here.

    Everything goes to **stdout**, not the `StreamHandler` default of stderr: a service's log *is*
    its output (twelve-factor), and consolidating the whole stream is only possible because the
    uvicorn re-pointing above leaves nothing writing anywhere else — uvicorn otherwise splits its
    access log to stdout and everything else to stderr. Practically it means `make run | jq` works
    without redirecting, and a `print()` sneaking into the app is visible as the anomaly it is.
    """
    _STATIC_FIELDS.clear()
    _STATIC_FIELDS.update(service=service, environment=environment, release=release)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(_ContextFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    logging.getLogger("sqlalchemy.engine").setLevel(logging.INFO if log_sql else logging.WARNING)

    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False

    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
