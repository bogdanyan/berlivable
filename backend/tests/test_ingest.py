"""The source-agnostic half of ingestion: CRS handling, identity keys, paging, the registry.

No database and no network — everything here is pure by construction, which is the property that
lets `test_ingest_toilets` sweep a whole 510-record feed in the unit suite. The paging tests reach
the one part that is *not* pure by replacing `requests.get` outright; they instantiate the toilets
adapter because `BerlinWfsSource` is abstract in practice (its class attributes are annotations),
but nothing they assert is about toilets.
"""

import pytest

from app.ingest import keys, wfs
from app.ingest.berlin_toilets import BerlinToiletsSource
from app.ingest.crs import parse_epsg, reprojector, require_declared_crs
from app.ingest.models import IngestError
from app.ingest.sources import SOURCES, get_source

# The WC-Center at Alexanderplatz (fid 2), in the feed's own EPSG:25833 metres — and the lon/lat
# the WFS server itself answers for the same feature when asked in EPSG:4326. Pinning against the
# server's own arithmetic is what makes this a check of *our* reprojection rather than of pyproj.
ALEXANDERPLATZ_25833 = (392322.47995647, 5820222.9817436)
ALEXANDERPLATZ_4326 = (13.412954, 52.52146304)


class TestCrs:
    @pytest.mark.parametrize(
        "identifier,expected",
        [
            ("urn:ogc:def:crs:EPSG::25833", 25833),
            ("EPSG:4326", 4326),
            ("http://www.opengis.net/gml/srs/epsg.xml#25833", 25833),
            # The versioned OGC URN: the registry version sits between authority and code, and a
            # pattern that cannot cross it reads a perfectly well-declared feed as undeclared.
            ("urn:x-ogc:def:crs:EPSG:6.11.2:4326", 4326),
            ("urn:ogc:def:crs:EPSG:9.9.1:25833", 25833),
            ("urn:ogc:def:crs:OGC:1.3:CRS84", None),
            ("", None),
            (None, None),
            (4326, None),  # not a string: out of arbitrary JSON, and unreadable in the same sense
        ],
    )
    def test_parses_every_spelling_of_an_epsg_code(self, identifier, expected):
        assert parse_epsg(identifier) == expected

    def test_declared_crs_accepts_the_feed_it_was_written_for(self):
        require_declared_crs(
            "urn:ogc:def:crs:EPSG::25833", declared=25833, source_key="berlin_toilets"
        )

    def test_absent_crs_is_refused(self):
        """⚠️ The trap: with no CRS we cannot tell metres from degrees, and guessing puts 510
        Berlin toilets in the Indian Ocean."""
        with pytest.raises(IngestError, match="no coordinate reference system"):
            require_declared_crs(None, declared=25833, source_key="berlin_toilets")

    def test_unexpected_crs_is_refused(self):
        """A server that quietly switches projection must stop the run, not reproject from the
        wrong origin into coordinates that look plausible."""
        with pytest.raises(IngestError, match="EPSG:25832"):
            require_declared_crs(
                "urn:ogc:def:crs:EPSG::25832", declared=25833, source_key="berlin_toilets"
            )

    def test_a_non_4326_crs_is_not_itself_an_error(self):
        """What is refused is *absent or unexpected* — 25833 is the normal case here."""
        require_declared_crs("EPSG:25833", declared=25833, source_key="berlin_toilets")

    def test_known_coordinate_reprojects_to_its_known_lon_lat(self):
        lon, lat = reprojector(25833)(*ALEXANDERPLATZ_25833)
        assert (round(lon, 6), round(lat, 6)) == (
            ALEXANDERPLATZ_4326[0],
            round(ALEXANDERPLATZ_4326[1], 6),
        )

    def test_reprojection_yields_lon_lat_not_lat_lon(self):
        """⚠️ `always_xy=True`. Without it EPSG:4326 comes back in the authority's axis order and
        every coordinate in the system is silently transposed."""
        lon, lat = reprojector(25833)(*ALEXANDERPLATZ_25833)
        assert 13 < lon < 14
        assert 52 < lat < 53

    def test_4326_is_passed_through(self):
        assert reprojector(4326)(13.4, 52.5) == (13.4, 52.5)


def decode_geohash(encoded: str) -> tuple[list[float], list[float]]:
    """The inverse of `keys.geohash`, written independently so the encoder is checked against the
    algorithm rather than against its own past output. Returns the cell as `([W, E], [S, N])`."""
    lon = [-180.0, 180.0]
    lat = [-90.0, 90.0]
    even = True
    for character in encoded:
        index = "0123456789bcdefghjkmnpqrstuvwxyz".index(character)
        for shift in (4, 3, 2, 1, 0):
            target = lon if even else lat
            middle = (target[0] + target[1]) / 2
            if (index >> shift) & 1:
                target[0] = middle
            else:
                target[1] = middle
            even = not even
    return lon, lat


class TestKeys:
    def test_geohash_is_stable_and_locates_berlin(self):
        assert keys.geohash(*ALEXANDERPLATZ_4326) == "u33dc1p"

    def test_geohash_cell_contains_the_point_it_encodes(self):
        """The property that matters: an encoder that is merely *stable* can still be wrong, and a
        wrong one would silently re-key the whole ledger the day it is corrected."""
        lon, lat = ALEXANDERPLATZ_4326
        (west, east), (south, north) = decode_geohash(keys.geohash(lon, lat))
        assert west <= lon <= east
        assert south <= lat <= north

    def test_nearby_coordinates_share_a_cell(self):
        """The cell is coarse on purpose: a few metres of correction upstream must not re-key the
        ledger row and orphan the point."""
        lon, lat = ALEXANDERPLATZ_4326
        assert keys.geohash(lon + 0.00002, lat + 0.00002) == keys.geohash(lon, lat)

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("WC-Center Alexanderplatz 1", "wc-center-alexanderplatz-1"),
            ("Grünanlage Straße", "grunanlage-strasse"),
            ("S-Bhf. Olympiastadion, Trakehner Allee", "s-bhf-olympiastadion-trakehner-allee"),
            ("  Mitte  ", "mitte"),
        ],
    )
    def test_slug_folds_umlauts_eszett_and_punctuation(self, name, expected):
        assert keys.slugify_name(name) == expected

    def test_natural_key_pairs_place_with_name(self):
        assert keys.natural_key(*ALEXANDERPLATZ_4326, "WC-Center Alexanderplatz 1") == (
            "u33dc1p|wc-center-alexanderplatz-1"
        )

    def test_content_hash_ignores_key_order(self):
        """A source that reorders its JSON must not read as a feed-wide change."""
        assert keys.content_hash({"a": 1, "b": [2, 3]}) == keys.content_hash({"b": [2, 3], "a": 1})

    def test_content_hash_notices_a_changed_value(self):
        assert keys.content_hash({"a": 1}) != keys.content_hash({"a": 2})

    def test_content_hash_is_order_sensitive_inside_a_list(self):
        """⚠️ The deliberate half of the rule, and the reason it is not "sort everything": a hash
        blind to list order cannot tell `[lon, lat]` from `[lat, lon]`, i.e. cannot tell Berlin from
        the Indian Ocean. Canonical ordering is the adapter's job — see `hours.parse_opening_hours`.
        """
        assert keys.content_hash({"coordinates": [13.4, 52.5]}) != keys.content_hash(
            {"coordinates": [52.5, 13.4]}
        )


class FakeResponse:
    """The two bits of `requests.Response` that `_get_page` uses."""

    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class TestWfsPaging:
    """`fetch()` against a fake server. No network — `requests.get` is replaced wholesale.

    A WFS server may cap how many features it returns, and a cap is not an error: it answers a
    *partial* feed that looks entirely healthy. The matcher reads a missing place as a place removed
    upstream, so an unnoticed cap becomes a queue of proposed removals for places that are still
    there — which is why paging is the source's job and not the operator's to notice.
    """

    def _serve(self, monkeypatch, pages: list[dict]) -> list[dict]:
        """Answer successive `GET`s from `pages`, recording the params each one was called with."""
        calls: list[dict] = []

        def fake_get(url, params=None, timeout=None):
            calls.append(params or {})
            return FakeResponse(pages[min(len(calls) - 1, len(pages) - 1)])

        monkeypatch.setattr(wfs.requests, "get", fake_get)
        return calls

    def _page(self, count: int, *, matched: int, start: int = 0) -> dict:
        return {
            "type": "FeatureCollection",
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25833"}},
            "numberMatched": matched,
            "numberReturned": count,
            "features": [{"id": start + index} for index in range(count)],
        }

    def test_a_single_short_page_is_one_request(self, monkeypatch):
        """The Berlin feeds all fit in one page; paging must not cost them a second round trip."""
        calls = self._serve(monkeypatch, [self._page(510, matched=510)])
        collection = BerlinToiletsSource().fetch()
        assert len(collection["features"]) == 510
        assert len(calls) == 1
        assert calls[0]["COUNT"] == str(wfs.PAGE_SIZE)
        assert calls[0]["STARTINDEX"] == "0"

    def test_a_capped_feed_is_walked_to_the_end(self, monkeypatch):
        """The case that matters: the server hands back `PAGE_SIZE` and says there are more."""
        total = wfs.PAGE_SIZE + 7
        pages = [
            self._page(wfs.PAGE_SIZE, matched=total),
            self._page(7, matched=total, start=wfs.PAGE_SIZE),
        ]
        calls = self._serve(monkeypatch, pages)
        collection = BerlinToiletsSource().fetch()
        assert len(collection["features"]) == total
        assert [call["STARTINDEX"] for call in calls] == ["0", str(wfs.PAGE_SIZE)]
        assert collection["numberMatched"] == total
        assert collection["crs"]["properties"]["name"] == "urn:ogc:def:crs:EPSG::25833"

    def test_a_server_ignoring_startindex_stops_and_is_refused(self, monkeypatch):
        """A server that answers the same full page forever would loop, then plan duplicates. The
        page cap ends the loop; the completeness check is what turns the result into a refusal."""
        page = self._page(wfs.PAGE_SIZE, matched=wfs.PAGE_SIZE * 100)
        calls = self._serve(monkeypatch, [page])
        collection = BerlinToiletsSource().fetch()
        assert len(calls) == wfs.MAX_PAGES
        with pytest.raises(IngestError, match="incomplete"):
            BerlinToiletsSource().normalize(collection)

    def test_a_transport_failure_names_the_source(self, monkeypatch):
        def fake_get(url, params=None, timeout=None):
            raise wfs.requests.ConnectionError("connection refused")

        monkeypatch.setattr(wfs.requests, "get", fake_get)
        with pytest.raises(IngestError, match="berlin_toilets: fetching"):
            BerlinToiletsSource().fetch()


class TestRegistry:
    def test_the_toilets_adapter_is_registered(self):
        assert get_source("berlin_toilets") is SOURCES["berlin_toilets"]

    def test_an_unknown_key_names_the_alternatives(self):
        with pytest.raises(IngestError, match="berlin_toilets"):
            get_source("berlin_showers")
