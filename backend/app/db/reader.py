"""The database user of the public API: it can read the public tables and nothing else.

`PUBLIC_READ_ONLY` leaves out the routes that write; this user makes sure that a bug in the others
cannot write either. Migrations, imports and the console use the owner of the database.

A place page says whether people changed imported data (`app.ingest.provenance`). For that the user
sees the importer's row in `users`, but no other account, and who suggested a change to which place,
but not its content. Votes stay unreadable.
"""

from psycopg import sql
from sqlalchemy import Connection, text

from app.core.emails import normalize_email
from app.ingest.accounts import IMPORTER_EMAIL

ROLE = "berlivable_reader"

# What the routes in `app.main.PUBLIC_ROUTES` read. `tests/test_reader.py` runs them as this user.
TABLES = (
    "clusters",
    "operating_hours",
    "tags",
    "utility_point_images",
    "utility_point_sources",
    "utility_point_tags",
    "utility_points",
)
COLUMNS = {
    "users": ("id", "email"),
    "utility_point_suggestions": ("target_point_id", "status", "user_id"),
}
_POLICY = sql.Identifier("reader_sees_importer")


def _run(connection: Connection, statement: str, **parts: sql.Composable) -> None:
    # Names and passwords cannot be bound parameters here, so psycopg quotes them.
    driver = connection.connection.driver_connection
    connection.exec_driver_sql(
        sql.SQL(statement).format(**parts).as_string(driver).replace("%", "%%")
    )


def reader_exists(connection: Connection) -> bool:
    query = text("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = :role)")
    return bool(connection.scalar(query, {"role": ROLE}))


def set_up_reader(connection: Connection, password: str) -> None:
    """Create the user, or give the existing one a new password. Does not commit."""
    role = sql.Identifier(ROLE)
    if not reader_exists(connection):
        _run(connection, "CREATE ROLE {role} LOGIN", role=role)
    _run(connection, "ALTER ROLE {role} PASSWORD {password}", role=role, password=password)
    _run(connection, "ALTER ROLE {role} SET default_transaction_read_only = on", role=role)
    grant_reader(connection)


def grant_reader(connection: Connection) -> None:
    """Give the user exactly its rights. Repeated after each migration, which may add a table."""
    role = sql.Identifier(ROLE)
    _run(connection, "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}", role=role)
    postgis = connection.scalar(
        text(
            "SELECT nspname FROM pg_extension JOIN pg_namespace ON pg_namespace.oid = extnamespace"
            " WHERE extname = 'postgis'"
        )
    )
    _run(
        connection,
        "GRANT USAGE ON SCHEMA public, {postgis} TO {role}",
        postgis=sql.Identifier(postgis),
        role=role,
    )
    _run(
        connection,
        "GRANT SELECT ON {tables} TO {role}",
        tables=sql.SQL(", ").join(sql.Identifier("public", table) for table in TABLES),
        role=role,
    )
    for table, columns in COLUMNS.items():
        _run(
            connection,
            "GRANT SELECT ({columns}) ON {table} TO {role}",
            columns=sql.SQL(", ").join(map(sql.Identifier, columns)),
            table=sql.Identifier("public", table),
            role=role,
        )
    # Row security does not apply to the owner of the table, so it limits only this user.
    users = sql.Identifier("public", "users")
    _run(connection, "ALTER TABLE {users} ENABLE ROW LEVEL SECURITY", users=users)
    _run(connection, "DROP POLICY IF EXISTS {policy} ON {users}", policy=_POLICY, users=users)
    _run(
        connection,
        "CREATE POLICY {policy} ON {users} FOR SELECT TO {role} USING (email = {email})",
        policy=_POLICY,
        users=users,
        role=role,
        email=normalize_email(IMPORTER_EMAIL),
    )
