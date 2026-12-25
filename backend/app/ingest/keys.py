"""Identity and change detection: the natural key, and the content hash.

⚠️ **Identity is location, not the identifier** (rule 2). A WFS `fid` is frequently an export
ordinal — Berlin's toilets feed numbers 510 features from 2 to 7055 — so a full reload renumbers
everything and matching on it would create 510 duplicates and orphan 510 points. The natural key is
the fallback that survives that: *where the place is* plus *what it is called*.

`natural_key` is a **tier**, not a proof. It is deliberately coarse: a geohash cell at precision 7
measures about 150 m north-south and 95 m east-west at Berlin's latitude, so a coordinate
correction of a few metres usually stays in the same cell and the name disambiguates within it.
⚠️ It is a *grid*, not a radius — two points 40 m apart can still fall either side of a boundary,
which is why the lookup is `neighboring_keys` (the cell **and its eight neighbours**) rather than
the key alone. A record that misses even then falls through to `app.ingest.matching`'s spatial
scoring rather than being missed, so the cell is sized for stability rather than for recall.
"""

import hashlib
import json
import re
import unicodedata

#: Roughly 150 x 150 m per cell at Berlin's latitude. See the module docstring for why coarse.
GEOHASH_PRECISION = 7

#: Between the cell and the slug in a natural key. Not in the geohash alphabet and stripped out of
#: every slug, so `split_key` can never split in the wrong place.
KEY_SEPARATOR = "|"

_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"  # geohash alphabet: no a, i, l, o
_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def geohash(lon: float, lat: float, precision: int = GEOHASH_PRECISION) -> str:
    """Encode `[lon, lat]` as a geohash — the standard interleaved-bisection algorithm.

    Written out rather than taken as a dependency: it is twenty lines, it must never change
    (a different implementation would silently re-key every ledger row), and the axis order is
    something we want stated in our own code.
    """
    lon_range = [-180.0, 180.0]
    lat_range = [-90.0, 90.0]
    encoded: list[str] = []
    bits = 0
    bit_count = 0
    even = True  # longitude first

    while len(encoded) < precision:
        target = lon_range if even else lat_range
        middle = (target[0] + target[1]) / 2
        value = lon if even else lat
        if value > middle:
            bits = (bits << 1) | 1
            target[0] = middle
        else:
            bits <<= 1
            target[1] = middle
        even = not even
        bit_count += 1
        if bit_count == 5:
            encoded.append(_BASE32[bits])
            bits = 0
            bit_count = 0

    return "".join(encoded)


def decode_geohash(cell: str) -> tuple[float, float, float, float]:
    """The bounds of a cell, as `(min_lon, min_lat, max_lon, max_lat)` — `geohash` run backwards.

    Only used to find a cell's neighbours, which is why it returns the box rather than a centre:
    the box *is* the cell size, and the cell size is the step to the next one.
    """
    lon_range = [-180.0, 180.0]
    lat_range = [-90.0, 90.0]
    even = True  # longitude first, as in `geohash`

    for char in cell:
        try:
            bits = _BASE32.index(char)
        except ValueError:
            raise ValueError(f"not a geohash: {cell!r}") from None
        for shift in (4, 3, 2, 1, 0):
            target = lon_range if even else lat_range
            middle = (target[0] + target[1]) / 2
            if bits >> shift & 1:
                target[0] = middle
            else:
                target[1] = middle
            even = not even

    return lon_range[0], lat_range[0], lon_range[1], lat_range[1]


def geohash_neighbors(cell: str) -> tuple[str, ...]:
    """The eight cells surrounding `cell`, at its own precision.

    ⚠️ This is what makes the natural-key tier usable at all. The key is a **grid**: two points
    40 m apart fall either side of a boundary often enough that matching a single cell would miss
    real re-imports, and no precision fixes that — a finer grid just moves the boundaries. So the
    lookup asks for the record's cell *and* its neighbourhood, and the name disambiguates within it.

    Derived by stepping a cell's width/height from its centre rather than by the base-32 border
    tables: the same arithmetic `geohash` already uses, so the two cannot disagree.
    """
    min_lon, min_lat, max_lon, max_lat = decode_geohash(cell)
    width = max_lon - min_lon
    height = max_lat - min_lat
    lon = (min_lon + max_lon) / 2
    lat = (min_lat + max_lat) / 2

    neighbors: list[str] = []
    for delta_lat in (height, 0.0, -height):
        for delta_lon in (-width, 0.0, width):
            if not delta_lat and not delta_lon:
                continue
            # Longitude wraps at the antimeridian; latitude clamps at the poles, where the
            # "neighbour" is the cell itself and the dedupe below drops it.
            wrapped = (lon + delta_lon + 180.0) % 360.0 - 180.0
            clamped = max(-90.0, min(90.0, lat + delta_lat))
            neighbors.append(geohash(wrapped, clamped, len(cell)))
    return tuple(key for key in dict.fromkeys(neighbors) if key != cell)


def split_key(key: str) -> tuple[str, str]:
    """A natural key back into `(geohash cell, name slug)`."""
    cell, separator, slug = key.partition(KEY_SEPARATOR)
    if not separator:
        raise ValueError(f"not a natural key: {key!r}")
    return cell, slug


def neighboring_keys(key: str) -> tuple[str, ...]:
    """The natural key itself, then the same name in each of the eight surrounding cells.

    Ordered with the record's own cell first, so a caller that scores candidates sees the exact
    match before any boundary neighbour. Takes the **key**, not a coordinate and a name: the stored
    slug came from the source's own text (see `NormalizedRecord.natural_key`), and re-deriving it
    here from anything else is how the two sides of a match drift apart.
    """
    cell, slug = split_key(key)
    return (key, *(f"{neighbor}{KEY_SEPARATOR}{slug}" for neighbor in geohash_neighbors(cell)))


def slugify_name(name: str) -> str:
    """A comparable form of a place name: unaccented, lowercase, punctuation collapsed to `-`.

    German names arrive with umlauts, `ß` and inconsistent punctuation
    (`"S-Bhf. Olympiastadion, Trakehner Allee"`), and a source that re-exports one of those
    differently must not read as a different place. NFKD decomposition drops the diacritics;
    `ß` has no decomposition, so it is mapped explicitly before that.
    """
    folded = name.replace("ß", "ss").replace("ẞ", "ss")
    decomposed = unicodedata.normalize("NFKD", folded)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SLUG_STRIP.sub("-", ascii_only.lower()).strip("-")


def natural_key(lon: float, lat: float, name: str) -> str:
    """`"{geohash}|{slug}"` — the adapter-derived identity of a record. Never null."""
    return f"{geohash(lon, lat)}{KEY_SEPARATOR}{slugify_name(name)}"


def content_hash(payload: object) -> str:
    """A stable digest of a normalized record, so an unchanged feed can be recognized for free.

    `sort_keys` is what makes it stable: a source that reorders its JSON keys between exports must
    not read as 510 changes. Equal hashes end a comparison before any diffing happens.

    ⚠️ **Lists are order-significant, deliberately** — `sort_keys` normalizes the mapping side and
    nothing normalizes the sequence side. Sorting list members too would make
    `coordinates: [13.4, 52.5]` and `[52.5, 13.4]` hash identically, which is precisely the
    transposition `app.ingest.crs` exists to catch; a digest that cannot see a place move to the
    Indian Ocean is worse than one that occasionally sees a change that is only a reordering. The
    obligation is therefore the **adapter's**: emit collections in a canonical order
    (`hours.parse_opening_hours` sorts its rules for this reason).
    """
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
