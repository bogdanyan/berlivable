"""The Berlin toilets adapter, swept over the whole committed feed.

`tests/fixtures/berlin_toilets_wfs.json` is a capture of the live WFS response — all 537 features,
verbatim apart from the paging `links` and the `timeStamp`, which change per request and would make
the file churn. Because `normalize()` is pure, the whole feed runs here in the unit suite with no
database and no network: an adapter bug shows up on every record at once rather than halfway
through a production run.
"""

import json
from collections import Counter
from pathlib import Path

import pytest

from app.core.logging import EventCategory
from app.db.models import SuggestionType
from app.db.seed import CLUSTER_BOUNDS, TAGS
from app.ingest.berlin_toilets import (
    _TITLE_LENGTH,
    BABY_CHANGING_TAG,
    NAME_PREFIX,
    TOILET_TAG,
    BerlinToiletsSource,
    _fees,
)
from app.ingest.hours import parse_opening_hours
from app.ingest.keys import content_hash, natural_key
from app.ingest.models import IngestError
from app.ingest.text import short_location
from app.schemas.suggestions import SuggestedData, SuggestRequest

FIXTURE = Path(__file__).parent / "fixtures" / "berlin_toilets_wfs.json"
FEATURE_COUNT = 537

#: The point every other assertion here is anchored on: fid 2, the WC-Center at Alexanderplatz.
ALEXANDERPLATZ = "WC-Center Alexanderplatz 1"


@pytest.fixture(scope="module")
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def source() -> BerlinToiletsSource:
    return BerlinToiletsSource()


@pytest.fixture(scope="module")
def records(source, raw):
    return source.normalize(raw)


@pytest.fixture(scope="module")
def by_name(records):
    return {record.payload.name: record for record in records}


@pytest.fixture(scope="module")
def with_source(records, raw):
    """Each record paired with the feature it came from, keyed on the feed's `fid`.

    The ledger stores our normalized payload rather than the raw feed record, so a test that wants
    to assert *this German field became that column* has to go back to the fixture for the input
    side — there is deliberately nowhere else it survives.
    """
    features = {str(f["properties"]["fid"]): f["properties"] for f in raw["features"]}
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
        """An unknown tag name is a 400 at submit time, one record into the run."""
        used = {tag.name for record in records for tag in record.payload.tags}
        assert used <= set(TAGS)

    def test_every_record_has_a_natural_key_and_a_content_hash(self, records):
        assert all(record.natural_key and record.content_hash for record in records)

    def test_external_ids_are_recorded_but_not_trusted(self, source, records):
        """⚠️ `fid` spans 2…7055 across 537 records — an export ordinal. It is stored so the merge
        can rewrite it after a re-match, and never used to decide identity."""
        assert source.external_id_is_stable is False
        assert all(record.external_id is not None for record in records)

    def test_normalizing_twice_produces_identical_hashes(self, source, raw, records):
        """An unchanged feed must be a no-op (rule 3), which starts with a hash that does not
        wander between runs."""
        again = source.normalize(raw)
        assert [r.content_hash for r in again] == [r.content_hash for r in records]

    def test_the_two_duplicate_addresses_are_still_two_places_each(self, records, with_source):
        """⚠️ Berlin publishes two facilities at one `standort` twice over — a Berliner Toilette and
        a free pissoir about 4 m away, at Trakehner Allee and at S-Bhf. Olympiastadion. They are
        different places, so they must not share an identity: keyed on the address alone the second
        of each pair spends every run as a conflict, and answering it either way is wrong (created,
        two ledger rows share one key and *both* records resolve ambiguously ever after; dismissed,
        the place never lands). `symbol` is what separates them."""
        assert len({record.natural_key for record in records}) == len(records)
        by_fid = {props["fid"]: record for record, props in with_source}
        for toilette, pissoir in ((162, 274), (273, 276)):
            assert by_fid[toilette].payload.address == by_fid[pissoir].payload.address
            assert by_fid[toilette].natural_key != by_fid[pissoir].natural_key


class TestShortLocation:
    """`standort` says *where relative to what*; a card title wants the place.

    Each case below is a real record that is easy to trim wrongly. The trim itself lives in
    `app.ingest.text`, where the fountains feed shares it — these cases stay here, because they are
    what *this* feed taught it.
    """

    @pytest.mark.parametrize(
        "standort,expected",
        [
            ("S-Bhf. Zehlendorf, Teltower Damm 37-39 ggü. Machnower Str.", "S-Bhf. Zehlendorf"),
            ("Seestr. 94 Mittelinsel hinter Müllerstr.", "Seestr. 94"),
            # ⚠️ German street abbreviations keep their period — "Burgstr" is not a word.
            ("Burgstr. (James-Simon-Park) ggü. 28", "Burgstr."),
            ("Skalitzer Str. ggü. 6 hinter Lausitzer Platz", "Skalitzer Str."),
            # ⚠️ `am`/`im`/`an der` belong to the name, and cutting on them left a bare noun.
            ("Park am Gleisdreieck, Westpark", "Park am Gleisdreieck"),
            ("Café im Park am Buschkrug", "Café im Park am Buschkrug"),
            ("Bibliothek am Luisenbad, Badstraße 39", "Bibliothek am Luisenbad"),
            (
                "Eingangsbereich Wuhlheide an der Treskowallee",
                "Eingangsbereich Wuhlheide an der Treskowallee",
            ),
            # A postcode is noise in a title.
            ("Friedhof Adlershof, Friedlander Straße 156, 12489 Berlin", "Friedhof Adlershof"),
            (
                "Gemeinschaftshaus Lichtenrade Barnetstraße 11, 12305 Berlin",
                "Gemeinschaftshaus Lichtenrade Barnetstraße 11",
            ),
            # Nothing to cut.
            ("WC-Center Alexanderplatz 1", "WC-Center Alexanderplatz 1"),
            ("Museumsinsel, Am Lustgarten vor Bodestr. (neben Berliner Dom)", "Museumsinsel"),
        ],
    )
    def test_the_trim(self, standort, expected):
        assert short_location(standort, max_length=_TITLE_LENGTH) == expected

    def test_a_trim_that_would_empty_the_string_keeps_it(self):
        assert short_location(", vor irgendwas", max_length=_TITLE_LENGTH) == ", vor irgendwas"

    def test_the_whole_feed_stays_card_sized(self, records):
        """Pinned as a distribution, so a future tweak that re-lengthens the tail fails rather than
        merely looking different in a screenshot."""
        lengths = sorted(len(record.payload.name) for record in records)
        assert lengths[len(lengths) // 2] <= 40  # median, prefix included
        assert lengths[-1] <= 90


class TestFieldMapping:
    def test_the_name_states_the_category_then_the_place(self, by_name):
        assert by_name[f"Öffentliche Toilette: {ALEXANDERPLATZ}"].payload.name.startswith(
            NAME_PREFIX
        )

    def test_the_address_is_the_full_location_plus_the_district(self, by_name):
        """What the trim dropped is not lost — it lands on the line under the title."""
        assert by_name["Öffentliche Toilette: Museumsinsel"].payload.address == (
            "Museumsinsel, Am Lustgarten vor Bodestr. (neben Berliner Dom), Mitte"
        )

    def test_description_names_the_model_and_the_operator(self, by_name):
        assert by_name[f"Öffentliche Toilette: {ALEXANDERPLATZ}"].payload.description == (
            "WC-Center.\nBetreiber: Wall GmbH."
        )

    def test_a_priced_toilet_states_its_fee_and_payment_method(self, by_name):
        assert (
            by_name[f"Öffentliche Toilette: {ALEXANDERPLATZ}"].payload.fees_desc
            == "0,50 € (Bargeld)"
        )

    def test_a_free_toilet_says_so_rather_than_quoting_zero(self, with_source):
        free = [r for r, props in with_source if props.get("nutzungsentgelt") == 0]
        assert free and all(r.payload.fees_desc == "Kostenlos" for r in free)

    @pytest.mark.parametrize(
        "fee,payment,expected",
        [
            (0, "Bar", "Kostenlos"),
            (0.5, "Karte/App", "0,50 € (Karte/App)"),
            (1, None, "1,00 €"),
            # ⚠️ The feed is district-maintained free text upstream, and German decimals carry a
            # comma. `f"{'0,50':.2f}"` is a `ValueError`, which took the whole run down with it.
            ("0,50", None, "0,50 €"),
            ("2.00", "Bar", "2,00 € (Bar)"),
            # Not a number at all: kept verbatim, because the feed still said something a reader
            # can use and we would otherwise publish the place as free.
            ("auf Anfrage", "Bar", "auf Anfrage (Bar)"),
            ("", "Bar", "Kostenlos"),
            (None, "Bar/Karte", "Zahlung: Bar/Karte"),
            (None, None, None),
        ],
    )
    def test_the_fee_survives_every_spelling_the_feed_could_use(self, fee, payment, expected):
        assert _fees({"nutzungsentgelt": fee, "zahlungsart": payment}) == expected

    def test_accessibility_follows_the_strict_field_only(self, with_source):
        """`barrierefrei` is step-free; `barrierearm` is merely low-barrier and is a
        separate field. Only the stricter one earns the flag."""
        accessible = [(r, p) for r, p in with_source if r.payload.is_accessible]
        assert len(accessible) == 372
        assert all(props["barrierefrei"] == "ja" for _, props in accessible)

    def test_a_changing_table_adds_the_second_tag(self, with_source):
        with_table = [r for r, props in with_source if props.get("wickeltisch") == "ja"]
        assert len(with_table) == 145
        for record in with_table:
            assert [tag.name for tag in record.payload.tags] == [TOILET_TAG, BABY_CHANGING_TAG]

    def test_every_record_is_tagged_a_toilet(self, records):
        assert all(record.payload.tags[0].name == TOILET_TAG for record in records)


class TestLedgerIdentity:
    def test_the_natural_key_is_built_from_the_source_text_not_our_name(self, with_source):
        """⚠️ The property the ledger rests on: the display name is our formatting, so keying on it
        would re-identify every row the day the prefix or the trim is tuned — and re-import every
        place as a duplicate."""
        record, props = with_source[0]
        lon, lat = record.payload.coordinates
        assert record.natural_key == natural_key(lon, lat, f"{props['standort']} {props['symbol']}")
        assert record.natural_key != natural_key(lon, lat, record.payload.name)

    def test_the_stored_snapshot_is_the_payload_and_round_trips(self, records):
        """The ledger's `snapshot` column holds this dump, and the merge re-reads it to diff — so it
        has to survive the round trip through the same schema the merge re-validates with."""
        dumped = records[0].payload.model_dump(mode="json", exclude_none=True)
        assert SuggestedData(**dumped) == records[0].payload
        assert content_hash(dumped) == records[0].content_hash


class TestOpeningHours:
    def test_24h_becomes_seven_always_open_rules(self):
        parsed = parse_opening_hours("24h")
        assert parsed.unparsed is None
        assert len(parsed.rules) == 7
        assert {rule.day_of_week for rule in parsed.rules} == set(range(7))
        assert all(rule.is_24h for rule in parsed.rules)

    def test_a_day_range_over_two_lines_parses(self):
        parsed = parse_opening_hours("Mo-Sa 07:00-22:00\nSo 10:00-22:00")
        assert parsed.unparsed is None
        windows = {r.day_of_week: (str(r.open_time), str(r.close_time)) for r in parsed.rules}
        assert windows[1] == ("07:00:00", "22:00:00")  # Monday
        assert windows[6] == ("07:00:00", "22:00:00")  # Saturday
        assert windows[0] == ("10:00:00", "22:00:00")  # Sunday

    @pytest.mark.parametrize(
        "text,days,window",
        [
            ("Mo-Sa: 10-19 Uhr", 6, ("10:00:00", "19:00:00")),
            ("Mo-Fr 06:30-21:30 Uhr", 5, ("06:30:00", "21:30:00")),
            ("Mo-So 10:00-18.30 ", 7, ("10:00:00", "18:30:00")),
            ("6-20 Uhr", 7, ("06:00:00", "20:00:00")),
            ("08:00 Uhr - 20:00 Uhr", 7, ("08:00:00", "20:00:00")),
        ],
    )
    def test_the_loose_spellings_of_the_same_shape_parse(self, text, days, window):
        """Bare hours, a trailing `Uhr`, a dotted minute, a missing day prefix: the feed writes one
        shape five ways, and none of them is ambiguous."""
        parsed = parse_opening_hours(text)
        assert parsed.unparsed is None
        assert len(parsed.rules) == days
        assert all((str(r.open_time), str(r.close_time)) == window for r in parsed.rules)

    def test_an_overnight_window_is_kept_as_one(self):
        parsed = parse_opening_hours("Mo-Sa 17:00-00:00")
        assert len(parsed.rules) == 6
        assert (str(parsed.rules[0].open_time), str(parsed.rules[0].close_time)) == (
            "17:00:00",
            "00:00:00",
        )

    def test_a_full_day_window_becomes_the_24h_rule(self):
        """`0-24 Uhr` describes an always-open day; as a window it would be zero seconds long, which
        the schema refuses outright."""
        parsed = parse_opening_hours("Mo-Fr 0-24 Uhr")
        assert all(rule.is_24h for rule in parsed.rules)

    @pytest.mark.parametrize(
        "text",
        [
            "Öffnungszeiten Friedhof",
            "Mit Schlüssel während Trauerfeiern",
            "bei Veranstaltungen",
            "April-Sept. 07:00 -22:00 \nOkt. - März 08:00-20:00",
            "Mo, Mi, Fr: 08:00-15:00; Di, Do: 10:00-18:00 (Öffnungszeiten des Bürgeramts)",
        ],
    )
    def test_prose_is_refused_whole(self, text):
        """⚠️ All-or-nothing. Half-parsing the seasonal line would publish summer hours as the
        year-round truth, and a confidently wrong "open now" is worse than none."""
        parsed = parse_opening_hours(text)
        assert parsed.rules == ()
        assert parsed.unparsed == text

    def test_nothing_at_all_is_neither_rules_nor_text(self):
        assert parse_opening_hours(None) == parse_opening_hours("   ")

    def test_unparsed_text_reaches_the_description(self, with_source):
        """Which is the point of refusing it: a person can still read what the parser would not
        guess at."""
        cemetery = next(
            r
            for r, props in with_source
            if props.get("oeffnungszeiten") == "während Öffnungszeiten Friedhof"
        )
        assert cemetery.payload.operating_hours is None
        assert "Öffnungszeiten: während Öffnungszeiten Friedhof." in cemetery.payload.description

    def test_the_whole_feed_splits_into_the_expected_shapes(self, records):
        """The counts the PO agreed the parser's reach against, pinned so a change to it is a
        decision rather than a side effect.
        """
        shapes = Counter()
        for record in records:
            hours = record.payload.operating_hours or []
            shapes["season"] += record.payload.season is not None
            if not hours:
                shapes["none"] += 1
            elif all(rule.is_24h for rule in hours):
                shapes["always open"] += 1
            else:
                shapes["scheduled"] += 1
        assert shapes == {"always open": 319, "none": 136, "scheduled": 82, "season": 15}

    def test_wrapping_a_day_range_reads_as_a_weekend(self):
        parsed = parse_opening_hours("Sa-So 10-19 Uhr")
        assert {rule.day_of_week for rule in parsed.rules} == {6, 0}

    def test_rules_come_back_in_canonical_order(self):
        """Sorted by day, not by the order the lines arrived. `So` leads because the DBML numbers
        Sunday 0 — the point is that the sequence is a function of the *content*."""
        parsed = parse_opening_hours("Sa 9-13\nMo-Fr 8-18\nSo 10-12")
        assert [rule.day_of_week for rule in parsed.rules] == [0, 1, 2, 3, 4, 5, 6]

    def test_the_same_week_written_in_another_order_hashes_the_same(self):
        """⚠️ What the ordering is *for*. `content_hash` is order-sensitive inside a list (it has to
        be — see `test_ingest.py`), so without a canonical rule order a source that reshuffles its
        `oeffnungszeiten` lines between exports would read as a change on every record it did it to,
        and the "unchanged feed writes nothing" short-circuit would never fire."""
        one = parse_opening_hours("Mo-Fr 8-18\nSa 9-13")
        other = parse_opening_hours("Sa 9-13\nMo-Fr 8-18")
        assert content_hash([r.model_dump(mode="json") for r in one.rules]) == content_hash(
            [r.model_dump(mode="json") for r in other.rules]
        )


class TestFeedLevelFailures:
    def test_a_response_without_a_crs_is_refused(self, source, raw):
        without_crs = {key: value for key, value in raw.items() if key != "crs"}
        with pytest.raises(IngestError, match="no coordinate reference system"):
            source.normalize(without_crs)

    def test_a_response_in_another_projection_is_refused(self, source, raw):
        wrong = dict(
            raw, crs={"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25832"}}
        )
        with pytest.raises(IngestError, match="EPSG:25832"):
            source.normalize(wrong)

    def test_something_that_is_not_a_feature_collection_is_refused(self, source):
        with pytest.raises(IngestError, match="FeatureCollection"):
            source.normalize({"error": "service unavailable"})

    def test_a_feature_without_geometry_is_skipped_not_fatal(self, source, raw):
        """One broken feature must not cost the others — but it also cannot become a point with
        no location."""
        damaged = dict(
            raw, features=[dict(raw["features"][0], geometry=None), *raw["features"][1:]]
        )
        assert len(source.normalize(damaged)) == FEATURE_COUNT - 1

    def test_a_crs_member_with_null_properties_is_refused_not_a_crash(self, source, raw):
        """`{"crs": {"type": "name", "properties": null}}` is malformed, not absent — and the two
        have to end in the same refusal rather than one of them in an `AttributeError`."""
        with pytest.raises(IngestError, match="no coordinate reference system"):
            source.normalize(dict(raw, crs={"type": "name", "properties": None}))

    def test_a_truncated_feed_is_refused_rather_than_planned(self, source, raw):
        """⚠️ The failure that does not look like one. A server-side feature cap answers a healthy
        *partial* feed; the matcher reads every place it cut off as removed upstream and proposes
        removing it here. So the count the server reports is checked against the count we got."""
        truncated = dict(raw, features=raw["features"][:3], numberReturned=3)
        with pytest.raises(IngestError, match="incomplete"):
            source.normalize(truncated)

    def test_a_feed_that_reports_no_total_is_still_planned(self, source, raw):
        """The check is only as good as the server's own number; without one there is nothing to
        compare, and refusing every such feed would rule out file and CSV sources entirely."""
        without_total = {k: v for k, v in raw.items() if k != "numberMatched"}
        assert len(source.normalize(without_total)) == FEATURE_COUNT


class TestPerFeatureFailures:
    """The other half of the contract: one unusable feature costs one place, never the run."""

    def test_a_non_point_geometry_is_skipped_not_fatal(self, source, raw):
        """⚠️ A `LineString`'s coordinates are `[[x, y], [x, y]]` — a list of length 2, exactly like
        a point's, so a length-only guard passes it into `float()` of a list and the run dies on a
        `TypeError` no summary survives."""
        line = dict(
            raw["features"][0],
            geometry={"type": "LineString", "coordinates": [[392322.5, 5820222.9], [392323.5, 0]]},
        )
        damaged = dict(raw, features=[line, *raw["features"][1:]])
        assert len(source.normalize(damaged)) == FEATURE_COUNT - 1

    def test_a_non_numeric_coordinate_is_skipped_not_fatal(self, source, raw):
        broken = dict(
            raw["features"][0], geometry={"type": "Point", "coordinates": ["392322.5", None]}
        )
        damaged = dict(raw, features=[broken, *raw["features"][1:]])
        assert len(source.normalize(damaged)) == FEATURE_COUNT - 1

    def test_a_record_that_fails_validation_is_skipped_not_fatal(self, source, raw):
        """The payload is built *inside* `normalize`, so an unguarded `ValidationError` ends the
        sweep at whatever record happened to carry it. Here the easting is nonsense and pyproj
        answers `inf`, which the coordinate range check refuses — one lost place, not the feed."""
        absurd = dict(raw["features"][0], geometry={"type": "Point", "coordinates": [1e15, 1e15]})
        damaged = dict(raw, features=[absurd, *raw["features"][1:]])
        assert len(source.normalize(damaged)) == FEATURE_COUNT - 1

    def test_the_adapter_bounds_every_text_field_it_writes(self):
        """The other side of that guard: an over-long feed value should not *need* it. `name`,
        `address`, `description` and `fees_desc` are all trimmed to their column bounds on the way
        out, so upstream prose costs formatting rather than a record."""
        record = BerlinToiletsSource()._record(
            {
                "standort": "Alexanderplatz " * 1000,
                "betreiber": "Wall GmbH " * 1000,
                "nutzungsentgelt": 0.5,
                "zahlungsart": "Bar " * 1000,
            },
            lon=13.412954,
            lat=52.52146304,
        )
        SuggestedData(**record.payload.model_dump())  # the bounds are the schema's, re-asserted

    def test_a_feature_with_no_name_is_skipped(self, source, raw):
        """`standort` is the whole identity of a toilet here — without it there is no natural key
        and nowhere to send anyone."""
        nameless = dict(raw["features"][0])
        nameless["properties"] = dict(nameless["properties"], standort="   ")
        damaged = dict(raw, features=[nameless, *raw["features"][1:]])
        assert len(source.normalize(damaged)) == FEATURE_COUNT - 1

    def test_skipped_features_are_logged_rather_than_swallowed(self, source, raw, log_records):
        """Losing one feature is technically "no error", and nobody should have to
        notice it by comparing two totals."""
        damaged = dict(
            raw, features=[dict(raw["features"][0], geometry=None), *raw["features"][1:]]
        )
        source.normalize(damaged)
        skipped = [r for r in log_records if getattr(r, "event", None) == "ingest_records_skipped"]
        assert len(skipped) == 1
        assert skipped[0].skipped == 1
        assert skipped[0].features == FEATURE_COUNT
        assert skipped[0].category == EventCategory.OPS.value
