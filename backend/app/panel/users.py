"""Console user screens: the account browser, role changes, and deactivation.

**ADMIN-only**, and the guard is `require_panel_role(UserRole.ADMIN)` on every route — the
navigation hides these links from a moderator, but hiding a link is decoration, not a control.

The two mutations are the console's whole reason for existing on the people side:

- **Role change** is the only way anyone gains moderation power, so it goes through a confirm
  step. The confirmation is a **server-rendered interstitial** — the first POST re-renders this
  page with a confirm panel, the second applies it — because the panel's CSP forbids inline
  script, so a `confirm()` dialog is not available and a hand-written listener in `panel.js` would
  put the safeguard in the one place an operator's browser extension can remove it.
- **Deactivation** is a single POST, like deleting and restoring a point: it is reversible and keeps
  every contribution the account made.

Neither writes anything here. `app.db.accounts` owns both, so the `token_version` bump, the audit
line and the two lockout guards are shared with `PATCH /users/{id}/role` rather than re-derived —
the same rule the point screens follow with `submit_suggestion`.
"""

import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.core.errors import not_found, validation_error
from app.db.accounts import change_user_role, list_users_page, set_user_active
from app.db.models import User, UserRole
from app.db.session import get_db
from app.panel import USERS_PATH
from app.panel.csrf import csrf_protect
from app.panel.session import require_panel_role
from app.panel.templating import render

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(csrf_protect)], include_in_schema=False)

# Every route in this module, without exception. A screen that lists email addresses and hands out
# moderation power is not something a moderator sees.
CurrentAdmin = Annotated[User, Depends(require_panel_role(UserRole.ADMIN))]

_PAGE_SIZE = 25

# Mirrors the other browsers' ceiling: `page` reaches SQL as an OFFSET multiplication, and an
# unbounded integer overflows Postgres' bigint there — a 500 for what is a malformed URL.
_MAX_PAGE = 100_000

# The account-state filter, as it appears in the URL. `ALL` is the panel's own "no filter" value;
# `None` is what `list_users_page` wants for it.
_ACTIVE_CHOICES: dict[str, bool | None] = {"ALL": None, "ACTIVE": True, "DEACTIVATED": False}

_ROLE_CHOICES = tuple(role.value for role in UserRole)

# The deactivation form's two values, matched exactly. Deliberately not `active == "true"`: that
# reading makes every *other* string — `1`, `True`, a typo in a hand-made request — mean
# *deactivate*, so the destructive half of the toggle is the one a mistake lands on.
_ACTIVE_VALUES = {"true": True, "false": False}


@router.get("/users")
def user_browser(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    q: Annotated[str, Query(max_length=200)] = "",
    role: Annotated[str, Query(max_length=20)] = "",
    active: Annotated[str, Query()] = "ALL",
    page: Annotated[int, Query(ge=1, le=_MAX_PAGE)] = 1,
) -> Response:
    """The account list: everyone, deactivated accounts included, narrowed by the filter bar.

    Paged here rather than through `GET /users`, which the contract keeps unpaginated on the
    grounds that the admin list is small — true for an API consumer that already knows the id,
    not for the screen an operator searches from.

    An unknown `role` value is no filter at all rather than an error: it can only come from a
    hand-edited URL, and an empty table would be the more confusing answer.
    """
    if active not in _ACTIVE_CHOICES:
        raise validation_error("Unknown account-state filter.")

    role_filter = UserRole(role) if role in _ROLE_CHOICES else None
    rows, total = list_users_page(
        db,
        q=q or None,
        role=role_filter,
        active=_ACTIVE_CHOICES[active],
        limit=_PAGE_SIZE,
        offset=(page - 1) * _PAGE_SIZE,
    )
    return render(
        request,
        "users.html",
        {
            "rows": rows,
            "total": total,
            "filters": {"q": q, "role": role_filter.value if role_filter else "", "active": active},
            "role_choices": _ROLE_CHOICES,
            "active_choices": tuple(_ACTIVE_CHOICES),
            "query": urlencode(
                {k: v for k, v in (("q", q), ("role", role), ("active", active)) if v}
            ),
            "page": page,
            "page_count": max(1, -(-total // _PAGE_SIZE)),  # ceil, no import
        },
        user=user,
    )


@router.get("/users/{user_id}")
def user_detail(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    user_id: Annotated[int, Path(ge=1)],
) -> Response:
    """One account, with its two levers."""
    return _render_detail(request, user, _target(db, user_id))


@router.post("/users/{user_id}/role")
def change_role(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    user_id: Annotated[int, Path(ge=1)],
    role: Annotated[str, Form()],
    confirm: Annotated[str, Form()] = "",
) -> Response:
    """Two POSTs, not one: the first shows what is about to happen, the second does it.

    Both carry the same `role`, so the confirmation the operator reads is the value that gets
    applied — a server-held pending state would be a session table for one field.
    """
    target = _target(db, user_id)
    if role not in _ROLE_CHOICES:
        raise validation_error("Unknown role.")
    new_role = UserRole(role)

    if new_role is target.role:
        return _render_detail(request, user, target, error="That is already this account's role.")
    if not confirm:
        return _render_detail(request, user, target, pending_role=new_role)

    change_user_role(db, target=target, admin=user, new_role=new_role)
    return RedirectResponse(f"{USERS_PATH}/{user_id}", status_code=303)


@router.post("/users/{user_id}/active")
def change_active(
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    user_id: Annotated[int, Path(ge=1)],
    active: Annotated[str, Form()],
) -> Response:
    """Deactivate or reactivate. The guards (self, last active admin) live in the service.

    Back to the account's own page: the badge there is the confirmation, and reactivation is one
    button away — which is what makes this safe to do without an interstitial.
    """
    if active not in _ACTIVE_VALUES:
        raise validation_error("Unknown account state.")
    target = _target(db, user_id)
    set_user_active(db, target=target, admin=user, active=_ACTIVE_VALUES[active])
    return RedirectResponse(f"{USERS_PATH}/{user_id}", status_code=303)


def _target(db: Session, user_id: int) -> User:
    """The account a screen is about, or a 404 page."""
    target = db.get(User, user_id)
    if target is None:
        raise not_found("User not found.")
    return target


def _render_detail(
    request: Request,
    admin: User,
    target: User,
    *,
    pending_role: UserRole | None = None,
    error: str | None = None,
) -> Response:
    """Render the account page, optionally with the confirm panel or an inline refusal."""
    return render(
        request,
        "user_detail.html",
        {
            "target": target,
            "role_choices": _ROLE_CHOICES,
            "pending_role": pending_role.value if pending_role else None,
            "error": error,
            # The service refuses self-deactivation anyway; the button is hidden so an admin is not
            # invited to press something that answers 403.
            "is_self": target.id == admin.id,
        },
        user=admin,
    )
