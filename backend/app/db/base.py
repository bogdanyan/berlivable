"""SQLAlchemy declarative base.

`Base.metadata` is the target for Alembic autogenerate. ORM models (added in
`app.db.models`) subclass `Base`; importing them registers their tables on
this metadata.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
