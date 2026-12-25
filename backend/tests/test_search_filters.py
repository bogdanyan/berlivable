"""Attribute-filter, sort, and distance tests for `POST /utilities/search`.

Driven through FastAPI (`client`) against the seeded Berlin dataset (`seeded_db`); some cases
mutate the shared `db_session` for state the seed doesn't provide.

Each filter's expectation is *derived* from `app.db.seed.POINTS` (`_expected`) rather than listed,
so the assertions state the rule — "every point carrying this tag" — instead of a snapshot of a
dataset that grows. The named constants below are the points individual cases single out.
"""

import datetime
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Cluster, UtilityPoint
from app.db.seed import CLUSTER_NAME, POINTS, PointSpec

SEARCH_URL = "/api/v1/utilities/search"

ALEX = "Alexanderplatz Public WiFi"
KOTTBUSSER = "Kottbusser Tor Drinking Fountain"
HBF = "Hauptbahnhof Public Toilets"
FRIEDRICHSHAIN = "Friedrichshain Night Charging Café"
TIERGARTEN = "Tiergarten Cooling & Dog Spot"


def _names(body: dict) -> set[str]:
    return {f["properties"]["name"] for f in body["features"]}


def _expected(predicate: Callable[[PointSpec], bool]) -> set[str]:
    """The names the seed spec says a filter should return."""
    return {spec.name for spec in POINTS if predicate(spec)}


def _ordered_names(body: dict) -> list[str]:
    return [f["properties"]["name"] for f in body["features"]]


def _point(db: Session, name: str) -> UtilityPoint:
    return db.scalar(select(UtilityPoint).where(UtilityPoint.name == name))


# --------------------------------------------------------------------------------------
# Attribute filters
# --------------------------------------------------------------------------------------


def test_filter_single_tag(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={"attribute_filters": {"tags": ["wifi"]}}).json()
    expected = _expected(lambda s: "wifi" in s.tags)
    assert _names(body) == expected
    assert body["total"] == len(expected)
    assert {ALEX, FRIEDRICHSHAIN} <= expected  # sanity: the filter is not matching everything
    assert len(expected) < len(POINTS)


def test_filter_multiple_tags_are_anded(client, seeded_db: Session) -> None:
    # A point matches only when it carries *both* tags — a strictly smaller set than either alone.
    wanted = {"wifi", "device_charging"}
    body = client.post(SEARCH_URL, json={"attribute_filters": {"tags": sorted(wanted)}}).json()

    expected = _expected(lambda s: wanted <= set(s.tags))
    assert _names(body) == expected
    assert FRIEDRICHSHAIN in expected
    assert expected < _expected(lambda s: "wifi" in s.tags)


def test_filter_tags_no_match(client, seeded_db: Session) -> None:
    # No seeded point carries both (see the note on POINTS) — the AND must return nothing.
    wanted = {"baby_changing", "dog_bowl"}
    assert _expected(lambda s: wanted <= set(s.tags)) == set()
    body = client.post(SEARCH_URL, json={"attribute_filters": {"tags": sorted(wanted)}}).json()
    assert body["total"] == 0


def test_filter_is_accessible(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={"attribute_filters": {"is_accessible": True}}).json()
    assert _names(body) == _expected(lambda s: s.is_accessible)
    assert {ALEX, KOTTBUSSER, HBF} <= _names(body)


def test_filter_is_pet_allowed(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={"attribute_filters": {"is_pet_allowed": True}}).json()
    assert _names(body) == _expected(lambda s: s.is_pet_allowed)
    assert {KOTTBUSSER, TIERGARTEN} <= _names(body)


def test_filter_is_owner_verified(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={"attribute_filters": {"is_owner_verified": True}}).json()
    assert _names(body) == _expected(lambda s: s.is_owner_verified)
    # A real subset, not everything and not nothing: the filter has to narrow.
    assert FRIEDRICHSHAIN in _names(body)
    assert 0 < body["total"] < len(POINTS)


def test_filter_cluster_id(client, seeded_db: Session) -> None:
    berlin = _point(seeded_db, ALEX).cluster_id
    hit = client.post(SEARCH_URL, json={"attribute_filters": {"cluster_id": berlin}}).json()
    assert hit["total"] == len(POINTS)
    miss = client.post(SEARCH_URL, json={"attribute_filters": {"cluster_id": 999999}}).json()
    assert miss["total"] == 0


# --------------------------------------------------------------------------------------
# Trusted places — a query-time floor on net likes, nothing stored.
# `seed()` alone leaves every count at 0 (votes are the opt-in demo layer), so each case
# assigns the counts it needs.
# --------------------------------------------------------------------------------------


def _set_votes(db: Session, name: str, likes: int, dislikes: int) -> None:
    point = _point(db, name)
    point.like_count = likes
    point.dislike_count = dislikes
    db.flush()


def test_filter_is_trusted(client, seeded_db: Session) -> None:
    _set_votes(seeded_db, ALEX, likes=5, dislikes=1)  # net 4 — above
    _set_votes(seeded_db, HBF, likes=3, dislikes=0)  # net 3 — exactly at the threshold
    _set_votes(seeded_db, KOTTBUSSER, likes=9, dislikes=7)  # net 2 — popular but contested
    _set_votes(seeded_db, TIERGARTEN, likes=2, dislikes=0)  # net 2 — below

    body = client.post(SEARCH_URL, json={"attribute_filters": {"is_trusted": True}}).json()
    assert _names(body) == {ALEX, HBF}
    assert body["total"] == 2  # total is the filtered count, not the collection size


def test_filter_is_trusted_none_seeded(client, seeded_db: Session) -> None:
    # Un-voted points are not trusted: 0 - 0 never reaches the floor.
    body = client.post(SEARCH_URL, json={"attribute_filters": {"is_trusted": True}}).json()
    assert body["total"] == 0


def test_filter_is_trusted_false_is_no_filter(client, seeded_db: Session) -> None:
    # The toggle's off state ships as `false`; it must be identical to omitting the filter.
    _set_votes(seeded_db, ALEX, likes=5, dislikes=0)

    off = client.post(SEARCH_URL, json={"attribute_filters": {"is_trusted": False}}).json()
    unset = client.post(SEARCH_URL, json={}).json()
    assert off == unset
    assert off["total"] == len(POINTS)


def test_filter_is_trusted_composes_with_tags(client, seeded_db: Session) -> None:
    _set_votes(seeded_db, ALEX, likes=4, dislikes=0)
    _set_votes(seeded_db, FRIEDRICHSHAIN, likes=4, dislikes=0)
    _set_votes(seeded_db, KOTTBUSSER, likes=4, dislikes=0)  # trusted, but carries no wifi tag

    body = client.post(
        SEARCH_URL, json={"attribute_filters": {"tags": ["wifi"], "is_trusted": True}}
    ).json()
    wifi = _expected(lambda s: "wifi" in s.tags)
    assert _names(body) == {ALEX, FRIEDRICHSHAIN}
    assert _names(body) < wifi  # strictly narrower than the tag filter alone


def test_filter_is_trusted_threshold_is_configurable(
    client, seeded_db: Session, monkeypatch
) -> None:
    from app.core.config import get_settings

    _set_votes(seeded_db, TIERGARTEN, likes=1, dislikes=0)

    monkeypatch.setenv("TRUSTED_MIN_NET_LIKES", "1")
    get_settings.cache_clear()
    try:
        body = client.post(SEARCH_URL, json={"attribute_filters": {"is_trusted": True}}).json()
        assert _names(body) == {TIERGARTEN}
    finally:
        get_settings.cache_clear()  # monkeypatch restores the var; drop the cached Settings with it


# --------------------------------------------------------------------------------------
# Sort
# --------------------------------------------------------------------------------------


def test_sort_by_likes_desc(client, seeded_db: Session) -> None:
    _point(seeded_db, HBF).like_count = 100
    _point(seeded_db, TIERGARTEN).like_count = 50
    seeded_db.flush()

    body = client.post(SEARCH_URL, json={"sort": {"field": "LIKES", "order": "DESC"}}).json()
    ordered = _ordered_names(body)
    assert ordered[0] == HBF
    assert ordered[1] == TIERGARTEN
    # The likes are non-increasing down the list.
    likes = [f["properties"]["likes"] for f in body["features"]]
    assert likes == sorted(likes, reverse=True)


def test_sort_by_created_at(client, seeded_db: Session) -> None:
    # Seed rows share a transaction timestamp; assign distinct created_at to compare order.
    base = datetime.datetime(2026, 1, 1, 12, 0, 0)
    _point(seeded_db, ALEX).created_at = base
    _point(seeded_db, TIERGARTEN).created_at = base + datetime.timedelta(days=5)
    seeded_db.flush()

    asc = _ordered_names(
        client.post(SEARCH_URL, json={"sort": {"field": "CREATED_AT", "order": "ASC"}}).json()
    )
    desc = _ordered_names(
        client.post(SEARCH_URL, json={"sort": {"field": "CREATED_AT", "order": "DESC"}}).json()
    )
    assert asc.index(ALEX) < asc.index(TIERGARTEN)
    assert desc.index(TIERGARTEN) < desc.index(ALEX)


def test_sort_by_distance(client, seeded_db: Session) -> None:
    body = client.post(
        SEARCH_URL,
        json={
            "user_location": {"lat": 52.5219, "lon": 13.4132},  # Alexanderplatz
            "sort": {"field": "DISTANCE", "order": "ASC"},
        },
    ).json()
    ordered = _ordered_names(body)
    assert ordered[0] == ALEX
    distances = [f["properties"]["distance_meters"] for f in body["features"]]
    assert distances == sorted(distances)


def test_distance_sort_without_location_falls_back(client, seeded_db: Session) -> None:
    # No user_location: DISTANCE can't be computed, so it degrades to stable id order (all points).
    body = client.post(SEARCH_URL, json={"sort": {"field": "DISTANCE", "order": "ASC"}}).json()
    assert body["total"] == len(POINTS)
    assert all(f["properties"]["distance_meters"] is None for f in body["features"])


# --------------------------------------------------------------------------------------
# distance_meters output
# --------------------------------------------------------------------------------------


def test_distance_meters_populated_with_location(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={"user_location": {"lat": 52.5219, "lon": 13.4132}}).json()
    by_name = {
        f["properties"]["name"]: f["properties"]["distance_meters"] for f in body["features"]
    }
    assert by_name[ALEX] < 5  # essentially at the query point
    assert all(isinstance(d, int) for d in by_name.values())
    assert all(by_name[name] > 0 for name in (KOTTBUSSER, HBF, FRIEDRICHSHAIN, TIERGARTEN))


def test_distance_meters_null_without_location(client, seeded_db: Session) -> None:
    body = client.post(SEARCH_URL, json={}).json()
    assert all(f["properties"]["distance_meters"] is None for f in body["features"])


def test_cluster_timezone_seeded(seeded_db: Session) -> None:
    # Guard: the seeded cluster carries a timezone (open-now evaluation depends on it).
    cluster = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    assert cluster.timezone == "Europe/Berlin"
