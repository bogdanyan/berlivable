"""The Berlin drinking-fountains adapter, swept over the whole committed feed.

`tests/fixtures/berlin_trinkwasserbrunnen_wfs.json` is a capture of the live WFS response — all 242
features, verbatim apart from the `timeStamp`, which changes per request and would make the file
churn. `normalize()` is pure, so the whole feed runs here with no database and no network.

The second feed is also the check on the *first* one's abstractions: everything in
`app.ingest.wfs`, `crs`, `keys` and `matching` is exercised again by a source it was not written
against, and the only per-feature failure cases repeated below are the ones this adapter decides
itself — the rest belong to `BerlinWfsSource` and are pinned in `test_ingest_toilets.py`.

The section at the bottom **needs a database**: a fountain is
closed out of season, which is a property of what lands in `utility_points`, not of what
`normalize()` returns.
"""

import json
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import literal, select, text
from sqlalchemy.orm import Session

from app.db.models import SuggestionType, UtilityPoint, UtilityPointSource
from app.db.seed import CLUSTER_BOUNDS, TAGS
from app.ingest.berlin_fountains import (
    _TITLE_LENGTH,
    DRINKING_WATER_TAG,
    FEES,
    NAME_PREFIX,
    OPERATOR,
    BerlinFountainsSource,
    parse_season,
)
from app.ingest.hours import parse_opening_hours
from app.ingest.keys import natural_key
from app.ingest.run import apply_document, plan_run
from app.ingest.text import short_location
from app.routers.utilities import _out_of_season_expression
from app.schemas.suggestions import SuggestedData, SuggestRequest
from tests.test_ingest_apply import cluster_of

FIXTURE = Path(__file__).parent / "fixtures" / "berlin_trinkwasserbrunnen_wfs.json"
FEATURE_COUNT = 242
SEARCH_URL = "/api/v1/utilities/search"

#: The feed's operating period, identical on all 242 records — May to October inclusive.
SEASON = [5, 10]
#: `nummer` 1: the Britzer Garten fountain, and one of the eight the feed reports as broken.
BRITZER_GARTEN = "1"


@pytest.fixture(scope="module")
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def source() -> BerlinFountainsSource:
    return BerlinFountainsSource()


@pytest.fixture(scope="module")
def records(source, raw):
    return source.normalize(raw)


@pytest.fixture(scope="module")
def with_source(records, raw):
    """Each record paired with the feature it came from, keyed on the feed's `nummer`.

    The ledger stores our normalized payload rather than the raw feed record, so a test that wants
    to assert *this German field became that column* has to go back to the fixture for the input
    side — there is deliberately nowhere else it survives.
    """
    features = {str(f["properties"]["nummer"]): f["properties"] for f in raw["features"]}
    return {record.external_id: (record, features[record.external_id]) for record in records}


class TestNormalizeSweep:
    def test_every_feature_becomes_a_record(self, records):
        assert len(records) == FEATURE_COUNT

    def test_every_payload_forms_a_valid_create_suggestion(self, records):
        """The payload is only useful if it can become the suggestion the importer submits.
        `cluster_id` is supplied here the way the planner supplies it — it is a database fact, so
        `normalize()` deliberately leaves it unset."""
        for record in records:
            SuggestRequest(
                suggestion_type=SuggestionType.CREATE_POINT,
                suggested_data=record.payload.model_copy(update={"cluster_id": 1}),
            )

    def test_every_coordinate_lands_inside_the_berlin_cluster(self, records):
        """⚠️ The CRS trap, as an assertion — on a second feed, which is what makes it a property of
        `BerlinWfsSource` rather than of the toilets adapter."""
        min_lon, min_lat, max_lon, max_lat = CLUSTER_BOUNDS
        for record in records:
            lon, lat = record.payload.coordinates
            assert min_lon <= lon <= max_lon, record.payload.name
            assert min_lat <= lat <= max_lat, record.payload.name

    def test_every_tag_exists_in_the_vocabulary(self, records):
        """An unknown tag name is a 400 at submit time, one record into a 242-record run."""
        used = {tag.name for record in records for tag in record.payload.tags}
        assert used == {DRINKING_WATER_TAG} <= set(TAGS)

    def test_every_record_has_a_natural_key_and_a_content_hash(self, records):
        assert all(record.natural_key and record.content_hash for record in records)

    def test_external_ids_are_recorded_but_not_trusted(self, source, records):
        """⚠️ `nummer` is 242 distinct values over 1…243 and looks far more like a real key than the
        toilets' `fid` — which changes nothing. An identifier is an export ordinal until proven
        otherwise, and being wrong about that duplicates every fountain on the map."""
        assert source.external_id_is_stable is False
        assert all(record.external_id is not None for record in records)
        assert len({record.external_id for record in records}) == FEATURE_COUNT

    def test_normalizing_twice_produces_identical_hashes(self, source, raw, records):
        """An unchanged feed must be a no-op (rule 3), which starts with a hash that does not
        wander between runs."""
        again = source.normalize(raw)
        assert [r.content_hash for r in again] == [r.content_hash for r in records]

    def test_two_fountains_in_one_park_share_a_title_and_not_an_identity(self, records):
        """The Bürgerpark pair trims to one display name. ⚠️ That is exactly why `natural_key` is
        built from the source's text and a geohash cell rather than from `payload.name`: they are
        two fountains, and a title is not an identity."""
        assert len({record.natural_key for record in records}) == FEATURE_COUNT
        titles = Counter(record.payload.name for record in records)
        assert titles["Öffentlicher Trinkbrunnen: Bürgerpark"] == 2

    def test_two_fountains_at_one_coordinate_stay_two_records(self, records):
        """⚠️ `nummer` 1 and 2 are published at the *same* geometry — the feed's own duplicate, and
        the fountains' version of the Olympiastadion cluster. The geohash cell is identical, so the
        name half of the key is the only thing keeping them apart; collapse them and the Britzer
        Garten pair would flip between the two on alternate runs."""
        cells = Counter(record.natural_key.split("|")[0] for record in records)
        pair = [r for r in records if r.external_id in {"1", "2"}]
        assert len(pair) == 2
        assert pair[0].payload.coordinates == pair[1].payload.coordinates
        assert pair[0].natural_key != pair[1].natural_key
        assert cells[pair[0].natural_key.split("|")[0]] >= 2


class TestFieldMapping:
    def test_the_name_states_the_category_then_the_place(self, with_source):
        record, props = with_source[BRITZER_GARTEN]
        assert record.payload.name == (
            f"{NAME_PREFIX}{short_location(props['standort'], max_length=_TITLE_LENGTH)}"
        )
        assert record.payload.name == "Öffentlicher Trinkbrunnen: Sangerhauser Weg/ Haselnussweg"

    def test_the_prefix_says_public_before_it_says_what(self, records):
        """⚠️ A product decision, not a formatting one: the map mixes public utilities with cafés and
        shops, and the first two words are what makes a fountain read as a public service."""
        assert NAME_PREFIX.startswith("Öffentlich")
        assert all(record.payload.name.startswith(NAME_PREFIX) for record in records)

    def test_the_address_is_the_full_location_plus_postcode_and_district(self, with_source):
        record, _ = with_source[BRITZER_GARTEN]
        assert record.payload.address == (
            "Sangerhauser Weg/ Haselnussweg (am Britzer Garten nahe Rosengarten), 12349 Neukölln"
        )

    def test_the_description_carries_the_model_the_operator_and_the_year(self, with_source):
        record, _ = with_source["2"]
        assert record.payload.description.splitlines() == [
            "Modell: Kaiser.",
            f"Betreiber: {OPERATOR}.",
            "Aufgestellt 1985.",
        ]

    def test_public_water_is_free(self, records):
        """There is no fee field to read: the dataset's own definition is that the water is free and
        publicly accessible, so the value is a constant rather than an inference."""
        assert {record.payload.fees_desc for record in records} == {FEES}

    def test_nothing_the_feed_is_silent_about_is_invented(self, records):
        """⚠️ Absent, not `False`. `is_accessible` dumps out of the snapshot entirely under
        `exclude_none=True`, so an unknown never reads as a promise and never diffs."""
        for record in records:
            assert record.payload.is_accessible is None
            assert record.payload.is_pet_allowed is None
            assert "is_accessible" not in record.payload.model_dump(exclude_none=True)

    def test_the_natural_key_comes_from_the_source_text_not_our_name(self, with_source):
        record, props = with_source[BRITZER_GARTEN]
        lon, lat = record.payload.coordinates
        assert record.natural_key == natural_key(lon, lat, props["standort"])
        assert record.natural_key != natural_key(lon, lat, record.payload.name)

    def test_the_external_id_is_the_feeds_own_number(self, with_source):
        record, props = with_source["7"]
        assert record.external_id == str(props["nummer"])


class TestSeason:
    """Parsing the operating period."""

    @pytest.mark.parametrize(
        "text,expected",
        [
            # What all 242 records actually say, trailing link and trailing spaces included.
            (
                "Betriebszeit: Mai bis Oktober, Link: https://www.bwb.de/de/trinkbrunnen.php  ",
                [5, 10],
            ),
            ("Betriebszeit: Juni bis September", [6, 9]),
            ("betriebszeit: apr bis okt", [4, 10]),
            ("Betriebszeit: März bis Dezember", [3, 12]),
        ],
    )
    def test_the_operating_period_parses(self, text, expected):
        assert parse_season(text) == parse_season(text).__class__(months=expected)

    @pytest.mark.parametrize(
        "text",
        [
            "Ganzjährig in Betrieb",
            "Betriebszeit: Mai bis Regenzeit",
            "Mai bis Oktober",  # no label: a sentence mentioning months is not an operating period
            "Link: https://www.bwb.de/de/trinkbrunnen.php",
        ],
    )
    def test_prose_is_refused_whole(self, text):
        """⚠️ All-or-nothing, exactly as `app.ingest.hours` refuses a value it cannot read. A
        half-read operating period is how a fountain ends up advertised in February."""
        parsed = parse_season(text)
        assert parsed.months is None
        assert parsed.unparsed == text

    def test_nothing_at_all_is_neither_months_nor_text(self):
        assert parse_season(None) == parse_season("   ")

    def test_the_whole_feed_is_in_season_may_to_october(self, records):
        assert {tuple(record.payload.season) for record in records} == {tuple(SEASON)}

    def test_a_running_fountain_is_open_around_the_clock(self, with_source):
        """Street furniture has no opening times, so the truthful weekly schedule is seven 24h
        rules — built by `parse_opening_hours("24h")`, so a fountain's week is byte-for-byte the
        week the toilets feed's 330 always-open records get, in the same fixed order
        `content_hash` is sensitive to."""
        record, _ = with_source["2"]
        rules = record.payload.operating_hours
        assert len(rules) == 7
        assert all(rule.is_24h for rule in rules)
        assert [rule.day_of_week for rule in rules] == [1, 2, 3, 4, 5, 6, 0]  # Mo…So
        assert rules == list(parse_opening_hours("24h").rules)

    def test_an_unreadable_operating_period_takes_the_hours_with_it(self, source, raw):
        """⚠️ The pair, not the season alone. Hours with no season would be a year-round "always
        open" built on a sentence nobody could read — so an unparseable period leaves the record
        with neither, and the text itself in `description` for a person to read."""
        feature = json_feature(raw, 0, informationen="Brunnen läuft, wenn er läuft")
        record = source.normalize(feature)[0]

        assert record.payload.season is None
        assert record.payload.operating_hours is None
        assert "Betriebszeitraum: Brunnen läuft, wenn er läuft." in record.payload.description


class TestOutOfService:
    """The 8 records the feed reports as broken, and the one thing the model cannot say."""

    def test_the_note_leads_the_description(self, with_source):
        record, props = with_source[BRITZER_GARTEN]
        assert props["einschraenkungen"] == "zur Zeit wegen Reparatur außer Betrieb"
        assert record.payload.description.startswith(
            "Derzeit außer Betrieb: zur Zeit wegen Reparatur außer Betrieb."
        )

    def test_a_broken_fountain_keeps_its_season_and_loses_its_hours(self, with_source):
        """⚠️ `is_open_now` is `CASE(out_of_season → false, has_hours → is_open, else null)` and
        every schedule row is an *open* window, so "closed for repairs" cannot be expressed. A 24h
        week here would print **Open now** over a fountain somebody has taped shut; no hours answers
        *unknown*, and out of season the season arm still answers closed."""
        broken, _ = with_source[BRITZER_GARTEN]
        assert broken.payload.operating_hours is None
        assert broken.payload.season == SEASON

    def test_only_the_records_the_feed_restricts_lose_their_hours(self, records, with_source):
        restricted = {
            external_id
            for external_id, (_, props) in with_source.items()
            if (props.get("einschraenkungen") or "").strip()
        }
        without_hours = {r.external_id for r in records if not r.payload.operating_hours}
        assert without_hours == restricted
        assert len(restricted) == 8


class TestPerFeatureFailures:
    """One unusable feature costs one place, never the run — the adapter's own half of it."""

    def test_a_feature_with_no_name_is_skipped(self, source, raw):
        """`standort` is the whole identity of a fountain: without it there is no natural key and
        nowhere to send anyone."""
        damaged = json_feature(raw, 0, standort="   ", whole=True)
        assert len(source.normalize(damaged)) == FEATURE_COUNT - 1

    def test_the_adapter_bounds_every_text_field_it_writes(self):
        """An over-long feed value should cost formatting, not a record: `name`, `address` and
        `description` are all trimmed to their column bounds on the way out."""
        record = BerlinFountainsSource()._record(
            {
                "standort": "Sangerhauser Weg " * 1000,
                "trinkbrunnenart": "Kaiser " * 1000,
                "einschraenkungen": "außer Betrieb " * 1000,
                "bezirk": "Neukölln " * 100,
                "postleitzahl": 12349,
            },
            lon=13.415048,
            lat=52.431351,
        )
        SuggestedData(**record.payload.model_dump())  # the bounds are the schema's, re-asserted

    def test_a_postcode_that_is_not_one_is_left_out_of_the_address(self, source):
        record = source._record(
            {"standort": "Leon-Jessel-Platz", "bezirk": "Charlottenburg", "postleitzahl": True},
            lon=13.31,
            lat=52.49,
        )
        assert record.payload.address == "Leon-Jessel-Platz, Charlottenburg"


def json_feature(raw: dict, index: int, *, whole: bool = False, **properties):
    """The feed with one feature's properties overridden — as a one-feature collection by default.

    The paging counters are rewritten with it: a response whose counts disagree with its contents
    is refused outright, and rightly, since that is what a truncated feed looks like.
    """
    features = list(raw["features"]) if whole else [raw["features"][index]]
    edited = dict(features[index if whole else 0])
    edited["properties"] = {**edited["properties"], **properties}
    features[index if whole else 0] = edited
    return {
        **{key: value for key, value in raw.items() if key != "features"},
        "features": features,
        "numberMatched": len(features),
        "numberReturned": len(features),
        "totalFeatures": len(features),
    }


# --- a fountain is closed out of season ------------------------------------------


@pytest.fixture
def imported(seeded_db: Session, source, raw):
    """A slice of the feed planned and applied against the seeded database, as a run would."""
    feed = json_feature(raw, 0, whole=False)  # the Britzer Garten fountain: in the feed, broken
    working = json_feature(raw, 1)["features"][0]
    feed = {
        **feed,
        "features": [*feed["features"], working],
        "numberMatched": 2,
        "numberReturned": 2,
        "totalFeatures": 2,
    }

    cluster = cluster_of(seeded_db)
    records = source.normalize(feed)
    document, _ = plan_run(seeded_db, source, records, cluster)
    outcome = apply_document(seeded_db, source, document, cluster)
    assert outcome["applied"] == 2

    points = {
        row.external_id: seeded_db.get(UtilityPoint, row.utility_point_id)
        for row in seeded_db.scalars(select(UtilityPointSource)).all()
    }
    return points[BRITZER_GARTEN], points["2"]


def out_of_season_months(db: Session, point_id: int) -> set[int]:
    """The months in which this point reads as out of season, straight from the SQL."""
    return {
        month
        for month in range(1, 13)
        if db.execute(
            select(_out_of_season_expression(literal(month))).where(UtilityPoint.id == point_id)
        ).scalar_one()
    }


def test_an_imported_fountain_carries_the_feeds_season(imported, seeded_db: Session):
    broken, working = imported
    for point in (broken, working):
        assert (point.season_start_month, point.season_end_month) == tuple(SEASON)


def test_an_imported_fountain_is_shut_outside_may_to_october(imported, seeded_db: Session):
    """⚠️ Asserted over all twelve months rather than against today: a run-date-relative check can
    only ever exercise the month the suite happens to run in, and the season is the whole point of
    this adapter."""
    broken, working = imported
    for point in (broken, working):
        assert out_of_season_months(seeded_db, point.id) == {1, 2, 3, 4, 11, 12}


def test_the_search_answers_open_in_season_and_unknown_for_a_broken_fountain(
    client, seeded_db: Session, imported
):
    """The same rule through the endpoint the app reads. Out of season both fountains are a
    concrete `false`; in season the working one is `true` (it is 24h) and the broken one is
    `null` — never `true`, which is the whole reason its hours were dropped."""
    broken, working = imported
    berlin_now = seeded_db.execute(text("SELECT (now() AT TIME ZONE 'Europe/Berlin')")).scalar_one()
    in_season = SEASON[0] <= berlin_now.month <= SEASON[1]

    body = client.post(
        SEARCH_URL, json={"attribute_filters": {"cluster_id": working.cluster_id}}
    ).json()
    states = {f["id"]: f["properties"]["is_open_now"] for f in body["features"]}

    assert states[working.id] is (True if in_season else False)
    assert states[broken.id] is (None if in_season else False)
