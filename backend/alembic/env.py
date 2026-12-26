"""Alembic migration environment.

- Pulls the database URL from `app.core.config` (not `alembic.ini`).
- Enables the PostGIS extension before running migrations, in the schema `extensions`. A
  database that already has PostGIS keeps it where it is.
- Needs a direct connection or a session pooler: it sets `search_path` for its session.
- Ignores PostGIS-managed tables during autogenerate to keep diffs clean.
"""

from logging.config import fileConfig

import geoalchemy2  # noqa: F401  (registers spatial types for autogenerate)
from geoalchemy2 import alembic_helpers
from sqlalchemy import engine_from_config, pool, text

from alembic import context
from app.core.config import get_settings
from app.db import models  # noqa: F401  (populates Base.metadata for autogenerate)
from app.db.base import Base

# Alembic Config object (reads alembic.ini).
config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Supply the URL from application settings. The config treats `%` as special, and an encoded
# password can hold one.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))

target_metadata = Base.metadata

# Enables PostGIS and points two search paths at it:
#
# - The database's, for the application. A transaction pooler does not keep a session-level SET and
#   may refuse startup options; a database setting is applied by the server itself. It reaches new
#   connections only, and a `search_path` set on the role wins over it. It is left alone when the
#   path already includes the schema: PostGIS in `public`, or a host that ships it that way.
# - This session's, for the migrations: `public` first, so tables are created there, and nothing
#   beyond PostGIS, so the postgis image's tiger/topology tables stay invisible to reflection.
_ENABLE_POSTGIS = """
DO $$
DECLARE
    postgis_schema name;
BEGIN
    IF NOT EXISTS (SELECT FROM pg_extension WHERE extname = 'postgis') THEN
        CREATE SCHEMA IF NOT EXISTS extensions;
        CREATE EXTENSION postgis WITH SCHEMA extensions;
    END IF;
    SELECT nspname INTO postgis_schema
        FROM pg_extension JOIN pg_namespace ON pg_namespace.oid = extnamespace
        WHERE extname = 'postgis';
    IF postgis_schema <> ALL (current_schemas(false)) THEN
        EXECUTE format(
            'ALTER DATABASE %I SET search_path TO public, %I', current_database(), postgis_schema
        );
    END IF;
    PERFORM set_config(
        'search_path',
        CASE postgis_schema
            WHEN 'public' THEN 'public' ELSE format('public, %I', postgis_schema)
        END,
        false
    );
END
$$
"""

# The only extension-owned table on that path. Excluded by name so it doesn't surface as a
# spurious drop.
_POSTGIS_TABLES = {"spatial_ref_sys"}


def include_object(object, name, type_, reflected, compare_to):
    if type_ == "table" and name in _POSTGIS_TABLES:
        return False
    # Indexes/constraints inherit their parent table's exclusion.
    table = getattr(object, "table", None)
    if table is not None and table.name in _POSTGIS_TABLES:
        return False
    # Delegate the default to GeoAlchemy2 so the spatial index it manages via event
    # listeners isn't also emitted by autogenerate (which would duplicate it).
    return alembic_helpers.include_object(object, name, type_, reflected, compare_to)


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=include_object,
        render_item=alembic_helpers.render_item,
        process_revision_directives=alembic_helpers.writer,
    )
    with context.begin_transaction():
        context.execute(_ENABLE_POSTGIS)
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        connection.execute(text(_ENABLE_POSTGIS))
        # Commit the pre-work so no transaction is left open; otherwise Alembic
        # joins it instead of owning it and the migration never gets committed.
        connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            include_object=include_object,
            render_item=alembic_helpers.render_item,
            process_revision_directives=alembic_helpers.writer,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
