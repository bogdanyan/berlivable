"""Console point screens: the browser, the authoring form, and delete/restore.

Two needs the deliberately narrow API does not cover:

- **A soft-deleted point is unreachable through the API.** `POST /utilities/search` is bbox-driven
  and active-only. The browser here
  lists points *including* inactive ones (`app.db.points`), and the restore button submits an
  `EDIT_POINT` carrying the staff-only `is_active` field.
- **Points need an authoring surface.** The contribution flow is a user's suggestion queue, not an
  editor for an operator fixing a bad name or adding a missing point.

Everything that writes goes through `db.suggestions.submit_suggestion` — the same function
`POST /utilities/suggest` calls, which auto-merges a staff submission. The rule:
the console is a *client* of the write path, so `updated_at`, the upload promotion, the key
entitlement and the merge ordering are inherited rather than reimplemented. Nothing here touches a
domain table.

**The form sends a delta, not its contents.** `_edit_delta` compares each field to the stored point
and submits only what differs, because an `EDIT_POINT` that changes nothing would still bump
`updated_at` — and that timestamp is the map's freshness signal (docs/API.md), not a
save-button counter. A save with no changes is refused, inline, having written nothing.

Its own router, included by `app.panel.routes`, so mounting and the CSRF route-walk test are
unchanged; `csrf_protect` is repeated at *this* router's level for the same reason it is there —
a screen must not be able to opt out.
"""

import dataclasses
import datetime
import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.errors import validation_error
from app.core.logging import EventCategory, log_event
from app.core.ratelimit import enforce
from app.db.models import Cluster, SuggestionType, Tag, User, UtilityPoint
from app.db.points import get_point_for_panel, list_points_page, point_coordinates
from app.db.session import get_db
from app.db.suggestions import submit_suggestion
from app.ingest.provenance import point_credit
from app.panel import MONTH_NAMES, POINTS_PATH
from app.panel.csrf import csrf_protect
from app.panel.session import require_panel_role
from app.panel.templating import render
from app.schemas.suggestions import (
    MAX_HOURS_RULES,
    MAX_IMAGES,
    SuggestedData,
    SuggestedHours,
    SuggestedTag,
    SuggestRequest,
)
from app.schemas.uploads import MAX_FILE_NAME_LENGTH, UploadFileType

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(csrf_protect)], include_in_schema=False)

CurrentOperator = Annotated[User, Depends(require_panel_role())]

_PAGE_SIZE = 25

# Mirrors the queue's ceiling: `page` reaches SQL as an OFFSET multiplication, and an unbounded
# integer overflows bigint there — a 500 for what is really a malformed URL.
_MAX_PAGE = 100_000

# The active filter as it appears in a URL → the query's argument. Words rather than `true`/`false`
# so every filter link is a literal from this map, and `ALL` (no filter) is the default: finding a
# deleted point is what this screen is for.
_ACTIVE_CHOICES: dict[str, bool | None] = {"ALL": None, "ACTIVE": True, "INACTIVE": False}

# Spare rows offered on the hours editor: **a full week**, so a point can be given its whole
# schedule in one pass rather than three days at a time. A point wanting several windows on one day
# (a café closing over lunch — legal, since `(utility_point_id, day_of_week)` is a plain index and
# only exact-duplicate rules are refused) saves once and gets seven more.
_BLANK_HOUR_ROWS = 7

_DAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


def _month_value(month: int | None) -> str:
    """A stored month as the template's `<option value>` — `""` is the year-round option."""
    return "" if month is None else str(month)


class _FormError(Exception):
    """A form the operator can fix: re-render the page with this message, having written nothing.

    Distinct from `APIError` on purpose — a 400 envelope would become the error page and take the
    operator's typing with it. Reserved for input; a tampered form (an unknown tag id, an
    unentitled S3 key) still travels the `APIError` path.
    """


class _UploadUrlRequest(BaseModel):
    """The uploader's JSON body. Images only — a `PROOF` is contributor evidence attached to a
    suggestion, never something an operator mints for themselves."""

    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(min_length=1, max_length=MAX_FILE_NAME_LENGTH)


@dataclasses.dataclass(frozen=True)
class PointForm:
    """The authoring form as submitted, before any interpretation.

    Every list here is submitted for **every** row the template renders, including the untouched
    ones, so `tag_name[i]` pairs with `tag_note[i]` positionally. A checkbox would break that (the
    browser omits an unchecked one), which is why membership travels separately in `tags` — as
    values, not indices.
    """

    name: str
    description: str
    address: str
    lon: str
    lat: str
    cluster_id: str
    fees_desc: str
    is_accessible: bool
    is_pet_allowed: bool
    tags: list[str]
    tag_name: list[str]
    tag_note: list[str]
    season_start_month: str
    season_end_month: str
    hour_day: list[str]
    hour_mode: list[str]
    hour_open: list[str]
    hour_close: list[str]
    keep_image: list[str]
    new_image: list[str]


def point_form(
    name: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    address: Annotated[str, Form()] = "",
    lon: Annotated[str, Form()] = "",
    lat: Annotated[str, Form()] = "",
    cluster_id: Annotated[str, Form()] = "",
    fees_desc: Annotated[str, Form()] = "",
    is_accessible: Annotated[bool, Form()] = False,
    is_pet_allowed: Annotated[bool, Form()] = False,
    tags: Annotated[list[str], Form()] = [],  # noqa: B006 — FastAPI reads the default, never mutates
    tag_name: Annotated[list[str], Form()] = [],  # noqa: B006
    tag_note: Annotated[list[str], Form()] = [],  # noqa: B006
    season_start_month: Annotated[str, Form()] = "",
    season_end_month: Annotated[str, Form()] = "",
    hour_day: Annotated[list[str], Form()] = [],  # noqa: B006
    hour_mode: Annotated[list[str], Form()] = [],  # noqa: B006
    hour_open: Annotated[list[str], Form()] = [],  # noqa: B006
    hour_close: Annotated[list[str], Form()] = [],  # noqa: B006
    keep_image: Annotated[list[str], Form()] = [],  # noqa: B006
    new_image: Annotated[list[str], Form()] = [],  # noqa: B006
) -> PointForm:
    """Read the point form as strings — parsing and refusal belong to `_draft_from_form`.

    Typed `Form(...)` fields (an `int` `cluster_id`, a `float` `lon`) would answer a typo with
    FastAPI's 400 envelope, which the panel renders as a full error page: the operator loses
    everything they typed to a mistyped decimal point. Strings arrive here and a `_FormError`
    re-renders the page with the values intact.
    """
    return PointForm(
        name=name.strip(),
        description=description.strip(),
        address=address.strip(),
        lon=lon.strip(),
        lat=lat.strip(),
        cluster_id=cluster_id.strip(),
        fees_desc=fees_desc.strip(),
        is_accessible=is_accessible,
        is_pet_allowed=is_pet_allowed,
        tags=tags,
        tag_name=tag_name,
        tag_note=tag_note,
        season_start_month=season_start_month.strip(),
        season_end_month=season_end_month.strip(),
        hour_day=hour_day,
        hour_mode=hour_mode,
        hour_open=hour_open,
        hour_close=hour_close,
        keep_image=keep_image,
        new_image=new_image,
    )


SubmittedForm = Annotated[PointForm, Depends(point_form)]


@dataclasses.dataclass(frozen=True)
class _Draft:
    """The form, parsed and normalized — the shape both CREATE and the EDIT delta are built from."""

    name: str
    description: str
    address: str
    coordinates: list[float]
    cluster_id: int
    fees_desc: str
    is_accessible: bool
    is_pet_allowed: bool
    tags: list[SuggestedTag]
    #: `[start_month, end_month]`, or `[]` for year-round — the payload shape `SuggestedData`
    #: wants, since `dataclasses.asdict` on this is what a CREATE submits.
    season: list[int]
    operating_hours: list[SuggestedHours]
    image_s3_keys: list[str]


@router.get("/points")
def point_browser(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    q: Annotated[str, Query(max_length=200)] = "",
    point_id: Annotated[str, Query(max_length=20)] = "",
    cluster_id: Annotated[str, Query(max_length=20)] = "",
    tag: Annotated[str, Query(max_length=50)] = "",
    active: Annotated[str, Query()] = "ALL",
    page: Annotated[int, Query(ge=1, le=_MAX_PAGE)] = 1,
) -> Response:
    """The point list: every point, deleted ones included, narrowed by the filter bar.

    ⚠️ **Both numeric filters are declared as strings.** The filter bar is a plain GET form, so an
    unset field is submitted as `cluster_id=` — and an `int | None` query parameter answers the
    empty string with a 400 error page. Nothing about "show me everything" should be an error, so
    the parsing happens here: a value that is not a number is simply no filter, and for the ID box
    the page says so rather than showing an unexplained empty table. `q` is a substring of the
    name, escaped in `app.db.points` so `%` stays a character.
    """
    if active not in _ACTIVE_CHOICES:
        raise validation_error("Unknown active filter.")

    cluster = int(cluster_id) if cluster_id.isdigit() else None
    # A non-numeric id can match nothing, and saying so beats an unexplained empty table. The
    # query is skipped entirely — running it without the filter would answer "0 points matching"
    # above a full page of unrelated rows.
    unmatched_id = bool(point_id) and not point_id.isdigit()
    if unmatched_id:
        rows: list[UtilityPoint] = []
        total = 0
    else:
        rows, total = list_points_page(
            db,
            point_id=int(point_id) if point_id.isdigit() else None,
            name=q,
            cluster_id=cluster,
            tag=tag or None,
            active=_ACTIVE_CHOICES[active],
            limit=_PAGE_SIZE,
            offset=(page - 1) * _PAGE_SIZE,
        )
    return render(
        request,
        "points.html",
        {
            "rows": rows,
            "total": total,
            "unmatched_id": unmatched_id,
            "clusters": _clusters(db),
            "tags": _tags(db),
            "filters": {
                "q": q,
                "point_id": point_id,
                "cluster_id": cluster,
                "tag": tag,
                "active": active,
            },
            "active_choices": tuple(_ACTIVE_CHOICES),
            "query": _filter_query(q, point_id, cluster, tag, active),
            "page": page,
            "page_count": max(1, -(-total // _PAGE_SIZE)),  # ceil, no import
        },
        user=user,
    )


@router.get("/points/new")
def new_point_form(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """The blank authoring form. Declared before `/points/{point_id}` so `new` stays a word."""
    return _render_form(request, db, user, point=None)


@router.post("/points")
def create_point(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    form: SubmittedForm,
) -> Response:
    """Author a new point: a `CREATE_POINT` suggestion, which auto-merges for staff."""
    try:
        draft = _draft_from_form(form)
        body = SuggestRequest(
            suggestion_type=SuggestionType.CREATE_POINT,
            suggested_data=_model(SuggestedData, dataclasses.asdict(draft)),
        )
    except _FormError as exc:
        return _render_form(request, db, user, point=None, form=form, error=str(exc))

    outcome = submit_suggestion(db, body=body, user=user)
    return RedirectResponse(f"{POINTS_PATH}/{outcome.point_id}", status_code=303)


@router.post("/points/upload-url")
def create_upload_url(
    user: CurrentOperator,
    body: _UploadUrlRequest,
) -> dict[str, object]:
    """Mint a presigned POST so the form can upload an image **straight to object storage**.

    The console needs its own route because the versioned `POST /uploads/presigned-url` is
    bearer-only and rejects the panel cookie by design (the two-worlds rule) — that separation is
    structural, so this is a second caller of `storage.generate_upload_post`, not an exception to
    it. The `presigned_url` limit is enforced inline for the same reason `/auth/login`'s is:
    `rate_limit(key="user")` resolves its identity through `get_current_user`, which is the *bearer*
    resolver. Staff are **not** exempt from it — it bounds S3 cost, not contribution rate.
    """
    enforce("presigned_url", str(user.id))

    content_type = storage.content_type_for(body.file_name)
    if content_type is None:
        raise validation_error("Only image uploads are supported.")

    s3_key, upload_url, upload_fields = storage.generate_upload_post(
        UploadFileType.IMAGE, body.file_name, user.id, content_type
    )
    # Same event as the API's: an orphan in the staging prefix must be traceable to a request
    # whichever surface minted it.
    log_event(
        logger,
        logging.INFO,
        "upload_url_minted",
        EventCategory.CONTENT,
        "presigned upload minted: IMAGE key=%s for user_id=%s",
        s3_key,
        user.id,
        file_type=UploadFileType.IMAGE.value,
        s3_key=s3_key,
        user_id=user.id,
        surface="panel",
    )
    return {"upload_url": upload_url, "upload_fields": upload_fields, "s3_key": s3_key}


@router.get("/points/{point_id}")
def point_form_page(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    point_id: Annotated[int, Path(ge=1)],
) -> Response:
    """One point, editable — and a deleted point opens here exactly like a live one."""
    return _render_form(request, db, user, point=get_point_for_panel(db, point_id))


@router.post("/points/{point_id}")
def edit_point(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    point_id: Annotated[int, Path(ge=1)],
    form: SubmittedForm,
) -> Response:
    """Save the form as an `EDIT_POINT` **delta** — only the fields that actually differ."""
    point = get_point_for_panel(db, point_id)
    try:
        draft = _draft_from_form(form)
        delta = _edit_delta(draft, point, point_coordinates(db, point_id))
        if not delta:
            raise _FormError("Nothing to save — no field changed.")
        body = SuggestRequest(
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=point_id,
            suggested_data=_model(SuggestedData, delta),
        )
    except _FormError as exc:
        return _render_form(request, db, user, point=point, form=form, error=str(exc))

    submit_suggestion(db, body=body, user=user)
    return RedirectResponse(f"{POINTS_PATH}/{point_id}", status_code=303)


@router.post("/points/{point_id}/delete")
def delete_point(
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    point_id: Annotated[int, Path(ge=1)],
) -> Response:
    """Soft-delete: a `DELETE_POINT` suggestion, which is the console's delete button.

    Back to the point's own page rather than the list — a deletion is undoable from there.
    """
    submit_suggestion(
        db,
        body=SuggestRequest(suggestion_type=SuggestionType.DELETE_POINT, target_point_id=point_id),
        user=user,
    )
    return RedirectResponse(f"{POINTS_PATH}/{point_id}", status_code=303)


@router.post("/points/{point_id}/restore")
def restore_point(
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    point_id: Annotated[int, Path(ge=1)],
) -> Response:
    """Undelete: an `EDIT_POINT` carrying `is_active=true`, the staff-only field.

    The point returns to `POST /utilities/search` with `updated_at` advanced — it is a real
    information change, exactly as its removal was.
    """
    submit_suggestion(
        db,
        body=SuggestRequest(
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=point_id,
            suggested_data=SuggestedData(is_active=True),
        ),
        user=user,
    )
    return RedirectResponse(f"{POINTS_PATH}/{point_id}", status_code=303)


# ---------------------------------------------------------------------------------------
# Form → payload
# ---------------------------------------------------------------------------------------


def _draft_from_form(form: PointForm) -> _Draft:
    """Parse and normalize the submitted form, or raise `_FormError` naming what to fix."""
    if not form.name:
        raise _FormError("Name is required.")

    notes = dict(zip(form.tag_name, form.tag_note, strict=False))
    selected = [name for name in form.tag_name if name in set(form.tags)]

    keys = [*form.keep_image, *form.new_image]
    if len(keys) > MAX_IMAGES:
        raise _FormError(f"A point carries at most {MAX_IMAGES} images.")

    return _Draft(
        name=form.name,
        description=form.description,
        address=form.address,
        coordinates=[
            _number(form.lon, "Longitude"),
            _number(form.lat, "Latitude"),
        ],
        cluster_id=_integer(form.cluster_id, "Cluster"),
        fees_desc=form.fees_desc,
        is_accessible=form.is_accessible,
        is_pet_allowed=form.is_pet_allowed,
        tags=[
            _model(SuggestedTag, {"name": name, "description": notes.get(name, "").strip() or None})
            for name in selected
        ],
        season=_season_from_form(form),
        operating_hours=_hours_from_form(form),
        image_s3_keys=keys,
    )


def _season_from_form(form: PointForm) -> list[int]:
    """The two month selects → `[start, end]`, or `[]` when both are "Year-round".

    Half a season is refused here rather than left to the schema: the operator picked one of
    two dropdowns and the page can say which one is missing, where a 400 envelope would throw
    the whole form away. The order is *not* checked — a start after an end is a wrapping winter
    season, not a mistake.
    """
    start, end = form.season_start_month, form.season_end_month
    if not start and not end:
        return []
    if not start or not end:
        raise _FormError("A season needs both a first and a last month.")
    months = [_integer(start, "Season start"), _integer(end, "Season end")]
    if not all(1 <= month <= 12 for month in months):
        raise _FormError("Season months must be between 1 and 12.")
    return months


def _hours_from_form(form: PointForm) -> list[SuggestedHours]:
    """The hours grid → rules. A row whose day is blank is a row the operator left empty."""
    rules: list[SuggestedHours] = []
    rows = zip(form.hour_day, form.hour_mode, form.hour_open, form.hour_close, strict=False)
    for day, mode, opens, closes in rows:
        if not day.strip():
            continue
        is_24h = mode == "24h"
        rules.append(
            _model(
                SuggestedHours,
                {
                    "day_of_week": _integer(day, "Day"),
                    "is_24h": is_24h,
                    # A window row needs both times; the schema then refuses a zero-length one.
                    "open_time": "00:00" if is_24h else _time(opens, "Opening time"),
                    "close_time": "00:00" if is_24h else _time(closes, "Closing time"),
                },
            )
        )
    return rules


def _edit_delta(draft: _Draft, point: UtilityPoint, coordinates: list[float]) -> dict[str, object]:
    """Only the fields that differ from the stored point.

    This is what keeps `updated_at` meaning "the information changed": submitting the whole form
    would mark every scalar as written and bump the timestamp on a save that changed nothing. The
    collections are compared as normalized tuples, since `[tag_a, tag_b]` and `[tag_b, tag_a]`
    describe the same point.
    """
    delta: dict[str, object] = {}
    for field, current in (
        ("name", point.name),
        ("description", point.description or ""),
        ("address", point.address or ""),
        ("fees_desc", point.fees_desc or ""),
        ("cluster_id", point.cluster_id),
        ("is_accessible", point.is_accessible),
        ("is_pet_allowed", point.is_pet_allowed),
    ):
        value = getattr(draft, field)
        if value != current:
            delta[field] = value

    if draft.coordinates != coordinates:
        delta["coordinates"] = draft.coordinates

    if _tag_key(draft.tags) != sorted(
        (link.tag.name, link.description or "") for link in point.tag_links
    ):
        delta["tags"] = draft.tags

    # A collection, so `[]` is a real value — the one way to put a point back to year-round.
    current_season = (
        [point.season_start_month, point.season_end_month]
        if point.season_start_month is not None
        else []
    )
    if draft.season != current_season:
        delta["season"] = draft.season

    if _hours_key(draft.operating_hours) != sorted(
        (row.day_of_week, row.is_24h, row.open_time, row.close_time)
        for row in point.operating_hours
    ):
        delta["operating_hours"] = draft.operating_hours

    if draft.image_s3_keys != [image.s3_key for image in point.images]:
        delta["image_s3_keys"] = draft.image_s3_keys

    return delta


def _tag_key(tags: list[SuggestedTag]) -> list[tuple[str, str]]:
    return sorted((tag.name, tag.description or "") for tag in tags)


_HourKey = tuple[int, bool, datetime.time, datetime.time]


def _hours_key(hours: list[SuggestedHours]) -> list[_HourKey]:
    return sorted(
        (rule.day_of_week, rule.is_24h, rule.open_time, rule.close_time) for rule in hours
    )


def _model[T: BaseModel](model: type[T], values: dict[str, object]) -> T:
    """Build a wire model, turning its `ValidationError` into an inline form message.

    The bounds live in `app.schemas.suggestions` — one vocabulary for the API and the console — but
    a pydantic `ValidationError` raised here is not a `RequestValidationError` and nothing would
    catch it: a name one character too long would be a 500.
    """
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        reason = first.get("msg", "invalid value")
        raise _FormError(f"{location}: {reason}" if location else reason) from exc


def _number(value: str, label: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise _FormError(f"{label} must be a number.") from None


def _integer(value: str, label: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise _FormError(f"{label} is required.") from None


def _time(value: str, label: str) -> str:
    if not value.strip():
        raise _FormError(f"{label} is required unless the rule is 24h.")
    return value.strip()


# ---------------------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------------------


def _render_form(
    request: Request,
    db: Session,
    user: User,
    *,
    point: UtilityPoint | None,
    form: PointForm | None = None,
    error: str | None = None,
) -> Response:
    """The authoring form, for a new point or an existing one.

    `form` is the rejected submission: when it is present the page echoes what the operator typed
    rather than the stored row, so a refusal costs them nothing. Images are the exception — they
    are already uploaded objects, so they are always rendered from the keys currently in play.
    """
    tags = _tags(db)
    if point is None:
        values = _blank_values()
        images: list[dict[str, str]] = []
    else:
        lon, lat = point_coordinates(db, point.id)
        values = _values_from_point(point, lon, lat)
        images = [
            {"key": image.s3_key, "url": storage.build_read_url(image.s3_key)}
            for image in point.images
        ]

    if form is not None:
        values = _values_from_form(form, values)
        kept = set(form.keep_image)
        images = [image for image in images if image["key"] in kept]

    return render(
        request,
        "point_form.html",
        {
            "point": point,
            # Where the data came from, or `None` for a contributed point — the same answer
            # `GET /utilities/{id}` gives a card, from the same module, so the console and the app
            # cannot credit one point to two different places.
            "credit": point_credit(db, point.id) if point is not None else None,
            "values": values,
            "images": images,
            "new_images": list(form.new_image) if form is not None else [],
            "clusters": _clusters(db),
            "tags": tags,
            "days": tuple(enumerate(_DAY_NAMES)),
            "months": tuple((str(i), name) for i, name in enumerate(MONTH_NAMES, start=1)),
            "hour_rows": _hour_rows(values["hours"]),
            "max_images": MAX_IMAGES,
            "error": error,
        },
        user=user,
        status_code=400 if error else 200,
    )


def _blank_values() -> dict[str, object]:
    return {
        "name": "",
        "description": "",
        "address": "",
        "lon": "",
        "lat": "",
        "cluster_id": None,
        "fees_desc": "",
        "is_accessible": False,
        "is_pet_allowed": False,
        "tags": {},  # tag name → the per-point note
        "season_start_month": "",
        "season_end_month": "",
        "hours": [],
    }


def _values_from_point(point: UtilityPoint, lon: float, lat: float) -> dict[str, object]:
    return {
        "name": point.name,
        "description": point.description or "",
        "address": point.address or "",
        "lon": repr(lon),
        "lat": repr(lat),
        "cluster_id": point.cluster_id,
        "fees_desc": point.fees_desc or "",
        "is_accessible": point.is_accessible,
        "is_pet_allowed": point.is_pet_allowed,
        "tags": {link.tag.name: link.description or "" for link in point.tag_links},
        # Strings, because the template compares them to the `<option value>`s it renders.
        "season_start_month": _month_value(point.season_start_month),
        "season_end_month": _month_value(point.season_end_month),
        "hours": [
            {
                "day": str(row.day_of_week),
                "mode": "24h" if row.is_24h else "window",
                "open": row.open_time.strftime("%H:%M"),
                "close": row.close_time.strftime("%H:%M"),
            }
            for row in sorted(
                point.operating_hours, key=lambda row: (row.day_of_week, row.open_time)
            )
        ],
    }


def _values_from_form(form: PointForm, fallback: dict[str, object]) -> dict[str, object]:
    """Echo a refused submission back into the form."""
    selected = set(form.tags)
    notes = dict(zip(form.tag_name, form.tag_note, strict=False))
    rows = zip(form.hour_day, form.hour_mode, form.hour_open, form.hour_close, strict=False)
    return {
        **fallback,
        "name": form.name,
        "description": form.description,
        "address": form.address,
        "lon": form.lon,
        "lat": form.lat,
        "cluster_id": int(form.cluster_id) if form.cluster_id.isdigit() else None,
        "fees_desc": form.fees_desc,
        "is_accessible": form.is_accessible,
        "is_pet_allowed": form.is_pet_allowed,
        "tags": {name: notes.get(name, "") for name in selected},
        "season_start_month": form.season_start_month,
        "season_end_month": form.season_end_month,
        "hours": [
            {"day": day, "mode": mode, "open": opens, "close": closes}
            for day, mode, opens, closes in rows
            if day.strip()
        ],
    }


def _hour_rows(existing: list[dict[str, str]]) -> list[dict[str, str]]:
    """The point's rules plus a week of blanks — never more rows than a suggestion can carry.

    The cap is `MAX_HOURS_RULES`: a form that offered a 22nd row would be inviting the operator to
    fill in something the schema then refuses, which is a worse failure than the row not existing.
    """
    rows = [*existing, *(_blank_hour() for _ in range(_BLANK_HOUR_ROWS))]
    return rows[:MAX_HOURS_RULES]


def _blank_hour() -> dict[str, str]:
    return {"day": "", "mode": "window", "open": "", "close": ""}


def _clusters(db: Session) -> list[Cluster]:
    return list(db.scalars(select(Cluster).order_by(Cluster.name)).all())


def _tags(db: Session) -> list[Tag]:
    return list(db.scalars(select(Tag).order_by(Tag.display_name)).all())


def _filter_query(q: str, point_id: str, cluster_id: int | None, tag: str, active: str) -> str:
    """The filter bar as a query string, so paging links keep the operator's filter.

    Built with `urlencode` rather than string concatenation: `q` and `tag` are operator text, and a
    `&` in a name would otherwise invent a parameter.
    """
    pairs = [("q", q), ("point_id", point_id), ("tag", tag), ("active", active)]
    if cluster_id is not None:
        pairs.append(("cluster_id", str(cluster_id)))
    return urlencode([(key, value) for key, value in pairs if value])
