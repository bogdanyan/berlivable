"""Alembic migration environment.

- Pulls the database URL from `app.core.config` (not `alembic.ini`).
- Enables the PostGIS extension before running migrations, so spatial types are
  available.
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

# Supply the URL from application settings.
config.set_main_option("sqlalchemy.url", get_settings().database_url)

target_metadata = Base.metadata

# Autogenerate runs with search_path pinned to `public` (see run_migrations_online), so
# the postgis image's tiger/topology system tables — which live in their own schemas —
# are never visible to reflection. The only extension-owned table in public is
# spatial_ref_sys, which we exclude by name so it doesn't surface as a spurious drop.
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
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        # Pin search_path to public so reflection/autogenerate can't see the postgis
        # image's tiger/topology tables (they live in those schemas, not public).
        connection.execute(text("SET search_path TO public"))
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
