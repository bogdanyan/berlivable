"""Wire schemas for the metadata endpoints (`GET /clusters`, `GET /tags`, `POST /tags`).

Shapes are fixed by the API contract (`docs/API.md` §7). Each item model
sets `from_attributes` so FastAPI can serialize ORM rows directly; the list wrappers carry
the `{ "items": [...] }` envelope the contract specifies.
"""

from pydantic import BaseModel, ConfigDict, Field

# The tag vocabulary is shared: a name created here is what `suggested_data.tags[].name`
# references, so the two bounds must be the same one. A tag whose name could not be spelled
# in a suggestion would be unusable.
from app.schemas.suggestions import MAX_TAG_NAME_LENGTH

MAX_TAG_DISPLAY_NAME_LENGTH = 100

# `name` is a machine key — it travels in search filters and suggestion payloads, and the whole
# seeded vocabulary is lowercase snake_case (`wifi`, `drinking_water`, `baby_changing`). Pinning
# the shape here keeps a moderator from minting `"Cooling Zone"` as a key clients must then quote;
# the human label belongs in `display_name`, which is free text.
TAG_NAME_PATTERN = r"^[a-z0-9]+(_[a-z0-9]+)*$"


class ClusterBounds(BaseModel):
    """The cluster's extent, in the GeoJSON axis order the rest of the contract uses."""

    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float


class ClusterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    timezone: str
    is_active: bool
    # `null` when the cluster has no box drawn — which means "no limit", not "empty region".
    bounds: ClusterBounds | None = None

    @classmethod
    def from_model(cls, cluster: object) -> "ClusterOut":
        """Built explicitly, not by `from_attributes`: `bounds` is four flat columns on the row."""
        out = cls.model_validate(cluster)
        if getattr(cluster, "has_bounds", False):
            out.bounds = ClusterBounds(
                min_lon=cluster.min_lon,  # type: ignore[attr-defined]
                min_lat=cluster.min_lat,  # type: ignore[attr-defined]
                max_lon=cluster.max_lon,  # type: ignore[attr-defined]
                max_lat=cluster.max_lat,  # type: ignore[attr-defined]
            )
        return out


class TagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    display_name: str


class CreateTagRequest(BaseModel):
    """`POST /tags` body. `extra="forbid"` per the write-payload convention: a typo must 400."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_TAG_NAME_LENGTH, pattern=TAG_NAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=MAX_TAG_DISPLAY_NAME_LENGTH)


class ClusterListResponse(BaseModel):
    items: list[ClusterOut]


class TagListResponse(BaseModel):
    items: list[TagOut]
