"""Light coverage for the lazy session factory.

Kept read-only: `session_scope()` commits its own transaction (outside the fixture's
rolled-back one), so this test only issues a trivial SELECT and writes no rows.
"""

import pytest
from sqlalchemy import Engine, NullPool, func, select, text
from sqlalchemy.exc import ProgrammingError

from app.core.config import get_settings
from app.db.models import UtilityPoint
from app.db.session import get_engine, session_scope


def test_get_engine_is_cached(test_database_url: str) -> None:
    assert isinstance(get_engine(), Engine)
    assert get_engine() is get_engine()


def test_session_scope_round_trips(test_database_url: str) -> None:
    # Depend on test_database_url so DATABASE_URL points at the ephemeral test DB before
    # the lazily-created engine is first used.
    with session_scope() as session:
        assert session.scalar(text("SELECT 1")) == 1


def test_default_engine_keeps_connections(test_database_url: str) -> None:
    assert not isinstance(get_engine().pool, NullPool)


def test_transaction_pooler_engine_holds_and_prepares_nothing(
    test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    default_engine = get_engine()
    monkeypatch.setattr(get_settings(), "database_transaction_pooler", True)

    engine = get_engine()

    assert engine is not default_engine
    assert isinstance(engine.pool, NullPool)
    with engine.connect() as connection:
        assert connection.connection.driver_connection.prepare_threshold is None
        # PostGIS is found without any session-level setup.
        assert connection.scalar(select(func.count(func.ST_AsText(UtilityPoint.geom)))) == 0


@pytest.mark.parametrize("pooler", [False, True])
def test_a_failed_query_does_not_reveal_its_values(
    test_database_url: str, monkeypatch: pytest.MonkeyPatch, pooler: bool
) -> None:
    """A search holds the visitor's location, and the text of the error goes to the log."""
    monkeypatch.setattr(get_settings(), "database_transaction_pooler", pooler)
    with get_engine().connect() as connection, pytest.raises(ProgrammingError) as failure:
        connection.execute(text("SELECT CAST(:lon AS float) FROM missing"), {"lon": 13.398765})
    assert "13.398765" not in str(failure.value)
