"""The fixed lattice `POST /utilities/search/clusters` aggregates on.

Pure: no settings, no database, no request. The whole module exists so the grid is a *function of
the viewport bbox* and of nothing else — there is deliberately no `zoom` parameter, because a
second description of the viewport is one a caller can make inconsistent with the bbox it sent.

Three properties are load-bearing, and each fails quietly without the power-of-two ladder below:

- **Stable under pan.** A cell size computed continuously would re-cut the grid on every drag and
  the bubbles would crawl across the map. Quantising the size to `2**k` with the origin fixed at
  `(0, 0)` means a pan re-uses the same cells until the *zoom* crosses a ladder step. It is also
  why the size is a power of two specifically: `x / dx` is then exact in binary floating point, so
  Postgres' `floor()` and this module's `cell_index` cannot disagree on a point at a boundary.
  ⚠️ The ladder alone only makes a pan *east-west* free: `cos(lat)` enters both sizes below and is
  the one input a **north-south** drag moves, so it is banded too — see `_LAT_BAND_DEGREES`.
- **Bounded by construction.** The response size follows from the ladder, so there is no cell cap
  to invent and no abuse vector in the parameter. See `cell_size` for the arithmetic: ~100–380
  lattice cells for an ordinary viewport, and at most 24 x 34 in the worst case the ladder's
  tolerance allows. Only *occupied* cells are ever sent, so a real response is bounded twice over
  — a Berlin-wide view of ~900 points cannot exceed 900 cells however finely it is cut.
- **Visually square cells.** One square in *degrees* is ~1.6x too wide at Berlin's latitude, so
  `dy = dx * cos(lat)` — taken off the same ladder, since a continuously computed `dy` would crawl
  vertically exactly as a continuous `dx` crawls horizontally.
"""

import math

# How many cells the viewport's longer visual dimension is cut into.
#
# ⚠️ **It is cut into the *requested* bbox, and a client pads that by half a viewport**
# (0.25 per edge), so this number is ~1.5x what the user sees across their
# screen — 16 here is ~11 bubbles on a phone. Eight is too coarse: on a Berlin-wide
# camera it puts the whole city centre in two cells reading 440 and 324, and a bubble that large
# says only "there are places here".
KCELLS_ACROSS = 16

# The ladder's ends, as exponents of two. The low end (~1e-6 deg, ~10 cm) is a floor for a
# degenerate bbox — a zero-width one would otherwise ask for log2(0). The high end covers the
# widest span this can be handed: 180 deg of latitude at the Mercator limit is ~2064 visual
# degrees, and an eighth of that is 2**8.
_MIN_EXPONENT = -20
_MAX_EXPONENT = 8

# Web Mercator's cutoff, which is also the furthest north or south a web map renders. Clamping
# the latitude here is what keeps `cos` away from zero, and so the vertical cell count finite.
_MAX_MERCATOR_LAT = 85.05112878

# How coarsely the latitude feeding `cos` is quantised, in degrees. The ladder makes the sizes a
# step function of the viewport's *span*, which a pan does not change — but both sizes also read
# `cos(lat)`, and a pan moves that continuously. Evaluated at the exact centre latitude, `dy`
# therefore flips a rung the moment a north-south drag crosses cos = 2**k · sqrt(2) (45.000 deg,
# 69.30, 79.82, whatever `dx`), and a portrait viewport — whose visual span is `height / cos(lat)`
# — flips `dx` at a latitude that depends on its height, so anywhere at all. Both re-cut the
# lattice mid-drag, which is the vertical twin of the crawl the ladder exists to prevent.
#
# Banding makes `cos` a step function of a coordinate too. A degree costs at most ~1.5% of
# squareness at these latitudes (the ladder already spends a factor of sqrt(2)), and it leaves the
# cell-count bound untouched — `cos` cancels out of it entirely. A crossing is still a crossing,
# but it now takes a deliberate ~110 km journey rather than a nudge across a knife edge.
_LAT_BAND_DEGREES = 1.0


def _ladder(value: float) -> float:
    """Snap a size in degrees to the nearest power of two, clamped to the ladder's ends."""
    if value <= 0:
        return 2.0**_MIN_EXPONENT
    exponent = round(math.log2(value))
    return 2.0 ** max(_MIN_EXPONENT, min(_MAX_EXPONENT, exponent))


def cell_size(bbox: list[float]) -> tuple[float, float]:
    """`(dx, dy)` in degrees for a `[min_lon, min_lat, max_lon, max_lat]` viewport.

    The size is driven by the bbox's longer **visual** dimension, not by its width: dividing a
    width by `KCELLS_ACROSS` bounds the column count and leaves the row count free, and a tall
    narrow bbox would then ask for millions of cells. Converting the height into width units
    (`height / cos(lat)`) and taking the larger is what makes the bound hold in both directions.

    The tolerance of "nearest" is a factor of sqrt(2) each way, so the viewport is 11.3-22.6 cells
    across (up to 24 counting the partial cell at each edge) and, `dy` having its own ladder step,
    at most 34 rows. An ordinary landscape or portrait viewport lands at ~100-380 lattice cells,
    of which only the occupied ones are sent.

    Both sizes are therefore functions of the bbox's *span* and of its **latitude band** — never of
    where it sits, which is what a pan changes.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    cos_lat = _band_cos_lat((min_lat + max_lat) / 2)

    visual_span = max(max_lon - min_lon, (max_lat - min_lat) / cos_lat)
    dx = _ladder(visual_span / KCELLS_ACROSS)
    return dx, _ladder(dx * cos_lat)


def cell_index(lon: float, lat: float, dx: float, dy: float) -> tuple[int, int]:
    """The lattice cell a coordinate falls in. The SQL twin of this is the `GROUP BY` key."""
    return math.floor(lon / dx), math.floor(lat / dy)


def cell_bounds(ix: int, iy: int, dx: float, dy: float) -> list[float]:
    """The inverse: a cell index back to the `[min_lon, min_lat, max_lon, max_lat]` it covers.

    Not part of any response — a cell reports the extent of its *points*, which is what a client
    zooms to. This is the lattice itself, made checkable.
    """
    return [ix * dx, iy * dy, (ix + 1) * dx, (iy + 1) * dy]


def _band_cos_lat(lat: float) -> float:
    """`cos` of the latitude snapped to its band — the aspect correction, made pan-stable."""
    band = round(_clamp_lat(lat) / _LAT_BAND_DEGREES) * _LAT_BAND_DEGREES
    return math.cos(math.radians(_clamp_lat(band)))


def _clamp_lat(lat: float) -> float:
    return max(-_MAX_MERCATOR_LAT, min(_MAX_MERCATOR_LAT, lat))
