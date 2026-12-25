"""Utility-point endpoints (API contract §2, §3). Hosts spatial search, point detail, and
voting. Suggestions are in `app.routers.suggestions`.

`POST /utilities/search`: returns `is_active` points as a GeoJSON FeatureCollection.
Supports a PostGIS bounding box (`ST_MakeEnvelope`) and/or a radius around `user_location`
(spatial core), plus attribute filters, tri-state open-now, per-result distance, and
sorting, and the trusted-places floor over the vote counts. Open-now is evaluated
in SQL — it is a *pre-pagination* filter, so a Python post-filter would corrupt
`total`/limit/offset, and the same holds for every other filter here.

`POST /utilities/search/clusters`: the same corpus as counts over a fixed grid, for a map
that draws bubbles carrying numbers. ⚠️ **The two must filter identically or the map lies** — a
bubble is a claim about what expanding it will show — so the filter half of both requests is one
`PointQuery` and `_spatial_conditions`/`_attribute_conditions` take that base. Duplicating the
filter logic is the implementation that reads fine and produces wrong bubbles; the test that
catches a drift is `sum(cell.count) == search.total`.

`GET /utilities/{id}`: deep-dive card for a single `is_active` point; 404 envelope
otherwise.

`POST /utilities/{id}/vote`: LIKE/DISLIKE/NONE, maintaining the denormalized like/dislike
counts. Both reads are `Auth: Optional` and surface the caller's own `user_vote`.
"""

import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from geoalchemy2 import Geography
from geoalchemy2.functions import ST_X, ST_Y
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Integer,
    Time,
    and_,
    case,
    cast,
    exists,
    false,
    func,
    null,
    or_,
    select,
)
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.deps import get_current_user, get_optional_user
from app.core.errors import not_found
from app.core.grid import cell_size
from app.core.ratelimit import rate_limit
from app.core.storage import build_read_url
from app.db.models import (
    Cluster,
    OperatingHours,
    SuggestionStatus,
    Tag,
    User,
    UserRole,
    UserVote,
    UtilityPoint,
    UtilityPointSuggestion,
    UtilityPointTag,
    VoteType,
)
from app.db.session import get_db
from app.ingest.provenance import point_credit
from app.schemas.common import MessageResponse, error_responses
from app.schemas.detail import PointDetail, PointSourceCredit, ScheduleEntry, TagWithNote
from app.schemas.search import (
    ClusterCell,
    ClusterCollection,
    ClusterRequest,
    FeatureCollection,
    PointFeature,
    PointGeometry,
    PointProperties,
    PointQuery,
    SearchRequest,
    SortField,
    SortOrder,
    UserLocation,
)
from app.schemas.vote import VoteAction, VoteRequest

router = APIRouter(tags=["utilities"], responses=error_responses(400, 401, 404, 413, 429, 500))


def _center(location: UserLocation) -> ColumnElement:
    """A 4326 point geometry for the user's location (named lat/lon -> [lon, lat] geom)."""
    return func.ST_SetSRID(func.ST_MakePoint(location.lon, location.lat), 4326)


def _spatial_conditions(req: PointQuery) -> list[ColumnElement[bool]]:
    """bbox -> ST_Intersects over ST_MakeEnvelope (GiST-assisted); radius_meters -> ST_DWithin
    in metres via a geography cast, applied only when a user_location is supplied (contract)."""
    conditions: list[ColumnElement[bool]] = []
    spatial = req.spatial_filter
    if spatial is None:
        return conditions

    if spatial.bbox is not None:
        min_lon, min_lat, max_lon, max_lat = spatial.bbox
        envelope = func.ST_MakeEnvelope(min_lon, min_lat, max_lon, max_lat, 4326)
        conditions.append(func.ST_Intersects(UtilityPoint.geom, envelope))

    if spatial.radius_meters is not None and req.user_location is not None:
        conditions.append(
            func.ST_DWithin(
                cast(UtilityPoint.geom, Geography),
                cast(_center(req.user_location), Geography),
                spatial.radius_meters,
            )
        )

    return conditions


def _local_time_parts(
    at: datetime.datetime | None,
) -> tuple[ColumnElement, ColumnElement, ColumnElement]:
    """Wall-clock time, day-of-week and month at which open/closed is judged.

    Both search endpoints take their moment from here, so they cannot disagree about it.

    `at` is already wall-clock time in each point's cluster timezone, so it is used as it is: a
    trip through UTC would shift times that a clock change skips or repeats. Without it,
    `now() AT TIME ZONE tz` yields the same kind of naive local timestamp.

    From that timestamp we derive the local time,
    DOW (Postgres EXTRACT(DOW): 0=Sunday, matching operating_hours.day_of_week) and month
    (1–12, matching `utility_points.season_start_month`). The season is evaluated in the same
    zone as the hours — a point does not come back into season on the caller's clock.
    """
    local = (
        func.timezone(Cluster.timezone, func.now())
        if at is None
        else cast(at, DateTime(timezone=False))
    )
    return (
        cast(local, Time),
        cast(func.extract("dow", local), Integer),
        cast(func.extract("month", local), Integer),
    )


def _out_of_season_expression(local_month: ColumnElement) -> ColumnElement:
    """Whether the point's season excludes the given cluster-local month.

    Inclusive on both ends and **wrapping**: `[11, 3]` is a winter season, true from November
    through March. A point with no season (both columns null) is never out of season — the `IS NOT
    NULL` guard is what keeps this arm from comparing against NULL and answering NULL, which the
    enclosing CASE would read as "not out of season" by luck rather than by design.
    """
    start = UtilityPoint.season_start_month
    end = UtilityPoint.season_end_month
    in_season = or_(
        and_(start <= end, local_month >= start, local_month <= end),
        and_(start > end, or_(local_month >= start, local_month <= end)),  # wraps New Year
    )
    return and_(start.is_not(None), ~in_season)


def _open_now_expression(
    local_time: ColumnElement, local_dow: ColumnElement, local_month: ColumnElement
) -> ColumnElement:
    """Tri-state open-now as a SQL CASE: NULL (no hours) / true (open) / false (closed).

    Matches a point's operating_hours evaluated in the cluster timezone, handling 24h rows,
    normal same-day spans, and overnight spans (close_time < open_time) that carry into the
    next day — both the evening part (today's row) and the early-morning part (yesterday's row).

    ⚠️ **The season is checked first**. Out of season the answer is a concrete `false`,
    including for a point that has no schedule rows at all — "we know it is shut until May" is
    not the same claim as "nobody filed the hours". Evaluating the hours first would answer
    NULL there and the closed-fountain case would read as unknown.
    """
    oh = OperatingHours
    is_overnight = oh.open_time > oh.close_time

    today = and_(
        oh.day_of_week == local_dow,
        or_(
            oh.is_24h.is_(True),
            and_(  # normal span
                oh.is_24h.is_(False),
                oh.open_time <= oh.close_time,
                oh.open_time <= local_time,
                local_time < oh.close_time,
            ),
            and_(is_overnight, local_time >= oh.open_time),  # overnight, evening part
        ),
    )
    yesterday = and_(  # overnight span opened yesterday, still open in the small hours
        oh.day_of_week == (local_dow + 6) % 7,
        is_overnight,
        local_time < oh.close_time,
    )

    point_rows = select(oh.id).where(oh.utility_point_id == UtilityPoint.id)
    has_hours = exists(point_rows)
    is_open = exists(point_rows.where(or_(today, yesterday)))
    # NULL only when the point has no schedule at all *and* is in season; otherwise a concrete
    # open/closed bool. Arm order is the contract — see the docstring.
    return case(
        (_out_of_season_expression(local_month), false()),
        (has_hours, is_open),
        else_=null(),
    )


def _attribute_conditions(
    req: PointQuery, open_now_expr: ColumnElement
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    filters = req.attribute_filters
    if filters is None:
        return conditions

    if filters.cluster_id is not None:
        conditions.append(UtilityPoint.cluster_id == filters.cluster_id)
    if filters.is_accessible is not None:
        conditions.append(UtilityPoint.is_accessible.is_(filters.is_accessible))
    if filters.is_pet_allowed is not None:
        conditions.append(UtilityPoint.is_pet_allowed.is_(filters.is_pet_allowed))
    if filters.is_owner_verified is not None:
        conditions.append(UtilityPoint.is_owner_verified.is_(filters.is_owner_verified))

    # Trusted places: a quality floor over the denormalized vote counts, evaluated in SQL
    # like every other filter so it is applied *before* pagination and `total` stays exact. Only
    # `true` filters — see `AttributeFilters.is_trusted`.
    if filters.is_trusted:
        threshold = get_settings().trusted_min_net_likes
        conditions.append(UtilityPoint.like_count - UtilityPoint.dislike_count >= threshold)

    # AND semantics: one EXISTS per tag (EXISTS avoids row multiplication, keeping total exact).
    for tag_name in filters.tags or []:
        conditions.append(
            exists(
                select(UtilityPointTag.tag_id)
                .join(Tag, Tag.id == UtilityPointTag.tag_id)
                .where(
                    UtilityPointTag.utility_point_id == UtilityPoint.id,
                    Tag.name == tag_name,
                )
            )
        )

    if filters.is_open_now is not None:
        conditions.append(open_now_expr.is_(filters.is_open_now))

    return conditions


def _distance_expression(location: UserLocation | None) -> ColumnElement:
    """Great-circle distance in metres from the user, or NULL when no location is given."""
    if location is None:
        return null()
    return func.ST_Distance(cast(UtilityPoint.geom, Geography), cast(_center(location), Geography))


def _user_vote_expression(user: User | None) -> ColumnElement:
    """The caller's own stored vote per row (LIKE/DISLIKE), or NULL when anonymous.

    A correlated scalar subquery keyed on the row's point id, so it stays a single query with
    no row multiplication (each point still yields exactly one feature). Anonymous callers get
    a plain NULL — no subquery at all.
    """
    if user is None:
        return null()
    return (
        select(UserVote.vote_type)
        .where(
            UserVote.user_id == user.id,
            UserVote.utility_point_id == UtilityPoint.id,
        )
        .scalar_subquery()
    )


def _pending_suggestion_expression(user: User | None) -> ColumnElement:
    """Whether this caller already has a PENDING suggestion for the row's point.

    Built the same way as `_user_vote_expression` — a correlated subquery on the row's point id,
    and a plain constant for a caller the question cannot be asked of. It reports the
    one-pending-per-point rule that `submit_suggestion` enforces, so the client can refuse the
    edit/removal screens up front rather than let the submit come back 409.

    Two callers get `False` for reasons worth keeping straight: an **anonymous** reader, who has
    no pending anything and is prompted to sign in before any of this matters, and **staff**, who
    are exempt from the rule — a moderator's submissions auto-merge and never queue, so a stale
    row of their own must not disable their own buttons. The exemption is mirrored from the write
    path deliberately: two places state it, and they have to agree or the UI lies in one
    direction or the other.
    """
    if user is None or user.role in (UserRole.MODERATOR, UserRole.ADMIN):
        return false()
    return exists().where(
        UtilityPointSuggestion.user_id == user.id,
        UtilityPointSuggestion.target_point_id == UtilityPoint.id,
        UtilityPointSuggestion.status == SuggestionStatus.PENDING,
    )


def _order_by(req: SearchRequest, distance_expr: ColumnElement) -> list[ColumnElement]:
    """Sort column per the request, always with id as the final deterministic tiebreaker.

    DISTANCE without a user_location can't be computed, so it falls back to id order.
    """
    tiebreak = UtilityPoint.id.asc()
    sort = req.sort
    if sort is None:
        return [tiebreak]

    if sort.field is SortField.DISTANCE:
        if req.user_location is None:
            return [tiebreak]
        column = distance_expr
    elif sort.field is SortField.LIKES:
        column = UtilityPoint.like_count
    else:  # CREATED_AT
        column = UtilityPoint.created_at

    ordered = column.desc() if sort.order is SortOrder.DESC else column.asc()
    return [ordered, tiebreak]


@router.post(
    "/utilities/search",
    response_model=FeatureCollection,
    dependencies=[Depends(rate_limit("search_ip"))],
)
def search_utilities(
    req: SearchRequest,
    viewer: Annotated[User | None, Depends(get_optional_user)],
    db: Annotated[Session, Depends(get_db)],
) -> FeatureCollection:
    """Search over active utility points, returned as a GeoJSON FeatureCollection.

    `Auth: Optional` — an authenticated caller sees their own `user_vote` per feature; an
    anonymous one gets `null`.
    """
    open_now_expr = _open_now_expression(*_local_time_parts(req.at))
    distance_expr = _distance_expression(req.user_location)
    user_vote_expr = _user_vote_expression(viewer)

    conditions = [
        UtilityPoint.is_active.is_(True),
        *_spatial_conditions(req),
        *_attribute_conditions(req, open_now_expr),
    ]

    total = db.scalar(
        select(func.count())
        .select_from(UtilityPoint)
        .join(Cluster, Cluster.id == UtilityPoint.cluster_id)
        .where(*conditions)
    )

    rows = db.execute(
        select(
            UtilityPoint,
            ST_X(UtilityPoint.geom),
            ST_Y(UtilityPoint.geom),
            distance_expr,
            open_now_expr,
            user_vote_expr,
        )
        .join(Cluster, Cluster.id == UtilityPoint.cluster_id)
        .where(*conditions)
        .options(selectinload(UtilityPoint.tag_links).selectinload(UtilityPointTag.tag))
        .order_by(*_order_by(req, distance_expr))
        .limit(req.pagination.limit)
        .offset(req.pagination.offset)
    ).all()

    features = [
        PointFeature(
            id=point.id,
            geometry=PointGeometry(coordinates=[lon, lat]),
            properties=PointProperties(
                name=point.name,
                # Sorted by machine name for a stable order across requests (matches detail).
                tags=[
                    link.tag.name
                    for link in sorted(point.tag_links, key=lambda link: link.tag.name)
                ],
                likes=point.like_count,
                dislikes=point.dislike_count,
                is_open_now=open_now,
                distance_meters=round(distance) if distance is not None else None,
                updated_at=point.updated_at,
                user_vote=user_vote.value if user_vote is not None else None,
            ),
        )
        for point, lon, lat, distance, open_now, user_vote in rows
    ]

    return FeatureCollection(
        features=features,
        total=total or 0,
        limit=req.pagination.limit,
        offset=req.pagination.offset,
    )


@router.post(
    "/utilities/search/clusters",
    response_model=ClusterCollection,
    dependencies=[Depends(rate_limit("search_ip"))],
)
def search_clusters(
    req: ClusterRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ClusterCollection:
    """Aggregate the same search over a fixed grid: one row per occupied cell, plus an exact total.

    `Auth: None` — a count carries nothing caller-specific. There is no `user_vote` to report and
    no distance to measure, so unlike `/utilities/search` this route does not resolve a caller at
    all.

    One `GROUP BY` over the cell indexes, with no cap, no pagination and no sort: an aggregate has
    nothing to paginate and no row order to choose, and the grid bounds the row count by
    construction (`app.core.grid`). The aggregates are all the client needs to draw a bubble —
    how many, where they sit, and what to zoom to.
    """
    open_now_expr = _open_now_expression(*_local_time_parts(req.at))

    lon, lat = ST_X(UtilityPoint.geom), ST_Y(UtilityPoint.geom)
    dx, dy = cell_size(req.bbox)

    rows = db.execute(
        select(
            func.count(),
            func.avg(lon),
            func.avg(lat),
            func.min(lon),
            func.min(lat),
            func.max(lon),
            func.max(lat),
        )
        .select_from(UtilityPoint)
        .join(Cluster, Cluster.id == UtilityPoint.cluster_id)
        .where(
            UtilityPoint.is_active.is_(True),
            *_spatial_conditions(req),
            *_attribute_conditions(req, open_now_expr),
        )
        # The lattice, and the reason the cell size is a power of two: `x / dx` is exact in binary
        # floating point, so this `floor` and `grid.cell_index` cannot disagree about a point
        # sitting on a boundary. Grouped on the quotient rather than a cast of it — an integer
        # cast would have to answer for an overflow the float never risks.
        .group_by(func.floor(lon / dx), func.floor(lat / dy))
    ).all()

    cells = [
        ClusterCell(
            count=count,
            centroid=[avg_lon, avg_lat],
            bbox=[min_lon, min_lat, max_lon, max_lat],
        )
        for count, avg_lon, avg_lat, min_lon, min_lat, max_lon, max_lat in rows
    ]
    return ClusterCollection(cells=cells, total=sum(cell.count for cell in cells))


@router.get("/utilities/{point_id}", response_model=PointDetail)
def get_utility_point(
    point_id: int,
    viewer: Annotated[User | None, Depends(get_optional_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PointDetail:
    """Return the deep-dive card for a single active point, or a 404 envelope.

    `Auth: Optional` — surfaces the caller's own `user_vote` (`null` for anonymous reads) and
    their own `has_pending_suggestion`, which is what lets the card refuse an edit or a removal
    up front instead of on the submit.
    """
    row = db.execute(
        select(
            UtilityPoint,
            ST_X(UtilityPoint.geom),
            ST_Y(UtilityPoint.geom),
            # Same correlated-subquery helper the search list uses, so both reads resolve the
            # caller's own vote one way (NULL for anonymous).
            _user_vote_expression(viewer),
            # The card disables its edit/removal pair off this rather than letting the
            # submit come back 409. Detail only — the search list has no such control.
            _pending_suggestion_expression(viewer),
        )
        .where(UtilityPoint.id == point_id, UtilityPoint.is_active.is_(True))
        .options(
            selectinload(UtilityPoint.tag_links).selectinload(UtilityPointTag.tag),
            selectinload(UtilityPoint.operating_hours),
            selectinload(UtilityPoint.images),
        )
    ).first()

    if row is None:
        raise not_found("Utility point not found.")

    point, lon, lat, user_vote, has_pending = row
    schedule = sorted(
        (ScheduleEntry.model_validate(oh) for oh in point.operating_hours),
        key=lambda e: (e.day_of_week, e.open_time),
    )

    return PointDetail(
        id=point.id,
        name=point.name,
        description=point.description,
        address=point.address,
        coordinates=[lon, lat],
        cluster_id=point.cluster_id,
        is_accessible=point.is_accessible,
        is_pet_allowed=point.is_pet_allowed,
        is_owner_verified=point.is_owner_verified,
        fees_desc=point.fees_desc,
        season_start_month=point.season_start_month,
        season_end_month=point.season_end_month,
        tags=[
            TagWithNote(
                name=link.tag.name,
                display_name=link.tag.display_name,
                description=link.description,
            )
            for link in sorted(point.tag_links, key=lambda link: link.tag.name)
        ],
        images_urls=[build_read_url(img.s3_key) for img in point.images],
        schedule=schedule,
        likes=point.like_count,
        dislikes=point.dislike_count,
        user_vote=user_vote.value if user_vote is not None else None,
        has_pending_suggestion=bool(has_pending),
        # A second statement rather than a column on the query above: the ledger is a different
        # table with a different cardinality, and the overwhelming majority of points have no row
        # in it at all — an outer join would widen every card read to credit the imported minority.
        source=_source_credit(db, point.id),
        updated_at=point.updated_at,
        last_confirmed_at=point.last_confirmed_at,
    )


def _source_credit(db: Session, point_id: int) -> PointSourceCredit | None:
    """The card's credit line, or `None` for a contributed point.

    ⚠️ `None` is the answer for a hand-entered point, not a missing one — there is no sentinel
    "user" source in the ledger, so the client renders the absence as "Community".
    """
    credit = point_credit(db, point_id)
    if credit is None:
        return None
    return PointSourceCredit(
        key=credit.key,
        name=credit.name,
        licence=credit.licence,
        attribution=credit.attribution,
        has_community_edits=credit.has_community_edits,
    )


@router.post(
    "/utilities/{point_id}/vote",
    response_model=MessageResponse,
    dependencies=[Depends(rate_limit("vote", key="user"))],
)
def vote_on_point(
    point_id: int,
    body: VoteRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Set the caller's vote on a point (LIKE / DISLIKE / NONE), maintaining the denormalized
    counts. A LIKE also refreshes `last_confirmed_at` (a like re-confirms the point is still
    accurate); voting never touches `updated_at`, which tracks info edits (freshness contract,
    see `app.db.suggestions`). 404 when the point is absent or inactive.
    """
    # Lock the point row so concurrent votes on the same point serialize: the count recompute
    # below must see every committed vote, and two racing recomputes would otherwise clobber
    # each other. Only active points are votable (mirrors detail's visibility).
    point = db.scalar(
        select(UtilityPoint)
        .where(UtilityPoint.id == point_id, UtilityPoint.is_active.is_(True))
        .with_for_update()
    )
    if point is None:
        raise not_found("Utility point not found.")

    existing = db.get(UserVote, {"user_id": user.id, "utility_point_id": point_id})

    if body.vote_type is VoteAction.NONE:
        if existing is not None:
            db.delete(existing)
    else:
        vote_type = VoteType(body.vote_type.value)
        if existing is None:
            db.add(UserVote(user_id=user.id, utility_point_id=point_id, vote_type=vote_type))
        else:
            existing.vote_type = vote_type
            existing.updated_at = func.now()
        # A LIKE (new, switched-to, or re-affirmed) confirms the point is still accurate.
        if vote_type is VoteType.LIKE:
            point.last_confirmed_at = func.now()

    # Flush the row change, then recompute both counts from user_votes — drift-free, and under
    # the row lock it can't race. Deliberately does not assign point.updated_at.
    db.flush()
    counts = db.execute(
        select(
            func.count().filter(UserVote.vote_type == VoteType.LIKE),
            func.count().filter(UserVote.vote_type == VoteType.DISLIKE),
        ).where(UserVote.utility_point_id == point_id)
    ).one()
    point.like_count, point.dislike_count = counts

    db.commit()  # get_db does not commit for us
    return MessageResponse(message="Interaction state updated.")
