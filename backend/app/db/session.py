"""Database engine & session factory.

A single Engine (cached **per database URL** and pooler mode) plus a sessionmaker bound to it.
Nothing is built at import time, and the cache key holds the URL itself, so `get_engine()` always
follows the current `get_settings().database_url`: the ephemeral-test-DB harness — which swaps
`DATABASE_URL` and clears the settings cache before migrating (see `tests/conftest.py`) —
transparently gets its own engine, with no risk of a stale engine pinned to the dev DB.

- Scripts (e.g. the seed) use `session_scope()` (commits on success).
- FastAPI routers use `get_db()` as a dependency (wired in).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, NullPool, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


@lru_cache
def _build_engine(database_url: str, transaction_pooler: bool = False) -> Engine:
    # `hide_parameters`: a failed search would otherwise write the visitor's location to the log.
    if transaction_pooler:
        # The pooler keeps the connections, and gives each transaction any of them. So hold none
        # here, and prepare no statements: the next transaction may land on a server connection
        # that never saw them. `search_path` is a database setting (`alembic/env.py`) for the same
        # reason; nothing may rely on a session-level SET.
        return create_engine(
            database_url,
            poolclass=NullPool,
            connect_args={"prepare_threshold": None},
            hide_parameters=True,
        )
    # pool_pre_ping validates a pooled connection before use, so connections reaped by an
    # idle timeout (e.g. a managed database or a load balancer) reconnect transparently instead of
    # surfacing a stale-socket OperationalError on the first request after an idle period.
    return create_engine(database_url, pool_pre_ping=True, hide_parameters=True)


@lru_cache
def _build_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def get_engine() -> Engine:
    """Return the Engine for the current settings' database (cached per URL and pooler mode)."""
    settings = get_settings()
    return _build_engine(settings.database_url, settings.database_transaction_pooler)


def get_sessionmaker() -> sessionmaker[Session]:
    """Return the session factory bound to the current engine."""
    return _build_sessionmaker(get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a transactional session scope: commit on success, roll back on error."""
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a session, closed after the request.

    Deliberately does not commit: write endpoints must call `session.commit()` themselves,
    otherwise the transaction is rolled back on close. (Reads need no commit.)
    """
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()
