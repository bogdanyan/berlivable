"""The words the import adds to a place are German, and places imported with the earlier English
words are updated in place."""

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    Cluster,
    SuggestionType,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointSource,
    UtilityPointSuggestion,
)
from app.db.seed import CLUSTER_NAME, seed_reference
from app.db.suggestions import resolve_suggestion, submit_suggestion
from app.ingest.accounts import importer_account
from app.ingest.keys import content_hash
from app.ingest.models import NormalizedRecord
from app.ingest.run import apply_document, plan_run
from app.ingest.sources import get_source
from app.ingest.wording import only_wording_changed
from app.schemas.suggestions import SuggestedData, SuggestRequest

FIXTURES = Path(__file__).parent / "fixtures"
FEEDS = {
    "berlin_toilets": "berlin_toilets_wfs.json",
    "berlin_fountains": "berlin_trinkwasserbrunnen_wfs.json",
    "berlin_cool_rooms": "berlin_cool_rooms_wfs.json",
}
#: Every word an adapter may add to the feed's own text.
OUR_WORDS = set(
    "Öffentliche Toilette Öffentlicher Trinkbrunnen Betreiber Berliner Wasserbetriebe "
    "Modell Aufgestellt Öffnungszeiten Betriebszeitraum Derzeit außer Betrieb Kostenlos "
    "Zahlung".split()
)
#: The earlier wording, as (field, German, English) at the start of a line.
EARLIER = [
    ("name", "Öffentliche Toilette: ", "Public toilet: "),
    ("name", "Öffentlicher Trinkbrunnen: ", "Public drinking fountain: "),
    ("description", "Betreiber: ", "Operated by "),
    ("description", "Modell: ", "Model: "),
    ("description", "Aufgestellt ", "Installed "),
    ("description", "Öffnungszeiten: ", "Opening hours: "),
    ("description", "Betriebszeitraum: ", "Operating period: "),
    ("description", "Derzeit außer Betrieb: ", "Currently out of service: "),
    ("fees_desc", "Kostenlos", "Free"),
    ("fees_desc", "Zahlung: ", "Payment: "),
]
TEXT_FIELDS = ("name", "description", "address", "fees_desc")


def load(key: str) -> tuple[dict, list[NormalizedRecord]]:
    raw = json.loads((FIXTURES / FEEDS[key]).read_text(encoding="utf-8"))
    return raw, get_source(key).normalize(raw)


def words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+", text))


def in_english(record: NormalizedRecord) -> NormalizedRecord:
    """The record as the import wrote it with English words, hash included."""
    texts = {field: getattr(record.payload, field) for field in TEXT_FIELDS}
    for field, german, english in EARLIER:
        if texts[field]:
            texts[field] = re.sub(rf"^{re.escape(german)}", english, texts[field], flags=re.M)
    if texts["fees_desc"]:
        texts["fees_desc"] = re.sub(r"^(\d+),(\d\d) €", r"\1.\2 €", texts["fees_desc"])
    payload = record.payload.model_copy(update=texts)
    return NormalizedRecord(
        external_id=record.external_id,
        natural_key=record.natural_key,
        content_hash=content_hash(payload.model_dump(mode="json", exclude_none=True)),
        payload=payload,
    )


@pytest.fixture
def map_db(db_session: Session) -> Session:
    """The map without sample places, which would conflict with real ones nearby."""
    seed_reference(db_session)
    return db_session


def update(session: Session, key: str, records: list[NormalizedRecord]):
    """Plan and apply the records; the document and how many were written."""
    source = get_source(key)
    cluster = session.scalars(select(Cluster).where(Cluster.name == CLUSTER_NAME)).one()
    document, _ = plan_run(session, source, records, cluster)
    return document, apply_document(session, source, document, cluster)["applied"]


@pytest.mark.parametrize("key", FEEDS)
def test_every_word_is_from_the_feed_or_german(key: str) -> None:
    raw, records = load(key)
    # Compared with the whole feed: a record is never cut in the middle of a word it does not hold.
    source_words = words(json.dumps(raw, ensure_ascii=False).replace("\\n", " "))
    ours = OUR_WORDS | source_words
    foreign = {
        word
        for record in records
        for field in TEXT_FIELDS
        for word in words(getattr(record.payload, field) or "") - ours
    }
    assert records and foreign == set()

    earlier = tuple(english for _, _, english in EARLIER)
    for record in records:
        for field in TEXT_FIELDS:
            for line in (getattr(record.payload, field) or "").splitlines():
                assert not line.startswith(earlier)
    assert not any(tag.description for record in records for tag in record.payload.tags or [])


@pytest.mark.parametrize("key", FEEDS)
def test_an_update_translates_places_without_duplicates(key: str, map_db: Session) -> None:
    _, records = load(key)
    before = [in_english(record) for record in records]
    assert update(map_db, key, before)[1] == len(records)

    ledger = {
        row.natural_key: row
        for row in map_db.scalars(
            select(UtilityPointSource).where(UtilityPointSource.source == key)
        )
    }
    old = {record.natural_key: record for record in before}
    for natural_key, row in ledger.items():
        # The place and its ledger row both hold the earlier words.
        point = map_db.get(UtilityPoint, row.utility_point_id)
        for field in ("name", "description", "fees_desc"):
            assert getattr(point, field) == getattr(old[natural_key].payload, field)
            assert row.snapshot.get(field) == getattr(old[natural_key].payload, field)
    changed = {
        record.natural_key: {
            field
            for field in TEXT_FIELDS
            if getattr(record.payload, field) != getattr(old[record.natural_key].payload, field)
        }
        for record in records
    }
    assert any(changed.values())

    total = map_db.scalar(select(func.count()).select_from(UtilityPoint))
    document, applied = update(map_db, key, records)
    expected = sum(1 for fields in changed.values() if fields)
    assert {k: v for k, v in document.counts.items() if v} == {
        "update": expected,
        **({"skip": len(records) - expected} if expected < len(records) else {}),
    }
    planned = {i.natural_key: set(i.changes) for i in document.items if i.changes}
    assert planned == {k: fields for k, fields in changed.items() if fields}

    assert applied == expected
    map_db.expire_all()
    assert map_db.scalar(select(func.count()).select_from(UtilityPoint)) == total
    for record in records:
        point = map_db.get(UtilityPoint, ledger[record.natural_key].utility_point_id)
        for field in ("name", "description", "fees_desc"):
            assert getattr(point, field) == getattr(record.payload, field)


def test_a_change_of_the_source_is_not_mistaken_for_wording() -> None:
    assert only_wording_changed("name", "Public toilet: Park", "Öffentliche Toilette: Park")
    assert not only_wording_changed("name", "Public toilet: Park", "Öffentliche Toilette: Platz")
    assert not only_wording_changed("fees_desc", "Free", "0,50 €")


def test_a_community_correction_survives_the_translation(map_db: Session) -> None:
    """Only our words changed, not the source, so the corrected field is left alone."""
    _, records = load("berlin_fountains")
    record = records[0]
    update(map_db, "berlin_fountains", [in_english(record)])
    point_id = map_db.scalars(select(UtilityPointSource.utility_point_id)).one()
    user = User(username="helper", email="helper@example.com", role=UserRole.USER)
    map_db.add(user)
    map_db.commit()

    def correct(**fields: str) -> None:
        submit_suggestion(
            map_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.EDIT_POINT,
                target_point_id=point_id,
                suggested_data=SuggestedData(**fields),
            ),
            user=user,
        )
        resolve_suggestion(
            map_db,
            suggestion_id=map_db.scalars(
                select(UtilityPointSuggestion.id).where(UtilityPointSuggestion.user_id == user.id)
            ).one(),
            moderator=importer_account(map_db),
            approve=True,
            reason=None,
        )

    correct(name="Brunnen am Rosengarten")
    document, _ = update(map_db, "berlin_fountains", [record])

    assert [set(item.changes) for item in document.items] == [{"description", "fees_desc"}]
    point = map_db.get(UtilityPoint, point_id)
    map_db.refresh(point)
    assert point.name == "Brunnen am Rosengarten"
    assert point.description == record.payload.description
    assert point.fees_desc == "Kostenlos"

    # The next run finds nothing left to do.
    document, applied = update(map_db, "berlin_fountains", [record])
    assert applied == 0 and document.counts["skip"] == 1
