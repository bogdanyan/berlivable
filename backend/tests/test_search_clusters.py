"""`POST /utilities/search/clusters` and the lattice under it.

Two halves. The first is pure — `app.core.grid` has no settings and no database, and the three
properties the map depends on (stable under pan, bounded by construction, visually square) are all
assertions about arithmetic. The second drives the endpoint against the seeded Berlin dataset,
where the load-bearing test is the **parity** one: `sum(cell.count) == search.total` over several
filter combinations. A bubble is a claim about what expanding it will show, so a filter one
endpoint applies and the other does not is a map that lies with nothing visible saying so — and
that is the failure this suite exists to catch when somebody adds the *next* filter.

Expectations are derived from `app.db.seed.POINTS` the way the other search suites derive theirs,
so growing the demo dataset does not mean re-grouping cells by hand here.
"""

import datetime
import math
from collections import defaultdict

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.grid import KCELLS_ACROSS, cell_bounds, cell_index, cell_size
from app.db.models import OperatingHours, UtilityPoint
from app.db.seed import CLUSTER_BOUNDS, POINTS, PointSpec

CLUSTERS_URL = "/api/v1/utilities/search/clusters"
SEARCH_URL = "/api/v1/utilities/search"

# Central Berlin at roughly a city-district zoom: small enough that the 24 seeded points land in
# several different cells, so a grouping bug cannot hide behind a single bubble.
CENTRAL = [13.30, 52.45, 13.50, 52.55]
BERLIN_LAT = 52.5


def _cells(client, body: dict) -> dict:
    resp = client.post(CLUSTERS_URL, json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _in_bbox(spec: PointSpec, bbox: list[float]) -> bool:
    min_lon, min_lat, max_lon, max_lat = bbox
    return min_lon <= spec.lon <= max_lon and min_lat <= spec.lat <= max_lat


def _by_index(collection: dict, dx: float, dy: float) -> dict[tuple[int, int], dict]:
    """Key a response's cells by their lattice index.

    A centroid is the mean of points that all lie in one cell, so it lies in that cell too — which
    makes the index recoverable from the response without the wire carrying it.
    """
    return {cell_index(*cell["centroid"], dx, dy): cell for cell in collection["cells"]}


# --------------------------------------------------------------------------------------
# The lattice (pure)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bbox", "expected_dx"),
    [
        ([13.0, 52.45, 13.2, 52.55], 2.0**-6),  # 0.2 wide -> 0.0125 a cell -> the 1/64 step
        ([13.0, 52.48, 13.1, 52.52], 2.0**-7),
        ([13.0, 52.49, 13.05, 52.51], 2.0**-8),
        ([-180.0, -85.0, 180.0, 85.0], 2.0**4),  # the whole world, still on the ladder
    ],
)
def test_cell_size_snaps_to_the_nearest_power_of_two(bbox: list[float], expected_dx: float) -> None:
    dx, _ = cell_size(bbox)
    assert dx == expected_dx


def test_cells_are_corrected_towards_square_at_berlins_latitude() -> None:
    """One square in *degrees* is ~1.6x too wide here — hence `dy = dx * cos(lat)`, laddered."""
    dx, dy = cell_size(CENTRAL)
    cos_lat = math.cos(math.radians(BERLIN_LAT))

    assert dy == 2.0 ** round(math.log2(dx * cos_lat))
    # The ladder costs at most a factor of sqrt(2) against a perfectly square cell — far less than
    # the 1/0.608 = 1.6x error that not correcting at all would leave.
    assert 1 / math.sqrt(2) <= (dy / dx) / cos_lat <= math.sqrt(2)


def test_the_lattice_does_not_depend_on_where_the_viewport_sits() -> None:
    """The origin is fixed at (0, 0) — what makes a pan re-use cells instead of re-cutting."""
    width, height = 0.2, 0.1
    sizes = {
        cell_size([lon, BERLIN_LAT, lon + width, BERLIN_LAT + height])
        for lon in (13.0, 13.0001, 13.05, 13.37)
    }
    assert len(sizes) == 1


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (0.2, 0.1),  # landscape: only `dy` reads cos(lat)
        (0.05, 0.2),  # portrait: the visual span is height/cos(lat), so `dx` reads it too
    ],
)
def test_the_lattice_survives_a_north_south_pan_across_a_cos_boundary(
    width: float, height: float
) -> None:
    """The vertical twin of the test above, and the one the longitude-only sweep cannot see.

    45.000 deg is where `cos` crosses 1/sqrt(2) and so where an unbanded `dy` flips a rung for
    *any* `dx`; a portrait viewport flips `dx` at some height-dependent latitude of its own. Both
    are ordinary drags, and neither may re-cut the grid under the finger.
    """
    sizes = {
        cell_size([13.0, lat, 13.0 + width, lat + height])
        for lat in (44.9, 44.99, 44.9999, 45.0, 45.0001, 45.01, 45.1)
    }
    assert len(sizes) == 1


def test_a_cell_index_round_trips_through_its_bounds() -> None:
    dx, dy = cell_size(CENTRAL)
    for lon, lat in ((13.4132, 52.5219), (-0.0001, -0.0001), (0.0, 0.0)):
        ix, iy = cell_index(lon, lat, dx, dy)
        min_lon, min_lat, max_lon, max_lat = cell_bounds(ix, iy, dx, dy)
        assert min_lon <= lon < max_lon
        assert min_lat <= lat < max_lat


@pytest.mark.parametrize(
    "bbox",
    [
        [13.0, 52.0, 14.0, 52.5],  # landscape
        [13.0, 52.0, 13.1, 52.5],  # portrait
        [13.0, 52.0, 13.0001, 52.5],  # adversarial: a sliver 5000x taller than it is wide
        [-180.0, -85.0, 180.0, 85.0],  # the whole world
        [13.4, 52.5, 13.4, 52.5],  # degenerate: a single point
    ],
)
def test_the_cell_count_is_bounded_by_construction(bbox: list[float]) -> None:
    """No cap to invent and no abuse vector in the parameter — the ladder is the bound.

    The sliver is the case width alone cannot bound: cut *only* on width, a bbox 0.0001 deg wide
    and 0.5 deg tall asks for millions of rows. `cell_size` drives off the longer **visual**
    dimension precisely so both counts stay finite.

    The two numbers are the ladder's, not measurements: the viewport is at most
    `KCELLS_ACROSS * sqrt(2)` cells across, plus the partial cell at each edge; `dy` may be a rung
    finer than square, so a row count carries one more factor of sqrt(2).
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    dx, dy = cell_size(bbox)

    columns = math.floor(max_lon / dx) - math.floor(min_lon / dx) + 1
    rows = math.floor(max_lat / dy) - math.floor(min_lat / dy) + 1
    assert columns <= 24
    assert rows <= 34
    assert columns * rows <= 24 * 34


def test_an_ordinary_viewport_lands_near_the_intended_density() -> None:
    dx, _ = cell_size(CENTRAL)
    across = (CENTRAL[2] - CENTRAL[0]) / dx
    assert KCELLS_ACROSS / math.sqrt(2) <= across <= KCELLS_ACROSS * math.sqrt(2)


# --------------------------------------------------------------------------------------
# The endpoint
# --------------------------------------------------------------------------------------


def test_cells_group_the_seeded_points_exactly(client, seeded_db: Session) -> None:
    """Counts, centroids and extents together, against the grouping the seed spec implies."""
    dx, dy = cell_size(CENTRAL)
    groups: dict[tuple[int, int], list[PointSpec]] = defaultdict(list)
    for spec in POINTS:
        if _in_bbox(spec, CENTRAL):
            groups[cell_index(spec.lon, spec.lat, dx, dy)].append(spec)

    body = _cells(client, {"spatial_filter": {"bbox": CENTRAL}})
    actual = _by_index(body, dx, dy)

    assert actual.keys() == groups.keys()
    assert len(groups) > 1, "the viewport must split the seed across cells for this to prove much"
    for index, specs in groups.items():
        cell = actual[index]
        assert cell["count"] == len(specs)
        assert cell["centroid"] == pytest.approx(
            [sum(s.lon for s in specs) / len(specs), sum(s.lat for s in specs) / len(specs)]
        )
        assert cell["bbox"] == pytest.approx(
            [
                min(s.lon for s in specs),
                min(s.lat for s in specs),
                max(s.lon for s in specs),
                max(s.lat for s in specs),
            ]
        )


def test_a_bubble_sits_on_its_points_not_on_the_lattice(client, seeded_db: Session) -> None:
    """The centroid is of the cell's points, so the bubble lands where the places are."""
    dx, dy = cell_size(CENTRAL)
    body = _cells(client, {"spatial_filter": {"bbox": CENTRAL}})

    offsets = []
    for index, cell in _by_index(body, dx, dy).items():
        min_lon, min_lat, max_lon, max_lat = cell_bounds(*index, dx, dy)
        lon, lat = cell["centroid"]
        # Inside its own cell — that is what makes the index recoverable at all ...
        assert min_lon <= lon < max_lon
        assert min_lat <= lat < max_lat
        offsets.append(abs(lon - (min_lon + max_lon) / 2) / dx)

    # ... and not at its centre, which is what the alternative implementation would have produced.
    assert max(offsets) > 0.1


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"attribute_filters": {"tags": ["toilet"]}},
        {"attribute_filters": {"is_accessible": True}},
        {"attribute_filters": {"tags": ["drinking_water"], "is_pet_allowed": True}},
        {
            "user_location": {"lat": 52.5219, "lon": 13.4132},
            "spatial_filter": {"radius_meters": 3000},
        },
    ],
)
def test_the_cells_sum_to_what_search_counts(client, seeded_db: Session, filters: dict) -> None:
    """The drift test. One `PointQuery` behind both endpoints, or this is the thing that breaks.

    The search side asks for a single feature on purpose: `total` is exact regardless of the cap,
    which is the property the clustered map could not get out of a page of features.
    """
    spatial = {"bbox": CLUSTER_BOUNDS, **filters.get("spatial_filter", {})}
    body = {**filters, "spatial_filter": spatial}

    clusters = _cells(client, body)
    search = client.post(SEARCH_URL, json={**body, "pagination": {"limit": 1}}).json()

    assert sum(cell["count"] for cell in clusters["cells"]) == search["total"]
    assert clusters["total"] == search["total"]
    assert search["total"] > 0, "a filter matching nothing would pass this test vacuously"


def test_open_now_is_applied_by_both(client, seeded_db: Session) -> None:
    """Its own case because it is the one filter whose answer depends on the wall clock.

    A 24h rule for today makes it non-vacuous whenever the suite runs; the parity is the point —
    open-now is a `CASE` expression, not a column, and it is the filter most likely to be
    re-derived rather than shared.
    """
    ref = seeded_db.execute(text("SELECT (now() AT TIME ZONE 'Europe/Berlin')")).scalar_one()
    point = seeded_db.scalar(select(UtilityPoint).order_by(UtilityPoint.id).limit(1))
    point.operating_hours = [
        OperatingHours(
            day_of_week=(ref.weekday() + 1) % 7,  # 0 = Sunday, the schema's convention
            open_time=datetime.time(0, 0),
            close_time=datetime.time(0, 0),
            is_24h=True,
        )
    ]
    seeded_db.flush()

    body = {
        "spatial_filter": {"bbox": CLUSTER_BOUNDS},
        "attribute_filters": {"is_open_now": True},
    }
    clusters = _cells(client, body)
    search = client.post(SEARCH_URL, json={**body, "pagination": {"limit": 1}}).json()

    assert search["total"] > 0
    assert clusters["total"] == search["total"]
    assert sum(cell["count"] for cell in clusters["cells"]) == search["total"]


@pytest.mark.parametrize("is_open_now", [None, True, False])
def test_the_cells_sum_to_what_search_counts_at_a_chosen_moment(
    client, seeded_db: Session, is_open_now: bool | None
) -> None:
    """Both endpoints judge the same moment. Half the places are in season only in July."""
    points = seeded_db.scalars(select(UtilityPoint).order_by(UtilityPoint.id)).all()
    for index, point in enumerate(points):
        summer_only = index % 2 == 0
        point.season_start_month = point.season_end_month = 7 if summer_only else None
        point.operating_hours = [
            OperatingHours(
                day_of_week=day,
                open_time=datetime.time(0, 0),
                close_time=datetime.time(0, 0),
                is_24h=True,
            )
            for day in range(7)
        ]
    seeded_db.flush()

    everything, summer = len(points), len(points[::2])
    open_at = {"2027-07-15T14:00": everything, "2027-02-15T14:00": everything - summer}
    for at, open_count in open_at.items():
        body = {
            "at": at,
            "spatial_filter": {"bbox": CLUSTER_BOUNDS},
            "attribute_filters": {"is_open_now": is_open_now},
        }
        clusters = _cells(client, body)
        search = client.post(SEARCH_URL, json={**body, "pagination": {"limit": 1}}).json()

        assert sum(cell["count"] for cell in clusters["cells"]) == search["total"]
        assert clusters["total"] == search["total"]
        expected = {None: everything, True: open_count, False: everything - open_count}
        assert search["total"] == expected[is_open_now]


def test_a_removed_point_leaves_both_answers_together(client, seeded_db: Session) -> None:
    """`is_active` is the one condition *not* inside `PointQuery`, so it is stated twice."""
    before = _cells(client, {"spatial_filter": {"bbox": CLUSTER_BOUNDS}})["total"]

    point = seeded_db.scalar(select(UtilityPoint).limit(1))
    point.is_active = False
    seeded_db.flush()

    after = _cells(client, {"spatial_filter": {"bbox": CLUSTER_BOUNDS}})
    search = client.post(
        SEARCH_URL, json={"spatial_filter": {"bbox": CLUSTER_BOUNDS}, "pagination": {"limit": 1}}
    ).json()

    assert after["total"] == before - 1
    assert after["total"] == search["total"]


def test_panning_returns_cells_on_the_same_lattice(client, seeded_db: Session) -> None:
    """A drag re-uses cells rather than re-cutting the grid."""
    dx, dy = cell_size(CENTRAL)
    shift = dx / 3  # deliberately not a whole cell — the case a continuous size would re-cut

    min_lon, min_lat, max_lon, max_lat = CENTRAL
    panned = [min_lon + shift, min_lat, max_lon + shift, max_lat]
    assert cell_size(panned) == (dx, dy)

    here = _by_index(_cells(client, {"spatial_filter": {"bbox": CENTRAL}}), dx, dy)
    there = _by_index(_cells(client, {"spatial_filter": {"bbox": panned}}), dx, dy)

    # Only cells lying wholly inside both viewports are comparable: one straddling an edge is
    # genuinely a different set of points, which is the bbox filter working, not the grid moving.
    shared = [
        index
        for index in here.keys() & there.keys()
        if cell_bounds(*index, dx, dy)[0] >= panned[0] and cell_bounds(*index, dx, dy)[2] <= max_lon
    ]
    assert shared, "the two viewports must overlap on at least one whole cell"
    for index in shared:
        assert here[index]["count"] == there[index]["count"]
        assert here[index]["bbox"] == there[index]["bbox"]
        # Not bit-identical: `AVG(float8)` sums in scan order and float addition is not
        # associative, so a cell of 20 points can land a ULP apart between two queries. The
        # lattice is what has to be stable; a centroid that moves by 1e-15 deg is not a bubble
        # moving. ⚠️ A client must therefore not key marker identity on the centroid.
        assert here[index]["centroid"] == pytest.approx(there[index]["centroid"])


def test_an_unbounded_aggregate_is_refused(client, seeded_db: Session) -> None:
    for body in ({}, {"spatial_filter": {"radius_meters": 500}}):
        resp = client.post(CLUSTERS_URL, json=body)
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "extra",
    [
        {"pagination": {"limit": 1}},
        {"sort": {"field": "LIKES"}},
        {"pagination": {"limit": 1}, "sort": {"field": "LIKES"}},
    ],
)
def test_clusters_refuse_pagination_and_sort(client, seeded_db: Session, extra: dict) -> None:
    """Absent means **refused**: a caller sending `limit: 1` believes it is getting one cell."""
    resp = client.post(CLUSTERS_URL, json={"spatial_filter": {"bbox": CLUSTER_BOUNDS}, **extra})

    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_clusters_still_tolerate_a_forward_compatible_key(client, seeded_db: Session) -> None:
    """The refusal above names two fields; it does not turn the model into `extra="forbid"`."""
    body = _cells(
        client,
        {"spatial_filter": {"bbox": CLUSTER_BOUNDS}, "attribute_filters": {"is_quiet": True}},
    )

    assert body["total"] == len(POINTS)
    assert "limit" not in body and "offset" not in body
