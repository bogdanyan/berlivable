"""Console tag screen: the vocabulary, and the one way to extend it.

MODERATOR, not ADMIN — deliberately the same bar as `POST /tags`, because curating the vocabulary
is the same editorial job as curating the points it describes. That is why this is its own module
rather than a section of `app.panel.users`: the user screens are ADMIN-only, and a shared router
would have to carry the stricter guard.

The vocabulary is **append-only** (see `backend/CLAUDE.md` *Invariants*): no rename, no delete, so
this screen is a list and a create form and nothing else. Validation goes through
`CreateTagRequest` — the same model `POST /tags` uses, so a name the console accepts is a name a
suggestion can reference — and the insert goes through `app.db.tags.add_tag`.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.db.models import Tag, User
from app.db.session import get_db
from app.db.tags import add_tag
from app.panel import TAGS_PATH
from app.panel.csrf import csrf_protect
from app.panel.session import require_panel_role
from app.panel.templating import render
from app.schemas.metadata import CreateTagRequest

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(csrf_protect)], include_in_schema=False)

CurrentOperator = Annotated[User, Depends(require_panel_role())]


@router.get("/tags")
def tag_list(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """The whole vocabulary plus the create form — it is short by design, so it does not page."""
    return _render(request, user, db)


@router.post("/tags")
def create_tag(
    request: Request,
    user: CurrentOperator,
    db: Annotated[Session, Depends(get_db)],
    name: Annotated[str, Form()] = "",
    display_name: Annotated[str, Form()] = "",
) -> Response:
    """Append a tag, or re-render the form with what is wrong and what was typed.

    Both refusals land inline rather than on an error page: a rejected `name` pattern and a
    duplicate name are ordinary typing mistakes on a form the operator is still looking at.
    """
    try:
        body = CreateTagRequest(name=name.strip(), display_name=display_name.strip())
    except ValidationError as exc:
        # A pydantic error raised *inside* a handler is not a `RequestValidationError`, so nothing
        # would catch it — a name with a capital letter would be a 500 rather than a message.
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        reason = first.get("msg", "invalid value")
        return _render(
            request,
            user,
            db,
            error=f"{location}: {reason}" if location else str(reason),
            values={"name": name, "display_name": display_name},
        )

    try:
        add_tag(db, name=body.name, display_name=body.display_name)
    except APIError as exc:
        return _render(
            request,
            user,
            db,
            error=exc.message,
            values={"name": name, "display_name": display_name},
        )
    return RedirectResponse(TAGS_PATH, status_code=303)


def _render(
    request: Request,
    user: User,
    db: Session,
    *,
    error: str | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    return render(
        request,
        "tags.html",
        {
            "tags": db.scalars(select(Tag).order_by(Tag.name)).all(),
            "error": error,
            "values": values or {"name": "", "display_name": ""},
        },
        user=user,
    )
