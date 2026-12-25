"""Spatial-core search tests for `POST /utilities/search`.

Driven through FastAPI (`client`) against the seeded Berlin dataset (`seeded_db`). Both fixtures
share the same function-scoped `db_session`, so requests see the seeded rows inside the rolled-back
test transaction.

Expectations are derived from `app.db.seed.POINTS` (`_expected`) rather than written out, so
growing the demo dataset does not mean re-counting every assertion here. The
coordinates each case leans on live in that spec too.
"""

import datetime
from collections.abc import Callable

from geoalchemy2.elements import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Cluster, UtilityPoint
from app.db.seed import CLUSTER_NAME, POINTS, PointSpec

SEARCH_URL = "/api/v1/utilities/search"

ALEX = "Alexanderplatz Public WiFi"
ALEX_LON, ALEX_LAT = 13.4132, 52.5219


def _names(body: dict) -> set[str]:
    return {f["properties"]["name"] for f in body["features"]}


def _expected(predicate: Callable[[PointSpec], bool]) -> set[str]:
    """The names the seed spec says a filter should return."""
    return {spec.name for spec in POINTS if predicate(spec)}


def test_search_no_filter_returns_all_active_points(client, seeded_db: Session) -> None:
    resp = client.post(SEARCH_URL, json={})
    assert resp.status_code == 200
    body = resp.json()

    assert body["type"] == "FeatureCollection"
    assert body["total"] == len(POINTS)
    assert len(body["features"]) == len(POINTS)
    assert body["limit"] == 50
    assert body["offset"] == 0

    feature = body["features"][0]
    assert feature["type"] == "Feature"
    assert isinstance(feature["id"], int)
    assert feature["geometry"]["type"] == "Point"


def test_search_feature_shape_and_axis_order(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={}).json()
    alex = next(f for f in body["features"] if f["properties"]["name"] == ALEX)

    # [lon, lat] order — longitude first (RFC 7946).
    lon, lat = alex["geometry"]["coordinates"]
    assert round(lon, 4) == ALEX_LON
    assert round(lat, 4) == ALEX_LAT

    props = alex["properties"]
    # Search keeps tags as a flat list of machine names (the short list view; per-tag
    # descriptions are a detail-only concern).
    assert props["tags"] == ["wifi"]
    assert props["likes"] == 0
    assert props["dislikes"] == 0
    # Alexanderplatz is seeded is_24h every day, so it always reads as open.
    assert props["is_open_now"] is True
    # distance needs a user_location (none here); user_vote needs a signed-in caller.
    assert props["distance_meters"] is None
    assert props["user_vote"] is None
    # Freshness signal for the list view: RFC 3339 UTC with a `Z` suffix.
    assert props["updated_at"].endswith("Z")
    datetime.datetime.fromisoformat(props["updated_at"])


def test_search_bbox_returns_subset(client, seeded_db: Session) -> None:
    # Tight envelope over the central/eastern points; the western and outer ones drop out.
    min_lon, min_lat, max_lon, max_lat = 13.40, 52.49, 13.46, 52.53
    body = client.post(
        SEARCH_URL,
        json={"spatial_filter": {"bbox": [min_lon, min_lat, max_lon, max_lat]}},
    ).json()

    inside = _expected(
        lambda s: min_lon <= s.lon <= max_lon and min_lat <= s.lat <= max_lat,
    )
    assert _names(body) == inside
    assert body["total"] == len(inside)
    assert 0 < len(inside) < len(POINTS)  # the envelope really is a filter


def test_search_bbox_empty_far_away(client, seeded_db: Session) -> None:
    # Envelope far from Berlin (mid-Atlantic) — no points.
    body = client.post(
        SEARCH_URL,
        json={"spatial_filter": {"bbox": [-30.0, 0.0, -29.0, 1.0]}},
    ).json()
    assert body["total"] == 0
    assert body["features"] == []


def test_search_radius_around_alexanderplatz(client, seeded_db: Session) -> None:
    location = {"user_location": {"lat": ALEX_LAT, "lon": ALEX_LON}}

    # ~600 m: only Alexanderplatz itself is that close — a property the seed spec maintains.
    tight = client.post(SEARCH_URL, json={**location, "spatial_filter": {"radius_meters": 600}})
    assert _names(tight.json()) == {ALEX}

    # ~30 km: comfortably covers the whole Berlin dataset, Spandau and Botanischer Garten included.
    wide = client.post(SEARCH_URL, json={**location, "spatial_filter": {"radius_meters": 30000}})
    assert wide.json()["total"] == len(POINTS)


def test_search_radius_ignored_without_user_location(client, seeded_db: Session) -> None:
    # radius_meters applies only when user_location is present (contract): here it's a no-op.
    body = client.post(SEARCH_URL, json={"spatial_filter": {"radius_meters": 600}}).json()
    assert body["total"] == len(POINTS)


def test_search_pagination(client, seeded_db: Session) -> None:
    first = client.post(SEARCH_URL, json={"pagination": {"limit": 2, "offset": 0}}).json()
    assert first["total"] == len(POINTS)
    assert len(first["features"]) == 2
    assert first["limit"] == 2

    # The last page is a partial one: everything but the final point is skipped.
    last = client.post(
        SEARCH_URL, json={"pagination": {"limit": 2, "offset": len(POINTS) - 1}}
    ).json()
    assert last["total"] == len(POINTS)
    assert len(last["features"]) == 1

    # Pages don't overlap and cover the set.
    page_ids = set()
    for offset in range(0, len(POINTS), 10):
        page = client.post(SEARCH_URL, json={"pagination": {"limit": 10, "offset": offset}}).json()
        page_ids |= {f["id"] for f in page["features"]}
    assert len(page_ids) == len(POINTS)


def test_search_ceiling_is_two_thousand(client, seeded_db: Session) -> None:
    """The ceiling is 2000, so a clustered map can ask once for everything below the
    switchover zoom instead of paging. Widening a max bound cannot break an existing caller —
    what this pins is that there is still a bound, and where it now sits."""
    assert client.post(SEARCH_URL, json={"pagination": {"limit": 2000}}).status_code == 200

    refused = client.post(SEARCH_URL, json={"pagination": {"limit": 2001}})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "VALIDATION_ERROR"


def test_search_excludes_inactive_points(client, seeded_db: Session) -> None:
    # Add one inactive point at Alexanderplatz; it must never surface or count.
    berlin = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    seeded_db.add(
        UtilityPoint(
            name="Hidden Inactive Point",
            geom=WKTElement(f"POINT({ALEX_LON} {ALEX_LAT})", srid=4326),
            cluster_id=berlin.id,
            is_active=False,
        )
    )
    seeded_db.flush()

    body = client.post(SEARCH_URL, json={}).json()
    assert "Hidden Inactive Point" not in _names(body)
    assert body["total"] == len(POINTS)
