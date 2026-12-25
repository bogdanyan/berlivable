"""Panel routes: the session endpoints, the dashboard, and the moderation queue.

This module holds everything a screen hangs off — a login form, a logout, and one page that proves
an operator got through. It also holds the suggestion queue, a detail page,
and the approve/reject decision.

Two properties come from the router, not from any handler here, and that is deliberate:
`csrf_protect` is attached to the **router**, so it applies to the login POST and to every screen
added later, and the security headers plus the rolled session cookie are stamped by
`PanelSecurityMiddleware`. A new route inherits all three or it does not exist. The whole router is
`include_in_schema=False`: `/panel` is not part of the versioned API contract and has no business
in the OpenAPI document generated for API clients.

The decision path is **not** implemented here — `db.suggestions.resolve_suggestion` is, and the
JSON API calls the same function. This module only turns a form into its arguments and a refusal
into a re-rendered page.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import ROLE_RANK
from app.core.errors import validation_error
from app.core.logging import EventCategory, log_event, set_current_user_id
from app.db.accounts import authenticate_password_user, log_failed_login
from app.db.models import SuggestionStatus, User, UtilityPoint, UtilityPointSuggestion
from app.db.session import get_db
from app.db.suggestions import (
    get_suggestion_with_submitter,
    list_suggestions_page,
    resolve_suggestion,
)
from app.panel import DASHBOARD_PATH, LOGIN_PATH, SUGGESTIONS_PATH
from app.panel import imports as imports_routes
from app.panel import points as points_routes
from app.panel import tags as tags_routes
from app.panel import users as users_routes
from app.panel.csrf import clear_csrf_cookie, csrf_protect
from app.panel.review import ordered_payload, review_context
from app.panel.session import (
    PANEL_MIN_ROLE,
    clear_session_cookie,
    mint_session_token,
    require_panel_role,
    set_session_cookie,
)
from app.panel.templating import render
from app.schemas.moderation import (
    MAX_RESOLUTION_REASON_LENGTH,
    ModerationSuggestionItem,
    ResolveAction,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    dependencies=[Depends(csrf_protect)],
    include_in_schema=False,
)

# The per-screen modules live outside this file — this router is the console's mount point, so
# including them here keeps `main.py` and the CSRF route-walk test unchanged. Each sub-router
# carries `csrf_protect` itself as well: a nested router must not depend on where it is included.
# Their guards differ (points and tags are MODERATOR, users is ADMIN), which is the other reason
# they are separate routers rather than sections of one.
router.include_router(points_routes.router)
router.include_router(users_routes.router)
router.include_router(tags_routes.router)
router.include_router(imports_routes.router)

# One message for every way signing in can fail — wrong password, unknown account, Google-only
# account, insufficient role. the no-enumeration rule, restated for a form.
_SIGN_IN_FAILED = "Sign-in failed. Check your email and password."

# Queue paging. A fixed size rather than an operator-chosen one: the queue is worked front to back,
# and a `limit` in the URL is a knob with no reader.
_PAGE_SIZE = 25

# `page` reaches SQL as `OFFSET (page - 1) * _PAGE_SIZE`, and an unbounded integer overflows
# Postgres' bigint there — a 500 with a traceback for what is really a malformed URL. Past the end
# of the queue every page is empty anyway, so the ceiling costs an operator nothing.
_MAX_PAGE = 100_000

# The status filter as it appears in a URL. `ALL` is the panel's own value for "no filter" — the
# service takes `status=None` — and keeping it a *word* means every filter link is a literal from
# this set, never caller-supplied text reaching the query.
_STATUS_ALL = "ALL"
_STATUS_CHOICES = (*(status.value for status in SuggestionStatus), _STATUS_ALL)

CurrentOperator = Annotated[User, Depends(require_panel_role())]


@router.get("/login")
def login_form(request: Request) -> Response:
    """The sign-in screen. Also where a session that has expired or was never started lands."""
    return render(request, "login.html", {"error": None})


@router.post("/login")
def login_submit(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
) -> Response:
    """Verify credentials and start a panel session.

    The credential check is `authenticate_password_user` — the same function `POST /auth/login`
    calls, so panel and API attempts share one rate-limit bucket per email and per IP, and the
    timing-equalizing dummy verify applies here too. Only the shape of the refusal differs: a
    re-rendered form instead of a 401 envelope.
    """
    user = authenticate_password_user(db, request, email.strip().lower(), password)
    if user is not None and ROLE_RANK[user.role] < ROLE_RANK[PANEL_MIN_ROLE]:
        # Credentials were correct, so this is not an enumeration channel — but it is worth a line,
        # since a USER repeatedly finding the console is either a misdirected person or a probe.
        log_failed_login(email, "insufficient role for the panel")
        user = None
    if user is None:
        return render(request, "login.html", {"error": _SIGN_IN_FAILED}, status_code=401)

    set_current_user_id(user.id)
    log_event(
        logger,
        logging.INFO,
        "panel_login",
        EventCategory.SESSION,
        "panel login: user_id=%s role=%s",
        user.id,
        user.role.value,
        user_id=user.id,
        role=user.role.value,
    )
    response = RedirectResponse(DASHBOARD_PATH, status_code=303)
    set_session_cookie(response, mint_session_token(user))
    return response


@router.post("/logout")
def logout(
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """End the session: bump `token_version`, then drop both cookies.

    The bump is the same global revocation lever the API uses, so it also invalidates that
    person's API tokens. There is no per-session revocation.
    Clearing the cookie alone would leave a still-valid token in anyone's hands who copied it.
    """
    user.token_version += 1
    db.commit()  # get_db does not commit for us
    log_event(
        logger,
        logging.INFO,
        "panel_logout",
        EventCategory.SESSION,
        "panel logout: user_id=%s token_version=%s",
        user.id,
        user.token_version,
        user_id=user.id,
        token_version=user.token_version,
    )
    response = RedirectResponse(LOGIN_PATH, status_code=303)
    clear_session_cookie(response)
    clear_csrf_cookie(response)
    return response


@router.get("/")
def dashboard(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """The landing screen: what needs attention, and where to go next.

    Deliberately two counts. The queue depth is the number an operator opens the console *for*;
    the point count is the map's size, and links into the browser.
    """
    pending = db.scalar(
        select(func.count())
        .select_from(UtilityPointSuggestion)
        .where(UtilityPointSuggestion.status == SuggestionStatus.PENDING)
    )
    active_points = db.scalar(
        select(func.count()).select_from(UtilityPoint).where(UtilityPoint.is_active.is_(True))
    )
    return render(
        request,
        "dashboard.html",
        {"pending_count": pending or 0, "active_point_count": active_points or 0},
        user=user,
    )


@router.get("/suggestions")
def suggestion_queue(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    status: Annotated[str, Query()] = SuggestionStatus.PENDING.value,
    page: Annotated[int, Query(ge=1, le=_MAX_PAGE)] = 1,
) -> Response:
    """The review queue: one page of suggestions, newest first, filtered by status.

    Read-only by design — the decision is made on the detail page, where the payload and the
    ownership proof are actually visible. Approving from a list row would mean vouching for a
    document nobody opened, and an approved proof key flips `is_owner_verified`.

    Rows are built straight from the ORM instead of `ModerationSuggestionItem`: that model signs a
    read URL per image, and a list with no thumbnails has no use for 25 rows' worth of them.
    """
    status_filter = _parse_status(status)
    rows, total = list_suggestions_page(
        db, status=status_filter, limit=_PAGE_SIZE, offset=(page - 1) * _PAGE_SIZE
    )
    return render(
        request,
        "suggestions.html",
        {
            "rows": [_queue_row(row, username) for row, username in rows],
            "total": total,
            "status": status,
            "status_choices": _STATUS_CHOICES,
            "page": page,
            "page_count": max(1, -(-total // _PAGE_SIZE)),  # ceil, no import
        },
        user=user,
    )


@router.get("/suggestions/{suggestion_id}")
def suggestion_detail(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    suggestion_id: Annotated[int, Path(ge=1)],
    status: Annotated[str, Query()] = SuggestionStatus.PENDING.value,
) -> Response:
    """One suggestion in full: the submitted payload, its images, and the decision form.

    `status` is carried through only so the decision can return to the list the operator came from;
    it is validated against `_STATUS_CHOICES` like everywhere else.
    """
    return _render_detail(request, db, user, suggestion_id, _parse_status_value(status))


@router.post("/suggestions/{suggestion_id}/resolve")
def suggestion_resolve(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    suggestion_id: Annotated[int, Path(ge=1)],
    action: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    status: Annotated[str, Form()] = SuggestionStatus.PENDING.value,
) -> Response:
    """Approve or reject, then send the operator back to the queue (POST/redirect/GET).

    The decision itself is `db.suggestions.resolve_suggestion` — the same call `PATCH
    /moderation/suggestions/{id}/resolve` makes, so the merge ordering, the 409 on an
    already-resolved row and the post-commit object release are shared, not reimplemented.

    One rule is the console's own: **a rejection must say why.** The API leaves `reason` optional,
    but here the text is the only thing the submitter will ever see about their contribution
    (`GET /me/suggestions`), and a blank rejection is a dead end for them. A too-long or missing
    reason re-renders the page with the message inline rather than throwing the operator onto an
    error page with their typing gone.
    """
    return_status = _parse_status_value(status)
    try:
        # The same enum the JSON body is parsed into — one vocabulary for a decision.
        decision = ResolveAction(action)
    except ValueError:
        raise validation_error("Unknown action.") from None

    reason = reason.strip()
    if len(reason) > MAX_RESOLUTION_REASON_LENGTH:
        return _render_detail(
            request,
            db,
            user,
            suggestion_id,
            return_status,
            reason=reason[:MAX_RESOLUTION_REASON_LENGTH],
            error=f"Keep the reason under {MAX_RESOLUTION_REASON_LENGTH} characters.",
        )
    if decision is ResolveAction.REJECT and not reason:
        return _render_detail(
            request,
            db,
            user,
            suggestion_id,
            return_status,
            error="Tell the submitter why this was rejected — they see this text.",
        )

    resolve_suggestion(
        db,
        suggestion_id=suggestion_id,
        moderator=user,
        approve=decision is ResolveAction.APPROVE,
        reason=reason or None,
    )
    return RedirectResponse(f"{SUGGESTIONS_PATH}?status={return_status}", status_code=303)


def _render_detail(
    request: Request,
    db: Session,
    user: User,
    suggestion_id: int,
    status: str,
    *,
    reason: str = "",
    error: str | None = None,
) -> Response:
    """Render the detail page — also the way a refused decision comes back with its message.

    `reason` is echoed into the form so a refusal does not cost the operator what they typed.
    """
    row, username, point = get_suggestion_with_submitter(db, suggestion_id)
    item = ModerationSuggestionItem.from_row(row, username)
    # ⚠️ `target`/`changes` are passed on *every* render, including the 400 below — the Jinja env
    # is `StrictUndefined`, so a branch that omitted them would turn a refused decision into a
    # server error on the page that has to explain it.
    context = review_context(db, row, point)
    return render(
        request,
        "suggestion_detail.html",
        {
            "item": item,
            "target": context.target,
            "changes": context.changes,
            # The raw payload, read in the contract's field order rather than jsonb's.
            "payload": ordered_payload(row.suggested_data),
            "status": status,
            "is_pending": item.status is SuggestionStatus.PENDING,
            "reason": reason,
            "error": error,
            "max_reason_length": MAX_RESOLUTION_REASON_LENGTH,
        },
        user=user,
        status_code=400 if error else 200,
    )


def _parse_status(status: str) -> SuggestionStatus | None:
    """URL filter → the service's argument. `ALL` (and only `ALL`) means no filter."""
    value = _parse_status_value(status)
    return None if value == _STATUS_ALL else SuggestionStatus(value)


def _parse_status_value(status: str) -> str:
    """Validate a status against the fixed choices, so nothing caller-supplied is echoed into a
    filter link or a redirect."""
    if status not in _STATUS_CHOICES:
        raise validation_error("Unknown status filter.")
    return status


def _queue_row(suggestion: UtilityPointSuggestion, username: str) -> dict[str, object]:
    """The handful of fields a queue row shows. `name` is user text — escaped by the template like
    everything else, and never rendered into an attribute."""
    return {
        "id": suggestion.id,
        "suggestion_type": suggestion.suggestion_type.value,
        "target_point_id": suggestion.target_point_id,
        "name": (suggestion.suggested_data or {}).get("name"),
        "username": username,
        "status": suggestion.status.value,
        "created_at": suggestion.created_at,
    }
