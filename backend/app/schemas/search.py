"""Request/response schemas for `POST /utilities/search` and `/search/clusters` (API contract §2).

Unknown request keys are ignored (Pydantic `extra="ignore"`), so a client sending a filter a
later version adds still gets an answer.

⚠️ **The two search endpoints filter through one `PointQuery`**. They answer the same
corpus two ways — features, and counts over a grid — so a filter one applies and the other does
not makes the map's bubbles disagree with the pins they expand into, and nothing visible says so.
Hence the shared base rather than two field lists: `SearchRequest` adds what a paged list needs
and `ClusterRequest` adds nothing at all.

Axis order: every GeoJSON `coordinates` array and `bbox` is `[longitude, latitude]` (RFC
7946). The lone exception is `user_location`, which uses named `lat`/`lon` fields — named
precisely because it breaks the array convention, so the lon/lat order can't be transposed.
"""

import datetime
import re
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common import UtcDatetime

# Request bounds. A read filter is cheap to send and expensive to serve, so the inputs that
# scale query cost are capped: an unbounded radius scans the whole cluster, and each extra tag adds
# a correlated `EXISTS` subquery to the plan.
MAX_RADIUS_METERS = 200_000  # ~200 km — far beyond one cluster's extent
MAX_FILTER_TAGS = 20

_BARE_DATE = re.compile(r"\s*\d{4}-\d{2}-\d{2}\s*")

# --------------------------------------------------------------------------------------
# Request
# --------------------------------------------------------------------------------------


class UserLocation(BaseModel):
    # Bounded to the EPSG:4326 domain: an out-of-range value reaches PostGIS as a geography
    # cast, where it is either an error or a silently meaningless distance.
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class SpatialFilter(BaseModel):
    # [min_lon, min_lat, max_lon, max_lat]
    bbox: list[float] | None = None
    # Applies only when user_location is also provided.
    radius_meters: float | None = Field(default=None, gt=0, le=MAX_RADIUS_METERS)

    @field_validator("bbox")
    @classmethod
    def _bbox_has_four_items(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return v
        if len(v) != 4:
            raise ValueError("bbox must have exactly 4 items: [min_lon, min_lat, max_lon, max_lat]")
        min_lon, min_lat, max_lon, max_lat = v
        if not (-180 <= min_lon <= 180 and -180 <= max_lon <= 180):
            raise ValueError("bbox longitudes must be within -180..180")
        if not (-90 <= min_lat <= 90 and -90 <= max_lat <= 90):
            raise ValueError("bbox latitudes must be within -90..90")
        if min_lon > max_lon or min_lat > max_lat:
            raise ValueError("bbox minimums must not exceed their maximums")
        return v


class Pagination(BaseModel):
    # The ceiling is 2000, which is what makes the *point* half of a
    # clustered map affordable below the switchover zoom: the client asks once for everything in
    # view instead of paging. Widening a max bound is backward-compatible by construction, and
    # `default` is untouched — a caller that never sends `limit` still gets 50.
    limit: int = Field(default=50, ge=1, le=2000)
    offset: int = Field(default=0, ge=0)


class AttributeFilters(BaseModel):
    cluster_id: int | None = None
    # AND semantics: a point must carry *all* listed tags to match.
    tags: list[str] | None = Field(default=None, max_length=MAX_FILTER_TAGS)
    # Tri-state match on the computed open state: True -> OPEN only, False -> CLOSED only;
    # points with unknown hours (no schedule) are excluded by either. None -> no filter.
    is_open_now: bool | None = None
    is_accessible: bool | None = None
    is_pet_allowed: bool | None = None
    is_owner_verified: bool | None = None
    # Quality floor, not an attribute: True keeps only points whose net likes reach
    # `TRUSTED_MIN_NET_LIKES`. Unlike the tri-state flags above, **False means "no filter"** —
    # "show me only the *un*trusted places" is not a product concept, and a client may send
    # the toggle's off state as `false`.
    is_trusted: bool | None = None


class SortField(StrEnum):
    DISTANCE = "DISTANCE"
    LIKES = "LIKES"
    CREATED_AT = "CREATED_AT"


class SortOrder(StrEnum):
    ASC = "ASC"
    DESC = "DESC"


class Sort(BaseModel):
    field: SortField
    order: SortOrder = SortOrder.ASC


class PointQuery(BaseModel):
    """*Which* points a request is about — the half both search endpoints share.

    Everything below this line is a filter; what each endpoint adds on top is about presentation
    (a page, an order) and never about membership. See the module docstring for why that split is
    a base class and not a convention.
    """

    user_location: UserLocation | None = None
    spatial_filter: SpatialFilter | None = None
    attribute_filters: AttributeFilters | None = None
    # The moment open/closed is judged at, as wall-clock time in the point's cluster timezone.
    # Absent = now.
    at: datetime.datetime | None = Field(
        default=None,
        description="Local wall-clock time without offset, e.g. `2027-07-15T14:00`. Default: now.",
    )

    @field_validator("at", mode="before")
    @classmethod
    def _at_has_a_time(cls, v: object) -> object:
        # Pydantic would read a bare date as midnight, when most places are closed.
        if isinstance(v, str) and _BARE_DATE.fullmatch(v):
            raise ValueError("at must include a time, like 2027-07-15T14:00")
        return v

    @field_validator("at")
    @classmethod
    def _at_has_no_offset(cls, v: datetime.datetime | None) -> datetime.datetime | None:
        if v is not None and v.tzinfo is not None:
            raise ValueError("at must be local time without a UTC offset")
        return v


class SearchRequest(PointQuery):
    sort: Sort | None = None
    pagination: Pagination = Field(default_factory=Pagination)


# What `SearchRequest` adds and `ClusterRequest` refuses — derived, so a presentation field added
# to the paged endpoint is refused by the aggregate one without anybody remembering to list it.
_CLUSTER_REFUSED_FIELDS = tuple(
    name for name in SearchRequest.model_fields if name not in PointQuery.model_fields
)


class ClusterRequest(PointQuery):
    """The same filters, answered as counts over a grid. No cap, no pagination, no sort.

    An aggregate has nothing to paginate and no row order to choose, and a few dozen cells are
    *cheaper* than the hundreds of features they replace — so the fields are deliberately absent
    rather than ignored.

    ⚠️ **Absent means refused, not dropped.** The model keeps `extra="ignore"` for the same
    forward-compatibility reason `SearchRequest` does — a client sending a filter key a later
    version adds must not 400 — but `sort` and `pagination` are not future keys, they are the
    sibling endpoint's present-tense ones, and a caller sending `limit: 50` here believes it is
    getting a page of 50. Silently ignoring them contradicts the contract and hides the mistake, so
    they are named explicitly and rejected.
    """

    @model_validator(mode="before")
    @classmethod
    def _refuses_presentation_fields(cls, data: object) -> object:
        if isinstance(data, dict):
            sent = [name for name in _CLUSTER_REFUSED_FIELDS if name in data]
            if sent:
                raise ValueError(
                    f"{', '.join(sent)} not accepted on /search/clusters: an aggregate has nothing "
                    "to paginate and no row order to choose"
                )
        return data

    @model_validator(mode="after")
    def _requires_a_bbox(self) -> Self:
        # An unbounded aggregate is not something the map ever wants — the viewport is the whole
        # question — and it is the one request here whose cost has no other bound.
        if self.spatial_filter is None or self.spatial_filter.bbox is None:
            raise ValueError("spatial_filter.bbox is required")
        return self

    @property
    def bbox(self) -> list[float]:
        """The validated viewport — `_requires_a_bbox` refused the request that lacks one."""
        spatial = self.spatial_filter
        if spatial is None or spatial.bbox is None:  # unreachable — the validator ran first
            raise ValueError("spatial_filter.bbox is required")
        return spatial.bbox


# --------------------------------------------------------------------------------------
# Response (GeoJSON FeatureCollection, RFC 7946)
# --------------------------------------------------------------------------------------


class PointGeometry(BaseModel):
    type: Literal["Point"] = "Point"
    coordinates: list[float]  # [lon, lat]


class PointProperties(BaseModel):
    name: str
    tags: list[str]
    likes: int
    dislikes: int
    # Last-modified timestamp so the list view can signal how fresh the info is. Bumped on
    # an approved edit/delete, not on votes (votes touch `last_confirmed_at`).
    updated_at: UtcDatetime
    # Null when unknown: no schedule, no `user_location`, an anonymous caller.
    is_open_now: bool | None = None
    distance_meters: int | None = None
    user_vote: str | None = None


class PointFeature(BaseModel):
    type: Literal["Feature"] = "Feature"
    id: int
    geometry: PointGeometry
    properties: PointProperties


class FeatureCollection(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[PointFeature]
    # RFC 7946 foreign members carrying pagination metadata.
    total: int
    limit: int
    offset: int


# --------------------------------------------------------------------------------------
# Response (cluster aggregation)
# --------------------------------------------------------------------------------------
#
# Deliberately **not** GeoJSON: a cell is not a Feature — it has no identity, it is not a place,
# and it exists only for the zoom it was computed at. The client feeds these straight into a map
# source it builds itself, so an envelope pretending otherwise would only have to be unwrapped.


class ClusterCell(BaseModel):
    count: int
    # The centroid of the cell's **points**, not the cell's own centre — so the bubble sits where
    # the places are rather than on a lattice nothing can see.
    # ⚠️ Stable to within float summation order, not bit-identical: `AVG(float8)` adds in whatever
    # order the scan produced, so two requests over the same points can answer a ULP apart. It is
    # a position, never a key — a client that identifies a marker by its centroid will churn.
    centroid: list[float]  # [lon, lat]
    # The extent of those same points: what a client zooms to when the bubble is tapped. A cell
    # holding one point has a zero-area bbox, which the caller pads — that is a real answer, and
    # padding it here would be inventing an extent the data does not have.
    bbox: list[float]  # [min_lon, min_lat, max_lon, max_lat]


class ClusterCollection(BaseModel):
    cells: list[ClusterCell]
    # Exact and uncapped, which is the whole point of the endpoint: it is the number a bubble
    # would otherwise have to infer from a page of features. Equal to the sum of the counts by
    # construction — the parts of an aggregate must add up to its whole.
    total: int
