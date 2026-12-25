"""Light coverage for the lazy session factory.

Kept read-only: `session_scope()` commits its own transaction (outside the fixture's
rolled-back one), so this test only issues a trivial SELECT and writes no rows.
"""

from sqlalchemy import Engine, text

from app.db.session import get_engine, session_scope


def test_get_engine_is_cached(test_database_url: str) -> None:
    assert isinstance(get_engine(), Engine)
    assert get_engine() is get_engine()


def test_session_scope_round_trips(test_database_url: str) -> None:
    # Depend on test_database_url so DATABASE_URL points at the ephemeral test DB before
    # the lazily-created engine is first used.
    with session_scope() as session:
        assert session.scalar(text("SELECT 1")) == 1
