"""Point reads for the admin console.

`POST /utilities/search` is the client's view of the map: bbox-driven, active-only, ranked. That
makes a soft-deleted point unreachable through the API — which is exactly what an operator needs to
reach, so there is a **non-spatial, staff-only** listing here rather than widening the public
contract with an `include_inactive` flag nobody outside the console should send.

Three functions, all read-only. The first two are the console's:

- `list_points_page` — one page of the browser, with the filter set an operator actually works
  from (an exact id, a name fragment, a cluster, a tag, and the active flag).
- `get_point_for_panel` — one point with everything the form edits, **without** the `is_active`
  filter; the point of the screen is that a deleted point still opens.
- `point_coordinates` — `[lon, lat]` off `geom`. Not panel-specific: the write path's bounding-box
  check (`app.db.suggestions._validate_placement`) reads it too, for the edit that supplies a new
  `cluster_id` and no coordinate.

Nothing here writes. Point mutations go through `submit_suggestion` like every other write
(`app.db.suggestions`), so the console never becomes a second write path.
"""

from geoalchemy2.functions import ST_X, ST_Y
from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import not_found
from app.db.models import Tag, UtilityPoint, UtilityPointTag

# `name` reaches SQL as an `ILIKE` pattern, so the wildcards have to be neutralised: an operator
# typing "50%" means the characters, not "anything after 50". `\` is escaped first — escaping it
# afterwards would double the backslashes this function itself introduces.
_LIKE_ESCAPE = "\\"


def escape_like(value: str) -> str:
    """Quote `%`, `_` and the escape character so operator text matches literally."""
    for char in (_LIKE_ESCAPE, "%", "_"):
        value = value.replace(char, _LIKE_ESCAPE + char)
    return value


def list_points_page(
    session: Session,
    *,
    point_id: int | None = None,
    name: str | None = None,
    cluster_id: int | None = None,
    tag: str | None = None,
    active: bool | None = None,
    limit: int,
    offset: int,
) -> tuple[list[UtilityPoint], int]:
    """One page of points (newest first) plus the unpaginated total for that filter.

    Every filter is optional and they are ANDed. `active=None` means *both* — the browser's default,
    since finding a deleted point is the reason this screen exists. The tag filter is an `EXISTS`
    rather than a join, mirroring search's AND-semantics helper: a join would multiply rows and
    make `total` wrong.
    """
    conditions: list[ColumnElement[bool]] = []
    if point_id is not None:
        conditions.append(UtilityPoint.id == point_id)
    if name:
        conditions.append(UtilityPoint.name.ilike(f"%{escape_like(name)}%", escape=_LIKE_ESCAPE))
    if cluster_id is not None:
        conditions.append(UtilityPoint.cluster_id == cluster_id)
    if tag:
        conditions.append(
            exists(
                select(UtilityPointTag.tag_id)
                .join(Tag, Tag.id == UtilityPointTag.tag_id)
                .where(
                    UtilityPointTag.utility_point_id == UtilityPoint.id,
                    Tag.name == tag,
                )
            )
        )
    if active is not None:
        conditions.append(UtilityPoint.is_active.is_(active))

    total = session.scalar(select(func.count()).select_from(UtilityPoint).where(*conditions))
    rows = session.scalars(
        select(UtilityPoint)
        .where(*conditions)
        .options(selectinload(UtilityPoint.tag_links).selectinload(UtilityPointTag.tag))
        .order_by(UtilityPoint.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), total or 0


def get_point_for_panel(session: Session, point_id: int) -> UtilityPoint:
    """One point with its tags, hours and images — or a 404. **Inactive points included.**

    The eager loads are what the edit form reads; without them the template would issue a query per
    collection while rendering, after the request's own work is done.
    """
    point = session.scalar(
        select(UtilityPoint)
        .where(UtilityPoint.id == point_id)
        .options(
            selectinload(UtilityPoint.tag_links).selectinload(UtilityPointTag.tag),
            selectinload(UtilityPoint.operating_hours),
            selectinload(UtilityPoint.images),
        )
    )
    if point is None:
        raise not_found("Utility point not found.")
    return point


def point_coordinates(session: Session, point_id: int) -> list[float]:
    """`[lon, lat]` for a point, read through PostGIS.

    `geom` is a WKB element on the ORM object, so the coordinates come from `ST_X`/`ST_Y` the same
    way the search and detail endpoints get them — the axis order is the project's `[lon, lat]`
    convention, and the form both renders and compares against these exact values.
    """
    row = session.execute(
        select(ST_X(UtilityPoint.geom), ST_Y(UtilityPoint.geom)).where(UtilityPoint.id == point_id)
    ).first()
    if row is None:
        raise not_found("Utility point not found.")
    return [row[0], row[1]]
