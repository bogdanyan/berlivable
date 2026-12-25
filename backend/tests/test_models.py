"""Domain model round-trip + schema checks.

Uses the ORM `db_session` fixture, which runs inside a rolled-back transaction, so these
tests leave no state behind.
"""

import datetime

from geoalchemy2.elements import WKTElement
from geoalchemy2.functions import ST_SRID, ST_X, ST_Y
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db.models import (
    Cluster,
    OperatingHours,
    Tag,
    UtilityPoint,
    UtilityPointTag,
)


def test_utility_point_round_trip(db_session: Session) -> None:
    cluster = Cluster(name="Berlin Agglomeration")
    tag = Tag(name="wifi", display_name="Free WiFi")
    point = UtilityPoint(
        name="Alexanderplatz WiFi",
        description="Public hotspot",
        geom=WKTElement("POINT(13.405 52.52)", srid=4326),
        cluster=cluster,
        # Tag assignments go through the association object (`tag_links`), which carries the
        # optional per-point note; `link.tag` reaches the shared Tag.
        tag_links=[UtilityPointTag(tag=tag, description="Lobby outlet — ask staff")],
        operating_hours=[
            OperatingHours(
                day_of_week=1,
                open_time=datetime.time(9, 0),
                close_time=datetime.time(18, 0),
            )
        ],
    )
    db_session.add(point)
    db_session.flush()

    point_id = point.id
    db_session.expire_all()  # force a fresh read from the DB

    loaded = db_session.get(UtilityPoint, point_id)
    assert loaded is not None
    assert loaded.name == "Alexanderplatz WiFi"
    # Server defaults applied on insert.
    assert loaded.is_active is True
    assert loaded.like_count == 0
    # Relationship traversal.
    assert loaded.cluster.name == "Berlin Agglomeration"
    # Tags are reached through the association object, which round-trips the tag + its note.
    assert [(link.tag.name, link.description) for link in loaded.tag_links] == [
        ("wifi", "Lobby outlet — ask staff")
    ]
    assert loaded.operating_hours[0].day_of_week == 1

    # Geometry stored with the right SRID and coordinates ([lon, lat] axis order).
    lon, lat, srid = db_session.execute(
        select(
            ST_X(UtilityPoint.geom),
            ST_Y(UtilityPoint.geom),
            ST_SRID(UtilityPoint.geom),
        ).where(UtilityPoint.id == point_id)
    ).one()
    assert srid == 4326
    assert round(lon, 3) == 13.405
    assert round(lat, 3) == 52.52


def test_geom_gist_index_exists(db_session: Session) -> None:
    # The named GiST spatial index on utility_points.geom is required for bbox/proximity
    # queries; assert it by name and access method so a wrong/renamed index fails loudly.
    row = db_session.execute(
        text(
            """
            SELECT am.amname
            FROM pg_index i
            JOIN pg_class t ON t.oid = i.indrelid
            JOIN pg_class ix ON ix.oid = i.indexrelid
            JOIN pg_am am ON am.oid = ix.relam
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(i.indkey)
            WHERE t.relname = 'utility_points'
              AND a.attname = 'geom'
              AND ix.relname = 'idx_utility_points_geom'
            """
        )
    ).scalar()
    assert row == "gist"


def test_domain_tables_created(db_session: Session) -> None:
    # Cheap guard that the migration applied the full table set.
    names = set(
        db_session.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
        ).scalars()
    )
    assert {
        "users",
        "clusters",
        "utility_points",
        "tags",
        "utility_point_tags",
        "operating_hours",
        "user_votes",
        "utility_point_images",
        "utility_point_suggestions",
    } <= names
