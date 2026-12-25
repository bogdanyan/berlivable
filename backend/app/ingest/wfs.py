"""`BerlinWfsSource` — what the three `gdi.berlin.de` feeds have in common.

All three are WFS 2.0 services on one server, answer GeoJSON, and publish EPSG:25833. This base
owns the request, the CRS verification, the reprojection and the iteration; a subclass supplies its
type name and one method turning a feature's properties into a record.

⚠️ **We do not ask for `srsName=EPSG:4326`**, though this server would happily oblige. The
reprojection has to live in our code because a file or CSV source cannot be asked anything — see
`app.ingest.crs`.
"""

import logging
from typing import Any

import requests
from pydantic import ValidationError

from app.core.logging import EventCategory, log_event
from app.ingest.crs import reprojector, require_declared_crs
from app.ingest.models import IngestError, NormalizedRecord

logger = logging.getLogger(__name__)

#: Generous: the toilets feed is ~300 KB of GeoJSON and the server is not fast. Bounded anyway,
#: because a run holds a background worker and a hung socket would wedge the source.
REQUEST_TIMEOUT_SECONDS = 60

#: Features per `GetFeature` request. Comfortably above every Berlin feed (the largest is 510), so
#: paging is insurance rather than the normal path — but asking for a bounded page is what makes a
#: server-side cap visible instead of silent.
PAGE_SIZE = 1000
#: Refuse to page forever. A server that ignores `STARTINDEX` answers the same page each time; this
#: bounds that into an error rather than an infinite loop, and `normalize`'s completeness check is
#: what turns the resulting short feed into a refusal.
MAX_PAGES = 50

WFS_BASE_URL = "https://gdi.berlin.de/services/wfs"


class BerlinWfsSource:
    """Base for the Berlin WFS adapters. Subclasses set the class attributes and `_record`."""

    #: Registry key, and the WFS service/type name. `service_name` is the URL path segment
    #: (`.../wfs/toiletten`), `type_name` the qualified feature type (`toiletten:toiletten`).
    key: str
    #: ⚠️ **Publisher first, then the service's own `ServiceIdentification/Title`, untranslated.**
    #: This string is the credit a user reads at the bottom of a point card, so it has to
    #: answer *who stands behind this data* — a name that merely restates the category ("Berlin
    #: public toilets") answers nothing. The German title is
    #: kept as published because it is the dataset's real name: it is what a reader searching for
    #: the source will actually find, which an English gloss is not. All three feeds are published
    #: by the Senatsverwaltung für Stadtentwicklung, Bauen und Wohnen under the *Geoportal Berlin*
    #: identity (`geoportal@senstadt.berlin.de`, `GDI-BE`), which is why the department's full name
    #: is not used: it is identical across the three and would stop the line saying which dataset a
    #: point came from.
    display_name: str
    service_name: str
    type_name: str

    #: DL-DE/Zero-2.0 is a public-domain dedication: it demands no attribution, which is why all
    #: three feeds set `attribution = None`. Stated per source anyway, so an ODbL feed later is a
    #: data change rather than a code change.
    licence = "DL-DE/Zero-2.0"
    attribution: str | None = None

    source_crs = 25833
    external_id_is_stable = False

    #: ⚠️ All three Berlin feeds are published **by the operators of the places in them** — the
    #: districts their own toilets, Wasserbetriebe its own fountains, the Hitzeschutz programme its
    #: own refuges. That is the same claim a contributor makes with a proof-of-ownership document,
    #: so an imported point is owner-verified. A third-party aggregator republishing someone else's
    #: places would set this back to `False`.
    marks_owner_verified = True

    def fetch(self) -> Any:
        """GET the whole feature collection as GeoJSON — the only method here touching a network.

        ⚠️ **Whole** is the load-bearing word, and it is why this pages rather than sending one
        unbounded request. A WFS server may cap how many features it will return, and an unnoticed
        cap does not fail — it answers a *partial* feed, which the matcher would read as "every
        place after the 1000th has disappeared from the source" and propose as removals. So the page
        size is ours, `STARTINDEX` walks, and `normalize` checks the total we assembled against the
        `numberMatched` the server reported.
        """
        url = f"{WFS_BASE_URL}/{self.service_name}"
        features: list[Any] = []
        envelope: dict[str, Any] = {}

        for page in range(MAX_PAGES):
            payload = self._get_page(url, start_index=page * PAGE_SIZE)
            if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
                # Not a collection at all: hand it to `normalize`, whose refusal names the problem.
                return payload if page == 0 else {**envelope, "features": features}
            envelope = envelope or payload
            batch = payload["features"]
            features.extend(batch)
            matched = payload.get("numberMatched")
            reached_total = isinstance(matched, int) and len(features) >= matched
            if len(batch) < PAGE_SIZE or reached_total:
                break

        return {**envelope, "features": features}

    def _get_page(self, url: str, *, start_index: int) -> Any:
        """One `GetFeature` request. `COUNT`/`STARTINDEX` are the WFS 2.0 spelling of paging."""
        params = {
            "SERVICE": "WFS",
            "VERSION": "2.0.0",
            "REQUEST": "GetFeature",
            "TYPENAMES": self.type_name,
            "OUTPUTFORMAT": "application/json",
            "COUNT": str(PAGE_SIZE),
            "STARTINDEX": str(start_index),
        }
        try:
            response = requests.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise IngestError(f"{self.key}: fetching {url} failed: {exc}") from exc
        except ValueError as exc:
            raise IngestError(f"{self.key}: {url} did not answer JSON: {exc}") from exc

    def normalize(self, raw: Any) -> list[NormalizedRecord]:
        """Verify the CRS, reproject every feature, and delegate the field mapping to `_record`.

        ⚠️ The division of labour is the contract here: **a per-feature problem is dropped, a
        feed-level problem raises.** A geometry we cannot read, a non-Point, a record that breaks a
        field bound — those are one place lost, and losing it must not cost the other 509. No `crs`,
        no `features`, or a feed that arrived incomplete are feed problems, because silently
        importing 3 of 510 records is worse than importing none.

        What is dropped is counted and logged rather than swallowed: 510 features becoming 3 records
        is technically "no error", and nobody should have to notice it by reading a total.
        """
        if not isinstance(raw, dict) or not isinstance(raw.get("features"), list):
            raise IngestError(f"{self.key}: the response is not a GeoJSON FeatureCollection")
        self._require_whole_feed(raw)
        crs = raw.get("crs")
        crs_properties = crs.get("properties") if isinstance(crs, dict) else None
        reported = crs_properties.get("name") if isinstance(crs_properties, dict) else None
        require_declared_crs(reported, declared=self.source_crs, source_key=self.key)
        project = reprojector(self.source_crs)

        records: list[NormalizedRecord] = []
        skipped: list[str] = []
        for index, feature in enumerate(raw["features"]):
            point = _point_coordinates(feature.get("geometry"))
            if point is None:
                skipped.append(f"feature {index}: no usable Point geometry")
                continue
            lon, lat = project(*point)
            try:
                record = self._record(feature.get("properties") or {}, lon=lon, lat=lat)
            except ValidationError as exc:
                # The feed broke one of our field bounds. That is this record's problem, not the
                # run's — but only a `ValidationError`: a `TypeError` out of an adapter is a bug and
                # has to stay loud.
                skipped.append(f"feature {index}: {exc.errors()[0]['msg']}")
                continue
            if record is None:
                skipped.append(f"feature {index}: the adapter could not use it")
                continue
            records.append(record)

        if skipped:
            log_event(
                logger,
                logging.WARNING,
                "ingest_records_skipped",
                EventCategory.OPS,
                "%s: skipped %d of %d features: %s",
                self.key,
                len(skipped),
                len(raw["features"]),
                "; ".join(skipped[:5]),
                source=self.key,
                skipped=len(skipped),
                features=len(raw["features"]),
            )
        return records

    def _require_whole_feed(self, raw: dict) -> None:
        """Refuse a response that is not all of what the server said it had.

        ⚠️ A truncated feed is the dangerous failure here, because it does not look like
        one. Every place the cap cut off is simply *absent*, and the matcher reads absence as
        "removed upstream" — so a silently capped request becomes a queue full of proposed removals
        for places that are still there. `!=` rather than `<`: a server that ignores `STARTINDEX`
        hands back the same page repeatedly, which overshoots instead of falling short.
        """
        matched = raw.get("numberMatched")
        if isinstance(matched, bool) or not isinstance(matched, int):
            return  # the server did not say; nothing to check it against
        if len(raw["features"]) != matched:
            raise IngestError(
                f"{self.key}: the feed is incomplete — {len(raw['features'])} features received "
                f"against {matched} reported. Refusing to plan against a partial source."
            )

    def _record(self, properties: dict, *, lon: float, lat: float) -> NormalizedRecord | None:
        """Map one feature's properties onto a record, or `None` to skip it."""
        raise NotImplementedError


def _point_coordinates(geometry: Any) -> tuple[float, float] | None:
    """The `(x, y)` of a GeoJSON **Point**, or `None` for anything we cannot place on a map.

    ⚠️ The type check is not decoration. A `LineString`'s coordinates are `[[x, y], [x, y]]`, which
    is a list of length ≥ 2 like a point's and passes any length-only guard — straight into a
    `float()` of a list. Ordinates beyond the first two (a 3D point's altitude) are ignored, and
    `bool` is excluded explicitly because it is an `int` in Python and `True` is not an easting.
    """
    if not isinstance(geometry, dict) or geometry.get("type") != "Point":
        return None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list | tuple) or len(coordinates) < 2:
        return None
    x, y = coordinates[0], coordinates[1]
    if any(isinstance(value, bool) or not isinstance(value, int | float) for value in (x, y)):
        return None
    return float(x), float(y)
