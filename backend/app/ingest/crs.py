"""Coordinate reference systems: declared by the adapter, verified on arrival, then reprojected.

⚠️ **This is the main trap of these feeds.** Berlin's WFS feeds publish `EPSG:25833` — metre
easting/northing, so a feature reads `[392322.5, 5820222.9]`. Fed into our `[lon, lat]` contract
those land in the Indian Ocean *and* fail the cluster bbox check with a misleading 400 about
coordinates the operator never typed.

Three deliberate choices:

- **The adapter declares its CRS** and we verify the response agrees. What is refused is an
  **absent or unexpected** CRS — a non-4326 one is ordinary and expected.
- **We reproject, rather than asking the server for `srsName=EPSG:4326`.** A file or CSV source
  cannot be asked anything, so the capability has to live here.
- **`pyproj`, not PostGIS `ST_Transform`**, so `normalize()` stays pure and testable offline over a
  whole feed with no database.
"""

import re
from collections.abc import Callable
from functools import lru_cache

from pyproj import Transformer

from app.ingest.models import IngestError

#: A CRS member is spelled four ways in the wild — `urn:ogc:def:crs:EPSG::25833`, `EPSG:25833`,
#: `http://www.opengis.net/gml/srs/epsg.xml#25833` and the **versioned** OGC URN
#: `urn:x-ogc:def:crs:EPSG:6.11.2:4326` — differing only in what separates the authority from the
#: code. Only the code matters, so match the authority, allow an optional dotted registry version
#: after it, and take the trailing number. The version group is optional and the code is anchored to
#: the end, so the three unversioned spellings backtrack straight past it. An identifier from
#: another authority (`urn:ogc:def:crs:OGC:1.3:CRS84`) yields nothing, which is the correct answer:
#: we cannot reproject what we cannot name.
_EPSG_PATTERN = re.compile(r"epsg[^0-9]*(?:\d+(?:\.\d+)*[^0-9]+)?(\d{4,6})\s*$", re.IGNORECASE)

WGS84 = 4326


def parse_epsg(identifier: str | None) -> int | None:
    """The EPSG code in a CRS identifier, or `None` when there isn't one.

    Returning `None` rather than raising keeps the *absent* and *unreadable* cases together — both
    mean "this response did not tell us what its coordinates are", which is the thing
    `require_declared_crs` refuses. A non-string arrives here too (the value comes out of arbitrary
    JSON, where `"name": 4326` is nobody's error but ours to survive) and is unreadable in exactly
    the same sense.
    """
    if not identifier or not isinstance(identifier, str):
        return None
    match = _EPSG_PATTERN.search(identifier.strip())
    return int(match.group(1)) if match else None


def require_declared_crs(reported: str | None, *, declared: int, source_key: str) -> None:
    """Refuse a response whose CRS is missing or is not the one the adapter declared.

    The mismatch case is the one worth stating: a server that quietly starts answering in a
    different projection would otherwise sail through — every coordinate reprojected from the wrong
    origin, every point landing somewhere plausible-looking but wrong.
    """
    code = parse_epsg(reported)
    if code is None:
        raise IngestError(
            f"{source_key}: the response declares no coordinate reference system "
            f"(expected EPSG:{declared}); refusing to guess."
        )
    if code != declared:
        raise IngestError(
            f"{source_key}: the response is EPSG:{code}, but the adapter declares "
            f"EPSG:{declared}. Update the adapter before importing."
        )


@lru_cache(maxsize=8)
def reprojector(epsg: int) -> Callable[[float, float], tuple[float, float]]:
    """`(x, y) -> (lon, lat)` for a source CRS. Cached — building a transformer is not free.

    ⚠️ `always_xy=True` pins **both** ends to easting/northing then longitude/latitude order, which
    is what makes the return value match our `[lon, lat]` axis-order convention. Without it pyproj
    honors the authority's axis order and EPSG:4326 comes back as `(lat, lon)`.
    """
    if epsg == WGS84:
        return lambda x, y: (x, y)
    transformer = Transformer.from_crs(f"EPSG:{epsg}", f"EPSG:{WGS84}", always_xy=True)

    def project(x: float, y: float) -> tuple[float, float]:
        lon, lat = transformer.transform(x, y)
        return float(lon), float(lat)

    return project
