"""Point-detail tests for `GET /utilities/{id}`.

Driven through FastAPI (`client`) against the seeded Berlin dataset (`seeded_db`), which
share the same rolled-back `db_session`. Point ids aren't fixed by the seed, so tests
resolve them by name off the session first.
"""

import datetime
import uuid

from geoalchemy2.elements import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.models import (
    Cluster,
    SuggestionStatus,
    SuggestionType,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointSource,
    UtilityPointSuggestion,
)
from app.db.seed import CLUSTER_NAME
from app.ingest.accounts import importer_account

DETAIL_URL = "/api/v1/utilities/{}"


def _point_id(db: Session, name: str) -> int:
    return db.scalar(select(UtilityPoint.id).where(UtilityPoint.name == name))


def test_detail_full_shape(client, seeded_db: Session) -> None:
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")

    resp = client.get(DETAIL_URL.format(point_id))
    assert resp.status_code == 200
    body = resp.json()

    assert body["id"] == point_id
    assert body["name"] == "Hauptbahnhof Public Toilets"
    assert body["address"] == "Europaplatz 1, 10557 Berlin"
    assert body["is_accessible"] is True
    assert body["is_pet_allowed"] is False
    assert body["is_owner_verified"] is False
    # The card's fees row reads this; the seed gives the paid toilets one.
    assert body["fees_desc"] == "€0.50 per entry, coins only. Baby-changing is free."
    # Tags are rich objects: {name, display_name, description}, sorted by machine name.
    assert {t["name"] for t in body["tags"]} == {"toilet", "baby_changing"}
    assert body["likes"] == 0
    assert body["dislikes"] == 0
    # Year-round, which is what both nulls mean and what every point but the fountain is.
    assert body["season_start_month"] is None
    assert body["season_end_month"] is None
    # No auth yet, no images seeded.
    assert body["user_vote"] is None
    assert body["images_urls"] == []
    # Timestamps are emitted as RFC 3339 UTC with a `Z` suffix (see schemas/common.py).
    assert body["updated_at"].endswith("Z")
    datetime.datetime.fromisoformat(body["updated_at"])  # parseable as an absolute instant
    assert body["last_confirmed_at"] is None

    # [lon, lat] order (RFC 7946).
    lon, lat = body["coordinates"]
    assert round(lon, 4) == 13.3690
    assert round(lat, 4) == 52.5250


def test_detail_carries_the_season(client, seeded_db: Session) -> None:
    """The card derives `is_open_now` itself, so the season has to reach it.

    Without these two fields a client computing open-now from `schedule` alone would call the
    May–October fountain open in December.
    """
    point_id = _point_id(seeded_db, "Charlottenburg Palace Garden Fountain")
    body = client.get(DETAIL_URL.format(point_id)).json()

    assert body["season_start_month"] == 5
    assert body["season_end_month"] == 10
    assert body["schedule"] == []  # no hours at all: the season is the only signal it has


def test_detail_tags_carry_per_point_notes(client, seeded_db: Session) -> None:
    # Seeded toilet point: the `toilet` tag has a per-point note, `baby_changing` has none.
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    body = client.get(DETAIL_URL.format(point_id)).json()

    # Sorted by machine name: baby_changing before toilet.
    assert [t["name"] for t in body["tags"]] == ["baby_changing", "toilet"]
    by_name = {t["name"]: t for t in body["tags"]}
    assert by_name["baby_changing"]["display_name"] == "Baby Changing"
    assert by_name["baby_changing"]["description"] is None
    assert by_name["toilet"]["display_name"] == "Public Toilet"
    assert by_name["toilet"]["description"] == "Wheelchair-accessible stall; €0.50 coin needed."


def test_detail_schedule_ordered_and_formatted(client, seeded_db: Session) -> None:
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    body = client.get(DETAIL_URL.format(point_id)).json()

    # Seeded Mon-Fri (day_of_week 1..5), 06:00-22:00, not 24h.
    schedule = body["schedule"]
    assert [e["day_of_week"] for e in schedule] == [1, 2, 3, 4, 5]
    for entry in schedule:
        assert entry["is_24h"] is False
        assert entry["open_time"] == "06:00"
        assert entry["close_time"] == "22:00"


def test_detail_24h_point(client, seeded_db: Session) -> None:
    point_id = _point_id(seeded_db, "Alexanderplatz Public WiFi")
    body = client.get(DETAIL_URL.format(point_id)).json()

    assert len(body["schedule"]) == 7
    assert all(e["is_24h"] is True for e in body["schedule"])
    assert [e["day_of_week"] for e in body["schedule"]] == [0, 1, 2, 3, 4, 5, 6]


def test_detail_point_without_hours(client, seeded_db: Session) -> None:
    point_id = _point_id(seeded_db, "Kottbusser Tor Drinking Fountain")
    body = client.get(DETAIL_URL.format(point_id)).json()
    assert body["schedule"] == []


def test_detail_not_found_envelope(client, seeded_db: Session) -> None:
    resp = client.get(DETAIL_URL.format(999999))
    assert resp.status_code == 404
    assert resp.json() == {"error": {"code": "NOT_FOUND", "message": "Utility point not found."}}


def test_detail_inactive_point_returns_404(client, seeded_db: Session) -> None:
    berlin = seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    point = UtilityPoint(
        name="Hidden Inactive Point",
        geom=WKTElement("POINT(13.4132 52.5219)", srid=4326),
        cluster_id=berlin.id,
        is_active=False,
    )
    seeded_db.add(point)
    seeded_db.flush()

    resp = client.get(DETAIL_URL.format(point.id))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


# --- `has_pending_suggestion` ---------------------------------------------------
#
# Per-caller like `user_vote`, and read by the client's card to disable its edit/removal pair
# before the user fills a form in — the same rule `submit_suggestion` enforces with a 409.


def _user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(
        email=f"detail-{uuid.uuid4().hex[:10]}@example.com",
        username=f"detail{uuid.uuid4().hex[:8]}",
        password_hash="x",
        role=role,
    )
    db.add(user)
    db.flush()
    return user


def _bearer(user: User) -> dict:
    return {
        "Authorization": (f"Bearer {create_access_token(user.id, user.role, user.token_version)}")
    }


def _queue(db: Session, user: User, point_id: int) -> None:
    db.add(
        UtilityPointSuggestion(
            user_id=user.id,
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=point_id,
            suggested_data={"name": "Proposed"},
        )
    )
    db.flush()


def test_pending_flag_is_false_for_an_anonymous_reader(client, seeded_db: Session) -> None:
    """Not "no answer" — the rule is keyed on a user, and the card prompts for a session
    before any of this matters."""
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    assert client.get(DETAIL_URL.format(point_id)).json()["has_pending_suggestion"] is False


def test_pending_flag_reports_this_callers_own_queued_request(client, seeded_db: Session):
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    user = _user(seeded_db)
    before = client.get(DETAIL_URL.format(point_id), headers=_bearer(user)).json()
    assert before["has_pending_suggestion"] is False

    _queue(seeded_db, user, point_id)
    body = client.get(DETAIL_URL.format(point_id), headers=_bearer(user)).json()
    assert body["has_pending_suggestion"] is True

    # Scoped to the point: another place is untouched by this row.
    other = _point_id(seeded_db, "Zoologischer Garten Station Toilets")
    other_body = client.get(DETAIL_URL.format(other), headers=_bearer(user)).json()
    assert other_body["has_pending_suggestion"] is False


def test_pending_flag_is_not_another_contributors(client, seeded_db: Session) -> None:
    """The bound is per submitter, so someone else's queued row must not disable this
    caller's buttons."""
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    _queue(seeded_db, _user(seeded_db), point_id)

    reader = _user(seeded_db)
    body = client.get(DETAIL_URL.format(point_id), headers=_bearer(reader)).json()
    assert body["has_pending_suggestion"] is False


def test_pending_flag_is_false_for_staff(client, seeded_db: Session) -> None:
    """⚠️ Mirrors `_refuse_second_pending`'s exemption. Staff submissions auto-merge and
    never queue, so a stale row of their own must not disable their own controls — and the
    two statements of the exemption have to agree, or the UI lies in one direction."""
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    mod = _user(seeded_db, UserRole.MODERATOR)
    _queue(seeded_db, mod, point_id)

    body = client.get(DETAIL_URL.format(point_id), headers=_bearer(mod)).json()
    assert body["has_pending_suggestion"] is False


def test_pending_flag_clears_once_the_request_is_resolved(client, seeded_db: Session) -> None:
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    user = _user(seeded_db)
    _queue(seeded_db, user, point_id)

    row = seeded_db.scalar(
        select(UtilityPointSuggestion).where(UtilityPointSuggestion.user_id == user.id)
    )
    row.status = SuggestionStatus.REJECTED
    seeded_db.flush()

    body = client.get(DETAIL_URL.format(point_id), headers=_bearer(user)).json()
    assert body["has_pending_suggestion"] is False


# --- `source` --------------------------------------------------------------------
#
# Where the point's data came from, rendered from the ingest adapter registry through the
# `utility_point_sources` ledger row. ⚠️ `null` means **contributed**, not unknown: a
# hand-entered point has no ledger row, because there is no sentinel "user" source. The
# client is what turns that absence into "Community".


def _ledger(db: Session, point_id: int, source: str, *, key: str = "abc") -> None:
    """A ledger row for a point, as an import would have left one."""
    db.add(
        UtilityPointSource(
            utility_point_id=point_id,
            source=source,
            external_id=None,
            natural_key=key,
            content_hash=uuid.uuid4().hex,
            snapshot={"name": "whatever the source last said"},
        )
    )
    db.flush()


def _imported(db: Session, name: str, source: str = "berlin_toilets") -> int:
    """A point as an import leaves it: attributed to the importer, carrying a ledger row."""
    point_id = _point_id(db, name)
    db.get(UtilityPoint, point_id).created_by = importer_account(db).id
    _ledger(db, point_id, source)
    return point_id


def _approved(db: Session, user: User, point_id: int) -> None:
    db.add(
        UtilityPointSuggestion(
            user_id=user.id,
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=point_id,
            suggested_data={"description": "Ask inside for the key."},
            status=SuggestionStatus.APPROVED,
        )
    )
    db.flush()


def test_a_contributed_point_has_no_source(client, seeded_db: Session) -> None:
    """The seed's points were never imported, so there is nothing to credit — and that is the
    answer, not a gap. Rendering it as "Community" is the client's job."""
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")

    assert client.get(DETAIL_URL.format(point_id)).json()["source"] is None


def test_an_imported_point_names_its_feed(client, seeded_db: Session) -> None:
    point_id = _imported(seeded_db, "Hauptbahnhof Public Toilets")

    source = client.get(DETAIL_URL.format(point_id)).json()["source"]

    assert source["key"] == "berlin_toilets"
    assert source["name"] == "Geoportal Berlin — Öffentliche Toiletten"
    assert source["licence"] == "DL-DE/Zero-2.0"
    # ⚠️ Null because DL-DE/Zero-2.0 is a public-domain dedication and demands none — the field
    # exists so an ODbL or CC-BY feed later is a data change, not a code change.
    assert source["attribution"] is None
    assert source["has_community_edits"] is False


def test_a_contributors_edit_shows_on_the_credit(client, seeded_db: Session) -> None:
    point_id = _imported(seeded_db, "Hauptbahnhof Public Toilets")
    _approved(seeded_db, _user(seeded_db), point_id)

    body = client.get(DETAIL_URL.format(point_id)).json()
    assert body["source"]["has_community_edits"] is True


def test_only_an_approved_change_counts_as_a_community_edit(client, seeded_db: Session) -> None:
    """A queued request has changed nothing yet, and a rejected one never will."""
    point_id = _imported(seeded_db, "Hauptbahnhof Public Toilets")
    _queue(seeded_db, _user(seeded_db), point_id)

    body = client.get(DETAIL_URL.format(point_id)).json()
    assert body["source"]["has_community_edits"] is False


def test_an_adopted_contribution_still_reads_as_community(client, seeded_db: Session) -> None:
    """⚠️ The case an approved-suggestion check alone would miss: a `CREATE_POINT` carries no
    `target_point_id`, so a point a contributor made and an admin later adopted into a feed
    would otherwise read as pure source data. The feed took the place over; it did not author it."""
    point_id = _point_id(seeded_db, "Hauptbahnhof Public Toilets")
    seeded_db.get(UtilityPoint, point_id).created_by = _user(seeded_db).id
    _ledger(seeded_db, point_id, "berlin_toilets")

    body = client.get(DETAIL_URL.format(point_id)).json()
    assert body["source"]["key"] == "berlin_toilets"
    assert body["source"]["has_community_edits"] is True


def test_a_retired_source_degrades_rather_than_failing(client, seeded_db: Session) -> None:
    """⚠️ A ledger row naming an adapter nobody registers any more must not 500 a card. The key is
    all the row itself knows, so the key is what it shows — the licence only the adapter knew."""
    point_id = _imported(seeded_db, "Hauptbahnhof Public Toilets", source="berlin_something_gone")

    resp = client.get(DETAIL_URL.format(point_id))

    assert resp.status_code == 200
    source = resp.json()["source"]
    assert source["key"] == source["name"] == "berlin_something_gone"
    assert source["licence"] is None
    assert source["attribution"] is None
