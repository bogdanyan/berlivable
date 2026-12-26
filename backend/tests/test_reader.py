"""The read-only database user can serve the public API and nothing more."""

import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.accounts import add_user
from app.db.models import UserRole, UtilityPoint, UtilityPointSource
from app.db.reader import ROLE, grant_reader, reader_exists, set_up_reader
from app.db.session import get_db
from app.ingest.accounts import IMPORTER_EMAIL, importer_account
from app.main import create_app

BERLIN = {"spatial_filter": {"bbox": [13.0, 52.3, 13.8, 52.7]}}


@pytest.fixture
def as_reader(seeded_db: Session) -> Session:
    """The seeded database, used by the reader. All of it is rolled back, the user included."""
    # `%` and `'` must survive the quoting.
    set_up_reader(seeded_db.connection(), "a%s'b")
    set_up_reader(seeded_db.connection(), "a second time")
    assert reader_exists(seeded_db.connection())
    seeded_db.execute(text(f"SET LOCAL ROLE {ROLE}"))
    return seeded_db


def test_the_public_routes_work(as_reader: Session) -> None:
    app = create_app(Settings(public_read_only=True))
    app.dependency_overrides[get_db] = lambda: as_reader
    client = TestClient(app)
    point_id = as_reader.scalar(select(UtilityPoint.id).limit(1))

    assert client.get("/api/v1/tags").json()["items"]
    assert client.get("/api/v1/clusters").json()["items"]
    assert client.post("/api/v1/utilities/search", json=BERLIN).json()["features"]
    counts = client.post("/api/v1/utilities/search/clusters", json=BERLIN | {"zoom": 9})
    assert counts.status_code == 200, counts.text
    assert client.get(f"/api/v1/utilities/{point_id}").status_code == 200


def test_an_imported_place_works_and_shows_no_other_account(seeded_db: Session) -> None:
    """Only an imported place looks up the importer and the approved changes."""
    importer = importer_account(seeded_db)
    add_user(seeded_db, email="person@example.com", role=UserRole.USER, name="A", surname="B")
    point = seeded_db.scalars(select(UtilityPoint).limit(1)).one()
    point.created_by = importer.id
    now = datetime.datetime.now(datetime.UTC)
    seeded_db.add(
        UtilityPointSource(
            utility_point_id=point.id,
            source="berlin_toilets",
            natural_key="key",
            content_hash="hash",
            snapshot={},
            first_seen_at=now,
            last_seen_at=now,
        )
    )
    seeded_db.flush()
    set_up_reader(seeded_db.connection(), "secret")
    seeded_db.execute(text(f"SET LOCAL ROLE {ROLE}"))
    app = create_app(Settings(public_read_only=True))
    app.dependency_overrides[get_db] = lambda: seeded_db

    response = TestClient(app).get(f"/api/v1/utilities/{point.id}")

    assert response.status_code == 200, response.text
    assert response.json()["source"]["has_community_edits"] is False
    assert seeded_db.scalars(text("SELECT email FROM users")).all() == [IMPORTER_EMAIL]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE utility_points SET name = 'x'",
        "DELETE FROM utility_point_tags",
        "INSERT INTO tags (name) VALUES ('x')",
        "SELECT password_hash FROM users",
        "SELECT * FROM users",
        "SELECT * FROM user_votes",
        "SELECT suggested_data FROM utility_point_suggestions",
        "CREATE TABLE public.x (id int)",
    ],
)
def test_everything_else_is_refused(as_reader: Session, statement: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        as_reader.execute(text(statement))


def test_rights_that_are_no_longer_listed_are_taken_away(seeded_db: Session) -> None:
    set_up_reader(seeded_db.connection(), "secret")
    seeded_db.execute(text(f"GRANT SELECT ON users TO {ROLE}"))

    grant_reader(seeded_db.connection())

    query = text("SELECT has_table_privilege(:role, 'users', 'SELECT')")
    assert seeded_db.scalar(query, {"role": ROLE}) is False
