"""Test fixtures.

The `db_connection` fixture provisions an **ephemeral test database**: it creates a
fresh `<db>_test` database, runs Alembic migrations against it (which enable PostGIS),
yields a connection wrapped in a rolled-back transaction, and drops the database on
teardown. Requires a running Postgres (locally: `make up`; in CI: the service container).
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings


def _swap_database(url: str, new_db: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{new_db}"))


def _psycopg_dsn(sqlalchemy_url: str) -> str:
    # psycopg.connect wants a libpq DSN, not the SQLAlchemy "+psycopg" dialect URL.
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://")


@contextmanager
def migrated_database(suffix: str, *, preinstall_postgis: bool = False) -> Iterator[str]:
    """A fresh, migrated `<db>_<suffix>` database that the settings point at, dropped on exit.

    The migrations put PostGIS into the schema `extensions`. `preinstall_postgis` installs it in
    `public` first, as the postgis image does in the database it creates.
    """
    base_url = get_settings().database_url
    name = f"{urlsplit(base_url).path.lstrip('/')}_{suffix}"
    url = _swap_database(base_url, name)
    admin_dsn = _psycopg_dsn(_swap_database(base_url, "postgres"))

    # (Re)create a clean test database from the maintenance connection.
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')
    if preinstall_postgis:
        with psycopg.connect(_psycopg_dsn(url), autocommit=True) as conn:
            conn.execute("CREATE EXTENSION postgis SCHEMA public")

    # Point application settings + Alembic at the test database, then migrate.
    original_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    try:
        command.upgrade(Config("alembic.ini"), "head")
        yield url
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        # Restore the original value rather than unconditionally deleting it.
        if original_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original_db_url
        get_settings.cache_clear()


@pytest.fixture(scope="session")
def test_database_url() -> Iterator[str]:
    with migrated_database("test") as url:
        yield url


@pytest.fixture
def db_connection(test_database_url: str) -> Iterator[Connection]:
    engine = create_engine(test_database_url)
    connection = engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        transaction.rollback()
        connection.close()
        engine.dispose()


@pytest.fixture
def db_session(db_connection: Connection) -> Iterator[Session]:
    # Bind an ORM Session to the fixture's already-open transaction. SAVEPOINT mode keeps
    # the outer transaction intact so db_connection's rollback still isolates each test.
    session = Session(bind=db_connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    # Override the app's DB dependency to reuse the SAVEPOINT-isolated test session, so
    # requests share the fixture's transaction (and its per-test rollback) instead of
    # opening their own committing connection.
    from app.db.session import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: db_session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _reset_rate_limits() -> Iterator[None]:
    """Clear the token buckets around every test.

    Autouse and mandatory, not hygiene: the limiter's state is module-level and `TestClient`
    presents one fixed client host, so without this every test in a run would share the per-IP
    buckets and the 6th `POST /users` of the *session* would 429 in whichever test happened to
    reach it first. Reset on both sides so a test that deliberately exhausts a bucket leaves
    nothing behind.
    """
    from app.core import ratelimit

    ratelimit.reset()
    yield
    ratelimit.reset()


@pytest.fixture
def log_records(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[logging.LogRecord]]:
    """Every record the app emits, with the correlation fields attached as they would ship.

    A hand-rolled root handler rather than `caplog`, because two harness artifacts break the usual
    route: `configure_logging` clears the root handlers when the app is imported (removing
    pytest's), and Alembic's `fileConfig` — run by the ephemeral-DB fixture — sets `disabled=True`
    on every logger that already exists. Neither happens in the running service, where migrations
    are a separate process. `_ContextFilter` is on the handler, mirroring what `configure_logging`
    installs, so an assertion sees the same fields production would.
    """
    from app.core.logging import _ContextFilter

    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    handler.addFilter(_ContextFilter())

    for name, logger in logging.root.manager.loggerDict.items():
        if name.startswith("app.") and isinstance(logger, logging.Logger):
            monkeypatch.setattr(logger, "disabled", False)

    root = logging.getLogger()
    previous_level = root.level
    # `setLevel`, not an attribute write: `Logger.isEnabledFor` memoizes its verdict per logger and
    # only `setLevel` clears that cache. Assigning `.level` leaves a stale "INFO is off" cached
    # from before the app configured logging, and the records never reach the handler.
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    try:
        yield records
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)


@pytest.fixture(scope="session")
def minio_bucket() -> str:
    """The app's S3 bucket (created if absent); **skips** the test when MinIO is unreachable.

    Object-storage tests need the local stack (`make up`); CI runs MinIO as an explicit step and
    fails the job if it never comes up, so they can't silently skip there. Note MinIO writes are
    *not* rolled back like the DB — a test that creates objects must clean them up itself.

    Session-scoped: the whole write path reaches storage (submitting a suggestion promotes
    its keys), so this is requested by every test in `test_suggestions`/`test_moderation` and the
    bucket only needs creating once.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    from app.core import storage

    bucket = get_settings().s3_bucket
    try:
        storage._client().create_bucket(Bucket=bucket)
    except ClientError as exc:
        # Already there (from `make up`'s minio-setup or a prior run) — fine.
        code = exc.response.get("Error", {}).get("Code", "")
        if code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
            raise
    except (BotoCoreError, OSError) as exc:
        pytest.skip(f"MinIO not reachable: {exc}")
    return bucket


@pytest.fixture
def seeded_db(db_session: Session) -> Session:
    """`db_session` populated with the Berlin cluster, tag set, and demo points (uncommitted)."""
    from app.db.seed import seed

    seed(db_session)
    return db_session
