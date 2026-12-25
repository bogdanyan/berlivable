"""The Berlin cool-rooms adapter, swept over the whole committed feed.

`tests/fixtures/berlin_cool_rooms_wfs.json` is a capture of the live WFS response — all 140
features, verbatim apart from the `timeStamp`, which changes per request and would make the file
churn. Because `normalize()` is pure, the whole feed runs here with no database and no network.

Two of the classes below are regression tables rather than illustrations, and both exist because
this feed is read out of **upstream German prose**: `TestAmenityTags`, where a sentence's wording
decides what the map claims a venue has, and `TestAccessibility`, where three of the four values
contain the word the fourth one means. The last class is the only one
here that needs a database.
"""

import json
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import EventCategory
from app.db.models import Cluster, SuggestionType, UtilityPoint, UtilityPointSource
from app.db.seed import CLUSTER_BOUNDS, CLUSTER_NAME, TAGS
from app.ingest.berlin_cool_rooms import COOLING_TAG, BerlinCoolRoomsSource, _tags
from app.ingest.hours import parse_opening_hours
from app.ingest.keys import natural_key
from app.ingest.models import IngestError
from app.ingest.run import apply_document, plan_run
from app.ingest.season import split_season
from app.schemas.suggestions import SuggestRequest

FIXTURE = Path(__file__).parent / "fixtures" / "berlin_cool_rooms_wfs.json"
FEATURE_COUNT = 140

#: The two venues sharing Bat-Yam-Platz 1 — a seniors' centre and a library, 50 m apart inside one
#: complex, and the only pair in the whole feed within the matcher's radius of each other.
SAME_BUILDING = (
    "Seniorenfreizeitstätte Gemeinschaftshaus Gropiusstadt",
    "Gertrud-Junge-Bibliothek",
)


@pytest.fixture(scope="module")
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def source() -> BerlinCoolRoomsSource:
    return BerlinCoolRoomsSource()


@pytest.fixture(scope="module")
def records(source, raw):
    return source.normalize(raw)


@pytest.fixture(scope="module")
def by_name(records):
    return {record.payload.name: record for record in records}


@pytest.fixture(scope="module")
def with_source(records, raw):
    """Each record paired with the feature it came from, keyed on the feed's `id`.

    The ledger stores our normalized payload rather than the raw feed record, so a test that wants
    to assert *this German field became that column* has to go back to the fixture for the input
    side — there is deliberately nowhere else it survives.
    """
    features = {str(f["properties"]["id"]): f["properties"] for f in raw["features"]}
    return [(record, features[record.external_id]) for record in records]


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
        """⚠️ The CRS trap, as an assertion. Read as lon/lat, the feed's EPSG:25833 metres land in
        the Indian Ocean — this is the check that fails loudly if the reprojection is ever lost."""
        min_lon, min_lat, max_lon, max_lat = CLUSTER_BOUNDS
        for record in records:
            lon, lat = record.payload.coordinates
            assert min_lon <= lon <= max_lon, record.payload.name
            assert min_lat <= lat <= max_lat, record.payload.name

    def test_every_tag_exists_in_the_vocabulary(self, records):
        """An unknown tag name is a 400 at submit time, one record into the run — and this feed
        mines four of its five tags out of prose, so the vocabulary check earns its place here."""
        used = {tag.name for record in records for tag in record.payload.tags}
        assert used <= set(TAGS)

    def test_every_record_is_a_cooling_point(self, records):
        """The one tag that comes from the feed's identity rather than from a sentence in it."""
        assert all(record.payload.tags[0].name == COOLING_TAG for record in records)

    def test_every_record_has_a_natural_key_and_a_content_hash(self, records):
        assert all(record.natural_key and record.content_hash for record in records)

    def test_no_two_records_share_a_natural_key(self, records):
        """Indoor venues are named, not described, so the key discriminates."""
        assert len({record.natural_key for record in records}) == FEATURE_COUNT

    def test_external_ids_are_recorded_but_not_trusted(self, source, records):
        """⚠️ `id` runs 1…140 with no gaps — an export ordinal wearing an identifier's name."""
        assert source.external_id_is_stable is False
        assert all(record.external_id is not None for record in records)
        assert {int(record.external_id) for record in records} == set(range(1, FEATURE_COUNT + 1))

    def test_normalizing_twice_produces_identical_hashes(self, source, raw, records):
        """An unchanged feed must be a no-op (rule 3), which starts with a hash that does not
        wander between runs."""
        again = source.normalize(raw)
        assert [r.content_hash for r in again] == [r.content_hash for r in records]

    def test_the_natural_key_is_built_from_the_source_text(self, with_source):
        """⚠️ Not from `payload.name`: the title is *our* formatting and is free to be tuned, and
        keying identity on it would re-import every place the day it is."""
        record, properties = with_source[0]
        lon, lat = record.payload.coordinates
        assert record.natural_key == natural_key(lon, lat, properties["kuehle_raeume"].strip())


class TestFieldMapping:
    def test_the_venue_name_becomes_the_title(self, by_name):
        assert "Lindenkirche" in by_name

    def test_the_address_carries_the_street_and_the_district(self, by_name):
        assert by_name["Lindenkirche"].payload.address == (
            "Homburger Str. 48, 14197 Berlin, Charlottenburg-Wilmersdorf"
        )

    def test_the_note_becomes_the_description(self, by_name):
        assert by_name["Lindenkirche"].payload.description == (
            "Es erfolgt keine medizinische Betreuung."
        )

    def test_the_district_link_is_not_mapped(self, records, raw):
        """It is the *borough's* heat-protection page — a dozen URLs across 140 places — so it says
        nothing about this venue and would be noise on every card."""
        links = {f["properties"]["link"] for f in raw["features"]}
        assert len(links) < FEATURE_COUNT
        assert not any(
            link in (record.payload.description or "") for record in records for link in links
        )

    def test_nothing_claims_a_price(self, records):
        """The feed is silent on fees, and "Free" would be our claim rather than its."""
        assert all(record.payload.fees_desc is None for record in records)

    @pytest.mark.parametrize(
        "venue,title,kept",
        [
            # Every such name in the feed, and what each one drops.
            (
                "Stadtteilbibliothek Kaulsdorf-Nord, Im Forum Kienberg",
                "Stadtteilbibliothek Kaulsdorf-Nord",
                True,
            ),
            (
                "European School of Management and Technology (ESMT) im ehemaligen "
                "Staatsratsgebäude der DDR",
                "European School of Management and Technology",
                True,
            ),
            (
                "Rathaus Reinickendorf - Haupthalle (Foyer)",
                "Rathaus Reinickendorf - Haupthalle",
                True,
            ),
            ("Villa offensiv (offensiv’91 e. V.)", "Villa offensiv", True),
            # Nothing to cut.
            ("Lindenkirche", "Lindenkirche", False),
        ],
    )
    def test_the_title_trim_and_what_it_leaves_behind(self, by_name, venue, title, kept):
        """⚠️ The trimmed tail is not lost. The toilets adapter can leave it to `address`, which
        holds its full `standort`; here `address` is the street address, so the untrimmed name
        leads `description` instead — five records, each keeping a wing of a building or the
        operating association that the title dropped."""
        record = by_name[title]
        description = record.payload.description or ""
        assert description.startswith(venue.rstrip(".") + ".") is kept

    def test_the_whole_feed_stays_card_sized(self, records):
        lengths = sorted(len(record.payload.name) for record in records)
        assert lengths[-1] <= 70
        assert lengths[len(lengths) // 2] <= 35


class TestAccessibility:
    """⚠️ The trap this class exists for: `eingeschränkt rollstuhlgerecht` and `nicht
    rollstuhlgerecht` both *contain* `rollstuhlgerecht`, so a substring test flags 43 of 140
    records step-free that are not. And "limited" does not earn the flag either — `is_accessible`
    is a promise about step-free access, the same call the toilets adapter made on `barrierearm`.
    """

    @pytest.mark.parametrize(
        "value,expected",
        [
            ("rollstuhlgerecht", True),
            ("Rollstuhlgerecht", True),  # case is not a meaning
            ("eingeschränkt rollstuhlgerecht", False),
            ("nicht rollstuhlgerecht", False),
            ("", False),
            (None, False),
        ],
    )
    def test_only_the_unqualified_value_is_step_free(self, source, raw, value, expected):
        feature = json.loads(json.dumps(raw["features"][0]))
        feature["properties"]["rollstuhlgerechter_zugang"] = value
        [record] = source.normalize({**raw, "features": [feature], "numberMatched": 1})
        assert record.payload.is_accessible is expected

    def test_the_feed_splits_as_expected(self, records):
        counts = Counter(record.payload.is_accessible for record in records)
        assert counts == {True: 97, False: 43}


class TestAmenityTags:
    """⚠️ Mined from `hinweis`, which is a district's free text — so this table is the control.

    The negation guard is the load-bearing half: 15 of this feed's `WC` mentions are *accessibility*
    statements ("Es ist kein rollstuhlgerechtes WC vorhanden"), and without it every one of them
    would put a toilet on the map.
    """

    @pytest.mark.parametrize(
        "note,expected",
        [
            (
                "Eine Toilette und der Zugang zu Trinkwasser sind vorhanden.",
                ["toilet", "drinking_water"],
            ),
            (
                "Es gibt Trinkwasser, Sitzgelegenheiten, Toiletten und W-LAN.",
                ["toilet", "drinking_water", "wifi"],
            ),
            ("Es gibt WLAN und Beschäftigungsmöglichkeiten.", ["wifi"]),
            (
                "Es ist ein barrierefreies WC sowie ein Wickeltisch vorhanden.",
                ["toilet", "baby_changing"],
            ),
            ("Es ist ein rollstuhlgerechtes WC vorhanden.", ["toilet"]),
            # The negations, each a real sentence from the feed.
            ("Es ist kein rollstuhlgerechtes WC vorhanden.", []),
            ("Ein rollstuhlgerechtes WC ist nicht vorhanden.", []),
            ("Es ist keine Toilette vorhanden.", []),
            ("Das WC ist nur eingeschränkt mit Rollstühlen nutzbar.", []),
            # ⚠️ Deliberately blunt: a toilet does exist here, and we still refuse it. A tag the
            # map does not show costs less than one it shows falsely.
            ("Die Toiletten sind nicht rollstuhlgerecht zugänglich.", []),
            # One sentence grants, the next denies — which is why the split is per sentence.
            (
                "Es gibt Trinkwasser und Toiletten.\nEs ist kein rollstuhlgerechtes WC vorhanden.",
                ["toilet", "drinking_water"],
            ),
            ("Es erfolgt keine medizinische Betreuung.", []),
            ("", []),
        ],
    )
    def test_the_mapping(self, note, expected):
        names = [tag.name for tag in _tags({"hinweis": note})]
        assert names == [COOLING_TAG, *expected]

    def test_the_feed_yields_the_expected_counts(self, records):
        counts = Counter(tag.name for record in records for tag in record.payload.tags)
        assert counts == {
            "cooling": 140,
            "toilet": 91,
            "drinking_water": 71,
            "wifi": 38,
            "baby_changing": 2,
        }

    def test_no_socket_rule_was_invented(self, raw):
        """`device_charging` has no rule because not one record mentions a socket. Pinned so the
        reasoning survives: if this ever fails, the feed changed and the rule can be written."""
        notes = " ".join(f["properties"]["hinweis"] for f in raw["features"]).casefold()
        assert "steckdose" not in notes and "ladestation" not in notes


class TestOpeningHours:
    """The shapes this feed taught the parser, one by one."""

    def test_a_semicolon_is_a_line_break(self):
        parsed = parse_opening_hours("Mo - Do: 09:00 - 16:00 Uhr; \nFr: 09:00 - 12:00 Uhr")
        assert [rule.day_of_week for rule in parsed.rules] == [1, 2, 3, 4, 5]
        assert str(parsed.rules[-1].close_time) == "12:00:00"

    def test_a_semicolon_without_a_newline_is_still_a_line_break(self):
        assert parse_opening_hours("Mo: 10-14 Uhr; Di: 10-16 Uhr").rules

    def test_a_comma_day_list(self):
        parsed = parse_opening_hours("Mo, Di, Do: 12:00 - 19:00 Uhr")
        assert [rule.day_of_week for rule in parsed.rules] == [1, 2, 4]

    def test_a_comma_list_whose_members_are_ranges(self):
        parsed = parse_opening_hours("Mo-Di, Do-Fr: 10-19 Uhr")
        assert [rule.day_of_week for rule in parsed.rules] == [1, 2, 4, 5]

    def test_a_headless_line_continues_the_one_before_it(self):
        """⚠️ A lunch break, not an afternoon everybody gets.

        The `;` that splits a day's two windows is the same character that splits two days, so a
        line with no day head of its own has to inherit. Read as *every day* — which is what a
        headless line means only at the **start** of a value — this publishes Saturday and Sunday
        afternoons the feed never stated, over an office that is shut.
        """
        parsed = parse_opening_hours(
            "Mo, Di, Do: 10:00 - 13:00 Uhr;  14:00 - 17:00 Uhr\n"
            "Mi: 10:00 - 13:00 Uhr; 14:00 - 18:00 Uhr\n"
            "Fr: 10:00 - 14:00 Uhr"
        )
        assert [
            (rule.day_of_week, str(rule.open_time)[:5], str(rule.close_time)[:5])
            for rule in parsed.rules
        ] == [
            (1, "10:00", "13:00"),
            (1, "14:00", "17:00"),
            (2, "10:00", "13:00"),
            (2, "14:00", "17:00"),
            (3, "10:00", "13:00"),
            (3, "14:00", "18:00"),
            (4, "10:00", "13:00"),
            (4, "14:00", "17:00"),
            (5, "10:00", "14:00"),
        ]

    def test_the_feeds_only_lunch_break_reaches_the_record(self, by_name):
        record = by_name["Quartiersmanagement Donaustraße Nord"]
        rules = record.payload.operating_hours
        assert len(rules) == 9
        assert {rule.day_of_week for rule in rules} == {1, 2, 3, 4, 5}

    def test_a_value_that_names_no_day_at_all_is_still_every_day(self):
        """The other half of the inheritance rule: *first* line headless means all seven."""
        parsed = parse_opening_hours("08:00 Uhr - 20:00 Uhr")
        assert [rule.day_of_week for rule in parsed.rules] == [0, 1, 2, 3, 4, 5, 6]

    @pytest.mark.parametrize(
        "text",
        [
            # ⚠️ A holiday is not a weekday and the schema cannot hold one, so the value is refused
            # **whole** rather than read as a weekend.
            "Sa, So, Feiertage: 10:00 - 20:00 Uhr",
            "Mo - Fr: 09:00 - 17:00 Uhr (je nach Raumbelegung)",
            "an Hitzetagen ab 30°C, \nMo - Fr: 09:00 - 16:00 Uhr",
            "Mo - Fr: 08:00 Uhr bis Sonnenuntergang (mind. 18:00 Uhr)",
            "An Tagen mit Hitzewarnstufe: von 14:00 - 18:00 Uhr",
        ],
    )
    def test_prose_is_refused_whole(self, text):
        parsed = parse_opening_hours(text)
        assert parsed.rules == ()
        assert parsed.unparsed == text

    def test_unparsed_text_reaches_the_description(self, by_name):
        record = by_name["Museum - Gropius Bau"]
        assert record.payload.operating_hours is None
        assert (
            "Opening hours: Mo 12:00-20:00 Mi-Fr 12:00-20:00 Sa, So, Feiertage"
            in record.payload.description
        )

    def test_the_whole_feed_splits_into_the_expected_shapes(self, records):
        """The counts the parser's reach was agreed against, pinned so a change to it is a decision
        rather than a side effect."""
        scheduled = sum(1 for record in records if record.payload.operating_hours)
        assert (scheduled, FEATURE_COUNT - scheduled) == (111, 29)


class TestSeason:
    """The two month columns, read from
    a field that also carries the weekly schedule."""

    def test_a_leading_date_range_becomes_the_season(self):
        months, rest = split_season("01.06. - 31.08.: \nMo - Fr: 09:00 - 17:00 Uhr")
        assert months == [6, 8]
        assert rest.strip() == "Mo - Fr: 09:00 - 17:00 Uhr"

    def test_the_hours_under_it_still_parse(self, by_name):
        """⚠️ Which is the whole reason the split happens first: the parser is all-or-nothing, so a
        season line left in front of the schedule refuses the schedule with it."""
        record = next(r for r in by_name.values() if r.payload.season == [6, 8])
        assert record.payload.operating_hours

    @pytest.mark.parametrize(
        "text",
        [
            # Not a standalone line: a date *inside* an hours line is not an operating period.
            "Mo - Fr: 13:00 - 18:00 Uhr (bis 28.08. geöffnet)",
            "ab 01.05: Di: 14:00 - 16:00 Uhr",  # open-ended
            "Mo - Fr: 09:00 - 17:00 Uhr",
            "",
        ],
    )
    def test_what_is_not_a_season(self, text):
        months, rest = split_season(text)
        assert months is None
        assert rest == text

    def test_a_month_outside_the_calendar_is_text_not_a_season(self):
        months, rest = split_season("01.13. - 31.08.:\nMo: 9-17 Uhr")
        assert months is None
        assert rest.startswith("01.13.")

    def test_the_feed_carries_eight_of_them(self, records):
        seasons = [record.payload.season for record in records if record.payload.season]
        assert len(seasons) == 8
        assert all(season == [6, 8] for season in seasons)


class TestFailureClasses:
    """Feed-level problems stop the run; a per-feature problem costs one place. Both halves are
    `BerlinWfsSource`'s, and this feed is the third to rely on them."""

    def test_a_response_without_a_crs_is_refused(self, source, raw):
        with pytest.raises(IngestError, match="coordinate reference system"):
            source.normalize({key: value for key, value in raw.items() if key != "crs"})

    def test_a_truncated_feed_is_refused_rather_than_planned(self, source, raw):
        """⚠️ The dangerous one, because it looks healthy: every capped-off place is simply absent,
        which the merge reads as *removed upstream*."""
        with pytest.raises(IngestError, match="incomplete"):
            source.normalize({**raw, "features": raw["features"][:10]})

    def test_a_nameless_record_costs_one_place(self, source, raw, log_records):
        features = json.loads(json.dumps(raw["features"][:3]))
        features[1]["properties"]["kuehle_raeume"] = "  "
        records = source.normalize({**raw, "features": features, "numberMatched": 3})

        assert len(records) == 2
        skipped = [r for r in log_records if getattr(r, "event", None) == "ingest_records_skipped"]
        assert skipped and skipped[0].category == EventCategory.OPS.value

    def test_a_geometry_that_is_not_a_point_costs_one_place(self, source, raw):
        features = json.loads(json.dumps(raw["features"][:3]))
        features[0]["geometry"] = {"type": "LineString", "coordinates": [[1, 2], [3, 4]]}
        assert len(source.normalize({**raw, "features": features, "numberMatched": 3})) == 2


class TestTwoVenuesInOneBuilding:
    """These are indoor venues, so two
    records may share an address — here a seniors' centre and a library 50 m apart at
    Bat-Yam-Platz 1, the only pair in the feed inside `MATCH_RADIUS_M` of each other.

    Nothing global was tuned for them. The natural key separates them at tier 2, and in the spatial
    tier the name veto does: the two slugs score 0.13 against a `MIN_NAME_SIMILARITY` of 0.5.
    """

    @pytest.fixture
    def feed(self, raw) -> dict:
        features = [
            feature
            for feature in raw["features"]
            if feature["properties"]["kuehle_raeume"] in SAME_BUILDING
        ]
        assert len(features) == 2
        return {
            **{key: value for key, value in raw.items() if key != "features"},
            "features": features,
            "numberMatched": 2,
            "numberReturned": 2,
            "totalFeatures": 2,
        }

    def _cluster(self, session: Session) -> Cluster:
        cluster = session.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
        assert cluster is not None
        return cluster

    def _run(self, session: Session, source, feed: dict) -> dict[str, int]:
        cluster = self._cluster(session)
        document, _ = plan_run(session, source, source.normalize(feed), cluster)
        return apply_document(session, source, document, cluster)

    def test_they_do_not_collapse_into_one_point(self, seeded_db: Session, source, feed):
        outcome = self._run(seeded_db, source, feed)

        assert outcome["applied"] == 2
        rows = seeded_db.scalars(select(UtilityPointSource)).all()
        assert len(rows) == 2
        assert len({row.natural_key for row in rows}) == 2
        assert len({row.utility_point_id for row in rows}) == 2

        names = set(
            seeded_db.scalars(
                select(UtilityPoint.name).where(
                    UtilityPoint.id.in_([row.utility_point_id for row in rows])
                )
            ).all()
        )
        assert names == set(SAME_BUILDING)

    def test_a_re_run_leaves_both_alone(self, seeded_db: Session, source, feed):
        self._run(seeded_db, source, feed)
        before = dict(
            seeded_db.execute(
                select(UtilityPoint.id, UtilityPoint.updated_at).join(
                    UtilityPointSource,
                    UtilityPointSource.utility_point_id == UtilityPoint.id,
                )
            ).all()
        )

        outcome = self._run(seeded_db, source, feed)

        assert outcome["applied"] == 0
        after = dict(
            seeded_db.execute(
                select(UtilityPoint.id, UtilityPoint.updated_at).join(
                    UtilityPointSource,
                    UtilityPointSource.utility_point_id == UtilityPoint.id,
                )
            ).all()
        )
        assert after == before
