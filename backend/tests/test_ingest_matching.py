"""The pure half of the resolver: geohash neighbourhoods, the three-way diff, and the tag veto.

None of the three needs a database — and each is a piece whose failure mode is silent. A neighbour
function that is subtly wrong loses matches at cell boundaries and duplicates places; a diff that
reports too much overwrites contributions on every run; a veto that fires too widely turns a
conflict a human would have caught into a duplicate nobody is told about.
"""

import math

import pytest

from app.ingest.keys import (
    decode_geohash,
    geohash,
    geohash_neighbors,
    natural_key,
    neighboring_keys,
    split_key,
)
from app.ingest.matching import _tags_contradict
from app.ingest.merge import MERGEABLE_FIELDS, diff_snapshot

#: Alexanderplatz, where the toilets fixture's fid 2 sits.
LON, LAT = 13.4132, 52.5219


def _metres_east(lon: float, lat: float, metres: float) -> float:
    """Longitude `metres` east of `lon` at latitude `lat` — flat-earth is fine over 100 m."""
    return lon + metres / (111_320.0 * math.cos(math.radians(lat)))


def _metres_north(lat: float, metres: float) -> float:
    return lat + metres / 110_540.0


class TestGeohashNeighbourhood:
    def test_decode_contains_the_point_it_encodes(self) -> None:
        min_lon, min_lat, max_lon, max_lat = decode_geohash(geohash(LON, LAT))
        assert min_lon <= LON <= max_lon
        assert min_lat <= LAT <= max_lat

    def test_cell_is_the_documented_size(self) -> None:
        """~95 x 153 m at Berlin's latitude — the number the precision was chosen on."""
        min_lon, min_lat, max_lon, max_lat = decode_geohash(geohash(LON, LAT))
        width = (max_lon - min_lon) * 111_320.0 * math.cos(math.radians(LAT))
        height = (max_lat - min_lat) * 110_540.0
        assert 90 < width < 100
        assert 145 < height < 160

    def test_eight_distinct_neighbours(self) -> None:
        cell = geohash(LON, LAT)
        neighbors = geohash_neighbors(cell)
        assert len(neighbors) == 8
        assert len(set(neighbors)) == 8
        assert cell not in neighbors

    def test_neighbours_surround_the_cell(self) -> None:
        """Every direction is covered: a step of one cell in any of the eight lands in the set."""
        cell = geohash(LON, LAT)
        neighbors = set(geohash_neighbors(cell))
        min_lon, min_lat, max_lon, max_lat = decode_geohash(cell)
        width, height = max_lon - min_lon, max_lat - min_lat
        lon, lat = (min_lon + max_lon) / 2, (min_lat + max_lat) / 2
        for delta_lon in (-width, 0.0, width):
            for delta_lat in (-height, 0.0, height):
                if not delta_lon and not delta_lat:
                    continue
                assert geohash(lon + delta_lon, lat + delta_lat) in neighbors

    @pytest.mark.parametrize("bearing", ["east", "north", "north-east"])
    def test_a_point_across_a_boundary_is_in_the_neighbourhood(self, bearing: str) -> None:
        """⚠️ The reason this module exists: 40 m of drift can change the cell, and must not
        change the identity. Walk east/north until the cell flips, then check the two keys still
        find each other."""
        lon, lat = LON, LAT
        start = geohash(lon, lat)
        for _ in range(400):
            if bearing in ("east", "north-east"):
                lon = _metres_east(lon, lat, 5)
            if bearing in ("north", "north-east"):
                lat = _metres_north(lat, 5)
            if geohash(lon, lat) != start:
                break
        else:  # pragma: no cover - a cell is ~100 m across; 2 km of walking is a broken encoder
            pytest.fail("the geohash never changed")

        here = natural_key(LON, LAT, "WC-Center Alexanderplatz")
        there = natural_key(lon, lat, "WC-Center Alexanderplatz")
        assert there != here
        assert there in neighboring_keys(here)
        assert here in neighboring_keys(there)  # and symmetrically

    def test_neighbouring_keys_keep_the_slug_and_lead_with_the_record(self) -> None:
        key = natural_key(LON, LAT, "Café am Gleisdreieck")
        keys = neighboring_keys(key)
        assert keys[0] == key
        assert len(keys) == 9
        assert {split_key(candidate)[1] for candidate in keys} == {"cafe-am-gleisdreieck"}

    def test_a_string_that_is_not_a_key_is_refused(self) -> None:
        with pytest.raises(ValueError):
            split_key("u33dc0c")
        with pytest.raises(ValueError):
            decode_geohash("not-a-geohash")


class TestDiffSnapshot:
    """*Source-then* against *source-now* — never the live point."""

    BEFORE = {
        "name": "Public toilet: Alexanderplatz",
        "description": "Automatic toilet.",
        "coordinates": [13.4132, 52.5219],
        "fees_desc": "Free",
        "is_accessible": True,
        "tags": [{"name": "toilet"}, {"name": "baby_changing"}],
        "operating_hours": [{"day_of_week": 1, "is_24h": True}],
    }

    def test_an_unchanged_feed_diffs_to_nothing(self) -> None:
        assert diff_snapshot(self.BEFORE, dict(self.BEFORE)) == {}

    def test_only_the_moved_field_is_reported(self) -> None:
        after = self.BEFORE | {"fees_desc": "0.50 €"}
        assert diff_snapshot(self.BEFORE, after) == {"fees_desc": ("Free", "0.50 €")}

    def test_a_withdrawn_collection_is_re_sent_empty(self) -> None:
        """A supplied collection replaces on merge, so this is how a lost tag actually goes."""
        after = {key: value for key, value in self.BEFORE.items() if key != "tags"}
        assert diff_snapshot(self.BEFORE, after)["tags"] == (self.BEFORE["tags"], [])

    def test_a_withdrawn_scalar_is_not_reported(self) -> None:
        """⚠️ The documented limitation: `SuggestedData` reads a missing field as *unchanged*, so
        there is no way to null one through the write path. Reporting it would produce an edit that
        merges to nothing and bumps `updated_at` for no reason."""
        after = {key: value for key, value in self.BEFORE.items() if key != "description"}
        assert "description" not in diff_snapshot(self.BEFORE, after)

    def test_a_reordered_collection_is_a_change(self) -> None:
        """Order is significant by contract (`keys.content_hash`), which is why the adapter's
        parser sorts. A feed that shuffles its rules therefore *does* reach here — and re-sending
        the collection is the correct, harmless outcome."""
        after = self.BEFORE | {"tags": list(reversed(self.BEFORE["tags"]))}
        assert "tags" in diff_snapshot(self.BEFORE, after)

    def test_a_season_the_feed_changes_reaches_the_update(self) -> None:
        """⚠️ A season is expressible through the write path but only reaches an *update* if `season`
        is in `MERGEABLE_FIELDS` — the fountains publish one, and leaving it out would import
        it once and then never track it again."""
        assert "season" in MERGEABLE_FIELDS

        before = self.BEFORE | {"season": [5, 10]}
        after = before | {"season": [4, 10]}
        # One change over the whole pair, not two — it is compared as a collection.
        assert diff_snapshot(before, after) == {"season": ([5, 10], [4, 10])}

    def test_a_withdrawn_season_is_re_sent_empty(self) -> None:
        """A feed that stops publishing a season must put the point back to year-round, and only
        a *collection* can send the `[]` that does it — the reason `season` is a list at all."""
        before = self.BEFORE | {"season": [5, 10]}
        after = dict(self.BEFORE)  # the feed dropped it
        assert diff_snapshot(before, after)["season"] == ([5, 10], [])

    def test_untouchable_fields_are_never_diffed(self) -> None:
        """Placement, photographs and the active flag are ours, not the source's."""
        for field in ("cluster_id", "image_s3_keys", "is_active"):
            assert field not in MERGEABLE_FIELDS
        after = self.BEFORE | {"cluster_id": 99, "is_active": False, "image_s3_keys": ["k"]}
        assert diff_snapshot(self.BEFORE, after) == {}


class TestTagVeto:
    """⚠️ Tags are the third *term* of the score and also a veto, for the reason the name is one:
    at `_WEIGHT_TAGS` they cannot outvote proximity plus a shared street, so a fountain beside a
    toilet sits in the ambiguous band forever. What a weight cannot say, a veto can."""

    @pytest.mark.parametrize(
        ("record_tags", "point_tags", "contradicts"),
        [
            ({"drinking_water"}, {"toilet"}, True),  # the 15 conflicts the first import planned
            ({"drinking_water"}, {"toilet", "baby_changing"}, True),
            ({"toilet"}, {"toilet"}, False),
            ({"cooling", "toilet"}, {"toilet"}, False),  # a cool room with a WC really might be
            ({"toilet"}, set(), False),  # ⚠️ silence is not disagreement — see `_tags_contradict`
            (set(), {"toilet"}, False),
            (set(), set(), False),
        ],
    )
    def test_only_a_two_sided_disagreement_vetoes(
        self, record_tags: set[str], point_tags: set[str], contradicts: bool
    ) -> None:
        assert _tags_contradict(record_tags, frozenset(point_tags)) is contradicts
