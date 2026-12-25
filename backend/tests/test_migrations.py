"""Where the migrations put PostGIS, and that the models match in either place."""

from alembic.config import Config
from sqlalchemy import NullPool, create_engine, text

from alembic import command
from tests.conftest import migrated_database

_POSTGIS_SCHEMA = text(
    "SELECT nspname FROM pg_extension JOIN pg_namespace n ON n.oid = extnamespace"
    " WHERE extname = 'postgis'"
)
_TABLES_OUTSIDE_PUBLIC = text(
    "SELECT tablename FROM pg_tables WHERE schemaname = 'extensions'"
    " AND tablename <> 'spatial_ref_sys'"
)


def _query(url: str, *statements) -> list:
    """Each statement's first value, on a new connection with nothing set on its session."""
    engine = create_engine(url, poolclass=NullPool)
    with engine.connect() as connection:
        return [connection.scalar(statement) for statement in statements]


def test_fresh_database_gets_postgis_in_extensions(test_database_url: str) -> None:
    schema, path, version, stray_table = _query(
        test_database_url,
        _POSTGIS_SCHEMA,
        text("SHOW search_path"),
        text("SELECT postgis_version()"),
        _TABLES_OUTSIDE_PUBLIC,
    )
    assert schema == "extensions"
    assert path == "public, extensions"
    assert version
    assert stray_table is None

    command.check(Config("alembic.ini"))  # raises when autogenerate finds a difference


def test_database_with_postgis_in_public_is_left_as_it_is(test_database_url: str) -> None:
    # `test_database_url` first: this nests in its settings and restores them.
    with migrated_database("public", preinstall_postgis=True) as url:
        command.check(Config("alembic.ini"))
        schema, path, extensions_schema = _query(
            url,
            _POSTGIS_SCHEMA,
            text("SHOW search_path"),
            text("SELECT to_regnamespace('extensions')::text"),
        )
    assert schema == "public"
    assert path == '"$user", public'
    assert extensions_schema is None
