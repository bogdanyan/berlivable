from sqlalchemy import Connection, text


def test_postgis_available(db_connection: Connection):
    version = db_connection.execute(text("SELECT postgis_version()")).scalar()
    assert version  # non-empty string like "3.4 USE_GEOS=1 ..."


def test_migrations_applied(db_connection: Connection):
    # A version is stamped, i.e. migrations ran. Don't pin the exact revision — that
    # would break every time a new migration is added.
    current = db_connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert current is not None
